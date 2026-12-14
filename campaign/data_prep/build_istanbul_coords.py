"""Istanbul, filtered the way the dissertation's check2hgi graph was (item 2c, author decision of 2026-10-10).

What research/embeddings/check2hgi/preprocess.py (`_load_checkins` + `_assign_regions`, c7f34917) does:
  1. one point per place: groupby('placeid') 'first' geometry, i.e. the first NON-NULL coordinate of the place;
  2. sjoin(places, mahalle boroughs, how='left', predicate='intersects'), then dropna('GEOID'): a place with no
     coordinate at all, or whose point falls outside every mahalle polygon, is dropped;
  3. check-ins at dropped places are dropped.
The dissertation graph (data/massive_steps_istanbul/graph_report.json on gpu-server) has 464,362 check-ins and
29,945 places in 520 regions. This script replicates steps 1-3 on the raw corpus and asserts those counts.

It also writes the same 520 mahalle polygons as a GeoPackage with a GEOID column, because the DGI pipe's
preprocess reads its regions through gpd.read_file(<shapefile>)[['GEOID', 'geometry']] and accepts no CSV.

usage: build_istanbul_coords.py --raw <Istanbul.parquet> --boroughs <boroughs_area.csv> --out-dir <dir>
"""
import argparse
import hashlib
import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely import wkt

ap = argparse.ArgumentParser()
ap.add_argument("--raw", required=True)
ap.add_argument("--boroughs", required=True)
ap.add_argument("--out-dir", required=True)
a = ap.parse_args()
out = Path(a.out_dir); out.mkdir(parents=True, exist_ok=True)


def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 22), b""):
            h.update(c)
    return h.hexdigest()


def counts(df):
    return dict(rows=int(len(df)), places=int(df.placeid.nunique()), users=int(df.userid.nunique()),
                null_coord_rows=int((df.latitude.isna() | df.longitude.isna()).sum()))


raw = pd.read_parquet(a.raw)
bor = pd.read_csv(a.boroughs)
bor["geometry"] = bor["geometry"].apply(wkt.loads)
bor = gpd.GeoDataFrame(bor, geometry="geometry", crs="EPSG:4326")

# step 1: first non-null coordinate per place (pandas groupby 'first' skips nulls)
pl = raw.groupby("placeid").agg(latitude=("latitude", "first"), longitude=("longitude", "first")).reset_index()
pl = pl[pl.latitude.notna() & pl.longitude.notna()]
pl = gpd.GeoDataFrame(pl, geometry=gpd.points_from_xy(pl.longitude, pl.latitude), crs="EPSG:4326")
# step 2: places inside a mahalle polygon
joined = pl.sjoin(bor[["GEOID", "geometry"]], how="left", predicate="intersects").dropna(subset=["GEOID"])
keep = set(joined.placeid)
# step 3: their check-ins
filt = raw[raw.placeid.isin(keep)].reset_index(drop=True)

before, after = counts(raw), counts(filt)
assert after["rows"] == 464362 and after["places"] == 29945, after
assert joined.GEOID.nunique() == 520, joined.GEOID.nunique()
assert after["null_coord_rows"] == 0, after

fp = out / "Istanbul_coords.parquet"
filt.to_parquet(fp, index=False)
gp = out / "istanbul_mahalle.gpkg"
bor[["GEOID", "geometry"]].to_file(gp, driver="GPKG")

rep = dict(raw=a.raw, raw_md5=md5(a.raw), boroughs=a.boroughs, boroughs_md5=md5(a.boroughs),
           before=before, after=after,
           dropped=dict(rows=before["rows"] - after["rows"], places=before["places"] - after["places"],
                        users=before["users"] - after["users"]),
           places_without_any_coordinate=int(raw.placeid.nunique() - len(pl)),
           places_outside_every_mahalle=int(len(pl) - len(keep)),
           regions_hit=int(joined.GEOID.nunique()),
           filtered_parquet=str(fp), filtered_md5=md5(fp), mahalle_gpkg=str(gp), mahalle_gpkg_md5=md5(gp))
(out / "Istanbul_coords.report.json").write_text(json.dumps(rep, indent=1) + "\n")
print(json.dumps(rep, indent=1))
