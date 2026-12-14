#!/usr/bin/env python
"""Build the HGI-nbr table of one (state, split_seed) from 5 per-fold masked builds (JISA extension).

HGI-nbr (``poi_features='nbr'``, ``research/embeddings/hgi/nbr_features.py``) uses the neighbours'
category one-hots as node features. A test POI's own label re-enters its vector at two hops unless
it is masked out of every feature, so the table is assembled from one build per fold, each with that
fold's static-task test POIs masked (PLAN_FASE2.md, Adenda 2026-10-10):

1. **masks** -> ``<root>/masks/fold{k}_placeids.csv`` (one ``placeid`` column)
   * ``--mask-source folds`` (default): the campaign's user-level split, computed by the SAME fold
     builder ``scripts/train.py --task mtl --canon none --task-set legacy_category_next
     --split-seed s`` calls: ``FoldCreator(TaskType.MTL, n_splits, seed=s, split_seed=s,
     task_set=get_preset('legacy_category_next')).create_folds(state, EmbeddingEngine.HGI)`` and
     ``save_split_manifests()`` -> ``fold{k}_static_val_placeids.csv`` (the category-val placeids =
     ``_classify_pois`` val-exclusive POIs). No training; it runs in its own process, on a shadow
     OUTPUT_DIR of symlinks to ``--split-source`` (a paired arm's ``<engine>/<state>`` dir with
     ``input/{next,category}.parquet`` + ``temp/sequences_next.parquet``), so nothing is written
     into the reference arm.
   * ``--mask-source published``: the published-protocol split (G1): ``FoldCreator(
     TaskType.CATEGORY, n_splits, seed=s)`` = plain ``StratifiedKFold(shuffle=True,
     random_state=s)`` over the rows of ``category.parquet`` (``--split-seed 42`` for the paper).
   * ``--mask-source dir``: ``--mask-dir D`` holding ``fold{k}_placeids.csv`` or
     ``fold{k}_static_val_placeids.csv``.
   A placeid in two masks is refused (exit 3).
2. **builds** -> ``<root>/builds/fold{k}/hgi/<state>/`` : ``pipelines/embedding/hgi.pipe.py``
   ``process_state`` with ``poi_features='nbr'``, ``mask_placeids=masks/fold{k}_placeids.csv``,
   ``nbr_mask_mode='exclude'``, ``seed=--seed`` (seeded => 1 HGI thread, bit-reproducible),
   ``cross_region_weight=0.7`` and the per-state TIGER shapefile (as ``run_engine_v4.py``), each in
   its own process with ``OUTPUT_DIR=<root>/builds/fold{k}``. The pipe's step [5/5] (inputs) is
   stubbed out in the fold builds (only the assembled table gets inputs). ``--parallel N`` runs N
   folds at once. A fold whose ``build_stamp.json`` matches the requested spec (mask sha256, seed,
   overrides, code sha256) and whose ``embeddings.parquet`` still has the stamped sha256 is skipped
   (resumable); a stale fold dir is deleted and rebuilt.
3. **assembly** -> ``<root>/hgi/<state>/embeddings.parquet``: every row is build 0's row (same
   placeid order, columns, dtypes) with the vector columns taken from the build of the fold whose
   mask holds that placeid; POIs in no mask (train-only / ambiguous) keep build 0's vector. Refused
   unless every build has the same placeid/category sequence and its ``poi_features.json`` records
   mode nbr, the md5 of exactly that fold's mask and the requested seed; a final structural check
   asserts that every masked POI's row came from a build whose own recorded mask contains it.
   Written next to it: ``assembly.json`` (provenance), ``assembly_sources.csv`` (placeid ->
   source fold), ``poi_features.json`` (build 0's record + an ``assembly`` pointer) and
   ``poi_features_fold{k}.json``, and build 0's ``temp/*.csv|*.json`` (graph/region files; the
   input step itself needs only embeddings.parquet + the check-ins). ``region_embeddings.parquet``
   is NOT copied (per-fold, not assembled).
4. **inputs** -> ``<root>/hgi/<state>/input/{category,next}.parquet`` (the pipe's builders,
   ``OUTPUT_DIR=<root>``). Then, for ``folds``/``published``, the split is recomputed on the
   assembled root itself (what train.py will do) and must give the same per-fold mask sets; its
   partition hashes are recorded. ``--check-against DIR`` (an input dir, or the ``<engine>/<state>``
   dir above it) runs ``check_arm_inputs`` (rows / userid / next_category / placeid->category):
   exit 1 on a mismatch.

DGI-nbr (``--engine dgi``, default ``hgi``): the same four steps for the DGI baseline, whose
default node features are this very construction (mean neighbour one-hot, self excluded;
``research/embeddings/dgi/feature_modes.py`` has the 2-hop note). Builds run
``pipelines/embedding/dgi.pipe.py`` ``process_state`` with ``poi_features='nbr'``, the fold mask,
``nbr_mask_mode='exclude'``, ``seed=--seed`` and ``device='cpu'`` (seeded + CPU => 1 thread,
bit-reproducible); ``--boroughs-csv`` is passed as the pipe's ``cta_file`` (GEOID + geometry). Every
path above reads ``dgi/<state>`` instead of ``hgi/<state>``; the split is computed with
``EmbeddingEngine.DGI`` on a shadow ``dgi/<state>`` dir, and the table is ``<root>/dgi/<state>/``
(same columns as a canonical DGI table: placeid, category, 0..63). HGI behaviour, stamps and
provenance are unchanged by the option.

HGI-ctx (``--engine hgi --features-dir <root>/ctx/<state>/ctx_perfold``): the same four steps with
``poi_features='table'`` (``research/embeddings/hgi/table_features.py``): build k uses
``<features-dir>/fold{k}.parquet`` (placeid + ctx_0..ctx_{D-1}, written by ``scripts/jisa/ctx_build.py``,
already fold-aware: in table k the test POIs of fold k contribute no label) as
``poi_features_table``, ``hard_neg_prob=0`` (region similarity scrubbed; ``--hgi-set hard_neg_prob=x``
overrides and is recorded), no ``mask_placeids``. The masks are still computed: they drive the
assembly rule (row of a masked POI from the build of its fold) and are stamped. Refused (exit 3)
unless the features dir holds exactly ``--folds`` tables ``fold0..fold{n-1}.parquet`` with the same
placeid set and columns, and unless every build's provenance records that fold's table sha256 and
zero table rows outside the graph (the table's placeids must equal the graph's). If the features dir
also holds ``fold{k}_placeids.csv`` / ``fold{k}_static_val_placeids.csv``, each must equal mask k.
``--features-concat covisit`` gives x = [table | covisit skip-gram] (HGI-ctx+covisit). Mode name in
stamps/provenance: ``hgi_ctx`` (``hgi_ctx+covisit``). Cost = HGI-nbr (no POI2Vec, the GCN phase only).

HGI-ctx recipes (``--features-dir ... --hgi-recipe R``, R in ``feature_modes.HGI_RECIPES``):
``hgi_ctx_noedge`` (POI-level GCN with self-loops only), ``hgi_ctx_recon`` (+ feature reconstruction
lambda 1, 500 epochs), ``hgi_ctx_split_recon`` (Delaunay GCN on the label-free ctx columns only, the
category-share columns by an unpropagated skip, + reconstruction, 500 epochs). Each fold build gets
``hgi_recipe=R``; the mode name in stamps/provenance is R (``R+covisit``); verify refuses a build whose
``poi_features.json`` does not record recipe R with R's ``poi_edges`` / ``recon_lambda`` /
``feature_split``. Without ``--hgi-recipe`` nothing changes (mode ``hgi_ctx``, same specs and stamps).
``--hgi-set epoch=N`` overrides a recipe's epoch count (recorded); the architecture keys are reserved.

HGI-seq, the sequential-visit graph (``--engine hgi --users train --hgi-recipe hgi_seq|hgi_seq_recon``,
author 2026-10-23): build k = ``poi_features='covisit'`` (label-free skip-gram) with ``poi_edges=
'delaunay+transitions'`` (``research/embeddings/hgi/transition_edges.py``), and BOTH the co-visit pairs and the
transition edges come from the check-ins of fold k's training users only: the ``train_users`` of
``masks/split/split_manifest_fold{k}.json`` written by the masks worker's FoldCreator for ``--split-seed``
(``--users train``, default; users with no window in any fold are dropped, so fold k's static test places get
no edge at all), or every user of the check-ins (``$DATA_ROOT/checkins/<State>.parquet``, what the builds
read) except fold k's sequential test users ``val_users`` (``--users train+nowindow``, the rule of
``ctx_build.py --users train``). Needs ``--mask-source folds``.
Lists: ``<root>/users/fold{k}_train_users.csv`` (allowed) and ``fold{k}_test_users.csv``; their sha256/md5
and sizes are in each build's spec/stamp and in ``assembly.json``; verify refuses a build whose covisit
or transition record names another list, ``users_scope='all_users'``, or other recipe keys. No label is
read anywhere (no mask_placeids; the masks only drive the assembly). ``hgi_seq_recon`` adds the feature
reconstruction (lambda 1, 500 epochs). ``--hgi-set transitions_k=2`` etc. are recorded overrides.
**The assembled table is legitimate for the STATIC task only** (a training row of fold k comes from a
build that read fold k's test users' sequences); it carries ``static_only_warning`` in its
``poi_features.json`` and ``assembly.json``. Sequential tasks of fold k must read build k's own table
``builds/fold{k}/hgi/<state>/embeddings.parquet``, listed (sha256, users md5) in
``<root>/hgi/<state>/perfold_index.json``.

usage:
    hgi_nbr_build.py --state S --split-seed s --root /dados/poimtlnet/output_jisa_nbr/s<s> \\
        --seed 42 --parallel 5 [--engine hgi|dgi] [--mask-source folds|published|dir --mask-dir D] \\
        [--split-source DIR] [--check-against DIR] [--shapefile P] [--boroughs-csv P] [--dry-run]
        [--features-dir <root>/ctx/<state>/ctx_perfold [--features-concat covisit]
         [--hgi-recipe hgi_ctx_noedge|hgi_ctx_recon|hgi_ctx_split_recon]] [--region-table]
        [--users train|train+nowindow --hgi-recipe hgi_seq|hgi_seq_recon]

Region tables (``--region-table``, engine hgi only; OPT-IN, off = the script as before): after the
builds, ``scripts/jisa/hgi_region_table.py`` writes each fold build's per-place region table
``builds/fold{k}/hgi/<state>/region_embeddings_by_place.parquet`` (that build's region vectors and
place -> region map: its ``region_embeddings.parquet`` + ``temp/gowalla.pt``), and after the
assembly the root's ``<root>/hgi/<state>/region_embeddings_by_place.parquet``, each place's row from
the region table of its source build (``assembly_sources.csv``, the POI assembly's rule). The flag
is not part of a build's stamp (existing fold builds stay reusable); the tables are rewritten on
every run (seconds; byte-deterministic). Recorded under ``region_table`` in ``assembly.json``. The
``courb_hgir_*`` / ``courb_hgipr_*`` fusion presets then read the root's table (OUTPUT_DIR=<root>).

``--split-source`` defaults to ``--check-against``. Istanbul (and any state without a TIGER entry)
needs ``--shapefile`` (mahalle GeoPackage) or ``--boroughs-csv`` (copied into each fold's temp/),
and DATA_ROOT pointing at the filtered corpus (inherited from the environment).
``--dry-run`` computes the masks in a throw-away temp dir, prints the plan and writes nothing
under ``--root``.

Exit status: 0 = done; 1 = a build/input step failed or check-against/split-verify mismatched;
2 = bad arguments or a missing file; 3 = refused (mask overlap, provenance mismatch, leak check).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SELF = Path(__file__).resolve()

MASK_SOURCES = ("folds", "published", "dir")
MASK_FILE = "fold{k}_placeids.csv"
STAMP_FILE = "build_stamp.json"
INPUTS_STAMP = "inputs_stamp.json"
NBR_MASK_MODE = "exclude"
CROSS_REGION_WEIGHT = 0.7  # run_engine_v4.OVERRIDES["hgi"]
# run_engine_v4.SHAPEFILE: TIGER 2022 tracts per US state (configs.paths.Resources attribute).
SHAPEFILE = {"alabama": "TL_AL", "arizona": "TL_AZ", "florida": "TL_FL", "california": "TL_CA",
             "texas": "TL_TX"}
ENGINES = ("hgi", "dgi")
DGI_DEVICE = "cpu"  # DGI-nbr fold builds: CPU, so a seeded build is bit-reproducible
# DGI negative sample (= research/embeddings/dgi/model/DGIModule.CORRUPTIONS; JISA 2026-11-28). 'embeddings' is the
# historical build (rows of the encoder output permuted); 'features' is the DGI paper's corruption (rows of the node
# features permuted, same edges, same encoder). Recorded in every DGI fold spec, its poi_features.json and assembly.json.
DGI_CORRUPTIONS = ("embeddings", "features")
CODE_FILES = ("pipelines/embedding/hgi.pipe.py", "research/embeddings/hgi/hgi.py",
              "research/embeddings/hgi/nbr_features.py", "research/embeddings/hgi/feature_modes.py",
              "research/embeddings/hgi/preprocess.py", "research/embeddings/hgi/utils.py",
              "research/embeddings/hgi/model/HGIModule.py", "research/embeddings/hgi/model/POIEncoder.py",
              "research/embeddings/hgi/model/RegionEncoder.py",
              "research/embeddings/hgi/model/SetTransformer.py")
DGI_CODE_FILES = ("pipelines/embedding/dgi.pipe.py", "research/embeddings/dgi/dgi.py",
                  "research/embeddings/dgi/preprocess.py", "research/embeddings/dgi/feature_modes.py",
                  "research/embeddings/dgi/model/DGIModule.py", "research/embeddings/hgi/nbr_features.py",
                  "research/embeddings/hgi/utils.py")
CTX_MODE = "hgi_ctx"
TABLE_FILE = "fold{k}.parquet"
CTX_HARD_NEG_PROB = 0.0  # campaign value for label-free / fold-aware modes (region similarity scrubbed)
CTX_CODE_FILES = CODE_FILES + ("research/embeddings/hgi/table_features.py",
                               "research/embeddings/hgi/poi2vec_covisit.py")
# Config keys the HGI-ctx builds set themselves (an --hgi-set on them would silently undo the mode).
CTX_RESERVED_KEYS = ("poi_features", "poi_features_table", "poi_features_table_concat", "mask_placeids",
                     "nbr_mask_mode", "seed", "hgi_recipe", "poi_edges", "recon_lambda", "feature_split")
RECIPE_CODE_FILE = "src/data/inputs/ctx_features.py"  # column layout read by the ctx_split_recon1 split
CTX_RECIPE_NAMES = ("hgi_ctx_noedge", "hgi_ctx_recon", "hgi_ctx_split_recon")
SEQ_RECIPE_NAMES = ("hgi_seq", "hgi_seq_recon", "hgi_seq_nbr")  # Delaunay + transitions of fold k's training users,
# node features covisit (hgi_seq, hgi_seq_recon) or the fold-masked neighbour categories (hgi_seq_nbr, A4qb 2026-11-02)
SEQ_NBR_RECIPES = ("hgi_seq_nbr",)
HGI_RECIPE_NAMES = CTX_RECIPE_NAMES + SEQ_RECIPE_NAMES  # = feature_modes.HGI_RECIPES
SEQ_MODE = "hgi_seq"  # code_shas key
SEQ_CODE_FILES = CTX_CODE_FILES + ("research/embeddings/hgi/transition_edges.py",)
SEQ_RESERVED_KEYS = CTX_RESERVED_KEYS + ("covisit_users_csv", "transitions_users_csv")
USERS_DIR = "users"
# --users modes: 'train' = the manifest's train_users only (default: fold k's static test places, exclusive to
# its test users, get no transition and no co-visit pair at all); 'train+nowindow' = every check-in user minus
# fold k's val_users (also keeps the users with no window in any fold, never test users; ctx_v2's rule).
USERS_MODES = ("train", "train+nowindow")
TRAIN_USERS_FILE = "fold{k}_train_users.csv"
TEST_USERS_FILE = "fold{k}_test_users.csv"
PERFOLD_INDEX = "perfold_index.json"
STATIC_ONLY_WARNING = ("static-only: this assembled table mixes the per-fold builds (a training row of fold k comes "
                       "from a build that read fold k's test users' sequences); sequential tasks must read the "
                       "per-fold tables listed in perfold_index.json (builds/fold{k}/hgi/<state>/embeddings.parquet)")
FOLDS_API = ("data.folds.FoldCreator(task_type=TaskType.MTL, n_splits={n}, batch_size=2048, seed={s}, "
             "use_weighted_sampling=False, task_set=tasks.presets.get_preset('legacy_category_next'), "
             "split_seed={s}).create_folds('{state}', EmbeddingEngine.{eng}); "
             ".save_split_manifests(dir) -> fold{{k}}_static_val_placeids.csv")
PUBLISHED_API = ("data.folds.FoldCreator(task_type=TaskType.CATEGORY, n_splits={n}, batch_size=2048, "
                 "seed={s}, lazy_single_task=True).create_folds('{state}', EmbeddingEngine.{eng}) "
                 "(StratifiedKFold(shuffle=True, random_state={s}) over category.parquet rows); "
                 "mask k = category.parquet placeid[_fold_indices[CATEGORY][k].val_indices]")


class Refused(Exception):
    """A safety refusal (exit 3)."""


class Missing(Exception):
    """A missing file / bad argument (exit 2)."""


# --------------------------------------------------------------------------- small helpers

def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(path) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


def code_shas(engine: str = "hgi") -> dict:
    files = (DGI_CODE_FILES if engine == "dgi" else CTX_CODE_FILES if engine == CTX_MODE
             else SEQ_CODE_FILES if engine == SEQ_MODE else CODE_FILES)
    return {f: sha256_file(REPO / f) for f in files if (REPO / f).is_file()}


def state_name(state: str) -> str:
    """The pipe's state name ('Alabama'); dirs use state.lower()."""
    return state.lower().capitalize()


def _now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str) + "\n")
    os.replace(tmp, path)


def read_mask(path) -> list:
    """Placeids of one mask CSV (``placeid`` column, or the only column), as strings, file order."""
    import pandas as pd
    df = pd.read_csv(path, dtype=str)
    if "placeid" in df.columns:
        col = df["placeid"]
    elif df.shape[1] == 1:
        col = df.iloc[:, 0]
    else:
        raise Missing(f"{path}: need a 'placeid' column (got {list(df.columns)})")
    return col.dropna().astype(str).str.strip().tolist()


def mask_owner(mask_paths: dict) -> dict:
    """placeid (str) -> fold; refuses a placeid present in two masks (or twice in one)."""
    owner = {}
    for k in sorted(mask_paths):
        pids = read_mask(mask_paths[k])
        if len(set(pids)) != len(pids):
            raise Refused(f"mask fold {k} ({mask_paths[k]}) lists a placeid twice")
        for p in pids:
            if p in owner:
                raise Refused(f"placeid {p} is in the masks of folds {owner[p]} and {k}; each static-val "
                              f"POI must belong to exactly one fold")
            owner[p] = k
    return owner


def input_dir_of(path) -> Path:
    """An ``input`` dir, or the ``<engine>/<state>`` dir above it -> the input dir."""
    p = Path(path)
    return p if p.name == "input" else p / "input"


def _seq_candidates(input_dir: Path):
    return [input_dir.parent / "temp" / "sequences_next.parquet", input_dir / "temp" / "sequences_next.parquet"]


def parse_set(items) -> dict:
    out = {}
    for it in items or []:
        k, sep, v = it.partition("=")
        if not sep or not k:
            raise Missing(f"--hgi-set expects KEY=VALUE, got {it!r}")
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


# --------------------------------------------------------------------------- worker processes

def _src_paths():
    for p in (REPO / "src", REPO / "research", REPO):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))


def _check_output_dir(paths, spec):
    got, want = Path(paths.OUTPUT_DIR).resolve(), Path(spec["output_dir"]).resolve()
    if got != want:
        raise RuntimeError(f"OUTPUT_DIR mismatch: configs.paths has {got}, expected {want}")


def worker_masks(spec: dict) -> int:
    """Compute the per-fold masks with the repo's fold builder (OUTPUT_DIR = the split root)."""
    _src_paths()
    import numpy as np
    import pandas as pd
    import configs.paths as paths
    from configs.paths import EmbeddingEngine, IoPaths
    from data.folds import FoldCreator, TaskType
    from tracking.mtlcheck_export import partition_hash

    _check_output_dir(paths, spec)
    out = Path(spec["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    state, s, n = spec["state"].lower(), int(spec["split_seed"]), int(spec["n_folds"])
    eng = EmbeddingEngine(spec.get("engine", "hgi"))
    info = {"source": spec["source"], "state": state, "split_seed": s, "n_folds": n,
            "output_dir": str(paths.OUTPUT_DIR)}
    if spec["source"] == "folds":
        from tasks.presets import get_preset
        creator = FoldCreator(task_type=TaskType.MTL, n_splits=n, batch_size=2048, seed=s,
                              use_weighted_sampling=False, task_set=get_preset("legacy_category_next"),
                              split_seed=s)
        creator.create_folds(state, eng)
        split_dir = out / "split"
        creator.save_split_manifests(split_dir)
        cat_fis = creator._fold_indices[TaskType.CATEGORY]
        next_fis = creator._fold_indices[TaskType.NEXT]
        cat_pids = pd.read_parquet(IoPaths.get_category(state, eng), columns=["placeid"])["placeid"].to_numpy()
        for fi in cat_fis:
            k = int(fi.fold_idx)
            saved = split_dir / f"fold{k}_static_val_placeids.csv"
            computed = cat_pids[np.asarray(fi.val_indices)]
            if saved.is_file():  # the fold builder's own file (save_split_manifests)
                pids = read_mask(saved)
                if pids != [str(p) for p in computed]:
                    raise RuntimeError(f"fold {k}: save_split_manifests placeids differ from "
                                       f"category.parquet[val_indices]")
                info.setdefault("mask_origin", "save_split_manifests")
            else:
                pids = [str(p) for p in computed]
                info.setdefault("mask_origin", "category.parquet[_fold_indices[CATEGORY].val_indices]")
            pd.DataFrame({"placeid": pids}).to_csv(out / MASK_FILE.format(k=k), index=False)
        info["api"] = FOLDS_API.format(n=n, s=s, state=state, eng=eng.name)
        info["partition_hash_next"] = partition_hash([fi.val_indices for fi in next_fis])
        info["partition_hash_category"] = partition_hash([fi.val_indices for fi in cat_fis])
        digest = split_dir / "fold_set_digest.json"
        if digest.is_file():
            info["fold_set_digest"] = json.loads(digest.read_text()).get("fold_set_digest")
        info["n_val_next"] = [int(len(fi.val_indices)) for fi in next_fis]
    elif spec["source"] == "published":
        creator = FoldCreator(task_type=TaskType.CATEGORY, n_splits=n, batch_size=2048, seed=s,
                              lazy_single_task=True)
        creator.create_folds(state, eng)
        cat_fis = creator._fold_indices[TaskType.CATEGORY]
        cat_pids = pd.read_parquet(IoPaths.get_category(state, eng), columns=["placeid"])["placeid"].to_numpy()
        for fi in cat_fis:
            pids = [str(p) for p in cat_pids[np.asarray(fi.val_indices)]]
            pd.DataFrame({"placeid": pids}).to_csv(out / MASK_FILE.format(k=int(fi.fold_idx)), index=False)
        info["api"] = PUBLISHED_API.format(n=n, s=s, state=state, eng=eng.name)
        info["mask_origin"] = "category.parquet[_fold_indices[CATEGORY].val_indices]"
        info["partition_hash_category"] = partition_hash([fi.val_indices for fi in cat_fis])
    else:
        raise ValueError(f"worker_masks: unknown source {spec['source']!r}")
    info["n_val_category"] = [len(read_mask(out / MASK_FILE.format(k=k))) for k in range(n)]
    _write_json(out / "split_info.json", info)
    return 0


def worker_build(spec: dict) -> int:
    """One masked HGI-nbr / DGI-nbr build: process_state of the pipe, inputs step stubbed."""
    _src_paths()
    engine = spec.get("engine", "hgi")
    mspec = importlib.util.spec_from_file_location(f"{engine}_pipe_nbr_build",
                                                   REPO / "pipelines" / "embedding" / f"{engine}.pipe.py")
    mod = importlib.util.module_from_spec(mspec)
    mspec.loader.exec_module(mod)
    import configs.paths as paths
    _check_output_dir(paths, spec)
    name = spec["state_name"]
    if engine == "dgi":
        return _worker_build_dgi(spec, mod, paths, name)
    if spec.get("boroughs_csv"):
        dst = paths.IoPaths.HGI.get_boroughs_file(name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(spec["boroughs_csv"], dst)
    if spec.get("shapefile"):
        shapefile = Path(spec["shapefile"])
    elif spec.get("shapefile_resource"):
        shapefile = getattr(paths.Resources, spec["shapefile_resource"])
    else:
        shapefile = None
    if is_seq_spec(spec):
        # HGI-seq: label-free covisit + Delaunay + transitions, both from fold k's training users only.
        if spec.get("poi_features") == "nbr":   # hgi_seq_nbr: fold-masked neighbour categories; no covisit at all
            cfg = dict(shapefile=shapefile, cross_region_weight=CROSS_REGION_WEIGHT, poi_features="nbr",
                       mask_placeids=spec["mask"], nbr_mask_mode=NBR_MASK_MODE,
                       transitions_users_csv=spec["users_csv"], hgi_recipe=spec["hgi_recipe"], seed=spec["seed"])
        else:
            cfg = dict(shapefile=shapefile, cross_region_weight=CROSS_REGION_WEIGHT, poi_features="covisit",
                       covisit_users_csv=spec["users_csv"], transitions_users_csv=spec["users_csv"],
                       hgi_recipe=spec["hgi_recipe"], seed=spec["seed"])
    elif is_ctx_spec(spec):
        # HGI-ctx: the fold-k table is already fold-aware; no mask_placeids (the mask is for assembly).
        cfg = dict(shapefile=shapefile, cross_region_weight=CROSS_REGION_WEIGHT, poi_features="table",
                   poi_features_table=spec["table"], poi_features_table_concat=spec.get("table_concat"),
                   hard_neg_prob=CTX_HARD_NEG_PROB, seed=spec["seed"])
        if spec.get("hgi_recipe"):
            cfg["hgi_recipe"] = spec["hgi_recipe"]
    else:
        cfg = dict(shapefile=shapefile, cross_region_weight=CROSS_REGION_WEIGHT, poi_features="nbr",
                   mask_placeids=spec["mask"], nbr_mask_mode=NBR_MASK_MODE, seed=spec["seed"])
    cfg.update(spec.get("overrides") or {})
    mod.MAX_WORKERS = 1
    # Fold builds feed only the assembly; their inputs would be thrown away (and cost disk).
    mod.generate_category_input = lambda *a, **k: None
    mod.generate_next_input_from_poi = lambda *a, **k: None
    print(json.dumps({"state": name, "output_dir": str(paths.OUTPUT_DIR),
                      "state_cfg": {k: str(v) for k, v in cfg.items()}}, indent=1), flush=True)
    return 0 if mod.process_state(name, cfg) else 1


def _worker_build_dgi(spec: dict, mod, paths, name: str) -> int:
    """DGI-nbr fold build: the DGI pipe's process_state (nbr, fold mask, seed, CPU)."""
    if spec.get("shapefile"):
        shapefile = Path(spec["shapefile"])
    elif spec.get("shapefile_resource") and not spec.get("boroughs_csv"):
        shapefile = getattr(paths.Resources, spec["shapefile_resource"])
    else:
        shapefile = None
    cfg = dict(shapefile=shapefile, cta_file=spec.get("boroughs_csv"), poi_features="nbr",
               mask_placeids=spec["mask"], nbr_mask_mode=NBR_MASK_MODE, seed=spec["seed"],
               device=spec.get("device", DGI_DEVICE), corruption=spec.get("corruption", "embeddings"))
    cfg.update(spec.get("overrides") or {})
    mod.MAX_WORKERS = 1
    mod.generate_category_input = lambda *a, **k: None
    mod.generate_next_input_from_poi = lambda *a, **k: None
    print(json.dumps({"engine": "dgi", "state": name, "output_dir": str(paths.OUTPUT_DIR),
                      "state_cfg": {k: str(v) for k, v in cfg.items()}}, indent=1), flush=True)
    return 0 if mod.process_state(name, cfg) else 1


def worker_inputs(spec: dict) -> int:
    """The pipe's input step on the assembled root (OUTPUT_DIR = root)."""
    _src_paths()
    import configs.paths as paths
    from configs.paths import EmbeddingEngine
    from data.inputs.builders import generate_category_input, generate_next_input_from_poi
    _check_output_dir(paths, spec)
    eng = EmbeddingEngine(spec.get("engine", "hgi"))
    generate_category_input(spec["state_name"], eng)
    generate_next_input_from_poi(spec["state_name"], eng)
    return 0


WORKERS = {"masks": worker_masks, "build": worker_build, "inputs": worker_inputs}


# --------------------------------------------------------------------------- launching

def worker_cmd(python: str, name: str, spec_path: Path) -> list:
    return [python, "-u", str(SELF), "_worker", name, str(spec_path)]


def worker_env(output_dir: Path, extra=None) -> dict:
    env = dict(os.environ)
    env["OUTPUT_DIR"] = str(output_dir)  # read by configs.paths at import time
    pp = [str(REPO / "src"), str(REPO / "research"), str(REPO)]
    if env.get("PYTHONPATH"):
        pp.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp)
    env.update(extra or {})
    return env


def launch(name: str, spec: dict, spec_path: Path, log_path: Path, python: str):
    """Start one worker process (spec JSON + log file); returns the Popen."""
    _write_json(spec_path, spec)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "w")
    proc = subprocess.Popen(worker_cmd(python, name, spec_path), cwd=str(REPO),
                            env=worker_env(Path(spec["output_dir"])), stdout=log, stderr=subprocess.STDOUT)
    proc._log = log  # closed by wait_all
    return proc


def run_one(name, spec, spec_path, log_path, python) -> int:
    p = launch(name, spec, spec_path, log_path, python)
    rc = p.wait()
    p._log.close()
    return rc


def tail(path: Path, n=30) -> str:
    try:
        return "\n".join(Path(path).read_text(errors="replace").splitlines()[-n:])
    except OSError:
        return "(no log)"


# --------------------------------------------------------------------------- masks

def make_shadow(shadow_root: Path, state: str, split_input: Path, engine: str = "hgi") -> None:
    """``<shadow>/<engine>/<state>/{input,temp}`` with symlinks to the split source's files."""
    d = shadow_root / engine / state.lower()
    (d / "input").mkdir(parents=True, exist_ok=True)
    (d / "temp").mkdir(parents=True, exist_ok=True)
    for f in ("next.parquet", "category.parquet"):
        src = split_input / f
        if src.is_file():
            (d / "input" / f).symlink_to(src.resolve())
    for c in _seq_candidates(split_input):
        if c.is_file():
            (d / "temp" / "sequences_next.parquet").symlink_to(c.resolve())
            break


def compute_masks(args, out_dir: Path, work: Path) -> dict:
    """Run the masks worker against the split source; returns split_info (masks in out_dir)."""
    split_input = input_dir_of(args.split_source)
    need = ["category.parquet"] + (["next.parquet"] if args.mask_source == "folds" else [])
    for f in need:
        if not (split_input / f).is_file():
            raise Missing(f"--split-source: missing {split_input / f}")
    if args.mask_source == "folds" and not any(c.is_file() for c in _seq_candidates(split_input)):
        raise Missing(f"--split-source: no sequences_next.parquet next to {split_input}")
    shadow = work / "_split_src"
    if shadow.exists():
        shutil.rmtree(shadow)
    make_shadow(shadow, args.state, split_input, args.engine)
    spec = {"state": args.state, "split_seed": args.split_seed, "n_folds": args.folds,
            "source": args.mask_source, "out_dir": str(out_dir), "output_dir": str(shadow)}
    if args.engine != "hgi":
        spec["engine"] = args.engine
    rc = run_one("masks", spec, work / "masks_spec.json", work / "masks.log", args.python)
    shutil.rmtree(shadow, ignore_errors=True)
    if rc != 0:
        raise RuntimeError(f"masks worker failed (rc {rc}); log tail:\n{tail(work / 'masks.log')}")
    return json.loads((out_dir / "split_info.json").read_text())


def masks_from_dir(mask_dir: Path, n: int, out_dir: Path | None) -> dict:
    found = {}
    for k in range(n):
        for name in (MASK_FILE.format(k=k), f"fold{k}_static_val_placeids.csv"):
            if (mask_dir / name).is_file():
                found[k] = mask_dir / name
                break
        else:
            raise Missing(f"--mask-dir {mask_dir}: no fold{k}_placeids.csv / fold{k}_static_val_placeids.csv")
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        for k, p in found.items():
            import pandas as pd
            pd.DataFrame({"placeid": read_mask(p)}).to_csv(out_dir / MASK_FILE.format(k=k), index=False)
    return {"source": "dir", "mask_dir": str(mask_dir), "files": {k: str(p) for k, p in found.items()}}


def mask_record(mask_paths: dict) -> dict:
    return {str(k): {"path": str(p), "sha256": sha256_file(p), "md5": md5_file(p), "n": len(read_mask(p))}
            for k, p in sorted(mask_paths.items())}


# --------------------------------------------------------------------------- HGI-ctx tables

def ctx_label(concat, recipe=None) -> str:
    return (recipe or CTX_MODE) + (f"+{concat}" if concat else "")


def is_ctx_spec(spec: dict) -> bool:
    """HGI-ctx build spec (plain ``hgi_ctx`` or a recipe ``hgi_ctx_*``)."""
    return spec.get("mode") == CTX_MODE or (spec.get("hgi_recipe") is not None and not is_seq_spec(spec))


def is_seq_spec(spec: dict) -> bool:
    """HGI-seq build spec (recipe ``hgi_seq*``: covisit + transitions of fold k's training users)."""
    return spec.get("hgi_recipe") in SEQ_RECIPE_NAMES


# --------------------------------------------------------------------------- HGI-seq user lists

def checkins_file(state: str) -> Path:
    """The check-ins the builds read (``IoPaths.get_city``: ``$DATA_ROOT/checkins/<State>.parquet``)."""
    data_root = Path(os.environ.get("DATA_ROOT", REPO / "data"))
    return data_root / "checkins" / f"{state_name(state)}.parquet"


def _users_csv_bytes(users) -> bytes:
    import numpy as np
    import pandas as pd
    return pd.DataFrame({"userid": np.asarray(users, dtype=np.int64)}).to_csv(index=False).encode()


def user_lists(split_dir: Path, n: int, ck_path: Path, out_dir: Path, mode: str = "train") -> dict:
    """Fold k's allowed users from ``split_manifest_fold{k}.json``.

    ``mode='train'`` (default): the manifest's ``train_users`` only (users with no window in any fold are
    dropped, so fold k's static test places -- visited only by its test users and by no-window users -- get no
    edge). ``mode='train+nowindow'``: every check-in user minus fold k's ``val_users`` (keeps no-window users).

    Writes ``fold{k}_train_users.csv`` / ``fold{k}_test_users.csv`` (``userid``, ascending) into ``out_dir``
    (unchanged files keep their mtime) and returns the record. Refuses a manifest of another fold, a user in
    two folds' test sets, or a test user absent from the check-ins (split computed on another corpus).
    """
    import numpy as np
    import pandas as pd
    if mode not in USERS_MODES:
        raise Missing(f"user_lists: mode must be one of {USERS_MODES}, got {mode!r}")
    if not ck_path.is_file():
        raise Missing(f"check-ins {ck_path}: missing (DATA_ROOT?)")
    every = np.unique(pd.read_parquet(ck_path, columns=["userid"])["userid"].to_numpy(dtype=np.int64))
    out_dir.mkdir(parents=True, exist_ok=True)
    rec, seen = {}, {}
    for k in range(n):
        mp = Path(split_dir) / f"split_manifest_fold{k}.json"
        if not mp.is_file():
            raise Missing(f"{mp}: missing (the masks worker writes it with --mask-source folds)")
        m = json.loads(mp.read_text())
        if int(m.get("fold_idx", -1)) != k:
            raise Refused(f"{mp}: fold_idx {m.get('fold_idx')} != {k}")
        test = np.unique(np.asarray(m["val_users"], dtype=np.int64))
        mtrain = np.unique(np.asarray(m.get("train_users", []), dtype=np.int64))
        if np.intersect1d(test, mtrain).size:
            raise Refused(f"{mp}: a user is both a training and a test user of fold {k}")
        for u in test.tolist():
            if u in seen:
                raise Refused(f"user {u} is a test user of folds {seen[u]} and {k} (not a partition)")
            seen[u] = k
        absent = np.setdiff1d(test, every)
        if absent.size:
            raise Refused(f"fold {k}: {absent.size} test users absent from {ck_path} (e.g. {absent[:5].tolist()}); "
                          f"the split was computed on another corpus")
        if mode == "train":
            if not mtrain.size:
                raise Refused(f"{mp}: no train_users (needed by --users train)")
            missing = np.setdiff1d(mtrain, every)
            if missing.size:
                raise Refused(f"fold {k}: {missing.size} train users absent from {ck_path} (e.g. "
                              f"{missing[:5].tolist()}); the split was computed on another corpus")
            allowed = mtrain
        else:
            allowed = np.setdiff1d(every, test)
        files = {}
        for role, users in (("train", allowed), ("test", test)):
            f = out_dir / (TRAIN_USERS_FILE if role == "train" else TEST_USERS_FILE).format(k=k)
            b = _users_csv_bytes(users)
            if not (f.is_file() and f.read_bytes() == b):
                tmp = f.with_suffix(".csv.tmp")
                tmp.write_bytes(b)
                os.replace(tmp, f)
            files[role] = f
        rec[str(k)] = {"train_users_csv": str(files["train"]), "train_users_sha256": sha256_file(files["train"]),
                       "train_users_md5": md5_file(files["train"]), "n_train_users": int(len(allowed)),
                       "test_users_csv": str(files["test"]), "test_users_sha256": sha256_file(files["test"]),
                       "test_users_md5": md5_file(files["test"]), "n_test_users": int(len(test)),
                       "n_manifest_train_users": int(len(mtrain)),
                       "n_users_nowindow_kept": int(len(np.setdiff1d(allowed, mtrain))),
                       "n_users_nowindow_dropped": int(len(np.setdiff1d(np.setdiff1d(every, test), allowed))),
                       "manifest": str(mp), "manifest_sha256": sha256_file(mp),
                       "fold_set_digest": m.get("fold_set_digest")}
    return {"mode": mode,
            "rule": ("allowed users of fold k = the manifest's train_users of fold k (users with no window in any "
                     "fold dropped)" if mode == "train" else
                     "allowed users of fold k = every check-in user minus fold k's val_users (sequential test "
                     "users); users with no window in any fold are kept (never test users)"),
            "checkins": str(ck_path), "n_users_in_checkins": int(len(every)), "folds": rec}


def recipe_definition(recipe: str) -> dict:
    sys.path.insert(0, str(REPO / "research"))
    sys.path.insert(0, str(REPO / "src"))
    from embeddings.hgi.feature_modes import HGI_RECIPES
    return dict(HGI_RECIPES[recipe])


def ctx_tables(features_dir, n: int) -> dict:
    """Validate the per-fold feature tables; returns {k: record}. Refuses a fold count != n, a missing
    fold, or tables that disagree on the placeid set / feature columns."""
    import pandas as pd
    import pyarrow.parquet as pq

    d = Path(features_dir)
    if not d.is_dir():
        raise Missing(f"--features-dir {d}: not a directory")
    found = sorted(p.name for p in d.glob("fold*.parquet"))
    want = [TABLE_FILE.format(k=k) for k in range(n)]
    if sorted(found) != sorted(want):
        raise Refused(f"--features-dir {d}: expected exactly {want} ({n} folds), found {found}")
    recs, ref_pids, ref_cols = {}, None, None
    for k in range(n):
        p = d / TABLE_FILE.format(k=k)
        names = list(pq.read_schema(p).names)
        names = [c for c in names if not c.startswith("__index_level_")]
        if "placeid" not in names:
            raise Refused(f"{p}: no placeid column")
        cols = [c for c in names if c != "placeid"]
        bad = [c for c in cols if any(w in c.lower() for w in ("category", "fclass", "spot"))]
        if not cols or bad:
            raise Refused(f"{p}: feature columns {cols[:5]}... (label-named: {bad})")
        pids = pd.read_parquet(p, columns=["placeid"])["placeid"]
        if pd.api.types.is_float_dtype(pids):
            raise Refused(f"{p}: float placeid column")
        pset = set(pids.astype(str))
        if len(pset) != len(pids):
            raise Refused(f"{p}: duplicate placeids")
        if ref_pids is None:
            ref_pids, ref_cols = pset, cols
        elif pset != ref_pids:
            raise Refused(f"table fold {k}: placeid set differs from fold 0 "
                          f"({len(pset ^ ref_pids)} placeids in one but not the other)")
        elif cols != ref_cols:
            raise Refused(f"table fold {k}: feature columns differ from fold 0")
        recs[k] = {"path": str(p), "sha256": sha256_file(p), "md5": md5_file(p), "n_rows": int(len(pids)),
                   "D": len(cols), "columns_first_last": [cols[0], cols[-1]]}
    return recs


def check_table_masks(features_dir, mask_paths: dict) -> dict:
    """If the features dir carries its own per-fold placeid lists, each must equal mask k."""
    d = Path(features_dir)
    out = {}
    for k, mp in sorted(mask_paths.items()):
        side = next((d / f for f in (MASK_FILE.format(k=k), f"fold{k}_static_val_placeids.csv")
                     if (d / f).is_file()), None)
        if side is None:
            out[str(k)] = "absent"
            continue
        if set(read_mask(side)) != set(read_mask(mp)):
            raise Refused(f"table fold {k}: its placeid list {side} differs from mask fold {k} {mp} "
                          f"(the table was built for another split)")
        out[str(k)] = f"equal ({side.name})"
    return out


# --------------------------------------------------------------------------- builds

def fold_dir(root: Path, k: int) -> Path:
    return root / "builds" / f"fold{k}"


def build_spec(args, root: Path, k: int, mask_path: Path) -> dict:
    """The provenance a fold build must match to be reused (also the worker's spec)."""
    st = args.state.lower()
    if args.engine == "dgi":
        return {"engine": "dgi", "state": st, "state_name": state_name(st), "fold": k, "mode": "nbr",
                "nbr_mask_mode": NBR_MASK_MODE, "mask": str(mask_path), "mask_sha256": sha256_file(mask_path),
                "seed": args.seed, "overrides": args.hgi_set, "device": DGI_DEVICE,
                "corruption": args.dgi_corruption,
                "shapefile": str(args.shapefile) if args.shapefile else None,
                "shapefile_resource": None if (args.shapefile or args.boroughs_csv) else SHAPEFILE.get(st),
                "boroughs_csv": str(args.boroughs_csv) if args.boroughs_csv else None,
                "boroughs_sha256": sha256_file(args.boroughs_csv) if args.boroughs_csv else None,
                "code_sha256": code_shas("dgi"), "output_dir": str(fold_dir(root, k))}
    if getattr(args, "users", None) in USERS_MODES:
        recipe = args.hgi_recipe
        ur = (getattr(args, "_users_rec", None) or {}).get("folds", {}).get(str(k), {})
        users = Path(ur["train_users_csv"]) if ur else root / USERS_DIR / TRAIN_USERS_FILE.format(k=k)
        ck = checkins_file(st)
        return {"state": st, "state_name": state_name(st), "fold": k, "mode": recipe, "hgi_recipe": recipe,
                "users_mode": args.users,
                "recipe_definition": recipe_definition(recipe),
                "poi_features": "nbr" if recipe in SEQ_NBR_RECIPES else "covisit",
                **({"nbr_mask_mode": NBR_MASK_MODE} if recipe in SEQ_NBR_RECIPES else {}),
                "users_csv": str(users), "users_sha256": sha256_file(users) if users.is_file() else None,
                "users_md5": md5_file(users) if users.is_file() else None,
                "n_users": ur.get("n_train_users"), "test_users_sha256": ur.get("test_users_sha256"),
                "checkins": str(ck), "checkins_sha256": getattr(args, "_checkins_sha256", None),
                "hard_neg_prob": 0.0,
                "mask": str(mask_path), "mask_sha256": sha256_file(mask_path),
                "seed": args.seed, "overrides": args.hgi_set,
                "shapefile": str(args.shapefile) if args.shapefile else None,
                "shapefile_resource": None if (args.shapefile or args.boroughs_csv) else SHAPEFILE.get(st),
                "boroughs_csv": str(args.boroughs_csv) if args.boroughs_csv else None,
                "boroughs_sha256": sha256_file(args.boroughs_csv) if args.boroughs_csv else None,
                "cross_region_weight": CROSS_REGION_WEIGHT, "code_sha256": code_shas(SEQ_MODE),
                "output_dir": str(fold_dir(root, k))}
    if getattr(args, "features_dir", None) is not None:
        table = Path(args.features_dir) / TABLE_FILE.format(k=k)
        recipe = getattr(args, "hgi_recipe", None)
        extra = {"hgi_recipe": recipe, "recipe_definition": recipe_definition(recipe)} if recipe else {}
        return {"state": st, "state_name": state_name(st), "fold": k, "mode": recipe or CTX_MODE, **extra,
                "poi_features": "table", "table": str(table),
                "table_sha256": sha256_file(table) if table.is_file() else None,
                "table_concat": args.features_concat,
                "hard_neg_prob": (args.hgi_set or {}).get("hard_neg_prob", CTX_HARD_NEG_PROB),
                "mask": str(mask_path), "mask_sha256": sha256_file(mask_path),
                "seed": args.seed, "overrides": args.hgi_set,
                "shapefile": str(args.shapefile) if args.shapefile else None,
                "shapefile_resource": None if (args.shapefile or args.boroughs_csv) else SHAPEFILE.get(st),
                "boroughs_csv": str(args.boroughs_csv) if args.boroughs_csv else None,
                "boroughs_sha256": sha256_file(args.boroughs_csv) if args.boroughs_csv else None,
                "cross_region_weight": CROSS_REGION_WEIGHT,
                "code_sha256": {**code_shas(CTX_MODE), **({RECIPE_CODE_FILE: sha256_file(REPO / RECIPE_CODE_FILE)}
                                                          if recipe else {})},
                "output_dir": str(fold_dir(root, k))}
    return {"state": st, "state_name": state_name(st), "fold": k, "mode": "nbr",
            "nbr_mask_mode": NBR_MASK_MODE, "mask": str(mask_path), "mask_sha256": sha256_file(mask_path),
            "seed": args.seed, "overrides": args.hgi_set,
            "shapefile": str(args.shapefile) if args.shapefile else None,
            "shapefile_resource": None if (args.shapefile or args.boroughs_csv) else SHAPEFILE.get(st),
            "boroughs_csv": str(args.boroughs_csv) if args.boroughs_csv else None,
            "boroughs_sha256": sha256_file(args.boroughs_csv) if args.boroughs_csv else None,
            "cross_region_weight": CROSS_REGION_WEIGHT, "code_sha256": code_shas(),
            "output_dir": str(fold_dir(root, k))}


def _spec_key(spec: dict) -> dict:
    """Fields compared for reuse (paths of the mask/boroughs are not, their sha256 are)."""
    return {k: v for k, v in spec.items() if k not in ("mask", "boroughs_csv", "output_dir", "table", "users_csv",
                                                       "checkins")}


def build_status(root: Path, k: int, spec: dict) -> tuple:
    """('done', why) | ('stale', why) | ('missing', why)."""
    d = fold_dir(root, k)
    stamp_p = d / STAMP_FILE
    emb = d / spec.get("engine", "hgi") / spec["state"] / "embeddings.parquet"
    if not stamp_p.is_file():
        return ("stale", "no build_stamp.json (incomplete build)") if d.exists() else ("missing", "")
    stamp = json.loads(stamp_p.read_text())
    if _spec_key(stamp.get("spec", {})) != _spec_key(spec):
        diff = sorted(k2 for k2 in set(_spec_key(spec)) | set(_spec_key(stamp.get("spec", {})))
                      if _spec_key(spec).get(k2) != _spec_key(stamp.get("spec", {})).get(k2))
        return "stale", f"provenance differs on {diff}"
    if not emb.is_file() or sha256_file(emb) != stamp.get("embeddings_sha256"):
        return "stale", "embeddings.parquet missing or changed since the stamp"
    return "done", f"stamp {stamp.get('finished')}"


def verify_build(root: Path, k: int, spec: dict) -> dict:
    """The build's own provenance must name this fold's mask (md5) and the seed; returns the stamp."""
    d = fold_dir(root, k) / spec.get("engine", "hgi") / spec["state"]
    pf = d / "poi_features.json"
    emb = d / "embeddings.parquet"
    if not pf.is_file() or not emb.is_file():
        raise Refused(f"fold {k}: build finished without {pf.name} / {emb.name}")
    rec = json.loads(pf.read_text())
    fm, cfg = rec.get("feature_meta", {}), rec.get("config", {})
    if is_seq_spec(spec):
        return _verify_build_seq(k, spec, rec, emb, pf)
    if is_ctx_spec(spec):
        return _verify_build_ctx(k, spec, rec, emb, pf)
    mask_md5 = md5_file(spec["mask"])
    problems = []
    if rec.get("mode") != "nbr":
        problems.append(f"mode {rec.get('mode')!r}")
    if fm.get("mask_md5") != mask_md5:
        problems.append(f"mask_md5 {fm.get('mask_md5')} != {mask_md5}")
    if cfg.get("seed") != spec["seed"]:
        problems.append(f"seed {cfg.get('seed')} != {spec['seed']}")
    if fm.get("mask_mode") != NBR_MASK_MODE:
        problems.append(f"mask_mode {fm.get('mask_mode')}")
    if spec.get("engine") == "dgi" and rec.get("corruption", "embeddings") != spec.get("corruption", "embeddings"):
        problems.append(f"corruption {rec.get('corruption', 'embeddings')!r} != {spec.get('corruption', 'embeddings')!r}")
    if problems:
        raise Refused(f"fold {k}: poi_features.json provenance mismatch: {problems}")
    return {"spec": spec, "embeddings_sha256": sha256_file(emb), "poi_features_md5": md5_file(pf),
            "n_masked": fm.get("n_masked"), "n_mask_unmatched": fm.get("n_mask_unmatched"),
            "finished": _now()}


def _verify_build_ctx(k: int, spec: dict, rec: dict, emb: Path, pf: Path) -> dict:
    """HGI-ctx build: its provenance must name fold k's table (sha256), the seed, the concat, and a
    table whose placeids equal the graph's (no missing row -- refused in the build -- and no extra)."""
    import pandas as pd
    fm, cfg = rec.get("feature_meta", {}), rec.get("config", {})
    problems = []
    if rec.get("mode") != "table":
        problems.append(f"mode {rec.get('mode')!r}")
    if fm.get("table_sha256") != sha256_file(spec["table"]) or fm.get("table_sha256") != spec["table_sha256"]:
        problems.append(f"table_sha256 {fm.get('table_sha256')} != fold {k} table {spec['table_sha256']}")
    if cfg.get("seed") != spec["seed"]:
        problems.append(f"seed {cfg.get('seed')} != {spec['seed']}")
    if fm.get("concat") != spec.get("table_concat"):
        problems.append(f"concat {fm.get('concat')} != {spec.get('table_concat')}")
    if cfg.get("hard_neg_prob") != spec.get("hard_neg_prob"):
        problems.append(f"hard_neg_prob {cfg.get('hard_neg_prob')} != {spec.get('hard_neg_prob')}")
    if fm.get("n_missing") != 0 or fm.get("n_table_extra") != 0:
        problems.append(f"table placeids != graph placeids (missing {fm.get('n_missing')}, "
                        f"extra {fm.get('n_table_extra')})")
    recipe = spec.get("hgi_recipe")
    if rec.get("hgi_recipe") != recipe:
        problems.append(f"hgi_recipe {rec.get('hgi_recipe')!r} != {recipe!r}")
    if recipe is not None:
        arch = rec.get("hgi_arch") or {}
        for key in ("poi_edges", "recon_lambda", "feature_split"):
            want = spec["recipe_definition"].get(key, {"poi_edges": "delaunay", "recon_lambda": 0.0}.get(key))
            if arch.get(key) != want:
                problems.append(f"hgi_arch.{key} {arch.get(key)!r} != recipe {recipe} {want!r}")
        want_epoch = (spec.get("overrides") or {}).get("epoch", spec["recipe_definition"].get("epoch"))
        if want_epoch is not None and arch.get("epoch") != want_epoch:
            problems.append(f"hgi_arch.epoch {arch.get('epoch')} != {want_epoch}")
    if problems:
        raise Refused(f"fold {k}: poi_features.json provenance mismatch: {problems}")
    graph = set(pd.read_parquet(emb, columns=["placeid"])["placeid"].astype(str))
    mask = set(read_mask(spec["mask"]))
    return {"spec": spec, "embeddings_sha256": sha256_file(emb), "poi_features_md5": md5_file(pf),
            "n_masked": len(mask & graph), "n_mask_unmatched": len(mask - graph),
            "D": fm.get("D"), "finished": _now()}


def _verify_build_seq(k: int, spec: dict, rec: dict, emb: Path, pf: Path) -> dict:
    """HGI-seq build: covisit mode, recipe keys, and BOTH the covisit pairs and the transition edges from
    fold k's allowed-user list (md5), never ``all_users``."""
    import pandas as pd
    fm, cfg = rec.get("feature_meta", {}), rec.get("config", {})
    arch = rec.get("hgi_arch") or {}
    recipe = spec["hgi_recipe"]
    problems = []
    want_mode = spec.get("poi_features", "covisit")
    if rec.get("mode") != want_mode:
        problems.append(f"mode {rec.get('mode')!r} != {want_mode!r}")
    if rec.get("hgi_recipe") != recipe:
        problems.append(f"hgi_recipe {rec.get('hgi_recipe')!r} != {recipe!r}")
    if cfg.get("seed") != spec["seed"]:
        problems.append(f"seed {cfg.get('seed')} != {spec['seed']}")
    if cfg.get("hard_neg_prob") != 0.0:
        problems.append(f"hard_neg_prob {cfg.get('hard_neg_prob')}")
    want_md5 = md5_file(spec["users_csv"])
    if want_md5 != spec.get("users_md5"):
        problems.append(f"users list {spec['users_csv']} changed since the spec")
    if want_mode == "nbr":   # guard (b): the build masked exactly fold k's static-test POIs, in the campaign's mask mode
        if fm.get("mask_md5") != md5_file(spec["mask"]):
            problems.append(f"nbr mask_md5 {fm.get('mask_md5')} != fold {k} mask {md5_file(spec['mask'])}")
        if fm.get("mask_mode") != NBR_MASK_MODE:
            problems.append(f"nbr mask_mode {fm.get('mask_mode')!r} != {NBR_MASK_MODE!r}")
    else:
        cu = fm.get("covisit_users") or {}
        if cu.get("users_scope") != "allowed_list" or cu.get("users_csv_md5") != want_md5:
            problems.append(f"covisit users {cu.get('users_scope')} md5 {cu.get('users_csv_md5')} != fold {k} {want_md5}")
    tm = arch.get("transition_meta") or {}
    if tm.get("users_scope") != "allowed_list" or tm.get("users_csv_md5") != want_md5:
        problems.append(f"transition users {tm.get('users_scope')} md5 {tm.get('users_csv_md5')} != fold {k} {want_md5}")
    if (tm.get("checkins_file") and spec.get("checkins")
            and Path(tm["checkins_file"]).resolve() != Path(spec["checkins"]).resolve()):
        problems.append(f"transitions read {tm.get('checkins_file')}, not {spec['checkins']}")
    for key in ("poi_edges", "recon_lambda", "feature_split"):
        want = spec["recipe_definition"].get(key, {"poi_edges": "delaunay", "recon_lambda": 0.0}.get(key))
        if arch.get(key) != want:
            problems.append(f"hgi_arch.{key} {arch.get(key)!r} != recipe {recipe} {want!r}")
    want_epoch = (spec.get("overrides") or {}).get("epoch", spec["recipe_definition"].get("epoch"))
    if want_epoch is not None and arch.get("epoch") != want_epoch:
        problems.append(f"hgi_arch.epoch {arch.get('epoch')} != {want_epoch}")
    tr = arch.get("transitions") or {}
    for key, val in (spec.get("overrides") or {}).items():
        if key.startswith("transitions_") and tr.get(key) != val:
            problems.append(f"hgi_arch.transitions.{key} {tr.get(key)!r} != override {val!r}")
    if problems:
        raise Refused(f"fold {k}: poi_features.json provenance mismatch: {problems}")
    graph = set(pd.read_parquet(emb, columns=["placeid"])["placeid"].astype(str))
    mask = set(read_mask(spec["mask"]))
    return {"spec": spec, "embeddings_sha256": sha256_file(emb), "poi_features_md5": md5_file(pf),
            "n_masked": len(mask & graph), "n_mask_unmatched": len(mask - graph),
            "users_md5": want_md5, "n_transition_edges": tm.get("n_edges"),
            "n_delaunay_edges": tm.get("n_delaunay_edges"), "finished": _now()}


def run_builds(args, root: Path, specs: dict) -> dict:
    """Launch the not-done folds, at most --parallel at a time; returns {k: stamp}."""
    todo, stamps = [], {}
    for k, spec in sorted(specs.items()):
        status, why = build_status(root, k, spec)
        if status == "done":
            print(f"[build] fold {k}: SKIP (done; {why})", flush=True)
            stamps[k] = json.loads((fold_dir(root, k) / STAMP_FILE).read_text())
            continue
        if status == "stale":
            print(f"[build] fold {k}: STALE ({why}) -> deleting {fold_dir(root, k)} and rebuilding", flush=True)
            shutil.rmtree(fold_dir(root, k))
        todo.append(k)
    running, failed = {}, []
    logs = root / "logs"
    while todo or running:
        while todo and len(running) < max(1, args.parallel):
            k = todo.pop(0)
            d = fold_dir(root, k)
            d.mkdir(parents=True, exist_ok=True)
            print(f"[build] fold {k}: START (OUTPUT_DIR={d})", flush=True)
            running[k] = (launch("build", specs[k], d / "build_spec.json", logs / f"build_fold{k}.log",
                                 args.python), time.time())
        time.sleep(0.2)
        for k in list(running):
            p, t0 = running[k]
            rc = p.poll()
            if rc is None:
                continue
            p._log.close()
            del running[k]
            if rc != 0:
                print(f"[build] fold {k}: FAILED rc {rc} ({time.time() - t0:.0f}s); log tail:\n"
                      f"{tail(logs / f'build_fold{k}.log')}", flush=True)
                failed.append(k)
                continue
            stamp = verify_build(root, k, specs[k])
            stamp["seconds"] = round(time.time() - t0, 1)
            _write_json(fold_dir(root, k) / STAMP_FILE, stamp)
            stamps[k] = stamp
            print(f"[build] fold {k}: OK ({stamp['seconds']}s, masked {stamp['n_masked']})", flush=True)
    if failed:
        raise RuntimeError(f"fold build(s) failed: {failed}")
    return stamps


# --------------------------------------------------------------------------- assembly

def assemble(state: str, build_dirs: dict, mask_paths: dict, out_state_dir: Path, *,
             tables: dict | None = None, users: dict | None = None) -> dict:
    """Assemble the per-POI table; returns the provenance dict (also writes the files).

    ``build_dirs[k]`` = the ``hgi/<state>`` dir of fold k's build; ``mask_paths[k]`` its mask CSV.
    ``tables[k]`` (HGI-ctx only) = fold k's feature table: each build must record that table's sha256
    instead of a mask file (the masks then only decide which build each row comes from).
    ``users[k]`` (HGI-seq only) = fold k's allowed-user CSV: each build must record that list's md5 for
    both the covisit pairs and the transition edges; the result is static-only (``static_only_warning``).
    """
    import numpy as np
    import pandas as pd

    folds = sorted(build_dirs)
    if sorted(mask_paths) != folds or 0 not in folds:
        raise Refused(f"assembly needs one build and one mask per fold incl. 0 (builds {folds}, "
                      f"masks {sorted(mask_paths)})")
    owner = mask_owner(mask_paths)  # refuses overlaps
    frames = {k: pd.read_parquet(build_dirs[k] / "embeddings.parquet") for k in folds}
    ref = frames[0]
    vec_cols = [c for c in ref.columns if str(c).isdigit()]
    if not vec_cols or "placeid" not in ref.columns:
        raise Refused("build 0 embeddings.parquet: no placeid / vector columns")
    ref_pid = ref["placeid"].astype(str).to_numpy()
    for k in folds[1:]:
        f = frames[k]
        if list(f.columns) != list(ref.columns) or list(f.dtypes) != list(ref.dtypes):
            raise Refused(f"build {k}: columns/dtypes differ from build 0")
        if not np.array_equal(f["placeid"].astype(str).to_numpy(), ref_pid):
            raise Refused(f"build {k}: placeid sequence differs from build 0 (not the same graph)")
        if "category" in ref.columns and not np.array_equal(f["category"].to_numpy(), ref["category"].to_numpy()):
            raise Refused(f"build {k}: category column differs from build 0")
    if len(set(ref_pid)) != len(ref_pid):
        raise Refused("build 0: duplicate placeids")

    source = np.array([owner.get(p, 0) for p in ref_pid], dtype=np.int64)
    in_mask = np.array([p in owner for p in ref_pid], dtype=bool)

    # Structural leak check, on each source build's OWN record of the mask it used (md5-verified).
    used = {}
    if tables is not None:
        if sorted(tables) != folds:
            raise Refused(f"assembly needs one table per fold (tables {sorted(tables)}, builds {folds})")
        for k in folds:
            rec = json.loads((build_dirs[k] / "poi_features.json").read_text())
            got = rec.get("feature_meta", {}).get("table_sha256")
            if rec.get("mode") != "table" or got != sha256_file(tables[k]):
                raise Refused(f"build {k} was not built from fold {k}'s table {tables[k]} "
                              f"(mode {rec.get('mode')!r}, table_sha256 {got})")
            # A masked POI of fold k is read from build k, i.e. from the table where its label is masked.
            used[k] = set(read_mask(mask_paths[k]))
    if users is not None:
        if sorted(users) != folds:
            raise Refused(f"assembly needs one user list per fold (lists {sorted(users)}, builds {folds})")
        for k in folds:
            rec = json.loads((build_dirs[k] / "poi_features.json").read_text())
            want = md5_file(users[k])
            cu = (rec.get("feature_meta", {}).get("covisit_users") or {}).get("users_csv_md5")
            tu = ((rec.get("hgi_arch") or {}).get("transition_meta") or {}).get("users_csv_md5")
            if rec.get("mode") == "nbr" and rec.get("hgi_recipe") in SEQ_NBR_RECIPES:   # hgi_seq_nbr: no covisit users
                cu = (rec.get("feature_meta", {}).get("mask_md5") == md5_file(mask_paths[k])) and want
            if rec.get("mode") not in ("covisit", "nbr") or cu != want or tu != want:
                raise Refused(f"build {k} was not built from fold {k}'s user list {users[k]} "
                              f"(mode {rec.get('mode')!r}, covisit md5 {cu}, transitions md5 {tu})")
            used[k] = set(read_mask(mask_paths[k]))
    for k in (folds if tables is None and users is None else []):
        rec = json.loads((build_dirs[k] / "poi_features.json").read_text())
        fm = rec.get("feature_meta", {})
        mf = fm.get("mask_file")
        if not mf or not Path(mf).is_file() or md5_file(mf) != fm.get("mask_md5"):
            raise Refused(f"build {k}: its recorded mask file {mf} is missing or changed")
        if md5_file(mf) != md5_file(mask_paths[k]):
            raise Refused(f"build {k} was masked with {mf}, not with fold {k}'s mask {mask_paths[k]}")
        used[k] = set(read_mask(mf))
    leaks = [p for p, k, m in zip(ref_pid, source, in_mask) if m and p not in used[int(k)]]
    if leaks:
        raise Refused(f"{len(leaks)} masked POI(s) would come from a build where they were unmasked, "
                      f"e.g. {leaks[:5]}")

    out = ref.copy()
    for c in vec_cols:
        col = ref[c].to_numpy().copy()
        for k in folds[1:]:
            sel = source == k
            col[sel] = frames[k][c].to_numpy()[sel]
        out[c] = col
    assert list(out.dtypes) == list(ref.dtypes)

    out_state_dir.mkdir(parents=True, exist_ok=True)
    emb_path = out_state_dir / "embeddings.parquet"
    tmp = emb_path.with_suffix(".parquet.tmp")
    out.to_parquet(tmp, index=False)
    os.replace(tmp, emb_path)
    pd.DataFrame({"placeid": ref["placeid"], "source_fold": source, "masked_in_source": in_mask}).to_csv(
        out_state_dir / "assembly_sources.csv", index=False)

    # Build 0's provenance + per-fold records; temp graph/region files from build 0.
    pf0 = json.loads((build_dirs[0] / "poi_features.json").read_text())
    pf0["assembly"] = ("this record is build 0's (fold-0 mask); the table is assembled from the per-fold "
                       "builds, see assembly.json and poi_features_fold{k}.json")
    if users is not None:
        pf0["static_only_warning"] = STATIC_ONLY_WARNING
    _write_json(out_state_dir / "poi_features.json", pf0)
    for k in folds:
        shutil.copyfile(build_dirs[k] / "poi_features.json", out_state_dir / f"poi_features_fold{k}.json")
    temp_src, temp_dst = build_dirs[0] / "temp", out_state_dir / "temp"
    copied = []
    if temp_src.is_dir():
        temp_dst.mkdir(parents=True, exist_ok=True)
        for f in sorted(temp_src.iterdir()):
            if f.is_file() and f.suffix in (".csv", ".json"):
                shutil.copyfile(f, temp_dst / f.name)
                copied.append(f.name)

    n_unmatched = {k: int(len(set(read_mask(mask_paths[k])) - set(ref_pid))) for k in folds}
    return {
        "n_rows": int(len(out)), "columns": [str(c) for c in out.columns],
        "dtypes": [str(t) for t in out.dtypes],
        "source_fold_counts": {str(k): int((source == k).sum()) for k in folds},
        "masked_rows_per_fold": {str(k): int(((source == k) & in_mask).sum()) for k in folds},
        "unmasked_rows_from_build0": int((~in_mask).sum()),
        "mask_placeids_not_in_table": {str(k): v for k, v in n_unmatched.items()},
        "leak_check": ("passed: every masked POI's row comes from a build whose recorded mask contains it"
                       if tables is None and users is None else
                       "passed: every masked POI's row comes from the build of its fold, whose recorded "
                       "table sha256 is that fold's (fold-aware) table" if users is None else
                       "passed: every masked POI's row comes from the build of its fold, whose covisit pairs and "
                       "transition edges are recorded from that fold's training-user list"),
        **({"static_only_warning": STATIC_ONLY_WARNING} if users is not None else {}),
        "embeddings_sha256": sha256_file(emb_path), "embeddings_md5": md5_file(emb_path),
        "temp_copied_from_build0": copied,
    }


# --------------------------------------------------------------------------- region tables

def _region_mod():
    import importlib.util as _u
    spec = _u.spec_from_file_location("hgi_region_table", REPO / "scripts" / "jisa" / "hgi_region_table.py")
    mod = _u.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def region_tables(build_dirs: dict, out_state_dir: Path) -> dict:
    """``--region-table``: the per-place region table of every fold build, then the assembled root's
    (row of each place from its source build, ``assembly_sources.csv``). Returns the provenance."""
    mod = _region_mod()
    folds, rec = {}, {}
    try:
        for k in sorted(build_dirs):
            m = mod.build_region_table(build_dirs[k])
            folds[k] = Path(m["output"]["path"])
            rec[str(k)] = {"path": m["output"]["path"], "md5": m["output"]["md5"],
                           "sha256": m["output"]["sha256"], "n_regions": m["n_regions"]}
        root = mod.compose_region_table(folds, out_state_dir / mod.SOURCES_FILE, out_state_dir)
    except mod.Missing as e:
        raise Missing(f"region table: {e}") from None
    except mod.Refused as e:
        raise Refused(f"region table: {e}") from None
    return {"folds": rec, "root": {"path": root["output"]["path"], "md5": root["output"]["md5"],
                                   "sha256": root["output"]["sha256"],
                                   "source_fold_counts": root["source_fold_counts"]},
            "script_sha256": sha256_file(REPO / "scripts" / "jisa" / "hgi_region_table.py")}


# --------------------------------------------------------------------------- check-against

def write_perfold_index(root: Path, st: str, build_dirs: dict, stamps: dict, users_rec: dict, prov: dict) -> Path:
    """``<root>/hgi/<state>/perfold_index.json``: the per-fold tables a sequential task of fold k must read."""
    folds = {}
    for k, d in sorted(build_dirs.items()):
        emb = d / "embeddings.parquet"
        ur = users_rec["folds"][str(k)]
        if sha256_file(emb) != stamps[k]["embeddings_sha256"]:
            raise Refused(f"fold {k}: {emb} changed since its build stamp")
        extra = {}
        for name in ("region_embeddings.parquet", "region_embeddings_by_place.parquet"):
            f = d / name
            extra[name.replace(".parquet", "")] = ({"path": str(f), "sha256": sha256_file(f)} if f.is_file() else None)
        folds[str(k)] = {"embeddings": str(emb), "embeddings_sha256": stamps[k]["embeddings_sha256"],
                         "embeddings_md5": md5_file(emb), **extra,
                         "poi_features": str(d / "poi_features.json"),
                         **{key: ur[key] for key in ("train_users_csv", "train_users_md5", "n_train_users",
                                                     "test_users_csv", "test_users_md5", "n_test_users")}}
    idx = {"mode": prov["mode"], "state": st, "split_seed": prov["split_seed"], "seed": prov["seed"],
           "rule": "the sequential tasks of fold k read folds[k].embeddings (built without fold k's test users); "
                   "the static task may read the assembled table",
           "assembled_table": str(root / "hgi" / st / "embeddings.parquet"),
           "assembled_static_only_warning": STATIC_ONLY_WARNING, "folds": folds, "written": _now()}
    path = root / "hgi" / st / PERFOLD_INDEX
    _write_json(path, idx)
    return path


def check_against(state: str, root: Path, ref_dir, engine: str = "hgi") -> tuple:
    sys.path.insert(0, str(REPO / "scripts" / "jisa"))
    import check_arm_inputs as cai
    ref_in = input_dir_of(ref_dir)
    ours = root / engine / state.lower() / "input"
    rn = cai.read_cols(ref_in / "next.parquet", cai.NEXT_COLS)
    on = cai.read_cols(ours / "next.parquet", cai.NEXT_COLS)
    rc_ = cai.read_cols(ref_in / "category.parquet", cai.CAT_COLS)
    oc = cai.read_cols(ours / "category.parquet", cai.CAT_COLS)
    problems = cai.compare_next("ref", rn, "nbr", on) + cai.compare_category("ref", rc_, "nbr", oc)
    rec = {"reference": str(ref_in), "next_rows": int(len(on)), "category_rows": int(len(oc)),
           "problems": problems, "ok": not problems}
    return (0 if not problems else 1), rec


# --------------------------------------------------------------------------- main

def resolve_mask_paths(root: Path, n: int) -> dict:
    return {k: root / "masks" / MASK_FILE.format(k=k) for k in range(n)}


def print_plan(args, root, masks_info, mask_paths, specs):
    st = args.state.lower()
    label = (ctx_label(args.features_concat, args.hgi_recipe) if args.features_dir
             else args.hgi_recipe if args.users in USERS_MODES else f"{args.engine.upper()}-nbr")
    print(f"=== {label} build plan: state={st} split_seed={args.split_seed} seed={args.seed} "
          f"folds={args.folds} parallel={args.parallel} root={root}")
    print(f"masks: source={args.mask_source} " + json.dumps({k: v for k, v in masks_info.items()
                                                              if k not in ("files",)}, default=str))
    for k in range(args.folds):
        p = mask_paths.get(k)
        n = len(read_mask(p)) if p and Path(p).is_file() else "?"
        print(f"  mask fold {k}: {n} placeids -> {root / 'masks' / MASK_FILE.format(k=k)}")
    for k, spec in sorted(specs.items()):
        status, why = build_status(root, k, spec) if root.exists() else ("missing", "")
        cmd = " ".join(worker_cmd(args.python, "build", fold_dir(root, k) / "build_spec.json"))
        print(f"  build fold {k}: {status.upper()} {why} | OUTPUT_DIR={fold_dir(root, k)} {cmd}")
        if is_seq_spec(spec):
            print(f"      state_cfg: shapefile={spec['shapefile'] or spec['shapefile_resource']} "
                  f"boroughs_csv={spec['boroughs_csv']} poi_features=covisit hgi_recipe={spec['hgi_recipe']} "
                  f"{spec['recipe_definition']} covisit_users_csv=transitions_users_csv={spec['users_csv']} "
                  f"(n {spec['n_users']}, md5 {spec['users_md5']}) seed={spec['seed']} overrides={spec['overrides']} "
                  f"| assembly mask={spec['mask']}")
            continue
        if is_ctx_spec(spec):
            print(f"      state_cfg: shapefile={spec['shapefile'] or spec['shapefile_resource']} "
                  f"boroughs_csv={spec['boroughs_csv']} poi_features=table table={spec['table']} "
                  f"(sha256 {str(spec['table_sha256'])[:16]}) concat={spec['table_concat']} "
                  f"hard_neg_prob={spec['hard_neg_prob']} seed={spec['seed']} overrides={spec['overrides']} "
                  + (f"hgi_recipe={spec['hgi_recipe']} {spec['recipe_definition']} " if spec.get('hgi_recipe') else "")
                  + f"| assembly mask={spec['mask']}")
            continue
        print(f"      state_cfg: shapefile={spec['shapefile'] or spec['shapefile_resource']} "
              f"boroughs_csv={spec['boroughs_csv']} poi_features=nbr mask={spec['mask']} "
              f"nbr_mask_mode={NBR_MASK_MODE} seed={spec['seed']} overrides={spec['overrides']}"
              + (f" device={spec['device']} corruption={spec['corruption']}" if args.engine == "dgi" else ""))
    print(f"assembly -> {root / args.engine / st / 'embeddings.parquet'} (+ assembly.json)"
          + (f" [STATIC-ONLY]; per-fold tables -> {root / args.engine / st / PERFOLD_INDEX}"
             if args.users in USERS_MODES else ""))
    if getattr(args, "region_table", False):
        print(f"region   -> builds/fold{{k}}/hgi/{st}/region_embeddings_by_place.parquet + "
              f"{root / 'hgi' / st / 'region_embeddings_by_place.parquet'} (source-build rule)")
    print(f"inputs   -> {root / args.engine / st / 'input'} (OUTPUT_DIR={root}); "
          f"split verify: {args.mask_source != 'dir' and not args.no_verify_split}; "
          f"check-against: {args.check_against}")


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", required=True)
    ap.add_argument("--split-seed", type=int, required=True)
    ap.add_argument("--root", required=True, type=Path)
    ap.add_argument("--engine", choices=ENGINES, default="hgi",
                    help="hgi (HGI-nbr, default) or dgi (DGI-nbr: the DGI baseline's own features, masked)")
    ap.add_argument("--seed", type=int, default=42, help="HGI/DGI seed (seeded => 1 thread, reproducible)")
    ap.add_argument("--dgi-corruption", choices=DGI_CORRUPTIONS, default="embeddings",
                    help="engine dgi only: the DGI negative sample. 'embeddings' (default) = the historical build "
                         "(encoder output rows permuted); 'features' = the DGI paper's corruption (node feature rows "
                         "permuted, same edges, same encoder)")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--mask-source", choices=MASK_SOURCES, default="folds")
    ap.add_argument("--mask-dir", type=Path)
    ap.add_argument("--split-source", type=Path,
                    help="paired arm whose inputs define the split (<engine>/<state> or its input dir); "
                         "default: --check-against")
    ap.add_argument("--check-against", type=Path)
    ap.add_argument("--shapefile", type=Path, help="region file overriding the per-state TIGER default")
    ap.add_argument("--boroughs-csv", type=Path, help="pre-built boroughs_area.csv copied into each fold's temp/")
    ap.add_argument("--hgi-set", "--engine-set", dest="hgi_set", action="append", default=[], metavar="KEY=VALUE",
                    help="extra HGI/DGI config override (JSON value), recorded in the provenance")
    ap.add_argument("--features-dir", type=Path,
                    help="HGI-ctx: dir with fold0..fold{n-1}.parquet (placeid + feature columns, fold-aware); "
                         "build k uses fold{k}.parquet as poi_features_table (engine hgi only)")
    ap.add_argument("--features-concat", choices=("covisit",), default=None,
                    help="HGI-ctx: append the covisit skip-gram vectors (x = [table | covisit])")
    ap.add_argument("--hgi-recipe", choices=HGI_RECIPE_NAMES, default=None,
                    help="named architecture recipe (feature_modes.HGI_RECIPES); mode name = recipe. hgi_ctx_*: "
                         "with --features-dir; hgi_seq*: with --users train")
    ap.add_argument("--users", choices=USERS_MODES, default=None,
                    help="HGI-seq: build k reads only fold k's training users for the covisit pairs AND the "
                         "transition edges: 'train' = the split manifest's train_users (no-window users dropped); "
                         "'train+nowindow' = every check-in user minus the manifest's val_users. Needs "
                         "--hgi-recipe hgi_seq|hgi_seq_recon and --mask-source folds")
    ap.add_argument("--region-table", action="store_true",
                    help="also write the per-place HGI region tables (each fold build + the assembled root; "
                         "scripts/jisa/hgi_region_table.py); engine hgi only")
    ap.add_argument("--no-verify-split", action="store_true",
                    help="skip recomputing the split on the assembled root")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    a.hgi_set = parse_set(a.hgi_set)
    a.root = a.root.resolve()
    if a.split_source is None and a.check_against is not None:
        a.split_source = a.check_against
    if a.mask_source == "dir" and a.mask_dir is None:
        raise Missing("--mask-source dir needs --mask-dir")
    if a.mask_source != "dir" and a.split_source is None:
        raise Missing(f"--mask-source {a.mask_source} needs --split-source (or --check-against)")
    st = a.state.lower()
    if st not in SHAPEFILE and not (a.shapefile or a.boroughs_csv):
        raise Missing(f"state {st!r} has no TIGER default: pass --shapefile or --boroughs-csv")
    for p in (a.shapefile, a.boroughs_csv):
        if p is not None and not Path(p).exists():
            raise Missing(f"missing file: {p}")
    if a.region_table and a.engine != "hgi":
        raise Missing("--region-table reads the HGI region output; use --engine hgi")
    if a.features_concat and a.features_dir is None:
        raise Missing("--features-concat needs --features-dir")
    if a.dgi_corruption != "embeddings" and a.engine != "dgi":
        raise Missing("--dgi-corruption is a DGI option; use --engine dgi")
    if "corruption" in a.hgi_set:
        raise Missing("--hgi-set corruption: use --dgi-corruption (it is recorded in the fold spec and assembly.json)")
    if a.hgi_recipe in SEQ_RECIPE_NAMES or a.users is not None:
        if a.hgi_recipe not in SEQ_RECIPE_NAMES:
            raise Missing("--users train builds the sequential-visit HGI: pass --hgi-recipe hgi_seq|hgi_seq_recon")
        if a.users not in USERS_MODES:
            raise Missing(f"--hgi-recipe {a.hgi_recipe} needs --users train: the fold builds read only the "
                          f"training users of their fold (an all-users build is refused in fold mode)")
        if a.engine != "hgi" or a.features_dir is not None or a.features_concat:
            raise Missing("--users train is an HGI covisit mode: --engine hgi, no --features-dir/--features-concat")
        if a.mask_source != "folds":
            raise Missing("--users train needs --mask-source folds: the test users come from the split manifests "
                          "of the same FoldCreator call")
        clash = sorted(set(a.hgi_set) & set(SEQ_RESERVED_KEYS))
        if clash:
            raise Missing(f"--hgi-set {clash}: set by the HGI-seq builds themselves (use --seed / --users / "
                          f"--hgi-recipe)")
    elif a.hgi_recipe and a.features_dir is None:
        raise Missing("--hgi-recipe needs --features-dir (HGI-ctx recipes)")
    if a.features_dir is not None:
        if a.engine != "hgi":
            raise Missing("--features-dir is an HGI mode (HGI-ctx); use --engine hgi")
        clash = sorted(set(a.hgi_set) & set(CTX_RESERVED_KEYS))
        if clash:
            raise Missing(f"--hgi-set {clash}: set by the HGI-ctx builds themselves (use --seed / "
                          f"--features-dir / --features-concat / --hgi-recipe)")
        a.features_dir = Path(a.features_dir).resolve()
    if a.boroughs_csv:
        a.boroughs_csv = Path(a.boroughs_csv).resolve()
    if a.shapefile:
        a.shapefile = Path(a.shapefile).resolve()
    return a


def run(argv=None) -> int:
    args = parse_args(argv)
    root, st = args.root, args.state.lower()

    # ---------------------------------------------------------------- dry run
    if args.dry_run:
        tmp = Path(tempfile.mkdtemp(prefix="hgi_nbr_dry_"))
        try:
            if args.mask_source == "dir":
                info = masks_from_dir(args.mask_dir, args.folds, None)
                mpaths = {k: Path(p) for k, p in info["files"].items()}
            else:
                info = compute_masks(args, tmp / "masks", tmp)
                mpaths = {k: tmp / "masks" / MASK_FILE.format(k=k) for k in range(args.folds)}
            mask_owner(mpaths)
            if args.features_dir is not None:
                trec = ctx_tables(args.features_dir, args.folds)
                tm = check_table_masks(args.features_dir, mpaths)
                print(f"tables: {args.features_dir} " + ", ".join(
                    f"{k}:{v['n_rows']}x{v['D']}" for k, v in trec.items()) + f" | table masks: {tm}")
            if args.users in USERS_MODES:
                args._users_rec = user_lists(tmp / "masks" / "split", args.folds, checkins_file(st), tmp / USERS_DIR,
                                             mode=args.users)
                args._checkins_sha256 = sha256_file(checkins_file(st))
                print(f"users: check-ins {args._users_rec['checkins']} ({args._users_rec['n_users_in_checkins']} users); "
                      + ", ".join(f"{k}: train {v['n_train_users']} / test {v['n_test_users']}"
                                  for k, v in args._users_rec["folds"].items()))
            # specs reference the real mask location; the sha256 comes from the temp copy (same bytes)
            specs = {}
            for k in range(args.folds):
                spec = build_spec(args, root, k, mpaths[k])
                spec["mask"] = str(resolve_mask_paths(root, args.folds)[k])
                if args.users in USERS_MODES:
                    spec["users_csv"] = str(root / USERS_DIR / TRAIN_USERS_FILE.format(k=k))
                specs[k] = spec
            print_plan(args, root, info, mpaths, specs)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        print("dry run: nothing written under", root)
        return 0

    # ---------------------------------------------------------------- masks
    root.mkdir(parents=True, exist_ok=True)
    mask_dir = root / "masks"
    mask_paths = resolve_mask_paths(root, args.folds)
    if args.mask_source == "dir":
        info = masks_from_dir(args.mask_dir, args.folds, None)
        new_dir = root / "_masks_new"
        masks_from_dir(args.mask_dir, args.folds, new_dir)
    else:
        new_dir = root / "_masks_new"
        if new_dir.exists():
            shutil.rmtree(new_dir)
        info = compute_masks(args, new_dir, root / "logs")
    new_paths = {k: new_dir / MASK_FILE.format(k=k) for k in range(args.folds)}
    mask_owner(new_paths)  # refuse overlaps before any build
    mask_dir.mkdir(parents=True, exist_ok=True)
    for f in new_dir.iterdir():
        dst = mask_dir / f.name
        if f.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.move(str(f), str(dst))
        elif not (dst.is_file() and dst.read_bytes() == f.read_bytes()):
            os.replace(f, dst)  # unchanged masks keep their mtime
    shutil.rmtree(new_dir, ignore_errors=True)
    masks_rec = mask_record(mask_paths)
    print(f"[masks] source={args.mask_source} sizes=" + ", ".join(f"{k}:{v['n']}" for k, v in masks_rec.items())
          + (f" partition_hash next={info.get('partition_hash_next')} category={info.get('partition_hash_category')}"
             if args.mask_source != "dir" else ""), flush=True)

    tables_rec, tables = None, None
    if args.features_dir is not None:
        tables_rec = ctx_tables(args.features_dir, args.folds)
        tables = {k: Path(v["path"]) for k, v in tables_rec.items()}
        table_masks = check_table_masks(args.features_dir, mask_paths)
        print(f"[tables] {args.features_dir}: " + ", ".join(f"{k}:{v['n_rows']}x{v['D']}"
                                                            for k, v in tables_rec.items())
              + f"; table masks {table_masks}", flush=True)

    users_rec, users_paths = None, None
    if args.users in USERS_MODES:
        users_rec = user_lists(mask_dir / "split", args.folds, checkins_file(st), root / USERS_DIR, mode=args.users)
        users_paths = {k: Path(users_rec["folds"][str(k)]["train_users_csv"]) for k in range(args.folds)}
        args._users_rec = users_rec
        args._checkins_sha256 = sha256_file(checkins_file(st))
        print(f"[users] training users per fold (covisit pairs + transition edges): " + ", ".join(
            f"{k}:{v['n_train_users']} (test {v['n_test_users']}, md5 {v['train_users_md5'][:12]})"
            for k, v in users_rec["folds"].items()) + f" of {users_rec['n_users_in_checkins']}", flush=True)

    out_state = root / args.engine / st
    is_ctx = tables is not None
    is_seq = users_rec is not None
    prov = {"engine": args.engine, "state": st, "split_seed": args.split_seed, "seed": args.seed,
            "mode": ctx_label(args.features_concat, args.hgi_recipe) if is_ctx else args.hgi_recipe if is_seq else "nbr",
            "nbr_mask_mode": None if (is_ctx or is_seq) else NBR_MASK_MODE, "n_folds": args.folds, "mask_source": args.mask_source,
            "split_source": str(args.split_source) if args.split_source else None,
            "split_info": info, "masks": masks_rec, "hgi_overrides": args.hgi_set,
            "code_sha256": code_shas(CTX_MODE if is_ctx else SEQ_MODE if is_seq else args.engine),
            "script_sha256": sha256_file(SELF),
            "started": _now()}
    if args.engine == "dgi":
        prov["dgi_corruption"] = args.dgi_corruption
    if is_ctx:
        prov.update(features_dir=str(args.features_dir), tables=tables_rec, table_masks=table_masks,
                    features_concat=args.features_concat,
                    hard_neg_prob=args.hgi_set.get("hard_neg_prob", CTX_HARD_NEG_PROB),
                    **({"hgi_recipe": args.hgi_recipe, "recipe_definition": recipe_definition(args.hgi_recipe)}
                       if args.hgi_recipe else {}),
                    masks_role="assembly only (the tables are fold-aware; builds get no mask_placeids)")
    if is_seq:
        prov.update(users=users_rec, checkins_sha256=args._checkins_sha256, hgi_recipe=args.hgi_recipe,
                    recipe_definition=recipe_definition(args.hgi_recipe), hard_neg_prob=0.0,
                    static_only_warning=STATIC_ONLY_WARNING,
                    masks_role="assembly only (no label is read by the builds; no mask_placeids)")

    # ---------------------------------------------------------------- builds
    specs = {k: build_spec(args, root, k, mask_paths[k]) for k in range(args.folds)}
    t0 = time.time()
    stamps = run_builds(args, root, specs)
    prov["builds"] = {str(k): {"dir": str(fold_dir(root, k)), "embeddings_sha256": s["embeddings_sha256"],
                               "seconds": s.get("seconds"), "finished": s.get("finished"),
                               "n_masked": s.get("n_masked"), "n_mask_unmatched": s.get("n_mask_unmatched")}
                      for k, s in sorted(stamps.items())}
    prov["builds_wall_seconds"] = round(time.time() - t0, 1)

    # ---------------------------------------------------------------- assembly
    prev_sha = None
    if (out_state / "assembly.json").is_file():
        prev_sha = json.loads((out_state / "assembly.json").read_text()).get("assembly", {}).get("embeddings_sha256")
    build_dirs = {k: fold_dir(root, k) / args.engine / st for k in range(args.folds)}
    prov["assembly"] = assemble(st, build_dirs, mask_paths, out_state, tables=tables, users=users_paths)
    _write_json(out_state / "assembly.json", prov)
    print(f"[assembly] {prov['assembly']['n_rows']} rows; source folds {prov['assembly']['source_fold_counts']}; "
          f"unmasked from build 0: {prov['assembly']['unmasked_rows_from_build0']}; "
          f"sha256 {prov['assembly']['embeddings_sha256'][:16]}", flush=True)
    if args.region_table:  # OPT-IN: per-fold + assembled per-place HGI region tables
        t2 = time.time()
        prov["region_table"] = region_tables(build_dirs, out_state)
        prov["region_table"]["seconds"] = round(time.time() - t2, 1)
        _write_json(out_state / "assembly.json", prov)
        print(f"[region] {len(prov['region_table']['folds'])} fold tables + root "
              f"{prov['region_table']['root']['path']} (md5 {prov['region_table']['root']['md5']}, "
              f"{prov['region_table']['seconds']}s)", flush=True)

    if is_seq:  # after the optional region tables, so the index lists them too
        prov["perfold_index"] = str(write_perfold_index(root, st, build_dirs, stamps, users_rec, prov))
        _write_json(out_state / "assembly.json", prov)
        print(f"[perfold] {prov['perfold_index']}: sequential tasks of fold k read builds/fold{{k}}; "
              f"WARNING the assembled table is static-only", flush=True)

    # ---------------------------------------------------------------- inputs
    in_dir = out_state / "input"
    stamp_p = in_dir / INPUTS_STAMP
    emb_sha = prov["assembly"]["embeddings_sha256"]
    reuse = (prev_sha == emb_sha and stamp_p.is_file()
             and json.loads(stamp_p.read_text()).get("embeddings_sha256") == emb_sha
             and all((in_dir / f).is_file() for f in ("category.parquet", "next.parquet")))
    if reuse:
        print("[inputs] SKIP (inputs already built from this exact table)", flush=True)
        prov["inputs"] = json.loads(stamp_p.read_text())
    else:
        spec = {"state_name": state_name(st), "output_dir": str(root)}
        if args.engine != "hgi":
            spec["engine"] = args.engine
        t1 = time.time()
        rc = run_one("inputs", spec, root / "logs" / "inputs_spec.json", root / "logs" / "inputs.log", args.python)
        if rc != 0:
            print(f"[inputs] FAILED rc {rc}; log tail:\n{tail(root / 'logs' / 'inputs.log')}", flush=True)
            return 1
        prov["inputs"] = {"embeddings_sha256": emb_sha, "seconds": round(time.time() - t1, 1),
                          "category_sha256": sha256_file(in_dir / "category.parquet"),
                          "next_sha256": sha256_file(in_dir / "next.parquet"), "finished": _now()}
        _write_json(stamp_p, prov["inputs"])
        print(f"[inputs] OK ({prov['inputs']['seconds']}s)", flush=True)
    _write_json(out_state / "assembly.json", prov)

    status = 0
    # ---------------------------------------------------------------- split verify (on the root itself)
    if args.mask_source != "dir" and not args.no_verify_split:
        vdir = root / "masks" / "verify_on_root"
        if vdir.exists():
            shutil.rmtree(vdir)
        spec = {"state": st, "split_seed": args.split_seed, "n_folds": args.folds, "source": args.mask_source,
                "out_dir": str(vdir), "output_dir": str(root)}
        if args.engine != "hgi":
            spec["engine"] = args.engine
        rc = run_one("masks", spec, root / "logs" / "verify_spec.json", root / "logs" / "verify_split.log",
                     args.python)
        if rc != 0:
            print(f"[verify] FAILED rc {rc}; log tail:\n{tail(root / 'logs' / 'verify_split.log')}", flush=True)
            return 1
        vinfo = json.loads((vdir / "split_info.json").read_text())
        diffs = [k for k in range(args.folds)
                 if set(read_mask(vdir / MASK_FILE.format(k=k))) != set(read_mask(mask_paths[k]))]
        prov["split_verify"] = {"on_root": vinfo, "mask_sets_equal": not diffs, "differing_folds": diffs,
                                "partition_hash_next_equal": vinfo.get("partition_hash_next") == info.get("partition_hash_next")}
        if diffs or (args.mask_source == "folds" and not prov["split_verify"]["partition_hash_next_equal"]):
            print(f"[verify] MISMATCH: the split recomputed on the assembled root differs (folds {diffs}, "
                  f"next hash {vinfo.get('partition_hash_next')} vs {info.get('partition_hash_next')})", flush=True)
            status = 1
        else:
            print(f"[verify] OK: split on the assembled root gives the same masks; partition_hash "
                  f"next={vinfo.get('partition_hash_next')} category={vinfo.get('partition_hash_category')}", flush=True)

    # ---------------------------------------------------------------- check-against
    if args.check_against is not None:
        rc, rec = check_against(st, root, args.check_against, args.engine)
        prov["check_against"] = rec
        if rc:
            print("[check] MISMATCH against", rec["reference"])
            for p in rec["problems"]:
                print("  ", p)
            status = 1
        else:
            print(f"[check] OK: paired with {rec['reference']} (next {rec['next_rows']} rows, "
                  f"category {rec['category_rows']} places)", flush=True)
    prov["finished"] = _now()
    prov["status"] = status
    _write_json(out_state / "assembly.json", prov)
    return status


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "_worker":
        name, spec_path = argv[1], argv[2]
        return WORKERS[name](json.loads(Path(spec_path).read_text()))
    try:
        return run(argv)
    except Missing as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 3
    except RuntimeError as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()
    sys.exit(main())
