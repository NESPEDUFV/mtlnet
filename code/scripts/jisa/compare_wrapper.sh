#!/usr/bin/env bash
# Run mtlcheck's confirmatory reading of ONE JISA family over ingred prediction cells.
#
#   MTLCHECK_SRC=/path/to/mtlcheck/mtlcheck/src \
#     scripts/jisa/compare_wrapper.sh <analysis.toml> <state> <run-root> [--confirm] [--json]
#
# What it runs, literally (cwd = the mtlcheck repo, so `studies/READ_LEDGER.json` is mtlcheck's):
#
#   PYTHONPATH=$MTLCHECK_SRC $MTLCHECK_PY -m mtlcheck.cli compare \
#       --analysis <analysis.toml> --state <state> <run-root> --dry-run
#   # only with --confirm, and only if the dry run passed:
#   PYTHONPATH=$MTLCHECK_SRC $MTLCHECK_PY -m mtlcheck.cli compare \
#       --analysis <analysis.toml> --state <state> <run-root> [--json]
#
# The second call is THE sealed read of the outer fold (protocol §2a, PLAN.md §7 blindness rule):
# it spends the state for this family and is recorded in mtlcheck's READ_LEDGER. Without --confirm
# the script stops after the dry run (which runs every gate and computes no verdict).
#
# Preconditions the dry run checks (and this script does not re-check):
#   * <analysis.toml> has a numeric δ (the generated recipes carry "PENDING: pilot" until the pilot),
#   * <run-root>/ladder_<state>.json exists, was written with the same δ
#     (scripts/jisa/ladder.py --margin δ), names the executions on disk, and is not "incompleto",
#   * <run-root> holds this family's cells only (scripts/jisa/ladder.py refuses otherwise).
#
# MTLCHECK_PY: the interpreter (default: mtlcheck's own venv, $MTLCHECK_SRC/../.venv/bin/python).
# PYTHONDONTWRITEBYTECODE=1 keeps the mtlcheck tree free of new .pyc files.
set -euo pipefail

usage() { sed -n '2,5p' "$0" >&2; exit 2; }
[[ $# -ge 3 ]] || usage
analysis=$1; state=$2; run_root=$3; shift 3
confirm=0; extra=()
for a in "$@"; do
  case "$a" in
    --confirm) confirm=1 ;;
    --json) extra+=(--json) ;;
    *) echo "unknown option: $a" >&2; usage ;;
  esac
done

: "${MTLCHECK_SRC:?set MTLCHECK_SRC to the src directory of mtlcheck}"
MTLCHECK_PY=${MTLCHECK_PY:-$MTLCHECK_SRC/../.venv/bin/python}
[[ -x $MTLCHECK_PY ]] || { echo "MTLCHECK_PY=$MTLCHECK_PY is not executable" >&2; exit 2; }
analysis=$(cd "$(dirname "$analysis")" && pwd)/$(basename "$analysis")
run_root=$(cd "$run_root" && pwd)

run_compare() {
  ( cd "$MTLCHECK_SRC/.." && PYTHONPATH="$MTLCHECK_SRC" PYTHONDONTWRITEBYTECODE=1 \
      "$MTLCHECK_PY" -m mtlcheck.cli compare --analysis "$analysis" --state "$state" "$run_root" "$@" )
}

echo "== dry run: $(basename "$analysis") · $state · $run_root" >&2
run_compare --dry-run
if [[ $confirm -ne 1 ]]; then
  echo "== dry run passed; NOT reading. Re-run with --confirm to spend the sealed read." >&2
  exit 0
fi
echo "== confirmatory read (recorded in mtlcheck's READ_LEDGER)" >&2
run_compare ${extra[@]+"${extra[@]}"}
