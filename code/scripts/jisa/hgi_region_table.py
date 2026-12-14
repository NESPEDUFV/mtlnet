#!/usr/bin/env python
"""The HGI's REGION output read per place (JISA extension, OPT-IN; ``EmbeddingEngine.HGI_REGION``).

Author design (2026-10-23): one embedding model per arm, each task reads the model's natural output,
so the next-region task reads the HGI's region vector of each visited place. HGI already saves its
region output; this script turns it into a POI-level table the fusion can join by placeid.

Inputs (all of ONE HGI build dir ``<OUTPUT_DIR>/hgi/<state>``, written by
``research/embeddings/hgi/hgi.py:train_hgi`` / ``pipelines/embedding/hgi.pipe.py``, every mode):

* ``embeddings.parquet``        placeid, category, '0'..'D-1' -- the POI output; its row order is
                                the graph's POI order (``train_hgi`` writes ``place_id`` in order);
* ``region_embeddings.parquet`` region_id (= 0..R-1), reg_0..reg_{D-1} -- the region output
                                (``best_region_emb``, the same best-loss epoch as the POI table);
* ``temp/gowalla.pt``           the pickled graph: ``place_id`` + ``region_id`` (POI -> region index,
                                ``preprocess.HGIPreprocess._compute_region_features``: index of the
                                POI's GEOID / mahalle among the GEOIDs in first-appearance order).
                                This is the build's own place -> region map, i.e. the map its region
                                vectors were pooled with (NOT the next_region label map of
                                ``src/data/inputs/regions.py``, which ranks GEOIDs by sort order).

Output (same dir): ``region_embeddings_by_place.parquet`` = one row per row of embeddings.parquet,
same order: ``placeid`` (as in embeddings.parquet), ``category`` (copied), ``region_id`` (int64),
``'0'..'D-1'`` (float32) = ``region_embeddings[region_id]``; places of one region share the row.
``region_embeddings_by_place.json`` = provenance (input sha256s, counts, output sha256/md5).

Refused (exit 3) unless the three inputs describe one build: same POI count, the graph's
``place_id`` sequence equal to embeddings.parquet's placeid sequence, region ids 0..R-1 with
R = the graph's ``number_regions``, every POI's region id in range, finite vectors.

Assembled tables (``compose_region_table``, called by ``hgi_nbr_build.py --region-table``): the
root of a per-fold build is assembled row by row from its fold builds (``assembly_sources.csv``:
placeid -> source fold); its region table follows the same rule, each place's row taken from the
per-fold region table of its source build. There, two places of one region can carry different
builds' region vectors (each from the build of its own fold).

usage:
    hgi_region_table.py --hgi-dir <OUTPUT_DIR>/hgi/<state> [--graph-file P] [--out P]

Exit status: 0 = written; 2 = a missing file / column; 3 = refused (inputs disagree).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

TABLE_FILE = "region_embeddings_by_place.parquet"  # = configs.paths._HGIRegionIoPath.TABLE_FILE
PROVENANCE_FILE = "region_embeddings_by_place.json"
REGION_FILE = "region_embeddings.parquet"
EMB_FILE = "embeddings.parquet"
GRAPH_FILE = Path("temp") / "gowalla.pt"  # = configs.paths._HGIIoPath.GRAPH_DATA_FILE under temp/
SOURCES_FILE = "assembly_sources.csv"


class Missing(Exception):
    """A missing file / column (exit 2)."""


class Refused(Exception):
    """The inputs do not describe one build (exit 3)."""


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _md5(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rec(path) -> dict:
    return {"path": str(path), "sha256": _sha256(path)}


def _vec_cols(df: pd.DataFrame, what) -> list:
    cols = sorted((c for c in df.columns if str(c).isdigit()), key=lambda c: int(c))
    if not cols or [int(c) for c in cols] != list(range(len(cols))):
        raise Missing(f"{what}: no vector columns '0'..'D-1'")
    return [str(c) for c in cols]


def _write_atomic(df: pd.DataFrame, out: Path, meta: dict) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, out)
    meta = {**meta, "output": {"path": str(out), "sha256": _sha256(out), "md5": _md5(out),
                               "rows": int(len(df)), "columns_first": [str(c) for c in df.columns[:4]]},
            "created": _dt.datetime.now().isoformat(timespec="seconds")}
    side = out.with_name(PROVENANCE_FILE)
    tmpj = side.with_suffix(".json.tmp")
    tmpj.write_text(json.dumps(meta, indent=1, default=str) + "\n")
    os.replace(tmpj, side)
    return meta


def load_graph_map(graph_file) -> tuple:
    """``(place_id as str array, region_id int64 array, number_regions)`` of a pickled HGI graph."""
    graph_file = Path(graph_file)
    if not graph_file.is_file():
        raise Missing(f"missing HGI graph pickle: {graph_file}")
    with open(graph_file, "rb") as f:
        g = pickle.load(f)
    for k in ("place_id", "region_id", "number_regions"):
        if k not in g:
            raise Missing(f"{graph_file}: no {k!r} key")
    pid = np.asarray([str(p) for p in np.asarray(g["place_id"])], dtype=object)
    rid = np.asarray(g["region_id"], dtype=np.int64)
    return pid, rid, int(g["number_regions"])


def build_region_table(hgi_dir, graph_file=None, out=None) -> dict:
    """Write ``<hgi_dir>/region_embeddings_by_place.parquet`` (+ .json); returns the provenance."""
    hgi_dir = Path(hgi_dir)
    emb_p, reg_p = hgi_dir / EMB_FILE, hgi_dir / REGION_FILE
    graph_p = Path(graph_file) if graph_file else hgi_dir / GRAPH_FILE
    for p in (emb_p, reg_p, graph_p):
        if not p.is_file():
            raise Missing(f"missing file: {p}")
    emb = pd.read_parquet(emb_p)
    if "placeid" not in emb.columns:
        raise Missing(f"{emb_p}: no placeid column")
    reg = pd.read_parquet(reg_p)
    if "region_id" not in reg.columns:
        raise Missing(f"{reg_p}: no region_id column")
    rcols = [c for c in reg.columns if c != "region_id"]
    dim = len(rcols)
    if dim == 0 or rcols != [f"reg_{i}" for i in range(dim)]:
        raise Missing(f"{reg_p}: region vector columns are not reg_0..reg_{{D-1}} (got {rcols[:4]}...)")
    pid, rid, n_regions = load_graph_map(graph_p)

    if len(pid) != len(emb):
        raise Refused(f"{graph_p} has {len(pid)} POIs, {emb_p} has {len(emb)} rows (not one build)")
    emb_pid = emb["placeid"].astype(str).to_numpy()
    if not np.array_equal(emb_pid, pid):
        i = int(np.argmax(emb_pid != pid))
        raise Refused(f"{emb_p} placeid sequence differs from the graph's place_id at row {i} "
                      f"({emb_pid[i]!r} vs {pid[i]!r}): not one build")
    if len(set(emb_pid)) != len(emb_pid):
        raise Refused(f"{emb_p}: duplicate placeids")
    reg_ids = reg["region_id"].to_numpy()
    if len(reg) != n_regions or not np.array_equal(reg_ids, np.arange(n_regions)):
        raise Refused(f"{reg_p}: region_id is not 0..{n_regions - 1} ({len(reg)} rows; the graph has "
                      f"number_regions={n_regions})")
    if len(rid) and (rid.min() < 0 or rid.max() >= n_regions):
        raise Refused(f"{graph_p}: region_id outside 0..{n_regions - 1}")
    R = reg[rcols].to_numpy(dtype=np.float32)
    if not np.isfinite(R).all():
        raise Refused(f"{reg_p}: non-finite region vector values")

    out_df = pd.DataFrame({"placeid": emb["placeid"].to_numpy()})
    if "category" in emb.columns:
        out_df["category"] = emb["category"].to_numpy()
    out_df["region_id"] = rid
    vec = pd.DataFrame(R[rid], columns=[str(i) for i in range(dim)])
    out_df = pd.concat([out_df, vec], axis=1)

    counts = np.bincount(rid, minlength=n_regions)
    emb_dim = len(_vec_cols(emb, emb_p))
    meta = {
        "kind": "hgi_region_by_place",
        "rule": "row i = region_embeddings[region_id[i]] with region_id from the build's pickled graph "
                "(temp/gowalla.pt), rows in embeddings.parquet order",
        "hgi_dir": str(hgi_dir),
        "inputs": {"embeddings": _rec(emb_p), "region_embeddings": _rec(reg_p), "graph": _rec(graph_p)},
        "n_places": int(len(out_df)), "n_regions": n_regions,
        "n_regions_with_places": int((counts > 0).sum()),
        "places_per_region": {"min": int(counts[counts > 0].min()) if (counts > 0).any() else 0,
                              "median": float(np.median(counts[counts > 0])) if (counts > 0).any() else 0.0,
                              "max": int(counts.max()) if len(counts) else 0},
        "dim": dim, "poi_dim": emb_dim,
    }
    return _write_atomic(out_df, Path(out) if out else hgi_dir / TABLE_FILE, meta)


def compose_region_table(fold_tables: dict, sources_csv, out_dir) -> dict:
    """The assembled root's region table: row of place p = the row of p in the per-fold region table
    of p's source build (``assembly_sources.csv``: placeid, source_fold). Every fold table must have
    the same placeid and region_id sequences (one graph). Writes ``out_dir/<TABLE_FILE>`` (+ .json)."""
    folds = sorted(fold_tables)
    if 0 not in folds:
        raise Refused(f"compose needs fold 0's table (got folds {folds})")
    frames = {k: pd.read_parquet(fold_tables[k]) for k in folds}
    ref = frames[0]
    vcols = _vec_cols(ref, fold_tables[0])
    ref_pid = ref["placeid"].astype(str).to_numpy()
    for k in folds[1:]:
        f = frames[k]
        if list(f.columns) != list(ref.columns) or list(f.dtypes) != list(ref.dtypes):
            raise Refused(f"region table fold {k}: columns/dtypes differ from fold 0")
        if not np.array_equal(f["placeid"].astype(str).to_numpy(), ref_pid):
            raise Refused(f"region table fold {k}: placeid sequence differs from fold 0")
        if not np.array_equal(f["region_id"].to_numpy(), ref["region_id"].to_numpy()):
            raise Refused(f"region table fold {k}: place -> region assignment differs from fold 0")
    src = pd.read_csv(sources_csv, dtype={"placeid": str})
    if not np.array_equal(src["placeid"].astype(str).to_numpy(), ref_pid):
        raise Refused(f"{sources_csv}: placeid sequence differs from the region tables'")
    source = src["source_fold"].to_numpy(dtype=np.int64)
    bad = sorted(set(source.tolist()) - set(folds))
    if bad:
        raise Refused(f"{sources_csv}: source folds {bad} have no region table")
    out = ref.copy()
    for c in vcols:
        col = ref[c].to_numpy().copy()
        for k in folds[1:]:
            sel = source == k
            col[sel] = frames[k][c].to_numpy()[sel]
        out[c] = col
    meta = {
        "kind": "hgi_region_by_place (assembled)",
        "rule": "row of place p = row of p in the region table of its source build (assembly_sources.csv); "
                "places of one region may carry different builds' region vectors",
        "fold_tables": {str(k): _rec(fold_tables[k]) for k in folds},
        "sources": _rec(sources_csv),
        "source_fold_counts": {str(k): int((source == k).sum()) for k in folds},
        "n_places": int(len(out)), "dim": len(vcols),
    }
    return _write_atomic(out, Path(out_dir) / TABLE_FILE, meta)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hgi-dir", required=True, type=Path, help="<OUTPUT_DIR>/hgi/<state> of one HGI build")
    ap.add_argument("--graph-file", type=Path, help="pickled graph (default <hgi-dir>/temp/gowalla.pt)")
    ap.add_argument("--out", type=Path, help=f"output parquet (default <hgi-dir>/{TABLE_FILE})")
    a = ap.parse_args(argv)
    try:
        meta = build_region_table(a.hgi_dir, a.graph_file, a.out)
    except Missing as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 3
    o = meta["output"]
    print(f"region table: {o['path']} ({o['rows']} places, {meta['n_regions']} regions, "
          f"{meta['n_regions_with_places']} with places, D={meta['dim']}) md5 {o['md5']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
