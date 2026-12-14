"""Label-free POI features for HGI: a POI-level skip-gram over co-visitation (``poi_features="covisit"``).

Why this exists (JISA leak study, ``docs/studies/jisa_extension/LEAK_STATIC_TASK.md``)
------------------------------------------------------------------------------------
The default HGI node features come from ``poi2vec.py``, which learns ONE vector per fine class and
copies it to every POI of that fine class. The fine class determines the coarse label in all six
study datasets, so the default features are a function of the very label the static task predicts.
This module replaces them with a vector learned per POI from two label-free sources of positives:

1. **co-visitation**: POIs visited by the same user within ``k`` consecutive check-ins (a port of
   ``research/embeddings/check2hgi/preprocess.py::Check2HGIPreprocess._build_covisit_pairs``);
2. **Delaunay walks**: the POI-level Node2Vec windows over the spatial graph that ``poi2vec.py``
   generates and then throws away (it keeps only their fine-class translation).

``walk_mix`` sets the share of positives drawn from source 2 in each batch (0 = co-visitation only,
1 = walks only). Negatives are uniform over all POIs. POIs that appear in no positive pair of a
source in use get an all-zero vector (never a one-hot fallback, which would re-introduce the label).

What it reads, and what it never reads
--------------------------------------
* ``pois.csv`` (HGI temp dir): the ``placeid`` column only, to fix the row order HGI uses.
* ``edges.csv`` (HGI temp dir): ``source``/``target`` only (the Delaunay graph; no label).
* the check-in parquet: ``userid``, ``placeid``, ``datetime`` only.

Every read goes through ``_assert_label_free``, which raises if a label column reached the frame.
``tests/test_embeddings/test_hgi_poi_features.py`` checks structurally that no label column name
appears in this file outside that guard.

Output: ``{"embeddings": FloatTensor[N, dim], "placeids": list[str], "meta": dict}``, the format
``preprocess.py::HGIPreprocess._load_poi_embeddings`` accepts through ``poi_emb_path``.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F

# ---------------------------------------------------------------------------
# Guard: the only place where label column names may appear in this module.
# ---------------------------------------------------------------------------

FORBIDDEN_LABEL_COLUMNS = ("fclass", "category", "spot")


def _assert_label_free(columns, where: str) -> None:
    """Raise if any label-bearing column (fine class, coarse class, raw spot name) was loaded."""
    bad = [c for c in columns if any(f in str(c).lower() for f in FORBIDDEN_LABEL_COLUMNS)]
    if bad:
        raise ValueError(f"[covisit] label column(s) {bad} reached the feature path via {where}")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def load_poi_placeids(pois_file) -> list[str]:
    """Row order of the HGI graph (``pois.csv``), as strings (``_load_poi_embeddings`` keys by str)."""
    df = pd.read_csv(pois_file, usecols=["placeid"], dtype={"placeid": str})
    _assert_label_free(df.columns, str(pois_file))
    return df["placeid"].tolist()


def load_edge_index(edges_file) -> np.ndarray:
    """Delaunay edges as int64 ``[2, E]`` (as written, one direction per edge)."""
    df = pd.read_csv(edges_file, usecols=["source", "target"])
    _assert_label_free(df.columns, str(edges_file))
    return df[["source", "target"]].to_numpy(dtype=np.int64).T.copy()


def load_checkin_stream(checkins_file, placeid_to_idx: dict[str, int], allowed_users=None,
                        return_user_stats: bool = False):
    """Check-ins sorted by (user, time), mapped to graph rows.

    Returns ``(poi_idx int64[M], user int64[M], n_dropped)``. Check-ins whose place is not a node of
    the HGI graph (dropped by HGI's spatial join or null-coordinate filter) are removed after
    sorting, so the two visits around a dropped one become consecutive. check2hgi builds its stream
    from the filtered table the same way.

    ``allowed_users`` (opt-in, default None = every user, the historical stream): an array of user
    ids; every check-in of any other user is removed BEFORE the sort (the per-user streams of the
    kept users are unchanged: the sort is stable and per user). ``return_user_stats=True`` appends a
    dict (users in the check-ins, kept, removed check-ins, allowed ids absent from the check-ins).
    """
    df = pd.read_parquet(checkins_file, columns=["userid", "placeid", "datetime"])
    _assert_label_free(df.columns, str(checkins_file))
    stats = None
    if allowed_users is not None:
        allowed = np.unique(np.asarray(allowed_users, dtype=np.int64))
        uid = df["userid"].to_numpy(dtype=np.int64)
        present = np.unique(uid)
        sel = np.isin(uid, allowed)
        stats = {"n_users_in_checkins": int(len(present)), "n_users_kept": int(np.isin(present, allowed).sum()),
                 "n_checkins_removed_by_user_filter": int((~sel).sum()),
                 "n_allowed_users_absent_from_checkins": int((~np.isin(allowed, present)).sum())}
        df = df.loc[sel]
    elif return_user_stats:
        stats = {"n_users_in_checkins": int(df["userid"].nunique()), "n_users_kept": int(df["userid"].nunique()),
                 "n_checkins_removed_by_user_filter": 0, "n_allowed_users_absent_from_checkins": 0}
    # Stable sort: ties (same user, same timestamp) keep file order, so the stream is reproducible.
    df = df.sort_values(["userid", "datetime"], kind="mergesort").reset_index(drop=True)
    idx = df["placeid"].astype(str).map(placeid_to_idx)
    keep = idx.notna().to_numpy()
    n_dropped = int((~keep).sum())
    poi_idx = idx[keep].astype(np.int64).to_numpy()
    user = df.loc[keep, "userid"].to_numpy()
    if return_user_stats:
        return poi_idx, user, n_dropped, stats
    return poi_idx, user, n_dropped


# ---------------------------------------------------------------------------
# Positive pairs
# ---------------------------------------------------------------------------

def covisit_pairs(poi_idx: np.ndarray, user: np.ndarray, k: int = 5, dedup: bool = True) -> np.ndarray:
    """Unordered (lo, hi) POI pairs co-visited by the same user within ``k`` consecutive check-ins.

    Port of ``Check2HGIPreprocess._build_covisit_pairs`` (offsets 1..k-1, same user, different POI).
    ``dedup=True`` returns the sorted unique pairs (identical to ``sorted(set(...))`` there, done with
    ``np.unique``); ``dedup=False`` keeps one row per raw adjacency (popularity-weighted).
    """
    lo_chunks, hi_chunks = [], []
    for delta in range(1, int(k)):
        if delta >= len(poi_idx):
            break
        a, b = poi_idx[:-delta], poi_idx[delta:]
        valid = (user[:-delta] == user[delta:]) & (a != b)
        lo_chunks.append(np.minimum(a[valid], b[valid]))
        hi_chunks.append(np.maximum(a[valid], b[valid]))
    if not lo_chunks or sum(len(c) for c in lo_chunks) == 0:
        return np.zeros((0, 2), dtype=np.int64)
    arr = np.stack([np.concatenate(lo_chunks), np.concatenate(hi_chunks)], axis=1).astype(np.int64)
    if dedup:
        arr = np.unique(arr, axis=0)
    return arr


def delaunay_walk_pairs(edge_index: np.ndarray, num_nodes: int, *, walk_length: int = 10,
                        context_size: int = 5, walks_per_node: int = 5, p: float = 0.5,
                        q: float = 0.5, undirected: bool = True, batch_size: int = 512,
                        seed: int | None = None) -> np.ndarray:
    """(center, context) POI pairs from Node2Vec windows over the Delaunay graph.

    Same walk generator and defaults as ``poi2vec.POI2Vec`` (walk_length 10, context 5, 5 walks per
    node, p = q = 0.5), kept at POI level. Difference: ``undirected=True`` symmetrises the edge list
    (``edges.csv`` stores each Delaunay edge once, and PyG's Node2Vec does not symmetrise, so the
    POI2Vec walks only ever follow source->target). Self-pairs (a walk stuck on an isolated node)
    are dropped. With ``seed`` the torch RNG is forked (the global torch stream is left untouched)
    and libc ``rand()`` is seeded, because torch_cluster's biased walk (p, q != 1) draws from libc,
    not from torch (``embeddings.hgi.utils.seed_libc_rand``). ``batch_size`` x ``walks_per_node``
    stays below torch_cluster's per-thread grain (3640 start nodes at walk_length 10), so the walk
    is generated serially and the ``rand()`` order is fixed.
    """
    from torch_geometric.nn import Node2Vec
    from torch_geometric.utils import to_undirected

    ei = torch.as_tensor(edge_index, dtype=torch.long)
    if ei.numel() == 0:
        return np.zeros((0, 2), dtype=np.int64)
    if undirected:
        ei = to_undirected(ei, num_nodes=num_nodes)

    def _generate():
        n2v = Node2Vec(edge_index=ei, embedding_dim=1, walk_length=walk_length,
                       context_size=context_size, walks_per_node=walks_per_node, p=p, q=q,
                       num_nodes=num_nodes, sparse=True)
        chunks = []
        for pos_rw, _neg in n2v.loader(batch_size=batch_size, shuffle=True, num_workers=0):
            center = pos_rw[:, :1].expand(-1, pos_rw.size(1) - 1)
            ctx = pos_rw[:, 1:]
            pairs = torch.stack([center.reshape(-1), ctx.reshape(-1)], dim=1)
            chunks.append(pairs[pairs[:, 0] != pairs[:, 1]])
        return torch.cat(chunks).numpy().astype(np.int64) if chunks else np.zeros((0, 2), dtype=np.int64)

    if seed is None:
        return _generate()
    from embeddings.hgi.utils import seed_libc_rand

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(int(seed))
        seed_libc_rand(int(seed))
        return _generate()


# ---------------------------------------------------------------------------
# Skip-gram with negative sampling
# ---------------------------------------------------------------------------

class _SkipGram(nn.Module):
    def __init__(self, num_nodes: int, dim: int, generator: torch.Generator):
        super().__init__()
        # from_pretrained skips nn.Embedding's default init, which would draw from the global
        # torch RNG; the xavier init below draws from the driver's own generator instead.
        self.in_embed = nn.Embedding.from_pretrained(torch.empty(num_nodes, dim), freeze=False, sparse=True)
        self.out_embed = nn.Embedding.from_pretrained(torch.empty(num_nodes, dim), freeze=False, sparse=True)
        nn.init.xavier_uniform_(self.in_embed.weight, generator=generator)
        nn.init.xavier_uniform_(self.out_embed.weight, generator=generator)

    def forward(self, center, pos, neg):
        u = self.in_embed(center)                                   # [B, D]
        v = self.out_embed(pos)                                     # [B, D]
        n = self.out_embed(neg)                                     # [B, k, D]
        pos_score = F.logsigmoid((u * v).sum(-1))                   # [B]
        neg_score = F.logsigmoid(-torch.bmm(n, u.unsqueeze(2)).squeeze(2)).sum(-1)  # [B]
        return -(pos_score + neg_score).mean()


def train_skipgram(num_nodes: int, cov_pairs: np.ndarray, walk_pairs: np.ndarray, *, dim: int = 64,
                   epochs: int = 10, batch_size: int = 4096, lr: float = 0.01, negatives: int = 5,
                   walk_mix: float = 0.5, seed: int | None = None, device: str = "cpu"):
    """Train POI vectors; returns ``(emb float32[N, dim], has_pair bool[N], stats dict)``.

    One epoch = as many positive pairs as the sources in use hold (``len(cov)+len(walk)`` when both
    are in use). Each batch takes ``round(walk_mix * B)`` pairs from the walks and the rest from the
    co-visit pairs, uniformly with replacement; co-visit pairs are oriented at random (they are
    unordered). If a source is empty, the other one fills the batch. Best-epoch snapshot (lowest mean
    loss), as in ``poi2vec.POI2Vec.train``.
    """
    if not 0.0 <= walk_mix <= 1.0:
        raise ValueError(f"walk_mix must be in [0, 1], got {walk_mix}")
    gen = torch.Generator()
    if seed is None:
        gen.seed()
    else:
        gen.manual_seed(int(seed))

    cov = torch.as_tensor(cov_pairs, dtype=torch.long).reshape(-1, 2)
    walk = torch.as_tensor(walk_pairs, dtype=torch.long).reshape(-1, 2)
    use_walk = walk_mix > 0 and len(walk) > 0
    use_cov = walk_mix < 1 and len(cov) > 0
    if not use_walk and not use_cov:
        raise ValueError("no positive pairs in the sources selected by walk_mix")
    share_walk = 1.0 if not use_cov else (0.0 if not use_walk else walk_mix)

    has_pair = np.zeros(num_nodes, dtype=bool)
    for src, used in ((cov, use_cov), (walk, use_walk)):
        if used:
            has_pair[src.reshape(-1).numpy()] = True

    epoch_size = (len(cov) if use_cov else 0) + (len(walk) if use_walk else 0)
    steps = max(1, math.ceil(epoch_size / batch_size))
    model = _SkipGram(num_nodes, dim, gen).to(device)
    opt = torch.optim.SparseAdam(list(model.parameters()), lr=lr)

    best_loss, best = math.inf, None
    history = []
    model.train()
    for _ in range(int(epochs)):
        total = 0.0
        for _ in range(steps):
            n_w = int(round(share_walk * batch_size))
            parts = []
            if n_w > 0:
                parts.append(walk[torch.randint(len(walk), (n_w,), generator=gen)])
            n_c = batch_size - n_w
            if n_c > 0:
                pc = cov[torch.randint(len(cov), (n_c,), generator=gen)]
                flip = torch.rand(n_c, generator=gen) < 0.5
                pc = torch.where(flip.unsqueeze(1), pc.flip(1), pc)
                parts.append(pc)
            batch = torch.cat(parts).to(device)
            neg = torch.randint(num_nodes, (len(batch), int(negatives)), generator=gen).to(device)
            opt.zero_grad()
            loss = model(batch[:, 0], batch[:, 1], neg)
            loss.backward()
            opt.step()
            total += float(loss.item())
        avg = total / steps
        history.append(avg)
        if avg < best_loss:
            best_loss = avg
            best = model.in_embed.weight.detach().cpu().numpy().astype(np.float32).copy()

    emb = best
    emb[~has_pair] = 0.0
    stats = dict(epochs=int(epochs), steps_per_epoch=steps, batch_size=batch_size, lr=lr,
                 negatives=int(negatives), walk_mix=float(walk_mix), share_walk_effective=share_walk,
                 n_cov_pairs=int(len(cov)), n_walk_pairs=int(len(walk)),
                 n_pois=int(num_nodes), n_zero_rows=int((~has_pair).sum()),
                 best_loss=float(best_loss), loss_history=[float(x) for x in history])
    return emb, has_pair, stats


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------

def build_covisit_features(edges_file, pois_file, checkins_file, out_path, *, dim: int = 64,
                           k: int = 5, dedup: bool = True, walk_mix: float = 0.5, epochs: int = 10,
                           batch_size: int = 4096, lr: float = 0.01, negatives: int = 5,
                           seed: int | None = None, device: str = "cpu", users_csv=None) -> Path:
    """Build the label-free POI features from explicit files and write the plug-in ``.pt``.

    ``users_csv`` (opt-in, default None = every user, unchanged output): an allowed-user CSV
    (``userid`` column); the co-visit pairs are built from those users' check-ins only (the Delaunay
    walks do not read check-ins and are unchanged). The meta then records the list's path, md5 and
    sizes (``users_scope='allowed_list'``); without it the meta is exactly as before.
    """
    placeids = load_poi_placeids(pois_file)
    placeid_to_idx = {pid: i for i, pid in enumerate(placeids)}
    num_nodes = len(placeids)

    edge_index = load_edge_index(edges_file)
    users_meta = None
    if users_csv is None:
        poi_idx, user, n_dropped = load_checkin_stream(checkins_file, placeid_to_idx)
    else:
        from embeddings.hgi.transition_edges import read_users_csv, users_record
        poi_idx, user, n_dropped, ustats = load_checkin_stream(
            checkins_file, placeid_to_idx, allowed_users=read_users_csv(users_csv), return_user_stats=True)
        users_meta = {**users_record(users_csv), **ustats}

    cov = covisit_pairs(poi_idx, user, k=k, dedup=dedup) if walk_mix < 1 else np.zeros((0, 2), np.int64)
    walk = (delaunay_walk_pairs(edge_index, num_nodes, seed=seed) if walk_mix > 0
            else np.zeros((0, 2), np.int64))
    print(f"[covisit] POIs={num_nodes} check-ins={len(poi_idx)} (dropped {n_dropped} off-graph) "
          f"co-visit pairs={len(cov)} (k={k}, dedup={dedup}) walk pairs={len(walk)} walk_mix={walk_mix}")

    emb, has_pair, stats = train_skipgram(num_nodes, cov, walk, dim=dim, epochs=epochs,
                                          batch_size=batch_size, lr=lr, negatives=negatives,
                                          walk_mix=walk_mix, seed=seed, device=device)
    stats.update(k=int(k), dedup=bool(dedup), seed=seed, n_checkins=int(len(poi_idx)),
                 n_checkins_dropped=n_dropped, mode="covisit")
    if users_meta is not None:
        stats["covisit_users"] = users_meta
        print(f"[covisit] co-visit pairs from {users_meta['n_users_kept']}/{users_meta['n_users_in_checkins']} "
              f"users (list {users_meta['users_csv']}, md5 {users_meta['users_csv_md5']}); "
              f"{users_meta['n_checkins_removed_by_user_filter']} check-ins of other users removed")
    print(f"[covisit] best loss {stats['best_loss']:.4f}; {stats['n_zero_rows']} POIs without pairs -> zero vector")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"embeddings": torch.tensor(emb, dtype=torch.float32), "placeids": placeids,
                "meta": stats}, out_path)
    print(f"[covisit] wrote {out_path} {tuple(emb.shape)}")
    return out_path


COVISIT_FEATURES_FILE = "poi_embeddings_covisit.pt"


def train_covisit_poi2vec(city: str, **kwargs) -> Path:
    """City-level wrapper: reads the HGI temp dir written by phase 3a and the city's check-ins."""
    from configs.paths import IoPaths

    temp = IoPaths.HGI.get_temp_dir(city)
    edges_file, pois_file = temp / "edges.csv", temp / "pois.csv"
    if not edges_file.exists() or not pois_file.exists():
        raise FileNotFoundError("edges.csv or pois.csv not found. Run preprocess_hgi first.")
    return build_covisit_features(edges_file, pois_file, IoPaths.get_city(city),
                                  temp / COVISIT_FEATURES_FILE, **kwargs)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Label-free (co-visit + Delaunay walk) POI features for HGI")
    ap.add_argument("--city", required=True)
    ap.add_argument("--dim", type=int, default=64)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--walk-mix", type=float, default=0.5)
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--no-dedup", action="store_true")
    a = ap.parse_args()
    train_covisit_poi2vec(a.city, dim=a.dim, k=a.k, walk_mix=a.walk_mix, epochs=a.epochs,
                          seed=a.seed, dedup=not a.no_dedup)
