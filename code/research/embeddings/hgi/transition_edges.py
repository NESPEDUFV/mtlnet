"""Mobility (consecutive-visit) edges for the HGI POI graph: ``poi_edges = "delaunay+transitions" | "transitions"``.

Why this exists (JISA extension, author's idea of 2026-10-23: the "sequential-visit graph")
-----------------------------------------------------------------------------------------
The label-free HGI (``poi_features="covisit"``) loses about 3 pp on the sequential task against the
label-carrying HGI. This module lets the encoder itself carry sequence context, legitimately: the POI-level
GCN also propagates along the transitions users make between places, built from the check-ins of an
ALLOWED user list only. In the fold builds of ``scripts/jisa/hgi_nbr_build.py --users train`` that list is
fold k's training users (every check-in user except fold k's sequential test users, the ``val_users`` of the
campaign's ``split_manifest_fold{k}.json``), so a test user's sequence never enters build k. No label is read
anywhere on this path (no category, no fine class); the dissertation's pre-v18 check2hgi leak was
bidirectional consecutive-visit edges PLUS category in the node features, and here the node features are the
label-free covisit skip-gram and the users are the training users.

Construction
------------
* **Stream:** the check-ins (``userid``, ``placeid``, ``datetime`` only; guarded by
  ``poi2vec_covisit._assert_label_free``) of the allowed users, mapped to graph rows and sorted by
  (user, time) exactly as the covisit stream (``poi2vec_covisit.load_checkin_stream``): check-ins at a place
  that is not a graph node are dropped after sorting, so the two visits around it become consecutive.
* **Transitions:** ordered pairs (a -> b) with b visited ``delta`` steps after a by the same user,
  ``delta = 1..k`` (``transitions_k``, default 1 = the next visit only), a != b (no self-transitions: GCNConv
  adds its own self-loops). Every (user, position, delta) occurrence counts once: ``count[a -> b]``.
* **Weight** (``transitions_weight``): ``"log1p"`` (default) = ``log1p(count) / max log1p(count)`` in (0, 1];
  ``"binary"`` = 1.0. Scale against Delaunay: ``preprocess.py::_create_graph`` min-max normalises the Delaunay
  kernel weights (distance kernel x cross-region factor ``w_r``) into [0, 1], so both edge sets live on the
  same [0, 1] scale and the strongest transition weighs as much as the shortest intra-region Delaunay edge.
  No other rescaling is applied.
* **Direction** (GCNConv is directed: ``flow="source_to_target"``, node t aggregates its sources s of s -> t):
  ``transitions_symmetric=True`` (default) adds every transition in both directions with the same weight and
  sums duplicates (a -> b and b -> a then both carry w(count[a->b]) + w(count[b->a])), so each place hears
  its predecessors AND its successors. ``transitions_symmetric=False`` keeps one direction,
  ``transitions_direction="forward"`` (a -> b: a place hears where its visitors came from) or ``"backward"``
  (b -> a: a place hears where its visitors go next). Default symmetric, because the sequential task reads the
  window of visited places and predicts the next step, so both neighbourhoods are relevant, and because the
  exploratory finding "symmetrising Delaunay hurts" (``HGI_PREP_STUDY.md``) was measured on the static probe
  with label-derived ctx features (2-hop smoothing of duplicated context), which does not transfer to
  label-free mobility edges. Kept as an option to measure.
* **Union** (``"delaunay+transitions"``): the edge list is the Delaunay list (as pickled, one direction per
  Delaunay pair) followed by the transition list, weights concatenated. A pair that is both a Delaunay edge
  and a transition appears twice; GCNConv's ``gcn_norm`` and message passing scatter-add over edges, so a
  parallel pair acts as one edge whose weight is the sum (identical to coalescing). ``"transitions"`` replaces
  the Delaunay list by the transition list. ``edges.csv`` (the Delaunay file the covisit Delaunay walks read)
  is never modified.

The allowed-user list is a CSV with a ``userid`` column (or a single column). ``users_csv=None`` = every
user, flagged ``users_scope="all_users"`` in the meta (the orchestrator refuses it in its fold mode).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

TRANSITION_EDGE_MODES = ("delaunay+transitions", "transitions")
TRANSITION_WEIGHTS = ("log1p", "binary")
TRANSITION_DIRECTIONS = ("forward", "backward")
TRANSITION_DEFAULTS = {"transitions_k": 1, "transitions_weight": "log1p", "transitions_symmetric": True,
                       "transitions_direction": "forward", "transitions_users_csv": None}


def md5_file(path) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def read_users_csv(path) -> np.ndarray:
    """Sorted unique int64 user ids of an allowed-user CSV (``userid`` column, or the only column)."""
    df = pd.read_csv(path)
    if "userid" in df.columns:
        col = df["userid"]
    elif df.shape[1] == 1:
        col = df.iloc[:, 0]
    else:
        raise ValueError(f"{path}: need a 'userid' column (got {list(df.columns)})")
    if col.isna().any():
        raise ValueError(f"{path}: empty user id")
    return np.unique(col.to_numpy(dtype=np.int64))


def users_record(users_csv) -> dict:
    """Provenance of an allowed-user list (``None`` = all users)."""
    if users_csv is None:
        return {"users_scope": "all_users", "users_csv": None, "users_csv_md5": None, "n_users_allowed": None}
    u = read_users_csv(users_csv)
    return {"users_scope": "allowed_list", "users_csv": str(users_csv), "users_csv_md5": md5_file(users_csv),
            "n_users_allowed": int(len(u))}


def count_transitions(poi_idx: np.ndarray, user: np.ndarray, num_nodes: int, k: int = 1):
    """Directed transition counts over offsets 1..k: ``(src int64[E], dst int64[E], count int64[E])``,
    sorted by (src, dst), distinct places only."""
    if int(k) < 1:
        raise ValueError(f"transitions_k must be >= 1, got {k}")
    keys = []
    for delta in range(1, int(k) + 1):
        if delta >= len(poi_idx):
            break
        a, b = poi_idx[:-delta], poi_idx[delta:]
        ok = (user[:-delta] == user[delta:]) & (a != b)
        keys.append(a[ok].astype(np.int64) * int(num_nodes) + b[ok].astype(np.int64))
    if not keys or sum(len(x) for x in keys) == 0:
        z = np.zeros(0, dtype=np.int64)
        return z, z.copy(), z.copy()
    uk, cnt = np.unique(np.concatenate(keys), return_counts=True)
    return uk // num_nodes, uk % num_nodes, cnt.astype(np.int64)


def transition_edges(src, dst, cnt, num_nodes: int, *, weight: str = "log1p", symmetric: bool = True,
                     direction: str = "forward"):
    """Counts -> ``(edge_index int64[2, E], edge_weight float64[E])`` (see the module docstring)."""
    if weight not in TRANSITION_WEIGHTS:
        raise ValueError(f"transitions_weight must be one of {TRANSITION_WEIGHTS}, got {weight!r}")
    if direction not in TRANSITION_DIRECTIONS:
        raise ValueError(f"transitions_direction must be one of {TRANSITION_DIRECTIONS}, got {direction!r}")
    if len(cnt) == 0:
        return np.zeros((2, 0), dtype=np.int64), np.zeros(0, dtype=np.float64)
    if weight == "log1p":
        w = np.log1p(cnt.astype(np.float64))
        w = w / w.max()
    else:
        w = np.ones(len(cnt), dtype=np.float64)
    if symmetric:
        s = np.concatenate([src, dst])
        t = np.concatenate([dst, src])
        ww = np.concatenate([w, w])
        key, inv = np.unique(s * int(num_nodes) + t, return_inverse=True)
        acc = np.zeros(len(key), dtype=np.float64)
        np.add.at(acc, inv, ww)
        return np.stack([key // num_nodes, key % num_nodes]).astype(np.int64), acc
    if direction == "forward":
        return np.stack([src, dst]).astype(np.int64), w
    order = np.lexsort((src, dst))  # (dst, src) order for the reversed list
    return np.stack([dst[order], src[order]]).astype(np.int64), w[order]


def build_transition_edges(pois_file, checkins_file, *, k: int = 1, weight: str = "log1p",
                           symmetric: bool = True, direction: str = "forward", users_csv=None):
    """Transition edges over the rows of ``pois_file`` (the HGI graph order) from ``checkins_file``.

    Returns ``(edge_index int64[2, E], edge_weight float64[E], meta dict)``.
    """
    from embeddings.hgi.poi2vec_covisit import load_checkin_stream, load_poi_placeids

    placeids = load_poi_placeids(pois_file)
    placeid_to_idx = {pid: i for i, pid in enumerate(placeids)}
    allowed = read_users_csv(users_csv) if users_csv is not None else None
    poi_idx, user, n_dropped, ustats = load_checkin_stream(checkins_file, placeid_to_idx,
                                                           allowed_users=allowed, return_user_stats=True)
    src, dst, cnt = count_transitions(poi_idx, user, len(placeids), k=k)
    ei, ew = transition_edges(src, dst, cnt, len(placeids), weight=weight, symmetric=symmetric,
                              direction=direction)
    touched = np.zeros(len(placeids), dtype=bool)
    touched[ei.reshape(-1)] = True
    meta = {"k": int(k), "weight": weight, "symmetric": bool(symmetric),
            "direction": "both (symmetric)" if symmetric else direction,
            **users_record(users_csv), **ustats,
            "n_checkins": int(len(poi_idx)), "n_checkins_dropped_off_graph": int(n_dropped),
            "n_transitions": int(cnt.sum()), "n_directed_pairs": int(len(cnt)),
            "n_edges": int(ei.shape[1]), "n_pois_with_transition": int(touched.sum()),
            "n_pois": int(len(placeids)), "max_count": int(cnt.max()) if len(cnt) else 0,
            "weight_mean": float(ew.mean()) if len(ew) else None}
    return ei, ew, meta


def merge_poi_edges(data: dict, mode: str, tr_index: np.ndarray, tr_weight: np.ndarray) -> dict:
    """Copy of the HGI graph dict whose POI edge list is ``mode`` (union with, or replacing, Delaunay)."""
    if mode not in TRANSITION_EDGE_MODES:
        raise ValueError(f"merge_poi_edges: mode must be one of {TRANSITION_EDGE_MODES}, got {mode!r}")
    out = dict(data)
    d_index = np.asarray(data["edge_index"]).astype(np.int64)
    d_weight = np.asarray(data["edge_weight"]).astype(np.float64)
    if mode == "transitions":
        out["edge_index"], out["edge_weight"] = tr_index.astype(np.int64), tr_weight.astype(np.float64)
    else:
        out["edge_index"] = np.concatenate([d_index, tr_index.astype(np.int64)], axis=1)
        out["edge_weight"] = np.concatenate([d_weight, tr_weight.astype(np.float64)])
    out["poi_edges"] = mode
    out["n_delaunay_edges"] = int(d_index.shape[1])
    out["n_transition_edges"] = int(tr_index.shape[1])
    return out
