"""SIREN(SH) Pipeline — train SIREN location embeddings (CoUrb 2026 ST-MTLNet spatial encoder), generate inputs. Usage: python pipelines/embedding/siren.pipe.py

Copied from sphere2vec.pipe.py. Defaults are notebook-faithful
(temp/tarik-new/SIREN_Nova_Implementacao.ipynb, 0-based cell numbers as stored in the .ipynb).
"""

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

import torch
from configs.globals import DEVICE
from configs.model import InputsConfig
from configs.paths import EmbeddingEngine
from data.inputs.builders import generate_category_input, generate_next_input_from_poi
from embeddings.siren.siren import create_embedding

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
    dim=InputsConfig.EMBEDDING_DIM,  # cell 18: hparams num_classes=64 (InputsConfig.EMBEDDING_DIM == 64)
    legendre_polys=10,               # cell 18: hparams legendre_polys=10 -> 100 SH features
    dim_hidden=64,                   # cell 18: hparams dim_hidden=64
    num_layers=2,                    # cell 18: hparams num_layers=2
    epoch=50,                        # cell 18: `for epoch in range(50)`
    batch_size=512,                  # cell 12: DataLoader(batch_size=512) (train and val)
    lr=1e-3,                         # cell 18: torch.optim.Adam(model.parameters(), lr=1e-3)
    weight_decay=0.0,                # cell 18: Adam has no weight_decay (torch default 0); hparams wd=0.0
    tau=0.15,                        # cell 18: run_epoch(..., tau=0.15) / contrastive_bce(tau=0.15)
    pos_radius=0.01,                 # cell 12: ContrastiveSpatialDataset(train_coords, pos_radius=0.01)
    train_fraction=0.8,              # cell 10: n_train = int(0.8 * N)
    split_seed=42,                   # cell 10: np.random.default_rng(42)
    recall_every=5,                  # cell 18: `if (epoch + 1) % 5 == 0` -> Recall@20 (diagnostic only)
    recall_k=20,                     # cell 18: spatial_retrieval_recall(..., K=20, ...)
    recall_radius_km=1.0,            # cell 18: spatial_retrieval_recall(..., R_km=1.0)
    seed=42,                         # addition: notebook seeds no global RNG
    num_workers=0,                   # cell 12: num_workers=0 (also required: dataset uses global np.random)
    eval_batch_size=65536,           # addition: cell 19 forwards all coords in one call; chunked here (same values)
    device=DEVICE,
    fast_dataset=False,              # False = cell 11 per-item sampler (notebook-faithful)
)

# =============================================================================
# STATES
# Ordered dict — execution follows insertion order, MAX_WORKERS at a time.
# Each entry: 'StateName': {...overrides, 'config': <Namespace>}
# When 'config' key is absent, CONFIG (default) is used.
# =============================================================================

STATES = {
    # ── Gowalla (US states) ─────────────────────────────────────────────────
    # 'Alabama': {},
    # 'Arizona': {},
    # 'Florida': {},
    # 'California': {},
    # 'Texas': {},
}

# =============================================================================
# PIPELINE
# =============================================================================


def process_state(name: str, state_cfg: dict) -> bool:
    """Run SIREN pipeline for a single state."""
    try:
        state_cfg = dict(state_cfg)
        base = state_cfg.pop('config', CONFIG)
        config = copy(base)
        for k, v in state_cfg.items():
            setattr(config, k, v)

        # Ensure device is torch.device
        if isinstance(config.device, str):
            config.device = torch.device(config.device)

        logger.info(f"[1/3] Creating embeddings: {name}")
        create_embedding(state=name, args=config)

        logger.info(f"[2/3] Generating category input: {name}")
        generate_category_input(name, EmbeddingEngine.SIREN)

        logger.info(f"[3/3] Generating next-POI input: {name}")
        generate_next_input_from_poi(name, EmbeddingEngine.SIREN)

        return True
    except Exception as e:
        logger.error(f"Failed processing {name}: {e}", exc_info=True)
        return False


def run_pipeline():
    """Process all configured states in order, MAX_WORKERS at a time."""
    logger.info(f"SIREN Pipeline - {len(STATES)} state(s) | device={DEVICE} | dim={CONFIG.dim}")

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
