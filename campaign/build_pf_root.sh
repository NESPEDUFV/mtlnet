#!/usr/bin/env bash
# build_pf_root.sh <state> <split_seed>  (campaign4, jisa 2026-10-23): the per-fold DGI-nbr root B0b reads.
#   1. DGI-nbr DNBR/s<ss> (hgi_nbr_build.py --engine dgi, as build_c2_root.sh; IST + courb_dgi preset on the assembled root)
#   2. per fold k: the orchestrator's `inputs` worker with OUTPUT_DIR=builds/fold{k} (engine dgi; IST: courb_dgi preset on
#      builds/fold{k}) -> single-engine category/next with the engine's rows/order
#   3. add_next_region.py on the assembled input and on every fold's next.parquet
#   4. perfold/fold{k}/input -> the fold's input dir (symlinks); check_arm_inputs vs B0 with --perfold. Exit 0 only if all passed.
st=$1; ss=$2; BASE=${C4_BASE:-/dados/poimtlnet}   # C4_* (2026-10-28, cloud package): defaults = the box paths, unchanged
JW=${C4_JW:-$BASE/jisa_wt_corr}; JWC=${C4_JWC:-$BASE/jisa_wt}; SCR=$(cd "$(dirname "$0")" && pwd); PY=${C4_PY:-$HOME/.venv/bin/python}
Q5=$BASE/output_jisa_q5; DN=$BASE/output_jisa_dgi_nbr_c4/$st/s$ss   # per (state, ss): never the shared campaign3 roots
# jisa 2026-10-23: explicit write guard -- campaign4 builds write ONLY under output_jisa_dgi_nbr_c4/<state>/s<ss>/; never under a
# campaign3 root (output_jisa_dgi_nbr/s*, output_jisa_ctx/, output_jisa_hgix/, output_jisa_nbr/, output_jisa_q5/, output_jisa_hgin/)
case "$DN" in */output_jisa_dgi_nbr_c4/$st/s$ss) ;; *) echo "[pf] REFUSED: $DN is not a campaign4 per-(state, ss) root"; exit 40;; esac
case "$DN" in */output_jisa_dgi_nbr/*|*/output_jisa_ctx/*|*/output_jisa_hgix/*|*/output_jisa_nbr/*|*/output_jisa_q5/*|*/output_jisa_hgin/*) echo "[pf] REFUSED: campaign3 root $DN"; exit 40;; esac
DATA_US=${C4_DATA_US:-/path/to/data}; ROOT_IST=$BASE/output_jisa/_data/root; GPKG=$BASE/output_jisa/_data/istanbul_mahalle.gpkg
dr=$DATA_US; [ $st = istanbul ] && dr=$ROOT_IST
b0ref=dgi; b0in=$Q5/dgi/$st/input; [ $st = istanbul ] && { b0ref=fusion/courb_dgi; b0in=$Q5/fusion/courb_dgi/istanbul/input; }
rel=dgi/$st; [ $st = istanbul ] && rel=fusion/courb_dgi/istanbul
log(){ echo "[pf] $(date '+%F %T') $*"; }
export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
mkdir -p $DN; exec 9>$DN/.pf_$st.lock; flock 9
if [ ! -f $DN/dgi/$st/embeddings.parquet ]; then
  log "DGI-nbr build"; ex=""; [ $st = istanbul ] && ex="--shapefile $GPKG"
  ( cd $JW && PYTHONPATH=$JW:$JW/src DATA_ROOT=$dr "$PY" -u scripts/jisa/hgi_nbr_build.py --engine dgi --state $st --split-seed $ss --mask-source folds \
      --root $DN --seed 42 --parallel 5 --check-against $b0in $ex ); rc=$?
  if [ $st = istanbul ]; then log "orchestrator rc=$rc (IST: EXPECTED non-zero)"; [ -f $DN/dgi/istanbul/embeddings.parquet ] || exit 21
  else [ $rc -eq 0 ] || { log "DGI-nbr FAILED rc=$rc"; exit 21; }; fi
fi
preset(){ ( cd $JW && OUTPUT_DIR=$1 DATA_ROOT=$dr MTL_NEXT_INPUT_STREAMING=1 OMP_NUM_THREADS=4 "$PY" -u $SCR/run_fusion.py --repo $JW --preset courb_dgi --state $st --config-dump /dev/null ); }
region(){ local in=$1   # 2026-10-23: skip only if BOTH the columns and next_region_map.json exist; rc checked (no | tail mask);
  # IST uses add_next_region's default polygons (as the box NbrJob did), so the cached region map matches
  ( cd $JWC && PYTHONPATH=$JWC:$JWC/src "$PY" -c "import pyarrow.parquet as q,sys;sys.exit(0 if 'next_region' in q.ParquetFile(sys.argv[1]).schema.names else 1)" $in/next.parquet ) \
    && [ -f $in/next_region_map.json ] && return 0
  local rl; rl=$(mktemp)
  ( cd $JWC && DATA_ROOT=$dr OUTPUT_DIR=$BASE/output_jisa PYTHONPATH=$JWC:$JWC/src "$PY" scripts/jisa/add_next_region.py --state $st --arm-input $in ) > $rl 2>&1; local rc=$?
  tail -3 $rl; rm -f $rl
  [ $rc -eq 0 ] && [ -f $in/next_region_map.json ] || { echo "[pf] region FAILED rc=$rc in $in"; return 1; }; }
if [ $st = istanbul ] && [ ! -f $DN/fusion/courb_dgi/istanbul/input/next.parquet ]; then preset $DN || { log "courb_dgi assembled FAILED"; exit 22; }; fi
region $DN/$rel/input || { log "region assembled FAILED"; exit 31; }
for k in 0 1 2 3 4; do
  B=$DN/builds/fold$k
  [ -f $B/dgi/$st/embeddings.parquet ] || { log "fold$k embeddings missing"; exit 23; }
  if [ ! -f $B/$rel/input/next.parquet ]; then
    if [ $st = istanbul ]; then preset $B || { log "courb_dgi fold$k FAILED"; exit 24; }
    else
      mkdir -p $B/logs; sn=$(echo $st | sed 's/./\U&/'); printf '{"state_name": "%s", "output_dir": "%s", "engine": "dgi"}\n' "$sn" "$B" > $B/logs/inputs_spec.json
      ( cd $JW && OUTPUT_DIR=$B DATA_ROOT=$dr OMP_NUM_THREADS=4 PYTHONPATH=$JW/src:$JW/research:$JW "$PY" -u scripts/jisa/hgi_nbr_build.py _worker inputs $B/logs/inputs_spec.json ) || { log "inputs fold$k FAILED"; exit 24; }
    fi
  fi
  region $B/$rel/input || { log "region fold$k FAILED"; exit 32; }
  mkdir -p $DN/perfold/fold$k; ln -sfn $B/$rel/input $DN/perfold/fold$k/input
done
pl=$(mktemp); ( cd $JW && "$PY" scripts/jisa/check_arm_inputs.py "$Q5" $st --arms B0=$b0ref B0b=$DN/${rel%/$st} --perfold B0b=$DN/perfold ) > $pl 2>&1; c=$?
log "pairing rc=$c ($(tail -1 $pl | cut -c1-200))"; rm -f $pl; [ $c -eq 0 ] || exit 33
log "ALL OK state=$st ss=$ss"; exit 0
