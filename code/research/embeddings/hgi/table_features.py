"""POI node features for HGI read from a precomputed per-POI table (``poi_features="table"``, a.k.a. HGI-ctx).

The table (``poi_features_table=<parquet>``) holds one row per POI: a ``placeid`` column plus feature
columns (every other column, kept in file order; the JISA campaign's ``ctx_0..ctx_{D-1}`` from
``scripts/jisa/ctx_build.py``, D = 103 = temporal 39 + co-visit 16 + visitor 8 + spatial 40). The rows
are aligned to the HGI graph's POI order (``pois.csv``) BY PLACEID, never by position, and the build
is refused if any graph POI is missing from the table (no zero or one-hot fallback, which
``preprocess.py::_load_poi_embeddings`` would otherwise apply silently). Table rows that are not graph
POIs are counted (``n_table_extra``) and dropped; ``scripts/jisa/hgi_nbr_build.py`` refuses a build
where that count is not zero.

``poi_features_table_concat="covisit"`` appends the label-free co-visit skip-gram vectors of
``poi2vec_covisit.py`` (dim ``config.dim``), so x = [table | covisit] (HGI-ctx+covisit).

What this module reads, and what it never reads
-----------------------------------------------
* ``pois.csv`` (HGI temp dir): the ``placeid`` column only (row order of the graph).
* the table: ``placeid`` + the feature columns; a table carrying a label column is refused.
* (concat only) what ``poi2vec_covisit.py`` reads: placeids, Delaunay edges, (user, place, time).

Every read goes through ``_assert_label_free``; ``tests/test_embeddings/test_hgi_poi_features.py``
checks structurally that no label column name appears in this file outside that guard and that no
label-reading module is imported. Whatever label information the table itself carries (the campaign's
tables are fold-aware: in table k the test POIs of fold k contribute no label) is the table builder's
responsibility; this module only guarantees it adds none.

Output: ``{"embeddings": FloatTensor[N, D], "placeids": list[str], "meta": dict}``, the format
``preprocess.py::HGIPreprocess._load_poi_embeddings`` accepts through ``poi_emb_path``. ``meta`` holds
the table's sha256/md5, D, the column list, the row counts and (concat) the co-visit stats.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import torch

# ---------------------------------------------------------------------------
# Guard: the only place where label column names may appear in this module.
# ---------------------------------------------------------------------------

FORBIDDEN_LABEL_COLUMNS = ("fclass", "category", "spot")


def _assert_label_free(columns, where: str) -> None:
    """Raise if any label-bearing column (fine class, coarse class, raw spot name) was loaded."""
    bad = [c for c in columns if any(f in str(c).lower() for f in FORBIDDEN_LABEL_COLUMNS)]
    if bad:
        raise ValueError(f"[table] label column(s) {bad} reached the feature path via {where}")


# ---------------------------------------------------------------------------

TABLE_FEATURES_FILE = "poi_features_table.pt"
CONCAT_MODES = ("covisit",)


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _placeid_strings(col: pd.Series) -> list[str]:
    """Placeids as the strings ``_load_poi_embeddings`` keys by (int64 -> '123'; float ids refused)."""
    if pd.api.types.is_float_dtype(col):
        raise ValueError("table placeid column is float; write it as int64 or string")
    if col.isna().any():
        raise ValueError("table placeid column has nulls")
    return col.astype(str).str.strip().tolist()


def load_graph_placeids(pois_file) -> list[str]:
    """Row order of the HGI graph (``pois.csv``), as strings."""
    df = pd.read_csv(pois_file, usecols=["placeid"], dtype={"placeid": str})
    _assert_label_free(df.columns, str(pois_file))
    return df["placeid"].tolist()


def load_feature_table(table_path) -> tuple[list[str], np.ndarray, list[str]]:
    """``(placeids, X float32[N, D], feature_columns)`` of a per-POI table (all non-placeid columns)."""
    df = pd.read_parquet(table_path)
    _assert_label_free(df.columns, str(table_path))
    if "placeid" not in df.columns:
        raise ValueError(f"{table_path}: no 'placeid' column (got {list(df.columns)[:8]}...)")
    cols = [c for c in df.columns if c != "placeid"]
    if not cols:
        raise ValueError(f"{table_path}: no feature columns besides placeid")
    non_numeric = [c for c in cols if not (pd.api.types.is_numeric_dtype(df[c])
                                           and not pd.api.types.is_bool_dtype(df[c]))]
    if non_numeric:
        raise ValueError(f"{table_path}: non-numeric feature column(s) {non_numeric[:8]}")
    pids = _placeid_strings(df["placeid"])
    if len(set(pids)) != len(pids):
        raise ValueError(f"{table_path}: duplicate placeids")
    X = df[cols].to_numpy(dtype=np.float32)
    if not np.isfinite(X).all():
        raise ValueError(f"{table_path}: {int((~np.isfinite(X)).sum())} non-finite feature value(s)")
    return pids, X, [str(c) for c in cols]


def align_to_graph(graph_pids: list[str], table_pids: list[str], X: np.ndarray) -> tuple[np.ndarray, int]:
    """Rows of ``X`` in graph order, by placeid. Refuses a graph POI absent from the table.

    Returns ``(X_graph_order, n_table_extra)``.
    """
    pos = {p: i for i, p in enumerate(table_pids)}
    missing = [p for p in graph_pids if p not in pos]
    if missing:
        raise ValueError(f"[table] {len(missing)}/{len(graph_pids)} graph POI(s) missing from the feature "
                         f"table (e.g. {missing[:5]}); refusing (no zero/one-hot fallback)")
    idx = np.fromiter((pos[p] for p in graph_pids), dtype=np.int64, count=len(graph_pids))
    return X[idx], int(len(table_pids) - len(graph_pids))


def build_table_features(pois_file, table_path, out_path, *, concat: str | None = None,
                         edges_file=None, checkins_file=None, covisit_kwargs: dict | None = None) -> Path:
    """Build the table node features (optionally ``| covisit``) and write the plug-in ``.pt``."""
    if concat is not None and concat not in CONCAT_MODES:
        raise ValueError(f"poi_features_table_concat must be None or one of {CONCAT_MODES}, got {concat!r}")
    table_path = Path(table_path)
    graph_pids = load_graph_placeids(pois_file)
    table_pids, X_tab, cols = load_feature_table(table_path)
    X, n_extra = align_to_graph(graph_pids, table_pids, X_tab)
    meta = dict(mode="table", table_path=str(table_path), table_sha256=_sha256(table_path),
                table_md5=hashlib.md5(table_path.read_bytes()).hexdigest(), D_table=int(X.shape[1]),
                table_columns=cols,
                table_columns_sha256=hashlib.sha256("\x1f".join(cols).encode()).hexdigest(),
                n_pois=len(graph_pids), n_table_rows=len(table_pids), n_table_extra=n_extra,
                n_missing=0, concat=concat)
    if n_extra:
        print(f"[table] WARNING: {n_extra} table rows are not HGI graph POIs (dropped)")

    if concat == "covisit":
        from embeddings.hgi.poi2vec_covisit import COVISIT_FEATURES_FILE, build_covisit_features
        if edges_file is None or checkins_file is None:
            raise ValueError("concat='covisit' needs edges_file and checkins_file")
        cov_path = build_covisit_features(edges_file, pois_file, checkins_file,
                                          Path(out_path).with_name(COVISIT_FEATURES_FILE),
                                          **(covisit_kwargs or {}))
        blob = torch.load(cov_path, map_location="cpu")
        if [str(p) for p in blob["placeids"]] != graph_pids:
            raise ValueError("[table] covisit placeids are not in graph order")
        X_cov = blob["embeddings"].numpy().astype(np.float32)
        meta.update(D_covisit=int(X_cov.shape[1]), covisit_path=str(cov_path),
                    covisit_meta={k: v for k, v in blob.get("meta", {}).items() if k != "loss_history"})
        X = np.concatenate([X, X_cov], axis=1)

    X = np.ascontiguousarray(X, dtype=np.float32)
    meta.update(D=int(X.shape[1]), n_zero_rows=int((np.abs(X).sum(1) == 0).sum()))
    print(f"[table] POIs={len(graph_pids)} D={meta['D']} (table {meta['D_table']}"
          f"{', covisit ' + str(meta.get('D_covisit')) if concat else ''}) table rows={len(table_pids)} "
          f"extra={n_extra} zero rows={meta['n_zero_rows']} sha256={meta['table_sha256'][:16]}")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"embeddings": torch.from_numpy(X), "placeids": graph_pids, "meta": meta}, out_path)
    return out_path


def train_table_features(city: str, table_path, *, concat: str | None = None, **covisit_kwargs) -> Path:
    """City-level wrapper over the HGI temp dir written by phase 3a."""
    from configs.paths import IoPaths

    temp = IoPaths.HGI.get_temp_dir(city)
    edges_file, pois_file = temp / "edges.csv", temp / "pois.csv"
    if not edges_file.exists() or not pois_file.exists():
        raise FileNotFoundError("edges.csv or pois.csv not found. Run preprocess_hgi first.")
    return build_table_features(pois_file, table_path, temp / TABLE_FEATURES_FILE, concat=concat,
                                edges_file=edges_file,
                                checkins_file=IoPaths.get_city(city) if concat else None,
                                covisit_kwargs=covisit_kwargs)
