"""Per-row prediction export in the `mtlcheck compare` schema (JISA extension, HYBRID_SPEC §1/§3).

Opt-in only: nothing here runs unless ``scripts/train.py --export-predictions DIR`` is given.
With the flag off no object from this module is constructed and every runner takes its
pre-existing path unchanged.

What gets written, per (arm, execution) cell ``<DIR>/<arm>-<state>-p<split_seed>s<model_seed>/``:

* ``predictions.parquet`` — one row per evaluated validation item × task, scored ONCE by the
  selected checkpoint, with EXACTLY the mtlcheck columns (``COLUMNS``) plus the four-column
  distribution block (``DISTRIBUTION_COLUMNS``).
* ``predictions_meta.json`` — the schema-v2 sidecar. MTL cells also carry ``training_recipe``
  (``training.recipe``: effective NashMTL parameters, shared/model clip, AMP mode, ...). ``sealed=False`` by default: the runner
  selects the checkpoint on the same fold it reports. Under ``--inner-validation`` the epoch is
  chosen on a user-disjoint inner split of the training block and the outer fold is scored once,
  so the cell is written ``sealed=True`` with ``inner_validation=True``, ``inner_split_seed``,
  ``inner_splits`` and ``selection_stream="inner_val"``; without the flag those four keys are
  ABSENT (mtlcheck reads them as optional).
* ``result.json`` — ``folds[i].selection = {"epoch", "metric": "f1", "value", ...}``; the
  ladder (``mtlcheck`` §2a) reads the per-fold delta from here. Sealed: ``value`` is the INNER
  macro-F1 at the selected epoch (the ladder must never read the outer fold).

Row identity
------------
``userid`` is the bootstrap cluster and ``(fold, userid, window_id)`` is the pairing key:

* next-category rows (``--task next``; the next head of ``--task mtl``; both heads of the
  check2hgi MTL track): ``userid`` = user id, ``window_id`` = the row's 0-based position in
  next.parquet AS STORED (``data.folds.load_row_ids`` undoes the NaN-label drop shift, so the id
  names the parquet row that was actually evaluated).
* static category rows (``--task category``; the category head of legacy ``--task mtl``):
  ``userid`` := placeid, ``window_id`` = row position in category.parquet.
* next-region rows (JISA phase 2: the ``next_region`` slot of a 3-task legacy ``--task mtl``,
  task ``reg`` in the SAME cell as the next head's ``cat`` rows, same partition): the next rows'
  ids. A window whose target POI is outside every region (label ``-1``) is trained with the
  region loss ignoring it and is EXCLUDED from the reg rows (``CellSlot.ignore_label``): the reg
  task has fewer rows than the cat task of the same cell, and its ``train_labels["reg/<fold>"]``
  are the region ids of that fold's training rows, ``-1`` excluded. The cat rows are untouched.

Conventions
-----------
* ``selected_epoch`` and ``selection.epoch`` are 1-based (mtlcheck's ``scoring`` convention);
  ingred's ``BestModelTracker.best_epoch`` is 0-based, so the writer adds 1.
* ``rank_of_true`` = ``1 + #{classes with a strictly higher logit}`` (mtlcheck
  ``_rank_and_ties``); ``y_pred`` = ``argmax`` of the same logits the classification report used.
* ``top_log_probs`` are log-softmax values quantised to fp16 and stored as float32 lists, exactly
  like mtlcheck's ``StreamingMetrics._retain_distribution`` + ``FoldPredictions.to_frame``;
  ``logsumexp`` and ``true_prob`` are fp32.
* ``partition_hash`` = ``sha256(concat_i(str(i) + val_idx_i.astype(int64).tobytes()))[:12]`` over
  ALL folds of the split (fold id order), where ``val_idx_i`` is the splitter's validation index
  array in its own row space (post-NaN-drop for next.parquet).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import torch

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2

#: mtlcheck ``eval/predictions.py`` COLUMNS, in order. Validated exactly by the reader.
COLUMNS = (
    "state", "arm", "task", "split_seed", "partition_hash", "model_seed",
    "fold", "userid", "window_id", "selected_epoch", "y_true", "y_pred", "rank_of_true",
)
#: The optional distribution block — present together or not at all.
DISTRIBUTION_COLUMNS = ("top_ids", "top_log_probs", "true_prob", "logsumexp")

#: K for the closed 7-class category space (HYBRID_SPEC §3).
CATEGORY_TOP_K = 7
#: K for a region head (check2hgi MTL track); 20 keeps Acc@10 abstention curves expressible.
REGION_TOP_K = 20

#: ExperimentConfig fields EXCLUDED from ``science_fingerprint`` because they cannot change a
#: number: the run label, a filesystem path, checkpoint/telemetry switches and the config-schema
#: version. Everything else in ``asdict(config)`` — state, engine, task, model + params, every
#: optimiser/scheduler/loss/selection field, folds, ``seed``, windowing — is hashed, together with
#: the non-config science inputs passed in ``extra`` (split seed, per-fold reseeding). Device
#: and precision are not config fields and are not hashed.
SCIENCE_EXCLUDED_FIELDS = frozenset({
    "name",                       # run label
    "per_fold_transition_dir",    # a path (the log_T content it points at is not hashed)
    "static_input_dir",           # a path; the table it points at IS hashed via static_input_sha256
    "static_extra_dir",           # a path; its ctx.parquet IS hashed via static_extra_sha256 (+ D)
    "perfold_input_dir",          # a path; every fold table IS hashed via perfold_input_sha256
    "region_input_dir",           # a path (or "perfold"); its table(s) ARE hashed via region_input_sha256
    "save_task_best_snapshots",   # writes extra checkpoint files only
    "schema_version",             # config schema bookkeeping
})

#: Fields that are RECORDS of the run, derived from hashed fields plus device/precision (which
#: this fingerprint does not hash, see above): never hashed. ``training_recipe`` is the effective
#: loop resolved at run start (``training.recipe``); it travels in the sidecar instead.
SCIENCE_RECORD_FIELDS = frozenset({"training_recipe"})

#: Opt-in science switches added after cells were already banked: hashed only when they leave
#: their default, so a flags-off config keeps the fingerprint it had before the field existed.
SCIENCE_ELIDED_DEFAULTS: Mapping[str, Any] = {"nash_shared_clip": False,
                                               "shared_clip_max_norm": None,
                                               "n_regions": None,
                                               "static_input_sha256": None,
                                               "static_extra_sha256": None,
                                               "static_extra_dims": None,
                                               "perfold_input_sha256": None,
                                               "region_input_sha256": None}


# --------------------------------------------------------------------------- hashing

def partition_hash(val_indices: Sequence[np.ndarray]) -> str:
    """mtlcheck ``predictions.partition_hash`` over the folds' validation index arrays."""
    digest = hashlib.sha256()
    for index, val in enumerate(val_indices):
        digest.update(str(index).encode())
        digest.update(np.asarray(val, dtype=np.int64).tobytes())
    return digest.hexdigest()[:12]


def _plain(obj: Any) -> Any:
    """JSON-stable projection: dataclasses → dicts, Enums → values, callables → names."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _plain(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(_plain(v) for v in obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if callable(obj):
        return f"{getattr(obj, '__module__', '')}.{getattr(obj, '__qualname__', type(obj).__name__)}"
    # Unknown object: its type name only — a repr could embed a memory address and make the
    # fingerprint unstable across processes.
    return f"<{type(obj).__module__}.{type(obj).__qualname__}>"


def science_fingerprint(config: Any, extra: Optional[Mapping[str, Any]] = None) -> str:
    """sha256 over the sorted science-relevant config fields (+ ``extra``); full hex digest."""
    raw = dataclasses.asdict(config) if dataclasses.is_dataclass(config) else dict(config)
    payload = {k: v for k, v in raw.items()
               if k not in SCIENCE_EXCLUDED_FIELDS and k not in SCIENCE_RECORD_FIELDS
               and not (k in SCIENCE_ELIDED_DEFAULTS and v == SCIENCE_ELIDED_DEFAULTS[k])}
    payload["__extra__"] = dict(extra or {})
    text = json.dumps(_plain(payload), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- capture

class RowOutputAccumulator:
    """Per-row reductions of the final-evaluation logits, one batch at a time.

    Never holds an [N, C] tensor: each batch is reduced to (argmax, rank, top-K, logsumexp,
    true-class probability) and moved to CPU, so a region head's full logit matrix is never
    materialised.
    """

    def __init__(self, top_k: int, ignore_index: Optional[int] = None):
        self.top_k = int(top_k)
        #: Label meaning "no class" (the region slot's -1): kept verbatim in ``y_true`` (the writer
        #: drops those rows), replaced by class 0 only to index the logits, so rank / true_prob
        #: of such a row are meaningless and never exported.
        self.ignore_index = ignore_index
        self._parts: dict[str, list[np.ndarray]] = {
            k: [] for k in ("y_true", "y_pred", "rank_of_true", *DISTRIBUTION_COLUMNS)
        }
        self.n_rows = 0

    @torch.no_grad()
    def update(self, logits: torch.Tensor, targets: torch.Tensor) -> None:
        logits = logits.detach()
        targets = targets.to(logits.device).long()
        # Same tensor + op the classification report uses → identical predictions.
        pred = logits.argmax(dim=1)
        wide = logits.float()  # fp16 → fp32 is exact, so comparisons below match `logits`
        index = targets
        if self.ignore_index is not None:
            index = torch.where(targets == self.ignore_index, torch.zeros_like(targets), targets)
        target_score = wide.gather(1, index.unsqueeze(1))
        rank = 1 + (wide > target_score).sum(dim=1)
        k = min(self.top_k, wide.shape[1])
        values, indices = wide.topk(k, dim=1)
        lse = torch.logsumexp(wide, dim=1)
        top_log_probs = (values - lse.unsqueeze(1)).to(torch.float16)
        true_prob = (target_score.squeeze(1) - lse).exp()
        for name, tensor in (("y_true", targets), ("y_pred", pred), ("rank_of_true", rank),
                             ("top_ids", indices.to(torch.int32)),
                             ("top_log_probs", top_log_probs),
                             ("true_prob", true_prob), ("logsumexp", lse)):
            self._parts[name].append(tensor.cpu().numpy())
        self.n_rows += int(logits.shape[0])

    def finalize(self, n_rows: Optional[int] = None) -> dict[str, np.ndarray]:
        """Concatenate, truncated to ``n_rows`` (de-duplicates a cycled shorter MTL loader).

        ``zip_longest_cycle`` re-iterates the shorter val loader to match the longer one; with
        shuffle=False its first ``len(dataset)`` rows are exactly one pass in val_idx order.
        """
        if self.n_rows == 0:
            raise ValueError("no rows captured")
        out = {k: np.concatenate(v, axis=0) for k, v in self._parts.items()}
        if n_rows is not None:
            if n_rows > self.n_rows:
                raise ValueError(f"asked for {n_rows} rows but only {self.n_rows} were captured")
            out = {k: v[:n_rows] for k, v in out.items()}
        return out


@dataclass
class FoldCapture:
    """One (slot, fold) final evaluation of the selected checkpoint."""

    slot: str                 # FoldResult attribute: 'category' | 'next'
    fold: int                 # real fold id
    selected_epoch: int       # 1-based
    selection: dict           # {"epoch","metric":"f1","value",...}
    outputs: dict             # RowOutputAccumulator.finalize()


class PredictionSink:
    """Collects ``FoldCapture`` records from the runners (constructed only when exporting)."""

    def __init__(self, top_k_by_slot: Mapping[str, int],
                 ignore_index_by_slot: Optional[Mapping[str, int]] = None):
        self.top_k_by_slot = dict(top_k_by_slot)
        self.ignore_index_by_slot = dict(ignore_index_by_slot or {})
        self.captures: list[FoldCapture] = []

    def accumulator(self, slot: str) -> RowOutputAccumulator:
        return RowOutputAccumulator(self.top_k_by_slot.get(slot, CATEGORY_TOP_K),
                                    ignore_index=self.ignore_index_by_slot.get(slot))

    def add(self, slot: str, fold: int, selected_epoch: int, selection: dict,
            accumulator: RowOutputAccumulator, n_rows: Optional[int] = None) -> None:
        self.captures.append(FoldCapture(
            slot=slot, fold=int(fold), selected_epoch=int(selected_epoch),
            selection=dict(selection), outputs=accumulator.finalize(n_rows),
        ))

    def for_slot(self, slot: str) -> list[FoldCapture]:
        return sorted((c for c in self.captures if c.slot == slot), key=lambda c: c.fold)


def single_task_selection(best_epoch0: int, best_value: float,
                          stream: Optional[str] = None) -> dict:
    """Selection block of a dedicated (single-task) run: own best epoch by val macro-F1.

    ``stream`` (default None = key absent): the stream the epoch was chosen on —
    ``"inner_val"`` under ``--inner-validation``, where ``value`` is the inner macro-F1.
    """
    sel = {"epoch": int(best_epoch0) + 1, "metric": "f1", "value": float(best_value),
           "lane": "diag_best", "min_best_epoch": 0}
    if stream is not None:
        sel["stream"] = stream
    return sel


def sealed_evaluation_record(selected: Mapping[str, tuple], reports: Mapping[str, Any], *,
                             joint: Optional[Mapping[str, Any]] = None,
                             task_extra: Optional[Mapping[str, Mapping[str, Any]]] = None) -> dict:
    """Per-fold label for a ``--inner-validation`` run (saved as ``fold{i}_sealed_evaluation.json``).

    Under inner validation the per-epoch ``val`` metrics in MLHistory (``metrics/fold*_val.csv``,
    standard scores, fold info) are INNER-validation metrics; the fold's classification report is
    the single OUTER read of the selected checkpoint. This record says so explicitly and pairs,
    per task, the selected epoch with its inner macro-F1 and the outer report's numbers.
    ``selected``: task -> ``(epoch0, inner_f1)`` (0-based epoch as tracked; written 1-based).
    ``joint``: MTL only — ``{"selector", "epoch0", "value"}`` of the joint checkpoint selector.
    ``task_extra`` (default None = absent): extra per-task keys merged into ``tasks[task]`` — the
    3-task region slot adds its inner Acc@10 at the selected epoch and the outer Acc@1/Acc@10.
    """
    out: dict = {
        "selection_stream": "inner_val",
        "val_metrics_stream": "inner_val",
        "report_stream": "outer_fold",
        "outer_reads": 1,
        "tasks": {},
    }
    if joint is not None:
        out["joint"] = {
            "selector": joint.get("selector"),
            "selected_epoch": int(joint["epoch0"]) + 1 if joint.get("epoch0", -1) >= 0 else None,
            "inner_selector_value": joint.get("value"),
        }
    for task, (epoch0, inner_f1) in selected.items():
        report = reports.get(task) or {}
        macro = report.get("macro avg") or {}
        out["tasks"][task] = {
            "selected_epoch": int(epoch0) + 1 if epoch0 is not None and epoch0 >= 0 else None,
            "inner_f1_at_selected_epoch": None if inner_f1 is None else float(inner_f1),
            "outer_report_macro_f1": macro.get("f1-score"),
            "outer_report_accuracy": report.get("accuracy"),
        }
        if task_extra and task in task_extra:
            out["tasks"][task].update(dict(task_extra[task]))
    return out


# --------------------------------------------------------------------------- writing

@dataclass
class CellSlot:
    """How one captured slot lands in a cell: its mtlcheck task and its row space."""

    slot: str                       # 'category' | 'next' | 'region'
    task: str                       # 'cat' | 'reg'
    ids: np.ndarray                 # userid (or placeid) per row of the split's row space
    window_ids: np.ndarray          # window_id per row of the split's row space
    labels: np.ndarray              # label per row of the split's row space (cross-check)
    train_indices: dict[int, np.ndarray]
    val_indices: dict[int, np.ndarray]
    top_k: int = CATEGORY_TOP_K
    #: Rows whose label equals this are EXCLUDED from the cell (rows, train_labels); default None
    #: = every row kept. The 3-task region slot passes -1 (target outside every region). The
    #: partition hash is still computed over the FULL val_indices, so the slot shares its cell's
    #: partition with the next head.
    ignore_label: Optional[int] = None


def cell_dirname(arm: str, state: str, split_seed: int, model_seed: int) -> str:
    return f"{arm}-{state}-p{int(split_seed)}s{int(model_seed)}"


def _slot_frame(slot: CellSlot, cap: FoldCapture, *, state: str, arm: str, split_seed: int,
                p_hash: str, model_seed: int):
    import pandas as pd

    val_idx = np.asarray(slot.val_indices[cap.fold], dtype=np.int64)
    out = cap.outputs
    n = len(out["y_true"])
    if n != len(val_idx):
        raise ValueError(
            f"{slot.slot}/fold{cap.fold}: captured {n} rows but the split's validation set has "
            f"{len(val_idx)} — the ids would not refer to the evaluated rows")
    expected = np.asarray(slot.labels, dtype=np.int64)[val_idx]
    if not np.array_equal(np.asarray(out["y_true"], dtype=np.int64), expected):
        raise ValueError(
            f"{slot.slot}/fold{cap.fold}: captured y_true disagrees with labels[val_idx] — the "
            f"evaluated row order is not val_idx order (stale cache or row-space mismatch)")
    if slot.ignore_label is not None:
        keep = expected != int(slot.ignore_label)
        val_idx = val_idx[keep]
        out = {k: np.asarray(v)[keep] for k, v in out.items()}
        n = int(keep.sum())
    frame = pd.DataFrame({
        "state": state, "arm": arm, "task": slot.task,
        "split_seed": np.int64(split_seed), "partition_hash": p_hash,
        "model_seed": np.int64(model_seed), "fold": np.int64(cap.fold),
        "userid": np.asarray(slot.ids, dtype=np.int64)[val_idx],
        "window_id": np.asarray(slot.window_ids, dtype=np.int64)[val_idx],
        "selected_epoch": np.int64(cap.selected_epoch),
        "y_true": np.asarray(out["y_true"], dtype=np.int64),
        "y_pred": np.asarray(out["y_pred"], dtype=np.int64),
        "rank_of_true": np.asarray(out["rank_of_true"], dtype=np.int64),
    }, index=pd.RangeIndex(n))[list(COLUMNS)]
    frame["top_ids"] = list(np.asarray(out["top_ids"], dtype=np.int32))
    frame["top_log_probs"] = list(np.asarray(out["top_log_probs"], dtype=np.float32))
    frame["true_prob"] = np.asarray(out["true_prob"], dtype=np.float32)
    frame["logsumexp"] = np.asarray(out["logsumexp"], dtype=np.float32)
    return frame


#: Sidecar keys owned by the inner-validation switch: written by ``write_cell`` only when
#: ``inner_split_seed`` is given, never accepted through ``meta_extra``.
INNER_META_KEYS = ("inner_validation", "inner_split_seed", "inner_splits", "selection_stream")


def write_cell(directory: Path, *, state: str, arm: str, split_seed: int, model_seed: int,
               slots: Sequence[CellSlot], sink: PredictionSink, n_folds_split: int,
               meta_extra: Mapping[str, Any], result_extra: Optional[Mapping[str, Any]] = None,
               inner_split_seed: Optional[int] = None, inner_splits: Optional[int] = None,
               ) -> Path:
    """Write one cell (parquet + sidecar + result.json), staged then swapped atomically.

    ``inner_split_seed`` (default None = legacy, ``sealed=False``, no inner keys): the cell was
    selected on an inner-validation split carved with this seed (``--inner-validation``) — it is
    written ``sealed=True`` with ``INNER_META_KEYS``; every captured selection must then carry
    ``stream="inner_val"`` (refused otherwise: a sealed label on an outer-selected fold would be
    false).
    """
    import pandas as pd

    directory = Path(directory)
    if (directory / "predictions.parquet").exists():
        raise FileExistsError(f"{directory} already holds a prediction cell; refusing to overwrite")
    for key in ("science_fingerprint", "recipe", "study", "lineage"):
        if not meta_extra.get(key):
            raise ValueError(f"sidecar needs a non-empty {key!r} (mtlcheck META_EXTRA_REQUIRED)")
    clash = sorted(set(meta_extra) & set(INNER_META_KEYS))
    if clash:
        raise ValueError(f"{clash} are set by write_cell(inner_split_seed=...), not meta_extra")
    sealed = inner_split_seed is not None
    if sealed:
        streams = {c.selection.get("stream") for c in sink.captures}
        if streams != {"inner_val"}:
            raise ValueError(f"sealed cell, but the captured selections came from {streams}; "
                             f"every fold must have been selected on the inner validation split")

    hashes = set()
    frames, train_labels, selected, top_k = [], {}, {}, {}
    folds_seen: dict[int, dict] = {}
    for slot in slots:
        all_folds = sorted(slot.val_indices)
        if all_folds != list(range(n_folds_split)):
            raise ValueError(f"{slot.slot}: split indices cover folds {all_folds}, expected "
                             f"0..{n_folds_split - 1}")
        p_hash = partition_hash([slot.val_indices[i] for i in all_folds])
        hashes.add(p_hash)
        caps = sink.for_slot(slot.slot)
        if not caps:
            raise ValueError(f"no captured predictions for slot {slot.slot!r}")
        for cap in caps:
            frames.append(_slot_frame(slot, cap, state=state, arm=arm, split_seed=split_seed,
                                      p_hash=p_hash, model_seed=model_seed))
            n_slot_rows = len(frames[-1])
            tr = np.asarray(slot.labels, dtype=np.int64)[np.asarray(slot.train_indices[cap.fold])]
            if slot.ignore_label is not None:
                tr = tr[tr != int(slot.ignore_label)]
            train_labels[f"{slot.task}/{cap.fold}"] = sorted(int(v) for v in np.unique(tr))
            selected[f"{slot.task}/{cap.fold}"] = int(cap.selected_epoch)
            top_k[slot.task] = int(np.asarray(cap.outputs["top_ids"]).shape[1])
            entry = folds_seen.setdefault(cap.fold, {"fold": cap.fold, "rows": {}})
            entry["rows"][slot.task] = int(n_slot_rows)
            if slot.task == "cat":
                entry["selection"] = dict(cap.selection)
            else:
                # `joint_best.cat_f1` names the cell's CAT task; on a reg slot it would be a
                # mislabelled reg F1, so the reg block keeps only its own fields.
                reg_sel = {k: v for k, v in cap.selection.items() if k != "joint_best"}
                entry.setdefault("selection_by_task", {})[slot.task] = reg_sel
    if len(hashes) != 1:
        raise ValueError(f"one cell must come from ONE partition; got {sorted(hashes)}")
    p_hash = hashes.pop()

    frame = pd.concat(frames, ignore_index=True)
    sidecar = {
        "schema_version": SCHEMA_VERSION,
        "state": state,
        "arm": arm,
        "split_seed": int(split_seed),
        "partition_hash": p_hash,
        "model_seed": int(model_seed),
        "sealed": sealed,
        "rows": int(len(frame)),
        "has_distribution": True,
        "top_k": top_k,
        "users": int(frame["userid"].nunique()),
        "train_labels": train_labels,
        "selected_epoch": selected,
        **dict(meta_extra),
    }
    if sealed:
        sidecar.update({
            "inner_validation": True,
            "inner_split_seed": int(inner_split_seed),
            "inner_splits": int(inner_splits) if inner_splits is not None else None,
            "selection_stream": "inner_val",
        })
    folds = [folds_seen[k] for k in sorted(folds_seen)]
    for entry in folds:
        # mtlcheck's ladder reads `selection` per fold; a joint cell carries the reg block too.
        reg = (entry.get("selection_by_task") or {}).get("reg")
        sel = entry.get("selection")
        if sel is not None and reg is not None and "joint_best" in sel and "top10_indist" in reg:
            sel["joint_best"]["top10_indist"] = reg["top10_indist"]
        if sealed:
            entry["eval_stream"] = "inner_val"  # mtlcheck result.json: the selection stream
    result = {
        "schema_version": 1,
        "produced_by": "ingred",
        "state": state, "arm": arm,
        "split_seed": int(split_seed), "model_seed": int(model_seed),
        "partition_hash": p_hash,
        "science_fingerprint": meta_extra["science_fingerprint"],
        "recipe": meta_extra["recipe"], "study": meta_extra["study"],
        "sealed": sealed,
        **({"inner_validation": True, "inner_split_seed": int(inner_split_seed)}
           if sealed else {}),
        "units": "fractions in [0,1]; epochs 1-based",
        "folds": folds,
        **dict(result_extra or {}),
    }

    directory.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    staging = {
        "predictions.parquet": directory / f"predictions.{pid}.tmp.parquet",
        "predictions_meta.json": directory / f"predictions_meta.{pid}.tmp.json",
        "result.json": directory / f"result.{pid}.tmp.json",
    }
    try:
        frame.to_parquet(staging["predictions.parquet"], index=False)
        staging["predictions_meta.json"].write_text(json.dumps(sidecar, indent=1))
        staging["result.json"].write_text(json.dumps(result, indent=1))
        # Sidecar and result first, rows last: a reader never sees rows without their sidecar.
        os.replace(staging["result.json"], directory / "result.json")
        os.replace(staging["predictions_meta.json"], directory / "predictions_meta.json")
        os.replace(staging["predictions.parquet"], directory / "predictions.parquet")
    finally:
        for tmp in staging.values():
            tmp.unlink(missing_ok=True)
    logger.info("[export-predictions] %s: %d rows, %d users, partition %s (%s)",
                directory, len(frame), sidecar["users"], p_hash,
                f"SEALED, inner_split_seed={inner_split_seed}" if sealed else "NOT sealed")
    return directory


__all__ = [
    "SCHEMA_VERSION", "COLUMNS", "DISTRIBUTION_COLUMNS", "CATEGORY_TOP_K", "REGION_TOP_K",
    "SCIENCE_EXCLUDED_FIELDS", "SCIENCE_RECORD_FIELDS", "SCIENCE_ELIDED_DEFAULTS", "partition_hash", "science_fingerprint",
    "RowOutputAccumulator", "FoldCapture", "PredictionSink", "single_task_selection",
    "sealed_evaluation_record", "INNER_META_KEYS",
    "CellSlot", "cell_dirname", "write_cell",
]
