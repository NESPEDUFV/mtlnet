"""Next-region labels for any arm's ``next.parquet`` (JISA extension; opt-in, writes nothing by default).

The check2hgi track derives its region labels from ``checkin_graph.pt`` (``placeid_to_idx`` +
``poi_to_region``, see ``next_region.py``), so a region task exists only where check2hgi has run.
This module derives the same kind of label from the raw inputs alone -- the state's check-in file
and its region polygons -- so the fusion arms (``fusion.py``) and the single-engine arms
(``builders.py``) can carry a ``next_region`` column.

Two steps:

1. ``build_place_region_map`` -- one row per place of the state's check-in file:
   ``[placeid, region_geoid, region_idx]``.

   * Region polygons: US states -> the TIGER tract shapefile (``Resources.TL_*``); Istanbul -> the
     OSM mahalle GeoJSON (``region_mode="admin"``, the same ``@id`` / null-geometry /
     ``drop_duplicates(GEOID)`` rule as ``scripts/second_dataset/build_graph.py``); otherwise an
     existing ``boroughs_area.csv`` (``IoPaths.CHECK2HGI`` then ``IoPaths.HGI``). An explicit
     ``boroughs_csv`` wins over all of these.
   * Place coordinate: the first check-in of the place that has both coordinates, in
     ``(userid, datetime)`` order (stable sort) -- check2hgi's ``groupby('placeid').first()`` on the
     sorted check-ins. A place with no coordinates gets ``region_idx = -1``.
   * Spatial rule: ``sjoin(predicate="intersects")`` exactly as check2hgi
     (``research/embeddings/check2hgi/preprocess.py::_assign_regions``), with two documented
     differences: a place inside no polygon is KEPT with ``region_idx = -1`` (check2hgi drops it
     and all its check-ins); a place intersecting several polygons (a point on a shared border)
     takes the FIRST polygon in the polygon file's row order (check2hgi keeps a duplicate row).
   * ``region_idx``: GEOIDs (as strings, so TIGER's leading zeros survive) that contain at least one
     place, SORTED, numbered 0..n_regions-1. The numbering depends only on the places and the
     polygons, never on visit order, so every arm of a state gets the same label space.
     ``n_regions`` = the number of polygons that contain >= 1 place of the state's check-in file
     (not only the places that appear in some window).

   ``get_place_region_map`` caches the map as ``OUTPUT_DIR/_regions/<state>/place_region.parquet``
   + ``region_map.json`` (``n_regions``, ``geoid_to_idx``, sources + sha256) and refuses a cache
   whose recorded sources no longer match (``rebuild=True`` to rebuild).

2. ``add_next_region_column`` -- appends ``next_region`` (region of the window's target place) and
   ``last_region`` (region of the window's last NON-PAD history place: ``poi_8`` for a full window;
   windows are right-padded with -1, so a short or tail window ends earlier -- the same rule as
   check2hgi's ``last_region_idx``) to an existing ``next.parquet``, row by row from
   ``temp/sequences_next.parquet``. Both are int64, ``-1`` where the place has no region. The file
   is refused unless its ``userid`` sequence equals the sequences file's. The existing columns are
   copied row group by row group (never decoded to pandas), compared with the original before an
   atomic replace, and provenance goes to the fusion ``manifest.json`` (key ``next_region``) or, for a
   single-engine input dir, to ``next_region_provenance.json``.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import configs.paths as _paths
from configs.paths import IoPaths, Resources

REGIONS_SUBDIR = "_regions"
PLACE_REGION_FILE = "place_region.parquet"
REGION_MAP_JSON = "region_map.json"
SIDECAR_JSON = "next_region_provenance.json"
MANIFEST_JSON = "manifest.json"
NEXT_REGION_COL = "next_region"
LAST_REGION_COL = "last_region"
NO_REGION = -1
PAD = -1
WINDOW = 9

# state (lower case) -> Resources attribute holding the TIGER tract shapefile
TIGER_SHAPEFILES = {
    "alabama": "TL_AL", "arizona": "TL_AZ", "georgia": "TL_GA", "florida": "TL_FL",
    "california": "TL_CA", "texas": "TL_TX", "nyc": "TL_NY", "new_york": "TL_NY",
}
ISTANBUL_MAHALLE_REL = Path("istanbul_mahalle") / "istanbul_mahalle.geojson"


class RegionInputError(Exception):
    """A required file or column is missing (CLI exit 2)."""


class RowAlignmentError(ValueError):
    """``next.parquet`` and ``sequences_next.parquet`` are not row-aligned (CLI exit 1)."""


class StaleRegionMapError(ValueError):
    """The cached place->region map was built from other sources (rebuild it)."""


# ----------------------------------------------------------------------------- small helpers


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_commit() -> Optional[str]:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                             cwd=str(Path(__file__).resolve().parent), timeout=10)
        return out.stdout.strip() or None
    except Exception:  # pragma: no cover - git missing
        return None


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text)
    os.replace(tmp, path)


def _norm_ids(values) -> np.ndarray:
    """Place / user ids as canonical strings: integral numbers -> ``str(int)`` (so 123, 123.0 and
    "123" agree), anything else -> ``str``. Pad (-1) becomes "-1"."""
    s = pd.Series(values)
    num = pd.to_numeric(s, errors="coerce")
    integral = num.notna() & np.isfinite(num) & (num == np.floor(num))
    out = s.astype(str).to_numpy(dtype=object)
    if integral.any():
        out[integral.to_numpy()] = num[integral].astype(np.int64).astype(str).to_numpy()
    return out


# ----------------------------------------------------------------------------- polygons


def resolve_boroughs_source(state: str, data_root=None, boroughs_csv=None) -> Tuple[str, Path]:
    """``(kind, path)`` of the region polygons for ``state``; kind in {csv, shapefile, geojson}."""
    if boroughs_csv is not None:
        p = Path(boroughs_csv)
        if not p.is_file():
            raise RegionInputError(f"boroughs file not found: {p}")
        return _kind_of(p), p
    data_root = Path(data_root) if data_root is not None else Path(_paths.DATA_ROOT)
    misc = data_root / "miscellaneous"
    tried = []
    key = state.lower()
    if key in TIGER_SHAPEFILES:
        shp = misc / getattr(Resources, TIGER_SHAPEFILES[key]).relative_to(Resources._miscellaneous_dir)
        tried.append(shp)
        if shp.is_file():
            return "shapefile", shp
    if key == "istanbul":
        gj = misc / ISTANBUL_MAHALLE_REL
        tried.append(gj)
        if gj.is_file():
            return "geojson", gj
    for p in (IoPaths.CHECK2HGI.get_boroughs_file(state), IoPaths.HGI.get_boroughs_file(state)):
        tried.append(p)
        if Path(p).is_file():
            return "csv", Path(p)
    raise RegionInputError(f"no region polygons for {state}; tried: {[str(t) for t in tried]} "
                           f"(pass boroughs_csv explicitly)")


def _kind_of(p: Path) -> str:
    suf = p.suffix.lower()
    if suf == ".shp":
        return "shapefile"
    if suf in (".geojson", ".json"):
        return "geojson"
    return "csv"


def load_boroughs(kind: str, path) -> "pd.DataFrame":
    """GeoDataFrame ``[GEOID (str), geometry]`` in the source's row order, EPSG:4326, null and
    empty geometries removed."""
    import geopandas as gpd
    from shapely import wkt

    path = Path(path)
    if kind == "csv":
        b = pd.read_csv(path, dtype={"GEOID": str})
        if "GEOID" not in b.columns or "geometry" not in b.columns:
            raise RegionInputError(f"{path}: needs columns GEOID, geometry")
        b = b[b["geometry"].notna()].reset_index(drop=True)
        b["geometry"] = b["geometry"].apply(wkt.loads)
        g = gpd.GeoDataFrame(b[["GEOID", "geometry"]], geometry="geometry", crs="EPSG:4326")
    elif kind == "shapefile":
        g = gpd.read_file(path).to_crs(4326)
        if "GEOID" not in g.columns:
            raise RegionInputError(f"{path}: no GEOID column")
        g = g[["GEOID", "geometry"]].copy()
        g["GEOID"] = g["GEOID"].astype(str)
    elif kind == "geojson":
        # scripts/second_dataset/build_graph.py (region_mode="admin"), verbatim rule
        g = gpd.read_file(path).to_crs(4326)
        g = g[g.geometry.notna() & ~g.geometry.is_empty].reset_index(drop=True)
        gid = g["@id"].astype(str) if "@id" in g.columns else g.index.map(lambda i: f"r{i}")
        g = gpd.GeoDataFrame({"GEOID": list(gid), "geometry": g.geometry.values},
                             geometry="geometry", crs="EPSG:4326").drop_duplicates("GEOID")
    else:
        raise ValueError(f"unknown boroughs kind {kind!r}")
    g = g[g.geometry.notna() & ~g.geometry.is_empty].reset_index(drop=True)
    return g


# ----------------------------------------------------------------------------- place -> region


def _checkins_path(state: str, data_root=None) -> Path:
    data_root = Path(data_root) if data_root is not None else Path(_paths.DATA_ROOT)
    return data_root / "checkins" / f"{state.capitalize()}.parquet"


def _place_coordinates(checkins_path: Path) -> Tuple[pd.Series, pd.DataFrame]:
    names = pq.read_schema(checkins_path).names
    tcol = "datetime" if "datetime" in names else ("local_datetime" if "local_datetime" in names else None)
    need = ["userid", "placeid", "latitude", "longitude"] + ([tcol] if tcol else [])
    missing = [c for c in need if c not in names]
    if missing:
        raise RegionInputError(f"{checkins_path}: missing column(s) {missing}")
    ck = pd.read_parquet(checkins_path, columns=need)
    if tcol:
        ck[tcol] = pd.to_datetime(ck[tcol])
        ck = ck.sort_values(["userid", tcol], kind="mergesort")
    places = pd.Series(np.sort(ck["placeid"].unique()), name="placeid")
    ok = ck["latitude"].notna() & ck["longitude"].notna()
    coords = ck[ok].groupby("placeid", sort=True)[["latitude", "longitude"]].first()
    return places, coords


def build_place_region_map(state: str, data_root=None, boroughs_csv=None) -> pd.DataFrame:
    """``DataFrame[placeid, region_geoid, region_idx]``, one row per place of the state's check-in
    file, sorted by placeid. ``region_idx = -1`` (and ``region_geoid`` None) for a place with no
    coordinates or inside no polygon. Metadata (counts, sources, ``geoid_to_idx``) in
    ``df.attrs["region_meta"]``. See the module docstring for the rule."""
    import geopandas as gpd

    ck_path = _checkins_path(state, data_root)
    if not ck_path.is_file():
        raise RegionInputError(f"check-in file not found: {ck_path}")
    kind, bpath = resolve_boroughs_source(state, data_root, boroughs_csv)
    polys = load_boroughs(kind, bpath)
    polys = polys.assign(_poly_order=np.arange(len(polys), dtype=np.int64))

    places, coords = _place_coordinates(ck_path)
    pts = gpd.GeoDataFrame(
        {"placeid": coords.index.to_numpy()},
        geometry=gpd.points_from_xy(coords["longitude"].to_numpy(), coords["latitude"].to_numpy()),
        crs="EPSG:4326",
    )
    joined = gpd.sjoin(pts, polys[["GEOID", "_poly_order", "geometry"]], how="inner",
                       predicate="intersects")
    hits = joined.groupby("placeid").size()
    first = (pd.DataFrame({"placeid": joined["placeid"].to_numpy(),
                           "GEOID": joined["GEOID"].to_numpy(),
                           "_poly_order": joined["_poly_order"].to_numpy()})
             .sort_values(["placeid", "_poly_order"], kind="mergesort")
             .drop_duplicates("placeid", keep="first")
             .set_index("placeid")["GEOID"])

    geoids = sorted(set(first.to_numpy().tolist()))
    geoid_to_idx = {g: i for i, g in enumerate(geoids)}
    region_geoid = first.reindex(places.to_numpy())
    region_idx = region_geoid.map(geoid_to_idx).fillna(NO_REGION).astype(np.int64).to_numpy()
    out = pd.DataFrame({
        "placeid": places.to_numpy(),
        "region_geoid": region_geoid.astype(object).where(region_geoid.notna(), None).to_numpy(),
        "region_idx": region_idx,
    })
    n_no_coords = int(len(places) - len(coords))
    meta = {
        "state": state,
        "n_regions": len(geoids),
        "n_polygons": int(len(polys)),
        "n_places": int(len(places)),
        "n_places_mapped": int((region_idx >= 0).sum()),
        "n_places_no_coordinates": n_no_coords,
        "n_places_outside_polygons": int(len(coords) - len(first)),
        "n_places_in_several_polygons": int((hits > 1).sum()),
        "rule": ("sjoin(intersects) of the place's first coordinated check-in in (userid, datetime) "
                 "order; outside/no-coordinates -> -1 (kept); several polygons -> first in polygon "
                 "file order; region_idx = rank of GEOID (str) among the GEOIDs holding >= 1 place"),
        "checkins": {"path": str(ck_path)},
        "boroughs": {"kind": kind, "path": str(bpath)},
        "geoid_to_idx": geoid_to_idx,
    }
    out.attrs["region_meta"] = meta
    return out


def region_cache_dir(state: str, cache_root=None) -> Path:
    root = Path(cache_root) if cache_root is not None else Path(_paths.OUTPUT_DIR) / REGIONS_SUBDIR
    return root / state.lower()


def _source_hashes(state: str, data_root, boroughs_csv) -> dict:
    kind, bpath = resolve_boroughs_source(state, data_root, boroughs_csv)
    ck = _checkins_path(state, data_root)
    if not ck.is_file():
        raise RegionInputError(f"check-in file not found: {ck}")
    out = {"checkins_sha256": _sha256(ck), "boroughs_sha256": _sha256(bpath),
           "boroughs_kind": kind, "boroughs_path": str(bpath)}
    if kind == "shapefile":  # the geometry lives in .shp, the GEOIDs in .dbf
        dbf = bpath.with_suffix(".dbf")
        out["boroughs_dbf_sha256"] = _sha256(dbf) if dbf.is_file() else None
    return out


def get_place_region_map(state: str, data_root=None, boroughs_csv=None, cache_root=None,
                         rebuild: bool = False, write: bool = True) -> pd.DataFrame:
    """The cached map (``region_cache_dir(state)``), built and written when absent. A cache whose
    recorded check-in / polygon sha256 differ from the current sources raises
    ``StaleRegionMapError`` unless ``rebuild``. ``write=False`` builds in memory only."""
    d = region_cache_dir(state, cache_root)
    pq_path, js_path = d / PLACE_REGION_FILE, d / REGION_MAP_JSON
    src = _source_hashes(state, data_root, boroughs_csv)
    if pq_path.is_file() and js_path.is_file() and not rebuild:
        meta = json.loads(js_path.read_text())
        recorded = meta.get("sources", {})
        diff = [k for k in ("checkins_sha256", "boroughs_sha256", "boroughs_dbf_sha256")
                if recorded.get(k) != src.get(k)]
        if diff:
            raise StaleRegionMapError(
                f"{js_path}: cached map built from other sources ({diff} differ; cached boroughs "
                f"{recorded.get('boroughs_path')}, now {src['boroughs_path']}). Rebuild it "
                f"(rebuild=True / --rebuild-map).")
        df = pd.read_parquet(pq_path)
        if _sha256(pq_path) != meta.get("place_region_sha256"):
            raise StaleRegionMapError(f"{pq_path}: sha256 differs from {js_path}; rebuild it")
        meta["cache"] = {"place_region": str(pq_path), "region_map": str(js_path)}
        df.attrs["region_meta"] = meta
        return df
    df = build_place_region_map(state, data_root, boroughs_csv)
    meta = dict(df.attrs["region_meta"])
    meta["sources"] = src
    meta["created_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta["git_commit"] = _git_commit()
    if write:
        d.mkdir(parents=True, exist_ok=True)
        tmp = pq_path.with_name(f".{pq_path.name}.tmp-{os.getpid()}")
        df.to_parquet(tmp, index=False)
        os.replace(tmp, pq_path)
        meta["place_region_sha256"] = _sha256(pq_path)
        _atomic_write_text(js_path, json.dumps(meta, indent=2, sort_keys=False) + "\n")
        meta["cache"] = {"place_region": str(pq_path), "region_map": str(js_path)}
    df.attrs["region_meta"] = meta
    return df


# ----------------------------------------------------------------------------- next.parquet


def _region_lookup(place_region_map: pd.DataFrame) -> Tuple[pd.Series, int]:
    need = {"placeid", "region_idx"}
    if not need <= set(place_region_map.columns):
        raise RegionInputError(f"place_region_map needs columns {sorted(need)}")
    keys = _norm_ids(place_region_map["placeid"].to_numpy())
    lut = pd.Series(place_region_map["region_idx"].to_numpy(dtype=np.int64), index=keys)
    if lut.index.has_duplicates:
        raise RegionInputError("place_region_map has duplicate placeids")
    meta = place_region_map.attrs.get("region_meta") or {}
    if "n_regions" in meta:
        n_regions = int(meta["n_regions"])
    else:
        mapped = place_region_map.loc[place_region_map["region_idx"] >= 0, "region_idx"]
        n_regions = int(mapped.max()) + 1 if len(mapped) else 0
    return lut, n_regions


def _map(lut: pd.Series, ids: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """``(region_idx, unknown_mask)``; ids absent from the map -> -1 and flagged."""
    pos = lut.index.get_indexer(ids)
    unknown = pos < 0
    out = np.full(len(ids), NO_REGION, dtype=np.int64)
    out[~unknown] = lut.to_numpy()[pos[~unknown]]
    return out, unknown


def _read_cols(path: Path, cols) -> pd.DataFrame:
    if not Path(path).is_file():
        raise RegionInputError(f"missing file: {path}")
    names = pq.read_schema(path).names
    missing = [c for c in cols if c not in names]
    if missing:
        raise RegionInputError(f"{path}: missing column(s) {missing}")
    return pq.read_table(path, columns=list(cols)).to_pandas()


def compute_next_region(next_parquet_path, seq_next_path, place_region_map) -> dict:
    """Labels + coverage, without writing. Raises ``RowAlignmentError`` if the two files are not
    row-aligned (same length and the same ``userid`` sequence)."""
    next_parquet_path, seq_next_path = Path(next_parquet_path), Path(seq_next_path)
    poi_cols = [f"poi_{i}" for i in range(WINDOW)]
    seq = _read_cols(seq_next_path, poi_cols + ["target_poi", "userid"])
    nxt = _read_cols(next_parquet_path, ["userid"])
    if len(seq) != len(nxt):
        raise RowAlignmentError(f"row count: {next_parquet_path} has {len(nxt)}, "
                                f"{seq_next_path} has {len(seq)}")
    u_next, u_seq = _norm_ids(nxt["userid"].to_numpy()), _norm_ids(seq["userid"].to_numpy())
    bad = u_next != u_seq
    if bad.any():
        i = int(bad.argmax())
        raise RowAlignmentError(f"userid sequence differs at {int(bad.sum())} row(s); first at row {i} "
                                f"(next={u_next[i]!r}, sequences={u_seq[i]!r})")

    lut, n_regions = _region_lookup(place_region_map)
    target = _norm_ids(seq["target_poi"].to_numpy())
    next_region, unknown_t = _map(lut, target)

    hist = np.stack([_norm_ids(seq[c].to_numpy()) for c in poi_cols], axis=1)  # [N, 9] str
    valid = hist != str(PAD)
    has = valid.any(axis=1)
    last_pos = np.where(has, WINDOW - 1 - valid[:, ::-1].argmax(axis=1), 0)
    last_id = hist[np.arange(len(hist)), last_pos]
    last_region, unknown_l = _map(lut, last_id)
    last_region[~has] = NO_REGION
    unknown_l &= has

    n = len(seq)
    unmapped = int((next_region < 0).sum())
    return {
        "next_region": next_region,
        "last_region": last_region,
        "rows": n,
        "mapped": n - unmapped,
        "unmapped_rows": unmapped,
        "unmapped_pct": (100.0 * unmapped / n) if n else 0.0,
        "unknown_target_places": int(len(set(target[unknown_t].tolist()))),
        "last_region_unmapped_rows": int((last_region < 0).sum()),
        "unknown_last_places": int(len(set(last_id[unknown_l].tolist()))),
        "n_regions": n_regions,
        "n_regions_in_targets": int(len(np.unique(next_region[next_region >= 0]))),
    }


def _pandas_meta_with(schema_md: Optional[dict], new_cols) -> Optional[dict]:
    if not schema_md or b"pandas" not in schema_md:
        return schema_md
    md = dict(schema_md)
    pm = json.loads(md[b"pandas"].decode("utf8"))
    cols = [c for c in pm.get("columns", []) if c.get("field_name") not in new_cols]
    index_names = {c for c in pm.get("index_columns", []) if isinstance(c, str)}
    data_cols = [c for c in cols if c.get("field_name") not in index_names]
    idx_cols = [c for c in cols if c.get("field_name") in index_names]
    for name in new_cols:
        data_cols.append({"name": name, "field_name": name, "pandas_type": "int64",
                          "numpy_type": "int64", "metadata": None})
    pm["columns"] = data_cols + idx_cols
    md[b"pandas"] = json.dumps(pm).encode("utf8")
    return md


_VERIFY_KEEP_BYTES = int(float(os.environ.get("REGION_VERIFY_KEEP_GB", "4")) * 2**30)


def _rewrite_with_columns(src: Path, cols: dict, verify: bool = True) -> dict:
    """Copy ``src`` row group by row group, dropping any existing ``cols`` names and appending
    ``cols`` (int64 arrays of len num_rows); verify the kept columns equal the original; replace
    atomically. Returns ``{"replaced_existing": [...]}``."""
    pf = pq.ParquetFile(src)
    schema = pf.schema_arrow
    existing = [c for c in cols if c in schema.names]
    keep = [n for n in schema.names if n not in cols]
    fields = [schema.field(n) for n in keep] + [pa.field(c, pa.int64()) for c in cols]
    new_schema = pa.schema(fields, metadata=_pandas_meta_with(schema.metadata, list(cols)))
    compression = pf.metadata.row_group(0).column(0).compression.lower() if pf.metadata.num_row_groups else "snappy"
    if compression in ("uncompressed",):
        compression = "none"
    tmp = src.with_name(f".{src.name}.tmp-{os.getpid()}")
    off = 0
    # R1 (perf review 2026-11-01): the verify compares the tmp file with the tables just written
    # (kept in memory up to _VERIFY_KEEP_BYTES decoded) instead of decoding ``src`` a second time;
    # above the cap it re-reads ``src`` as before. Same check, same output bytes.
    kept, kept_bytes = [], 0
    try:
        with pq.ParquetWriter(tmp, new_schema, compression=compression) as w:
            for rg in range(pf.metadata.num_row_groups):
                t = pf.read_row_group(rg, columns=keep)
                n = t.num_rows
                if verify and kept is not None:
                    kept_bytes += t.nbytes
                    if kept_bytes <= _VERIFY_KEEP_BYTES:
                        kept.append(t)
                    else:
                        kept = None
                arrays = list(t.columns) + [pa.array(np.asarray(a[off:off + n], dtype=np.int64))
                                            for a in cols.values()]
                # one output row group per input row group (keeps the verify below 1:1)
                w.write_table(pa.Table.from_arrays(arrays, schema=new_schema), row_group_size=max(n, 1))
                off += n
        if off != pf.metadata.num_rows:
            raise RuntimeError(f"wrote {off} rows, expected {pf.metadata.num_rows}")
        if verify:
            out = pq.ParquetFile(tmp)
            if out.metadata.num_rows != pf.metadata.num_rows:
                raise RuntimeError("row count changed while rewriting")
            o = 0
            for rg in range(pf.metadata.num_row_groups):
                a = kept[rg] if kept is not None else pf.read_row_group(rg, columns=keep)
                b = out.read_row_group(rg, columns=keep)
                if not a.equals(b):
                    raise RuntimeError(f"row group {rg}: existing columns changed while rewriting")
                for c, v in cols.items():
                    got = out.read_row_group(rg, columns=[c]).column(0).to_numpy()
                    if not np.array_equal(got, np.asarray(v[o:o + a.num_rows], dtype=np.int64)):
                        raise RuntimeError(f"row group {rg}: column {c} not written as given")
                o += a.num_rows
        os.replace(tmp, src)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"replaced_existing": existing}



def _atomic_write_json(path, payload) -> None:
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def add_next_region_column(next_parquet_path, seq_next_path, place_region_map,
                           check_only: bool = False, verify: bool = True) -> dict:
    """Append ``next_region`` + ``last_region`` (int64, -1 = no region) to ``next_parquet_path``,
    row-aligned with ``seq_next_path`` (refused otherwise: ``RowAlignmentError``). Existing columns
    are copied unchanged (verified), any previous ``next_region``/``last_region`` replaced. Records
    provenance in ``manifest.json`` beside the file (fusion) or ``next_region_provenance.json``
    (single-engine). ``check_only``: coverage report only, nothing written.

    ``place_region_map``: the DataFrame from ``get_place_region_map`` / ``build_place_region_map``
    (``[placeid, region_idx]`` at least), or a path to a cached ``place_region.parquet`` (its
    ``region_map.json`` beside it is then read for ``n_regions`` and sources)."""
    next_parquet_path, seq_next_path = Path(next_parquet_path), Path(seq_next_path)
    if not isinstance(place_region_map, pd.DataFrame):
        p = Path(place_region_map)
        df = _read_cols(p, ["placeid", "region_idx"])
        js = p.with_name(REGION_MAP_JSON)
        if js.is_file():
            meta = json.loads(js.read_text())
            meta.setdefault("cache", {"place_region": str(p), "region_map": str(js)})
            df.attrs["region_meta"] = meta
        place_region_map = df
    rep = compute_next_region(next_parquet_path, seq_next_path, place_region_map)
    if check_only:
        rep["written"] = False
        return rep

    sha_before = _sha256(next_parquet_path)
    info = _rewrite_with_columns(
        next_parquet_path,
        {NEXT_REGION_COL: rep["next_region"], LAST_REGION_COL: rep["last_region"]},
        verify=verify,
    )
    meta = place_region_map.attrs.get("region_meta") or {}
    record = {
        "source": "place_region_map (src/data/inputs/regions.py): target_poi -> region_idx; "
                  "last_region = region of the last non-pad history place",
        "n_regions": rep["n_regions"],
        "rows": rep["rows"],
        "unmapped_rows": rep["unmapped_rows"],
        "last_region_unmapped_rows": rep["last_region_unmapped_rows"],
        "unknown_target_places": rep["unknown_target_places"],
        "n_regions_in_targets": rep["n_regions_in_targets"],
        "no_region_value": NO_REGION,
        "columns": [NEXT_REGION_COL, LAST_REGION_COL],
        "replaced_existing_columns": info["replaced_existing"],
        "place_region_map": meta.get("cache"),
        "place_region_sha256": meta.get("place_region_sha256"),
        "boroughs": meta.get("boroughs"),
        "sources": meta.get("sources"),
        "sequences": {"path": str(seq_next_path), "sha256": _sha256(seq_next_path)},
        "next_sha256_before": sha_before,
        "next_sha256_after": _sha256(next_parquet_path),
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
    }
    # Contract with src/data/folds.py (NEXT_REGION_MAP_JSON): the fold builder reads ``n_regions`` from
    # ``next_region_map.json`` BESIDE next.parquet (``folds.next_region_map_path``). Written here so the
    # label-space size travels with the labels; the full map stays in the ``_regions`` cache.
    region_map_json = Path(next_parquet_path).parent / "next_region_map.json"
    _atomic_write_json(region_map_json, {
        "n_regions": rep["n_regions"],
        "no_region_value": NO_REGION,
        "n_regions_in_targets": rep["n_regions_in_targets"],
        "place_region_sha256": meta.get("place_region_sha256"),
        "next_sha256": record["next_sha256_after"],
        "created_utc": record["created_utc"],
    })
    manifest = next_parquet_path.parent / MANIFEST_JSON
    if manifest.is_file():
        m = json.loads(manifest.read_text())
        m[NEXT_REGION_COL] = record
        _atomic_write_text(manifest, json.dumps(m, indent=2) + "\n")
        rep["provenance"] = str(manifest)
    else:
        side = next_parquet_path.parent / SIDECAR_JSON
        _atomic_write_text(side, json.dumps({NEXT_REGION_COL: record}, indent=2) + "\n")
        rep["provenance"] = str(side)
    rep["written"] = True
    return rep


def find_sequences_for(input_dir) -> Path:
    """``sequences_next.parquet`` of an arm's ``input/`` dir: ``input/temp/`` (fusion, both
    layouts) else ``<input>/../temp/`` (single-engine builders: ``IoPaths.get_seq_next``)."""
    input_dir = Path(input_dir)
    for p in (input_dir / "temp" / "sequences_next.parquet",
              input_dir.parent / "temp" / "sequences_next.parquet"):
        if p.is_file():
            return p
    raise RegionInputError(f"no sequences_next.parquet under {input_dir}/temp or "
                           f"{input_dir.parent}/temp")


__all__ = [
    "build_place_region_map", "get_place_region_map", "resolve_boroughs_source", "load_boroughs",
    "compute_next_region", "add_next_region_column", "find_sequences_for", "region_cache_dir",
    "RegionInputError", "RowAlignmentError", "StaleRegionMapError",
    "NEXT_REGION_COL", "LAST_REGION_COL", "NO_REGION",
]
