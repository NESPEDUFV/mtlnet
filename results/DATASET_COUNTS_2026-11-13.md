# Dataset counts for the campaign4 inputs (2026-11-13)

These are data counts only. They come from row counts and distinct ids on the inputs the campaign4 cells read. No result, prediction, metric or read file was opened. The counts ran on the box (gpu-server) on the CPU at `nice 19`, one state at a time, beside a running GPU cell. Nothing ran on the Mac.

## Table

| Dataset | Check-ins | Users | Places | Regions (classes) | Next-task windows |
|---|---:|---:|---:|---:|---:|
| Alabama | 113,846 | 3,858 | 11,848 | 1,109 | 12,709 |
| Arizona | 236,450 | 7,869 | 20,666 | 1,547 | 26,396 |
| Istanbul | 464,362 | 23,694 | 29,945 | 520 | 58,297 |
| Florida | 1,407,034 | 21,052 | 76,544 | 4,703 | 159,175 |
| California | 3,171,380 | 37,090 | 169,145 | 8,501 | 358,302 |
| Texas | 4,089,892 | 38,644 | 160,938 | 6,553 | 460,976 |

Secondary counts (same runs):

| Dataset | Users with ≥ 1 window | Regions that occur as a target | Root manifests checked | Distinct count signatures |
|---|---:|---:|---:|---:|
| Alabama | 1,622 | 821 | 12 | 1 |
| Arizona | 3,331 | 1,247 | 6 | 1 |
| Istanbul | 22,988 | 391 | 6 | 1 |
| Florida | 13,935 | 4,090 | 12 | 1 |
| California | 26,171 | 7,503 | 8 | 1 |
| Texas | 27,603 | 5,916 | 4 | 1 |

Files behind each number (manifest 0 of each state; check-in sha256 = first 16 hex):

- **Alabama**: check-ins `/path/to/data/checkins/Alabama.parquet` (manifest names `/path/to/data/checkins/Alabama.parquet`, sha256 `f642ecf996a10106…`, re-hashed on the box and equal); windows `/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/alabama/s2000/fusion/courb_dgi_siren_time/alabama/input/next.parquet`; manifest `/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/alabama/s2000/fusion/courb_dgi_siren_time/alabama/input/manifest.json`.
- **Arizona**: check-ins `/path/to/data/checkins/Arizona.parquet` (manifest names `/path/to/data/checkins/Arizona.parquet`, sha256 `5b5f6788b93384bb…`, re-hashed on the box and equal); windows `/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/arizona/s0/fusion/courb_dgi_siren_time/arizona/input/next.parquet`; manifest `/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/arizona/s0/fusion/courb_dgi_siren_time/arizona/input/manifest.json`.
- **Istanbul**: check-ins `/dados/poimtlnet/output_jisa/_data/root/checkins/Istanbul.parquet` (manifest names `/path/to/campaign_base/output_jisa/_data/root/checkins/Istanbul.parquet`, sha256 `54a9dd70dc0b7457…`, re-hashed on the box and equal); windows `/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/istanbul/s0/fusion/courb_dgi_siren_time/istanbul/input/next.parquet`; manifest `/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/istanbul/s0/fusion/courb_dgi_siren_time/istanbul/input/manifest.json`.
- **Florida**: check-ins `/path/to/data/checkins/Florida.parquet` (manifest names `/path/to/data/checkins/Florida.parquet`, sha256 `96042f746bd0d01c…`, re-hashed on the box and equal); windows `/dados/poimtlnet/output_jisa_dgi_nbr_c4/florida/s2000/fusion/courb_dgi_siren_time/florida/input/next.parquet`; manifest `/dados/poimtlnet/output_jisa_dgi_nbr_c4/florida/s2000/fusion/courb_dgi_siren_time/florida/input/manifest.json`.
- **California**: check-ins `/path/to/data/checkins/California.parquet` (manifest names `/path/to/data/checkins/California.parquet`, sha256 `de86690b5a8e48f8…`, re-hashed on the box and equal); windows `/dados/poimtlnet/output_jisa_dgi_nbr_c4/california/s0/fusion/courb_dgi_siren_time/california/input/next.parquet`; manifest `/dados/poimtlnet/output_jisa_dgi_nbr_c4/california/s0/fusion/courb_dgi_siren_time/california/input/manifest.json`.
- **Texas**: check-ins `/path/to/data/checkins/Texas.parquet` (manifest names `/path/to/data/checkins/Texas.parquet`, sha256 `179cb587d4c03b73…`, re-hashed on the box and equal); windows `/dados/poimtlnet/output_jisa_dgi_nbr_c4/texas/s0/fusion/courb_dgi_siren_time/texas/input/next.parquet`; manifest `/dados/poimtlnet/output_jisa_dgi_nbr_c4/texas/s0/fusion/courb_dgi_siren_time/texas/input/manifest.json`.

## What each column is

- **Check-ins**: rows of the check-in parquet that the build of each state's input read. The manifest records this as `checkins.rows`, and the parquet metadata gives the same number. Istanbul is the filtered corpus (`output_jisa/_data/root`). The five US states are the full state files.
- **Users**: distinct `userid` in that check-in file. Users who have at least one next-task window are listed in the second table.
- **Places**: distinct `placeid` in that check-in file. It equals `static_rows.rows` in the manifest and the rows of the `category.parquet` the cells read; none were dropped.
- **Regions (classes)**: `next_region.n_regions` in the manifest. This is the size of the region map, so it is the class count of the region task. The cells print the same value as `n_regions=` on their `[recipe]` ledger line; for Texas that line reads `n_regions=6553`. The second table gives how many of these regions occur as a window target.
- **Next-task windows**: rows of the `next.parquet` the cells read. The manifest records this as `outputs.next.rows`, and the parquet metadata gives the same number. Each window is 9 check-ins plus a target.

## Scope

- The counts were taken on the B4b input roots (`output_jisa_dgi_nbr_c4/<state>/s<seed>/fusion/courb_dgi_{sphere,siren}_time/<state>/input`). Every split-seed root of a state was compared: 12 manifests for AL, 6 for AZ, 6 for IST, 12 for FL, 8 for CA and 4 for TX. Within each state they give one identical count signature, made of the check-in path and sha256, the check-in rows, the places, `n_regions`, the region rows and the window rows.
- The AL, AZ and IST roots were built on the Mac and are read from the box copy (`/dados/poimtlnet/mac_archive/...`). In their manifests, the check-in paths point to the Mac. The script maps each one to the box copy and accepts it only when the box file's sha256 equals the one in the manifest. All six check-in files were re-hashed and matched.
- The other arms (A-family, B0b) read other roots, which were not recounted here. Their rows come from the same check-in files and the same windowing, and the Texas region count matches the cells' `[recipe]` line. The A-family row counts have not been checked separately.

## Command

The script is `scripts/dataset_counts_2026-11-13.py` in this folder. Run it from the Mac:

```bash
ssh -o BatchMode=yes gpu-server 'cd /tmp && nice -n 19 ~/PoiMtlNet/.venv/bin/python - alabama arizona istanbul florida california texas' \
  < docs/studies/jisa_extension/scripts/dataset_counts_2026-11-13.py
```

It prints one JSON line per state. Each line gives the manifest-recorded count and the parquet-metadata count side by side for the check-ins and the windows. It also gives the distinct users and places, and the number of root manifests and of distinct signatures. The six output lines follow:

```
{"state": "alabama", "manifests": 12, "distinct_signatures": 1, "manifest0": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/alabama/s2000/fusion/courb_dgi_siren_time/alabama/input/manifest.json", "checkins_file_manifest": "/path/to/data/checkins/Alabama.parquet", "checkins_file": "/path/to/data/checkins/Alabama.parquet", "checkins_sha256": "f642ecf996a10106", "checkins_rows_manifest": 113846, "checkins_rows_parquet_meta": 113846, "users_in_checkins": 3858, "places_in_checkins": 11848, "places_static_rows": 11848, "category_rows_meta": 11848, "n_regions": 1109, "n_regions_in_targets": 821, "next_file": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/alabama/s2000/fusion/courb_dgi_siren_time/alabama/input/next.parquet", "next_rows_manifest": 12709, "next_rows_parquet_meta": 12709, "users_with_windows": 1622}
{"state": "arizona", "manifests": 6, "distinct_signatures": 1, "manifest0": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/arizona/s0/fusion/courb_dgi_siren_time/arizona/input/manifest.json", "checkins_file_manifest": "/path/to/data/checkins/Arizona.parquet", "checkins_file": "/path/to/data/checkins/Arizona.parquet", "checkins_sha256": "5b5f6788b93384bb", "checkins_rows_manifest": 236450, "checkins_rows_parquet_meta": 236450, "users_in_checkins": 7869, "places_in_checkins": 20666, "places_static_rows": 20666, "category_rows_meta": 20666, "n_regions": 1547, "n_regions_in_targets": 1247, "next_file": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/arizona/s0/fusion/courb_dgi_siren_time/arizona/input/next.parquet", "next_rows_manifest": 26396, "next_rows_parquet_meta": 26396, "users_with_windows": 3331}
{"state": "istanbul", "manifests": 6, "distinct_signatures": 1, "manifest0": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/istanbul/s0/fusion/courb_dgi_siren_time/istanbul/input/manifest.json", "checkins_file_manifest": "/path/to/campaign_base/output_jisa/_data/root/checkins/Istanbul.parquet", "checkins_file": "/dados/poimtlnet/output_jisa/_data/root/checkins/Istanbul.parquet", "checkins_sha256": "54a9dd70dc0b7457", "checkins_rows_manifest": 464362, "checkins_rows_parquet_meta": 464362, "users_in_checkins": 23694, "places_in_checkins": 29945, "places_static_rows": 29945, "category_rows_meta": 29945, "n_regions": 520, "n_regions_in_targets": 391, "next_file": "/dados/poimtlnet/mac_archive/output_jisa_dgi_nbr_c4/istanbul/s0/fusion/courb_dgi_siren_time/istanbul/input/next.parquet", "next_rows_manifest": 58297, "next_rows_parquet_meta": 58297, "users_with_windows": 22988}
{"state": "florida", "manifests": 12, "distinct_signatures": 1, "manifest0": "/dados/poimtlnet/output_jisa_dgi_nbr_c4/florida/s2000/fusion/courb_dgi_siren_time/florida/input/manifest.json", "checkins_file_manifest": "/path/to/data/checkins/Florida.parquet", "checkins_file": "/path/to/data/checkins/Florida.parquet", "checkins_sha256": "96042f746bd0d01c", "checkins_rows_manifest": 1407034, "checkins_rows_parquet_meta": 1407034, "users_in_checkins": 21052, "places_in_checkins": 76544, "places_static_rows": 76544, "category_rows_meta": 76544, "n_regions": 4703, "n_regions_in_targets": 4090, "next_file": "/dados/poimtlnet/output_jisa_dgi_nbr_c4/florida/s2000/fusion/courb_dgi_siren_time/florida/input/next.parquet", "next_rows_manifest": 159175, "next_rows_parquet_meta": 159175, "users_with_windows": 13935}
{"state": "california", "manifests": 8, "distinct_signatures": 1, "manifest0": "/dados/poimtlnet/output_jisa_dgi_nbr_c4/california/s0/fusion/courb_dgi_siren_time/california/input/manifest.json", "checkins_file_manifest": "/path/to/data/checkins/California.parquet", "checkins_file": "/path/to/data/checkins/California.parquet", "checkins_sha256": "de86690b5a8e48f8", "checkins_rows_manifest": 3171380, "checkins_rows_parquet_meta": 3171380, "users_in_checkins": 37090, "places_in_checkins": 169145, "places_static_rows": 169145, "category_rows_meta": 169145, "n_regions": 8501, "n_regions_in_targets": 7503, "next_file": "/dados/poimtlnet/output_jisa_dgi_nbr_c4/california/s0/fusion/courb_dgi_siren_time/california/input/next.parquet", "next_rows_manifest": 358302, "next_rows_parquet_meta": 358302, "users_with_windows": 26171}
{"state": "texas", "manifests": 4, "distinct_signatures": 1, "manifest0": "/dados/poimtlnet/output_jisa_dgi_nbr_c4/texas/s0/fusion/courb_dgi_siren_time/texas/input/manifest.json", "checkins_file_manifest": "/path/to/data/checkins/Texas.parquet", "checkins_file": "/path/to/data/checkins/Texas.parquet", "checkins_sha256": "179cb587d4c03b73", "checkins_rows_manifest": 4089892, "checkins_rows_parquet_meta": 4089892, "users_in_checkins": 38644, "places_in_checkins": 160938, "places_static_rows": 160938, "category_rows_meta": 160938, "n_regions": 6553, "n_regions_in_targets": 5916, "next_file": "/dados/poimtlnet/output_jisa_dgi_nbr_c4/texas/s0/fusion/courb_dgi_siren_time/texas/input/next.parquet", "next_rows_manifest": 460976, "next_rows_parquet_meta": 460976, "users_with_windows": 27603}
```

## Fine classes on the check-in files the runs read (added 2026-11-13, ~21:50 UTC)

The counts below were made under the same rules as above: on the box, on the CPU at `nice 19`, one state at a time, with no result file opened. The fine class is the `spot` column in all six files. For Istanbul it was also counted on `fsq_category` and `fsq_category_id`, and all three columns give the same numbers. A fine class is **ambiguous** when its rows carry more than one of the seven coarse `category` values.

| Dataset | Check-in rows | Fine classes | Ambiguous fine classes | Coarse classes |
|---|---:|---:|---:|---:|
| Alabama | 113,846 | 284 | 0 | 7 |
| Arizona | 236,450 | 305 | 0 | 7 |
| Istanbul | 464,362 | 562 | 0 | 7 |
| Florida | 1,407,034 | 324 | 0 | 7 |
| California | 3,171,380 | 333 | 0 | 7 |
| Texas | 4,089,892 | 365 | 0 | 7 |

- **The five US states reproduce the printed values**: 284, 305, 324, 333 and 365, each with 0 ambiguous fine classes. None of the six files has a null fine class or a null category.
- **Istanbul on the file the runs read** (464,362 rows, 29,945 places) has 562 fine classes and 0 ambiguous ones. The file is `output_jisa/_data/root/checkins/Istanbul.parquet`, sha256 `54a9dd70dc0b7457…`.
- **Counting Istanbul one row per place** (the first row of each place) gives 559 fine classes. The reason is that 914 of the 29,945 places carry more than one fine class across their check-ins, and 197 places carry more than one coarse category. The fine-class-to-category mapping is still never ambiguous. That a place can have more than one category is why the static label is the per-place mode (`static_label: mode` in the input manifests). The five US files show no such difference: one row per place gives the same counts.

**Command.** The script is `scripts/fine_class_counts_2026-11-13.py` in this folder. The 914/197 per-place figures came from a separate one-line check on the same file; it groups by `placeid` and counts distinct `fsq_category_id` and distinct `category`.

```bash
ssh -o BatchMode=yes gpu-server 'cd /tmp && nice -n 19 ~/PoiMtlNet/.venv/bin/python - alabama arizona istanbul florida california texas' \
  < docs/studies/jisa_extension/scripts/fine_class_counts_2026-11-13.py
```

Output:

```
{"state": "alabama", "file": "/path/to/data/checkins/Alabama.parquet", "rows": 113846, "coarse_classes": 7, "coarse_null_rows": 0, "spot": {"distinct": 284, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 284, "ambiguous_over_places": 0}}
{"state": "arizona", "file": "/path/to/data/checkins/Arizona.parquet", "rows": 236450, "coarse_classes": 7, "coarse_null_rows": 0, "spot": {"distinct": 305, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 305, "ambiguous_over_places": 0}}
{"state": "istanbul", "file": "/dados/poimtlnet/output_jisa/_data/root/checkins/Istanbul.parquet", "rows": 464362, "coarse_classes": 7, "coarse_null_rows": 0, "spot": {"distinct": 562, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 559, "ambiguous_over_places": 0}, "fsq_category": {"distinct": 562, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 559, "ambiguous_over_places": 0}, "fsq_category_id": {"distinct": 562, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 559, "ambiguous_over_places": 0}}
{"state": "florida", "file": "/path/to/data/checkins/Florida.parquet", "rows": 1407034, "coarse_classes": 7, "coarse_null_rows": 0, "spot": {"distinct": 324, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 324, "ambiguous_over_places": 0}}
{"state": "california", "file": "/path/to/data/checkins/California.parquet", "rows": 3171380, "coarse_classes": 7, "coarse_null_rows": 0, "spot": {"distinct": 333, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 333, "ambiguous_over_places": 0}}
{"state": "texas", "file": "/path/to/data/checkins/Texas.parquet", "rows": 4089892, "coarse_classes": 7, "coarse_null_rows": 0, "spot": {"distinct": 365, "null_rows": 0, "ambiguous": 0, "ambiguous_rows": 0, "ambiguous_examples": [], "distinct_over_places": 365, "ambiguous_over_places": 0}}
```
