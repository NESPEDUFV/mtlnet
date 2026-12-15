# ST-MTLNet: code and results of the JISA 2026 article

This branch is the code and data companion of the article

> Vitor H. O. Silva, Tarik S. Paiva, Germano B. dos Santos, Fabrício A. Silva.
> **Spatial, Temporal, and Hierarchical Encoders for Multitask Learning on Points of Interest.**
> *Journal of Internet Services and Applications*, 2026. DOI: to be assigned.

which extends the workshop paper

> **ST-MTLNet: Representações Espaço-Temporais de Pontos de Interesse para Aprendizado Multitarefa.**
> CoUrb 2026. DOI: [10.5753/courb.2026.22960](https://doi.org/10.5753/courb.2026.22960).

It holds the code of the encoders, of the multitask model and of the evaluation, the training recipes, and
the result file behind every table and figure of the article. The predictions of each repetition are not in
this branch because of their size (see [Predictions](#predictions)). No check-in data is redistributed:
the [Data](#data) section points to the public sources.

The branch is self-contained and has no history in common with the `main` branch of this repository, which
holds the code and records of the master's dissertation the article comes from.

## Contents

```
code/        the training framework used by the article: input construction, the encoders, MTLnet, training,
             prediction export (Python package roots: code/, code/src, code/research)
  src/                      configs, data (folds, input builders, region inputs), models, losses, training, tracking, ETL
  research/embeddings/      the encoders: dgi, hgi, siren, sphere2vec, time2vec
  pipelines/embedding/      one entry point per encoder (*.pipe.py); pipelines/fusion.pipe.py concatenates encoders
  scripts/train.py          the training entry point of every model
  scripts/jisa/             per-fold graph encoders, region-task inputs, input checks, repetition ladder, recipe generator
  recipes/jisa/final_{d,e,f}/  the comparison recipes (one TOML per comparison: margin, intervals, bootstrap, tests)
  data/gowalla/             two category-mapping tables used by the Gowalla ETL (no check-ins)
mtlcheck/    the statistical reader that turns prediction files into the paired differences, intervals and verdicts
campaign/    the scripts that drove the experiments: input builds per fold, the cell driver, the encoder wrapper,
             the category-classification read, the dataset counts and the first-order Markov reference
article/     table and figure generators of the article, and the generated tables
results/     the verdict files behind every table, the Markov reference, and the dataset counts
```

## Names used in files and in the article

File, directory and recipe names carry the internal codes of the experiment. This table maps them to the
names of the article (Table 1 of the article lists the models).

| Code in files | Name in the article | Input |
|---|---|---|
| `B0b` | DGI (the DGI baseline: MTLnet with its DGI embedding) | DGI embedding, built per fold with the categories of the test places removed |
| `A4q_siren` | ST-MTLNet (with SIREN) | HGI ‖ SIREN ‖ Time2Vec, 192-D |
| `A4q_sphere` | ST-MTLNet with Sphere2Vec (appendix): Sphere2Vec-M in Alabama, Florida, California, Texas; Sphere2Vec-M+ in Arizona and Istanbul | HGI ‖ Sphere2Vec ‖ Time2Vec |
| `A1q` | HGI-only | HGI |
| `A2q_siren`, `A2q_sphere` | HGI+space | HGI ‖ spatial |
| `A3q` | HGI+time | HGI ‖ Time2Vec |
| `A5_siren`, `A5_sphere` | space+time | spatial ‖ Time2Vec |
| `B4b_siren`, `B4b_sphere` | DGI variant | DGI ‖ spatial ‖ Time2Vec |
| `A4qb_siren`, `A4qb_sphere` | ST-MTLNet+cat | HGI with neighbour categories ‖ spatial ‖ Time2Vec |

| Code | Meaning |
|---|---|
| `_siren` / `_sphere` suffix | spatial encoder: SIREN, or Sphere2Vec (the variant depends on the dataset, see above) |
| `HGI-seq` | the hierarchical encoder of the article: Delaunay and consecutive-visit edges, co-visitation attributes, rebuilt per fold from the training and validation users (`hgi_nbr_build.py --hgi-recipe hgi_seq`) |
| `hgi_seq_nbr` | the same graph with the neighbour-category attributes of ST-MTLNet+cat |
| `DGI-nbr` | the DGI encoder with the categories of the test places masked, rebuilt per fold |
| `courb_hgi_siren_time` and other `courb_*` presets | fusion presets: the concatenation named after `courb_` (e.g. HGI ‖ SIREN ‖ Time2Vec) |
| `courb_hgir_*` | the twin preset of the next-region task, built on the region embeddings of HGI |
| Q5 | the encoder tables trained once per dataset (SIREN, Sphere2Vec, Time2Vec) |
| family `fd_main_A4q_<loc>_vs_B0b` | ST-MTLNet − DGI |
| family `fd_abl_A4q_<loc>_vs_A1q` | ST-MTLNet − HGI-only |
| family `fd_abl_A4q_<loc>_vs_A2q_<loc>` | ST-MTLNet − HGI+space |
| family `fd_abl_A4q_<loc>_vs_A3q` | ST-MTLNet − HGI+time |
| family `fd_abl_A5_<loc>_vs_A4q_<loc>` | space+time − ST-MTLNet |
| family `fe_ctrl_B4b_<loc>_vs_B0b` | DGI variant − DGI |
| family `fe_main_A4q_<loc>_vs_B4b_<loc>` | ST-MTLNet − DGI variant |
| family `ff_main_A4qb_<loc>_vs_B4b_<loc>` | ST-MTLNet+cat − DGI variant |
| family `ff_asym_A4qb_<loc>_vs_A4q_<loc>` | ST-MTLNet+cat − ST-MTLNet |
| `final_d` | the confirmatory set: the comparison with the DGI baseline and the ablations |
| `final_e`, `final_f` | the secondary sets, added after the confirmatory one: DGI variant (`fe_*`) and ST-MTLNet+cat (`ff_*`) |
| `campaign4`, `eqw` | the experimental campaign of the article; `eqw` is its loss regime, the equal-weight sum of the three task losses |
| `__static` suffix | the category-classification read of a comparison (bootstrap over places) |
| cell name `<arm>-<dataset>-p<S>s<T>` | one repetition: `S` is the split seed of the folds, `T` the seed of the model initialization |
| `.dryrun.txt`, `.SKIPPED.*` | the reader's check without a verdict; a `SKIPPED` comparison did not reach the precision rule and has no verdict |
| `.DESCRIPTIVE_P2.txt` (Texas) | an earlier descriptive read at two repetitions, superseded by the verdict files and not used in the article |

The reader prints its reports in Portuguese. The terms that matter: `família` is the comparison, `pooled` the
score of each model over all repetitions, `execuções` the repetitions, `sensibilidade` the verdict at other margins,
`eixo de execução` the between-repetition band, and `CO-PRIMÁRIA` the joint reading of the two sequential tasks.
The verdict tokens are in English (`SUPERIOR`, `NON_INFERIOR`, `INFERIOR`, `INCONCLUSIVE`).

## Environment

- Python 3.12. The GPU runs used Python 3.12.3 with PyTorch 2.11.0 built for CUDA 12.8; the Apple Silicon runs
  used Python 3.12.11 with PyTorch 2.11.0 on the MPS backend.
- `requirements.txt` pins every package the code imports to the version recorded in the environment of the
  experiments; its header gives the install commands for PyTorch and the PyTorch Geometric extensions.
- The reader in `mtlcheck/` runs in the same environment (`PYTHONPATH=mtlcheck/src`).

The scripts locate inputs through environment variables: `DATA_ROOT` (raw check-ins and region files),
`OUTPUT_DIR` (encoder tables and model inputs), `RESULTS_ROOT`. The campaign scripts also read `C4_BASE`,
`C4_JW` (the code directory, i.e. `code/`), `C4_PY` (the Python interpreter) and `C4_DATA_US`. Their
defaults name the directories of the machines the experiments ran on; set them explicitly.

## Data

No check-in is redistributed here. The inputs are public:

| Data | Source | Licence | Where the code expects it |
|---|---|---|---|
| Gowalla check-ins with categories | Figshare deposit, DOI [10.6084/m9.figshare.22126586.v2](https://doi.org/10.6084/m9.figshare.22126586.v2) (files `gowalla_checkins.csv`, `gowalla_spots_subset1.csv`, `gowalla_spots_subset2.csv`, `gowalla_category_structure.json`) | CC0, as declared by the depositor | `$DATA_ROOT/gowalla/` |
| Istanbul check-ins | Massive-STEPS collection (Wongso et al., 2025) | Apache License 2.0 | see step 1 |
| U.S. census tracts and state polygons | U.S. Census Bureau, TIGER/Line 2022 (`tl_2022_<fips>_tract`, `tl_2022_us_state`) | public U.S. Census Bureau files | `$DATA_ROOT/miscellaneous/` (paths in `code/src/configs/paths.py`, class `Resources`) |
| Istanbul neighbourhoods (*mahalle*) | OpenStreetMap, `admin_level=8` boundaries, fetched by `campaign/data_prep/acquire_istanbul_mahalle.py` | ODbL (OpenStreetMap) | `$DATA_ROOT/miscellaneous/istanbul_mahalle/` |
| Time-zone polygons (Gowalla ETL, local time) | `combined-shapefile-with-oceans.shp` | see open questions | `$DATA_ROOT/miscellaneous/` |

The files `code/data/gowalla/callback_categories.json` and `extra_categories.json` map venue types and brand
names that the Figshare category structure does not cover to the seven top-level categories. They are part of
the ETL and contain no check-in.

`results/DATASET_COUNTS_2026-11-13.md` gives, for each dataset, the row counts and the first 16 hex digits of
the sha256 of the check-in file the experiments read, so a rebuilt file can be compared with the original.

## Step by step

All commands are run from the repository root unless stated. The campaign scripts record what ran; they are
not a one-command pipeline, and each of them checks its inputs and refuses to overwrite an existing output.

**1. Check-ins.** Gowalla (five U.S. states). The ETL labels the categories, attaches local time and splits the
check-ins by state, writing one CSV per state:

```bash
cd code && DATA_ROOT=/path/to/data python -m src.etl.gowalla.main
```

The experiments read one parquet file per state, `$DATA_ROOT/checkins/<State>.parquet`, with the same table.
The CSV-to-parquet step is not part of this branch (see the sha256 check above).

Istanbul: the file `$DATA_ROOT/checkins/Istanbul.parquet` was produced from the Massive-STEPS release by the
dissertation pipeline (`scripts/second_dataset/` on the `main` branch of this repository). The article's
filter (one point per place, places outside every *mahalle* removed; 464,362 check-ins, 29,945 places,
520 regions, asserted by the script) is:

```bash
python campaign/data_prep/build_istanbul_coords.py --raw /path/to/data/checkins/Istanbul.parquet \
    --boroughs /path/to/boroughs_area.csv --out-dir /path/to/istanbul_root
```

**2. Spatial and temporal encoders, once per dataset** (SIREN, Sphere2Vec-M, Time2Vec), with the settings of
Table 6 (`OVERRIDES` in `campaign/run_engine_v8.py`):

```bash
python campaign/run_engine_v8.py --repo code --engine siren      --state Alabama --out-root /path/to/q5 --config-dump q5/siren_alabama.json
python campaign/run_engine_v8.py --repo code --engine sphere2vec --state Alabama --out-root /path/to/q5 --config-dump q5/sphere2vec_alabama.json
python campaign/run_engine_v8.py --repo code --engine time2vec   --state Alabama --out-root /path/to/q5 --config-dump q5/time2vec_alabama.json
```

Sphere2Vec-M+ (Arizona and Istanbul, appendix of the article), with the trainer's command-line interface:

```bash
cd code && PYTHONPATH=src:research python -m embeddings.sphere2vec.sphere2vec --state Arizona \
    --encoder_variant paper --epoch 50 --batch_size 64 --legacy_dataset --num_workers 0 --lr 1e-3 \
    --tau 0.15 --pos_radius 0.01 --min_radius 0.003 --max_radius 1 --seed 42
```

**3. Graph encoders, per fold, and the model inputs.** For each dataset and each split seed `S` of the
repetitions:

```bash
bash campaign/build_hgiseq_root.sh <state> <S>                        # HGI per fold + the fused inputs of ST-MTLNet and the ablations
C4_HGI_RECIPE=hgi_seq_nbr bash campaign/build_hgiseq_root.sh <state> <S>   # ST-MTLNet+cat
bash campaign/build_pf_root.sh <state> <S>                            # the DGI baseline, per fold
bash campaign/build_b4b_root.sh <state> <S>                           # the DGI variant
bash campaign/build_s2v_late_root.sh <arizona|istanbul> <S>           # ST-MTLNet with Sphere2Vec-M+
```

These call `code/scripts/jisa/hgi_nbr_build.py` (graph encoders, `--users train`), `campaign/run_fusion.py`
(concatenation), `code/scripts/jisa/add_next_region.py` (the region target of each window) and
`code/scripts/jisa/check_arm_inputs.py` (row, label and user identity of the inputs of the models compared).

**4. Training and prediction export.** `campaign/campaign_v5.py` runs every repetition ("cell") of every model,
dataset by dataset, and climbs the repetition ladder until each comparison has its verdict precision:

```bash
python campaign/campaign_v5.py --regime eqw --delta 1.0 --single-cell --omp 8 --states alabama --dry-run
```

Each cell is one call of `code/scripts/train.py`; the call it builds (method `Cell.cmd`) is

```
python scripts/train.py --task mtl --canon none --task-set legacy_category_next_region --region-head next_gru \
  --checkpoint-selector geom3 --model mtlnet --mtl-loss equal_weight --shared-clip-max-norm 2.2 \
  --max-grad-norm 0 --gradient-accumulation-steps 1 --no-checkpoints --state <state> --epochs 50 \
  --batch-size 2048 --folds 5 --seed <T> --split-seed <S> --inner-validation --inner-split-seed 0 \
  --export-predictions <root>/cells --export-static-dir <root>/static --engine <engine> --embedding-dim <64|128|192> \
  [--perfold-input-dir <per-fold inputs>] [--region-input-dir perfold]
```

with `MTL_DISABLE_AMP=1` (fp32) and the environment set in `Cell.env`. The repetition rule of the article
(95 % interval of the mean paired validation difference below one point, standard deviation replaced by its
80 % upper confidence bound) is `code/scripts/jisa/ladder.py`, which reads only the validation values of each
cell and writes `ladder_<state>.json`.

**5. Verdicts.** For each comparison and dataset, the reader computes the paired differences, the bootstrap
intervals, the permutation test, the Holm correction and the verdict:

```bash
MTLCHECK_SRC=$PWD/mtlcheck/src MTLCHECK_PY=$(which python) \
  bash code/scripts/jisa/compare_wrapper.sh code/recipes/jisa/final_d/analysis_fd_main_A4q_siren_vs_B0b.toml \
  alabama /path/to/families/jisa_fd_main_A4q_siren_vs_B0b --confirm
```

The family directory holds the cells of the two models and the ladder stamp. The reader keeps a ledger of the
reads in `mtlcheck/studies/READ_LEDGER.json` and refuses a second read of the same test set; a reproduction
starts with an empty ledger. Category classification is read the same way, on roots built from the
`static/` exports (`campaign/static_read/build_static_roots.py`) with the one-test recipes of
`campaign/static_read/recipes_static/` (made by `make_static_analysis.py`); `campaign/static_read/box_static_read*.sh`
are the reads as they ran.

**6. Tables and figures of the article.**

```bash
cd article && python tools/parse_verdicts.py && python tools/make_tables.py    # rewrites article/tables/*.tex
python figures/make_fig_main.py       # Figure 2 (needs the Times New Roman font)
python figures/make_fig_overview.py   # Figure 1
```

`make_tables.py` reads `results/` through `parse_verdicts.py` and only rounds to two decimals. Run on this
branch, it regenerates the eight tables of `article/tables/` byte for byte.

**7. Other numbers of the text.**

```bash
python campaign/trivial_region_floor.py compute <dataset>         # first-order Markov chain over regions
python campaign/dataset_counts_2026-11-13.py alabama arizona istanbul florida california texas   # Table 2 (reads the campaign roots)
python campaign/static_read/shared_places_count.py <static roots dir> <out.tsv> campaign/static_read/scope_first.txt   # test places
```

## Tables and figures of the article

| Article | Generator | Files read |
|---|---|---|
| Table 1, models compared | — | names table above |
| Table 2, datasets | `campaign/dataset_counts_2026-11-13.py` | `results/DATASET_COUNTS_2026-11-13.md` |
| Table 3, ST-MTLNet vs DGI | `article/tools/make_tables.py` → `article/tables/main.tex` | `results/campaign4/<dataset>/*fd_main_A4q_siren_vs_B0b.txt`, `results/campaign4_static/<dataset>/*fd_main_A4q_siren_vs_B0b__static.txt` |
| Figure 1, overview | `article/figures/make_fig_overview.py` | none (diagram) |
| Figure 2, paired differences | `article/figures/make_fig_main.py` | `article/figures/fig_main_data.csv` (the SIREN values of Table 3) |
| Table 4, ablations | `make_tables.py` → `ablation.tex` | `results/campaign4/<dataset>/*fd_abl_*`, `results/campaign4_static/<dataset>/*fd_abl_*__static.txt` |
| Table 5, DGI variant | `make_tables.py` → `sameinput.tex` | `*fe_ctrl_*`, `*fe_main_*` in `results/campaign4_posthoc/<dataset>/` (California and Texas: `results/campaign4/<dataset>/`) and their `__static` files |
| Section 6.1, Markov reference (44.06 to 65.86 Acc@10) | `campaign/trivial_region_floor.py` | `results/trivial_region_floor/<dataset>.json`, field `markov1_acc10_mean` |
| Section 5, test places of category classification (16 to 58 percent) | `campaign/static_read/shared_places_count.py` | `results/campaign4_static/SHARED_PLACES_2026-11-14.tsv` |
| Table 6, settings | — | `campaign/run_engine_v8.py` (`OVERRIDES`), `code/pipelines/embedding/*.pipe.py`, `campaign/campaign_v5.py` (`Cell.cmd`) |
| Table 7, main comparison, full statistics | `make_tables.py` → `app_main.tex` | as Table 3, both spatial encoders |
| Table 8, ablations, full statistics | `make_tables.py` → `app_ablation.tex` | as Table 4, both spatial encoders |
| Table 9, DGI variant and ST-MTLNet+cat | `make_tables.py` → `app_sameinput.tex` | `*fe_*`, `*ff_*` verdict files |
| Table 10, category classification | `make_tables.py` → `app_cls.tex` | `results/campaign4_static/<dataset>/*__static.txt` |
| Table 11, category classification, ablations | `make_tables.py` → `app_cls_abl.tex` | `results/campaign4_static/<dataset>/*fd_abl_*__static.txt` |

The California HGI-only comparison has no verdict; its ladder stamp and the reader's check are in
`results/campaign4/california/california_skipped/`. `results/campaign4_static/LEDGER_AND_SHA256_2026-11-14.txt`
lists the category-classification reads with the sha256 of each file.

## Predictions

The predictions of each repetition (`predictions.parquet`, `predictions_meta.json` and `result.json` per cell,
for the three tasks, and the `static/` exports of category classification) for Alabama, Arizona, Istanbul and
Florida take about 1.8 GB and are kept out of git. [Deposit to be decided: Git LFS or a Zenodo/Figshare record.]

## Hardware and running time

The notes below are those recorded during the experiments.

- Alabama, Arizona and Istanbul ran mostly on Apple Silicon computers (PyTorch MPS backend), one cell at a
  time. Florida, California and Texas ran mostly on a workstation with one NVIDIA RTX 6000 Ada GPU and 32
  CPU cores.
- One cell (five folds, 50 epochs) took about 1,160 s in Florida, 2,490 s in California and 3,150 s in Texas on
  the RTX 6000 Ada; an NVIDIA A40 was estimated at about 1.3 times slower.
- The per-fold HGI build is CPU work: about 8 to 12 hours per split seed in California and 12 to 20 hours in
  Texas on about 32 virtual CPUs; the per-fold DGI build of one split seed took about 330 s of CPU in Florida. One HGI root with its fused
  inputs takes about 90 GB of disk in California and 110 GB in Texas.
- The cloud recipe prepared for Florida, California and Texas asked for at least 32 virtual CPUs and 128 GB of RAM. The input builders have a streaming mode
  (`MTL_NEXT_INPUT_STREAMING=1`, bit-identical output) that bounds their memory on the 192-D inputs.

## Licence

The code of this branch is released under the MIT License (see `LICENSE`). Parts of it derive from other
projects, listed with their licences in `THIRD_PARTY.md`.

## Citation

```bibtex
@article{silva2026stmtlnet_jisa,
  author  = {Silva, Vitor H. O. and Paiva, Tarik S. and dos Santos, Germano B. and Silva, Fabr{\'\i}cio A.},
  title   = {Spatial, Temporal, and Hierarchical Encoders for Multitask Learning on Points of Interest},
  journal = {Journal of Internet Services and Applications},
  year    = {2026}
}
```

Workshop version: CoUrb 2026, DOI [10.5753/courb.2026.22960](https://doi.org/10.5753/courb.2026.22960).

## Contact

Vitor H. O. Silva, vitor.h.oliveira@ufv.br; Fabrício A. Silva, fabricio.asilva@ufv.br (Universidade Federal de
Viçosa, Florestal, MG, Brazil).
