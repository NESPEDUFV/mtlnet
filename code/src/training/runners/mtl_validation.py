import torch
from sklearn.metrics import classification_report

from utils.progress import zip_longest_cycle
from configs.globals import DEVICE
from training.runners.mtl_eval import eval_autocast_ctx

def validation_best_model(data_next,
                          data_category,
                          best_next,
                          best_category,
                          model,
                          capture=None,
                          region=False):
    """Validate best models for both tasks using zip_longest_cycle (matches training coverage).

    ``capture`` (default None = unchanged): a dict ``{"next": acc, "category": acc}`` of
    ``RowOutputAccumulator`` (JISA ``--export-predictions``) fed the same logits the reports'
    argmax is taken from. The shorter task's loader is CYCLED here, so its accumulator sees
    duplicate rows; the caller truncates to ``len(loader.dataset)`` (one shuffle=False pass).
    The reports themselves are computed exactly as before, cycled rows included.

    ``region`` (JISA W2.5, 3-task runs; default False = everything above, unchanged, 2-tuple): the
    next loader's ``y`` is ``[B, 2]`` and the model returns ``(cat, next, region)``. Only the
    single-checkpoint fast path is supported (``best_next is best_category``, the runner's only
    call). Returns ``(report_next, report_category, report_region)``; ``report_region`` is a
    COMPACT report (``accuracy``, ``macro avg``, ``weighted avg`` — the per-class dict of
    ``classification_report`` would hold up to 8 501 regions) over the LABELLED rows (``y >= 0``)
    of ONE pass over the next val loader (cycled repeats are not counted), plus a private
    ``"_outer"`` block (outer Acc@1/Acc@10 and row counts) that the caller pops. ``capture["region"]``
    (an accumulator built with ``ignore_index=-1``) is fed every batch like the others; the export
    drops the unmapped rows.
    """
    _cap_next = capture.get("next") if capture is not None else None
    _cap_cat = capture.get("category") if capture is not None else None
    if region:
        if best_next is not best_category:
            raise ValueError("validation_best_model(region=True) supports the single joint "
                             "checkpoint only (best_next is best_category)")
        return _validation_best_model_region(data_next, data_category, best_next, model,
                                             capture)

    all_pred_next = []
    all_truth_next = []
    all_pred_category = []
    all_truth_category = []

    # Same fp32-eval escape hatch as mtl_eval.evaluate_model (MTL_DISABLE_AMP_EVAL=1).
    _autocast_ctx = eval_autocast_ctx(DEVICE)

    with torch.no_grad():
        if best_next is best_category:
            # pipeline_audit 2026-07-01 (V10) — fast path for the standard
            # caller (mtl_cv passes the SAME joint_best_state for both slots):
            # ONE pass, both heads' argmax collected from the same forwards.
            # Byte-identical to the two-pass path: same fresh iterators over
            # shuffle=False val loaders → same batches in the same order, same
            # weights, same autocast ctx; the second pass's out_category was
            # the same forward on the same inputs. Saves one full joint val
            # pass per fold (~5 s at TX, ~1 s at AL).
            model.load_state_dict(best_next)
            model.eval()
            for batch_next, batch_category in zip_longest_cycle(data_next, data_category):
                x_next, y_next = batch_next
                if x_next.device != DEVICE:
                    x_next = x_next.to(DEVICE, non_blocking=True)
                    y_next = y_next.to(DEVICE, non_blocking=True)
                x_category, y_category = batch_category
                if x_category.device != DEVICE:
                    x_category = x_category.to(DEVICE, non_blocking=True)
                    y_category = y_category.to(DEVICE, non_blocking=True)
                with _autocast_ctx:
                    out_category, out_next = model((x_category, x_next))
                # Accumulate on-device; single bulk transfer after the loop
                all_pred_next.append(torch.argmax(out_next, dim=1))
                all_truth_next.append(y_next)
                all_pred_category.append(torch.argmax(out_category, dim=1))
                all_truth_category.append(y_category)
                if _cap_next is not None:
                    _cap_next.update(out_next, y_next)
                if _cap_cat is not None:
                    _cap_cat.update(out_category, y_category)
        else:
            model.load_state_dict(best_next)
            model.eval()
            for batch_next, batch_category in zip_longest_cycle(data_next, data_category):
                x_next, y_next = batch_next
                if x_next.device != DEVICE:
                    x_next = x_next.to(DEVICE, non_blocking=True)
                    y_next = y_next.to(DEVICE, non_blocking=True)
                x_category, _ = batch_category
                if x_category.device != DEVICE:
                    x_category = x_category.to(DEVICE, non_blocking=True)
                with _autocast_ctx:
                    out_category, out_next = model((x_category, x_next))
                pred_next_class = torch.argmax(out_next, dim=1)
                # Accumulate on-device; single bulk transfer after the loop
                all_pred_next.append(pred_next_class)
                all_truth_next.append(y_next)
                if _cap_next is not None:
                    _cap_next.update(out_next, y_next)

            model.load_state_dict(best_category)
            model.eval()
            for batch_next, batch_category in zip_longest_cycle(data_next, data_category):
                x_next, _ = batch_next
                if x_next.device != DEVICE:
                    x_next = x_next.to(DEVICE, non_blocking=True)
                x_category, y_category = batch_category
                if x_category.device != DEVICE:
                    x_category = x_category.to(DEVICE, non_blocking=True)
                    y_category = y_category.to(DEVICE, non_blocking=True)
                with _autocast_ctx:
                    out_category, out_next = model((x_category, x_next))
                pred_category_class = torch.argmax(out_category, dim=1)
                all_pred_category.append(pred_category_class)
                all_truth_category.append(y_category)
                if _cap_cat is not None:
                    _cap_cat.update(out_category, y_category)

    # Single GPU→CPU transfer for sklearn
    pred_next = torch.cat(all_pred_next).cpu()
    truth_next = torch.cat(all_truth_next).cpu()
    pred_category = torch.cat(all_pred_category).cpu()
    truth_category = torch.cat(all_truth_category).cpu()

    # Generate classification reports
    report_next = classification_report(truth_next, pred_next, output_dict=True, zero_division=0)
    report_category = classification_report(truth_category, pred_category, output_dict=True, zero_division=0)
    return report_next, report_category


def _compact_report(truth, pred, hit10) -> dict:
    """``accuracy`` + ``macro avg`` + ``weighted avg`` exactly as ``classification_report`` computes
    them (labels = the union of true and predicted ids), without the per-class rows."""
    import numpy as np
    from sklearn.metrics import accuracy_score, precision_recall_fscore_support

    t = np.asarray(truth)
    p = np.asarray(pred)
    n = int(len(t))
    if n == 0:
        zero = {"precision": 0.0, "recall": 0.0, "f1-score": 0.0, "support": 0}
        return {"accuracy": 0.0, "macro avg": dict(zero), "weighted avg": dict(zero),
                "_outer": {"outer_acc1": 0.0, "outer_top10_acc": 0.0, "outer_rows": 0}}
    labels = np.unique(np.concatenate([t, p]))
    out = {"accuracy": float(accuracy_score(t, p))}
    for avg in ("macro", "weighted"):
        pr, rc, f1, _ = precision_recall_fscore_support(t, p, labels=labels, average=avg,
                                                         zero_division=0)
        out[f"{avg} avg"] = {"precision": float(pr), "recall": float(rc), "f1-score": float(f1),
                             "support": n}
    out["_outer"] = {"outer_acc1": out["accuracy"], "outer_top10_acc": float(np.mean(hit10)),
                     "outer_rows": n}
    return out


def _validation_best_model_region(data_next, data_category, best_state, model, capture):
    _cap_next = capture.get("next") if capture is not None else None
    _cap_cat = capture.get("category") if capture is not None else None
    _cap_reg = capture.get("region") if capture is not None else None
    all_pred_next, all_truth_next = [], []
    all_pred_category, all_truth_category = [], []
    reg_pred, reg_truth, reg_hit10 = [], [], []
    n_next_rows = len(data_next.dataset)
    seen = 0
    _autocast_ctx = eval_autocast_ctx(DEVICE)
    with torch.no_grad():
        model.load_state_dict(best_state)
        model.eval()
        for batch_next, batch_category in zip_longest_cycle(data_next, data_category):
            # JISA --region-input-dir: (x, x_region, y); else (x, y) and x_reg_in is None.
            x_reg_in = None
            if len(batch_next) == 3:
                x_next, x_reg_in, y_next = batch_next
                if x_reg_in.device != DEVICE:
                    x_reg_in = x_reg_in.to(DEVICE, non_blocking=True)
            else:
                x_next, y_next = batch_next
            if x_next.device != DEVICE:
                x_next = x_next.to(DEVICE, non_blocking=True)
                y_next = y_next.to(DEVICE, non_blocking=True)
            x_category, y_category = batch_category
            if x_category.device != DEVICE:
                x_category = x_category.to(DEVICE, non_blocking=True)
                y_category = y_category.to(DEVICE, non_blocking=True)
            y_reg = y_next[:, 1]
            y_next = y_next[:, 0]
            with _autocast_ctx:
                if x_reg_in is not None:
                    out_category, out_next, out_region = model((x_category, x_next, x_reg_in))
                else:
                    out_category, out_next, out_region = model((x_category, x_next))
            all_pred_next.append(torch.argmax(out_next, dim=1))
            all_truth_next.append(y_next)
            all_pred_category.append(torch.argmax(out_category, dim=1))
            all_truth_category.append(y_category)
            if _cap_next is not None:
                _cap_next.update(out_next, y_next)
            if _cap_cat is not None:
                _cap_cat.update(out_category, y_category)
            if _cap_reg is not None:
                _cap_reg.update(out_region, y_reg)
            take = min(int(y_reg.shape[0]), n_next_rows - seen)
            if take > 0:
                lo, yt = out_region[:take].float(), y_reg[:take]
                safe = yt.clamp_min(0)
                rank = 1 + (lo > lo.gather(1, safe.unsqueeze(1))).sum(dim=1)
                reg_pred.append(torch.argmax(lo, dim=1))
                reg_truth.append(yt)
                reg_hit10.append(rank <= 10)
                seen += take

    pred_next = torch.cat(all_pred_next).cpu()
    truth_next = torch.cat(all_truth_next).cpu()
    pred_category = torch.cat(all_pred_category).cpu()
    truth_category = torch.cat(all_truth_category).cpu()
    report_next = classification_report(truth_next, pred_next, output_dict=True, zero_division=0)
    report_category = classification_report(truth_category, pred_category, output_dict=True,
                                            zero_division=0)
    rt = torch.cat(reg_truth).cpu()
    valid = rt >= 0
    report_region = _compact_report(rt[valid].numpy(), torch.cat(reg_pred).cpu()[valid].numpy(),
                                    torch.cat(reg_hit10).cpu()[valid].numpy())
    report_region["_outer"]["outer_unmapped_rows"] = int((~valid).sum())
    return report_next, report_category, report_region
