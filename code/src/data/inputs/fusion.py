"""
Multi-embedding fusion for MTL inputs.

This module provides classes for aligning and fusing multiple embeddings from
different sources (HGI, Space2Vec, Time2Vec, etc.) into unified feature vectors.

Moved from src/etl/embedding_fusion.py to organize fusion logic with other
input generation components.

Architecture:
1. EmbeddingAligner - Aligns embeddings by POI ID or check-in ID
2. EmbeddingFuser - Concatenates aligned embeddings into unified feature space
3. MultiEmbeddingInputGenerator - Orchestrates the full pipeline
"""
import pandas as pd
import numpy as np
from typing import List
from pathlib import Path
from tqdm import tqdm

from configs.paths import IoPaths, EmbeddingEngine
from configs.embedding_fusion import EmbeddingSpec, EmbeddingLevel, FusionConfig
from configs.model import InputsConfig
from .core import (
    generate_sequences,
    PADDING_VALUE,
    convert_sequences_to_poi_embeddings,
    convert_user_checkins_to_sequences,
    convert_user_checkins_to_block,
    save_next_input_dataframe,
    save_parquet,
    create_embedding_lookup,
    create_category_lookup,
    DEFAULT_BATCH_SIZE,
    MISSING_CATEGORY_VALUE,
    NextInputBlockWriter,
    next_input_streaming_enabled,
    stream_poi_sequences_to_parquet,
)
from .loaders import EmbeddingLoader


# Timestamp columns that can key a check-in, in order of preference. Every Gowalla state and
# Istanbul carry ``datetime`` (Istanbul: ``datetime == local_datetime``), and Time2Vec writes
# ``datetime`` copied from the check-in file, so ``datetime`` is what is used today; the
# ``local_datetime`` fallback only engages when ``datetime`` is absent from one side.
_CHECKIN_TIME_KEYS = ("datetime", "local_datetime")


def _checkin_time_column(df: pd.DataFrame, what: str = "check-ins") -> str:
    """First of ``_CHECKIN_TIME_KEYS`` present in ``df`` (``datetime`` whenever it exists)."""
    for col in _CHECKIN_TIME_KEYS:
        if col in df.columns:
            return col
    raise KeyError(f"{what}: no timestamp column; expected one of {_CHECKIN_TIME_KEYS}")


def _resolve_checkin_time_key(checkins_df: pd.DataFrame, emb_df: pd.DataFrame, engine_name: str) -> str:
    """Timestamp column shared by the check-ins and a check-in-level embedding table."""
    for col in _CHECKIN_TIME_KEYS:
        if col in checkins_df.columns and col in emb_df.columns:
            return col
    raise KeyError(
        f"{engine_name}: cannot align check-in-level rows — no shared timestamp column among "
        f"{_CHECKIN_TIME_KEYS} (check-ins have "
        f"{[c for c in _CHECKIN_TIME_KEYS if c in checkins_df.columns]}, embedding has "
        f"{[c for c in _CHECKIN_TIME_KEYS if c in emb_df.columns]})"
    )


def _as_datetime_key(series: pd.Series) -> pd.Series:
    """``pd.to_datetime``; a tz-aware column is converted to naive UTC.

    Naive columns (every dataset today) go through plain ``pd.to_datetime`` — identical to the
    pre-change code. The tz branch exists because Time2Vec stores ``checkins["datetime"].values``,
    which drops a timezone to naive UTC; without it a tz-aware check-in file could not be merged.
    """
    out = pd.to_datetime(series)
    if getattr(out.dt, "tz", None) is not None:
        out = out.dt.tz_convert("UTC").dt.tz_localize(None)
    return out


def pool_checkin_embedding_per_poi(
    emb_df: pd.DataFrame, spec: EmbeddingSpec, mode: str
) -> pd.DataFrame:
    """Reduce a check-in-level embedding table to one row per POI (category task, opt-in).

    Used only when a ``FusionConfig`` declares ``time_pooling`` (the CoUrb presets). The
    check-in-level table (e.g. ``output/time2vec/<state>/embeddings.parquet``) holds one row per
    check-in of the state, so grouping it by ``placeid`` groups the state's visits.

    Modes:
      - ``"mean"``: per-POI mean of the vectors of all its visits. Rows are first stably sorted by
        ``(placeid, userid, timestamp)`` and averaged in float64, so the result does not depend on
        the stored row order; it is cast back to the source dtype.
      - ``"first"``: ``drop_duplicates("placeid", keep="first")`` on the table in its stored
        order — mirrors the CoUrb workshop ETL reduction.

    Both modes first apply the same composite-key hygiene as ``align_checkin_level``: identical
    ``(userid, placeid, timestamp)`` rows are dropped (so a duplicated raw check-in is not
    double-weighted), conflicting ones raise.

    Hygiene: the pooling is TRANSDUCTIVE — it uses every visit in the corpus, including visits
    by users that later fall in a validation fold — exactly like every encoder trained here on
    all check-ins. It reads no category label.

    Returns:
        DataFrame ``[placeid, '0', ..., str(dim-1)]``, one row per placeid, sorted by placeid.
    """
    from configs.embedding_fusion import TIME_POOLING_MODES

    if mode not in TIME_POOLING_MODES:
        raise ValueError(f"time_pooling must be one of {TIME_POOLING_MODES}, got {mode!r}")
    emb_cols = [str(i) for i in range(spec.dimension)]
    missing_cols = [c for c in emb_cols if c not in emb_df.columns]
    if missing_cols:
        raise KeyError(
            f"{spec.engine.value} missing columns: {missing_cols[:5]}... "
            f"(expected {spec.dimension} dims)"
        )

    tcol = next((c for c in _CHECKIN_TIME_KEYS if c in emb_df.columns), None)
    key_cols = ['userid', 'placeid', tcol] if (tcol is not None and 'userid' in emb_df.columns) else None
    work = emb_df[(key_cols or ['placeid']) + emb_cols].copy()  # never mutate the loader cache
    work['placeid'] = work['placeid'].astype('int64')

    if key_cols is not None:
        dups = work[work.duplicated(subset=key_cols, keep=False)]
        if not dups.empty:
            conflict = dups[dups.duplicated(subset=key_cols + emb_cols, keep=False) == False]
            if not conflict.empty:
                raise ValueError(
                    f"{spec.engine.value}: duplicate composite key(s) with DIFFERENT embedding "
                    f"values — cannot pool safely"
                )
            n_before = len(work)
            work = work.drop_duplicates(subset=key_cols + emb_cols)
            print(f"  INFO: Deduplicated {n_before - len(work)} identical rows from {spec.engine.value} embeddings")

    if mode == "first":
        out = work.drop_duplicates(subset=['placeid'], keep='first')[['placeid'] + emb_cols]
        out = out.sort_values('placeid', kind='stable')
    else:  # "mean"
        if key_cols is not None:
            work = work.sort_values(key_cols, kind='stable')
        means = work[emb_cols].astype(np.float64).groupby(work['placeid'], sort=True).mean()
        out = means.astype({c: work[c].dtype for c in emb_cols}).reset_index()

    out = out.reset_index(drop=True)
    print(
        f"  INFO: time_pooling={mode!r}: {spec.engine.value} {len(work)} check-in rows -> "
        f"{len(out)} POIs (transductive: all visits of the corpus, no labels)"
    )
    return out


def canonical_place_labels(checkins_df: pd.DataFrame) -> pd.Series:
    """Canonical place -> category map for the static task (``FusionConfig.static_label="mode"``).

    The check-ins are sorted by ``(userid, timestamp)`` and deduplicated on
    ``(userid, placeid, timestamp)`` exactly as the next task does, so a duplicated raw row is not
    counted twice. Rows with a null category are ignored. Per place, the label is the most frequent
    visit category; a tie goes to the tied category whose FIRST visit is earliest, and a further
    tie (same instant) to the lexicographically smallest name. Deterministic for a given file.

    Returns:
        ``pd.Series`` of category labels indexed by int64 ``placeid`` (sorted), named ``category``.
    """
    tcol = _checkin_time_column(checkins_df)
    df = checkins_df[['userid', 'placeid', 'category', tcol]].copy()
    df[tcol] = pd.to_datetime(df[tcol])
    df['placeid'] = df['placeid'].astype('int64')
    df = df.sort_values(['userid', tcol]).drop_duplicates(subset=['userid', 'placeid', tcol])
    df = df[df['category'].notna()]
    df['category'] = df['category'].astype(str)
    g = (
        df.groupby(['placeid', 'category'], sort=True)
        .agg(n=(tcol, 'size'), first_visit=(tcol, 'min'))
        .reset_index()
        .sort_values(['placeid', 'n', 'first_visit', 'category'],
                     ascending=[True, False, True, True], kind='stable')
    )
    return g.drop_duplicates('placeid').set_index('placeid')['category']


# ----------------------------------------------------------------------------
# JISA corrections (2026-10-15), OPT-IN: per-block RMS rescaling (FusionConfig.block_rescale) and
# the static visit-time histogram (FusionConfig.time_static). Neither is reached by a preset that
# does not set them.
# ----------------------------------------------------------------------------

BLOCK_SCALES_FILE = "block_scales.json"
HIST_PSEUDO_COUNT = 5.0
HIST_HOW_BINS = 32


def compute_block_scales(aligned_df: pd.DataFrame, specs: List[EmbeddingSpec], target=1.0) -> dict:
    """One scalar per source block so that its RMS over the POI-level static table equals ``target``.

    ``aligned_df`` is the static table as ``EmbeddingAligner.align_poi_level`` returns it (columns
    ``<engine>_<i>``, one row per place of the static task). ``RMS_b = sqrt(mean(x^2))`` over every
    element of block ``b`` (rows with a missing value in that block — zero-filled later — are left
    out). ``scale_b = target_value / RMS_b``; with ``target="match_first"`` the target value is the
    first block's RMS and the first block's scale is exactly 1.0. Reads no label.

    Returns the record written to the manifest / ``block_scales.json``; ``record["scales"]`` maps
    engine value -> scale (the argument ``EmbeddingFuser.fuse_embeddings`` takes).
    """
    measured = []
    for spec in specs:
        cols = [f"{spec.engine.value}_{i}" for i in range(spec.dimension)]
        x = aligned_df[cols].to_numpy(dtype=np.float64)
        ok = ~np.isnan(x).any(axis=1)
        rms = float(np.sqrt(np.mean(x[ok] ** 2))) if ok.any() else 0.0
        if not np.isfinite(rms) or rms <= 0.0:
            raise ValueError(f"block_rescale: {spec.engine.value} block has RMS {rms!r} on the static table")
        measured.append((spec, rms, int(ok.sum())))
    match_first = isinstance(target, str)
    if match_first and target != "match_first":
        raise ValueError(f"block_rescale_target must be a positive float or 'match_first', got {target!r}")
    target_value = measured[0][1] if match_first else float(target)
    blocks, scales = [], {}
    for k, (spec, rms, n) in enumerate(measured):
        scale = 1.0 if (match_first and k == 0) else target_value / rms
        scales[spec.engine.value] = scale
        blocks.append({"engine": spec.engine.value, "level": spec.level.value, "dimension": spec.dimension,
                       "rows": n, "static_rms_before": rms, "scale": scale,
                       "static_rms_after": rms * scale})
    return {
        "block_rescale": "rms",
        "target": target,
        "target_value": target_value,
        "statistic": "RMS = sqrt(mean of x^2 over all elements of the block) on the POI-level static "
                     "table (the category.parquet rows); scale = target_value / RMS",
        "scope": "transductive over the state's places; no labels read; the same scalars are "
                 "applied to the static table and to every check-in row of the sequential windows",
        "blocks": blocks,
        "scales": scales,
    }


def write_block_scales(path, record: dict) -> None:
    """Deterministic sidecar (no timestamp): the ``compute_block_scales`` record."""
    import json
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n")


def static_time_histogram(checkins_df: pd.DataFrame, pseudo_count: float = HIST_PSEUDO_COUNT) -> pd.DataFrame:
    """Per-place visit-time profile, 64-D (``FusionConfig.time_static="hist"``; JISA correction 3).

    Only ``userid``, ``placeid`` and the timestamp columns are read (never ``category``). The
    check-ins are sorted by ``(userid, datetime)`` and deduplicated on ``(userid, placeid,
    datetime)`` exactly like the next task; hours and weekdays come from the LOCAL time
    (``local_datetime``, parsed as Time2Vec / timecode parse it: ``astype(str)``, ``utc=True``,
    ``errors="coerce"``; falls back to the key timestamp if the file has no ``local_datetime``);
    rows whose local time does not parse are dropped.

    Columns ``'0'..'63'`` (float32): 0-23 hour-of-day distribution, 24-30 weekday distribution
    (Monday = 0), 31-62 hour-of-week distribution over 32 bins (``floor((24*weekday + hour) * 32 /
    168)``: bins of 5 or 6 hours), 63 ``log1p(visits)``. Each distribution is shrunk toward the
    state-wide profile ``p_state`` (all deduplicated visits of the state) with pseudo-count ``a``:
    ``(counts + a * p_state) / (visits + a)``, so it sums to 1 and a place with few visits sits
    near the state profile. One row per place, sorted by placeid (int64).
    """
    tcol = _checkin_time_column(checkins_df)
    lcol = "local_datetime" if "local_datetime" in checkins_df.columns else tcol
    df = checkins_df[list(dict.fromkeys(["userid", "placeid", tcol, lcol]))].copy()
    df[tcol] = pd.to_datetime(df[tcol])
    df["placeid"] = df["placeid"].astype("int64")
    df = df.sort_values(["userid", tcol]).drop_duplicates(subset=["userid", "placeid", tcol])
    local = pd.to_datetime(df[lcol].astype(str), utc=True, errors="coerce")
    ok = local.notna().to_numpy()
    df, local = df[ok], local[ok]
    hour = local.dt.hour.to_numpy(dtype=np.int64)
    dow = local.dt.weekday.to_numpy(dtype=np.int64)
    how_bin = (24 * dow + hour) * HIST_HOW_BINS // 168
    places, inv = np.unique(df["placeid"].to_numpy(), return_inverse=True)

    def _counts(idx, nbins):
        c = np.zeros((len(places), nbins), dtype=np.float64)
        np.add.at(c, (inv, idx), 1.0)
        return c

    blocks = []
    n = None
    for idx, nbins in ((hour, 24), (dow, 7), (how_bin, HIST_HOW_BINS)):
        c = _counts(idx, nbins)
        n = c.sum(axis=1)
        p_state = c.sum(axis=0) / c.sum()
        blocks.append((c + pseudo_count * p_state[None, :]) / (n[:, None] + pseudo_count))
    blocks.append(np.log1p(n)[:, None])
    feats = np.concatenate(blocks, axis=1).astype(np.float32)
    from configs.embedding_fusion import TIME_STATIC_HIST_DIM
    assert feats.shape[1] == TIME_STATIC_HIST_DIM, feats.shape
    out = pd.DataFrame(feats, columns=[str(i) for i in range(feats.shape[1])])
    out.insert(0, "placeid", places.astype(np.int64))
    print(f"  INFO: time_static='hist': {len(df)} visits -> {len(out)} places "
          f"(pseudo-count {pseudo_count}; no labels)")
    return out


# ----------------------------------------------------------------------------
# Per-preset output layout (opt-in, FusionConfig.output_subdir) + provenance manifest
# ----------------------------------------------------------------------------

# Env var a training run would set to read a per-preset fusion layout. IoPaths (configs/paths.py)
# does NOT read it yet — see the JISA hand-over note; until it does, a subdir build is reachable
# only through these helpers, and the default fusion paths are unaffected.
FUSION_SUBDIR_ENV = "MTL_FUSION_SUBDIR"


def fusion_output_paths(state: str, output_subdir: str = None) -> dict:
    """Where the fusion pipe writes a state's inputs.

    ``output_subdir=None`` returns exactly the IoPaths fusion paths
    (``output/fusion/<state>/input/{category,next}.parquet`` + ``temp/sequences_next.parquet``),
    i.e. today's layout, and no manifest. With a subdir: ``output/fusion/<subdir>/<state>/input/``
    with the same file names plus ``manifest.json``.
    """
    if output_subdir is None:
        return {
            "category": IoPaths.get_fusion_category(state),
            "sequences": IoPaths.get_fusion_seq_next(state),
            "next": IoPaths.get_fusion_next(state),
        }
    import configs.paths as _paths  # read OUTPUT_DIR at call time, like IoPaths does
    input_dir = _paths.OUTPUT_DIR / "fusion" / output_subdir / state.lower() / "input"
    return {
        "category": input_dir / "category.parquet",
        "sequences": input_dir / "temp" / "sequences_next.parquet",
        "next": input_dir / "next.parquet",
        "manifest": input_dir / "manifest.json",
    }


def _sha256(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_record(path) -> dict:
    path = Path(path)
    rec = {"path": str(path), "sha256": _sha256(path) if path.exists() else None}
    if path.exists() and path.suffix == ".parquet":
        import pyarrow.parquet as pq
        md = pq.ParquetFile(path).metadata
        rec.update(rows=md.num_rows, columns=md.num_columns)
    return rec


def _git_commit():
    import subprocess
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                             cwd=str(Path(__file__).resolve().parent), timeout=10)
        return out.stdout.strip() or None
    except Exception:  # pragma: no cover - git missing
        return None


def write_fusion_manifest(path, preset: str, state: str, config: FusionConfig, outputs: dict,
                          static_rows: dict = None, block_scales: dict = None) -> dict:
    """Write ``manifest.json`` (preset, sources, dims, pooling, static-task rows/labels,
    input/output paths + sha256, time). ``static_rows`` is the generator's
    ``static_label_stats`` (None when ``static_label`` is not set)."""
    import json
    from datetime import datetime, timezone

    def _sources(specs):
        return [
            {"engine": s.engine.value, "level": s.level.value, "dimension": s.dimension,
             **_file_record(IoPaths.get_embedd(state, s.engine))}
            for s in specs
        ]

    import configs.paths as _paths  # the root sources resolve under, read at call time

    window = InputsConfig.SLIDE_WINDOW
    positional = (config.positional_next
                  or any(s.level == EmbeddingLevel.CHECKIN for s in config.next_embeddings))
    manifest = {
        "preset": preset,
        "state": state,
        "output_subdir": config.output_subdir,
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
        "time_pooling": config.time_pooling,
        "time_pooling_scope": None if config.time_pooling is None else
            "transductive: all visits of the state's corpus; no labels",
        "positional_next": config.positional_next,
        "static_label": config.static_label,
        "static_rows": static_rows,
        "output_dir": str(_paths.OUTPUT_DIR),
        "exact_source_dims": config.exact_source_dims,
        "category": {
            "dim": config.get_category_dim(),
            "label_source": (f"checkins:{config.static_label}" if config.static_label is not None
                             else config.category_embeddings[0].engine.value),
            "sources": _sources(config.category_embeddings),
        },
        "next": {
            "dim": config.get_next_dim(),
            "window": window,
            "flat_dim": window * config.get_next_dim(),
            "label_source": "checkins:target_checkin" if positional else "poi_lookup:first_occurrence",
            "label_rule": (
                "category of the window's target check-in (row start+9 of the user's "
                "(userid, datetime)-sorted, (userid, placeid, datetime)-deduplicated history); "
                "tail windows: category of the user's first visit to the target place"
                if positional else
                "category of the target place's first row in the fused check-in frame"
            ),
            "sources": _sources(config.next_embeddings),
        },
        "checkins": _file_record(IoPaths.get_city(state)),
        "outputs": {k: _file_record(v) for k, v in outputs.items() if k != "manifest"},
    }
    # JISA corrections (opt-in): keys present only when the preset sets them, so the manifest of
    # every other preset keeps its schema.
    if config.block_rescale is not None:
        manifest["block_rescale"] = block_scales if block_scales is not None else {
            "block_rescale": config.block_rescale, "target": config.block_rescale_target,
            "scales": None}
        manifest["block_scales_file"] = BLOCK_SCALES_FILE
    if config.has_ctx():  # JISA ctx block (opt-in): key present only for ctx presets
        manifest["ctx"] = ctx_manifest_record(state, config, static_rows)
    if config.time_static is not None:
        manifest["time_static"] = config.time_static
        manifest["time_static_rule"] = (
            "static time block = per-place 24 hour-of-day + 7 weekday + 32 hour-of-week bin "
            "distributions (local time, (userid, placeid, datetime)-deduplicated), each shrunk to the "
            f"state profile with pseudo-count {HIST_PSEUDO_COUNT:g}, + log1p(visits); no labels; the "
            "sequential windows keep the per-check-in vectors")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def check_exact_source_dim(emb_df: pd.DataFrame, spec: EmbeddingSpec, state: str = None) -> None:
    """``FusionConfig.exact_source_dims`` (opt-in, single-source CoUrb presets): the source table
    must carry EXACTLY ``spec.dimension`` digit-named vector columns, and they must be
    ``'0'..'D-1'``. This is the single-engine builder's own inference (``c.isdigit()``), so a
    preset whose dim does not match the table its root resolves to (e.g. ``courb_dgi`` on the
    192-D DGI root) raises instead of silently using the first ``D`` columns."""
    found = [str(c) for c in emb_df.columns if str(c).isdigit()]
    expected = [str(i) for i in range(spec.dimension)]
    if sorted(found, key=int) != expected:
        where = "" if state is None else f" ({IoPaths.get_embedd(state, spec.engine)})"
        raise ValueError(
            f"{spec.engine.value}{where}: exact_source_dims expects {spec.dimension} vector columns "
            f"'0'..'{spec.dimension - 1}', the table has {len(found)}; is OUTPUT_DIR pointing at "
            f"the root this preset is for?"
        )


# ----------------------------------------------------------------------------
# JISA ctx block as a fusion source (2026-10-23, OPT-IN; configs.embedding_fusion.CTX_PRESETS).
# Reached only by a preset carrying EmbeddingEngine.CTX.
# ----------------------------------------------------------------------------

class CtxCoverageError(ValueError):
    """A place of the static rows or a check-in place of the windows has no ctx row."""


def check_ctx_source_dim(emb_df: pd.DataFrame, spec: EmbeddingSpec, state: str = None) -> int:
    """The ctx table's width, READ FROM THE TABLE (its ``'0'..'D-1'`` columns after the
    ``IoPaths.CTX.load_table`` adapter), must equal the preset's declared ``spec.dimension``."""
    found = sorted((str(c) for c in emb_df.columns if str(c).isdigit()), key=int)
    width = len(found)
    if found != [str(i) for i in range(width)] or width != spec.dimension:
        where = "" if state is None else f" {IoPaths.get_embedd(state, spec.engine)}"
        raise ValueError(
            f"ctx block{where}: the table is {width}-D, the preset declares {spec.dimension}-D "
            f"(blocks: ctx=103, ctx64=64, ctx_temporal=39). Use the preset of that block "
            f"(<base>_ctx / _ctx64 / _ctx_temporal) or point $OUTPUT_DIR/ctx/<state> at the "
            f"block this preset is for."
        )
    return width


def refuse_missing_ctx(aligned_df: pd.DataFrame, specs: List[EmbeddingSpec], where: str) -> None:
    """Refuse (``CtxCoverageError``, with the counts) any row of ``aligned_df`` whose ctx block did
    not join (NaN after the left merge on placeid): the ctx block is never zero-filled."""
    for spec in specs:
        if spec.engine != EmbeddingEngine.CTX:
            continue
        col = f"{spec.engine.value}_0"
        miss = aligned_df[col].isna().to_numpy()
        if miss.any():
            places = np.unique(aligned_df.loc[miss, 'placeid'].to_numpy())
            others = [f"{s.engine.value}_0" for s in specs
                      if s.engine != EmbeddingEngine.CTX and s.level == EmbeddingLevel.POI]
            also = int(aligned_df.loc[miss].drop_duplicates('placeid')[others].isna().any(axis=1).sum()) \
                if others else 0
            raise CtxCoverageError(
                f"ctx block: {int(miss.sum())} of {len(aligned_df)} {where} row(s) "
                f"({len(places)} place(s)) have no ctx row (e.g. placeid {places[:5].tolist()}); "
                f"{also} of those place(s) are also absent from another place source. Every place "
                f"of the fused table needs its ctx row (build the ctx table over these places)."
            )


def ctx_manifest_record(state: str, config: FusionConfig, static_rows: dict = None) -> dict:
    """The ``ctx`` entry of a ctx preset's manifest: the table + its builder's provenance."""
    import json
    rec = {"dim": config.ctx_dim(), "table": _file_record(IoPaths.CTX.get_ctx_file(state)),
           "table_resolved": str(IoPaths.CTX.get_ctx_file(state).resolve()),
           "provenance": _file_record(IoPaths.CTX.get_provenance_file(state)),
           "rule": "ctx row of each place joined by placeid into BOTH tasks (static rows and every "
                   "visit of the windows); a place without a ctx row is refused, never zero-filled",
           "next_writer": "streaming (forced for ctx presets)"}
    prov = IoPaths.CTX.get_provenance_file(state)
    if prov.is_file():
        try:
            pj = json.loads(prov.read_text())
            rec["provenance_fields"] = {k: pj.get(k) for k in ("block", "dims", "state", "mask_source",
                                                               "split_seed")}
            rec["provenance_fields"]["assembly_sha256"] = (pj.get("assembly") or {}).get("sha256")
            rec["table_sha256_matches_provenance"] = (
                rec["provenance_fields"]["assembly_sha256"] == rec["table"]["sha256"])
        except Exception as e:  # pragma: no cover - unreadable provenance is recorded, not fatal
            rec["provenance_error"] = repr(e)
    if static_rows is not None and "ctx" in static_rows:
        rec["static"] = static_rows["ctx"]
    return rec


class EmbeddingAligner:
    """
    Aligns embeddings from different sources by POI ID or check-in ID.

    Handles two alignment strategies:
    1. POI-level: Merge by placeid (for DGI, HGI, Space2Vec, etc.)
    2. Check-in-level: Merge by (userid, placeid, datetime) for Time2Vec
    """

    @staticmethod
    def align_poi_level(
        base_df: pd.DataFrame,
        embedding_dfs: List[pd.DataFrame],
        embedding_specs: List[EmbeddingSpec]
    ) -> pd.DataFrame:
        """
        Align multiple POI-level embeddings by placeid.

        Args:
            base_df: DataFrame with 'placeid' column (e.g., first embedding or checkins)
            embedding_dfs: List of embedding DataFrames to merge
            embedding_specs: Specs for dimension extraction

        Returns:
            DataFrame with concatenated embeddings aligned by placeid
        """
        result = base_df.copy()

        # Ensure placeid is int64 in base_df
        if 'placeid' in result.columns:
            result['placeid'] = result['placeid'].astype('int64')

        # Merge each embedding source by placeid
        for emb_df, spec in zip(embedding_dfs, embedding_specs):
            # Extract embedding columns (skip metadata columns like placeid, category)
            emb_cols = [str(i) for i in range(spec.dimension)]

            # Verify columns exist
            missing_cols = [c for c in emb_cols if c not in emb_df.columns]
            if missing_cols:
                raise KeyError(
                    f"{spec.engine.value} missing columns: {missing_cols[:5]}... "
                    f"(expected {spec.dimension} dims)"
                )

            emb_data = emb_df[['placeid'] + emb_cols].copy()

            # Ensure placeid is int64 in emb_data
            emb_data['placeid'] = emb_data['placeid'].astype('int64')

            # Deduplicate: drop identical rows; raise on conflicting duplicates
            dups = emb_data[emb_data.duplicated(subset=['placeid'], keep=False)]
            if not dups.empty:
                # Check whether all duplicates have identical embedding values
                conflict = dups[dups.duplicated(subset=['placeid'] + emb_cols, keep=False) == False]
                if not conflict.empty:
                    bad_ids = conflict['placeid'].unique()[:3].tolist()
                    raise ValueError(
                        f"{spec.engine.value}: duplicate placeid(s) {bad_ids} with DIFFERENT embedding "
                        f"values — cannot merge safely"
                    )
                n_before = len(emb_data)
                emb_data = emb_data.drop_duplicates(subset=['placeid'] + emb_cols)
                print(f"  INFO: Deduplicated {n_before - len(emb_data)} identical rows from {spec.engine.value} embeddings")

            # Rename columns to avoid conflicts: 0, 1, ... -> engine_0, engine_1, ...
            emb_data = emb_data.rename(columns={
                str(i): f"{spec.engine.value}_{i}" for i in range(spec.dimension)
            })

            # Left join on placeid
            pre_merge_len = len(result)
            result = result.merge(emb_data, on='placeid', how='left')
            if len(result) != pre_merge_len:
                raise ValueError(
                    f"Row count changed after merging {spec.engine.value}: "
                    f"{pre_merge_len} → {len(result)}. "
                    f"Likely duplicate placeids in base or embedding."
                )

        return result

    @staticmethod
    def align_checkin_level(
        checkins_df: pd.DataFrame,
        embedding_dfs: List[pd.DataFrame],
        embedding_specs: List[EmbeddingSpec]
    ) -> pd.DataFrame:
        """
        Align check-in-level embeddings by (userid, placeid, datetime).

        Critical: Check-in-level embeddings (Time2Vec) must be aligned by
        the composite key (userid, placeid, datetime) to ensure correct matching.
        POI-level embeddings can be aligned by just placeid.

        Args:
            checkins_df: DataFrame with check-ins (userid, placeid, datetime, category)
            embedding_dfs: List of embedding DataFrames to merge
            embedding_specs: Specs for dimension extraction

        Returns:
            DataFrame with aligned embeddings
        """
        result = checkins_df.copy()

        # Ensure placeid is int64 in result
        if 'placeid' in result.columns:
            result['placeid'] = result['placeid'].astype('int64')

        for emb_df, spec in zip(embedding_dfs, embedding_specs):
            emb_cols = [str(i) for i in range(spec.dimension)]

            # Verify columns exist
            missing_cols = [c for c in emb_cols if c not in emb_df.columns]
            if missing_cols:
                raise KeyError(
                    f"{spec.engine.value} missing columns: {missing_cols[:5]}... "
                    f"(expected {spec.dimension} dims)"
                )

            if spec.level == EmbeddingLevel.CHECKIN:
                # Align by composite key (userid, placeid, <timestamp>); the timestamp is
                # ``datetime`` whenever both sides carry it (every dataset today, incl. Istanbul),
                # else ``local_datetime`` (see _resolve_checkin_time_key).
                tkey = _resolve_checkin_time_key(result, emb_df, spec.engine.value)
                # Ensure datetime columns are compatible
                emb_df = emb_df.copy()
                emb_df[tkey] = _as_datetime_key(emb_df[tkey])
                result[tkey] = _as_datetime_key(result[tkey])

                emb_data = emb_df[['userid', 'placeid', tkey] + emb_cols].copy()

                # Ensure placeid is int64
                emb_data['placeid'] = emb_data['placeid'].astype('int64')

                # Deduplicate: drop identical rows; raise on conflicting composite keys
                key_cols = ['userid', 'placeid', tkey]
                dups = emb_data[emb_data.duplicated(subset=key_cols, keep=False)]
                if not dups.empty:
                    conflict = dups[dups.duplicated(subset=key_cols + emb_cols, keep=False) == False]
                    if not conflict.empty:
                        raise ValueError(
                            f"{spec.engine.value}: duplicate composite key(s) with DIFFERENT embedding "
                            f"values — cannot merge safely"
                        )
                    n_before = len(emb_data)
                    emb_data = emb_data.drop_duplicates(subset=key_cols + emb_cols)
                    print(f"  INFO: Deduplicated {n_before - len(emb_data)} identical rows from {spec.engine.value} embeddings")

                # Rename columns
                emb_data = emb_data.rename(columns={
                    str(i): f"{spec.engine.value}_{i}" for i in range(spec.dimension)
                })

                # Merge on composite key
                pre_merge_len = len(result)
                result = result.merge(
                    emb_data,
                    on=key_cols,
                    how='left'
                )
                if len(result) != pre_merge_len:
                    raise ValueError(
                        f"Row count changed after merging {spec.engine.value}: "
                        f"{pre_merge_len} → {len(result)}. "
                        f"Likely duplicate keys in embedding or check-ins."
                    )

            elif spec.level == EmbeddingLevel.POI:
                # POI-level: just align by placeid
                emb_data = emb_df[['placeid'] + emb_cols].copy()

                # Ensure placeid is int64
                emb_data['placeid'] = emb_data['placeid'].astype('int64')

                # Deduplicate: drop identical rows; raise on conflicting placeids
                dups = emb_data[emb_data.duplicated(subset=['placeid'], keep=False)]
                if not dups.empty:
                    conflict = dups[dups.duplicated(subset=['placeid'] + emb_cols, keep=False) == False]
                    if not conflict.empty:
                        bad_ids = conflict['placeid'].unique()[:3].tolist()
                        raise ValueError(
                            f"{spec.engine.value}: duplicate placeid(s) {bad_ids} with DIFFERENT embedding "
                            f"values — cannot merge safely"
                        )
                    n_before = len(emb_data)
                    emb_data = emb_data.drop_duplicates(subset=['placeid'] + emb_cols)
                    print(f"  INFO: Deduplicated {n_before - len(emb_data)} identical rows from {spec.engine.value} embeddings")

                emb_data = emb_data.rename(columns={
                    str(i): f"{spec.engine.value}_{i}" for i in range(spec.dimension)
                })

                pre_merge_len = len(result)
                result = result.merge(emb_data, on='placeid', how='left')
                if len(result) != pre_merge_len:
                    raise ValueError(
                        f"Row count changed after merging {spec.engine.value}: "
                        f"{pre_merge_len} → {len(result)}. "
                        f"Likely duplicate placeids in embedding."
                    )

        return result


class EmbeddingFuser:
    """
    Fuses aligned embeddings into concatenated feature vectors.
    """

    @staticmethod
    def fuse_embeddings(
        df: pd.DataFrame,
        embedding_specs: List[EmbeddingSpec],
        output_prefix: str = "fused",
        block_scales: dict = None,
    ) -> pd.DataFrame:
        """
        Concatenate embedding columns into unified feature space.

        Args:
            df: DataFrame with aligned embeddings (engine_0, engine_1, ...)
            embedding_specs: List of specs (defines order and dimensions)
            output_prefix: Prefix for output columns (e.g., 'fused' -> fused_0, fused_1, ...)
            block_scales: OPT-IN, default ``None`` (no rescaling, as before). ``{engine value:
                scalar}`` from ``compute_block_scales``: each block is multiplied by its scalar
                (in float64, cast back to the column dtype) after the zero-fill.

        Returns:
            DataFrame with concatenated embeddings in columns: prefix_0, prefix_1, ...
        """
        result = df.copy()
        fused_embeddings = []

        # Concatenate in order of specs
        for spec in embedding_specs:
            # Extract columns for this engine
            engine_cols = [f"{spec.engine.value}_{i}" for i in range(spec.dimension)]

            # Check for missing values
            missing_count = result[engine_cols].isna().sum().sum()
            if missing_count > 0:
                print(f"WARNING: {missing_count} missing values in {spec.engine.value} embeddings")
                # Fill with zeros for missing POIs
                result[engine_cols] = result[engine_cols].fillna(0.0)

            if block_scales is not None:  # OPT-IN (FusionConfig.block_rescale)
                scale = float(block_scales[spec.engine.value])
                dtypes = result[engine_cols].dtypes
                scaled = result[engine_cols].to_numpy(dtype=np.float64) * scale
                result[engine_cols] = pd.DataFrame(
                    {c: scaled[:, j].astype(dtypes[c]) for j, c in enumerate(engine_cols)},
                    index=result.index,
                )

            fused_embeddings.extend(engine_cols)

        # Rename to unified naming: fused_0, fused_1, ..., fused_127
        total_dim = sum(spec.dimension for spec in embedding_specs)
        rename_map = {
            old_col: f"{output_prefix}_{i}"
            for i, old_col in enumerate(fused_embeddings)
        }
        result = result.rename(columns=rename_map)

        return result


class MultiEmbeddingInputGenerator:
    """
    Main orchestrator for multi-embedding input generation.

    Generates category and next-POI task inputs with fused embeddings.
    """

    def __init__(self, state: str, fusion_config: FusionConfig):
        """
        Initialize generator.

        Args:
            state: State name (e.g., 'florida', 'alabama')
            fusion_config: Fusion configuration
        """
        self.state = state
        self.config = fusion_config
        self.loader = EmbeddingLoader(state)
        self.block_scales_record = None  # set only when config.block_rescale is set

    def _load_sources(self, specs):
        """Load each source table; with ``exact_source_dims`` (opt-in) also check its width."""
        dfs = [self.loader.load(spec) for spec in specs]
        for df, spec in zip(dfs, specs):  # JISA ctx block (opt-in): width from the table
            if spec.engine == EmbeddingEngine.CTX:
                check_ctx_source_dim(df, spec, self.state)
        if self.config.exact_source_dims:
            for df, spec in zip(dfs, specs):
                check_exact_source_dim(df, spec, self.state)
        return dfs

    def _has_checkin_level(self) -> bool:
        """Check if next_embeddings contains any check-in-level embeddings."""
        return any(
            spec.level == EmbeddingLevel.CHECKIN
            for spec in self.config.next_embeddings
        )

    def generate_category_input(self, output_path: str):
        """
        Generate category task input with fused embeddings.

        Output format: placeid | category | 0 | 1 | ... | (total_dim-1)

        Args:
            output_path: Path to save category parquet file
        """
        print(f"\n=== Generating Category Input ===")
        print(f"Embeddings: {self.config.get_category_engines()}")
        print(f"Total dimension: {self.config.get_category_dim()}")

        aligned_df = self._static_aligned_table()

        # OPT-IN (FusionConfig.block_rescale): scalars from this very table; sidecar next to it.
        block_scales = None
        if self.config.block_rescale is not None:
            self.block_scales_record = compute_block_scales(
                aligned_df, self.config.category_embeddings, self.config.block_rescale_target)
            block_scales = self.block_scales_record["scales"]
            write_block_scales(Path(output_path).parent / BLOCK_SCALES_FILE, self.block_scales_record)
            print(f"  INFO: block_rescale='rms': scales {block_scales}")

        # Fuse embeddings
        print("Fusing embeddings...")
        fused_df = EmbeddingFuser.fuse_embeddings(
            aligned_df, self.config.category_embeddings, output_prefix="fused",
            **({} if block_scales is None else {"block_scales": block_scales})
        )

        # Extract final columns: placeid, category, fused_0..fused_(total_dim-1)
        total_dim = self.config.get_category_dim()
        final_cols = ['placeid', 'category'] + [f'fused_{i}' for i in range(total_dim)]
        output_df = fused_df[final_cols]

        # Rename fused columns to numeric (for compatibility with existing code)
        output_df = output_df.rename(columns={
            f'fused_{i}': str(i) for i in range(total_dim)
        })

        # Save
        save_parquet(output_df, output_path)

        print(f"✓ Category input saved: {output_path}")
        print(f"  Shape: {output_df.shape}")
        print(f"  Columns: {list(output_df.columns[:5])}... {list(output_df.columns[-2:])}")

    def _static_aligned_table(self) -> pd.DataFrame:
        """The POI-level static table before fusion: base ``[placeid, category]`` + every category
        source as ``<engine>_<i>`` columns (what ``generate_category_input`` fuses and writes)."""
        # Load all category embedding sources
        embedding_dfs = self._load_sources(self.config.category_embeddings)

        # OPT-IN (FusionConfig.time_pooling, CoUrb presets only): reduce each check-in-level
        # source to one vector per POI so it can join the POI-level merge below. Presets without
        # time_pooling cannot list check-in-level category sources, so they never enter here.
        # OPT-IN (FusionConfig.time_static="hist", the *_tcode_hist presets): the check-in-level
        # source is replaced by the per-place visit-time histogram instead (no labels read).
        if self.config.category_has_checkin_level():
            if self.config.time_static == "hist":
                hist = static_time_histogram(IoPaths.load_city(self.state))
                embedding_dfs = [
                    hist if spec.level == EmbeddingLevel.CHECKIN else df
                    for df, spec in zip(embedding_dfs, self.config.category_embeddings)
                ]
            else:
                embedding_dfs = [
                    pool_checkin_embedding_per_poi(df, spec, self.config.time_pooling)
                    if spec.level == EmbeddingLevel.CHECKIN else df
                    for df, spec in zip(embedding_dfs, self.config.category_embeddings)
                ]

        # OPT-IN (FusionConfig.static_label, CoUrb presets): canonical rows + labels shared by all
        # arms. Otherwise (every pre-CoUrb preset) the first source is the base, exactly as before.
        self.static_label_stats = None
        if self.config.static_label is not None:
            base_df = self._canonical_static_base(embedding_dfs)
        # Use first embedding as base (has placeid + category). In the CoUrb A5 arms (no HGI) the
        # base is the location table, whose `category` is the per-POI mode (Sphere2Vec / SIREN) or
        # the first check-in's category (Space2Vec).
        elif 'category' not in embedding_dfs[0].columns:
            raise KeyError(
                f"{self.config.category_embeddings[0].engine.value}: the first category source "
                f"supplies placeid + category but has no 'category' column"
            )
        else:
            base_df = embedding_dfs[0][['placeid', 'category']].copy()
        print(f"Base POIs: {len(base_df)}")

        # Align all embeddings by placeid
        print("Aligning embeddings...")
        aligned = EmbeddingAligner.align_poi_level(
            base_df, embedding_dfs, self.config.category_embeddings
        )
        if self.config.has_ctx():  # JISA ctx block (opt-in): never zero-filled
            refuse_missing_ctx(aligned, self.config.category_embeddings, "static")
        return aligned

    def _canonical_static_base(self, embedding_dfs) -> pd.DataFrame:
        """``[placeid, category]`` for ``static_label="mode"``: the places present in every
        category source AND in the check-in label map, sorted by placeid, labelled by
        ``canonical_place_labels``. Records counts in ``self.static_label_stats``."""
        specs = self.config.category_embeddings
        labels = canonical_place_labels(IoPaths.load_city(self.state))
        label_set = set(labels.index)
        src_sets = {
            spec.engine.value: set(df['placeid'].astype('int64'))
            for df, spec in zip(embedding_dfs, specs)
        }
        # JISA ctx block (opt-in): it does not choose the rows (the other sources and the check-ins
        # do); every kept row must have a ctx row, else refused with the count (never dropped).
        ctx_sets = {e: src_sets.pop(e) for e in list(src_sets) if e == EmbeddingEngine.CTX.value}
        keep = set(label_set)
        for places in src_sets.values():
            keep &= places
        union = label_set.union(*src_sets.values())
        rows = np.array(sorted(keep), dtype=np.int64)
        base_df = pd.DataFrame({'placeid': rows, 'category': labels.loc[rows].to_numpy()})

        changed = {}
        for df, spec in zip(embedding_dfs, specs):
            if 'category' in df.columns:  # Time2Vec pooled has none
                src = (df[['placeid', 'category']]
                       .assign(placeid=df['placeid'].astype('int64'))
                       .drop_duplicates('placeid').set_index('placeid')['category'])
                changed[spec.engine.value] = int(
                    (src.loc[rows].astype(str).to_numpy() != base_df['category'].to_numpy()).sum()
                )
        self.static_label_stats = {
            "static_label": self.config.static_label,
            "rows": int(len(rows)),
            "places_in_checkins": int(len(label_set)),
            "places_in_any_source": int(len(union)),
            "dropped": int(len(union) - len(rows)),
            "missing_from": {"checkins": int(len(union - label_set)),
                             **{e: int(len(union - p)) for e, p in src_sets.items()}},
            "label_changed_vs_source": changed,
        }
        for e, places in ctx_sets.items():
            no_ctx = sorted(keep - places)
            if no_ctx:
                raise CtxCoverageError(
                    f"ctx block: {len(no_ctx)} of {len(rows)} static place(s) have no ctx row in "
                    f"{IoPaths.get_embedd(self.state, EmbeddingEngine.CTX)} (e.g. placeid {no_ctx[:5]}); "
                    f"the ctx table must cover every static row")
            self.static_label_stats["ctx"] = {"rows_without_ctx": 0,
                                              "ctx_rows": int(len(places)),
                                              "ctx_rows_unused": int(len(places - keep))}
        print(f"  INFO: static_label={self.config.static_label!r}: {len(rows)} places kept; "
              f"labels changed vs source tables: {changed}")
        if len(union) != len(rows):
            print(f"  WARNING: static task dropped {len(union) - len(rows)} place(s) absent from some "
                  f"source: {self.static_label_stats['missing_from']} — arms whose sources cover "
                  f"different places will NOT share the same rows")
        return base_df

    def generate_next_input(self, sequences_output_path: str, embeddings_output_path: str):
        """
        Generate next-POI task input with fused embeddings.

        Process:
        1. Load check-ins
        2. Align all embeddings (POI-level + check-in-level)
        3. Generate sequences using existing logic from create_input.py
        4. Convert sequences to embedding format (flatten window)

        Output format: 0 | 1 | ... | (window*dim-1) | next_category | userid

        Args:
            sequences_output_path: Path to save intermediate sequences
            embeddings_output_path: Path to save final next-POI parquet file
        """
        print(f"\n=== Generating Next-POI Input ===")
        print(f"Embeddings: {self.config.get_next_engines()}")
        print(f"Total dimension: {self.config.get_next_dim()}")

        # Load check-ins
        print("Loading check-ins...")
        checkins_df = IoPaths.load_city(self.state)

        # Parse datetime and sort (``datetime`` on every dataset today, incl. Istanbul;
        # ``local_datetime`` only if a check-in file has no ``datetime`` column)
        tcol = _checkin_time_column(checkins_df)
        checkins_df[tcol] = pd.to_datetime(checkins_df[tcol])
        checkins_df = checkins_df.sort_values(['userid', tcol]).reset_index(drop=True)

        # Deduplicate check-ins (raw data may have duplicate rows)
        n_before = len(checkins_df)
        checkins_df = checkins_df.drop_duplicates(
            subset=['userid', 'placeid', tcol]
        ).reset_index(drop=True)
        n_deduped = n_before - len(checkins_df)
        if n_deduped > 0:
            print(f"  INFO: Removed {n_deduped} duplicate check-in rows")
        print(f"Check-ins: {len(checkins_df)}")

        # Load all next-POI embedding sources
        embedding_dfs = self._load_sources(self.config.next_embeddings)

        # Align embeddings (handles both POI-level and check-in-level)
        print("Aligning embeddings...")
        aligned_df = EmbeddingAligner.align_checkin_level(
            checkins_df, embedding_dfs, self.config.next_embeddings
        )
        if self.config.has_ctx():  # JISA ctx block (opt-in): never zero-filled
            refuse_missing_ctx(aligned_df, self.config.next_embeddings, "sequential (check-in)")

        # OPT-IN (FusionConfig.block_rescale): the SAME scalars as the static table (computed on it,
        # here too if generate_category_input has not run on this generator).
        block_scales = None
        if self.config.block_rescale is not None:
            if self.block_scales_record is None:
                self.block_scales_record = compute_block_scales(
                    self._static_aligned_table(), self.config.category_embeddings,
                    self.config.block_rescale_target)
            block_scales = self.block_scales_record["scales"]

        # Fuse embeddings
        print("Fusing embeddings...")
        fused_df = EmbeddingFuser.fuse_embeddings(
            aligned_df, self.config.next_embeddings, output_prefix="fused",
            **({} if block_scales is None else {"block_scales": block_scales})
        )
        del aligned_df  # memory only: fused_df is a full copy; nothing below reads the aligned frame

        if block_scales is not None:  # record the per-check-in RMS each block ends with
            off = 0
            seq = {}
            for spec in self.config.next_embeddings:
                x = fused_df[[f"fused_{off + i}" for i in range(spec.dimension)]].to_numpy(np.float64)
                seq[spec.engine.value] = float(np.sqrt(np.mean(x ** 2))) if x.size else None
                off += spec.dimension
            for b in self.block_scales_record["blocks"]:
                if b["engine"] in seq:
                    b["sequential_checkin_rms_after"] = seq[b["engine"]]
            write_block_scales(Path(embeddings_output_path).parent / BLOCK_SCALES_FILE,
                               self.block_scales_record)

        # Branch based on embedding type (positional_next: opt-in, CoUrb arms only — forces the
        # position-based path so all arms share the same per-check-in next_category labels)
        #
        # KNOWN QUIRK (documented 2026-10-09, behaviour deliberately unchanged during the JISA
        # campaign): on the position-based path a window's label is the category of its target
        # check-in (row start+9 of the user's sorted, deduplicated history) EXCEPT on a tail
        # window (target_idx >= the user's row count: the target is the user's LAST check-in and
        # the history is shifted left). There core.convert_user_checkins_to_sequences falls back to
        # the category of the user's FIRST row with that placeid, which differs from the target
        # check-in's own category only when the same user visited that place earlier under another
        # category (measured on Istanbul: 1 of 58,297 windows). Every CoUrb preset, single-source
        # or not, goes through this same code, so all arms carry the same quirk and stay paired.
        if self._has_checkin_level() or self.config.positional_next:
            print("Using check-in-level conversion (position-based lookup)...")
            self._generate_next_input_checkin_level(
                fused_df, sequences_output_path, embeddings_output_path
            )
        else:
            print("Using POI-level conversion (dictionary lookup)...")
            self._generate_next_input_poi_level(
                fused_df, sequences_output_path, embeddings_output_path
            )

    def _generate_next_input_poi_level(
        self,
        fused_df: pd.DataFrame,
        sequences_output_path: str,
        embeddings_output_path: str
    ):
        """
        Generate next-POI input using POI-level dictionary lookup.

        Used when all embeddings are POI-level (same embedding for same POI).
        """
        window_size = InputsConfig.SLIDE_WINDOW
        total_dim = self.config.get_next_dim()

        # Generate sequences per user
        print("Generating sequences...")
        user_sequences = []
        for userid, user_df in fused_df.groupby('userid'):
            places = user_df['placeid'].tolist()
            seqs = generate_sequences(places)

            for seq in seqs:
                seq_with_userid = seq + [userid]
                user_sequences.append(seq_with_userid)

        # Create sequences DataFrame
        seq_cols = [f'poi_{i}' for i in range(window_size)] + ['target_poi', 'userid']
        sequences_df = pd.DataFrame(user_sequences, columns=seq_cols)

        # Save intermediate sequences
        save_parquet(sequences_df, sequences_output_path)
        print(f"Sequences saved: {len(sequences_df)} sequences → {sequences_output_path}")

        # Convert sequences to embeddings using POI dictionary lookup
        print("Converting to embeddings...")
        fused_cols = [f'fused_{i}' for i in range(total_dim)]
        poi_embeddings = fused_df.groupby('placeid')[fused_cols].first()

        # Rename columns to numeric for compatibility with core function
        renamed_embeddings = poi_embeddings.rename(columns={
            f'fused_{i}': str(i) for i in range(total_dim)
        }).reset_index()

        # Create lookups using core functions
        embedding_lookup = create_embedding_lookup(renamed_embeddings, total_dim)
        category_lookup = create_category_lookup(fused_df)

        if next_input_streaming_enabled():
            # Opt-in (MTL_NEXT_INPUT_STREAMING=1): one row group per batch, O(batch)
            # peak RAM; reads back as the same DataFrame as the legacy write below.
            n = stream_poi_sequences_to_parquet(
                sequences_df, embedding_lookup, category_lookup,
                window_size, total_dim, embeddings_output_path, DEFAULT_BATCH_SIZE
            )
            print(f"✓ Next-POI input saved (POI-level, streaming, {n} rows): {embeddings_output_path}")
            return

        # Use centralized POI-level conversion
        all_results = convert_sequences_to_poi_embeddings(
            sequences_df, embedding_lookup, category_lookup,
            window_size, total_dim, DEFAULT_BATCH_SIZE
        )

        # Build and save the output DataFrame to the caller-specified path
        num_features = window_size * total_dim
        emb_cols = list(map(str, range(num_features)))
        arr = np.array(all_results)  # (N, num_features + 2), object dtype
        output_df = pd.DataFrame(arr[:, :num_features].astype(np.float32), columns=emb_cols)
        output_df['next_category'] = arr[:, num_features].tolist()
        output_df['userid'] = arr[:, num_features + 1].tolist()
        save_parquet(output_df, embeddings_output_path)
        print(f"✓ Next-POI input saved (POI-level): {embeddings_output_path}")

    def _generate_next_input_checkin_level(
        self,
        fused_df: pd.DataFrame,
        sequences_output_path: str,
        embeddings_output_path: str
    ):
        """
        Generate next-POI input using position-based lookup for check-in-level embeddings.

        Used when any embedding is check-in-level (Time2Vec, Check2HGI).
        Each position in the sequence maps directly to a row in the user's history.
        """
        total_dim = self.config.get_next_dim()
        fused_cols = [f'fused_{i}' for i in range(total_dim)]
        window_size = InputsConfig.SLIDE_WINDOW

        # JISA ctx presets (opt-in) always stream: at 9 x 295 values per window the legacy <U32
        # accumulation below would hold ~2 x 340 KB per window (TX: ~300 GB).
        if next_input_streaming_enabled() or self.config.has_ctx():
            self._generate_next_input_checkin_level_streaming(
                fused_df, sequences_output_path, embeddings_output_path
            )
            return

        # Process each user using shared function
        all_results = []
        all_sequences = []

        for userid, user_df in tqdm(fused_df.groupby('userid'), desc="Processing users"):
            user_df = user_df.reset_index(drop=True)

            results, sequences = convert_user_checkins_to_sequences(
                user_df, fused_cols, window_size, total_dim
            )

            all_results.extend(results)
            all_sequences.extend(sequences)

        # Save intermediate sequences
        seq_cols = [f'poi_{i}' for i in range(window_size)] + ['target_poi', 'userid']
        sequences_df = pd.DataFrame(all_sequences, columns=seq_cols)
        save_parquet(sequences_df, sequences_output_path)
        print(f"Sequences saved: {len(sequences_df)} sequences → {sequences_output_path}")

        # Save output to the caller-specified path
        num_features = window_size * total_dim
        emb_cols = list(map(str, range(num_features)))
        arr = np.array(all_results)  # (N, num_features + 2), object dtype
        output_df = pd.DataFrame(arr[:, :num_features].astype(np.float32), columns=emb_cols)
        output_df['next_category'] = arr[:, num_features].tolist()
        output_df['userid'] = arr[:, num_features + 1].tolist()
        save_parquet(output_df, embeddings_output_path)
        print(f"✓ Next-POI input saved (check-in level): {embeddings_output_path}")

    def _generate_next_input_checkin_level_streaming(
        self,
        fused_df: pd.DataFrame,
        sequences_output_path: str,
        embeddings_output_path: str
    ):
        """Opt-in (MTL_NEXT_INPUT_STREAMING=1) twin of ``_generate_next_input_checkin_level``.

        Same per-user ``convert_user_checkins_to_sequences`` call; each user's ``<U32``
        rows are parsed back to float32 at once and written through a preallocated
        row-group buffer instead of being held for the whole state. The POI-sequence
        intermediate (small ints) is still collected and written in one shot, exactly
        as the legacy branch does.
        """
        total_dim = self.config.get_next_dim()
        fused_cols = [f'fused_{i}' for i in range(total_dim)]
        window_size = InputsConfig.SLIDE_WINDOW
        num_features = window_size * total_dim

        all_sequences = []
        writer = NextInputBlockWriter(embeddings_output_path, num_features)
        try:
            for userid, user_df in tqdm(fused_df.groupby('userid'), desc="Processing users (streaming)"):
                user_df = user_df.reset_index(drop=True)
                # F1 (perf review 2026-11-01): float32 block, no <U32 text round trip
                # (exact for finite values); a user with a non-finite value takes the
                # legacy row path below, unchanged.
                mat, cats, uids, sequences = convert_user_checkins_to_block(
                    user_df, fused_cols, window_size, total_dim
                )
                if mat is not None and np.isfinite(mat).all():
                    writer.add_rows(mat, cats, uids)
                else:
                    results, sequences = convert_user_checkins_to_sequences(
                        user_df, fused_cols, window_size, total_dim
                    )
                    for row in results:
                        # float32 <- the row's own dtype (<U32 or float64): the same
                        # conversion the legacy arr[:, :F].astype(float32) applies.
                        writer.add_row(
                            np.asarray(row[:num_features]).astype(np.float32),
                            row[num_features], row[num_features + 1],
                        )
                    del results
                all_sequences.extend(sequences)
                del mat
        except BaseException:
            if writer._writer is not None:
                writer._writer.close()
            Path(embeddings_output_path).unlink(missing_ok=True)
            raise
        n = writer.close()

        seq_cols = [f'poi_{i}' for i in range(window_size)] + ['target_poi', 'userid']
        sequences_df = pd.DataFrame(all_sequences, columns=seq_cols)
        save_parquet(sequences_df, sequences_output_path)
        print(f"Sequences saved: {len(sequences_df)} sequences → {sequences_output_path}")
        print(f"✓ Next-POI input saved (check-in level, streaming, {n} rows): {embeddings_output_path}")
