"""inner_validation_cls.py -- report-only (jisa 2026-11-14). INNER selection values of the static cells (category
classification), for the arms given, over the static roots the static read used (<G>/<family>__static/<arm>-<state>-p*s*).

Per cell it reads two JSON files and keeps only these keys:
  predictions_meta.json : inner_validation, selection_stream          (sidecar; sealed-cell check)
  result.json           : folds[i].fold, folds[i].eval_stream,
                          folds[i].selection.{value, metric, epoch, lane, selector_name, stream, joint_best.cat_f1}
result.json (ingred src/tracking/mtlcheck_export.py write_cell) holds no outer-fold metric: schema/ids/hashes, `folds`
(rows, selection, eval_stream) and result_extra {task, model_name, n_regions, task_set, checkpoint_selector}. Under
--inner-validation, selection.value is the INNER macro-F1 of the category head at the selected epoch (stream inner_val).
No predictions.parquet, no y_true, no book.

One TSV line per (state, arm, pair, fold). A cell present in several family roots is read once; its copies must resolve to
the same result.json (realpath), else the line says CONFLICT. Prints counts only.

Usage: python inner_validation_cls.py <static roots dir> <out.tsv> <arm> [<arm> ...]
"""
import json
import os
import re
import sys
from pathlib import Path

G, out, arms = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
pat = re.compile(rf"({'|'.join(map(re.escape, arms))})-([a-z]+)-p(\d+)s(\d+)")
cells = {}
for fam in sorted(G.glob("*__static")):
    for c in sorted(fam.iterdir()):
        m = pat.fullmatch(c.name)
        if m:
            cells.setdefault(c.name, (m, []))[1].append(c)
hdr = ["state", "arm", "pair", "fold", "value", "metric", "epoch", "lane", "selector_name", "stream", "eval_stream",
       "value_eq_joint_cat_f1", "sidecar_inner_validation", "sidecar_selection_stream", "n_family_roots", "check"]
rows = ["\t".join(hdr)]
n_cells = 0
for name in sorted(cells):
    m, copies = cells[name]
    arm, state, pair = m.group(1), m.group(2), int(m.group(3))
    real = {os.path.realpath(c / "result.json") for c in copies}
    check = "ok" if len(real) == 1 else f"CONFLICT({len(real)} distinct result.json)"
    c = copies[0]
    meta = json.loads((c / "predictions_meta.json").read_text())
    folds = json.loads((c / "result.json").read_text())["folds"]
    n_cells += 1
    for fo in sorted(folds, key=lambda f: f["fold"]):
        s = fo.get("selection")
        if s is None:
            rows.append("\t".join(map(str, [state, arm, pair, fo["fold"]] + [""] * 10 + [len(copies), "NO selection FIELD"])))
            continue
        jb = (s.get("joint_best") or {}).get("cat_f1")
        rows.append("\t".join(map(str, [
            state, arm, pair, fo["fold"], s.get("value"), s.get("metric"), s.get("epoch"), s.get("lane"),
            s.get("selector_name"), s.get("stream"), fo.get("eval_stream"),
            "" if jb is None else ("yes" if jb == s.get("value") else "no"),
            meta.get("inner_validation"), meta.get("selection_stream"), len(copies), check])))
out.write_text("\n".join(rows) + "\n")
print(f"{n_cells} cells, {len(rows) - 1} fold lines -> {out}")
