"""Shared helpers for working with processed datasets (Parquet files read through Polars' lazy engine).

Column types are deliberately few: text, integer (64-bit), decimal (64-bit float), boolean, date, datetime.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl

from app.config import get_settings

KINDS = ("text", "integer", "decimal", "boolean", "date", "datetime")
NUMERIC_KINDS = ("integer", "decimal")
TEMPORAL_KINDS = ("date", "datetime")

POLARS_TYPES: dict[str, Any] = {
    "text": pl.String,
    "integer": pl.Int64,
    "decimal": pl.Float64,
    "boolean": pl.Boolean,
    "date": pl.Date,
    "datetime": pl.Datetime("us"),
}

MAX_SAFE_INTEGER = 2**53 - 1
ROW_GROUP = 50_000


def hidden(name: str) -> str:
    """Name for a helper column next to dataset columns. Dataset column names never start with a tab (see
    ``clean_header``), so a file with a column called "rank" or "count" cannot collide with it."""
    return chr(9) + name


def is_pattern(name: str) -> bool:
    """Polars reads "*" and "^...$" as patterns that select other columns, so no column may have such a name."""
    return name == "*" or (name.startswith("^") and name.endswith("$"))


class DataError(Exception):
    """A problem with the user's data or request. The message is safe to show to the user."""


def kind_of(dtype: Any) -> str:
    if dtype == pl.String:
        return "text"
    if dtype.is_integer():
        return "integer"
    if dtype.is_float() or dtype.is_decimal():
        return "decimal"
    if dtype == pl.Boolean:
        return "boolean"
    if dtype == pl.Date:
        return "date"
    if dtype.is_temporal():
        return "datetime"
    return "text"


def scan(path: Path) -> pl.LazyFrame:
    return pl.scan_parquet(path, glob=False)


def schema_of(lf: pl.LazyFrame) -> dict[str, str]:
    return {name: kind_of(dtype) for name, dtype in lf.collect_schema().items()}


def columns_meta(lf: pl.LazyFrame) -> list[dict[str, str]]:
    return [{"name": n, "type": k} for n, k in schema_of(lf).items()]


def collect(lf: pl.LazyFrame) -> pl.DataFrame:
    return lf.collect(engine="streaming")


def row_count(lf: pl.LazyFrame) -> int:
    return int(collect(lf.select(pl.len())).item())


def sink(lf: pl.LazyFrame, path: Path) -> None:
    lf.sink_parquet(path, compression="zstd", row_group_size=ROW_GROUP, maintain_order=True)


def json_value(value: Any) -> Any:
    """Convert a cell to JSON without losing precision: integers JavaScript cannot represent become strings."""
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_SAFE_INTEGER else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def json_rows(df: pl.DataFrame) -> list[list[Any]]:
    return [[json_value(v) for v in row] for row in df.iter_rows()]


def require_columns(schema: dict[str, str], names: list[str]) -> None:
    for name in names:
        if name not in schema:
            raise DataError(f"There is no column named “{name}” in this dataset.")


def require_numeric(schema: dict[str, str], name: str, purpose: str = "This operation") -> None:
    require_columns(schema, [name])
    if schema[name] not in NUMERIC_KINDS:
        raise DataError(f"{purpose} needs a numeric column, but “{name}” contains {schema[name]} values.")


# Heavy queries share a small number of slots so that parallel requests cannot exhaust memory.
_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()
SLOT_WAIT_SECONDS = 20.0


class BusyError(Exception):
    pass


@contextmanager
def query_slot() -> Iterator[None]:
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(get_settings().max_concurrent_queries)
    if not _slots.acquire(timeout=SLOT_WAIT_SECONDS):
        raise BusyError("The server is busy with other analyses. Try again in a moment.")
    try:
        yield
    finally:
        _slots.release()
