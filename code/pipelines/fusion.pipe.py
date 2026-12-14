#!/usr/bin/env python3
"""Fusion Pipeline — generate fused multi-embedding inputs. Usage: python pipelines/fusion.pipe.py"""

import sys
import logging
import dataclasses
from pathlib import Path
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor, as_completed

_root = Path(__file__).resolve().parent.parent
_src = str(_root / "src")
_research = str(_root / "research")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _research not in sys.path:
    sys.path.insert(0, _research)

from configs.embedding_fusion import get_preset
from configs.paths import IoPaths
from data.inputs.fusion import MultiEmbeddingInputGenerator, fusion_output_paths, write_fusion_manifest

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# =============================================================================
# SETTINGS
# =============================================================================

MAX_WORKERS = 2  # Fusion is memory-intensive
FUSION_PRESET = "space_hgi_time"  # Options: space_hgi_time, hgi_time, space_time,
#                                   courb_hgi_sphere_time, courb_hgi_siren_time, courb_hgi_space_time

# CoUrb 2026 (ST-MTLNet) layout + E1 ablation arms — JISA extension, opt-in via a per-state
# 'preset' override (loc tag in {sphere, siren, space} = Sphere2Vec / SIREN / Space2Vec):
#   A4 courb_hgi_<loc>_time  [HGI || loc || time]  192-D  (= ST-MTLNet)
#   A2 courb_hgi_<loc>       [HGI || loc]          128-D
#   A3 courb_hgi_time        [HGI || time]         128-D
#   A5 courb_<loc>_time      [loc || time]         128-D  (static task labelled by the loc table)
#   category (one row per POI): rows = places in every source, label = mode of the place's visit
#   categories in the check-in file (static_label="mode", shared by all arms);
#   time = Time2Vec pooled per POI, time_pooling="mean" (preset default);
#   optional per-state 'time_pooling': 'first' reproduces the workshop ETL's drop_duplicates.
#   next (9-visit windows, stride 9, min 5, zero pad): per visit [place sources || Time2Vec(check-in)].
#   Needs output/{hgi,<loc>,time2vec}/<state>/embeddings.parquet; train with --embedding-dim 192|128.
# Single-source presets (same labels/rows as the arms above; vectors = the single-engine ones):
#   A1 courb_hgi [HGI] 64-D | B0 courb_dgi [DGI] 64-D | B0w courb_dgi192 [DGI] 192-D, the latter
#   run with OUTPUT_DIR = the 192-D DGI root (exact_source_dims refuses a mismatched root).
# These presets write to output/fusion/<preset>/<state>/input/ (+ manifest.json), so they never
# overwrite each other or the default output/fusion/<state>/input/ of the older presets.
# JISA declared corrections (2026-10-15, opt-in, configs.embedding_fusion.JISA_CORRECTION_PRESETS):
#   courb_hgi_siren_time_rms / courb_hgi_sphere_time_rms / courb_hgi_rms — per-block RMS rescaling
#     (scalars in manifest.json + block_scales.json);
#   courb_hgi_{siren,sphere}_tcode[_hist] — fixed periodic time code (EmbeddingEngine.TIMECODE,
#     needs output/timecode/<state>/embeddings.parquet); _hist = static visit-time histogram.
#   courb_hgi_loccode_{time,tcode} — fixed multi-scale Fourier location code in place of SIREN
#     (EmbeddingEngine.LOCCODE, needs output/loccode/<state>/embeddings.parquet).
# JISA context block as a fusion source (2026-10-23, opt-in, configs.embedding_fusion.CTX_PRESETS):
#   <base>_ctx (D=103) / <base>_ctx64 (64) / <base>_ctx_temporal (39), base in courb_hgi_siren_time,
#   courb_hgi_sphere_time (192 -> 295 at D=103), courb_hgi, courb_dgi (64 -> 167), courb_hgi_siren,
#   courb_hgi_time (128 -> 231): the ctx row of each place joined by placeid into BOTH tasks
#   (category.parquet and every visit of the next.parquet windows). Reads
#   $OUTPUT_DIR/ctx/<state>/ctx.parquet -- make $OUTPUT_DIR/ctx/<state> a symlink to the ctx root's
#   block dir (scripts/jisa/ctx_build.py: <root>/ctx/<state>, <root>/ctx64/<state>, ctx_v2/...).
#   The table's width must equal the preset's D; a static or window place without a ctx row is
#   refused. The fold-aware block belongs to one split seed: one OUTPUT_DIR per (ctx root, seed).
#   Train with --embedding-dim 295|167|231 (..). The next writer always streams for these presets.
#   Cost (TX, 4.09M check-ins, ~460k windows, 295-D): next.parquet ~460k x 2655 float32 = ~4.9 GB;
#   build peak RAM ~18-20 GB (the aligned/fused 4.09M x 295 check-in frame ~4.8 GB, held up to 3x
#   while fusing, + a 200k-row streaming buffer ~2.1 GB, x3 at a flush; MTL_NEXT_BUILD_CHUNK_ROWS
#   lowers the latter). Run CA/TX with MAX_WORKERS = 1. (Any CoUrb preset at CA/TX also needs
#   MTL_NEXT_INPUT_STREAMING=1: the legacy writer holds ~2 x N x (9D+2) x 128 bytes.)
# JISA HGI region output as a fusion source (2026-10-23, opt-in, configs.embedding_fusion.HGI_REGION_PRESETS):
#   courb_hgir_<loc>_time [HGI_REGION || loc || Time2Vec] 192-D (the next-REGION task's input),
#   courb_hgipr_<loc>_time [HGI || HGI_REGION || loc || Time2Vec] 256-D (POI || region, category tasks),
#   courb_hgir (64) / courb_hgipr (128) for IST; loc in sphere, siren, space, loccode. Reads
#   $OUTPUT_DIR/hgi/<state>/region_embeddings_by_place.parquet (scripts/jisa/hgi_region_table.py
#   --hgi-dir $OUTPUT_DIR/hgi/<state>; hgi_nbr_build.py --region-table writes it for the assembled root).
#   Same rows / windows / labels as courb_hgi_<loc>_time. TX next.parquet ~460k x (9x192+2) float32
#   = ~3.2 GB (courb_hgipr: 9x256 -> ~4.2 GB).

# =============================================================================
# STATES
# Ordered dict — execution follows insertion order, MAX_WORKERS at a time.
# Optional 'preset' override per state (defaults to FUSION_PRESET above), and optional
# 'time_pooling' override ('mean' | 'first') for presets that declare pooling.
# =============================================================================

STATES = {
    'arizona': {},
    'florida': {},

    'alabama': {},
    'california': {},
    'texas': {},

    # Istanbul (and any CoUrb cell) — opt-in, e.g.:
    # 'istanbul': {'preset': 'courb_hgi_sphere_time'},
    # 'alabama': {'preset': 'courb_hgi_siren_time', 'time_pooling': 'first'},
}


def resolve_fusion_config(state_cfg: dict):
    """Preset named by state_cfg['preset'] (default FUSION_PRESET), with an optional
    state_cfg['time_pooling'] override applied via dataclasses.replace (re-validated)."""
    preset = state_cfg.get('preset', FUSION_PRESET)
    fusion_config = get_preset(preset)
    if 'time_pooling' in state_cfg:
        if fusion_config.time_pooling is None:
            raise ValueError(
                f"preset '{preset}' declares no time_pooling; the 'time_pooling' override only "
                f"applies to presets that pool a check-in-level source for the category task"
            )
        fusion_config = dataclasses.replace(fusion_config, time_pooling=state_cfg['time_pooling'])
    return preset, fusion_config


# =============================================================================
# PIPELINE
# =============================================================================


def process_state(state: str, state_cfg: dict) -> bool:
    """Generate fusion inputs for a single state."""
    try:
        preset, fusion_config = resolve_fusion_config(state_cfg)
        logger.info(
            f"[{state}] preset='{preset}' | "
            f"cat_dim={fusion_config.get_category_dim()} | next_dim={fusion_config.get_next_dim()}"
            + ("" if fusion_config.time_pooling is None else f" | time_pooling={fusion_config.time_pooling}")
        )

        generator = MultiEmbeddingInputGenerator(state, fusion_config)

        # output_subdir=None (every pre-CoUrb preset) -> the IoPaths fusion paths, unchanged
        out_paths = fusion_output_paths(state, fusion_config.output_subdir)
        category_path = out_paths["category"]
        sequences_path = out_paths["sequences"]
        next_path = out_paths["next"]

        category_path.parent.mkdir(parents=True, exist_ok=True)
        sequences_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info(f"[{state}] [1/2] Generating category input...")
        generator.generate_category_input(str(category_path))

        logger.info(f"[{state}] [2/2] Generating next-POI input...")
        generator.generate_next_input(str(sequences_path), str(next_path))

        generator.loader.clear_cache()

        if "manifest" in out_paths:
            extra = {}
            if fusion_config.block_rescale is not None:  # JISA correction 2 (opt-in) only
                extra["block_scales"] = getattr(generator, "block_scales_record", None)
            write_fusion_manifest(out_paths["manifest"], preset, state, fusion_config, out_paths,
                                  static_rows=getattr(generator, "static_label_stats", None), **extra)
            logger.info(f"[{state}] manifest -> {out_paths['manifest']}")

        logger.info(f"[{state}] Complete")
        return True

    except Exception as e:
        logger.error(f"[{state}] Failed: {e}", exc_info=True)
        return False


def run_pipeline() -> dict:
    """Process all configured states in order, MAX_WORKERS at a time."""
    logger.info(f"Fusion Pipeline - {len(STATES)} state(s) | preset={FUSION_PRESET}")

    start = datetime.now()
    results = {}
    states = list(STATES.items())

    for i in range(0, len(states), MAX_WORKERS):
        chunk = states[i:i + MAX_WORKERS]
        if MAX_WORKERS == 1:
            for name, cfg in chunk:
                results[name] = process_state(name, cfg)
        else:
            with ProcessPoolExecutor(max_workers=MAX_WORKERS) as executor:
                futures = {
                    executor.submit(process_state, name, dict(cfg)): name
                    for name, cfg in chunk
                }
                for future in as_completed(futures):
                    results[futures[future]] = future.result()

    duration = (datetime.now() - start).total_seconds()
    success = sum(results.values())
    logger.info(f"Completed: {success}/{len(STATES)} succeeded in {duration / 60:.1f}min")
    for name, ok in results.items():
        logger.info(f"  {'✓' if ok else '✗'} {name}")

    return results


if __name__ == "__main__":
    results = run_pipeline()
    exit(0 if all(results.values()) else 1)
