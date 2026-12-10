"""Profile, quality score and chart data against known answers."""

from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta

import pytest

from app.data.charts import ChartSpec, chart_table, compute_chart
from app.data.frames import DataError
from app.data.profile import build_profile
from tests.datakit import load, parquet


def col(profile, name):
    return next(c for c in profile["columns"] if c["name"] == name)


def chart(path, **spec):
    return compute_chart(path, ChartSpec(**spec))


# -- profile


def test_numeric_statistics(tmp_path):
    values = [2, 4, 4, 4, 5, 5, 7, 9, 100]
    c = col(build_profile(parquet(tmp_path, {"v": values})), "v")
    q = statistics.quantiles(values, n=4, method="inclusive")
    assert (c["min"], c["max"], c["sum"]) == (2, 100, 140)
    assert c["mean"] == pytest.approx(140 / 9) and c["std"] == pytest.approx(statistics.stdev(values))
    assert [c["q1"], c["median"], c["q3"]] == q == [4, 5, 7]
    assert c["outliers"]["count"] == 1 and c["outliers"]["examples"] == [100]
    assert (c["outliers"]["low"], c["outliers"]["high"]) == (-0.5, 11.5)
    assert sum(b["count"] for b in c["histogram"]) == 9


def test_missing_duplicates_and_score(tmp_path):
    p = build_profile(parquet(tmp_path, {"a": [1, 1, 2, None], "b": ["x", "x", "y ", "Y"]}))
    assert p["missing_cells"] == 1 and p["duplicate_rows"] == 1
    parts = {c["key"]: c for c in p["quality"]["components"]}
    assert parts["completeness"]["ratio"] == 7 / 8
    assert parts["uniqueness"]["ratio"] == 3 / 4
    assert parts["consistency"]["ratio"] == 3 / 4  # "y " differs from "Y" by a space and case
    assert p["quality"]["score"] == int(40 * 7 / 8 + 25 + 20 * 3 / 4 + 15 * 3 / 4)


def test_invalid_values_in_a_mostly_numeric_column(tmp_path):
    r = load(tmp_path, "a.csv", "v\n" + "".join(f"{i}\n" for i in range(9)) + "abc\n")
    c = col(build_profile(r.path), "v")
    issue = next(i for i in c["issues"] if i["code"] == "invalid_values")
    assert issue["count"] == 1 and issue["examples"] == ["abc"]


def test_clean_and_empty_data(tmp_path):
    p = build_profile(parquet(tmp_path, {"a": [1, 2], "b": ["x", "y"]}))
    assert p["quality"]["score"] == 100 and p["suggestions"] == []
    empty = load(tmp_path, "e.csv", "a,b\n")
    assert build_profile(empty.path)["quality"]["score"] is None


def test_suggestions_are_valid_operations(tmp_path):
    from app.data.transform import parse_operations

    r = load(tmp_path, "a.csv", 'name,price,empty\nAnn ,"$1,000",\nn/a,$5,\nBob,$7,\nBob,$7,\n')
    p = build_profile(r.path)
    ops = [s["operation"] for s in p["suggestions"]]
    assert {o["op"] for o in ops} >= {"remove_duplicates", "mark_missing", "remove_columns", "change_type"}
    parse_operations(ops)


def test_spelling_variants_get_a_working_suggestion(tmp_path):
    from app.data.transform import parse_operations

    values = ["North"] * 5 + ["north ", "NORTH", " North", "South", "west", "west "]
    p = build_profile(parquet(tmp_path, {"region": values}))
    ops = [s["operation"] for s in p["suggestions"] if s["operation"]["op"] == "replace_values"]
    mapping = ops[0]["replacements"]
    parse_operations(ops)
    # Works on the raw value and after trimming; correct spellings are left alone.
    assert {v: mapping.get(v, v) for v in values} == {
        "North": "North", "north ": "North", "NORTH": "North", " North": "North", "South": "South",
        "west": "west", "west ": "west",
    }  # fmt: skip
    assert mapping["north"] == "North"
    assert "respell" not in col(p, "region")


def test_spelling_ties_prefer_ordinary_capitalisation(tmp_path):
    values = ["LVIV", "Lviv", "lviv", "pl", "PL", " Oslo", "Oslo"] * 2
    p = build_profile(parquet(tmp_path, {"city": values}))
    ops = [s["operation"] for s in p["suggestions"] if s["operation"]["op"] == "replace_values"]
    assert ops[0]["replacements"] == {"LVIV": "Lviv", "lviv": "Lviv", "pl": "PL", " Oslo": "Oslo"}


def test_frequent_outliers_are_called_uneven(tmp_path):
    p = build_profile(
        parquet(tmp_path, {"few": [*range(50), *range(50), 10_000], "many": [10, 11, 12] * 30 + [79] * 11})
    )
    few, many = (
        next(i["message"] for i in col(p, c)["issues"] if i["code"] == "outliers") for c in ("few", "many")
    )
    assert "simply uneven" not in few and "simply uneven" in many


def test_dates_and_constant_columns(tmp_path):
    p = build_profile(parquet(tmp_path, {"d": [date(2024, 1, 1), date(2024, 3, 1), None], "k": [1, 1, 1]}))
    assert col(p, "d")["span_days"] == 60 and col(p, "d")["min"] == "2024-01-01"
    assert any(i["code"] == "constant" for i in col(p, "k")["issues"])


def test_extreme_numbers(tmp_path):
    p = build_profile(parquet(tmp_path, {"i": [2**62, 2**62, 2**62, 1], "f": [1e308, 1e308, -1e308, 1e-300]}))
    assert col(p, "i")["sum"] == str(3 * 2**62 + 1)  # no 64-bit overflow
    assert col(p, "f")["max"] == 1e308


# -- charts


@pytest.fixture
def orders(tmp_path):
    return parquet(
        tmp_path,
        {
            "region": ["N", "N", "S", None, "S", "W"],
            "amount": [10.0, 20.0, 5.0, 7.0, None, -2.0],
            "day": [
                date(2024, 1, 5),
                date(2024, 1, 20),
                date(2024, 3, 1),
                date(2024, 3, 2),
                None,
                date(2024, 4, 30),
            ],
            "qty": [1, 2, 3, 4, 5, 6],
        },
    )


def test_bar_sum_matches_records(orders):
    c = chart(orders, type="bar", x="region", y="amount", aggregation="sum")
    assert {d["x"]: d["v"][0] for d in c["data"]} == {"N": 30, "(missing)": 7, "S": 5, "W": -2}
    assert [d["x"] for d in c["data"]] == ["N", "(missing)", "S", "W"]
    assert any("1 row(s) have no “amount”" in n for n in c["notes"])


def test_other_bucket_is_recomputed_from_rows(tmp_path):
    path = parquet(
        tmp_path, {"k": ["a"] * 1 + ["b"] * 3 + ["c"] * 1 + ["d"] * 2, "v": [100.0, 10, 20, 30, 5, 1, 2]}
    )
    c = chart(path, type="bar", x="k", y="v", aggregation="mean", limit=3)
    assert [(d["x"], d["v"][0]) for d in c["data"]] == [
        ("a", 100),
        ("b", 20),
        ("Other", pytest.approx(8 / 3)),
    ]


def test_grouped_bar(orders):
    c = chart(orders, type="bar", x="region", group="qty", aggregation="count")
    assert len(c["series"]) == 6 and sum(sum(d["v"]) for d in c["data"]) == 6


def test_pie_rules(orders):
    c = chart(orders, type="pie", x="region")
    assert sum(d["share"] for d in c["data"]) == pytest.approx(100, abs=0.01)
    for spec in (
        {"y": "amount", "aggregation": "mean"},
        {"y": "amount", "aggregation": "sum"},
        {"group": "qty"},
    ):
        with pytest.raises(DataError):
            chart(orders, type="pie", x="region", **spec)


def test_time_series_fills_periods_honestly(orders):
    c = chart(orders, type="time_series", x="day", grain="month")
    assert [(d["x"], d["v"][0]) for d in c["data"]] == [
        ("2024-01", 2),
        ("2024-02", 0),
        ("2024-03", 2),
        ("2024-04", 1),
    ]
    assert c["rows_excluded"] == [{"reason": "missing date “day”", "count": 1}]
    c = chart(orders, type="time_series", x="day", grain="month", y="amount", aggregation="sum")
    assert [d["v"][0] for d in c["data"]] == [30, None, 12, -2]
    assert any("gaps" in n for n in c["notes"])


def test_time_series_needs_dates_and_line_needs_order(orders):
    with pytest.raises(DataError, match="date column"):
        chart(orders, type="time_series", x="region")
    with pytest.raises(DataError, match="ordered"):
        chart(orders, type="line", x="region")
    assert [d["x"] for d in chart(orders, type="line", x="qty", y="amount", aggregation="sum")["data"]] == [
        1,
        2,
        3,
        4,
        5,
        6,
    ]


def test_accounting_adds_up(orders):
    c = chart(orders, type="time_series", x="day", filters=[{"column": "qty", "op": "gt", "value": 1}])
    assert (
        c["rows_total"]
        == c["rows_filtered_out"] + sum(e["count"] for e in c["rows_excluded"]) + c["rows_used"]
        == 6
    )


def test_scatter_and_correlation(tmp_path):
    path = parquet(tmp_path, {"x": [1.0, 2, 3, 4, None], "y": [2.0, 4, 6, 8, 1]})
    c = chart(path, type="scatter", x="x", y="y")
    assert c["correlation"] == {"r": 1.0, "n": 4} and len(c["data"]) == 4 and c["rows_used"] == 4
    big = parquet(tmp_path, {"x": list(range(10_000)), "y": list(range(10_000))})
    c = chart(big, type="scatter", x="x", y="y")
    assert len(c["data"]) == 2000 and any("every 5th" in n for n in c["notes"])


def test_histogram_counts_every_value(tmp_path):
    path = parquet(tmp_path, {"v": [0, 1, 2, 3, 4, 5, 6, 7, 8, 10, None]})
    c = chart(path, type="histogram", x="v", bins=5)
    assert [d["v"][0] for d in c["data"]] == [2, 2, 2, 2, 2] and c["rows_excluded"][0]["count"] == 1


def test_weeks_quarters_and_hours(tmp_path):
    start = datetime(2024, 1, 1)
    path = parquet(tmp_path, {"t": [start + timedelta(hours=i) for i in range(30)]})
    assert chart(path, type="time_series", x="t")["grain"] == "hour"
    assert [d["v"][0] for d in chart(path, type="time_series", x="t", grain="day")["data"]] == [24, 6]
    path = parquet(tmp_path, {"t": [date(2023, 12, 31), date(2024, 1, 1), date(2024, 4, 1)]})
    assert [d["x"] for d in chart(path, type="time_series", x="t", grain="quarter")["data"]] == [
        "2023-Q4",
        "2024-Q1",
        "2024-Q2",
    ]
    assert [d["x"] for d in chart(path, type="time_series", x="t", grain="week")["data"]][:2] == [
        "2023-12-25",
        "2024-01-01",
    ]


def test_empty_selection_and_unknown_columns(orders):
    with pytest.raises(DataError, match="No rows"):
        chart(orders, type="bar", x="region", filters=[{"column": "qty", "op": "gt", "value": 99}])
    with pytest.raises(DataError, match="no column"):
        chart(orders, type="bar", x="nope")


def test_chart_table(orders):
    header, data = chart_table(chart(orders, type="pie", x="region"))
    assert header == ["region", "Number of rows", "share_percent"] and len(data) == 4
