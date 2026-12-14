"""nbr_leak_guard.py -- structural leak guard (a) for the A4qb (hgi_seq_nbr) fold builds (author 2026-11-02, via jisa).

For every fold build k of a root, the node features HGI trains on (``temp/poi_features_nbr.pt``) must not depend on the
category of any fold-k test POI (the mask). Proof by invariance: recompute the neighbour-category matrix from the build's
own ``edges.csv`` / ``pois.csv`` / mask with the masked POIs' categories (i) permuted (two seeds) and (ii) set to one
constant class, and require each result to be byte-equal to the built matrix (and the unperturbed recomputation too).
Because the masked labels never enter X, nothing of them can reach any node through the GCN (no 2-hop return). Own-row
check: for a sample of unmasked POIs, changing ONLY that POI's own category leaves its own row unchanged (self excluded).

usage: nbr_leak_guard.py <root> <state> [--folds 5] [--own-rows 200]  -> JSON on stdout; exit 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "research"), str(REPO / "src")]
from embeddings.hgi.nbr_features import NBR_FEATURES_FILE, load_mask_placeids, neighbour_label_features  # noqa: E402


def check_build(state_dir: Path, mask_file: Path, own_rows: int = 200, seed: int = 0) -> dict:
    temp = state_dir / "temp"
    pois = pd.read_csv(temp / "pois.csv", usecols=["placeid", "category"], dtype={"placeid": str})
    labels = pois["category"].to_numpy(dtype=np.int64)
    edges = pd.read_csv(temp / "edges.csv", usecols=["source", "target"])
    ei = edges[["source", "target"]].to_numpy(dtype=np.int64).T
    saved = torch.load(temp / NBR_FEATURES_FILE, weights_only=False)
    X = saved["embeddings"].numpy()
    meta = saved.get("meta", {})
    if list(saved["placeids"]) != pois["placeid"].tolist():
        return {"ok": False, "why": "the .pt placeid order differs from pois.csv"}
    wanted = load_mask_placeids(mask_file)
    mask = pois["placeid"].isin(wanted).to_numpy()
    C, mode = X.shape[1], meta.get("mask_mode", "exclude")
    f = lambda lab: neighbour_label_features(ei, lab, n_classes=C, mask=mask, mask_mode=mode)
    res = {"n_pois": int(len(labels)), "n_masked": int(mask.sum()), "n_classes": int(C), "mask_mode": mode}
    res["recompute_equal"] = bool(f(labels).tobytes() == X.tobytes())
    rng = np.random.default_rng(seed)
    idx = np.flatnonzero(mask)
    perms = []
    for s in (1, 2):
        lab = labels.copy(); lab[idx] = np.random.default_rng(s).permutation(labels[idx]) if len(idx) else lab[idx]
        perms.append(bool(f(lab).tobytes() == X.tobytes()))
    lab = labels.copy(); lab[idx] = (labels[idx] + 1) % C if len(idx) else lab[idx]   # every masked label changed
    const = labels.copy(); const[idx] = 0
    res["masked_labels_permuted_equal"] = perms
    res["masked_labels_shifted_equal"] = bool(f(lab).tobytes() == X.tobytes())
    res["masked_labels_constant_equal"] = bool(f(const).tobytes() == X.tobytes())
    unm = np.flatnonzero(~mask)
    sample = rng.choice(unm, size=min(own_rows, len(unm)), replace=False) if len(unm) else []
    own_bad = 0
    for i in sample:
        lab = labels.copy(); lab[i] = (labels[i] + 1) % C
        own_bad += int(not np.array_equal(f(lab)[i], X[i]))
    res["own_row_checked"], res["own_row_changed"] = int(len(sample)), own_bad
    res["ok"] = bool(res["recompute_equal"] and all(perms) and res["masked_labels_shifted_equal"]
                     and res["masked_labels_constant_equal"] and own_bad == 0)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root"); ap.add_argument("state")
    ap.add_argument("--folds", type=int, default=5); ap.add_argument("--own-rows", type=int, default=200)
    a = ap.parse_args(argv)
    root, st, out, ok = Path(a.root), a.state.lower(), {}, True
    for k in range(a.folds):
        spec = json.loads((root / "builds" / f"fold{k}" / "build_spec.json").read_text())
        r = check_build(root / "builds" / f"fold{k}" / "hgi" / st, Path(spec["mask"]), own_rows=a.own_rows)
        out[str(k)] = r; ok = ok and r["ok"]
    print(json.dumps({"root": str(root), "state": st, "ok": ok, "folds": out}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
