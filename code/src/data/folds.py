"""
Unified Fold Creation Module for POI Classification Tasks.

Usage:
    # When using weighted CrossEntropyLoss for class imbalance (recommended)
    creator = FoldCreator(TaskType.MTL, use_weighted_sampling=False)
    folds = creator.create_folds("florida", EmbeddingEngine.DGI)

    # Save/Load
    path = creator.save(Path("./folds"))
    folds = FoldCreator.load(path)

Note:
    Choose ONE approach for class imbalance:
    - use_weighted_sampling=True  -> unweighted CrossEntropyLoss
    - use_weighted_sampling=False -> weighted CrossEntropyLoss (recommended)
    Using both causes over-correction.
"""

import gc
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple


import numpy as np
import pandas as pd
import torch
from sklearn.model_selection import StratifiedGroupKFold, StratifiedKFold
from sklearn.utils.class_weight import compute_class_weight
from torch.utils.data import DataLoader, Dataset, TensorDataset, WeightedRandomSampler

from configs.globals import CATEGORIES_MAP, DEVICE
from configs.model import InputsConfig
from configs.paths import EmbeddingEngine, IoPaths, MTL_CHECK2HGI_ALLOWED_ENGINES

logger = logging.getLogger(__name__)


# ============================================================
# ENUMS & DATACLASSES
# ============================================================
class TaskType(Enum):
    CATEGORY = "category"
    NEXT = "next"
    MTL = "mtl"
    # Check2HGI 2-task MTL: both heads sequential, shared X rows across
    # next_category (labels from next.parquet) and next_region (labels
    # from next_region.parquet). No POI-exclusivity protocol — user-level
    # StratifiedGroupKFold only.
    MTL_CHECK2HGI = "mtl_check2hgi"
    # JISA W2.3 — the opt-in third legacy-MTL slot (``ThreeTaskSet.task_c``): next_region
    # labels on the SAME rows as NEXT (same windows, same partition). Keys the region label
    # tensor in ``FoldCreator._task_tensors`` / ``_fold_indices`` (its FoldIndices are the NEXT
    # objects themselves). Appended last: existing members and their values are unchanged.
    NEXT_REGION = "next_region"


@dataclass
class FoldConfig:
    n_splits: int
    batch_size: int
    seed: int
    use_weighted_sampling: bool
    embedding_dim: int
    slide_window: int


@dataclass
class FoldIndices:
    fold_idx: int
    train_indices: np.ndarray
    val_indices: np.ndarray
    # JISA ``--inner-validation`` (default None = off, unchanged): the inner-validation rows
    # carved out of ``train_indices`` (the outer development block). ``train_indices`` keeps
    # its meaning (the outer partition's training block, so partition hashes and frozen caches
    # are unaffected); the rows actually iterated by the train loader are
    # ``fit_indices(fold_indices)`` = ``train_indices`` minus these. Not serialised by
    # ``save_folds`` — it is a deterministic function of the split + ``inner_split_seed``.
    inner_val_indices: Optional[np.ndarray] = None


@dataclass
class TaskTensors:
    task_type: TaskType
    x: torch.Tensor
    y: torch.Tensor


@dataclass
class SerializableFolds:
    task_tensors: Dict[TaskType, TaskTensors]
    fold_indices: Dict[TaskType, List[FoldIndices]]
    config: FoldConfig
    created_at: str


@dataclass
class FoldData:
    dataloader: DataLoader
    # x is the materialized feature slice. It is NOT read by the MTL training
    # path (the runner only uses ``.dataloader`` and ``.y``; verified), so the
    # check2hgi-MTL builder passes ``None`` to avoid a second full per-fold copy
    # of the [N,9,D] tensor (the host-RAM blowup on CA/TX overlap). Other paths
    # still pass the tensor.
    x: Optional[torch.Tensor]
    y: torch.Tensor


@dataclass
class TaskFoldData:
    train: FoldData
    val: FoldData
    # JISA instrumentation (pure metadata — never read by training/eval, draws no RNG).
    # ``val_idx``: the split's validation row indices, in the row space the splitter saw
    # (category.parquet rows; next.parquet rows AFTER load_next_data's NaN-label drop) and in
    # the SAME order the shuffle=False val loader yields them. ``val_ids``: the row ids of
    # those rows — userid for next.parquet rows, placeid for category.parquet rows — or None
    # when unavailable (pre-Phase-2 category parquet without placeid; a fold set rebuilt from
    # a frozen cache, which stores no ids). Trailing defaults: positional construction of the
    # two existing fields is unchanged.
    val_idx: Optional[np.ndarray] = None
    val_ids: Optional[np.ndarray] = None
    # JISA ``--inner-validation`` (default None = off). ``inner_val``: the shuffle=False loader
    # over the inner-validation rows (a user-disjoint ~1/8 of the outer training block) — the
    # ONLY stream the checkpoint is selected on when set; ``val`` then holds the sealed outer
    # fold, read once with the selected checkpoint. ``inner_val_idx``: those rows, in loader
    # order. ``inner_train_idx``: the rows ``train`` iterates (outer training block minus
    # ``inner_val_idx``). All three are None when inner validation is off.
    inner_val: Optional[FoldData] = None
    inner_val_idx: Optional[np.ndarray] = None
    inner_train_idx: Optional[np.ndarray] = None


@dataclass
class FoldResult:
    next: Optional[TaskFoldData] = None
    category: Optional[TaskFoldData] = None
    # G0.1 aligned-pairing: when set, a single train loader that yields
    # ``((x_reg, y_reg), (x_cat, y_cat))`` per batch under ONE shared
    # permutation (cat-window k paired with reg-window k), and publishes the
    # reg aux side-channel. mtl_cv drives the progress bar from this single
    # loader instead of the two independent ``.next``/``.category`` train
    # loaders. None = legacy independent-shuffle path.
    joint_train_loader: Optional[object] = None
    # JISA W2.3 — legacy-MTL third slot (``task_set.task_c`` set; None otherwise, unchanged).
    # The region label has NO loader of its own: it rides in column 1 of the ``next`` loaders'
    # targets (every ``next`` dataloader — train, val, inner_val — yields ``y`` of shape
    # ``[B, 2]``: col 0 = next_category, col 1 = next_region, ``-1`` = unmapped -> the region
    # loss must ignore it, the row is kept). ``next.*.y`` stays the 1-D next_category slice (=
    # col 0), so the next-task class weights / train-label sets are computed as before.
    # ``region`` mirrors ``next`` with ``dataloader=None, x=None`` and ``y`` = the region labels
    # of the same rows (train = fit rows, val, inner_val), same ``val_idx`` / ``val_ids`` /
    # ``inner_*`` indices. Region class weights are deliberately NOT provided (unweighted CE).
    # ``n_regions``: the label-space size from the region map json (``load_n_regions``).
    region: Optional[TaskFoldData] = None
    n_regions: Optional[int] = None


class _LazyFoldMapping:
    """Lazy, single-pass ``Mapping[int, FoldResult]`` for memory-bounded CV.

    The check2hgi-MTL CV runner consumes folds ONE AT A TIME, in order, via
    ``dataloaders.items()`` and never re-reads a prior fold (``mtl_cv.py``). The
    old eager ``Dict[int, FoldResult]`` instead materialized ALL ``n_splits``
    folds' fancy-index slices up front and held them for the whole run — at CA
    stride-1 overlap (2.9M rows × 5 folds × 2 towers) that is ~113 GB and
    OOM-kills the box.

    This wrapper builds each ``FoldResult`` ON DEMAND via ``build(i)`` and does
    not cache it, so only the fold currently being trained is resident; the prior
    fold is freed when the runner reassigns its loop variable. Behaviour is
    byte-identical (same split indices, same loaders, same seeds — only the build
    *timing* changes). Implements just the dict surface the runner + callers use:
    ``len``, ``iter``, ``keys``, ``items``, ``values``, ``[]``, ``in``.
    """

    def __init__(self, n_splits: int, build, n_regions=None):
        self._n = int(n_splits)
        self._build = build
        # Global region count (max region id + 1 over ALL rows) — equal to the per-fold
        # train∪val max across every fold, but precomputed so a caller need not iterate
        # (and transiently materialise) every fold just to size the model output dim.
        self.n_regions = n_regions

    def __len__(self):
        return self._n

    def __iter__(self):
        return iter(range(self._n))

    def __contains__(self, k):
        return isinstance(k, int) and 0 <= k < self._n

    def keys(self):
        return range(self._n)

    def __getitem__(self, i):
        if not (isinstance(i, int) and 0 <= i < self._n):
            raise KeyError(i)
        return self._build(i)

    def items(self):
        for i in range(self._n):
            yield i, self._build(i)

    def values(self):
        for i in range(self._n):
            yield self._build(i)


class _RestrictedFoldMapping:
    """Lazy, id-preserving subset view over a fold mapping (same dict surface
    as ``_LazyFoldMapping``).

    pipeline_audit 2026-07-01 (V5): ``--only-folds a,b`` / ``--folds N`` used
    plain dict subsetting (``dict(list(items())[:N])`` / a dict comprehension),
    which EAGERLY materialized every selected fold's loaders + slices at once —
    exactly the all-folds-resident pattern ``_LazyFoldMapping`` was built to
    remove (at TX overlap ≥3 selected folds OOM-kills the host past the
    single-fold-peak RAM-guard model). This view keeps the REAL fold ids (the
    per-fold log_T naming + fan-out artifact naming depend on them) and defers
    each build to first access, one fold resident at a time.
    """

    def __init__(self, base, keys):
        self._base = base
        self._keys = [int(k) for k in keys]
        self.n_regions = getattr(base, "n_regions", None)

    def __len__(self):
        return len(self._keys)

    def __iter__(self):
        return iter(self._keys)

    def __contains__(self, k):
        return k in self._keys

    def keys(self):
        return list(self._keys)

    def __getitem__(self, k):
        if k not in self._keys:
            raise KeyError(k)
        return self._base[k]

    def items(self):
        for k in self._keys:
            yield k, self._base[k]

    def values(self):
        for k in self._keys:
            yield self._base[k]


# ============================================================
# DATASET
# ============================================================
def _pinned_index_enabled() -> bool:
    import os as _os
    return _os.environ.get("MTL_PINNED_INDEX", "0").strip() in ("1", "true", "True")


def _batch_index(indices, device: torch.device) -> torch.Tensor:
    """The sampler's batch indices as an int64 tensor on ``device`` (the dataset's device).

    Default: ``torch.as_tensor(indices, device=device)`` — on CUDA a copy from PAGEABLE host
    memory, which the CUDA runtime turns into a stream synchronisation every batch (the host
    waits for the queued GPU work before it can enqueue the next batch).

    ``MTL_PINNED_INDEX=1`` (default off) and a CUDA dataset: build the same int64 tensor on
    CPU, pin it and copy it with ``non_blocking=True`` — no host stall. Same values, same
    dtype, same device, so ``index_select`` returns the same rows in the same order. The
    pinned block stays alive until the copy completes (PyTorch's caching host allocator
    records the copy's stream event before reusing it). CPU / MPS datasets never take this
    path (no pinned memory there, and the MPS non-blocking copy is the D2b hazard).
    """
    if device.type == "cuda" and _pinned_index_enabled():
        return torch.as_tensor(indices, dtype=torch.long).pin_memory().to(device, non_blocking=True)
    return torch.as_tensor(indices, dtype=torch.long, device=device)


class POIDataset(Dataset):
    def __init__(
            self,
            features: torch.Tensor,
            targets: torch.Tensor,
            device: Optional[torch.device] = None,
    ):
        # When `device` is provided, pre-move the underlying tensors so that
        # __getitem__ returns slices that already live on the target device.
        # This eliminates the per-batch host->device copy in the training loop
        # — safe on MPS because the datasets fit comfortably in unified memory.
        # When `device` is None, tensors are kept on CPU so they can be shared
        # safely with forked DataLoader workers.
        if device is not None:
            self.features = features.to(device) if features.device != device else features
            self.targets = targets.to(device) if targets.device != device else targets
        else:
            self.features = features if features.device.type == 'cpu' else features.cpu()
            self.targets = targets if targets.device.type == 'cpu' else targets.cpu()

    def __len__(self) -> int:
        return len(self.features)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        return self.features[idx], self.targets[idx]

    def __getitems__(self, indices):
        # Batched fetch: one `index_select` per tensor instead of len(batch)
        # per-sample __getitem__ slices + a default_collate stack. With a
        # GPU-resident dataset + workers=0 that collapses ~2048 tiny CUDA index
        # kernels/batch into one. Rows/order come from the sampler →
        # byte-identical batches. Pair with ``_batched_collate``.
        idx = _batch_index(indices, self.features.device)
        return self.features.index_select(0, idx), self.targets.index_select(0, idx)


class POIDatasetWithAux(Dataset):
    """POIDataset variant that yields 3-tuples ``(features, labels, aux)``.

    Used by the B5 faithful-GETNext path (``next_getnext_hard``). The aux
    tensor is an ``int64`` per-sample ``last_region_idx``. Wrapped by
    ``AuxPublishingLoader`` so the training loop sees 2-tuples — see
    ``src/data/aux_side_channel.py``.
    """

    def __init__(
        self,
        features: torch.Tensor,
        targets: torch.Tensor,
        aux: torch.Tensor,
        device: Optional[torch.device] = None,
    ):
        if device is not None:
            self.features = features.to(device) if features.device != device else features
            self.targets = targets.to(device) if targets.device != device else targets
            self.aux = aux.to(device) if aux.device != device else aux
        else:
            self.features = features if features.device.type == 'cpu' else features.cpu()
            self.targets = targets if targets.device.type == 'cpu' else targets.cpu()
            self.aux = aux if aux.device.type == 'cpu' else aux.cpu()
        if not (len(self.features) == len(self.targets) == len(self.aux)):
            raise ValueError(
                f"length mismatch: features={len(self.features)} "
                f"targets={len(self.targets)} aux={len(self.aux)}"
            )

    def __len__(self) -> int:
        return len(self.features)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        return self.features[idx], self.targets[idx], self.aux[idx]

    def __getitems__(self, indices):
        # Batched fetch — see POIDataset.__getitems__.
        idx = _batch_index(indices, self.features.device)
        return (self.features.index_select(0, idx),
                self.targets.index_select(0, idx),
                self.aux.index_select(0, idx))


def _batched_collate(batch):
    """Passthrough collate for the ``__getitems__`` batched-fetch path: the
    dataset already returns the stacked batch tensors via ``index_select``, so
    the DataLoader must NOT re-collate them. Byte-identical to default_collate of
    per-sample ``__getitem__`` outputs (same rows, same order from the sampler)."""
    return batch


# ============================================================
# UTILITIES
# ============================================================
def _get_num_workers() -> int:
    # num_workers=0 everywhere. Each worker forks + pickles the tensor over IPC
    # per epoch — pure overhead when the dataset is a torch tensor on-device (and
    # on CUDA, forking the GPU-pre-moved tensor OOM'd the cgroup).
    #
    # ⚠ num_workers>0 is NOT quality-neutral: the per-task train loaders
    # (_create_dataloader / _create_aux_dataloader) shuffle with NO explicit
    # `generator=` → they consume the GLOBAL torch RNG, and worker plumbing
    # perturbs the consumption order (measured shift vs the byte-identical
    # workers=0 baseline). Adding a seeded generator would itself change the
    # frozen baseline numbers, so we keep workers=0. The VRAM win for large states
    # comes from CPU-residency alone (MTL_DATASET_CPU; byte-identical on CUDA, and on MPS
    # only for the single-task path with the blocking copy of D2b, MTL path not covered —
    # see ``_dataset_device``), NOT from workers — so there's no quality-neutral reason to
    # enable them.
    return 0


def _dataset_device(num_workers: int, tensor_nbytes: int | None = None):
    """Device the dataset tensors are pre-moved to.

    Pre-moving the whole dataset to ``DEVICE`` (so __getitem__ returns device slices)
    is fastest — zero per-batch host→device copy — and is the right choice whenever
    the dataset fits on the GPU alongside the model+activations. ``None`` keeps tensors
    on CPU (the training loop transfers each batch via ``.to(DEVICE)``), trading speed
    for GPU memory — needed only when the dataset would not fit.

    AUTO-FIT (default on CUDA): when ``tensor_nbytes`` is known, pre-move to GPU only if
    it fits in (free VRAM − headroom); else keep it CPU-resident. Decisions are made
    per-loader as loaders are built, so ``cuda.mem_get_info()`` already reflects tensors
    pre-moved by earlier loaders (cumulative-aware). This removes the manual guessing
    that caused the FL-overlap OOM and is robust across machines. **Byte-identical on
    CUDA**: there the dataset's device never changes the computation (verified on CUDA:
    CPU-resident vs GPU-pre-move produce identical metrics) — only throughput/VRAM. The
    CHOICE may vary with GPU occupancy (non-deterministic), but the trained model + scored
    numbers do not. **On MPS a CPU-resident dataset is byte-identical only through the
    blocking single-task batch copy** (``non_blocking`` only on CUDA in
    ``_single_task_train`` / ``shared_evaluate`` / ``next_cv``, D2b, 2026-10-04): a
    non-blocking CPU→MPS copy from the pageable ``index_select`` temporary corrupted the
    labels (AL proof, ``docs/studies/closing_data/v18/gpu_queue/dataset_cpu_proof/``). The
    MTL loops (``mtl_cv`` / ``mtl_eval`` / ``mtl_validation``) still copy with
    ``non_blocking=True`` and are NOT covered: do not use MTL_DATASET_CPU=1 for MTL on MPS.

    Overrides: ``MTL_DATASET_CPU=1`` forces CPU-resident; ``MTL_DATASET_GPU=1`` forces
    pre-move; ``MTL_GPU_HEADROOM_GB`` (default 16) reserves VRAM for model+activations.
    MPS/CPU always pre-move (unified / host memory). ``num_workers>0`` ⇒ CPU (workers
    can't share a pre-moved GPU tensor).
    """
    import os as _os
    if _os.environ.get("MTL_DATASET_CPU", "").strip() in ("1", "true", "True"):
        return None
    if _os.environ.get("MTL_DATASET_GPU", "").strip() in ("1", "true", "True"):
        return DEVICE if num_workers == 0 else None
    if num_workers != 0:
        return None
    if DEVICE.type != "cuda":
        return DEVICE  # MPS unified memory / CPU: pre-move as before
    if tensor_nbytes is None:
        return DEVICE  # unknown size → legacy pre-move (callers that don't pass a size)
    try:
        free, _total = torch.cuda.mem_get_info()
    except Exception:
        return DEVICE
    headroom = int(_os.environ.get("MTL_GPU_HEADROOM_GB", "16")) * (1024 ** 3)
    return DEVICE if (int(tensor_nbytes) + headroom) < free else None


def _nbytes(*tensors) -> int:
    """Total bytes of the given tensors (for the dataset auto-fit decision)."""
    return sum(int(t.numel()) * int(t.element_size()) for t in tensors if hasattr(t, "numel"))


def _worker_init_fn(worker_id: int) -> None:
    worker_seed = torch.initial_seed() % 2 ** 32 + worker_id
    np.random.seed(worker_seed)


def _map_categories(y: pd.Series) -> pd.Series:
    inv_categories = {v: k for k, v in CATEGORIES_MAP.items()}
    return y.map(inv_categories)


def _get_class_distribution(y: np.ndarray) -> Dict[int, int]:
    unique, counts = np.unique(y, return_counts=True)
    return dict(zip(unique.astype(int), counts.astype(int)))


def _convert_to_tensors(
        X: np.ndarray,
        y: np.ndarray,
        task_type: TaskType,
        embedding_dim: int,
        slide_window: int = InputsConfig.SLIDE_WINDOW,
) -> Tuple[torch.Tensor, torch.Tensor]:
    x_values = np.ascontiguousarray(X, dtype=np.float32)
    y_values = np.ascontiguousarray(y, dtype=np.int64)

    # from_numpy shares memory (zero-copy) since arrays are already contiguous
    x_tensor = torch.from_numpy(x_values)
    y_tensor = torch.from_numpy(y_values)

    if task_type == TaskType.NEXT:
        # Reshape to (num_samples, slide_window, embedding_dim) for sequence models
        x_tensor = x_tensor.view(-1, slide_window, embedding_dim)
    # CATEGORY: keep as (num_samples, embedding_dim) - no reshape needed

    return x_tensor, y_tensor


def _json_default(obj):
    """JSON serializer for numpy types."""
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")


def _compute_overlap_seq_fraction(
    ambiguous_pois: List[int],
    val_next_idx: np.ndarray,
    seq_poi_mapping: Dict[int, set],
) -> float:
    """Compute fraction of val next-task sequences that touch ambiguous POIs.

    Uses the materialized sequence→POI mapping artifact to determine which
    val sequences contain ambiguous POIs (i.e., POIs that are in category
    training but appear in next-task validation through val-user sequences).
    """
    if not ambiguous_pois:
        return 0.0

    ambiguous_set = set(ambiguous_pois)
    affected = 0
    total_val = len(val_next_idx)

    for idx in val_next_idx:
        seq_pois = seq_poi_mapping.get(int(idx), set())
        if seq_pois & ambiguous_set:
            affected += 1

    return affected / max(total_val, 1)


def _create_weighted_sampler(y: np.ndarray, seed: int) -> WeightedRandomSampler:
    classes = np.unique(y)
    class_weights = compute_class_weight('balanced', classes=classes, y=y)
    weight_per_class = dict(zip(classes, class_weights))
    sample_weights = torch.tensor(
        [weight_per_class[label] for label in y],
        dtype=torch.float32
    )
    generator = torch.Generator()
    generator.manual_seed(seed)
    return WeightedRandomSampler(
        weights=sample_weights,
        num_samples=len(sample_weights),
        replacement=True,
        generator=generator
    )


def _create_dataloader(
        x: torch.Tensor,
        y: torch.Tensor,
        batch_size: int,
        shuffle: bool,
        use_weighted_sampling: bool,
        seed: int,
        x_region: Optional[torch.Tensor] = None,
) -> DataLoader:
    # ``x_region`` (JISA --region-input-dir; default None = the unchanged 2-tuple POIDataset):
    # the region slot's own window tensor, same rows as ``x`` -> the loader yields (x, x_region, y).
    num_workers = _get_num_workers()

    # Pre-move tensors to DEVICE only when not using DataLoader workers.
    # Forked workers cannot share GPU/MPS memory with the parent process —
    # but with num_workers=0 (the MPS path), we can keep the dataset entirely
    # on-device and skip the per-batch host->device copy.
    dataset_device = _dataset_device(
        num_workers, _nbytes(x, y) if x_region is None else _nbytes(x, x_region, y))

    sampler = None
    if use_weighted_sampling:
        y_np = y.numpy() if isinstance(y, torch.Tensor) else y
        sampler = _create_weighted_sampler(y_np, seed)
        shuffle = False

    return DataLoader(
        POIDataset(x, y, device=dataset_device) if x_region is None
        else POIDatasetWithRegion(x, x_region, y, device=dataset_device),
        batch_size=batch_size,
        shuffle=shuffle if sampler is None else False,
        sampler=sampler,
        num_workers=num_workers,
        collate_fn=_batched_collate,
        pin_memory=torch.cuda.is_available() and dataset_device is None,
        persistent_workers=num_workers > 0,
        prefetch_factor=2 if num_workers > 0 else None,
        worker_init_fn=_worker_init_fn if num_workers > 0 else None,
    )


def _create_aux_dataloader(
        x: torch.Tensor,
        y: torch.Tensor,
        aux: torch.Tensor,
        batch_size: int,
        shuffle: bool,
        use_weighted_sampling: bool,
        seed: int,
):
    """Build a DataLoader over ``POIDatasetWithAux``, wrapped in
    ``AuxPublishingLoader`` so the aux tensor is published to a
    thread-local (read by the ``next_getnext_hard`` head) and the training
    loop sees normal ``(x, y)`` 2-tuples.

    Gated behind the ``next_getnext_hard`` head factory in
    ``_create_check2hgi_mtl_folds``; other code paths continue to use
    ``_create_dataloader``.
    """
    # Lazy import to avoid a circular import at module load time.
    from data.aux_side_channel import AuxPublishingLoader

    num_workers = _get_num_workers()
    dataset_device = _dataset_device(num_workers, _nbytes(x, y, aux))

    sampler = None
    if use_weighted_sampling:
        y_np = y.numpy() if isinstance(y, torch.Tensor) else y
        sampler = _create_weighted_sampler(y_np, seed)
        shuffle = False

    base = DataLoader(
        POIDatasetWithAux(x, y, aux, device=dataset_device),
        batch_size=batch_size,
        shuffle=shuffle if sampler is None else False,
        sampler=sampler,
        num_workers=num_workers,
        collate_fn=_batched_collate,
        pin_memory=torch.cuda.is_available() and dataset_device is None,
        persistent_workers=num_workers > 0,
        prefetch_factor=2 if num_workers > 0 else None,
        worker_init_fn=_worker_init_fn if num_workers > 0 else None,
    )
    return AuxPublishingLoader(base)


class AlignedJointLoader:
    """G0.1 aligned-pairing: a SINGLE train loader over a joint dataset so the
    cat and reg streams share ONE per-epoch permutation (cat-window k trains
    paired with reg-window k — the same window — instead of the two loaders'
    independent shuffles). Yields ``((x_reg, y_reg), (x_cat, y_cat))`` so the
    MTL training loop's ``(data_task_b, data_task_a)`` unpacking is unchanged,
    and publishes the reg aux (``last_region_idx``) to the side-channel each
    batch (kept aligned; inert under champion G where KD is off + alpha frozen,
    but correct should a log_T-aware head read it).
    """

    def __init__(self, dataloader: DataLoader, has_aux: bool):
        self._loader = dataloader
        self._has_aux = has_aux
        self.batch_size = getattr(dataloader, "batch_size", None)
        self.dataset = getattr(dataloader, "dataset", None)
        # pipeline_audit pairing decomposition (2026-07-01) — DERANGED control:
        # keep the joint-loader machinery + shared permutation IDENTICAL to the
        # aligned arm, but roll the task-b (reg) triple by 1 within each batch
        # so row i pairs with row i-1 (a different window of the same batch).
        # Separates the two confounded axes of the aligned-vs-default A/B:
        #   aligned vs deranged  → pure per-sample pairing SEMANTICS
        #   deranged vs default  → loader structure / per-step sample diversity
        #     (a joint batch feeds bs distinct windows to BOTH losses; the
        #     default independent loaders feed 2×bs distinct windows per step).
        # The rolled (x_b, y_b, aux) stays a valid reg sample set — only the
        # cross-task pairing changes. Opt-in via MTL_ALIGNED_DERANGE=1.
        import os as _os_d
        self._derange = _os_d.environ.get("MTL_ALIGNED_DERANGE", "0") == "1"

    def __iter__(self):
        from data.aux_side_channel import _publish_aux, _clear_aux
        for batch in self._loader:
            if self._has_aux:
                x_b, y_b, x_a, y_a, aux = batch
            else:
                x_b, y_b, x_a, y_a = batch
                aux = None
            if self._derange and x_b.shape[0] > 1:
                x_b = torch.roll(x_b, 1, 0)
                y_b = torch.roll(y_b, 1, 0)
                if aux is not None:
                    aux = torch.roll(aux, 1, 0)
            _publish_aux(aux if self._has_aux else None)
            yield (x_b, y_b), (x_a, y_a)
        _clear_aux()

    def __len__(self) -> int:
        return len(self._loader)


def _create_aligned_joint_loader(x_b, y_b, x_a, y_a, aux, batch_size: int, seed: int):
    """Build the single shared-permutation train loader for G0.1 aligned-pairing.

    ``x_b/y_b`` (reg) and ``x_a/y_a`` (cat) are row-aligned (both indexed by the
    same ``train_idx`` off the same ``next.parquet`` rows), so one shuffle over a
    joint ``TensorDataset`` pairs window k with window k across tasks. ``aux`` is
    the per-sample reg ``last_region_idx`` (or None when the reg head needs none).
    """
    num_workers = _get_num_workers()
    dataset_device = _dataset_device(num_workers, _nbytes(x_b, y_b, x_a, y_a, aux))

    def _mv(t):
        if dataset_device is not None and isinstance(t, torch.Tensor) and t.device != dataset_device:
            return t.to(dataset_device)
        return t

    tensors = [_mv(x_b), _mv(y_b), _mv(x_a), _mv(y_a)]
    has_aux = aux is not None
    if has_aux:
        tensors.append(_mv(aux))

    g = torch.Generator()
    g.manual_seed(seed)
    base = DataLoader(
        TensorDataset(*tensors),
        batch_size=batch_size,
        shuffle=True,
        generator=g,
        num_workers=num_workers,
        pin_memory=torch.cuda.is_available() and dataset_device is None,
        persistent_workers=num_workers > 0,
        prefetch_factor=2 if num_workers > 0 else None,
        worker_init_fn=_worker_init_fn if num_workers > 0 else None,
    )
    return AlignedJointLoader(base, has_aux)


# ============================================================
# DATA LOADING
# ============================================================
def load_category_data(state: str, embedding_engine: EmbeddingEngine) -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], int]:
    """Load category data. Returns (X, y, placeids, embedding_dim).

    placeids is None when the parquet predates Phase 2 (no 'placeid' column).
    Callers that require placeids (MTL user-level splits) must handle None by
    falling back to independent StratifiedKFold splits.
    """
    logger.info(f"Loading category data: {state}/{embedding_engine.value}")
    df = IoPaths.load_category(state, embedding_engine)

    df['label'] = _map_categories(df['category'])
    if 'placeid' in df.columns:
        placeids = df['placeid'].values.copy()
    else:
        logger.warning(
            "Category parquet for %s/%s has no 'placeid' column (pre-Phase-2 data). "
            "MTL user-level splits require regenerating input with the Phase 2 pipeline. "
            "Falling back to independent StratifiedKFold splits.",
            state, embedding_engine.value,
        )
        placeids = None
    df = df.drop(columns=['category'])

    # Infer embedding_dim from numeric columns in the artifact
    feature_cols = sorted([c for c in df.columns if c.isdigit()], key=int)
    embedding_dim = len(feature_cols)
    X = df[feature_cols].values.astype(np.float32)
    y = df['label'].values.astype(np.int64)

    logger.info(f"Category data: {X.shape} (dim={embedding_dim}), distribution: {_get_class_distribution(y)}")
    return X, y, placeids, embedding_dim


class StaticInputError(ValueError):
    """``--static-input-dir`` table refused: missing, or not the engine's places/labels."""


def static_input_sha256(static_input_dir) -> str:
    """sha256 (hex) of ``<static_input_dir>/category.parquet`` — the static table's identity."""
    import hashlib
    path = Path(static_input_dir) / "category.parquet"
    if not path.is_file():
        raise StaticInputError(f"--static-input-dir: {path} does not exist")
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_static_category_data(
    state: str, embedding_engine: EmbeddingEngine, static_input_dir,
) -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], int]:
    """The STATIC task's ``(X, y, placeids, embedding_dim)`` with the vectors read from
    ``<static_input_dir>/category.parquet`` (JISA per-task inputs).

    Only the vectors change. Rows, ``placeid`` and labels are the ENGINE category.parquet's
    (``load_category_data``), so the split — which reads labels and placeids only — is the
    unset run's split. Refused (``StaticInputError``) unless the override table has:

    * a ``placeid`` column whose SET equals the engine's (same places); when the two placeid
      sequences differ in order, both must be duplicate-free and the override rows are
      re-ordered into the engine's row order (by placeid);
    * a ``category`` column identical, row for row after that alignment, to the engine's
      (a leak fix must not change a label).

    Its vector width may differ from the engine's; the MTL path checks it against the
    sequential task's width (MTLnet has one ``feature_size`` for both encoders).
    """
    path = Path(static_input_dir) / "category.parquet"
    if not path.is_file():
        raise StaticInputError(f"--static-input-dir: {path} does not exist")
    X_eng, y, placeids, _eng_dim = load_category_data(state, embedding_engine)
    if placeids is None:
        raise StaticInputError(
            f"--static-input-dir: the engine category.parquet ({state}/{embedding_engine.value}) "
            f"has no 'placeid' column; the override cannot be checked against it")
    eng_cat = pd.read_parquet(IoPaths.get_category(state, embedding_engine),
                              columns=["category"])["category"].to_numpy()
    logger.info(f"Static input override: {path}")
    df = pd.read_parquet(path)
    for col in ("placeid", "category"):
        if col not in df.columns:
            raise StaticInputError(f"--static-input-dir: {path} has no '{col}' column")
    eng_pid = np.asarray(placeids).astype(str)
    st_pid = df["placeid"].to_numpy().astype(str)
    if len(st_pid) == len(eng_pid) and np.array_equal(st_pid, eng_pid):
        order = None
    else:
        e_set, s_set = set(eng_pid.tolist()), set(st_pid.tolist())
        if e_set != s_set:
            only_e, only_s = sorted(e_set - s_set), sorted(s_set - e_set)
            raise StaticInputError(
                f"--static-input-dir: {path} does not hold the engine's places: "
                f"{len(only_e)} placeid(s) only in the engine table (e.g. {only_e[:5]}), "
                f"{len(only_s)} only in the override (e.g. {only_s[:5]}). The override must "
                f"carry the same places; only the vectors may differ.")
        if len(e_set) != len(eng_pid) or len(s_set) != len(st_pid):
            raise StaticInputError(
                f"--static-input-dir: {path} lists the engine's places in another order and a "
                f"placeid repeats (engine {len(eng_pid)} rows/{len(e_set)} places, override "
                f"{len(st_pid)} rows/{len(s_set)} places); cannot align rows. Write the "
                f"override in the engine's row order.")
        order = pd.Index(st_pid).get_indexer(eng_pid)
        logger.info("Static input override: rows re-ordered into the engine's placeid order")
    st_cat = df["category"].to_numpy()
    if order is not None:
        st_cat = st_cat[order]
    bad = np.asarray(pd.Series(st_cat).astype(str).to_numpy() != pd.Series(eng_cat).astype(str).to_numpy())
    if bad.any():
        i = int(bad.argmax())
        raise StaticInputError(
            f"--static-input-dir: {path} labels differ from the engine category.parquet at "
            f"{int(bad.sum())} of {len(bad)} place(s) (first: placeid {eng_pid[i]} engine="
            f"{eng_cat[i]!r} override={st_cat[i]!r}). The static override may change vectors "
            f"only, never a label.")
    feature_cols = sorted([c for c in df.columns if c.isdigit()], key=int)
    embedding_dim = len(feature_cols)
    if embedding_dim == 0:
        raise StaticInputError(f"--static-input-dir: {path} has no vector columns")
    X = df[feature_cols].values.astype(np.float32)
    if order is not None:
        X = np.ascontiguousarray(X[order])
    logger.info(f"Static category data: {X.shape} (dim={embedding_dim}) from {path}")
    return X, y, placeids, embedding_dim


#: The per-place context table ``--static-extra-dir`` reads (``scripts/jisa/ctx_build.py``):
#: ``placeid`` (int64) + ``ctx_0 .. ctx_{D-1}`` (float32), one row per place of the static table.
STATIC_EXTRA_FILENAME = "ctx.parquet"
_CTX_COL = re.compile(r"^ctx_(\d+)$")


def static_extra_path(static_extra_dir) -> Path:
    return Path(static_extra_dir) / STATIC_EXTRA_FILENAME


def static_extra_columns(names) -> List[str]:
    """The ``ctx_<i>`` columns of a ctx table, in index order; refused unless they are exactly
    ``ctx_0 .. ctx_{D-1}`` (D >= 1). Reads names only (no vectors)."""
    idx = sorted(int(m.group(1)) for m in (_CTX_COL.match(str(c)) for c in names) if m)
    if not idx:
        raise StaticInputError(f"--static-extra-dir: no ctx_<i> columns in {list(names)[:8]}...")
    if idx != list(range(len(idx))):
        missing = sorted(set(range(idx[-1] + 1)) - set(idx))
        raise StaticInputError(
            f"--static-extra-dir: ctx columns are not ctx_0..ctx_{len(idx) - 1} "
            f"(found {len(idx)}, max index {idx[-1]}, missing e.g. {missing[:5]}, "
            f"duplicated: {len(idx) != len(set(idx))})")
    return [f"ctx_{i}" for i in idx]


def static_extra_identity(static_extra_dir) -> Tuple[str, int]:
    """``(sha256 hex of <dir>/ctx.parquet, D)`` -- the extra block's identity, from the file bytes
    and the parquet schema only (no vectors read)."""
    import hashlib
    import pyarrow.parquet as pq
    path = static_extra_path(static_extra_dir)
    if not path.is_file():
        raise StaticInputError(f"--static-extra-dir: {path} does not exist")
    names = pq.read_schema(path).names
    if "placeid" not in names:
        raise StaticInputError(f"--static-extra-dir: {path} has no 'placeid' column")
    dims = len(static_extra_columns(names))
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest(), dims


def load_static_extra(static_extra_dir, placeids) -> np.ndarray:
    """``[len(placeids), D]`` float32: row i is ``ctx(placeids[i])`` from ``<dir>/ctx.parquet``.

    Joined on ``placeid`` (compared as strings, as the MTL split does), never by row order.
    Refused (``StaticInputError``) when the file or its ``placeid`` column is missing, when the
    ctx columns are not ``ctx_0..ctx_{D-1}``, when a placeid repeats in the ctx table, when ANY
    static row finds no ctx row (the count is reported) or when a joined value is not finite.
    Extra ctx rows (places outside the static table) are ignored.
    """
    path = static_extra_path(static_extra_dir)
    if not path.is_file():
        raise StaticInputError(f"--static-extra-dir: {path} does not exist")
    if placeids is None:
        raise StaticInputError(
            "--static-extra-dir: the static table has no 'placeid' column; the ctx block is "
            "joined on placeid and cannot be attached")
    import pyarrow.parquet as pq
    names = pq.read_schema(path).names
    if "placeid" not in names:
        raise StaticInputError(f"--static-extra-dir: {path} has no 'placeid' column")
    cols = static_extra_columns(names)
    df = pd.read_parquet(path, columns=["placeid", *cols])
    ctx_pid = pd.Index(df["placeid"].to_numpy().astype(str))
    if ctx_pid.has_duplicates:
        dup = ctx_pid[ctx_pid.duplicated()].unique()
        raise StaticInputError(
            f"--static-extra-dir: {path} repeats {len(dup)} placeid(s) (e.g. {list(dup[:5])}); "
            f"one ctx row per place is required")
    st_pid = np.asarray(placeids).astype(str)
    order = ctx_pid.get_indexer(st_pid)
    missing = order < 0
    if missing.any():
        miss = np.unique(st_pid[missing])
        raise StaticInputError(
            f"--static-extra-dir: {int(missing.sum())} of {len(st_pid)} static row(s) "
            f"({len(miss)} place(s)) have no ctx row in {path} (e.g. placeid {list(miss[:5])}). "
            f"Every static place needs its ctx row.")
    X = np.ascontiguousarray(df[cols].to_numpy(dtype=np.float32)[order])
    bad = ~np.isfinite(X)
    if bad.any():
        rows = np.unique(np.nonzero(bad)[0])
        raise StaticInputError(
            f"--static-extra-dir: {path} has {int(bad.sum())} non-finite value(s) on "
            f"{len(rows)} static place(s) (e.g. placeid {list(st_pid[rows[:5]])})")
    logger.info(f"Static extra: {path} D={len(cols)}; {len(st_pid)} static rows joined on "
                f"placeid ({len(ctx_pid) - len(np.unique(order))} ctx row(s) unused)")
    return X


# ============================================================
# JISA --perfold-input-dir / --region-input-dir (per-fold tables; a region window tensor)
# ============================================================
#: ``<root>/fold{k}/input/{category,next}.parquet`` (per OUTER fold k, 0-based) and
#: ``<root>/fold{k}/region_input/next.parquet`` (``--region-input-dir perfold``).
PERFOLD_INPUT_SUBDIR = "input"
PERFOLD_REGION_SUBDIR = "region_input"
#: ``--region-input-dir`` value that reads the region tables from the per-fold root.
REGION_INPUT_PERFOLD = "perfold"
#: Non-vector columns a per-fold / region next table must carry (compared row for row).
_NEXT_ID_COLS = ("userid", "next_category")
_CAT_ID_COLS = ("placeid", "category")


class PerFoldInputError(StaticInputError):
    """``--perfold-input-dir`` / ``--region-input-dir`` table refused (missing, or not the
    engine's rows/ids/labels in the engine's order, or a width mismatch)."""


def perfold_table_path(root, fold: int, name: str) -> Path:
    """``<root>/fold{fold}/input/<name>`` (``name`` = ``category.parquet`` / ``next.parquet``)."""
    return Path(root) / f"fold{int(fold)}" / PERFOLD_INPUT_SUBDIR / name


def region_table_path(region_input_dir, fold: Optional[int] = None, perfold_root=None) -> Path:
    """The region window table: ``<dir>/next.parquet``, or with ``--region-input-dir perfold``
    ``<perfold_root>/fold{fold}/region_input/next.parquet``."""
    if str(region_input_dir) == REGION_INPUT_PERFOLD:
        if perfold_root is None or fold is None:
            raise PerFoldInputError(
                "--region-input-dir perfold reads <--perfold-input-dir>/fold{k}/region_input/"
                "next.parquet; it needs --perfold-input-dir")
        return Path(perfold_root) / f"fold{int(fold)}" / PERFOLD_REGION_SUBDIR / "next.parquet"
    return Path(region_input_dir) / "next.parquet"


def file_sha256(path) -> str:
    """sha256 (hex) of a file, streamed."""
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _vector_columns(names) -> List[str]:
    return sorted([c for c in names if str(c).isdigit()], key=int)


def table_width(path, kind: str) -> int:
    """Per-row (category) or per-step (next, ``/ SLIDE_WINDOW``) vector width, schema only."""
    import pyarrow.parquet as pq
    n = len(_vector_columns(pq.read_schema(path).names))
    if kind == "next":
        w = InputsConfig.SLIDE_WINDOW
        if n == 0 or n % w:
            raise PerFoldInputError(f"{path}: {n} vector column(s), not a positive multiple of "
                                    f"the window ({w})")
        return n // w
    if n == 0:
        raise PerFoldInputError(f"{path}: no vector columns")
    return n


def _compare_id_column(ref: pd.Series, other: pd.Series, col: str, what: str, path) -> None:
    a = ref.astype(str).to_numpy()
    b = other.astype(str).to_numpy()
    bad = a != b
    if bad.any():
        i = int(bad.argmax())
        raise PerFoldInputError(
            f"{what}: {path} differs from the engine table in '{col}' at {int(bad.sum())} of "
            f"{len(a)} row(s) (first at row {i}: engine={a[i]!r}, table={b[i]!r}). Only the "
            f"vectors may differ; rows, ids and labels must be the engine's, in its order.")


def verify_table_rows(engine_path, path, kind: str, *, what: str,
                      require_region: bool = False) -> int:
    """Refuse (``PerFoldInputError``) unless ``path`` holds the ENGINE table's rows in the
    engine's order; returns its vector width (``table_width``). Reads non-vector columns only.

    * ``kind="category"``: ``placeid`` and ``category`` identical row for row (same count, same
      placeid ORDER -- no re-ordering, unlike ``--static-input-dir``).
    * ``kind="next"``: ``userid`` and ``next_category`` identical row for row (same count, same
      (userid, window) order: the window is the row's position within its user's run), so the
      NaN-label drop and the split are the engine's. ``next_region``: when both tables carry it,
      identical; ``require_region`` (a 3-task run) refuses a table without it.

    Every other non-vector column the two tables share is compared too.
    """
    import pyarrow.parquet as pq
    path = Path(path)
    if not path.is_file():
        raise PerFoldInputError(f"{what}: {path} does not exist")
    names_e = pq.read_schema(engine_path).names
    names_o = pq.read_schema(path).names
    required = list(_CAT_ID_COLS if kind == "category" else _NEXT_ID_COLS)
    if kind == "next" and require_region:
        required.append(NEXT_REGION_COLUMN)
    missing = [c for c in required if c not in names_o]
    if missing:
        raise PerFoldInputError(f"{what}: {path} has no {missing} column(s)")
    shared = [c for c in names_o if not str(c).isdigit() and c in set(names_e)]
    for c in required:
        if c not in shared:
            raise PerFoldInputError(f"{what}: the engine table {engine_path} has no '{c}' column")
    ref = pd.read_parquet(engine_path, columns=shared, use_threads=False)
    oth = pd.read_parquet(path, columns=shared, use_threads=False)
    if len(ref) != len(oth):
        raise PerFoldInputError(
            f"{what}: {path} has {len(oth)} row(s), the engine table {engine_path} {len(ref)}; "
            f"the table must carry the engine's rows (only the vectors may differ).")
    for c in required + [c for c in shared if c not in required]:
        _compare_id_column(ref[c], oth[c], c, what, path)
    return table_width(path, kind)


#: Rows per parquet record batch read by ``load_table_vectors``.
_VECTOR_BATCH_ROWS = 1 << 16


def load_table_vectors(path, kind: str, *, n_rows: Optional[int] = None) -> np.ndarray:
    """The vector block of a per-fold / region table as float32, in row order.

    ``kind="next"``: ``[N_kept, 9 * D]`` after the SAME NaN-next_category drop as
    ``load_next_data`` (the table's labels equal the engine's, verified beforehand). Read in
    record batches (64k rows) straight into one preallocated array of the kept rows, so the host
    peak is ~1x the matrix + one batch (not the 2x of a DataFrame ``.values`` copy). Values are
    cast column-wise to float32, as ``load_next_data``'s ``.astype(np.float32)``. ``n_rows``: the
    expected row count after the drop (refused otherwise)."""
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(path)
    cols = _vector_columns(pf.schema_arrow.names)
    n_all = int(pf.metadata.num_rows)
    keep = None
    if kind == "next":
        labels = pd.read_parquet(path, columns=["next_category"],
                                 use_threads=False)["next_category"]
        keep = ~_map_categories(labels).isna().to_numpy()
        if keep.all():
            keep = None
    out = np.empty((n_all if keep is None else int(keep.sum()), len(cols)), dtype=np.float32)
    src = dst = 0
    for batch in pf.iter_batches(batch_size=_VECTOR_BATCH_ROWS, columns=cols, use_threads=False):
        m = batch.num_rows
        kb = None if keep is None else keep[src:src + m]
        mk = m if kb is None else int(kb.sum())
        for j, c in enumerate(cols):
            v = batch.column(batch.schema.get_field_index(c)).to_numpy(
                zero_copy_only=False).astype(np.float32, copy=False)
            out[dst:dst + mk, j] = v if kb is None else v[kb]
        src += m
        dst += mk
    if n_rows is not None and len(out) != int(n_rows):
        raise PerFoldInputError(f"{path}: {len(out)} row(s) after the label drop, expected {n_rows}")
    return out


class POIDatasetWithRegion(Dataset):
    """Next-task dataset that also carries the region slot's OWN window tensor
    (``--region-input-dir``): yields ``(x, x_region, y)``. Row ``i`` of ``x_region`` is the
    region table's window for row ``i`` of ``x`` (same rows, verified). Built only when the
    option is set; every other loader keeps ``POIDataset`` (2-tuples)."""

    def __init__(self, features: torch.Tensor, region_features: torch.Tensor,
                 targets: torch.Tensor, device: Optional[torch.device] = None):
        if not (len(features) == len(region_features) == len(targets)):
            raise ValueError(f"length mismatch: features={len(features)} "
                             f"region_features={len(region_features)} targets={len(targets)}")
        if tuple(features.shape) != tuple(region_features.shape):
            raise ValueError(f"region window tensor {tuple(region_features.shape)} != the next "
                             f"window tensor {tuple(features.shape)} (one feature_size)")
        mv = (lambda t: t.to(device) if t.device != device else t) if device is not None else (
            lambda t: t if t.device.type == 'cpu' else t.cpu())
        self.features = mv(features)
        self.region_features = mv(region_features)
        self.targets = mv(targets)

    def __len__(self) -> int:
        return len(self.features)

    def __getitem__(self, idx: int):
        return self.features[idx], self.region_features[idx], self.targets[idx]

    def __getitems__(self, indices):
        idx = _batch_index(indices, self.features.device)
        return (self.features.index_select(0, idx),
                self.region_features.index_select(0, idx),
                self.targets.index_select(0, idx))


def _pad_last_axis(x: torch.Tensor, extra: int) -> torch.Tensor:
    """``x`` with ``extra`` zero columns appended on the LAST axis (a new contiguous tensor).

    The ``--static-extra-dir`` pad of the sequential task: its own encoder sees the ctx block's
    slots as exact zeros. Built here, in memory, never on disk."""
    out = torch.zeros(*x.shape[:-1], x.shape[-1] + int(extra), dtype=x.dtype)
    out[..., : x.shape[-1]] = x
    return out


def _guard_cpu_resident_ram(n_rows: int, num_features: int, *, where: str) -> None:
    """Fail-loud CPU-RAM guard for loading a CPU-resident next/MTL dataset.

    Estimates ~2x the [N, num_features] float32 matrix (the ``.values`` copy plus
    the parquet-backed DataFrame / downstream tensors) and raises a clear error if
    it would exceed available RAM minus head-room, rather than OOM-killing the box.
    No-op when psutil is unavailable or the estimate fits. Head-room is the env
    ``MTL_RAM_HEADROOM_GB`` (default 16 GB) — the SAME knob the build guard uses.
    """
    try:
        import psutil
    except Exception:
        return
    headroom_gb = float(os.environ.get("MTL_RAM_HEADROOM_GB", "16"))
    est_gb = 2 * n_rows * num_features * 4 / (1024 ** 3)
    avail_gb = psutil.virtual_memory().available / (1024 ** 3)
    if est_gb > (avail_gb - headroom_gb):
        raise MemoryError(
            f"{where}: CPU-resident next dataset needs ~{est_gb:.1f} GB "
            f"(n_rows={n_rows}, num_features={num_features}) but only "
            f"{avail_gb:.1f} GB is available (head-room {headroom_gb:.1f} GB). "
            f"This usually means an oversized (e.g. stride-1 large-state) build. "
            f"Use a smaller config or rebuild at the default stride. Override "
            f"head-room via MTL_RAM_HEADROOM_GB."
        )


def _guard_mtl_check2hgi_ram(
    n_rows: int, num_features: int, n_region_towers: int, *, where: str
) -> None:
    """Fail-loud CPU-RAM guard for the check2hgi-MTL dataset construction.

    Unlike ``_guard_cpu_resident_ram`` (which models only the single ``load_next_data``
    matrix), this path holds, SIMULTANEOUSLY and with no ``del`` between them: the ``X``
    matrix, the ``x_checkin`` tensor, one ``[N, 9, D]`` region tensor per region tower
    (``task_a``/``task_b`` set to "region"/"concat"), AND a per-fold train+val slice of
    each. We model the peak as ``matrix × (1 + 2.5·(1 + n_region_towers))`` float32
    copies (X + checkin + region towers + ~1.5× per-fold slices) and raise BEFORE the
    big tensors are built if it would exceed available RAM minus head-room — so an
    oversized (e.g. stride-1 large-state, 2.9M-row CA) overlap load FAILS LOUD with a
    clear message instead of OOM-killing the box. Head-room via ``MTL_RAM_HEADROOM_GB``.
    """
    try:
        import psutil
    except Exception:
        return
    headroom_gb = float(os.environ.get("MTL_RAM_HEADROOM_GB", "16"))
    matrix_gb = n_rows * num_features * 4 / (1024 ** 3)
    # Post-fix model (lazy per-fold construction + FoldData.x dropped). The
    # resident set is now: the base master tensors (X + one region tower per
    # "region"/"concat" slot ⇒ matrix × (1+towers)) PLUS exactly ONE fold's
    # train+val slices live at a time (≈ matrix × (1+towers), since train+val
    # together ≈ full N once). With a temporaries margin: matrix × (1+towers) × 2.5.
    # Calibrated to the MEASURED post-fix peak: CA overlap (matrix 6.3 GB, towers=1,
    # auto dataset-device) peaked at 49 GB host RSS while training fold-1 → coefficient
    # ≈ 49/(6.3·2) ≈ 3.9; use 4.0. ⇒ CA ≈ 50 GB, TX ≈ 66 GB, FL ≈ 22 GB, non-overlap
    # ≈ 5-6 GB. (Pre-fix this path held ALL n_splits folds at once → ~126 GB at CA →
    # OOM-killed the box; the lazy build + dropped FoldData.x removed that.)
    # Err toward over-estimating: a false raise never kills the box, a false PASS can.
    est_gb = matrix_gb * (1 + max(0, n_region_towers)) * 4.0
    avail_gb = psutil.virtual_memory().available / (1024 ** 3)
    logger.info(
        "check2hgi-MTL host-RAM estimate: ~%.1f GB (n_rows=%d, feat=%d, "
        "region_towers=%d), avail=%.1f GB, head-room=%.1f GB",
        est_gb, n_rows, num_features, n_region_towers, avail_gb, headroom_gb,
    )
    if est_gb > (avail_gb - headroom_gb):
        raise MemoryError(
            f"{where}: check2hgi-MTL dataset construction would need ~{est_gb:.1f} GB "
            f"peak host RAM (n_rows={n_rows}, feat={num_features}, "
            f"region_towers={n_region_towers}) but only {avail_gb:.1f} GB is available "
            f"(head-room {headroom_gb:.1f} GB). This is the stride-1 large-state overlap "
            f"load (CA/TX ~3M rows). Run with MTL_DATASET_CPU=1 on a host with more RAM, "
            f"subsample the engine, or use the non-overlap build. The GPU is NOT the "
            f"limit here (per-batch footprint is N-independent) — this is host memory. "
            f"Override head-room via MTL_RAM_HEADROOM_GB."
        )


def _warn_if_ungated_overlap(state, embedding_engine) -> None:
    """Train-time guard: the overlap windowing (stride==1) is GATED by default
    (``emit_tail=False``). A *manual* ungated rebuild (``emit_tail=True``) can be
    left stale on disk and silently train on the wrong windowing. Read the
    build-provenance sidecar and WARN loudly if an overlap engine is ungated;
    ``MTL_STRICT=1`` hard-fails. No-op for non-overlap / missing sidecar.
    """
    try:
        sidecar = IoPaths.get_next(state, embedding_engine).parent / "next_build_provenance.json"
        if not sidecar.exists():
            return
        prov = json.loads(sidecar.read_text())
        if prov.get("stride") == 1:
            problems = []
            if prov.get("emit_tail") is True:
                problems.append("emit_tail=True (ungated — board windowing is GATED)")
            if prov.get("min_sequence_length") not in (None, 10):
                problems.append(
                    f"min_sequence_length={prov.get('min_sequence_length')} "
                    f"(board overlap windowing is min_seq=10)"
                )
            if problems:
                msg = (
                    f"non-board overlap engine {embedding_engine.value}/{state}: "
                    + "; ".join(problems)
                    + f". Rebuild board-correct with "
                    f"`python scripts/mtl_improvement/build_overlap_probe_engine.py {state} 1` "
                    f"(stride=1, gated, min_seq=10) unless intentionally testing a variant."
                )
                if os.environ.get("MTL_STRICT") == "1":
                    raise ValueError(msg)
                logger.warning("[board-overlap guard] %s", msg)
    except ValueError:
        raise
    except Exception:
        pass  # provenance check is best-effort; never break a load


def load_next_data(
    state: str, embedding_engine: EmbeddingEngine
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """Load next-POI data. Returns (X, y, userids, embedding_dim)."""
    logger.info(f"Loading next-POI data: {state}/{embedding_engine.value}")
    _warn_if_ungated_overlap(state, embedding_engine)
    df = IoPaths.load_next(state, embedding_engine)

    df['label'] = _map_categories(df['next_category'])
    # Ensure userid is int (may be stored as string in parquet)
    userids = df['userid'].astype(int).values.copy()
    df = df.drop(columns=['userid', 'next_category'])

    nan_count = df['label'].isna().sum()
    if nan_count > 0:
        logger.warning(f"Dropping {nan_count} rows with NaN labels")
        valid_mask = ~df['label'].isna()
        df = df[valid_mask]
        userids = userids[valid_mask.values]

    # Infer dimensions from numeric columns in the artifact
    feature_cols = sorted([c for c in df.columns if c.isdigit()], key=int)
    num_features = len(feature_cols)
    slide_window = InputsConfig.SLIDE_WINDOW
    embedding_dim = num_features // slide_window

    # CPU-RAM guard (fail-loud): the .values.astype(float32) below materialises a
    # second full [N, num_features] float32 matrix alongside the parquet-backed
    # DataFrame; downstream fold tensors hold another copy. A too-big CPU-resident
    # next dataset (e.g. an accidental stride-1 large-state build) would OOM the
    # box silently. Estimate ~2x the float32 matrix and raise a clear error rather
    # than letting the host run out of RAM. Headroom via MTL_RAM_HEADROOM_GB.
    _guard_cpu_resident_ram(len(df), num_features, where="load_next_data")

    X = df[feature_cols].values.astype(np.float32)
    y = df['label'].values.astype(np.int64)

    logger.info(f"Next-POI data: {X.shape} (dim={embedding_dim}, window={slide_window}), distribution: {_get_class_distribution(y)}")
    return X, y, userids, embedding_dim


def load_row_ids(
    state: str, embedding_engine: EmbeddingEngine, source: str
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-row ids for the row space a fold splitter indexes (JISA prediction export).

    Returns ``(ids, window_ids, labels)``, three int64 arrays aligned with the arrays
    ``load_next_data`` / ``load_category_data`` return — so ``ids[val_idx]`` are the ids of
    exactly the rows a fold evaluates. Reads only the id + label columns (no features).

    * ``source="next"``: ``ids`` = userid; ``labels`` = mapped next_category. The NaN-label
      rows that ``load_next_data`` drops are dropped here identically, so positions are
      post-drop. ``window_ids`` = each kept row's 0-based position in next.parquet AS STORED
      ON DISK (i.e. the pre-drop row number) — the NaN-drop shift is undone here, so a
      window_id names the parquet row that was actually evaluated; with no NaN rows it equals
      the post-drop position.
    * ``source="category"``: ``ids`` = placeid cast to int64 (fails loudly when absent or not
      integer-valued); ``window_ids`` = row position in category.parquet (nothing is dropped).
    """
    if source == "next":
        path = IoPaths.get_next(state, embedding_engine)
        df = pd.read_parquet(path, columns=["userid", "next_category"])
        label = _map_categories(df["next_category"])
        keep = ~label.isna().values
        ids = df["userid"].astype(int).values[keep].astype(np.int64)
        window_ids = np.flatnonzero(keep).astype(np.int64)
        labels = label.values[keep].astype(np.int64)
        return ids, window_ids, labels
    if source == "category":
        path = IoPaths.get_category(state, embedding_engine)
        df = pd.read_parquet(path)
        if "placeid" not in df.columns:
            raise ValueError(
                f"{path} has no 'placeid' column; the category prediction export needs it "
                f"as the row id (userid := placeid). Regenerate the input with placeid."
            )
        try:
            ids = df["placeid"].astype(np.int64).values
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"{path}: placeid is not integer-valued ({df['placeid'].dtype}); the mtlcheck "
                f"schema needs an int64 cluster id."
            ) from exc
        window_ids = np.arange(len(df), dtype=np.int64)
        labels = _map_categories(df["category"]).values.astype(np.int64)
        return ids, window_ids, labels
    raise ValueError(f"unknown row-id source {source!r} (expected 'next' or 'category')")


#: JISA W2.3 — the next_region label column the W2.1 builder adds to next.parquet (int64,
#: ``-1`` = target POI outside every region; such rows are KEPT, never dropped, so the
#: region label stays paired with the next_category window) and the region-map sidecar,
#: written by the same builder NEXT TO next.parquet (``IoPaths.get_next(...).parent``), whose
#: ``n_regions`` key (= ``poi_to_region.max() + 1``, identical for every arm of a state) sizes
#: the region head.
NEXT_REGION_COLUMN = "next_region"
NEXT_REGION_MAP_JSON = "next_region_map.json"


def next_region_map_path(state: str, embedding_engine: EmbeddingEngine) -> Path:
    """The region-map json that carries ``n_regions`` (sibling of next.parquet)."""
    return Path(IoPaths.get_next(state, embedding_engine)).parent / NEXT_REGION_MAP_JSON


def load_n_regions(state: str, embedding_engine: EmbeddingEngine) -> int:
    """``n_regions`` from the region-map json (fails loudly when absent or malformed)."""
    path = next_region_map_path(state, embedding_engine)
    if not path.exists():
        raise FileNotFoundError(
            f"next_region task: region map {path} not found; build the next_region labels "
            f"(W2.1, src/data/inputs/regions.py) for {state}/{embedding_engine.value} first."
        )
    with open(path) as f:
        data = json.load(f)
    n = data.get("n_regions") if isinstance(data, dict) else None
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise ValueError(f"{path}: 'n_regions' must be a positive int, got {n!r}")
    return int(n)


def load_next_region_labels(
    state: str, embedding_engine: EmbeddingEngine, n_regions: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """``(next_region, userids)``, int64, aligned row-for-row with ``load_next_data``.

    Reads only ``userid`` / ``next_category`` / ``next_region`` from next.parquet and applies
    the SAME NaN-next_category mask ``load_next_data`` drops with, so row ``i`` here is row
    ``i`` of the next task (the userids are returned so the caller can prove it). Fails loudly
    when the column is missing, holds NaN / non-integers, or leaves ``[-1, n_regions)``.
    """
    import pyarrow.parquet as pq

    path = IoPaths.get_next(state, embedding_engine)
    if NEXT_REGION_COLUMN not in pq.read_schema(path).names:
        raise ValueError(
            f"{path} has no '{NEXT_REGION_COLUMN}' column; the next_region task (task_c) needs "
            f"the region label per next window (W2.1 builder). Regenerate the next input."
        )
    df = pd.read_parquet(path, columns=["userid", "next_category", NEXT_REGION_COLUMN])
    keep = ~_map_categories(df["next_category"]).isna().values
    raw = df[NEXT_REGION_COLUMN]
    if raw.isna().any():
        raise ValueError(f"{path}: '{NEXT_REGION_COLUMN}' has NaN; unmapped targets must be -1")
    values = raw.to_numpy()
    region = values.astype(np.int64)
    if not np.array_equal(region, values):
        raise ValueError(f"{path}: '{NEXT_REGION_COLUMN}' is not integer-valued ({raw.dtype})")
    region = region[keep]
    if region.size and int(region.min()) < -1:
        raise ValueError(f"{path}: '{NEXT_REGION_COLUMN}' has ids < -1 (min {int(region.min())})")
    if n_regions is not None and region.size and int(region.max()) >= n_regions:
        raise ValueError(
            f"{path}: '{NEXT_REGION_COLUMN}' max {int(region.max())} >= n_regions {n_regions} "
            f"(region map json and next.parquet disagree)"
        )
    userids = df["userid"].astype(int).values[keep]
    return region, userids


# ============================================================
# SERIALIZATION
# ============================================================
def save_folds(serializable: SerializableFolds, save_dir: Path) -> Path:
    save_dir = Path(save_dir)
    save_dir.mkdir(parents=True, exist_ok=True)
    filename = f"folds_{time.strftime('%Y%m%d_%H%M%S')}.pt"
    save_path = save_dir / filename

    save_dict = {
        'created_at': serializable.created_at,
        'config': serializable.config.__dict__,
        'task_tensors': {
            task.value: {'x': t.x, 'y': t.y}
            for task, t in serializable.task_tensors.items()
        },
        'fold_indices': {
            task.value: [
                {'fold_idx': idx.fold_idx, 'train': idx.train_indices, 'val': idx.val_indices}
                for idx in indices
            ]
            for task, indices in serializable.fold_indices.items()
        },
    }

    torch.save(save_dict, save_path)
    logger.info(f"Folds saved to {save_path}")
    return save_path


def load_folds(path: Path) -> SerializableFolds:
    save_dict = torch.load(path, weights_only=False)
    config = FoldConfig(**save_dict['config'])

    task_tensors = {
        TaskType(task): TaskTensors(TaskType(task), t['x'], t['y'])
        for task, t in save_dict['task_tensors'].items()
    }

    fold_indices = {
        TaskType(task): [
            FoldIndices(idx['fold_idx'], idx['train'], idx['val'])
            for idx in indices
        ]
        for task, indices in save_dict['fold_indices'].items()
    }

    logger.info(f"Folds loaded from {path}")
    return SerializableFolds(task_tensors, fold_indices, config, save_dict['created_at'])


def rebuild_dataloaders(
        serialized: SerializableFolds,
        batch_size: Optional[int] = None,
        use_weighted_sampling: Optional[bool] = None,
        inner_split_seed: Optional[int] = None,
        inner_groups: Optional[Dict[TaskType, Optional[np.ndarray]]] = None,
) -> Dict[int, FoldResult]:
    """Rebuild per-fold loaders from a frozen fold cache.

    JISA ``--inner-validation`` (both default None = off, unchanged): for every task KEY in
    ``inner_groups`` carve an inner-validation set out of each fold's training block with
    ``carve_inner_validation`` (value = per-row groups in the cache's row space, or None for
    StratifiedKFold over rows), record it on the cache's ``FoldIndices.inner_val_indices`` and
    build the train loader over the remaining rows. Tasks not in ``inner_groups`` are untouched.
    """
    if (inner_split_seed is None) != (inner_groups is None):
        raise ValueError("inner_split_seed and inner_groups go together")
    # JISA W2.3: a 3-task (next_region) split is never rebuilt from a frozen cache — the cache
    # stores no region map / alignment proof and the NEXT->category task mapping below has no
    # third slot. Regenerate it (``--no-folds-cache`` / ``--split-seed``) instead.
    if TaskType.NEXT_REGION in serialized.task_tensors or any(
            t.y.dim() != 1 for t in serialized.task_tensors.values()):
        raise ValueError(
            "rebuild_dataloaders: this frozen fold cache holds a 3-task (next_region) split; "
            "frozen caches are 2-task only. Regenerate the split on the fly "
            "(--no-folds-cache or --split-seed)."
        )
    config = serialized.config
    batch_size = batch_size or config.batch_size
    use_weighted = use_weighted_sampling if use_weighted_sampling is not None else config.use_weighted_sampling

    fold_results: Dict[int, FoldResult] = {}
    tasks = list(serialized.task_tensors.keys())
    n_folds = len(serialized.fold_indices[tasks[0]])

    for fold_idx in range(n_folds):
        fold_result = FoldResult()

        for task in tasks:
            tensors = serialized.task_tensors[task]
            indices = serialized.fold_indices[task][fold_idx]

            fit_idx, inner_idx = indices.train_indices, None
            if inner_groups is not None and task in inner_groups:
                fit_idx, inner_idx = carve_inner_validation(
                    indices.train_indices, tensors.y.cpu().numpy(), inner_groups[task],
                    inner_split_seed=inner_split_seed)
                indices.inner_val_indices = inner_idx

            train_x, train_y = tensors.x[fit_idx], tensors.y[fit_idx]
            val_x, val_y = tensors.x[indices.val_indices], tensors.y[indices.val_indices]
            inner_kwargs = {}
            if inner_idx is not None:
                inner_kwargs = {
                    "inner_val": FoldData(
                        _create_dataloader(tensors.x[inner_idx], tensors.y[inner_idx],
                                           batch_size, False, False, config.seed),
                        tensors.x[inner_idx], tensors.y[inner_idx]),
                    "inner_val_idx": inner_idx,
                    "inner_train_idx": fit_idx,
                }

            task_data = TaskFoldData(
                train=FoldData(
                    _create_dataloader(train_x, train_y, batch_size, True, use_weighted, config.seed),
                    train_x, train_y
                ),
                val=FoldData(
                    _create_dataloader(val_x, val_y, batch_size, False, False, config.seed),
                    val_x, val_y
                ),
                val_idx=indices.val_indices,
                **inner_kwargs,
            )

            if task == TaskType.NEXT:
                fold_result.next = task_data
            else:
                fold_result.category = task_data

        fold_results[fold_idx] = fold_result
        gc.collect()

    return fold_results


def _classify_pois(poi_users, train_users, val_users):
    """Partition POIs by which user-set(s) visited them (legacy-MTL category split).

    A POI seen by both a train user and a val user is ``ambiguous``; otherwise it is
    ``train_exclusive`` / ``val_exclusive``. This is the user-isolation leak guard:
    category-val POIs are val-exclusive only, so a val POI never leaks into train.
    Returns ``(train_exclusive, val_exclusive, ambiguous)`` lists in ``poi_users``
    iteration order.
    """
    train_exclusive, val_exclusive, ambiguous = [], [], []
    for poi, visitors in poi_users.items():
        in_train = bool(visitors & train_users)
        in_val = bool(visitors & val_users)
        if in_train and in_val:
            ambiguous.append(poi)
        elif in_train:
            train_exclusive.append(poi)
        elif in_val:
            val_exclusive.append(poi)
    return train_exclusive, val_exclusive, ambiguous


#: JISA ``--inner-validation`` (mtlcheck EVALUATION_PROTOCOL §2): the inner-validation set is ONE
#: fold of an 8-way split of each outer fold's training block — 1/8 of the 80 % development block,
#: i.e. ~10 % of all users (70 / 10 / 20).
INNER_N_SPLITS = 8


def carve_inner_validation(train_idx, labels, groups=None, *, inner_split_seed: int,
                           n_splits: int = INNER_N_SPLITS) -> Tuple[np.ndarray, np.ndarray]:
    """Split an outer training block into ``(fit_idx, inner_val_idx)`` (JISA ``--inner-validation``).

    Mirrors ``mtlcheck.data.splits.build_inner``: the FIRST fold of
    ``StratifiedGroupKFold(n_splits, shuffle=True, random_state=inner_split_seed)`` over the block,
    stratified on ``labels[block]`` and grouped on ``groups[block]`` (users), is the inner set.
    ``groups=None`` (static category task, one row per place: the sample unit IS the place) uses
    ``StratifiedKFold`` with the same seed instead. Both outputs are subsets of ``train_idx`` in its
    order; they are disjoint, cover it, and — when grouped — share no group. Draws no global RNG.
    """
    block = np.asarray(train_idx)
    y = np.asarray(labels)[block]
    if y.ndim == 2:
        # A stacked [N, 2] next label (JISA W2.3, col 1 = next_region): stratify on the
        # next_category column, exactly as the 2-task split does. 1-D labels: unchanged.
        y = y[:, 0]
    if groups is None:
        splitter = StratifiedKFold(n_splits=n_splits, shuffle=True,
                                   random_state=int(inner_split_seed))
        it = splitter.split(np.zeros(len(block)), y)
    else:
        g = np.asarray(groups)[block]
        splitter = StratifiedGroupKFold(n_splits=n_splits, shuffle=True,
                                        random_state=int(inner_split_seed))
        it = splitter.split(np.zeros(len(block)), y, groups=g)
    fit_rel, inner_rel = next(iter(it))
    fit_idx, inner_idx = block[fit_rel], block[inner_rel]
    if groups is not None:
        shared = np.intersect1d(np.asarray(groups)[fit_idx], np.asarray(groups)[inner_idx])
        if shared.size:
            raise ValueError(f"inner validation: {shared.size} groups span fit and inner-val rows")
    return fit_idx, inner_idx


def _carve_inner_category_by_poi(train_cat_idx, cat_placeids_str, cat_train_pois, poi_users,
                                 fit_users, inner_users) -> Tuple[np.ndarray, np.ndarray]:
    """Legacy-MTL category inner split: the outer POI user-isolation rule, one level down.

    Among the outer category-train POIs (train-exclusive + ambiguous), a POI goes to the inner
    validation set only when NO fit (inner-train) user visited it — i.e. it is visited by inner-val
    users only, within the development block; a POI visited by both fit and inner users is
    "ambiguous" and stays in training, exactly as ``_classify_pois`` does for the outer split. So
    no inner-val POI is ever trained on, and the inner-val POIs are a subset of the outer training
    block (never an outer-val POI). Every outer category-train POI was visited by some development
    user, so the two outputs partition ``train_cat_idx``.
    """
    restricted = {p: poi_users[p] for p in cat_train_pois}
    fit_excl, inner_excl, ambiguous = _classify_pois(restricted, fit_users, inner_users)
    block = np.asarray(train_cat_idx)
    block_pois = cat_placeids_str[block]
    fit_idx = block[np.isin(block_pois, [str(p) for p in (*fit_excl, *ambiguous)])]
    inner_idx = block[np.isin(block_pois, [str(p) for p in inner_excl])]
    if len(fit_idx) + len(inner_idx) != len(block):
        raise ValueError(
            f"legacy-MTL category inner split does not partition the training block "
            f"({len(fit_idx)} + {len(inner_idx)} != {len(block)})")
    return fit_idx, inner_idx


def fit_indices(fold_indices: "FoldIndices") -> np.ndarray:
    """Rows the train loader iterates: ``train_indices`` minus the inner-validation rows (if any)."""
    if fold_indices.inner_val_indices is None:
        return np.asarray(fold_indices.train_indices)
    return np.setdiff1d(fold_indices.train_indices, fold_indices.inner_val_indices)


def _resolve_task_input(input_type, state, embedding_engine, x_checkin,
                        expect_userids=None):
    """Pick a task slot's input tensor for the check2hgi-MTL fold creator.

    ``checkin`` → the shared ``x_checkin`` (no region-sequence build → bit-equivalent to the
    legacy checkin-only path when both slots are checkin); ``region`` → the region-embedding
    sequence (``REGION_EMB_ENGINE`` env overrides the region engine while ``embedding_engine``
    drives the windowing); ``concat`` → checkin ⊕ region. Lazy region-sequence import so
    non-region engines don't pay the cost. ``expect_userids`` (pipeline_audit
    2026-07-01, V2) threads next.parquet's userids into the region-sequence
    builder for a per-row alignment guard against a stale sequences_next.parquet.
    """
    if input_type == "checkin":
        return x_checkin
    from data.inputs.region_sequence import (
        build_region_sequence_tensor,
        build_concat_sequence_tensor,
    )
    if input_type == "region":
        import os as _os
        _re = _os.environ.get("REGION_EMB_ENGINE")
        _reg_eng = EmbeddingEngine(_re) if _re else embedding_engine
        return build_region_sequence_tensor(state, region_engine=_reg_eng,
                                            seq_engine=embedding_engine,
                                            expect_userids=expect_userids)
    if input_type == "concat":
        return build_concat_sequence_tensor(state, x_checkin,
                                            seq_engine=embedding_engine,
                                            expect_userids=expect_userids)
    raise ValueError(f"Unknown input_type: {input_type}")


def _load_and_validate_check2hgi_data(state, embedding_engine, task_set):
    """Load + validate the check2hgi-MTL inputs (next.parquet + next_region.parquet).

    Returns ``(X, y_cat, userids, next_dim, y_region, y_last_region|None, use_aux)``.
    The userid CONTENT-equality guard is load-bearing: row-count parity is necessary but
    NOT sufficient — a stale next_region.parquet from a different windowing can have the
    same row count yet a different per-row user/order, silently mis-pairing every (X,region)
    row. ``use_aux`` fires for the ``next_getnext_hard*`` / ``next_stan_flow*`` heads (which
    read ``last_region_idx`` via aux_side_channel); the champion-G ``next_stan_flow_dualtower``
    MUST be listed or use_aux=False → the α·log_T prior + log_T-KD branch silently no-op.
    """
    X, y_cat, userids, next_dim = load_next_data(state, embedding_engine)

    region_df = IoPaths.load_next_region(state, embedding_engine)
    if len(region_df) != len(X):
        raise ValueError(
            f"next_region.parquet rows ({len(region_df)}) disagree with "
            f"next.parquet rows ({len(X)}) for {state}. Regenerate both."
        )
    if "userid" not in region_df.columns:
        # pipeline_audit 2026-07-01 (V7) — hard-fail instead of silently
        # degrading to row-count-only parity: a stale next_region.parquet
        # lacking userid but matching the row count would mis-pair every
        # (X, region-label) row — the exact failure this guard exists for.
        # Every current on-disk artifact carries userid (verified 18/18).
        raise ValueError(
            f"next_region.parquet for {state} has no 'userid' column — cannot "
            f"verify row alignment with next.parquet (row-count parity alone "
            f"is NOT sufficient). Regenerate via "
            f"`python scripts/regenerate_next_region.py --state {state}`."
        )
    region_uids = region_df["userid"].astype(int).to_numpy()
    if not np.array_equal(region_uids, userids):
        raise ValueError(
            f"next_region.parquet userid column is not row-aligned with "
            f"next.parquet for {state} (same row count but different "
            f"per-row userids — a stale/cross-windowing region file). "
            f"Regenerate both from the SAME sequences via "
            f"`python scripts/regenerate_next_region.py --state {state}`."
        )
    y_region = region_df["region_idx"].to_numpy(dtype=np.int64)

    task_b_head = (
        getattr(getattr(task_set, "task_b", None), "head_factory", None)
        if task_set is not None else None
    )
    # Keep in sync with _HEADS_REQUIRING_AUX in scripts/p1_region_head_ablation.py.
    _HEADS_REQUIRING_AUX_MTL = {
        "next_getnext_hard", "next_getnext_hard_hsm",       # legacy aliases
        "next_stan_flow", "next_stan_flow_hsm",             # paper-facing names
        "next_stan_flow_dualtower",                         # champion-G dual-tower
    }
    use_aux = task_b_head in _HEADS_REQUIRING_AUX_MTL
    y_last_region = None
    if use_aux:
        if "last_region_idx" not in region_df.columns:
            raise ValueError(
                f"next_region.parquet for {state} is missing the "
                f"'last_region_idx' column required by head "
                f"{task_b_head!r}. Regenerate via "
                f"`python scripts/regenerate_next_region.py --state {state}`."
            )
        y_last_region = region_df["last_region_idx"].to_numpy(dtype=np.int64)

    # Free the (large) region DataFrame before the [N,9,D] tensors (CA overlap ~7.6 GB).
    del region_df
    return X, y_cat, userids, next_dim, y_region, y_last_region, use_aux


# ============================================================
# FOLD CREATOR
# ============================================================
class FoldCreator:
    def __init__(
            self,
            task_type: TaskType,
            n_splits: int = 5,
            batch_size: int = 2048,
            seed: int = 42,
            use_weighted_sampling: bool = False,
            task_set: Optional[object] = None,
            task_a_input_type: str = "checkin",
            task_b_input_type: str = "checkin",
            aligned_pairing: bool = False,
            lazy_single_task: bool = False,
            split_seed: Optional[int] = None,
            inner_validation: bool = False,
            inner_split_seed: Optional[int] = None,
            static_input_dir: Optional[str] = None,
            static_extra_dir: Optional[str] = None,
            perfold_input_dir: Optional[str] = None,
            region_input_dir: Optional[str] = None,
    ):
        self.task_type = task_type
        # JISA ``--static-input-dir`` (default None = off: the static task reads the engine's
        # category.parquet, unchanged). Set: the STATIC task's vectors come from
        # ``<dir>/category.parquet`` (``load_static_category_data``: same places, same labels,
        # engine row order); the sequential task and the split are untouched. Static-task paths
        # only (CATEGORY, legacy MTL); refused on NEXT and the check2hgi MTL track.
        if static_input_dir and task_type not in (TaskType.CATEGORY, TaskType.MTL):
            raise ValueError(
                f"static_input_dir is only meaningful for a static (category.parquet) task "
                f"(category, legacy mtl); got {task_type.value}")
        self.static_input_dir = str(static_input_dir) if static_input_dir else None
        # JISA ``--static-extra-dir`` (default None = off: nothing below changes). Set: the STATIC
        # task's X becomes ``[X_static || ctx(placeid)]`` (``load_static_extra``, joined on
        # placeid, D = the ctx width), with or without ``static_input_dir``. On legacy MTL the
        # SEQUENTIAL task's X (and the next_region slot, which shares its tensor) is zero-padded
        # on the last axis by D in memory (``_pad_last_axis``) so both encoders keep ONE
        # ``feature_size``: the zero columns are inert for the sequential encoder's output (they
        # only widen its first Linear). The ctx block is static-only by design: co-visit/next
        # context aggregates the sequential target, so it must never reach the sequential task.
        if static_extra_dir and task_type not in (TaskType.CATEGORY, TaskType.MTL):
            raise ValueError(
                f"static_extra_dir is only meaningful for a static (category.parquet) task "
                f"(category, legacy mtl); got {task_type.value}")
        self.static_extra_dir = str(static_extra_dir) if static_extra_dir else None
        self.static_extra_dims: Optional[int] = None  # D, set when the static task loads
        self.static_task_width: Optional[int] = None  # the static X's width, set on load
        # JISA ``--perfold-input-dir`` (default None = off: nothing below changes). Set (legacy
        # MTL only): the split is computed ONCE on the engine's tables (ids + labels only; their
        # vectors are never loaded) and outer fold k's static AND next vectors are read from
        # ``<root>/fold{k}/input/{category,next}.parquet`` -- the encoder trained on fold k's
        # training users, read by every task of fold k. Each table must carry the engine's rows,
        # ids and labels in the engine's order (``verify_table_rows``, checked for every fold
        # before the split); only the vectors differ. Folds are built lazily, one fold's tables
        # resident at a time (``_LazyFoldMapping``). Not combinable with --static-input-dir /
        # --static-extra-dir.
        # JISA ``--region-input-dir`` (default None = off). Set (3-task legacy MTL only): the
        # next loaders also carry the REGION slot's own window tensor, read from
        # ``<dir>/next.parquet`` (or ``<perfold root>/fold{k}/region_input/next.parquet`` when
        # the value is ``perfold``; same rows/ids/labels as the main next table, same width), and
        # yield ``(x, x_region, y)``; the sequential and static tasks keep their inputs.
        if (perfold_input_dir or region_input_dir) and task_type != TaskType.MTL:
            raise PerFoldInputError(
                f"perfold_input_dir / region_input_dir are legacy-MTL options; got "
                f"{task_type.value}")
        if perfold_input_dir and (static_input_dir or static_extra_dir):
            raise PerFoldInputError(
                "perfold_input_dir reads BOTH tasks' tables per fold; it is not combined with "
                "static_input_dir / static_extra_dir")
        if region_input_dir and static_extra_dir:
            raise PerFoldInputError("region_input_dir is not combined with static_extra_dir")
        if region_input_dir is not None and str(region_input_dir) == REGION_INPUT_PERFOLD:
            if not perfold_input_dir:
                raise PerFoldInputError(
                    "region_input_dir='perfold' reads <perfold_input_dir>/fold{k}/region_input/"
                    "next.parquet; set perfold_input_dir")
        elif region_input_dir and perfold_input_dir:
            raise PerFoldInputError(
                "with perfold_input_dir the region tables are per fold too: pass "
                "region_input_dir='perfold' (<root>/fold{k}/region_input/next.parquet)")
        self.perfold_input_dir = str(perfold_input_dir) if perfold_input_dir else None
        self.region_input_dir = str(region_input_dir) if region_input_dir else None
        self.perfold_width: Optional[int] = None   # the per-fold tables' width, set on load
        self.region_width: Optional[int] = None    # the region tables' per-step width
        self.n_splits = n_splits
        self.batch_size = batch_size
        self.seed = seed
        # JISA ``--split-seed``: the seed of the fold SPLITTER only (StratifiedGroupKFold /
        # StratifiedKFold ``random_state``). None (default) = the splitter uses ``seed``, i.e.
        # byte-identical to the pre-split-seed behaviour. Everything else — the global RNG
        # seeding below, dataloader/sampler seeds, model init — keeps ``seed``.
        self._explicit_split_seed = split_seed is not None
        self.split_seed = int(split_seed) if split_seed is not None else seed
        # JISA ``--inner-validation`` (default False = off: no inner split is carved, every
        # builder below takes its unchanged path). On: each outer fold's training block is split
        # again (``carve_inner_validation``; legacy-MTL category via the POI user-isolation rule)
        # into fit rows (the train loader) + an inner-validation set (``TaskFoldData.inner_val``)
        # that alone selects the checkpoint. ``inner_split_seed`` defaults to the effective split
        # seed (``split_seed``, else ``seed``) — a documented default, recorded in the export; pass
        # it explicitly to decouple the inner draw from the outer one (mtlcheck's v19 cells used 0).
        self.inner_validation = bool(inner_validation)
        if inner_split_seed is not None and not self.inner_validation:
            raise ValueError("inner_split_seed is only meaningful with inner_validation=True")
        self.inner_split_seed = (
            (int(inner_split_seed) if inner_split_seed is not None else self.split_seed)
            if self.inner_validation else None
        )
        self.use_weighted_sampling = use_weighted_sampling
        # Single-task (CATEGORY / NEXT) only. False (default) = the eager loop, unchanged:
        # every fold's tensor slices + loaders are built up front. True = build each fold
        # on demand via ``_LazyFoldMapping`` (the pattern the check2hgi-MTL path already
        # uses). Set by ``scripts/train.py`` only for ``--only-fold`` / ``--only-folds``, so
        # the unselected folds are never materialised (on MPS every fold's train+val
        # tensors are pre-moved to unified memory, 5x the dataset at FL). Same split
        # indices, same loaders, same seeds; fold construction draws no RNG.
        self.lazy_single_task = bool(lazy_single_task)
        # G0.1 aligned-pairing — only consumed by ``_create_check2hgi_mtl_folds``.
        # When True the cat + reg train loaders share one per-epoch permutation
        # (a single joint loader on FoldResult.joint_train_loader). Default
        # False = strict no-op (independent shuffles, the legacy behaviour).
        self.aligned_pairing = bool(aligned_pairing)
        # Optional ``TaskSet`` (``src/tasks/presets.py``) used to select
        # which label column loads into task_a slot on the MTL_CHECK2HGI
        # path. ``Optional[object]`` keeps this module free of a
        # cross-package import; the attribute is duck-typed inside
        # ``_create_check2hgi_mtl_folds``. Default ``None`` preserves the
        # legacy next_category-as-task_a behaviour. JISA W2.3: on the legacy
        # MTL path (``_create_mtl_folds``) only ``task_set.task_c`` is read — a
        # set third slot adds the stacked next_region label; ``None`` / a 2-task
        # set leaves that path unchanged.
        self.task_set = task_set
        self.n_regions: Optional[int] = None
        # Per-task input modality — only consumed by ``_create_check2hgi_mtl_folds``.
        # Valid values: ``"checkin"`` (9-window of check-in embeddings, the
        # default and bit-exact-legacy), ``"region"`` (9-window of region
        # embeddings, one per step via placeid→poi→region→emb lookup), or
        # ``"concat"`` (the two stacked along the feature dim → 2D per step).
        # Setting either task to anything other than ``"checkin"`` triggers the
        # region-sequence builder and may extend the fold-generation time; the
        # default preserves the legacy checkin-only behaviour exactly.
        valid_inputs = {"checkin", "region", "concat"}
        if task_a_input_type not in valid_inputs:
            raise ValueError(
                f"task_a_input_type must be one of {valid_inputs}, got {task_a_input_type}"
            )
        if task_b_input_type not in valid_inputs:
            raise ValueError(
                f"task_b_input_type must be one of {valid_inputs}, got {task_b_input_type}"
            )
        self.task_a_input_type = task_a_input_type
        self.task_b_input_type = task_b_input_type

        self._config = FoldConfig(
            n_splits=n_splits,
            batch_size=batch_size,
            seed=seed,
            use_weighted_sampling=use_weighted_sampling,
            embedding_dim=0,  # set from artifact in create_folds()
            slide_window=InputsConfig.SLIDE_WINDOW,
        )
        self._task_tensors: Dict[TaskType, TaskTensors] = {}
        self._fold_indices: Dict[TaskType, List[FoldIndices]] = {}

        random.seed(seed)
        torch.manual_seed(seed)
        np.random.seed(seed)

    def _load_static_task(self, state: str, embedding_engine: EmbeddingEngine):
        """The STATIC task's arrays: the engine's (unchanged) or the ``static_input_dir`` override,
        with the ``static_extra_dir`` ctx block appended when set."""
        if self.static_input_dir:
            loaded = load_static_category_data(state, embedding_engine, self.static_input_dir)
        else:
            loaded = load_category_data(state, embedding_engine)
        if not self.static_extra_dir:
            return loaded
        X, y, placeids, dim = loaded
        X_extra = load_static_extra(self.static_extra_dir, placeids)
        X = np.concatenate([np.asarray(X, dtype=np.float32), X_extra], axis=1)
        self.static_extra_dims = int(X_extra.shape[1])
        self.static_task_width = int(dim) + self.static_extra_dims
        logger.info(f"Static task with extra: {dim} + {self.static_extra_dims} = "
                    f"{self.static_task_width}-D")
        return X, y, placeids, self.static_task_width

    def _inner_fields(self, inner_val_loader, y_tensor, fit_idx, inner_idx) -> dict:
        """Trailing ``TaskFoldData`` kwargs for inner validation ({} when off -> unchanged)."""
        if inner_idx is None:
            return {}
        return {
            "inner_val": FoldData(inner_val_loader, None, y_tensor[inner_idx]),
            "inner_val_idx": inner_idx,
            "inner_train_idx": fit_idx,
        }

    def create_folds(
            self,
            state: str,
            embedding_engine: EmbeddingEngine,
    ) -> Dict[int, FoldResult]:
        logger.info(f"Creating {self.n_splits}-fold CV for {self.task_type.value}")

        if self.task_type == TaskType.MTL:
            return self._create_mtl_folds(state, embedding_engine)
        if self.task_type == TaskType.MTL_CHECK2HGI:
            return self._create_check2hgi_mtl_folds(state, embedding_engine)
        return self._create_single_task_folds(state, embedding_engine)

    def _create_single_task_folds(
            self,
            state: str,
            embedding_engine: EmbeddingEngine,
    ) -> Dict[int, FoldResult]:
        task = self.task_type
        userids = None

        if task == TaskType.CATEGORY:
            X, y, _placeids, embedding_dim = self._load_static_task(state, embedding_engine)
            row_ids = _placeids  # placeid per category.parquet row (None pre-Phase-2)
        else:
            # For NEXT task we load userids alongside so we can enforce
            # user-disjoint folds via StratifiedGroupKFold below. Without
            # groups, the same user's check-ins can end up in both train
            # and val, which is a leakage bug for sequence prediction —
            # the model can effectively memorise a user's taste instead
            # of generalising. See CONCERNS.md §C11.
            X, y, userids, embedding_dim = load_next_data(state, embedding_engine)
            row_ids = userids  # userid per (post-NaN-drop) next.parquet row

        x_tensor, y_tensor = _convert_to_tensors(X, y, task, embedding_dim=embedding_dim)
        self._task_tensors[task] = TaskTensors(task, x_tensor, y_tensor)
        self._fold_indices[task] = []

        # NEXT: user-disjoint (StratifiedGroupKFold on userid). CATEGORY:
        # stratified on category label (flat POI-level task; no user grouping).
        if task == TaskType.NEXT and userids is not None:
            skf = StratifiedGroupKFold(n_splits=self.n_splits, shuffle=True, random_state=self.split_seed)
            split_iter = skf.split(X, y, groups=userids)
            logger.info("NEXT single-task: user-disjoint folds via StratifiedGroupKFold.")
        else:
            skf = StratifiedKFold(n_splits=self.n_splits, shuffle=True, random_state=self.split_seed)
            split_iter = skf.split(X, y)

        # JISA --inner-validation: groups for the inner split — users for NEXT (as the outer
        # SGKF), None for CATEGORY (one row per place -> StratifiedKFold over places).
        inner_groups = userids if (task == TaskType.NEXT and userids is not None) else None

        def _carve(train_idx):
            # Off (default): (train_idx, None) -> every slice below is the unchanged one.
            if not self.inner_validation:
                return train_idx, None
            fit_idx, inner_idx = carve_inner_validation(
                train_idx, y, inner_groups, inner_split_seed=self.inner_split_seed)
            logger.info(f"  inner validation (seed {self.inner_split_seed}): "
                        f"fit={len(fit_idx)}, inner_val={len(inner_idx)}")
            return fit_idx, inner_idx

        def _inner_loader(inner_idx):
            if inner_idx is None:
                return None
            return _create_dataloader(x_tensor[inner_idx], y_tensor[inner_idx],
                                      self.batch_size, False, False, self.seed)

        if self.lazy_single_task:
            # Same split indices, fold records and log lines as the eager loop below; only
            # the per-fold tensor slices + loaders are deferred to first access.
            splits = list(split_iter)
            inner_splits = []
            for fold_idx, (train_idx, val_idx) in enumerate(splits):
                logger.info(f"Fold {fold_idx + 1}/{self.n_splits}: train={len(train_idx)}, val={len(val_idx)}")
                fit_idx, inner_idx = _carve(train_idx)
                inner_splits.append((fit_idx, inner_idx))
                self._fold_indices[task].append(FoldIndices(fold_idx, train_idx, val_idx, inner_idx))

            def _build_fold(fold_idx: int) -> FoldResult:
                train_idx, val_idx = splits[fold_idx]
                fit_idx, inner_idx = inner_splits[fold_idx]
                train_x, train_y = x_tensor[fit_idx], y_tensor[fit_idx]
                val_x, val_y = x_tensor[val_idx], y_tensor[val_idx]
                task_data = TaskFoldData(
                    train=FoldData(
                        _create_dataloader(train_x, train_y, self.batch_size, True, self.use_weighted_sampling, self.seed),
                        train_x, train_y
                    ),
                    val=FoldData(
                        _create_dataloader(val_x, val_y, self.batch_size, False, False, self.seed),
                        val_x, val_y
                    ),
                    val_idx=val_idx,
                    val_ids=row_ids[val_idx] if row_ids is not None else None,
                    **self._inner_fields(_inner_loader(inner_idx), y_tensor, fit_idx, inner_idx),
                )
                fold_result = FoldResult()
                if task == TaskType.NEXT:
                    fold_result.next = task_data
                else:
                    fold_result.category = task_data
                gc.collect()
                return fold_result

            return _LazyFoldMapping(self.n_splits, _build_fold)

        fold_results: Dict[int, FoldResult] = {}

        for fold_idx, (train_idx, val_idx) in enumerate(split_iter):
            logger.info(f"Fold {fold_idx + 1}/{self.n_splits}: train={len(train_idx)}, val={len(val_idx)}")
            fit_idx, inner_idx = _carve(train_idx)
            self._fold_indices[task].append(FoldIndices(fold_idx, train_idx, val_idx, inner_idx))

            train_x, train_y = x_tensor[fit_idx], y_tensor[fit_idx]
            val_x, val_y = x_tensor[val_idx], y_tensor[val_idx]

            task_data = TaskFoldData(
                train=FoldData(
                    _create_dataloader(train_x, train_y, self.batch_size, True, self.use_weighted_sampling, self.seed),
                    train_x, train_y
                ),
                val=FoldData(
                    _create_dataloader(val_x, val_y, self.batch_size, False, False, self.seed),
                    val_x, val_y
                ),
                val_idx=val_idx,
                val_ids=row_ids[val_idx] if row_ids is not None else None,
                **self._inner_fields(_inner_loader(inner_idx), y_tensor, fit_idx, inner_idx),
            )

            fold_result = FoldResult()
            if task == TaskType.NEXT:
                fold_result.next = task_data
            else:
                fold_result.category = task_data

            fold_results[fold_idx] = fold_result
            gc.collect()

        return fold_results

    def _create_mtl_folds(
            self,
            state: str,
            embedding_engine: EmbeddingEngine,
    ) -> Dict[int, FoldResult]:
        """Create MTL folds using user-isolation split protocol (SPLIT_PROTOCOL.md).

        Algorithm:
        1. Split users via StratifiedGroupKFold(groups=userid, y=next_category)
        2. Build POI→users mapping to classify POIs per fold
        3. Next-task: train = train-user sequences, val = val-user sequences
        4. Category-task: train = train-exclusive + ambiguous POIs,
                          val = val-exclusive POIs

        JISA W2.3 (``self.task_set.task_c`` set, e.g. ``legacy_category_next_region``): the
        next_region label (``load_next_region_labels``, same NaN mask, alignment proven by
        userid) is stacked onto the next loaders' targets as ``[N, 2]`` and mirrored on
        ``FoldResult.region`` — see ``FoldResult``. The split itself (SGKF on the 1-D
        next_category labels, POI classification, inner carving) and every RNG draw are
        untouched, so fold indices and the next_category column equal the 2-task run's.
        """
        # Load data
        perfold = self.perfold_input_dir is not None
        if perfold:
            # --perfold-input-dir: the engine's ids + labels only (the split's inputs); its
            # vectors are never read. X_next / X_cat are zero-width row placeholders (the
            # splitters read only their length). Every fold's tables are verified up front.
            X_next, y_next, next_userids, next_dim = self._load_next_ids(state, embedding_engine)
            X_cat, y_cat, cat_placeids, cat_dim = self._load_category_ids(state, embedding_engine)
            next_dim = cat_dim = self._verify_perfold_tables(state, embedding_engine)
        else:
            X_next, y_next, next_userids, next_dim = load_next_data(state, embedding_engine)
            X_cat, y_cat, cat_placeids, cat_dim = self._load_static_task(state, embedding_engine)
        if self.static_extra_dir:
            # The static block (engine or --static-input-dir table) must match the next task's
            # width BEFORE the ctx block; the next task is then zero-padded by D below.
            base_dim = cat_dim - self.static_extra_dims
            if base_dim != next_dim:
                raise StaticInputError(
                    f"--static-extra-dir: the static table is {base_dim}-D (+{self.static_extra_dims} "
                    f"ctx = {cat_dim}-D) but the sequential task is {next_dim}-D; MTLnet builds "
                    f"both task encoders with one feature_size, so the static table must match "
                    f"the next task's width before the ctx block is appended.")
        elif self.static_input_dir and cat_dim != next_dim:
            # MTLnet builds category_encoder and next_encoder with ONE feature_size.
            raise StaticInputError(
                f"--static-input-dir: the static table is {cat_dim}-D but the sequential task is "
                f"{next_dim}-D; MTLnet builds both task encoders with one feature_size, so a "
                f"legacy-MTL static override must match the next task's width.")

        # JISA W2.3 — opt-in third slot. ``task_c is None`` (every 2-task task set, or no task
        # set) => no extra read, no extra tensor, and ``y_next_loader is y_next_tensor`` below:
        # the unchanged 2-task path. Loading draws no RNG.
        task_c = getattr(self.task_set, "task_c", None) if self.task_set is not None else None
        n_regions = None
        if task_c is not None:
            if self.use_weighted_sampling:
                raise ValueError(
                    "next_region (task_c) is incompatible with use_weighted_sampling: the "
                    "weighted sampler is built from 1-D labels.")
            n_regions = load_n_regions(state, embedding_engine)
            y_region, region_userids = load_next_region_labels(
                state, embedding_engine, n_regions)
            if len(y_region) != len(y_next) or not np.array_equal(region_userids, next_userids):
                raise ValueError(
                    f"next_region labels are not row-aligned with the next task "
                    f"({len(y_region)} vs {len(y_next)} rows, or userid order differs); "
                    f"the region column must ride on next.parquet's own rows.")
            logger.info(
                f"next_region (task_c): n_regions={n_regions}, "
                f"unmapped (-1) rows kept={int((y_region < 0).sum())}/{len(y_region)}")
        self.n_regions = n_regions
        if self.region_input_dir and task_c is None:
            raise PerFoldInputError(
                "region_input_dir feeds the REGION slot (task_c); this task set has none "
                "(use legacy_category_next_region)")

        if perfold:
            # Zero-width placeholders: the vectors are per fold (``_build_perfold_fold``).
            x_next_tensor = torch.empty((len(y_next), InputsConfig.SLIDE_WINDOW, 0))
            y_next_tensor = torch.from_numpy(np.ascontiguousarray(y_next, dtype=np.int64))
            x_cat_tensor = torch.empty((len(y_cat), 0))
            y_cat_tensor = torch.from_numpy(np.ascontiguousarray(y_cat, dtype=np.int64))
        else:
            x_next_tensor, y_next_tensor = _convert_to_tensors(X_next, y_next, TaskType.NEXT, embedding_dim=next_dim)
            x_cat_tensor, y_cat_tensor = _convert_to_tensors(X_cat, y_cat, TaskType.CATEGORY, embedding_dim=cat_dim)
        # --region-input-dir <dir> (one table for every fold; None = off, unchanged): the region
        # slot's window tensor, same rows as the next task, same per-step width.
        x_region_tensor = None
        if self.region_input_dir and not perfold:
            x_region_tensor = self._load_region_tensor(state, embedding_engine, None, next_dim,
                                                       len(y_next))
        if self.static_extra_dir:
            # --static-extra-dir: zero-pad the sequential X on the last axis by D (in memory).
            # The unpadded array is released (the splitter below reads only its length). Host
            # peak during the copy = unpadded + padded; the guard below budgets 2x the padded.
            _guard_cpu_resident_ram(
                int(x_next_tensor.shape[0]),
                int(x_next_tensor[0].numel() // x_next_tensor.shape[-1]
                    * (x_next_tensor.shape[-1] + self.static_extra_dims)),
                where="static_extra zero-pad of the sequential task")
            x_next_tensor = _pad_last_axis(x_next_tensor, self.static_extra_dims)
            X_next = x_next_tensor
            logger.info(f"Sequential task zero-padded {next_dim} -> {x_next_tensor.shape[-1]}-D "
                        f"(--static-extra-dir; {x_next_tensor.numel() * 4 / 2**30:.2f} GiB)")
        # The next loaders' targets: 1-D next_category (2 tasks) or [N, 2] (col 1 = region).
        y_next_loader = y_next_tensor
        if task_c is not None:
            y_region_tensor = torch.from_numpy(np.ascontiguousarray(y_region, dtype=np.int64))
            y_next_loader = torch.stack([y_next_tensor, y_region_tensor], dim=1)

        self._task_tensors[TaskType.NEXT] = TaskTensors(TaskType.NEXT, x_next_tensor, y_next_tensor)
        self._task_tensors[TaskType.CATEGORY] = TaskTensors(TaskType.CATEGORY, x_cat_tensor, y_cat_tensor)
        self._fold_indices[TaskType.NEXT] = []
        self._fold_indices[TaskType.CATEGORY] = []
        if task_c is not None:
            # Same rows as NEXT (x shared, no copy); its FoldIndices are the NEXT objects.
            self._task_tensors[TaskType.NEXT_REGION] = TaskTensors(
                TaskType.NEXT_REGION, x_next_tensor, y_region_tensor)
            self._fold_indices[TaskType.NEXT_REGION] = []

        # Determine whether we can run the full user-isolation protocol.
        # cat_placeids is None when the category parquet predates Phase 2.
        use_poi_protocol = cat_placeids is not None

        if use_poi_protocol:
            # Build POI→users mapping from raw checkins
            from data.poi_user_mapping import build_poi_user_mapping
            poi_users = build_poi_user_mapping(state, embedding_engine)

            # Build sequence→POI mapping for overlap diagnostics
            from data.sequence_poi_mapping import build_sequence_poi_mapping
            seq_poi_mapping = build_sequence_poi_mapping(state, embedding_engine)
        else:
            logger.warning(
                "MTL split: no placeid data available; "
                "falling back to independent StratifiedKFold for category splits."
            )
            poi_users = {}
            seq_poi_mapping = {}
            # Pre-compute category splits so they align by fold index
            from sklearn.model_selection import StratifiedKFold
            _skf_cat = StratifiedKFold(n_splits=self.n_splits, shuffle=True, random_state=self.split_seed)
            _cat_fold_splits = list(_skf_cat.split(X_cat, y_cat))

        # Step 1: Split users with StratifiedGroupKFold on next-task data
        sgkf = StratifiedGroupKFold(n_splits=self.n_splits, shuffle=True, random_state=self.split_seed)

        fold_results: Dict[int, FoldResult] = {}
        self._fold_manifests: List[dict] = []
        # JISA W2.3 / W1.3: per fold, the placeids of the category-val rows (the static task's
        # test POIs, in val-loader order) — written by save_split_manifests as
        # fold{k}_static_val_placeids.csv for the per-fold HGI-nbr mask. Kept OUT of
        # ``_fold_manifests`` so the fold-set digest is unchanged. None without placeids.
        self._static_val_placeids: List[Optional[np.ndarray]] = []
        _perfold_plans: list = []  # --perfold-input-dir: per fold, the row indices to slice

        for fold_idx, (train_next_idx, val_next_idx) in enumerate(
                sgkf.split(X_next, y_next, groups=next_userids)
        ):
            train_users = set(next_userids[train_next_idx])
            val_users = set(next_userids[val_next_idx])

            logger.info(
                f"Fold {fold_idx + 1}/{self.n_splits}: "
                f"train_users={len(train_users)}, val_users={len(val_users)}"
            )

            if use_poi_protocol:
                # Step 2: Classify POIs (user-isolation leak guard) — see _classify_pois.
                train_exclusive, val_exclusive, ambiguous = _classify_pois(
                    poi_users, train_users, val_users,
                )

                logger.info(
                    f"  POIs: train_excl={len(train_exclusive)}, "
                    f"val_excl={len(val_exclusive)}, ambiguous={len(ambiguous)}"
                )

                # Step 3: Derive category fold indices
                # Category train = train-exclusive + ambiguous POIs
                # Category val = val-exclusive POIs only
                cat_train_pois = set(train_exclusive) | set(ambiguous)
                cat_val_pois = set(val_exclusive)

                # Coerce both sides to str before set membership.
                # `cat_placeids` dtype depends on the upstream embedding engine:
                #   - space2vec / sphere2vec / notebook-style engines store
                #     `placeid` as Python str (object dtype) in category.parquet
                #   - fusion (and any engine that preserves the raw int64) stores
                #     it as int64
                # `poi_users` (built from raw checkins via build_poi_user_mapping)
                # always has int keys, so without this coercion `np.isin` returns
                # all-False whenever the embedding engine cast placeid to str —
                # producing empty category folds and a downstream
                # `num_samples=0` crash in DataLoader.
                cat_placeids_str = cat_placeids.astype(str)
                cat_train_pois_str = {str(p) for p in cat_train_pois}
                cat_val_pois_str = {str(p) for p in cat_val_pois}

                train_cat_idx = np.where(np.isin(cat_placeids_str, list(cat_train_pois_str)))[0]
                val_cat_idx = np.where(np.isin(cat_placeids_str, list(cat_val_pois_str)))[0]
            else:
                # Fallback: use pre-computed StratifiedKFold splits for category
                train_exclusive, val_exclusive, ambiguous = [], [], []
                train_cat_idx, val_cat_idx = _cat_fold_splits[fold_idx]

            logger.info(
                f"  Category: train={len(train_cat_idx)}, val={len(val_cat_idx)}"
            )
            logger.info(
                f"  Next: train={len(train_next_idx)}, val={len(val_next_idx)}"
            )

            # JISA --inner-validation (off by default -> fit == train, inner None, unchanged).
            # Next: user-grouped 8-way SGKF over the training users' windows. Category: the
            # outer POI user-isolation rule applied to (fit users, inner users) inside the
            # category-train POIs (_carve_inner_category_by_poi); without placeids, the same
            # StratifiedKFold fallback the outer split uses.
            fit_next_idx, inner_next_idx = train_next_idx, None
            fit_cat_idx, inner_cat_idx = train_cat_idx, None
            if self.inner_validation:
                fit_next_idx, inner_next_idx = carve_inner_validation(
                    train_next_idx, y_next, next_userids, inner_split_seed=self.inner_split_seed)
                if use_poi_protocol:
                    fit_cat_idx, inner_cat_idx = _carve_inner_category_by_poi(
                        train_cat_idx, cat_placeids_str, cat_train_pois, poi_users,
                        set(next_userids[fit_next_idx]), set(next_userids[inner_next_idx]))
                else:
                    fit_cat_idx, inner_cat_idx = carve_inner_validation(
                        train_cat_idx, y_cat, None, inner_split_seed=self.inner_split_seed)
                logger.info(
                    f"  inner validation (seed {self.inner_split_seed}): "
                    f"next fit={len(fit_next_idx)} inner_val={len(inner_next_idx)}; "
                    f"category fit={len(fit_cat_idx)} inner_val={len(inner_cat_idx)}"
                )

            self._fold_indices[TaskType.NEXT].append(
                FoldIndices(fold_idx, train_next_idx, val_next_idx, inner_next_idx)
            )
            self._fold_indices[TaskType.CATEGORY].append(
                FoldIndices(fold_idx, train_cat_idx, val_cat_idx, inner_cat_idx)
            )
            if task_c is not None:
                self._fold_indices[TaskType.NEXT_REGION].append(
                    self._fold_indices[TaskType.NEXT][-1])
            self._static_val_placeids.append(
                np.asarray(cat_placeids)[val_cat_idx] if cat_placeids is not None else None)

            # Build fold manifest data
            self._fold_manifests.append({
                'fold_idx': fold_idx,
                'train_users': sorted(train_users),
                'val_users': sorted(val_users),
                'train_exclusive_pois': sorted(train_exclusive),
                'val_exclusive_pois': sorted(val_exclusive),
                'ambiguous_pois': sorted(ambiguous),
                'split_mode': 'strict' if use_poi_protocol else 'legacy_stratified',
                'category_train_count': len(train_cat_idx),
                'category_val_count': len(val_cat_idx),
                'next_train_count': len(train_next_idx),
                'next_val_count': len(val_next_idx),
                'overlap': {
                    'ambiguous_poi_count': len(ambiguous),
                    'ambiguous_poi_fraction': len(ambiguous) / max(len(poi_users), 1),
                    'cat_train_next_val_poi_count': len(ambiguous),
                    'cat_train_next_val_seq_fraction': (
                        _compute_overlap_seq_fraction(ambiguous, val_next_idx, seq_poi_mapping)
                        if use_poi_protocol else 0.0
                    ),
                },
                'seed': self.seed,
                **({'split_seed': self.split_seed} if self._explicit_split_seed else {}),
            })

            if perfold:
                # Built lazily, from fold k's tables (``_build_perfold_fold``).
                _perfold_plans.append((fit_next_idx, val_next_idx, inner_next_idx,
                                       fit_cat_idx, val_cat_idx, inner_cat_idx))
                continue

            def _inner_loader(x_t, y_t, inner_idx, xr_kw=None):
                if inner_idx is None:
                    return None
                return _create_dataloader(x_t[inner_idx], y_t[inner_idx],
                                          self.batch_size, False, False, self.seed,
                                          **(xr_kw or {}))

            def _xr(idx):
                # --region-input-dir: the region window rows of ``idx`` ({} when unset).
                if x_region_tensor is None or idx is None:
                    return {}
                return {"x_region": x_region_tensor[idx]}

            region_extra = {}
            if task_c is not None:
                region_extra = {
                    "region": TaskFoldData(
                        train=FoldData(None, None, y_region_tensor[fit_next_idx]),
                        val=FoldData(None, None, y_region_tensor[val_next_idx]),
                        val_idx=val_next_idx,
                        val_ids=next_userids[val_next_idx],
                        **self._inner_fields(None, y_region_tensor, fit_next_idx, inner_next_idx),
                    ),
                    "n_regions": n_regions,
                }

            fold_results[fold_idx] = FoldResult(
                next=TaskFoldData(
                    train=FoldData(
                        _create_dataloader(x_next_tensor[fit_next_idx], y_next_loader[fit_next_idx],
                                           self.batch_size, True, self.use_weighted_sampling, self.seed,
                                           **_xr(fit_next_idx)),
                        x_next_tensor[fit_next_idx], y_next_tensor[fit_next_idx]
                    ),
                    val=FoldData(
                        _create_dataloader(x_next_tensor[val_next_idx], y_next_loader[val_next_idx],
                                           self.batch_size, False, False, self.seed,
                                           **_xr(val_next_idx)),
                        x_next_tensor[val_next_idx], y_next_tensor[val_next_idx]
                    ),
                    val_idx=val_next_idx,
                    val_ids=next_userids[val_next_idx],
                    **self._inner_fields(_inner_loader(x_next_tensor, y_next_loader, inner_next_idx,
                                                       _xr(inner_next_idx)),
                                         y_next_tensor, fit_next_idx, inner_next_idx),
                ),
                category=TaskFoldData(
                    train=FoldData(
                        _create_dataloader(x_cat_tensor[fit_cat_idx], y_cat_tensor[fit_cat_idx],
                                           self.batch_size, True, self.use_weighted_sampling, self.seed),
                        x_cat_tensor[fit_cat_idx], y_cat_tensor[fit_cat_idx]
                    ),
                    val=FoldData(
                        _create_dataloader(x_cat_tensor[val_cat_idx], y_cat_tensor[val_cat_idx],
                                           self.batch_size, False, False, self.seed),
                        x_cat_tensor[val_cat_idx], y_cat_tensor[val_cat_idx]
                    ),
                    val_idx=val_cat_idx,
                    val_ids=cat_placeids[val_cat_idx] if cat_placeids is not None else None,
                    **self._inner_fields(_inner_loader(x_cat_tensor, y_cat_tensor, inner_cat_idx),
                                         y_cat_tensor, fit_cat_idx, inner_cat_idx),
                ),
                **region_extra,
            )
            gc.collect()

        if perfold:
            return self._lazy_perfold_folds(
                state, embedding_engine, _perfold_plans, next_dim=next_dim,
                y_next_tensor=y_next_tensor, y_next_loader=y_next_loader,
                y_cat_tensor=y_cat_tensor, next_userids=next_userids, cat_placeids=cat_placeids,
                y_region_tensor=y_region_tensor if task_c is not None else None,
                n_regions=n_regions)
        return fold_results

    # ---------------------------------------------------- --perfold-input-dir / --region-input-dir

    def _load_next_ids(self, state: str, embedding_engine: EmbeddingEngine):
        """``load_next_data`` without the vectors: ``(placeholder [N, 0], y, userids, 0)`` with the
        SAME label map, userid cast and NaN-label drop (the split reads only y / userids / N)."""
        logger.info(f"Loading next-POI ids (per-fold vectors): {state}/{embedding_engine.value}")
        _warn_if_ungated_overlap(state, embedding_engine)
        df = pd.read_parquet(IoPaths.get_next(state, embedding_engine),
                             columns=["userid", "next_category"], use_threads=False)
        label = _map_categories(df['next_category'])
        userids = df['userid'].astype(int).values.copy()
        valid = ~label.isna()
        if not valid.all():
            logger.warning(f"Dropping {int((~valid).sum())} rows with NaN labels")
            label = label[valid]
            userids = userids[valid.values]
        y = label.values.astype(np.int64)
        return np.zeros((len(y), 0), dtype=np.float32), y, userids, 0

    def _load_category_ids(self, state: str, embedding_engine: EmbeddingEngine):
        """``load_category_data`` without the vectors: ``(placeholder [N, 0], y, placeids, 0)``."""
        import pyarrow.parquet as pq
        path = IoPaths.get_category(state, embedding_engine)
        if 'placeid' not in pq.read_schema(path).names:
            raise PerFoldInputError(
                f"--perfold-input-dir: the engine category.parquet {path} has no 'placeid' column; "
                f"the per-fold tables cannot be checked against it")
        df = pd.read_parquet(path, columns=["placeid", "category"], use_threads=False)
        placeids = df['placeid'].values.copy()
        y = _map_categories(df['category']).values.astype(np.int64)
        return np.zeros((len(y), 0), dtype=np.float32), y, placeids, 0

    def _verify_perfold_tables(self, state: str, embedding_engine: EmbeddingEngine) -> int:
        """Every outer fold's ``category`` + ``next`` (+ per-fold region) table against the engine
        tables (ids/labels/order) before anything is split; returns the common width D."""
        root = self.perfold_input_dir
        eng_cat = IoPaths.get_category(state, embedding_engine)
        eng_next = IoPaths.get_next(state, embedding_engine)
        missing = [str(perfold_table_path(root, k, n)) for k in range(self.n_splits)
                   for n in ("category.parquet", "next.parquet")
                   if not perfold_table_path(root, k, n).is_file()]
        if self.region_input_dir == REGION_INPUT_PERFOLD:
            missing += [str(region_table_path(REGION_INPUT_PERFOLD, k, root))
                        for k in range(self.n_splits)
                        if not region_table_path(REGION_INPUT_PERFOLD, k, root).is_file()]
        if missing:
            raise PerFoldInputError(
                f"--perfold-input-dir {root}: {len(missing)} fold table(s) missing for the "
                f"{self.n_splits}-fold split: {missing[:6]}")
        widths = {}
        for k in range(self.n_splits):
            wc = verify_table_rows(eng_cat, perfold_table_path(root, k, "category.parquet"),
                                   "category", what=f"--perfold-input-dir fold{k} category")
            wn = verify_table_rows(eng_next, perfold_table_path(root, k, "next.parquet"),
                                   "next", what=f"--perfold-input-dir fold{k} next")
            if wc != wn:
                raise PerFoldInputError(
                    f"--perfold-input-dir fold{k}: category is {wc}-D but next is {wn}-D per step; "
                    f"MTLnet builds both task encoders with one feature_size")
            widths[k] = wc
            if self.region_input_dir == REGION_INPUT_PERFOLD:
                self._verify_region_table(eng_next, region_table_path(REGION_INPUT_PERFOLD, k, root),
                                          wn, what=f"--region-input-dir perfold fold{k}")
        if len(set(widths.values())) != 1:
            raise PerFoldInputError(f"--perfold-input-dir {root}: fold widths differ {widths}")
        self.perfold_width = int(widths[0])
        logger.info(f"Per-fold input: {self.n_splits} folds verified against the engine tables "
                    f"(same rows/ids/labels/order); D={self.perfold_width}")
        return self.perfold_width

    def _verify_region_table(self, eng_next, path, width: int, *, what: str) -> None:
        has_task_c = getattr(self.task_set, "task_c", None) is not None
        w = verify_table_rows(eng_next, path, "next", what=what, require_region=has_task_c)
        if w != int(width):
            raise PerFoldInputError(
                f"{what}: {path} is {w}-D per step but the main next task is {width}-D; MTLnet "
                f"has one feature_size, so the region window must have the main window's width")
        self.region_width = int(w)

    def _load_region_tensor(self, state, embedding_engine, fold, width: int, n_rows: int):
        """The region slot's ``[N, 9, D]`` window tensor (verified first)."""
        path = region_table_path(self.region_input_dir, fold, self.perfold_input_dir)
        if fold is None:
            self._verify_region_table(IoPaths.get_next(state, embedding_engine), path, width,
                                      what="--region-input-dir")
        X = load_table_vectors(path, "next", n_rows=n_rows)
        logger.info(f"Region input: {path} {X.shape} -> region slot only")
        return torch.from_numpy(X).view(-1, InputsConfig.SLIDE_WINDOW, int(width))

    def _lazy_perfold_folds(self, state, embedding_engine, plans, *, next_dim, y_next_tensor,
                            y_next_loader, y_cat_tensor, next_userids, cat_placeids,
                            y_region_tensor, n_regions):
        """``_LazyFoldMapping`` whose fold k reads ``<root>/fold{k}/input`` (and its region table):
        the same loaders / ``TaskFoldData`` fields as the eager loop above, with ``FoldData.x =
        None`` (never read by the MTL runner; saves a second per-fold copy). Only one fold's
        tables are resident at a time; the runner frees a fold when it moves to the next."""
        root = self.perfold_input_dir
        n_next, n_cat = len(y_next_tensor), len(y_cat_tensor)
        D, W = int(next_dim), InputsConfig.SLIDE_WINDOW

        def _build(fold_idx: int) -> FoldResult:
            (fit_next_idx, val_next_idx, inner_next_idx,
             fit_cat_idx, val_cat_idx, inner_cat_idx) = plans[fold_idx]
            p_cat = perfold_table_path(root, fold_idx, "category.parquet")
            p_next = perfold_table_path(root, fold_idx, "next.parquet")
            x_cat = torch.from_numpy(load_table_vectors(p_cat, "category", n_rows=n_cat))
            x_next = torch.from_numpy(load_table_vectors(p_next, "next", n_rows=n_next)).view(-1, W, D)
            x_reg = (self._load_region_tensor(state, embedding_engine, fold_idx, D, n_next)
                     if self.region_input_dir else None)
            logger.info(f"Per-fold input fold{fold_idx}: {p_cat} {tuple(x_cat.shape)}, "
                        f"{p_next} {tuple(x_next.shape)}"
                        + (f", region {tuple(x_reg.shape)}" if x_reg is not None else ""))

            def _xr(idx):
                if x_reg is None or idx is None:
                    return {}
                return {"x_region": x_reg[idx]}

            def _loader(x_t, y_t, idx, shuffle, weighted=False, xr=None):
                if idx is None:
                    return None
                return _create_dataloader(x_t[idx], y_t[idx], self.batch_size, shuffle,
                                          weighted, self.seed, **(xr or {}))

            region_extra = {}
            if y_region_tensor is not None:
                region_extra = {
                    "region": TaskFoldData(
                        train=FoldData(None, None, y_region_tensor[fit_next_idx]),
                        val=FoldData(None, None, y_region_tensor[val_next_idx]),
                        val_idx=val_next_idx,
                        val_ids=next_userids[val_next_idx],
                        **self._inner_fields(None, y_region_tensor, fit_next_idx, inner_next_idx),
                    ),
                    "n_regions": n_regions,
                }
            result = FoldResult(
                next=TaskFoldData(
                    train=FoldData(_loader(x_next, y_next_loader, fit_next_idx, True,
                                           self.use_weighted_sampling, _xr(fit_next_idx)),
                                   None, y_next_tensor[fit_next_idx]),
                    val=FoldData(_loader(x_next, y_next_loader, val_next_idx, False,
                                         xr=_xr(val_next_idx)),
                                 None, y_next_tensor[val_next_idx]),
                    val_idx=val_next_idx,
                    val_ids=next_userids[val_next_idx],
                    **self._inner_fields(_loader(x_next, y_next_loader, inner_next_idx, False,
                                                 xr=_xr(inner_next_idx)),
                                         y_next_tensor, fit_next_idx, inner_next_idx),
                ),
                category=TaskFoldData(
                    train=FoldData(_loader(x_cat, y_cat_tensor, fit_cat_idx, True,
                                           self.use_weighted_sampling),
                                   None, y_cat_tensor[fit_cat_idx]),
                    val=FoldData(_loader(x_cat, y_cat_tensor, val_cat_idx, False),
                                 None, y_cat_tensor[val_cat_idx]),
                    val_idx=val_cat_idx,
                    val_ids=cat_placeids[val_cat_idx] if cat_placeids is not None else None,
                    **self._inner_fields(_loader(x_cat, y_cat_tensor, inner_cat_idx, False),
                                         y_cat_tensor, fit_cat_idx, inner_cat_idx),
                ),
                **region_extra,
            )
            del x_cat, x_next, x_reg
            gc.collect()
            return result

        return _LazyFoldMapping(self.n_splits, _build, n_regions=n_regions)

    def _create_check2hgi_mtl_folds(
            self,
            state: str,
            embedding_engine: EmbeddingEngine,
    ) -> Dict[int, FoldResult]:
        """Check2HGI 2-task MTL fold creation.

        Both tasks (next_category + next_region) share the same X rows
        from ``next.parquet`` — only the label column differs. A single
        StratifiedGroupKFold on userids (stratified on next_category)
        assigns the same fold indices to both tasks.

        Returns a ``FoldResult`` where ``.category`` carries the
        next_category task (task_a slot, 7 classes) and ``.next``
        carries the next_region task (task_b slot, ~1K-5K classes).
        """
        # MTL counterfactual permits HGI provided next_region.parquet has been
        # pre-built by scripts/probe/build_hgi_next_region.py. Designs B/J/L (Lever 5)
        # + the Lever-4 stack reuse canonical c2hgi sequences/folds verbatim (only
        # substrate embeddings differ); next.parquet + next_region.parquet are
        # pre-built by scripts/substrate_protocol_cleanup/postbuild_design_substrate.sh.
        if embedding_engine not in MTL_CHECK2HGI_ALLOWED_ENGINES:
            raise ValueError(
                f"MTL_CHECK2HGI requires engine in {MTL_CHECK2HGI_ALLOWED_ENGINES}; "
                f"got {embedding_engine}."
            )

        # Load X + next_category labels from next.parquet.
        X, y_cat, userids, next_dim, y_region, y_last_region, use_aux = (
            _load_and_validate_check2hgi_data(state, embedding_engine, self.task_set)
        )

        # Host-RAM fail-loud guard BEFORE building the big tensors: this path holds
        # X + x_checkin + one region tensor per "region"/"concat" tower + per-fold
        # slices, all at once. An oversized stride-1 large-state load (CA/TX ~3M rows)
        # would otherwise OOM-kill the box. The GPU is not the limit (per-batch
        # footprint is N-independent); this is host memory.
        _n_region_towers = sum(
            1 for t in (self.task_a_input_type, self.task_b_input_type)
            if t in ("region", "concat")
        )
        _num_features = int(X.shape[1])
        _guard_mtl_check2hgi_ram(
            len(X), _num_features, _n_region_towers, where="mtl_check2hgi",
        )

        slide_window = InputsConfig.SLIDE_WINDOW
        x_checkin, y_cat_tensor = _convert_to_tensors(
            X, y_cat, TaskType.NEXT, embedding_dim=next_dim, slide_window=slide_window,
        )
        y_region_tensor = torch.from_numpy(np.ascontiguousarray(y_region, dtype=np.int64))
        aux_tensor = (
            torch.from_numpy(np.ascontiguousarray(y_last_region, dtype=np.int64))
            if use_aux else None
        )

        # Per-task modality: task_a = next_category (CATEGORY slot), task_b = next_region
        # (NEXT slot). Each slot picks its own X (checkin / region / concat); when both are
        # "checkin" (the default) x_checkin is shared and no region-sequence build runs
        # (bit-equivalent to the legacy checkin-only path). See _resolve_task_input.
        x_task_a = _resolve_task_input(self.task_a_input_type, state, embedding_engine, x_checkin,
                                       expect_userids=userids)
        x_task_b = _resolve_task_input(self.task_b_input_type, state, embedding_engine, x_checkin,
                                       expect_userids=userids)
        logger.info(
            "MTL_CHECK2HGI input modality: task_a=%s (%s), task_b=%s (%s)",
            self.task_a_input_type, tuple(x_task_a.shape),
            self.task_b_input_type, tuple(x_task_b.shape),
        )

        # Store under legacy TaskType keys: NEXT = region (task_b),
        # CATEGORY = next_category (task_a). Each slot carries its own
        # X tensor — they may be the same object if both are "checkin".
        self._task_tensors[TaskType.NEXT] = TaskTensors(
            TaskType.NEXT, x_task_b, y_region_tensor,
        )
        self._task_tensors[TaskType.CATEGORY] = TaskTensors(
            TaskType.CATEGORY, x_task_a, y_cat_tensor,
        )
        self._fold_indices[TaskType.NEXT] = []
        self._fold_indices[TaskType.CATEGORY] = []

        sgkf = StratifiedGroupKFold(
            n_splits=self.n_splits, shuffle=True, random_state=self.split_seed,
        )
        self._fold_manifests: List[dict] = []

        # Compute the split index arrays EAGERLY (cheap — just int64 index arrays,
        # ~N×8 B per fold) and record fold indices/manifests. The expensive part —
        # materializing each fold's [N_fold,9,D] fancy-index slices and loaders —
        # is deferred to ``_build_fold`` and produced ONE FOLD AT A TIME by the
        # _LazyFoldMapping below. This keeps host-RAM at ~base + one fold instead of
        # base + all n_splits folds (the CA/TX overlap OOM). Byte-identical: same
        # split indices, same loaders, same seeds — only the build *timing* changes.
        splits = list(sgkf.split(X, y_cat, groups=userids))
        # JISA --inner-validation (off by default -> (train_idx, None) per fold, unchanged).
        # Both tasks share the rows, so ONE user-grouped inner split (stratified on
        # next_category, like the outer SGKF) serves both heads.
        inner_splits = []
        for fold_idx, (train_idx, val_idx) in enumerate(splits):
            logger.info(
                f"Fold {fold_idx + 1}/{self.n_splits}: "
                f"train={len(train_idx)} val={len(val_idx)} "
                f"(users train={len(set(userids[train_idx]))} "
                f"val={len(set(userids[val_idx]))})"
            )
            fit_idx, inner_idx = train_idx, None
            if self.inner_validation:
                fit_idx, inner_idx = carve_inner_validation(
                    train_idx, y_cat, userids, inner_split_seed=self.inner_split_seed)
                logger.info(f"  inner validation (seed {self.inner_split_seed}): "
                            f"fit={len(fit_idx)} inner_val={len(inner_idx)} "
                            f"(users {len(set(userids[inner_idx]))})")
            inner_splits.append((fit_idx, inner_idx))
            self._fold_indices[TaskType.NEXT].append(
                FoldIndices(fold_idx, train_idx, val_idx, inner_idx)
            )
            self._fold_indices[TaskType.CATEGORY].append(
                FoldIndices(fold_idx, train_idx, val_idx, inner_idx)
            )
            self._fold_manifests.append({
                'fold_idx': fold_idx,
                'train_count': int(len(train_idx)),
                'val_count': int(len(val_idx)),
                'split_mode': 'check2hgi_mtl_user_group',
                'seed': self.seed,
                **({'split_seed': self.split_seed} if self._explicit_split_seed else {}),
            })

        def _build_fold(fold_idx: int) -> FoldResult:
            _outer_train_idx, val_idx = splits[fold_idx]
            # train_idx = the rows the train loaders iterate: the outer training block, minus
            # the inner-validation rows under --inner-validation (else the block itself).
            train_idx, inner_idx = inner_splits[fold_idx]

            def _val_loader_b(idx):
                if use_aux:
                    return _create_aux_dataloader(
                        x_task_b[idx], y_region_tensor[idx], aux_tensor[idx],
                        self.batch_size, False, False, self.seed,
                    )
                return _create_dataloader(
                    x_task_b[idx], y_region_tensor[idx],
                    self.batch_size, False, False, self.seed,
                )

            # Task-b (region) dataloader: aux-aware if head needs last_region_idx.
            if use_aux:
                train_loader_b = _create_aux_dataloader(
                    x_task_b[train_idx], y_region_tensor[train_idx],
                    aux_tensor[train_idx],
                    self.batch_size, True, self.use_weighted_sampling, self.seed,
                )
                val_loader_b = _create_aux_dataloader(
                    x_task_b[val_idx], y_region_tensor[val_idx],
                    aux_tensor[val_idx],
                    self.batch_size, False, False, self.seed,
                )
            else:
                train_loader_b = _create_dataloader(
                    x_task_b[train_idx], y_region_tensor[train_idx],
                    self.batch_size, True, self.use_weighted_sampling, self.seed,
                )
                val_loader_b = _create_dataloader(
                    x_task_b[val_idx], y_region_tensor[val_idx],
                    self.batch_size, False, False, self.seed,
                )

            # G0.1 aligned-pairing: one shared-permutation joint TRAIN loader so
            # cat-window k trains paired with reg-window k (both indexed by the
            # same train_idx → same window). Val stays the independent (already
            # aligned) loaders. Seed is fold-offset so each fold reshuffles
            # distinctly yet reproducibly. Weighted sampling is incompatible
            # with the shared permutation (champion G uses none).
            joint_train_loader = None
            if self.aligned_pairing:
                if self.use_weighted_sampling:
                    raise ValueError(
                        "aligned_pairing is incompatible with use_weighted_sampling "
                        "(the shared permutation cannot also weight-sample)."
                    )
                joint_train_loader = _create_aligned_joint_loader(
                    x_task_b[train_idx], y_region_tensor[train_idx],
                    x_task_a[train_idx], y_cat_tensor[train_idx],
                    aux_tensor[train_idx] if use_aux else None,
                    self.batch_size, self.seed + fold_idx,
                )

            # FoldData.x is None: the MTL runner never reads it (only .dataloader
            # and .y) — keeping it would re-materialize a second full per-fold copy
            # of the [N_fold,9,D] tensor (the CA/TX overlap host-RAM blowup).
            result = FoldResult(
                next=TaskFoldData(
                    train=FoldData(
                        train_loader_b, None, y_region_tensor[train_idx],
                    ),
                    val=FoldData(
                        val_loader_b, None, y_region_tensor[val_idx],
                    ),
                    val_idx=val_idx,
                    val_ids=userids[val_idx],
                    **self._inner_fields(
                        _val_loader_b(inner_idx) if inner_idx is not None else None,
                        y_region_tensor, train_idx, inner_idx),
                ),
                category=TaskFoldData(
                    train=FoldData(
                        _create_dataloader(
                            x_task_a[train_idx], y_cat_tensor[train_idx],
                            self.batch_size, True, self.use_weighted_sampling, self.seed,
                        ),
                        None, y_cat_tensor[train_idx],
                    ),
                    val=FoldData(
                        _create_dataloader(
                            x_task_a[val_idx], y_cat_tensor[val_idx],
                            self.batch_size, False, False, self.seed,
                        ),
                        None, y_cat_tensor[val_idx],
                    ),
                    val_idx=val_idx,
                    val_ids=userids[val_idx],
                    **self._inner_fields(
                        _create_dataloader(
                            x_task_a[inner_idx], y_cat_tensor[inner_idx],
                            self.batch_size, False, False, self.seed,
                        ) if inner_idx is not None else None,
                        y_cat_tensor, train_idx, inner_idx),
                ),
                joint_train_loader=joint_train_loader,
            )
            gc.collect()
            return result

        # n_regions = max region id + 1 over ALL rows. The union of every fold's
        # (train ∪ val) is exactly all rows, so this equals the per-fold-scan result
        # but without materialising any fold.
        _n_regions = int(y_region_tensor.max().item()) + 1 if y_region_tensor.numel() else None
        return _LazyFoldMapping(self.n_splits, _build_fold, n_regions=_n_regions)

    def save(self, save_dir: Path) -> Path:
        if not self._task_tensors:
            raise ValueError("No folds created yet. Call create_folds() first.")

        serializable = SerializableFolds(
            task_tensors=self._task_tensors,
            fold_indices=self._fold_indices,
            config=self._config,
            created_at=datetime.now().isoformat(),
        )
        return save_folds(serializable, save_dir)

    def save_split_manifests(self, output_dir: Path) -> List[Path]:
        """Emit split_manifest_fold*.json for each fold + a top-level
        fold_set_digest.json so paired statistical tests can verify they're
        comparing the same partition.

        Only available after _create_mtl_folds() has been called.
        Returns list of paths written.

        JISA W2.3 / W1.3: also writes, per fold, ``fold{k}_static_val_placeids.csv`` (one
        ``placeid`` column: the category-val rows' placeids = the static task's test POIs, in
        val-loader order; ``k`` = the 0-based fold index of ``split_manifest_fold{k}.json``) —
        the per-fold mask of the HGI-nbr build. Written regardless of ``task_c`` (an extra
        file only: the manifests and the fold-set digest are unchanged); skipped for a fold
        split without placeids (legacy StratifiedKFold fallback).
        """
        if not hasattr(self, '_fold_manifests') or not self._fold_manifests:
            logger.warning("No fold manifests to save (not an MTL split or create_folds not called)")
            return []

        from data.fold_digest import compute_fold_set_digest

        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        paths = []

        digest = compute_fold_set_digest(self._fold_manifests)

        for manifest in self._fold_manifests:
            fold_idx = manifest['fold_idx']
            path = output_dir / f"split_manifest_fold{fold_idx}.json"
            # Embed the run-level digest in each per-fold manifest so a
            # single fold file is self-describing for paired-test code
            # that may not have access to the sibling digest.json.
            stamped = dict(manifest)
            stamped['fold_set_digest'] = digest
            with open(path, 'w') as f:
                json.dump(stamped, f, indent=2, default=_json_default)
            paths.append(path)
            logger.info(f"Split manifest written: {path}")

        for fold_idx, placeids in enumerate(getattr(self, '_static_val_placeids', None) or []):
            if placeids is None:
                continue
            path = output_dir / f"fold{fold_idx}_static_val_placeids.csv"
            pd.DataFrame({'placeid': np.asarray(placeids)}).to_csv(path, index=False)
            paths.append(path)
            logger.info(f"Static-task val placeids written: {path} ({len(placeids)} POIs)")

        digest_path = output_dir / "fold_set_digest.json"
        with open(digest_path, 'w') as f:
            json.dump({
                'fold_set_digest': digest,
                'n_folds': len(self._fold_manifests),
                'seed': self.seed,
                'state': getattr(self, 'state', None),
                'engine': getattr(self, '_engine_value', None),
            }, f, indent=2, default=_json_default)
        paths.append(digest_path)
        logger.info(f"Fold-set digest written: {digest_path} ({digest[:12]}...)")

        return paths

    @classmethod
    def load(cls, path: Path) -> Dict[int, FoldResult]:
        serialized = load_folds(path)
        return rebuild_dataloaders(serialized)
