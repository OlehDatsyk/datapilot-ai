"""Column type inference over the WHOLE column (never a sample), with no silent data changes.

A text column only becomes numeric/boolean/date when every value converts without loss:

* identifiers with leading zeros ("00742"), integers beyond 64 bits and decimals that a 64-bit float cannot
  reproduce exactly stay text;
* day/month order is never guessed: if a column reads both ways it stays text and the user is told;
* placeholders such as "N/A" become missing values only when every other value has one numeric/date type, and
  the number of affected cells is reported;
* after conversion the number of missing values is checked against the expectation, and the column falls
  back to text if it does not match.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import polars as pl

from app.data.frames import POLARS_TYPES, collect

PLACEHOLDERS = [
    "na", "n/a", "#n/a", "null", "none", "nil", "nan", "-", "--", "?", "missing", "unknown",
    "#div/0!", "#value!", "#ref!", "#name?", "#num!", "#null!",
]  # fmt: skip

INT_RE = r"^[+-]?(0|[1-9][0-9]*)$"
NUM_RE = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]{1,3})?$"
LEADING_ZERO_RE = r"^[+-]?0[0-9]"
ISO_DATE_RE = r"^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}$"
YMD_SLASH_RE = r"^[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}$"
XY_DATE_RE = r"^[0-9]{1,2}[/.\-][0-9]{1,2}[/.\-][0-9]{4}$"
ISO_DATETIME_RE = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:?[0-9]{2})?$"
)
TZ_RE = r"(Z|[+-][0-9]{2}:?[0-9]{2})$"
# Numbers written with currency symbols, thousands separators or percent signs: reported, never auto-converted.
FORMATTED_NUM_RE = (
    r"^\(?[+-]?\s?[$€£¥₴]?\s?[+-]?([0-9]{1,3}([,\s'][0-9]{3})+|[0-9]+)([.,][0-9]+)?\s?[%$€£¥₴]?\)?$"
)


def clean(col: str) -> pl.Expr:
    return pl.col(col).str.strip_chars()


def is_placeholder(value: pl.Expr) -> pl.Expr:
    return value.str.to_lowercase().is_in(PLACEHOLDERS)


def parse_iso_date(value: pl.Expr) -> pl.Expr:
    return value.str.to_date("%Y-%m-%d", strict=False)


def parse_ordered_date(value: pl.Expr, order: str) -> pl.Expr:
    """``order`` is ymd, dmy or mdy; separators / . - are equivalent."""
    unified = value.str.replace_all(r"[/.]", "-")
    fmt = {"ymd": "%Y-%m-%d", "dmy": "%d-%m-%Y", "mdy": "%m-%d-%Y"}[order]
    return unified.str.to_date(fmt, strict=False)


def parse_iso_datetime(value: pl.Expr) -> pl.Expr:
    """ISO 8601 date-times. Values with an offset are converted to UTC; the result has no time zone."""
    matches = value.str.contains(ISO_DATETIME_RE)
    zone = value.str.extract(TZ_RE, 1)
    base = value.str.replace(TZ_RE, "").str.replace("T", " ", literal=True)
    with_seconds = pl.when(base.str.len_chars() == 16).then(base + ":00").otherwise(base)
    naive = with_seconds.str.to_datetime("%Y-%m-%d %H:%M:%S%.f", time_unit="us", strict=False)
    digits = zone.str.replace_all(r"[^0-9]", "")
    minutes = (
        digits.str.slice(0, 2).cast(pl.Int64, strict=False) * 60
        + digits.str.slice(2, 2).cast(pl.Int64, strict=False)
    ) * pl.when(zone.str.starts_with("-")).then(-1).otherwise(1)
    offset = pl.duration(minutes=minutes.fill_null(0))
    return pl.when(matches).then(naive - offset).otherwise(None)


@dataclass
class ColumnStats:
    """What an importer already knows about native cell types (JSON and XLSX cells are typed)."""

    numeric_strings: int = 0  # cells that are text in the source but look like numbers
    native_numbers: int = 0
    native_bools: int = 0
    native_dates: int = 0


@dataclass
class Decision:
    name: str
    kind: str = "text"
    expr: pl.Expr | None = None
    placeholders: int = 0
    expected_nulls: int = 0
    notes: list[dict[str, Any]] = field(default_factory=list)


def note(
    level: str, message: str, column: str | None = None, code: str = "", count: int = 0
) -> dict[str, Any]:
    return {"level": level, "message": message, "column": column, "code": code, "count": count}


def _measures(name: str) -> list[pl.Expr]:
    v = clean(name)
    number = v.cast(pl.Float64, strict=False)
    looks_number = v.str.contains(NUM_RE)
    xy = v.str.contains(XY_DATE_RE)
    exprs = {
        "nn": pl.col(name).is_not_null(),
        "ph": is_placeholder(v),
        "int": v.str.contains(INT_RE) & v.cast(pl.Int64, strict=False).is_not_null(),
        "bigint": v.str.contains(INT_RE) & v.cast(pl.Int64, strict=False).is_null(),
        "num": looks_number & number.is_finite(),
        "long": looks_number & (v.str.replace_all(r"[^0-9]", "").str.len_chars() > 15),
        "lead0": v.str.contains(LEADING_ZERO_RE) & looks_number,
        "bool": v.str.to_lowercase().is_in(["true", "false"]),
        "ymd": v.str.contains(ISO_DATE_RE) & parse_iso_date(v).is_not_null(),
        "ymds": v.str.contains(YMD_SLASH_RE) & parse_ordered_date(v, "ymd").is_not_null(),
        "dmy": xy & parse_ordered_date(v, "dmy").is_not_null(),
        "mdy": xy & parse_ordered_date(v, "mdy").is_not_null(),
        "dt": parse_iso_datetime(v).is_not_null(),
        "tz": v.str.contains(ISO_DATETIME_RE) & v.str.contains(TZ_RE),
        "fmt": v.str.contains(FORMATTED_NUM_RE) & ~looks_number & v.str.contains(r"[0-9]"),
    }
    return [e.fill_null(False).sum().cast(pl.Int64).alias(f"{i}") for i, e in enumerate(exprs.values())]


_MEASURE_NAMES = ["nn", "ph", "int", "bigint", "num", "long", "lead0", "bool", "ymd", "ymds", "dmy", "mdy", "dt", "tz", "fmt"]  # fmt: skip


def _lossy_decimals(lf: pl.LazyFrame, name: str) -> int:
    """Count decimals with more than 15 digits whose value a 64-bit float cannot represent exactly as written."""
    from decimal import Decimal

    v = clean(name)
    long_values = collect(
        lf.select(v.alias("v"))
        .filter(pl.col("v").str.contains(NUM_RE))
        .filter(pl.col("v").str.replace_all(r"[^0-9]", "").str.len_chars() > 15)
        .unique()
        .limit(200_000)
    )["v"].to_list()
    return sum(1 for text in long_values if Decimal(text) != Decimal(repr(float(text))))


def decide(lf: pl.LazyFrame, name: str, total_rows: int, native: ColumnStats | None = None) -> Decision:
    m = dict(zip(_MEASURE_NAMES, collect(lf.select(_measures(name))).row(0), strict=True))
    d = Decision(name=name)
    nn, ph = m["nn"], m["ph"]
    eff = nn - ph
    d.expected_nulls = total_rows - nn
    native = native or ColumnStats()
    v = clean(name)

    def accept(kind: str, expr: pl.Expr) -> Decision:
        d.kind, d.expr = kind, expr
        d.placeholders = ph
        d.expected_nulls = total_rows - eff
        if ph:
            d.notes.append(
                note(
                    "info",
                    f"{ph:,} placeholder value(s) such as “N/A” or “-” were read as missing.",
                    name,
                    "placeholders",
                    ph,
                )
            )
        return d

    if nn == 0:
        if total_rows:
            d.notes.append(note("warning", "This column is completely empty.", name, "empty_column"))
        return d
    if eff == 0:
        return d

    if m["num"] == eff and native.numeric_strings == 0 and m["lead0"] == 0 and m["bigint"] == 0:
        if m["int"] == eff:
            return accept("integer", v.cast(pl.Int64, strict=False))
        lossy = _lossy_decimals(lf, name) if m["long"] else 0
        if lossy == 0:
            return accept("decimal", v.cast(pl.Float64, strict=False))
        d.notes.append(
            note(
                "warning",
                f"Kept as text: {lossy:,} distinct value(s) have more digits than a 64-bit number can hold exactly. Convert it in Clean if rounding is acceptable.",
                name,
                "precision",
                lossy,
            )
        )
        return d
    if m["bool"] == eff:
        return accept("boolean", v.str.to_lowercase() == "true")
    if m["ymd"] == eff:
        return accept("date", parse_iso_date(v))
    if m["ymds"] == eff:
        return accept("date", parse_ordered_date(v, "ymd"))
    if m["dt"] + m["ymd"] == eff and m["dt"] > 0 and m["tz"] in (0, m["dt"]):
        if m["tz"] and m["ymd"]:
            pass  # zoned date-times mixed with plain dates: not one unambiguous type
        else:
            if m["tz"]:
                d.notes.append(note("info", "Date-times with a UTC offset were converted to UTC.", name, "timezone", m["tz"]))  # fmt: skip
            return accept(
                "datetime",
                pl.coalesce(parse_iso_datetime(v), parse_iso_date(v).cast(pl.Datetime("us"))),
            )
    if max(m["dmy"], m["mdy"]) == eff:
        if m["dmy"] == eff and m["mdy"] == eff:
            # Both orders parse. It is only unambiguous if they agree on every value (day == month).
            same = collect(
                lf.select((parse_ordered_date(v, "dmy") == parse_ordered_date(v, "mdy")).all())
            ).item()
            if not same:
                d.notes.append(
                    note(
                        "warning",
                        "Kept as text: the dates could be day/month or month/day. Choose the order in Clean → Change type.",
                        name,
                        "ambiguous_date",
                        eff,
                    )
                )
                return d
        order = "dmy" if m["dmy"] == eff else "mdy"
        label = "day/month/year" if order == "dmy" else "month/day/year"
        d.notes.append(note("info", f"Dates were read as {label} (the only order that fits every value).", name, "date_order"))  # fmt: skip
        return accept("date", parse_ordered_date(v, order))

    # Stays text. Explain the cases a user would otherwise wonder about.
    if m["num"] == eff:
        if native.numeric_strings:
            d.notes.append(note("info", "Kept as text: the source file stores these numbers as text.", name, "text_numbers", native.numeric_strings))  # fmt: skip
        elif m["lead0"]:
            d.notes.append(note("info", "Kept as text to preserve leading zeros (looks like an identifier).", name, "leading_zeros", m["lead0"]))  # fmt: skip
        else:
            d.notes.append(note("info", "Kept as text: some numbers are too large for a 64-bit integer (looks like an identifier).", name, "big_numbers", m["bigint"]))  # fmt: skip
    elif m["num"] + m["fmt"] == eff and m["fmt"]:
        d.notes.append(
            note(
                "warning",
                "Kept as text: numbers use currency signs, separators or percent signs. Convert them in Clean → Change type.",
                name,
                "formatted_numbers",
                m["fmt"],
            )
        )
    elif m["num"] >= 0.8 * eff:
        bad = eff - m["num"]
        d.notes.append(
            note(
                "warning",
                f"Kept as text: {bad:,} of {eff:,} values are not numbers. No value was changed.",
                name,
                "mixed_types",
                bad,
            )
        )
    elif max(m["ymd"], m["dmy"], m["mdy"], m["dt"]) >= 0.8 * eff:
        bad = eff - max(m["ymd"], m["dmy"], m["mdy"], m["dt"])
        d.notes.append(
            note(
                "warning",
                f"Kept as text: {bad:,} of {eff:,} values are not valid dates. No value was changed.",
                name,
                "mixed_types",
                bad,
            )
        )
    return d


def verify(lf: pl.LazyFrame, decisions: list[Decision]) -> list[Decision]:
    """Safety net: a conversion must not create any missing value beyond the expected ones."""
    converted = [d for d in decisions if d.expr is not None]
    if converted:
        row = collect(
            lf.select([d.expr.is_null().sum().alias(str(i)) for i, d in enumerate(converted) if d.expr is not None])
        ).row(0)  # fmt: skip
        for d, nulls in zip(converted, row, strict=True):
            if int(nulls) != d.expected_nulls:
                d.kind, d.expr, d.placeholders = "text", None, 0
                d.notes = [note("warning", "Kept as text: automatic conversion would have lost values.", d.name, "conversion_rejected")]  # fmt: skip
    return decisions


def typed_frame(lf: pl.LazyFrame, decisions: list[Decision]) -> pl.LazyFrame:
    return lf.select(
        [
            (d.expr.cast(POLARS_TYPES[d.kind]) if d.expr is not None else pl.col(d.name)).alias(d.name)
            for d in decisions
        ]
    )
