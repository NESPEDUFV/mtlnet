"""Neighbour-label POI features for HGI (``poi_features="nbr"``, a.k.a. HGI-nbr; the advisor's idea).

Node feature of POI i = mean of the category one-hots of its Delaunay neighbours, EXCLUDING i itself
(``n_classes``-dim, 7 on Gowalla; an isolated POI gets zeros). This is the DGI baseline's construction
(``research/embeddings/dgi/preprocess.py::_read_embedding``, ``embedding_array_test``) moved into HGI.

Masking (per-fold builds)
-------------------------
``mask_placeids`` lists POIs whose category must contribute NOTHING (the test POIs of one fold).
Their one-hot is zeroed before aggregation and, with ``mask_mode="exclude"`` (default), they are also
left out of the neighbour count, so the feature of a POI with masked neighbours is the category
distribution of its unmasked neighbours (all neighbours masked -> zeros). ``mask_mode="zero"`` keeps
them in the count (their zero vector is averaged in, so the row sums to the unmasked share).
Masked POIs still RECEIVE features from their unmasked neighbours.

Why the mask is needed even though self is excluded: the HGI POI encoder is a GCN over the same
Delaunay graph (``model/POIEncoder.py``, ``GCNConv`` with self-loops). If j is a neighbour of i, then
x_j contains i's one-hot, and the convolution aggregates x_j into h_i (for every edge j->i of the edge
list; ``edges.csv`` stores each Delaunay edge once, so about half of i's neighbours feed it). i's own
label therefore re-enters its embedding at two hops (i -> x_j -> h_i). Excluding self in x only
removes the one-hop path. The only way to keep a test POI's label out of every vector is to remove it
from x everywhere, i.e. one build per fold with that fold's test POIs masked; each build feeds only
the rows of its own fold. Training POIs keep the two-hop self re-entry in every build (their labels
are known to the learner anyway), which is a train/test asymmetry to report next to the results.

Output: ``{"embeddings": FloatTensor[N, C], "placeids": list[str], "meta": dict}``, the format
``preprocess.py::HGIPreprocess._load_poi_embeddings`` accepts through ``poi_emb_path``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import scipy.sparse as sp
import torch

MASK_MODES = ("exclude", "zero")
NBR_FEATURES_FILE = "poi_features_nbr.pt"


def undirected_adjacency(edge_index: np.ndarray, num_nodes: int) -> sp.csr_matrix:
    """Binary symmetric adjacency without self-loops (duplicates collapsed)."""
    ei = np.asarray(edge_index, dtype=np.int64).reshape(2, -1)
    keep = ei[0] != ei[1]
    r, c = ei[0][keep], ei[1][keep]
    rows, cols = np.concatenate([r, c]), np.concatenate([c, r])
    A = sp.csr_matrix((np.ones(len(rows), dtype=np.float64), (rows, cols)), shape=(num_nodes, num_nodes))
    A.sum_duplicates()
    A.data[:] = 1.0
    return A


def neighbour_label_features(edge_index: np.ndarray, labels: np.ndarray, n_classes: int | None = None,
                             mask: np.ndarray | None = None, mask_mode: str = "exclude") -> np.ndarray:
    """``float32[N, C]``: mean neighbour one-hot, self excluded, masked POIs contributing nothing."""
    if mask_mode not in MASK_MODES:
        raise ValueError(f"mask_mode must be one of {MASK_MODES}, got {mask_mode!r}")
    labels = np.asarray(labels, dtype=np.int64)
    n = len(labels)
    C = int(labels.max()) + 1 if n_classes is None else int(n_classes)
    if n and (labels.min() < 0 or labels.max() >= C):
        raise ValueError(f"labels must be in [0, {C}), got [{labels.min()}, {labels.max()}]")
    contrib = np.ones(n, dtype=np.float64) if mask is None else (~np.asarray(mask, dtype=bool)).astype(np.float64)

    onehot = np.zeros((n, C), dtype=np.float64)
    onehot[np.arange(n), labels] = 1.0
    onehot *= contrib[:, None]                       # masked POIs: one-hot zeroed before aggregation

    A = undirected_adjacency(edge_index, n)
    sums = A @ onehot
    counts = A @ (contrib if mask_mode == "exclude" else np.ones(n, dtype=np.float64))
    out = np.zeros((n, C), dtype=np.float64)
    nz = counts > 0
    out[nz] = sums[nz] / counts[nz][:, None]
    return out.astype(np.float32)


def load_mask_placeids(path) -> set[str]:
    """Placeids from a CSV: the ``placeid`` column, or the only column if there is one."""
    df = pd.read_csv(path, dtype=str)
    if "placeid" in df.columns:
        col = df["placeid"]
    elif df.shape[1] == 1:
        col = df.iloc[:, 0]
    else:
        raise ValueError(f"{path}: need a 'placeid' column (got {list(df.columns)})")
    return set(col.dropna().astype(str).str.strip())


def build_nbr_features(edges_file, pois_file, out_path, *, mask_placeids=None, mask_mode: str = "exclude",
                       n_classes: int | None = None) -> Path:
    """Build the neighbour-label features from HGI's ``edges.csv``/``pois.csv`` and write the ``.pt``."""
    pois = pd.read_csv(pois_file, usecols=["placeid", "category"], dtype={"placeid": str})
    placeids = pois["placeid"].tolist()
    labels = pois["category"].to_numpy(dtype=np.int64)
    edges = pd.read_csv(edges_file, usecols=["source", "target"])
    edge_index = edges[["source", "target"]].to_numpy(dtype=np.int64).T

    mask = None
    meta = dict(mode="nbr", mask_mode=mask_mode, mask_file=None, mask_md5=None, n_masked=0,
                n_mask_unmatched=0)
    if mask_placeids is not None:
        wanted = load_mask_placeids(mask_placeids)
        pid_set = set(placeids)
        mask = np.array([p in wanted for p in placeids], dtype=bool)
        meta.update(mask_file=str(mask_placeids),
                    mask_md5=hashlib.md5(Path(mask_placeids).read_bytes()).hexdigest(),
                    n_masked=int(mask.sum()), n_mask_unmatched=int(len(wanted - pid_set)))
        if meta["n_mask_unmatched"]:
            print(f"[nbr] WARNING: {meta['n_mask_unmatched']} mask placeids are not HGI nodes (ignored)")

    X = neighbour_label_features(edge_index, labels, n_classes=n_classes, mask=mask, mask_mode=mask_mode)
    meta.update(n_pois=len(placeids), n_classes=int(X.shape[1]), n_zero_rows=int((X.sum(1) == 0).sum()))
    print(f"[nbr] POIs={len(placeids)} classes={X.shape[1]} masked={meta['n_masked']} "
          f"zero rows={meta['n_zero_rows']} (mask_mode={mask_mode})")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"embeddings": torch.tensor(X, dtype=torch.float32), "placeids": placeids, "meta": meta},
               out_path)
    return out_path


def train_nbr_features(city: str, **kwargs) -> Path:
    """City-level wrapper over the HGI temp dir written by phase 3a."""
    from configs.paths import IoPaths

    temp = IoPaths.HGI.get_temp_dir(city)
    edges_file, pois_file = temp / "edges.csv", temp / "pois.csv"
    if not edges_file.exists() or not pois_file.exists():
        raise FileNotFoundError("edges.csv or pois.csv not found. Run preprocess_hgi first.")
    return build_nbr_features(edges_file, pois_file, temp / NBR_FEATURES_FILE, **kwargs)
