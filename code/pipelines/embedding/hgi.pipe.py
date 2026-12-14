"""HGI Pipeline — train HGI embeddings (5-stage), generate inputs. Usage: python pipelines/embedding/hgi.pipe.py"""

import sys
from pathlib import Path

_root = Path(__file__).resolve().parent.parent.parent
_src = str(_root / "src")
_research = str(_root / "research")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _research not in sys.path:
    sys.path.insert(0, _research)

import logging
import pickle as pkl
from argparse import Namespace
from copy import copy
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor, as_completed

import torch

from configs.globals import DEVICE
from configs.paths import Resources, EmbeddingEngine, IoPaths
from configs.model import InputsConfig
from embeddings.hgi.hgi import train_hgi
from embeddings.hgi.preprocess import preprocess_hgi
from embeddings.hgi.poi2vec import train_poi2vec
from embeddings.hgi.feature_modes import (
    apply_feature_split, apply_poi_edges, build_mode_features, resolve_hgi_arch, resolve_poi_features,
    scrub_label_channels, should_scrub, write_provenance,
)
from embeddings.hgi.utils import seed_all
from data.inputs.builders import generate_category_input, generate_next_input_from_poi

# Grid-borough generator for cities without a census tract shapefile
from etl.utils.grid_boroughs import create_grid_boroughs

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# =============================================================================
# SETTINGS
# =============================================================================

MAX_WORKERS = 2

# =============================================================================
# CONFIG
# =============================================================================

# Mirrors RightBank/HGI/train.py (Huang et al., ISPRS 2023).
# lr=0.006 requires the 40-epoch LinearWarmup in train_hgi — don't change one without the other.
# cross_region_weight (w_r, Eq. 2): scales inversely with POI density.
# Only Alabama has been swept; other values are extrapolated from density. See hgi/README.md §5.
CONFIG = Namespace(
    dim=InputsConfig.EMBEDDING_DIM,
    alpha=0.5,
    attention_head=4,
    lr=0.006,
    gamma=1.0,
    max_norm=0.9,
    epoch=2000,
    warmup_period=40,
    poi2vec_epochs=100,
    force_preprocess=True,
    cross_region_weight=0.7,
    device='cpu',  # CPU pinned: HGI small-ops workload is ~176x slower on MPS
    shapefile=None,
    # --- opt-in, default-off (JISA leak study; defaults reproduce the historical build) ---
    # Hard-negative share of HierarchicalGraphInfomax (0.25 = reference; train_hgi read this via
    # getattr with the same default before it was exposed here). Forced to 0.0 by covisit/nbr;
    # left as set for 'table' (warned above 0). The JISA campaign uses 0 for every label-free /
    # fold-aware mode (scripts/jisa/hgi_nbr_build.py passes 0 for HGI-ctx).
    hard_neg_prob=0.25,
    # Node features of the HGI GCN: 'fclass' (POI2Vec fine-class vectors, today's build),
    # 'covisit' (HGI-nolabel, research/embeddings/hgi/poi2vec_covisit.py),
    # 'nbr' (HGI-nbr, research/embeddings/hgi/nbr_features.py) or
    # 'table' (HGI-ctx, research/embeddings/hgi/table_features.py). See feature_modes.py.
    poi_features='fclass',
    # table only: per-POI parquet (placeid + feature columns, e.g. ctx_0..ctx_102), aligned by placeid;
    # every graph POI must be present. Optional concat='covisit' -> x = [table | covisit skip-gram].
    poi_features_table=None,
    poi_features_table_concat=None,
    # nbr only: CSV of placeids whose category contributes nothing (one fold's test POIs).
    mask_placeids=None,
    nbr_mask_mode='exclude',
    # covisit only: co-visit window, share of Delaunay-walk positives, skip-gram epochs, dedup.
    covisit_k=5,
    covisit_walk_mix=0.5,
    covisit_epochs=10,
    covisit_dedup=True,
    # covisit only: CSV of allowed user ids (column 'userid'); co-visit pairs from those users only
    # (Delaunay walks unchanged). None = all users (the historical build).
    covisit_users_csv=None,
    # Seed for python/numpy/torch (feature stage + HGI). None = unseeded, the historical behaviour.
    seed=None,
    # --- opt-in HGI architecture (JISA HGI-ctx recipes, 2026-10-15; non-fclass modes only) ---
    # POI-level GCN edges: 'delaunay' (today) | 'none' (self-loops only; region/city hierarchy unchanged)
    # | 'delaunay+transitions' | 'transitions' (consecutive-visit edges, research/embeddings/hgi/transition_edges.py).
    poi_edges='delaunay',
    # transitions only: max step offset (1 = next visit), weight 'log1p' (count, max-normalised) | 'binary',
    # symmetric (both directions, summed) or one direction ('forward' a->b | 'backward' b->a), and the CSV of
    # allowed user ids (None = all users, recorded users_scope='all_users'; fold builds pass the fold's
    # training users).
    transitions_k=1,
    transitions_weight='log1p',
    transitions_symmetric=True,
    transitions_direction='forward',
    transitions_users_csv=None,
    # > 0: + recon_lambda * MSE(Linear(poi_emb), z-scored node features of this build); logged per epoch.
    recon_lambda=0.0,
    # table only: None | {'propagate': [cols/prefix*], 'skip': [...]} | 'ctx_split_recon1'. Skip columns
    # bypass message passing (own-row linear skip, model/POIEncoder.py::SplitPOIEncoder).
    feature_split=None,
    # None | table: 'hgi_ctx_noedge' | 'hgi_ctx_recon' | 'hgi_ctx_split_recon'; covisit: 'hgi_seq' |
    # 'hgi_seq_recon' (feature_modes.HGI_RECIPES / RECIPE_MODES).
    hgi_recipe=None,
)

# =============================================================================
# STATES
# Ordered dict — execution follows insertion order, MAX_WORKERS at a time.
# Each entry: 'StateName': {'shapefile': <Resource>, ...overrides, 'config': <Namespace>}
# When 'config' key is absent, CONFIG (default) is used.
# =============================================================================

STATES = {
    # ── Gowalla (US states — census tract shapefiles available) ─────────────
    # 'Alabama':    {'shapefile': Resources.TL_AL, 'cross_region_weight': 0.7},
    # 'California': {'shapefile': Resources.TL_CA, 'cross_region_weight': 0.7},
    # 'Arizona':    {'shapefile': Resources.TL_AZ, 'cross_region_weight': 0.7},
    # 'Florida':    {'shapefile': Resources.TL_FL, 'cross_region_weight': 0.7},
    # 'Texas':      {'shapefile': Resources.TL_TX, 'cross_region_weight': 0.7},
    # ── Foursquare TIST2015 ─────────────────────────────────────────────────
    'nyc_fsq':   {'shapefile': Resources.TL_NY,  'cross_region_weight': 0.7},
    # Tokyo: no census tract shapefile → synthetic 0.01° grid (see grid_boroughs.py)
    # 'tokyo_fsq': {'shapefile': Resources.GRID,   'cross_region_weight': 0.7},  # already done
    # ── Massive-STEPS ───────────────────────────────────────────────────────
    'new_york_ms': {'shapefile': Resources.TL_NY,  'cross_region_weight': 0.7},
    # 'tokyo_ms':    {'shapefile': Resources.GRID,   'cross_region_weight': 0.7},  # already done
    # Istanbul: regions are OSM mahalle (admin), not a TIGER shapefile. Build by
    # pre-placing the mahalle boroughs CSV at output/hgi/istanbul/temp/boroughs_area.csv
    # (cp from output/check2hgi/istanbul/temp/ — same 520/964-region taxonomy the
    # check2hgi substrate uses) so shapefile=None consumes mahalle, not a grid:
    #   'istanbul': {'shapefile': None, 'cross_region_weight': 0.7},
    # Built 2026-06-25 for STAN stl_hgi (verified: HGI region_id == check2hgi
    # region_idx, 29945/29945 POIs). Needs the preprocess.py null-geometry drop
    # (FSQ check-ins carry missing coords).
}

# =============================================================================
# PIPELINE
# =============================================================================


def _get_boroughs_file(name: str, shapefile) -> str | None:
    """Return cta_file path: pre-built CSV if it exists, else None (preprocess_hgi creates it).
    For grid-based cities (shapefile=None), build the CSV from the checkins bounding box.
    """
    boroughs_path = IoPaths.HGI.get_boroughs_file(name)
    if boroughs_path.exists():
        return str(boroughs_path)
    if shapefile is None:
        # Build synthetic grid boroughs from the city's POI bounding box
        checkins_path = IoPaths.get_city(name)
        logger.info(f"[setup] {name}: shapefile=None → building grid boroughs from {checkins_path}")
        create_grid_boroughs(checkins_path, boroughs_path, cell_size_deg=0.01)
        return str(boroughs_path)
    return None  # Let preprocess_hgi build it from the shapefile


def process_state(name: str, state_cfg: dict) -> bool:
    """Run full HGI pipeline for a single state (5 stages)."""
    try:
        state_cfg = dict(state_cfg)
        base = state_cfg.pop('config', CONFIG)
        config = copy(base)
        config.shapefile = state_cfg.pop('shapefile')
        for k, v in state_cfg.items():
            setattr(config, k, v)

        poi_features = resolve_poi_features(config)  # validates; non-fclass forces hard_neg_prob=0
        # Opt-in architecture / recipe (None = default build, nothing touched); explicit epoch wins.
        hgi_arch = resolve_hgi_arch(config, poi_features, explicit=set(state_cfg))
        seed = getattr(config, 'seed', None)

        w_r = config.cross_region_weight
        shapefile_str = str(config.shapefile) if config.shapefile is not None else None
        cta_file = _get_boroughs_file(name, config.shapefile)
        logger.info(f"[setup] {name}: cross_region_weight w_r={w_r}, shapefile={shapefile_str or 'grid'}")
        if poi_features != 'fclass' or seed is not None:
            logger.info(f"[setup] {name}: poi_features={poi_features}, seed={seed}, "
                        f"hard_neg_prob={config.hard_neg_prob}, mask_placeids={getattr(config, 'mask_placeids', None)}"
                        + (f", table={config.poi_features_table}, concat={getattr(config, 'poi_features_table_concat', None)}"
                           if poi_features == 'table' else ''))

        # 1. Build -> edges.csv .csv (needed by POI2Vec)
        logger.info(f"[1/5] Building graph: {name}")
        preprocess_hgi(
            city=name, city_shapefile=shapefile_str, poi_emb_path=None,
            cta_file=cta_file, cross_region_weight=w_r,
        )

        if seed is not None:
            seed_all(seed)

        if poi_features == 'fclass':
            # 2. Train POI2Vec (walks -> fclass embeddings -> POI embeddings)
            logger.info(f"[2/5] Training POI2Vec: {name}")
            poi_emb_path = train_poi2vec(
                city=name, epochs=config.poi2vec_epochs,
                embedding_dim=config.dim,
                device="cuda" if torch.cuda.is_available() else "cpu"
            )
        else:
            # 2'. Label-free (covisit), neighbour-label (nbr) or table (ctx) node features; POI2Vec is skipped.
            logger.info(f"[2/5] Building {poi_features} node features: {name}")
            poi_emb_path = build_mode_features(name, poi_features, config)
            if hgi_arch is not None:
                apply_feature_split(config, poi_emb_path)  # no-op unless feature_split is set
                logger.info(f"[setup] {name}: hgi_arch={hgi_arch} epoch={config.epoch}")

        # 3. Preprocess with learned embeddings -> save pickle
        logger.info(f"[3/5] Preprocessing with embeddings: {name}")
        data = preprocess_hgi(
            city=name, city_shapefile=shapefile_str,
            poi_emb_path=str(poi_emb_path),
            cta_file=cta_file, cross_region_weight=w_r,
        )
        if should_scrub(poi_features, config):
            data = scrub_label_channels(data)  # fine-class region similarity is unused at hard_neg_prob=0
        if hgi_arch is not None and hgi_arch.get("transitions") is not None:
            # Opt-in consecutive-visit edges (allowed users only) merged into the POI edge list.
            data = apply_poi_edges(name, data, config)
            config.transition_meta = data.get("transition_meta")

        graph_data_file = IoPaths.HGI.get_graph_data_file(name)
        graph_data_file.parent.mkdir(parents=True, exist_ok=True)
        with open(graph_data_file, "wb") as f:
            pkl.dump(data, f)
        logger.info(f"Saved graph data: {graph_data_file}")

        # 4. Train HGI model (train_hgi seeds itself when config.seed is set)
        logger.info(f"[4/5] Training HGI: {name}")
        train_hgi(name, config)
        if poi_features != 'fclass':
            logger.info(f"Provenance: {write_provenance(name, poi_features, config, poi_emb_path)}")

        # 5. Generate downstream inputs
        logger.info(f"[5/5] Generating inputs: {name}")
        generate_category_input(name, EmbeddingEngine.HGI)
        generate_next_input_from_poi(name, EmbeddingEngine.HGI)

        return True
    except Exception as e:
        logger.error(f"Failed processing {name}: {e}", exc_info=True)
        return False


def run_pipeline():
    """Process all configured states in order, MAX_WORKERS at a time."""
    logger.info(
        f"HGI Pipeline - {len(STATES)} state(s) | "
        f"hgi_device={CONFIG.device} | global_device={DEVICE} | dim={CONFIG.dim} | "
        f"poi_features={CONFIG.poi_features}"
    )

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


if __name__ == '__main__':
    results = run_pipeline()
    exit(0 if all(results.values()) else 1)
