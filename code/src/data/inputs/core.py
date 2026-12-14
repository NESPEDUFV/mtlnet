"""
Pure logic functions for MTL input generation (no I/O).

This module contains stateless, testable functions extracted from create_input.py.
"""

import logging
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from configs.model import InputsConfig

logger = logging.getLogger(__name__)

# Constants
PADDING_VALUE = -1
MIN_SEQUENCE_LENGTH = 5
DEFAULT_BATCH_SIZE = 100000
MISSING_CATEGORY_VALUE = "None"

# Number of output rows held in RAM per parquet row-group during the streaming
# next-input build (see ``NextInputStreamWriter``). 200k rows × 578 float32 ≈
# ~0.46 GB/chunk — small relative to the box, large enough for good parquet
# compression. Overridable via env for tuning / tests.
NEXT_BUILD_CHUNK_ROWS = int(os.environ.get("MTL_NEXT_BUILD_CHUNK_ROWS", "200000"))

# Default head-room (GB) subtracted from psutil-available RAM before the build
# RAM estimate is compared. Overridable via MTL_RAM_HEADROOM_GB.
DEFAULT_RAM_HEADROOM_GB = float(os.environ.get("MTL_RAM_HEADROOM_GB", "16"))


def estimate_next_build_ram_gb(n_rows: int, num_features: int) -> float:
    """Estimate peak RAM (GB) of the *legacy* (non-streaming) next-input build.

    The legacy path holds, simultaneously, the per-row ``<U32`` accumulation list
    (``n_rows × (num_features + 2) × 128`` bytes) **and** the ``np.array(results)``
    copy of the same — i.e. ~2× the ``<U32`` payload. This estimator returns that
    worst-case so callers can warn before a large build.
    """
    u32_payload = n_rows * (num_features + 2) * 128  # bytes, one <U32 matrix
    return 2 * u32_payload / (1024 ** 3)


def available_ram_gb() -> Optional[float]:
    """Available system RAM in GB, or ``None`` if psutil is unavailable or the
    query fails. macOS psutil can intermittently raise on
    ``host_statistics(HOST_VM_INFO)`` under memory pressure ("array not large
    enough"); since this guard is advisory (the streaming writer bounds peak RAM
    regardless) a transient query failure must not crash the build — fall back to
    ``None``, which every caller already handles."""
    try:
        import psutil
        return psutil.virtual_memory().available / (1024 ** 3)
    except Exception:  # pragma: no cover - psutil missing OR transient syscall failure
        return None


def check_next_build_ram(
    n_rows: int,
    num_features: int,
    *,
    streaming: bool,
    headroom_gb: float = None,
) -> None:
    """Fail-loud / warn-loud CPU-RAM guard for the next-input build.

    With ``streaming=True`` (the chunked writer) peak RAM is O(chunk), so this
    only emits an informational WARN with the legacy-equivalent estimate — it
    never raises (the build is safe). With ``streaming=False`` (the legacy O(N)
    accumulation, used only by callers that still need the in-RAM list) it raises
    a clear ``MemoryError`` when the estimate would exceed available RAM, pointing
    at the chunked path, rather than letting the box OOM.
    """
    if headroom_gb is None:
        headroom_gb = DEFAULT_RAM_HEADROOM_GB
    est_gb = estimate_next_build_ram_gb(n_rows, num_features)
    avail = available_ram_gb()
    if streaming:
        # Streaming holds only ~chunk rows of float32 at once.
        chunk_gb = NEXT_BUILD_CHUNK_ROWS * num_features * 4 / (1024 ** 3)
        logger.info(
            "next-input streaming build: %d rows, legacy-equiv peak ~%.1f GB, "
            "streaming peak ~%.2f GB/chunk (chunk=%d rows)%s",
            n_rows, est_gb, chunk_gb, NEXT_BUILD_CHUNK_ROWS,
            "" if avail is None else f", avail={avail:.1f} GB",
        )
        if avail is not None and est_gb > (avail - headroom_gb):
            logger.warning(
                "next-input build would need ~%.1f GB in the LEGACY path "
                "(avail %.1f GB - headroom %.1f GB); using the streaming writer "
                "instead so peak stays ~%.2f GB/chunk.",
                est_gb, avail, headroom_gb, chunk_gb,
            )
        return
    # Non-streaming: this is the dangerous path.
    if avail is not None and est_gb > (avail - headroom_gb):
        raise MemoryError(
            f"next-input build needs ~{est_gb:.1f} GB peak RAM (n_rows={n_rows}, "
            f"num_features={num_features}) but only {avail:.1f} GB is available "
            f"(headroom {headroom_gb:.1f} GB). Use the streaming build path "
            f"(generate_next_input_from_checkins, which writes incrementally) or "
            f"a smaller config. Override headroom via MTL_RAM_HEADROOM_GB."
        )


class NextInputStreamWriter:
    """Incremental parquet writer for next-input rows (memory-bounded build).

    Accumulates rows in an in-RAM buffer and flushes a parquet **row-group**
    every ``chunk_rows`` rows, so peak RAM is O(chunk) instead of O(N). The
    produced file is byte-identical in *schema, column order, dtypes and row
    order* to the legacy ``save_next_input_dataframe`` single-shot write: each
    flushed chunk is materialised as the *same* pandas DataFrame the legacy path
    builds (float32 embedding matrix + object ``next_category`` + object
    ``userid``) and converted to Arrow via ``pyarrow.Table.from_pandas`` with the
    schema pinned from the first chunk.

    Usage::

        w = NextInputStreamWriter(out_path, num_features)
        for emb_f32, cat, uid in per_user_rows:   # emb_f32: (num_features,) float32
            w.add(emb_f32, cat, uid)
        w.close()
    """

    def __init__(self, output_path, num_features: int, chunk_rows: int = None):
        from pathlib import Path as _P

        self.output_path = _P(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.num_features = num_features
        self.cols = [str(i) for i in range(num_features)]
        self.chunk_rows = chunk_rows or NEXT_BUILD_CHUNK_ROWS
        self._buf_emb: List[np.ndarray] = []
        self._buf_cat: List = []
        self._buf_uid: List = []
        self._n_buf = 0
        self._writer = None  # pyarrow.parquet.ParquetWriter, lazily opened
        self._schema = None
        self._total = 0

    def add(self, emb_row: np.ndarray, cat, uid) -> None:
        self._buf_emb.append(emb_row)
        self._buf_cat.append(cat)
        self._buf_uid.append(uid)
        self._n_buf += 1
        if self._n_buf >= self.chunk_rows:
            self._flush()

    def _chunk_dataframe(self) -> pd.DataFrame:
        # Build EXACTLY the frame the legacy save_next_input_dataframe builds for
        # this slice: a contiguous float32 matrix + object metadata columns.
        mat = np.empty((self._n_buf, self.num_features), dtype=np.float32)
        for i, e in enumerate(self._buf_emb):
            mat[i] = e
        df = pd.DataFrame(mat, columns=self.cols)
        # ``.tolist()`` mirrors save_next_input_dataframe (object dtype columns).
        df["next_category"] = list(self._buf_cat)
        df["userid"] = list(self._buf_uid)
        return df

    def _flush(self) -> None:
        if self._n_buf == 0:
            return
        import pyarrow as pa
        import pyarrow.parquet as pq

        df = self._chunk_dataframe()
        table = pa.Table.from_pandas(df, preserve_index=False)
        if self._writer is None:
            self._schema = table.schema
            self._writer = pq.ParquetWriter(str(self.output_path), self._schema)
        else:
            # Pin every chunk to the first chunk's schema (object columns can
            # otherwise infer string vs large_string differently per chunk).
            table = table.cast(self._schema)
        self._writer.write_table(table)
        self._total += self._n_buf
        # Release the buffer for this chunk before the next one accumulates.
        self._buf_emb.clear()
        self._buf_cat.clear()
        self._buf_uid.clear()
        self._n_buf = 0

    def close(self) -> int:
        """Flush any remainder and finalise the file. Returns total rows written."""
        self._flush()
        if self._writer is not None:
            self._writer.close()
        else:
            # No rows at all: write an empty, correctly-typed parquet so the
            # output schema still matches the legacy empty-frame path.
            empty = pd.DataFrame(
                columns=self.cols + ["next_category", "userid"]
            )
            empty.to_parquet(self.output_path, index=False)
        return self._total


# ---------------------------------------------------------------------------
# Opt-in streaming build for the POI-level next input (MTL_NEXT_INPUT_STREAMING)
# ---------------------------------------------------------------------------
#
# The legacy POI-level path (``convert_sequences_to_poi_embeddings`` +
# ``save_next_input_dataframe``, and the two FUSION next builders) appends one
# ``np.concatenate([float32 window, [category, userid]])`` row per sequence. The
# string metadata promotes every row to ``<U32`` (128 bytes per element instead of
# 4), the whole list is held until the end, and ``np.array(results)`` then copies
# it once more: peak ~ 2 * N * (9*D + 2) * 128 bytes, i.e. 64x the float32 output.
# The path below builds each batch straight into a float32 matrix and writes it as
# one parquet row group, so peak RAM is O(batch). Default OFF: unset, the legacy
# code runs unchanged.

_STREAMING_ENV = "MTL_NEXT_INPUT_STREAMING"
_EMPTY_F32 = np.empty(0, dtype=np.float32)


def next_input_streaming_enabled(flag: Optional[bool] = None) -> bool:
    """Resolve the opt-in streaming switch: an explicit bool wins, else the
    ``MTL_NEXT_INPUT_STREAMING`` env var (``1/true/yes/on``), read at call time."""
    if flag is not None:
        return bool(flag)
    return os.environ.get(_STREAMING_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _legacy_meta(cat, uid) -> Tuple[object, object, bool]:
    """The ``(next_category, userid)`` values the legacy write stores for one row.

    Legacy: ``np.concatenate([float32_window, [cat, uid]])`` (dtype d1 = promotion
    of float32 with ``np.asarray([cat, uid])``), then ``np.array(results)`` promotes
    all rows to a common d2, then ``arr[:, F].tolist()``. Whenever any row carries a
    string, d2 is a unicode dtype, so a numeric row (e.g. NaN category + int userid)
    is rendered through numpy's float->str cast. We reproduce d1 exactly with a
    zero-length float32 head and assume a unicode d2; the caller tracks whether a
    unicode row was ever seen and refuses the all-numeric case. Returns
    ``(cat_value, uid_value, row_was_unicode)``.
    """
    m = np.concatenate([_EMPTY_F32, [cat, uid]])
    if m.dtype.kind == "U":
        a, b = m.tolist()
        return a, b, True
    a, b = m.astype("U32").tolist()
    return a, b, False


class NextInputBlockWriter:
    """Row-group parquet writer for the opt-in streaming next-input build.

    Each block is materialised as exactly the frame the legacy
    ``save_next_input_dataframe`` builds (contiguous float32 matrix with columns
    ``'0'..'F-1'`` + object ``next_category`` + object ``userid``), converted with
    ``pa.Table.from_pandas(preserve_index=False)`` (what ``DataFrame.to_parquet
    (index=False)`` does) and written as one row group with the writer's defaults
    (snappy, as ``to_parquet``). The schema is pinned from the first block. The
    file therefore reads back as the identical DataFrame; its bytes equal the
    legacy file's when the whole output is one block, and differ only in row-group
    layout otherwise. (The legacy float32 -> str -> float32 round trip is exact
    for every non-NaN float32; it collapses NaN sign/payload, which the parquet
    writer collapses anyway, so raw float32 is written here.)

    Two feeding modes, which may not be interleaved out of order:
    ``write_block(mat, cats, uids)`` for a ready (n, F) float32 block, and
    ``add_row(emb_f32, cat, uid)`` which fills a preallocated (chunk, F) buffer.
    """

    def __init__(self, output_path, num_features: int, chunk_rows: int = None):
        from pathlib import Path as _P

        self.output_path = _P(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.num_features = num_features
        self.cols = [str(i) for i in range(num_features)]
        self.chunk_rows = chunk_rows or NEXT_BUILD_CHUNK_ROWS
        self._writer = None
        self._schema = None
        self._total = 0
        self._saw_unicode = False
        self._saw_numeric = False
        self._buf = None  # (chunk_rows, F) float32, allocated on first add_row
        self._buf_cat: List = []
        self._buf_uid: List = []

    # -- metadata -----------------------------------------------------------
    def _meta(self, cats, uids):
        out_c, out_u = [], []
        for c, u in zip(cats, uids):
            a, b, uni = _legacy_meta(c, u)
            if uni:
                self._saw_unicode = True
            else:
                self._saw_numeric = True
            out_c.append(a)
            out_u.append(b)
        return out_c, out_u

    # -- block mode ---------------------------------------------------------
    def write_block(self, mat: np.ndarray, cats, uids) -> None:
        """Write one (n, F) float32 block plus its raw (cat, uid) per row."""
        self._flush_rows()
        cats, uids = self._meta(cats, uids)
        self._write(mat, cats, uids)

    def _write(self, mat: np.ndarray, cats: List, uids: List) -> None:
        n = mat.shape[0]
        if n == 0:
            return
        import pyarrow as pa
        import pyarrow.parquet as pq

        assert mat.dtype == np.float32 and mat.shape[1] == self.num_features
        df = pd.DataFrame(mat, columns=self.cols)
        df["next_category"] = cats
        df["userid"] = uids
        table = pa.Table.from_pandas(df, preserve_index=False)
        del df
        if self._writer is None:
            self._schema = table.schema
            self._writer = pq.ParquetWriter(str(self.output_path), self._schema)
        else:
            table = table.cast(self._schema)
        self._writer.write_table(table)
        self._total += n

    # -- row mode -----------------------------------------------------------
    def add_row(self, emb_row: np.ndarray, cat, uid) -> None:
        if self._buf is None:
            self._buf = np.empty((self.chunk_rows, self.num_features), dtype=np.float32)
        i = len(self._buf_cat)
        self._buf[i] = emb_row
        c, u = self._meta([cat], [uid])
        self._buf_cat.append(c[0])
        self._buf_uid.append(u[0])
        if i + 1 >= self.chunk_rows:
            self._flush_rows()

    def add_rows(self, mat: np.ndarray, cats, uids) -> None:
        """Exactly ``for r in range(n): add_row(mat[r], cats[r], uids[r])``: same buffer,
        same per-row metadata, same flush points (so the same row groups), copied by
        slice instead of row by row. ``mat`` is an (n, F) float32 block."""
        n = mat.shape[0]
        if n == 0:
            return
        if self._buf is None:
            self._buf = np.empty((self.chunk_rows, self.num_features), dtype=np.float32)
        j = 0
        while j < n:
            i = len(self._buf_cat)
            take = min(n - j, self.chunk_rows - i)
            self._buf[i:i + take] = mat[j:j + take]
            c, u = self._meta(cats[j:j + take], uids[j:j + take])
            self._buf_cat.extend(c)
            self._buf_uid.extend(u)
            j += take
            if i + take >= self.chunk_rows:
                self._flush_rows()

    def _flush_rows(self) -> None:
        n = len(self._buf_cat)
        if n == 0:
            return
        self._write(self._buf[:n], self._buf_cat, self._buf_uid)
        self._buf_cat, self._buf_uid = [], []

    def close(self) -> int:
        """Finalise the file; returns rows written. An all-numeric metadata output
        (no string category/userid anywhere) is refused — the legacy path would
        have stored floats there — and the partial file is removed."""
        self._flush_rows()
        self._buf = None
        if self._writer is not None:
            self._writer.close()
        else:
            # No rows: the legacy empty frame (every column object dtype).
            pd.DataFrame(columns=self.cols + ["next_category", "userid"]).to_parquet(
                self.output_path, index=False
            )
        if self._total and not self._saw_unicode:
            self.output_path.unlink(missing_ok=True)
            raise RuntimeError(
                "streaming next-input build: no row has a string category/userid, so the "
                "legacy write would store them as floats; this case is not reproduced. "
                f"Re-run with {_STREAMING_ENV}=0."
            )
        return self._total


def stream_poi_sequences_to_parquet(
    sequences_df: pd.DataFrame,
    embedding_lookup: Dict[int, np.ndarray],
    category_lookup: Dict[int, str],
    window_size: int,
    embedding_dim: int,
    output_path,
    batch_size: int = None,
    show_progress: bool = True,
) -> int:
    """Streaming equivalent of ``convert_sequences_to_poi_embeddings`` followed by
    the legacy single-shot write (``save_next_input_dataframe`` / the FUSION POI
    branch). Same rows, same order, same values; one row group per batch.

    Per batch: the rows are read as ``batch.values`` (what ``iterrows`` iterates),
    history ids as ``values[:, :W].astype(int)``, the target as ``int(values[:, W])``
    and the user as ``row['userid']``; each id is resolved with the same
    ``embedding_lookup.get(id, lookup[PADDING_VALUE])`` dict semantics, but
    gathered from one stacked float32 table into a buffer preallocated once.
    Returns the number of rows written.
    """
    if batch_size is None:
        batch_size = DEFAULT_BATCH_SIZE
    num_features = window_size * embedding_dim

    keys = list(embedding_lookup.keys())
    table = np.empty((len(keys), embedding_dim), dtype=np.float32)
    for i, k in enumerate(keys):
        table[i] = embedding_lookup[k]
    key_to_row = {k: i for i, k in enumerate(keys)}
    pad_row = key_to_row[PADDING_VALUE]
    uid_pos = sequences_df.columns.get_loc("userid")

    n_total = len(sequences_df)
    gather = np.empty((min(batch_size, max(n_total, 1)) * window_size, embedding_dim),
                      dtype=np.float32)
    writer = NextInputBlockWriter(output_path, num_features)

    iterator = range(0, n_total, batch_size)
    if show_progress:
        from tqdm import tqdm
        iterator = tqdm(iterator, desc="Processing batches (streaming)")

    try:
        for start_idx in iterator:
            vals = sequences_df.iloc[start_idx : start_idx + batch_size].values
            n = vals.shape[0]
            hist = vals[:, :window_size].astype(int).ravel().tolist()
            rows = np.fromiter(
                (key_to_row.get(p, pad_row) for p in hist), dtype=np.intp, count=len(hist)
            )
            out = gather[: n * window_size]
            # mode='clip': every index comes from key_to_row; 'raise' would buffer `out`.
            np.take(table, rows, axis=0, out=out, mode="clip")
            cats = [category_lookup.get(int(t), MISSING_CATEGORY_VALUE)
                    for t in vals[:, window_size]]
            uids = list(vals[:, uid_pos])
            writer.write_block(out.reshape(n, num_features), cats, uids)
            del vals, rows, out
    except BaseException:
        if writer._writer is not None:
            writer._writer.close()
        writer.output_path.unlink(missing_ok=True)
        raise
    return writer.close()


def generate_sequences(
    places_visited: List[int],
    window_size: int = InputsConfig.SLIDE_WINDOW,
    pad_value: int = PADDING_VALUE,
    stride: int = None,
    return_start_indices: bool = False,
    min_sequence_length: int = MIN_SEQUENCE_LENGTH,
    emit_tail: bool = True,
):
    """
    Generate sequences of fixed length for next-POI prediction.

    Each sequence contains:
    - First (window_size) positions: historical visits (padded if needed)
    - Final position: target POI to predict

    Args:
        places_visited: List of place IDs in chronological order
        window_size: Number of historical visits per sequence (default: SLIDE_WINDOW)
        pad_value: Value for padding short sequences (default: -1)
        stride: Step between sequence starts (default: window_size, i.e. non-overlapping)
        return_start_indices: If True, return List[Tuple[int, List[int]]] where each
            tuple is (start_idx, sequence). Needed for position-based embedding lookup
            in check-in-level conversion.
        min_sequence_length: Minimum number of check-ins a user must have for any
            sequence to be emitted; users with fewer are dropped (returns []).
            Default == the module constant MIN_SEQUENCE_LENGTH (5) so existing
            callers are byte-identical to the pre-parameterization behaviour.
        emit_tail: If True (default), emit the out-of-bounds "tail" windows where
            the sliding window walks off the end of the user's history and the
            last real visit is demoted to the target (history shifted). This is
            required at the non-overlapping default (stride=9) — it is how each
            user's FINAL window/last-POI target is produced. If False (the M1
            gate, used only at stride=1), these tail windows are skipped: at
            stride=1 each user emits ~window_size of them, all targeting the SAME
            last POI on near-all-padding histories, which over-weights the
            last-POI target and injects trivial low-context samples (a label-
            distribution skew, not a leak). Default True ⇒ byte-identical.

    Returns:
        If return_start_indices is False:
            List of sequences, each of length (window_size + 1).
        If return_start_indices is True:
            List of (start_idx, sequence) tuples.
        Empty list if insufficient data.
    """
    if not places_visited or len(places_visited) < min_sequence_length:
        return []

    sequences = []
    step = stride if stride is not None else window_size
    total_visits = len(places_visited)

    for start_idx in range(0, total_visits, step):
        # Extract history window (always window_size items, regardless of stride)
        history = places_visited[start_idx : start_idx + window_size]

        # Pad if history is shorter than window_size
        if len(history) < window_size:
            history = history + [pad_value] * (window_size - len(history))

        # Determine target POI (immediately after the history window)
        target_idx = start_idx + window_size
        if target_idx < total_visits:
            target_poi = places_visited[target_idx]
        elif not emit_tail:
            # M1 gate: skip the OOB tail window (no genuine next visit exists
            # past the history). Used at stride=1 to avoid the last-POI-target
            # skew. At the default emit_tail=True this branch is never taken.
            continue
        else:
            # Use last real visit as target, shift history
            for j in range(len(history) - 1, -1, -1):
                if history[j] != pad_value:
                    target_poi = history[j]
                    history = history[:j] + history[j + 1 :] + [pad_value]
                    break
            else:
                target_poi = pad_value

        # Skip all-padding sequences
        if all(x == pad_value for x in history) or target_poi == pad_value:
            continue

        seq = history + [target_poi]
        if return_start_indices:
            sequences.append((start_idx, seq))
        else:
            sequences.append(seq)

    return sequences


def create_embedding_lookup(
    embeddings_df: pd.DataFrame, embedding_dim: int
) -> Dict[int, np.ndarray]:
    """
    Build POI → embedding lookup dictionary.

    Consolidates patterns from:
    - create_input.py:360-372
    - embedding_fusion.py:413-417

    Args:
        embeddings_df: DataFrame with 'placeid' and embedding columns
        embedding_dim: Dimension of embeddings

    Returns:
        Dictionary mapping POI ID to embedding vector (np.ndarray)
    """
    emb_cols = [str(i) for i in range(embedding_dim)]

    # Set placeid as index if not already
    if "placeid" in embeddings_df.columns:
        emb_df = embeddings_df.set_index("placeid")[emb_cols]
    else:
        emb_df = embeddings_df[emb_cols]

    # Build lookup dictionary
    lookup = {
        poi_id: row.values.astype(np.float32) for poi_id, row in emb_df.iterrows()
    }

    # Add zero embedding for padding
    lookup[PADDING_VALUE] = np.zeros(embedding_dim, dtype=np.float32)

    return lookup


def create_category_lookup(
    checkins_df: pd.DataFrame, default_value: str = None
) -> Dict[int, str]:
    """
    Build POI → category lookup dictionary.

    Extracted from create_input.py:350-357
    Updated to support default value for missing categories.

    Args:
        checkins_df: DataFrame with 'placeid' and 'category' columns
        default_value: Value to use for missing categories (default: MISSING_CATEGORY_VALUE)

    Returns:
        Dictionary mapping POI ID to category label
    """
    if default_value is None:
        default_value = MISSING_CATEGORY_VALUE

    # Handle duplicate placeids by taking first occurrence
    unique_checkins = checkins_df.drop_duplicates(subset=["placeid"], keep="first")
    lookup = dict(zip(unique_checkins["placeid"], unique_checkins["category"]))

    # Add explicit padding entry
    lookup[PADDING_VALUE] = default_value

    return lookup


def get_zero_embedding(embedding_dim: int) -> np.ndarray:
    """
    Get zero embedding vector for padding.

    Centralizes pattern from lines 226, 373, 410, 449 across multiple files.

    Args:
        embedding_dim: Dimension of embedding

    Returns:
        Zero vector of specified dimension
    """
    return np.zeros(embedding_dim, dtype=np.float32)


def parse_and_sort_checkins(checkin_timestamps: List[str]) -> List:
    """
    Parse and sort checkin timestamps using vectorized operations.

    Extracted from create_input.py:19-29

    Args:
        checkin_timestamps: List of timestamp strings

    Returns:
        List of sorted datetime objects
    """
    return sorted(pd.to_datetime(checkin_timestamps))


def save_parquet(
    df: pd.DataFrame, output_path, create_dirs: bool = True, index: bool = False
) -> None:
    """
    Save DataFrame to parquet with automatic directory creation.

    Consolidates pattern from 5 locations across builders.py and fusion.py.

    Args:
        df: DataFrame to save
        output_path: Output file path (str or Path)
        create_dirs: If True, create parent directories
        index: If True, include index in output
    """
    from pathlib import Path

    path = Path(output_path)

    if create_dirs:
        path.parent.mkdir(parents=True, exist_ok=True)

    df.to_parquet(path, index=index)


def save_next_input_dataframe(
    results: List[np.ndarray], window_size: int, embedding_dim: int, state: str, engine
) -> None:
    """
    Save next-POI input results to parquet.

    Consolidates DataFrame creation and saving from:
    - builders.py:113-121 (generate_next_input_from_poi)
    - builders.py:196-209 (generate_next_input_from_checkins)
    - fusion.py:430-438 (_convert_sequences_to_fused_embeddings)

    Args:
        results: List of numpy arrays, each containing flattened embeddings
                + target category + userid
        window_size: Number of historical steps in sequence
        embedding_dim: Embedding dimension
        state: State name
        engine: Embedding engine (EmbeddingEngine enum)
    """
    from configs.paths import IoPaths

    num_features = window_size * embedding_dim
    emb_cols = list(map(str, range(num_features)))

    if results:
        # Each result row mixes float32 embeddings with a string category and userid,
        # forcing object dtype on the whole array. Building a DataFrame directly from
        # N object-dtype rows is slow (pandas does per-element type inference).
        # Splitting into a typed float32 matrix + metadata columns is much faster,
        # and matches the float32 precision already used everywhere else in the pipeline
        # (create_embedding_lookup, convert_user_checkins_to_sequences, load_next_data).
        arr = np.array(results)  # (N, num_features + 2), object dtype
        output_df = pd.DataFrame(
            arr[:, :num_features].astype(np.float32), columns=emb_cols
        )
        output_df["next_category"] = arr[:, num_features].tolist()
        output_df["userid"] = arr[:, num_features + 1].tolist()
    else:
        output_df = pd.DataFrame(columns=emb_cols + ["next_category", "userid"])

    output_path = IoPaths.get_next(state, engine)
    save_parquet(output_df, output_path)


def convert_sequences_to_poi_embeddings(
    sequences_df: pd.DataFrame,
    embedding_lookup: Dict[int, np.ndarray],
    category_lookup: Dict[int, str],
    window_size: int,
    embedding_dim: int,
    batch_size: int = None,
    show_progress: bool = True,
) -> List[np.ndarray]:
    """
    Convert POI sequences to flattened embedding sequences.

    Consolidates ~33 lines of duplicated logic from:
    - builders.py:89-111 (generate_next_input_from_poi)
    - fusion.py:403-428 (_convert_sequences_to_fused_embeddings)

    Process:
    1. For each sequence row: [poi_0, poi_1, ..., poi_8, target_poi, userid]
    2. Map each POI ID to its embedding vector via lookup
    3. Stack window embeddings: shape (window_size, embedding_dim)
    4. Flatten to 1D: shape (window_size * embedding_dim,)
    5. Append target category and userid

    **IMPORTANT**: This function is ONLY for POI-level embeddings (dictionary-based lookup).
    It is NOT used by generate_next_input_from_checkins which has a different algorithm
    for check-in-level embeddings.

    Args:
        sequences_df: DataFrame with columns [poi_0, ..., poi_N, target_poi, userid]
        embedding_lookup: POI ID → embedding vector (dictionary)
        category_lookup: POI ID → category label
        window_size: Number of POIs in history window
        embedding_dim: Dimension of each embedding
        batch_size: Batch size for progress bar (default: DEFAULT_BATCH_SIZE)
        show_progress: If True, show tqdm progress bar

    Returns:
        List of numpy arrays, each containing:
        [flattened_embeddings..., target_category, userid]
    """
    if batch_size is None:
        batch_size = DEFAULT_BATCH_SIZE

    from tqdm import tqdm

    all_results = []
    iterator = range(0, len(sequences_df), batch_size)

    if show_progress:
        iterator = tqdm(iterator, desc="Processing batches")

    for start_idx in iterator:
        batch = sequences_df.iloc[start_idx : start_idx + batch_size]

        for _, row in batch.iterrows():
            # Extract history POI IDs (first window_size columns)
            history_pois = row.iloc[:window_size].values.astype(int)
            target_poi = int(row.iloc[window_size])
            userid = row["userid"]

            # Build sequence embeddings using lookup
            sequence_embeddings = np.vstack(
                [
                    embedding_lookup.get(int(poi_id), embedding_lookup[PADDING_VALUE])
                    for poi_id in history_pois
                ]
            )

            # Flatten to 1D: [window_size × embedding_dim] features
            flattened = sequence_embeddings.ravel()

            # Get target category
            target_category = category_lookup.get(target_poi, MISSING_CATEGORY_VALUE)

            # Append target category and userid
            all_results.append(np.concatenate([flattened, [target_category, userid]]))

    return all_results


def convert_user_checkins_to_sequences(
    user_df: pd.DataFrame,
    embedding_cols: List[str],
    window_size: int,
    embedding_dim: int,
    stride: int = None,
    min_sequence_length: int = MIN_SEQUENCE_LENGTH,
    emit_tail: bool = True,
) -> Tuple[List[np.ndarray], List[List[int]]]:
    """
    Convert a single user's check-in DataFrame to embedding sequences using position-based lookup.

    This function handles check-in-level embeddings where each row in user_df corresponds
    to a specific check-in event. Unlike POI-level embeddings where same POI = same embedding,
    check-in-level embeddings (Time2Vec, Check2HGI) have unique embeddings per visit.

    The position-based lookup ensures that sequence N starts at position N * window_size
    in the user's chronological history, preserving the temporal context of each visit.

    Args:
        user_df: DataFrame for a single user, sorted by datetime, with reset index.
                 Must contain columns: userid, placeid, category, and all embedding_cols.
        embedding_cols: List of column names containing embedding values.
                       Example: ['0', '1', ..., '63'] or ['fused_0', 'fused_1', ..., 'fused_127']
        window_size: Number of historical check-ins per sequence.
        embedding_dim: Dimension of each embedding vector.

    Returns:
        Tuple of:
        - embedding_results: List of numpy arrays, each containing:
          [flattened_window_embeddings, target_category, userid]
        - poi_sequences: List of POI ID sequences (for intermediate file saving)
          Each sequence is [poi_0, ..., poi_{window-1}, target_poi, userid]

    Notes:
        - Uses non-overlapping windows: sequence N starts at position N * window_size
        - Padding positions (PADDING_VALUE) get zero embeddings
        - Target category uses position-based lookup with fallback to POI ID search
    """
    embedding_results = []
    poi_sequences = []

    # Get user ID (same for all rows in user_df)
    userid = user_df["userid"].iloc[0]

    # Pre-extract numpy arrays for fast indexed access (avoids slow iloc in loop)
    emb_matrix = user_df[embedding_cols].values.astype(np.float32)
    categories = user_df["category"].values
    placeids = user_df["placeid"].values
    n_rows = len(user_df)
    zero_emb = np.zeros(embedding_dim, dtype=np.float32)

    # Generate POI sequences using shared function (with start indices for position safety)
    places = placeids.tolist()
    sequences_with_idx = generate_sequences(
        places,
        window_size=window_size,
        stride=stride,
        return_start_indices=True,
        min_sequence_length=min_sequence_length,
        emit_tail=emit_tail,
    )

    if not sequences_with_idx:
        return [], []

    for history_start_idx, seq in sequences_with_idx:
        history_pois = seq[:window_size]
        target_poi = seq[window_size]

        # Save POI sequence for intermediate output
        poi_sequences.append(seq + [userid])

        # Build embeddings using POSITION-based lookup (not POI ID search)
        seq_embeddings = []
        for i, poi in enumerate(history_pois):
            if poi == PADDING_VALUE:
                seq_embeddings.append(zero_emb)
            else:
                row_idx = history_start_idx + i
                if row_idx < n_rows:
                    seq_embeddings.append(emb_matrix[row_idx])
                else:
                    seq_embeddings.append(zero_emb)

        # Get target category - try position first, fall back to POI ID lookup
        target_idx = history_start_idx + window_size
        if target_idx < n_rows:
            target_category = categories[target_idx]
        else:
            # Fallback: look up target POI's category by POI ID
            matches = np.where(placeids == target_poi)[0]
            target_category = (
                categories[matches[0]] if len(matches) > 0 else MISSING_CATEGORY_VALUE
            )

        # Flatten embeddings and append metadata
        flattened = np.vstack(seq_embeddings).ravel()
        embedding_results.append(np.concatenate([flattened, [target_category, userid]]))

    return embedding_results, poi_sequences


def convert_user_checkins_to_block(
    user_df: pd.DataFrame,
    embedding_cols: List[str],
    window_size: int,
    embedding_dim: int,
    stride: int = None,
    min_sequence_length: int = MIN_SEQUENCE_LENGTH,
    emit_tail: bool = True,
):
    """Block twin of ``convert_user_checkins_to_sequences`` for the streaming writer.

    Same windows, same position-based lookup, same target-category rule; instead of one
    ``np.concatenate([flattened, [target_category, userid]])`` row per window (which
    promotes the float32 window to ``<U32`` text that the streaming writer then parses
    back), it returns the float32 windows as one (n, window*dim) matrix plus, per row,
    the two metadata ELEMENTS the legacy row holds (``np.concatenate([float32[0],
    [cat, uid]])`` has the same promoted dtype as the legacy row, so the elements are
    identical). Returns ``(mat, cats, uids, poi_sequences)``; ``mat`` is ``None`` when
    the user has no window. The float32 -> text -> float32 round trip is exact for every
    finite float32, so ``mat`` equals what the writer would have parsed; callers must
    fall back to the legacy row path when ``mat`` is not all finite (NaN payload/sign
    is the one case the text round trip does not preserve).
    """
    poi_sequences = []
    userid = user_df["userid"].iloc[0]
    emb_matrix = user_df[embedding_cols].values.astype(np.float32)
    categories = user_df["category"].values
    placeids = user_df["placeid"].values
    n_rows = len(user_df)
    zero_emb = np.zeros(embedding_dim, dtype=np.float32)

    places = placeids.tolist()
    sequences_with_idx = generate_sequences(
        places,
        window_size=window_size,
        stride=stride,
        return_start_indices=True,
        min_sequence_length=min_sequence_length,
        emit_tail=emit_tail,
    )
    if not sequences_with_idx:
        return None, [], [], []

    mat = np.empty((len(sequences_with_idx), window_size * embedding_dim), dtype=np.float32)
    cats, uids = [], []
    for r, (history_start_idx, seq) in enumerate(sequences_with_idx):
        history_pois = seq[:window_size]
        target_poi = seq[window_size]
        poi_sequences.append(seq + [userid])

        seq_embeddings = []
        for i, poi in enumerate(history_pois):
            if poi == PADDING_VALUE:
                seq_embeddings.append(zero_emb)
            else:
                row_idx = history_start_idx + i
                if row_idx < n_rows:
                    seq_embeddings.append(emb_matrix[row_idx])
                else:
                    seq_embeddings.append(zero_emb)

        target_idx = history_start_idx + window_size
        if target_idx < n_rows:
            target_category = categories[target_idx]
        else:
            matches = np.where(placeids == target_poi)[0]
            target_category = (
                categories[matches[0]] if len(matches) > 0 else MISSING_CATEGORY_VALUE
            )

        mat[r] = np.vstack(seq_embeddings).ravel()
        meta = np.concatenate([_EMPTY_F32, [target_category, userid]])
        cats.append(meta[0])
        uids.append(meta[1])

    return mat, cats, uids, poi_sequences
