"""build_static_roots_tx_p4.py -- DRAFT for jisa (2026-11-17). build_static_roots_tx_p3.py (35996005) for the TEXAS P=4 static
read (the 8 families the ladder closed at P=4), sealed mode only, with these changes and nothing else:
  (a4) Texas lines only (any other state = REFUSED);
  (b4) the study of the sequential read is <family> (the sealed P=4 read). The book also holds Texas reads of these families
       under <family>__descriptive_p3 (and __descriptive_p2 for main/fe); those are ignored here. No Texas read under
       <family> = REFUSED. NEW guard: a Texas read already under <family>__static (the study of this static read) = REFUSED
       (one read per family, checked in the book before any root is built);
  (c4) the pairs must be exactly [0,0], [1,1], [7,7], [100,100] (8 cells, 2 arms) and the ladder stamp checks of step 3 apply
       (margem == 1.0, execucoes == those 4 pairs = ladder stamped at P=4); the stamp is linked.
The roots go to a separate parent (the wrapper passes output_jisa/_static_families_tx_p4); the P=3 roots are not touched.
P=3 docstring follows.

build_static_roots_tx_p3.py -- DRAFT for jisa (2026-11-14). build_static_roots.py (171384bd) for the TEXAS P=3 static read,
with three changes and nothing else:
  (a) Texas lines only (any other state = REFUSED);
  (b) the study of the sequential read is taken from the book, not fixed: exactly ONE of <family> (the ladder closed the
      family at P=3 -> sealed read) or <family>__descriptive_p3 (open/capped -> descriptive read) must hold Texas entries;
      none or both = REFUSED. (<family>__descriptive_p2 is never used here.)
  (c) sealed -> the ladder-stamp checks of step 3 apply as for the other states (margem == 1.0, execucoes == the book
      pairs) and the stamp is linked; descriptive_p3 -> no stamp, and the pairs must be exactly [0,0], [1,1], [7,7].
The roots go to a separate parent (the wrapper passes output_jisa/_static_families_tx_p3), so the P=2 static roots, which
mix all states, are not touched. Original docstring follows.

build_static_roots.py -- DRAFT for jisa (2026-11-13). ON THE BOX. Builds the run roots of the STATIC-task read
(category classification) and runs the structure-only checks. Reads no outcome: from each static cell it reads ONLY the
sidecar keys `arm`, `state`, `split_seed`, `model_seed`, `science_fingerprint`, `lineage.perfold_input.folds[].category.file`;
from the book only (fingerprint, state, study); from each ladder stamp only `margem` and `execucoes`; from the input tables
only the `placeid` column. Never result.json fields, never predictions.parquet.

For each (state, family) line of the scope file:
  1. study of the sealed sequential read = <family> (Texas: <family>__descriptive_p2); its fingerprints are read from the book
     (mtlcheck_compare/mtlcheck/studies/READ_LEDGER.json). None -> REFUSED (that family was never read at that state).
  2. the static cells of the family's two arms whose science_fingerprint is in that set (train.py writes ONE fingerprint per
     run, shared by cells/ and static/: the static cell of a run the sealed read used carries exactly that fingerprint).
     Every book fingerprint must match >= 1 static cell; a fingerprint matched by two copies (box + Mac stage) is accepted only
     when the three files are byte-identical (sha256). Both arms must hold the same set of pairs, |cells| = |fingerprints|.
  3. (not Texas) the ladder stamp ladder_<state>.json of the SEQUENTIAL family root (campaign4/eqw/families/<family> or
     output_jisa/_g4_c4_families/<family>; if both hold one they must be byte-identical): margem == 1.0 (= delta_static) and
     set(execucoes) == the pairs found in 2 (cross-check of the book against the ladder). The stamp is symlinked into the
     static root, where gates.assert_ladder (confirmatory, sd_source = "self") requires it.
  4. row order: for every pair and fold, the category.parquet each arm read (its sidecar lineage) has the SAME placeid
     sequence in both arms -- compare._align pairs on (fold, userid := placeid, window_id := row position). Mac paths in a
     Mac-built sidecar are resolved on the box (mac_archive, then BASE), following symlinks to Mac paths. Where a table
     exists nowhere (jisa 2026-11-13 ~23:00 UTC), that fold is left to the reader's _assert_paired_windows (same key set
     in both arms, else refused before any number) and the line says so; the OK line counts checked / left tables.
  5. builds <out>/<family>__static/<cell>/{result.json,predictions.parquet,predictions_meta.json} as symlinks to the chosen
     static cell (link_family_roots' layout) and <out>/<family>__static/ladder_<state>.json -> the stamp of 3. The root name
     is the book study of the static read (cli uses Path(run_root).name). Re-running is idempotent; a link pointing elsewhere
     is REFUSED.
Prints one line per (state, family), no number other than counts and pairs. Exit 2 on the first refusal (nothing built for
that line; earlier lines stay built).

Usage: python build_static_roots.py <scope file> <out dir> <static src dir> [<static src dir> ...]
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

BASE = "/dados/poimtlnet"
BOOK = Path(f"{BASE}/mtlcheck_compare/mtlcheck/studies/READ_LEDGER.json")
SEQ_ROOTS = [Path(f"{BASE}/runs_jisa/campaign4/eqw/families"), Path(f"{BASE}/output_jisa/_g4_c4_families")]
MAC_C4 = "/path/to/campaign_base"
DELTA_STATIC = 1.0
FILES = ("result.json", "predictions.parquet", "predictions_meta.json")


def refuse(msg):
    print(f"REFUSED: {msg}", flush=True)
    sys.exit(2)


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def _walk(q, depth):
    """Follow q component by component; a symlink whose target is a Mac path (archive_to_box kept links as links) is
    re-resolved through resolve(). None when some component does not exist."""
    parts = Path(q).parts
    cur = Path(parts[0])
    for i, part in enumerate(parts[1:], 1):
        cur = cur / part
        if cur.is_symlink():
            t = os.readlink(cur)
            full = str(Path(t if os.path.isabs(t) else cur.parent / t, *parts[i + 1:]))
            return resolve(full, depth + 1)
        if not os.path.lexists(cur):
            return None
    return str(cur) if cur.exists() else None


def resolve(p, depth=0):
    """The box path of a table named in a sidecar, or None when it exists nowhere. A Mac path is tried under
    mac_archive, then under BASE (same layout), following symlinks to Mac paths the same way (depth <= 8)."""
    if depth > 8:
        return None
    if Path(p).exists():
        return p
    if p.startswith(MAC_C4):
        for pre in (f"{BASE}/mac_archive", BASE):
            r = _walk(pre + p[len(MAC_C4):], depth)
            if r:
                return r
        return None
    return _walk(p, depth)


def root_label(p):
    """The table's root up to its split-seed component s<ss> (e.g. 'output_jisa_hgiseq_c4/alabama/s2000'), relative to the
    Mac c4base or the box BASE when it starts there, else the absolute prefix (a cell built on another machine)."""
    rel = p[len(MAC_C4) + 1:] if p.startswith(MAC_C4) else p[len(BASE) + 1:] if p.startswith(BASE) else p
    head = rel.split("/")
    cut = next((i for i, c in enumerate(head) if re.fullmatch(r"s\d+", c)), None)
    return "/".join(head[:cut + 1] if cut is not None else head[:4])


def seq_recipe(family, state, arm, pair):
    """The sidecar `recipe` of the SEQUENTIAL cell (arm, state, pair) in the family root the sealed read used: names the
    run (e.g. campaign3_eqw vs the campaign4_eqw re-run, which share the science fingerprint). One value or REFUSED."""
    name = f"{arm}-{state}-p{pair[0]}s{pair[1]}"
    rs = {json.loads((r / family / name / "predictions_meta.json").read_text()).get("recipe")
          for r in SEQ_ROOTS if (r / family / name / "predictions_meta.json").is_file()}
    if len(rs) != 1:
        refuse(f"{state} {family}: sequential cell {name} gives recipes {sorted(map(str, rs))} in the family roots")
    return rs.pop()


def arms_of(family):
    m = re.match(r"^jisa_f[def]_(?:main|ctrl|asym|abl)_(.+)_vs_(.+)$", family)
    if not m:
        refuse(f"family name {family} not understood")
    return m.group(2), m.group(1)   # (arm_a = reference, arm_b = under test), as in the analysis files


def meta_keys(cell):
    m = json.loads((cell / "predictions_meta.json").read_text())
    pf = (m.get("lineage") or {}).get("perfold_input") or {}
    return {"arm": m.get("arm"), "state": m.get("state"), "pair": (int(m["split_seed"]), int(m["model_seed"])),
            "fp": m.get("science_fingerprint"), "recipe": m.get("recipe"),
            "cat_files": [f["category"]["file"] for f in sorted(pf.get("folds", []), key=lambda f: f["fold"])]}


scope_file, out, *srcs = sys.argv[1:]
out = Path(out)
book = json.loads(BOOK.read_text())["reads"]
index = {}   # fingerprint -> [cell dirs]
for src in srcs:
    for cell in sorted(Path(src).iterdir()):
        # canonical cell names only: a copy set aside (e.g. <cell>.DUPLICATE_box_20261113, same recipe -> same fingerprint)
        # or a .foldckpt dir is never a candidate
        if not re.match(r"^[A-Za-z0-9_]+-[a-z]+-p\d+s\d+$", cell.name):
            continue
        if cell.is_dir() and all((cell / f).is_file() for f in FILES):
            k = meta_keys(cell)
            index.setdefault(k["fp"], []).append((cell, k))

for line in Path(scope_file).read_text().splitlines():
    if not line.strip() or line.startswith("#"):
        continue
    state, family = line.split()
    arm_a, arm_b = arms_of(family)
    if state != "texas":   # (a4)
        refuse(f"{state} {family}: this builder takes Texas P=4 lines only")
    if not any(r["study"] == family and r["state"] == state for r in book):   # (b4)
        refuse(f"{state} {family}: the book holds no Texas read under {family!r} (the sealed P=4 sequential read)")
    if any(r["study"] == family + "__static" and r["state"] == state for r in book):   # (b4) new guard
        refuse(f"{state} {family}: the book already holds a Texas read under {family + '__static'!r} (read once)")
    study = family
    sealed = True
    fps = {r["fingerprint"] for r in book if r["study"] == study and r["state"] == state}
    if not fps:
        refuse(f"{state} {family}: the book holds no read under study {study!r}")
    chosen = []
    for fp in sorted(fps):
        cands = [(c, k) for c, k in index.get(fp, []) if k["state"] == state and k["arm"] in (arm_a, arm_b)]
        if not cands:
            refuse(f"{state} {family}: no static cell carries book fingerprint {fp[:12]}")
        if len({tuple(sha(c / f) for f in FILES) for c, _ in cands}) != 1:
            # jisa 2026-11-14 (ablation pass): one fingerprint, two RUNS -- campaign3 and the campaign4 re-run share the recipe
            # identity. Keep the static half of the run the sealed sequential read used: same arm and pair, and the sidecar
            # `recipe` of the sequential cell in the family root. Exactly one distinct copy must remain, else REFUSED.
            if len({(k["arm"], k["pair"]) for _, k in cands}) != 1:
                refuse(f"{state} {family}: fingerprint {fp[:12]} matches static cells of different arms/pairs")
            arm, pair = cands[0][1]["arm"], cands[0][1]["pair"]
            want = seq_recipe(family, state, arm, pair)
            cands = [(c, k) for c, k in cands if k["recipe"] == want]
            if not cands or len({tuple(sha(c / f) for f in FILES) for c, _ in cands}) != 1:
                refuse(f"{state} {family}: fingerprint {fp[:12]}: no single static copy with recipe {want!r} (the sequential "
                       f"cell's) among the differing copies")
            print(f"   {arm} pair {list(pair)}: fingerprint {fp[:12]} has differing static copies (two runs); kept the one "
                  f"with recipe {want!r}, as the sequential cell the sealed read used", flush=True)
        c0, k0 = cands[0]
        # jisa 2026-11-14: UNIFORM run check -- every chosen static cell must come from the run the sealed sequential read
        # used (same sidecar `recipe` as the sequential cell at that arm and pair), also when only one copy is in view
        want0 = seq_recipe(family, state, k0["arm"], k0["pair"])
        if k0["recipe"] != want0:
            refuse(f"{state} {family}: {k0['arm']} pair {list(k0['pair'])}: static copy {c0} has recipe {k0['recipe']!r}, "
                   f"the sequential cell the sealed read used has {want0!r}")
        chosen.append(cands[0])
    pairs = {arm: sorted(k["pair"] for _, k in chosen if k["arm"] == arm) for arm in (arm_a, arm_b)}
    if pairs[arm_a] != pairs[arm_b] or len(chosen) != 2 * len(pairs[arm_a]) or len(set(pairs[arm_a])) != len(pairs[arm_a]):
        refuse(f"{state} {family}: arms hold different/duplicated pairs {pairs} for {len(fps)} book fingerprints")
    P = pairs[arm_a]
    stamp = None
    if [tuple(p) for p in P] != [(0, 0), (1, 1), (7, 7), (100, 100)]:   # (c4)
        refuse(f"{state} {family}: sealed P=4 read with pairs {[list(p) for p in P]}, not [0,0], [1,1], [7,7], [100,100]")
    if sealed:   # (c) as for the other states
        st = [r / family / f"ladder_{state}.json" for r in SEQ_ROOTS if (r / family / f"ladder_{state}.json").is_file()]
        if not st:
            refuse(f"{state} {family}: no ladder_{state}.json in any sequential family root")
        if len({sha(p) for p in st}) != 1:
            refuse(f"{state} {family}: two different ladder_{state}.json stamps {st}")
        lad = json.loads(st[0].read_text())
        if abs(float(lad["margem"]) - DELTA_STATIC) > 1e-12:
            refuse(f"{state} {family}: ladder margem {lad['margem']} != delta_static {DELTA_STATIC}")
        if {tuple(x) for x in lad["execucoes"]} != set(P):
            refuse(f"{state} {family}: ladder executions {lad['execucoes']} != book pairs {P}")
        stamp = st[0]
    checked, left, gone = 0, 0, set()
    for p in P:   # row order of the static table, per pair and fold, between the two arms
        ka = next(k for _, k in chosen if k["arm"] == arm_a and k["pair"] == p)
        kb = next(k for _, k in chosen if k["arm"] == arm_b and k["pair"] == p)
        for k in (ka, kb):   # jisa 2026-11-14 (ablation pass): a non-perfold arm (A5, Q5 preset) names no per-fold table
            if not k["cat_files"] and k["arm"].startswith("A5_"):
                k["cat_files"] = [None] * 5
                gone.add(f"{k['arm']}: sidecar names no per-fold table (non-perfold arm)")
        if len(ka["cat_files"]) != 5 or len(kb["cat_files"]) != 5:
            refuse(f"{state} {family} pair {p}: a sidecar does not name 5 per-fold category tables")
        for fa, fb in zip(ka["cat_files"], kb["cat_files"]):
            ra = resolve(fa) if fa else None
            rb = resolve(fb) if fb else None
            if ra is None or rb is None:
                # jisa 2026-11-13 ~23:00 UTC: where a table exists nowhere, the reader's _assert_paired_windows (same
                # (fold, placeid, row position) key set in both arms, else refused before any number) is the check
                left += 1
                gone |= {root_label(f) for f, r in ((fa, ra), (fb, rb)) if r is None and f}
                continue
            ia = pq.read_table(ra, columns=["placeid"]).column("placeid").to_numpy()
            ib = pq.read_table(rb, columns=["placeid"]).column("placeid").to_numpy()
            if not np.array_equal(ia.astype(str), ib.astype(str)):
                refuse(f"{state} {family} pair {p}: placeid order differs between {fa} and {fb}")
            checked += 1
    root = out / f"{family}__static"
    for cell, _ in chosen:
        dst = root / cell.name
        dst.mkdir(parents=True, exist_ok=True)
        for f in FILES:
            link = dst / f
            if link.is_symlink() or link.exists():
                if link.resolve() != (cell / f).resolve():
                    refuse(f"{link} already points to {link.resolve()}, not {cell / f}")
            else:
                link.symlink_to(cell / f)
    if stamp is not None:
        link = root / f"ladder_{state}.json"
        if link.is_symlink() or link.exists():
            if link.resolve() != stamp.resolve():
                refuse(f"{link} already points to {link.resolve()}, not {stamp}")
        else:
            link.symlink_to(stamp)
    print(f"OK {state} {family}: {len(chosen)} static cells = {len(fps)} book fingerprints of study {study!r}; "
          f"pairs {[list(p) for p in P]}; placeid order checked equal in {checked} of {5 * len(P)} fold tables, "
          f"left to the reader in {left}; ladder {'n/a (Texas, descriptive)' if stamp is None else stamp}", flush=True)
    if left:
        print(f"   row order: input table gone ({', '.join(sorted(gone))}), enforced in the read by _assert_paired_windows",
              flush=True)
