"""trivial_region_floor.py -- DRAFT for jisa (2026-12-10). Model-free next-region floors, Acc@10, JISA protocol.

Two floors per base (alabama, arizona, istanbul, florida, california, texas), with no model and no tuning:
  (a) markov1: first-order region Markov. Key = the window's last_region column (region of the window's last
      non-pad history place, written by scripts/jisa/add_next_region.py); value = the 10 most frequent target
      regions after that key in the fold's training rows (Counter.most_common, as in
      scripts/compute_simple_baselines.py::baseline_markov_kstep_region with k=1). A test row whose key is -1 or
      unseen in training gets the fold's global training top-10 (the same fallback).
  (b) top10: the 10 most frequent target regions of the fold's training rows, for every test row.

Protocol (the article's, not MobiWac's): the windows, folds and test rows of the JISA campaign4 cells.
  rows      next.parquet of the base's TABLE below: userid, next_category, next_region, last_region only (the
            vectors are never read); the NaN-next_category drop and the int userid cast of
            data.folds._load_next_ids (the per-fold path the A4q cells take).
  folds     StratifiedGroupKFold(5, shuffle=True, random_state=split_seed) on (mapped next_category, int
            userids): train.py's _create_mtl_folds with --split-seed. NOT freeze_split.py (string userids).
  fit rows  the outer training rows minus the inner-validation block, data.folds.carve_inner_validation(...,
            inner_split_seed=0): the rows the cell's weights saw (--inner-validation --inner-split-seed 0).
            The counts of both floors come from these rows only.
  test rows the outer validation rows whose next_region != -1 (mtlcheck_export: the reg slot drops -1).
  Acc@10    hits / test rows, per fold; also pooled over the 5 folds of a split seed (the reader's top10_raw).
Checks against the closed A4q_siren cells, from predictions_meta.json only (split_seed, partition_hash, rows,
n_regions, train_labels): the partition hash of the 5 validation index arrays, rows == N + reg test rows, the
region map's n_regions, and the set of training region labels of every fold == the cell's train_labels["reg/k"].
No predictions.parquet, no result.json, no metric of any cell is read. Any mismatch refuses (exit 2).

Modes (CPU only; writes nothing in a campaign root):
  python trivial_region_floor.py names   <base>   names, paths and counts; computes no accuracy; writes nothing
  python trivial_region_floor.py compute <base>   the same checks, then the two floors -> OUT_DIR/<base>.json
                                                  (refused if that file exists: one computation per base)
Run with PYTHONPATH=<jisa worktree>/src and the jisa .venv.
"""
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from sklearn.model_selection import StratifiedGroupKFold

from data.folds import _map_categories, carve_inner_validation  # train.py's own label map and inner carve

C4 = "/path/to/campaign_base"
CELLS = f"{C4}/runs_jisa/campaign4/eqw/cells"
CELLS_TX = "/path/to/local_work/box_backup_20261112/runs_jisa/campaign4/eqw/cells"
OUT_DIR = Path(__file__).resolve().parents[1] / "results" / "trivial_region_floor"
N_SPLITS, INNER_SEED, K = 5, 0, 10
Q5F = f"{C4}/output_jisa_q5/fusion/courb_hgi_siren_time"
# base -> (next.parquet, cells dir holding A4q_siren-<state>-p<ss>s<ss>/predictions_meta.json, split seeds)
BASES = {
    "alabama":    (f"{Q5F}/alabama/input/next.parquet",    CELLS,    (2000, 2007, 2001, 2100, 2013, 2003)),
    "arizona":    (f"{Q5F}/arizona/input/next.parquet",    CELLS,    (0, 7, 1, 100, 13, 3)),
    "istanbul":   (f"{Q5F}/istanbul/input/next.parquet",   CELLS,    (0, 7, 1, 100, 13, 3)),
    "florida":    (f"{Q5F}/florida/input/next.parquet",    CELLS,    (2000, 2007, 2001, 2100, 2013, 2003)),
    "california": (f"{Q5F}/california/input/next.parquet", CELLS,    (0, 7, 1, 100)),
    "texas":      (f"{C4}/output_jisa_q5/dgi/texas/input/next.parquet", CELLS_TX, (0, 7)),
}


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def partition_hash(val_indices):
    """src/tracking/mtlcheck_export.py::partition_hash, verbatim."""
    d = hashlib.sha256()
    for i, v in enumerate(val_indices):
        d.update(str(i).encode())
        d.update(np.asarray(v, dtype=np.int64).tobytes())
    return d.hexdigest()[:12]


def load_rows(table):
    cols = pq.read_schema(table).names
    for c in ("userid", "next_category", "next_region", "last_region"):
        if c not in cols:
            raise SystemExit(f"{table}: no '{c}' column -- refused")
    df = pd.read_parquet(table, columns=["userid", "next_category", "next_region", "last_region"], use_threads=False)
    label = _map_categories(df["next_category"])
    keep = ~label.isna()
    y = label[keep].values.astype(np.int64)
    uid = df["userid"].astype(int).values[keep.values]
    reg = df["next_region"].to_numpy()[keep.values].astype(np.int64)
    last = df["last_region"].to_numpy()[keep.values].astype(np.int64)
    n_map = json.load(open(Path(table).parent / "next_region_map.json"))["n_regions"]
    return y, uid, reg, last, int(n_map), int((~keep).sum())


def topk(counter):
    return [r for r, _ in counter.most_common(K)]


def floors(reg, last, fit, test):
    """Hits of (a) markov1 and (b) top10 on the test rows; counts from the fit rows (next_region != -1) only."""
    trans, glob = defaultdict(Counter), Counter()
    for i in fit:
        t = int(reg[i])
        glob[t] += 1
        if last[i] != -1:
            trans[int(last[i])][t] += 1
    g = set(topk(glob))
    cache, hm, hp, fallback = {}, 0, 0, 0
    for i in test:
        t, s = int(reg[i]), int(last[i])
        if s != -1 and s in trans:
            if s not in cache:
                cache[s] = set(topk(trans[s]))
            hm += t in cache[s]
        else:
            fallback += 1
            hm += t in g
        hp += t in g
    return hm, hp, fallback


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("names", "compute") or sys.argv[2] not in BASES:
        raise SystemExit(__doc__)
    mode, base = sys.argv[1], sys.argv[2]
    table, cells, seeds = BASES[base]
    me = md5(__file__)
    out = OUT_DIR / f"{base}.json"
    if mode == "compute" and out.exists():
        raise SystemExit(f"{out} exists: one computation per base -- refused")
    y, uid, reg, last, n_map, dropped = load_rows(table)
    N = len(y)
    print(f"base {base}: table {table}")
    print(f"  script md5 {me}; table md5 {md5(table)}")
    print(f"  rows {N} (NaN next_category dropped: {dropped}); next_region -1 rows {int((reg < 0).sum())}; "
          f"last_region -1 rows {int((last < 0).sum())}; region map n_regions {n_map}")
    bad, per_seed = [], []
    for ss in seeds:
        mp = Path(cells) / f"A4q_siren-{base}-p{ss}s{ss}" / "predictions_meta.json"
        if not mp.exists():
            bad.append(f"s{ss}: no {mp}")
            continue
        meta = json.load(open(mp))
        sgkf = StratifiedGroupKFold(n_splits=N_SPLITS, shuffle=True, random_state=ss)
        splits = list(sgkf.split(np.zeros((N, 0)), y, groups=uid))
        ph = partition_hash([v for _, v in splits])
        folds, n_reg_test = [], 0
        for k, (tr, va) in enumerate(splits):
            fit, _inner = carve_inner_validation(tr, y, uid, inner_split_seed=INNER_SEED)
            fit = fit[reg[fit] != -1]
            test = va[reg[va] != -1]
            n_reg_test += len(test)
            fit_labels = sorted(int(v) for v in np.unique(reg[fit]))
            outer_labels = sorted(int(v) for v in np.unique(reg[tr][reg[tr] != -1]))
            cell_labels = meta["train_labels"].get(f"reg/{k}")
            lab_ok = fit_labels == cell_labels
            if not lab_ok:
                bad.append(f"s{ss} fold {k}: training region labels != the cell's train_labels['reg/{k}'] "
                           f"({len(fit_labels)} vs {len(cell_labels or [])}; outer-train set equal: "
                           f"{outer_labels == cell_labels})")
            folds.append(dict(fold=k, n_train_outer=len(tr), n_fit_reg=len(fit), n_val=len(va), n_test_reg=len(test),
                              n_test_last_region_missing=int((last[test] == -1).sum()),
                              train_labels_match=lab_ok, fit=fit, test=test))
        checks = {
            "partition_hash": (ph, meta["partition_hash"]),
            "rows (N + reg test rows)": (N + n_reg_test, meta["rows"]),
            "n_regions": (n_map, meta["n_regions"]),
            "split_seed": (ss, meta["split_seed"]),
            "inner_validation/seed": ((True, INNER_SEED), (meta["inner_validation"], meta["inner_split_seed"])),
        }
        for name, (mine, cell) in checks.items():
            if mine != cell:
                bad.append(f"s{ss}: {name} {mine} != cell {cell}")
        print(f"  s{ss}: partition_hash {ph} (cell {meta['partition_hash']}); rows {N}+{n_reg_test}={N + n_reg_test} "
              f"(cell {meta['rows']}); train labels == cell in {sum(f['train_labels_match'] for f in folds)}/5 folds")
        for f in folds:
            print(f"      fold {f['fold']}: outer train {f['n_train_outer']}, fit (reg != -1) {f['n_fit_reg']}, "
                  f"val {f['n_val']}, test (reg != -1) {f['n_test_reg']}, test rows with last_region -1 "
                  f"{f['n_test_last_region_missing']}")
        per_seed.append((ss, ph, folds))
    if bad:
        print("CHECK FAILED:\n  " + "\n  ".join(bad))
        raise SystemExit(2)
    print(f"CHECK OK: {len(per_seed)} split seed(s) x {N_SPLITS} folds reproduce the cells' partitions, row counts and "
          f"training region labels")
    if mode == "names":
        print("names mode: no accuracy computed, nothing written")
        return
    res, all_m, all_p = [], [], []
    for ss, ph, folds in per_seed:
        fm, fp, hm_t, hp_t, n_t = [], [], 0, 0, 0
        rows = []
        for f in folds:
            hm, hp, fb = floors(reg, last, f["fit"], f["test"])
            n = len(f["test"])
            fm.append(hm / n); fp.append(hp / n); hm_t += hm; hp_t += hp; n_t += n
            rows.append(dict(fold=f["fold"], n_test=n, n_fit=f["n_fit_reg"], markov1_fallback_rows=fb,
                             markov1_acc10=hm / n, top10_acc10=hp / n))
        all_m += fm; all_p += fp
        res.append(dict(split_seed=ss, partition_hash=ph, folds=rows,
                        markov1_acc10_mean=float(np.mean(fm)), markov1_acc10_sd=float(np.std(fm, ddof=1)),
                        top10_acc10_mean=float(np.mean(fp)), top10_acc10_sd=float(np.std(fp, ddof=1)),
                        markov1_acc10_pooled=hm_t / n_t, top10_acc10_pooled=hp_t / n_t, n_test=n_t))
    doc = dict(base=base, script=str(Path(__file__).name), script_md5=me, table=table, table_md5=md5(table),
               rows=N, n_regions=n_map, k=K, inner_split_seed=INNER_SEED, split_seeds=[s for s, _, _ in per_seed],
               n_test_windows=int(sum(r["n_test"] for r in res)),
               markov1_acc10_mean=float(np.mean(all_m)), markov1_acc10_sd=float(np.std(all_m, ddof=1)),
               top10_acc10_mean=float(np.mean(all_p)), top10_acc10_sd=float(np.std(all_p, ddof=1)),
               sd_note="sd over all split-seed x fold values, ddof=1", per_split_seed=res)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n")
    tmp.rename(out)
    print(f"WROTE {out} (not printed here)")


if __name__ == "__main__":
    main()
