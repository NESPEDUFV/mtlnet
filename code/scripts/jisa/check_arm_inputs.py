#!/usr/bin/env python
"""Assert that several arms' model inputs are PAIRED (JISA extension; reads non-vector columns only).

Two arms are paired when a label-stratified split made on one is the same split on the other. So,
against the FIRST arm (the reference), every other arm must have:

* ``input/next.parquet``: the same row count, the same ``userid`` sequence and the same
  ``next_category`` sequence, row by row;
* ``input/category.parquet``: the same ``placeid -> category`` map (same set of places, same label
  per place; row order is not compared).

Only ``userid``, ``next_category``, ``placeid`` and ``category`` are read (pyarrow column
projection); the vector columns are never loaded.

usage:
    check_arm_inputs.py <output_root> <state> --arms ARM [ARM ...] [--next-only]
                        [--static-override LABEL=DIR ...] [--static-extra LABEL=DIR ...]
                        [--perfold LABEL=ROOT ...] [--region-input LABEL=DIR|perfold ...]
                        [--n-folds K]

Each ARM is ``[label=]path``. A relative ``path`` is resolved under ``<output_root>``, an absolute one
is used as is; the inputs are then read from ``<path>/<state>/input/``. Examples (campaign layout):

    check_arm_inputs.py /dados/poimtlnet/output_jisa_q5 istanbul \\
        --arms A1=fusion/courb_hgi B0=fusion/courb_dgi \\
               B0w=/dados/poimtlnet/output_jisa_q5_dgi192/fusion/courb_dgi192 \\
               A4=fusion/courb_hgi_siren_time A2=fusion/courb_hgi_siren

A MIXED arm (``train.py --static-input-dir DIR``: the static task reads ``DIR/category.parquet``,
the sequential task the arm's own inputs) is checked with ``--static-override LABEL=DIR``: that
arm's category side becomes ``DIR/category.parquet`` (a relative DIR resolves under
``<output_root>``), and the override is first checked against the arm's OWN
``input/category.parquet`` -- the same row count and the same ``placeid -> category`` map, i.e.
what train.py enforces before it trains. Its vector width (number of digit-named columns, from the
parquet schema) is printed next to the next task's, since legacy MTL needs them equal.

    check_arm_inputs.py /dados/poimtlnet/output_jisa_q5 istanbul \\
        --arms A1=fusion/courb_hgi A1lf=fusion/courb_hgi \\
        --static-override A1lf=hgi_labelfree/istanbul/input

An arm trained with ``train.py --static-extra-dir DIR`` (the per-place ctx block appended to the
static task) is checked with ``--static-extra LABEL=DIR``: ``DIR/ctx.parquet`` must carry the
``ctx_0..ctx_{D-1}`` columns (names from the schema) and one ``placeid`` row for every place of that
arm's static table (its ``--static-override`` table when one is given, else its own
``category.parquet``) -- what train.py enforces before it trains. Only ``placeid`` is read; the
ctx vectors are never loaded or compared. D is printed.

    check_arm_inputs.py /dados/poimtlnet/output_jisa_q5 istanbul \\
        --arms A1=fusion/courb_hgi A1x=fusion/courb_hgi --static-extra A1x=ctx/istanbul

An arm trained with ``train.py --perfold-input-dir ROOT`` (outer fold k reads BOTH tasks' vectors
from ``ROOT/fold{k}/input/{category,next}.parquet``) is checked with ``--perfold LABEL=ROOT``: for
every fold k < ``--n-folds`` (default 5) both tables must exist and carry that arm's OWN rows in its
order -- next: same row count, same ``userid`` / ``next_category`` (and ``next_region`` when both
have it) row for row; category: same row count, same ``placeid`` / ``category`` row for row (order
included) -- with one vector width across folds and tasks (what train.py enforces). ``--region-input
LABEL=DIR`` (``train.py --region-input-dir DIR``) checks ``DIR/next.parquet`` against the arm's
next table the same way (``next_region`` required when the arm has it) and its width against the
arm's (per-fold) width; ``LABEL=perfold`` checks ``ROOT/fold{k}/region_input/next.parquet`` of that
arm's ``--perfold`` root.

    check_arm_inputs.py /dados/poimtlnet/output_jisa_q5 florida \
        --arms B0=fusion/courb_dgi A6=fusion/courb_hgi_seq \
        --perfold A6=hgi_seq/florida --region-input A6=perfold

Exit status: 0 = all arms paired; 1 = a mismatch (a crosstab of the disagreeing labels is printed);
2 = a missing file or a missing column.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

NEXT_COLS = ("userid", "next_category")
CAT_COLS = ("placeid", "category")


class InputError(Exception):
    """A file or a column is missing (exit 2)."""


def parse_arm(spec: str, output_root: Path) -> tuple:
    label, sep, path = spec.partition("=")
    if not sep:
        label, path = spec, spec
    p = Path(path)
    return label, (p if p.is_absolute() else output_root / p)


def read_cols(path: Path, cols) -> pd.DataFrame:
    if not path.is_file():
        raise InputError(f"missing file: {path}")
    names = pq.read_schema(path).names
    missing = [c for c in cols if c not in names]
    if missing:
        raise InputError(f"{path}: missing column(s) {missing}")
    return pq.read_table(path, columns=list(cols)).to_pandas()


def _as_str(s: pd.Series) -> pd.Series:
    return s.astype(str).reset_index(drop=True)


def compare_next(ref_label: str, ref: pd.DataFrame, label: str, df: pd.DataFrame) -> list:
    """Problems found between two next frames (empty list = paired)."""
    out = []
    if len(ref) != len(df):
        out.append(f"next: row count {ref_label}={len(ref)} vs {label}={len(df)}")
        return out
    for col in NEXT_COLS:
        if ref[col].dtype != df[col].dtype:
            print(f"  note: next.{col} dtype {ref_label}={ref[col].dtype} vs {label}={df[col].dtype} "
                  f"(compared as strings)")
    u_ref, u = _as_str(ref["userid"]), _as_str(df["userid"])
    bad_u = (u_ref != u).to_numpy()
    if bad_u.any():
        i = int(bad_u.argmax())
        out.append(f"next: userid sequence differs at {int(bad_u.sum())} row(s); first at row {i} "
                   f"({ref_label}={u_ref[i]!r}, {label}={u[i]!r})")
    c_ref, c = _as_str(ref["next_category"]), _as_str(df["next_category"])
    bad_c = (c_ref != c).to_numpy()
    if bad_c.any():
        xt = pd.crosstab(c_ref[bad_c].rename(f"{ref_label}"), c[bad_c].rename(f"{label}"))
        out.append(f"next: next_category differs at {int(bad_c.sum())} of {len(c)} row(s); "
                   f"crosstab of the disagreeing rows ({ref_label} rows x {label} columns):\n"
                   f"{xt.to_string()}")
    return out


def _place_map(df: pd.DataFrame, label: str) -> pd.Series:
    pid = df["placeid"].astype("int64")
    m = pd.Series(df["category"].astype(str).to_numpy(), index=pid.to_numpy(), name=label)
    if m.index.has_duplicates:
        dup = m[m.index.duplicated(keep=False)]
        if (dup.groupby(level=0).nunique() > 1).any():
            raise InputError(f"category ({label}): a placeid carries two different labels")
        m = m[~m.index.duplicated()]
    return m.sort_index()


def compare_category(ref_label: str, ref: pd.DataFrame, label: str, df: pd.DataFrame) -> list:
    out = []
    a, b = _place_map(ref, ref_label), _place_map(df, label)
    only_a, only_b = a.index.difference(b.index), b.index.difference(a.index)
    if len(only_a) or len(only_b):
        out.append(f"category: place sets differ: {len(only_a)} only in {ref_label} "
                   f"(e.g. {only_a[:5].tolist()}), {len(only_b)} only in {label} "
                   f"(e.g. {only_b[:5].tolist()})")
    shared = a.index.intersection(b.index)
    ca, cb = a.loc[shared], b.loc[shared]
    bad = (ca.to_numpy() != cb.to_numpy())
    if bad.any():
        xt = pd.crosstab(ca[bad].rename(ref_label), cb[bad].rename(label))
        out.append(f"category: label differs for {int(bad.sum())} of {len(shared)} shared place(s); "
                   f"crosstab ({ref_label} rows x {label} columns):\n{xt.to_string()}")
    return out


def _vector_width(path: Path) -> int:
    """Number of digit-named (vector) columns, from the parquet schema only."""
    return sum(1 for c in pq.read_schema(path).names if c.isdigit())


def parse_static_overrides(specs, output_root: Path, labels) -> dict:
    """``LABEL=DIR`` -> {label: DIR/category.parquet}; the label must name an arm."""
    out = {}
    for spec in specs or ():
        label, sep, path = spec.partition("=")
        if not sep or not label or not path:
            raise InputError(f"--static-override {spec!r}: expected LABEL=DIR")
        if label not in labels:
            raise InputError(f"--static-override {spec!r}: no arm labelled {label!r} "
                             f"(arms: {list(labels)})")
        if label in out:
            raise InputError(f"--static-override: {label!r} given twice")
        p = Path(path)
        out[label] = (p if p.is_absolute() else output_root / p) / "category.parquet"
    return out


def compare_static_override(label: str, own: pd.DataFrame, override: pd.DataFrame) -> list:
    """The override vs the arm's own category table: same rows, same placeid -> category."""
    out = []
    if len(own) != len(override):
        out.append(f"static override: row count {label}(own)={len(own)} vs "
                   f"{label}(override)={len(override)}")
    out += compare_category(f"{label}(own)", own, f"{label}(override)", override)
    return out


def parse_static_extras(specs, output_root: Path, labels) -> dict:
    """``LABEL=DIR`` -> {label: DIR/ctx.parquet}; the label must name an arm."""
    out = {}
    for spec in specs or ():
        label, sep, path = spec.partition("=")
        if not sep or not label or not path:
            raise InputError(f"--static-extra {spec!r}: expected LABEL=DIR")
        if label not in labels:
            raise InputError(f"--static-extra {spec!r}: no arm labelled {label!r} "
                             f"(arms: {list(labels)})")
        if label in out:
            raise InputError(f"--static-extra: {label!r} given twice")
        p = Path(path)
        out[label] = (p if p.is_absolute() else output_root / p) / "ctx.parquet"
    return out


def _ctx_dims(path: Path) -> int:
    """D of a ctx table: its ``ctx_<i>`` columns must be exactly ctx_0..ctx_{D-1} (schema only)."""
    import re
    idx = sorted(int(m.group(1)) for m in (re.match(r"^ctx_(\d+)$", c)
                                           for c in pq.read_schema(path).names) if m)
    if not idx or idx != list(range(len(idx))):
        raise InputError(f"{path}: ctx columns are not ctx_0..ctx_{{D-1}} "
                         f"(found {len(idx)} ctx_<i> column(s))")
    return len(idx)


def compare_static_extra(label: str, static: pd.DataFrame, ctx: pd.DataFrame) -> list:
    """Every static place has exactly one ctx row (extra ctx rows are allowed)."""
    out = []
    pid = ctx["placeid"].astype("int64")
    if pid.duplicated().any():
        dup = pid[pid.duplicated()].unique()
        out.append(f"static extra: {len(dup)} placeid(s) repeat in the ctx table "
                   f"(e.g. {dup[:5].tolist()})")
    st = pd.Index(static["placeid"].astype("int64").unique())
    missing = st.difference(pd.Index(pid.unique()))
    if len(missing):
        out.append(f"static extra: {len(missing)} of {len(st)} static place(s) of {label} have no "
                   f"ctx row (e.g. {missing[:5].tolist()})")
    return out


REGION_COL = "next_region"
PERFOLD = "perfold"


def _parse_label_dirs(specs, output_root: Path, labels, flag: str, *, allow_perfold=False) -> dict:
    """``LABEL=DIR`` -> {label: Path or 'perfold'}; the label must name an arm."""
    out = {}
    for spec in specs or ():
        label, sep, path = spec.partition("=")
        if not sep or not label or not path:
            raise InputError(f"{flag} {spec!r}: expected LABEL=DIR")
        if label not in labels:
            raise InputError(f"{flag} {spec!r}: no arm labelled {label!r} (arms: {list(labels)})")
        if label in out:
            raise InputError(f"{flag}: {label!r} given twice")
        if allow_perfold and path == PERFOLD:
            out[label] = PERFOLD
            continue
        p = Path(path)
        out[label] = p if p.is_absolute() else output_root / p
    return out


def _id_frame(path: Path, cols, optional=()) -> pd.DataFrame:
    if not path.is_file():
        raise InputError(f"missing file: {path}")
    names = pq.read_schema(path).names
    want = list(cols) + [c for c in optional if c in names]
    return read_cols(path, want)


def compare_rows(what: str, ref: pd.DataFrame, df: pd.DataFrame, cols) -> list:
    """Row-for-row equality (order included) of ``cols`` (compared as strings)."""
    if len(ref) != len(df):
        return [f"{what}: row count arm={len(ref)} vs table={len(df)}"]
    out = []
    for col in cols:
        a, b = _as_str(ref[col]), _as_str(df[col])
        bad = (a != b).to_numpy()
        if bad.any():
            i = int(bad.argmax())
            out.append(f"{what}: {col} differs at {int(bad.sum())} of {len(a)} row(s); first at "
                       f"row {i} (arm={a[i]!r}, table={b[i]!r})")
    return out


def _next_width(path: Path) -> int:
    n = _vector_width(path)
    if n == 0 or n % 9:
        raise InputError(f"{path}: {n} vector column(s), not a positive multiple of 9")
    return n // 9


def check_perfold(label: str, own_next: Path, own_cat: Path, root: Path, n_folds: int) -> tuple:
    """(problems, widths per fold) of an arm's per-fold tables against its own tables."""
    problems, widths = [], {}
    ref_n = _id_frame(own_next, NEXT_COLS, (REGION_COL,))
    ref_c = _id_frame(own_cat, CAT_COLS)
    for k in range(n_folds):
        fdir = root / f"fold{k}" / "input"
        fn = _id_frame(fdir / "next.parquet", NEXT_COLS, (REGION_COL,))
        fc = _id_frame(fdir / "category.parquet", CAT_COLS)
        cols_n = list(NEXT_COLS) + ([REGION_COL] if REGION_COL in ref_n and REGION_COL in fn else [])
        problems += [f"[{label} perfold fold{k}] {f}" for f in
                     compare_rows("next", ref_n, fn, cols_n)]
        problems += [f"[{label} perfold fold{k}] {f}" for f in
                     compare_rows("category", ref_c, fc, CAT_COLS)]
        wn, wc = _next_width(fdir / "next.parquet"), _vector_width(fdir / "category.parquet")
        if wn != wc:
            problems.append(f"[{label} perfold fold{k}] category is {wc}-D but next is {wn}-D x 9 "
                            f"(one feature_size)")
        widths[k] = wn
    if len(set(widths.values())) > 1:
        problems.append(f"[{label} perfold] fold widths differ: {widths}")
    return problems, widths


def check_region(label: str, own_next: Path, table: Path, width: int, what: str) -> list:
    ref = _id_frame(own_next, NEXT_COLS, (REGION_COL,))
    need = list(NEXT_COLS) + ([REGION_COL] if REGION_COL in ref else [])
    df = _id_frame(table, need)
    out = [f"[{label} {what}] {f}" for f in compare_rows("region next", ref, df, need)]
    w = _next_width(table)
    if w != width:
        out.append(f"[{label} {what}] {table} is {w}-D x 9 but the main window is {width}-D "
                   f"(one feature_size)")
    return out


def check(output_root, state: str, arms, next_only: bool = False, static_overrides=None,
          static_extras=None, perfolds=None, region_inputs=None, n_folds: int = 5) -> int:
    output_root = Path(output_root)
    resolved = [parse_arm(a, output_root) for a in arms]
    if len(resolved) < 2 and not (perfolds or region_inputs):
        raise InputError("give at least two arms (one is enough with --perfold / --region-input)")
    inputs = {label: path / state.lower() / "input" for label, path in resolved}
    ref_label = resolved[0][0]
    problems = []
    overrides = parse_static_overrides(static_overrides, output_root, inputs)
    if overrides and next_only:
        raise InputError("--static-override checks category.parquet; drop --next-only")
    extras = parse_static_extras(static_extras, output_root, inputs)
    if extras and next_only:
        raise InputError("--static-extra checks the static places; drop --next-only")

    perfold = _parse_label_dirs(perfolds, output_root, inputs, "--perfold")
    regions = _parse_label_dirs(region_inputs, output_root, inputs, "--region-input",
                                allow_perfold=True)
    if (perfold or regions) and next_only:
        raise InputError("--perfold / --region-input check the arm's tables; drop --next-only")
    for lab, d in regions.items():
        if d == PERFOLD and lab not in perfold:
            raise InputError(f"--region-input {lab}=perfold needs --perfold {lab}=ROOT")
        if d != PERFOLD and lab in perfold:
            raise InputError(f"--region-input {lab}: the arm is per fold; pass {lab}=perfold")

    nxt = {lab: read_cols(d / "next.parquet", NEXT_COLS) for lab, d in inputs.items()}
    cat = {} if next_only else {lab: read_cols(d / "category.parquet", CAT_COLS)
                                for lab, d in inputs.items()}
    for lab, path in overrides.items():
        own = cat[lab]
        cat[lab] = read_cols(path, CAT_COLS)
        for f in compare_static_override(lab, own, cat[lab]):
            problems.append(f"[{lab} static override {path}] {f}")
    extra_dims = {}
    for lab, path in extras.items():
        ctx = read_cols(path, ("placeid",))  # placeid only; never the ctx vectors
        extra_dims[lab] = _ctx_dims(path)
        for f in compare_static_extra(lab, cat[lab], ctx):
            problems.append(f"[{lab} static extra {path}] {f}")
    perfold_widths = {}
    for lab, root in perfold.items():
        found, widths = check_perfold(lab, inputs[lab] / "next.parquet",
                                      inputs[lab] / "category.parquet", root, n_folds)
        problems += found
        perfold_widths[lab] = widths
    for lab, d in regions.items():
        if d == PERFOLD:
            for k in range(n_folds):
                problems += check_region(lab, inputs[lab] / "next.parquet",
                                         perfold[lab] / f"fold{k}" / "region_input" / "next.parquet",
                                         perfold_widths[lab].get(k, -1), f"region_input fold{k}")
        else:
            problems += check_region(lab, inputs[lab] / "next.parquet", d / "next.parquet",
                                     _next_width(inputs[lab] / "next.parquet"), "region_input")
    for lab, d in inputs.items():
        extra = "" if next_only else f", category {len(cat[lab])} rows"
        if lab in overrides:
            w_next = _vector_width(d / "next.parquet")
            extra += (f" (static override {overrides[lab]}: {_vector_width(overrides[lab])}-D; "
                      f"next {w_next} vector cols = {w_next // 9}-D x 9)")
        if lab in extras:
            extra += f" (static extra {extras[lab]}: +{extra_dims[lab]}-D ctx)"
        if lab in perfold:
            extra += (f" (perfold {perfold[lab]}: {n_folds} folds, "
                      f"{sorted(set(perfold_widths[lab].values()))}-D)")
        if lab in regions:
            extra += f" (region input {regions[lab]})"
        print(f"{lab}: {d} | next {len(nxt[lab])} rows{extra}")

    for lab in list(inputs)[1:]:
        found = compare_next(ref_label, nxt[ref_label], lab, nxt[lab])
        if not next_only:
            found += compare_category(ref_label, cat[ref_label], lab, cat[lab])
        for f in found:
            problems.append(f"[{ref_label} vs {lab}] {f}")

    if problems:
        print(f"\nMISMATCH ({state}): {len(problems)} problem(s)")
        for p in problems:
            print(p)
        return 1
    what = "next" if next_only else "next + category"
    if overrides:
        what += f" (static overrides: {', '.join(overrides)})"
    if extras:
        what += f" (static extras: {', '.join(extras)})"
    if perfold:
        what += f" (perfold: {', '.join(perfold)} x {n_folds} folds)"
    if regions:
        what += f" (region inputs: {', '.join(regions)})"
    print(f"\nOK ({state}): {len(inputs)} arms paired on {what} (reference {ref_label})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("output_root")
    ap.add_argument("state")
    ap.add_argument("--arms", nargs="+", required=True, help="[label=]path; the first is the reference")
    ap.add_argument("--next-only", action="store_true", help="skip category.parquet")
    ap.add_argument("--static-override", action="append", default=[], metavar="LABEL=DIR",
                    help="arm LABEL's static task reads DIR/category.parquet (train.py "
                         "--static-input-dir DIR); repeatable")
    ap.add_argument("--static-extra", action="append", default=[], metavar="LABEL=DIR",
                    help="arm LABEL's static task carries DIR/ctx.parquet (train.py "
                         "--static-extra-dir DIR): check its placeids cover that arm's static "
                         "places; repeatable")
    ap.add_argument("--perfold", action="append", default=[], metavar="LABEL=ROOT",
                    help="arm LABEL reads ROOT/fold{k}/input/{category,next}.parquet per outer "
                         "fold (train.py --perfold-input-dir ROOT): check every fold's tables "
                         "carry the arm's rows/ids/labels in its order; repeatable")
    ap.add_argument("--region-input", action="append", default=[], metavar="LABEL=DIR|perfold",
                    help="arm LABEL's region slot reads DIR/next.parquet (train.py "
                         "--region-input-dir DIR; 'perfold' = ROOT/fold{k}/region_input/); "
                         "repeatable")
    ap.add_argument("--n-folds", type=int, default=5, help="outer folds of --perfold (default 5)")
    a = ap.parse_args(argv)
    try:
        return check(a.output_root, a.state, a.arms, a.next_only, a.static_override,
                     a.static_extra, a.perfold, a.region_input, a.n_folds)
    except InputError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
