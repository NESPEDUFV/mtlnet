#!/usr/bin/env python3
"""campaign_v5 = campaign4 (jisa 2026-10-23, author option 1: SINGLE SOURCE). Prepared, NOT armed. Differences from v4:
root runs_jisa/campaign4/<regime>/ (campaign3 stays sealed and intact); code jisa_wt_corr (manifest 243); recipes final_c
(+ final_c_ctx); every cell reads ONE table for both tasks (no --static-input-dir / --static-extra-dir; guard
static_input=engine + static_extra=none on every cell); arms B0b (DGI-nbr of the cell's split seed, read PER FOLD via
--perfold-input-dir; IST courb_dgi), A4n_<loc>/A1n/A2n_<loc>/A3n (hgin presets), A5_<loc> (Q5, as campaign3; its campaign3
cells are adopted only after an identity check); build jobs reduced to the per-fold DGI-nbr roots (build_pf_root.sh).
Cell tags c4_<regime>_..., --recipe/--study campaign4_<regime>.

JISA campaign driver v4 (DRAFT, 2026-10-10; NOT armed): the FINAL 3-task campaign (phase 2, PLAN_FASE2.md).

v4 over v3: 3 tasks (--task-set legacy_category_next_region --region-head next_gru --checkpoint-selector geom3,
MTL_TRAIN_DIAGNOSTICS=1 MTL_GRAD_DIAG_EVERY=50), root runs_jisa/campaign3/<regime>/, phase-2 arms (A1n/A2n_*/A3n/A4n_*
on the HGI-nolabel root output_jisa_hgin; A1b on output_jisa_nbr/s<split_seed>, i.e. the root depends on the pair;
Istanbul single-engine arms through the single-source preset courb_hgi), families READ from recipes/jisa/phase2/*.toml
([family].tests; Space2Vec variants skipped: no such arm), pair base READ from the recipes ([design].pair_base, all
recipes must agree), the ladder called with --task cat --task reg in ONE call (next rung = union of both tasks;
a family closes when both say none), the [recipe] guard adds tasks=3( / selector=geom3 / n_regions=<state>, and the
input guard adds the next_region column (and the map's n_regions) to the per-arm signature.

(v3 docstring follows)
JISA campaign driver (DRAFT, 2026-10-09; not armed). Runs the E1/E2a prediction cells on gpu-server, rung by rung.

Parameters that only the author and the ladder can fix are REQUIRED and have no default:
  --regime {eqw,nash}   recipe + [recipe] guard exactly as in the AL pilot (Q6 v6 eqw / Q6 v7 nash);
  --delta <pp>          the margin stamped by the ladder chain (PLAN §7); passed to scripts/jisa/ladder.py.

Layout (one regime per root, per MACHINE_RULES "the export root must include the regime"):
  runs_jisa/campaign/<regime>/cells/              every cell, real dirs   (--export-predictions)
  runs_jisa/campaign/<regime>/static/             static-task export      (--export-static-dir)
  runs_jisa/campaign/<regime>/families/<family>/  one root per ladder family: real cell dirs whose FILES are
                                                  symlinks into cells/ (ladder.py refuses a root holding any arm
                                                  other than its two; it does not follow symlinked DIRECTORIES)
  runs_jisa/campaign/<regime>/plan_rung<k>.json   the cells of rung k (written before the rung starts)

Cells: 10 arms x 6 sets; Arizona and Istanbul have no *_sphere arm (Sphere2Vec not fused there, EMBEDDING_RULES),
i.e. 7 arms each. Executions follow the ladder (ESCADA = 2, 3, 4, 6 executions in the order of pilot.sementes:
(0,0) (7,7) (1,1) (100,100) (13,13) (3,3)); after each rung, ladder.py runs per state x family and its "next rung"
decides which executions each (state, arm) still needs (union over the arm's live families).
  Alabama uses pair base 1000 (jisa, option (i)): executions (1000,1000) (1007,1007) (1001,1001) (1100,1100) ...,
    because the pilot's (0,0),(7,7) inner values were read in the eqw-vs-nash diagnostic. ladder.py is called with
    --pair-base 1000 for Alabama (flag added on jisa's branch; the stamp records the pairs in `execucoes`).

Scheduling: 2 concurrent cells; prefer one large-state + one small-state cell; NEVER two California/Texas 192-D
cells at once, and never two cells of the same (state, arm) (they share an input dir that folds.py rewrites). OMP_NUM_THREADS is fixed (default 16 = 32 cores / 2) and identical for every cell. Order: AL, AZ,
IST, then FL, CA, TX. A cell with rc != 0 stops its (state, arm) and every family that contains it; other cells go
on. A CUDA/driver error stops everything. Per-epoch time in the ledger (dt/d_epoch over 2 s samples); --profile on
the first Florida cell only. Blindness as in the pilot: the ledger gets rc, wall, recipe line, epoch time and
folds[].selection.value only; the outer fold (predictions.parquet) is never opened.

usage: campaign.py --regime eqw --delta 0.6 [--dry-run] [--max-rungs N] [--omp 16]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# campaign4 lanes (jisa 2026-10-23: whole states per machine): C4_LANE=box (default; FL/CA/TX) or mac (AL/AZ/IST, MPS, one cell at
# a time). C4_BASE re-roots every /dados/poimtlnet path (the Mac keeps mirrors with the same relative names); C4_JW / C4_PY /
# C4_DATA_US point at the Mac worktree / venv / data; C4_RAM_HEADROOM sets MTL_RAM_HEADROOM_GB in every cell (guard only).
LANE = os.environ.get("C4_LANE", "box")
BASE = os.environ.get("C4_BASE", "/dados/poimtlnet")
LANE_STATES = {"box": ["florida", "california", "texas"], "mac": ["alabama", "arizona", "istanbul"]}
JW = Path(os.environ.get("C4_JW", f"{BASE}/jisa_wt_corr"))   # campaign4: manifest 243 (jisa 2026-10-23)
PY = Path(os.environ.get("C4_PY", str(Path.home() / "PoiMtlNet/.venv/bin/python")))
SCR = Path(__file__).resolve().parent
LEDGER = Path(f"{BASE}/output_jisa/_logs/LEDGER.txt")
LOGS = LEDGER.parent
RUNS = Path(f"{BASE}/runs_jisa")
Q5 = f"{BASE}/output_jisa_q5"            # symlink root: <engine>/<state> and fusion/<preset>/<state>
Q5W = f"{BASE}/output_jisa_q5_dgi192"    # B0w inputs (dgi trained at dim 192)
DATA_US = os.environ.get("C4_DATA_US", "/path/to/data")
DATA_IST = f"{BASE}/output_jisa/_data/root"   # filtered Istanbul corpus (464,362 rows)
HGIN = f"{BASE}/output_jisa_hgin"             # HGI-nolabel root (Q10) + its fusion presets
NBR = f"{BASE}/output_jisa_nbr"               # HGI-nbr roots, one per split seed: NBR/s<ss> (Q11)
DNBR = f"{BASE}/output_jisa_dgi_nbr"          # DGI-nbr roots per split seed: DNBR/s<ss> (Q20)
CTX = f"{BASE}/output_jisa_ctx"               # ctx blocks per split seed: CTX/s<ss>/ctx/<state> (Q22)
HX = f"{BASE}/output_jisa_hgix"               # HGI-ctx roots per split seed: HX/s<ss> (Q22)
RECIPES = JW / "recipes" / "jisa" / "final_d"   # author "A limpa" 2026-10-24 (jisa): final_d supersedes final_c         # author GO 2026-10-15 (jisa): final_b, baseline B0s; final_a superseded; --recipes / --recipes-dir override
N_REGIONS = {"alabama": 1109, "arizona": 1547, "florida": 4703, "california": 8501, "texas": 6553, "istanbul": 520}

STATES = ["alabama", "arizona", "istanbul", "florida", "california", "texas"]
LARGE = {"florida", "california", "texas"}
NO_SPHERE = {"arizona", "istanbul"}
SEED_ORDER = [(0, 0), (7, 7), (1, 1), (100, 100), (13, 13), (3, 3)]
PAIR_BASE = {}   # filled from the recipes' [design].pair_base at start (load_recipes)


def pairs(state, n):
    b = PAIR_BASE.get(state, 0)
    return [(x + b, y + b) for x, y in SEED_ORDER[:n]]
ESCADA = (2, 3, 4, 6)

# arm -> (engine, embedding dim, OUTPUT_DIR, MTL_FUSION_SUBDIR or None)   [PLAN §2 table]
ARMS = {
    "B0":        ("dgi",    64,  Q5,  None),
    "B0w":       ("dgi",    192, Q5W, None),
    "A1":        ("hgi",    64,  Q5,  None),
    "A2_sphere": ("fusion", 128, Q5,  "courb_hgi_sphere"),
    "A2_siren":  ("fusion", 128, Q5,  "courb_hgi_siren"),
    "A3":        ("fusion", 128, Q5,  "courb_hgi_time"),
    "A4_sphere": ("fusion", 192, Q5,  "courb_hgi_sphere_time"),
    "A4_siren":  ("fusion", 192, Q5,  "courb_hgi_siren_time"),
    "A5_sphere": ("fusion", 128, Q5,  "courb_sphere_time"),
    "A5_siren":  ("fusion", 128, Q5,  "courb_siren_time"),
}
# Istanbul only (jisa 2026-10-09, Q9 ACCEPTED): the single-engine arms read single-source fusion presets so that their
# labels follow the registered convention (target check-in category; static = check-in mode); vectors bit-identical.
ARMS.update({
    "A1n":        ("hgi",    64,  HGIN, None),
    "A2n_sphere": ("fusion", 128, HGIN, "courb_hgi_sphere"),
    "A2n_siren":  ("fusion", 128, HGIN, "courb_hgi_siren"),
    "A3n":        ("fusion", 128, HGIN, "courb_hgi_time"),
    "A4n_sphere": ("fusion", 192, HGIN, "courb_hgi_sphere_time"),
    "A4n_siren":  ("fusion", 192, HGIN, "courb_hgi_siren_time"),
    "A1b":        ("hgi",    64,  None, None),   # root = NBR/s<split_seed>, see arm_spec
    "B0b":        ("dgi",    64,  None, None),   # campaign4: root = DNBR/s<split_seed>, read per fold (PERFOLD_ARMS)
    # campaign4 "A limpa" (author 2026-10-24): HGI-seq per fold, region task reads the HGI region output (per fold)
    "A4q_sphere": ("fusion", 192, None, "courb_hgi_sphere_time"), "A4q_siren": ("fusion", 192, None, "courb_hgi_siren_time"),
    "A2q_sphere": ("fusion", 128, None, "courb_hgi_sphere"),      "A2q_siren": ("fusion", 128, None, "courb_hgi_siren"),
    "A3q":        ("fusion", 128, None, "courb_hgi_time"),        "A1q":       ("hgi",    64,  None, None),
    # B4b (author 2026-11-02, via jisa): the fold's DGI-nbr table || loc || Time2Vec, root = DNBR_C4/<st>/s<ss> (B0b's),
    # read per fold from perfold_b4b/<preset>; region task on its own table (like B0b; no region output)
    "B4b_sphere": ("fusion", 192, None, "courb_dgi_sphere_time"), "B4b_siren": ("fusion", 192, None, "courb_dgi_siren_time"),
    # A4qb (author 2026-11-02, via jisa): HGI-seq-nbr (fold-masked neighbour categories, recipe hgi_seq_nbr) || loc || Time2Vec,
    # root = HGISEQNBR_C4/<st>/s<ss>, read per fold; region task on the same build's region output (as A4q)
    "A4qb_sphere": ("fusion", 192, None, "courb_hgi_sphere_time"), "A4qb_siren": ("fusion", 192, None, "courb_hgi_siren_time"),
})
# campaign4 (jisa 2026-10-23): every fold-trained encoder is read per fold -> --perfold-input-dir <root>/perfold
QARMS = {"A4q_sphere", "A4q_siren", "A2q_sphere", "A2q_siren", "A3q", "A1q"}   # HGI-seq per fold + region output per fold
B4B = {"B4b_sphere", "B4b_siren"}
QBARMS = {"A4qb_sphere", "A4qb_siren"}
RARMS = QARMS | QBARMS   # arms whose region task reads the build's region output per fold (--region-input-dir perfold)
PERFOLD_ARMS = {"B0b"} | QARMS | B4B | QBARMS
# 2026-10-23: campaign4's per-fold DGI-nbr roots are PER (state, split seed): hgi_nbr_build.py keeps ONE state's builds/fold{k}
# per root, so the shared campaign3 roots DNBR/s<ss> (whose builds/ hold the last state built) must never be written by campaign4.
DNBR_C4 = f"{BASE}/output_jisa_dgi_nbr_c4"
HGISEQ_C4 = f"{BASE}/output_jisa_hgiseq_c4"   # per (state, ss) as well (build_hgiseq_root.sh)
HGISEQNBR_C4 = f"{BASE}/output_jisa_hgiseqnbr_c4"   # A4qb roots (build_hgiseq_root.sh with C4_HGI_RECIPE=hgi_seq_nbr)


def perfold_dir(state, arm, pair):
    if arm in QARMS:
        sub = (ARMS_OVERRIDE.get(state, {}).get(arm) or ARMS[arm])[3]
        return f"{HGISEQ_C4}/{state}/s{pair[0]}/perfold/{sub or 'hgi'}"
    if arm in QBARMS:   # built by build_hgiseq_root.sh C4_HGI_RECIPE=hgi_seq_nbr (never by the driver)
        return f"{HGISEQNBR_C4}/{state}/s{pair[0]}/perfold/{ARMS[arm][3]}"
    if arm in B4B:   # built by build_b4b_root.sh beside B0b's perfold/ (never by the driver)
        return f"{DNBR_C4}/{state}/s{pair[0]}/perfold_b4b/{ARMS[arm][3]}"
    return f"{DNBR_C4}/{state}/s{pair[0]}/perfold" if arm in PERFOLD_ARMS else None
# Per-task ("s") arms (jisa 2026-10-11, G3): the SEQUENTIAL task reads the base arm's inputs (current HGI, Q5) and the
# STATIC task reads the HGI-nolabel table of the same preset via --static-input-dir (same width, same places/labels).
# s-arm -> (base arm, static preset under HGIN: "hgi" = the engine dir, else fusion/<preset>)
STATIC_ARMS = {
    "A4s_sphere": ("A4_sphere", "courb_hgi_sphere_time"), "A4s_siren": ("A4_siren", "courb_hgi_siren_time"),
    "A2s_sphere": ("A2_sphere", "courb_hgi_sphere"),      "A2s_siren": ("A2_siren", "courb_hgi_siren"),
    "A3s":        ("A3",        "courb_hgi_time"),        "A1s":       ("A1",       "hgi"),
}
STATIC_IST = {"A1s": "courb_hgi"}   # Istanbul: A1 is the single-source preset courb_hgi, so its static twin is too


# Phase 2c arms (jisa 2026-10-13): static tables / ctx blocks that depend on the cell's split seed (root s<ss>).
# arm -> (base arm for the sequential task, static kind, extra ctx block?, --embedding-dim)
STATIC_2C = {"B0s": ("B0", "dgi_nbr", False, 64), "B0c": ("B0", "dgi_nbr", True, 167), "A1x": ("A1", "hgix_hgi", False, 64)}
for _loc in ("sphere", "siren"):
    STATIC_2C[f"A4c_{_loc}"] = (f"A4_{_loc}", f"hgin:courb_hgi_{_loc}_time", True, 295)
    STATIC_2C[f"A4x_{_loc}"] = (f"A4_{_loc}", f"hgix:courb_hgi_{_loc}_time", False, 192)


def static_dir_2c(state, arm, pair):
    kind = STATIC_2C[arm][1]; ss = pair[0]
    if kind == "dgi_nbr":
        return (f"{DNBR}/s{ss}/fusion/courb_dgi/istanbul/input" if state == "istanbul" else f"{DNBR}/s{ss}/dgi/{state}/input")
    if kind == "hgix_hgi":
        return (f"{HX}/s{ss}/fusion/courb_hgi/istanbul/input" if state == "istanbul" else f"{HX}/s{ss}/hgi/{state}/input")
    root, pre = kind.split(":")
    return f"{HGIN}/fusion/{pre}/{state}/input" if root == "hgin" else f"{HX}/s{ss}/fusion/{pre}/{state}/input"


CAMPAIGN4_SINGLE_SOURCE = True   # jisa 2026-10-23: no static / extra dirs anywhere


def extra_dir_2c(state, arm, pair):
    if CAMPAIGN4_SINGLE_SOURCE:
        return None
    return f"{CTX}/s{pair[0]}/ctx/{state}" if arm in STATIC_2C and STATIC_2C[arm][2] else None


def static_dir(state, arm, pair=None):
    """The static task's input dir for an s-arm or a 2c arm (None for any other arm). campaign4: always None."""
    if CAMPAIGN4_SINGLE_SOURCE:
        return None
    if arm in STATIC_2C:
        return static_dir_2c(state, arm, pair)
    if arm not in STATIC_ARMS:
        return None
    pre = STATIC_IST.get(arm, STATIC_ARMS[arm][1]) if state == "istanbul" else STATIC_ARMS[arm][1]
    return f"{HGIN}/{pre}/{state}/input" if pre == "hgi" else f"{HGIN}/fusion/{pre}/{state}/input"


def static_label(d):
    """What [recipe] prints as static_input= (training/recipe.py::static_input_label): '<preset>/<state>/input'."""
    return "/".join(Path(d).parts[-3:])


ARMS_OVERRIDE = {"istanbul": {
    "B0":  ("fusion", 64,  Q5,  "courb_dgi"),
    "B0w": ("fusion", 192, Q5W, "courb_dgi192"),
    "A1":  ("fusion", 64,  Q5,  "courb_hgi"),
    "A1n": ("fusion", 64,  HGIN, "courb_hgi"),
    "A1b": ("fusion", 64,  None, "courb_hgi"),
    "B0b": ("fusion", 64,  None, "courb_dgi"),
    "A1q": ("fusion", 64,  None, "courb_hgi"),
}}


def arm_spec(state, arm, pair):
    """(engine, dim, OUTPUT_DIR, MTL_FUSION_SUBDIR) for this cell; A1b's root is the HGI-nbr table of its split seed."""
    base = STATIC_ARMS[arm][0] if arm in STATIC_ARMS else (STATIC_2C[arm][0] if arm in STATIC_2C else arm)
    eng, dim, out, sub = ARMS_OVERRIDE.get(state, {}).get(base) or ARMS[base]
    if arm in STATIC_2C:
        dim = STATIC_2C[arm][3]
    if arm == "A1b":
        out = f"{NBR}/s{pair[0]}"
    if arm == "B0b" or arm in B4B:
        out = f"{DNBR_C4}/{state}/s{pair[0]}"
    if arm in QARMS:
        out = f"{HGISEQ_C4}/{state}/s{pair[0]}"
    if arm in QBARMS:
        out = f"{HGISEQNBR_C4}/{state}/s{pair[0]}"
    return eng, dim, out, sub
# make_analysis_recipes.COMPARISONS, LOCS restricted to {sphere, siren} (no Space2Vec arm in this campaign)
COMPARISONS = (
    ("e1", "A4_{loc}", "B0"), ("e1", "A4_{loc}", "A1"), ("e1", "A4_{loc}", "A2_{loc}"),
    ("e1", "A4_{loc}", "A3"), ("e1", "A5_{loc}", "A4_{loc}"), ("e2a", "A4_{loc}", "B0w"), ("e2a", "B0w", "B0"),
)
LOCS = ("sphere", "siren")

REGIMES = {
    "eqw": dict(
        loss=["--mtl-loss", "equal_weight", "--shared-clip-max-norm", "2.2"],
        guard=["tasks=3(", "selector=geom3",
               "mtl_loss=equal_weight nash=n/a shared_clip=on(2.2,flag) model_clip=0.0 amp_train=fp32 amp_eval=fp32",
               "'task_a': False, 'task_b': False"]),
    "nash": dict(
        loss=["--mtl-loss", "nash_mtl", "--mtl-loss-param", "max_norm=2.2", "--mtl-loss-param",
              "update_weights_every=4", "--mtl-loss-param", "optim_niter=30", "--nash-shared-clip"],
        guard=["nash(update_weights_every=4,optim_niter=30,max_norm=2.2) shared_clip=on(2.2) model_clip=0.0 "
               "amp_train=fp32 amp_eval=fp32"]),
}
CUDA_FAIL = re.compile(r"cuda error|driver/library|CUDA_ERROR", re.I)
REPRO_DONE = set()   # repro_courb tags finished (persisted in progress.json)
GUARD_OFF = set()   # tags that re-run WITHOUT MTL_DEVICE_FINITE_GUARD after a [DEVICE-FINITE-GUARD] abort (persisted)
# Fold checkpoint / resume (2026-11-08): C4_FOLD_CKPT=1 (exported by the box launcher) -> every campaign cell (never a
# probe / repro cell) runs with MTL_FOLD_CKPT=1 MTL_FOLD_CKPT_DIR=<root>/cells/<dirname>.foldckpt. train.py writes
# state_k.pt at each fold boundary k>=1 and, relaunched after a crash, resumes at the newest one in the ORIGINAL rundir
# (src/training/fold_ckpt.py). The driver never wipes that dir on a relaunch; it removes it once the cell succeeds (or is
# adopted as done), and quarantines it on a GUARD ABORT or a refused (fingerprint-mismatch) resume.
FOLD_CKPT = os.environ.get("C4_FOLD_CKPT") == "1"
FOLD_CKPT_MISMATCH = "[FOLD-CKPT] REFUSED"   # = training.fold_ckpt.MISMATCH_TAG (fingerprint mismatch / unreadable state)
CKPT_RESET = set()   # tags whose refused checkpoint was quarantined this driver run (re-run fresh ONCE)


FAMILIES = []   # [{name, arm_a, arm_b, tasks, recipe}] from the phase-2 recipes (load_recipes)


def load_recipes(recipes_dir):
    import tomllib
    bases = set()
    for f in sorted(Path(recipes_dir).glob("*.toml")):
        d = tomllib.loads(f.read_text())
        tests = d["family"]["tests"]
        pairs_ = {(t["arm_a"], t["arm_b"]) for t in tests}
        assert len(pairs_) == 1, f"{f.name}: one family = one arm pair"
        a, b = pairs_.pop()
        if "space" in a + b:          # no Space2Vec arm in this campaign
            continue
        FAMILIES.append(dict(name=d["analysis"]["name"], arm_a=a, arm_b=b, recipe=str(f),
                             tasks=sorted({t["task"] for t in tests}), delta=d["margin"]["delta"]))
        bases.add(json.dumps(d.get("design", {}).get("pair_base", {}), sort_keys=True))
    assert len(bases) == 1, f"recipes disagree on [design].pair_base: {bases}"
    PAIR_BASE.update(json.loads(bases.pop()))
    return FAMILIES


# author 2026-11-02 (via jisa): the P=4 cap lifted for the two FL headline families only; the Mac lane runs exactly those.
# C4_FAMILIES_ONLY=<comma list of family names>: every other family is invisible to this driver (no ladder, no cells, no status
# change); unset = all families, as before.
FAMILIES_ONLY = [x for x in os.environ.get("C4_FAMILIES_ONLY", "").split(",") if x]
NO_BUILDS = os.environ.get("C4_NO_BUILDS") == "1"
# author decision point 2026-11-02 (jisa): C4_SKIP_CELLS=<comma list of <arm>_<state>_p<split>s<model>> keeps those campaign cells
# out of the schedule (crash 29/30/31 = the same B0b_california_p100s100 three times): the cell is never started, its families
# wait at that pair (no ladder, never ALL DONE while it is wanted), and it does not count as "ready" for C4_NO_BUILD_BESIDE_CELL.
SKIP_CELLS = {x for x in os.environ.get("C4_SKIP_CELLS", "").split(",") if x}
# jisa 2026-11-02: C4_REMOTE_ROOTS=<comma list of <state>/s<ss>> = HGI-seq / DGI-nbr roots another machine builds (the M4 TX
# roots); the driver never launches a build for them, nor for a root whose .hs_lockdir exists or that is listed in
# _logs/REMOTE_LOCKS.txt (Fable r24: a box builder would otherwise sit on someone else's lock holding the single build slot)
REMOTE_ROOTS = {x for x in os.environ.get("C4_REMOTE_ROOTS", "").split(",") if x}


def cell_key(c):
    return f"{c.arm}_{c.state}_p{c.pair[0]}s{c.pair[1]}"


def root_taken_elsewhere(state, ss, hs):
    """True if this per-fold root is built elsewhere: listed in C4_REMOTE_ROOTS / REMOTE_LOCKS.txt, or (HGI-seq) locked."""
    rp = f"{HGISEQ_C4 if hs else DNBR_C4}/{state}/s{ss}"
    rl = Path(f"{BASE}/output_jisa/_logs/REMOTE_LOCKS.txt")
    listed = rl.exists() and rp in rl.read_text().split()
    return f"{state}/s{ss}" in REMOTE_ROOTS or listed or (hs and Path(rp, ".hs_lockdir").exists())   # never launch a HgiSeqJob/PfJob/C2Job/NbrJob (inputs are staged by hand)


def families(state):
    return [dict(f) for f in FAMILIES if not (state in NO_SPHERE and "sphere" in f["arm_a"] + f["arm_b"])
            and (not FAMILIES_ONLY or f["name"] in FAMILIES_ONLY)]


ARM_ORDER = ["B0b", "A4q_sphere", "A4q_siren", "B4b_sphere", "B4b_siren", "A4qb_sphere", "A4qb_siren", "A1q", "A2q_sphere", "A2q_siren", "A3q", "B0", "B0s", "B0c", "A4c_sphere", "A4c_siren", "A4x_sphere", "A4x_siren", "A1x", "A4s_sphere", "A4s_siren", "A4n_sphere", "A4n_siren", "B0w", "A1s", "A2s_sphere", "A2s_siren", "A3s",
             "A1n", "A2n_sphere", "A2n_siren", "A3n", "A5_sphere", "A5_siren",
             "A1", "A4_sphere", "A4_siren", "A1b", "A2_sphere", "A2_siren", "A3"]
# (jisa 2026-10-09: the headline families close first)


def arms_of(state):
    """Only the arms some phase-2 family of this state uses (A2_*/A3 of phase 1 are in no phase-2 family)."""
    used = {x for f in families(state) for x in (f["arm_a"], f["arm_b"])}
    return [a for a in ARM_ORDER if a in used]


def ledger(line):
    with open(LEDGER, "a") as f:
        f.write(line.rstrip("\n") + "\n")
        f.flush()
        os.fsync(f.fileno())


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Cell:
    def __init__(self, regime, state, arm, pair, root, tf32=False, probe=None, extra_args=(), extra_env=None,
                 guard=None, drop_env=()):
        self.regime, self.state, self.arm, self.pair, self.root, self.tf32 = regime, state, arm, pair, root, tf32
        self.probe, self.extra_args, self.extra_env = probe, list(extra_args), dict(extra_env or {})
        self.guard, self.drop_env = guard, tuple(drop_env)
        pre = f"probe_{probe}" if probe else ("tf32probe" if tf32 else "c4")
        self.tag = f"{pre}_{regime}_{arm}_{state}_p{pair[0]}s{pair[1]}"
        self.engine, self.dim, self.out, self.subdir = arm_spec(state, arm, pair)
        self.static = static_dir(state, arm, pair)
        self.extra = extra_dir_2c(state, arm, pair)
        self.perfold = perfold_dir(state, arm, pair)
        self.large = state in LARGE
        self.big192 = state in {"california", "texas"} and self.dim == 192

    def dirname(self):
        return f"{self.arm}-{self.state}-p{self.pair[0]}s{self.pair[1]}"

    def done(self):
        return (self.root / "cells" / self.dirname() / "result.json").exists()

    def ckpt_dir(self):
        return self.root / "cells" / f"{self.dirname()}.foldckpt"

    def resume_from(self):
        """Fold index train.py will resume at (its newest state_k.pt), or None (fresh run / feature off / probe)."""
        if not FOLD_CKPT or self.probe or not self.ckpt_dir().is_dir():
            return None
        ks = [int(m.group(1)) for p in self.ckpt_dir().iterdir() for m in [re.match(r"^state_(\d+)\.pt$", p.name)] if m]
        return max(ks) if ks else None

    def clear_ckpt(self):
        import shutil
        if self.ckpt_dir().exists():
            shutil.rmtree(self.ckpt_dir(), ignore_errors=True)
            return True
        return False

    def quarantine_ckpt(self, why):
        if not self.ckpt_dir().exists():
            return None
        dst = self.root / "cells_quarantine" / why / "foldckpt" / f"{self.dirname()}-{time.strftime('%H%M%S')}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        self.ckpt_dir().rename(dst)
        return dst

    def cmd(self, profile):
        a = [str(PY), "-X", "faulthandler", "scripts/train.py", "--task", "mtl", "--canon", "none",
             "--task-set", "legacy_category_next_region", "--region-head", "next_gru",
             "--checkpoint-selector", "geom3", "--model", "mtlnet", *REGIMES[self.regime]["loss"],
             "--max-grad-norm", "0", "--gradient-accumulation-steps", "1", "--no-checkpoints",
             "--state", self.state, "--epochs", "50", "--batch-size", "2048", "--folds", "5",
             "--seed", str(self.pair[1]), "--split-seed", str(self.pair[0]),
             "--inner-validation", "--inner-split-seed", "0",
             "--export-predictions", str(self.root / "cells"), "--export-static-dir", str(self.root / "static"),
             "--arm", self.arm, "--recipe", f"campaign4_{self.regime}", "--study", f"campaign4_{self.regime}",
             "--engine", self.engine, "--embedding-dim", str(self.dim)]
        if self.static:
            a += ["--static-input-dir", self.static]
        if self.extra:
            a += ["--static-extra-dir", self.extra]
        if self.perfold:
            a += ["--perfold-input-dir", self.perfold]
        if self.arm in RARMS:
            a += ["--region-input-dir", "perfold"]
        return a + (["--profile"] if profile else []) + (["--tf32"] if self.tf32 else []) + self.extra_args

    def env(self, omp, profile):
        e = dict(os.environ, OUTPUT_DIR=self.out, DATA_ROOT=DATA_IST if self.state == "istanbul" else DATA_US,
                 RESULTS_ROOT=str(RUNS / "results"), MTL_DISABLE_AMP="1", OMP_NUM_THREADS=str(omp),
                 MTL_DEFER_TRAIN_METRIC="1",   # jisa: byte-identical, proven
                 # jisa 2026-10-09 ~19:15: host-overhead levers, byte-identical (predictions/result/CSVs/_best.pt);
                 # PYTHONHASHSEED fixes the section order of full_summary.json (content unchanged)
                 MTL_STATE_COPY_ONCE="1", MTL_PINNED_INDEX="1", MTL_SKIP_PLOTS="1", PYTHONHASHSEED="0",
                 MTL_TRAIN_DIAGNOSTICS="1", MTL_GRAD_DIAG_EVERY="50")   # phase 2: inert, give the gradient CSV
        if self.subdir:
            e["MTL_FUSION_SUBDIR"] = self.subdir
        if os.environ.get("C4_RAM_HEADROOM"):   # Mac lane: folds.py RAM guard head-room only (no effect on results)
            e["MTL_RAM_HEADROOM_GB"] = os.environ["C4_RAM_HEADROOM"]
        if self.tag not in GUARD_OFF:
            e["MTL_DEVICE_FINITE_GUARD"] = "1"   # jisa 2026-10-09 ~23:15: byte-identical on healthy runs
        e.pop("MTL_FOLD_CKPT", None)
        e.pop("MTL_FOLD_CKPT_DIR", None)
        if FOLD_CKPT and not self.probe:
            e.update(MTL_FOLD_CKPT="1", MTL_FOLD_CKPT_DIR=str(self.ckpt_dir()))
        e.update(self.extra_env)
        for k in self.drop_env:
            e.pop(k, None)
        if profile:
            e.update(MTL_TRAIN_DIAGNOSTICS="0", MTL_PROFILE_JSON=str(self.root / "profile_florida_cell0.json"))
        return e


class Running:
    def __init__(self, cell, omp, profile):
        self.cell, self.t0, self.profile = cell, time.time(), profile
        self.log = LOGS / f"{cell.tag}.log"
        self.epochs = LOGS / f"{cell.tag}_epochs.log"
        rf = cell.resume_from()
        if rf is not None:
            if self.log.exists():   # keep the crashed attempt's log (the resume opens a new one)
                self.log.rename(LOGS / f"{cell.tag}.log.attempt_{int(self.t0)}")
            # export files staged by a crashed attempt (write_cell: <name>.<pid>.tmp.<ext>) are never live here; drop them
            # so link_family_roots cannot symlink them (the old reboot path quarantined the whole dir instead)
            for sub in ("cells", "static"):
                d = cell.root / sub / cell.dirname()
                if d.is_dir():
                    for f in d.iterdir():
                        if f.is_file() and ".tmp." in f.name:
                            f.unlink()
        ledger(f"{cell.tag} START {int(self.t0)} {now()} profile={'on' if profile else 'off'} omp={omp}"
               + (f" resume_from={rf}" if rf is not None else ""))
        self.fh = open(self.log, "w")
        self.p = subprocess.Popen(cell.cmd(profile), cwd=JW, env=cell.env(omp, profile), stdout=self.fh,
                                  stderr=subprocess.STDOUT, start_new_session=True)
        self.guarded, self.last_epoch = False, None

    def tick(self, regime):
        """Recipe guard (once) + epoch sampling. Returns False if the cell was killed by the guard."""
        try:
            txt = self.log.read_text(errors="replace")
        except OSError:
            return True
        if not self.guarded:
            m = re.search(r"^.*\[recipe\].*$", txt, re.M)
            if m:
                self.guarded = True
                line = m.group(0)
                ledger(f"{self.cell.tag} RECIPE {line}")
                need = list(self.cell.guard or REGIMES[regime]["guard"]) + ([] if self.cell.probe else
                                                                         [f"n_regions={N_REGIONS[self.cell.state]}"])
                if self.cell.static:   # s-arm: the static task must read the HGI-nolabel table, named in two places
                    need.append(f"static_input={static_label(self.cell.static)}")
                    sl = re.search(r"^.*Static input \(.*$", txt, re.M)
                    ledger(f"{self.cell.tag} STATIC {sl.group(0) if sl else '<no Static input line>'}")
                    if not (sl and f"{self.cell.static}/category.parquet" in sl.group(0)):
                        need.append("<Static input line naming the hgin dir>")
                elif "static_input=engine" not in line:   # every other arm reads its own static table
                    need.append("static_input=engine")
                # phase 2c: the ctx block appended to the static task is named in [recipe]; every other cell has none
                need.append(f"static_extra=ctx/{self.cell.state}:103" if self.cell.extra else "static_extra=none")
                if CAMPAIGN4_SINGLE_SOURCE:   # campaign4: one table for both tasks, per-fold arms read per fold
                    need.append("static_input=engine")
                    bad_pf = ("perfold_input=none" in line) if self.cell.perfold else ("perfold_input=none" not in line)
                    if bad_pf:
                        need.append(f"<perfold_input {'set' if self.cell.perfold else 'none'}>")
                    bad_rg = ("region_input=none" in line) if self.cell.arm in RARMS else ("region_input=none" not in line)
                    if bad_rg:
                        need.append(f"<region_input {'perfold' if self.cell.arm in RARMS else 'none'}>")
                if not all(g in line for g in need):
                    self.kill()
                    ledger(f"{self.cell.tag} RECIPE_ABORT: [recipe] line lacks the {regime} guard; killed {now()}")
                    return False
            elif time.time() - self.t0 > 600:
                self.kill()
                ledger(f"{self.cell.tag} RECIPE_ABORT: no [recipe] line in 10 min; killed {now()}")
                return False
        e = re.findall(r"(\d+)/50 \[", txt[-4000:].replace("\r", "\n"))
        if e and e[-1] != self.last_epoch:
            self.last_epoch = e[-1]
            with open(self.epochs, "a") as f:
                f.write(f"{int(time.time())} {e[-1]}\n")
        return True

    def kill(self):
        try:
            os.killpg(self.p.pid, 15)
            time.sleep(5)
            os.killpg(self.p.pid, 9)
        except ProcessLookupError:
            pass

    def finish(self):
        rc = self.p.wait()
        self.fh.close()
        c = self.cell
        ledger(f"{c.tag} END rc={rc} wall={int(time.time() - self.t0)}s {now()}")
        dt = de = 0
        prev = None
        if self.epochs.exists():
            # 2026-10-16: an epochs file left by a cell that died in a hard reset can carry NUL padding; the driver crashed
            # on it once (after the cell's END and export). Strip NULs and skip any line that is not two integers.
            for ln in self.epochs.read_text(errors="replace").replace("\x00", "").split("\n"):
                try:
                    t, ep = map(int, ln.split())
                except ValueError:
                    continue
                if prev and ep > prev[1]:
                    dt, de = dt + t - prev[0], de + ep - prev[1]
                prev = (t, ep)
        ledger(f"{c.tag} EPOCH_WALL " + (f"epochs_seen={de} over {dt}s mean={dt / de:.2f}s/epoch" if de else "epochs_seen=0"))
        cuda = rc != 0 and bool(CUDA_FAIL.search(self.log.read_text(errors="replace")))
        if "--compile" in c.extra_args:
            txt = self.log.read_text(errors="replace")
            ledger(f"{c.tag} COMPILE flags={c.extra_args} log_mentions_compile={'compile' in txt.lower()} "
                   f"inductor_cache={c.extra_env.get('TORCHINDUCTOR_CACHE_DIR')}")
        if c.probe == "bf16":
            txt = self.log.read_text(errors="replace")
            hits = sorted({m.lower() for m in re.findall(r"(?i)\b(flash[_ ]?attention|flash|sdpa|scaled_dot_product|mem_efficient)\b", txt)})
            ledger(f"{c.tag} BF16 env MTL_AUTOCAST_BF16=1 (MTL_DISABLE_AMP removed); log mentions flash/SDPA: {hits or 'none'}")
        if c.tf32 or "--tf32" in c.extra_args:
            ledger(f"{c.tag} TF32 " + ("enabled (log: 'TF32 enabled')" if "TF32 enabled" in self.log.read_text(errors="replace")
                                       else "NOT confirmed in the log"))
        if rc == 0 and c.probe == "repro":
            for line in repro_table(c, self.t0):
                ledger(line)
        elif rc == 0:
            res = c.root / "cells" / c.dirname() / "result.json"
            try:
                sel = [round(f["selection"]["value"], 6) for f in json.loads(res.read_text())["folds"]]
            except Exception as exc:  # noqa: BLE001 — recorded, never fatal
                sel = f"unreadable ({type(exc).__name__})"
            ledger(f"{c.tag} INNER_SELECTION {sel} cell={res.parent}")
        if rc == 0 and not c.probe and c.clear_ckpt():
            ledger(f"{c.tag} FOLD_CKPT removed (cell finished) {now()}")
        return rc, cuda


class ReproCell(Cell):
    """jisa 2026-10-10 (author): CoUrb reproduction under the PUBLISHED protocol, a READABLE diagnostic outside the
    campaign: no --split-seed, no --inner-validation, no export, --seed 42, results under runs_jisa/repro_courb/."""

    def __init__(self, regime, state, arm):
        super().__init__(regime, state, arm, (42, 42), RUNS / "repro_courb")
        self.probe = "repro"
        self.tag = f"repro_courb_{regime}_{arm}_{state}_s42"

    def done(self):
        return self.tag in REPRO_DONE

    def cmd(self, profile):
        return [str(PY), "-X", "faulthandler", "scripts/train.py", "--task", "mtl", "--canon", "none",
                "--task-set", "legacy_category_next", "--model", "mtlnet", *REGIMES[self.regime]["loss"],
                "--max-grad-norm", "0", "--gradient-accumulation-steps", "1", "--no-checkpoints",
                "--state", self.state, "--epochs", "50", "--batch-size", "2048", "--folds", "5", "--seed", "42",
                "--engine", self.engine, "--embedding-dim", str(self.dim)]

    def env(self, omp, profile):
        e = super().env(omp, False)
        e["RESULTS_ROOT"] = str(RUNS / "repro_courb")
        return e


def repro_cells(args):
    if not args.repro_courb:
        return []
    out = [ReproCell(args.regime, st, arm) for st in ("florida", "california", "texas")
           for arm in ("B0", "A4_siren", "A4_sphere")]
    for c in out:
        # jisa 2026-10-10 ~04:25 (author wants numbers this morning): the FL repro cells run NOW on the SMALL slot,
        # ahead of the IST rungs; CA/TX repro stay on the large slot after FL rung 1.
        if args.repro_fl_now and c.state == "florida":
            c.large = False
    return out


def repro_table(cell, t0):
    """Per-category F1 (mean ± POPULATION sd, ddof 0, over the 5 folds: the CoUrb tables' convention) of both tasks."""
    import statistics
    base = RUNS / "repro_courb" / cell.engine
    if cell.subdir:
        base = base / cell.subdir
    base = base / cell.state
    runs = sorted((d for d in base.glob("mtlnet_*") if d.stat().st_mtime >= t0 - 5), key=lambda d: d.stat().st_mtime)
    if not runs:
        return [f"{cell.tag} REPRO TABLE: no run dir under {base}"]
    d = runs[-1]
    out = []
    for task in ("category", "next"):
        reps = [json.loads(f.read_text()) for f in sorted((d / "folds").glob(f"fold*_{task}_report.json"))]
        if not reps:
            out.append(f"{cell.tag} REPRO F1 {task}: no fold reports in {d}/folds")
            continue
        keys = [k for k in reps[0] if k not in ("weighted avg", "accuracy")]
        cells = []
        for k in keys:
            v = [r[k]["f1-score"] for r in reps]
            cells.append(f"{k}={statistics.fmean(v):.4f}±{statistics.pstdev(v):.4f}")
        out.append(f"{cell.tag} REPRO F1 {task} (folds={len(reps)}, mean±population-sd ddof0): " + " | ".join(cells))
    out.append(f"{cell.tag} REPRO DIR {d}")
    return out

BOROUGHS_IST = f"{BASE}/output/check2hgi/istanbul/temp/boroughs_area.csv"


def cell_input_dir(c):
    return Path(c.out) / ("fusion/" + c.subdir if c.subdir else c.engine) / c.state / "input"


class NbrJob:
    """Background CPU job for a missing HGI-nbr root (jisa 2026-10-10, approved): hgi_nbr_build.py for (state, ss)
    [Istanbul: + the single-source preset courb_hgi over the assembled table], then the next_region labels written into
    the arm input (3-task cells need the column). 5 builds at 1 thread; CUDA hidden."""

    def __init__(self, state, ss, cells_root=None):
        self.state, self.ss, self.t0 = state, ss, time.time()
        root = f"{NBR}/s{ss}"
        dr = DATA_IST if state == "istanbul" else DATA_US
        a4 = f"{Q5}/fusion/courb_hgi_siren_time/{state}/input"
        steps = [f"{PY} -u scripts/jisa/hgi_nbr_build.py --state {state} --split-seed {ss} --root {root} --seed 42 "
                 f"--parallel 5 --mask-source folds --check-against {a4}"
                 + (f" --boroughs-csv {BOROUGHS_IST}" if state == "istanbul" else "")]
        inp = f"{root}/hgi/{state}/input"
        if state == "istanbul":
            steps.append(f"OUTPUT_DIR={root} MTL_NEXT_INPUT_STREAMING=1 {PY} -u {SCR}/run_fusion.py --repo {JW} "
                         f"--preset courb_hgi --state istanbul --config-dump {LOGS}/nbrjob_istanbul_s{ss}_courb_hgi.json")
            inp = f"{root}/fusion/courb_hgi/istanbul/input"
        steps.append(f"OUTPUT_DIR={BASE}/output_jisa {PY} scripts/jisa/add_next_region.py --state {state} "
                     f"--arm-input {inp}")
        self.log = LOGS / f"nbrjob_{state}_s{ss}.log"
        self.hash_file = Path(root) / f"mask_partition_hash_{state}.txt"
        env = dict(os.environ, CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", DATA_ROOT=dr,
                   PYTHONPATH=f"{JW}:{JW}/src")
        if state == "istanbul":
            # jisa 2026-10-10: the orchestrator's POI-level step-5 inputs carry the known 676/83 label gap, so its own
            # [verify]/[check] fail and it returns rc 1 (EXPECTED, recorded). Success for Istanbul = the courb_hgi preset
            # rc 0 + check_arm_inputs rc 0 + the mask partition hash equal to the campaign's for (istanbul, ss) (checked
            # here against any finished cell at that pair, else deferred to the first A1b cell's result.json).
            ref = ""
            if cells_root is not None:
                for rj in sorted(Path(cells_root).glob(f"cells/*-istanbul-p{ss}s{ss}/result.json")):
                    try:
                        ref = json.loads(rj.read_text()).get("partition_hash", "") or ""
                    except Exception:
                        ref = ""
                    if ref:
                        break
            chk = (f"{PY} scripts/jisa/check_arm_inputs.py {Q5} istanbul --arms A4_siren=fusion/courb_hgi_siren_time "
                   f"A1b={root}/fusion/courb_hgi B0=fusion/courb_dgi")
            script = "\n".join([
                f"{steps[0]}; orc=$?; echo \"[nbrjob] orchestrator rc=$orc (Istanbul: EXPECTED non-zero, POI-level label gap)\"",
                f"h=$(grep -oE 'partition_hash next=[0-9a-f]+' {self.log} | head -1 | cut -d= -f2); echo \"$h\" > {self.hash_file}",
                f"{steps[1]}; prc=$?; echo \"[nbrjob] courb_hgi preset rc=$prc\"; [ $prc -eq 0 ] || exit 11",
                f"{chk}; crc=$?; echo \"[nbrjob] check_arm_inputs rc=$crc\"; [ $crc -eq 0 ] || exit 12",
                f"ref='{ref}'; if [ -n \"$ref\" ]; then [ \"$h\" = \"$ref\" ] && echo \"[nbrjob] mask hash $h == campaign $ref\" "
                f"|| {{ echo \"[nbrjob] mask hash $h != campaign $ref\"; exit 13; }}; else echo \"[nbrjob] mask hash $h: no finished "
                f"cell at (istanbul, ss={ss}) yet, deferred to the first A1b cell\"; fi",
                f"{steps[2]}",
            ])
        else:
            script = " && ".join(steps)
        self.fh = open(self.log, "w")
        self.p = subprocess.Popen(["bash", "-c", script], cwd=JW, env=env, stdout=self.fh,
                                  stderr=subprocess.STDOUT, start_new_session=True)
        ledger(f"CAMPAIGN NBR BUILD START {state} ss={ss} root={root} {now()}")

    def poll(self):
        rc = self.p.poll()
        if rc is not None:
            self.fh.close()
            extra = ""
            if self.state == "istanbul":
                extra = " | " + " ; ".join(l.strip() for l in self.log.read_text(errors="replace").splitlines()
                                            if l.startswith("[nbrjob]"))
            ledger(f"CAMPAIGN NBR BUILD END {self.state} ss={self.ss} rc={rc} wall={int(time.time() - self.t0)}s "
                   f"(log {self.log.name}){extra} {now()}")
        return rc


class C2Job:
    """Background CPU job for a missing phase-2c root (jisa 2026-10-13): build_c2_root.sh <state> <ss> builds, for one
    (state, split seed), ctx -> DGI-nbr -> HGI-ctx (+ fusions) as needed and pairs every produced input with B0. Same
    admission rules as NbrJob (one job per split seed, TX alone with >= 75 GB, <= 2 jobs while a GPU cell runs)."""

    def __init__(self, state, ss, cells_root=None):
        self.state, self.ss, self.t0 = state, ss, time.time()
        self.log = LOGS / f"c2job_{state}_s{ss}.log"
        self.fh = open(self.log, "w")
        hgix = any(a == "A1x" or a.startswith("A4x_") for a in arms_of(state))   # jisa 2026-10-16: else skip HGI-ctx
        self.p = subprocess.Popen(["bash", str(SCR / "build_c2_root.sh"), state, str(ss)], cwd=JW, stdout=self.fh,
                                  stderr=subprocess.STDOUT, start_new_session=True,
                                  env=dict(os.environ, C2_HGIX="1" if hgix else "0"))
        ledger(f"CAMPAIGN C2 BUILD START {state} ss={ss} C2_HGIX={int(hgix)} {now()}")

    def poll(self):
        rc = self.p.poll()
        if rc is not None:
            self.fh.close()
            tail = " ; ".join(l.strip() for l in self.log.read_text(errors="replace").splitlines() if l.startswith("[c2]"))[-600:]
            ledger(f"CAMPAIGN C2 BUILD END {self.state} ss={self.ss} rc={rc} wall={int(time.time() - self.t0)}s | {tail} {now()}")
        return rc


class PfJob:
    """campaign4 (jisa 2026-10-23): background CPU job for a missing per-fold DGI-nbr root: build_pf_root.sh <state> <ss>
    builds DNBR/s<ss> (assembled + builds/fold{k}), the per-fold single-engine inputs (orchestrator `inputs` worker with
    OUTPUT_DIR=builds/fold{k}), next_region on every next.parquet, perfold/fold{k}/input symlinks and the pairing
    (check_arm_inputs --perfold). Same admission rules as C2Job."""

    def __init__(self, state, ss, cells_root=None):
        self.state, self.ss, self.t0 = state, ss, time.time()
        self.log = LOGS / f"pfjob_{state}_s{ss}.log"
        self.fh = open(self.log, "w")
        script = "build_pf_root_mac.sh" if LANE == "mac" else "build_pf_root.sh"   # macOS twin (no flock / GNU sed)
        self.p = subprocess.Popen(["bash", str(SCR / script), state, str(ss)], cwd=JW, stdout=self.fh,
                                  stderr=subprocess.STDOUT, start_new_session=True)
        ledger(f"CAMPAIGN PF BUILD START {state} ss={ss} {now()}")

    def poll(self):
        rc = self.p.poll()
        if rc is not None:
            self.fh.close()
            tail = " ; ".join(l.strip() for l in self.log.read_text(errors="replace").splitlines() if l.startswith("[pf]"))[-600:]
            ledger(f"CAMPAIGN PF BUILD END {self.state} ss={self.ss} rc={rc} wall={int(time.time() - self.t0)}s | {tail} {now()}")
        return rc


C3_CELLS = RUNS / "campaign3" / "eqw" / "cells"
ADOPT_FROM_C3 = {"A5_sphere", "A5_siren"}   # campaign4 arms identical to campaign3's (same inputs, recipe, pairs)


def c3_adoptable(c):
    """the campaign3 cell this campaign4 cell could adopt (same arm/state/pair; sealed, never read), or None. Adoption
    itself happens only after the identity check (root/A5_IDENTITY_OK, written from an identity probe)."""
    if c.arm not in ADOPT_FROM_C3:
        return None
    d = C3_CELLS / c.dirname()
    return d if (d / "result.json").exists() else None


def adopt_from_c3(args, root, prog):
    """jisa/author 2026-10-23: campaign4 adopts the campaign3 A5_<loc> cells (same inputs, recipe, pairs) ONLY when
    root/A5_IDENTITY_OK exists (identity probe: equal science_fingerprint + byte-identical predictions). COPY (never a link,
    campaign3 stays independent) of every file of the cell dir, sha256 compared after the copy; one ADOPTED_FROM_C3 line per
    cell. FL is never adopted (its campaign4 pair base 2000 has no campaign3 cell). Sealed: nothing is read but bytes."""
    import hashlib, shutil
    ok = root / "A5_IDENTITY_OK"
    if not ok.exists():
        ledger(f"CAMPAIGN ADOPT_FROM_C3 skipped: no {ok} {now()}"); return 0
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    n = 0
    saved, args.arms = args.arms, []   # adoption covers every wanted A5 cell, whatever --arms restricts the RUN to
    try:
        cands = list(wanted(args, root, prog).values())
    finally:
        args.arms = saved
    for c in cands:
        src = c3_adoptable(c)
        if src is None or c.done() or c.state == "florida":
            continue
        dst = root / "cells" / c.dirname()
        dst.mkdir(parents=True, exist_ok=True)
        bad = []
        for f in sorted(p for p in src.iterdir() if p.is_file()):
            shutil.copy2(f, dst / f.name)
            if sha(f) != sha(dst / f.name):
                bad.append(f.name)
        if bad:
            shutil.rmtree(dst)
            ledger(f"{c.tag} ADOPT_FROM_C3 FAILED: sha256 mismatch {bad}; copy removed {now()}")
            continue
        n += 1
        ledger(f"{c.tag} ADOPTED_FROM_C3 {src} -> {dst} files={len(list(dst.iterdir()))} sha256 equal (identity: {ok.read_text().strip()[:80]}) {now()}")
    return n


def typical_wall(state):
    """mean wall of the campaign3 cells of this state (ledger END lines), seconds; None if none"""
    import statistics
    ov = dict(x.split("=") for x in os.environ.get("C4_WALLS", "").split(",") if "=" in x)   # e.g. measured MPS walls
    if state in ov:
        return float(ov[state])
    if not LEDGER.exists():
        return None
    w = [int(m.group(1)) for m in re.finditer(rf"^c3_eqw_\S+_{state}_p\d+s\d+ END rc=0 wall=(\d+)s", LEDGER.read_text(errors="replace"), re.M)]
    return statistics.median(w) if w else None


class HgiSeqJob(PfJob):
    """campaign4 "A limpa": background CPU job for a missing HGI-seq root (build_hgiseq_root.sh <state> <ss>, both lanes)."""

    def __init__(self, state, ss, cells_root=None):
        self.state, self.ss, self.t0 = state, ss, time.time()
        self.log = LOGS / f"hsjob_{state}_s{ss}.log"
        self.fh = open(self.log, "w")
        self.p = subprocess.Popen(["bash", str(SCR / "build_hgiseq_root.sh"), state, str(ss)], cwd=JW, stdout=self.fh,
                                  stderr=subprocess.STDOUT, start_new_session=True)
        ledger(f"CAMPAIGN HS BUILD START {state} ss={ss} {now()}")

    def poll(self):
        rc = self.p.poll()
        if rc is not None:
            self.fh.close()
            tail = " ; ".join(l.strip() for l in self.log.read_text(errors="replace").splitlines() if l.startswith("[hs]"))[-600:]
            ledger(f"CAMPAIGN HS BUILD END {self.state} ss={self.ss} rc={rc} wall={int(time.time() - self.t0)}s | {tail} {now()}")
        return rc


def perfold_ready(c):
    """every fold's input (category + next with next_region is checked by the build) and the engine reference exist"""
    if not c.perfold:
        return True
    folds = all((Path(c.perfold) / f"fold{k}" / "input" / "next.parquet").exists() for k in range(5))
    if c.arm in RARMS:
        folds = folds and all((Path(c.perfold) / f"fold{k}" / "region_input" / "next.parquet").exists() for k in range(5))
    return folds and (cell_input_dir(c) / "next.parquet").exists()


def link_family_roots(root, state, done_cells, fam_pairs=None):
    """families/<name>/<celldir>/<file> -> cells/<celldir>/<file> for every finished cell of the family's arms
    (only the pairs the family itself needs, when fam_pairs is given: an extra execution of a shared arm, run for
    another family, must not enter a family root whose ladder already closed)."""
    for fam in families(state):
        froot = root / "families" / fam["name"]
        allowed = None if fam_pairs is None else {tuple(x) for x in fam_pairs.get(fam["name"], {}).get("pairs", [])}
        for d in done_cells:
            if d.state != state or d.arm not in (fam["arm_a"], fam["arm_b"]):
                continue
            if allowed is not None and tuple(d.pair) not in allowed:
                continue
            src = root / "cells" / d.dirname()
            dst = froot / d.dirname()
            dst.mkdir(parents=True, exist_ok=True)
            for f in src.iterdir():
                if f.is_file() and not (dst / f.name).exists():
                    (dst / f.name).symlink_to(f)


def adopt(root, cells, prog):
    """Cells that finished while the driver was stopped: write their blind selection line and link their families."""
    led = LEDGER.read_text(errors="replace")
    for c in cells:
        if c.done() and f"{c.tag} END rc=" not in led and f"{c.tag} ADOPTED" not in led:
            res = c.root / "cells" / c.dirname() / "result.json"
            try:
                sel = [round(f["selection"]["value"], 6) for f in json.loads(res.read_text())["folds"]]
            except Exception as exc:  # noqa: BLE001
                sel = f"unreadable ({type(exc).__name__})"
            ledger(f"{c.tag} ADOPTED: finished while the driver was stopped (wall/epoch time not recorded) {now()}")
            ledger(f"{c.tag} INNER_SELECTION {sel} cell={res.parent}")
        if c.done() and not c.probe and c.clear_ckpt():   # finished cell: its fold checkpoint is dead weight
            ledger(f"{c.tag} FOLD_CKPT removed (cell already done) {now()}")
    for st in {c.state for c in cells}:
        link_family_roots(root, st, [c for c in cells if c.state == st and c.done()], prog.fams[st])


def input_signature(cell):
    """(next: rows + userid + next_category sequence, static: placeid->category) of a cell's inputs, as hashes."""
    import hashlib
    base = Path(cell.out) / ("fusion/" + cell.subdir if cell.subdir else cell.engine) / cell.state / "input"
    try:
        import pyarrow.parquet as pq
        cols = pq.ParquetFile(base / "next.parquet").schema.names
        if "next_region" not in cols:
            return None, "no next_region column (labels not written: G2 step)"
        n = pq.read_table(base / "next.parquet", columns=["userid", "next_category", "next_region"]).to_pandas().astype(str)
        kdir = Path(cell.static) if cell.static else base
        k = pq.read_table(kdir / "category.parquet", columns=["placeid", "category"]).to_pandas().astype(str)
        nr = json.loads((base / "next_region_map.json").read_text()).get("n_regions") if (base / "next_region_map.json").exists() else None
    except Exception as exc:  # noqa: BLE001
        return None, f"unreadable ({type(exc).__name__})"
    if nr is not None and nr != N_REGIONS[cell.state]:
        return None, f"n_regions {nr} != expected {N_REGIONS[cell.state]}"
    hn = hashlib.sha256(("|".join(n.userid) + "#" + "|".join(n.next_category) + "#" + "|".join(n.next_region)).encode()).hexdigest()[:12]
    k = k.sort_values("placeid", kind="mergesort")
    hk = hashlib.sha256(("|".join(k.placeid) + "#" + "|".join(k.category)).encode()).hexdigest()[:12]
    return (len(n), hn, len(k), hk), None


def input_guard(args, root, prog, states):
    """jisa 2026-10-09: before a state's first cell, every arm's inputs must match B0's (next: rows, userid,
    next_category; static: placeid -> category). Families whose two arms differ are held and logged."""
    for st in states:
        sig = {}
        for arm in arms_of(st):
            sig[arm], err = input_signature(Cell(args.regime, st, arm, pairs(st, 1)[0], root))
            if err:
                ledger(f"CAMPAIGN INPUT GUARD {st}: {arm} {err} (not judged)")
        refarm = "B0" if "B0" in sig else "B0s"   # final_b (2026-10-15) has no B0 arm; its baseline is B0s
        ref = sig.get(refarm)
        unjudged = sorted(a for a, v in sig.items() if v is None)
        if ref is None or unjudged:
            ledger(f"CAMPAIGN INPUT GUARD {st}: NOT JUDGED (unreadable: {unjudged or [refarm]}) {now()}")
            continue
        bad = sorted(a for a, v in sig.items() if v != ref)
        if not bad:
            ledger(f"CAMPAIGN INPUT GUARD {st}: OK ({len(sig)} arms aligned with {refarm}) {now()}")
            continue
        held = []
        for fam in families(st):
            a, b = sig.get(fam["arm_a"]), sig.get(fam["arm_b"])
            f = prog.fams[st][fam["name"]]
            if a is not None and b is not None and a != b and f["status"] == "open":
                f["status"] = "held: input misalignment (input guard)"
                held.append(fam["name"])
        prog.save()
        ledger(f"CAMPAIGN INPUT GUARD {st}: MISALIGNED vs {refarm}: {bad}; mixed families held: {held} {now()}")


def eligible(c, running, gate_large):
    if gate_large and c.large:
        return False
    busy = [r.cell for r in running]
    if c.big192 and any(b.big192 for b in busy):
        return False
    return not any((b.state, b.arm) == (c.state, c.arm) for b in busy)


def priority(c):
    """small states first (jisa: they take a freed slot before any large cell); among them rung-1 cells of EVERY
    small state before any higher-rung cell (jisa 2026-10-09 ~20:10: AZ/IST rung 1 before AL P=6, so FL/CA/TX open
    sooner); then state order, then the rung (position of the pair in the ladder order), then the arm order."""
    k = pairs(c.state, len(SEED_ORDER)).index(tuple(c.pair))
    return (c.large, k >= ESCADA[0], STATES.index(c.state), k, ARM_ORDER.index(c.arm))


class Progress:
    """Persistent per-family ladder state: runs_jisa/campaign/<regime>/progress.json.
    fams[state][family] = {"pairs": [[s, m], ...], "status": "open" | "closed: <verdict line>" | "stopped: <arm>" |
    "error: <msg>", "laddered_at": P or null}; dead[state] = [arms whose cell failed]; profiled = bool."""

    def __init__(self, root, states):
        self.path = root / "progress.json"
        d = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.fams = d.get("fams", {})
        self.dead = {k: set(v) for k, v in d.get("dead", {}).items()}
        self.profiled = d.get("profiled", False)
        REPRO_DONE.update(d.get("repro_done", []))
        GUARD_OFF.update(d.get("guard_off", []))
        for st in states:
            self.fams.setdefault(st, {})
            self.dead.setdefault(st, set())
            for fam in families(st):
                self.fams[st].setdefault(fam["name"], {"pairs": [list(p) for p in pairs(st, ESCADA[0])],
                                                       "status": "open", "laddered_at": None})
        self.save()

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fams": self.fams, "dead": {k: sorted(v) for k, v in self.dead.items()},
                                   "profiled": self.profiled, "guard_off": sorted(GUARD_OFF),
                                   "repro_done": sorted(REPRO_DONE)}, indent=1))
        tmp.replace(self.path)


def wanted(args, root, prog):
    """Every (state, arm, pair) an open family still needs, as Cells (done or not)."""
    out = {}
    for st in args.states:
        for fam in families(st):
            f = prog.fams[st][fam["name"]]
            if f["status"] != "open":
                continue
            for arm in (fam["arm_a"], fam["arm_b"]):
                if arm in prog.dead[st] or (args.arms and arm not in args.arms):   # --arms: restrict the lane (jisa 10-24)
                    continue
                for p in f["pairs"]:
                    out[(st, arm, tuple(p))] = Cell(args.regime, st, arm, tuple(p), root)
    return out


def ladder_family(args, root, prog, st, fam):
    f = prog.fams[st][fam["name"]]
    froot = root / "families" / fam["name"]
    out = subprocess.run([str(PY), "scripts/jisa/ladder.py", "--run-root", str(froot), "--state", st,
                          "--arm-a", fam["arm_a"], "--arm-b", fam["arm_b"],
                          *[x for t in fam.get("tasks", ["cat"]) for x in ("--task", t)],
                          "--margin", str(args.delta), "--folds", "5",
                          *(["--pair-base", str(PAIR_BASE[st])] if st in PAIR_BASE else [])],
                         cwd=JW, capture_output=True, text=True)
    f["laddered_at"] = len(f["pairs"])
    if out.returncode != 0:
        msg = (out.stderr.strip().splitlines() or ["?"])[-1][:200]
        f["status"] = f"error: {msg}"
        ledger(f"CAMPAIGN LADDER ERROR {fam['name']} {st} P={len(f['pairs'])}: {msg} (family blocked) {now()}")
        return
    lines = [l for l in out.stdout.strip().splitlines() if re.match(rf"{st}/(cat|reg):", l)]
    try:   # P and sd_ucl per task from the stamp (no deltas, no per-arm numbers are in it)
        ver = json.loads((froot / f"ladder_{st}.json").read_text())["veredito"]
        stamp = " ".join(f"[{t} P={v['execucoes']} sd_ucl={v['sd_ucl']:.4f}]" for t, v in sorted(ver.items()))
    except Exception as exc:  # noqa: BLE001
        stamp = f"[stamp unreadable: {type(exc).__name__}]"
    ledger(f"CAMPAIGN LADDER {fam['name']} {' | '.join(lines)} {stamp}")
    new = []
    for line in lines:   # next rung = union over the family's tasks
        m = re.search(r"run executions (\[\[.*\]\])", line)
        if m:
            new += [list(x) for x in json.loads(m.group(1))]
    pmax = int(os.environ.get("C4_PMAX", "0") or 0)   # author 2026-10-27: box lane capped at P=4 (JISA deadline)
    # cat and reg often ask for the same execution: dedupe (the union used to append [s, m] twice; harmless for ladder.py,
    # which counts executions on disk, but it inflated len(pairs) and so the C4_PMAX cap -- found 2026-10-28)
    new = [list(x) for x in dict.fromkeys(tuple(x) for x in new)]
    f["pairs"] = [list(x) for x in dict.fromkeys(tuple(x) for x in f["pairs"])]
    grow = [x for x in new if x not in f["pairs"]]
    if new and pmax and len(f["pairs"]) + len(grow) > pmax:
        f["status"] = f"capped: P={len(f['pairs'])} (C4_PMAX={pmax}); ladder said: {' | '.join(lines)}"
        ledger(f"CAMPAIGN LADDER CAP {fam['name']} {st}: P={len(f['pairs'])}, next rung refused by C4_PMAX={pmax} {now()}")
    elif new and st in args.hold_after_rung1:
        f["status"] = f"held: rung 1 only; ladder said: {' | '.join(lines)}"
    elif new:
        f["pairs"] += [x for x in sorted(new, key=lambda x: pairs(st, len(SEED_ORDER)).index(tuple(x)))
                       if x not in f["pairs"]]
    else:
        f["status"] = f"closed: {' | '.join(lines)}"


def make_probes(args):
    """jisa 2026-10-09 ~20:40 (author's information probes, outside every family): eqw B0 + A4_sphere AL at the first
    AL pair with --compile (MTL_COMPILE_DYNAMIC=1, a fresh per-cell inductor cache) into runs_jisa/scratch_compile/
    compile/, and with --compile --tf32 into scratch_compile/compile_tf32/."""
    out = []
    if getattr(args, "bf16_probes", False):
        # jisa 2026-10-09 ~23:00 (author, last probe): bf16 autocast instead of fp32, outside every family
        vroot = RUNS / "scratch_bf16"
        guard = ["mtl_loss=equal_weight nash=n/a shared_clip=on(2.2,flag) model_clip=0.0 amp_train=bfloat16-autocast",
                 "ce_class_weights={'task_a': False, 'task_b': False}"]
        for arm in ("B0", "A4_sphere"):
            out.append(Cell(args.regime, "alabama", arm, pairs("alabama", 1)[0], vroot, probe="bf16",
                            extra_env={"MTL_AUTOCAST_BF16": "1"}, guard=guard, drop_env=("MTL_DISABLE_AMP",)))
    if not args.compile_probes:
        return out
    for variant, extra in (("compile", ["--compile"]), ("compile_tf32", ["--compile", "--tf32"])):
        vroot = RUNS / "scratch_compile" / variant
        for arm in ("B0", "A4_sphere"):
            c = Cell(args.regime, "alabama", arm, pairs("alabama", 1)[0], vroot, probe=variant, extra_args=extra)
            c.extra_env = {"MTL_COMPILE_DYNAMIC": "1", "TORCHINDUCTOR_CACHE_DIR": str(vroot / "inductor_cache" / c.tag)}
            out.append(c)
    return out


def run(args, root, prog):
    """Event loop: launch by priority, ladder each family as soon as all its cells are done, plan its next rung."""
    running = []
    small = [s for s in args.states if s not in LARGE]

    def gate_large():
        if not args.large_after_small_rung1:
            return False
        for st in small:
            for a in arms_of(st):
                if a in prog.dead[st]:
                    continue
                for p in pairs(st, ESCADA[0]):
                    if not Cell(args.regime, st, a, p, root).done():
                        return True
        return False

    probes = make_probes(args)
    repros = repro_cells(args)
    nbr_jobs = {}          # (state, ss) -> NbrJob (running)
    nbr_failed = set()     # (state, ss) whose build failed
    gated = gate_large()
    while True:
        # 1. collect finished cells
        for r in list(running):
            if not r.tick(args.regime):
                r.p.wait()
                if r.cell.probe:   # a probe's guard failure kills only the probe, never the campaign
                    running.remove(r)
                    r.fh.close()
                    ledger(f"{r.cell.tag} PROBE ABORTED by its recipe guard (campaign continues) {now()}")
                    probes = [p for p in probes if p.tag != r.cell.tag]
                    continue
                ledger(f"CAMPAIGN STOPPED: recipe guard ({r.cell.tag}) {now()}")
                for o in running:
                    o.kill()
                return False
            if r.p.poll() is not None:
                running.remove(r)
                rc, cuda = r.finish()
                if rc == 0 and r.cell.arm == "A1b" and r.cell.state == "istanbul":
                    hf = Path(NBR) / f"s{r.cell.pair[0]}" / "mask_partition_hash_istanbul.txt"
                    try:
                        mh = hf.read_text().strip()
                        ch = json.loads((r.cell.root / "cells" / r.cell.dirname() / "result.json").read_text()).get("partition_hash", "")
                    except Exception as e:
                        mh, ch = "", f"unreadable ({type(e).__name__})"
                    if mh and mh == ch:
                        ledger(f"CAMPAIGN NBR HASH OK istanbul ss={r.cell.pair[0]}: mask {mh} == cell {ch}")
                    elif mh:
                        ledger(f"CAMPAIGN NBR HASH MISMATCH istanbul ss={r.cell.pair[0]}: mask {mh} != cell {ch}; A1b at Istanbul stopped")
                        prog.dead["istanbul"].add("A1b")
                        for fam in families("istanbul"):
                            if "A1b" in (fam["arm_a"], fam["arm_b"]) and prog.fams["istanbul"][fam["name"]]["status"] == "open":
                                prog.fams["istanbul"][fam["name"]]["status"] = "stopped: A1b nbr mask hash mismatch"
                        prog.save()
                if cuda:
                    ledger(f"CAMPAIGN STOPPED: {r.cell.tag} CUDA/driver error {now()}")
                    for o in running:
                        o.kill()
                    return False
                if rc != 0 and r.cell.tag not in GUARD_OFF and "[DEVICE-FINITE-GUARD]" in r.log.read_text(errors="replace"):
                    # jisa: non-finite step under the device guard -> the cell is invalid; re-run ONCE without the flag
                    GUARD_OFF.add(r.cell.tag)
                    stamp = time.strftime("%H%M%S")
                    for sub in ("cells", "static"):
                        part = r.cell.root / sub / r.cell.dirname()
                        if part.exists():
                            dst = r.cell.root / "cells_quarantine" / "guard_abort" / sub / f"{r.cell.dirname()}-{stamp}"
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            part.rename(dst)
                    r.cell.quarantine_ckpt("guard_abort")   # the guard-off re-run starts fresh (its env differs)
                    prog.save()
                    ledger(f"{r.cell.tag} GUARD ABORT: [DEVICE-FINITE-GUARD] in the log; cell invalid, re-runs once without "
                           f"MTL_DEVICE_FINITE_GUARD (partial export, if any, moved to cells_quarantine/guard_abort/) {now()}")
                    continue
                if (rc != 0 and r.cell.tag not in CKPT_RESET and r.cell.ckpt_dir().exists()
                        and FOLD_CKPT_MISMATCH in r.log.read_text(errors="replace")):
                    # train.py refused the cell's fold checkpoint (another argv/config/env/code): move it aside and let
                    # the cell re-run from fold 0 ONCE (no family stop); a second failure takes the normal path below.
                    CKPT_RESET.add(r.cell.tag)
                    q = r.cell.quarantine_ckpt("foldckpt_mismatch")
                    ledger(f"{r.cell.tag} FOLD_CKPT REFUSED (mismatch or unreadable state): checkpoint moved to {q}; the cell "
                           f"re-runs from fold 0 {now()}")
                    continue
                if rc != 0:
                    st, arm = r.cell.state, r.cell.arm
                    prog.dead[st].add(arm)
                    stopped = []
                    for fam in families(st):
                        if arm in (fam["arm_a"], fam["arm_b"]) and prog.fams[st][fam["name"]]["status"] == "open":
                            prog.fams[st][fam["name"]]["status"] = f"stopped: {arm} rc={rc}"
                            stopped.append(fam["name"])
                    prog.save()
                    ledger(f"CAMPAIGN FAMILY STOP {st}/{arm} rc={rc}: families {stopped} stop; others continue")
                elif r.cell.probe == "repro":
                    REPRO_DONE.add(r.cell.tag)
                    prog.save()
                elif not r.cell.probe:
                    link_family_roots(root, r.cell.state, [r.cell], prog.fams[r.cell.state])
        # 2. ladder every open family whose cells are all done and that has not been laddered at this P
        busy = {(r.cell.state, r.cell.arm, tuple(r.cell.pair)) for r in running}
        for st in args.states:
            for fam in families(st):
                f = prog.fams[st][fam["name"]]
                if f["status"] != "open" or f["laddered_at"] == len(f["pairs"]):
                    continue
                cells = [Cell(args.regime, st, a, tuple(p), root) for a in (fam["arm_a"], fam["arm_b"]) for p in f["pairs"]]
                if all(c.done() for c in cells) and not any((c.state, c.arm, tuple(c.pair)) in busy for c in cells):
                    link_family_roots(root, st, cells, prog.fams[st])
                    ladder_family(args, root, prog, st, fam)
                    prog.save()
        if gated and not gate_large():
            gated = False
            ledger(f"CAMPAIGN LARGE STATES OPEN (rung 1 of {small} complete) {now()}")
        # 3. what is left (probes first once rung 1 of the small states is complete: the natural pause before the
        #    large states; they are outside every family)
        todo = sorted((c for k, c in wanted(args, root, prog).items() if not c.done() and k not in busy), key=priority)
        skipped = [c for c in todo if cell_key(c) in SKIP_CELLS]
        if skipped:
            todo = [c for c in todo if c not in skipped]
            sk = sorted(c.tag for c in skipped)
            if sk != getattr(run, "_skipped", None) or time.time() - getattr(run, "_skipped_t", 0) > 3600:
                run._skipped, run._skipped_t = sk, time.time()
                ledger(f"CAMPAIGN SKIP_CELLS held (C4_SKIP_CELLS; families wait at that pair): {' '.join(sk)} {now()}")
        # A1b cells whose HGI-nbr root (s<split_seed>) is missing wait; the driver builds the root in the background
        for key, job in list(nbr_jobs.items()):
            rc = job.poll()
            if rc is not None:
                del nbr_jobs[key]
                if rc != 0:
                    nbr_failed.add(key)
                    st_, ss_ = key[0], key[1]
                    hit = set(STATIC_2C) if isinstance(job, C2Job) else (QARMS if isinstance(job, HgiSeqJob) else
                                                                         {"B0b"} if isinstance(job, PfJob) else {"A1b"})
                    what = ("phase-2c root build (ctx/DGI-nbr/HGI-ctx)" if isinstance(job, C2Job) else
                            "HGI-seq root build" if isinstance(job, HgiSeqJob) else
                    "per-fold DGI-nbr root build" if isinstance(job, PfJob) else "HGI-nbr build")
                    prog.dead[st_].update(hit)
                    for fam in families(st_):
                        if hit & {fam["arm_a"], fam["arm_b"]} and prog.fams[st_][fam["name"]]["status"] == "open":
                            prog.fams[st_][fam["name"]]["status"] = f"stopped: {what} ss={ss_} rc={rc}"
                    prog.save()
                    ledger(f"CAMPAIGN FAMILY STOP {st_}/{sorted(hit)}: {what} ss={ss_} failed rc={rc}")
        held = []
        # with C4_NO_BUILD_BESIDE_CELL, a build is admitted only when no cell runs AND no cell is ready to start this pass
        ready_any = any(not (c.perfold and not perfold_ready(c)) for c in todo)
        for c in todo:
            if c.perfold and not perfold_ready(c):   # campaign4: B0b / q arms wait for their per-fold root
                held.append(c)
                if c.arm in B4B | QBARMS:   # B4b / A4qb inputs come from their own builders only; the driver never builds them
                    continue
                key = (c.state, c.pair[0], "hs") if c.arm in QARMS else (c.state, c.pair[0])
                if key not in nbr_jobs and root_taken_elsewhere(c.state, c.pair[0], c.arm in QARMS):
                    continue   # held; another machine / builder owns this root (C4_REMOTE_ROOTS, REMOTE_LOCKS, lock)
                avail = int(open("/proc/meminfo").read().split("MemAvailable:")[1].split()[0]) // 1048576 \
                    if Path("/proc/meminfo").exists() else 999
                tx_running = any(k[0] == "texas" for k in nbr_jobs)
                tx_ok = (not nbr_jobs and avail >= 75) if key[0] == "texas" else (not tx_running)
                if not NO_BUILDS and key not in nbr_jobs and key not in nbr_failed and not (os.environ.get("C4_NO_BUILD_BESIDE_CELL") == "1" and (running or ready_any)) and len(nbr_jobs) < (1 if args.single_cell or any(r.cell.large for r in running) else 2 if running else 3) and avail >= 45 \
                        and tx_ok and all(k[1] != key[1] for k in nbr_jobs):
                    nbr_jobs[key] = (HgiSeqJob(c.state, c.pair[0], cells_root=c.root) if c.arm in QARMS
                                     else PfJob(*key, cells_root=c.root))
                continue
            if c.arm in STATIC_2C and not (Path(c.static) / "category.parquet").exists() or \
                    (c.extra and not (Path(c.extra) / "ctx.parquet").exists()):
                held.append(c)
                key = (c.state, c.pair[0])
                avail = int(open("/proc/meminfo").read().split("MemAvailable:")[1].split()[0]) // 1048576 \
                    if Path("/proc/meminfo").exists() else 999
                tx_running = any(k[0] == "texas" for k in nbr_jobs)
                tx_ok = (not nbr_jobs and avail >= 75) if key[0] == "texas" else (not tx_running)
                if not NO_BUILDS and key not in nbr_jobs and key not in nbr_failed and not (os.environ.get("C4_NO_BUILD_BESIDE_CELL") == "1" and (running or ready_any)) and len(nbr_jobs) < (1 if args.single_cell or any(r.cell.large for r in running) else 2 if running else 3) and avail >= 45 \
                        and tx_ok and all(k[1] != key[1] for k in nbr_jobs):
                    nbr_jobs[key] = C2Job(*key, cells_root=c.root)
                continue
            if c.arm == "A1b" and not (cell_input_dir(c) / "next.parquet").exists():
                held.append(c)
                key = (c.state, c.pair[0])
                avail = int(open("/proc/meminfo").read().split("MemAvailable:")[1].split()[0]) // 1048576 \
                    if Path("/proc/meminfo").exists() else 999
                # hgi_nbr_build.py keeps masks/builds/logs per ROOT (s<ss>), so at most one job per split seed at a time;
                # heat (jisa 2026-10-10): at most 2 NbrJobs while a GPU cell runs, 3 only with the GPU free;
                # 2026-10-15 (hotter box): at most 1 heavy CPU job beside a large-state cell (heat_guard.py pauses on top)
                # jisa 2026-10-11/12: a TEXAS NbrJob runs alone (no other NbrJob) and needs >= 75 GB free at start (its
                # orchestrator's [inputs] step peaked at 67 GB); while a TX job runs, nothing else starts
                tx_running = any(k[0] == "texas" for k in nbr_jobs)
                tx_ok = (not nbr_jobs and avail >= 75) if key[0] == "texas" else (not tx_running)   # 10-12: [inputs] peaked at 67 GB
                if not NO_BUILDS and key not in nbr_jobs and key not in nbr_failed and not (os.environ.get("C4_NO_BUILD_BESIDE_CELL") == "1" and (running or ready_any)) and len(nbr_jobs) < (1 if args.single_cell or any(r.cell.large for r in running) else 2 if running else 3) and avail >= 45 \
                        and tx_ok and all(k[1] != key[1] for k in nbr_jobs):
                    nbr_jobs[key] = NbrJob(*key, cells_root=c.root)
        todo = [c for c in todo if c not in held]
        if not gate_large():
            running_tags = {r.cell.tag for r in running}
            todo = [p for p in probes if not p.done() and p.tag not in running_tags] + todo
        # repro cells: large slot, one at a time, only once no large CAMPAIGN cell is wanted or running
        large_campaign_left = any(c.large for c in todo) or any(r.cell.large and r.cell.probe != "repro" for r in running)
        if not large_campaign_left and not any(r.cell.probe == "repro" and r.cell.large for r in running):
            nxt_r = next((c for c in repros if c.large and not c.done() and not any(r.cell.tag == c.tag for r in running)), None)
            if nxt_r is not None:
                todo = todo + [nxt_r]
        if args.repro_fl_now:
            running_tags = {r.cell.tag for r in running}
            todo = [c for c in repros if c.state == "florida" and not c.done() and c.tag not in running_tags] + todo
        if not todo and not running and not nbr_jobs and not held and not skipped:
            return True
        if (root / "DRAIN").exists():
            if not running:
                ledger(f"CAMPAIGN DRAINED ({len(todo)} cells still wanted) {now()}")
                sys.exit(0)
        else:
            # jisa 2026-10-15: <root>/HOLD_SMALL frees the small slot (no small cell starts, and the large states do not
            # take it either) so a side job can use the GPU; removing the file gives the slot back.
            hold = (root / "HOLD_SMALL").exists()
            if hold != getattr(run, "_hold", False):
                run._hold = hold
                ledger(f"CAMPAIGN HOLD_SMALL {'ON' if hold else 'OFF'} {now()}")
            # jisa/author 2026-10-15 (second crash): --single-cell = at most ONE GPU cell; <root>/HOLD_ALL = no cell starts
            # (a side job then runs alone on the box once the current cell ends); removing the file resumes the campaign.
            hold_all = (root / "HOLD_ALL").exists()
            if hold_all != getattr(run, "_hold_all", False):
                run._hold_all = hold_all
                ledger(f"CAMPAIGN HOLD_ALL {'ON' if hold_all else 'OFF'} {now()}")
            max_cells = 0 if hold_all else (1 if args.single_cell else 2)
            while len(running) < max_cells:
                # jisa 2026-10-09 ~22:50, "one of each": one slot always serves the large states (FL -> CA -> TX), the
                # other the small ones by priority; if one kind has nothing eligible, both slots go to the other kind.
                big = next((c for c in todo if c.large and eligible(c, running, gated)), None)
                sml = next((c for c in todo if not c.large and eligible(c, running, gated)), None)
                n_big = sum(r.cell.large for r in running)
                if hold:                       # at most one large cell; a small cell already running just finishes
                    sml = None
                    if n_big >= 1:
                        break
                if args.single_cell:             # one slot: priority order (small states first)
                    nxt = sml or big
                elif big is not None and n_big == 0:
                    nxt = big
                elif sml is not None and len(running) - n_big == 0:
                    nxt = sml
                else:
                    nxt = sml or big
                if nxt is None:
                    break
                todo.remove(nxt)
                prof = nxt.state == "florida" and not prog.profiled
                if prof:
                    prog.profiled = True
                    prog.save()
                running.append(Running(nxt, args.omp, prof))
        time.sleep(2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--regime", required=True, choices=sorted(REGIMES))
    ap.add_argument("--delta", required=True, type=float)
    ap.add_argument("--omp", type=int, default=16)
    ap.add_argument("--states", default=None, help="comma list, run in STATES order (default: the lane's states, C4_LANE)")
    ap.add_argument("--large-after-small-rung1", action="store_true",
                    help="large-state cells become eligible only once rung 1 of every selected small state is done")
    ap.add_argument("--compile-probes", action="store_true",
                    help="author's information probes (--compile, --compile --tf32) at the pause before the large states")
    ap.add_argument("--bf16-probes", action="store_true", help="author's last probe: eqw B0 + A4_sphere AL with bf16 autocast")
    ap.add_argument("--hold-after-rung1", default="", help="comma list of states whose families stop after rung 1")
    ap.add_argument("--repro-courb", action="store_true", help="author's CoUrb reproduction (published protocol, readable)")
    ap.add_argument("--repro-fl-now", action="store_true", help="the 3 FL repro cells run now on the small slot")
    ap.add_argument("--recipes-dir", default=str(RECIPES), help="phase-2 analysis recipes (families, delta, pair_base)")
    ap.add_argument("--recipes", default=None, help="recipe set name under recipes/jisa/ (e.g. phase2b); overrides --recipes-dir")
    ap.add_argument("--expect-al-pair-base", type=int, default=None,
                    help="refuse to run unless the recipes' Alabama pair_base equals this (jisa: 2000)")
    ap.add_argument("--single-cell", action="store_true",
                    help="at most ONE GPU cell at a time and at most one background build (author, 2026-10-15, after the 2nd crash)")
    ap.add_argument("--arms", default=None, help="comma list: run ONLY these arms (e.g. B0b); families still ladder only "
                    "once both of their arms are done")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    args.hold_after_rung1 = [x for x in args.hold_after_rung1.split(",") if x]
    args.arms = [x for x in (args.arms or "").split(",") if x]
    root = RUNS / "campaign4" / args.regime
    args.states = [s for s in STATES if s in (args.states or ",".join(LANE_STATES[LANE])).split(",")]
    # author 2026-11-02 (via jisa): C4_EXTRA_STATES=<comma list> lets this lane take states of the other lane, explicitly
    extra = [x for x in os.environ.get("C4_EXTRA_STATES", "").split(",") if x]
    off_lane = [s for s in args.states if s not in LANE_STATES[LANE] + extra]
    if extra or FAMILIES_ONLY or NO_BUILDS or SKIP_CELLS or REMOTE_ROOTS:
        ledger(f"CAMPAIGN LANE OVERRIDE lane={LANE} extra_states={extra} families_only={FAMILIES_ONLY} no_builds={NO_BUILDS} skip_cells={sorted(SKIP_CELLS)} remote_roots={sorted(REMOTE_ROOTS)} {now()}")
    if off_lane:   # whole states per machine: a lane never touches another lane's states
        print(f"REFUSED: states {off_lane} belong to the other lane (C4_LANE={LANE} owns {LANE_STATES[LANE]})"); return 1
    if args.recipes:
        args.recipes_dir = str(JW / "recipes" / "jisa" / args.recipes)
    load_recipes(args.recipes_dir)
    deltas = {f["delta"] for f in FAMILIES}
    problems = []
    if deltas != {args.delta}:
        problems.append(f"recipes' delta {sorted(deltas)} != --delta {args.delta}")
    if args.expect_al_pair_base is not None and PAIR_BASE.get("alabama", 0) != args.expect_al_pair_base:
        problems.append(f"recipes' Alabama pair_base {PAIR_BASE.get('alabama', 0)} != expected {args.expect_al_pair_base}")
    if args.dry_run:
        plan = {}
        for st in args.states:
            arms = [a for a in arms_of(st) if not args.arms or a in args.arms]
            cells = [Cell(args.regime, st, a, p, root) for a in arms for p in pairs(st, ESCADA[0])]
            inputs = {}
            for c in cells:
                base = Path(c.out) / ("fusion/" + c.subdir if c.subdir else c.engine) / st / "input"
                nx = base / "next.parquet"
                inputs[f"{c.arm}@p{c.pair[0]}"] = (str(base), "ok" if nx.exists() else "MISSING")
                if c.perfold:
                    inputs[f"{c.arm}@p{c.pair[0]}#perfold"] = (c.perfold, "ok" if perfold_ready(c) else "MISSING (PfJob builds it)")
                if c.extra:
                    ek = Path(c.extra) / "ctx.parquet"
                    inputs[f"{c.arm}@p{c.pair[0]}#extra"] = (c.extra, "ok" if ek.exists() else "MISSING")
                if c.static:
                    sk = Path(c.static) / "category.parquet"
                    inputs[f"{c.arm}@p{c.pair[0]}#static"] = (c.static, "ok" if sk.exists() else "MISSING")
                    if sk.exists() and (base / "category.parquet").exists():   # widths must match (jisa)
                        try:
                            import pyarrow.parquet as pq
                            w = lambda f: sum(1 for n in pq.ParquetFile(f).schema.names if n not in ("placeid", "category"))
                            ws, wq = w(sk), w(base / "category.parquet")
                            if ws != wq:
                                problems.append(f"{st}/{c.arm}: static width {ws} != sequential-arm width {wq}")
                        except Exception as exc:  # noqa: BLE001
                            problems.append(f"{st}/{c.arm}: width check failed ({type(exc).__name__})")
            adopt_ok = [c.dirname() for c in cells if c3_adoptable(c)]
            tw = typical_wall(st)
            to_run = len(cells) - len(adopt_ok)
            plan[st] = {"pairs": pairs(st, ESCADA[0]), "arms": arms, "families": [f["name"] for f in families(st)],
                        "cells": len(cells), "adoptable_from_campaign3": adopt_ok, "cells_to_run": to_run,
                        "typical_wall_s": tw, "est_wall_h": round(to_run * tw / 3600, 1) if tw else None,
                        "inputs": inputs}
        print(json.dumps({"arms_filter": args.arms, "lane": LANE, "base": BASE, "jw": str(JW), "regime": args.regime, "delta": args.delta, "pair_base": PAIR_BASE,
                          "families_total": len(FAMILIES), "rung1_cells": sum(v["cells"] for v in plan.values()),
                          "rung1_cells_to_run": sum(v["cells_to_run"] for v in plan.values()),
                          "a5_identity_ok": (root / "A5_IDENTITY_OK").exists(),
                          "rung1_est_wall_h_single_cell": round(sum(v["est_wall_h"] or 0 for v in plan.values()), 1),
                          "problems": problems, "plan": plan}, indent=1))
        return 0
    if problems:
        print("REFUSED: " + "; ".join(problems)); return 1
    if LANE == "box" and subprocess.call(["bash", str(SCR / "gate_check.sh"), "CAMPAIGN", str(LEDGER)]) != 0:
        return 1
    root.mkdir(parents=True, exist_ok=True)
    import hashlib
    md5 = lambda f: hashlib.md5((JW / f).read_bytes()).hexdigest() if (JW / f).exists() else "missing"
    ledger(f"CAMPAIGN RUN regime={args.regime} delta={args.delta} states={args.states} omp={args.omp} "
           f"large_after_small_rung1={args.large_after_small_rung1} single_cell={args.single_cell} precision=fp32 "
           f"env=MTL_DISABLE_AMP=1,MTL_DEFER_TRAIN_METRIC=1,MTL_STATE_COPY_ONCE=1,MTL_PINNED_INDEX=1,MTL_SKIP_PLOTS=1,"
           f"PYTHONHASHSEED=0,MTL_DEVICE_FINITE_GUARD=1,MTL_TRAIN_DIAGNOSTICS=1,MTL_GRAD_DIAG_EVERY=50 tasks=3 "
           f"pair_base={PAIR_BASE} families={len(FAMILIES)} recipes={args.recipes_dir} "
           f"mtl_eval={md5('src/training/runners/mtl_eval.py')} "
           f"train={md5('scripts/train.py')} mtl_cv={md5('src/training/runners/mtl_cv.py')} "
           f"recipe={md5('src/training/recipe.py')} export={md5('src/tracking/mtlcheck_export.py')} "
           f"ladder={md5('scripts/jisa/ladder.py')} best_tracker={md5('src/tracking/best_tracker.py')} "
           f"folds={md5('src/data/folds.py')} storage={md5('src/tracking/storage.py')} "
           f"driver={hashlib.md5(Path(__file__).read_bytes()).hexdigest()} lane={LANE} root={root} "
           f"fold_ckpt={int(FOLD_CKPT)} fold_ckpt_mod={md5('src/training/fold_ckpt.py')} {now()}")
    prog = Progress(root, args.states)
    started = {c.state for c in wanted(args, root, prog).values() if c.done()}
    input_guard(args, root, prog, [s for s in args.states if s not in started])
    adopt_from_c3(args, root, prog)   # campaign4: copy the identity-checked campaign3 A5 cells first
    adopt(root, list(wanted(args, root, prog).values()), prog)
    if SKIP_CELLS:   # Fable r24: a typo would silently reinstate the cell the list protects the box from
        unmatched = SKIP_CELLS - {cell_key(c) for c in wanted(args, root, prog).values()}
        if unmatched:
            ledger(f"CAMPAIGN SKIP_CELLS WARN unmatched (typo or closed family): {sorted(unmatched)} {now()}")
    if not run(args, root, prog):
        return 2
    ledger(f"CAMPAIGN ALL DONE regime={args.regime} {now()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
