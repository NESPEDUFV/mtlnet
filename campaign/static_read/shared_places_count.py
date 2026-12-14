"""shared_places_count.py -- report-only (jisa 2026-11-14 ~09:40 UTC). For every (state, family) line of the given scope files,
count place identifiers in the static cells the static read used (<G>/<family>__static/<arm>-<state>-p*s*/predictions.parquet).

Reads ONE column of each predictions.parquet: `userid` (in the static cells userid := placeid). pq.read_table(columns=["userid"])
loads no other column: no y_true, no y_pred, no probabilities, no metric. result.json is never opened.

Per line it prints (TSV): state, family, P (pairs), n_cells, n_shared (places present in EVERY cell of the family at that state,
both arms, all pairs = the index compare._align intersects over), n_union (places in at least one cell), rows per cell min/max,
arms_same_places (per pair, the two arms hold the same place set: yes/no).

Usage: python shared_places_count.py <static roots dir> <out.tsv> <scope file> [<scope file> ...]
"""
import re
import sys
from pathlib import Path

import pyarrow.parquet as pq

G, out, scopes = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
rows = ["state\tfamily\tP\tn_cells\tn_shared\tn_union\trows_per_cell_min\trows_per_cell_max\tarms_same_places\tscope"]
seen = set()
for sc in scopes:
    for line in Path(sc).read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        state, fam = line.split()
        if (state, fam) in seen:
            continue
        seen.add((state, fam))
        cells = sorted(c for c in (G / f"{fam}__static").iterdir() if re.fullmatch(rf"[A-Za-z0-9_]+-{state}-p\d+s\d+", c.name))
        sets, nrows, by_pair = {}, [], {}
        for c in cells:
            col = pq.read_table(c / "predictions.parquet", columns=["userid"]).column("userid").to_numpy()
            s = set(col.tolist())
            sets[c.name] = s
            nrows.append(len(col))
            by_pair.setdefault(c.name.split("-")[-1], []).append(s)
        if not sets:
            rows.append(f"{state}\t{fam}\t0\t0\t\t\t\t\tNO CELLS\t{Path(sc).name}")
            continue
        shared = set.intersection(*sets.values())
        union = set.union(*sets.values())
        same = all(len(v) == 2 and v[0] == v[1] for v in by_pair.values())
        rows.append(f"{state}\t{fam}\t{len(by_pair)}\t{len(cells)}\t{len(shared)}\t{len(union)}\t{min(nrows)}\t{max(nrows)}\t"
                    f"{'yes' if same else 'no'}\t{Path(sc).name}")
out.write_text("\n".join(rows) + "\n")
print(f"{len(rows) - 1} lines -> {out}")
