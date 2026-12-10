"""The analysis engine behind the analyst chat and the reports.

A question is turned into a *plan*: one to four operations from the allowlist below, with validated arguments.
Plans never contain code, SQL or expressions. Every operation returns a table computed from the records, short
factual sentences derived from that table, and notes about anything excluded, so an answer can always be traced
back to numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Annotated, Any, Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.data import stats
from app.data.charts import Grain, partial_ends, partial_period_notes
from app.data.filters import Condition, combined, missing_in_conditions
from app.data.frames import (
    NUMERIC_KINDS,
    TEMPORAL_KINDS,
    DataError,
    collect,
    hidden,
    json_value,
    require_columns,
    require_numeric,
    scan,
    schema_of,
)

ColumnName = Annotated[str, Field(min_length=1, max_length=300)]
Agg = Literal["count", "sum", "mean", "median", "min", "max", "count_distinct", "std"]
MAX_RECORDS = 20
MAX_GROUPS = 50


class Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Filtered(Op):
    filters: list[Condition] = Field(default_factory=list, max_length=10)
    match: Literal["all", "any"] = "all"


class Metric(Op):
    agg: Agg
    column: ColumnName | None = None

    def label(self) -> str:
        return stats.agg_label(self.agg, self.column)


class GroupKey(Op):
    column: ColumnName
    grain: Grain | None = None


class Overview(Op):
    op: Literal["overview"]


class Aggregate(Filtered):
    op: Literal["aggregate"]
    group_by: list[GroupKey] = Field(default_factory=list, max_length=2)
    metrics: list[Metric] = Field(min_length=1, max_length=4)
    descending: bool = True
    limit: int = Field(default=10, ge=1, le=MAX_GROUPS)


class Trend(Filtered):
    op: Literal["trend"]
    date_column: ColumnName
    metric: Metric
    grain: Grain = "auto"


class Describe(Filtered):
    op: Literal["describe"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=12)


class Missing(Op):
    op: Literal["missing"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=300)


class Duplicates(Op):
    op: Literal["duplicates"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=20)


class Outliers(Filtered):
    op: Literal["outliers"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=20)


class Correlation(Filtered):
    op: Literal["correlation"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=8)


class Distribution(Filtered):
    op: Literal["distribution"]
    column: ColumnName


class Records(Filtered):
    op: Literal["records"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=12)
    sort_by: ColumnName | None = None
    descending: bool = True
    limit: int = Field(default=10, ge=1, le=MAX_RECORDS)


Query = Annotated[
    Overview
    | Aggregate
    | Trend
    | Describe
    | Missing
    | Duplicates
    | Outliers
    | Correlation
    | Distribution
    | Records,
    Field(discriminator="op"),
]
QUERY: TypeAdapter[Any] = TypeAdapter(Query)  # type: ignore[arg-type]
OPERATIONS = (
    "overview", "aggregate", "trend", "describe", "missing", "duplicates", "outliers", "correlation",
    "distribution", "records",
)  # fmt: skip


def parse_query(raw: Any) -> Any:
    try:
        return QUERY.validate_python(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"][1:])
        raise DataError(
            f"The analysis step is not valid{f' ({where})' if where else ''}: {first['msg']}"
        ) from exc


@dataclass
class Result:
    op: str
    title: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    chart: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "op": self.op, "title": self.title, "columns": self.columns, "rows": self.rows,
            "facts": self.facts, "notes": self.notes, "chart": self.chart,
        }  # fmt: skip


def fmt(value: Any) -> str:
    """Numbers for sentences: thousands separators and at most two decimals (more for small values)."""
    if value is None:
        return "no value"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return f"{int(value):,}"
        if abs(value) >= 1e15 or 0 < abs(value) < 1e-4:
            return f"{value:.4g}"
        return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.4g}"
    return str(json_value(value))


def pct(part: float, whole: float) -> str:
    share = 100 * part / whole if whole else 0.0
    return "<0.1%" if 0 < share < 0.1 else f"{share:.1f}%"


class Engine:
    """Runs validated queries against one immutable dataset version."""

    def __init__(self, path: Path, profile: dict[str, Any]) -> None:
        self.path = path
        self.profile = profile
        self.base = scan(path)
        self.schema = schema_of(self.base)
        self.total = int(profile["rows"])
        self.by_name = {c["name"]: c for c in profile["columns"]}

    def run(self, query: Any) -> dict[str, Any]:
        handler = getattr(self, f"_{query.op}")
        result: Result = handler(query)
        return result.as_dict()

    # -- helpers
    def _select(self, q: Filtered, out: Result) -> tuple[pl.LazyFrame, int]:
        expr = combined(q.filters, self.schema, q.match)
        if expr is None:
            return self.base, self.total
        lf = self.base.filter(expr)
        rows = int(collect(lf.select(pl.len())).item())
        joiner = " and " if q.match == "all" else " or "
        out.notes.append(f"Filter: {joiner.join(c.label() for c in q.filters)} — {rows:,} of {self.total:,} rows match.")  # fmt: skip
        missing = missing_in_conditions(q.filters)
        if missing is not None:
            n = int(collect(self.base.select(missing.sum().cast(pl.Int64))).item() or 0)
            if n:
                out.notes.append(f"{n:,} row(s) have a missing value in a filtered column; they do not match the comparison.")  # fmt: skip
        return lf, rows

    def _metric(self, metric: Metric, lf: pl.LazyFrame, out: Result) -> pl.Expr:
        if metric.agg == "count":
            metric.column = None
            return stats.agg_expr("count", None, None)
        if not metric.column:
            raise DataError(f"“{metric.agg}” needs a column.")
        require_columns(self.schema, [metric.column])
        kind = self.schema[metric.column]
        if metric.agg in ("min", "max") and kind in TEMPORAL_KINDS:
            pass
        elif metric.agg != "count_distinct":
            require_numeric(self.schema, metric.column, f"“{stats.AGG_LABELS[metric.agg].lower()}”")
        n = int(collect(lf.select(pl.col(metric.column).null_count().cast(pl.Int64))).item())
        if n:
            text = f"{n:,} row(s) have no “{metric.column}” value and are not part of “{metric.label()}”."
            if text not in out.notes:
                out.notes.append(text)
        return stats.agg_expr(metric.agg, metric.column, kind)

    def _numeric_columns(self, wanted: list[str], purpose: str, limit: int) -> list[str]:
        if wanted:
            for c in wanted:
                require_numeric(self.schema, c, purpose)
            return list(dict.fromkeys(wanted))[:limit]
        names = [
            n for n, k in self.schema.items() if k in NUMERIC_KINDS and not self.by_name[n]["identifier"]
        ]
        if not names:
            raise DataError("The dataset has no numeric columns for this analysis.")
        return names[:limit]

    # -- operations
    def _overview(self, _q: Overview) -> Result:
        p = self.profile
        out = Result("overview", "Dataset overview", ["Column", "Type", "Missing", "Unique"])
        out.rows = [[c["name"], c["type"], c["missing"], c["unique"]] for c in p["columns"][:60]]
        if len(p["columns"]) > 60:
            out.notes.append(f"Showing 60 of {len(p['columns'])} columns.")
        out.facts.append(f"The dataset has {p['rows']:,} rows and {p['columns_count']:,} columns.")
        out.facts.append(f"{p['missing_cells']:,} of {p['cells']:,} cells are missing and {p['duplicate_rows']:,} rows are exact duplicates.")  # fmt: skip
        if p["quality"]["score"] is not None:
            out.facts.append(f"The data-quality score is {p['quality']['score']} out of 100.")
        return out

    def _aggregate(self, q: Aggregate) -> Result:
        title = ", ".join(m.label() for m in q.metrics)
        out = Result("aggregate", title)
        lf, rows = self._select(q, out)
        if rows == 0:
            out.facts.append("No rows match, so there is nothing to calculate.")
            return out
        exprs = [self._metric(m, lf, out).alias(f"m{i}") for i, m in enumerate(q.metrics)]
        labels = [m.label() for m in q.metrics]
        if not q.group_by:
            values = [stats.tidy(v) for v in collect(lf.select(exprs)).row(0)]
            out.columns, out.rows = labels, [values]
            scope = "among the matching rows" if q.filters else "across all rows"
            out.facts = [f"{label} {scope}: {fmt(v)}." for label, v in zip(labels, values, strict=True)]
            return out
        keys, names, grains = [], [], []
        for i, g in enumerate(q.group_by):
            require_columns(self.schema, [g.column])
            kind = self.schema[g.column]
            grain = None
            if kind in TEMPORAL_KINDS and g.grain:
                grain = self._grain(lf, g.column, g.grain)
                if grain is None:
                    raise DataError(f"“{g.column}” has no dates in the selected rows.")
            elif g.grain and g.grain != "auto":
                raise DataError(f"“{g.column}” is not a date column, so it cannot be grouped by {g.grain}.")
            keys.append((stats.truncate(g.column, grain) if grain else pl.col(g.column)).alias(f"k{i}"))
            names.append(f"{g.column} ({grain})" if grain else g.column)
            grains.append(grain)
        if len({g.column for g in q.group_by}) < len(q.group_by):
            raise DataError("Group by two different columns.")
        out.title = f"{title} by {' and '.join(names)}"
        key_names = [f"k{i}" for i in range(len(keys))]
        grouped = lf.group_by(keys).agg(exprs)
        n_groups, total = collect(
            grouped.select(pl.len().alias("n"), _sum("m0", q.metrics[0]).alias("t"))
        ).row(0)
        top = collect(
            grouped.sort(["m0", *key_names], descending=[q.descending, *[False] * len(keys)], nulls_last=True).limit(q.limit + 1)
        )  # fmt: skip
        shown = top.head(q.limit)

        def key_label(value: Any, grain: str | None) -> Any:
            if value is None:
                return stats.MISSING_LABEL
            return stats.period_label(value, grain) if grain else json_value(value)

        first = q.metrics[0]
        shares = (
            first.agg in ("count", "sum") and total is not None and total > 0 and self._no_negative(grouped)
        )
        out.columns = [*names, *labels] + (["Share %"] if shares else [])
        for row in shown.iter_rows():
            cells = [key_label(v, g) for v, g in zip(row[: len(keys)], grains, strict=True)]
            values = [stats.tidy(v) for v in row[len(keys) :]]
            share = [round(100 * float(row[len(keys)] or 0) / float(total), 1)] if shares else []
            out.rows.append([*cells, *values, *share])
        if n_groups > len(out.rows):
            out.notes.append(f"Showing {len(out.rows)} of {n_groups:,} groups.")
        for g in q.group_by:
            if self.schema[g.column] == "text" and (warning := stats.spelling_note(lf, g.column)):
                out.notes.append(warning)
        self._aggregate_facts(q, out, top, labels[0], total if shares else None, int(n_groups), len(keys))
        if len(q.group_by) == 1 and grains[0] is None and first.agg != "std" and q.descending:
            out.chart = {
                "type": "bar", "x": q.group_by[0].column, "y": first.column, "aggregation": first.agg,
                "filters": [c.model_dump(exclude_none=True) for c in q.filters], "match": q.match,
                "limit": max(2, min(q.limit, 20)),
            }  # fmt: skip
        return out

    def _no_negative(self, grouped: pl.LazyFrame) -> bool:
        low = collect(grouped.select(pl.col("m0").min())).item()
        return low is None or low >= 0

    def _aggregate_facts(
        self, q: Aggregate, out: Result, top: pl.DataFrame, label: str, total: Any, groups: int, n_keys: int
    ) -> None:
        if not out.rows or out.rows[0][n_keys] is None:
            out.facts.append("No group has a value to compare.")
            return

        def name(row: list[Any]) -> str:
            return " / ".join(str(v) for v in row[:n_keys])

        best = out.rows[0]
        word = "highest" if q.descending else "lowest"
        leaders = [r for r in out.rows if r[n_keys] == best[n_keys]]
        share = f" ({pct(float(best[n_keys]), float(total))} of the total)" if total else ""
        metric = label[0].lower() + label[1:]
        if groups == 1:
            out.facts.append(f"There is only one group, {name(best)}, with {metric} {fmt(best[n_keys])}.")
        elif len(leaders) > 1:
            tied = top.filter(pl.col("m0") == top["m0"][0]).height
            extra = " or more" if tied > q.limit else ""
            out.facts.append(f"{len(leaders)}{extra} groups tie for the {word} {metric} ({fmt(best[n_keys])}): {', '.join(name(r) for r in leaders[:5])}.")  # fmt: skip
        else:
            out.facts.append(f"{name(best)} has the {word} {metric}: {fmt(best[n_keys])}{share}.")
            if len(out.rows) > 1 and out.rows[1][n_keys] is not None:
                second = out.rows[1]
                share = f" ({pct(float(second[n_keys]), float(total))})" if total else ""
                out.facts.append(f"{name(second)} is second with {fmt(second[n_keys])}{share}.")
        if groups > 2 and len(out.rows) == groups and out.rows[-1][n_keys] is not None:
            last = out.rows[-1]
            if last[n_keys] != best[n_keys]:
                other = "lowest" if q.descending else "highest"
                out.facts.append(f"{name(last)} has the {other}: {fmt(last[n_keys])}.")
        if total:
            out.facts.append(f"The total over all {groups:,} groups is {fmt(stats.tidy(total))}.")

    def _grain(self, lf: pl.LazyFrame, column: str, requested: str) -> str | None:
        low, high = collect(lf.select(pl.col(column).min().alias("a"), pl.col(column).max().alias("b"))).row(
            0
        )
        if low is None:
            return None
        kind = self.schema[column]
        if requested != "auto":
            if requested == "hour" and kind == "date":
                raise DataError(f"“{column}” has no time of day. Choose day or longer.")
            return requested
        return stats.auto_grain(low, high, kind)

    def _trend(self, q: Trend) -> Result:
        require_columns(self.schema, [q.date_column])
        if self.schema[q.date_column] not in TEMPORAL_KINDS:
            raise DataError(f"“{q.date_column}” is not a date column, so changes over time cannot be calculated. Convert it in Clean → Change type.")  # fmt: skip
        out = Result("trend", f"{q.metric.label()} over time")
        lf, rows = self._select(q, out)
        undated = int(collect(lf.select(pl.col(q.date_column).null_count().cast(pl.Int64))).item())
        if undated:
            out.notes.append(f"{undated:,} row(s) have no “{q.date_column}” and are excluded.")
        lf = lf.filter(pl.col(q.date_column).is_not_null())
        grain = self._grain(lf, q.date_column, q.grain) if rows > undated else None
        if grain is None:
            out.facts.append("No dated rows match, so there is no trend to calculate.")
            return out
        low, high = collect(lf.select(pl.col(q.date_column).min().alias("a"), pl.col(q.date_column).max().alias("b"))).row(0)  # fmt: skip
        expr = self._metric(q.metric, lf, out)
        df = collect(
            lf.group_by(stats.truncate(q.date_column, grain).alias("p")).agg(expr.alias("v")).sort("p")
        )
        found = {stats.as_datetime(p): stats.tidy(v) for p, v in df.iter_rows()}
        periods = stats.period_range(min(found), max(found), grain)
        empty = 0 if q.metric.agg in ("count", "count_distinct") else None
        series = [(stats.period_label(p, grain), found.get(p, empty)) for p in periods]
        out.title = f"{q.metric.label()} by {grain}"
        out.columns = [grain.capitalize(), q.metric.label(), "Change %"]
        previous: float | None = None
        table: list[list[Any]] = []
        for label, value in series:
            number = float(value) if isinstance(value, int | float) else None
            change = (
                round(100 * (number - previous) / abs(previous), 1)
                if number is not None and previous
                else None
            )
            table.append([label, value, change])
            previous = number
        out.rows = table[-MAX_GROUPS:]
        if len(table) > MAX_GROUPS:
            out.notes.append(f"The table shows the last {MAX_GROUPS} of {len(table):,} {grain}s; the facts use all of them.")  # fmt: skip
        gaps = len(periods) - len(found)
        if gaps:
            out.notes.append(f"{gaps:,} {grain}(s) in the range have no rows" + (" and count as 0." if empty == 0 else "; they have no value."))  # fmt: skip
        out.notes += partial_period_notes(low, high, grain)
        self._trend_facts(out, series, partial_ends(low, high, grain), grain, q.metric.label())
        if q.metric.agg != "std":
            out.chart = {
                "type": "time_series", "x": q.date_column, "y": q.metric.column, "aggregation": q.metric.agg, "grain": grain,
                "filters": [c.model_dump(exclude_none=True) for c in q.filters], "match": q.match,
            }  # fmt: skip
        return out

    def _trend_facts(
        self, out: Result, series: list[tuple[str, Any]], partial: tuple[bool, bool], grain: str, label: str
    ) -> None:
        # Incomplete first/last periods would look like a rise or a drop, so comparisons skip them.
        complete = series[1 if partial[0] else 0 : len(series) - (1 if partial[1] else 0)]
        points = [(p, float(v)) for p, v in complete if isinstance(v, int | float)]
        out.facts.append(
            f"The data covers {len(series):,} {grain}(s), from {series[0][0]} to {series[-1][0]}."
        )
        if len(points) < 2:
            out.facts.append(
                f"There are fewer than two complete {grain}s, so no change over time can be stated."
            )
            return
        (first_p, first_v), (last_p, last_v) = points[0], points[-1]
        metric = label[0].lower() + label[1:]
        if first_v:
            change = 100 * (last_v - first_v) / abs(first_v)
            verb = "rose" if change > 0 else "fell" if change < 0 else "did not change"
            by = f" by {abs(change):.1f}%" if change else ""
            out.facts.append(f"{metric[0].upper() + metric[1:]} {verb}{by} between {first_p} ({fmt(first_v)}) and {last_p} ({fmt(last_v)}).")  # fmt: skip
        else:
            out.facts.append(f"{metric[0].upper() + metric[1:]} went from {fmt(first_v)} in {first_p} to {fmt(last_v)} in {last_p}.")  # fmt: skip
        peak, trough = max(points, key=lambda p: p[1]), min(points, key=lambda p: p[1])
        if peak[1] != trough[1]:
            out.facts.append(f"The highest {grain} is {peak[0]} with {fmt(peak[1])}; the lowest is {trough[0]} with {fmt(trough[1])}.")  # fmt: skip
        line = stats.linear_trend([v for _, v in points])
        if line:
            if line["direction"] == "no clear trend":
                out.facts.append(
                    f"The values go up and down without a clear overall trend (R² = {line['r2']:.2f})."
                )
            else:
                out.facts.append(f"The overall trend is {line['direction']}: about {fmt(abs(line['slope']))} per {grain} on a straight-line fit (R² = {line['r2']:.2f}).")  # fmt: skip

    def _describe(self, q: Describe) -> Result:
        names = self._numeric_columns(q.columns, "Summary statistics", 12)
        out = Result("describe", "Summary statistics", ["Column", "Values", "Missing", "Mean", "Median", "Std dev", "Min", "Max", "Sum"])  # fmt: skip
        lf, rows = self._select(q, out)
        if rows == 0:
            out.facts.append("No rows match, so there is nothing to calculate.")
            return out
        for name in names:
            kind = self.schema[name]
            col = pl.col(name)
            row = collect(
                lf.select(
                    col.count().cast(pl.Int64).alias("n"), col.null_count().cast(pl.Int64).alias("miss"), col.mean().alias("mean"),
                    col.median().alias("med"), col.std().alias("std"), col.min().alias("min"), col.max().alias("max"),
                    stats.agg_expr("sum", name, kind).alias("sum"),
                )
            ).row(0)  # fmt: skip
            values = [stats.tidy(v) for v in row]
            out.rows.append([name, *values])
            if values[0]:
                out.facts.append(f"{name}: average {fmt(values[2])}, median {fmt(values[3])}, from {fmt(values[5])} to {fmt(values[6])}.")  # fmt: skip
            else:
                out.facts.append(f"{name} has no values in these rows.")
        return out

    def _missing(self, q: Missing) -> Result:
        require_columns(self.schema, q.columns)
        out = Result("missing", "Missing values", ["Column", "Missing", "Missing %"])
        names = q.columns or list(self.schema)
        ranked = sorted((self.by_name[n] for n in names), key=lambda c: (-c["missing"], c["name"]))
        affected = [c for c in ranked if c["missing"]]
        out.rows = [[c["name"], c["missing"], c["missing_pct"]] for c in (ranked if q.columns else affected)[:MAX_GROUPS]]  # fmt: skip
        if not affected:
            out.facts.append("No values are missing" + (" in these columns." if q.columns else " in the whole dataset."))  # fmt: skip
        else:
            expr = pl.any_horizontal([pl.col(n).is_null() for n in names])
            n = int(collect(self.base.select(expr.sum().cast(pl.Int64))).item())
            scope = "these columns" if q.columns else "at least one column"
            out.facts.append(
                f"{n:,} of {self.total:,} records ({pct(n, self.total)}) have a missing value in {scope}."
            )
            worst = affected[0]
            out.facts.append(f"“{worst['name']}” has the most missing values: {worst['missing']:,} ({pct(worst['missing'], self.total)}).")  # fmt: skip
            if not q.columns:
                out.facts.append(f"{len(affected):,} of {len(names):,} columns have missing values.")
        placeholders = sum(i["count"] for c in ranked for i in c["issues"] if i["code"] == "placeholders")
        if placeholders:
            out.notes.append(f"Another {placeholders:,} text cell(s) hold placeholders such as “N/A”. They are not counted as missing until you clean them.")  # fmt: skip
        return out

    def _duplicates(self, q: Duplicates) -> Result:
        require_columns(self.schema, q.columns)
        names = q.columns or list(self.schema)
        out = Result("duplicates", "Duplicate rows", ["Measure", "Rows"])
        if self.total == 0:
            out.facts.append("The dataset has no rows.")
            return out
        counts = self.base.select(names).group_by(names).agg(pl.len().alias(hidden("count")))
        distinct, repeated, involved = collect(
            counts.select(
                pl.len().alias("a"), (pl.col(hidden("count")) > 1).sum().alias("b"),
                pl.col(hidden("count")).filter(pl.col(hidden("count")) > 1).sum().alias("c"),
            )
        ).row(0)  # fmt: skip
        surplus = self.total - int(distinct)
        what = (
            f"the same {', '.join(f'“{c}”' for c in q.columns)}"
            if q.columns
            else "identical values in every column"
        )
        out.rows = [["Rows", self.total], ["Distinct", int(distinct)], ["Surplus copies", surplus], ["Values that repeat", int(repeated)]]  # fmt: skip
        if surplus:
            out.facts.append(f"{surplus:,} row(s) repeat an earlier row with {what}; {int(involved or 0):,} rows belong to {int(repeated):,} repeated group(s).")  # fmt: skip
        else:
            out.facts.append(f"There are no rows with {what}.")
        return out

    def _outliers(self, q: Outliers) -> Result:
        names = self._numeric_columns(q.columns, "Outlier detection", 20)
        out = Result("outliers", "Unusual values", ["Column", "Unusual", "Usual range from", "Usual range to", "Examples"])  # fmt: skip
        lf, rows = self._select(q, out)
        out.notes.append("Unusual means outside Q1 − 1.5 × IQR to Q3 + 1.5 × IQR. Such values are not necessarily wrong.")  # fmt: skip
        if rows == 0:
            out.facts.append("No rows match, so there is nothing to check.")
            return out
        found = 0
        for name in names:
            q3 = stats.quartiles(lf, name)
            fence = stats.fences(q3[0], q3[2]) if q3 else None
            if fence is None:
                out.notes.append(f"“{name}” has too little variation for this check.")
                continue
            low, high = fence
            flagged = lf.filter(stats.outlier_expr(name, low, high))
            n = int(collect(flagged.select(pl.len())).item())
            if stats.common_outliers(n, int(collect(lf.select(pl.col(name).count())).item())):
                out.notes.append(f"More than 5% of “{name}” lies outside its usual range, so its values are probably just uneven.")  # fmt: skip
            f = pl.col(name).cast(pl.Float64)
            extreme = collect(
                flagged.select(pl.col(name), pl.max_horizontal(low - f, f - high).alias(hidden("d"))).unique()
                .sort([hidden("d"), name], descending=[True, False]).limit(5)
            )[name].to_list()  # fmt: skip
            out.rows.append(
                [name, n, stats.tidy(low), stats.tidy(high), ", ".join(fmt(v) for v in extreme) or "—"]
            )
            if n:
                found += 1
                out.facts.append(f"{name} has {n:,} unusual value(s) outside {fmt(stats.tidy(low))} to {fmt(stats.tidy(high))}; the most extreme is {fmt(extreme[0])}.")  # fmt: skip
        out.rows.sort(key=lambda r: -r[1])
        if not found and out.rows:
            out.facts.append("No unusual values were found in the checked numeric columns.")
        elif not out.rows:
            out.facts.append("No column has enough variation to check for unusual values.")
        return out

    def _correlation(self, q: Correlation) -> Result:
        names = self._numeric_columns(q.columns, "Correlation", 8)
        if len(names) < 2:
            raise DataError("A correlation needs at least two numeric columns.")
        out = Result("correlation", "Relationships between numeric columns", ["Column A", "Column B", "Correlation r", "Rows"])  # fmt: skip
        lf, _rows = self._select(q, out)
        scored: list[tuple[str, str, float, int]] = []
        for a, b in combinations(names, 2):
            r, n = stats.pearson(lf, a, b)
            if r is None:
                out.notes.append(f"“{a}” and “{b}” cannot be compared (too few rows or no variation).")
                continue
            scored.append((a, b, round(r, 3), n))
        scored.sort(key=lambda s: (-abs(s[2]), s[0], s[1]))
        out.rows = [list(s) for s in scored]
        for a, b, r, n in scored[:3]:
            strength = "strong" if abs(r) >= 0.7 else "moderate" if abs(r) >= 0.4 else "weak" if abs(r) >= 0.2 else "negligible"  # fmt: skip
            sign = "positive" if r > 0 else "negative"
            out.facts.append(f"{a} and {b} have a {strength} {sign if strength != 'negligible' else 'linear'} relationship (r = {r:.3f}, {n:,} rows).")  # fmt: skip
        if not scored:
            out.facts.append("No pair of columns has enough data to calculate a correlation.")
        else:
            a, b = scored[0][0], scored[0][1]
            out.chart = {"type": "scatter", "x": a, "y": b, "filters": [c.model_dump(exclude_none=True) for c in q.filters], "match": q.match}  # fmt: skip
        out.notes.append("Correlation measures straight-line association. It does not show that one column causes the other.")  # fmt: skip
        return out

    def _distribution(self, q: Distribution) -> Result:
        require_columns(self.schema, [q.column])
        kind = self.schema[q.column]
        out = Result("distribution", f"Distribution of {q.column}")
        lf, rows = self._select(q, out)
        present = rows - int(collect(lf.select(pl.col(q.column).null_count().cast(pl.Int64))).item())
        if rows - present:
            out.notes.append(f"{rows - present:,} row(s) have no “{q.column}” value and are excluded.")
        if not present:
            out.facts.append(f"“{q.column}” has no values in these rows.")
            return out
        chart = {
            "x": q.column,
            "filters": [c.model_dump(exclude_none=True) for c in q.filters],
            "match": q.match,
        }
        if kind in NUMERIC_KINDS:
            out.columns = ["From", "To", "Rows"]
            out.rows = [[b["from"], b["to"], b["count"]] for b in stats.histogram(lf, q.column)]
            quart = stats.quartiles(lf, q.column)
            assert quart is not None
            low, mid, high = (stats.tidy(v) for v in quart)
            out.facts.append(
                f"Half of the values lie between {fmt(low)} and {fmt(high)}; the median is {fmt(mid)}."
            )
            top = max(out.rows, key=lambda r: r[2])
            out.facts.append(f"The fullest range is {fmt(top[0])} to {fmt(top[1])} with {top[2]:,} of {present:,} values ({pct(top[2], present)}).")  # fmt: skip
            out.chart = {"type": "histogram", **chart}
            return out
        df = collect(
            lf.select(q.column).drop_nulls().group_by(q.column).agg(pl.len().alias(hidden("n")))
            .sort([hidden("n"), q.column], descending=[True, False])
        )  # fmt: skip
        out.columns = [q.column, "Rows", "Share %"]
        out.rows = [[json_value(v), int(n), round(100 * n / present, 1)] for v, n in df.head(15).iter_rows()]
        if df.height > 15:
            out.notes.append(f"Showing the 15 most common of {df.height:,} different values.")
        top = out.rows[0]
        out.facts.append(
            f"The most common value is {top[0]} with {top[1]:,} of {present:,} rows ({pct(top[1], present)})."
        )
        out.facts.append(f"There are {df.height:,} different values.")
        if kind not in TEMPORAL_KINDS:
            out.chart = {"type": "bar", "aggregation": "count", "limit": 15, **chart}
        return out

    def _records(self, q: Records) -> Result:
        names = q.columns or list(self.schema)[:12]
        require_columns(self.schema, [*names, *([q.sort_by] if q.sort_by else [])])
        if q.sort_by and q.sort_by not in names:
            names = [q.sort_by, *names][:12]
        out = Result("records", "Matching records", names)
        lf, rows = self._select(q, out)
        if q.sort_by:
            lf = lf.sort(q.sort_by, descending=q.descending, nulls_last=True, maintain_order=True)
        df = collect(lf.select(names).limit(q.limit))
        out.rows = [[_cell(v) for v in r] for r in df.iter_rows()]
        out.facts.append(f"{rows:,} of {self.total:,} records match." if q.filters else f"The dataset has {self.total:,} records.")  # fmt: skip
        if rows > len(out.rows):
            out.notes.append(f"Showing {len(out.rows)} of {rows:,} records.")
        if q.sort_by and out.rows and (value := out.rows[0][names.index(q.sort_by)]) is not None:
            out.facts.append(f"The {'highest' if q.descending else 'lowest'} {q.sort_by} is {fmt(value)}.")
        return out


def _sum(column: str, metric: Metric) -> pl.Expr:
    col = pl.col(column)
    return col.sum() if metric.agg in ("count", "sum") else pl.lit(None)


def _cell(value: Any) -> Any:
    value = json_value(value)
    return value[:199] + "…" if isinstance(value, str) and len(value) > 200 else value
