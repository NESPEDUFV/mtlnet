#!/usr/bin/env bash
# build_s2v_late_root.sh <arizona|istanbul> <split_seed> -- DRAFT for jisa (2026-11-14). build_hgiseq_root.sh (4e3c509a) for the
# S2V-late arm (A4q_sphere at AZ/IST, family fd_main_A4q_sphere_vs_B0b only), changed in these points and nothing else:
#   (1) NEW root family output_jisa_hgiseq_c4_s2v/<st>/s<ss> (the campaign roots of AZ/IST were deleted after their cells;
#       output_jisa_hgiseq_c4 and output_jisa_q5 are never written); arizona and istanbul only;
#   (2) the Sphere2Vec source is the table that passed EMBEDDING_RULES.md in the diagnostic, copied ONCE to
#       $BASE/output_jisa_s2v_late/sphere2vec/<st>/embeddings.parquet (md5 = the RESULT line; C4_S2V_MD5 must match);
#       siren and time2vec still come from Q5;
#   (3) fuses only A4q_sphere (courb_hgi_sphere_time + courb_hgir_sphere_time) and A4q_siren (its twin), the latter ONLY for
#   (4) the IDENTITY PROOF: every per-fold category/next table of A4q_siren in the rebuilt root must have the sha256 the
#       A4q_siren-<st>-p<ss>s<ss> cell recorded in its sidecar lineage (perfold_input.folds[].{category,next}.sha256 and
#       region_input); any mismatch = exit 34, no ALL OK (the HGI-seq part is then not the one the campaign used).
# Steps 1, 3 and the pairing check are unchanged.
# build_hgiseq_root.sh <state> <split_seed>  (campaign4 "A limpa", author decision relayed by jisa 2026-10-24; author's yes in my
# session for the builds on both machines). One HGI-seq root per (state, ss): output_jisa_hgiseq_c4/<state>/s<ss>/ (write guard:
# never a campaign3 root). Same script on both lanes: the box uses the defaults, the Mac sets C4_BASE / C4_JW / C4_PY / C4_DATA_US
# (and C4_RAM_HEADROOM). Steps, each skipped when its output exists:
#   1. hgi_nbr_build.py --engine hgi --users train --hgi-recipe hgi_seq --region-table --parallel $PAR --seed 42 (CPU)
#   2. on the assembled root (engine reference only) and on every builds/fold{k}: fusions of the 4 POI presets and their 4 region
#      twins (sources siren/sphere2vec/time2vec linked from Q5; AZ/IST siren only; IST single-source = courb_hgi / courb_hgir);
#      A1q's POI input = the hgi engine's own input (orchestrator `inputs` worker per fold; IST: courb_hgi)
#        A4q_<loc>: courb_hgi_<loc>_time (192) + courb_hgir_<loc>_time      A2q_<loc>: courb_hgi_<loc> (128) + courb_hgir_<loc>
#        A3q:       courb_hgi_time (128)       + courb_hgir_time            A1q:       hgi / courb_hgi (64) + courb_hgir
#   3. add_next_region.py on every next.parquet (rc + next_region_map.json checked; IST default polygons)
#   4. perfold/<POI preset>/fold{k}/{input,region_input} symlinks; check_arm_inputs vs B0 --perfold --region-input per arm
st=$1; ss=$2
BASE=${C4_BASE:-/dados/poimtlnet}; JW=${C4_JW:-$BASE/jisa_wt_corr}; JWC=$JW; SCR=$(cd "$(dirname "$0")" && pwd)
PY=${C4_PY:-$HOME/.venv/bin/python}; DATA_US=${C4_DATA_US:-/path/to/data}
# A4qb (author 2026-11-02, via jisa): C4_HGI_RECIPE=hgi_seq_nbr builds the HGI-seq graph with the fold-masked neighbour
# categories (tree C4_JW = jisa_wt_nbr) into its OWN root family output_jisa_hgiseqnbr_c4, runs leak guard (a) after stage 1,
# and fuses only the A4 presets (+ their region twins). Unset = hgi_seq, the campaign's roots, unchanged.
RECIPE=hgi_seq; RF=output_jisa_hgiseq_c4_s2v   # (1)
case $st in arizona|istanbul) ;; *) echo "[hs] REFUSED: S2V-late roots are for arizona/istanbul only"; exit 40;; esac
Q5=$BASE/output_jisa_q5; HS=$BASE/$RF/$st/s$ss; ROOT_IST=$BASE/output_jisa/_data/root
BOR=$BASE/output/check2hgi/istanbul/temp/boroughs_area.csv
case "$HS" in */$RF/$st/s$ss) ;; *) echo "[hs] REFUSED: $HS is not a campaign4 per-(state, ss) root"; exit 40;; esac
case "$HS" in */output_jisa_hgiseq/*|*/output_jisa_dgi_nbr/*|*/output_jisa_ctx/*|*/output_jisa_hgix/*|*/output_jisa_nbr/*|*/output_jisa_q5/*|*/output_jisa_hgin/*) echo "[hs] REFUSED: campaign3 root $HS"; exit 40;; esac
dr=$DATA_US; [ $st = istanbul ] && dr=$ROOT_IST
b0ref=dgi; [ $st = istanbul ] && b0ref=fusion/courb_dgi
locs="sphere siren"   # (3)
S2V=$BASE/output_jisa_s2v_late/sphere2vec/$st   # (2)
[ "$(md5 -q $S2V/embeddings.parquet 2>/dev/null || md5sum $S2V/embeddings.parquet 2>/dev/null | cut -c1-32)" = "${C4_S2V_MD5:?the RESULT md5 of the passing table}" ] \
  || { echo "[hs] REFUSED: $S2V/embeddings.parquet is not $C4_S2V_MD5"; exit 40; }
CELLS=${C4_CELLS_ROOT:-$BASE/runs_jisa/campaign4/eqw/cells}
log(){ echo "[hs] $(date '+%F %T') $*"; }
export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 MTL_RAM_HEADROOM_GB=${C4_RAM_HEADROOM:-16}
# F2 (jisa perf review 2026-11-01): the streaming next-input writer for EVERY builder here (stage-1 [5/5] inputs, engine_inputs,
# fusions) -- not only fuse(). Same decoded table always. File bytes: the POI-level engine input streams in 100k-row blocks
# (DEFAULT_BATCH_SIZE), so it is byte-equal to the legacy file only below 100k windows (AL/AZ/IST); FL/CA/TX engine inputs are
# table-equal with another row-group layout (Fable review). Removes the ~2*N*578*128 B <U32 spike. The S1 seed below assumes
# the roots are fused by this script's fan-out; never hand-run two C4_FUSE_ONLY roots in parallel where _regions/<st> is absent.
export MTL_NEXT_INPUT_STREAMING=1
mkdir -p $HS; w=0; until mkdir $HS/.hs_lockdir 2>/dev/null; do [ $((w % 20)) = 0 ] && log "waiting for $HS/.hs_lockdir (held by another builder or a Mac root-wise delivery; see MAC_PARTIAL if present)"; w=$((w+1)); sleep 30; done; trap 'rmdir $HS/.hs_lockdir' EXIT
# memory safety (box hung 2026-10-24 ~08:45 during the FL s0 build at --parallel 3): per-state parallelism, fusion threads, and
# a free-memory floor checked before the build (Linux only; the Mac sets C4_MIN_FREE_GB=0)
case $st in texas) PAR=${C4_PAR:-1};; florida|california) PAR=${C4_PAR:-2};; *) PAR=${C4_PAR:-3};; esac
# per-state override read when THIS root starts (author's limit test, 2026-10-28 08:00 BRT): lines "<state> <parallel> [<fuse_omp>]"
CONF=${C4_HS_CONF:-$SCR/hs_parallel.conf}
if [ -z "$C4_PAR" ] && [ -r "$CONF" ]; then ov=$(awk -v s=$st '$1==s{print $2; exit}' "$CONF"); [ -n "$ov" ] && PAR=$ov
  fo=$(awk -v s=$st '$1==s && NF>=3{print $3; exit}' "$CONF"); [ -n "$fo" ] && C4_FUSE_OMP=$fo; fi
FOMP=${C4_FUSE_OMP:-2}; MINFREE=${C4_MIN_FREE_GB:-60}
memok(){ { [ "$MINFREE" = 0 ] || [ ! -r /proc/meminfo ]; } && return 0; local a; a=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
  for i in $(seq 1 60); do [ "$a" -ge "$MINFREE" ] && return 0; log "waiting: MemAvailable ${a} GB < ${MINFREE} GB"; sleep 60
    a=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo); done; log "MemAvailable ${a} GB < ${MINFREE} GB after 1 h"; return 1; }
# 1. build
if [ ! -f $HS/hgi/$st/embeddings.parquet ]; then
  memok || exit 22
  log "hgi_seq build parallel=$PAR fuse_omp=$FOMP"; tb=$(date +%s); ex=""; [ $st = istanbul ] && ex="--boroughs-csv $BOR"
  ( cd $JW && PYTHONPATH=$JW:$JW/src DATA_ROOT=$dr nice -n 10 "$PY" -u scripts/jisa/hgi_nbr_build.py --engine hgi --state $st --split-seed $ss \
      --mask-source folds --root $HS --users train --hgi-recipe $RECIPE --region-table --parallel $PAR --seed 42 \
      --check-against $Q5/fusion/courb_hgi_siren_time/$st/input $ex ); rc=$?
  log "hgi_seq build rc=$rc wall=$(( $(date +%s) - tb ))s"
  if [ $st = istanbul ]; then [ -f $HS/hgi/istanbul/embeddings.parquet ] || exit 21; log "(IST: orchestrator rc non-zero is EXPECTED)"
  else [ $rc -eq 0 ] || exit 21; fi
fi
# leak guard (a), A4qb only: the masked labels of fold k's test POIs never enter fold k's node features (invariance proof)
if [ $RECIPE = hgi_seq_nbr ] && ! grep -q '"ok": true' $HS/logs/nbr_leak_guard.json 2>/dev/null; then
  mkdir -p $HS/logs; ( cd $JW && PYTHONPATH=$JW:$JW/src:$JW/research "$PY" scripts/jisa/nbr_leak_guard.py $HS $st ) > $HS/logs/nbr_leak_guard.json 2> $HS/logs/nbr_leak_guard.err \
    || { log "LEAK GUARD (a) FAILED ($(head -c 300 $HS/logs/nbr_leak_guard.json))"; exit 26; }
  log "leak guard (a) passed: $(python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print({k:(v['n_masked'],v['own_row_checked']) for k,v in d['folds'].items()})" $HS/logs/nbr_leak_guard.json)"
fi
# 2-3. fusions + region labels
region(){ local in=$1
  ( cd $JWC && PYTHONPATH=$JWC:$JWC/src "$PY" -c "import pyarrow.parquet as q,sys;sys.exit(0 if 'next_region' in q.ParquetFile(sys.argv[1]).schema.names else 1)" $in/next.parquet ) \
    && [ -f $in/next_region_map.json ] && return 0
  local rl; rl=$(mktemp)
  ( cd $JWC && DATA_ROOT=$dr OUTPUT_DIR=$BASE/output_jisa PYTHONPATH=$JWC:$JWC/src nice -n 10 "$PY" scripts/jisa/add_next_region.py --state $st --arm-input $in ) > $rl 2>&1; local rc=$?
  [ $rc -eq 0 ] && [ -f $in/next_region_map.json ] && { rm -f $rl; return 0; }
  cp $rl $HS/.region_failed_$(date +%s).log; log "region FAILED rc=$rc in $in ($(tail -1 $rl | cut -c1-150))"; rm -f $rl; return 1; }
fuse(){ local root=$1 p=$2; [ -f $root/fusion/$p/$st/input/next.parquet ] && return 0
  ( cd $JW && OUTPUT_DIR=$root DATA_ROOT=$dr MTL_NEXT_INPUT_STREAMING=1 OMP_NUM_THREADS=$FOMP nice -n 10 "$PY" -u $SCR/run_fusion.py --repo $JW --preset $p --state $st \
      --config-dump /dev/null ) > $root/.fuse_last.log 2>&1 || { log "fusion $p FAILED in $root ($(tail -1 $root/.fuse_last.log | cut -c1-150))"; return 1; }; }
engine_inputs(){ local root=$1; [ -f $root/hgi/$st/input/next.parquet ] && return 0
  mkdir -p $root/logs; local sn; sn=$("$PY" -c "import sys;print(sys.argv[1].capitalize())" $st)
  printf '{"state_name": "%s", "output_dir": "%s"}\n' "$sn" "$root" > $root/logs/inputs_spec.json
  ( cd $JW && OUTPUT_DIR=$root DATA_ROOT=$dr OMP_NUM_THREADS=$FOMP PYTHONPATH=$JW/src:$JW/research:$JW nice -n 10 "$PY" -u scripts/jisa/hgi_nbr_build.py _worker inputs $root/logs/inputs_spec.json ) > $root/.inputs_last.log 2>&1 \
    || { log "hgi inputs FAILED in $root ($(tail -1 $root/.inputs_last.log | cut -c1-150))"; return 1; }; }
lnk(){ mkdir -p $1/$2; ln -sfn "$(readlink -f $3)" $1/$2/$st; }
# arm -> "POI-input-relpath region-preset"
pairs_of(){ for l in $locs; do echo "A4q_$l fusion/courb_hgi_${l}_time courb_hgir_${l}_time"; done; }   # (3)
# 2026-11-01 (jisa/author: use the idle cores): the per-root fusion + region work is independent across the 6 roots (assembled +
# 5 folds; each writes only under its own root dir), so they run as parallel processes (FUSE_PAR at a time). Same commands, same
# OMP per process (FOMP) -> same bytes. S1 (jisa perf review): the shared region map is seeded ONCE before the fan-out
# (seed_regions; a no-op read+verify when it exists), so the assembled root no longer runs alone first. Per-root logs
# (.fuse_last.log / .inputs_last.log) live in each root dir.
FUSE_PAR=${C4_FUSE_PAR:-5}   # jisa 2026-11-01: 5 fold roots at once
fuse_root(){ local k=$1 root
  if [ $k = assembled ]; then root=$HS; else root=$HS/builds/fold$k; fi
  [ -f $root/hgi/$st/embeddings.parquet ] || { log "fold $k: hgi embeddings missing"; return 23; }
  lnk $root siren $Q5/siren/$st; lnk $root time2vec $Q5/time2vec/$st; lnk $root sphere2vec $S2V   # (2)
  while read -r arm poi reg; do
    case $poi in hgi) [ $k = assembled ] || engine_inputs $root || return 24;; fusion/*) fuse $root ${poi#fusion/} || return 24;; esac
    fuse $root $reg || return 24
    region $root/$poi/$st/input || return 25; region $root/fusion/$reg/$st/input || return 25
  done < <(pairs_of); return 0; }
# C4_STOP_AFTER_HGI=1: stop after stage 1 (HGI-seq builds + assembly). C4_FUSE_ONLY=<assembled|0..4>: run only that root's
# fusion + region stage and exit (the Mac second builder delivers and deletes root by root, 2026-11-01).
[ "${C4_STOP_AFTER_HGI:-0}" = 1 ] && { log "stage 1 done (C4_STOP_AFTER_HGI)"; exit 0; }
if [ -n "${C4_FUSE_ONLY:-}" ]; then fuse_root $C4_FUSE_ONLY; rc=$?; log "fuse-only $C4_FUSE_ONLY rc=$rc"; exit $rc; fi
memok || exit 22   # Fable review: the floor must also guard the fusion fan-out when stage 1 is skipped
# S1: one process builds (or reads + verifies) $OUTPUT_DIR/_regions/<state> with add_next_region's own defaults, so no two
# region passes can ever race to create it.
seed_regions(){ ( cd $JWC && DATA_ROOT=$dr OUTPUT_DIR=$BASE/output_jisa PYTHONPATH=$JWC:$JWC/src nice -n 10 "$PY" -c "import sys
from data.inputs.regions import get_place_region_map, region_cache_dir
m = get_place_region_map(sys.argv[1]); print('region map', region_cache_dir(sys.argv[1]), len(m), 'places')" $st ); }
tf=$(date +%s); log "fusions start (6 roots, FUSE_PAR=$FUSE_PAR, fuse_omp=$FOMP)"
seed_regions > $HS/.seed_regions.log 2>&1 || { log "region map seed FAILED ($(tail -1 $HS/.seed_regions.log | cut -c1-150))"; exit 25; }
log "$(tail -1 $HS/.seed_regions.log)"
fpid=(); for k in assembled 0 1 2 3 4; do
  while [ $(jobs -rp | wc -l) -ge $FUSE_PAR ]; do sleep 5; done
  fuse_root $k & fpid[${#fpid[@]}]=$!
done
frc=0; i=0; for k in assembled 0 1 2 3 4; do wait ${fpid[$i]}; r=$?; i=$((i+1)); [ $r -eq 0 ] || { log "root $k fusion/region rc=$r"; frc=$r; }; done
[ $frc -eq 0 ] || exit $frc
log "fusions + region labels done wall=$(( $(date +%s) - tf ))s"
# 4. per-fold layout + pairing
fail=0
while read -r arm poi reg; do
  key=${poi#fusion/}
  for k in 0 1 2 3 4; do mkdir -p $HS/perfold/$key/fold$k
    ln -sfn $HS/builds/fold$k/$poi/$st/input $HS/perfold/$key/fold$k/input
    ln -sfn $HS/builds/fold$k/fusion/$reg/$st/input $HS/perfold/$key/fold$k/region_input; done
  ref=$HS/$poi; [ $poi = hgi ] && ref=$HS/hgi
  pl=$(mktemp); ( cd $JW && "$PY" scripts/jisa/check_arm_inputs.py "$Q5" $st --arms B0=$b0ref $arm=${ref%/} --perfold $arm=$HS/perfold/$key --region-input $arm=perfold ) > $pl 2>&1; c=$?
  log "pairing $arm rc=$c ($(tail -1 $pl | cut -c1-160))"; rm -f $pl; [ $c -eq 0 ] || fail=1
done < <(pairs_of)
[ $fail = 0 ] || exit 33
# (4) identity proof against the A4q_siren cell of this (state, ss)
meta=$CELLS/A4q_siren-$st-p${ss}s${ss}/predictions_meta.json
"$PY" - $meta $HS/perfold/courb_hgi_siren_time <<'PYEOF' || { log "IDENTITY PROOF FAILED (see above)"; exit 34; }
import hashlib, json, sys
from pathlib import Path
m = json.load(open(sys.argv[1])); pf = Path(sys.argv[2]); bad = 0; n = 0
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
want = [(f["fold"], "input", t, f[t]["sha256"]) for f in m["lineage"]["perfold_input"]["folds"] for t in ("category", "next") if t in f]
want += [(f["fold"], "region_input", "next", f["sha256"]) for f in (m["lineage"].get("region_input") or {}).get("files", [])]
for k, sub, t, h in want:   # 5 folds x (category, next) + 5 region next tables = 15
    got = sha(pf / f"fold{k}" / sub / f"{t}.parquet"); n += 1
    if got != h:
        bad += 1; print(f"[hs] MISMATCH fold{k} {sub}/{t}: rebuilt {got[:12]} != cell {h[:12]}")
print(f"[hs] identity proof: {n - bad}/{n} per-fold tables equal to the A4q_siren cell's lineage")
sys.exit(1 if bad or n != 15 else 0)
PYEOF
log "ALL OK state=$st ss=$ss"; exit 0
