"""Exports: values survive a round trip and spreadsheet formulas are neutralised."""

from __future__ import annotations

import csv
from datetime import date, datetime

import openpyxl
import pytest

from app.data.export import export_csv, export_xlsx, table_csv
from app.data.frames import DataError
from tests.datakit import load, parquet, rows

ATTACKS = ["=1+1", "+cmd|' /C calc'!A0", "-2+3", "@SUM(1)", "\t=1", '=HYPERLINK("http://x","y")', "＝1+1"]


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.reader(fh))


def test_csv_formula_injection_is_neutralised(tmp_path):
    src = parquet(
        tmp_path, {"t": [*ATTACKS, "-5", "+3.2", "safe", None], "=evil()": [1] * (len(ATTACKS) + 4)}
    )
    info = export_csv(src, tmp_path / "o.csv")
    data = read_csv(tmp_path / "o.csv")
    assert data[0] == ["t", "'=evil()"]
    assert [r[0] for r in data[1:]] == ["'" + a for a in ATTACKS] + ["-5", "+3.2", "safe", ""]
    assert info["altered_cells"] == len(ATTACKS) + 1
    raw = export_csv(src, tmp_path / "raw.csv", spreadsheet_safe=False)
    assert raw["altered_cells"] == 0 and read_csv(tmp_path / "raw.csv")[1][0] == "=1+1"


def test_csv_round_trip(tmp_path):
    src = parquet(
        tmp_path,
        {
            "n": [1, None, 2**60],
            "f": [0.1, 1e-9, -2.5],
            "d": [date(2024, 1, 2), None, date(1800, 1, 1)],
            "t": ['q"uo,te', "línea\n2", "Київ"],
            "b": [True, None, False],
        },
    )
    export_csv(src, tmp_path / "o.csv")
    assert rows(load(tmp_path, "back.csv", (tmp_path / "o.csv").read_bytes()).path) == rows(src)


def test_xlsx_cells_are_never_formulas(tmp_path):
    src = parquet(
        tmp_path,
        {
            "t": [*ATTACKS, "00742"],
            "n": [2**60, 5, None, 1, 2, 3, 4, 5],
            "d": [date(1850, 1, 1), date(2024, 2, 29)] + [None] * 6,
            "at": [datetime(2024, 1, 1, 5, 6, 7)] * 8,
        },
    )
    info = export_xlsx(src, tmp_path / "o.xlsx")
    ws = openpyxl.load_workbook(tmp_path / "o.xlsx")["Data"]
    cells = list(ws.iter_rows(min_row=2))
    assert all(r[0].data_type in ("s", "inlineStr") for r in cells)
    assert [r[0].value for r in cells] == [*ATTACKS, "00742"]
    assert cells[0][1].value == str(2**60) and cells[1][1].value == 5
    assert cells[0][2].value == "1850-01-01" and cells[1][2].value == datetime(2024, 2, 29)
    assert cells[0][3].value == datetime(2024, 1, 1, 5, 6, 7) and info["cells_as_text"] == 2


def test_xlsx_limits_are_explained(tmp_path, monkeypatch):
    with pytest.raises(DataError, match="characters"):
        export_xlsx(parquet(tmp_path, {"t": ["x" * 40_000]}), tmp_path / "o.xlsx")
    monkeypatch.setattr("app.data.export.EXCEL_MAX_ROWS", 2)
    with pytest.raises(DataError, match="CSV"):
        export_xlsx(parquet(tmp_path, {"t": ["a", "b"]}), tmp_path / "o.xlsx")


def test_table_csv():
    assert table_csv(["=a", "b"], [["@x", None], ["y", -1.5]]) == "﻿'=a,b\r\n'@x,\r\ny,-1.5\r\n"
