#!/usr/bin/env python
"""The §2a execution ladder for ingred prediction cells (JISA extension, HYBRID_SPEC §4 item 7).

`mtlcheck`'s wave runs the ladder itself (`train/wave.py:run_ladder` + `cli._dispersao_interna`)
and stamps `ladder_<state>.json` (`wave._carimba`). ingred cells are produced by
`scripts/train.py --export-predictions ... --inner-validation`, outside any mtlcheck wave, so this
driver does the same three things for them and nothing else:

1. reads the INNER-validation metric of every fold from each cell's ``result.json``, tagged
   ``stream="inner_val"`` by ``--inner-validation``: for ``--task cat`` the macro-F1 in
   ``folds[i].selection.value`` (``metric="f1"``); for ``--task reg`` (JISA phase 2, the 3-task
   cell's next_region slot) the in-distribution Acc@10 in ``folds[i].selection_by_task.reg.value``
   (``metric="top10_acc_indist"``, equal to its ``top10_indist`` — the field mtlcheck's own ladder
   ``cli._dispersao_interna`` reads for reg);
2. forms one paired delta per EXECUTION ``(split_seed, model_seed)`` — ``mean_f(arm_b) −
   mean_f(arm_a)`` in pp, the same convention and units as ``cli._dispersao_interna``
   (``joint − dedicado``; arm_a = reference, arm_b = arm under test, as in ``compare``);
3. calls ``pilot.avalia`` and writes ``<run-root>/ladder_<state>.json`` byte-for-byte in the
   ``_carimba`` format, which ``gates.assert_ladder`` checks at read time.

Blindness (PLAN §7, protocol §2a)
---------------------------------
* ``predictions.parquet`` is NEVER opened (only its existence is checked: a cell whose rows were
  not written is incomplete). The outer fold lives there.
* The stamp carries ``sd``, its UCL and the projected half-width — never the deltas, their mean, or
  any per-arm number. stdout carries only the verdict and the next rung. Error messages name
  cells and fields, never values.
* A cell whose fold values do not come from the inner stream is REFUSED (fail-closed): in an
  unsealed cell ``selection.value`` is the F1 of the fold that is also reported, i.e. an outer
  number, and the ladder must not look at it.

Several tasks, one stamp
------------------------
``--task`` is repeatable (``--task cat --task reg``): a family whose recipe declares a cat AND a
reg headline test (the phase-2 recipes) needs BOTH verdicts in the one ``ladder_<state>.json``,
because ``gates.assert_ladder`` only refuses the tasks the stamp lists — a stamp written for cat
alone would let an unresolved reg ladder through. Pass every task of the family in ONE call. A
later call with a subset of tasks KEEPS the other tasks' verdicts only when the stamp it finds was
bought against the same state, δ and executions (a verdict is a function of exactly those);
otherwise the old stamp is replaced and the dropped tasks are named on stderr.

One family per run root
-----------------------
``gates.assert_ladder`` reads ``Path(run_root) / f"ladder_{state}.json"`` and its ``veredito`` is
keyed by TASK only. Two families on the same task sharing a run root (E1: A4 vs B0, A4 vs A1, …)
would share one stamp, and the gate of family 2 would accept family 1's verdict. So this driver
refuses a run root that holds, for this state, any arm other than ``--arm-a`` and ``--arm-b``.
Build one root per family (real cell directories; per-FILE symlinks are fine — ``Path.rglob`` in
`predictions.collect` does not descend into symlinked DIRECTORIES on Python 3.12).

``pilot.avalia`` / ``pilot.sementes`` come from ``$MTLCHECK_SRC/mtlcheck/eval/pilot.py`` when
``MTLCHECK_SRC`` is set (loaded from source, no bytecode written into the read-only tree), else
from the vendored copy below.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import sys
import types
from dataclasses import dataclass
from pathlib import Path

#: The cell layout written by ``tracking.mtlcheck_export.cell_dirname``.
CELL_RE = re.compile(r"^(?P<arm>.+)-(?P<state>[a-z]+)-p(?P<split>-?\d+)s(?P<model>-?\d+)$")
TASKS = ("cat", "reg")
#: The selection field each task's inner value is read from (``result.json`` per fold).
TASK_METRIC = {"cat": "f1", "reg": "top10_acc_indist"}
INNER = "inner_val"

# --------------------------------------------------------------------------- vendored pilot
#
# Verbatim copy of the parts of mtlcheck `src/mtlcheck/eval/pilot.py` this driver uses
# (UCL80, T95, ESCADA, GL_MINIMO, Degrau, avalia, sementes), docstrings trimmed.
#   source sha256: ad1164e1cf4e6c38f8020ea6518a385e701c8a267e2aad887ee6350dfcd6a69e
#   last commit touching it: d145989e (2026-08-25); mtlcheck HEAD when vendored: 18f0fd9b
# `tests/test_scripts/test_jisa_ladder.py` fails if the live file's hash moves or the two copies
# disagree on any input, so a change upstream cannot drift in silently.
VENDORED_PILOT_SHA256 = "ad1164e1cf4e6c38f8020ea6518a385e701c8a267e2aad887ee6350dfcd6a69e"

UCL80 = {1: 3.9472, 2: 2.1169, 3: 1.7276, 4: 1.5576, 5: 1.461,
         6: 1.398, 7: 1.3533, 8: 1.3197, 9: 1.2934, 10: 1.2721}
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
       7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228}
ESCADA = (2, 3, 4, 6)
GL_MINIMO = 2


@dataclass(frozen=True)
class Degrau:
    execucoes: int
    sd: float
    sd_ucl: float
    meia_largura: float
    margem: float
    proximo: int | None

    @property
    def para(self) -> bool:
        return self.proximo is None and self.meia_largura < self.margem

    @property
    def limitado(self) -> bool:
        return self.proximo is None and self.meia_largura >= self.margem


def avalia(deltas: list[float], *, margem: float, escada: tuple[int, ...] = ESCADA) -> Degrau:
    p = len(deltas)
    if p < 2:
        raise ValueError(f"a escada precisa de pelo menos duas execuções; recebeu {p}")
    if margem <= 0:
        raise ValueError(f"margem tem de ser positiva; recebeu {margem}")

    gl = p - 1
    sd = statistics.stdev(deltas)
    if gl not in UCL80 or gl not in T95:
        raise ValueError(f"a escada não tem fatores tabelados para {gl} graus de liberdade "
                         f"(tabelados: {sorted(UCL80)}); estenda as tabelas antes de usar {p} "
                         f"execuções")
    sd_ucl = sd * UCL80[gl]
    meia = T95[gl] * sd_ucl / math.sqrt(p)
    acima = [n for n in escada if n > p]
    resolve = meia < margem and gl >= GL_MINIMO
    return Degrau(execucoes=p, sd=sd, sd_ucl=sd_ucl, meia_largura=meia, margem=margem,
                  proximo=(None if resolve or not acima else acima[0]))


def sementes(execucoes: int, *, base: int = 0) -> list[tuple[int, int]]:
    if execucoes < 1:
        raise ValueError(f"execuções tem de ser ≥ 1; recebeu {execucoes}")
    valores = [0, 7, 1, 100, 13, 3, 21, 5, 77, 11]
    if execucoes > len(valores):
        raise ValueError(f"a escada não vai além de {len(valores)} execuções sem valores novos")
    return [(v + base, v + base) for v in valores[:execucoes]]


VENDORED = types.SimpleNamespace(avalia=avalia, sementes=sementes, ESCADA=ESCADA,
                                 source="vendored", sha256=VENDORED_PILOT_SHA256)


def load_pilot(env: dict | None = None):
    """The ladder arithmetic: mtlcheck's live `pilot.py` if ``MTLCHECK_SRC`` is set, else vendored.

    The live file is exec'd from its bytes (no import of the `mtlcheck` package, no `.pyc` written
    into the read-only tree). A set-but-wrong ``MTLCHECK_SRC`` is an error, not a silent fallback.
    """
    env = os.environ if env is None else env
    src = env.get("MTLCHECK_SRC")
    if not src:
        return VENDORED
    path = Path(src) / "mtlcheck" / "eval" / "pilot.py"
    if not path.is_file():
        raise SystemExit(f"MTLCHECK_SRC={src}: no {path}; unset it to use the vendored copy")
    blob = path.read_bytes()
    name = "_mtlcheck_pilot_live"
    module = types.ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module          # dataclass resolution needs the module registered
    exec(compile(blob, str(path), "exec"), module.__dict__)
    sha = hashlib.sha256(blob).hexdigest()
    if sha != VENDORED_PILOT_SHA256:
        print(f"[ladder] note: live pilot.py sha256 {sha[:12]} differs from the vendored "
              f"{VENDORED_PILOT_SHA256[:12]}; using the LIVE one", file=sys.stderr)
    return types.SimpleNamespace(avalia=module.avalia, sementes=module.sementes,
                                 ESCADA=module.ESCADA, source=str(path), sha256=sha)


# --------------------------------------------------------------------------- reading cells

@dataclass(frozen=True)
class Cell:
    arm: str
    state: str
    split_seed: int
    model_seed: int
    partition_hash: str
    directory: Path
    #: fold id -> inner macro-F1 (fraction). Private: never printed, never stamped.
    inner: dict

    @property
    def execution(self) -> tuple[int, int]:
        return (self.split_seed, self.model_seed)


def _fail(msg: str) -> None:
    raise SystemExit(f"ladder: {msg}")


def _read_cell(directory: Path, *, task: str, folds: int) -> Cell:
    """One cell's identity and per-fold INNER values, with every refusal before any arithmetic."""
    result_path = directory / "result.json"
    meta_path = directory / "predictions_meta.json"
    if not (directory / "predictions.parquet").exists():   # existence only — never opened
        _fail(f"{directory}: result.json without predictions.parquet — an incomplete cell")
    if not meta_path.is_file():
        _fail(f"{directory}: no predictions_meta.json")
    result = json.loads(result_path.read_text())
    meta = json.loads(meta_path.read_text())

    for key in ("arm", "state", "split_seed", "model_seed", "partition_hash"):
        if key not in result:
            _fail(f"{result_path}: missing {key!r}")
        if meta.get(key) != result[key]:
            _fail(f"{directory}: result.json and predictions_meta.json disagree on {key!r} — "
                  f"compare reads the sidecar, this ladder the result; they must name one cell")
    m = CELL_RE.match(directory.name)
    expected = f"{result['arm']}-{result['state']}-p{int(result['split_seed'])}s{int(result['model_seed'])}"
    if m is None or directory.name != expected:
        _fail(f"{directory}: directory name is not the cell's own identity ({expected})")

    # The inner stream, positively asserted at three levels (cell, sidecar, fold).
    if not (result.get("sealed") is True and result.get("inner_validation") is True):
        _fail(f"{result_path}: not a sealed --inner-validation cell; its fold selection values "
              f"would be read on the reported (outer) fold — the ladder must not look at them")
    if meta.get("sealed") is not True or meta.get("selection_stream") != INNER:
        _fail(f"{meta_path}: sidecar is not sealed on the {INNER} stream")
    units = str(result.get("units", ""))
    if not units.startswith("fractions"):
        _fail(f"{result_path}: units {units!r}; expected fractions in [0,1]")

    if task == "reg":
        # mtlcheck compares reg arms only over one region catalogue (assert_comparable); a cell
        # that does not declare it is not a 3-task export.
        n_regions = meta.get("n_regions")
        if isinstance(n_regions, bool) or not isinstance(n_regions, int) or n_regions <= 0:
            _fail(f"{meta_path}: task 'reg' needs a positive integer n_regions in the sidecar")

    metric = TASK_METRIC[task]
    inner: dict = {}
    for entry in result.get("folds") or []:
        fold = int(entry["fold"])
        if task == "cat":
            sel = entry.get("selection")
        else:
            sel = (entry.get("selection_by_task") or {}).get(task)
        if not isinstance(sel, dict):
            _fail(f"{result_path}: fold {fold} has no selection block for task {task!r}")
        stream = entry.get("eval_stream")
        if stream is not None and stream != INNER:
            _fail(f"{result_path}: fold {fold} eval_stream={stream!r}; the ladder reads only "
                  f"{INNER!r}")
        if sel.get("stream") != INNER:
            _fail(f"{result_path}: fold {fold} selection.stream={sel.get('stream')!r}; the "
                  f"ladder reads only {INNER!r}")
        if sel.get("metric") != metric:
            _fail(f"{result_path}: fold {fold} selection.metric={sel.get('metric')!r} for task "
                  f"{task!r}; expected {metric!r}")
        value = sel.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or not 0.0 <= float(value) <= 1.0:
            _fail(f"{result_path}: fold {fold} selection.value is not a finite fraction in [0,1]")
        if task == "reg" and sel.get("top10_indist") != value:
            # Two fields, one number: mtlcheck's ladder reads `top10_indist`, this one `value`.
            _fail(f"{result_path}: fold {fold} reg selection.value and top10_indist disagree")
        if fold in inner:
            _fail(f"{result_path}: fold {fold} appears twice")
        inner[fold] = float(value)
    if sorted(inner) != list(range(folds)):
        _fail(f"{result_path}: inner values for folds {sorted(inner)}, the design has "
              f"{folds} — a partial cell would measure the dispersion of another estimand")
    return Cell(arm=str(result["arm"]), state=str(result["state"]),
                split_seed=int(result["split_seed"]), model_seed=int(result["model_seed"]),
                partition_hash=str(result["partition_hash"]), directory=directory, inner=inner)


def collect(run_root: Path, state: str, *, task: str, folds: int,
            arms: tuple[str, str]) -> dict[str, dict[tuple[int, int], Cell]]:
    """arm -> execution -> cell, for this state; refuses foreign arms (one family per root)."""
    if not run_root.is_dir():
        _fail(f"{run_root} is not a directory")
    by_arm: dict[str, dict[tuple[int, int], Cell]] = {arm: {} for arm in arms}
    foreign: set[str] = set()
    for result_path in sorted(run_root.rglob("result.json")):
        head = json.loads(result_path.read_text())
        if head.get("state") != state:
            continue
        arm = str(head.get("arm"))
        if arm not in by_arm:
            foreign.add(arm)
            continue
        cell = _read_cell(result_path.parent, task=task, folds=folds)
        if cell.execution in by_arm[arm]:
            _fail(f"{arm}/{state}: execution {cell.execution} appears twice "
                  f"({by_arm[arm][cell.execution].directory} and {cell.directory})")
        by_arm[arm][cell.execution] = cell
    if foreign:
        _fail(f"{run_root} holds {state} cells of other arms {sorted(foreign)}. The stamp "
              f"ladder_{state}.json is keyed by task only, so every family reading this root "
              f"would share it; build one root per family (see this script's docstring)")
    return by_arm


def paired_deltas(by_arm, *, arm_a: str, arm_b: str, pilot, base: int = 0) -> tuple[list[tuple[int, int]], list[float]]:
    """Executions in `sementes` order and their deltas (pp, arm_b − arm_a). Private to `run`."""
    ex_a, ex_b = set(by_arm[arm_a]), set(by_arm[arm_b])
    if not ex_a or not ex_b:
        missing = [a for a in (arm_a, arm_b) if not by_arm[a]]
        _fail(f"no cells for arm(s) {missing}")
    if ex_a != ex_b:
        _fail(f"the arms do not have the same executions ({arm_a}: {sorted(ex_a)} · "
              f"{arm_b}: {sorted(ex_b)}); the pairing is BY execution")
    p = len(ex_a)
    if p < pilot.ESCADA[0]:
        _fail(f"{p} execution(s); the ladder's floor is {pilot.ESCADA[0]} — run "
              f"{pilot.sementes(pilot.ESCADA[0], base=base)} first")
    if p not in pilot.ESCADA:
        _fail(f"{p} executions and the rungs are {list(pilot.ESCADA)}: an interrupted climb. "
              f"Finish the rung before stamping")
    ordem = pilot.sementes(p, base=base)
    if set(ordem) != ex_a:
        _fail(f"executions {sorted(ex_a)} are not the first {p} pairs of the ladder {ordem}"
              + (f" (pair base {base})" if base else ""))
    deltas = []
    for execucao in ordem:
        ca, cb = by_arm[arm_a][execucao], by_arm[arm_b][execucao]
        if ca.partition_hash != cb.partition_hash:
            _fail(f"execution {execucao}: {arm_a} and {arm_b} were scored on different partitions "
                  f"({ca.partition_hash} vs {cb.partition_hash}); not a paired delta")
        # Same arithmetic as mtlcheck `cli._dispersao_interna`: fmean of (value*100) per arm.
        a = statistics.fmean([ca.inner[f] * 100 for f in sorted(ca.inner)])
        b = statistics.fmean([cb.inner[f] * 100 for f in sorted(cb.inner)])
        deltas.append(b - a)
    return ordem, deltas


def stamp_payload(state: str, margem: float, execucoes, degraus: dict) -> dict:
    """Field-for-field `wave._carimba` (mtlcheck `train/wave.py`)."""
    return {
        "estado": state,
        "margem": margem,
        "execucoes": [list(par) for par in sorted(execucoes)],
        "veredito": {task: {
            "execucoes": d.execucoes, "sd": d.sd, "sd_ucl": d.sd_ucl,
            "meia_largura": d.meia_largura,
            "desfecho": desfecho(d),
        } for task, d in sorted(degraus.items())},
    }


def desfecho(d) -> str:
    return "para" if d.para else "teto" if d.limitado else "incompleto"


def merge_stamp(run_root: Path, state: str, payload: dict) -> tuple[dict, list[str], list[str]]:
    """``payload`` merged with the stamp already in ``run_root`` -> (payload, kept, dropped).

    The verdicts of tasks NOT in ``payload`` survive only if the old stamp was bought against the
    same state, δ and executions — the three inputs a verdict depends on besides the cells
    themselves (which are named by those executions). Anything else: replaced, and the tasks that
    lost their verdict are returned so the caller can say so."""
    destino = run_root / f"ladder_{state}.json"
    if not destino.exists():
        return payload, [], []
    try:
        old = json.loads(destino.read_text())
    except (OSError, json.JSONDecodeError):
        return payload, [], []
    others = sorted(set(old.get("veredito") or {}) - set(payload["veredito"]))
    if not others:
        return payload, [], []
    same = (old.get("estado") == payload["estado"] and old.get("margem") == payload["margem"]
            and old.get("execucoes") == payload["execucoes"])
    if not same:
        return payload, [], others
    merged = dict(payload)
    merged["veredito"] = {**{t: old["veredito"][t] for t in others}, **payload["veredito"]}
    merged["veredito"] = dict(sorted(merged["veredito"].items()))
    return merged, others, []


def write_stamp(run_root: Path, state: str, payload: dict) -> Path:
    destino = run_root / f"ladder_{state}.json"
    tmp = run_root / f".ladder_{state}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, destino)
    return destino


def run(argv=None, env=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run-root", required=True, type=Path,
                    help="ONE family's root: cells of --arm-a and --arm-b only (for this state)")
    ap.add_argument("--state", required=True)
    ap.add_argument("--arm-a", required=True, help="reference arm (as in `compare --arm-a`)")
    ap.add_argument("--arm-b", required=True, help="arm under test (as in `compare --arm-b`)")
    ap.add_argument("--task", required=True, choices=TASKS, action="append",
                    help="repeatable: every headline task of the family's recipe, in ONE call "
                         "(cat = macro-F1 from folds[i].selection; reg = in-distribution Acc@10 "
                         "from folds[i].selection_by_task.reg)")
    ap.add_argument("--margin", required=True, type=float,
                    help="δ in pp — must equal [margin].delta of the analysis recipe")
    ap.add_argument("--folds", type=int, default=5, help="[design].folds of the recipe")
    ap.add_argument("--pair-base", type=int, default=0,
                    help="offset added to both seeds of every ladder pair (pilot.sementes(base=)); "
                         "0 = the protocol sequence (0,0),(7,7),…; a state whose first pairs were "
                         "read in a declared diagnostic climbs a shifted sequence, e.g. 1000 → "
                         "(1000,1000),(1007,1007),…. The pairs are recorded in the stamp's "
                         "`execucoes`. MUST equal `[design] pair_base` of the analysis recipe for "
                         "this state (scripts/jisa/make_analysis_recipes.py PAIR_BASE; absent = 0): "
                         "`compare` checks both the cells and the stamp against the recipe and "
                         "refuses a mismatch.")
    args = ap.parse_args(argv)
    if args.arm_a == args.arm_b:
        _fail("--arm-a and --arm-b are the same arm")
    if not (args.margin > 0 and math.isfinite(args.margin)):
        _fail("--margin must be a positive number of pp")

    tasks = sorted(set(args.task))
    pilot = load_pilot(env)
    degraus, ordens = {}, set()
    for task in tasks:
        by_arm = collect(args.run_root, args.state, task=task, folds=args.folds,
                         arms=(args.arm_a, args.arm_b))
        ordem, deltas = paired_deltas(by_arm, arm_a=args.arm_a, arm_b=args.arm_b, pilot=pilot,
                                      base=args.pair_base)
        degraus[task] = pilot.avalia(deltas, margem=args.margin, escada=pilot.ESCADA)
        ordens.add(tuple(ordem))
        del deltas                                # nothing below may see them
    if len(ordens) != 1:                          # same cells for every task: cannot differ
        _fail("the tasks resolved different executions; one family, one design")
    payload = stamp_payload(args.state, args.margin, next(iter(ordens)), degraus)
    payload, kept, dropped = merge_stamp(args.run_root, args.state, payload)
    destino = write_stamp(args.run_root, args.state, payload)
    print(f"[ladder] stamp written: {destino} (pilot: {pilot.source})", file=sys.stderr)
    if kept:
        print(f"[ladder] kept the verdict(s) of {kept} from the previous stamp (same state, δ "
              f"and executions)", file=sys.stderr)
    if dropped:
        print(f"[ladder] WARNING: the previous stamp's verdict(s) for {dropped} were bought "
              f"against another δ or other executions and were DROPPED; re-run the ladder with "
              f"every task of the family", file=sys.stderr)

    for task in tasks:
        degrau = degraus[task]
        fim = desfecho(degrau)
        if degrau.proximo is None:
            print(f"{args.state}/{task}: {fim} at P={degrau.execucoes} · next rung: none")
        else:
            novas = pilot.sementes(degrau.proximo, base=args.pair_base)[degrau.execucoes:]
            print(f"{args.state}/{task}: {fim} at P={degrau.execucoes} · next rung: "
                  f"P={degrau.proximo}, run executions {[list(x) for x in novas]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
