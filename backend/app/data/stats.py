"""Statistics shared by profiling, charts and the analysis engine, so every screen shows the same numbers.

Conventions (documented in the UI):
* quartiles use linear interpolation (the same as Excel's QUARTILE.INC and pandas' default);
* standard deviation is the sample standard deviation (n - 1);
* outliers are values outside Q1 - 1.5 x IQR ... Q3 + 1.5 x IQR (Tukey's fences).
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

import polars as pl

from app.data.frames import DataError, collect, json_value

GRAINS = ("hour", "day", "week", "month", "quarter", "year")
_TRUNCATE = {"hour": "1h", "day": "1d", "week": "1w", "month": "1mo", "quarter": "1q", "year": "1y"}
MISSING_LABEL = "(missing)"
OTHER_LABEL = "Other"


def tidy(value: Any) -> Any:
    """JSON value with binary floating-point noise removed (12 significant digits)."""
    if isinstance(value, float) and math.isfinite(value) and value != 0:
        digits = 12 - math.ceil(math.log10(abs(value)))
        value = round(value, digits) if digits < 300 else value
        return 0.0 if value == 0 else value
    return json_value(value)


def as_number(value: Any) -> float | int | None:
    """A plain number for charting (Int128 sums may arrive as large Python integers)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) < 2**53 else float(value)
    if isinstance(value, float):
        return tidy(value) if math.isfinite(value) else None
    return None


# --------------------------------------------------------------------------- aggregation

AGGREGATIONS = ("count", "sum", "mean", "median", "min", "max", "count_distinct", "std")
AGG_LABELS = {
    "count": "Number of rows", "sum": "Sum of", "mean": "Average", "median": "Median", "min": "Minimum",
    "max": "Maximum", "count_distinct": "Distinct values of", "std": "Standard deviation of",
}  # fmt: skip


def agg_expr(agg: str, column: str | None, kind: str | None) -> pl.Expr:
    if agg == "count":
        return pl.len().cast(pl.Int64)
    assert column is not None
    col = pl.col(column)
    if agg == "sum":
        total = (col.cast(pl.Int128) if kind == "integer" else col).sum()
        return pl.when(col.count() > 0).then(total).otherwise(None)
    return {
        "mean": col.mean(),
        "median": col.median(),
        "min": col.min(),
        "max": col.max(),
        "count_distinct": col.drop_nulls().n_unique().cast(pl.Int64),
        "std": col.std(),
    }[agg]


def agg_label(agg: str, column: str | None) -> str:
    return AGG_LABELS[agg] if agg == "count" or column is None else f"{AGG_LABELS[agg]} {column}"


# --------------------------------------------------------------------------- numeric helpers


def quartiles(lf: pl.LazyFrame, column: str) -> tuple[float, float, float] | None:
    col = pl.col(column).cast(pl.Float64)
    row = collect(
        lf.select(*(col.quantile(q, interpolation="linear").alias(str(q)) for q in (0.25, 0.5, 0.75)))
    ).row(0)
    return None if row[0] is None else (float(row[0]), float(row[1]), float(row[2]))


def fences(q1: float, q3: float) -> tuple[float, float] | None:
    iqr = q3 - q1
    if not 0 < iqr < 1e307:
        return None  # more than half of the values are identical: the rule would flag everything else
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr


def common_outliers(count: int, values: int) -> bool:
    """More than 5% beyond the fences: typical of skewed or grouped data, rarely a sign of errors."""
    return values > 0 and count / values > 0.05


def outlier_expr(column: str, low: float, high: float) -> pl.Expr:
    col = pl.col(column).cast(pl.Float64)
    return (col < low) | (col > high)


def histogram(lf: pl.LazyFrame, column: str, bins: int | None = None) -> list[dict[str, Any]]:
    """Equal-width bins covering every non-missing value. The last bin includes its upper edge."""
    col = pl.col(column).cast(pl.Float64)
    low, high, n, distinct = collect(
        lf.select(col.min().alias("a"), col.max().alias("b"), col.count().alias("c"), pl.col(column).n_unique().alias("d"))
    ).row(0)  # fmt: skip
    if not n or low is None:
        return []
    low, high = float(low), float(high)
    if low == high or not math.isfinite(high - low):
        return [{"from": tidy(low), "to": tidy(high), "count": int(n)}]
    if bins is None:
        q = quartiles(lf, column)
        iqr = (q[2] - q[0]) if q else 0.0
        width = 2 * iqr / n ** (1 / 3) if iqr > 0 else 0.0  # Freedman-Diaconis
        bins = math.ceil((high - low) / width) if width > 0 else math.ceil(math.log2(n) + 1)
        bins = max(5, min(30, bins))
        if distinct <= 5:
            bins = max(2, min(bins, 5))
    step = (high - low) / bins
    if not math.isfinite(step) or step <= 0:
        return [{"from": tidy(low), "to": tidy(high), "count": int(n)}]
    index = ((col - low) / step).floor().clip(0, bins - 1).cast(pl.Int64)
    counts = dict(
        collect(
            lf.filter(pl.col(column).is_not_null()).select(index.alias("i")).group_by("i").agg(pl.len().alias("n"))
        ).iter_rows()
    )  # fmt: skip
    edges = [low + step * i for i in range(bins)] + [high]
    return [
        {"from": tidy(edges[i]), "to": tidy(edges[i + 1]), "count": int(counts.get(i, 0))}
        for i in range(bins)
    ]


# --------------------------------------------------------------------------- time helpers


def auto_grain(low: date | datetime, high: date | datetime, kind: str) -> str:
    days = (as_datetime(high) - as_datetime(low)).total_seconds() / 86_400
    if kind == "datetime" and days <= 2:
        return "hour"
    if days <= 62:
        return "day"
    if days <= 270:
        return "week"
    if days <= 3_700:
        return "month"
    return "quarter" if days <= 11_000 else "year"


def truncate(column: str, grain: str) -> pl.Expr:
    if grain not in GRAINS:
        raise DataError(f"Unknown time unit “{grain}”.")
    return pl.col(column).dt.truncate(_TRUNCATE[grain])


def next_period(value: datetime, grain: str) -> datetime:
    if grain == "hour":
        return value + timedelta(hours=1)
    if grain == "day":
        return value + timedelta(days=1)
    if grain == "week":
        return value + timedelta(days=7)
    months = {"month": 1, "quarter": 3, "year": 12}[grain]
    index = value.year * 12 + (value.month - 1) + months
    return value.replace(year=index // 12, month=index % 12 + 1)


def as_datetime(value: date | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime(value.year, value.month, value.day)


def period_label(value: date | datetime, grain: str) -> str:
    if grain == "hour":
        return as_datetime(value).strftime("%Y-%m-%d %H:00")
    if grain == "month":
        return value.strftime("%Y-%m")
    if grain == "quarter":
        return f"{value.year}-Q{(value.month - 1) // 3 + 1}"
    if grain == "year":
        return str(value.year)
    return value.strftime("%Y-%m-%d")


MAX_PERIODS = 2_000


def period_range(low: datetime, high: datetime, grain: str) -> list[datetime]:
    out = [low]
    while out[-1] < high:
        out.append(next_period(out[-1], grain))
        if len(out) > MAX_PERIODS:
            raise DataError(f"There are more than {MAX_PERIODS:,} {grain}s between the first and last date. Choose a larger time unit.")  # fmt: skip
    return out


def linear_trend(values: list[float]) -> dict[str, Any] | None:
    """Least-squares line through equally spaced points: slope per period and R²."""
    n = len(values)
    if n < 3:
        return None
    mean_x, mean_y = (n - 1) / 2, sum(values) / n
    sxx = sum((i - mean_x) ** 2 for i in range(n))
    sxy = sum((i - mean_x) * (v - mean_y) for i, v in enumerate(values))
    syy = sum((v - mean_y) ** 2 for v in values)
    slope = sxy / sxx
    r2 = (sxy * sxy) / (sxx * syy) if syy > 0 else 0.0
    direction = "no clear trend" if r2 < 0.3 or slope == 0 else ("rising" if slope > 0 else "falling")
    return {"slope": tidy(slope), "r2": tidy(round(r2, 4)), "direction": direction}


def pearson(lf: pl.LazyFrame, a: str, b: str) -> tuple[float | None, int]:
    """Pearson correlation over rows where both values are present."""
    x, y = pl.col(a).cast(pl.Float64), pl.col(b).cast(pl.Float64)
    pair = lf.filter(pl.col(a).is_not_null() & pl.col(b).is_not_null())
    row = collect(
        pair.select(pl.len().alias("n"), pl.corr(x, y).alias("r"), x.n_unique().alias("ux"), y.n_unique().alias("uy"))
    ).row(0)  # fmt: skip
    n, r, ux, uy = row
    if n < 3 or ux < 2 or uy < 2 or r is None or not math.isfinite(r):
        return None, int(n)
    return float(r), int(n)


def spelling_note(lf: pl.LazyFrame, column: str) -> str | None:
    """A warning when groups of a text column differ only by upper/lower case or spaces ("North" / "north ").
    They are counted separately, so the largest is understated and a variant can look like the smallest group."""
    value = pl.col("value")
    clashes = collect(
        lf.select(pl.col(column).alias("value")).drop_nulls().group_by("value").agg(pl.len().alias("n"))
        .with_columns(value.str.strip_chars().str.to_lowercase().alias("key"))
        .sort(["n", "value"], descending=[True, False]).group_by("key", maintain_order=True)
        .agg(value.first().alias("a"), value.slice(1, 1).first().alias("b"), pl.len().alias("spellings"), pl.col("n").sum())
        .filter(pl.col("spellings") > 1).sort(["n", "key"], descending=[True, False])
    )  # fmt: skip
    if not clashes.height:
        return None
    a, b = (str(v)[:40] for v in clashes.select("a", "b").row(0))
    return (
        f"Some values of “{column}” differ only by upper/lower case or spaces, such as “{a}” and “{b}”. "
        "They are counted as separate groups. Unify the spellings in Clean to combine them."
    )
