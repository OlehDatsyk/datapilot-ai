"""Chart data computed from actual records.

Every result accounts for every row: rows removed by filters, rows that cannot be plotted (missing X), values
that were missing (Y), sampling and grouping into "Other" are all reported next to the chart. Requests that
would produce a misleading picture (a pie of negative values, a line through unordered categories) are refused
with a suggestion.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from app.data import stats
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

MAX_POINTS_SCATTER = 2_000
MAX_POINTS_LINE = 1_000
MAX_SERIES = 8
MAX_SCATTER_SERIES = 3  # more hues cannot be told apart reliably when points overlap

ChartType = Literal["bar", "line", "pie", "scatter", "histogram", "time_series"]
Aggregation = Literal["count", "sum", "mean", "median", "min", "max", "count_distinct"]
Grain = Literal["auto", "hour", "day", "week", "month", "quarter", "year"]


class ChartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: ChartType
    x: str = Field(min_length=1, max_length=300)
    y: str | None = Field(default=None, max_length=300)
    aggregation: Aggregation = "count"
    group: str | None = Field(default=None, max_length=300)
    filters: list[Condition] = Field(default_factory=list, max_length=20)
    match: Literal["all", "any"] = "all"
    grain: Grain = "auto"
    bins: int | None = Field(default=None, ge=2, le=100)
    limit: int = Field(default=20, ge=2, le=50)
    sort: Literal["value", "label"] = "value"


class _Chart:
    def __init__(self, path: Path, spec: ChartSpec) -> None:
        self.spec = spec
        base = scan(path)
        self.schema = schema_of(base)
        require_columns(self.schema, [c for c in (spec.x, spec.y, spec.group) if c])
        if spec.group and spec.group in (spec.x, spec.y):
            raise DataError("Grouping needs a different column than the axes.")
        self.notes: list[str] = []
        self.excluded: list[dict[str, Any]] = []
        self.total = int(collect(base.select(pl.len())).item())
        expr = combined(spec.filters, self.schema, spec.match)
        self.lf = base.filter(expr) if expr is not None else base
        self.rows = int(collect(self.lf.select(pl.len())).item()) if expr is not None else self.total
        if expr is not None:
            missing = missing_in_conditions(spec.filters)
            if missing is not None:
                n = int(collect(base.select(missing.sum().cast(pl.Int64))).item())
                if n:
                    self.notes.append(
                        f"{n:,} row(s) have a missing value in a filtered column and do not match it."
                    )
        if self.rows == 0:
            raise DataError(
                "No rows match the filters." if self.total else "The dataset has no rows to plot."
            )

    def kind(self, name: str) -> str:
        return self.schema[name]

    def drop_missing(self, column: str, what: str) -> None:
        n = int(collect(self.lf.select(pl.col(column).null_count().cast(pl.Int64))).item())
        if n:
            self.lf = self.lf.filter(pl.col(column).is_not_null())
            self.excluded.append({"reason": f"missing {what} “{column}”", "count": n})
            self.rows -= n
            if self.rows == 0:
                raise DataError(f"“{column}” has no values to plot.")

    def check_measure(self) -> None:
        spec = self.spec
        if spec.aggregation == "count":
            spec.y = None
            return
        if not spec.y:
            raise DataError("Choose a column for the Y axis, or use “Number of rows”.")
        if spec.aggregation != "count_distinct":
            require_numeric(self.schema, spec.y, f"“{stats.AGG_LABELS[spec.aggregation].lower()}”")
        n = int(collect(self.lf.select(pl.col(spec.y).null_count().cast(pl.Int64))).item())
        if n:
            self.notes.append(f"{n:,} row(s) have no “{spec.y}” value and do not contribute to the {spec.aggregation.replace('_', ' ')}.")  # fmt: skip

    def measure(self) -> pl.Expr:
        y = self.spec.y
        return stats.agg_expr(self.spec.aggregation, y, self.kind(y) if y else None)

    def label_expr(self, column: str) -> pl.Expr:
        return pl.col(column).cast(pl.String).fill_null(stats.MISSING_LABEL)

    def top_labels(self, label: pl.Expr, limit: int, what: str) -> tuple[list[str], pl.Expr, bool]:
        """Keep the ``limit`` most frequent/largest labels; the rest become "Other" and are re-aggregated from
        the underlying rows, so averages and medians of "Other" are correct too."""
        ranked = collect(
            self.lf.group_by(label.alias("l")).agg(self.measure().alias("v"), pl.len().alias("n"))
            .sort(["v", "n", "l"], descending=[True, True, False], nulls_last=True)
        )  # fmt: skip
        labels = ranked["l"].to_list()
        if len(labels) <= limit:
            return labels, label, False
        keep = labels[: limit - 1]
        other = stats.OTHER_LABEL if stats.OTHER_LABEL not in keep else "Other (combined)"
        self.notes.append(f"{len(labels):,} {what} in total: the {len(keep)} largest are shown and the other {len(labels) - len(keep):,} are combined as “{other}”.")  # fmt: skip
        mapped = pl.when(label.is_in(keep)).then(label).otherwise(pl.lit(other))
        return [*keep, other], mapped, True

    def result(self, data: list[dict[str, Any]], series: list[str], **extra: Any) -> dict[str, Any]:
        spec = self.spec
        return {
            "type": spec.type,
            "x_label": spec.x,
            "x_kind": self.kind(spec.x),
            "y_label": stats.agg_label(spec.aggregation, spec.y),
            "series": series,
            "data": data,
            "rows_total": self.total,
            "rows_filtered_out": self.total - self.rows - sum(e["count"] for e in self.excluded),
            "rows_excluded": self.excluded,
            "rows_used": self.rows,
            "notes": self.notes,
            **extra,
        }

    # -- chart types
    def categorical(self) -> dict[str, Any]:
        spec = self.spec
        self.check_measure()
        pie = spec.type == "pie"
        if pie:
            if spec.aggregation not in ("count", "sum"):
                raise DataError("A pie chart shows parts of a whole, so it needs “number of rows” or “sum”. Use a bar chart for averages.")  # fmt: skip
            if spec.group:
                raise DataError("A pie chart cannot be grouped. Use a bar chart.")
        label = self.label_expr(spec.x)
        limit = min(spec.limit, 7) if pie else spec.limit
        labels, mapped, has_other = self.top_labels(label, limit, f"values of “{spec.x}”")
        rows: list[dict[str, Any]]
        if spec.group:
            groups, group_expr, _ = self.top_labels(
                self.label_expr(spec.group), MAX_SERIES, f"values of “{spec.group}”"
            )
            df = collect(
                self.lf.group_by(mapped.alias("l"), group_expr.alias("g")).agg(self.measure().alias("v"))
            )
            table = {(a, b): v for a, b, v in df.iter_rows()}
            empty = 0 if spec.aggregation in ("count", "count_distinct") else None
            rows = [
                {"x": x, "v": [stats.as_number(table.get((x, g), empty)) for g in groups]} for x in labels
            ]
            series = groups
        else:
            df = collect(self.lf.group_by(mapped.alias("l")).agg(self.measure().alias("v")))
            values = dict(df.iter_rows())
            rows = [{"x": x, "v": [stats.as_number(values.get(x))]} for x in labels]
            series = [stats.agg_label(spec.aggregation, spec.y)]
        if pie:
            amounts = [r["v"][0] or 0 for r in rows]
            if any(a < 0 for a in amounts):
                raise DataError("A pie chart cannot show negative totals. Use a bar chart.")
            total = sum(amounts)
            if total <= 0:
                raise DataError("All values are zero, so there is nothing to divide into slices.")
            if spec.y and (
                n := int(collect(self.lf.select((pl.col(spec.y) < 0).sum().cast(pl.Int64))).item() or 0)
            ):
                self.notes.append(f"{n:,} row(s) are negative and reduce their slice.")
            for r, a in zip(rows, amounts, strict=True):
                r["share"] = stats.tidy(round(100 * a / total, 4))
        elif spec.sort == "label":
            other = rows.pop() if has_other else None
            numeric = self.kind(spec.x) in NUMERIC_KINDS
            rows.sort(key=lambda r: _label_key(r["x"], numeric))
            if other:
                rows.append(other)
        for column in filter(None, (spec.x, spec.group)):
            if self.kind(column) == "text" and (warning := stats.spelling_note(self.lf, column)):
                self.notes.append(warning)
        return self.result(rows, series)

    def ordered(self) -> dict[str, Any]:
        """Line over a numeric X axis."""
        spec = self.spec
        kind = self.kind(spec.x)
        if kind in TEMPORAL_KINDS:
            return self.time_series()
        if kind not in NUMERIC_KINDS:
            raise DataError(f"A line needs an ordered X axis (dates or numbers), but “{spec.x}” is {kind}. Use a bar chart.")  # fmt: skip
        self.check_measure()
        self.drop_missing(spec.x, "X value")
        points = int(collect(self.lf.select(pl.col(spec.x).n_unique())).item())
        if points > MAX_POINTS_LINE:
            raise DataError(f"“{spec.x}” has {points:,} different values, too many for a readable line. Use a scatter plot or histogram.")  # fmt: skip
        return self._by_axis(pl.col(spec.x), None)

    def _by_axis(self, axis: pl.Expr, grain: str | None) -> dict[str, Any]:
        spec = self.spec
        if spec.group:
            groups, group_expr, _ = self.top_labels(
                self.label_expr(spec.group), MAX_SERIES, f"values of “{spec.group}”"
            )
            df = collect(self.lf.group_by(axis.alias("x"), group_expr.alias("g")).agg(self.measure().alias("v")).sort("x"))  # fmt: skip
            table = {(x, g): v for x, g, v in df.iter_rows()}
            xs = sorted({k[0] for k in table})
        else:
            groups = [stats.agg_label(spec.aggregation, spec.y)]
            df = collect(self.lf.group_by(axis.alias("x")).agg(self.measure().alias("v")).sort("x"))
            table = {(x, groups[0]): v for x, v in df.iter_rows()}
            xs = sorted({k[0] for k in table})
        # A period without rows really has zero rows; its sum or average is unknown, so the line has a gap.
        empty = 0 if spec.aggregation in ("count", "count_distinct") and grain else None
        if grain:
            full = stats.period_range(stats.as_datetime(xs[0]), stats.as_datetime(xs[-1]), grain)
            gaps = len(full) - len(xs)
            if gaps:
                self.notes.append(f"{gaps:,} {grain}(s) in the range have no rows" + ("; they are shown as 0." if empty == 0 else " and appear as gaps."))  # fmt: skip
            by_dt = {(stats.as_datetime(x), g): v for (x, g), v in table.items()}
            data = [
                {"x": stats.period_label(p, grain), "v": [stats.as_number(by_dt.get((p, g), empty)) for g in groups]}
                for p in full
            ]  # fmt: skip
        else:
            data = [
                {"x": json_value(x), "v": [stats.as_number(table.get((x, g))) for g in groups]} for x in xs
            ]
        return self.result(data, groups, **({"grain": grain} if grain else {}))

    def time_series(self) -> dict[str, Any]:
        spec = self.spec
        kind = self.kind(spec.x)
        if kind not in TEMPORAL_KINDS:
            raise DataError(f"A time series needs a date column, but “{spec.x}” is {kind}. Convert it in Clean → Change type.")  # fmt: skip
        self.check_measure()
        self.drop_missing(spec.x, "date")
        low, high = collect(
            self.lf.select(pl.col(spec.x).min().alias("a"), pl.col(spec.x).max().alias("b"))
        ).row(0)
        grain = stats.auto_grain(low, high, kind) if spec.grain == "auto" else spec.grain
        if grain == "hour" and kind == "date":
            raise DataError(f"“{spec.x}” has no time of day. Choose day or longer.")
        self.notes += partial_period_notes(low, high, grain)
        return self._by_axis(stats.truncate(spec.x, grain), grain)

    def scatter(self) -> dict[str, Any]:
        spec = self.spec
        if not spec.y:
            raise DataError("Choose a numeric column for the Y axis.")
        require_numeric(self.schema, spec.x, "A scatter plot")
        require_numeric(self.schema, spec.y, "A scatter plot")
        if spec.x == spec.y:
            raise DataError("Choose two different columns for a scatter plot.")
        self.drop_missing(spec.x, "X value")
        self.drop_missing(spec.y, "Y value")
        r, n = stats.pearson(self.lf, spec.x, spec.y)
        groups = [spec.y]
        group_expr: pl.Expr = pl.lit(spec.y)
        if spec.group:
            spec.aggregation = "count"
            groups, group_expr, _ = self.top_labels(self.label_expr(spec.group), MAX_SCATTER_SERIES + 1, f"values of “{spec.group}”")  # fmt: skip
        lf = self.lf.select(pl.col(spec.x).alias("x"), pl.col(spec.y).alias("y"), group_expr.alias("g"))
        step = -(-self.rows // MAX_POINTS_SCATTER)
        if step > 1:
            lf = lf.with_row_index(hidden("i")).filter(pl.col(hidden("i")) % step == 0)
            self.notes.append(
                f"Showing every {step:,}th of {self.rows:,} points. The correlation uses all of them."
            )
        df = collect(lf.select("x", "y", "g"))
        index = {g: i for i, g in enumerate(groups)}
        data = [
            {"x": stats.as_number(x), "y": stats.as_number(y), "s": index[g]} for x, y, g in df.iter_rows()
        ]
        out = self.result(
            data, groups, correlation={"r": stats.tidy(round(r, 4)) if r is not None else None, "n": n}
        )
        out["y_label"] = spec.y
        return out

    def histogram(self) -> dict[str, Any]:
        spec = self.spec
        require_numeric(self.schema, spec.x, "A histogram")
        if spec.group:
            raise DataError("Histograms cannot be grouped. Use filters to compare groups one at a time.")
        self.drop_missing(spec.x, "value in")
        spec.aggregation, spec.y = "count", None
        bins = stats.histogram(self.lf, spec.x, spec.bins)
        data = [{"x": f"{_edge(b['from'])} – {_edge(b['to'])}", "from": b["from"], "to": b["to"], "v": [b["count"]]} for b in bins]  # fmt: skip
        return self.result(data, ["Number of rows"])


def _edge(value: float) -> str:
    return f"{value:,.4g}" if abs(value) < 1e6 else f"{value:,.0f}"


def _label_key(label: str, numeric: bool) -> tuple[int, float, str]:
    if label == stats.MISSING_LABEL:
        return (1, 0.0, "")
    if numeric:
        try:
            return (0, float(label), "")
        except ValueError:
            pass
    return (0, 0.0, label.casefold())


def partial_ends(low: Any, high: Any, grain: str) -> tuple[bool, bool]:
    """Whether the data starts late in its first period / stops early in its last one (more than 15% missing)."""
    if grain in ("hour", "day"):
        return False, False
    first, last = stats.as_datetime(low), stats.as_datetime(high)

    def start_of(value: datetime) -> datetime:
        day = value.replace(hour=0, minute=0, second=0, microsecond=0)
        if grain == "week":
            return datetime.fromordinal(day.toordinal() - day.weekday())
        if grain == "month":
            return day.replace(day=1)
        if grain == "quarter":
            return day.replace(day=1, month=3 * ((day.month - 1) // 3) + 1)
        return day.replace(day=1, month=1)

    s1, s2 = start_of(first), start_of(last)
    length1 = (stats.next_period(s1, grain) - s1).days
    length2 = (stats.next_period(s2, grain) - s2).days
    late = (first - s1).days / length1 > 0.15
    early = (stats.next_period(s2, grain) - last).total_seconds() / 86_400 - 1 > 0.15 * length2
    return late, early


def partial_period_notes(low: Any, high: Any, grain: str) -> list[str]:
    late, early = partial_ends(low, high, grain)
    out = []
    if late:
        out.append(f"The first {grain} is incomplete: the data starts on {stats.as_datetime(low):%Y-%m-%d}.")
    if early:
        out.append(f"The last {grain} is incomplete: the data ends on {stats.as_datetime(high):%Y-%m-%d}.")
    return out


def compute_chart(path: Path, spec: ChartSpec) -> dict[str, Any]:
    chart = _Chart(path, spec.model_copy(deep=True))
    return {
        "bar": chart.categorical,
        "pie": chart.categorical,
        "line": chart.ordered,
        "time_series": chart.time_series,
        "scatter": chart.scatter,
        "histogram": chart.histogram,
    }[spec.type]()


def chart_table(chart: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    """The chart's data as a table (used for the CSV download and the table view)."""
    if chart["type"] == "scatter":
        return (
            [chart["x_label"], chart["y_label"], "group"],
            [[d["x"], d["y"], chart["series"][d["s"]]] for d in chart["data"]],
        )
    header = [chart["x_label"], *chart["series"]]
    rows = [[d["x"], *d["v"]] for d in chart["data"]]
    if chart["type"] == "pie":
        header.append("share_percent")
        rows = [[*r, d["share"]] for r, d in zip(rows, chart["data"], strict=True)]
    return header, rows
