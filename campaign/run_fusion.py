"""Run the jisa/extension fusion pipe for ONE (preset, state), without editing pipelines/fusion.pipe.py.

Loads pipelines/fusion.pipe.py from the given checkout, replaces STATES with {state: {'preset': preset}},
forces MAX_WORKERS=1, dumps the preset's FusionConfig, and calls the pipe's run_pipeline(). OUTPUT_DIR (where
the per-engine embeddings are read and output/fusion/<preset>/<state>/input/ is written) and DATA_ROOT (the
check-ins) come from the environment the driver sets.

usage: run_fusion.py --repo <checkout> --preset <courb_...> --state <state> --config-dump <path.json>
"""
import argparse
import importlib.util
import json
import os
import sys
from multiprocessing import freeze_support
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--preset", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--config-dump", required=True)
    a = ap.parse_args()

    repo = Path(a.repo).resolve()
    spec = importlib.util.spec_from_file_location("fusion_pipe", repo / "pipelines" / "fusion.pipe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    import configs.paths as paths
    preset, cfg = mod.resolve_fusion_config({"preset": a.preset})
    mod.MAX_WORKERS = 1
    mod.STATES = {a.state: {"preset": a.preset}}
    dump = dict(preset=preset, state=a.state, repo=str(repo), output_dir=str(paths.OUTPUT_DIR),
                data_root=str(paths.DATA_ROOT), env_OUTPUT_DIR=os.environ.get("OUTPUT_DIR"),
                env_DATA_ROOT=os.environ.get("DATA_ROOT"), fusion_config=str(cfg))
    Path(a.config_dump).parent.mkdir(parents=True, exist_ok=True)
    Path(a.config_dump).write_text(json.dumps(dump, indent=1) + "\n")
    print(json.dumps(dump, indent=1), flush=True)
    results = mod.run_pipeline()
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    freeze_support()
    sys.exit(main())
