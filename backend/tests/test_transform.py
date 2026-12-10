"""Cleaning steps checked against hand-computed results. The source file must never change."""

from __future__ import annotations

import hashlib
from datetime import date, datetime

import polars as pl
import pytest

from app.data.frames import DataError, scan, schema_of
from tests.datakit import apply, column, parquet, rows


@pytest.fixture
def sales(tmp_path):
    return parquet(
        tmp_path,
        {
            "region": ["North", "north ", None, "South", "North", "N/A"],
            "amount": [10, 20, None, 40, 10, 5],
            "price": [1.5, None, 2.5, 4.0, 1.5, 0.0],
        },
    )


def test_source_is_never_modified(tmp_path, sales):
    before = hashlib.sha256(sales.read_bytes()).hexdigest()
    apply(tmp_path, sales, {"op": "remove_duplicates"}, {"op": "remove_columns", "columns": ["price"]})
    assert hashlib.sha256(sales.read_bytes()).hexdigest() == before


def test_duplicates(tmp_path, sales):
    out, eff = apply(tmp_path, sales, {"op": "remove_duplicates"})
    assert eff[0]["rows_before"] == 6 and eff[0]["rows_after"] == 5
    out, _ = apply(tmp_path, sales, {"op": "remove_duplicates", "columns": ["amount"], "keep": "last"})
    assert column(out, "amount") == [20, None, 40, 10, 5]


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [("mean", [10, 20, 17, 40, 10, 5]), ("median", [10, 20, 10, 40, 10, 5]), ("mode", [10, 20, 10, 40, 10, 5]),
     ("forward", [10, 20, 20, 40, 10, 5]), ("backward", [10, 20, 40, 40, 10, 5])],
)  # fmt: skip
def test_fill_strategies(tmp_path, sales, strategy, expected):
    out, eff = apply(tmp_path, sales, {"op": "handle_missing", "columns": ["amount"], "strategy": strategy})
    assert column(out, "amount") == expected and eff[0]["cells_changed"] == 1


def test_fractional_mean_turns_an_integer_column_into_decimal_with_a_warning(tmp_path):
    src = parquet(tmp_path, {"n": [1, 2, None]})
    out, eff = apply(tmp_path, src, {"op": "handle_missing", "columns": ["n"], "strategy": "mean"})
    assert column(out, "n") == [1.0, 2.0, 1.5] and "decimal" in eff[0]["warnings"][0]


def test_fill_value_and_drop(tmp_path, sales):
    out, _ = apply(
        tmp_path,
        sales,
        {"op": "handle_missing", "columns": ["region"], "strategy": "fill_value", "value": "Unknown"},
    )
    assert column(out, "region")[2] == "Unknown"
    out, eff = apply(
        tmp_path, sales, {"op": "handle_missing", "columns": ["region", "price"], "strategy": "drop_rows"}
    )
    assert eff[0]["rows_after"] == 4
    with pytest.raises(DataError, match="whole number"):
        apply(
            tmp_path,
            sales,
            {"op": "handle_missing", "columns": ["amount"], "strategy": "fill_value", "value": 1.5},
        )
    with pytest.raises(DataError, match="not a valid integer"):
        apply(
            tmp_path,
            sales,
            {"op": "handle_missing", "columns": ["amount"], "strategy": "fill_value", "value": "abc"},
        )


def test_mark_missing_and_normalise(tmp_path, sales):
    out, eff = apply(
        tmp_path, sales,
        {"op": "mark_missing", "columns": ["region"], "tokens": ["n/a"]},
        {"op": "normalise", "columns": ["region"], "method": "trim"},
        {"op": "normalise", "columns": ["region"], "method": "title_case"},
    )  # fmt: skip
    assert column(out, "region") == ["North", "North", None, "South", "North", None]
    assert [e["cells_changed"] for e in eff] == [1, 1, 1]


def test_scaling(tmp_path):
    src = parquet(tmp_path, {"v": [0.0, 5.0, 10.0, None], "c": [1, 1, 1, 1]})
    out, _ = apply(tmp_path, src, {"op": "normalise", "columns": ["v"], "method": "min_max"})
    assert column(out, "v") == [0.0, 0.5, 1.0, None]
    out, _ = apply(tmp_path, src, {"op": "normalise", "columns": ["v"], "method": "z_score"})
    assert column(out, "v") == [-1.0, 0.0, 1.0, None]
    with pytest.raises(DataError, match="same"):
        apply(tmp_path, src, {"op": "normalise", "columns": ["c"], "method": "min_max"})


def test_change_type_never_drops_values_silently(tmp_path):
    src = parquet(tmp_path, {"t": ["$1,234.50", "(12.5)", "45%", "7", None, "abc", "1.234,5"]})
    step = {"op": "change_type", "column": "t", "to": "decimal"}
    with pytest.raises(DataError, match="2 value"):
        apply(tmp_path, src, step)
    out, eff = apply(tmp_path, src, {**step, "on_error": "missing"})
    assert column(out, "t") == [1234.5, -12.5, 45.0, 7.0, None, None, None]
    assert eff[0]["became_missing"] == 2 and any("percentage" in w for w in eff[0]["warnings"])
    src = parquet(tmp_path, {"t": ["1.234,5", "2,25", "1 000,00 €"]})
    out, _ = apply(tmp_path, src, {**step, "decimal_separator": ","})
    assert column(out, "t") == [1234.5, 2.25, 1000.0]


def test_change_type_dates_and_integers(tmp_path):
    src = parquet(
        tmp_path,
        {
            "d": ["01/02/2024", "03/04/2024"],
            "n": ["9007199254740993", "12"],
            "f": [1.0, 2.5],
            "b": ["Yes", "no"],
        },
    )
    out, _ = apply(tmp_path, src, {"op": "change_type", "column": "d", "to": "date", "date_order": "dmy"})
    assert column(out, "d") == [date(2024, 2, 1), date(2024, 4, 3)]
    out, _ = apply(tmp_path, src, {"op": "change_type", "column": "d", "to": "date", "date_order": "mdy"})
    assert column(out, "d") == [date(2024, 1, 2), date(2024, 3, 4)]
    out, _ = apply(tmp_path, src, {"op": "change_type", "column": "n", "to": "integer"})
    assert column(out, "n") == [9007199254740993, 12]
    with pytest.raises(DataError, match=r"2\.5"):
        apply(tmp_path, src, {"op": "change_type", "column": "f", "to": "integer"})
    out, _ = apply(tmp_path, src, {"op": "change_type", "column": "b", "to": "boolean"})
    assert column(out, "b") == [True, False]


def test_datetime_to_date_warns_about_lost_time(tmp_path):
    src = parquet(tmp_path, {"t": [datetime(2024, 1, 1, 5), datetime(2024, 1, 2)]})
    out, eff = apply(tmp_path, src, {"op": "change_type", "column": "t", "to": "date"})
    assert column(out, "t") == [date(2024, 1, 1), date(2024, 1, 2)] and "1 value" in eff[0]["warnings"][0]


def test_filters(tmp_path, sales):
    def kept(*conds, **kw):
        out, eff = apply(tmp_path, sales, {"op": "filter_rows", "conditions": list(conds), **kw})
        return column(out, "amount"), eff[0]["warnings"]

    assert kept({"column": "amount", "op": "gt", "value": 10}) == (
        [20, 40],
        kept({"column": "amount", "op": "gt", "value": 10})[1],
    )
    assert "1 row(s) have a missing value" in kept({"column": "amount", "op": "gt", "value": 10})[1][0]
    assert kept({"column": "amount", "op": "gt", "value": 10}, action="remove")[0] == [10, None, 10, 5]
    assert kept({"column": "amount", "op": "gte", "value": "10.5"})[0] == [20, 40]
    assert kept({"column": "region", "op": "contains", "value": "NORTH"})[0] == [10, 20, 10]
    assert kept({"column": "region", "op": "is_missing"})[0] == [None]
    assert kept({"column": "amount", "op": "between", "values": [20, 10]})[0] == [10, 20, 10]
    assert kept(
        {"column": "amount", "op": "in", "values": [5, 40]}, {"column": "price", "op": "eq", "value": 0}
    )[0] == [5]
    assert kept(
        {"column": "amount", "op": "eq", "value": 5},
        {"column": "amount", "op": "eq", "value": 40},
        match="any",
    )[0] == [40, 5]
    for bad in (
        {"column": "nope", "op": "eq", "value": 1},
        {"column": "region", "op": "gt", "value": 1},
        {"column": "amount", "op": "contains", "value": "1"},
        {"column": "amount", "op": "eq"},
    ):
        with pytest.raises(DataError):
            kept(bad)


def test_sort_rename_remove_columns(tmp_path, sales):
    out, _ = apply(
        tmp_path,
        sales,
        {"op": "sort", "by": [{"column": "amount", "descending": True}, {"column": "region"}]},
    )
    assert column(out, "amount") == [40, 20, 10, 10, 5, None]
    out, _ = apply(
        tmp_path, sales, {"op": "rename_column", "column": "amount", "new_name": " Total  amount "}
    )
    assert list(schema_of(scan(out))) == ["region", "Total amount", "price"]
    with pytest.raises(DataError, match="already"):
        apply(tmp_path, sales, {"op": "rename_column", "column": "amount", "new_name": "price"})
    with pytest.raises(DataError, match="remain"):
        apply(tmp_path, sales, {"op": "remove_columns", "columns": ["region", "amount", "price"]})


def test_calculated_column(tmp_path, sales):
    out, eff = apply(
        tmp_path, sales, {"op": "calculated_column", "name": "unit", "formula": "amount / price"}
    )
    assert column(out, "unit") == [
        pytest.approx(6.6666666667),
        None,
        None,
        10.0,
        pytest.approx(6.6666666667),
        None,
    ]
    assert eff[0]["became_missing"] == 1  # 5 / 0
    with pytest.raises(DataError, match="already"):
        apply(tmp_path, sales, {"op": "calculated_column", "name": "price", "formula": "1"})


def test_replace_values_swaps_without_chaining(tmp_path):
    src = parquet(tmp_path, {"t": ["a", "b", "c", None]})
    out, eff = apply(
        tmp_path,
        src,
        {"op": "replace_values", "column": "t", "replacements": {"a": "b", "b": "a", "c": None}},
    )
    assert (
        column(out, "t") == ["b", "a", None, None]
        and eff[0]["cells_changed"] == 3
        and eff[0]["became_missing"] == 1
    )


def test_unknown_operations_and_fields_are_rejected(tmp_path, sales):
    for step in (
        {"op": "eval", "code": "1"},
        {"op": "remove_duplicates", "exec": "x"},
        {"op": "sort", "by": []},
        {},
    ):
        with pytest.raises(DataError):
            apply(tmp_path, sales, step)
    with pytest.raises(DataError, match="At most"):
        apply(tmp_path, sales, *[{"op": "remove_duplicates"}] * 21)


def test_empty_dataset(tmp_path):
    src = parquet(tmp_path, {"a": [], "b": []}, {"a": pl.Int64, "b": pl.String})
    out, _ = apply(
        tmp_path,
        src,
        {"op": "remove_duplicates"},
        {"op": "calculated_column", "name": "c", "formula": "a * 2"},
    )
    assert rows(out) == []
