"""Run one ingred embedding pipeline for ONE state, without editing the pipe.py (v5, 2026-10-10).

v6 = v5 plus the `dgi_covisit` engine (DGI pipe, poi_features=covisit, device=cpu; seed via --seed).
v5 = v4 plus the `hgi_covisit` engine: HGI-nolabel (jisa phase 2), the HGI pipe with poi_features='covisit' and the
pipe defaults covisit_k=5, covisit_walk_mix=0.5, covisit_epochs=10; pass --seed 42 (seeded HGI runs at 1 thread and is
bit-reproducible). v4 stays unchanged because Q4b recorded its md5.

(v4 docstring follows)

v4 = v3 plus an optional --seed that overrides the engine config's `seed` (EMBEDDING_RULES.md re-runs). v3 stays
unchanged because queue 4 calls it per cell and recorded its md5.


v3 = v2 plus the `siren` engine (branch jisa/extension, synced to /dados/poimtlnet/jisa_wt), run with the pipe
defaults (the notebook's) and recall_every=0 so no time goes to the Recall@20 diagnostic. v2 is left unchanged
because queue 2 calls it once per cell and recorded its md5 at start.


Same as run_engine.py (night of 2026-10-09, kept unchanged so its recorded md5 still matches), plus:
- everything runs under `if __name__ == "__main__"` with freeze_support(): HGI's POI2Vec spawns worker
  processes, and a spawned child re-imports the main module (research/embeddings/hgi/CLAUDE.md, gotcha 7);
- `hgi`: the pipe defaults (dim 64, epoch 2000, poi2vec_epochs 100, lr 0.006, alpha 0.5,
  cross_region_weight 0.7; POI2Vec le_lambda 1e-8 is the poi2vec.py default). Istanbul uses shapefile=None
  and reads the mahalle CSV that the driver pre-places at <out>/hgi/istanbul/temp/boroughs_area.csv;
- `dgi192`: the DGI pipe with dim=192 (E2.a). Its OUTPUT_DIR is <out-root>, so files land in <out-root>/dgi/<state>/.

usage: run_engine_v4.py --repo <ingred checkout> --engine {time2vec,dgi,dgi192,sphere2vec,hgi,siren} --state <State>
                        --out-root <OUTPUT_DIR> --config-dump <path.json>
"""
import argparse
import importlib.util
import json
import os
import sys
from copy import copy
from multiprocessing import freeze_support
from pathlib import Path

OVERRIDES = {
    "time2vec": dict(sampling_mode="absolute_time", r_pos_hours=1.0, r_neg_hours=24.0, tau=0.3,
                     epoch=100, lr=1e-3, batch_size=256),
    "dgi": dict(),
    "dgi192": dict(dim=192),
    "sphere2vec": dict(encoder_variant="rbf", batch_size=64, legacy_dataset=True, epoch=50, lr=1e-3,
                       tau=0.15, pos_radius=0.01),
    "hgi": dict(cross_region_weight=0.7),
    "siren": dict(recall_every=0),
    "hgi_covisit": dict(cross_region_weight=0.7, poi_features="covisit"),
    "dgi_covisit": dict(poi_features="covisit", device="cpu"),   # v6: DGI-nolabel (jisa G1-bis, B0n)
    # v7 (jisa corrections 2026-10-15, EMBEDDING_AUDIT.md): Sphere2Vec embeddings computed with dropout OFF at inference
    "sphere2vec_eval": dict(encoder_variant="rbf", batch_size=64, legacy_dataset=True, epoch=50, lr=1e-3,
                            tau=0.15, pos_radius=0.01, eval_inference=True),
    "timecode": dict(),   # v7: fixed periodic time code (no training), pipelines/embedding/timecode.pipe.py
    "loccode": dict(),    # v8 (2026-10-19): fixed multi-scale location code (no training), pipelines/embedding/loccode.pipe.py
}
PIPE = {"time2vec": "time2vec", "dgi": "dgi", "dgi192": "dgi", "sphere2vec": "sphere2vec", "hgi": "hgi", "siren": "siren",
        "hgi_covisit": "hgi", "dgi_covisit": "dgi", "sphere2vec_eval": "sphere2vec", "timecode": "timecode", "loccode": "loccode"}
NEEDS_SHAPEFILE = {"dgi", "dgi192", "hgi", "hgi_covisit", "dgi_covisit"}
SHAPEFILE = {"Alabama": "TL_AL", "Arizona": "TL_AZ", "Florida": "TL_FL", "California": "TL_CA", "Texas": "TL_TX",
             "Istanbul": None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--engine", required=True, choices=sorted(OVERRIDES))
    ap.add_argument("--state", required=True)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--config-dump", required=True)
    ap.add_argument("--shapefile", default=None,
                    help="region file for dgi/dgi192/hgi, overriding the per-state TIGER default (e.g. the "
                         "Istanbul mahalle GeoPackage written by build_istanbul_coords.py)")
    ap.add_argument("--seed", type=int, default=None, help="override the engine config seed (re-run rule)")
    a = ap.parse_args()

    os.environ["OUTPUT_DIR"] = a.out_root  # read by configs.paths at import time
    repo = Path(a.repo).resolve()
    pipe = PIPE[a.engine]
    spec = importlib.util.spec_from_file_location(f"{pipe}_pipe", repo / "pipelines" / "embedding" / f"{pipe}.pipe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # its own header puts repo/src and repo/research on sys.path

    import configs.paths as paths  # same module object the pipe imported
    assert str(paths.OUTPUT_DIR) == a.out_root, (paths.OUTPUT_DIR, a.out_root)

    state_cfg = dict(OVERRIDES[a.engine])
    if a.seed is not None:
        state_cfg["seed"] = a.seed
    if a.engine in NEEDS_SHAPEFILE:
        res = SHAPEFILE[a.state]
        state_cfg["shapefile"] = Path(a.shapefile) if a.shapefile else (getattr(paths.Resources, res) if res else None)
    mod.MAX_WORKERS = 1
    mod.STATES = {a.state: state_cfg}

    effective = copy(mod.CONFIG)
    for k, v in state_cfg.items():
        setattr(effective, k, v)
    dump = dict(engine=a.engine, pipe=pipe, state=a.state, repo=str(repo), output_dir=str(paths.OUTPUT_DIR),
                overrides={k: str(v) for k, v in state_cfg.items()},
                effective_config={k: str(v) for k, v in vars(effective).items()})
    Path(a.config_dump).parent.mkdir(parents=True, exist_ok=True)
    Path(a.config_dump).write_text(json.dumps(dump, indent=1) + "\n")
    print(json.dumps(dump, indent=1), flush=True)

    results = mod.run_pipeline()
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    freeze_support()
    sys.exit(main())
