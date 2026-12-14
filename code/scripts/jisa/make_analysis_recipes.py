#!/usr/bin/env python
"""Generate the JISA analysis recipes (`recipes/jisa/*.toml`) in mtlcheck's schema.

mtlcheck allows at most ONE headline test per task in a recipe (`eval/analysis.py::_validate`),
and every JISA comparison is on the same task (``cat`` = next category, macro-F1). So each
comparison is its own family and its own file — generated here from one table so the files cannot
drift apart. Arm names follow PLAN.md §2: B0, B0w, A1, A3 (no location encoder) and A2_<loc>,
A4_<loc>, A5_<loc> with loc ∈ LOCS.

Roles follow `mtlcheck compare`: ``arm_a`` is the REFERENCE, ``arm_b`` the arm UNDER TEST
(label ``cat:<arm_b>-vs-<arm_a>``). "A4 vs B0" means arm_b = A4, arm_a = B0.

δ is NOT known yet: it comes from the Alabama pilot (PLAN.md §7, decision 10) and must be frozen
BEFORE any `compare`. Until then the files carry ``delta = "PENDING: pilot"`` — a string, which
``analysis.load`` refuses (``float("PENDING: pilot")`` raises), so no reading can run on a
placeholder. Once the pilot registers δ, regenerate with ``--delta <δ>``; from then on the files
are frozen like any mtlcheck recipe (a new analysis is a new file, not an edit).

Every other value is inherited from mtlcheck ``recipes/analysis/v19_ladder.toml`` (protocol §2a/§3/
§5), with the reason in each file.

    python scripts/jisa/make_analysis_recipes.py                 # placeholder δ (committed state)
    python scripts/jisa/make_analysis_recipes.py --delta 0.6     # after the pilot

Phase 2 (JISA PLAN_FASE2: 3-task cells — static category, next category, next region)
--------------------------------------------------------------------------------------
``--phase2`` writes ONLY new files, under ``recipes/jisa/phase2/`` (the 19 frozen phase-1 files
above are never touched). Each phase-2 family declares TWO headline tests, ``cat`` (next-category
macro-F1, the 3-task cell's next head) and ``reg`` (next-region in-distribution Acc@10), because the
same cell carries both rows. mtlcheck's schema (``eval/analysis.py``) has ONE ``[margin] delta`` per
recipe (no per-task margin; unknown keys are refused) and at most one test per task, so the two
tests share δ, Holm runs over the two, and the ladder stamp (one ``margem``) covers both tasks.
δ_cat = 1.0 pp is registered (phase 1); δ_reg (1 pt of Acc@10 per the author, 2026-10-10) is
derived and registered by the W2.7 pilot. Until then every phase-2 file carries the PENDING
placeholder — ``analysis.load`` refuses it, so no reading can run on it::

    python scripts/jisa/make_analysis_recipes.py --phase2                    # PENDING (now)
    python scripts/jisa/make_analysis_recipes.py --phase2 --delta-reg 1.0    # after the pilot

A registered δ_reg different from δ_cat cannot live in one file and is refused: the families
would have to be split per task (one recipe and one run root per task), a protocol decision.

Phase 2b (G1 per-task leak correction: docs/studies/jisa_extension/gates/G1_vazamento.md)
----------------------------------------------------------------------------------------
``--phase2b`` writes ONLY new files, under ``recipes/jisa/phase2b/`` (phase 1 and phase 2 are never
touched). Same schema, tasks (cat + reg), δ rule and pair base as phase 2. The headline arm becomes
``A4s_<loc>``: the STATIC task reads the label-free (HGI-nolabel) table and the SEQUENTIAL task keeps
the category-aware one; ``A4n`` (both tasks label-free) and ``A1b`` (neighbour-masked) become leak
diagnostics. Every arm is declared once in ``ARMS_PHASE2B``::

    python scripts/jisa/make_analysis_recipes.py --phase2b                   # registered δ (1.0)

Phase 2c (G1-bis: fair per-task DGI baseline + fold-aware ctx block)
---------------------------------------------------------------------
``--phase2c`` writes ONLY new files, under ``recipes/jisa/phase2c/`` (phases 1, 2 and 2b are never
touched). Same schema, tasks, δ, pair base, LOCS and sphere-less states as phase 2b. It adds the arms
of ``ARMS_PHASE2C`` (B0s, B0c, A4c_<loc>, A4x_<loc>, A1x) to phase 2b's and reads three families:
p2c_fair (per-task DGI), p2c_ctx (ctx block on the static input) and p2c_hgix (ctx as HGI node
features). Phase 2c shares with 2b the cells of every arm that is not new (same pair, same regime);
2b and 2c do NOT both run as confirmatory in the final campaign — the author picks one set::

    python scripts/jisa/make_analysis_recipes.py --phase2c                   # registered δ (1.0)

Final set B (author, 2026-10-15: only corrected arms in the confirmatory campaign)
----------------------------------------------------------------------------------
``--final-b`` writes ONLY new files, under ``recipes/jisa/final_b/`` (every other recipe dir is never
touched). Same schema, tasks (cat + reg), δ, pair base, LOCS and sphere-less states as phase 2c. The set
keeps ONLY corrected arms (``FINAL_B_ARMS``): no arm that reads the published-DGI mechanism (B0, B0w) or
the original category-aware HGI (A1, A4_<loc>) on the static task, and none of the leak diagnostics (A1n,
A1b, A4n_<loc>, A4x_<loc>, A1x) — ``FINAL_B_EXCLUDED``, measured as readable diagnostics only. Families:
fb_main (A4s vs B0s = the headline; A4c vs B0c), fb_ctx (the ctx block on each side) and fb_abl (per-task
ablation); no fb_dim (B0w dropped). It supersedes final_a, phase 2b and phase 2c for the campaign::

    python scripts/jisa/make_analysis_recipes.py --final-b                   # registered δ (1.0)

Final set B + improved HGI (additive to final_b, author 2026-10-15)
-------------------------------------------------------------------
``--final-b-hgi`` writes ONLY new files, under ``recipes/jisa/final_b_hgi/`` (every other recipe dir is
never touched). It is ADDITIVE to final_b: run together with final_b in the same campaign root, it adds
ONE arm (``ARMS_FINAL_B_HGI``: ``A4r_<loc>``, the static input built on the HGI of the internal recipe
``hgi_ctx_recon``) and only the comparisons final_b does not make (no comparison is repeated). Same
schema, tasks, δ, pair base, LOCS and sphere-less states as final_b, so the cells it shares with final_b
(B0c, A4s_<loc>, A4c_<loc>) are the same cells. Families: fbh_main (A4r vs B0c) and fbh_hgi (A4r vs A4s,
A4r vs A4c)::

    python scripts/jisa/make_analysis_recipes.py --final-b-hgi               # registered δ (1.0)

Final set C, single source (author, 2026-10-23: docs/studies/jisa_extension/PLAN_FONTE_UNICA.md)
-------------------------------------------------------------------------------------------------
``--final-c`` writes ONLY new files, under ``recipes/jisa/final_c/`` (every other recipe dir is never
touched). Every arm: one table for all three tasks; no per-task inputs (``FINAL_C_ARMS``: B0b, A4n_<loc>,
A1n, A2n_<loc>, A3n, A5_<loc>; each declared meaning must say "both tasks"). The per-task arms and the
leaky/diagnostic ones are ``FINAL_C_EXCLUDED``. Families: fc_main (A4n vs B0b = the headline) and fc_abl.
Same schema, tasks (cat + reg), δ, pair base, LOCS and sphere-less states as final_b, which it SUPERSEDES
for the campaign::

    python scripts/jisa/make_analysis_recipes.py --final-c                   # registered δ (1.0)

Final set C + ctx_v2 (additive to final_c, conditional on the FL readable test)
-------------------------------------------------------------------------------
``--final-c-ctx`` writes ONLY new files, under ``recipes/jisa/final_c_ctx/``. ADDITIVE to final_c (same
campaign root): it adds A4v_<loc> (A4n_<loc> ‖ ctx_v2, 295-D) and B0v (B0b ‖ ctx_v2, 167-D), both
single-source, and reads only comparisons final_c does not make: fcx_main (A4v vs B0v) and fcx_ctx (A4v vs
A4n, B0v vs B0b). It enters the campaign only if the FL readable test justifies the ctx block::

    python scripts/jisa/make_analysis_recipes.py --final-c-ctx               # registered δ (1.0)

Final set D, single source with the clean HGI-seq (author, 2026-10-24: "A limpa")
---------------------------------------------------------------------------------
``--final-d`` writes ONLY new files, under ``recipes/jisa/final_d/`` (every other recipe dir is never
touched). One model per arm, its natural outputs: the HGI arms use HGI-seq read per fold (Delaunay +
consecutive-visit edges and label-free co-visitation features from fold k's training users only;
``hgi_nbr_build.py --users train --hgi-recipe hgi_seq --region-table``), the category tasks read its POI table
and the next-region task its region output (``--region-input-dir perfold``). Arms (``FINAL_D_ARMS``): B0b,
A4q_<loc> (headline), A1q, A2q_<loc>, A3q, A5_<loc>; each declared meaning must say "both tasks" or "all three
tasks". ``FINAL_D_EXCLUDED`` = final_c's exclusions + the HGI-nolabel arms (A4n_<loc>, A1n, A2n_<loc>, A3n:
transductive sequence channel). Families: fd_main (A4q vs B0b) and fd_abl. Same schema, tasks (cat + reg), δ,
pair base, LOCS and sphere-less states as final_c, which it SUPERSEDES for the campaign::

    python scripts/jisa/make_analysis_recipes.py --final-d                   # registered δ (1.0)
"""

from __future__ import annotations

import argparse
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "recipes" / "jisa"
PENDING = "PENDING: pilot"
#: δ registered by the Alabama pilot (PLAN.md §11, 2026-10-09): 2× the inner paired band top (1.4/2.0 pp)
#: and 2× the re-instantiation floor (0.8 pp) against the 1.0 pp ceiling → the ceiling. Registered
#: BEFORE any compare; changing it is a protocol amendment, not an edit.
REGISTERED_DELTA = 1.0
#: δ_reg registered 2026-10-10 (author: 1 Acc@10 point, the literature's convention; PLAN_FASE2 §Respostas).
#: mtlcheck holds ONE margin per recipe, so phase-2 families share δ = 1.0 across cat and reg.
REGISTERED_DELTA_REG = 1.0
LOCS = ("sphere", "siren", "space")
#: Per-state offset of the §2a ladder pair sequence (mtlcheck `[design] pair_base`, read by
#: `gates.assert_ladder` as `pilot.sementes(P, base=...)`). Alabama climbs from 1000 because the
#: pilot READ its base-0 pairs (0,0)/(7,7) in a declared diagnostic — docs/studies/jisa_extension/
#: PLAN.md §10. Single source: `scripts/jisa/ladder.py --pair-base` for a state must equal the value
#: here (absent state = 0), or `compare` refuses the family.
PAIR_BASE = {"alabama": 1000}

#: (experiment, arm under test, reference arm, what the comparison answers). One family each.
#: `{loc}` expands over LOCS.
COMPARISONS = (
    ("e1", "A4_{loc}", "B0", "ST-MTLNet vs the published MTLnet-DGI (reproduction)"),
    ("e1", "A4_{loc}", "A1", "adding location + time to HGI"),
    ("e1", "A4_{loc}", "A2_{loc}", "adding time to HGI + location"),
    ("e1", "A4_{loc}", "A3", "adding location to HGI + time"),
    ("e1", "A5_{loc}", "A4_{loc}", "removing HGI (the label-free arm; leak check V3)"),
    ("e2a", "A4_{loc}", "B0w", "ST-MTLNet vs a width-matched (192-D) DGI baseline"),
    ("e2a", "B0w", "B0", "width alone: DGI 192-D vs DGI 64-D"),
)


def families() -> list[dict]:
    """Every (experiment, arm_b, arm_a) family, expanded over LOCS, deduplicated, ordered."""
    out, seen = [], set()
    for exp, b, a, why in COMPARISONS:
        locs = LOCS if "{loc}" in b + a else (None,)
        for loc in locs:
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def _num(x: float) -> str:
    return repr(float(x))


def _pair_base_line() -> str:
    return "pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in sorted(PAIR_BASE.items())) + " }"


def render(fam: dict, delta: float | None) -> str:
    if delta is None:
        delta_line = f'delta = "{PENDING}"'
        sens_line = f'sensitivity = ["{PENDING}"]'
    else:
        if not delta > 0:
            raise SystemExit(f"--delta must be positive; got {delta}")
        sens = sorted({round(delta / 2, 6), float(delta), 1.0})
        delta_line = f"delta = {_num(delta)}"
        sens_line = "sensitivity = [" + ", ".join(_num(s) for s in sens) + "]"
    return f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py — edit the generator, not this file.
#
# JISA {fam['experiment'].upper()} family: {fam['why']}.
# One headline test (mtlcheck allows one per task); arm_a = reference, arm_b = under test.
# Schema: mtlcheck src/mtlcheck/eval/analysis.py; values inherited from
# mtlcheck recipes/analysis/v19_ladder.toml unless stated.

[analysis]
name = "{fam['name']}"
implements = "mtlcheck docs/plans/EVALUATION_PROTOCOL.md (JISA: docs/studies/jisa_extension/PLAN.md §7)"

[margin]
# δ in pp, re-derived for JISA by the Alabama pilot (PLAN.md §7, decision 10): 2× the top of the
# measured paired inner band; ≥ 2× the re-instantiation floor; ceiling 1 pp. v19's 0.4 pp is NOT
# reused. While it reads "{PENDING}" `analysis.load` refuses this file — no reading can run on a
# placeholder. The ladder stamp (scripts/jisa/ladder.py --margin) must carry the same δ.
# sensitivity = {{δ/2, δ, 1.0}} (the §3 appendix must contain δ; 1.0 = the external ceiling).
{delta_line}
{sens_line}

[intervals]
# §3: TOST with a 90% bootstrap CI inside (−δ, +δ); NI one-sided at 95%.
ni = 0.90
superiority = 0.95

[bootstrap]
replicates = 10000
permutations = 10000
seed = 0

[family]
# One test → Holm is the identity here; kept so the family declaration reads like v19's.
correction = "holm"
tests = [
    {{ task = "cat", arm_a = "{fam['arm_a']}", arm_b = "{fam['arm_b']}" }},
]

[escalation]
# §2a: each state measures its own dispersion on the inner validation (scripts/jisa/ladder.py).
sd_source = "self"
# Inert under "self"; required by the schema (v19_ladder value).
calibration_ratio = 3.0
sd_aggregation = "max"

# No [replicates] section, on purpose: under the ladder the executions are decided by the measured
# dispersion and checked by gates.assert_ladder (a rung, P−1 ≥ 2, same executions in both arms).

[design]
folds = 5
# §2a ladder pair base per state (absent = 0). Alabama's base-0 pairs were read by the pilot's
# declared diagnostic (PLAN.md §10), so its confirmatory family climbs (1000,1000),(1007,1007),….
# `scripts/jisa/ladder.py --pair-base` must equal this for the state; the stamp's `execucoes` and
# the cells on disk are both checked against it by `gates.assert_ladder`.
{_pair_base_line()}

[conjunction]
# §4a: the user-overlap precondition failed across the US states (24.5%); Bonferroni (v19 branch).
combiner = "bonferroni"

[diagnostics]
# v19 §6 PROJECTIONS, inherited unmeasured for JISA — to be re-published with measured values.
projected_half_width = [0.05, 0.30]
unpaired_benchmark = 0.5
mde_power = 0.80
"""


def filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_all(out: Path, delta: float | None) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in families():
        path = out / filename(fam)
        path.write_text(render(fam, delta))
        paths.append(path)
    return paths


# --------------------------------------------------------------------------- phase 2

OUT_PHASE2 = OUT / "phase2"
#: The tasks every phase-2 family reads (mtlcheck task names; one headline test each).
PHASE2_TASKS = ("cat", "reg")
#: Per-state ladder pair base for the phase-2 (3-task) families. Same rule as PAIR_BASE: a state
#: whose pairs were READ in a declared diagnostic climbs a shifted sequence. Alabama starts from
#: phase 1's 1000. OPEN (W2.7): if the AL 3-task pilot reads (1000,1000)/(1007,1007), the
#: confirmatory phase-2 base for alabama must move (e.g. 2000) BEFORE any phase-2 cell runs —
#: edit here and regenerate; `scripts/jisa/ladder.py --pair-base` must match it.
#: Phase 2 (3 tasks) climbs Alabama at base 2000: base 0 pairs were read in the 2-task pilot and the
#: 3-task pilot, base 1000 pairs in the frozen 2-task campaign (PLAN_FASE2 adenda 2026-10-10).
PAIR_BASE_PHASE2 = {"alabama": 2000}

#: Phase-2 arms (PLAN_FASE2 "Arms da campanha final"): B0, B0w, A1 (current HGI), A1n (HGI-nolabel),
#: A1b (HGI-nbr), A2n_<loc>, A3n, A4_<loc> (current HGI, reference), A4n_<loc> (the headline:
#: ST-MTLNet with HGI-nolabel), A5_<loc>. AZ/IST have no *_sphere cells (a family is read only
#: where both of its arms exist). PROPOSED family set — PLAN_FASE2 lists the arms, not the
#: comparisons; this mirrors phase 1 with A4n as the headline arm plus the leak-correction
#: contrasts (G1). To be confirmed at G3, before any phase-2 cell is read.
PHASE2_COMPARISONS = (
    ("p2e1", "A4n_{loc}", "B0", "ST-MTLNet (HGI-nolabel) vs the published MTLnet-DGI"),
    ("p2e1", "A4n_{loc}", "A1n", "adding location + time to HGI-nolabel"),
    ("p2e1", "A4n_{loc}", "A2n_{loc}", "adding time to HGI-nolabel + location"),
    ("p2e1", "A4n_{loc}", "A3n", "adding location to HGI-nolabel + time"),
    ("p2e1", "A5_{loc}", "A4n_{loc}", "removing HGI-nolabel (the label-free arm)"),
    ("p2e2a", "A4n_{loc}", "B0w", "ST-MTLNet (HGI-nolabel) vs a width-matched (192-D) DGI baseline"),
    ("p2e2a", "B0w", "B0", "width alone: DGI 192-D vs DGI 64-D (3-task cells)"),
    ("p2leak", "A4n_{loc}", "A4_{loc}", "leak correction on the headline arm: HGI-nolabel vs current HGI"),
    ("p2leak", "A1n", "A1", "leak correction (a): HGI-nolabel vs current HGI, HGI alone"),
    ("p2leak", "A1b", "A1", "leak correction (b): HGI-nbr vs current HGI, HGI alone"),
)


def phase2_families() -> list[dict]:
    """Every phase-2 (experiment, arm_b, arm_a) family, expanded over LOCS, deduplicated."""
    out, seen = [], set()
    for exp, b, a, why in PHASE2_COMPARISONS:
        locs = LOCS if "{loc}" in b + a else (None,)
        for loc in locs:
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def _pair_base_line_phase2() -> str:
    return ("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                          sorted(PAIR_BASE_PHASE2.items())) + " }")


def phase2_delta(delta_reg: float | None, delta_cat: float = REGISTERED_DELTA) -> float | None:
    """The one δ a phase-2 file can carry: None (PENDING) until δ_reg is registered; refused when
    δ_reg differs from δ_cat (mtlcheck has one margin per recipe and per ladder stamp)."""
    if delta_reg is None:
        return None
    if not delta_reg > 0:
        raise SystemExit(f"--delta-reg must be positive; got {delta_reg}")
    if float(delta_reg) != float(delta_cat):
        raise SystemExit(
            f"δ_reg={delta_reg} != δ_cat={delta_cat}: mtlcheck's analysis recipe has ONE "
            f"[margin] delta for all its tests (and the ladder stamp one margem), so a cat+reg "
            f"family cannot carry two margins. Splitting the families per task (one recipe and one "
            f"run root per task) is a protocol decision for the author, not a generator default.")
    return float(delta_reg)


def render_phase2(fam: dict, delta: float | None) -> str:
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --phase2 — edit the generator, not this file.
#
# JISA phase 2 ({fam['experiment'].upper()}) family: {fam['why']}.
""",
        implements="PLAN_FASE2.md W2.6",
        design_comment="""\
# §2a ladder pair base per state for the PHASE-2 families (absent = 0); see PAIR_BASE_PHASE2 in
# the generator. `scripts/jisa/ladder.py --pair-base` must equal this for the state.""",
        pair_base_line=_pair_base_line_phase2())


def _render_3task(fam: dict, delta: float | None, *, header: str, implements: str,
                  design_comment: str, pair_base_line: str) -> str:
    """The body shared by the phase-2 and phase-2b (3-task, cat+reg) recipes; only the header, the
    `implements` pointer and the [design] comment/pair base differ."""
    if delta is None:
        delta_line = f'delta = "{PENDING}"'
        sens_line = f'sensitivity = ["{PENDING}"]'
    else:
        sens = sorted({round(delta / 2, 6), float(delta), 1.0})
        delta_line = f"delta = {_num(delta)}"
        sens_line = "sensitivity = [" + ", ".join(_num(s) for s in sens) + "]"
    tests = "\n".join(
        f'    {{ task = "{task}", arm_a = "{fam["arm_a"]}", arm_b = "{fam["arm_b"]}" }},'
        for task in PHASE2_TASKS)
    return f"""\
{header}# 3-task cells (static category, next category, next region). TWO headline tests, one per task
# (mtlcheck allows one per task): cat = next-category macro-F1, reg = next-region in-distribution
# Acc@10. arm_a = reference, arm_b = under test. Schema: mtlcheck src/mtlcheck/eval/analysis.py;
# values inherited from mtlcheck recipes/analysis/v19_ladder.toml unless stated.

[analysis]
name = "{fam['name']}"
implements = "mtlcheck docs/plans/EVALUATION_PROTOCOL.md (JISA: docs/studies/jisa_extension/{implements})"

[margin]
# ONE δ for both tests (the schema has no per-task margin). δ_cat = {_num(REGISTERED_DELTA)} pp (registered,
# phase 1, PLAN.md §11); δ_reg = 1 pt of Acc@10 (author, 2026-10-10), derived and registered by the
# W2.7 pilot by the same §7 chain. While it reads "{PENDING}" `analysis.load` refuses this file.
# The ladder stamp (scripts/jisa/ladder.py --task cat --task reg --margin) must carry the same δ.
# sensitivity = {{δ/2, δ, 1.0}} (the §3 appendix must contain δ; 1.0 = the external ceiling).
{delta_line}
{sens_line}

[intervals]
# §3: TOST with a 90% bootstrap CI inside (−δ, +δ); NI one-sided at 95%.
ni = 0.90
superiority = 0.95

[bootstrap]
replicates = 10000
permutations = 10000
seed = 0

[family]
# Two tests (cat, reg) -> Holm runs over both: the cat verdict is adjusted for the reg test
# (phase-1 families had one test each).
correction = "holm"
tests = [
{tests}
]

[escalation]
# §2a: each state measures its own dispersion on the inner validation (scripts/jisa/ladder.py,
# both tasks in one call).
sd_source = "self"
# Inert under "self"; required by the schema (v19_ladder value).
calibration_ratio = 3.0
sd_aggregation = "max"

# No [replicates] section, on purpose: under the ladder the executions are decided by the measured
# dispersion and checked by gates.assert_ladder (a rung, P−1 ≥ 2, same executions in both arms).

[design]
folds = 5
{design_comment}
{pair_base_line}

[conjunction]
# §4a: the user-overlap precondition failed across the US states (24.5%); Bonferroni (v19 branch).
combiner = "bonferroni"

[diagnostics]
# v19 §6 PROJECTIONS, inherited unmeasured for JISA — to be re-published with measured values.
projected_half_width = [0.05, 0.30]
unpaired_benchmark = 0.5
mde_power = 0.80
"""


def phase2_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_phase2(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in phase2_families():
        path = out / phase2_filename(fam)
        path.write_text(render_phase2(fam, delta))
        paths.append(path)
    return paths


# --------------------------------------------------------------------------- phase 2b

OUT_PHASE2B = OUT / "phase2b"
#: Phase 2b reads the same two tasks as phase 2.
PHASE2B_TASKS = PHASE2_TASKS
#: No Space2Vec arm in the 3-task campaign (the driver skips `space` families), so 2b does not
#: generate them at all.
LOCS_PHASE2B = ("sphere", "siren")
#: States without Sphere2Vec cells (EMBEDDING_RULES). NOT written into the recipes: mtlcheck's schema
#: has no per-state family list, so a recipe is state-agnostic and the campaign driver
#: (docs/studies/jisa_extension/scripts/campaign_v4.py: NO_SPHERE + families(state)) skips every
#: family with a `sphere` arm at these states. Mirrored here only for `phase2b_families(state=...)`.
NO_SPHERE_STATES = frozenset({"arizona", "istanbul"})
#: Phase 2b keeps Alabama at the phase-2 base (2000). The pair base guards against confirmatory pairs
#: already READ in a declared diagnostic; phase 2b reads none (no 2b pilot). Its per-task arms (A1s,
#: A2s_<loc>, A3s, A4s_<loc>) are new cells at those pairs. The arms it shares with phase 2 (B0, B0w, A1,
#: A1n, A1b, A4_<loc>, A4n_<loc>, A5_<loc>) give the SAME cells at the same pairs (same arm, state, pair,
#: regime) if the campaign reuses them: a second confirmatory family reading the same cell, not a
#: diagnostic, so it does not move the base — but then phase 2 and 2b are not independent families.
PAIR_BASE_PHASE2B = dict(PAIR_BASE_PHASE2)

_S_RULE = "static input = label-free table of the same preset on the hgin root; sequential input = the Q5 preset"
#: THE arm declaration of phase 2b (arm, one-line meaning); `{loc}` expands over LOCS_PHASE2B. Every
#: family arm must be declared here (`phase2b_families` refuses otherwise). Roots as in the driver:
#: Q5 = output_jisa_q5 (category-aware HGI), hgin = output_jisa_hgin (HGI-nolabel), nbr = output_jisa_nbr.
ARMS_PHASE2B = (
    ("B0", "published MTLnet-DGI: DGI 64-D, both tasks (Q5 root)"),
    ("B0w", "width-matched DGI 192-D, both tasks (Q5 dgi192 root)"),
    ("A1", "current HGI 64-D, both tasks (Q5 root; category-aware, the leak reference)"),
    ("A1n", "HGI-nolabel 64-D, both tasks (hgin root; leak diagnostic)"),
    ("A1b", "HGI-nbr 64-D, neighbour-masked per split seed, both tasks (nbr root; leak diagnostic)"),
    ("A1s", f"per-task HGI 64-D: {_S_RULE} (hgi)"),
    ("A2s_{loc}", f"per-task HGI‖{{loc}} 128-D: {_S_RULE} (courb_hgi_{{loc}})"),
    ("A3s", f"per-task HGI‖time 128-D: {_S_RULE} (courb_hgi_time)"),
    ("A4_{loc}", "ST-MTLNet with current HGI (HGI‖{loc}‖time, 192-D), both tasks (Q5 root; category-aware)"),
    ("A4n_{loc}", "ST-MTLNet with HGI-nolabel (192-D), both tasks (hgin root; leak diagnostic)"),
    ("A4s_{loc}", f"HEADLINE per-task ST-MTLNet 192-D: {_S_RULE} (courb_hgi_{{loc}}_time)"),
    ("A5_{loc}", "{loc}‖time without HGI, 128-D, both tasks (Q5 root; label-free by construction)"),
)

#: (experiment, arm under test, reference arm, what the comparison answers). One family each.
#: For the sequential task (next category) the p2b_leak contrasts read "what the category signal buys".
PHASE2B_COMPARISONS = (
    # headline
    ("p2b_e1", "A4s_{loc}", "B0", "per-task ST-MTLNet vs the published MTLnet-DGI"),
    ("p2b_e2a", "A4s_{loc}", "B0w", "per-task ST-MTLNet vs a width-matched (192-D) DGI baseline"),
    ("p2b_e2a", "B0w", "B0", "width alone: DGI 192-D vs DGI 64-D (3-task cells)"),
    # leak contrasts
    ("p2b_leak", "A4s_{loc}", "A4n_{loc}", "category-aware vs label-free sequential input (static label-free in both)"),
    ("p2b_leak", "A4_{loc}", "A4s_{loc}", "category-aware vs label-free static input (sequential category-aware in both)"),
    ("p2b_leak", "A1n", "A1", "leak correction (a): HGI-nolabel vs current HGI, HGI alone"),
    ("p2b_leak", "A1b", "A1", "leak correction (b): HGI-nbr vs current HGI, HGI alone"),
    # ablation on the per-task regime
    ("p2b_e1", "A4s_{loc}", "A1s", "adding location + time to per-task HGI"),
    ("p2b_e1", "A4s_{loc}", "A2s_{loc}", "adding time to per-task HGI + location"),
    ("p2b_e1", "A4s_{loc}", "A3s", "adding location to per-task HGI + time"),
    ("p2b_e1", "A5_{loc}", "A4s_{loc}", "removing per-task HGI (the label-free arm)"),
)


def phase2b_arms() -> dict[str, str]:
    """Declared phase-2b arms, expanded over LOCS_PHASE2B → {arm: meaning}."""
    out = {}
    for arm, meaning in ARMS_PHASE2B:
        for loc in (LOCS_PHASE2B if "{loc}" in arm else (None,)):
            out[arm.format(loc=loc)] = meaning.format(loc=loc)
    return out


def phase2b_families(state: str | None = None) -> list[dict]:
    """Every phase-2b family, expanded over LOCS_PHASE2B, deduplicated; with `state`, only the
    families the driver reads there (no `sphere` arm at NO_SPHERE_STATES)."""
    declared = phase2b_arms()
    out, seen = [], set()
    for exp, b, a, why in PHASE2B_COMPARISONS:
        for loc in (LOCS_PHASE2B if "{loc}" in b + a else (None,)):
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            undeclared = {arm_b, arm_a} - declared.keys()
            if undeclared:
                raise SystemExit(f"phase 2b family {exp} {arm_b} vs {arm_a}: arm(s) {sorted(undeclared)} "
                                 f"not in ARMS_PHASE2B")
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            if state in NO_SPHERE_STATES and "sphere" in arm_b + arm_a:
                continue
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def _pair_base_line_phase2b() -> str:
    return ("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                          sorted(PAIR_BASE_PHASE2B.items())) + " }")


def _comment_wrap(text: str, width: int = 100) -> str:
    """`text` as TOML comment lines of at most `width` characters (continuations indented)."""
    import textwrap
    return "\n".join(textwrap.wrap(text, width=width, initial_indent="# ",
                                    subsequent_indent="#     ", break_on_hyphens=False))


def render_phase2b(fam: dict, delta: float | None) -> str:
    arms = phase2b_arms()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --phase2b — edit the generator, not this file.
#
# JISA phase 2b ({fam['experiment'].upper()}) family: {fam['why']}.
{_comment_wrap(f"arm_b {fam['arm_b']}: {arms[fam['arm_b']]}.")}
{_comment_wrap(f"arm_a {fam['arm_a']}: {arms[fam['arm_a']]}.")}
# G1 per-task leak correction (docs/studies/jisa_extension/gates/G1_vazamento.md). States without
# Sphere2Vec cells (arizona, istanbul) do not read *_sphere families (the driver skips them).
""",
        implements="PLAN_FASE2.md W2.6 + gates/G1_vazamento.md, per-task correction",
        design_comment="""\
# §2a ladder pair base per state for the PHASE-2b families (absent = 0); see PAIR_BASE_PHASE2B in
# the generator (= phase 2's: no 2b pair was read in a diagnostic). `scripts/jisa/ladder.py
# --pair-base` must equal this for the state.""",
        pair_base_line=_pair_base_line_phase2b())


def phase2b_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_phase2b(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in phase2b_families():
        path = out / phase2b_filename(fam)
        path.write_text(render_phase2b(fam, delta))
        paths.append(path)
    return paths


# --------------------------------------------------------------------------- phase 2c

OUT_PHASE2C = OUT / "phase2c"
#: Phase 2c reads the same two tasks, LOCS and sphere-less states as phase 2b.
PHASE2C_TASKS = PHASE2B_TASKS
LOCS_PHASE2C = LOCS_PHASE2B
#: Phase 2c keeps phase 2b's pair base. Every 2c arm that is not new (B0, A1n, A4s_<loc>) is the SAME
#: cell as in 2b (same arm, state, pair, regime): 2b and 2c share those cells, so they are not
#: independent families, and the final campaign runs ONE of the two sets as confirmatory (the author
#: picks it). OPEN (G1-ter): the readable G1-ter cells (FL/CA/TX × B0s, B0c, A4c_siren, A4x_siren) are
#: a declared diagnostic; if they read pairs the confirmatory 2c ladder would climb at those states,
#: the base there must move (as Alabama's did) BEFORE any 2c cell is read — edit here and regenerate;
#: `scripts/jisa/ladder.py --pair-base` must match it.
PAIR_BASE_PHASE2C = dict(PAIR_BASE_PHASE2B)

_CTX_RULE = ("+ the fold-aware ctx block (103-D: temporal ⊕ co-visit categories from the fold's train "
             "labels ⊕ visitor profile ⊕ spatial density) appended to the static input only; sequential "
             "input zero-padded (train.py --static-extra-dir)")
#: THE declaration of the arms phase 2c ADDS to ARMS_PHASE2B (arm, one-line meaning); `{loc}` expands
#: over LOCS_PHASE2C. A 2c family may use any arm of ARMS_PHASE2B or of this table, nothing else
#: (`phase2c_families` refuses otherwise); the two tables may not share a name. Roots as in the
#: driver, plus dgi_nbr = output_jisa_dgi_nbr (DGI neighbour-masked per split seed, the B0b table).
ARMS_PHASE2C = (
    ("B0s", "per-task DGI 64-D, the fair baseline (DGI analogue of A4s): static input = the fold-masked "
            "neighbour DGI (B0b table, dgi_nbr root); sequential input = the published DGI (Q5 root)"),
    ("B0c", f"B0s {_CTX_RULE}; the ctx control (same block on the DGI)"),
    ("A4c_{loc}", f"A4s_{{loc}} {_CTX_RULE}"),
    ("A4x_{loc}", "static input = fusion(HGI-ctx ‖ {loc} ‖ time) 192-D, HGI-ctx = HGI whose node features "
                  "are the per-fold ctx block (hgi_nbr_build.py --features-dir, mode hgi_ctx); sequential "
                  "input = A4's (Q5 preset courb_hgi_{loc}_time, category-aware)"),
    ("A1x", "static input = HGI-ctx 64-D (per fold); sequential input = A1's (current HGI 64-D, Q5 root, "
            "category-aware)"),
)

#: (experiment, arm under test, reference arm, what the comparison answers). One family each.
#: `A4s_<loc> vs B0` is NOT here: it is phase 2b's p2b_e1 headline (same cells), not repeated.
PHASE2C_COMPARISONS = (
    # fair baseline: per-task DGI
    ("p2c_fair", "A4s_{loc}", "B0s", "per-task ST-MTLNet vs the per-task (fair) DGI"),
    ("p2c_fair", "B0s", "B0", "what the static-task leak was worth to the baseline: per-task vs published DGI"),
    # ctx block on the static input
    ("p2c_ctx", "A4c_{loc}", "B0c", "per-task ST-MTLNet + ctx vs per-task DGI + ctx (headline with controls)"),
    ("p2c_ctx", "A4c_{loc}", "A4s_{loc}", "adding the ctx block to the per-task ST-MTLNet"),
    ("p2c_ctx", "B0c", "B0s", "adding the ctx block to the per-task DGI"),
    ("p2c_ctx", "A4c_{loc}", "B0", "per-task ST-MTLNet + ctx vs the published MTLnet-DGI"),
    # ctx features inside the HGI (node features) instead of beside it
    ("p2c_hgix", "A4x_{loc}", "A4s_{loc}", "HGI-ctx vs label-free HGI in the static fusion"),
    ("p2c_hgix", "A4x_{loc}", "A4c_{loc}", "ctx inside the HGI (node features) vs beside it (appended block)"),
    ("p2c_hgix", "A1x", "A1n", "HGI-ctx vs HGI-nolabel on the static task, HGI alone"),
)


def phase2c_arms() -> dict[str, str]:
    """Arms a phase-2c family may use: ARMS_PHASE2B ∪ ARMS_PHASE2C, expanded over LOCS_PHASE2C."""
    out = dict(phase2b_arms())
    for arm, meaning in ARMS_PHASE2C:
        for loc in (LOCS_PHASE2C if "{loc}" in arm else (None,)):
            name = arm.format(loc=loc)
            if name in out:
                raise SystemExit(f"phase 2c arm {name} is already declared in ARMS_PHASE2B")
            out[name] = meaning.format(loc=loc)
    return out


def phase2c_new_arms() -> set[str]:
    """The arms phase 2c adds (ARMS_PHASE2C, expanded)."""
    return {arm.format(loc=loc) for arm, _ in ARMS_PHASE2C
            for loc in (LOCS_PHASE2C if "{loc}" in arm else (None,))}


def phase2c_families(state: str | None = None) -> list[dict]:
    """Every phase-2c family, expanded over LOCS_PHASE2C, deduplicated; with `state`, only the
    families the driver reads there (no `sphere` arm at NO_SPHERE_STATES)."""
    declared = phase2c_arms()
    out, seen = [], set()
    for exp, b, a, why in PHASE2C_COMPARISONS:
        for loc in (LOCS_PHASE2C if "{loc}" in b + a else (None,)):
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            undeclared = {arm_b, arm_a} - declared.keys()
            if undeclared:
                raise SystemExit(f"phase 2c family {exp} {arm_b} vs {arm_a}: arm(s) {sorted(undeclared)} "
                                 f"not in ARMS_PHASE2B or ARMS_PHASE2C")
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            if state in NO_SPHERE_STATES and "sphere" in arm_b + arm_a:
                continue
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def _pair_base_line_phase2c() -> str:
    return ("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                          sorted(PAIR_BASE_PHASE2C.items())) + " }")


def render_phase2c(fam: dict, delta: float | None) -> str:
    arms = phase2c_arms()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --phase2c — edit the generator, not this file.
#
# JISA phase 2c ({fam['experiment'].upper()}) family: {fam['why']}.
{_comment_wrap(f"arm_b {fam['arm_b']}: {arms[fam['arm_b']]}.")}
{_comment_wrap(f"arm_a {fam['arm_a']}: {arms[fam['arm_a']]}.")}
# G1-bis fair baseline + ctx block (docs/studies/jisa_extension/gates/G1bis_limpo_vs_limpo.md,
# CARTAS_NA_MANGA.md). Phase 2c shares with phase 2b the cells of every arm that is not new in 2c
# (same pair, same regime); 2b and 2c do NOT both run as confirmatory in the final campaign (the
# author picks one set). States without Sphere2Vec cells (arizona, istanbul) do not read *_sphere
# families (the driver skips them).
""",
        implements="PLAN_FASE2.md W2.6 + gates/G1bis_limpo_vs_limpo.md, fair baseline + ctx block",
        design_comment="""\
# §2a ladder pair base per state for the PHASE-2c families (absent = 0); see PAIR_BASE_PHASE2C in
# the generator (= phase 2b's; OPEN: moves at a state whose pairs a G1-ter diagnostic reads).
# `scripts/jisa/ladder.py --pair-base` must equal this for the state.""",
        pair_base_line=_pair_base_line_phase2c())


def phase2c_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_phase2c(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in phase2c_families():
        path = out / phase2c_filename(fam)
        path.write_text(render_phase2c(fam, delta))
        paths.append(path)
    return paths



# --------------------------------------------------------------------------- final set B

OUT_FINAL_B = OUT / "final_b"
#: Final set B reads the same two tasks, LOCS and sphere-less states as phase 2c.
FINAL_B_TASKS = PHASE2C_TASKS
LOCS_FINAL_B = LOCS_PHASE2C
#: Final set B keeps phase 2c's pair base (alabama 2000). Its arms are the same cells phases 2b/2c would
#: read at those pairs (same arm, state, pair, regime); final_b SUPERSEDES 2b, 2c and final_a, so each
#: cell is read by one confirmatory set only. `scripts/jisa/ladder.py --pair-base` must match it.
PAIR_BASE_FINAL_B = dict(PAIR_BASE_PHASE2C)
#: The campaign's states (docs/studies/jisa_extension/scripts/campaign_v4.py: STATES), for the per-state
#: family count only — a recipe is state-agnostic (the driver skips *_sphere families at NO_SPHERE_STATES).
FINAL_B_STATES = ("alabama", "arizona", "istanbul", "florida", "california", "texas")

#: THE arm set of final set B (author, 2026-10-15): corrected arms only, every one a 3-task cell. Meanings
#: are the one-liners already declared in ARMS_PHASE2B / ARMS_PHASE2C (not re-declared here). `{loc}`
#: expands over LOCS_FINAL_B.
FINAL_B_ARMS = ("B0s", "B0c", "A4s_{loc}", "A4c_{loc}", "A1s", "A2s_{loc}", "A3s", "A5_{loc}")
#: Arms OUT of the confirmatory campaign: the published DGI (B0) and its width control (B0w) read the
#: published-DGI mechanism on the static task; A1 and A4_<loc> read the original category-aware (leaky)
#: HGI on the static task; A1n, A1b, A4n_<loc>, A4x_<loc>, A1x are leak diagnostics. All were measured
#: as readable diagnostics. `final_b_families` refuses any of them.
FINAL_B_EXCLUDED = ("B0", "B0w", "A1", "A4_{loc}", "A1n", "A1b", "A4n_{loc}", "A4x_{loc}", "A1x")

#: (experiment, arm under test, reference arm, what the comparison answers). One family each.
#: No fb_dim family: the width-matched DGI (B0w) left with the published DGI.
FINAL_B_COMPARISONS = (
    # headline
    ("fb_main", "A4s_{loc}", "B0s", "HEADLINE: per-task ST-MTLNet vs the per-task (corrected) DGI baseline"),
    ("fb_main", "A4c_{loc}", "B0c", "per-task ST-MTLNet + ctx vs per-task DGI + ctx (the ctx block on both sides)"),
    # ctx block on the static input
    ("fb_ctx", "A4c_{loc}", "A4s_{loc}", "adding the ctx block to the per-task ST-MTLNet"),
    ("fb_ctx", "B0c", "B0s", "adding the ctx block to the per-task DGI"),
    # per-task ablation
    ("fb_abl", "A4s_{loc}", "A1s", "adding location + time to per-task HGI"),
    ("fb_abl", "A4s_{loc}", "A2s_{loc}", "adding time to per-task HGI + location"),
    ("fb_abl", "A4s_{loc}", "A3s", "adding location to per-task HGI + time"),
    ("fb_abl", "A5_{loc}", "A4s_{loc}", "removing per-task HGI (the loc + time arm, label-free by construction)"),
)


def _expand(names, locs) -> list[str]:
    return [n.format(loc=loc) for n in names for loc in (locs if "{loc}" in n else (None,))]


def final_b_arms() -> dict[str, str]:
    """The final-B arms, expanded over LOCS_FINAL_B → {arm: meaning}; meanings come from the phase-2b/2c
    declarations (an arm not declared there is refused, so a meaning cannot drift)."""
    declared = phase2c_arms()
    excluded = set(_expand(FINAL_B_EXCLUDED, LOCS_FINAL_B))
    out = {}
    for arm in _expand(FINAL_B_ARMS, LOCS_FINAL_B):
        if arm in excluded:
            raise SystemExit(f"final-B arm {arm} is in FINAL_B_EXCLUDED")
        if arm not in declared:
            raise SystemExit(f"final-B arm {arm} is not declared in ARMS_PHASE2B or ARMS_PHASE2C")
        out[arm] = declared[arm]
    return out


def final_b_families(state: str | None = None) -> list[dict]:
    """Every final-B family, expanded over LOCS_FINAL_B, deduplicated; with `state`, only the families
    the driver reads there (no `sphere` arm at NO_SPHERE_STATES)."""
    arms = final_b_arms()
    excluded = set(_expand(FINAL_B_EXCLUDED, LOCS_FINAL_B))
    out, seen = [], set()
    for exp, b, a, why in FINAL_B_COMPARISONS:
        for loc in (LOCS_FINAL_B if "{loc}" in b + a else (None,)):
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            if {arm_b, arm_a} & excluded:
                raise SystemExit(f"final-B family {exp} {arm_b} vs {arm_a}: arm(s) "
                                 f"{sorted({arm_b, arm_a} & excluded)} are in FINAL_B_EXCLUDED")
            undeclared = {arm_b, arm_a} - arms.keys()
            if undeclared:
                raise SystemExit(f"final-B family {exp} {arm_b} vs {arm_a}: arm(s) {sorted(undeclared)} "
                                 f"not in FINAL_B_ARMS")
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            if state in NO_SPHERE_STATES and "sphere" in arm_b + arm_a:
                continue
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def final_b_counts() -> dict[str, int]:
    """Families read per campaign state."""
    return {state: len(final_b_families(state)) for state in FINAL_B_STATES}


def _final_b_counts_text() -> str:
    by_n: dict[int, list[str]] = {}
    for state, n in final_b_counts().items():
        by_n.setdefault(n, []).append(state)
    return "; ".join(f"{n} at {', '.join(sorted(states))}" for n, states in sorted(by_n.items(), reverse=True))


_FINAL_B_RULE = (
    "Final confirmatory set B (author, 2026-10-15): corrected arms only, every one a 3-task cell. No arm "
    "here reads the published-DGI mechanism on the static task (B0, B0w) or the original category-aware "
    "(leaky) HGI on the static task (A1, A4_<loc>), and none of the leak diagnostics (A1n, A1b, A4n_<loc>, "
    "A4x_<loc>, A1x) is in the set: those were measured as readable diagnostics only. B0s/B0c keep the DGI "
    "table on the sequential task, where it is legitimate. This set SUPERSEDES final_a, phase2b and phase2c "
    "for the campaign. No dimension family (fb_dim): the width-matched DGI (B0w) is dropped.")


_FINAL_B_STATES_NOTE = ("Families per state: {counts}. States without Sphere2Vec cells (arizona, istanbul) "
                        "do not read *_sphere families (the driver skips them).")


def _pair_base_line_final_b() -> str:
    return ("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                          sorted(PAIR_BASE_FINAL_B.items())) + " }")


def render_final_b(fam: dict, delta: float | None) -> str:
    arms = final_b_arms()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --final-b — edit the generator, not this file.
#
# JISA final set B ({fam['experiment'].upper()}) family: {fam['why']}.
{_comment_wrap(f"arm_b {fam['arm_b']}: {arms[fam['arm_b']]}.")}
{_comment_wrap(f"arm_a {fam['arm_a']}: {arms[fam['arm_a']]}.")}
{_comment_wrap(_FINAL_B_RULE)}
{_comment_wrap(_FINAL_B_STATES_NOTE.format(counts=_final_b_counts_text()))}
""",
        implements="PLAN_FASE2.md W2.6 + gates/G1bis_limpo_vs_limpo.md, final set B (corrected arms only)",
        design_comment="""\
# §2a ladder pair base per state for the FINAL-B families (absent = 0); see PAIR_BASE_FINAL_B in the
# generator (= phase 2c's). final_b supersedes 2b/2c/final_a, so each cell is read by one confirmatory
# set only. `scripts/jisa/ladder.py --pair-base` must equal this for the state.""",
        pair_base_line=_pair_base_line_final_b())


def render_final_b_readme() -> str:
    arms = final_b_arms()
    lines = ["# final_b — the confirmatory set of the JISA campaign (author, 2026-10-15)", "",
             "GENERATED by `scripts/jisa/make_analysis_recipes.py --final-b` — edit the generator, not this file.",
             "", _FINAL_B_RULE, "", "## Arms", ""]
    lines += [f"- `{arm}`: {meaning}" for arm, meaning in arms.items()]
    lines += ["", "## Families (arm_b vs arm_a; tests cat + reg, δ = "
              f"{_num(REGISTERED_DELTA)}, pair_base {dict(sorted(PAIR_BASE_FINAL_B.items()))})", ""]
    lines += [f"- `{f['experiment']}` `{f['arm_b']}` vs `{f['arm_a']}`: {f['why']}" for f in final_b_families()]
    lines += ["", "## Families per state", ""]
    lines += [f"- {state}: {n}" for state, n in final_b_counts().items()]
    return "\n".join(lines) + "\n"


def final_b_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_final_b(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_b_families():
        path = out / final_b_filename(fam)
        path.write_text(render_final_b(fam, delta))
        paths.append(path)
    readme = out / "README.md"
    readme.write_text(render_final_b_readme())
    paths.append(readme)
    return paths


# --------------------------------------------------------------------------- final set B + improved HGI

OUT_FINAL_B_HGI = OUT / "final_b_hgi"
#: The improved-HGI set reads the same two tasks, LOCS and sphere-less states as final set B.
FINAL_B_HGI_TASKS = FINAL_B_TASKS
LOCS_FINAL_B_HGI = LOCS_FINAL_B
#: MUST equal final_b's pair base: the set is additive (same campaign root), and the B0c / A4s_<loc> /
#: A4c_<loc> cells it reads are final_b's cells at the same pairs; A4r_<loc> is a new cell at those pairs.
#: `scripts/jisa/ladder.py --pair-base` must match it.
PAIR_BASE_FINAL_B_HGI = dict(PAIR_BASE_FINAL_B)

#: THE declaration of the arm this set ADDS to FINAL_B_ARMS (arm, one-line meaning); `{loc}` expands over
#: LOCS_FINAL_B_HGI. A family may use any arm of final_b_arms() or of this table, nothing else; the
#: names may not collide with any arm declared for phases 2b/2c (ARMS_PHASE2B ∪ ARMS_PHASE2C).
#: Recipe definition: research/embeddings/hgi/feature_modes.py HGI_RECIPES["hgi_ctx_recon"].
ARMS_FINAL_B_HGI = (
    ("A4r_{loc}", "improved HGI, per-task ST-MTLNet 192-D: static input = fusion(HGI-recon ‖ {loc} ‖ time), "
                  "HGI-recon = HGI built per fold with the internal recipe hgi_ctx_recon (the fold-aware ctx "
                  "block as node features, no POI edges, feature reconstruction λ 1, 500 epochs; "
                  "hgi_nbr_build.py --features-dir --hgi-recipe hgi_ctx_recon); sequential input = the "
                  "published-HGI fusion, as A4s_{loc} (Q5 preset courb_hgi_{loc}_time)"),
)

#: (experiment, arm under test, reference arm, what the comparison answers). One family each. None may
#: repeat a final_b comparison (`final_b_hgi_families` refuses it, in either orientation).
FINAL_B_HGI_COMPARISONS = (
    # the fair pair: HGI with the ctx block vs DGI with the ctx block
    ("fbh_main", "A4r_{loc}", "B0c", "improved HGI (ctx as node features) vs per-task DGI + ctx: "
                                     "HGI with context vs DGI with context, the fair pair"),
    # what the improved HGI buys
    ("fbh_hgi", "A4r_{loc}", "A4s_{loc}", "what the improved HGI buys over the per-task ST-MTLNet "
                                          "(HGI-recon vs label-free HGI in the static fusion)"),
    ("fbh_hgi", "A4r_{loc}", "A4c_{loc}", "the ctx block inside the HGI (node features, improved HGI) vs "
                                          "beside it (appended to the static input)"),
)


def final_b_hgi_new_arms() -> dict[str, str]:
    """The arms this set adds (ARMS_FINAL_B_HGI, expanded over LOCS_FINAL_B_HGI) → {arm: meaning}."""
    taken = phase2c_arms().keys() | set(_expand(FINAL_B_EXCLUDED, LOCS))
    out = {}
    for arm, meaning in ARMS_FINAL_B_HGI:
        for loc in (LOCS_FINAL_B_HGI if "{loc}" in arm else (None,)):
            name = arm.format(loc=loc)
            if name in taken:
                raise SystemExit(f"final-B-HGI arm {name} is already declared in ARMS_PHASE2B, ARMS_PHASE2C "
                                 f"or FINAL_B_EXCLUDED")
            out[name] = meaning.format(loc=loc)
    return out


def final_b_hgi_arms() -> dict[str, str]:
    """Arms a final-B-HGI family may use: final_b_arms() ∪ ARMS_FINAL_B_HGI (expanded) → {arm: meaning}."""
    out = dict(final_b_arms())
    out.update(final_b_hgi_new_arms())
    return out


def final_b_hgi_families(state: str | None = None) -> list[dict]:
    """Every final-B-HGI family, expanded over LOCS_FINAL_B_HGI, deduplicated; with `state`, only the
    families the driver reads there (no `sphere` arm at NO_SPHERE_STATES)."""
    arms = final_b_hgi_arms()
    excluded = set(_expand(FINAL_B_EXCLUDED, LOCS))
    final_b_pairs = {frozenset((f["arm_b"], f["arm_a"])) for f in final_b_families()}
    out, seen = [], set()
    for exp, b, a, why in FINAL_B_HGI_COMPARISONS:
        for loc in (LOCS_FINAL_B_HGI if "{loc}" in b + a else (None,)):
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            if {arm_b, arm_a} & excluded:
                raise SystemExit(f"final-B-HGI family {exp} {arm_b} vs {arm_a}: arm(s) "
                                 f"{sorted({arm_b, arm_a} & excluded)} are in FINAL_B_EXCLUDED")
            undeclared = {arm_b, arm_a} - arms.keys()
            if undeclared:
                raise SystemExit(f"final-B-HGI family {exp} {arm_b} vs {arm_a}: arm(s) {sorted(undeclared)} "
                                 f"not in FINAL_B_ARMS or ARMS_FINAL_B_HGI")
            if frozenset((arm_b, arm_a)) in final_b_pairs:
                raise SystemExit(f"final-B-HGI family {exp} {arm_b} vs {arm_a}: final_b already reads this "
                                 f"comparison (the set is additive; no comparison is repeated)")
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            if state in NO_SPHERE_STATES and "sphere" in arm_b + arm_a:
                continue
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def final_b_hgi_counts() -> dict[str, int]:
    """Families read per campaign state (this set only; final_b's are on top)."""
    return {state: len(final_b_hgi_families(state)) for state in FINAL_B_STATES}


def _counts_text(counts: dict[str, int]) -> str:
    by_n: dict[int, list[str]] = {}
    for state, n in counts.items():
        by_n.setdefault(n, []).append(state)
    return "; ".join(f"{n} at {', '.join(sorted(states))}" for n, states in sorted(by_n.items(), reverse=True))


_FINAL_B_HGI_RULE = (
    "Final set B + improved HGI (author, 2026-10-15): ADDITIVE to final_b, to be run together with it in "
    "the same campaign root. It adds ONE arm, A4r_<loc> (the static input built on the HGI of the internal "
    "recipe hgi_ctx_recon), and reads only comparisons final_b does not make (none is repeated). It shares "
    "the B0c, A4s_<loc> and A4c_<loc> cells with final_b (same arm, state, pair, regime): the same cells, "
    "not new runs. Same tasks, δ, pair base and exclusions as final_b.")

_FINAL_B_HGI_STATES_NOTE = ("Families per state: {counts} (this set only, on top of final_b's {fb_counts}). "
                            "States without Sphere2Vec cells (arizona, istanbul) do not read *_sphere "
                            "families (the driver skips them).")


def _final_b_hgi_states_note() -> str:
    return _FINAL_B_HGI_STATES_NOTE.format(counts=_counts_text(final_b_hgi_counts()),
                                           fb_counts=_final_b_counts_text())


def _pair_base_line_final_b_hgi() -> str:
    return ("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                          sorted(PAIR_BASE_FINAL_B_HGI.items())) + " }")


def render_final_b_hgi(fam: dict, delta: float | None) -> str:
    arms = final_b_hgi_arms()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --final-b-hgi — edit the generator, not this file.
#
# JISA final set B + improved HGI ({fam['experiment'].upper()}) family: {fam['why']}.
{_comment_wrap(f"arm_b {fam['arm_b']}: {arms[fam['arm_b']]}.")}
{_comment_wrap(f"arm_a {fam['arm_a']}: {arms[fam['arm_a']]}.")}
{_comment_wrap(_FINAL_B_HGI_RULE)}
{_comment_wrap(_final_b_hgi_states_note())}
""",
        implements="PLAN_FASE2.md W2.6 + gates/G1bis_limpo_vs_limpo.md, final set B + improved HGI (additive)",
        design_comment="""\
# §2a ladder pair base per state for the FINAL-B-HGI families (absent = 0); see PAIR_BASE_FINAL_B_HGI
# in the generator (= final_b's: the set is additive and shares final_b's cells at the same pairs).
# `scripts/jisa/ladder.py --pair-base` must equal this for the state.""",
        pair_base_line=_pair_base_line_final_b_hgi())


def render_final_b_hgi_readme() -> str:
    new = final_b_hgi_new_arms()
    shared = sorted({a for f in final_b_hgi_families() for a in (f["arm_a"], f["arm_b"])} - new.keys())
    arms = final_b_hgi_arms()
    lines = ["# final_b_hgi — improved HGI, additive to final_b (author, 2026-10-15)", "",
             "GENERATED by `scripts/jisa/make_analysis_recipes.py --final-b-hgi` — edit the generator, not "
             "this file.", "", _FINAL_B_HGI_RULE, "", "## New arm", ""]
    lines += [f"- `{arm}`: {meaning}" for arm, meaning in new.items()]
    lines += ["", "## Arms shared with final_b (same cells)", ""]
    lines += [f"- `{arm}`: {arms[arm]}" for arm in shared]
    lines += ["", "## Families (arm_b vs arm_a; tests cat + reg, δ = "
              f"{_num(REGISTERED_DELTA)}, pair_base {dict(sorted(PAIR_BASE_FINAL_B_HGI.items()))})", ""]
    lines += [f"- `{f['experiment']}` `{f['arm_b']}` vs `{f['arm_a']}`: {f['why']}"
              for f in final_b_hgi_families()]
    lines += ["", "## Families per state (this set; final_b's on top)", ""]
    fb = final_b_counts()
    lines += [f"- {state}: {n} (final_b {fb[state]})" for state, n in final_b_hgi_counts().items()]
    return "\n".join(lines) + "\n"


def final_b_hgi_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_final_b_hgi(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_b_hgi_families():
        path = out / final_b_hgi_filename(fam)
        path.write_text(render_final_b_hgi(fam, delta))
        paths.append(path)
    readme = out / "README.md"
    readme.write_text(render_final_b_hgi_readme())
    paths.append(readme)
    return paths


# --------------------------------------------------------------------------- final set C (single source)

OUT_FINAL_C = OUT / "final_c"
#: Final set C reads the same two tasks, LOCS and sphere-less states as final set B.
FINAL_C_TASKS = FINAL_B_TASKS
LOCS_FINAL_C = LOCS_FINAL_B
FINAL_C_STATES = FINAL_B_STATES
#: Final set C keeps final_b's pair base (alabama 2000). final_c SUPERSEDES final_b for the campaign, so each
#: cell is read by one confirmatory set only. OPEN (PLAN_FONTE_UNICA.md, "Teste prévio"): the FL readable
#: test reads pair (0,0) of florida (S1 = A4n_siren, B0b, S3 = A4v_siren, S4 = B0v), which is on florida's
#: base-0 ladder; once it is read, florida's base must move (as Alabama's did) BEFORE any final_c /
#: final_c_ctx cell is read — edit here and regenerate; `scripts/jisa/ladder.py --pair-base` must match it.
PAIR_BASE_FINAL_C = dict(PAIR_BASE_FINAL_B)
# 2026-10-24: Florida pair (0,0) was consumed by a readable single-source diagnostic (S1 = A4n_siren
# at FL, outer values seen by the worker) → Florida climbs from base 2000 like Alabama. Readable cells
# use split seed 1000 (outside the base-2000 sequence 2000, 2007, 2001, 2100, 2013, 2003).
PAIR_BASE_FINAL_C["florida"] = 2000

#: The single-source marker: every final-C arm's declared one-liner must say its table feeds "both tasks"
#: (`final_c_arms` refuses an arm whose meaning does not). The per-task arms are declared as
#: "static input = …; sequential input = …" and never carry it.
SINGLE_SOURCE_MARK = "both tasks"

#: THE declaration of the final-C arms that no earlier table declares (arm, one-line meaning); `{loc}` expands
#: over LOCS_FINAL_C. B0b was only a static-task table (B0s's) until now; A2n_<loc> and A3n were phase-2
#: family arms without a declaration. The names may not collide with any arm declared for phases 2b/2c or
#: final_b_hgi. Roots and presets as in the driver (campaign_v4.py: HGIN, DNBR, ARMS).
ARMS_FINAL_C = (
    ("B0b", "fold-masked neighbour DGI 64-D, both tasks: the DGI whose neighbour categories are masked per "
            "split seed (dgi_nbr root, output_jisa_dgi_nbr/s<split_seed>; the table B0s reads on its static "
            "task)"),
    ("A2n_{loc}", "HGI-nolabel‖{loc} 128-D, both tasks (hgin root, preset courb_hgi_{loc})"),
    ("A3n", "HGI-nolabel‖time 128-D, both tasks (hgin root, preset courb_hgi_time)"),
)

#: THE arm set of final set C (author, 2026-10-23, PLAN_FONTE_UNICA.md): (arm, role in final_c). Meanings come
#: from ARMS_PHASE2B / ARMS_PHASE2C where an arm is declared there (A4n_<loc>, A1n, A5_<loc>: declared as
#: single-table arms, "both tasks") and from ARMS_FINAL_C otherwise; the role is final_c's.
FINAL_C_ARMS = (
    ("B0b", "the fair baseline"),
    ("A4n_{loc}", "HEADLINE, the corrected ST-MTLNet"),
    ("A1n", "ablation, HGI-nolabel alone"),
    ("A2n_{loc}", "ablation, HGI-nolabel + location"),
    ("A3n", "ablation, HGI-nolabel + time"),
    ("A5_{loc}", "control, location + time without HGI"),
)
#: Arms OUT of final set C. The per-task arms (A4s_<loc>, A4c_<loc>, B0s, B0c, A1s, A2s_<loc>, A3s) and the
#: per-task HGI-recon / HGI-ctx arms (A4r_<loc>, A4x_<loc>, A1x) give the two tasks different inputs, which
#: breaks the paper's premise (one source, n outputs). B0 and B0w (published DGI) and A1, A4_<loc> (original
#: category-aware HGI) are single-table but read a leaky table on the static task. A1b (HGI-nbr) is a
#: leak diagnostic outside the plan. All stay as findings with readable cells. `final_c_families` refuses
#: any of them.
FINAL_C_EXCLUDED_WHY = (
    (("A4s_{loc}", "A4c_{loc}", "B0s", "B0c", "A1s", "A2s_{loc}", "A3s"),
     "per-task inputs (the static and the sequential task read different tables): breaks the paper's "
     "premise, one source and n outputs"),
    (("A4r_{loc}", "A4x_{loc}", "A1x"),
     "per-task too (HGI-recon / HGI-ctx static input, a different sequential input): same reason"),
    (("B0", "B0w"), "the published DGI: one table, but leaky on the static task"),
    (("A1", "A4_{loc}"), "the original category-aware HGI: one table, but leaky on the static task"),
    (("A1b",), "HGI-nbr: a leak diagnostic outside PLAN_FONTE_UNICA.md"),
)
FINAL_C_EXCLUDED = tuple(arm for group, _ in FINAL_C_EXCLUDED_WHY for arm in group)

#: (experiment, arm under test, reference arm, what the comparison answers). One family each.
FINAL_C_COMPARISONS = (
    # headline
    ("fc_main", "A4n_{loc}", "B0b", "HEADLINE: the corrected ST-MTLNet vs the fold-masked neighbour DGI, "
                                    "one table for all tasks on both sides"),
    # ablation (single source on every arm)
    ("fc_abl", "A4n_{loc}", "A1n", "adding location + time to HGI-nolabel"),
    ("fc_abl", "A4n_{loc}", "A2n_{loc}", "adding time to HGI-nolabel + location"),
    ("fc_abl", "A4n_{loc}", "A3n", "adding location to HGI-nolabel + time"),
    ("fc_abl", "A5_{loc}", "A4n_{loc}", "removing HGI-nolabel (the loc + time arm, label-free by construction)"),
)


def _final_c_declared() -> dict[str, str]:
    """Every arm declared anywhere for the 3-task sets (2b, 2c, final_b_hgi, final_c), expanded → meaning."""
    out = dict(phase2c_arms())
    out.update(final_b_hgi_new_arms())
    for arm, meaning in ARMS_FINAL_C:
        for loc in (LOCS_FINAL_C if "{loc}" in arm else (None,)):
            name = arm.format(loc=loc)
            if name in out:
                raise SystemExit(f"final-C arm {name} is already declared in ARMS_PHASE2B, ARMS_PHASE2C or "
                                 f"ARMS_FINAL_B_HGI")
            out[name] = meaning.format(loc=loc)
    return out


def final_c_new_arms() -> dict[str, str]:
    """The arms ARMS_FINAL_C declares (expanded) → {arm: meaning}."""
    names = set(_expand([a for a, _ in ARMS_FINAL_C], LOCS_FINAL_C))
    return {k: v for k, v in _final_c_declared().items() if k in names}


def final_c_roles() -> dict[str, str]:
    """{arm: role in final_c}, expanded over LOCS_FINAL_C."""
    return {arm.format(loc=loc): role for arm, role in FINAL_C_ARMS
            for loc in (LOCS_FINAL_C if "{loc}" in arm else (None,))}


def final_c_arms() -> dict[str, str]:
    """The final-C arms, expanded over LOCS_FINAL_C → {arm: meaning}. Refuses an excluded arm, an undeclared
    arm and an arm whose declared meaning is not single-source (no "both tasks")."""
    declared = _final_c_declared()
    excluded = set(_expand(FINAL_C_EXCLUDED, LOCS))
    out = {}
    for arm in final_c_roles():
        if arm in excluded:
            raise SystemExit(f"final-C arm {arm} is in FINAL_C_EXCLUDED")
        if arm not in declared:
            raise SystemExit(f"final-C arm {arm} is not declared in ARMS_PHASE2B, ARMS_PHASE2C or ARMS_FINAL_C")
        if SINGLE_SOURCE_MARK not in declared[arm]:
            raise SystemExit(f"final-C arm {arm} is not single-source (its declared meaning does not feed "
                             f"'{SINGLE_SOURCE_MARK}'): {declared[arm]}")
        out[arm] = declared[arm]
    return out


def _single_source_families(comparisons, arms: dict[str, str], excluded: set[str], locs, label: str,
                            table: str, state: str | None, repeat_of: set | None = None,
                            excluded_table: str = "FINAL_C_EXCLUDED") -> list[dict]:
    out, seen = [], set()
    for exp, b, a, why in comparisons:
        for loc in (locs if "{loc}" in b + a else (None,)):
            arm_b, arm_a = b.format(loc=loc), a.format(loc=loc)
            if {arm_b, arm_a} & excluded:
                raise SystemExit(f"{label} family {exp} {arm_b} vs {arm_a}: arm(s) "
                                 f"{sorted({arm_b, arm_a} & excluded)} are in {excluded_table}")
            undeclared = {arm_b, arm_a} - arms.keys()
            if undeclared:
                raise SystemExit(f"{label} family {exp} {arm_b} vs {arm_a}: arm(s) {sorted(undeclared)} "
                                 f"not in {table}")
            if repeat_of is not None and frozenset((arm_b, arm_a)) in repeat_of:
                raise SystemExit(f"{label} family {exp} {arm_b} vs {arm_a}: final_c already reads this "
                                 f"comparison (the set is additive; no comparison is repeated)")
            if (exp, arm_b, arm_a) in seen:
                continue
            seen.add((exp, arm_b, arm_a))
            if state in NO_SPHERE_STATES and "sphere" in arm_b + arm_a:
                continue
            out.append({"experiment": exp, "arm_b": arm_b, "arm_a": arm_a, "why": why,
                        "name": f"jisa_{exp}_{arm_b}_vs_{arm_a}"})
    return out


def final_c_families(state: str | None = None) -> list[dict]:
    """Every final-C family, expanded over LOCS_FINAL_C, deduplicated; with `state`, only the families the
    driver reads there (no `sphere` arm at NO_SPHERE_STATES)."""
    return _single_source_families(FINAL_C_COMPARISONS, final_c_arms(), set(_expand(FINAL_C_EXCLUDED, LOCS)),
                                   LOCS_FINAL_C, "final-C", "FINAL_C_ARMS", state)


def final_c_counts() -> dict[str, int]:
    """Families read per campaign state."""
    return {state: len(final_c_families(state)) for state in FINAL_C_STATES}


_FINAL_C_RULE = (
    "Final confirmatory set C, single source (author, 2026-10-23; docs/studies/jisa_extension/"
    "PLAN_FONTE_UNICA.md). Every arm: one table for all three tasks; no per-task inputs. Each arm has ONE "
    "embedding model (for the ST-MTLNet, the fixed fusion of its three encoders is that model: one table per "
    "place); the static task reads the place's vector, the sequential and region tasks read the window of 9 "
    "vectors of the visited places, and the DGI baseline (B0b) does the same. Excluded, and why: the per-task "
    "arms (A4s_<loc>, A4c_<loc>, B0s, B0c, A1s, A2s_<loc>, A3s) and the per-task HGI-recon / HGI-ctx arms "
    "(A4r_<loc>, A4x_<loc>, A1x) give the two tasks different inputs, which breaks the paper's premise (one "
    "source, n outputs); the published DGI (B0, B0w) and the original category-aware HGI (A1, A4_<loc>) read a "
    "leaky table on the static task; A1b (HGI-nbr) is a leak diagnostic outside the plan. They stay as "
    "findings with readable cells. This set SUPERSEDES final_b for the campaign. Meanings are the one-liners "
    "declared for phases 2b/2c where an arm is declared there (a 2b role tag inside one, e.g. 'leak "
    "diagnostic', is its phase-2b role); the final_c role is the bracketed one.")

_FINAL_C_STATES_NOTE = ("Families per state: {counts}. States without Sphere2Vec cells (arizona, istanbul) "
                        "do not read *_sphere families (the driver skips them).")

_FINAL_C_DESIGN_COMMENT = """\
# §2a ladder pair base per state for the FINAL-C families (absent = 0); see PAIR_BASE_FINAL_C in the
# generator (= final_b's). final_c supersedes final_b, so each cell is read by one confirmatory set only.
# OPEN: the FL readable test of PLAN_FONTE_UNICA.md reads florida's pair (0,0), on its base-0 ladder; once
# it is read, florida's base must move BEFORE any final_c / final_c_ctx cell is read (edit the generator
# and regenerate). `scripts/jisa/ladder.py --pair-base` must equal this for the state."""


def _arm_line(side: str, arm: str, roles: dict[str, str], arms: dict[str, str]) -> str:
    return _comment_wrap(f"{side} {arm} [{roles[arm]}]: {arms[arm]}.")


def render_final_c(fam: dict, delta: float | None) -> str:
    arms, roles = final_c_arms(), final_c_roles()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --final-c — edit the generator, not this file.
#
# JISA final set C ({fam['experiment'].upper()}) family: {fam['why']}.
{_arm_line("arm_b", fam['arm_b'], roles, arms)}
{_arm_line("arm_a", fam['arm_a'], roles, arms)}
{_comment_wrap(_FINAL_C_RULE)}
{_comment_wrap(_FINAL_C_STATES_NOTE.format(counts=_counts_text(final_c_counts())))}
""",
        implements="PLAN_FONTE_UNICA.md, final set C (single source)",
        design_comment=_FINAL_C_DESIGN_COMMENT,
        pair_base_line=("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                                     sorted(PAIR_BASE_FINAL_C.items())) + " }"))


def render_final_c_readme() -> str:
    arms, roles = final_c_arms(), final_c_roles()
    lines = ["# final_c — the single-source confirmatory set of the JISA campaign (author, 2026-10-23)", "",
             "GENERATED by `scripts/jisa/make_analysis_recipes.py --final-c` — edit the generator, not this file.",
             "", _FINAL_C_RULE, "", "## Arms", ""]
    lines += [f"- `{arm}` [{roles[arm]}]: {meaning}" for arm, meaning in arms.items()]
    lines += ["", "## Excluded arms", ""]
    lines += ["- " + ", ".join(f"`{a.replace('{loc}', '<loc>')}`" for a in group) + f": {why}"
              for group, why in FINAL_C_EXCLUDED_WHY]
    lines += ["", "## Families (arm_b vs arm_a; tests cat + reg, δ = "
              f"{_num(REGISTERED_DELTA)}, pair_base {dict(sorted(PAIR_BASE_FINAL_C.items()))})", ""]
    lines += [f"- `{f['experiment']}` `{f['arm_b']}` vs `{f['arm_a']}`: {f['why']}" for f in final_c_families()]
    lines += ["", "## Families per state", ""]
    lines += [f"- {state}: {n}" for state, n in final_c_counts().items()]
    lines += ["", "## Open", "", "- The FL readable test of PLAN_FONTE_UNICA.md reads florida's pair (0,0), on "
              "its base-0 ladder: once it is read, florida's pair base must move before any final_c cell is "
              "read (`PAIR_BASE_FINAL_C`, then regenerate)."]
    return "\n".join(lines) + "\n"


def final_c_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_final_c(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_c_families():
        path = out / final_c_filename(fam)
        path.write_text(render_final_c(fam, delta))
        paths.append(path)
    readme = out / "README.md"
    readme.write_text(render_final_c_readme())
    paths.append(readme)
    return paths


# --------------------------------------------------------------------------- final set C + ctx_v2

OUT_FINAL_C_CTX = OUT / "final_c_ctx"
FINAL_C_CTX_TASKS = FINAL_C_TASKS
LOCS_FINAL_C_CTX = LOCS_FINAL_C
#: MUST equal final_c's pair base: the set is additive (same campaign root) and the A4n_<loc> / B0b cells it
#: reads are final_c's cells at the same pairs; A4v_<loc> and B0v are new cells at those pairs (same OPEN as
#: final_c for florida). `scripts/jisa/ladder.py --pair-base` must match it.
PAIR_BASE_FINAL_C_CTX = dict(PAIR_BASE_FINAL_C)

_CTX_V2_RULE = ("the ctx_v2 block (103-D, scripts/jisa/ctx_build.py --users train; ctx_features."
                "LEGITIMACY_RULE_V2) appended: the fold-aware context block whose sequence operators and "
                "temporal block are built from the check-ins of fold k's TRAINING users only, with the labels "
                "of the static test places masked, so it is legitimate for both tasks (ctx_perfold/fold{k}."
                "parquet serves both tasks of fold k)")
#: THE declaration of the arms this set ADDS to FINAL_C_ARMS (arm, one-line meaning); `{loc}` expands over
#: LOCS_FINAL_C_CTX. The names may not collide with any declared arm (2b, 2c, final_b_hgi, final_c) nor with
#: FINAL_C_EXCLUDED. Every meaning must be single-source.
ARMS_FINAL_C_CTX = (
    ("A4v_{loc}", "A4n_{loc} ‖ ctx_v2, 295-D, both tasks: the HGI-nolabel‖{loc}‖time fusion (hgin root, preset "
                  "courb_hgi_{loc}_time) with " + _CTX_V2_RULE.replace("{k}", "{{k}}")),
    ("B0v", "B0b ‖ ctx_v2, 167-D, both tasks: the fold-masked neighbour DGI (dgi_nbr root) with "
            + _CTX_V2_RULE.replace("{k}", "{{k}}") + "; the ctx control"),
)
#: Roles in final_c_ctx.
FINAL_C_CTX_ROLES = (
    ("A4v_{loc}", "the corrected ST-MTLNet + ctx_v2"),
    ("B0v", "the fair baseline + ctx_v2, the ctx control"),
)

#: (experiment, arm under test, reference arm, what the comparison answers). None may repeat a final_c
#: comparison (`final_c_ctx_families` refuses it, in either orientation).
FINAL_C_CTX_COMPARISONS = (
    ("fcx_main", "A4v_{loc}", "B0v", "the corrected ST-MTLNet + ctx_v2 vs the fold-masked neighbour DGI + ctx_v2 "
                                     "(the ctx block on both sides)"),
    ("fcx_ctx", "A4v_{loc}", "A4n_{loc}", "adding the ctx_v2 block to the corrected ST-MTLNet"),
    ("fcx_ctx", "B0v", "B0b", "adding the ctx_v2 block to the fold-masked neighbour DGI"),
)


def final_c_ctx_new_arms() -> dict[str, str]:
    """The arms this set adds (ARMS_FINAL_C_CTX, expanded) → {arm: meaning}; refuses a taken name and a
    meaning that is not single-source."""
    taken = _final_c_declared().keys() | set(_expand(FINAL_C_EXCLUDED, LOCS))
    out = {}
    for arm, meaning in ARMS_FINAL_C_CTX:
        for loc in (LOCS_FINAL_C_CTX if "{loc}" in arm else (None,)):
            name = arm.format(loc=loc)
            if name in taken:
                raise SystemExit(f"final-C-ctx arm {name} is already declared (ARMS_PHASE2B, ARMS_PHASE2C, "
                                 f"ARMS_FINAL_B_HGI, ARMS_FINAL_C) or in FINAL_C_EXCLUDED")
            text = meaning.format(loc=loc)
            if SINGLE_SOURCE_MARK not in text:
                raise SystemExit(f"final-C-ctx arm {name} is not single-source: {text}")
            out[name] = text
    return out


def final_c_ctx_roles() -> dict[str, str]:
    out = dict(final_c_roles())
    out.update({arm.format(loc=loc): role for arm, role in FINAL_C_CTX_ROLES
                for loc in (LOCS_FINAL_C_CTX if "{loc}" in arm else (None,))})
    return out


def final_c_ctx_arms() -> dict[str, str]:
    """Arms a final-C-ctx family may use: final_c_arms() ∪ ARMS_FINAL_C_CTX (expanded) → {arm: meaning}."""
    out = dict(final_c_arms())
    out.update(final_c_ctx_new_arms())
    return out


def final_c_ctx_families(state: str | None = None) -> list[dict]:
    """Every final-C-ctx family, expanded, deduplicated; with `state`, only those the driver reads there."""
    final_c_pairs = {frozenset((f["arm_b"], f["arm_a"])) for f in final_c_families()}
    return _single_source_families(FINAL_C_CTX_COMPARISONS, final_c_ctx_arms(),
                                   set(_expand(FINAL_C_EXCLUDED, LOCS)), LOCS_FINAL_C_CTX, "final-C-ctx",
                                   "FINAL_C_ARMS or ARMS_FINAL_C_CTX", state, repeat_of=final_c_pairs)


def final_c_ctx_counts() -> dict[str, int]:
    """Families read per campaign state (this set only; final_c's are on top)."""
    return {state: len(final_c_ctx_families(state)) for state in FINAL_C_STATES}


_FINAL_C_CTX_RULE = (
    "Final set C + ctx_v2 (author, 2026-10-23; PLAN_FONTE_UNICA.md): ADDITIVE to final_c, to be run together "
    "with it in the same campaign root, and CONDITIONAL on the FL readable test (S1 = A4n_siren, B0b, S3 = "
    "A4v_siren, S4 = B0v; campaign protocol, pair (0,0)): it enters the campaign only if that test justifies "
    "the ctx block. It adds two arms, A4v_<loc> and B0v (the ctx_v2 block appended to the one table both "
    "tasks read), and reads only comparisons final_c does not make (none is repeated). It shares the "
    "A4n_<loc> and B0b cells with final_c (same arm, state, pair, regime): the same cells, not new runs. Same "
    "single-source rule (every arm: one table for all three tasks; no per-task inputs), tasks, δ, pair base "
    "and exclusions as final_c.")


def _final_c_ctx_states_note() -> str:
    return (f"Families per state: {_counts_text(final_c_ctx_counts())} (this set only, on top of final_c's "
            f"{_counts_text(final_c_counts())}). States without Sphere2Vec cells (arizona, istanbul) do not "
            f"read *_sphere families (the driver skips them).")


def render_final_c_ctx(fam: dict, delta: float | None) -> str:
    arms, roles = final_c_ctx_arms(), final_c_ctx_roles()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --final-c-ctx — edit the generator, not this file.
#
# JISA final set C + ctx_v2 ({fam['experiment'].upper()}) family: {fam['why']}.
{_arm_line("arm_b", fam['arm_b'], roles, arms)}
{_arm_line("arm_a", fam['arm_a'], roles, arms)}
{_comment_wrap(_FINAL_C_CTX_RULE)}
{_comment_wrap(_final_c_ctx_states_note())}
""",
        implements="PLAN_FONTE_UNICA.md, final set C + ctx_v2 (additive, conditional on the FL test)",
        design_comment="""\
# §2a ladder pair base per state for the FINAL-C-CTX families (absent = 0); see PAIR_BASE_FINAL_C_CTX in
# the generator (= final_c's: the set is additive and shares final_c's cells at the same pairs; same OPEN
# for florida). `scripts/jisa/ladder.py --pair-base` must equal this for the state.""",
        pair_base_line=("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                                     sorted(PAIR_BASE_FINAL_C_CTX.items())) + " }"))


def render_final_c_ctx_readme() -> str:
    new = final_c_ctx_new_arms()
    arms, roles = final_c_ctx_arms(), final_c_ctx_roles()
    shared = sorted({a for f in final_c_ctx_families() for a in (f["arm_a"], f["arm_b"])} - new.keys())
    lines = ["# final_c_ctx — ctx_v2, additive to final_c and conditional on the FL test (author, 2026-10-23)",
             "", "GENERATED by `scripts/jisa/make_analysis_recipes.py --final-c-ctx` — edit the generator, not "
             "this file.", "", _FINAL_C_CTX_RULE, "", "## New arms", ""]
    lines += [f"- `{arm}` [{roles[arm]}]: {meaning}" for arm, meaning in new.items()]
    lines += ["", "## Arms shared with final_c (same cells)", ""]
    lines += [f"- `{arm}` [{roles[arm]}]: {arms[arm]}" for arm in shared]
    lines += ["", "## Families (arm_b vs arm_a; tests cat + reg, δ = "
              f"{_num(REGISTERED_DELTA)}, pair_base {dict(sorted(PAIR_BASE_FINAL_C_CTX.items()))})", ""]
    lines += [f"- `{f['experiment']}` `{f['arm_b']}` vs `{f['arm_a']}`: {f['why']}"
              for f in final_c_ctx_families()]
    lines += ["", "## Families per state (this set; final_c's on top)", ""]
    fc = final_c_counts()
    lines += [f"- {state}: {n} (final_c {fc[state]})" for state, n in final_c_ctx_counts().items()]
    return "\n".join(lines) + "\n"


def final_c_ctx_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_final_c_ctx(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_c_ctx_families():
        path = out / final_c_ctx_filename(fam)
        path.write_text(render_final_c_ctx(fam, delta))
        paths.append(path)
    readme = out / "README.md"
    readme.write_text(render_final_c_ctx_readme())
    paths.append(readme)
    return paths


# --------------------------------------------------------------------------- final set D (clean HGI-seq, per fold)

OUT_FINAL_D = OUT / "final_d"
#: Final set D reads the same two tasks, LOCS and sphere-less states as final set C.
FINAL_D_TASKS = FINAL_C_TASKS
LOCS_FINAL_D = LOCS_FINAL_C
FINAL_D_STATES = FINAL_C_STATES
#: = final_c's pair base (alabama 2000, florida 2000). final_d SUPERSEDES final_c for the campaign, so each
#: cell is read by one confirmatory set only. The readable single-source cells at florida (S1–S7a, HGI-seq
#: included) used split seed 1000, outside the base-2000 sequence. `scripts/jisa/ladder.py --pair-base` must
#: match it.
PAIR_BASE_FINAL_D = dict(PAIR_BASE_FINAL_C)

#: The single-source marker of final set D: every arm's declared one-liner must say its one model feeds "both
#: tasks" (the final_c wording, kept by B0b and A5_<loc>) or "all three tasks" (the HGI-seq arms, whose one
#: model gives the category tasks its POI table and the region task its region output).
FINAL_D_SINGLE_SOURCE_MARKS = (SINGLE_SOURCE_MARK, "all three tasks")

_HGISEQ_RULE = (
    "one HGI-seq model per fold for all three tasks (hgi_nbr_build.py --users train --hgi-recipe hgi_seq "
    "--region-table: Delaunay + consecutive-visit edges and label-free co-visitation features built only from "
    "the training users of fold k; hgiseq root output_jisa_hgiseq/s<split_seed>, read per fold): the two "
    "category tasks read its POI table")

#: THE declaration of the final-D arms that no earlier table declares (arm, one-line meaning); `{loc}` expands
#: over LOCS_FINAL_D. B0b and A5_<loc> are NOT re-declared: their meanings are final_c's (ARMS_FINAL_C,
#: ARMS_PHASE2B). The names may not collide with any arm declared for phases 2b/2c, final_b_hgi, final_c or
#: final_c_ctx, nor with FINAL_D_EXCLUDED. Presets as in src/configs/embedding_fusion.py (courb_hgir_*: the
#: twin of courb_hgi_* with the HGI block swapped for the HGI region block).
ARMS_FINAL_D = (
    ("A4q_{loc}", "HGI-seq‖{loc}‖Time2Vec 192-D, " + _HGISEQ_RULE + " fused with {loc} and Time2Vec (preset "
                  "courb_hgi_{loc}_time), the next-region task reads the same build's region output ‖ {loc} ‖ "
                  "Time2Vec (preset courb_hgir_{loc}_time, --region-input-dir perfold)"),
    ("A1q", "HGI-seq alone 64-D, " + _HGISEQ_RULE + " (engine hgi), the next-region task reads the same "
            "build's 64-D region output (preset courb_hgir, --region-input-dir perfold)"),
    ("A2q_{loc}", "HGI-seq‖{loc} 128-D, " + _HGISEQ_RULE + " fused with {loc} (preset courb_hgi_{loc}), the "
                  "next-region task reads the same build's region output ‖ {loc} (preset courb_hgir_{loc}, "
                  "--region-input-dir perfold)"),
    ("A3q", "HGI-seq‖Time2Vec 128-D, " + _HGISEQ_RULE + " fused with Time2Vec (preset courb_hgi_time), the "
            "next-region task reads the same build's region output ‖ Time2Vec (preset courb_hgir_time, "
            "--region-input-dir perfold)"),
)

#: THE arm set of final set D (author, 2026-10-24, "A limpa"): (arm, role in final_d).
FINAL_D_ARMS = (
    ("B0b", "the fair baseline, read per fold"),
    ("A4q_{loc}", "HEADLINE, the corrected ST-MTLNet"),
    ("A1q", "ablation, HGI-seq alone"),
    ("A2q_{loc}", "ablation, HGI-seq + location"),
    ("A3q", "ablation, HGI-seq + time"),
    ("A5_{loc}", "control, location + time without HGI"),
)
#: Arms OUT of final set D: everything final_c excludes, plus final_c's own HGI-nolabel arms. `final_d_families`
#: refuses any of them.
FINAL_D_EXCLUDED_WHY = FINAL_C_EXCLUDED_WHY + (
    (("A4n_{loc}", "A1n", "A2n_{loc}", "A3n"),
     "label-free HGI built from all users' co-visits: transductive sequence channel; kept as a readable "
     "finding at parity"),
)
FINAL_D_EXCLUDED = tuple(arm for group, _ in FINAL_D_EXCLUDED_WHY for arm in group)

#: (experiment, arm under test, reference arm, what the comparison answers). One family each.
FINAL_D_COMPARISONS = (
    # headline
    ("fd_main", "A4q_{loc}", "B0b", "HEADLINE: the corrected ST-MTLNet (HGI-seq per fold, region task on the "
                                    "region output) vs the fold-masked neighbour DGI, one model per arm"),
    # ablation (single source on every arm, same HGI-seq build)
    ("fd_abl", "A4q_{loc}", "A1q", "adding location + time to HGI-seq"),
    ("fd_abl", "A4q_{loc}", "A2q_{loc}", "adding time to HGI-seq + location"),
    ("fd_abl", "A4q_{loc}", "A3q", "adding location to HGI-seq + time"),
    ("fd_abl", "A5_{loc}", "A4q_{loc}", "removing HGI-seq (the loc + time arm, label-free by construction)"),
)


def _final_d_taken() -> dict[str, str]:
    """Every arm declared for the earlier 3-task sets (2b, 2c, final_b_hgi, final_c, final_c_ctx) → meaning."""
    out = dict(_final_c_declared())
    out.update(final_c_ctx_new_arms())
    return out


def final_d_new_arms() -> dict[str, str]:
    """The arms ARMS_FINAL_D declares (expanded over LOCS_FINAL_D) → {arm: meaning}; refuses a taken name."""
    taken = _final_d_taken().keys() | set(_expand(FINAL_D_EXCLUDED, LOCS))
    out = {}
    for arm, meaning in ARMS_FINAL_D:
        for loc in (LOCS_FINAL_D if "{loc}" in arm else (None,)):
            name = arm.format(loc=loc)
            if name in taken or name in out:
                raise SystemExit(f"final-D arm {name} is already declared (ARMS_PHASE2B, ARMS_PHASE2C, "
                                 f"ARMS_FINAL_B_HGI, ARMS_FINAL_C, ARMS_FINAL_C_CTX) or in FINAL_D_EXCLUDED")
            out[name] = meaning.format(loc=loc)
    return out


def final_d_roles() -> dict[str, str]:
    """{arm: role in final_d}, expanded over LOCS_FINAL_D."""
    return {arm.format(loc=loc): role for arm, role in FINAL_D_ARMS
            for loc in (LOCS_FINAL_D if "{loc}" in arm else (None,))}


def final_d_arms() -> dict[str, str]:
    """The final-D arms, expanded over LOCS_FINAL_D → {arm: meaning}. Refuses an excluded arm, an undeclared
    arm and an arm whose declared meaning is not single-source (neither "both tasks" nor "all three tasks")."""
    declared = {**_final_d_taken(), **final_d_new_arms()}
    excluded = set(_expand(FINAL_D_EXCLUDED, LOCS))
    out = {}
    for arm in final_d_roles():
        if arm in excluded:
            raise SystemExit(f"final-D arm {arm} is in FINAL_D_EXCLUDED")
        if arm not in declared:
            raise SystemExit(f"final-D arm {arm} is not declared in ARMS_PHASE2B, ARMS_PHASE2C, ARMS_FINAL_C or "
                             f"ARMS_FINAL_D")
        if not any(mark in declared[arm] for mark in FINAL_D_SINGLE_SOURCE_MARKS):
            raise SystemExit(f"final-D arm {arm} is not single-source (its declared meaning feeds neither "
                             f"{' nor '.join(repr(m) for m in FINAL_D_SINGLE_SOURCE_MARKS)}): {declared[arm]}")
        out[arm] = declared[arm]
    return out


def final_d_families(state: str | None = None) -> list[dict]:
    """Every final-D family, expanded over LOCS_FINAL_D, deduplicated; with `state`, only the families the
    driver reads there (no `sphere` arm at NO_SPHERE_STATES)."""
    return _single_source_families(FINAL_D_COMPARISONS, final_d_arms(), set(_expand(FINAL_D_EXCLUDED, LOCS)),
                                   LOCS_FINAL_D, "final-D", "FINAL_D_ARMS", state,
                                   excluded_table="FINAL_D_EXCLUDED")


def final_d_counts() -> dict[str, int]:
    """Families read per campaign state."""
    return {state: len(final_d_families(state)) for state in FINAL_D_STATES}


_FINAL_D_RULE = (
    "Final confirmatory set D, single source with the clean corrected HGI (author, 2026-10-24, \"A limpa\"; "
    "docs/studies/jisa_extension/PLAN_FONTE_UNICA.md and log.md). Every arm: one embedding model for all "
    "three tasks; no per-task inputs. One model, natural outputs: the static and the next-category tasks "
    "read the model's POI table (the static task the place's vector, the sequential tasks the window of 9 "
    "vectors of the visited places) and the next-region task reads the model's region output where it has "
    "one (the HGI-seq arms); the DGI baseline (B0b) and the loc + time control (A5_<loc>) have no region "
    "output, so the region task reads their POI table, as in final_c. Per-fold reading rule: every encoder "
    "trained per fold is read per fold, B0b included: fold k's cell reads the tables of fold k's build "
    "(--perfold-input-dir), built from fold k's training users only, and the HGI-seq arms' region task reads "
    "the region output of the same fold build (--region-input-dir perfold); no assembled table is read for "
    "them. Excluded, and why: the per-task arms (A4s_<loc>, A4c_<loc>, B0s, B0c, A1s, A2s_<loc>, A3s) and the "
    "per-task HGI-recon / HGI-ctx arms (A4r_<loc>, A4x_<loc>, A1x) give the two tasks different inputs, which "
    "breaks the paper's premise (one source, n outputs); the published DGI (B0, B0w) and the original "
    "category-aware HGI (A1, A4_<loc>) read a leaky table on the static task; A1b (HGI-nbr) is a leak "
    "diagnostic outside the plan; the HGI-nolabel arms (A4n_<loc>, A1n, A2n_<loc>, A3n) are a label-free HGI "
    "built from all users' co-visits, a transductive sequence channel. They stay as findings with readable "
    "cells (A4n_<loc> as a readable finding at parity). final_d supersedes final_c for the campaign: each cell "
    "is read by one confirmatory set only. Meanings are the one-liners declared for phases 2b/2c and final_c "
    "where an arm is declared there (B0b, A5_<loc>); the final_d role is the bracketed one.")

_FINAL_D_STATES_NOTE = ("Families per state: {counts}. States without Sphere2Vec cells (arizona, istanbul) "
                        "do not read *_sphere families (the driver skips them).")

_FINAL_D_DESIGN_COMMENT = """\
# §2a ladder pair base per state for the FINAL-D families (absent = 0); see PAIR_BASE_FINAL_D in the
# generator (= final_c's). final_d supersedes final_c, so each cell is read by one confirmatory set only.
# Florida climbed to base 2000 on 2026-10-24 (its pair (0,0) was read by a single-source diagnostic); the
# readable single-source cells (HGI-seq included) used split seed 1000, outside the base-2000 sequence.
# `scripts/jisa/ladder.py --pair-base` must equal this for the state."""


def render_final_d(fam: dict, delta: float | None) -> str:
    arms, roles = final_d_arms(), final_d_roles()
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --final-d — edit the generator, not this file.
#
# JISA final set D ({fam['experiment'].upper()}) family: {fam['why']}.
{_arm_line("arm_b", fam['arm_b'], roles, arms)}
{_arm_line("arm_a", fam['arm_a'], roles, arms)}
{_comment_wrap(_FINAL_D_RULE)}
{_comment_wrap(_FINAL_D_STATES_NOTE.format(counts=_counts_text(final_d_counts())))}
""",
        implements="PLAN_FONTE_UNICA.md, final set D (single source, HGI-seq per fold)",
        design_comment=_FINAL_D_DESIGN_COMMENT,
        pair_base_line=("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                                     sorted(PAIR_BASE_FINAL_D.items())) + " }"))


def render_final_d_readme() -> str:
    arms, roles = final_d_arms(), final_d_roles()
    lines = ["# final_d — the single-source confirmatory set of the JISA campaign, clean HGI-seq per fold "
             "(author, 2026-10-24)", "",
             "GENERATED by `scripts/jisa/make_analysis_recipes.py --final-d` — edit the generator, not this file.",
             "", _FINAL_D_RULE, "", "## Arms", ""]
    lines += [f"- `{arm}` [{roles[arm]}]: {meaning}" for arm, meaning in arms.items()]
    lines += ["", "## Excluded arms", ""]
    lines += ["- " + ", ".join(f"`{a.replace('{loc}', '<loc>')}`" for a in group) + f": {why}"
              for group, why in FINAL_D_EXCLUDED_WHY]
    lines += ["", "## Families (arm_b vs arm_a; tests cat + reg, δ = "
              f"{_num(REGISTERED_DELTA)}, pair_base {dict(sorted(PAIR_BASE_FINAL_D.items()))})", ""]
    lines += [f"- `{f['experiment']}` `{f['arm_b']}` vs `{f['arm_a']}`: {f['why']}" for f in final_d_families()]
    lines += ["", "## Families per state", ""]
    lines += [f"- {state}: {n}" for state, n in final_d_counts().items()]
    return "\n".join(lines) + "\n"


def final_d_filename(fam: dict) -> str:
    return f"analysis_{fam['experiment']}_{fam['arm_b']}_vs_{fam['arm_a']}.toml"


def write_final_d(out: Path, delta_reg: float | None) -> list[Path]:
    delta = phase2_delta(delta_reg)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_d_families():
        path = out / final_d_filename(fam)
        path.write_text(render_final_d(fam, delta))
        paths.append(path)
    readme = out / "README.md"
    readme.write_text(render_final_d_readme())
    paths.append(readme)
    return paths

# --------------------------------------------------------------------------- final sets E and F (SECONDARY, post hoc)

OUT_FINAL_E = OUT / "final_e"
OUT_FINAL_F = OUT / "final_f"
#: Same tasks, LOCS, states, δ, ladder, reader and pair base as final set D: the A4q / B0b cells of final_d are
#: REUSED as comparators (declared sharing; see _FINAL_EF_SECONDARY).
FINAL_EF_TASKS = FINAL_D_TASKS
LOCS_FINAL_EF = LOCS_FINAL_D
FINAL_EF_STATES = FINAL_D_STATES
PAIR_BASE_FINAL_EF = dict(PAIR_BASE_FINAL_D)

#: THE declaration of the new arms (author, 2026-11-02, via jisa; plan of the Fable review approved by the author).
ARMS_FINAL_E = (
    ("B4b_{loc}", "DGI-nbr‖{loc}‖Time2Vec 192-D, one DGI-nbr model per fold for both tasks (the B0b table of the "
                  "cell's split seed, dgi_nbr root output_jisa_dgi_nbr_c4/<state>/s<split_seed>, read per fold) fused "
                  "with {loc} and Time2Vec (preset courb_dgi_{loc}_time, read per fold from perfold_b4b): the A4 "
                  "layout with the fold-masked neighbour DGI in the HGI slot; the region task reads the same table "
                  "(no region output, as B0b)"),
)
ARMS_FINAL_F = (
    ("A4qb_{loc}", "HGI-seq-nbr‖{loc}‖Time2Vec 192-D, one HGI-seq-nbr model per fold for all three tasks "
                   "(hgi_nbr_build.py --users train --hgi-recipe hgi_seq_nbr --region-table: Delaunay + "
                   "consecutive-visit edges of fold k's training users and the fold-masked neighbour-category "
                   "features of DGI-nbr, fold k's static-test POIs masked; hgiseqnbr root "
                   "output_jisa_hgiseqnbr_c4/<state>/s<split_seed>, read per fold; leak guard (a) passed per fold "
                   "build): the two category tasks read its POI table fused with {loc} and Time2Vec (preset "
                   "courb_hgi_{loc}_time), the next-region task reads the same build's region output ‖ {loc} ‖ "
                   "Time2Vec (preset courb_hgir_{loc}_time, --region-input-dir perfold)"),
)
FINAL_E_ARMS = (
    ("A4q_{loc}", "comparator from final_d (HEADLINE there), cells shared"),
    ("B4b_{loc}", "the DGI baseline in the A4 layout"),
    ("B0b", "comparator from final_d (the fair baseline there), cells shared"),
)
FINAL_F_ARMS = (
    ("A4qb_{loc}", "HGI-seq-nbr in the A4 layout"),
    ("B4b_{loc}", "the DGI baseline in the A4 layout (final_e), cells shared"),
    ("A4q_{loc}", "comparator from final_d (HEADLINE there), cells shared"),
)
FINAL_E_COMPARISONS = (
    ("fe_main", "A4q_{loc}", "B4b_{loc}", "SECONDARY (post hoc): the corrected ST-MTLNet vs the DGI baseline in the "
                                          "same A4 layout (location + time fused on both sides)"),
    ("fe_ctrl", "B4b_{loc}", "B0b", "SECONDARY (post hoc) control: what the A4 layout (location + time) adds to "
                                    "the DGI baseline"),
)
FINAL_F_COMPARISONS = (
    ("ff_main", "A4qb_{loc}", "B4b_{loc}", "SECONDARY (post hoc), symmetric headline: HGI-seq-nbr vs DGI-nbr, both "
                                           "with the same fold-masked neighbour-category features, in the same A4 "
                                           "layout"),
    ("ff_asym", "A4qb_{loc}", "A4q_{loc}", "SECONDARY (post hoc): neighbour-category vs covisit node features inside "
                                           "HGI-seq (same graph rule, same layout)"),
)
_FINAL_EF_SECONDARY = (
    "SECONDARY, POST-HOC sets (author, 2026-11-02, via jisa: the Fable review's plan, approved by the author). "
    "final_d stays the confirmatory set and is reported intact beside them; final_e and final_f are NOT part of "
    "the pre-registered co-primary count. Same schema, δ, ladder, reader and pair base as final_d. Shared cells, "
    "declared: final_e reuses final_d's A4q_<loc> and B0b cells as comparators, and final_f reuses final_d's "
    "A4q_<loc> and final_e's B4b_<loc> cells; a shared cell is read by more than one family across sets, so "
    "these verdicts are not independent of final_d's. Multiplicity: Holm across the two tests of each family "
    "(as every set) AND Holm across the families of each set, reported per set; nothing is pooled with final_d. "
    "Registered before any Florida read (QUEUE NOTE on the box).")
_FINAL_E_PREDICTIONS = ("Registered predictions (before any read): next-region: parity for fe_main and fe_ctrl; "
                        "next-category: fe_ctrl B4b_<loc> ≈ B0b ± 1 pp.")
_FINAL_F_PREDICTIONS = ("Registered predictions (before any read): next-category: ff_main A4qb_<loc> − B4b_<loc> ≈ "
                        "+0.5…+2 pp (G1bis); next-region: parity for ff_main and ff_asym.")


def _final_ef_taken() -> dict[str, str]:
    out = dict(_final_d_taken())
    out.update(final_d_new_arms())
    return out


def _new_arms(table, taken: dict, label: str) -> dict[str, str]:
    out = {}
    for arm, meaning in table:
        for loc in (LOCS_FINAL_EF if "{loc}" in arm else (None,)):
            name = arm.format(loc=loc)
            if name in taken or name in out:
                raise SystemExit(f"{label} arm {name} is already declared")
            out[name] = meaning.format(loc=loc)
    return out


def final_e_new_arms() -> dict[str, str]:
    return _new_arms(ARMS_FINAL_E, _final_ef_taken(), "final-E")


def final_f_new_arms() -> dict[str, str]:
    return _new_arms(ARMS_FINAL_F, {**_final_ef_taken(), **final_e_new_arms()}, "final-F")


def _roles(table) -> dict[str, str]:
    return {arm.format(loc=loc): role for arm, role in table for loc in (LOCS_FINAL_EF if "{loc}" in arm else (None,))}


def _arms_of(roles: dict[str, str], declared: dict[str, str], label: str) -> dict[str, str]:
    excluded = set(_expand(FINAL_D_EXCLUDED, LOCS))
    out = {}
    for arm in roles:
        if arm in excluded:
            raise SystemExit(f"{label} arm {arm} is in FINAL_D_EXCLUDED")
        if arm not in declared:
            raise SystemExit(f"{label} arm {arm} is not declared")
        if not any(mark in declared[arm] for mark in FINAL_D_SINGLE_SOURCE_MARKS):
            raise SystemExit(f"{label} arm {arm} is not single-source: {declared[arm]}")
        out[arm] = declared[arm]
    return out


def final_e_arms() -> dict[str, str]:
    return _arms_of(_roles(FINAL_E_ARMS), {**_final_ef_taken(), **final_e_new_arms()}, "final-E")


def final_f_arms() -> dict[str, str]:
    return _arms_of(_roles(FINAL_F_ARMS), {**_final_ef_taken(), **final_e_new_arms(), **final_f_new_arms()}, "final-F")


def final_e_families(state: str | None = None) -> list[dict]:
    return _single_source_families(FINAL_E_COMPARISONS, final_e_arms(), set(_expand(FINAL_D_EXCLUDED, LOCS)),
                                   LOCS_FINAL_EF, "final-E", "FINAL_E_ARMS", state, excluded_table="FINAL_D_EXCLUDED")


def final_f_families(state: str | None = None) -> list[dict]:
    return _single_source_families(FINAL_F_COMPARISONS, final_f_arms(), set(_expand(FINAL_D_EXCLUDED, LOCS)),
                                   LOCS_FINAL_EF, "final-F", "FINAL_F_ARMS", state, excluded_table="FINAL_D_EXCLUDED")


def final_e_counts() -> dict[str, int]:
    return {state: len(final_e_families(state)) for state in FINAL_EF_STATES}


def final_f_counts() -> dict[str, int]:
    return {state: len(final_f_families(state)) for state in FINAL_EF_STATES}


_FINAL_EF_DESIGN_COMMENT = """\
# §2a ladder pair base per state = final_d's (PAIR_BASE_FINAL_EF in the generator): this SECONDARY set reuses
# final_d's comparator cells at the same pairs (declared in the README). `scripts/jisa/ladder.py --pair-base`
# must equal this for the state."""


def _render_ef(fam, delta, *, letter, arms, roles, counts, predictions):
    return _render_3task(
        fam, delta,
        header=f"""\
# GENERATED by scripts/jisa/make_analysis_recipes.py --final-{letter} — edit the generator, not this file.
#
# JISA final set {letter.upper()} ({fam['experiment'].upper()}) family: {fam['why']}.
{_arm_line("arm_b", fam['arm_b'], roles, arms)}
{_arm_line("arm_a", fam['arm_a'], roles, arms)}
{_comment_wrap(_FINAL_EF_SECONDARY)}
{_comment_wrap(predictions)}
{_comment_wrap(_FINAL_D_STATES_NOTE.format(counts=_counts_text(counts)))}
""",
        implements=f"PLAN_FONTE_UNICA.md, final set {letter.upper()} (SECONDARY post-hoc set beside final_d)",
        design_comment=_FINAL_EF_DESIGN_COMMENT,
        pair_base_line=("pair_base = { " + ", ".join(f"{k} = {int(v)}" for k, v in
                                                     sorted(PAIR_BASE_FINAL_EF.items())) + " }"))


def _ef_readme(letter, title, arms, roles, families, counts, predictions) -> str:
    lines = [f"# final_{letter} — {title} (SECONDARY, post hoc; author 2026-11-02)", "",
             f"GENERATED by `scripts/jisa/make_analysis_recipes.py --final-{letter}` — edit the generator, not this file.",
             "", _FINAL_EF_SECONDARY, "", predictions, "", "## Arms", ""]
    lines += [f"- `{arm}` [{roles[arm]}]: {meaning}" for arm, meaning in arms.items()]
    lines += ["", "## Families (arm_b vs arm_a; tests cat + reg, δ = "
              f"{_num(REGISTERED_DELTA)}, pair_base {dict(sorted(PAIR_BASE_FINAL_EF.items()))})", ""]
    lines += [f"- `{f['experiment']}` `{f['arm_b']}` vs `{f['arm_a']}`: {f['why']}" for f in families]
    lines += ["", "## Families per state", ""]
    lines += [f"- {state}: {n}" for state, n in counts.items()]
    return "\n".join(lines) + "\n"


def write_final_e(out: Path, delta_reg: float | None) -> list[Path]:
    delta, arms, roles = phase2_delta(delta_reg), final_e_arms(), _roles(FINAL_E_ARMS)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_e_families():
        path = out / final_d_filename(fam)
        path.write_text(_render_ef(fam, delta, letter="e", arms=arms, roles=roles, counts=final_e_counts(),
                                   predictions=_FINAL_E_PREDICTIONS))
        paths.append(path)
    (out / "README.md").write_text(_ef_readme("e", "B4b, the DGI baseline in the A4 layout", arms, roles,
                                              final_e_families(), final_e_counts(), _FINAL_E_PREDICTIONS))
    return paths + [out / "README.md"]


def write_final_f(out: Path, delta_reg: float | None) -> list[Path]:
    delta, arms, roles = phase2_delta(delta_reg), final_f_arms(), _roles(FINAL_F_ARMS)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for fam in final_f_families():
        path = out / final_d_filename(fam)
        path.write_text(_render_ef(fam, delta, letter="f", arms=arms, roles=roles, counts=final_f_counts(),
                                   predictions=_FINAL_F_PREDICTIONS))
        paths.append(path)
    (out / "README.md").write_text(_ef_readme("f", "A4qb, HGI-seq-nbr in the A4 layout", arms, roles,
                                              final_f_families(), final_f_counts(), _FINAL_F_PREDICTIONS))
    return paths + [out / "README.md"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--delta", type=float, default=REGISTERED_DELTA,
                    help="δ in pp. Default = the margin registered by the Alabama pilot on 2026-10-09 "
                         "(docs/studies/jisa_extension/PLAN.md §11: 1.0 pp, the ceiling of the §7 "
                         "chain). Pass --delta 0 for the PENDING placeholder.")
    ap.add_argument("--out", type=Path, default=None,
                    help=f"default {OUT} (phase 1), {OUT_PHASE2} (--phase2), {OUT_PHASE2B} "
                         f"(--phase2b), {OUT_PHASE2C} (--phase2c), {OUT_FINAL_B} (--final-b), "
                         f"{OUT_FINAL_B_HGI} (--final-b-hgi), {OUT_FINAL_C} (--final-c), "
                         f"{OUT_FINAL_C_CTX} (--final-c-ctx) or {OUT_FINAL_D} (--final-d)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--phase2", action="store_true",
                      help="write the phase-2 (3-task, cat+reg) families instead, NEW files only")
    mode.add_argument("--phase2b", action="store_true",
                      help="write the phase-2b (G1 per-task correction, cat+reg) families, NEW files "
                           f"only (default out {OUT_PHASE2B})")
    mode.add_argument("--phase2c", action="store_true",
                      help="write the phase-2c (G1-bis fair DGI + ctx block, cat+reg) families, NEW "
                           f"files only (default out {OUT_PHASE2C})")
    mode.add_argument("--final-b", action="store_true",
                      help="write final set B (corrected arms only, cat+reg; supersedes final_a/2b/2c), "
                           f"NEW files only (default out {OUT_FINAL_B})")
    mode.add_argument("--final-b-hgi", action="store_true",
                      help="write the improved-HGI families (arm A4r_<loc>, cat+reg), ADDITIVE to final set B "
                           f"(same campaign root), NEW files only (default out {OUT_FINAL_B_HGI})")
    mode.add_argument("--final-c", action="store_true",
                      help="write final set C (single source: one table for all three tasks, cat+reg; supersedes "
                           f"final_b), NEW files only (default out {OUT_FINAL_C})")
    mode.add_argument("--final-c-ctx", action="store_true",
                      help="write the ctx_v2 families (arms A4v_<loc>, B0v, cat+reg), ADDITIVE to final set C and "
                           f"conditional on the FL readable test, NEW files only (default out {OUT_FINAL_C_CTX})")
    mode.add_argument("--final-d", action="store_true",
                      help="write final set D (single source with the clean HGI-seq read per fold, region task on "
                           "the HGI region output, cat+reg; supersedes final_c), NEW files only (default out "
                           f"{OUT_FINAL_D})")
    mode.add_argument("--final-e", action="store_true",
                      help="write final set E (SECONDARY post hoc: B4b, cat+reg; beside final_d, cells shared), NEW files "
                           f"only (default out {OUT_FINAL_E})")
    mode.add_argument("--final-f", action="store_true",
                      help="write final set F (SECONDARY post hoc: A4qb, cat+reg; beside final_d/final_e, cells shared), "
                           f"NEW files only (default out {OUT_FINAL_F})")
    ap.add_argument("--delta-reg", type=float, default=REGISTERED_DELTA_REG,
                    help="phase 2/2b/2c, final B, final B-HGI, final C, final C-ctx and final D: δ_reg. Default = the margin "
                         "registered 2026-10-10 "
                         "(PLAN_FASE2: 1 Acc@10 point, author's decision; one margin per mtlcheck recipe, so it "
                         "must equal δ_cat). Pass --delta-reg 0 for the PENDING placeholder.")
    args = ap.parse_args(argv)
    if args.delta_reg is not None and args.delta_reg == 0:
        args.delta_reg = None
    if args.phase2:
        for path in write_phase2(args.out or OUT_PHASE2, args.delta_reg):
            print(path)
        return 0
    if args.phase2b:
        for path in write_phase2b(args.out or OUT_PHASE2B, args.delta_reg):
            print(path)
        return 0
    if args.phase2c:
        for path in write_phase2c(args.out or OUT_PHASE2C, args.delta_reg):
            print(path)
        return 0
    if args.final_b:
        for path in write_final_b(args.out or OUT_FINAL_B, args.delta_reg):
            print(path)
        print("families per state: " + ", ".join(f"{k} {v}" for k, v in final_b_counts().items()))
        return 0
    if args.final_b_hgi:
        for path in write_final_b_hgi(args.out or OUT_FINAL_B_HGI, args.delta_reg):
            print(path)
        print("families per state: " + ", ".join(f"{k} {v}" for k, v in final_b_hgi_counts().items()))
        return 0
    if args.final_c:
        for path in write_final_c(args.out or OUT_FINAL_C, args.delta_reg):
            print(path)
        print("families per state: " + ", ".join(f"{k} {v}" for k, v in final_c_counts().items()))
        return 0
    if args.final_c_ctx:
        for path in write_final_c_ctx(args.out or OUT_FINAL_C_CTX, args.delta_reg):
            print(path)
        print("families per state: " + ", ".join(f"{k} {v}" for k, v in final_c_ctx_counts().items()))
        return 0
    if args.final_d:
        for path in write_final_d(args.out or OUT_FINAL_D, args.delta_reg):
            print(path)
        print("families per state: " + ", ".join(f"{k} {v}" for k, v in final_d_counts().items()))
        return 0
    if args.final_e or args.final_f:
        w, c = (write_final_e, final_e_counts) if args.final_e else (write_final_f, final_f_counts)
        for path in w(args.out or (OUT_FINAL_E if args.final_e else OUT_FINAL_F), args.delta_reg):
            print(path)
        print("families per state: " + ", ".join(f"{k} {v}" for k, v in c().items()))
        return 0
    if args.delta_reg is not None and args.delta_reg != REGISTERED_DELTA_REG:
        # phase 1 has no reg test; only an EXPLICIT non-default value is a mistake (the flag defaults
        # to the registered δ_reg, so a bare phase-1 run must not trip here — bug fixed 2026-10-13).
        ap.error("--delta-reg is a --phase2/--phase2b/--phase2c/--final-b/--final-b-hgi/--final-c/--final-c-ctx/"
                 "--final-d option")
    args.out = args.out or OUT
    delta = None if (args.delta is not None and args.delta == 0) else args.delta
    for path in write_all(args.out, delta):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
