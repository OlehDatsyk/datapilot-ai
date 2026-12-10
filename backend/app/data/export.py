"""CSV and XLSX exports that are safe to open in a spreadsheet.

Spreadsheet programs run text cells that begin with = + - @ (or a tab/line break) as formulas. In CSV such
cells, and such column names, get a leading apostrophe by default; the number of altered cells is reported and
the protection can be switched off for machine-to-machine use. In XLSX every text is written as a text cell,
which is never evaluated, so nothing has to be altered.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl

from app.data.frames import MAX_SAFE_INTEGER, ROW_GROUP, DataError, collect, row_count, scan, schema_of
from app.data.infer import NUM_RE

RISKY = "=+-@\t\r\n＝＋－＠"
_RISKY_RE = r"^[=+\-@\t\r\n＝＋－＠]"
EXCEL_MAX_ROWS = 1_048_576
EXCEL_MAX_COLUMNS = 16_384
EXCEL_MAX_CHARS = 32_767
EXCEL_EPOCH = date(1900, 3, 1)  # earlier dates are wrong or unsupported in Excel


def safe_text(value: str) -> str:
    return "'" + value if value[:1] and value[0] in RISKY and not _is_number(value) else value


def _is_number(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return value.strip() == value and "_" not in value


def _risky(name: str) -> pl.Expr:
    col = pl.col(name)
    return (col.str.contains(_RISKY_RE) & ~col.str.contains(NUM_RE)).fill_null(False)


def export_csv(source: Path, dest: Path, spreadsheet_safe: bool = True) -> dict[str, Any]:
    lf = scan(source)
    schema = schema_of(lf)
    altered = 0
    texts = [n for n, k in schema.items() if k == "text"]
    if spreadsheet_safe:
        for start in range(0, len(texts), 20):
            batch = texts[start : start + 20]
            counts = collect(
                lf.select([_risky(n).sum().cast(pl.Int64).alias(str(i)) for i, n in enumerate(batch)])
            )
            altered += sum(int(v) for v in counts.row(0))
        lf = lf.with_columns(
            [pl.when(_risky(n)).then("'" + pl.col(n)).otherwise(pl.col(n)).alias(n) for n in texts]
        )
        renames = {n: safe_text(n) for n in schema if safe_text(n) != n}
        if renames:
            altered += len(renames)
            lf = lf.rename(renames)
    lf.sink_csv(
        dest, include_bom=True, line_terminator="\r\n", datetime_format="%Y-%m-%d %H:%M:%S%.f", maintain_order=True
    )  # fmt: skip
    return {"altered_cells": altered, "rows": row_count(scan(source))}


def export_xlsx(source: Path, dest: Path) -> dict[str, Any]:
    import xlsxwriter

    lf = scan(source)
    schema = schema_of(lf)
    rows = row_count(lf)
    if rows + 1 > EXCEL_MAX_ROWS:
        raise DataError(f"Excel worksheets hold at most {EXCEL_MAX_ROWS:,} rows; this dataset has {rows:,}. Export it as CSV.")  # fmt: skip
    if len(schema) > EXCEL_MAX_COLUMNS:
        raise DataError(
            f"Excel worksheets hold at most {EXCEL_MAX_COLUMNS:,} columns. Export the dataset as CSV."
        )
    for name, kind in schema.items():
        if kind == "text":
            longest = collect(lf.select(pl.col(name).str.len_chars().max())).item()
            if (longest or 0) > EXCEL_MAX_CHARS:
                raise DataError(f"“{name}” has text longer than Excel's limit of {EXCEL_MAX_CHARS:,} characters. Export the dataset as CSV.")  # fmt: skip
    as_text = 0
    book = xlsxwriter.Workbook(
        str(dest),
        {
            "constant_memory": True,
            "tmpdir": str(dest.parent),
            "strings_to_numbers": False,
            "strings_to_formulas": False,
            "strings_to_urls": False,
        },
    )
    try:
        sheet = book.add_worksheet("Data")
        bold = book.add_format({"bold": True})
        day = book.add_format({"num_format": "yyyy-mm-dd"})
        moment = book.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"})
        sheet.freeze_panes(1, 0)
        for c, name in enumerate(schema):
            sheet.write_string(0, c, name, bold)
            sheet.set_column(c, c, min(40, max(10, len(name) + 2)))
        r = 1
        for offset in range(0, rows, ROW_GROUP):
            for row in collect(lf.slice(offset, ROW_GROUP)).iter_rows():
                for c, value in enumerate(row):
                    if value is None:
                        continue
                    if isinstance(value, bool):
                        sheet.write_boolean(r, c, value)
                    elif isinstance(value, int):
                        if abs(value) > MAX_SAFE_INTEGER // 10:  # Excel keeps 15 significant digits
                            sheet.write_string(r, c, str(value))
                            as_text += 1
                        else:
                            sheet.write_number(r, c, value)
                    elif isinstance(value, float):
                        sheet.write_number(r, c, value)
                    elif isinstance(value, datetime):
                        if value.date() >= EXCEL_EPOCH:
                            sheet.write_datetime(r, c, value, moment)
                        else:
                            sheet.write_string(r, c, value.isoformat(sep=" "))
                            as_text += 1
                    elif isinstance(value, date):
                        if value >= EXCEL_EPOCH:
                            sheet.write_datetime(r, c, value, day)
                        else:
                            sheet.write_string(r, c, value.isoformat())
                            as_text += 1
                    else:
                        sheet.write_string(r, c, str(value))
                r += 1
    finally:
        book.close()
    return {"altered_cells": 0, "cells_as_text": as_text, "rows": rows}


def table_csv(header: list[str], rows: list[list[Any]]) -> str:
    """Small tables (chart data, results) as spreadsheet-safe CSV."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([safe_text(str(h)) for h in header])
    for row in rows:
        writer.writerow(["" if v is None else safe_text(v) if isinstance(v, str) else v for v in row])
    return "﻿" + buffer.getvalue()
