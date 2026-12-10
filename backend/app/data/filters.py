"""Row filters: a small allowlist of comparisons, validated against the dataset's columns and types.

Missing values never match a comparison (only ``is_missing`` / ``not_missing`` look at them). Callers report
how many rows had a missing value in a filtered column, so that exclusion is never silent.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from typing import Any, Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from app.data.frames import NUMERIC_KINDS, TEMPORAL_KINDS, DataError, require_columns
from app.data.infer import parse_iso_date

Scalar = bool | int | float | str
FilterOp = Literal[
    "eq", "neq", "gt", "gte", "lt", "lte", "between", "in", "not_in",
    "contains", "not_contains", "starts_with", "ends_with", "is_missing", "not_missing",
]  # fmt: skip

TEXT_ONLY = {"contains", "not_contains", "starts_with", "ends_with"}
ORDERED = {"gt", "gte", "lt", "lte", "between"}
OP_LABELS = {
    "eq": "is", "neq": "is not", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "between": "between",
    "in": "is one of", "not_in": "is not one of", "contains": "contains", "not_contains": "does not contain",
    "starts_with": "starts with", "ends_with": "ends with", "is_missing": "is missing", "not_missing": "is not missing",
}  # fmt: skip


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str = Field(min_length=1, max_length=300)
    op: FilterOp
    value: Scalar | None = None
    values: list[Scalar] | None = Field(default=None, max_length=200)

    def label(self) -> str:
        if self.op in ("is_missing", "not_missing"):
            return f"{self.column} {OP_LABELS[self.op]}"
        shown = self.value if self.values is None else ", ".join(str(v) for v in self.values[:5])
        return f"{self.column} {OP_LABELS[self.op]} {shown}"


def parse_literal(value: Any, kind: str, column: str) -> Any:
    """Convert a user-supplied literal to the column's type, or explain why it does not fit."""
    if value is None or (isinstance(value, str) and not value.strip() and kind != "text"):
        raise DataError(f"The filter on “{column}” needs a value.")
    try:
        if kind == "text":
            return str(value)
        if kind == "integer":
            if isinstance(value, bool):
                raise ValueError
            if isinstance(value, str):
                value = value.strip()
                try:
                    number: int | float = int(value)
                except ValueError:
                    number = float(value)
            else:
                number = value
            if isinstance(number, float) and not math.isfinite(number):
                raise ValueError
            if isinstance(number, int) and abs(number) >= 2**63:
                raise ValueError
            return number
        if kind == "decimal":
            if isinstance(value, bool):
                raise ValueError
            result = float(value)
            if not math.isfinite(result):
                raise ValueError
            return result
        if kind == "boolean":
            if isinstance(value, bool):
                return value
            lowered = str(value).strip().lower()
            if lowered in ("true", "false"):
                return lowered == "true"
            raise ValueError
        if kind == "date":
            return date.fromisoformat(str(value).strip()[:10])
        if kind == "datetime":
            parsed = datetime.fromisoformat(str(value).strip())
            # Datasets store date-times without a zone, in UTC when the source had one.
            return parsed if parsed.tzinfo is None else parsed.astimezone(UTC).replace(tzinfo=None)
    except (ValueError, OverflowError) as exc:
        raise DataError(f"“{value}” is not a valid {kind} value for the column “{column}”.") from exc
    raise DataError(f"Unsupported column type {kind}.")


def condition_expr(cond: Condition, schema: dict[str, str]) -> pl.Expr:
    """Boolean expression for one condition; missing values yield False."""
    require_columns(schema, [cond.column])
    kind = schema[cond.column]
    col = pl.col(cond.column)
    op = cond.op
    if op == "is_missing":
        return col.is_null()
    if op == "not_missing":
        return col.is_not_null()
    if op in TEXT_ONLY:
        if kind != "text":
            raise DataError(f"“{OP_LABELS[op]}” only works on text columns; “{cond.column}” is {kind}.")
        needle = str(cond.value if cond.value is not None else "")
        if not needle:
            raise DataError(f"The filter on “{cond.column}” needs a value.")
        haystack = col.str.to_lowercase()
        lowered = needle.lower()
        expr = {
            "contains": haystack.str.contains(lowered, literal=True),
            "not_contains": ~haystack.str.contains(lowered, literal=True),
            "starts_with": haystack.str.starts_with(lowered),
            "ends_with": haystack.str.ends_with(lowered),
        }[op]
        return expr.fill_null(False)
    if op in ORDERED and kind not in (*NUMERIC_KINDS, *TEMPORAL_KINDS):
        raise DataError(f"“{OP_LABELS[op]}” needs a numeric or date column; “{cond.column}” is {kind}.")
    if op in ("in", "not_in", "between"):
        raw = cond.values or []
        if op == "between" and len(raw) != 2:
            raise DataError(f"“between” on “{cond.column}” needs exactly two values.")
        if not raw:
            raise DataError(f"The filter on “{cond.column}” needs at least one value.")
        literals = [parse_literal(v, kind, cond.column) for v in raw]
        if op == "between":
            low, high = literals
            if low > high:
                low, high = high, low
            return ((col >= low) & (col <= high)).fill_null(False)
        matches = pl.any_horizontal([col == v for v in literals])
        return (matches if op == "in" else ~matches).fill_null(False)
    literal = parse_literal(cond.value, kind, cond.column)
    expr = {
        "eq": col == literal,
        "neq": col != literal,
        "gt": col > literal,
        "gte": col >= literal,
        "lt": col < literal,
        "lte": col <= literal,
    }[op]
    return expr.fill_null(False)


def combined(conditions: list[Condition], schema: dict[str, str], match: str = "all") -> pl.Expr | None:
    if not conditions:
        return None
    exprs = [condition_expr(c, schema) for c in conditions]
    return pl.all_horizontal(exprs) if match == "all" else pl.any_horizontal(exprs)


def missing_in_conditions(conditions: list[Condition]) -> pl.Expr | None:
    """Rows that have a missing value in a compared column (they cannot match the comparison)."""
    names = sorted({c.column for c in conditions if c.op not in ("is_missing", "not_missing")})
    return pl.any_horizontal([pl.col(n).is_null() for n in names]) if names else None


__all__ = [
    "Condition", "FilterOp", "combined", "condition_expr", "missing_in_conditions", "parse_iso_date", "parse_literal",
]  # fmt: skip
