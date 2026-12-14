# dataset_counts.py -- counting only (row counts + distinct ids), CPU, one state at a time. Reads the B4b input manifests
# of the campaign4 roots, the check-in file each manifest names, and the next.parquet the cells read. No result/prediction file.
import glob, json, sys
import hashlib, os
import pyarrow.parquet as pq
MAC_C4 = "/path/to/campaign_base"
BOX_CK = {"/path/to/data/checkins/": "/path/to/data/checkins/"}
def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""): h.update(b)
    return h.hexdigest()
def boxpath(p, want_sha=None):
    """Mac paths in a Mac-built manifest -> the box copy; a check-in file is accepted only if its sha256 matches the manifest."""
    if os.path.exists(p): q = p
    elif p.startswith(MAC_C4):
        q = "/dados/poimtlnet/mac_archive" + p[len(MAC_C4):]
        if not os.path.exists(q): q = "/dados/poimtlnet" + p[len(MAC_C4):]   # same layout under the box BASE
    else:
        q = next((p.replace(a, b) for a, b in BOX_CK.items() if p.startswith(a)), p)
        if "Istanbul" in p and not os.path.exists(q): q = "/dados/poimtlnet/output_jisa/_data/root/checkins/Istanbul.parquet"
    if want_sha is not None and sha(q) != want_sha: raise SystemExit(f"sha256 mismatch {q}")
    return q

ROOTS = {"alabama": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4", "arizona": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4",
         "istanbul": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4", "florida": "/dados/poimtlnet/output_jisa_dgi_nbr_c4",
         "california": "/dados/poimtlnet/output_jisa_dgi_nbr_c4", "texas": "/dados/poimtlnet/output_jisa_dgi_nbr_c4"}
for st in sys.argv[1:]:
    mans = sorted(glob.glob(f"{ROOTS[st]}/{st}/s*/fusion/courb_dgi_*_time/{st}/input/manifest.json"))
    sig = set()
    for mp in mans:   # every split-seed root must give the same row counts
        m = json.load(open(mp))
        sig.add((m["checkins"]["path"], m["checkins"]["sha256"], m["checkins"]["rows"], m["static_rows"]["rows"],
                 m["next_region"]["n_regions"], m["next_region"]["rows"], m["outputs"]["next"]["rows"]))
    m = json.load(open(mans[0])); ck = boxpath(m["checkins"]["path"], m["checkins"]["sha256"]); nx = boxpath(m["outputs"]["next"]["path"])
    c = pq.read_table(ck, columns=["userid", "placeid"])
    u_ck = len(set(c.column("userid").to_pylist())); p_ck = len(set(c.column("placeid").to_pylist()))
    n = pq.read_table(nx, columns=["userid"]); u_nx = len(set(n.column("userid").to_pylist()))
    print(json.dumps({"state": st, "manifests": len(mans), "distinct_signatures": len(sig), "manifest0": mans[0],
                      "checkins_file_manifest": m["checkins"]["path"], "checkins_file": ck, "checkins_sha256": m["checkins"]["sha256"][:16],
                      "checkins_rows_manifest": m["checkins"]["rows"], "checkins_rows_parquet_meta": pq.ParquetFile(ck).metadata.num_rows,
                      "users_in_checkins": u_ck, "places_in_checkins": p_ck, "places_static_rows": m["static_rows"]["rows"],
                      "category_rows_meta": pq.ParquetFile(boxpath(m["outputs"]["category"]["path"])).metadata.num_rows,
                      "n_regions": m["next_region"]["n_regions"], "n_regions_in_targets": m["next_region"].get("n_regions_in_targets"),
                      "next_file": nx, "next_rows_manifest": m["outputs"]["next"]["rows"], "next_rows_parquet_meta": pq.ParquetFile(nx).metadata.num_rows,
                      "users_with_windows": u_nx}), flush=True)
