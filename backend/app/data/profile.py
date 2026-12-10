"""Automatic dataset profiling and the data-quality score.

The score is a weighted sum of four ratios, each computed from counts that are shown to the user:

    completeness (40)  cells that are not missing
    validity     (25)  values that fit their column's dominant type and are not placeholders like "N/A"
    uniqueness   (20)  rows that are not exact copies of another row
    consistency  (15)  text values without stray spaces or alternative spellings ("north" / "North ")

Outliers are reported but never lower the score: an unusual value is not necessarily a wrong one.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import polars as pl

from app.data import stats
from app.data.frames import NUMERIC_KINDS, TEMPORAL_KINDS, collect, hidden, json_value, scan, schema_of
from app.data.infer import (
    FORMATTED_NUM_RE,
    NUM_RE,
    PLACEHOLDERS,
    clean,
    is_placeholder,
    parse_iso_date,
    parse_iso_datetime,
    parse_ordered_date,
)

WEIGHTS = {"completeness": 40, "validity": 25, "uniqueness": 20, "consistency": 15}
TOP_VALUES = 10
MAX_DISTINCT_FOR_VARIANTS = 20_000


def _issue(
    code: str, severity: str, message: str, count: int, examples: list[Any] | None = None
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "count": count,
        "examples": examples or [],
    }


def _short(value: Any, limit: int = 80) -> Any:
    value = json_value(value)
    return value[: limit - 1] + "…" if isinstance(value, str) and len(value) > limit else value


def _top_values(lf: pl.LazyFrame, name: str) -> list[dict[str, Any]]:
    df = collect(
        lf.select(name).drop_nulls().group_by(name).agg(pl.len().alias(hidden("n")))
        .sort([hidden("n"), name], descending=[True, False]).limit(TOP_VALUES)
    )  # fmt: skip
    return [{"value": _short(v), "count": int(n)} for v, n in df.iter_rows()]


def _numeric(lf: pl.LazyFrame, name: str, col: dict[str, Any], identifier: bool) -> None:
    c = pl.col(name)
    f = c.cast(pl.Float64)
    row = collect(
        lf.select(
            c.min().alias("min"), c.max().alias("max"), f.mean().alias("mean"), f.std().alias("std"),
            stats.agg_expr("sum", name, col["type"]).alias("sum"),
            (c == 0).sum().alias("zeros"), (c < 0).sum().alias("negatives"), c.count().alias("n"),
        )
    ).row(0, named=True)  # fmt: skip
    col["min"], col["max"] = stats.tidy(row["min"]), stats.tidy(row["max"])
    col["mean"], col["std"] = stats.tidy(row["mean"]), stats.tidy(row["std"])
    col["sum"] = stats.tidy(row["sum"])
    col["zeros"], col["negatives"] = int(row["zeros"] or 0), int(row["negatives"] or 0)
    q = stats.quartiles(lf, name)
    if not q:
        return
    col["q1"], col["median"], col["q3"] = (stats.tidy(v) for v in q)
    col["histogram"] = stats.histogram(lf, name)
    if identifier:
        return
    fence = stats.fences(q[0], q[2])
    if fence is None:
        return
    low, high = fence
    flagged = lf.filter(stats.outlier_expr(name, low, high))
    count = int(collect(flagged.select(pl.len())).item())
    distance = pl.max_horizontal(low - f, f - high)
    examples = (
        collect(flagged.select(c, distance.alias(hidden("d"))).unique().sort(hidden("d"), name, descending=[True, False]).limit(5))[name].to_list()
        if count
        else []
    )  # fmt: skip
    col["outliers"] = {
        "count": count,
        "low": stats.tidy(low),
        "high": stats.tidy(high),
        "examples": [json_value(v) for v in examples],
    }
    if count:
        often = (
            " So many suggest that the column is simply uneven."
            if stats.common_outliers(count, int(row["n"]))
            else ""
        )
        col["issues"].append(
            _issue(
                "outliers",
                "info",
                f"{count:,} unusual value(s) outside {low:,.6g} to {high:,.6g} (1.5 × IQR rule). Unusual does not mean wrong.{often}",
                count,
                col["outliers"]["examples"],
            )
        )


def _temporal(lf: pl.LazyFrame, name: str, col: dict[str, Any]) -> None:
    low, high = collect(lf.select(pl.col(name).min().alias("a"), pl.col(name).max().alias("b"))).row(0)
    if low is None:
        return
    col["min"], col["max"] = json_value(low), json_value(high)
    col["span_days"] = (stats.as_datetime(high) - stats.as_datetime(low)).days
    grain = stats.auto_grain(low, high, col["type"])
    df = collect(
        lf.filter(pl.col(name).is_not_null()).group_by(stats.truncate(name, grain).alias("p"))
        .agg(pl.len().alias("n")).sort("p").limit(200)
    )  # fmt: skip
    col["timeline"] = {
        "grain": grain,
        "periods": [{"label": stats.period_label(p, grain), "count": int(n)} for p, n in df.iter_rows()],
    }


def _text(lf: pl.LazyFrame, name: str, col: dict[str, Any], present: int, unique: int) -> tuple[int, int]:
    """Returns (invalid cells, inconsistent cells)."""
    v = clean(name)
    length = pl.col(name).str.len_chars()
    looks = {
        "number": v.str.contains(NUM_RE),
        "formatted number": v.str.contains(NUM_RE) | v.str.contains(FORMATTED_NUM_RE),
        "date": pl.coalesce(
            parse_iso_date(v), parse_ordered_date(v, "ymd"), parse_ordered_date(v, "dmy"), parse_ordered_date(v, "mdy")
        ).is_not_null()
        | parse_iso_datetime(v).is_not_null(),
    }  # fmt: skip
    placeholder = is_placeholder(v)
    row = collect(
        lf.select(
            length.min().alias("min_len"), length.max().alias("max_len"),
            placeholder.fill_null(False).sum().cast(pl.Int64).alias("placeholders"),
            (v != pl.col(name)).fill_null(False).sum().cast(pl.Int64).alias("padded"),
            *(e.fill_null(False).sum().cast(pl.Int64).alias(k) for k, e in looks.items()),
        )
    ).row(0, named=True)  # fmt: skip
    col["min_length"], col["max_length"] = row["min_len"], row["max_len"]
    invalid = inconsistent = 0
    placeholders = int(row["placeholders"])
    effective = present - placeholders
    if placeholders:
        invalid += placeholders
        examples = collect(lf.filter(placeholder).select(name).unique().sort(name).limit(5))[name].to_list()
        col["issues"].append(_issue("placeholders", "warning", f"{placeholders:,} cell(s) hold a placeholder instead of a real missing value.", placeholders, examples))  # fmt: skip
    dominant = next(
        (k for k in ("number", "date", "formatted number") if effective and 0.8 * effective <= row[k]), None
    )
    if dominant:
        matched = int(row[dominant])
        misfits = effective - matched
        col["looks_like"] = dominant
        if misfits > 0:
            invalid += misfits
            examples = collect(
                lf.filter(pl.col(name).is_not_null() & ~looks[dominant].fill_null(False) & ~placeholder).select(name)
                .unique().sort(name).limit(5)
            )[name].to_list()  # fmt: skip
            what = "numbers" if "number" in dominant else "dates"
            col["issues"].append(_issue("invalid_values", "warning", f"{misfits:,} value(s) are not {what}, unlike the rest of the column.", misfits, [_short(e) for e in examples]))  # fmt: skip
        else:
            col["issues"].append(_issue("convertible", "info", f"Every value looks like a {dominant}. Convert the column to analyse it.", 0))  # fmt: skip
    padded = int(row["padded"])
    if padded:
        col["issues"].append(
            _issue("padding", "info", f"{padded:,} value(s) start or end with spaces.", padded)
        )
    if unique <= MAX_DISTINCT_FOR_VARIANTS and not dominant:
        raw, text = pl.col("raw"), pl.col("raw").str.strip_chars()
        # Only fixed column names from here on, so the dataset's own names cannot collide with them.
        counts = lf.select(pl.col(name).alias("raw")).drop_nulls().group_by("raw").agg(pl.len().alias("n"))
        keyed = counts.with_columns(
            text.str.to_lowercase().alias("key"),
            (text != raw).alias("pad"),
            ((text == text.str.to_lowercase()) | (text == text.str.to_uppercase())).alias("one_case"),
        )
        # The most common spelling wins. On a tie: no stray spaces, then ordinary capitalisation.
        order = pl.struct(-pl.col("n").cast(pl.Int64), "pad", "one_case", "raw")
        ranked = keyed.with_columns(
            pl.len().over("key").alias("variants"), order.rank("ordinal").over("key").alias("rank")
        ).with_columns(text.filter(pl.col("rank") == 1).first().over("key").alias("main"))
        flagged = collect(
            ranked.filter(pl.col("pad") | ((pl.col("variants") > 1) & (pl.col("rank") > 1)))
            .sort("n", "raw", descending=[True, False])
        )  # fmt: skip
        inconsistent = int(flagged["n"].sum() or 0)
        spelled = flagged.filter(pl.col("variants") > 1)
        if spelled.height:
            n = int(spelled["n"].sum())
            # Both the raw and the trimmed spelling, so that the step works before and after "Trim spaces".
            pairs = [
                (x, main)
                for found, main in spelled.select("raw", "main").rows()[:100]
                for x in (found, found.strip())
            ]
            col["respell"] = {x: main for x, main in pairs if x != main}
            col["issues"].append(
                _issue(
                    "variants",
                    "warning",
                    f"{n:,} value(s) differ from another value only by upper/lower case or spaces.",
                    n,
                    [_short(x) for x in spelled["raw"].to_list()[:5]],
                )
            )
    else:
        inconsistent = padded
    return invalid, inconsistent


def _component(key: str, label: str, good: int, total: int, explanation: str) -> dict[str, Any]:
    ratio = good / total if total else 1.0
    return {
        "key": key,
        "label": label,
        "weight": WEIGHTS[key],
        "ratio": round(ratio, 6),
        "points": round(WEIGHTS[key] * ratio, 2),
        "explanation": explanation,
    }


def build_profile(path: Path, progress: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    lf = scan(path)
    schema = schema_of(lf)
    names = list(schema)
    rows = int(collect(lf.select(pl.len())).item())
    report = progress or (lambda _f, _s: None)

    missing: dict[str, int] = {}
    unique: dict[str, int] = {}
    for start in range(0, len(names), 8):
        batch = names[start : start + 8]
        exprs = []
        for i, n in enumerate(batch):
            exprs.append(pl.col(n).null_count().cast(pl.Int64).alias(f"m{i}"))
            exprs.append(pl.col(n).drop_nulls().n_unique().cast(pl.Int64).alias(f"u{i}"))
        row = collect(lf.select(exprs)).row(0, named=True)
        for i, n in enumerate(batch):
            missing[n], unique[n] = int(row[f"m{i}"]), int(row[f"u{i}"])

    report(0.1, "Looking for duplicate rows")
    distinct_rows = int(collect(lf.unique().select(pl.len())).item()) if rows else 0
    duplicates = rows - distinct_rows

    columns: list[dict[str, Any]] = []
    invalid_total = inconsistent_total = 0
    for index, name in enumerate(names):
        report(0.2 + 0.75 * index / max(len(names), 1), f"Profiling “{name[:60]}”")
        kind = schema[name]
        present = rows - missing[name]
        identifier = (
            kind in ("integer", "text") and present > 20 and unique[name] == present and missing[name] == 0
        )
        col: dict[str, Any] = {
            "name": name,
            "type": kind,
            "missing": missing[name],
            "missing_pct": round(100 * missing[name] / rows, 2) if rows else 0,
            "unique": unique[name],
            "unique_pct": round(100 * unique[name] / present, 2) if present else 0,
            "identifier": identifier,
            "issues": [],
        }
        if missing[name] == rows and rows:
            col["issues"].append(_issue("empty", "warning", "The column has no values.", rows))
        elif missing[name]:
            pct = 100 * missing[name] / rows
            shown = f"{pct:.1f}" if pct >= 0.1 else "<0.1"
            col["issues"].append(_issue("missing", "warning" if pct >= 5 else "info", f"{missing[name]:,} missing value(s) ({shown}%).", missing[name]))  # fmt: skip
        if unique[name] == 1 and present > 1:
            col["issues"].append(_issue("constant", "info", "Every value is the same.", present))
        if present:
            if kind in NUMERIC_KINDS:
                _numeric(lf, name, col, identifier)
            elif kind in TEMPORAL_KINDS:
                _temporal(lf, name, col)
            elif kind == "text":
                bad, messy = _text(lf, name, col, present, unique[name])
                invalid_total += bad
                inconsistent_total += messy
            if not identifier and kind not in TEMPORAL_KINDS:
                col["top_values"] = _top_values(lf, name)
        columns.append(col)

    cells = rows * len(names)
    missing_cells = sum(missing.values())
    filled = cells - missing_cells
    text_cells = sum(rows - missing[n] for n in names if schema[n] == "text")
    components = [
        _component("completeness", "Completeness", filled, cells, f"{missing_cells:,} of {cells:,} cells are missing."),
        _component("validity", "Validity", filled - invalid_total, filled, f"{invalid_total:,} of {filled:,} values do not fit their column's type or are placeholders."),
        _component("uniqueness", "Uniqueness", distinct_rows, rows, f"{duplicates:,} of {rows:,} rows are exact copies of another row."),
        _component("consistency", "Consistency", text_cells - inconsistent_total, text_cells, f"{inconsistent_total:,} of {text_cells:,} text values have stray spaces or a different spelling of the same value."),
    ]  # fmt: skip
    score = math.floor(sum(c["points"] for c in components) + 1e-9) if rows else None
    report(1.0, "Finishing")
    return {
        "rows": rows,
        "columns_count": len(names),
        "cells": cells,
        "missing_cells": missing_cells,
        "duplicate_rows": duplicates,
        "invalid_values": invalid_total,
        "inconsistent_values": inconsistent_total,
        "outlier_values": sum((c.get("outliers") or {}).get("count", 0) for c in columns),
        "quality": {
            "score": score,
            "components": components,
            "method": "Each part is a share of good cells or rows multiplied by its weight; the points add up to at most 100 and are rounded down. Outliers are reported but do not lower the score.",
        },
        "columns": columns,
        "suggestions": _suggestions(columns, duplicates),
    }


def _suggestions(columns: list[dict[str, Any]], duplicates: int) -> list[dict[str, Any]]:
    """Ready-made cleaning steps. They are only proposals: the user previews and applies them."""
    out: list[dict[str, Any]] = []

    def add(title: str, reason: str, operation: dict[str, Any]) -> None:
        out.append({"title": title, "reason": reason, "operation": operation})

    if duplicates:
        add("Remove duplicate rows", f"{duplicates:,} row(s) are exact copies of another row.", {"op": "remove_duplicates", "columns": [], "keep": "first"})  # fmt: skip
    by_code: dict[str, list[str]] = {}
    for c in columns:
        for issue in c["issues"]:
            by_code.setdefault(issue["code"], []).append(c["name"])
    if names := by_code.get("placeholders"):
        found = {str(e).strip() for c in columns for i in c["issues"] if i["code"] == "placeholders" for e in i["examples"]}  # fmt: skip
        tokens = sorted(t for t in found if t.lower() in PLACEHOLDERS)
        add("Turn placeholders into missing values", f"Found in {len(names)} column(s).", {"op": "mark_missing", "columns": names, "tokens": tokens or ["N/A"]})  # fmt: skip
    if names := by_code.get("padding"):
        add("Trim spaces", f"{len(names)} column(s) have values with leading or trailing spaces.", {"op": "normalise", "columns": names, "method": "trim"})  # fmt: skip
    for c in columns:
        if mapping := c.pop("respell", None):
            add(f"Unify spellings in “{c['name']}”", "Some values differ only by upper/lower case or spaces. They become the most common spelling.", {"op": "replace_values", "column": c["name"], "replacements": mapping})  # fmt: skip
    if names := by_code.get("empty"):
        if len(names) < len(columns):
            add("Remove empty columns", f"{len(names)} column(s) have no values.", {"op": "remove_columns", "columns": names})  # fmt: skip
    for c in columns:
        if any(i["code"] == "convertible" for i in c["issues"]):
            to = "date" if c.get("looks_like") == "date" else "decimal"
            add(f"Convert “{c['name']}” to {to}", "Every value fits. Check the format options before applying.", {"op": "change_type", "column": c["name"], "to": to, "on_error": "fail"})  # fmt: skip
    return out[:12]
