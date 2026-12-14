"""
SIREN(SH): contrastive SIREN location embeddings — the spatial encoder of the
CoUrb 2026 paper (ST-MTLNet), ported from ``SIREN_Nova_Implementacao.ipynb``.

Network: SirenNet over spherical-harmonic features (Russwurm et al., "Geographic
Location Encoding with Spherical Harmonics and Sinusoidal Representation Networks",
ICLR 2024, https://github.com/MarcCoru/locationencoder).
"""

from embeddings.siren.siren import create_embedding
from embeddings.siren.model.SirenModule import (
    SirenLocationEncoder,
    SirenNet,
    SphericalHarmonics,
    contrastive_bce,
)
from embeddings.siren.model.dataset import (
    ContrastiveSpatialDataset,
    FastContrastiveSpatialDataset,
)

__all__ = [
    "create_embedding",
    "SirenLocationEncoder",
    "SirenNet",
    "SphericalHarmonics",
    "contrastive_bce",
    "ContrastiveSpatialDataset",
    "FastContrastiveSpatialDataset",
]
