"""The effective MTL training recipe of a run, resolved once at run start (JISA extension).

Informational only: nothing here changes training. ``scripts/train.py`` resolves the record,
logs it as one line (the worker's ledger captures it), stores it in ``config.training_recipe``
(so ``config.json`` carries it) and the ``--export-predictions`` sidecar copies it, so a cell
names the loop that produced it. Every value is read through the SAME helpers the runner
uses (loss construction defaults, ``_resolve_train_amp``, ``_class_weight_flags``), so the
record cannot drift from what runs.

Recorded (MTL):

* ``mtl_loss`` + ``mtl_loss_params`` -- the loss constructor's EFFECTIVE keyword arguments:
  its signature defaults overlaid with ``config.mtl_loss_params``. This is where
  ``--mtl-loss nash_mtl`` without ``--mtl-loss-param`` shows up as NashMTL's class defaults
  (update_weights_every=1, optim_niter=20, max_norm=1.0), not the CoUrb 4/30/2.2.
* ``nash`` -- ``{update_weights_every, optim_niter, max_norm}`` when the loss is NashMTL, else None.
* ``nash_shared_clip`` / ``shared_clip_max_norm`` / ``shared_clip_source`` -- whether the shared
  parameters are clipped after each backward, to which norm, and where that norm came from:
  ``"nash.max_norm"`` (``--nash-shared-clip``) or ``"flag"`` (``--shared-clip-max-norm N``, any
  mtl loss); all three are False/None/None when the shared clip is off.
* ``model_clip_max_grad_norm`` -- the model-level clip over all parameters (0 = off).
* ``amp_train`` / ``amp_eval`` -- ``"fp32"``, ``"float16-autocast(no GradScaler)"`` or
  ``"bfloat16-autocast"``, as decided for this device and environment; ``auto_fp32`` marks the
  large-C auto default.
* ``gradient_accumulation_steps``, ``alternating_optimizer_step``, ``ce_class_weights``
  (``{"task_a", "task_b"}``), ``cat_loss_calibration``, ``device``.
* ``static_input`` -- the basename of ``--static-input-dir`` (the static task's table), only when
  set; the log line always prints ``static_input=<basename or 'engine'>``.
* ``static_extra`` -- ``<parent>/<basename of --static-extra-dir>:<D>`` (the per-place ctx block appended to
  the static task; D = its width), only when set; the log line always prints
  ``static_extra=<parent>/<basename>:<D>`` or ``static_extra=none``, after ``static_input=``.
* ``perfold_input`` -- ``<parent>/<basename>`` of ``--perfold-input-dir`` (both tasks' per-fold
  tables) and ``region_input`` -- ``--region-input-dir`` (the region slot's window table:
  ``perfold`` or the dir's label), each only when set; the log line always ends
  ``perfold_input=<label|none> region_input=<label|none>``.
* 3-task runs only (JISA W2.5, ``task_set.task_c`` set; the keys are ABSENT on a 2-task run, whose
  record is unchanged): ``task_set`` (name), ``n_tasks`` = 3, ``tasks`` (slot -> name),
  ``loss_stack`` (the fixed ``losses`` order), ``checkpoint_selector`` (``geom3``), ``n_regions``,
  ``region_head`` / ``region_head_params`` and ``ce_class_weights["task_c"] = False`` (the region CE
  is never weighted). ``amp_*`` is then keyed on the LARGEST head (the region slot).

``MTL_RECIPE_PRINT=0`` silences the log line (the record is still stored).
"""

from __future__ import annotations

import inspect
import os
from typing import Any, Mapping, Optional

_NASH_KEYS = ("update_weights_every", "optim_niter", "max_norm")
_FP16 = "float16-autocast(no GradScaler)"


def _loss_class(name: str):
    from losses.registry import _LOSS_REGISTRY, _ensure_registered
    _ensure_registered()
    return _LOSS_REGISTRY.get(name)


def effective_mtl_loss_params(config) -> dict:
    """Constructor defaults of ``config.mtl_loss`` overlaid with ``config.mtl_loss_params``,
    plus the ``scheduled_static`` ``total_epochs`` default the runner injects."""
    params = dict(getattr(config, "mtl_loss_params", {}) or {})
    if config.mtl_loss == "scheduled_static" and "total_epochs" not in params:
        params["total_epochs"] = int(config.epochs)
    cls = _loss_class(config.mtl_loss)
    out: dict = {}
    if cls is not None:
        try:
            sig = inspect.signature(cls.__init__)
        except (TypeError, ValueError):
            sig = None
        if sig is not None:
            for name, prm in sig.parameters.items():
                if name in ("self", "n_tasks", "device") or prm.kind in (
                        prm.VAR_POSITIONAL, prm.VAR_KEYWORD):
                    continue
                if prm.default is not prm.empty:
                    out[name] = prm.default
    out.update(params)
    return out


def _amp_label(active: bool, dtype) -> str:
    import torch
    if not active:
        return "fp32"
    return "bfloat16-autocast" if dtype == torch.bfloat16 else _FP16


def resolve_amp(task_b_num_classes: Optional[int], device_type: str,
                capability_major: Optional[int], env: Mapping[str, str]) -> dict:
    """Train/eval precision exactly as ``mtl_cv.train_model`` + ``mtl_eval.eval_autocast_ctx``
    decide it (the auto-fp32 branch also defaults eval to fp32 unless MTL_DISABLE_AMP_EVAL is set)."""
    from training.runners.mtl_cv import _resolve_train_amp
    from training.runners.mtl_eval import eval_amp_dtype
    auto_fp32, _disable, dtype, active = _resolve_train_amp(
        task_b_num_classes, device_type, capability_major, env)
    eval_env = env.get("MTL_DISABLE_AMP_EVAL")
    eval_disabled = (eval_env == "1" or env.get("MTL_DISABLE_AMP") == "1"
                     or (auto_fp32 and eval_env is None))
    eval_active = device_type == "cuda" and not eval_disabled
    return {
        "amp_train": _amp_label(active, dtype),
        "amp_eval": _amp_label(eval_active, eval_amp_dtype(env)),
        "auto_fp32": bool(auto_fp32),
    }


def _task_b_num_classes(config) -> int:
    """The class count the AMP decision is keyed on: task_b's (2 tasks, unchanged), or the
    LARGEST head's on a 3-task run (``mtl_cv.train_model`` keys it the same way)."""
    num_classes = (config.model_params or {}).get("num_classes", 7)
    ts = (config.model_params or {}).get("task_set")
    if ts is None:
        from tasks import LEGACY_CATEGORY_NEXT
        ts = LEGACY_CATEGORY_NEXT
    task_c = getattr(ts, "task_c", None)
    if task_c is not None:
        return max(ts.task_a.num_classes or num_classes, ts.task_b.num_classes or num_classes,
                   int(task_c.num_classes))
    return ts.task_b.num_classes or num_classes


def _three_task_record(config) -> dict:
    """The 3-task keys of the recipe record ({} on a 2-task run)."""
    ts = (config.model_params or {}).get("task_set")
    task_c = getattr(ts, "task_c", None)
    if task_c is None:
        return {}
    from training.runners.mtl_cv import LOSS_STACK_SLOTS
    slots = {"task_a": ts.task_a.name, "task_b": ts.task_b.name, "task_c": task_c.name}
    return {
        "task_set": ts.name,
        "n_tasks": 3,
        "tasks": slots,
        "loss_stack": [slots[k] for k in LOSS_STACK_SLOTS],
        "checkpoint_selector": str(getattr(config, "checkpoint_selector", None)),
        "n_regions": int(task_c.num_classes),
        "region_head": task_c.head_factory,
        "region_head_params": dict(task_c.head_params or {}),
    }


def resolve_training_recipe(config, *, device=None, env: Optional[Mapping[str, str]] = None
                            ) -> dict:
    """The effective MTL recipe of ``config`` on ``device`` under ``env`` (defaults: the run's)."""
    import torch
    if device is None:
        from configs.globals import DEVICE as device
    env = os.environ if env is None else env
    cap = torch.cuda.get_device_capability()[0] if device.type == "cuda" else None
    from training.runners.mtl_cv import _class_weight_flags

    loss_params = effective_mtl_loss_params(config)
    from losses.nash_mtl import NashMTL
    is_nash = _loss_class(config.mtl_loss) is NashMTL
    nash = {k: loss_params.get(k) for k in _NASH_KEYS} if is_nash else None
    shared_clip = bool(getattr(config, "nash_shared_clip", False))
    flag_clip = getattr(config, "shared_clip_max_norm", None)
    if flag_clip is not None:
        clip_norm, clip_source = float(flag_clip), "flag"
    elif shared_clip and nash:
        clip_norm, clip_source = float(nash["max_norm"]), "nash.max_norm"
    else:
        clip_norm, clip_source = None, None
    cw_cat, cw_reg = _class_weight_flags(config)
    recipe = {
        "mtl_loss": config.mtl_loss,
        "mtl_loss_params": loss_params,
        "nash": nash,
        "nash_shared_clip": shared_clip,
        "shared_clip_max_norm": clip_norm,
        "shared_clip_source": clip_source,
        "model_clip_max_grad_norm": float(config.max_grad_norm or 0.0),
        "gradient_accumulation_steps": int(config.gradient_accumulation_steps or 1),
        "alternating_optimizer_step": bool(getattr(config, "alternating_optimizer_step", False)),
        "ce_class_weights": {"task_a": bool(cw_cat), "task_b": bool(cw_reg)},
        "cat_loss_calibration": bool(getattr(config, "loss_calibration", None)),
        "device": device.type,
    }
    recipe.update(resolve_amp(_task_b_num_classes(config), device.type, cap, env))
    three = _three_task_record(config)
    if three:
        recipe["ce_class_weights"]["task_c"] = False
        recipe.update(three)
    static_dir = getattr(config, "static_input_dir", None)
    if static_dir:
        # Only when set, so a flags-off record (config.json / sidecar) is unchanged.
        recipe["static_input"] = static_input_label(static_dir)
    extra_dir = getattr(config, "static_extra_dir", None)
    if extra_dir:
        # Only when set, as static_input: a flags-off record is unchanged.
        recipe["static_extra"] = static_extra_label(extra_dir, getattr(config, "static_extra_dims", None))
    perfold_dir = getattr(config, "perfold_input_dir", None)
    if perfold_dir:
        # Only when set, as static_input: a flags-off record is unchanged.
        recipe["perfold_input"] = perfold_input_label(perfold_dir)
    region_dir = getattr(config, "region_input_dir", None)
    if region_dir:
        recipe["region_input"] = region_input_label(region_dir)
    return recipe


def perfold_input_label(perfold_input_dir) -> str:
    """``--perfold-input-dir`` as the recipe names it: ``<parent>/<basename>`` of the root (e.g.
    ``hgi_seq/florida``), or ``none`` when unset."""
    if not perfold_input_dir:
        return "none"
    from pathlib import Path
    p = Path(str(perfold_input_dir))
    return "/".join(p.parts[-2:]) if p.parent.name else (p.name or str(p))


def region_input_label(region_input_dir) -> str:
    """``--region-input-dir`` as the recipe names it: ``perfold``, the directory named as
    ``static_input_label`` names one (basename; ``<a>/<b>/input`` for an engine-style ``input``
    dir), or ``none`` when unset."""
    if not region_input_dir:
        return "none"
    if str(region_input_dir) == "perfold":
        return "perfold"
    return static_input_label(region_input_dir)


def static_extra_label(static_extra_dir, dims) -> str:
    """``--static-extra-dir`` as the recipe names it: ``<parent>/<basename>:<D>`` -- with
    ctx_build.py's ``<root>/<block>/<state>/`` layout that is ``ctx/florida:103``,
    ``ctx64/florida:64`` -- or ``none`` when unset. (Same label in the ``Static extra`` log line
    and the static cell's ``engine`` suffix.)"""
    if not static_extra_dir:
        return "none"
    from pathlib import Path
    p = Path(str(static_extra_dir))
    name = "/".join(p.parts[-2:]) if p.parent.name else (p.name or str(p))
    return f"{name}:{dims}"


def static_input_label(static_input_dir) -> str:
    """``--static-input-dir`` as the recipe names it: the directory's basename, or ``engine``.

    The engine layout's own ``<engine>/<state>/input`` would name every table ``input``, so a
    dir named ``input`` is named by its last three components instead."""
    if not static_input_dir:
        return "engine"
    from pathlib import Path
    p = Path(str(static_input_dir))
    if p.name == "input" and len(p.parts) >= 3:
        return "/".join(p.parts[-3:])
    return p.name or str(p)


def format_recipe_line(recipe: Mapping[str, Any]) -> str:
    """One greppable log line: ``[recipe] key=value ...``."""
    nash = recipe.get("nash")
    nash_txt = ("nash(update_weights_every={update_weights_every},optim_niter={optim_niter},"
                "max_norm={max_norm})".format(**nash)) if nash else "nash=n/a"
    # --nash-shared-clip keeps its original wording ``on(<norm>)``; the flag-driven clip
    # (--shared-clip-max-norm) names its source: ``on(<norm>,flag)``.
    if recipe.get("shared_clip_source") == "flag":
        clip = f"shared_clip=on({recipe.get('shared_clip_max_norm')},flag)"
    elif recipe.get("nash_shared_clip"):
        clip = f"shared_clip=on({recipe.get('shared_clip_max_norm')})"
    else:
        clip = "shared_clip=off"
    tasks_txt = ""
    if recipe.get("n_tasks"):
        tasks_txt = (f"tasks={recipe.get('n_tasks')}({','.join(recipe.get('loss_stack') or [])}) "
                     f"selector={recipe.get('checkpoint_selector')} "
                     f"n_regions={recipe.get('n_regions')} ")
    return (f"[recipe] {tasks_txt}mtl_loss={recipe.get('mtl_loss')} {nash_txt} {clip} "
            f"model_clip={recipe.get('model_clip_max_grad_norm')} "
            f"amp_train={recipe.get('amp_train')} amp_eval={recipe.get('amp_eval')} "
            f"auto_fp32={recipe.get('auto_fp32')} "
            f"grad_accum={recipe.get('gradient_accumulation_steps')} "
            f"alternating={recipe.get('alternating_optimizer_step')} "
            f"ce_class_weights={recipe.get('ce_class_weights')} device={recipe.get('device')} "
            f"mtl_loss_params={recipe.get('mtl_loss_params')} "
            f"static_input={recipe.get('static_input') or 'engine'} "
            f"static_extra={recipe.get('static_extra') or 'none'} "
            f"perfold_input={recipe.get('perfold_input') or 'none'} "
            f"region_input={recipe.get('region_input') or 'none'}")


def recipe_print_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return env.get("MTL_RECIPE_PRINT", "1").strip() != "0"


__all__ = ["effective_mtl_loss_params", "resolve_amp", "resolve_training_recipe",
           "format_recipe_line", "perfold_input_label", "recipe_print_enabled",
           "region_input_label", "static_extra_label", "static_input_label"]
