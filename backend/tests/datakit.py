"""Helpers for data-layer tests: write small files, import them, read the result back."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import polars as pl

from app.data.frames import collect, scan
from app.data.ingest import ImportOptions, ImportResult, import_file
from app.data.transform import parse_operations, run_steps


def load(tmp: Path, name: str, content: str | bytes, **options: Any) -> ImportResult:
    source = tmp / name
    source.write_bytes(content.encode() if isinstance(content, str) else content)
    work = tmp / f"work-{len(list(tmp.iterdir()))}"
    work.mkdir()
    kind = {"csv": "csv", "tsv": "csv", "json": "json", "ndjson": "json", "xlsx": "xlsx"}[
        name.rsplit(".", 1)[1]
    ]
    return import_file(source, kind, work, ImportOptions(**options))


def rows(path: Path) -> list[tuple[Any, ...]]:
    return collect(scan(path)).rows()


def column(path: Path, name: str) -> list[Any]:
    return collect(scan(path).select(name)).to_series().to_list()


def kinds(result: ImportResult) -> dict[str, str]:
    return {c["name"]: c["type"] for c in result.columns}


def codes(result: ImportResult) -> set[str]:
    return {n["code"] for n in result.notes}


def parquet(tmp: Path, data: dict[str, list[Any]], schema: dict[str, Any] | None = None) -> Path:
    path = tmp / f"frame-{len(list(tmp.iterdir()))}.parquet"
    pl.DataFrame(data, schema=schema).write_parquet(path)
    return path


def apply(tmp: Path, source: Path, *steps: dict[str, Any]) -> tuple[Path, list[dict[str, Any]]]:
    work = tmp / f"steps-{len(list(tmp.iterdir()))}"
    work.mkdir()
    return run_steps(source, parse_operations(list(steps)), work)


def xlsx(tmp: Path, sheets: dict[str, list[list[Any]]]) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.worksheets[0])
    for title, data in sheets.items():
        ws = wb.create_sheet(title)
        for r in data:
            ws.append(r)
    path = tmp / "_build.xlsx"
    wb.save(path)
    return path.read_bytes()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
