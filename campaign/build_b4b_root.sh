#!/usr/bin/env bash
# build_b4b_root.sh <state> <split_seed>  -- B4b inputs (author 2026-11-02, via jisa): on an EXISTING campaign4 DGI-nbr root
# output_jisa_dgi_nbr_c4/<state>/s<ss> (the root B0b reads), fuse [DGI-nbr || loc || Time2Vec] (presets courb_dgi_<loc>_time)
# in the assembled dir and in every builds/fold{k}, add the region labels, link perfold_b4b/<preset>/fold{k}/input, and run
# the pairing check vs B0 (as build_hgiseq_root.sh). Never builds or rewrites the DGI-nbr tables; each step skipped when its
# output exists. Same environment knobs as build_hgiseq_root.sh (C4_BASE / C4_JW / C4_PY / C4_DATA_US / C4_FUSE_OMP).
set -u
st=$1; ss=$2
BASE=${C4_BASE:-/dados/poimtlnet}; JW=${C4_JW:-$BASE/jisa_wt_corr}; SCR=$(cd "$(dirname "$0")" && pwd)
PY=${C4_PY:-$HOME/.venv/bin/python}; DATA_US=${C4_DATA_US:-/path/to/data}
Q5=$BASE/output_jisa_q5; DN=$BASE/output_jisa_dgi_nbr_c4/$st/s$ss; ROOT_IST=$BASE/output_jisa/_data/root
case "$DN" in */output_jisa_dgi_nbr_c4/$st/s$ss) ;; *) echo "[b4b] REFUSED: $DN"; exit 40;; esac
dr=$DATA_US; [ $st = istanbul ] && dr=$ROOT_IST
b0ref=dgi; [ $st = istanbul ] && b0ref=fusion/courb_dgi
locs="sphere siren"; case $st in arizona|istanbul) locs=siren;; esac
log(){ echo "[b4b] $(date '+%F %T') $*"; }
export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 MTL_NEXT_INPUT_STREAMING=1 MTL_RAM_HEADROOM_GB=${C4_RAM_HEADROOM:-16}
FOMP=${C4_FUSE_OMP:-2}
[ -f $DN/dgi/$st/embeddings.parquet ] || { log "REFUSED: no DGI-nbr root at $DN"; exit 21; }
for k in 0 1 2 3 4; do [ -f $DN/builds/fold$k/dgi/$st/embeddings.parquet ] || { log "REFUSED: fold $k DGI-nbr table missing"; exit 21; }; done
until mkdir $DN/.b4b_lockdir 2>/dev/null; do sleep 30; done; trap 'rmdir $DN/.b4b_lockdir' EXIT
region(){ local in=$1
  ( cd $JW && PYTHONPATH=$JW:$JW/src "$PY" -c "import pyarrow.parquet as q,sys;sys.exit(0 if 'next_region' in q.ParquetFile(sys.argv[1]).schema.names else 1)" $in/next.parquet ) \
    && [ -f $in/next_region_map.json ] && return 0
  local rl; rl=$(mktemp)
  ( cd $JW && DATA_ROOT=$dr OUTPUT_DIR=$BASE/output_jisa PYTHONPATH=$JW:$JW/src nice -n 10 "$PY" scripts/jisa/add_next_region.py --state $st --arm-input $in ) > $rl 2>&1; local rc=$?
  [ $rc -eq 0 ] && [ -f $in/next_region_map.json ] && { rm -f $rl; return 0; }
  log "region FAILED rc=$rc in $in ($(tail -1 $rl | cut -c1-150))"; rm -f $rl; return 1; }
fuse(){ local root=$1 p=$2; [ -f $root/fusion/$p/$st/input/next.parquet ] && return 0
  ( cd $JW && OUTPUT_DIR=$root DATA_ROOT=$dr OMP_NUM_THREADS=$FOMP nice -n 10 "$PY" -u $SCR/run_fusion.py --repo $JW --preset $p --state $st \
      --config-dump /dev/null ) > $root/.b4b_fuse_$p.log 2>&1 || { log "fusion $p FAILED in $root ($(tail -1 $root/.b4b_fuse_$p.log | cut -c1-150))"; return 1; }; }
lnk(){ mkdir -p $1/$2; [ -e $1/$2/$st ] || ln -sfn "$(readlink -f $3)" $1/$2/$st; }
tf=$(date +%s); log "B4b fusions start ($st s$ss; locs: $locs)"
for k in assembled 0 1 2 3 4; do
  if [ $k = assembled ]; then root=$DN; else root=$DN/builds/fold$k; fi
  lnk $root siren $Q5/siren/$st; lnk $root time2vec $Q5/time2vec/$st; case "$locs" in *sphere*) lnk $root sphere2vec $Q5/sphere2vec/$st;; esac
  for l in $locs; do p=courb_dgi_${l}_time; fuse $root $p || exit 24; region $root/fusion/$p/$st/input || exit 25; done
done
log "B4b fusions + region labels done wall=$(( $(date +%s) - tf ))s"
fail=0
for l in $locs; do p=courb_dgi_${l}_time
  # Fable r12: link under a pending name, pair against it, publish (rename) only when the pairing passed -- the driver's
  # perfold_ready never sees an unproven B4b input
  PD=$DN/perfold_b4b.pending/$p; rm -rf $PD
  for k in 0 1 2 3 4; do mkdir -p $PD/fold$k; ln -sfn $DN/builds/fold$k/fusion/$p/$st/input $PD/fold$k/input; done
  pl=$(mktemp); ( cd $JW && "$PY" scripts/jisa/check_arm_inputs.py "$Q5" $st --arms B0=$b0ref B4b_$l=$DN/fusion/$p --perfold B4b_$l=$PD ) > $pl 2>&1; c=$?
  log "pairing B4b_$l rc=$c ($(tail -1 $pl | cut -c1-160))"; rm -f $pl
  if [ $c -eq 0 ]; then mkdir -p $DN/perfold_b4b; rm -rf $DN/perfold_b4b/$p; mv $PD $DN/perfold_b4b/$p; else fail=1; fi
done
rmdir $DN/perfold_b4b.pending 2>/dev/null
[ $fail = 0 ] || exit 33
log "ALL OK B4b state=$st ss=$ss"; exit 0
