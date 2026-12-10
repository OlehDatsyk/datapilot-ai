"""Parsing and type detection: nothing may be dropped, rounded or reinterpreted silently."""

from __future__ import annotations

import tracemalloc
import zipfile
from datetime import date, datetime

import pytest

from app.config import get_settings
from app.data.frames import DataError
from app.data.ingest import format_for, validate_file
from app.data.transform import parse_operations
from tests.datakit import codes, column, dumps, kinds, load, rows, xlsx


def test_types_are_detected_over_the_whole_column(tmp_path):
    body = "id,price,ok,day,at,name\n" + "".join(
        f"{i},{i}.5,{'true' if i % 2 else 'false'},2024-01-{i:02d},2024-01-01T10:00:{i:02d},n{i}\n"
        for i in range(1, 29)
    )
    r = load(tmp_path, "a.csv", body)
    assert kinds(r) == {
        "id": "integer",
        "price": "decimal",
        "ok": "boolean",
        "day": "date",
        "at": "datetime",
        "name": "text",
    }
    assert r.row_count == 28
    assert rows(r.path)[0] == (1, 1.5, True, date(2024, 1, 1), datetime(2024, 1, 1, 10, 0, 1), "n1")


def test_one_bad_value_at_the_end_keeps_the_column_as_text(tmp_path):
    r = load(tmp_path, "a.csv", "v\n" + "1\n" * 60_000 + "oops\n")
    assert kinds(r) == {"v": "text"}
    assert "mixed_types" in codes(r)
    assert column(r.path, "v")[-1] == "oops" and r.row_count == 60_001


def test_identifiers_and_big_numbers_are_not_damaged(tmp_path):
    r = load(
        tmp_path,
        "a.csv",
        "zip,card,precise,big\n00742,12345678901234567890,0.12345678901234567891,9007199254740993\n10115,1,2.5,2\n",
    )
    assert kinds(r) == {"zip": "text", "card": "text", "precise": "text", "big": "integer"}
    assert rows(r.path)[0] == ("00742", "12345678901234567890", "0.12345678901234567891", 9007199254740993)


def test_ambiguous_dates_are_never_guessed(tmp_path):
    r = load(tmp_path, "a.csv", "a,b,c\n01/02/2024,13/02/2024,02/13/2024\n03/04/2024,01/02/2024,01/02/2024\n")
    assert kinds(r) == {"a": "text", "b": "date", "c": "date"}
    assert "ambiguous_date" in codes(r)
    assert column(r.path, "b") == [date(2024, 2, 13), date(2024, 2, 1)]
    assert column(r.path, "c") == [date(2024, 2, 13), date(2024, 1, 2)]


def test_impossible_dates_stay_visible(tmp_path):
    r = load(tmp_path, "a.csv", "d\n2024-02-30\n2024-02-28\n2024-03-01\n2024-03-02\n2024-03-03\n2024-03-04\n")
    assert kinds(r) == {"d": "text"}
    assert column(r.path, "d")[0] == "2024-02-30"


def test_time_zones_are_converted_to_utc(tmp_path):
    r = load(
        tmp_path, "a.csv", "t\n2024-06-01T12:00:00+02:00\n2024-06-01T12:00:00Z\n2024-06-01 12:00:00-05:30\n"
    )
    assert column(r.path, "t") == [
        datetime(2024, 6, 1, 10),
        datetime(2024, 6, 1, 12),
        datetime(2024, 6, 1, 17, 30),
    ]
    assert "timezone" in codes(r)


def test_placeholders_become_missing_and_are_reported(tmp_path):
    r = load(tmp_path, "a.csv", "n,t\n1,x\nN/A,N/A\n-,y\n4,z\n")
    assert column(r.path, "n") == [1, None, None, 4]
    assert column(r.path, "t") == ["x", "N/A", "y", "z"]  # text columns keep their values
    assert next(n for n in r.notes if n["code"] == "placeholders")["count"] == 2


def test_uneven_rows_are_kept_and_reported(tmp_path):
    r = load(tmp_path, "a.csv", "a,b\n1\n2,3,extra,more\n\n4,5\n")
    assert [c["name"] for c in r.columns] == ["a", "b", "_extra_cells"]
    assert rows(r.path) == [(1, None, None), (2, 3, "extra,more"), (4, 5, None)]
    assert {"short_rows", "long_rows", "blank_lines"} <= codes(r)


def test_headers_are_cleaned(tmp_path):
    r = load(tmp_path, "a.csv", " a ,a,,b\n1,2,3,4\n")
    assert [c["name"] for c in r.columns] == ["a", "a_2", "column_3", "b"]
    assert {"duplicate_headers", "unnamed_columns"} <= codes(r)


def test_quotes_newlines_unicode_and_delimiters(tmp_path):
    r = load(
        tmp_path, "a.csv", 'město;note\nBrno;"line 1\nline 2; ""quoted"""\nКиїв;😀\n'.encode("utf-8-sig")
    )
    assert rows(r.path) == [("Brno", 'line 1\nline 2; "quoted"'), ("Київ", "😀")]
    assert [c["name"] for c in r.columns] == ["město", "note"]
    r = load(tmp_path, "b.tsv", "a\tb\n1\t2\n")
    assert rows(r.path) == [(1, 2)]
    r = load(tmp_path, "c.csv", "a,b\nŽluť,1\n".encode("windows-1250"), encoding="windows-1250")
    assert rows(r.path) == [("Žluť", 1)]
    r = load(tmp_path, "d.csv", "a,b\nx,1\n".encode("utf-16"))
    assert rows(r.path) == [("x", 1)]


def test_no_header_option(tmp_path):
    r = load(tmp_path, "a.csv", "1,2\n3,4\n", has_header=False)
    assert rows(r.path) == [(1, 2), (3, 4)] and [c["name"] for c in r.columns] == ["column_1", "column_2"]


def test_header_only_and_empty_files(tmp_path):
    r = load(tmp_path, "a.csv", "a,b\n")
    assert r.row_count == 0 and "no_rows" in codes(r)
    for body in ("", "\n\n\n"):
        with pytest.raises(DataError):
            load(tmp_path, "b.csv", body)


def test_broken_csv_is_refused_not_guessed(tmp_path):
    with pytest.raises(DataError, match=r"broken|unclosed"):
        load(tmp_path, "a.csv", 'a,b\n1,"never closed\n2,3\n')


def test_limits(tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "max_rows", 3)
    with pytest.raises(DataError, match="more than 3 rows"):
        load(tmp_path, "a.csv", "a\n1\n2\n3\n4\n")
    monkeypatch.setattr(s, "max_columns", 2)
    for name, body in (("b.csv", "a,b,c\n1,2,3\n"), ("b.json", '[{"a":1,"b":2,"c":3}]')):
        with pytest.raises(DataError, match="columns"):
            load(tmp_path, name, body)
    monkeypatch.setattr(s, "max_cell_chars", 100)
    with pytest.raises(DataError, match="characters"):
        load(tmp_path, "c.csv", "a\n" + "x" * 101 + "\n")


# -- JSON


def test_json_layouts(tmp_path):
    expected = [(1, "x"), (2, None)]
    for body in (
        '[{"a":1,"b":"x"},{"a":2}]',
        '{"a":1,"b":"x"}\n{"a":2}\n',
        '{"meta":{"n":2},"data":[{"a":1,"b":"x"},{"a":2}]}',
    ):
        assert rows(load(tmp_path, "a.json", body).path) == expected
    assert rows(load(tmp_path, "a.json", '{"a":1,"b":"x"}').path) == [(1, "x")]


def test_json_keeps_native_types_and_precision(tmp_path):
    r = load(
        tmp_path,
        "a.json",
        '[{"code":"42","n":0.1,"big":12345678901234567890,"f":true,"z":1.10},{"code":"7","n":2,"big":1,"f":false,"z":2.0}]',
    )
    assert kinds(r) == {"code": "text", "n": "decimal", "big": "text", "f": "boolean", "z": "decimal"}
    assert column(r.path, "big")[0] == "12345678901234567890"


def test_json_nested_values(tmp_path):
    r = load(tmp_path, "a.json", dumps([{"a": {"b": 1}, "a.b": 2, "tags": ["x", 1.5]}]))
    assert rows(r.path) == [(1, 2, '["x", 1.5]')]
    assert [c["name"] for c in r.columns] == ["a.b", "a.b_2", "tags"]


@pytest.mark.parametrize(
    "body",
    [
        "[1,2,3]",
        '[{"a":1},',
        '{"a":',
        "[[1,2]]",
        '[{"a":NaN}]',
        "[]",
        '[{"a":' + "[" * 5000 + "]" * 5000 + "}]",
    ],
)
def test_bad_json_is_refused(tmp_path, body):
    with pytest.raises(DataError):
        load(tmp_path, "a.json", body)


@pytest.mark.parametrize(
    "body",
    [
        "[" * 100_000,
        '[{"a":' * 50_000,
        '{"data":' * 50_000,
        '{"a":' * 900 + "1" + "}" * 900,
        ('{"a":' * 90_000 + "1" + "}" * 90_000 + "\n") * 2,
        '[{"' + "k" * 50_000 + '": 1}]',
    ],
    ids=["arrays", "records", "wrapper", "deep object", "deep lines", "long key"],
)
def test_extreme_nesting_is_refused_without_using_memory(tmp_path, body):
    """Found in the audit: 100 KB of "[" exhausted the server's memory."""
    tracemalloc.start()
    try:
        with pytest.raises(DataError):
            load(tmp_path, "a.json", body)
        assert tracemalloc.get_traced_memory()[1] < 60 * 1024 * 1024
    finally:
        tracemalloc.stop()


# -- XLSX


def test_xlsx_typed_cells(tmp_path):
    data = xlsx(
        tmp_path,
        {
            "S": [
                ["id", "when", "qty", "zip", "ok"],
                [1, datetime(2024, 5, 1), 2.5, "00123", True],
                [2, datetime(2024, 5, 2), None, "00456", False],
            ]
        },
    )
    r = load(tmp_path, "a.xlsx", data)
    assert kinds(r) == {"id": "integer", "when": "datetime", "qty": "decimal", "zip": "text", "ok": "boolean"}
    assert rows(r.path)[0] == (1, datetime(2024, 5, 1), 2.5, "00123", True)


def test_xlsx_sheet_choice_and_wide_rows(tmp_path):
    data = xlsx(tmp_path, {"Empty": [], "One": [["a"], [1], [2, "extra"]], "Two": [["b"], [9]]})
    r = load(tmp_path, "a.xlsx", data)
    assert rows(r.path) == [(1, None), (2, "extra")] and {"other_sheets", "long_rows"} <= codes(r)
    assert rows(load(tmp_path, "a.xlsx", data, sheet="Two").path) == [(9,)]
    with pytest.raises(DataError, match="no sheet"):
        load(tmp_path, "a.xlsx", data, sheet="Nope")


def test_xlsx_formula_without_saved_result_is_reported(tmp_path):
    r = load(tmp_path, "a.xlsx", xlsx(tmp_path, {"S": [["a", "b"], [1, "=A2*2"], [2, "=A3*2"]]}))
    note = next(n for n in r.notes if n["code"] == "unsaved_formulas")
    assert note["count"] == 2 and column(r.path, "b") == [None, None]


def test_dangerous_files_are_refused(tmp_path):
    for name, body in (
        ("x.csv", b"MZ\x90\x00"),
        ("x.csv", b"a,b\n\x00\x01"),
        ("x.json", b"%PDF-1.7"),
        ("x.xlsx", b"not a zip"),
        ("x.csv", b"PK\x03\x04"),
    ):
        path = tmp_path / name
        path.write_bytes(body)
        with pytest.raises(DataError):
            validate_file(path, name.split(".")[1])
    for name in ("a.exe", "a.xls", "a.xlsm", "a", "a.csv.html"):
        with pytest.raises(DataError):
            format_for(name)
    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<x/>")
        zf.writestr("xl/workbook.xml", "<x/>")
        zf.writestr("xl/worksheets/sheet1.xml", b"0" * (30 * 1024 * 1024))
    with pytest.raises(DataError, match="compression"):
        validate_file(bomb, "xlsx")
    macro = tmp_path / "macro.xlsx"
    with zipfile.ZipFile(macro, "w") as zf:
        for n in ("[Content_Types].xml", "xl/workbook.xml", "xl/vbaProject.bin"):
            zf.writestr(n, "x")
    with pytest.raises(DataError, match="macros"):
        validate_file(macro, "xlsx")


def test_xml_entity_attack_in_a_workbook_is_refused(tmp_path):
    good = tmp_path / "good.xlsx"
    good.write_bytes(xlsx(tmp_path, {"S": [["a"], ["x"]]}))
    evil = tmp_path / "evil.xlsx"
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(evil, "w") as dst:
        for item in src.infolist():
            body = src.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                head = b'<!DOCTYPE s [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
                start = body.index(b"<worksheet")
                body = body[:start] + head + body[start:].replace(b">x<", b">&b;<")
                assert b"&b;" in body
            dst.writestr(item, body)
    with pytest.raises(DataError):
        load(tmp_path, "evil.xlsx", evil.read_bytes())


@pytest.mark.parametrize("header", ["*", "^.*$", "^n.*$"])
def test_headers_that_are_selector_patterns(tmp_path, header):
    """Found in the audit: Polars reads such names as patterns, so they could stand for a different column."""
    r = load(tmp_path, "a.csv", f"{header},num\n1,10\n2,20\n")
    assert kinds(r) == {f"({header})": "integer", "num": "integer"}
    assert rows(r.path) == [(1, 10), (2, 20)] and "reserved_headers" in codes(r)
    r = load(tmp_path, "a.json", dumps([{header: 1, "num": 10}]))
    assert rows(r.path) == [(1, 10)]
    with pytest.raises(DataError):
        parse_operations([{"op": "rename_column", "column": "num", "new_name": header}])
