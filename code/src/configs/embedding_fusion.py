"""
Multi-Embedding Fusion Configuration

This module provides configuration classes for fusing multiple embedding sources
into combined feature vectors for MTLnet training.

Key concepts:
- EmbeddingLevel: POI-level (one per POI) vs check-in-level (one per visit)
- EmbeddingSpec: Specification for a single embedding source
- FusionConfig: Defines which embeddings to combine for each task
- FUSION_PRESETS: Pre-configured fusion patterns
"""

import re
from enum import Enum
import dataclasses
from dataclasses import dataclass
from typing import List, Optional, Union

from configs.paths import EmbeddingEngine


class EmbeddingLevel(Enum):
    """
    Embedding granularity level.

    POI: One embedding per unique POI (same POI = same embedding across all visits)
          Examples: DGI, HGI, Space2Vec, Sphere2Vec, POI2HGI

    CHECKIN: One embedding per check-in event (same POI at different times = different embeddings)
             Examples: Time2Vec, Check2HGI
    """
    POI = "poi"
    CHECKIN = "checkin"


@dataclass
class EmbeddingSpec:
    """
    Specification for a single embedding source.

    Attributes:
        engine: Embedding engine type (DGI, HGI, Time2Vec, etc.)
        level: Granularity level (POI or CHECKIN)
        dimension: Embedding dimensionality (typically 64)

    Raises:
        AssertionError: If engine type doesn't match expected level
    """
    engine: EmbeddingEngine
    level: EmbeddingLevel
    dimension: int

    def __post_init__(self):
        """Validate that engine type matches embedding level."""
        # Check-in level engines
        if self.engine in [EmbeddingEngine.CHECK2HGI, EmbeddingEngine.TIME2VEC, EmbeddingEngine.TIMECODE]:
            assert self.level == EmbeddingLevel.CHECKIN, \
                f"{self.engine.value} must use EmbeddingLevel.CHECKIN"

        # POI-level engines
        elif self.engine in [
            EmbeddingEngine.HGI,
            EmbeddingEngine.DGI,
            EmbeddingEngine.SPACE2VEC,
            EmbeddingEngine.SPHERE2VEC,
            EmbeddingEngine.SIREN,
            EmbeddingEngine.LOCCODE,
            EmbeddingEngine.CTX,
            EmbeddingEngine.HGI_REGION,
            EmbeddingEngine.POI2HGI,
            EmbeddingEngine.HMRM
        ]:
            assert self.level == EmbeddingLevel.POI, \
                f"{self.engine.value} must use EmbeddingLevel.POI"

        # Unknown engine - allow but warn
        else:
            import logging
            logging.getLogger(__name__).warning("Unknown engine %s, validation skipped", self.engine.value)

    def __repr__(self) -> str:
        return f"EmbeddingSpec({self.engine.value}, {self.level.value}, {self.dimension}D)"


# Per-POI reductions of a check-in-level embedding for the (static) category task.
# Only consulted when a FusionConfig declares ``time_pooling``; see FusionConfig.
TIME_POOLING_MODES = ("mean", "first")

# Canonical static-task labelling rules (FusionConfig.static_label); see FusionConfig.
STATIC_LABEL_MODES = ("mode",)

# JISA corrections (2026-10-15), OPT-IN; see FusionConfig.block_rescale / FusionConfig.time_static.
BLOCK_RESCALE_MODES = ("rms",)
BLOCK_RESCALE_TARGETS = ("match_first",)  # or a positive float
TIME_STATIC_MODES = ("hist",)
TIME_STATIC_HIST_DIM = 64  # 24 hour bins + 7 weekday bins + 32 hour-of-week bins + log1p(visits)


@dataclass
class FusionConfig:
    """
    Configuration for multi-embedding fusion.

    Defines which embeddings to combine for category and next-POI tasks.

    Attributes:
        category_embeddings: List of embeddings for category task (must be POI-level,
            unless ``time_pooling`` is declared — see below)
        next_embeddings: List of embeddings for next-POI task (can mix POI and check-in level)
        time_pooling: OPT-IN, default ``None``. When ``None`` (every pre-existing preset) the
            category task accepts POI-level embeddings only, exactly as before. When set, the
            category task may also list CHECK-IN-level embeddings (e.g. Time2Vec), which the
            generator reduces to one vector per POI before the POI-level merge:
              - ``"mean"``  — mean of the vectors of all of that POI's visits (the JISA decision
                of record, 2026-10-10, for the CoUrb 2026 ST-MTLNet layout);
              - ``"first"`` — the vector of the first row per ``placeid`` in the stored order of the
                check-in-level table (``drop_duplicates("placeid", keep="first")``); kept only to
                mirror the CoUrb workshop ETL's reduction (``create_inputs_hgi.py:437`` in the
                original code, see docs/studies/jisa_extension/METHOD_DESCRIPTION_AUDIT.md M6).
                Which visit that kept depended on the row order of the workshop's table; here it
                is the stored row order of ``output/time2vec/<state>/embeddings.parquet``.
                Off by default.
            Pooling is transductive: it uses every visit in the state's corpus (all users, all
            folds), like every encoder trained here; it reads no labels.
        output_subdir: OPT-IN, default ``None`` = today's layout
            ``output/fusion/<state>/input/`` (byte-identical). When set (the CoUrb presets set it to
            their own name) the fusion pipe writes to ``output/fusion/<output_subdir>/<state>/input/``
            plus a ``manifest.json``, so presets never overwrite each other. A single path
            component (``[A-Za-z0-9_.-]+``).
        positional_next: OPT-IN, default ``False``. When ``True`` the next task is built by the
            check-in-level (position-based) path even if every next source is POI-level, so each
            window's ``next_category`` is the category of that exact target check-in — the same
            label vector as the arms that carry Time2Vec. With ``False`` an all-POI-level preset
            keeps the dictionary path, whose target label is the POI's first-occurrence category
            (differs only for POIs with more than one category, e.g. Istanbul).
        static_label: OPT-IN, default ``None`` = today's static task (rows and ``category`` from
            the first category source). ``"mode"`` (all CoUrb presets): the label of each place
            is the MODE of its visit categories in the state's check-in file (after the same
            ``(userid, placeid, timestamp)`` dedup as the next task); ties go to the tied
            category whose first visit is earliest, then to the lexicographically smallest
            name. Rows are the places present in EVERY category source of the preset and in
            that label map, sorted by placeid. Every arm whose sources cover the same places
            therefore scores the same rows with the same labels; the manifest records how many
            places each source lacked and how many labels changed vs each source table.
        exact_source_dims: OPT-IN, default ``False`` (no check, as before). When ``True`` (the
            single-source CoUrb presets) every source table must carry EXACTLY ``dimension``
            digit-named vector columns (``'0'..'D-1'``, the same inference the single-engine
            builder uses); otherwise the generator raises. Without it a 192-D table read by a
            64-D spec would silently contribute its first 64 columns, so this is what makes the
            OUTPUT_DIR-based root resolution of ``courb_dgi`` vs ``courb_dgi192`` self-checking.
        block_rescale: OPT-IN, default ``None`` (raw concatenation, as before). ``"rms"`` (JISA
            correction 2, the ``*_rms`` presets): every source block is multiplied by ONE scalar
            before concatenation, ``scale_b = target / RMS_b``, where ``RMS_b = sqrt(mean of x^2)``
            over every element of block ``b`` in the state's POI-level STATIC table (the category
            task's rows after ``static_label`` / pooling, i.e. exactly the rows written to
            ``category.parquet``; equivalently the root-mean-square of the per-row RMS). The same
            scalars are applied to the static table AND to every check-in row of the sequential
            windows, so a place's HGI/location block is the same vector in both tasks. For a
            check-in-level block (Time2Vec / timecode) the RMS is that of its per-POI pooled
            vectors (the static block); pooling shrinks vectors, so in the windows that block ends
            with an RMS >= target (recorded). The table holds no labels, so the scalars carry no
            fold information (they are transductive over the state's places, like the encoders).
            The scalars are written to the fusion manifest and to ``block_scales.json`` next to
            the outputs. Not a per-dimension z-score: the shape inside each block is untouched.
        block_rescale_target: the target RMS for ``block_rescale="rms"``: a positive float
            (default ``1.0``: every element has unit RMS, a 64-D block has row norm ~8), or
            ``"match_first"`` (target = the first block's own RMS; the first block keeps scale 1.0
            exactly). Ignored when ``block_rescale`` is ``None``.
        time_static: OPT-IN, default ``None`` (a check-in-level category source is reduced by
            ``time_pooling``). ``"hist"`` (the ``*_tcode_hist`` presets): the static time block is
            instead a 64-D visit-time profile per place, computed from the check-in file (local
            time; ``(userid, placeid, datetime)``-deduplicated like the next task): a 24-bin
            hour-of-day histogram ⊕ a 7-bin weekday histogram ⊕ a 32-bin hour-of-week histogram
            (bin = floor(how * 32 / 168), 5-6 hours each) ⊕ log1p(visits); each histogram is a
            distribution shrunk toward the state-wide profile with pseudo-count 5
            (``(c + 5 p_state) / (n + 5)``). Reads no label. The sequential windows keep the
            per-check-in source vector. Requires the check-in-level category source(s) to be 64-D
            and excludes ``block_rescale`` (their static and sequential time blocks are different
            features, so one scalar could not serve both).

    Raises:
        AssertionError: If category task uses check-in-level embeddings without ``time_pooling``,
            if ``time_pooling`` is not one of ``TIME_POOLING_MODES``, or if a pooled preset's
            first category embedding is not POI-level (it supplies ``placeid`` + ``category``).
    """
    category_embeddings: List[EmbeddingSpec]
    next_embeddings: List[EmbeddingSpec]
    time_pooling: Optional[str] = None
    output_subdir: Optional[str] = None
    positional_next: bool = False
    static_label: Optional[str] = None
    exact_source_dims: bool = False
    block_rescale: Optional[str] = None
    block_rescale_target: Union[float, str] = 1.0
    time_static: Optional[str] = None

    def __post_init__(self):
        """Validate that category task only uses POI-level embeddings (unless pooling is declared)."""
        if self.has_ctx():  # OPT-IN (JISA ctx block); see the CTX_PRESETS block below
            cat = [s for s in self.category_embeddings if s.engine == EmbeddingEngine.CTX]
            nxt = [s for s in self.next_embeddings if s.engine == EmbeddingEngine.CTX]
            assert len(cat) == 1 and len(nxt) == 1 and cat[0] == nxt[0], (
                "the ctx block must be ONE source of BOTH tasks, with the same spec "
                f"(both MTL tasks read the same fused table); got category {cat}, next {nxt}")
            assert self.category_embeddings[0].engine != EmbeddingEngine.CTX, (
                "the ctx block carries no category: it cannot be the first category source")
            assert self.static_label is not None, (
                "a ctx preset needs static_label (the ctx block has no labels; the static rows and "
                "labels come from the check-ins)")
        assert self.block_rescale is None or self.block_rescale in BLOCK_RESCALE_MODES, (
            f"block_rescale must be one of {BLOCK_RESCALE_MODES} or None, got {self.block_rescale!r}"
        )
        if self.block_rescale is not None:
            t = self.block_rescale_target
            assert t in BLOCK_RESCALE_TARGETS or (
                isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0
            ), f"block_rescale_target must be a positive float or one of {BLOCK_RESCALE_TARGETS}, got {t!r}"
            nxt_engines = {s.engine for s in self.next_embeddings}
            assert nxt_engines <= {s.engine for s in self.category_embeddings}, (
                "block_rescale computes the scalars on the static table: every next source must "
                "also be a category source"
            )
        if self.time_static is not None:
            assert self.time_static in TIME_STATIC_MODES, (
                f"time_static must be one of {TIME_STATIC_MODES} or None, got {self.time_static!r}"
            )
            ck = [s for s in self.category_embeddings if s.level == EmbeddingLevel.CHECKIN]
            assert ck and all(s.dimension == TIME_STATIC_HIST_DIM for s in ck), (
                f"time_static='hist' needs {TIME_STATIC_HIST_DIM}-D check-in-level category source(s)"
            )
            assert self.category_embeddings[0].level == EmbeddingLevel.POI, (
                "With time_static, the first category embedding must be POI-level"
            )
            assert self.block_rescale is None, "time_static and block_rescale are mutually exclusive"
            if self.time_pooling is None:
                return
        assert self.static_label is None or self.static_label in STATIC_LABEL_MODES, (
            f"static_label must be one of {STATIC_LABEL_MODES} or None, got {self.static_label!r}"
        )
        if self.output_subdir is not None:
            assert re.fullmatch(r"[A-Za-z0-9_.-]+", self.output_subdir) and \
                self.output_subdir not in (".", ".."), \
                f"output_subdir must be a single path component, got {self.output_subdir!r}"
        if self.time_pooling is None:
            for spec in self.category_embeddings:
                assert spec.level == EmbeddingLevel.POI, \
                    f"Category task requires POI-level embeddings, got {spec}"
            return
        assert self.time_pooling in TIME_POOLING_MODES, (
            f"time_pooling must be one of {TIME_POOLING_MODES} or None, got {self.time_pooling!r}"
        )
        assert self.category_embeddings and self.category_embeddings[0].level == EmbeddingLevel.POI, (
            "With time_pooling, the first category embedding must be POI-level "
            f"(it provides placeid + category); got {self.category_embeddings[:1]}"
        )

    def has_ctx(self) -> bool:
        """True when the preset carries the JISA ctx block (EmbeddingEngine.CTX; opt-in)."""
        return any(s.engine == EmbeddingEngine.CTX
                   for s in [*self.category_embeddings, *self.next_embeddings])

    def ctx_dim(self) -> Optional[int]:
        """The ctx block's declared width (None without one)."""
        return next((s.dimension for s in self.category_embeddings if s.engine == EmbeddingEngine.CTX), None)

    def category_has_checkin_level(self) -> bool:
        """True when the category task lists a check-in-level source (only possible with pooling)."""
        return any(spec.level == EmbeddingLevel.CHECKIN for spec in self.category_embeddings)

    def get_category_dim(self) -> int:
        """Get total dimension for category task (sum of all sources)."""
        return sum(spec.dimension for spec in self.category_embeddings)

    def get_next_dim(self) -> int:
        """Get total dimension for next-POI task (sum of all sources)."""
        return sum(spec.dimension for spec in self.next_embeddings)

    def get_category_engines(self) -> List[str]:
        """Get list of engine names for category task."""
        return [spec.engine.value for spec in self.category_embeddings]

    def get_next_engines(self) -> List[str]:
        """Get list of engine names for next-POI task."""
        return [spec.engine.value for spec in self.next_embeddings]

    def __repr__(self) -> str:
        cat_str = " + ".join([f"{s.engine.value}({s.dimension})" for s in self.category_embeddings])
        next_str = " + ".join([f"{s.engine.value}({s.dimension})" for s in self.next_embeddings])
        pool_str = "" if self.time_pooling is None else f"  time_pooling: {self.time_pooling}\n"
        if self.output_subdir is not None:
            pool_str += f"  output_subdir: {self.output_subdir}\n"
        if self.static_label is not None:
            pool_str += f"  static_label: {self.static_label}\n"
        if self.exact_source_dims:
            pool_str += "  exact_source_dims: True\n"
        if self.block_rescale is not None:
            pool_str += f"  block_rescale: {self.block_rescale} (target {self.block_rescale_target})\n"
        if self.time_static is not None:
            pool_str += f"  time_static: {self.time_static}\n"
        return (
            f"FusionConfig(\n"
            f"  category: {cat_str} = {self.get_category_dim()}D\n"
            f"  next:     {next_str} = {self.get_next_dim()}D\n"
            f"{pool_str}"
            f")"
        )


# ============================================================================
# Preset Configurations
# ============================================================================

FUSION_PRESETS = {
    "space_hgi_time": FusionConfig(
        category_embeddings=[
            EmbeddingSpec(EmbeddingEngine.HGI, EmbeddingLevel.POI, 64),
            EmbeddingSpec(EmbeddingEngine.SPHERE2VEC, EmbeddingLevel.POI, 64),
        ],
        next_embeddings=[
            EmbeddingSpec(EmbeddingEngine.HGI, EmbeddingLevel.POI, 64),
            EmbeddingSpec(EmbeddingEngine.TIME2VEC, EmbeddingLevel.CHECKIN, 64),
        ],
    ),

    "hgi_time": FusionConfig(
        category_embeddings=[
            EmbeddingSpec(EmbeddingEngine.HGI, EmbeddingLevel.POI, 64),
            EmbeddingSpec(EmbeddingEngine.SPHERE2VEC, EmbeddingLevel.POI, 64),
        ],
        next_embeddings=[
            EmbeddingSpec(EmbeddingEngine.HGI, EmbeddingLevel.POI, 64),
            EmbeddingSpec(EmbeddingEngine.TIME2VEC, EmbeddingLevel.CHECKIN, 64),
        ],
    ),

    "space_time": FusionConfig(
        category_embeddings=[
            EmbeddingSpec(EmbeddingEngine.SPHERE2VEC, EmbeddingLevel.POI, 64),
        ],
        next_embeddings=[
            EmbeddingSpec(EmbeddingEngine.SPHERE2VEC, EmbeddingLevel.POI, 64),
            EmbeddingSpec(EmbeddingEngine.TIME2VEC, EmbeddingLevel.CHECKIN, 64),
        ],
    ),
}


# ----------------------------------------------------------------------------
# CoUrb 2026 (ST-MTLNet) input layout and its E1 ablation arms — JISA extension, OPT-IN.
# docs/studies/jisa_extension/PLAN.md §2. Each preset feeds BOTH tasks the same sources:
#   A4  courb_hgi_<loc>_time = [HGI || loc || time]  192-D  (= ST-MTLNet)
#   A2  courb_hgi_<loc>      = [HGI || loc]          128-D
#   A3  courb_hgi_time       = [HGI || time]         128-D
#   A5  courb_<loc>_time     = [loc || time]         128-D  (no HGI: the loc table supplies
#                                                            placeid + category for the static task)
# with loc in {sphere: Sphere2Vec, siren: SIREN, space: Space2Vec}. The single-engine arms A1 (HGI),
# B0 (DGI 64) and B0w (DGI 192) also have single-source presets (COURB_SINGLE_PRESETS, below), so
# that they share the next-task labels of the fusion arms; see the block above COURB_SINGLE_PRESETS.
#   - category (one row per POI): "time" is the per-POI MEAN of the Time2Vec vectors of that POI's
#     visits (time_pooling="mean", decision of record 2026-10-10); time_pooling="first"
#     (dataclasses.replace / the fusion pipe's per-state override) reproduces the workshop ETL's
#     drop_duplicates("placeid") reduction.
#   - next (window of 9 visits): per visit [place sources || Time2Vec(check-in)], built by the
#     check-in-level path (stride 9, min 5 visits, zero padding) for every arm — positional_next=True
#     makes the all-POI-level A2 arm use it too, so every arm shares one next-label vector.
#   - output_subdir = the preset name: output/fusion/<preset>/<state>/input/ + manifest.json.
#   - static_label="mode": static-task label = mode of the place's visit categories in the
#     check-in file (tie -> earliest-first-visit category); rows = places in every source. The
#     same rows and labels for every arm whose sources cover the same places (A2/A3/A4/A5).
# None of these is ever the default; the FUSION_PRESETS entries above are untouched.
# ----------------------------------------------------------------------------

_LOC_ENGINES = {
    "sphere": EmbeddingEngine.SPHERE2VEC,
    "siren": EmbeddingEngine.SIREN,
    "space": EmbeddingEngine.SPACE2VEC,
}


# Check-in-level time engines a CoUrb-layout preset may carry (TIMECODE: JISA correction 3).
_CHECKIN_TIME_ENGINES = (EmbeddingEngine.TIME2VEC, EmbeddingEngine.TIMECODE)


def _courb_preset(name: str, engines: List[EmbeddingEngine]) -> FusionConfig:
    def _sources():
        return [
            EmbeddingSpec(e, EmbeddingLevel.CHECKIN if e in _CHECKIN_TIME_ENGINES else EmbeddingLevel.POI, 64)
            for e in engines
        ]
    has_time = any(e in _CHECKIN_TIME_ENGINES for e in engines)
    return FusionConfig(
        category_embeddings=_sources(),
        next_embeddings=_sources(),
        time_pooling="mean" if has_time else None,
        output_subdir=name,
        positional_next=True,
        static_label="mode",
    )


def _courb_presets() -> dict:
    H, T = EmbeddingEngine.HGI, EmbeddingEngine.TIME2VEC
    arms = {}
    for tag, loc in _LOC_ENGINES.items():
        arms[f"courb_hgi_{tag}_time"] = [H, loc, T]   # A4
        arms[f"courb_hgi_{tag}"] = [H, loc]           # A2
        arms[f"courb_{tag}_time"] = [loc, T]          # A5
    arms["courb_hgi_time"] = [H, T]                   # A3
    # B4b (author 2026-11-02, via jisa): the A4 layout with the fold's DGI-nbr table in the HGI slot --
    # [DGI || loc || Time2Vec] 192-D; DGI read from $OUTPUT_DIR/dgi/<state> (a DGI-nbr root, per fold), like B0b.
    for tag in ("siren", "sphere"):
        arms[f"courb_dgi_{tag}_time"] = [EmbeddingEngine.DGI, _LOC_ENGINES[tag], T]   # B4b_<loc>
    out = {name: _courb_preset(name, engines) for name, engines in arms.items()}
    # B4b only: exact_source_dims, as B0b's courb_dgi -- DGI resolves by OUTPUT_DIR and a 192-D DGI root exists, so a
    # 192-D table must be refused instead of sliced to its first 64 columns (Fable round 11). Existing presets untouched.
    for tag in ("siren", "sphere"):
        out[f"courb_dgi_{tag}_time"] = dataclasses.replace(out[f"courb_dgi_{tag}_time"], exact_source_dims=True)
    return out


COURB_PRESETS = _courb_presets()
FUSION_PRESETS.update(COURB_PRESETS)


# ----------------------------------------------------------------------------
# Single-source CoUrb presets: A1 / B0 / B0w built by the FUSION builder (JISA, OPT-IN).
#
# Why: the single-engine builder (pipelines/create_inputs.pipe.py -> generate_next_input_from_poi)
# labels a next window with a POI-level lookup (the category of the place's FIRST row in the raw
# check-in file), while every fusion arm (positional_next=True) labels it with the TARGET
# CHECK-IN's own category. Where a place carries check-ins of several categories (Istanbul:
# 676 of 58,297 windows) the two label vectors differ, the label-stratified split differs, and
# the arms are no longer paired. Label of record (jisa, 2026-10-09): the check-in's own category.
# These presets rebuild the single-engine arms through the fusion builder so they share the
# fusion arms' next labels and static rows/labels, with the single-engine vectors unchanged
# (one source: no concatenation, no normalisation, columns '0'..'D-1' in the table's order).
#
#   A1  courb_hgi     = [HGI]   64-D   reads $OUTPUT_DIR/hgi/<state>/embeddings.parquet
#   B0  courb_dgi     = [DGI]   64-D   reads $OUTPUT_DIR/dgi/<state>/embeddings.parquet
#   B0w courb_dgi192  = [DGI]  192-D   reads $OUTPUT_DIR/dgi/<state>/embeddings.parquet
#
# Source/root resolution (explicit): every source is IoPaths.get_embedd(state, engine) =
# $OUTPUT_DIR/<engine>/<state>/embeddings.parquet, read at call time. DGI-192 is NOT a separate
# engine: it is the DGI engine under a different root. B0w is therefore built with OUTPUT_DIR
# pointing at the 192-D root (the campaign's output_jisa_q5_dgi192, whose dgi/<state> links to
# output_jisa/dgi192/dgi/<state>); its outputs then land under that same root, at
# $OUTPUT_DIR/fusion/courb_dgi192/<state>/input/. exact_source_dims=True makes the pairing of
# preset and root self-checking: courb_dgi192 refuses a 64-D table and courb_dgi refuses a
# 192-D one (it raises before writing anything). The manifest records the root (output_dir) and
# each source's path + sha256.
#
# Labels (the same rules as the other CoUrb presets):
#   - next.parquet: the check-in-level (positional) path. A window's next_category is the
#     category of its target check-in, i.e. row (start + 9) of the user's (userid, datetime)-
#     sorted, (userid, placeid, datetime)-deduplicated history. Tail windows (the user's last
#     window, whose target is the user's LAST check-in with the history shifted left) take the
#     category of the user's FIRST visit to that place (the convert_user_checkins_to_sequences
#     fallback). That equals the target check-in's own category unless the same user visited
#     that place earlier under another category.
#   - category.parquet (static_label="mode"): one row per place present in the source table AND
#     in the check-in file, sorted by placeid; label = the mode of the place's visit categories
#     (tie -> the category with the earliest first visit, then the lexicographically smallest).
#     The single-engine category.parquet is instead a verbatim copy of embeddings.parquet (its
#     rows, its order, the table's own category column).
# ----------------------------------------------------------------------------


def _courb_single_source_preset(name: str, engine: EmbeddingEngine, dim: int) -> FusionConfig:
    def _sources():
        return [EmbeddingSpec(engine, EmbeddingLevel.POI, dim)]
    return FusionConfig(
        category_embeddings=_sources(),
        next_embeddings=_sources(),
        time_pooling=None,
        output_subdir=name,
        positional_next=True,
        static_label="mode",
        exact_source_dims=True,
    )


COURB_SINGLE_PRESETS = {
    "courb_hgi": _courb_single_source_preset("courb_hgi", EmbeddingEngine.HGI, 64),          # A1
    "courb_dgi": _courb_single_source_preset("courb_dgi", EmbeddingEngine.DGI, 64),          # B0
    "courb_dgi192": _courb_single_source_preset("courb_dgi192", EmbeddingEngine.DGI, 192),   # B0w
}
FUSION_PRESETS.update(COURB_SINGLE_PRESETS)


# ----------------------------------------------------------------------------
# JISA declared corrections (2026-10-15, OPT-IN; docs/studies/jisa_extension/EMBEDDING_AUDIT.md).
# Kept in their own registry, NOT in FUSION_PRESETS, so the frozen preset enumeration (and anything
# iterating FUSION_PRESETS) is unchanged; get_preset() resolves both.
#
# Correction 2, per-block RMS rescaling (block_rescale="rms", target 1.0), each = its base preset
# with nothing else changed (same sources, labels, rows, exact_source_dims, pooling):
#   courb_hgi_siren_time_rms   [HGI || SIREN || Time2Vec]      192-D  (base courb_hgi_siren_time)
#   courb_hgi_sphere_time_rms  [HGI || Sphere2Vec || Time2Vec] 192-D  (base courb_hgi_sphere_time)
#   courb_hgi_rms              [HGI]                            64-D  (base courb_hgi; for IST)
# Correction 3, fixed periodic time code (EmbeddingEngine.TIMECODE in place of Time2Vec):
#   courb_hgi_siren_tcode       [HGI || SIREN || timecode]       192-D  static time = per-POI mean
#   courb_hgi_sphere_tcode      [HGI || Sphere2Vec || timecode]  192-D  static time = per-POI mean
#   courb_hgi_siren_tcode_hist  as courb_hgi_siren_tcode,  static time = visit-time histogram
#   courb_hgi_sphere_tcode_hist as courb_hgi_sphere_tcode, static time = visit-time histogram
#   (time_static="hist"; the sequential windows carry the per-check-in timecode either way.)
# Learned-vs-fixed location encoder (2026-10-18; EmbeddingEngine.LOCCODE = fixed multi-scale
# Fourier code of local km coordinates, POI level, SIREN's table layout, in place of SIREN):
#   courb_hgi_loccode_time      [HGI || loccode || Time2Vec]     192-D  (= courb_hgi_siren_time, loc swapped)
#   courb_hgi_loccode_tcode     [HGI || loccode || timecode]     192-D  (= courb_hgi_siren_tcode, loc swapped)
# Every preset writes to output/fusion/<preset>/<state>/input/ (+ manifest.json).
# ----------------------------------------------------------------------------


def _jisa_correction_presets() -> dict:
    import dataclasses
    H, TC = EmbeddingEngine.HGI, EmbeddingEngine.TIMECODE
    out = {}
    for base in ("courb_hgi_siren_time", "courb_hgi_sphere_time"):
        out[f"{base}_rms"] = dataclasses.replace(COURB_PRESETS[base], output_subdir=f"{base}_rms",
                                                 block_rescale="rms")
    out["courb_hgi_rms"] = dataclasses.replace(COURB_SINGLE_PRESETS["courb_hgi"], output_subdir="courb_hgi_rms",
                                               block_rescale="rms")
    for tag in ("siren", "sphere"):
        name = f"courb_hgi_{tag}_tcode"
        out[name] = _courb_preset(name, [H, _LOC_ENGINES[tag], TC])
        out[f"{name}_hist"] = dataclasses.replace(out[name], output_subdir=f"{name}_hist",
                                                  time_pooling=None, time_static="hist")
    LC = EmbeddingEngine.LOCCODE
    out["courb_hgi_loccode_time"] = _courb_preset("courb_hgi_loccode_time", [H, LC, EmbeddingEngine.TIME2VEC])
    out["courb_hgi_loccode_tcode"] = _courb_preset("courb_hgi_loccode_tcode", [H, LC, TC])
    return out


JISA_CORRECTION_PRESETS = _jisa_correction_presets()


# ----------------------------------------------------------------------------
# JISA context block as a FUSION SOURCE (2026-10-23, OPT-IN). Author rule: both MTL tasks read the
# SAME fused table, so the fold-aware per-place context block (scripts/jisa/ctx_build.py; before
# this, appended to the static task only through train.py --static-extra-dir) is a POI-level source
# of both tasks: each place's ctx row is joined by placeid into category.parquet AND into every
# visit of the next.parquet windows, after the base preset's blocks:
#
#   <base>_<block> = base preset + [CTX(D)] in both tasks, everything else as the base
#   (static_label="mode", positional_next, pooling, exact_source_dims, rows, labels, windows).
#
#   block (ctx_build.py OUT_NAMES)  D     bases (dim without -> with ctx at D=103)
#   ctx           T_all|cv5|visitor|spatial  103   courb_hgi_siren_time  192 -> 295
#   ctx64         cv5|visitor|spatial         64   courb_hgi_sphere_time 192 -> 295
#   ctx_temporal  T_all (label-free)          39   courb_hgi (IST)        64 -> 167
#                                                  courb_dgi (baseline)   64 -> 167
#                                                  courb_hgi_siren       128 -> 231 (ablation)
#                                                  courb_hgi_time        128 -> 231 (ablation)
#
# Source: $OUTPUT_DIR/ctx/<state>/ctx.parquet (IoPaths.CTX; read at call time) -- make
# $OUTPUT_DIR/ctx/<state> a symlink to the ctx root's block dir (<root>/ctx/<state>,
# <root>/ctx64/<state>, <root>/ctx_v2/<state>, ...). The width is READ FROM THE TABLE and must equal
# the preset's D (the fusion refuses otherwise), so `_ctx` refuses a 64-D table and `_ctx64` a
# 103-D one. Every place of the static rows and every check-in place of the windows must have a ctx
# row (refused with the count otherwise; never zero-filled). The fold-aware block depends on the
# split seed it was built for: one OUTPUT_DIR per (ctx root, split seed), since the outputs land in
# $OUTPUT_DIR/fusion/<preset>/<state>/input/. The next writer is the streaming one (forced: at
# 9 x 295 per row the legacy <U32 accumulation would need ~2 x 340 KB per window).
# Kept in JISA_CORRECTION_PRESETS (resolved by get_preset); FUSION_PRESETS is unchanged.
# ----------------------------------------------------------------------------

CTX_BLOCK_DIMS = {"ctx": 103, "ctx64": 64, "ctx_temporal": 39}
CTX_BASE_PRESETS = ("courb_hgi_siren_time", "courb_hgi_sphere_time", "courb_hgi", "courb_dgi",
                    "courb_hgi_siren", "courb_hgi_time")


def with_ctx_block(base: FusionConfig, name: str, dim: int) -> FusionConfig:
    """``base`` + the ctx block (``dim``-D) as the LAST source of both tasks, writing to ``name``."""
    import dataclasses
    spec = EmbeddingSpec(EmbeddingEngine.CTX, EmbeddingLevel.POI, dim)
    return dataclasses.replace(base, category_embeddings=[*base.category_embeddings, spec],
                               next_embeddings=[*base.next_embeddings, spec], output_subdir=name)


def _ctx_presets() -> dict:
    out = {}
    for base in CTX_BASE_PRESETS:
        cfg = FUSION_PRESETS[base]
        for block, dim in CTX_BLOCK_DIMS.items():
            out[f"{base}_{block}"] = with_ctx_block(cfg, f"{base}_{block}", dim)
    return out


CTX_PRESETS = _ctx_presets()
JISA_CORRECTION_PRESETS.update(CTX_PRESETS)


# ----------------------------------------------------------------------------
# JISA: the HGI's REGION output as a fusion source (2026-10-23, OPT-IN). Author design: one embedding
# model per arm, each task reads the model's natural output -- the next-REGION task reads the HGI's
# REGION vector of each visited place (EmbeddingEngine.HGI_REGION: the region of the place's region,
# table $OUTPUT_DIR/hgi/<state>/region_embeddings_by_place.parquet, written into the HGI build dir by
# scripts/jisa/hgi_region_table.py) instead of its POI vector; the category tasks are also evaluated
# on POI || region:
#
#   courb_hgir_<loc>_time   [HGI_REGION || loc || Time2Vec]          192-D  region-task input
#   courb_hgipr_<loc>_time  [HGI || HGI_REGION || loc || Time2Vec]   256-D  POI || region (category)
#   courb_hgir              [HGI_REGION]                              64-D  (IST; base courb_hgi)
#   courb_hgipr             [HGI || HGI_REGION]                      128-D  (IST)
#   courb_hgir_<loc>        [HGI_REGION || loc]                      128-D  region-task input of A2
#   courb_hgir_time         [HGI_REGION || Time2Vec]                 128-D  region-task input of A3
#
# The last two (2026-10-24) are the region-output twins of the ablation arms courb_hgi_<loc> (A2) and
# courb_hgi_time (A3), exactly as courb_hgir_<loc>_time is the twin of courb_hgi_<loc>_time (A4) and
# courb_hgir of courb_hgi (A1): the HGI block swapped for the region block, everything else the
# twin's (so the region slot has the arm's main-window width, 128). courb_hgir_loccode has no
# courb_hgi_loccode twin in the registry; it is the courb_hgi_loccode_time layout without Time2Vec.
#
# loc in {sphere, siren, space, loccode}. The courb_hgir_<loc>_time presets are courb_hgi_<loc>_time with
# the HGI block swapped for the region block (same width, 192); the courb_hgipr_* presets ADD the region
# block after the HGI block, so they are 256-D (IST 128-D), NOT the 192-D (64-D) of their base -- a
# category arm built on them has a wider input than the base arm.
#
# Pairing (what makes the region task's ``--region-input-dir`` usable): every preset here keeps the
# base preset's rules (static_label="mode", positional_next, time_pooling, output_subdir = the name)
# and the region table has exactly the HGI table's places, so the courb_hgir_* next.parquet has the
# SAME rows, (userid, window) order, next_category -- and, after scripts/jisa/add_next_region.py,
# next_region / last_region -- as the main preset's (tests/test_data/test_jisa_hgi_region.py). The
# region task's --region-input-dir points at $OUTPUT_DIR/fusion/courb_hgir_<loc>_time/<state>/input;
# the main preset (courb_hgi_<loc>_time or courb_hgipr_<loc>_time) supplies the category task.
# (A2 / A3 arms: courb_hgir_<loc> / courb_hgir_time, with courb_hgi_<loc> / courb_hgi_time as the main preset.)
# Kept in JISA_CORRECTION_PRESETS (resolved by get_preset); FUSION_PRESETS is unchanged.
# ----------------------------------------------------------------------------

HGI_REGION_LOC_TAGS = ("sphere", "siren", "space", "loccode")


def _hgi_region_presets() -> dict:
    import dataclasses
    H, HR, T = EmbeddingEngine.HGI, EmbeddingEngine.HGI_REGION, EmbeddingEngine.TIME2VEC
    locs = {**_LOC_ENGINES, "loccode": EmbeddingEngine.LOCCODE}
    out = {}
    for tag in HGI_REGION_LOC_TAGS:
        out[f"courb_hgir_{tag}_time"] = _courb_preset(f"courb_hgir_{tag}_time", [HR, locs[tag], T])
        out[f"courb_hgipr_{tag}_time"] = _courb_preset(f"courb_hgipr_{tag}_time", [H, HR, locs[tag], T])
        out[f"courb_hgir_{tag}"] = _courb_preset(f"courb_hgir_{tag}", [HR, locs[tag]])        # twin of A2
    out["courb_hgir_time"] = _courb_preset("courb_hgir_time", [HR, T])                      # twin of A3
    out["courb_hgir"] = _courb_single_source_preset("courb_hgir", HR, 64)
    two = [EmbeddingSpec(H, EmbeddingLevel.POI, 64), EmbeddingSpec(HR, EmbeddingLevel.POI, 64)]
    out["courb_hgipr"] = dataclasses.replace(COURB_SINGLE_PRESETS["courb_hgi"], output_subdir="courb_hgipr",
                                             category_embeddings=list(two), next_embeddings=list(two))
    return out


HGI_REGION_PRESETS = _hgi_region_presets()
JISA_CORRECTION_PRESETS.update(HGI_REGION_PRESETS)


def get_preset(name: str) -> FusionConfig:
    """
    Get a preset fusion configuration by name.

    Args:
        name: Preset name (e.g., 'space_hgi_time')

    Returns:
        FusionConfig instance

    Raises:
        KeyError: If preset name doesn't exist
    """
    if name in FUSION_PRESETS:
        return FUSION_PRESETS[name]
    if name in JISA_CORRECTION_PRESETS:  # opt-in JISA corrections (registry above)
        return JISA_CORRECTION_PRESETS[name]
    available = ", ".join([*FUSION_PRESETS.keys(), *JISA_CORRECTION_PRESETS.keys()])
    raise KeyError(f"Unknown preset '{name}'. Available: {available}")
