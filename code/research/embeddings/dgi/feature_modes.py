"""Opt-in node-feature modes for the DGI baseline (``pipelines/embedding/dgi.pipe.py``; JISA leak study).

``poi_features``:
  * ``"onehot_nbr"`` (default): today's build. ``preprocess.py::Preprocess._read_embedding``: node i
    gets the mean category one-hot of its Delaunay neighbours, self excluded (isolated -> zeros).
    Nothing in this module runs; the pipe calls exactly what it called before.
  * ``"nbr"`` (DGI-nbr): the same construction, computed by HGI's
    ``embeddings.hgi.nbr_features.neighbour_label_features`` on the same graph, with an optional
    ``mask_placeids`` CSV whose POIs contribute NOTHING (one fold's static-task test POIs) and
    ``nbr_mask_mode`` (``"exclude"``: masked POIs also leave the neighbour count). Without a mask the
    features equal the default ones after the float32 cast that ``dgi.py`` applies (tested).
  * ``"covisit"`` (DGI-nolabel): the POI-level co-visitation + Delaunay-walk skip-gram of
    ``embeddings.hgi.poi2vec_covisit`` (``dim`` columns, ``seed``), built through the label-free
    wrapper ``covisit_features.py``. No label column is read on that path.

Why the mask is needed even though self is excluded (the "2-hop" path)
---------------------------------------------------------------------
The DGI encoder is ONE ``GATConv`` over the Delaunay edge list (``model/DGIModule.py``; self-loops
added by GATConv; ``edges.csv`` stores each Delaunay edge once, as ``nx.to_pandas_edgelist`` wrote
it, so h_i aggregates x_j only along edges j->i, about half of i's neighbours). If j is a neighbour
of i, x_j is a mean that contains i's one-hot, and the convolution aggregates x_j into h_i: i's own
label re-enters its embedding through a neighbour (i -> x_j -> h_i, two graph hops counted from the
label to the embedding). Excluding self in x only removes the direct path. Masking i (its one-hot
zeroed in every x_j) removes both; one build per fold with that fold's test POIs masked, each
feeding only its own fold's rows (``scripts/jisa/hgi_nbr_build.py --engine dgi``). Training POIs
keep the two-hop self re-entry in every build (their labels are known to the learner), a train/test
asymmetry to report with the results.

Other label channels of the DGI build, checked: the corruption is a uniform ``torch.randperm`` of
the rows (no label); the edge weights (``_create_graph``: distance x same-GEOID) carry no label and
GATConv does not read them; ``embedding_array`` (the one-hot matrix) rides along in the pickle and
is never fed to the model, and in non-default modes it is zeroed (``scrubbed``) anyway. ``y`` and
``l_category`` stay in the pickle as output metadata: ``l_category`` becomes the ``category``
column of ``embeddings.parquet`` (the canonical DGI table layout), and neither reaches the encoder.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

POI_FEATURE_MODES = ("onehot_nbr", "nbr", "covisit")
DEFAULT_MODE = "onehot_nbr"
NBR_FEATURES_FILE = "poi_features_nbr.pt"


def resolve_poi_features(config) -> str:
    """Validate ``config.poi_features`` (missing/None -> the default) and return the mode."""
    mode = getattr(config, "poi_features", None) or DEFAULT_MODE
    if mode not in POI_FEATURE_MODES:
        raise ValueError(f"poi_features must be one of {POI_FEATURE_MODES}, got {mode!r}")
    if getattr(config, "mask_placeids", None) is not None and mode != "nbr":
        raise ValueError("mask_placeids is only meaningful with poi_features='nbr'")
    return mode


def feature_kwargs(config, mode: str) -> dict:
    """Keyword arguments ``preprocess_dgi`` takes for a non-default mode (empty for the default)."""
    if mode == DEFAULT_MODE:
        return {}
    kw = {"poi_features": mode, "seed": getattr(config, "seed", None)}
    if mode == "nbr":
        kw.update(mask_placeids=getattr(config, "mask_placeids", None),
                  nbr_mask_mode=getattr(config, "nbr_mask_mode", "exclude"))
    else:
        kw.update(covisit=dict(dim=config.dim, k=getattr(config, "covisit_k", 5),
                               walk_mix=getattr(config, "covisit_walk_mix", 0.5),
                               epochs=getattr(config, "covisit_epochs", 10),
                               dedup=getattr(config, "covisit_dedup", True)))
    return kw


def nbr_node_features(edge_index, labels, placeids, n_classes: int, *, mask_placeids=None,
                      mask_mode: str = "exclude"):
    """``(float32[N, n_classes], meta)``: mean neighbour one-hot, self excluded, masked POIs silent.

    ``placeids`` (row order of the DGI graph) resolve the mask CSV; a placeid listed in the mask
    masks every row that carries it.
    """
    from embeddings.hgi.nbr_features import load_mask_placeids, neighbour_label_features

    placeids = [str(p) for p in placeids]
    mask = None
    meta = dict(mode="nbr", mask_mode=mask_mode, mask_file=None, mask_md5=None, n_masked=0,
                n_mask_unmatched=0)
    if mask_placeids is not None:
        wanted = load_mask_placeids(mask_placeids)
        mask = np.array([p in wanted for p in placeids], dtype=bool)
        meta.update(mask_file=str(mask_placeids),
                    mask_md5=hashlib.md5(Path(mask_placeids).read_bytes()).hexdigest(),
                    n_masked=int(mask.sum()), n_mask_unmatched=int(len(wanted - set(placeids))))
        if meta["n_mask_unmatched"]:
            print(f"[dgi-nbr] WARNING: {meta['n_mask_unmatched']} mask placeids are not DGI nodes (ignored)")
    X = neighbour_label_features(np.asarray(edge_index, dtype=np.int64), np.asarray(labels, dtype=np.int64),
                                 n_classes=n_classes, mask=mask, mask_mode=mask_mode)
    meta.update(n_pois=len(placeids), n_classes=int(X.shape[1]), n_zero_rows=int((X.sum(1) == 0).sum()))
    print(f"[dgi-nbr] POIs={len(placeids)} classes={X.shape[1]} masked={meta['n_masked']} "
          f"zero rows={meta['n_zero_rows']} (mask_mode={mask_mode})")
    return X, meta


def save_features(path, X, placeids, meta) -> Path:
    """``{"embeddings", "placeids", "meta"}`` (the HGI feature-file format) for provenance/inspection."""
    import torch

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"embeddings": torch.tensor(np.asarray(X), dtype=torch.float32),
                "placeids": [str(p) for p in placeids], "meta": meta}, path)
    return path


def scrubbed_onehot(n_rows: int, n_cols: int) -> pd.DataFrame:
    """Zero stand-in for ``embedding_array`` in non-default modes (the model never reads it)."""
    return pd.DataFrame(np.zeros((n_rows, n_cols), dtype=int))


def write_provenance(city: str, mode: str, config, features_path) -> Path:
    """``output/dgi/<city>/poi_features.json`` for non-default modes (same layout as HGI's).

    The DGI output paths do not depend on the mode, so a nbr/covisit build under the default
    OUTPUT_DIR would overwrite the canonical DGI. Such builds must use their own OUTPUT_DIR (one per
    mode, one per fold for nbr); this file makes a mix-up detectable.
    """
    import torch
    from configs.paths import IoPaths

    meta = torch.load(features_path, map_location="cpu").get("meta", {})
    keys = ("poi_features", "seed", "mask_placeids", "nbr_mask_mode", "covisit_k", "covisit_walk_mix",
            "covisit_epochs", "covisit_dedup", "dim", "epoch", "lr", "gamma", "max_norm", "device")
    rec = {"engine": "dgi", "city": city, "mode": mode,
           "config": {k: (str(getattr(config, k)) if isinstance(getattr(config, k, None), Path)
                          else getattr(config, k, None)) for k in keys},
           # DGI negative sample (DGIModule.CORRUPTIONS); a config without the key is the historical 'embeddings'
           "corruption": getattr(config, "corruption", "embeddings"),
           "feature_meta": {k: v for k, v in meta.items() if k != "loss_history"},
           "poi_emb_path": str(features_path)}
    path = IoPaths.DGI.get_state_dir(city) / "poi_features.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=1, default=str) + "\n")
    return path
