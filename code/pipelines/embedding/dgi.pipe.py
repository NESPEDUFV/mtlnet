"""DGI Pipeline — preprocess, train embeddings, generate inputs. Usage: python pipelines/embedding/dgi.pipe.py"""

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
from argparse import Namespace
from copy import copy
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor, as_completed

from configs.globals import DEVICE
from configs.paths import Resources, EmbeddingEngine
from configs.model import InputsConfig
from embeddings.dgi.dgi import create_embedding
from embeddings.dgi.preprocess import preprocess_dgi
from embeddings.dgi.feature_modes import feature_kwargs, resolve_poi_features, write_provenance
from data.inputs.builders import generate_category_input, generate_next_input_from_poi

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# =============================================================================
# SETTINGS
# =============================================================================

MAX_WORKERS = 1

# =============================================================================
# CONFIG
# =============================================================================

CONFIG = Namespace(
    dim=InputsConfig.EMBEDDING_DIM,
    lr=0.01,
    gamma=1.0,
    epoch=70,
    max_norm=0.9,
    device=DEVICE,
    # --- opt-in, default-off (JISA leak study; defaults reproduce the historical build) ---
    # Node features of the DGI GAT (research/embeddings/dgi/feature_modes.py):
    # 'onehot_nbr' (today's build: mean neighbour category one-hot, self excluded),
    # 'nbr' (the same, with mask_placeids contributing nothing) or
    # 'covisit' (label-free co-visit + Delaunay-walk skip-gram, `dim` columns).
    poi_features='onehot_nbr',
    # nbr only: CSV of placeids whose category contributes nothing (one fold's test POIs).
    mask_placeids=None,
    nbr_mask_mode='exclude',
    # covisit only: co-visit window, share of Delaunay-walk positives, skip-gram epochs, dedup.
    covisit_k=5,
    covisit_walk_mix=0.5,
    covisit_epochs=10,
    covisit_dedup=True,
    # Seed for python/numpy/torch/libc (feature stage + DGI). None = unseeded, the historical
    # behaviour. Seeded => 1 CPU thread (DGI_NUM_THREADS overrides); bit-exact only on device='cpu'.
    seed=None,
    # Pre-built region CSV (GEOID, geometry) used instead of the shapefile. None = build it from
    # the shapefile (the historical behaviour).
    cta_file=None,
    # Negative sample of the DGI loss (research/embeddings/dgi/model/DGIModule.py, JISA 2026-11-28):
    # 'embeddings' = the historical build (rows of the encoder output permuted); 'features' = the DGI paper's
    # corruption (rows of the node features permuted, same edges, same encoder).
    corruption='embeddings',
)

# =============================================================================
# STATES
# Ordered dict — execution follows insertion order, MAX_WORKERS at a time.
# Each entry: 'StateName': {'shapefile': <Resource>, ...overrides, 'config': <Namespace>}
# When 'config' key is absent, CONFIG (default) is used.
# =============================================================================

STATES = {
    'Alabama': {'shapefile': Resources.TL_AL},
    # 'Arizona': {'shapefile': Resources.TL_AZ},
    # 'Georgia': {'shapefile': Resources.TL_GA},
    # 'Florida': {'shapefile': Resources.TL_FL},
    # 'California': {'shapefile': Resources.TL_CA},
    # 'Texas': {'shapefile': Resources.TL_TX},
}

# =============================================================================
# PIPELINE
# =============================================================================


def process_state(name: str, state_cfg: dict) -> bool:
    """Run full DGI pipeline for a single state."""
    try:
        state_cfg = dict(state_cfg)
        base = state_cfg.pop('config', CONFIG)
        config = copy(base)
        shapefile = state_cfg.pop('shapefile', None)
        for k, v in state_cfg.items():
            setattr(config, k, v)

        poi_features = resolve_poi_features(config)  # validates; 'onehot_nbr' = historical path
        cta_file = getattr(config, 'cta_file', None)
        corruption = getattr(config, 'corruption', 'embeddings')
        if (poi_features != 'onehot_nbr' or getattr(config, 'seed', None) is not None or cta_file
                or corruption != 'embeddings'):
            logger.info(f"[setup] {name}: poi_features={poi_features}, seed={getattr(config, 'seed', None)}, "
                        f"mask_placeids={getattr(config, 'mask_placeids', None)}, cta_file={cta_file}, "
                        f"device={config.device}, corruption={corruption}")

        logger.info(f"[1/3] Preprocessing: {name}")
        data = preprocess_dgi(city=name, city_shapefile=str(shapefile),
                              cta_file=str(cta_file) if cta_file else None,
                              **feature_kwargs(config, poi_features))

        logger.info(f"[2/3] Creating embeddings: {name}")
        create_embedding(city=name, args=config)  # seeds itself when config.seed is set
        if poi_features != 'onehot_nbr':
            logger.info(f"Provenance: {write_provenance(name, poi_features, config, data['features_path'])}")

        logger.info(f"[3/3] Generating inputs: {name}")
        generate_category_input(name, EmbeddingEngine.DGI)
        generate_next_input_from_poi(name, EmbeddingEngine.DGI)

        return True
    except Exception as e:
        logger.error(f"Failed processing {name}: {e}", exc_info=True)
        return False


def run_pipeline():
    """Process all configured states in order, MAX_WORKERS at a time."""
    logger.info(f"DGI Pipeline - {len(STATES)} state(s) | device={DEVICE} | dim={CONFIG.dim}")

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
