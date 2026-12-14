import logging
import numpy as np
import torch
from pathlib import Path
from torch import nn

logger = logging.getLogger(__name__)
from torch_geometric.data import DataLoader
from typing import Optional

from configs.globals import DEVICE
from configs.experiment import ExperimentConfig
from models.registry import create_model
from training.helpers import compute_class_weights, setup_optimizer, setup_scheduler
from training.shared_evaluate import evaluate
from training.runners.category_trainer import train
from utils.flops import calculate_model_flops
from tracking import MLHistory, FlopsMetrics, NeuralParams
from utils.mps import clear_mps_cache


def run_cv(
        history: MLHistory,
        folds: list[tuple[DataLoader, DataLoader]],
        config: ExperimentConfig,
        results_path: Optional[Path] = None,
        callbacks: Optional[list] = None,
        per_fold_seed: bool = False,
        fold_ids: Optional[list] = None,
        prediction_sink=None,
        inner_val_loaders: Optional[list] = None,
):
    """Run cross-validation for the model.

    ``per_fold_seed`` (default False = unchanged): reseed from ``config.seed + fold_id``
    before each fold's model is built, as the MTL runner does under ``--per-fold-seed``.
    ``fold_ids``: the REAL fold id of each entry of ``folds`` (default: its position).
    ``prediction_sink`` (default None = nothing captured): a
    ``tracking.mtlcheck_export.PredictionSink`` fed the selected checkpoint's per-row
    outputs from the final evaluation (``--export-predictions``).
    ``inner_val_loaders`` (default None = unchanged): JISA ``--inner-validation``, one inner
    loader per entry of ``folds``. When given, every per-epoch validation — the logged ``val``
    metrics, checkpoint selection, early stopping, target cutoff, callbacks — runs on the INNER
    loader; the fold's own ``val_loader`` (the sealed outer fold) is evaluated exactly once, at
    the end, with the selected checkpoint (the classification report + export capture).
    """
    num_classes = config.model_params.get('num_classes', 7)

    for idx, (train_loader, val_loader) in enumerate(folds):
        fold_id = fold_ids[idx] if fold_ids is not None else idx
        inner_loader = inner_val_loaders[idx] if inner_val_loaders is not None else None
        # The stream the checkpoint is chosen on: inner validation when sealed, else the fold.
        selection_loader = inner_loader if inner_loader is not None else val_loader
        if per_fold_seed:
            from utils.seed import seed_everything
            seed_everything(config.seed + int(fold_id))
        model = create_model(config.model_name, **config.model_params).to(DEVICE)
        if config.use_torch_compile and DEVICE.type == 'cuda':
            model = torch.compile(model)

        alpha = compute_class_weights(
            train_loader.dataset.targets, num_classes, DEVICE
        )
        criterion = nn.CrossEntropyLoss(
            reduction='mean',
            weight=alpha if config.use_class_weights else None,
        )

        optimizer = setup_optimizer(model, config.learning_rate, config.weight_decay)
        scheduler = setup_scheduler(optimizer, config.max_lr, config.epochs, len(train_loader))

        history.set_model_arch(str(model))

        history.set_model_parms(
            NeuralParams(
                batch_size=config.batch_size,
                num_epochs=config.epochs,
                learning_rate=config.learning_rate,
                optimizer=optimizer.__class__.__name__,
                optimizer_state=optimizer.state_dict(),
                scheduler=scheduler.__class__.__name__,
                scheduler_state=scheduler.state_dict(),
                criterion={
                    'category': criterion.__class__.__name__},
                criterion_state={
                    'category': criterion.state_dict()
                }
            )
        )

        # Calculate FLOPs only on first fold (architecture is identical across folds)
        if idx == 0:
            # --per-fold-seed: iterating the shuffling train loader for the FLOPs probe
            # draws from the global RNG; fork it so the first-run fold trains on the same
            # stream as in a full run. Off (default) => nullcontext, unchanged.
            from utils.seed import fork_rng_if
            with fork_rng_if(per_fold_seed, DEVICE):
                sample = next(iter(train_loader))[0].to(DEVICE)
                result = calculate_model_flops(model,
                                               sample_input=sample,
                                               print_report=True,
                                               units='K'
                                               )
                if 'total_flops' in result:
                    history.set_flops(FlopsMetrics(flops=result['total_flops'], params=result['params']['total']))
                else:
                    logger.warning("FLOPs calculation failed: %s", result.get('error', 'Unknown error'))

        train(
            model,
            train_loader,
            selection_loader,
            criterion,
            optimizer,
            scheduler,
            DEVICE,
            history=history.get_curr_fold(),
            num_classes=num_classes,
            epochs=config.epochs,
            max_grad_norm=config.max_grad_norm,
            timeout=config.timeout,
            target_cutoff=config.target_cutoff,
            callbacks=callbacks,
        )

        _capture = prediction_sink.accumulator('category') if prediction_sink is not None else None
        report = evaluate(model, val_loader, DEVICE, best_state=history.fold.task('category').best.best_state,
                          capture=_capture)
        if prediction_sink is not None:
            from tracking.mtlcheck_export import single_task_selection
            _best = history.fold.task('category').best
            prediction_sink.add('category', fold_id, _best.best_epoch + 1,
                                single_task_selection(
                                    _best.best_epoch, _best.best_value,
                                    stream="inner_val" if inner_loader is not None else None),
                                _capture, n_rows=len(val_loader.dataset))
        if inner_loader is not None:
            from tracking.mtlcheck_export import sealed_evaluation_record
            _sel = history.fold.task('category').best
            history.fold.add_artifact('sealed_evaluation', sealed_evaluation_record(
                {'category': (_sel.best_epoch, _sel.best_value if _sel.best_epoch >= 0 else None)},
                {'category': report}))

        history.fold.task('category').report = report
        history.step()

        # Free MPS memory between folds
        if DEVICE.type == 'mps':
            clear_mps_cache()

    # Write run manifest
    if results_path is not None:
        from configs.experiment import RunManifest
        from configs.paths import IoPaths, EmbeddingEngine
        engine = EmbeddingEngine(config.embedding_engine)
        manifest = RunManifest.from_current_env(
            config=config,
            dataset_paths={
                "category_input": IoPaths.get_static_category(
                    config.state, engine, getattr(config, "static_input_dir", None)),
            },
        )
        manifest.write(results_path)
