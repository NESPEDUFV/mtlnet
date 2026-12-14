"""Centralized RNG seeding for reproducibility."""

import random

import numpy as np
import torch


def seed_everything(seed: int) -> None:
    """Seed all RNGs for deterministic execution.

    Call once at program startup before any model or data operations.
    """
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    torch.use_deterministic_algorithms(True, warn_only=True)


def fork_rng_if(enabled: bool, device: torch.device | None = None):
    """Context that restores the global RNG state on exit when ``enabled`` (else a no-op).

    Used under ``--per-fold-seed`` to keep side computations that iterate a shuffling
    DataLoader (the first-run fold's FLOPs probe) from shifting the fold's training stream,
    so a fold run alone matches its place in a full run. ``enabled=False`` returns a
    ``nullcontext`` — the default path is untouched.
    """
    import contextlib

    if not enabled:
        return contextlib.nullcontext()
    if device is not None and device.type in ("cuda", "mps"):
        return torch.random.fork_rng(device_type=device.type)
    return torch.random.fork_rng(devices=[])
