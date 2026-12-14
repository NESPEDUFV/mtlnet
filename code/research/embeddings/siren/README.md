# SIREN(SH) location encoder

The spatial encoder of the CoUrb 2026 paper (ST-MTLNet), ported into the project as the
`siren` embedding engine (`EmbeddingEngine.SIREN`, opt-in, default-off).

* **Source of record:** `temp/tarik-new/SIREN_Nova_Implementacao.ipynb` (author's notebook).
* **Network:** `LocationEncoder("sphericalharmonics", "siren", hparams)` from the
  `locationencoder` library — Rußwurm, Klemmer, Rolf, Zbinden, Tuia, *Geographic Location
  Encoding with Spherical Harmonics and Sinusoidal Representation Networks*, ICLR 2024,
  <https://github.com/MarcCoru/locationencoder>. The notebook clones the library (cells 4–6);
  the port is taken from the local copy `temp/tarik-new/locationencoder-main/`.

Cell numbers below are 0-based, as stored in the `.ipynb`.

## What the notebook does, and where each constant comes from

| Item | Value | Notebook cell / library file |
|---|---|---|
| Input | `(lon, lat)` in degrees, **longitude first**, float32, one row per check-in | cell 9 |
| Train/val split | `default_rng(42).permutation(N)`, first `int(0.8·N)` = train | cell 10 |
| Pair dataset | `ContrastiveSpatialDataset(pos_radius=0.01)`: `random() > 0.5` → positive `c + N(0, 0.01)` (noise cast to float32), else negative `coords[randint(N)]` | cells 11–12 |
| Loader | `batch_size=512`, train `shuffle=True, drop_last=True`; val `shuffle=False, drop_last=False`; `num_workers=0` | cell 12 |
| Positional encoding | spherical harmonics, `legendre_polys=10` → 100 features, analytic `Y_l^m` (l = 0..9); `phi = rad(lon+180)`, `theta = rad(lat+90)` | cell 18; `pe/spherical_harmonics.py`, `pe/spherical_harmonics_ylm.py` |
| SirenNet | `dim_in=100, dim_hidden=64, num_layers=2, dim_out=64` (`num_classes=64`); `w0_initial=30` (first layer), `w0=1`, `c=6`, bias on, final activation Identity, **no dropout** | cell 18; `nn/siren.py` defaults; `locationencoder.py::get_neural_network` |
| Loss | `contrastive_bce`: L2-normalize both, cosine similarity, `/ tau`, `BCEWithLogits`; `tau=0.15` | cell 18 |
| Optimizer | `torch.optim.Adam(model.parameters(), lr=1e-3)` — no weight decay | cell 18 |
| Epochs | 50; each epoch: train pass + val-loss pass | cell 18 |
| Diagnostic | Recall@20 within 1 km (val queries vs train keys, cosine top-K, haversine) every 5 epochs | cells 15–18 |
| Embeddings | `model(all coords)`, raw output (not normalized), check-in level | cells 19–21 |

**Two optimizer dicts.** Cell 8 (a smoke test copied from the library README:
`lr=1e-4, wd=1e-3, num_classes=1`) and cell 18 (`lr=1e-3, wd=0.0, num_classes=64`). The
`hparams["optimizer"]` dict only feeds Lightning's `configure_optimizers`, which the notebook
never calls. The training loop uses the explicit `torch.optim.Adam(model.parameters(), lr=1e-3)`
from cell 18, so the effective setting is **lr = 1e-3, weight decay = 0** (it agrees with the
cell-18 dict).

**Train/val.** Training sees only the 80 % split. Embeddings are produced for all check-ins
(train and val), as in cell 19.

## Port decisions

* **Kept verbatim:** `Sine`, `Siren`, `SirenNet` (without the unused `mods`/`Modulator`/
  `SirenWrapper`/`einops`), the analytic `SphericalHarmonics` path, the 100 `Y_l^m` functions
  for l < 10 (`model/spherical_harmonics_ylm.py`), the dataset, the loss, `run_epoch`, the
  Recall@K code and the split. `@torch.jit.script` is kept, but wrapped so it does not print
  torch's DeprecationWarning 100 times per import.
* **Lightning removed:** `SirenLocationEncoder` is `LocationEncoder` without the Lightning
  shell. The submodule names `positional_encoder` and `neural_network` are kept, so
  `state_dict` keys are the same as the library's.
* **Added, with no change to the math:** global seeding (`--seed`; the notebook seeds only
  the split), `eval()`, `no_grad()` and chunking for the final forward pass (the network has
  no stochastic layer, so the values are unchanged), and `training_log.json` with the
  per-epoch train/val losses and Recall values.
* **Output deviation (project convention, same as sphere2vec):** the notebook writes a
  check-in-level CSV (cell 21). Here the check-in embeddings are mean-pooled per `placeid`
  (category = per-POI mode) and written as `[placeid, category, "0".."63"]` parquet. A POI
  with a single coordinate gets exactly its coordinate's embedding.
* **Opt-in fast sampler** (`--fast_dataset`): vectorized, with the same distribution but a
  different RNG sequence. It is not bit-equal to the notebook.
* **Cell-12 peek not reproduced:** `next(iter(train_loader))` only prints a sample. Its only
  effect is to advance the notebook's unseeded RNGs.

## Usage

```bash
# Pipeline (embeddings -> category input -> next input). STATES is empty by default: uncomment states first.
python pipelines/embedding/siren.pipe.py

# CLI (run from repo root with src/ and research/ on PYTHONPATH)
PYTHONPATH=src:research python research/embeddings/siren/siren.py --state Alabama
```

Output: `output/siren/<state>/embeddings.parquet`, `siren_model.pt` and `training_log.json`.
Then `generate_category_input` / `generate_next_input_from_poi` write to
`output/siren/<state>/input/`.

**Cost note.** The Recall@20 diagnostic builds one `[512, N_train]` similarity block per query
step on the device, and it loops over queries in Python (as cell 17 does). On large states
(TX/CA) that is several GB per step plus minutes of Python per evaluation. Use
`--recall_every 0` to skip it. It never affects the embeddings: it uses no RNG and the
network has no dropout.

## Equivalence tests (`tests/test_embeddings/test_siren.py`)

The oracle is `tests/test_embeddings/_siren_reference.py`, a frozen copy of notebook cells
10–12 and 15–18 plus the library classes. The tests check that:

* the l < 10 `Y_l^m` table is bit-equal to the upstream file, and its text is identical
  (skipped when `temp/tarik-new` is absent; `SIREN_UPSTREAM_DIR` overrides the path);
* the analytic `Y_l^m` equals the library's closed form up to the Condon–Shortley phase
  `(-1)^m` in float64 (always runs);
* with the same seed, the initialization and the forward pass are bit-equal to the reference
  `LocationEncoder`, and so is a weight transfer followed by 1 or 3 Adam steps;
* replaying the notebook's RNG draws by hand reproduces the dataset's pair rule;
* `create_embedding` matches an inline replay of cells 9–12 and 18–21 bit-for-bit on the
  per-POI embeddings, the per-epoch losses and the Recall values;
* the CLI and pipe defaults equal the notebook constants, and the constants are still
  present in the notebook text.
