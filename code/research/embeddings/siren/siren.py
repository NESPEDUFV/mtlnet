"""
SIREN(SH): contrastive SIREN location embeddings (the CoUrb 2026 / ST-MTLNet spatial
encoder), ported from ``temp/tarik-new/SIREN_Nova_Implementacao.ipynb``.

Pipeline (notebook cell numbers in brackets, 0-based as stored in the .ipynb):

1. Load check-ins; ``coords = stack([longitude, latitude])`` float32, LONGITUDE FIRST [9].
2. 80/20 random split of the check-in rows with ``np.random.default_rng(42)`` [10].
   Training sees only the 80%; the 20% gives a validation loss every epoch and the
   Recall@20 (1 km) diagnostic every 5 epochs [17, 18].
3. ``ContrastiveSpatialDataset(pos_radius=0.01)`` pairs, ``batch_size=512``,
   ``shuffle=True``, ``drop_last=True``, ``num_workers=0`` (val: no shuffle, keep last) [11, 12].
4. ``LocationEncoder("sphericalharmonics", "siren", legendre_polys=10, dim_hidden=64,
   num_layers=2, num_classes=64)``; ``torch.optim.Adam(model.parameters(), lr=1e-3)``
   (no weight decay); ``contrastive_bce(tau=0.15)``; 50 epochs [18].
5. Forward ALL check-ins (train + val) through the trained model; raw outputs, not
   normalized [19].
6. DEVIATION (project convention, same as sphere2vec): the notebook writes the
   check-in-level table as CSV [21]; here it is mean-pooled per ``placeid`` (category =
   per-POI mode) and written as ``[placeid, category, "0".."63"]`` parquet to
   ``output/siren/<state>/embeddings.parquet``. Because the network has no dropout
   and is a pure function of (lon, lat), the per-POI mean equals the per-coordinate
   embedding whenever a POI has a single coordinate.

Deliberate additions (do not change the math): global seeding (``--seed``; the
notebook seeds nothing except the split RNG), ``model.eval()`` + ``torch.no_grad()``
+ chunking for the final forward (no stochastic layers, so identical values), a
``training_log.json`` with the per-epoch losses and Recall@20 values.
"""

import argparse
import json
import random

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader
from tqdm import tqdm

from configs.globals import DEVICE
from configs.model import InputsConfig
from configs.paths import EmbeddingEngine, IoPaths
from embeddings.siren.model.SirenModule import SirenLocationEncoder, contrastive_bce
from embeddings.siren.model.dataset import (
    ContrastiveSpatialDataset,
    FastContrastiveSpatialDataset,
)


def seed_everything(seed: int) -> None:
    """Seed Python, NumPy and PyTorch RNGs (addition: the notebook seeds nothing)."""
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def _to_torch_device(device) -> torch.device:
    if isinstance(device, torch.device):
        return device
    return torch.device(str(device))


def _identity_collate(batch):
    """Passthrough collator for ``FastContrastiveSpatialDataset.__getitems__``."""
    return batch


def _worker_init_fn(worker_id: int) -> None:
    worker_seed = (torch.initial_seed() + worker_id) % (2 ** 32)
    np.random.seed(worker_seed)
    random.seed(worker_seed)


def split_train_val(n: int, train_fraction: float = 0.8, split_seed: int = 42):
    """Notebook cell 10: ``default_rng(42).permutation(N)``, first ``int(0.8*N)`` = train.

    ``train_fraction >= 1`` disables the split (all rows train, no validation).
    """
    if train_fraction >= 1.0:
        return np.arange(n), np.arange(0)
    rng = np.random.default_rng(split_seed)
    idx = rng.permutation(n)
    n_train = int(train_fraction * n)
    return idx[:n_train], idx[n_train:]


# ---------------------------------------------------------------------------
# Notebook cells 15-17 — Recall@K (R km) retrieval diagnostic (verbatim)
# ---------------------------------------------------------------------------

@torch.no_grad()
def embed_batchwise(model, coords_np, device, batch_size=4096):
    model.eval()
    outs = []
    for i in range(0, len(coords_np), batch_size):
        x = torch.tensor(coords_np[i:i + batch_size], dtype=torch.float32, device=device)
        z = model(x)
        z = F.normalize(z, dim=1)
        outs.append(z.cpu())
    return torch.cat(outs, dim=0)


def haversine_km(lonlat1, lonlat2):
    """
    lonlat1: [M,2] (lon,lat) degrees
    lonlat2: [N,2] (lon,lat) degrees
    returns distances [M,N] in km
    """
    R = 6371.0
    lon1 = np.deg2rad(lonlat1[:, 0])[:, None]
    lat1 = np.deg2rad(lonlat1[:, 1])[:, None]
    lon2 = np.deg2rad(lonlat2[:, 0])[None, :]
    lat2 = np.deg2rad(lonlat2[:, 1])[None, :]

    dlon = lon2 - lon1
    dlat = lat2 - lat1

    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    c = 2 * np.arcsin(np.sqrt(a))
    return R * c


@torch.no_grad()
def spatial_retrieval_recall(model, train_coords, val_coords, device, K=20, R_km=1.0,
                             embed_bs=4096, query_bs=512):
    """Fraction of each val query's top-K cosine neighbours (in train) within R_km.

    Cost: one ``[query_bs, N_train]`` similarity block per step on ``device``.
    """
    z_train = embed_batchwise(model, train_coords, device, batch_size=embed_bs)
    z_val = embed_batchwise(model, val_coords, device, batch_size=embed_bs)

    z_train = z_train.to(device)
    z_val = z_val.to(device)

    total_hits = 0
    total = 0

    for i in range(0, len(val_coords), query_bs):
        q_coords = val_coords[i:i + query_bs]
        q_emb = z_val[i:i + query_bs]

        sim = q_emb @ z_train.T
        topk = torch.topk(sim, k=K, dim=1).indices.cpu().numpy()

        B = len(q_coords)
        nn_coords = train_coords[topk.reshape(-1)].reshape(B, K, 2)

        for b in range(B):
            dists = haversine_km(
                q_coords[b:b + 1],
                nn_coords[b]
            ).reshape(-1)
            hits = (dists <= R_km).sum()
            total_hits += hits
            total += K

    return total_hits / total


# ---------------------------------------------------------------------------
# Notebook cell 18 — one epoch (verbatim)
# ---------------------------------------------------------------------------

def run_epoch(model, loader, device, optimizer=None, tau=0.15):
    is_train = optimizer is not None
    model.train() if is_train else model.eval()

    total_loss = 0.0
    n_batches = 0

    ctx = torch.enable_grad() if is_train else torch.no_grad()
    with ctx:
        for coord_i, coord_j, label in loader:
            ci = coord_i.to(device, non_blocking=False)
            cj = coord_j.to(device, non_blocking=False)
            label = label.to(device, non_blocking=False)

            z_i = model(ci)
            z_j = model(cj)
            loss = contrastive_bce(z_i, z_j, label, tau=tau)

            if is_train:
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                optimizer.step()

            total_loss += loss.item()
            n_batches += 1

    return total_loss / max(n_batches, 1)


def _make_loader(coords, args, *, train: bool) -> DataLoader:
    fast = bool(getattr(args, "fast_dataset", False))
    num_workers = int(getattr(args, "num_workers", 0))
    if fast:
        ds = FastContrastiveSpatialDataset(coords, pos_radius=args.pos_radius)
        collate_fn = _identity_collate
    else:
        ds = ContrastiveSpatialDataset(coords, pos_radius=args.pos_radius)
        collate_fn = None
    return DataLoader(
        ds,
        batch_size=args.batch_size,
        shuffle=train,          # cell 12: train shuffle=True, val shuffle=False
        num_workers=num_workers,
        pin_memory=False,
        drop_last=train,        # cell 12: train drop_last=True, val drop_last=False
        worker_init_fn=_worker_init_fn if num_workers > 0 else None,
        persistent_workers=(num_workers > 0),
        collate_fn=collate_fn,
    )


def create_embedding(state: str, args) -> None:
    """Train SIREN(SH) on a state's check-ins and write a POI-level ``embeddings.parquet``."""
    device = _to_torch_device(args.device)

    output_folder = IoPaths.SIREN.get_state_dir(state)
    output_folder.mkdir(parents=True, exist_ok=True)

    seed_everything(int(args.seed))

    checkins_path = IoPaths.get_city(state)
    print(f"Loading check-ins from: {checkins_path}")
    checkins = pd.read_parquet(checkins_path)
    print(f"Loaded {len(checkins)} check-ins")

    for col in ["latitude", "longitude", "category", "placeid"]:
        if col not in checkins.columns:
            raise ValueError(f"Required column missing: {col}")

    # Cell 9: (lon, lat) order, float32, one row per check-in (no dedup).
    coords = np.stack(
        [checkins["longitude"].values, checkins["latitude"].values], axis=1
    ).astype(np.float32)
    placeids = checkins["placeid"].astype(str).values
    categories = checkins["category"].astype(str).values

    # Cell 10: train/val split.
    train_idx, val_idx = split_train_val(
        len(coords),
        train_fraction=float(getattr(args, "train_fraction", 0.8)),
        split_seed=int(getattr(args, "split_seed", 42)),
    )
    train_coords = coords[train_idx]
    val_coords = coords[val_idx]
    print(f"Train check-ins: {len(train_coords)} | val check-ins: {len(val_coords)}")

    # Cells 11-12.
    train_loader = _make_loader(train_coords, args, train=True)
    val_loader = _make_loader(val_coords, args, train=False) if len(val_coords) else None
    print(f"Total batches per epoch: {len(train_loader)}")

    # Cell 18: model + optimizer (Adam, lr=1e-3, no weight decay).
    model = SirenLocationEncoder(
        legendre_polys=args.legendre_polys,
        dim_hidden=args.dim_hidden,
        num_layers=args.num_layers,
        num_classes=args.dim,
    ).to(device)
    optimizer = torch.optim.Adam(
        model.parameters(), lr=args.lr,
        weight_decay=float(getattr(args, "weight_decay", 0.0)),
    )

    recall_every = int(getattr(args, "recall_every", 5))
    recall_k = int(getattr(args, "recall_k", 20))
    recall_km = float(getattr(args, "recall_radius_km", 1.0))

    log = {"train_loss": [], "val_loss": [], "recall": []}
    print(f"Training for {args.epoch} epochs on {device}...")
    bar = tqdm(range(args.epoch), desc="Training")
    for epoch in bar:
        train_loss = run_epoch(model, train_loader, device, optimizer=optimizer, tau=args.tau)
        log["train_loss"].append(float(train_loss))
        postfix = {"train": f"{train_loss:.4f}"}
        if val_loader is not None:
            val_loss = run_epoch(model, val_loader, device, optimizer=None, tau=args.tau)
            log["val_loss"].append(float(val_loss))
            postfix["val"] = f"{val_loss:.4f}"
        bar.set_postfix(**postfix)
        if val_loader is not None and recall_every > 0 and (epoch + 1) % recall_every == 0:
            r = spatial_retrieval_recall(model, train_coords, val_coords, device,
                                         K=recall_k, R_km=recall_km)
            log["recall"].append({"epoch": epoch + 1, "value": float(r)})
            tqdm.write(f"  Epoch {epoch + 1:02d} Recall@{recall_k} ({recall_km:g}km) = {r:.4f}")

    model_path = IoPaths.SIREN.get_model_file(state)
    torch.save(model.state_dict(), model_path)
    print(f"Model saved to: {model_path}")
    with open(output_folder / "training_log.json", "w") as fh:
        json.dump(log, fh, indent=2)

    # Cell 19: forward every check-in (train + val). No stochastic layers -> eval/no_grad
    # and chunking leave the values unchanged.
    model.eval()
    eval_batch_size = int(getattr(args, "eval_batch_size", 65536))
    chunks = []
    with torch.no_grad():
        for start in tqdm(range(0, len(coords), eval_batch_size), desc="Embedding"):
            batch = torch.from_numpy(coords[start:start + eval_batch_size]).float().to(device)
            chunks.append(model(batch).cpu().numpy())
    embeddings = np.vstack(chunks)

    embed_cols = [f"{i}" for i in range(embeddings.shape[1])]
    df_checkin = pd.DataFrame(embeddings, columns=embed_cols)
    df_checkin.insert(0, "placeid", placeids)
    df_checkin["category"] = categories

    df_mean_embeds = (
        df_checkin.groupby("placeid", sort=True)[embed_cols].mean().reset_index()
    )
    df_mode_cat = (
        df_checkin.groupby("placeid", sort=True)["category"]
        .agg(lambda s: s.mode().iat[0] if not s.mode().empty else s.iloc[0])
        .reset_index()
    )
    df_final = df_mean_embeds.merge(df_mode_cat, on="placeid")
    df_final = df_final[["placeid", "category", *embed_cols]]

    output_path = IoPaths.get_embedd(state, EmbeddingEngine.SIREN)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df_final.to_parquet(output_path, index=False)

    print(f"Embeddings saved to: {output_path}")
    print(f"Per-checkin embeddings: {df_checkin.shape}")
    print(f"Per-POI embeddings:     {df_final.shape}")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Create SIREN(SH) embeddings for POI data")
    p.add_argument("--state", type=str, default="Alabama")
    # Model (notebook cell 18 hparams)
    p.add_argument("--dim", type=int, default=InputsConfig.EMBEDDING_DIM,
                   help="Output dim = hparams num_classes (cell 18: 64)")
    p.add_argument("--legendre_polys", type=int, default=10)
    p.add_argument("--dim_hidden", type=int, default=64)
    p.add_argument("--num_layers", type=int, default=2)
    # Training (cells 10-12, 18)
    p.add_argument("--epoch", type=int, default=50)
    p.add_argument("--batch_size", type=int, default=512)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--weight_decay", type=float, default=0.0)
    p.add_argument("--tau", type=float, default=0.15)
    p.add_argument("--pos_radius", type=float, default=0.01)
    p.add_argument("--train_fraction", type=float, default=0.8,
                   help="Cell 10 split; >=1 trains on all check-ins without validation")
    p.add_argument("--split_seed", type=int, default=42)
    p.add_argument("--recall_every", type=int, default=5,
                   help="Recall@K diagnostic period in epochs (cell 18: 5); 0 disables")
    p.add_argument("--recall_k", type=int, default=20)
    p.add_argument("--recall_radius_km", type=float, default=1.0)
    # Infra (additions)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--num_workers", type=int, default=0)
    p.add_argument("--eval_batch_size", type=int, default=65536)
    p.add_argument("--device", type=str, default=str(DEVICE))
    p.add_argument("--fast_dataset", action="store_true",
                   help="Vectorized pair sampler (same distribution, NOT bit-equal to the notebook)")
    return p


if __name__ == "__main__":
    args = build_arg_parser().parse_args()
    create_embedding(state=args.state, args=args)
