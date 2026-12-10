"""Data-cleaning operations: an allowlist of validated steps that turn one immutable version into another.

Each step reads a Parquet file and writes a new one, so memory stays bounded and the input is never modified.
Every step reports what it did (rows removed, cells changed, values that became missing) so that the preview
shows the real effect before anything is saved.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from app.config import get_settings
from app.data import infer
from app.data.expressions import compile_formula
from app.data.filters import Condition, Scalar, combined, missing_in_conditions, parse_literal
from app.data.frames import (
    NUMERIC_KINDS,
    POLARS_TYPES,
    DataError,
    collect,
    hidden,
    is_pattern,
    kind_of,
    require_columns,
    require_numeric,
    row_count,
    scan,
    schema_of,
    sink,
)

ColumnName = Annotated[str, Field(min_length=1, max_length=300)]


def _new_name(value: str) -> str:
    name = " ".join(value.split())
    if not name or len(name) > 200 or any(ord(c) < 32 for c in name):
        raise ValueError("column names must have 1-200 visible characters")
    if is_pattern(name):
        raise ValueError("this column name is reserved, choose another one")
    return name


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RemoveDuplicates(Step):
    op: Literal["remove_duplicates"]
    columns: list[ColumnName] = Field(default_factory=list, max_length=300)
    keep: Literal["first", "last"] = "first"


class HandleMissing(Step):
    op: Literal["handle_missing"]
    columns: list[ColumnName] = Field(min_length=1, max_length=300)
    strategy: Literal["drop_rows", "fill_value", "mean", "median", "mode", "forward", "backward"]
    value: Scalar | None = None


class MarkMissing(Step):
    """Turn placeholder texts such as "N/A" into real missing values."""

    op: Literal["mark_missing"]
    columns: list[ColumnName] = Field(min_length=1, max_length=300)
    tokens: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=50)


class RenameColumn(Step):
    op: Literal["rename_column"]
    column: ColumnName
    new_name: ColumnName

    _clean = field_validator("new_name")(_new_name)


class ChangeType(Step):
    op: Literal["change_type"]
    column: ColumnName
    to: Literal["text", "integer", "decimal", "boolean", "date", "datetime"]
    date_order: Literal["ymd", "dmy", "mdy"] = "ymd"
    decimal_separator: Literal[".", ","] = "."
    on_error: Literal["fail", "missing"] = "fail"


class FilterRows(Step):
    op: Literal["filter_rows"]
    conditions: list[Condition] = Field(min_length=1, max_length=20)
    match: Literal["all", "any"] = "all"
    action: Literal["keep", "remove"] = "keep"


class SortKey(Step):
    column: ColumnName
    descending: bool = False


class SortRows(Step):
    op: Literal["sort"]
    by: list[SortKey] = Field(min_length=1, max_length=5)


class RemoveColumns(Step):
    op: Literal["remove_columns"]
    columns: list[ColumnName] = Field(min_length=1, max_length=300)


class CalculatedColumn(Step):
    op: Literal["calculated_column"]
    name: ColumnName
    formula: str = Field(min_length=1, max_length=1_000)

    _clean = field_validator("name")(_new_name)


class Normalise(Step):
    op: Literal["normalise"]
    columns: list[ColumnName] = Field(min_length=1, max_length=300)
    method: Literal["trim", "collapse_spaces", "lowercase", "uppercase", "title_case", "min_max", "z_score"]


class ReplaceValues(Step):
    op: Literal["replace_values"]
    column: ColumnName
    replacements: dict[str, str | None] = Field(min_length=1, max_length=200)


Operation = Annotated[
    RemoveDuplicates | HandleMissing | MarkMissing | RenameColumn | ChangeType | FilterRows | SortRows
    | RemoveColumns | CalculatedColumn | Normalise | ReplaceValues,
    Field(discriminator="op"),
]  # fmt: skip
OPERATIONS: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])


def parse_operations(raw: list[dict[str, Any]]) -> list[Any]:
    limit = get_settings().max_transform_steps
    if not raw:
        raise DataError("Add at least one step.")
    if len(raw) > limit:
        raise DataError(f"At most {limit} steps can be applied at once.")
    try:
        return OPERATIONS.validate_python(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"][2:]) if len(first["loc"]) > 2 else ""
        step = (
            f"Step {int(first['loc'][0]) + 1}"
            if first["loc"] and isinstance(first["loc"][0], int)
            else "Step"
        )
        raise DataError(f"{step} is not valid{f' ({where})' if where else ''}: {first['msg']}") from exc


# --------------------------------------------------------------------------- execution


@dataclass
class Effect:
    op: str
    title: str
    rows_before: int = 0
    rows_after: int = 0
    cells_changed: int | None = None
    became_missing: int = 0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "title": self.title,
            "rows_before": self.rows_before,
            "rows_after": self.rows_after,
            "cells_changed": self.cells_changed,
            "became_missing": self.became_missing,
            "warnings": self.warnings,
        }


Handler = Callable[[Any, pl.LazyFrame, dict[str, str], Effect], pl.LazyFrame]


def _count(lf: pl.LazyFrame, expr: pl.Expr) -> int:
    return int(collect(lf.select(expr.fill_null(False).sum().cast(pl.Int64))).item() or 0)


def _names(columns: list[str]) -> str:
    shown = ", ".join(f"“{c}”" for c in columns[:3])
    return shown + (f" and {len(columns) - 3} more" if len(columns) > 3 else "")


def _changed(before: pl.Expr, after: pl.Expr) -> pl.Expr:
    return before.ne_missing(after)


def _remove_duplicates(
    step: RemoveDuplicates, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect
) -> pl.LazyFrame:
    require_columns(schema, step.columns)
    eff.title = (
        f"Remove rows with duplicate {_names(step.columns)} (keep {step.keep})" if step.columns else "Remove duplicate rows"
    )  # fmt: skip
    return lf.unique(subset=step.columns or None, keep=step.keep, maintain_order=True)


_STRATEGY_LABELS = {
    "drop_rows": "Remove rows with missing values in", "fill_value": "Fill missing values in", "mean": "Fill missing values with the mean in",
    "median": "Fill missing values with the median in", "mode": "Fill missing values with the most common value in",
    "forward": "Fill missing values from the previous row in", "backward": "Fill missing values from the next row in",
}  # fmt: skip


def _handle_missing(
    step: HandleMissing, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect
) -> pl.LazyFrame:
    require_columns(schema, step.columns)
    eff.title = f"{_STRATEGY_LABELS[step.strategy]} {_names(step.columns)}"
    if step.strategy == "drop_rows":
        return lf.filter(pl.all_horizontal([pl.col(c).is_not_null() for c in step.columns]))
    exprs: list[pl.Expr] = []
    for name in step.columns:
        col = pl.col(name)
        kind = schema[name]
        if step.strategy == "fill_value":
            literal = parse_literal(step.value, kind, name)
            if kind == "integer" and isinstance(literal, float):
                if not literal.is_integer():
                    raise DataError(f"“{name}” holds whole numbers; {step.value} is not one. Change the column to decimal first.")  # fmt: skip
                literal = int(literal)
            exprs.append(col.fill_null(pl.lit(literal, dtype=POLARS_TYPES[kind])))
        elif step.strategy in ("mean", "median"):
            require_numeric(schema, name, f"Filling with the {step.strategy}")
            stat = collect(lf.select(col.mean() if step.strategy == "mean" else col.median())).item()
            if stat is None:
                raise DataError(f"“{name}” has no values to compute a {step.strategy} from.")
            if kind == "integer" and not float(stat).is_integer():
                eff.warnings.append(f"“{name}” became a decimal column because its {step.strategy} ({stat:.4g}) is not a whole number.")  # fmt: skip
                exprs.append(col.cast(pl.Float64).fill_null(float(stat)))
            else:
                exprs.append(col.fill_null(pl.lit(stat).cast(POLARS_TYPES[kind])))
        elif step.strategy == "mode":
            top = collect(
                lf.select(name).drop_nulls().group_by(name).agg(pl.len().alias(hidden("n")))
                .sort([hidden("n"), name], descending=[True, False]).limit(2)
            )  # fmt: skip
            if top.height == 0:
                raise DataError(f"“{name}” has no values to find the most common one.")
            if top.height == 2 and top[hidden("n")][0] == top[hidden("n")][1]:
                eff.warnings.append(
                    f"Several values in “{name}” are equally common; “{top[name][0]}” was used."
                )
            exprs.append(col.fill_null(pl.lit(top[name][0], dtype=POLARS_TYPES[kind])))
        else:
            exprs.append(col.forward_fill() if step.strategy == "forward" else col.backward_fill())
    missing = sum(
        int(v) for v in collect(lf.select([pl.col(c).is_null().sum().cast(pl.Int64).alias(str(i)) for i, c in enumerate(step.columns)])).row(0)
    )  # fmt: skip
    out = lf.with_columns(exprs)
    eff.cells_changed = missing
    if step.strategy in ("forward", "backward"):
        left = sum(int(v) for v in collect(out.select([pl.col(c).is_null().sum().cast(pl.Int64).alias(str(i)) for i, c in enumerate(step.columns)])).row(0))  # fmt: skip
        eff.cells_changed = missing - left
        if left:
            eff.warnings.append(f"{left:,} cell(s) at the {'start' if step.strategy == 'forward' else 'end'} had nothing to copy and stay missing.")  # fmt: skip
        eff.warnings.append("The result depends on the current row order.")
    return out


def _mark_missing(step: MarkMissing, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    require_columns(schema, step.columns)
    tokens = [t.strip().lower() for t in step.tokens]
    eff.title = f"Treat {', '.join(f'“{t}”' for t in step.tokens[:4])}{'…' if len(step.tokens) > 4 else ''} as missing in {_names(step.columns)}"  # fmt: skip
    exprs: list[pl.Expr] = []
    counts: list[pl.Expr] = []
    for name in step.columns:
        if schema[name] != "text":
            raise DataError(f"“{name}” is of type {schema[name]}; placeholders only occur in text columns.")
        hit = pl.col(name).str.strip_chars().str.to_lowercase().is_in(tokens).fill_null(False)
        counts.append(hit.sum().cast(pl.Int64).alias(str(len(counts))))
        exprs.append(pl.when(hit).then(None).otherwise(pl.col(name)).alias(name))
    eff.cells_changed = eff.became_missing = sum(collect(lf.select(counts)).row(0))
    return lf.with_columns(exprs)


def _rename(step: RenameColumn, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    require_columns(schema, [step.column])
    if step.new_name != step.column and step.new_name in schema:
        raise DataError(f"There is already a column named “{step.new_name}”.")
    eff.title = f"Rename “{step.column}” to “{step.new_name}”"
    return lf.rename({step.column: step.new_name})


def _number_from_text(value: pl.Expr, decimal_separator: str) -> pl.Expr:
    """Parse "$1,234.50", "1 234,50 €", "(12.5)" and "45%" (as 45). Anything ambiguous stays unparsed."""
    v = value.str.strip_chars()
    negative = v.str.contains(r"^\(.*\)$")
    v = v.str.replace_all(r"[$€£¥₴%]", "").str.replace_all(r"[()]", "").str.strip_chars()
    thousands = "," if decimal_separator == "." else "."
    group = rf"[{re_class(thousands)}\s'\x{{00A0}}\x{{202F}}]"
    dec = re_class(decimal_separator)
    grouped = v.str.contains(rf"^[+-]?[0-9]{{1,3}}({group}[0-9]{{3}})+([{dec}][0-9]+)?$")
    plain = v.str.contains(rf"^[+-]?([0-9]+([{dec}][0-9]*)?|[{dec}][0-9]+)([eE][+-]?[0-9]{{1,3}})?$")
    digits = pl.when(grouped).then(v.str.replace_all(group, "")).when(plain).then(v).otherwise(None)
    if decimal_separator == ",":
        digits = digits.str.replace(",", ".", literal=True)
    number = digits.cast(pl.Float64, strict=False)
    number = pl.when(number.is_finite()).then(number).otherwise(None)
    return pl.when(negative).then(-number).otherwise(number)


def re_class(char: str) -> str:
    return "\\." if char == "." else char


def _convert(step: ChangeType, name: str, kind: str) -> pl.Expr:
    col = pl.col(name)
    to = step.to
    if to == "text":
        if kind == "datetime":
            return col.dt.strftime("%Y-%m-%d %H:%M:%S")
        if kind == "decimal":
            whole = (col == col.floor()) & (col.abs() < 1e15)
            return pl.when(whole).then(col.cast(pl.Int64, strict=False).cast(pl.String)).otherwise(col.cast(pl.String))  # fmt: skip
        return col.cast(pl.String)
    if kind == "text":
        v = col.str.strip_chars()
        if to == "integer":
            exact = pl.when(v.str.contains(r"^[+-]?[0-9]+$")).then(v.cast(pl.Int64, strict=False))
            number = _number_from_text(v, step.decimal_separator)
            whole = (number == number.floor()) & (number.abs() < 9e15)
            return exact.when(whole).then(number.cast(pl.Int64, strict=False)).otherwise(None)
        if to == "decimal":
            return _number_from_text(v, step.decimal_separator)
        if to == "boolean":
            low = v.str.to_lowercase()
            return (
                pl.when(low.is_in(["true", "yes", "y", "1", "t", "on"])).then(True)
                .when(low.is_in(["false", "no", "n", "0", "f", "off"])).then(False)
                .otherwise(None)
            )  # fmt: skip
        as_date = infer.parse_ordered_date(v, step.date_order)
        if to == "date":
            return pl.coalesce(as_date, infer.parse_iso_datetime(v).dt.date())
        return pl.coalesce(infer.parse_iso_datetime(v), as_date.cast(pl.Datetime("us")))
    if kind in NUMERIC_KINDS or kind == "boolean":
        if to in NUMERIC_KINDS:
            if to == "decimal" or kind == "boolean":
                return col.cast(POLARS_TYPES[to])
            whole = (col == col.floor()) & (col.abs() < 9e15) if kind == "decimal" else pl.lit(True)
            return pl.when(whole).then(col.cast(pl.Int64, strict=False)).otherwise(None)
        if to == "boolean":
            return pl.when(col == 1).then(True).when(col == 0).then(False).otherwise(None) if kind != "boolean" else col  # fmt: skip
        raise DataError(f"“{name}” is {kind} and cannot be converted to a {to}. Convert it to text first.")
    if to == "date":
        return col.cast(pl.Date)
    if to == "datetime":
        return col.cast(pl.Datetime("us"))
    raise DataError(f"“{name}” is of type {kind} and cannot be converted to {to}.")


def _change_type(step: ChangeType, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    require_columns(schema, [step.column])
    name, kind = step.column, schema[step.column]
    eff.title = f"Change “{name}” from {kind} to {step.to}"
    if kind == step.to:
        eff.warnings.append(f"“{name}” already is {kind}.")
        eff.cells_changed = 0
        return lf
    expr = _convert(step, name, kind)
    failed = pl.col(name).is_not_null() & expr.is_null()
    bad = _count(lf, failed)
    if bad:
        examples = collect(
            lf.filter(failed).select(pl.col(name).cast(pl.String)).unique(maintain_order=True).limit(5)
        )
        shown = ", ".join(f"“{str(v)[:40]}”" for v in examples.to_series().to_list())
        if step.on_error == "fail":
            raise DataError(
                f"{bad:,} value(s) in “{name}” cannot be converted to {step.to}, for example {shown}. "
                "Fix them first, or choose to turn them into missing values."
            )
        eff.became_missing = bad
        eff.warnings.append(
            f"{bad:,} value(s) could not be converted and become missing, for example {shown}."
        )
    if kind == "text" and step.to in NUMERIC_KINDS:
        percent = _count(lf, pl.col(name).str.contains("%", literal=True))
        if percent:
            eff.warnings.append(f"{percent:,} percentage(s) were read as plain numbers: “45%” becomes 45, not 0.45.")  # fmt: skip
    if kind == "datetime" and step.to == "date":
        timed = _count(lf, pl.col(name).dt.time() != pl.time(0, 0, 0))
        if timed:
            eff.warnings.append(f"The time of day is removed from {timed:,} value(s).")
    eff.cells_changed = _count(lf, pl.col(name).is_not_null())
    return lf.with_columns(expr.cast(POLARS_TYPES[step.to]).alias(name))


def _filter(step: FilterRows, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    expr = combined(step.conditions, schema, step.match)
    assert expr is not None
    joiner = " and " if step.match == "all" else " or "
    verb = "Keep" if step.action == "keep" else "Remove"
    eff.title = f"{verb} rows where {joiner.join(c.label() for c in step.conditions)}"[:300]
    missing = missing_in_conditions(step.conditions)
    if missing is not None and (n := _count(lf, missing)):
        eff.warnings.append(f"{n:,} row(s) have a missing value in a compared column; a missing value never matches a comparison.")  # fmt: skip
    return lf.filter(expr if step.action == "keep" else ~expr)


def _sort(step: SortRows, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    require_columns(schema, [k.column for k in step.by])
    eff.title = "Sort by " + ", ".join(f"“{k.column}” {'↓' if k.descending else '↑'}" for k in step.by)
    eff.cells_changed = 0
    return lf.sort(
        [k.column for k in step.by], descending=[k.descending for k in step.by], nulls_last=True, maintain_order=True
    )  # fmt: skip


def _remove_columns(
    step: RemoveColumns, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect
) -> pl.LazyFrame:
    require_columns(schema, step.columns)
    if len(set(step.columns)) >= len(schema):
        raise DataError("At least one column must remain.")
    eff.title = f"Remove {_names(step.columns)}"
    return lf.drop(step.columns)


def _calculated(
    step: CalculatedColumn, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect
) -> pl.LazyFrame:
    if step.name in schema:
        raise DataError(f"There is already a column named “{step.name}”.")
    if len(schema) >= get_settings().max_columns:
        raise DataError("The dataset already has the maximum number of columns.")
    expr, kind, used = compile_formula(step.formula, schema)
    eff.title = f"Add “{step.name}” = {step.formula}"[:300]
    expr = expr.cast(POLARS_TYPES[kind])
    if used:
        complete = pl.all_horizontal([pl.col(c).is_not_null() for c in used])
        undefined = _count(lf, complete & expr.is_null())
        if undefined:
            eff.became_missing = undefined
            eff.warnings.append(f"{undefined:,} row(s) have no defined result (for example division by zero) and are missing.")  # fmt: skip
    return lf.with_columns(expr.alias(step.name))


_NORMALISE_LABELS = {
    "trim": "Trim spaces in", "collapse_spaces": "Collapse repeated spaces in", "lowercase": "Lowercase",
    "uppercase": "Uppercase", "title_case": "Title-case", "min_max": "Scale to 0-1 (min-max)", "z_score": "Standardise (z-score)",
}  # fmt: skip


def _normalise(step: Normalise, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    require_columns(schema, step.columns)
    eff.title = f"{_NORMALISE_LABELS[step.method]} {_names(step.columns)}"
    exprs = []
    for name in step.columns:
        col = pl.col(name)
        if step.method in ("min_max", "z_score"):
            require_numeric(schema, name, "Scaling")
            low, high, mean, std = collect(lf.select(col.min().alias("a"), col.max().alias("b"), col.mean().alias("c"), col.std().alias("d"))).row(0)  # fmt: skip
            spread = (high - low) if step.method == "min_max" and low is not None else std
            if not spread:
                raise DataError(f"“{name}” cannot be scaled because all of its values are the same.")
            base = low if step.method == "min_max" else mean
            exprs.append(((col.cast(pl.Float64) - float(base)) / float(spread)).alias(name))
            continue
        if schema[name] != "text":
            raise DataError(f"“{name}” is of type {schema[name]}; this operation needs text.")
        s = col.str
        exprs.append(
            {
                "trim": s.strip_chars(),
                "collapse_spaces": s.strip_chars().str.replace_all(r"\s+", " "),
                "lowercase": s.to_lowercase(),
                "uppercase": s.to_uppercase(),
                "title_case": s.to_titlecase(),
            }[step.method].alias(name)
        )
    counts = [_changed(pl.col(n), e).sum().cast(pl.Int64).alias(str(i)) for i, (n, e) in enumerate(zip(step.columns, exprs, strict=True))]  # fmt: skip
    eff.cells_changed = sum(collect(lf.select(counts)).row(0))
    return lf.with_columns(exprs)


def _replace(step: ReplaceValues, lf: pl.LazyFrame, schema: dict[str, str], eff: Effect) -> pl.LazyFrame:
    require_columns(schema, [step.column])
    if schema[step.column] != "text":
        raise DataError("Replacing values works on text columns. Change the type to text first.")
    pairs = list(step.replacements.items())
    shown = ", ".join(f"“{a}” → {f'“{b}”' if b else 'missing'}" for a, b in pairs[:3])
    eff.title = f"Replace {shown}{'…' if len(pairs) > 3 else ''} in “{step.column}”"[:300]
    col = pl.col(step.column)
    # All replacements look at the original value, so "A→B, B→A" swaps instead of chaining.
    expr = col.replace_strict(
        [a for a, _ in pairs], [b or None for _, b in pairs], default=col, return_dtype=pl.String
    )
    eff.cells_changed = _count(lf, _changed(col, expr))
    eff.became_missing = _count(lf, col.is_not_null() & expr.is_null())
    if eff.cells_changed == 0:
        eff.warnings.append(
            "No cell matched. Values must match exactly, including upper/lower case and spaces."
        )
    return lf.with_columns(expr.alias(step.column))


_HANDLERS: dict[str, Handler] = {
    "remove_duplicates": _remove_duplicates,
    "handle_missing": _handle_missing,
    "mark_missing": _mark_missing,
    "rename_column": _rename,
    "change_type": _change_type,
    "filter_rows": _filter,
    "sort": _sort,
    "remove_columns": _remove_columns,
    "calculated_column": _calculated,
    "normalise": _normalise,
    "replace_values": _replace,
}


def run_steps(
    source: Path, steps: list[Any], work: Path, on_step: Callable[[int, str], None] | None = None
) -> tuple[Path, list[dict[str, Any]]]:
    """Apply ``steps`` in order. ``source`` is only read. Returns the result file and the effect of each step."""
    current = source
    rows = row_count(scan(source))
    effects: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        effect = Effect(op=step.op, title=step.op, rows_before=rows)
        lf = scan(current)
        try:
            result = _HANDLERS[step.op](step, lf, schema_of(lf), effect)
            if on_step:
                on_step(index, effect.title)
            target = work / f"step-{index:02d}.parquet"
            # Normalise physical types so that every version uses the same six column types.
            sink(
                result.cast({n: POLARS_TYPES[kind_of(t)] for n, t in result.collect_schema().items()}), target
            )
        except DataError as exc:
            raise DataError(f"Step {index + 1}: {exc}") from exc
        except pl.exceptions.PolarsError as exc:
            raise DataError(f"Step {index + 1} could not be applied to this data.") from exc
        if current != source:
            current.unlink(missing_ok=True)
        current = target
        rows = row_count(scan(current))
        effect.rows_after = rows
        effects.append(effect.as_dict())
    return current, effects
