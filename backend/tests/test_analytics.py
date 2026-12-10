"""Every analysis operation against a small dataset whose answers were worked out by hand."""

from __future__ import annotations

from datetime import date

import pytest

from app.data.analytics import Engine, parse_query
from app.data.charts import ChartSpec, compute_chart
from app.data.frames import DataError
from app.data.profile import build_profile
from tests.datakit import parquet


@pytest.fixture
def engine(tmp_path):
    path = parquet(
        tmp_path,
        {
            "category": ["Toys", "Books", "Toys", "Food", "Books", "Toys", None, "Food"],
            "revenue": [100.0, 50.0, 150.0, 30.0, None, 50.0, 20.0, 900.0],
            "units": [1, 2, 3, 4, 5, 6, 7, 8],
            "day": [
                date(2024, 1, 1),
                date(2024, 1, 31),
                date(2024, 2, 1),
                date(2024, 2, 29),
                date(2024, 3, 1),
                date(2024, 3, 31),
                None,
                date(2024, 3, 15),
            ],
        },
    )
    return Engine(path, build_profile(path))


def run(engine, **query):
    return engine.run(parse_query(query))


def test_highest_revenue_category(engine):
    r = run(
        engine,
        op="aggregate",
        group_by=[{"column": "category"}],
        metrics=[{"agg": "sum", "column": "revenue"}],
    )
    assert r["rows"] == [["Food", 930, 71.5], ["Toys", 300, 23.1], ["Books", 50, 3.8], ["(missing)", 20, 1.5]]
    assert r["facts"][0] == "Food has the highest sum of revenue: 930 (71.5% of the total)."
    assert "The total over all 4 groups is 1,300." in r["facts"]
    assert any("1 row(s) have no “revenue”" in n for n in r["notes"])
    compute_chart(engine.path, ChartSpec(**r["chart"]))


def test_metrics_without_groups(engine):
    r = run(
        engine,
        op="aggregate",
        metrics=[{"agg": a, "column": "units"} for a in ("mean", "median", "min", "max")],
    )
    assert r["rows"] == [[4.5, 4.5, 1, 8]]
    r = run(
        engine, op="aggregate", metrics=[{"agg": "count"}, {"agg": "count_distinct", "column": "category"}]
    )
    assert r["rows"] == [[8, 3]]


def test_ties_are_not_hidden(engine):
    r = run(engine, op="aggregate", group_by=[{"column": "category"}], metrics=[{"agg": "count"}], limit=2)
    assert r["facts"][0].startswith("Toys has the highest number of rows: 3")
    r = run(engine, op="aggregate", group_by=[{"column": "units"}], metrics=[{"agg": "count"}], limit=3)
    assert "3 or more groups tie" in r["facts"][0]


def test_lowest_and_filters(engine):
    r = run(engine, op="aggregate", group_by=[{"column": "category"}], metrics=[{"agg": "mean", "column": "revenue"}], descending=False,
            filters=[{"column": "revenue", "op": "gte", "value": 50}])  # fmt: skip
    assert r["rows"][0] == ["Books", 50] and "lowest" in r["facts"][0]
    assert "5 of 8 rows match" in r["notes"][0]
    r = run(
        engine,
        op="aggregate",
        metrics=[{"agg": "count"}],
        filters=[{"column": "category", "op": "eq", "value": "Nope"}],
    )
    assert r["rows"] == [] and "No rows match" in r["facts"][0]


def test_group_by_month(engine):
    r = run(
        engine,
        op="aggregate",
        group_by=[{"column": "day", "grain": "month"}],
        metrics=[{"agg": "sum", "column": "units"}],
    )
    assert [row[:2] for row in r["rows"]] == [["2024-03", 19], ["(missing)", 7], ["2024-02", 7], ["2024-01", 3]] or \
        sorted(str(row[:2]) for row in r["rows"]) == sorted(["['2024-03', 19]", "['(missing)', 7]", "['2024-02', 7]", "['2024-01', 3]"])  # fmt: skip


def test_trend(engine):
    r = run(engine, op="trend", date_column="day", metric={"agg": "sum", "column": "units"}, grain="month")
    assert r["rows"] == [["2024-01", 3, None], ["2024-02", 7, 133.3], ["2024-03", 19, 171.4]]
    assert "Sum of units rose by 533.3% between 2024-01 (3) and 2024-03 (19)." in r["facts"]
    assert any("1 row(s) have no “day”" in n for n in r["notes"])


def test_incomplete_periods_are_not_compared(tmp_path):
    days = (
        [date(2024, 1, 1 + i) for i in range(31)]
        + [date(2024, 2, 1 + i) for i in range(29)]
        + [date(2024, 3, 1), date(2024, 3, 2)]
    )
    path = parquet(tmp_path, {"day": days, "v": [10] * len(days)})
    r = run(
        Engine(path, build_profile(path)),
        op="trend",
        date_column="day",
        metric={"agg": "sum", "column": "v"},
        grain="month",
    )
    assert any("last month is incomplete" in n for n in r["notes"])
    assert "Sum of v fell by 6.5% between 2024-01 (310) and 2024-02 (290)." in r["facts"]


def test_describe_missing_duplicates_outliers(engine):
    r = run(engine, op="describe", columns=["revenue"])
    assert r["rows"][0][:5] == ["revenue", 7, 1, pytest.approx(1300 / 7), 50]
    r = run(engine, op="missing")
    assert r["facts"][0] == "2 of 8 records (25.0%) have a missing value in at least one column."
    r = run(engine, op="duplicates")
    assert "no rows" in r["facts"][0]
    r = run(engine, op="duplicates", columns=["category"])
    assert r["rows"][1:3] == [["Distinct", 4], ["Surplus copies", 4]]
    r = run(engine, op="outliers")
    assert r["rows"][0][:2] == ["revenue", 1] and "the most extreme is 900" in r["facts"][0]


def test_correlation_distribution_records(engine, tmp_path):
    path = parquet(tmp_path, {"a": [1, 2, 3, 4], "b": [8, 6, 4, 2], "c": [1, 1, 1, 1]})
    r = run(Engine(path, build_profile(path)), op="correlation")
    assert r["rows"] == [["a", "b", -1.0, 4]] and "strong negative" in r["facts"][0]
    r = run(engine, op="distribution", column="category")
    assert r["rows"][0] == ["Toys", 3, 42.9]
    r = run(engine, op="distribution", column="units")
    assert sum(x[2] for x in r["rows"]) == 8
    r = run(engine, op="records", sort_by="revenue", columns=["category"], limit=2)
    assert r["rows"] == [[900, "Food"], [150, "Toys"]] and r["facts"][1] == "The highest revenue is 900."


def test_invalid_plans_are_rejected(engine):
    for bad in (
        {"op": "python", "code": "import os"}, {"op": "aggregate", "metrics": []}, {"op": "aggregate", "metrics": [{"agg": "exec"}]},
        {"op": "records", "limit": 100000}, {"op": "overview", "sql": "select 1"}, None, [], "overview",
    ):  # fmt: skip
        with pytest.raises(DataError):
            parse_query(bad)
    for bad in (
        {"op": "aggregate", "metrics": [{"agg": "sum", "column": "category"}]}, {"op": "aggregate", "metrics": [{"agg": "sum"}]},
        {"op": "trend", "date_column": "category", "metric": {"agg": "count"}}, {"op": "distribution", "column": "ghost"},
        {"op": "correlation", "columns": ["units"]},
    ):  # fmt: skip
        with pytest.raises(DataError):
            run(engine, **bad)


def test_groups_that_differ_only_in_spelling_are_pointed_out(tmp_path):
    """Found in the audit: "south has the lowest revenue" is misleading when "South" is a separate group."""
    path = parquet(tmp_path, {"n": ["South", "South", "south ", "West"], "v": [5, 6, 1, 4]})
    r = run(
        Engine(path, build_profile(path)),
        op="aggregate",
        group_by=[{"column": "n"}],
        metrics=[{"agg": "sum", "column": "v"}],
    )
    chart = compute_chart(path, ChartSpec(type="bar", x="n", y="v", aggregation="sum"))
    for notes in (r["notes"], chart["notes"]):
        assert any("“South” and “south ”" in n and "separate groups" in n for n in notes)
    clean = compute_chart(path, ChartSpec(type="bar", x="v"))
    assert not any("separate groups" in n for n in clean["notes"])


@pytest.mark.parametrize("name", ["rank", "n", "key", "main", "variants", "raw", "value", "count", "__n"])
@pytest.mark.parametrize("values", [["a", "A ", "b", None], [1, 2, 3, None]], ids=["text", "numbers"])
def test_column_names_never_collide_with_helper_columns(tmp_path, name, values):
    """Found in the audit: importing a file with a text column called "rank" failed."""
    path = parquet(tmp_path, {name: values * 5, "other": [1.5, 2.5, 3.5, 4.5] * 5})
    engine = Engine(path, build_profile(path))
    for query in (
        {"op": "aggregate", "group_by": [{"column": name}], "metrics": [{"agg": "sum", "column": "other"}]},
        {"op": "distribution", "column": name},
        {"op": "duplicates"},
        {"op": "outliers"},
    ):
        assert run(engine, **query)["facts"]
    assert compute_chart(path, ChartSpec(type="bar", x=name))["rows_used"] == 20
