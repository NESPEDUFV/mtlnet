"""Opt-in POI-feature modes for the HGI pipeline (``pipelines/embedding/hgi.pipe.py``).

``poi_features``:
  * ``"fclass"`` (default): today's build. POI2Vec fine-class vectors (``poi2vec.py``), hard negatives
    at ``hard_neg_prob`` (0.25). Nothing in this module runs; the pipe calls exactly what it called
    before.
  * ``"covisit"`` (HGI-nolabel): POI-level skip-gram over co-visitation + Delaunay walks
    (``poi2vec_covisit.py``). No label column is read on the feature path.
  * ``"nbr"`` (HGI-nbr): mean neighbour category one-hot, self excluded, optional per-fold mask
    (``nbr_features.py``).
  * ``"table"`` (HGI-ctx): the columns of a per-POI parquet (``poi_features_table``), aligned by
    placeid, every graph POI required (``table_features.py``); ``poi_features_table_concat="covisit"``
    appends the covisit vectors (x = [table | covisit]).

``covisit`` and ``nbr`` force ``hard_neg_prob = 0``. ``table`` leaves it to the config: at 0 the region
similarity is scrubbed as in the other two modes; above 0 it is NOT scrubbed and a warning is logged,
because the hard negatives then read the fine-class histograms of ALL POIs (test POIs included), a
label channel the fold-aware table cannot remove. The JISA campaign runs every label-free / fold-aware
mode at ``hard_neg_prob = 0`` (``scripts/jisa/hgi_nbr_build.py`` passes 0 for HGI-ctx). Reason: the hard-negative pool of
``HierarchicalGraphInfomax.forward`` is, for each region, the regions whose
``coarse_region_similarity`` lies in (0.6, 0.8), and that matrix is the cosine similarity of the
per-region fine-class histograms (``preprocess.py::_compute_similarity_matrix``). Drawing negatives
from it makes the POI->region discriminator separate regions by their label composition, a second
label channel into the embeddings that is independent of the node features. At ``hard_neg_prob = 0``
every region draws from "all other regions" (the RNG is consumed exactly as before: one
``random.random()`` and one ``random.choice`` per region), so the matrix is never consulted;
``scrub_label_channels`` additionally zeroes it in the pickled graph so it is not even present.

Opt-in HGI architecture keys (JISA HGI-ctx recipes, 2026-10-15; all default-off, a config without them
builds exactly as before; ``docs/studies/jisa_extension/HGI_PREP_STUDY.md`` in the main tree):
  * ``poi_edges``: ``"delaunay"`` (default) | ``"none"`` = self-loops only in the POI-level GCN
    (each POI encoded from its own row; region/city hierarchy unchanged) | ``"delaunay+transitions"`` /
    ``"transitions"`` = Delaunay plus (or replaced by) consecutive-visit edges of an allowed user list
    (``transition_edges.py``; keys ``transitions_k`` 1, ``transitions_weight`` 'log1p'|'binary',
    ``transitions_symmetric`` True, ``transitions_direction`` 'forward'|'backward' (used when not
    symmetric), ``transitions_users_csv`` None = all users, recorded ``users_scope='all_users'``).
    Applied by ``apply_poi_edges`` to the graph dict before it is pickled; ``edges.csv`` stays Delaunay.
  * ``covisit_users_csv`` (covisit mode only): the co-visit skip-gram pairs come from those users only
    (Delaunay walks unchanged); recorded with md5 and sizes in the feature meta and the provenance.
  * ``recon_lambda``: ``0.0`` (default) | > 0 adds ``recon_lambda * MSE(Linear(h_poi), z(x))``, z(x) the
    build's own node features z-scored per column over all its POIs (``hgi.py::train_hgi``).
  * ``feature_split``: ``None`` (default) | ``{"propagate": [...], "skip": [...]}`` (column names, or
    prefixes ending in ``*``; must partition the columns) | ``"ctx_split_recon1"`` (the named split of a
    ``ctx_build`` table: temporal + log-mass columns propagate, category-share columns skip; see
    ``ctx_split_recon1``). Table mode only. Encoder: ``model/POIEncoder.py::SplitPOIEncoder``.
  * ``hgi_recipe``: ``None`` | one of ``HGI_RECIPES`` = a named bundle of the above. The ``hgi_ctx_*``
    recipes need ``poi_features='table'``; ``hgi_seq`` / ``hgi_seq_recon`` (the sequential-visit graph,
    2026-10-23) need ``poi_features='covisit'`` (``RECIPE_MODES``).
They need a non-default ``poi_features`` (provenance is written for those modes only). When any is
active, ``poi_features.json`` gains an ``hgi_arch`` record and the build writes ``hgi_train_log.json``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

POI_FEATURE_MODES = ("fclass", "covisit", "nbr", "table")
FORCED_ZERO_HARD_NEG_MODES = ("covisit", "nbr")
DEFAULT_HARD_NEG_PROB = 0.25


def resolve_poi_features(config) -> str:
    """Validate the mode on ``config`` and apply its forced settings in place; return the mode."""
    mode = getattr(config, "poi_features", None) or "fclass"
    if mode not in POI_FEATURE_MODES:
        raise ValueError(f"poi_features must be one of {POI_FEATURE_MODES}, got {mode!r}")
    if getattr(config, "mask_placeids", None) is not None and mode != "nbr":
        raise ValueError("mask_placeids is only meaningful with poi_features='nbr'")
    cu = getattr(config, "covisit_users_csv", None)
    if cu is not None:
        if mode != "covisit":
            raise ValueError("covisit_users_csv is only meaningful with poi_features='covisit'")
        if not Path(cu).is_file():
            raise ValueError(f"covisit_users_csv {cu!r}: not a file")
    table = getattr(config, "poi_features_table", None)
    concat = getattr(config, "poi_features_table_concat", None)
    if mode != "table":
        if table is not None or concat is not None:
            raise ValueError("poi_features_table / poi_features_table_concat need poi_features='table'")
    else:
        from embeddings.hgi.table_features import CONCAT_MODES
        if table is None or not Path(table).is_file():
            raise ValueError(f"poi_features='table' needs poi_features_table=<existing parquet>, got {table!r}")
        if concat is not None and concat not in CONCAT_MODES:
            raise ValueError(f"poi_features_table_concat must be None or one of {CONCAT_MODES}, got {concat!r}")
        hn = getattr(config, "hard_neg_prob", DEFAULT_HARD_NEG_PROB)
        if hn != 0.0:
            logger.warning(f"[hgi] poi_features=table with hard_neg_prob={hn}: hard negatives use the "
                           "per-region fine-class histograms of ALL POIs (incl. test POIs); the region "
                           "similarity is NOT scrubbed. The JISA campaign uses hard_neg_prob=0.")
    if mode in FORCED_ZERO_HARD_NEG_MODES:
        hn = getattr(config, "hard_neg_prob", DEFAULT_HARD_NEG_PROB)
        if hn != 0.0:
            logger.warning(f"[hgi] poi_features={mode}: forcing hard_neg_prob {hn} -> 0.0 "
                           "(hard negatives use per-region fine-class histograms)")
        config.hard_neg_prob = 0.0
    return mode


# ---------------------------------------------------------------------------------------------------
# Opt-in HGI architecture (poi_edges / recon_lambda / feature_split) and named recipes
# ---------------------------------------------------------------------------------------------------

ARCH_DEFAULTS = {"poi_edges": "delaunay", "recon_lambda": 0.0, "feature_split": None}
POI_EDGE_MODES = ("delaunay", "none", "delaunay+transitions", "transitions")
TRANSITION_EDGE_MODES = ("delaunay+transitions", "transitions")  # = transition_edges.TRANSITION_EDGE_MODES
CTX_SPLIT_RECON1 = "ctx_split_recon1"
NAMED_SPLITS = (CTX_SPLIT_RECON1,)
# Named recipes (exploratory variants of scripts/jisa/explore/hgi_prep/hgi_prep_probe.py in brackets).
# ``epoch`` is the recipe's default; an epoch set explicitly in the state config wins (recorded).
HGI_RECIPES = {
    "hgi_ctx_noedge": {"poi_edges": "none"},                                                  # g_noedge
    "hgi_ctx_recon": {"poi_edges": "none", "recon_lambda": 1.0, "epoch": 500},                # ng_recon1
    "hgi_ctx_split_recon": {"feature_split": CTX_SPLIT_RECON1, "recon_lambda": 1.0, "epoch": 500},  # split_recon1
    # Sequential-visit graph (author, 2026-10-23): label-free covisit features + Delaunay + transition edges,
    # both from an allowed (training) user list in the fold builds.
    "hgi_seq": {"poi_edges": "delaunay+transitions"},
    "hgi_seq_recon": {"poi_edges": "delaunay+transitions", "recon_lambda": 1.0, "epoch": 500},
    # A4qb (author 2026-11-02, via jisa): the HGI-seq graph with the fold-masked NEIGHBOUR-CATEGORY features of DGI-nbr
    # (poi_features='nbr', fold k's static-test POIs masked) instead of the covisit skip-gram; transitions from fold k's
    # training users, as hgi_seq.
    "hgi_seq_nbr": {"poi_edges": "delaunay+transitions"},
}
RECIPE_MODES = {"hgi_ctx_noedge": "table", "hgi_ctx_recon": "table", "hgi_ctx_split_recon": "table",
                "hgi_seq": "covisit", "hgi_seq_recon": "covisit", "hgi_seq_nbr": "nbr"}
RECIPE_SOFT_KEYS = ("epoch",)


def _arch_value(config, key):
    v = getattr(config, key, None)
    if key == "poi_edges":
        return v or "delaunay"
    if key == "recon_lambda":
        return float(v or 0.0)
    return v


def arch_is_active(config) -> bool:
    return any(_arch_value(config, k) != d for k, d in ARCH_DEFAULTS.items())


def resolve_hgi_arch(config, mode: str, explicit=()) -> dict | None:
    """Apply ``hgi_recipe`` (if any) and validate the opt-in architecture keys, in place.

    ``explicit`` = keys the caller set explicitly in the state config: an explicit ``epoch`` overrides
    the recipe's (recorded in ``config.hgi_recipe_overrides``); an explicit architecture key that
    contradicts the recipe is refused. Returns None when nothing is active (default build untouched).
    """
    recipe = getattr(config, "hgi_recipe", None)
    if recipe is not None:
        if recipe not in HGI_RECIPES:
            raise ValueError(f"hgi_recipe must be one of {sorted(HGI_RECIPES)}, got {recipe!r}")
        if mode != RECIPE_MODES[recipe]:
            kind = "an HGI-ctx" if RECIPE_MODES[recipe] == "table" else "a sequential-visit (HGI-seq)"
            raise ValueError(f"hgi_recipe {recipe!r} is {kind} recipe: needs poi_features='{RECIPE_MODES[recipe]}'")
        overrides = {}
        for k, v in HGI_RECIPES[recipe].items():
            if k in RECIPE_SOFT_KEYS:
                if k in explicit and getattr(config, k, None) != v:
                    overrides[k] = getattr(config, k)
                    logger.warning(f"[hgi] hgi_recipe={recipe}: explicit {k}={overrides[k]} overrides the "
                                   f"recipe's {v} (recorded)")
                else:
                    setattr(config, k, v)
                continue
            cur = _arch_value(config, k)
            if cur != ARCH_DEFAULTS[k] and cur != v:
                raise ValueError(f"hgi_recipe={recipe} sets {k}={v!r}; the config says {cur!r}")
            setattr(config, k, v)
        config.hgi_recipe_overrides = overrides
    if not arch_is_active(config):
        if getattr(config, "transitions_users_csv", None) is not None:
            raise ValueError("transitions_users_csv needs poi_edges='delaunay+transitions' or 'transitions'")
        return None
    poi_edges = _arch_value(config, "poi_edges")
    if poi_edges not in POI_EDGE_MODES:
        raise ValueError(f"poi_edges must be one of {POI_EDGE_MODES}, got {poi_edges!r}")
    if poi_edges in TRANSITION_EDGE_MODES:
        _validate_transitions(config)
    elif getattr(config, "transitions_users_csv", None) is not None:
        raise ValueError("transitions_users_csv needs poi_edges='delaunay+transitions' or 'transitions'")
    lam = _arch_value(config, "recon_lambda")
    if not np.isfinite(lam) or lam < 0:
        raise ValueError(f"recon_lambda must be a finite number >= 0, got {lam!r}")
    split = getattr(config, "feature_split", None)
    if split is not None:
        if mode != "table":
            raise ValueError("feature_split needs poi_features='table' (named feature columns)")
        if isinstance(split, str):
            if split not in NAMED_SPLITS:
                raise ValueError(f"feature_split named split must be one of {NAMED_SPLITS}, got {split!r}")
        elif not (isinstance(split, dict) and set(split) == {"propagate", "skip"}
                  and all(isinstance(split[k], (list, tuple)) and split[k] for k in split)):
            raise ValueError("feature_split must be None, a named split, or "
                             "{'propagate': [names/prefix*], 'skip': [names/prefix*]} (both non-empty)")
    if mode == "fclass":
        raise ValueError("poi_edges / recon_lambda / feature_split are opt-in for the non-default "
                         "poi_features modes only (their provenance records them)")
    out = {"recipe": recipe, "poi_edges": poi_edges, "recon_lambda": lam, "feature_split": split}
    if poi_edges in TRANSITION_EDGE_MODES:
        out["transitions"] = transitions_config(config)
    return out


def transitions_config(config) -> dict:
    """The transition-edge keys of ``config`` with their defaults (``transition_edges.TRANSITION_DEFAULTS``)."""
    from embeddings.hgi.transition_edges import TRANSITION_DEFAULTS
    out = {}
    for k, d in TRANSITION_DEFAULTS.items():
        v = getattr(config, k, None)
        out[k] = d if v is None else v
    if out["transitions_users_csv"] is not None:
        out["transitions_users_csv"] = str(out["transitions_users_csv"])
    return out


def _validate_transitions(config) -> None:
    from embeddings.hgi.transition_edges import TRANSITION_DIRECTIONS, TRANSITION_WEIGHTS
    t = transitions_config(config)
    k = t["transitions_k"]
    if isinstance(k, bool) or not isinstance(k, (int, np.integer)) or k < 1:
        raise ValueError(f"transitions_k must be an int >= 1, got {k!r}")
    if t["transitions_weight"] not in TRANSITION_WEIGHTS:
        raise ValueError(f"transitions_weight must be one of {TRANSITION_WEIGHTS}, got {t['transitions_weight']!r}")
    if not isinstance(t["transitions_symmetric"], bool):
        raise ValueError(f"transitions_symmetric must be a bool, got {t['transitions_symmetric']!r}")
    if t["transitions_direction"] not in TRANSITION_DIRECTIONS:
        raise ValueError(f"transitions_direction must be one of {TRANSITION_DIRECTIONS}, "
                         f"got {t['transitions_direction']!r}")
    u = t["transitions_users_csv"]
    if u is not None and not Path(u).is_file():
        raise ValueError(f"transitions_users_csv {u!r}: not a file")
    if u is None:
        logger.warning("[hgi] poi_edges with transitions and no transitions_users_csv: the transitions use ALL "
                       "users' check-ins (recorded users_scope='all_users'); fold builds must pass the "
                       "training users of their fold")


def apply_poi_edges(city: str, data: dict, config) -> dict:
    """``poi_edges`` with transitions: the graph dict with the transition edges merged in (else ``data``).

    Reads the HGI temp ``pois.csv`` (row order, asserted equal to ``data['place_id']``) and the city's
    check-ins (``IoPaths.get_city``); records ``data['transition_meta']``.
    """
    poi_edges = _arch_value(config, "poi_edges")
    if poi_edges not in TRANSITION_EDGE_MODES:
        return data
    from configs.paths import IoPaths
    from embeddings.hgi.transition_edges import build_transition_edges, merge_poi_edges

    t = transitions_config(config)
    pois_file = IoPaths.HGI.get_temp_dir(city) / "pois.csv"
    checkins = IoPaths.get_city(city)
    ei, ew, meta = build_transition_edges(pois_file, checkins, k=int(t["transitions_k"]),
                                          weight=t["transitions_weight"], symmetric=t["transitions_symmetric"],
                                          direction=t["transitions_direction"], users_csv=t["transitions_users_csv"])
    import pandas as pd
    order = pd.read_csv(pois_file, usecols=["placeid"], dtype={"placeid": str})["placeid"].tolist()
    if order != [str(p) for p in np.asarray(data["place_id"]).tolist()]:
        raise ValueError(f"{pois_file}: row order differs from the graph dict's place_id")
    out = merge_poi_edges(data, poi_edges, ei, ew)
    meta.update(poi_edges=poi_edges, n_delaunay_edges=out["n_delaunay_edges"],
                n_edges_total=int(np.asarray(out["edge_index"]).shape[1]), checkins_file=str(checkins))
    out["transition_meta"] = meta
    logger.info(f"[hgi] poi_edges={poi_edges}: {meta['n_edges']} transition edges (k={meta['k']}, "
                f"{meta['weight']}, {meta['direction']}, users {meta['users_scope']} "
                f"{meta.get('n_users_kept')}/{meta.get('n_users_in_checkins')}) + {out['n_delaunay_edges']} Delaunay"
                f" -> {meta['n_edges_total']} edges; {meta['n_pois_with_transition']}/{meta['n_pois']} POIs touched")
    return out


def feature_columns_of(poi_emb_path) -> list[str]:
    """Column names of a table-mode node-feature ``.pt`` (table columns, then ``covisit_{j}`` if concat)."""
    import torch
    blob = torch.load(poi_emb_path, map_location="cpu")
    meta = blob.get("meta", {})
    cols = list(meta.get("table_columns") or [])
    if not cols:
        raise ValueError(f"{poi_emb_path}: no table_columns in meta (feature_split needs a table build)")
    cols += [f"covisit_{j}" for j in range(int(meta.get("D_covisit") or 0))]
    if len(cols) != int(blob["embeddings"].shape[1]):
        raise ValueError(f"{poi_emb_path}: {len(cols)} column names for {blob['embeddings'].shape[1]} features")
    return cols


def _ctx_semantic_names(columns: list[str]) -> list[str]:
    """``ctx_j`` names of a ``ctx_build`` table -> ``ctx_features.feature_names`` (block by width)."""
    from data.inputs.ctx_features import BLOCKS, block_dims, feature_names
    tab = [c for c in columns if not c.startswith("covisit_")]
    if all(c.startswith("ctx_") for c in tab):
        if tab != [f"ctx_{j}" for j in range(len(tab))]:
            raise ValueError("ctx table columns must be ctx_0..ctx_{D-1} in order")
        blocks = [b for b in BLOCKS if block_dims(b) == len(tab)]
        if len(blocks) != 1:
            raise ValueError(f"no unique ctx_build block of width {len(tab)} (blocks "
                             f"{ {b: block_dims(b) for b in BLOCKS} })")
        names = feature_names(blocks[0])
    else:
        names = tab  # already semantic (hod_00, cv5_prev.Food, ...)
    return names + [c for c in columns if c.startswith("covisit_")]


def ctx_split_recon1(columns) -> dict:
    """The ``split_recon1`` recipe on a ``ctx_build`` table (``src/data/inputs/ctx_features.py``).

    Column layout (``to_frame``: ``ctx_0..ctx_{D-1}``; ``feature_names``): temporal block first (hod 24,
    dow 7, tstat 8; label-free), then per operator 7 category shares + 1 ``log_mass``. Returns
    ``{"propagate": [...], "skip": [...]}`` as column names: propagate = temporal + every ``*.log_mass``
    (+ any ``covisit_j`` of a concat build: label-free), skip = the category-share columns (label-derived).
    """
    from data.inputs.ctx_features import CATEGORIES, TEMPORAL_NAMES
    columns = [str(c) for c in columns]
    names = _ctx_semantic_names(columns)
    prop, skip = [], []
    for col, nm in zip(columns, names):
        if nm in TEMPORAL_NAMES or nm.endswith(".log_mass") or nm.startswith("covisit_"):
            prop.append(col)
        elif "." in nm and nm.rsplit(".", 1)[1] in CATEGORIES:
            skip.append(col)
        else:
            raise ValueError(f"ctx_split_recon1: column {col} ({nm}) is neither label-free nor a category share")
    if not prop or not skip:
        raise ValueError(f"ctx_split_recon1: empty side (propagate {len(prop)}, skip {len(skip)}): "
                         "the table has no label-derived context block to split off")
    return {"propagate": prop, "skip": skip}


def _match(entry, col: str) -> bool:
    entry = str(entry)
    return col.startswith(entry[:-1]) if entry.endswith("*") else col == entry


def resolve_feature_split(spec, columns) -> dict:
    """``spec`` (named split or {propagate, skip} of names / ``prefix*``) -> column names AND indices.

    The two sides must partition ``columns``: every column matched by exactly one side, every entry
    matching at least one column.
    """
    columns = [str(c) for c in columns]
    if isinstance(spec, str):
        if spec != CTX_SPLIT_RECON1:
            raise ValueError(f"unknown named feature_split {spec!r}")
        spec = ctx_split_recon1(columns)
    sides = {}
    for side in ("propagate", "skip"):
        entries = list(spec[side])
        dead = [e for e in entries if not any(_match(e, c) for c in columns)]
        if dead:
            raise ValueError(f"feature_split {side}: entries matching no column: {dead[:8]}")
        sides[side] = [i for i, c in enumerate(columns) if any(_match(e, c) for e in entries)]
    both = sorted(set(sides["propagate"]) & set(sides["skip"]))
    none = [i for i in range(len(columns)) if i not in set(sides["propagate"]) | set(sides["skip"])]
    if both or none:
        raise ValueError(f"feature_split must partition the {len(columns)} columns: in both sides "
                         f"{[columns[i] for i in both][:8]}, in neither {[columns[i] for i in none][:8]}")
    return {"propagate_idx": sides["propagate"], "skip_idx": sides["skip"],
            "propagate": [columns[i] for i in sides["propagate"]], "skip": [columns[i] for i in sides["skip"]]}


def apply_feature_split(config, poi_emb_path) -> dict | None:
    """Resolve ``config.feature_split`` against the built feature columns; sets ``config.feature_split_idx``."""
    split = getattr(config, "feature_split", None)
    if split is None:
        return None
    res = resolve_feature_split(split, feature_columns_of(poi_emb_path))
    config.feature_split_idx = {"propagate": res["propagate_idx"], "skip": res["skip_idx"]}
    config.feature_split_columns = {"propagate": res["propagate"], "skip": res["skip"]}
    logger.info(f"[hgi] feature_split: {len(res['propagate'])} propagate / {len(res['skip'])} skip columns")
    return res


def build_mode_features(city: str, mode: str, config) -> Path:
    """Write the node-feature ``.pt`` for a non-default mode and return its path."""
    seed = getattr(config, "seed", None)
    if mode == "covisit":
        from embeddings.hgi.poi2vec_covisit import train_covisit_poi2vec
        users = getattr(config, "covisit_users_csv", None)
        return train_covisit_poi2vec(
            city, dim=config.dim, k=getattr(config, "covisit_k", 5),
            walk_mix=getattr(config, "covisit_walk_mix", 0.5),
            epochs=getattr(config, "covisit_epochs", 10),
            dedup=getattr(config, "covisit_dedup", True), seed=seed, device="cpu",
            **({"users_csv": users} if users is not None else {}))
    if mode == "nbr":
        from embeddings.hgi.nbr_features import train_nbr_features
        return train_nbr_features(city, mask_placeids=getattr(config, "mask_placeids", None),
                                  mask_mode=getattr(config, "nbr_mask_mode", "exclude"))
    if mode == "table":
        from embeddings.hgi.table_features import train_table_features
        concat = getattr(config, "poi_features_table_concat", None)
        kw = {}
        if concat == "covisit":
            kw = dict(dim=config.dim, k=getattr(config, "covisit_k", 5),
                      walk_mix=getattr(config, "covisit_walk_mix", 0.5),
                      epochs=getattr(config, "covisit_epochs", 10),
                      dedup=getattr(config, "covisit_dedup", True), seed=seed, device="cpu")
        return train_table_features(city, getattr(config, "poi_features_table"), concat=concat, **kw)
    raise ValueError(f"build_mode_features has nothing to build for mode {mode!r}")


def should_scrub(mode: str, config) -> bool:
    """Zero the fine-class region similarity? Non-default modes at ``hard_neg_prob == 0`` only.

    covisit/nbr are forced to 0 by ``resolve_poi_features`` (always scrubbed); table keeps the config's
    value and is left unscrubbed above 0 (the similarity is then really used; warned at resolve time).
    """
    return mode != "fclass" and getattr(config, "hard_neg_prob", DEFAULT_HARD_NEG_PROB) == 0.0


def scrub_label_channels(data: dict) -> dict:
    """Copy of the graph dict with the fine-class region similarity zeroed (unused at hard_neg_prob=0)."""
    out = dict(data)
    out["coarse_region_similarity"] = np.zeros_like(np.asarray(data["coarse_region_similarity"]))
    return out


def write_provenance(city: str, mode: str, config, poi_emb_path) -> Path:
    """Record which feature mode produced ``output/hgi/<city>/`` (non-default modes only).

    The HGI output paths do not depend on the mode, so a covisit/nbr build written under the default
    OUTPUT_DIR would overwrite the canonical HGI. Builds of these modes must use their own OUTPUT_DIR
    (one per mode, and one per fold for nbr); this file makes a mix-up detectable.
    """
    import torch
    from configs.paths import IoPaths

    meta = torch.load(poi_emb_path, map_location="cpu").get("meta", {})
    keys = ("poi_features", "seed", "hard_neg_prob", "mask_placeids", "nbr_mask_mode", "covisit_k",
            "covisit_walk_mix", "covisit_epochs", "covisit_dedup", "dim", "epoch")
    if mode == "table":
        keys += ("poi_features_table", "poi_features_table_concat")
    if getattr(config, "covisit_users_csv", None) is not None:
        keys += ("covisit_users_csv",)  # opt-in: absent from the record of an all-users build
    rec = {"city": city, "mode": mode,
           "config": {k: (str(getattr(config, k)) if isinstance(getattr(config, k, None), Path)
                          else getattr(config, k, None)) for k in keys},
           "feature_meta": {k: v for k, v in meta.items() if k != "loss_history"},
           "poi_emb_path": str(poi_emb_path)}
    if mode == "table":
        hn = getattr(config, "hard_neg_prob", DEFAULT_HARD_NEG_PROB)
        rec.update(table_sha256=meta.get("table_sha256"), D=meta.get("D"), seed=getattr(config, "seed", None),
                   region_similarity_scrubbed=bool(hn == 0.0),
                   hard_negatives_read_fclass_histograms=bool(hn != 0.0))
    if arch_is_active(config) or getattr(config, "hgi_recipe", None) is not None:
        # Opt-in architecture record (absent for every default build, whose provenance is unchanged).
        log_path = IoPaths.HGI.get_state_dir(city) / "hgi_train_log.json"
        train = None
        if log_path.is_file():
            lg = json.loads(log_path.read_text())
            hist = lg.get("history") or []
            rec_h = [h["recon"] for h in hist if h.get("recon") is not None]
            train = {"log": str(log_path), "best_epoch": lg.get("best_epoch"), "best_loss": lg.get("best_loss"),
                     "recon_first": rec_h[0] if rec_h else None, "recon_last": rec_h[-1] if rec_h else None,
                     "recon_target": lg.get("recon_target")}
        rec["hgi_arch"] = {
            "recipe": getattr(config, "hgi_recipe", None),
            "recipe_definition": HGI_RECIPES.get(getattr(config, "hgi_recipe", None)),
            "recipe_overrides": getattr(config, "hgi_recipe_overrides", None) or {},
            "poi_edges": _arch_value(config, "poi_edges"),
            "recon_lambda": _arch_value(config, "recon_lambda"),
            "feature_split": getattr(config, "feature_split", None),
            "feature_split_columns": getattr(config, "feature_split_columns", None),
            "epoch": getattr(config, "epoch", None),
            "train": train,
        }
        rec["hgi_recipe"] = getattr(config, "hgi_recipe", None)
        if _arch_value(config, "poi_edges") in TRANSITION_EDGE_MODES:
            rec["hgi_arch"]["transitions"] = transitions_config(config)
            rec["hgi_arch"]["transition_meta"] = getattr(config, "transition_meta", None)
    if getattr(config, "covisit_users_csv", None) is not None:
        rec["covisit_users"] = meta.get("covisit_users")
    path = IoPaths.HGI.get_state_dir(city) / "poi_features.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=1, default=str) + "\n")
    return path
