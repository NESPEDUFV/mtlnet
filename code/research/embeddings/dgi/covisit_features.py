"""Label-free DGI node features (``poi_features="covisit"``, DGI-nolabel).

Thin wrapper over HGI's POI-level skip-gram (``embeddings.hgi.poi2vec_covisit.build_covisit_features``:
co-visitation within ``k`` consecutive check-ins + Node2Vec windows over the Delaunay graph). The
DGI graph rows are written as a one-column ``poi_placeids.csv`` (``placeid`` only) next to DGI's own
``edges.csv``; the skip-gram reads those two files and the check-in parquet's ``userid``,
``placeid`` and ``datetime`` columns, each read guarded by ``_assert_label_free``.

This file never names a label column outside the guard (structural test in
``tests/test_embeddings/test_dgi_poi_features.py``, same rule as for ``poi2vec_covisit.py``).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from embeddings.hgi.poi2vec_covisit import _assert_label_free, build_covisit_features

PLACEIDS_FILE = "poi_placeids.csv"
COVISIT_FEATURES_FILE = "poi_features_covisit.pt"


def build_dgi_covisit_features(temp_dir, placeids, edges_file, checkins_file, *, dim: int = 64,
                               k: int = 5, walk_mix: float = 0.5, epochs: int = 10, dedup: bool = True,
                               seed=None, device: str = "cpu"):
    """Return ``(float32[N, dim], meta, features_path)`` in the row order of ``placeids``."""
    import torch

    temp_dir = Path(temp_dir)
    temp_dir.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame({"placeid": [str(p) for p in placeids]})
    _assert_label_free(frame.columns, "dgi graph rows")
    pid_file = temp_dir / PLACEIDS_FILE
    frame.to_csv(pid_file, index=False)

    out = build_covisit_features(edges_file, pid_file, checkins_file, temp_dir / COVISIT_FEATURES_FILE,
                                 dim=dim, k=k, dedup=dedup, walk_mix=walk_mix, epochs=epochs, seed=seed,
                                 device=device)
    blob = torch.load(out, map_location="cpu")
    if [str(p) for p in blob["placeids"]] != frame["placeid"].tolist():
        raise RuntimeError("[dgi-covisit] feature rows are not in the DGI graph's row order")
    X = blob["embeddings"].numpy().astype(np.float32)
    return X, dict(blob.get("meta", {})), out
