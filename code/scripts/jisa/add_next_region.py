#!/usr/bin/env python
"""Add next-region labels to one arm's ``next.parquet`` (JISA extension).

Appends ``next_region`` (region of the window's target place) and ``last_region`` (region of the
window's last non-pad history place) as int64 columns, -1 where the place has no region, row by
row from the arm's ``sequences_next.parquet``. The existing columns are copied unchanged (verified
before an atomic replace). Region = census tract (TIGER GEOID) in US states, mahalle in Istanbul;
the place -> region map is built from the check-in file + polygons alone (no check2hgi run needed)
and cached under ``$OUTPUT_DIR/_regions/<state>/``. Rule: ``src/data/inputs/regions.py``.

usage:
    add_next_region.py --state S --arm-input <arm input dir> [--check]
                       [--boroughs-csv P] [--data-root D] [--cache-root C] [--rebuild-map]

``--arm-input`` is the dir holding ``next.parquet``: ``<root>/fusion/<preset>/<state>/input`` for a
fusion arm (sequences in ``input/temp/``, provenance -> ``input/manifest.json`` key
``next_region``), ``<root>/<engine>/<state>/input`` for a single-engine arm (sequences in
``<state>/temp/``, provenance -> ``input/next_region_provenance.json``). ``--check`` only reports
coverage (writes nothing, not even the region-map cache).

Exit status: 0 = done (or --check reported); 1 = next.parquet and sequences_next.parquet are not
row-aligned (refused); 2 = a missing file/column, or a stale region-map cache.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
for _p in (_REPO / "src", _REPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from data.inputs.regions import (  # noqa: E402
    RegionInputError,
    RowAlignmentError,
    StaleRegionMapError,
    add_next_region_column,
    find_sequences_for,
    get_place_region_map,
)


def run(state: str, arm_input, check: bool = False, boroughs_csv=None, data_root=None,
        cache_root=None, rebuild_map: bool = False) -> int:
    arm_input = Path(arm_input)
    next_path = arm_input / "next.parquet"
    if not next_path.is_file():
        raise RegionInputError(f"missing file: {next_path}")
    seq_path = find_sequences_for(arm_input)
    prm = get_place_region_map(state, data_root=data_root, boroughs_csv=boroughs_csv,
                               cache_root=cache_root, rebuild=rebuild_map, write=not check)
    meta = prm.attrs.get("region_meta", {})
    print(f"state      : {state}")
    print(f"next       : {next_path}")
    print(f"sequences  : {seq_path}")
    b = meta.get("boroughs") or {}
    print(f"polygons   : {b.get('kind')} {b.get('path')} ({meta.get('n_polygons')} polygons)")
    print(f"places     : {meta.get('n_places')} total, {meta.get('n_places_mapped')} in a region, "
          f"{meta.get('n_places_no_coordinates')} without coordinates, "
          f"{meta.get('n_places_outside_polygons')} outside every polygon, "
          f"{meta.get('n_places_in_several_polygons')} in several (first polygon kept)")
    if meta.get("cache"):
        print(f"region map : {meta['cache'].get('place_region')}")
    rep = add_next_region_column(next_path, seq_path, prm, check_only=check)
    n = rep["rows"]
    print(f"rows       : {n}")
    print(f"mapped     : {rep['mapped']}")
    unknown = rep["unknown_target_places"]
    extra = f"; {unknown} target place(s) absent from the check-in file" if unknown else ""
    print(f"unmapped   : {rep['unmapped_rows']} ({rep['unmapped_pct']:.3f}%){extra}")
    print(f"last_region unmapped: {rep['last_region_unmapped_rows']} "
          f"({(100.0 * rep['last_region_unmapped_rows'] / n) if n else 0.0:.3f}%)")
    print(f"n_regions  : {rep['n_regions']} ({rep['n_regions_in_targets']} occur as a target)")
    if check:
        print("CHECK only: nothing written")
    else:
        print(f"WROTE next_region, last_region -> {next_path}; provenance -> {rep['provenance']}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--state", required=True)
    ap.add_argument("--arm-input", required=True, help="the arm's input dir (holds next.parquet)")
    ap.add_argument("--check", action="store_true", help="report coverage only; write nothing")
    ap.add_argument("--boroughs-csv", default=None,
                    help="region polygons (csv GEOID,geometry WKT | .shp | .geojson); default: "
                         "TIGER tracts (US) / mahalle GeoJSON (Istanbul) under DATA_ROOT")
    ap.add_argument("--data-root", default=None, help="default: $DATA_ROOT (configs.paths)")
    ap.add_argument("--cache-root", default=None, help="default: $OUTPUT_DIR/_regions")
    ap.add_argument("--rebuild-map", action="store_true", help="rebuild the cached region map")
    a = ap.parse_args(argv)
    try:
        return run(a.state, a.arm_input, a.check, a.boroughs_csv, a.data_root, a.cache_root,
                   a.rebuild_map)
    except RowAlignmentError as e:
        print(f"REFUSED (not row-aligned): {e}", file=sys.stderr)
        return 1
    except (RegionInputError, StaleRegionMapError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
