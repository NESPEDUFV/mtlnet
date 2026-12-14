"""Per-POI context features for the static (category) task -- JISA extension, "Carta 1/2".

Ported from the exploratory driver ``scripts/jisa/explore/card_features.py`` (kept unchanged as the
record; see ``docs/studies/jisa_extension/CARTAS_NA_MANGA.md``). Two kinds of block:

* **label-free** ``temporal`` (39 dims): hour-of-day histogram (24, row-normalised), weekday
  histogram (7, row-normalised) and 8 visit statistics (log #check-ins, log #users, repeat share,
  weekend share, night share, mean hour sin/cos, log median gap to the same user's next check-in).
  Built from the check-ins only: no label enters, so it is the same table for every fold.

* **fold-aware** context-category features. For a label-free context operator ``A`` (N x N, built
  from coordinates and check-in logs only) and a contribution mask ``c``::

      x_i = [A (Y * c)]_i / [A c]_i   (7 category shares; 0 when [A c]_i = 0)
            (+ log(1 + [A 1]_i), the label-free context mass)                      -> 8 dims per operator

  ``Y`` is the category one-hot; ``c_j = 0`` for every test POI ``j`` of the fold being built and 1
  otherwise. Operators (all with a ZERO diagonal, ``A_ii = 0``):

  ==============  ===========================================================================
  ``cv5_prev``    same-user co-visit, check-ins up to 5 steps BEFORE a visit of i, weight 1/d
  ``cv5_next``    same-user co-visit, check-ins up to 5 steps AFTER a visit of i, weight 1/d
  ``visitor``     visitor profile: mean over i's unique visitors u of u's visit shares over j != i
  ``delaunay``    Delaunay 1-ring (HGI's graph; = the x of HGI-nbr / DGI), unit weights
  ``knn10``       10 nearest other POIs (great-circle), unit weights
  ``knn50``       50 nearest other POIs, unit weights
  ``g250``        Gaussian kernel exp(-d^2 / 2 sigma^2), sigma = 250 m, cut at 3 sigma
  ``g1000``       idem, sigma = 1 km
  ==============  ===========================================================================

LEGITIMACY RULE (``LEGITIMACY_RULE``): in the build that serves fold k, ``c_j = 0`` for every test
POI j of fold k, so no row of that build contains the label of any test POI of fold k (re-drawing
their categories leaves the build bit-identical); and ``A_ii = 0`` for every operator, so no row
contains its own label. ``A`` itself never reads a label. A POI's row in the assembled table comes
from the build in which it was masked; a POI that is never a test POI keeps build 0's row (its own
label still never enters it). The ``cv5_next`` operator aggregates categories visited AFTER i: it is
a feature for the STATIC task only and must never feed the sequential (next-category) task, whose
target is exactly such a category.

Deviations from the explore driver (all deliberate, none touches the rule):
  * kNN / Gaussian neighbourhoods use ``scipy.spatial.cKDTree`` on unit-sphere xyz (chord distance,
    monotone in great-circle distance; ``workers=`` threads) instead of sklearn's haversine BallTree;
    distances are converted back to great-circle metres for the kernel weights.
  * kNN keeps EXACTLY k other POIs per row (the driver kept k+1 when a zero-distance tie pushed the
    POI itself out of its own k+1 list).
  * ``visitor`` excludes the self term exactly: per (user, place) pair it subtracts the integer count
    before dividing by the user's total, instead of subtracting a separately summed diagonal (which
    leaves a ~1e-17 residual of the row's own label).

ctx_v2 (RULE v2, opt-in: ``CtxBuilderV2`` / blocks ``ctx_v2`` and ``ctx_v2_nonext``; read
``LEGITIMACY_RULE_V2``): the same 103-column layout (95 without ``cv5_next``) for a table that BOTH
MTL tasks read. In the build that serves fold k every operator built from check-in SEQUENCES
(``cv5_prev``, ``cv5_next``, ``visitor``) and the whole temporal block use only the check-ins of
users who are NOT test users of fold k's sequential task (whole users are dropped, so each kept
user's sequence stays intact); the coordinate operators are unchanged; labels are masked exactly
as in v1. A place with no kept visit gets the state-wide temporal prior (``temporal_table_v2``).
The v1 code paths (``CtxBuilder``, ``BLOCKS``, ``temporal_table``) are untouched.
"""
from __future__ import annotations

import hashlib
import itertools
from typing import Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
import scipy.sparse as sp

# Category order = HGI/DGI's LabelEncoder order (sorted names) = configs.globals.CATEGORIES_MAP[0..6].
CATEGORIES = ("Community", "Entertainment", "Food", "Nightlife", "Outdoors", "Shopping", "Travel")
N_CAT = len(CATEGORIES)
CHECKIN_COLUMNS = ("userid", "placeid", "local_datetime", "latitude", "longitude")
EARTH_RADIUS_M = 6371000.0
DELAUNAY_QHULL = "QJ QbB Pp"  # = research/embeddings/hgi/preprocess.py _create_graph

LEGITIMACY_RULE = (
    "x_i = [A(Y*c)]_i / [A c]_i (+ log(1+[A 1]_i)) with a label-free operator A whose diagonal is zero. "
    "In the build that serves fold k, c_j = 0 for every test POI j of fold k (so no row of that build "
    "contains the label of any test POI of fold k: re-drawing their categories leaves it bit-identical), "
    "and A_ii = 0 (so no row contains its own label). Each POI's row in the assembled table comes from "
    "the build in which it was masked; never-masked POIs take build 0's row. Static task only: cv5_next "
    "aggregates the categories visited after i, i.e. the sequential task's target.")

TSTATS_NAMES = ("log_n_checkins", "log_n_users", "repeat_share", "weekend_share", "night_share",
                "hour_sin", "hour_cos", "log_median_gap_h")
TEMPORAL_NAMES = tuple([f"hod_{h:02d}" for h in range(24)] + [f"dow_{d}" for d in range(7)]
                       + [f"tstat_{s}" for s in TSTATS_NAMES])

OPERATORS = {
    "cv5_prev": {"kind": "covisit", "k": 5, "direction": "prev", "weight": "inv"},
    "cv5_next": {"kind": "covisit", "k": 5, "direction": "next", "weight": "inv"},
    "visitor": {"kind": "visitor"},
    "delaunay": {"kind": "delaunay", "qhull_options": DELAUNAY_QHULL},
    "knn10": {"kind": "knn", "k": 10},
    "knn50": {"kind": "knn", "k": 50},
    "g250": {"kind": "gauss", "sigma_m": 250.0, "cutoff_sigmas": 3.0},
    "g1000": {"kind": "gauss", "sigma_m": 1000.0, "cutoff_sigmas": 3.0},
}
CTX64_OPS = ("cv5_prev", "cv5_next", "visitor", "delaunay", "knn10", "knn50", "g250", "g1000")
# block -> (temporal?, operators). Column order: temporal first, then operators in this order.
BLOCKS = {
    "temporal": (True, ()),
    "ctx64": (False, CTX64_OPS),
    "all": (True, CTX64_OPS),
}


# ctx_v2 blocks (rule v2, user split): NOT in ``BLOCKS`` on purpose -- ``ctx_v2`` has the width of
# ``all`` (103) and ``feature_modes._ctx_semantic_names`` identifies a block by its width, so adding
# it there would make every 103-wide v1 table ambiguous. Same column layout as ``all`` (minus cv5_next).
SEQUENCE_OPS = ("cv5_prev", "cv5_next", "visitor")  # built from check-in sequences -> training users only
CTX_V2_NONEXT_OPS = tuple(o for o in CTX64_OPS if o != "cv5_next")
V2_BLOCKS = {
    "ctx_v2": (True, CTX64_OPS),
    "ctx_v2_nonext": (True, CTX_V2_NONEXT_OPS),
}

LEGITIMACY_RULE_V2 = (
    "RULE v2 (one table read by BOTH tasks). In the build that serves fold k: (a) every operator built "
    "from check-in sequences (cv5_prev, cv5_next, visitor) and the whole temporal block use only the "
    "check-ins of users who are not test users of fold k's sequential task (whole users dropped: "
    "permuting or re-drawing the test users' check-ins leaves the build bit-identical); (b) c_j = 0 for "
    "every static test POI j of fold k (re-drawing their categories leaves the build bit-identical); "
    "(c) A_ii = 0 for every operator. Coordinate operators (delaunay, knn, gauss) read no user data "
    "beyond the venue coordinates. A place with no kept visit takes the state-wide temporal prior "
    "(unweighted mean of the temporal rows of the places with >= 1 kept visit; its two count columns "
    "stay 0). Valid per fold: fold k's two tasks must both read build k (the assembled table is NOT a "
    "legitimate sequential input: its never-masked rows come from build 0, which kept fold k's test "
    "users for k != 0).")


def block_spec(block: str) -> tuple:
    """(temporal?, operators) of a v1 (``BLOCKS``) or v2 (``V2_BLOCKS``) block."""
    if block in BLOCKS:
        return BLOCKS[block]
    if block in V2_BLOCKS:
        return V2_BLOCKS[block]
    raise KeyError(f"unknown block {block!r} (v1 {sorted(BLOCKS)}, v2 {sorted(V2_BLOCKS)})")


def is_user_split_block(block: str) -> bool:
    return block in V2_BLOCKS


def block_dims(block: str) -> int:
    temporal, ops = block_spec(block)
    return (len(TEMPORAL_NAMES) if temporal else 0) + (N_CAT + 1) * len(ops)


def block_is_label_free(block: str) -> bool:
    return not block_spec(block)[1]


def feature_names(block: str) -> list:
    temporal, ops = block_spec(block)
    names = list(TEMPORAL_NAMES) if temporal else []
    for op in ops:
        names += [f"{op}.{c}" for c in CATEGORIES] + [f"{op}.log_mass"]
    return names


# ----------------------------------------------------------------------------- inputs

def encode_categories(values: Iterable) -> np.ndarray:
    """Category names (or ints 0..6) -> int64 codes in ``CATEGORIES`` order; refuses anything else."""
    s = pd.Series(list(values) if not isinstance(values, pd.Series) else values)
    if pd.api.types.is_integer_dtype(s):
        codes = s.to_numpy(np.int64)
        bad = sorted(set(codes[(codes < 0) | (codes >= N_CAT)].tolist()))
    else:
        lut = {c: i for i, c in enumerate(CATEGORIES)}
        codes = s.map(lut)
        bad = sorted(set(s[codes.isna()].astype(str).tolist()))
        codes = codes.fillna(-1).to_numpy(np.int64)
    if bad:
        raise ValueError(f"unknown category labels {bad[:10]} (expected {CATEGORIES} or 0..{N_CAT - 1})")
    return codes


def labels_digest(placeids: np.ndarray, labels: np.ndarray) -> str:
    """sha256 of the (placeid, label) sequence: what a build depends on in category.parquet."""
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(placeids, dtype=np.int64).tobytes())
    h.update(np.ascontiguousarray(labels, dtype=np.int64).tobytes())
    return h.hexdigest()


def prepare_checkins(ck: pd.DataFrame, placeids: np.ndarray) -> pd.DataFrame:
    """Keep the check-ins of ``placeids``, add ``pi`` (row index), sort by (userid, time, placeid).

    Refuses a POI of ``placeids`` without check-ins or coordinates, and NaT timestamps.
    """
    missing = [c for c in CHECKIN_COLUMNS if c not in ck.columns]
    if missing:
        raise ValueError(f"check-ins lack columns {missing}")
    placeids = np.asarray(placeids, dtype=np.int64)
    if len(np.unique(placeids)) != len(placeids):
        raise ValueError("duplicate placeids")
    pid2i = pd.Series(np.arange(len(placeids), dtype=np.int64), index=placeids)
    ck = ck.loc[ck["placeid"].isin(pid2i.index), list(CHECKIN_COLUMNS)].copy()
    ck["placeid"] = ck["placeid"].astype(np.int64)
    ck["pi"] = pid2i.reindex(ck["placeid"].to_numpy()).to_numpy(np.int64)
    if ck["local_datetime"].isna().any():
        raise ValueError(f"{int(ck['local_datetime'].isna().sum())} check-ins with NaT local_datetime")
    seen = np.zeros(len(placeids), dtype=bool)
    seen[ck["pi"].to_numpy()] = True
    if not seen.all():
        raise ValueError(f"{int((~seen).sum())} POIs have no check-in, e.g. {placeids[~seen][:5].tolist()}")
    ck = ck.sort_values(["userid", "local_datetime", "placeid"], kind="mergesort").reset_index(drop=True)
    return ck


def poi_coords(ck: pd.DataFrame, N: int):
    """Mean latitude/longitude per POI row (HGI's centroid of repeated observations)."""
    pts = ck.groupby("pi")[["latitude", "longitude"]].mean().reindex(range(N))
    lat, lon = pts["latitude"].to_numpy(np.float64), pts["longitude"].to_numpy(np.float64)
    if np.isnan(lat).any() or np.isnan(lon).any():
        raise ValueError(f"{int(np.isnan(lat).sum())} POIs without coordinates")
    return lat, lon


def unit_xyz(lat, lon) -> np.ndarray:
    la, lo = np.radians(lat), np.radians(lon)
    return np.c_[np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)]


# ----------------------------------------------------------------------------- label-free table

def _rownorm(M):
    s = M.sum(1, keepdims=True)
    return np.divide(M, s, out=np.zeros_like(M), where=s > 0)


def temporal_table(ck: pd.DataFrame, N: int) -> np.ndarray:
    """(N, 39) float64: hod24 | dow7 | 8 visit stats. ``ck`` sorted as ``prepare_checkins`` does."""
    t = ck["local_datetime"]
    hod, dow = t.dt.hour.to_numpy(), t.dt.dayofweek.to_numpy()
    pi = ck["pi"].to_numpy()
    H = np.zeros((N, 24)); np.add.at(H, (pi, hod), 1)
    D = np.zeros((N, 7)); np.add.at(D, (pi, dow), 1)
    n = H.sum(1)
    users = ck.groupby("pi")["userid"].nunique().reindex(range(N), fill_value=0).to_numpy()
    ang = 2 * np.pi * hod / 24
    sc = np.zeros((N, 2)); np.add.at(sc, pi, np.c_[np.sin(ang), np.cos(ang)])
    sc = sc / np.maximum(n, 1)[:, None]
    wk = D[:, 5:].sum(1) / np.maximum(n, 1)
    night = (H[:, :6].sum(1) + H[:, 22:].sum(1)) / np.maximum(n, 1)
    # dwell proxy: median gap to the same user's next check-in (hours, log1p)
    uid = ck["userid"].to_numpy()
    nxt_same = uid[1:] == uid[:-1]
    tv = t.to_numpy()
    gap = (tv[1:] - tv[:-1]).astype("timedelta64[s]").astype(np.float64) / 3600
    g = pd.Series(np.where(nxt_same, gap, np.nan)).groupby(pi[:-1]).median()
    fill = g.median()
    fill = 0.0 if not np.isfinite(fill) else fill
    gap_med = np.log1p(np.clip(g.reindex(range(N)).fillna(fill).to_numpy(), 0, None))
    stats = np.c_[np.log1p(n), np.log1p(users), 1 - users / np.maximum(n, 1), wk, night, sc, gap_med]
    return np.concatenate([_rownorm(H), _rownorm(D), stats], 1)


# ----------------------------------------------------------------------------- context operators

def _zero_diag(A) -> sp.csr_matrix:
    """CSR with every diagonal entry removed (callers pass freshly built matrices; no copy kept)."""
    A = A.tocsr()
    if A.diagonal().any():
        A = A.tolil()
        A.setdiag(0)
        A = A.tocsr()
    A.eliminate_zeros()
    A.sort_indices()
    return A


class SparseOp:
    """An explicit sparse operator with zero diagonal (rows never touch their own column)."""

    def __init__(self, A):
        self.A = _zero_diag(A)
        self.N = self.A.shape[0]

    def apply(self, v: np.ndarray) -> np.ndarray:
        return np.asarray(self.A @ v)

    def diagonal(self) -> np.ndarray:
        return self.A.diagonal()

    @property
    def nnz(self) -> int:
        return int(self.A.nnz)


class VisitorOp:
    """x_i = sum over i's unique visitors u of sum_{j != i} share_u(j) v_j, share_u(j) = B_uj / tot_u.

    Self excluded exactly: per (u, i) pair the term is (S_u - B_ui v_i) / tot_u with S_u = sum_j B_uj
    v_j; for integer-valued v (one-hots, the 0/1 mask, ones -- every ``ctx_feature`` input) S_u and
    B_ui v_i are exact integers, so v_i's own contribution cancels exactly.
    """

    def __init__(self, ck: pd.DataFrame, N: int):
        uid, uinv = np.unique(ck["userid"].to_numpy(), return_inverse=True)
        pi = ck["pi"].to_numpy()
        B = sp.csr_matrix((np.ones(len(pi)), (uinv, pi)), shape=(len(uid), N))
        B.sum_duplicates()
        B.sort_indices()
        self.B, self.N = B, N
        coo = B.tocoo()
        self.u, self.i, self.b = coo.row, coo.col, coo.data
        self.tot_u = np.asarray(B.sum(1)).ravel()[self.u]
        nnz = len(self.u)
        self.P = sp.csr_matrix((np.ones(nnz), (self.i, np.arange(nnz))), shape=(N, nnz))

    def apply(self, v: np.ndarray) -> np.ndarray:
        v2 = v[:, None] if v.ndim == 1 else v
        S = np.asarray(self.B @ v2)
        terms = (S[self.u] - self.b[:, None] * v2[self.i]) / self.tot_u[:, None]
        out = np.asarray(self.P @ terms)
        return out[:, 0] if v.ndim == 1 else out

    def diagonal(self, idx=None, chunk: int = 64) -> np.ndarray:
        """A_ii by probing one-hots (all rows, or ``idx``), through the same ``apply`` path."""
        idx = np.arange(self.N) if idx is None else np.asarray(idx)
        out = np.empty(len(idx))
        for s in range(0, len(idx), chunk):
            sel = idx[s:s + chunk]
            E = np.zeros((self.N, len(sel)))
            E[sel, np.arange(len(sel))] = 1.0
            out[s:s + chunk] = self.apply(E)[sel, np.arange(len(sel))]
        return out

    @property
    def nnz(self) -> int:
        return int(self.B.nnz)


def op_covisit(ck: pd.DataFrame, N: int, k: int = 5, direction: str = "both", weight: str = "inv",
               max_gap_h=None) -> SparseOp:
    """A_ij = sum over same-user check-in pairs (i at p, j at p+d [next] / p-d [prev]), d <= k, j != i."""
    u, pi = ck["userid"].to_numpy(), ck["pi"].to_numpy()
    th = ck["local_datetime"].to_numpy().astype("datetime64[s]").astype(np.int64) / 3600.0
    rows, cols, ws = [np.empty(0, np.int64)], [np.empty(0, np.int64)], [np.empty(0)]
    for d in range(1, k + 1):
        a, b = np.arange(len(pi) - d), np.arange(d, len(pi))
        ok = (u[a] == u[b]) & (pi[a] != pi[b])
        if max_gap_h is not None:
            ok &= (th[b] - th[a]) <= max_gap_h
        a, b = a[ok], b[ok]
        w = np.full(len(a), 1.0 / d if weight == "inv" else 1.0)
        if direction in ("next", "both"):  # i = a, context j = b (what comes after visiting i)
            rows.append(pi[a]); cols.append(pi[b]); ws.append(w)
        if direction in ("prev", "both"):  # i = b, context j = a (what came before visiting i)
            rows.append(pi[b]); cols.append(pi[a]); ws.append(w)
    A = sp.csr_matrix((np.concatenate(ws), (np.concatenate(rows), np.concatenate(cols))), shape=(N, N))
    return SparseOp(A)


def delaunay_edges_auto(placeids: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """HGI's Delaunay graph rebuilt: points = (lon, lat) in ascending-placeid order (HGI's pois.csv
    order), qhull "QJ QbB Pp". Returns (2, E) row indices (i < j in the sorted-placeid order)."""
    import scipy.spatial
    order = np.argsort(np.asarray(placeids, dtype=np.int64), kind="stable")
    pts = np.c_[lon[order], lat[order]]
    tri = scipy.spatial.Delaunay(pts, qhull_options=DELAUNAY_QHULL).simplices
    e = np.unique(np.sort(np.concatenate([tri[:, [0, 1]], tri[:, [0, 2]], tri[:, [1, 2]]]), 1), axis=0)
    return order[e].T.astype(np.int64)


def edges_from_hgi(edges_csv, pois_csv, placeids: np.ndarray):
    """HGI temp ``edges.csv`` (source/target = rows of ``pois.csv``) -> (2, E) rows of ``placeids``.

    Edges with an endpoint outside ``placeids`` are dropped; returns (edges, stats)."""
    pois = pd.read_csv(pois_csv, usecols=["placeid"])["placeid"].to_numpy(np.int64)
    e = pd.read_csv(edges_csv, usecols=["source", "target"]).to_numpy(np.int64)
    pid2i = pd.Series(np.arange(len(placeids), dtype=np.int64), index=np.asarray(placeids, np.int64))
    src = pid2i.reindex(pois[e[:, 0]]).to_numpy()
    dst = pid2i.reindex(pois[e[:, 1]]).to_numpy()
    ok = ~(np.isnan(src) | np.isnan(dst))
    edges = np.vstack([src[ok], dst[ok]]).astype(np.int64)
    stats = {"n_edges_file": int(len(e)), "n_edges_kept": int(ok.sum()), "n_edges_dropped": int((~ok).sum()),
             "n_pois_file": int(len(pois)),
             "n_rows_not_in_pois_file": int((~np.isin(np.asarray(placeids, np.int64), pois)).sum())}
    return edges, stats


def op_delaunay(edges: np.ndarray, N: int) -> SparseOp:
    r, c = edges
    A = sp.csr_matrix((np.ones(2 * len(r)), (np.r_[r, c], np.r_[c, r])), shape=(N, N))
    A.data[:] = 1.0
    return SparseOp(A)


def op_knn(xyz: np.ndarray, k: int, workers: int = 1) -> SparseOp:
    """Exactly min(k, N-1) nearest OTHER POIs per row (great-circle order), unit weights."""
    from scipy.spatial import cKDTree
    N = len(xyz)
    kk = min(k + 1, N)
    _, ind = cKDTree(xyz).query(xyz, k=kk, workers=workers)
    ind = np.asarray(ind).reshape(N, kk)
    keep = ind != np.arange(N)[:, None]
    no_self = keep.all(1)
    keep[no_self, kk - 1] = False  # self pushed out by zero-distance ties: drop the farthest instead
    rows = np.repeat(np.arange(N), kk).reshape(N, kk)[keep]
    A = sp.csr_matrix((np.ones(rows.size), (rows, ind[keep])), shape=(N, N))
    return SparseOp(A)


def op_gauss(xyz: np.ndarray, sigma_m: float, workers: int = 1, cutoff_sigmas: float = 3.0,
             chunk: int = 2048) -> SparseOp:
    """A_ij = exp(-d_ij^2 / 2 sigma^2) for great-circle d_ij <= cutoff_sigmas * sigma, j != i.

    Neighbour counts are taken first (``return_length``), the CSR arrays are preallocated and filled
    chunk by chunk, so the peak memory is the final matrix plus one chunk of neighbour lists (dense
    cities reach ~1e8 pairs at sigma = 1 km)."""
    from scipy.spatial import cKDTree
    N = len(xyz)
    tree = cKDTree(xyz)
    r_chord = 2 * np.sin(cutoff_sigmas * sigma_m / EARTH_RADIUS_M / 2)
    n_nb = np.asarray(tree.query_ball_point(xyz, r_chord, workers=workers, return_length=True), np.int64)
    n_nb = n_nb - 1  # every point is its own neighbour (distance 0); it is dropped below
    indptr = np.concatenate([[0], np.cumsum(n_nb)])
    idx_dtype = np.int32 if indptr[-1] < 2**31 and N < 2**31 else np.int64
    indices = np.empty(int(indptr[-1]), dtype=idx_dtype)
    data = np.empty(int(indptr[-1]), dtype=np.float64)
    for s in range(0, N, chunk):
        q = xyz[s:s + chunk]
        nb = tree.query_ball_point(q, r_chord, workers=workers, return_sorted=True)
        lens = np.fromiter((len(x) for x in nb), np.int64, len(nb))
        c = np.fromiter(itertools.chain.from_iterable(nb), np.int64, int(lens.sum()))
        del nb
        r = np.repeat(np.arange(s, s + len(lens), dtype=np.int64), lens)
        keep = r != c
        if not np.array_equal(np.bincount(r[keep] - s, minlength=len(lens)), n_nb[s:s + len(lens)]):
            raise RuntimeError("op_gauss: neighbour counts changed between the two tree queries")
        r, c = r[keep], c[keep]
        chord = np.linalg.norm(xyz[r] - xyz[c], axis=1)
        d = 2 * EARTH_RADIUS_M * np.arcsin(np.clip(chord / 2, 0, 1))
        lo, hi = indptr[s], indptr[s + len(lens)]
        indices[lo:hi] = c
        data[lo:hi] = np.exp(-0.5 * (d / sigma_m) ** 2)
    A = sp.csr_matrix((data, indices, indptr.astype(idx_dtype)), shape=(N, N))
    return SparseOp(A)


def build_operator(name: str, ck: pd.DataFrame, N: int, xyz: np.ndarray, edges, workers: int = 1):
    spec = OPERATORS[name]
    kind = spec["kind"]
    if kind == "covisit":
        return op_covisit(ck, N, k=spec["k"], direction=spec["direction"], weight=spec["weight"])
    if kind == "visitor":
        return VisitorOp(ck, N)
    if kind == "delaunay":
        if edges is None:
            raise ValueError("delaunay operator needs edges")
        return op_delaunay(edges, N)
    if kind == "knn":
        return op_knn(xyz, spec["k"], workers)
    if kind == "gauss":
        return op_gauss(xyz, spec["sigma_m"], workers, spec["cutoff_sigmas"])
    raise ValueError(f"unknown operator kind {kind!r}")


def ctx_feature(op, Y: np.ndarray, contrib: np.ndarray, mass: np.ndarray | None = None) -> np.ndarray:
    """(N, 8): category shares of the contributing context (0 if none) | log1p(label-free mass)."""
    num = op.apply(Y * contrib[:, None])
    den = op.apply(contrib.astype(np.float64))
    if mass is None:
        mass = op.apply(np.ones(len(contrib)))
    out = np.zeros_like(num)
    nz = den > 1e-12
    out[nz] = num[nz] / den[nz][:, None]
    return np.c_[out, np.log1p(np.clip(mass, 0, None))]


# ----------------------------------------------------------------------------- builder

class CtxBuilder:
    """Holds the label-free parts (temporal table, operators, masses) of one (state, POI set);
    ``build(test_mask)`` returns the (N, D) float32 table of the build whose test POIs are masked.

    ``labels`` (int codes) are read ONLY inside ``build`` through ``Y * c``.
    """

    def __init__(self, ck: pd.DataFrame, placeids: np.ndarray, labels: np.ndarray, block: str = "all",
                 edges=None, workers: int = 1, timer: dict | None = None):
        import time
        if block not in BLOCKS:
            raise ValueError(f"unknown block {block!r} (choose {sorted(BLOCKS)})")
        self.block = block
        self.placeids = np.asarray(placeids, dtype=np.int64)
        self.N = N = len(self.placeids)
        labels = np.asarray(labels, dtype=np.int64)
        if labels.shape != (N,):
            raise ValueError("labels must align with placeids")
        self.Y = np.eye(N_CAT)[labels]
        self.cost = timer if timer is not None else {}
        self.temporal, self.op_names = BLOCKS[block]
        self.T = None
        if self.temporal:
            t0 = time.time()
            self.T = temporal_table(ck, N)
            self.cost["temporal"] = round(time.time() - t0, 3)
        self.ops, self.mass = {}, {}
        if self.op_names:
            lat, lon = poi_coords(ck, N)
            xyz = unit_xyz(lat, lon)
            if edges is None and "delaunay" in self.op_names:
                t0 = time.time()
                edges = delaunay_edges_auto(self.placeids, lat, lon)
                self.cost["delaunay_auto"] = round(time.time() - t0, 3)
            self.edges = edges
            for name in self.op_names:
                t0 = time.time()
                op = build_operator(name, ck, N, xyz, edges, workers)
                self.ops[name] = op
                self.mass[name] = op.apply(np.ones(N))
                self.cost[f"op_{name}"] = round(time.time() - t0, 3)

    @property
    def dims(self) -> int:
        return block_dims(self.block)

    def build(self, test_mask=None) -> np.ndarray:
        """``test_mask``: bool (N,) or int indices of the fold's test POIs (None = nothing masked)."""
        c = np.ones(self.N)
        if test_mask is not None:
            c[np.asarray(test_mask)] = 0.0
        parts = [self.T] if self.temporal else []
        for name in self.op_names:
            parts.append(ctx_feature(self.ops[name], self.Y, c, self.mass[name]))
        X = np.concatenate(parts, 1).astype(np.float32)
        assert X.shape == (self.N, self.dims)
        return X

    def operator_record(self) -> dict:
        return {n: {**OPERATORS[n], "nnz": self.ops[n].nnz} for n in self.op_names}


# ----------------------------------------------------------------------------- ctx_v2 (rule v2)

TEMPORAL_COUNT_COLS = (len(TEMPORAL_NAMES) - 8, len(TEMPORAL_NAMES) - 7)  # tstat_log_n_checkins, _users


def temporal_table_v2(ck: pd.DataFrame, N: int):
    """``temporal_table`` on the kept check-ins, with the state-wide prior for places without one.

    Returns ``(T, unseen)``: T (N, 39) float64; ``unseen`` = bool (N,) places with no kept visit. Their
    row = the unweighted mean of the rows of the places WITH a kept visit (a valid hod/dow
    distribution; the visit statistics averaged), except the two count columns (log #check-ins, log
    #users), which keep their true value 0. Built from ``ck`` only (= the kept users)."""
    if not len(ck):
        raise ValueError("temporal_table_v2: no check-in left after dropping the test users")
    T = temporal_table(ck, N)
    unseen = np.ones(N, dtype=bool)
    unseen[ck["pi"].to_numpy()] = False
    if unseen.any():
        prior = T[~unseen].mean(0)
        prior[list(TEMPORAL_COUNT_COLS)] = 0.0
        T[unseen] = prior
    return T, unseen


def drop_users(ck: pd.DataFrame, users) -> pd.DataFrame:
    """``ck`` without any check-in of ``users`` (whole users: each kept user's rows stay contiguous
    and in ``prepare_checkins`` order, so the consecutive-visit operators see intact sequences)."""
    users = np.unique(np.asarray(list(users), dtype=np.int64))
    keep = ~np.isin(ck["userid"].to_numpy(np.int64), users)
    return ck.loc[keep]


def perturb_users(ck: pd.DataFrame, users, seed: int = 0) -> pd.DataFrame:
    """Self-check helper: among the check-ins of ``users`` only, permute the (placeid, pi, latitude,
    longitude) tuples, the timestamps and the userids, then re-sort as ``prepare_checkins``. Their
    sequences (and so the categories they visit next) change completely; the multiset of visited
    places -- hence every place's coordinates and the POI set -- is preserved."""
    rng = np.random.default_rng(seed)
    users = np.unique(np.asarray(list(users), dtype=np.int64))
    out = ck.copy()
    sel = np.where(np.isin(out["userid"].to_numpy(np.int64), users))[0]
    if len(sel) > 1:
        cols = [c for c in ("placeid", "pi", "latitude", "longitude") if c in out.columns]
        out.iloc[sel, [out.columns.get_loc(c) for c in cols]] = out.iloc[rng.permutation(sel)][cols].to_numpy()
        for c in ("local_datetime", "userid"):
            j = out.columns.get_loc(c)
            out.iloc[sel, j] = out.iloc[rng.permutation(sel), j].to_numpy()
        for c, t in (("placeid", np.int64), ("pi", np.int64), ("userid", np.int64)):
            if c in out.columns:
                out[c] = out[c].astype(t)
    return out.sort_values(["userid", "local_datetime", "placeid"], kind="mergesort").reset_index(drop=True)


def coords_constant_per_place(ck: pd.DataFrame) -> bool:
    """True when every place has one (latitude, longitude) over its check-ins (Gowalla: a venue
    attribute). Then the coordinate operators are invariant to any permutation of check-ins."""
    g = ck.groupby("pi")[["latitude", "longitude"]].nunique()
    return bool((g <= 1).all().all())


class CtxBuilderV2:
    """ctx_v2 (``LEGITIMACY_RULE_V2``): one builder per (state, POI set); ``build(test_mask,
    test_users)`` returns the (N, D) float32 table of the build serving that fold.

    The coordinate operators (and the Delaunay edges) are built once from all check-ins -- they read
    only venue coordinates. The sequence operators and the temporal block are rebuilt per fold from
    ``drop_users(ck, test_users)`` (the last fold's view is cached). ``labels`` enter only through
    ``Y * c`` inside ``build``, as in ``CtxBuilder``.
    """

    def __init__(self, ck: pd.DataFrame, placeids: np.ndarray, labels: np.ndarray, block: str = "ctx_v2",
                 edges=None, workers: int = 1, timer: dict | None = None):
        import time
        if block not in V2_BLOCKS:
            raise ValueError(f"CtxBuilderV2 needs a v2 block {sorted(V2_BLOCKS)}, got {block!r}")
        self.block = block
        self.placeids = np.asarray(placeids, dtype=np.int64)
        self.N = N = len(self.placeids)
        labels = np.asarray(labels, dtype=np.int64)
        if labels.shape != (N,):
            raise ValueError("labels must align with placeids")
        self.Y = np.eye(N_CAT)[labels]
        self.cost = timer if timer is not None else {}
        self.temporal, self.op_names = V2_BLOCKS[block]
        self.seq_names = tuple(n for n in self.op_names if n in SEQUENCE_OPS)
        self.coord_names = tuple(n for n in self.op_names if n not in SEQUENCE_OPS)
        self.ck = ck
        self.workers = workers
        lat, lon = poi_coords(ck, N)
        xyz = unit_xyz(lat, lon)
        self.coords_constant = coords_constant_per_place(ck)
        if edges is None and "delaunay" in self.coord_names:
            t0 = time.time()
            edges = delaunay_edges_auto(self.placeids, lat, lon)
            self.cost["delaunay_auto"] = round(time.time() - t0, 3)
        self.edges = edges
        self.coord_ops, self.coord_mass = {}, {}
        for name in self.coord_names:
            t0 = time.time()
            op = build_operator(name, ck, N, xyz, edges, workers)
            self.coord_ops[name] = op
            self.coord_mass[name] = op.apply(np.ones(N))
            self.cost[f"op_{name}"] = round(time.time() - t0, 3)
        self._view_key, self._view = None, None

    @property
    def dims(self) -> int:
        return block_dims(self.block)

    @staticmethod
    def users_digest(test_users) -> str:
        u = np.unique(np.asarray(list(test_users), dtype=np.int64))
        return hashlib.sha256(u.tobytes()).hexdigest()

    def user_view(self, test_users, ck: pd.DataFrame | None = None) -> dict:
        """Sequence operators + temporal block from the check-ins of the users NOT in ``test_users``.
        ``ck`` (self-check only) replaces the builder's check-ins; the coordinate operators are kept."""
        if test_users is None:
            raise ValueError("ctx_v2 needs the fold's test users (pass an empty list for none)")
        key = self.users_digest(test_users)
        if ck is None and key == self._view_key:
            return self._view
        src = self.ck if ck is None else ck
        kept = drop_users(src, test_users)
        T, unseen = temporal_table_v2(kept, self.N) if self.temporal else (None, None)
        if unseen is None:
            unseen = np.ones(self.N, dtype=bool)
            unseen[kept["pi"].to_numpy()] = False
        ops, mass = {}, {}
        for name in self.seq_names:
            op = build_operator(name, kept, self.N, None, None, self.workers)
            ops[name] = op
            mass[name] = op.apply(np.ones(self.N))
        tu = np.unique(np.asarray(list(test_users), dtype=np.int64))
        info = {"test_users_sha256": key, "n_test_users": int(len(tu)),
                "n_test_users_with_checkins": int(np.isin(tu, src["userid"].to_numpy(np.int64)).sum()),
                "n_checkins_kept": int(len(kept)), "n_checkins_dropped": int(len(src) - len(kept)),
                "n_users_kept": int(kept["userid"].nunique()),
                "n_places_without_kept_visit": int(unseen.sum()),
                "seq_operator_nnz": {n: op.nnz for n, op in ops.items()}}
        view = {"key": key, "T": T, "ops": ops, "mass": mass, "unseen": unseen, "info": info}
        if ck is None:
            self._view_key, self._view = key, view
        return view

    def operators(self, view: dict) -> dict:
        """name -> operator for this view, in block order."""
        return {n: (view["ops"][n] if n in view["ops"] else self.coord_ops[n]) for n in self.op_names}

    def build(self, test_mask=None, test_users=None, view: dict | None = None) -> np.ndarray:
        """``test_mask``: the fold's static test POIs (bool (N,) or indices); ``test_users``: the
        fold's sequential test users (required unless ``view`` is given)."""
        if view is None:
            view = self.user_view(test_users)
        c = np.ones(self.N)
        if test_mask is not None:
            c[np.asarray(test_mask)] = 0.0
        parts = [view["T"]] if self.temporal else []
        for name in self.op_names:
            if name in view["ops"]:
                op, m = view["ops"][name], view["mass"][name]
            else:
                op, m = self.coord_ops[name], self.coord_mass[name]
            parts.append(ctx_feature(op, self.Y, c, m))
        X = np.concatenate(parts, 1).astype(np.float32)
        assert X.shape == (self.N, self.dims)
        return X

    def operator_record(self) -> dict:
        rec = {n: {**OPERATORS[n], "built_from": "venue coordinates (all places)", "nnz": self.coord_ops[n].nnz}
               for n in self.coord_names}
        rec.update({n: {**OPERATORS[n], "built_from": "check-ins of the fold's non-test users (per fold)"}
                    for n in self.seq_names})
        return {n: rec[n] for n in self.op_names}


# ----------------------------------------------------------------------------- masks / assembly

def mask_owner(placeids: np.ndarray, masks: Mapping[int, Sequence]):
    """Fold owning each row (-1 = never masked) + per-fold boolean masks; refuses a placeid in two
    masks. Mask placeids absent from ``placeids`` are counted, not fatal (they are no row's context)."""
    placeids = np.asarray(placeids, dtype=np.int64)
    pid2i = pd.Series(np.arange(len(placeids), dtype=np.int64), index=placeids)
    owner = np.full(len(placeids), -1, dtype=np.int64)
    bool_masks, unmatched = {}, {}
    for k in sorted(masks):
        pids = np.asarray([int(p) for p in masks[k]], dtype=np.int64)
        if len(np.unique(pids)) != len(pids):
            raise ValueError(f"mask fold {k} lists a placeid twice")
        idx = pid2i.reindex(pids).to_numpy()
        unmatched[k] = int(np.isnan(idx).sum())
        idx = idx[~np.isnan(idx)].astype(np.int64)
        clash = idx[owner[idx] >= 0]
        if len(clash):
            raise ValueError(f"placeid {placeids[clash[0]]} is in the masks of folds {owner[clash[0]]} and {k}")
        owner[idx] = k
        m = np.zeros(len(placeids), dtype=bool)
        m[idx] = True
        bool_masks[k] = m
    return owner, bool_masks, unmatched


def assemble(builds: Mapping[int, np.ndarray], owner: np.ndarray) -> tuple:
    """Row i from build ``owner[i]`` (the build where it was masked); never-masked (-1) -> build 0."""
    if 0 not in builds:
        raise ValueError("assembly needs build 0")
    source = np.where(owner >= 0, owner, 0)
    missing = sorted(set(source.tolist()) - set(builds))
    if missing:
        raise ValueError(f"no build for fold(s) {missing}")
    out = np.array(builds[0], copy=True)
    for k, X in builds.items():
        if X.shape != out.shape or X.dtype != out.dtype:
            raise ValueError(f"build {k}: shape/dtype {X.shape}/{X.dtype} != build 0 {out.shape}/{out.dtype}")
        sel = source == k
        out[sel] = X[sel]
    return out, source


def standardize_train(X: np.ndarray, train_mask: np.ndarray):
    """z-score every column with the mean/std of the TRAIN rows of this build only (``train_mask`` =
    the POIs that are not test POIs of the fold the build serves). Constant columns keep std 1.
    Returns (float32 table, {"mean": [...], "std": [...], "n_train": n})."""
    tr = np.asarray(train_mask, dtype=bool)
    if tr.shape != (X.shape[0],) or not tr.any():
        raise ValueError("standardize_train needs a non-empty boolean train mask aligned with the rows")
    Xt = X[tr].astype(np.float64)
    mu, sd = Xt.mean(0), Xt.std(0)
    sd = np.where(sd > 1e-12, sd, 1.0)
    Z = ((X.astype(np.float64) - mu) / sd).astype(np.float32)
    return Z, {"mean": mu.tolist(), "std": sd.tolist(), "n_train": int(tr.sum())}


def to_frame(placeids: np.ndarray, X: np.ndarray) -> pd.DataFrame:
    df = pd.DataFrame(X.astype(np.float32, copy=False), columns=[f"ctx_{j}" for j in range(X.shape[1])])
    df.insert(0, "placeid", np.asarray(placeids, dtype=np.int64))
    return df
