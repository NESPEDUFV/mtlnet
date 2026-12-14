"""Env-gated fold checkpoint / resume for ``mtl_cv.train_with_cross_validation``.

``MTL_FOLD_CKPT=1`` (default off: the runner never imports this module) +
``MTL_FOLD_CKPT_DIR=<dir>`` (required when on).

At the top of every fold iteration ``k >= 1`` -- after fold ``k-1``'s ``history.step()``, before
anything of fold ``k`` (the ``--per-fold-seed`` reseed included) -- the runner writes
``<dir>/state_k.pt`` atomically (tmp + flush + fsync + ``os.replace`` + directory fsync) and then
removes every older ``state_j.pt``. The file holds:

* the MLHistory state (``history.__dict__`` minus :data:`_KEEP_LIVE`): fold histories, best
  trackers, metric stores, reports, artifacts, timers, ``start_date`` (= the ORIGINAL rundir
  leaf), ``fold_ids``, ``flops``, ``model_parms``, ``curr_i_fold``;
* the export ``PredictionSink`` state (its ``captures`` of folds ``< k``), when there is a sink;
* every global RNG: python ``random``, numpy, torch CPU, torch CUDA (all devices) / MPS;
* a fingerprint of the run (argv, full config, fold keys, the split's validation indices when the
  fold mapping is an eager dict, numerics-relevant env vars, torch/numpy/python versions, device,
  sha256 of ``src/**/*.py`` + ``scripts/train.py``).

On start, the runner calls :meth:`FoldCheckpointer.resume`: with a ``state_k.pt`` present it
verifies the fingerprint (mismatch, or a state file that cannot be loaded -> :class:`FoldCkptMismatch`,
a ``SystemExit`` whose message starts with ``[FOLD-CKPT] REFUSED``; the driver then quarantines the
dir and re-runs the cell from fold 0), restores history + sink IN PLACE, restores the
RNGs LAST, and returns ``k``; the loop then skips folds ``< k``. Without a state file it returns 0
(a fresh run).

``best_state`` (CPU state-dict snapshots) of the COMPLETED folds is not written: nothing reads it
after its fold's final validation (``mtl_cv`` reads only the current fold's
``model_task.best.best_state``; storage/display/export never read ``best_state``). It is blanked
only inside the saved copy; the live history is untouched.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import random
import re
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np
import torch

logger = logging.getLogger(__name__)

FORMAT = 1
_STATE_RE = re.compile(r"^state_(\d+)\.pt$")
MISMATCH_TAG = "[FOLD-CKPT] REFUSED"   # every refusal (fingerprint mismatch, unreadable/corrupt state)

# MLHistory attributes that are NOT written / restored: bound to the live object (display,
# storage and adapter hold a back-reference to the history they were built for), or rebuilt
# identically by train.py in the new process (a pickled ``set`` can come back in a different
# iteration order, so ``tasks`` / ``datasets`` stay the live ones).
_KEEP_LIVE = frozenset({
    "_display", "_storage", "_adapter", "tasks", "datasets",
    "_save_path", "_label_map", "_verbose", "_display_report", "run_id",
})

# Env vars in the fingerprint: every MTL_* (numerics switches) except the ones below, plus these.
_ENV_EXACT = frozenset({
    "PYTHONHASHSEED", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OUTPUT_DIR", "DATA_ROOT",
    "RESULTS_ROOT", "CUBLAS_WORKSPACE_CONFIG", "NVIDIA_TF32_OVERRIDE", "INGRED_DEVICE",
    "DISABLE_AMP", "REGION_EMB_ENGINE",   # read by shared_evaluate/_single_task_train and folds.py
})
# MTL_* vars that never change a number (paths of this mechanism, sleeps, memory guards, the
# profiler, the CUDA dataset auto-fit head-room -- itself occupancy-dependent and byte-identical).
_ENV_IGNORED = frozenset({
    "MTL_FOLD_CKPT", "MTL_FOLD_CKPT_DIR", "MTL_STEP_SLEEP_MS", "MTL_RAM_HEADROOM_GB",
    "MTL_GPU_HEADROOM_GB", "MTL_PROFILE", "MTL_PROFILE_JSON",
})


class FoldCkptMismatch(SystemExit):
    """The state file belongs to another run (argv / config / env / code / split differ)."""


def enabled() -> bool:
    return os.environ.get("MTL_FOLD_CKPT", "0").strip() == "1"


def _env_relevant(key: str) -> bool:
    if key in _ENV_IGNORED:
        return False
    return key.startswith("MTL_") or key in _ENV_EXACT


def _code_digest(repo_root: Path) -> str:
    h = hashlib.sha256()
    files = sorted((repo_root / "src").rglob("*.py")) + [repo_root / "scripts" / "train.py"]
    for f in files:
        if f.is_file():
            h.update(str(f.relative_to(repo_root)).encode())
            h.update(b"\0")
            h.update(f.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def _split_digest(dataloaders) -> str:
    """sha256 over each fold's validation indices -- only for an eager ``dict`` (a lazy mapping
    would BUILD every fold here; its split is fixed by argv's --split-seed/--seed and the inputs'
    sha256 that the config already carries for per-fold arms)."""
    if not isinstance(dataloaders, dict):
        return f"lazy:{type(dataloaders).__name__}"
    h = hashlib.sha256()
    for k in sorted(dataloaders):
        fr = dataloaders[k]
        h.update(str(k).encode())
        for slot in ("next", "category", "region"):
            tfd = getattr(fr, slot, None)
            idx = getattr(tfd, "val_idx", None) if tfd is not None else None
            if idx is not None:
                h.update(slot.encode())
                h.update(np.asarray(idx.cpu() if torch.is_tensor(idx) else idx,
                                    dtype=np.int64).tobytes())
    return h.hexdigest()


def _device_desc() -> dict:
    from configs.globals import DEVICE
    d = {"device": str(DEVICE)}
    if DEVICE.type == "cuda":
        d["cuda_devices"] = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
        d["cuda"] = torch.version.cuda
    return d


def run_fingerprint(config, fold_keys, dataloaders) -> tuple[str, dict]:
    from tracking.mtlcheck_export import _plain
    repo_root = Path(__file__).resolve().parents[2]
    payload = {
        "format": FORMAT,
        "argv": list(sys.argv),
        "config": _plain(dataclasses.asdict(config)),
        "fold_keys": [int(k) for k in fold_keys],
        "split": _split_digest(dataloaders),
        "env": {k: os.environ[k] for k in sorted(os.environ) if _env_relevant(k)},
        "versions": {"torch": torch.__version__, "numpy": np.__version__,
                     "python": sys.version.split()[0]},
        "device": _device_desc(),
        "code_sha256": _code_digest(repo_root),
    }
    text = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), payload


# ------------------------------------------------------------------------------------- RNG
def capture_rng() -> dict:
    st = {"python": random.getstate(), "numpy": np.random.get_state(),
          "torch": torch.get_rng_state()}
    if torch.cuda.is_available():
        st["cuda"] = torch.cuda.get_rng_state_all()
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        st["mps"] = torch.mps.get_rng_state()
    return st


def restore_rng(st: dict) -> None:
    random.setstate(st["python"])
    np.random.set_state(st["numpy"])
    torch.set_rng_state(st["torch"])
    if "cuda" in st:
        torch.cuda.set_rng_state_all(st["cuda"])
    if "mps" in st:
        torch.mps.set_rng_state(st["mps"])


# ------------------------------------------------------------------------------------- files
def _fsync_dir(d: Path) -> None:
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def state_files(ckpt_dir: Path) -> dict[int, Path]:
    out = {}
    if ckpt_dir.is_dir():
        for p in ckpt_dir.iterdir():
            m = _STATE_RE.match(p.name)
            if m:
                out[int(m.group(1))] = p
    return out


def _completed_trackers(history, k: int):
    for fold in history.folds[:k]:
        for th in list(fold.tasks.values()) + ([fold.model_task] if fold.model_task else []):
            yield th.best


class FoldCheckpointer:
    def __init__(self, ckpt_dir: Path, fingerprint: str, payload: dict):
        self.dir = Path(ckpt_dir)
        self.fingerprint = fingerprint
        self.payload = payload

    @classmethod
    def from_env(cls, config, fold_keys, dataloaders) -> "FoldCheckpointer":
        d = os.environ.get("MTL_FOLD_CKPT_DIR", "").strip()
        if not d:
            raise SystemExit("MTL_FOLD_CKPT=1 needs MTL_FOLD_CKPT_DIR=<dir> (one dir per cell)")
        fp, payload = run_fingerprint(config, fold_keys, dataloaders)
        ck = cls(Path(d), fp, payload)
        ck.dir.mkdir(parents=True, exist_ok=True)
        for tmp in ck.dir.glob(".state_*.pt.tmp.*"):   # a save interrupted by the crash (never os.replace'd)
            tmp.unlink(missing_ok=True)
        return ck

    # ------------------------------------------------------------------ save
    def save(self, k: int, history, sink) -> Optional[Path]:
        """Write state_k.pt atomically, then drop older states. Never raises unless
        MTL_FOLD_CKPT_STRICT=1 (a missing checkpoint only costs the resume, not the run)."""
        rng = capture_rng()   # first: nothing below touches an RNG, but keep the point exact
        blanked = []
        try:
            for best in _completed_trackers(history, k):
                blanked.append((best, best.best_state))
                best.best_state = {}
            obj = {
                "format": FORMAT, "k": int(k), "fingerprint": self.fingerprint,
                "fingerprint_payload": self.payload,
                "history": {a: v for a, v in history.__dict__.items() if a not in _KEEP_LIVE},
                "sink": dict(sink.__dict__) if sink is not None else None,
                "rng": rng,
            }
            final = self.dir / f"state_{k}.pt"
            tmp = self.dir / f".state_{k}.pt.tmp.{os.getpid()}"
            with open(tmp, "wb") as f:
                torch.save(obj, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, final)
            _fsync_dir(self.dir)
        except Exception as exc:  # noqa: BLE001
            if os.environ.get("MTL_FOLD_CKPT_STRICT") == "1":
                raise
            logger.warning("[FOLD-CKPT] state_%d NOT written (%s: %s); the run continues, a crash "
                           "before the next fold boundary resumes from an older state or restarts",
                           k, type(exc).__name__, exc)
            return None
        finally:
            for best, state in blanked:
                best.best_state = state
        for j, p in state_files(self.dir).items():
            if j < k:
                p.unlink(missing_ok=True)
        logger.info("[FOLD-CKPT] wrote %s (%.1f MB)", final, final.stat().st_size / 2 ** 20)
        return final

    # ------------------------------------------------------------------ resume
    def load_latest(self):
        files = state_files(self.dir)
        if not files:
            return None
        k = max(files)
        try:   # an unloadable / truncated / foreign-format file is a refusal, never a crash of the family
            obj = torch.load(files[k], map_location=None, weights_only=False)
            ok = (isinstance(obj, dict) and obj.get("format") == FORMAT and int(obj.get("k", -1)) == k
                  and all(key in obj for key in ("fingerprint", "history", "sink", "rng")))
        except Exception as exc:  # noqa: BLE001
            raise FoldCkptMismatch(f"{MISMATCH_TAG}: {files[k]} unreadable "
                                   f"({type(exc).__name__}: {exc}); refusing to resume")
        if not ok:
            raise FoldCkptMismatch(f"{MISMATCH_TAG}: {files[k]} is not a format-{FORMAT} state_{k} "
                                   f"file; refusing to resume")
        if obj["fingerprint"] != self.fingerprint:
            old = obj.get("fingerprint_payload") or {}
            diff = sorted(key for key in set(old) | set(self.payload)
                          if old.get(key) != self.payload.get(key))
            raise FoldCkptMismatch(f"{MISMATCH_TAG} (fingerprint mismatch): {files[k]} was written by another run "
                                   f"(differs in {diff}); refusing to resume")
        return obj

    def resume(self, history, sink) -> int:
        """Restore history + sink + RNGs from the newest state file; return the fold index to
        start from (0 = no state file, a fresh run). The RNG restore is the LAST action."""
        obj = self.load_latest()
        if obj is None:
            logger.info("[FOLD-CKPT] no state in %s: fresh run", self.dir)
            return 0
        k = int(obj["k"])
        if (sink is None) != (obj["sink"] is None):
            raise FoldCkptMismatch(f"{MISMATCH_TAG}: prediction sink present now={sink is not None}, "
                                   f"in state_{k}={obj['sink'] is not None}")
        hist = obj["history"]
        if int(hist.get("curr_i_fold", -1)) != k or len(hist.get("folds", ())) != len(history.folds):
            raise FoldCkptMismatch(f"{MISMATCH_TAG}: state_{k} history is at fold "
                                   f"{hist.get('curr_i_fold')} of {len(hist.get('folds', ()))}")
        history.__dict__.update(hist)
        if sink is not None:
            sink.__dict__.update(obj["sink"])
        restore_rng(obj["rng"])
        logger.info("[FOLD-CKPT] RESUME from state_%d: folds %s restored, rundir leaf %s",
                    k, list(history.fold_ids or [])[:k], history.start_date)
        return k
