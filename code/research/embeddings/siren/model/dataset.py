"""
SIREN contrastive pair dataset.

1. ``ContrastiveSpatialDataset`` — verbatim port of notebook cell 11
   (``SIREN_Nova_Implementacao.ipynb``). Per item: with probability 0.5
   (``np.random.random() > 0.5``) a POSITIVE pair ``(c, c + N(0, pos_radius)^2)``
   with label 1, otherwise a NEGATIVE pair ``(c, coords[randint(N)])`` with label 0
   (the random partner can, rarely, be ``c`` itself — the notebook does not exclude
   it). Noise is cast to float32 before the add (cell 11 — this differs from the
   sphere2vec notebook, which adds float64 noise). Uses the GLOBAL numpy RNG, so it
   requires ``num_workers=0`` for reproducibility (the notebook uses 0, cell 12).

   Coordinates are ``(lon, lat)`` in degrees (cell 9); the noise is isotropic in
   degree space, so the column order does not change the pair rule.

2. ``FastContrastiveSpatialDataset`` — opt-in vectorized ``__getitems__`` version,
   same distribution (Bernoulli(0.5), N(0, pos_radius) float32 noise, uniform
   negative with replacement), different per-sample RNG sequence. Mirrors the
   sphere2vec fast path; NOT bit-equivalent to the notebook.
"""

from typing import List, Tuple

import numpy as np
import torch
from torch.utils.data import Dataset


class ContrastiveSpatialDataset(Dataset):
    def __init__(self, coords, pos_radius=0.01):
        self.coords = coords
        self.num_points = len(coords)
        self.pos_radius = pos_radius

    def __len__(self):
        return self.num_points

    def __getitem__(self, idx):
        coord_i = self.coords[idx]

        if np.random.random() > 0.5:
            label = 1.0
            noise = np.random.normal(0, self.pos_radius, size=2).astype(np.float32)
            coord_j = coord_i + noise
        else:
            label = 0.0
            rand_idx = np.random.randint(0, self.num_points)
            coord_j = self.coords[rand_idx]

        return (
            torch.tensor(coord_i, dtype=torch.float32),
            torch.tensor(coord_j, dtype=torch.float32),
            torch.tensor(label, dtype=torch.float32)
        )


class FastContrastiveSpatialDataset(Dataset):
    """Vectorized, statistically-equivalent version of ``ContrastiveSpatialDataset``."""

    def __init__(self, coords: np.ndarray, pos_radius: float = 0.01):
        self.coords_tensor = torch.from_numpy(
            np.ascontiguousarray(coords, dtype=np.float32)
        )
        self.num_points = self.coords_tensor.shape[0]
        self.pos_radius = float(pos_radius)

    def __len__(self) -> int:
        return self.num_points

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        ci, cj, lb = self.__getitems__([idx])
        return ci[0], cj[0], lb[0]

    def __getitems__(
        self, indices: List[int]
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        n = len(indices)
        idx_tensor = torch.as_tensor(indices, dtype=torch.long)
        coord_i = self.coords_tensor.index_select(0, idx_tensor)

        is_positive = np.random.random(n) > 0.5
        noise = np.random.normal(0.0, self.pos_radius, size=(n, 2)).astype(np.float32)
        coord_j_pos = coord_i + torch.from_numpy(noise)

        rand_idx = np.random.randint(0, self.num_points, size=n)
        coord_j_neg = self.coords_tensor.index_select(
            0, torch.as_tensor(rand_idx, dtype=torch.long)
        )

        is_pos_t = torch.from_numpy(is_positive)
        coord_j = torch.where(is_pos_t.unsqueeze(1), coord_j_pos, coord_j_neg)
        labels = is_pos_t.float()
        return coord_i, coord_j, labels
