"""Utility functions for HGI preprocessing."""

import numpy as np
import scipy.spatial


class SpatialUtils:
    """Utility functions for spatial operations."""

    @staticmethod
    def haversine_np(lon1, lat1, lon2, lat2):
        """Calculate great circle distance between two points (in meters)."""
        lon1, lat1, lon2, lat2 = map(np.radians, [lon1, lat1, lon2, lat2])
        dlon = lon2 - lon1
        dlat = lat2 - lat1
        a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
        c = 2 * np.arcsin(np.sqrt(a))
        return 6378137 * c  # Earth radius in meters

    @staticmethod
    def diagonal_length_bbox(bbox):
        """Calculate diagonal length of a bounding box (min_x, min_y, max_x, max_y)."""
        x1, y1, x2, y2 = bbox
        dist_x = scipy.spatial.distance.euclidean((x1, y1), (x2, y1))
        dist_y = scipy.spatial.distance.euclidean((x1, y1), (x1, y2))
        return np.sqrt(dist_x ** 2 + dist_y ** 2)


def mode_or_first(series):
    """Get mode of a series, or first value if no clear mode."""
    if len(series) == 0:
        return None
    mode = series.mode()
    return mode.iloc[0] if len(mode) > 0 else series.iloc[0]


def seed_all(seed: int) -> None:
    """Seed python ``random``, numpy and torch (CPU + CUDA) for an HGI build.

    Opt-in: the pipeline only calls this when ``config.seed`` is not None, so the
    default build (seed=None) consumes the RNGs exactly as before. Covers PyG
    Node2Vec walk sampling (torch RNG, incl. the DataLoader shuffle and the
    torch_cluster biased walk), POI2Vec's ``random.sample`` negatives (DataLoader
    workers derive their seeds from the torch RNG), HGI model init, the
    ``corruption`` permutation and the hard-negative region draw (python
    ``random``). Determinism is exact on CPU; on CUDA the GCN scatter is not
    bit-reproducible, so a CUDA build with a seed is reproducible only up to
    floating-point reduction order. Deliberately does NOT flip
    ``torch.use_deterministic_algorithms`` (a process-global side effect).

    Also seeds libc ``rand()``: torch_cluster's biased Node2Vec walk (p, q != 1,
    which is POI2Vec's p = q = 0.5) draws from libc ``rand()``, not from the torch
    RNG, so ``torch.manual_seed`` alone leaves the POI2Vec walks unseeded
    (measured: two torch-seeded walk sets differ; with ``srand`` they match).
    """
    import random

    import torch

    seed = int(seed)
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    seed_libc_rand(seed)


def seed_libc_rand(seed: int) -> bool:
    """``srand(seed)`` on the process libc (the RNG torch_cluster's node2vec walk uses).

    Returns False (and does nothing) if libc cannot be loaded. The walk is serial, hence
    reproducible, while a loader batch holds fewer than ``GRAIN_SIZE / walk_length`` start
    nodes (32768 / 9 = 3640 for walk_length 10); above that torch_cluster splits the batch
    across threads and the order of ``rand()`` calls is no longer fixed.
    """
    import ctypes
    import ctypes.util

    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        libc.srand(ctypes.c_uint(int(seed) & 0xFFFFFFFF))
        return True
    except (OSError, AttributeError):
        return False
