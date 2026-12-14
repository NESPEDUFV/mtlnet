#!/usr/bin/env bash
# box_static_read_tx_p3.sh -- DRAFT for jisa (2026-11-14). ON THE BOX. The TEXAS P=3 static read: box_static_read.sh (aaf02199)
# with these changes and nothing else:
#   (1) Texas lines only; scope file REQUIRED (scope_texas_p3_{main,fe,abl}.txt); roots in output_jisa/_static_families_tx_p3
#       (the P=2 static roots, which mix all states, are not touched), built by build_static_roots_tx_p3.py;
#   (2) per family, the MODE comes from the book, as the builder checks it: Texas reads under <family> (the ladder closed
#       it at P=3, sealed read) -> dry-run + the standard reader, out texas_<family>__static.txt (book study
#       <family>__static); under <family>__descriptive_p3 (open/capped) -> tx_descriptive_read_pn.py (aa5a2f2a) pairs
#       0,1,7, out texas_<family>__static.DESCRIPTIVE_P3.txt (book study <family>__static__descriptive_p3);
#   (3) busy() also matches tx_descriptive_read_pn.py; ledger tag "G4C4 STATIC READ texas p3".
# Original header follows.
# box_static_read.sh -- DRAFT for jisa (2026-11-13). ON THE BOX. The STATIC-task read (category classification) of the
# campaign4 families: author 2026-11-13 ~21:58 UTC ("Sim, mas estabeleça uma margem com base nos resultados de validação"),
# rule registered in log.md ~22:00, band-top definition 22:20, delta_static = 1.0 pp frozen 22:32 UTC.
# Same discipline as box_tx_descriptive_read_fe.sh (fd9ca622 lineage):
#   * mtlcheck_compare at dd0f116; never beside an mtlcheck compare (one writer on the book); beside a cell is fine;
#   * STRUCTURE FIRST, nothing read: build_static_roots.py (book fingerprints -> static cells, ladder stamp, placeid order of
#     category.parquet between the two arms, expected cell count), then `compare --dry-run` of every non-Texas line (all
#     guards, no number, no book entry: cli._run_family returns at _dry_run before _record_reads). Any refusal here = REFUSED,
#     nothing read, no FAILED marker (logistics);
#   * book backup before the first read;
#   * ONE read per (state, family): an existing output is skipped, a FAILED marker stops the run (human decision);
#     <out>.tmp -> rename at rc=0; rc!=0 -> <out>.FAILED_*, EXCEPT (jisa 2026-11-13 ~23:00 UTC) rc!=0 with the book count
#     unchanged AND stderr ending in one of the two guards that fire before any number (_assert_paired_windows
#     "conjuntos de janela DIFERENTES", _assert_class_support "rest on fewer than N users") -> <out>.REFUSED_*, ledger
#     REFUSED with the guard's name, STOP (exit 4), no FAILED marker;
#   * non-Texas: the standard reader `mtlcheck.cli compare <root> --analysis <static toml> --state <st>` on the static root
#     <family>__static (book study = the root name); Texas: tx_descriptive_read.py (ded23634, point values only, P=2) on the
#     same root, pairs 0,7 (book study <family>__static__descriptive_p2);
#   * taskset 16-27, nice 19, <= 4 BLAS threads; nothing printed from a read; ledger tag "G4C4 STATIC READ".
# Usage: box_static_read.sh [scope file]   (default: scope_first.txt beside this script; scope_texas_fe.txt after the Texas fe read)
# Every command inside the two `while read` loops reads </dev/null, so none can swallow the remaining scope lines (jisa).
set -u
B=/dados/poimtlnet; L=$B/output_jisa/_logs; R=$L/LEDGER.txt; PY=~/PoiMtlNet/.venv/bin/python
S=$B/jisa_scripts/static_read; RS=$S/recipes_static; G=$B/output_jisa/_static_families_tx_p3; O=$L/g4_c4_reads; mkdir -p $O $G
I=$B/jisa_scripts/tx_descriptive_read_pn.py; SCOPE=${1:?scope file required}; T="G4C4 STATIC READ texas p3"
log(){ echo "$* $(date '+%F %T')" >> $R; }
cd $B/mtlcheck_compare || { log "$T STOPPED: no mtlcheck_compare"; exit 1; }
MC=$(git log -1 --format=%h); [ "$MC" = dd0f116 ] || { log "$T STOPPED: mtlcheck_compare at $MC, not dd0f116"; exit 2; }
[ -f $I ] && [ "$(md5sum $I | cut -c1-8)" = aa5a2f2a ] || { log "$T REFUSED: descriptive instrument missing or not aa5a2f2a"; exit 2; }
BK=$B/mtlcheck_compare/mtlcheck/studies/READ_LEDGER.json
nb(){ $PY -c "import json,sys; print(len(json.load(open(sys.argv[1]))['reads']))" $BK 2>/dev/null < /dev/null || echo "?"; }
busy(){ pgrep -f '[m]tlcheck.cli compare' > /dev/null < /dev/null || pgrep -f '[t]x_descriptive_read[_a-z]*[.]py' > /dev/null < /dev/null; }
mode(){   # (2) sealed | descriptive_p3, from the book (the builder refuses none-or-both before this is called)
  $PY -c 'import json,sys; b=json.load(open(sys.argv[1]))["reads"]; f=sys.argv[2]
s=[x for x in (f, f + "__descriptive_p3") if any(r["study"] == x and r["state"] == "texas" for r in b)]
print("sealed" if s == [f] else "descriptive_p3" if len(s) == 1 else "none")' $BK $1 < /dev/null; }
export PYTHONPATH=$B/mtlcheck_compare/mtlcheck/src OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 NUMEXPR_NUM_THREADS=4
lines(){ grep -v '^#' $SCOPE | grep -v '^ *$'; }
toml(){ echo $RS/analysis_${1#jisa_}__static.toml; }

# 1. structure only: roots + checks (no outcome read, see build_static_roots.py). Static sources: campaign4 static/, the Mac
#    stage, and (ablation pass, jisa 2026-11-14) campaign3/ and campaign/ static/, where the reused A5 cells keep their
#    static half; a cell is chosen only by the book fingerprint, and copies of one fingerprint must be byte-identical.
grep -v "^#" $SCOPE | grep -v "^ *$" | grep -qv "^texas " && { log "$T REFUSED: $(basename $SCOPE) has a non-Texas line (nothing read)"; exit 2; }
taskset -c 16-27 nice -n 19 $PY $S/build_static_roots_tx_p3.py $SCOPE $G $B/runs_jisa/campaign4/eqw/static $B/output_jisa/_static_from_mac \
    $B/runs_jisa/campaign3/eqw/static $B/runs_jisa/campaign/eqw/static \
    > $L/static_roots_build_tx_p3.log 2>&1 || { log "$T REFUSED at the structure checks: $(tail -1 $L/static_roots_build_tx_p3.log) (nothing read)"; exit 2; }
log "$T roots built: $(grep -c '^OK ' $L/static_roots_build_tx_p3.log) (state, family) lines OK ($L/static_roots_build_tx_p3.log)"
# 2. analysis files + dry runs (sealed Texas lines only)
while read st fam; do
  [ -f "$(toml $fam)" ] || { log "$T REFUSED: no $(toml $fam) (nothing read)"; exit 2; }
  m=$(mode $fam); case $m in sealed) ;; descriptive_p3) continue ;; *) log "$T REFUSED: $fam has no single P=3 sequential read in the book (nothing read)"; exit 2 ;; esac
  busy && { log "$T STOPPED before the dry-run of $st $fam: another compare is running"; exit 7; }
  taskset -c 16-27 nice -n 19 $PY -m mtlcheck.cli compare $G/${fam}__static --analysis $(toml $fam) --state $st --dry-run \
      < /dev/null > $O/${st}_${fam}__static.dryrun.txt 2>&1 || { log "$T REFUSED: dry-run of $st $fam rc!=0 (see ${st}_${fam}__static.dryrun.txt; nothing read)"; exit 2; }
done < <(lines)
log "$T dry-runs passed for every sealed line of $(basename $SCOPE)"
# 3. book backup
busy && { log "$T STOPPED: another compare is running"; exit 7; }
ts=$(date +%Y%m%d_%H%M%S); cp -p $BK $L/READ_LEDGER.json.bak_${ts}_pre_static && sync || { log "$T STOPPED: book backup failed"; exit 8; }
log "$T book backup: $L/READ_LEDGER.json.bak_${ts}_pre_static ($(nb) entries)"
log "$T START mtlcheck=$MC scope=$(basename $SCOPE) ($(lines | wc -l) lines) delta_static=1.0 (author 2026-11-13; log.md 22:32 UTC)"
# 4. reads, once each
while read st fam; do
  m=$(mode $fam)
  if [ $m = descriptive_p3 ]; then out=$O/texas_${fam}__static.DESCRIPTIVE_P3.txt; else out=$O/texas_${fam}__static.txt; fi
  [ -s $out ] && { log "$T SKIP $st $fam (already read once)"; continue; }
  ls $out.FAILED_* < /dev/null > /dev/null 2>&1 && { log "$T STOPPED: an earlier read of $st $fam failed -- human decision"; exit 6; }
  busy && { log "$T STOPPED before $st $fam: another compare is running"; exit 7; }
  n0=$(nb); t0=$(date +%s)
  if [ $m = descriptive_p3 ]; then
    taskset -c 16-27 nice -n 19 $PY $I $G/${fam}__static $(toml $fam) texas 0,1,7 $out.tmp < /dev/null > $out.log 2>&1; rc=$?
  else
    taskset -c 16-27 nice -n 19 $PY -m mtlcheck.cli compare $G/${fam}__static --analysis $(toml $fam) --state $st \
        < /dev/null > $out.tmp 2> $out.log; rc=$?
  fi
  if [ $rc -eq 0 ] && [ -s $out.tmp ]; then sync $out.tmp < /dev/null; mv $out.tmp $out < /dev/null; sync $out < /dev/null
    log "$T $st $fam rc=0 wall=$(( $(date +%s) - t0 ))s out=$out (book: $n0 -> $(nb) entries)"
  else n1=$(nb); g=$(tail -n 3 $out.log < /dev/null | grep -o "conjuntos de janela DIFERENTES\|rest on fewer than [0-9]* users" < /dev/null | tail -1)
    if [ "$n1" = "$n0" ] && [ -n "$g" ]; then   # jisa 2026-11-13 ~23:00 UTC: a guard that fires before any number = REFUSED
      case "$g" in conj*) gn=_assert_paired_windows;; *) gn=_assert_class_support;; esac
      ro=$out.REFUSED_rc${rc}_$(date +%Y%m%d_%H%M%S); [ -e $out.tmp ] && mv $out.tmp $ro < /dev/null || touch $ro; sync $ro < /dev/null
      log "$T REFUSED at $st $fam by $gn (rc=$rc; before any number; book unchanged at $n0 entries; $(basename $ro); stderr in $(basename $out.log)) -- stopped, tell jisa"; exit 4; fi
    fo=$out.FAILED_rc${rc}_$(date +%Y%m%d_%H%M%S); [ -e $out.tmp ] && mv $out.tmp $fo < /dev/null || touch $fo; sync $fo < /dev/null
    log "$T STOPPED at $st $fam (rc=$rc; $(basename $fo); stderr in $(basename $out.log); book: $n0 -> $(nb) entries)"; exit 5; fi
done < <(lines)
log "$T DONE"
