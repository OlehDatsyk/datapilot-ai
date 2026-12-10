"""Builds report content. Every figure comes from the analysis engine; model-written text is separate, labelled
and checked against those figures."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.ai import rules
from app.ai.analyst import AIContext, write_statements
from app.data.analytics import Engine, parse_query
from app.data.charts import ChartSpec, compute_chart
from app.data.frames import DataError

INSIGHTS_PROMPT = (
    "Write the key insights of a report about this dataset: the most important trend, the groups that stand out, "
    "unusual values, and what they could mean for the business."
)


def choose_columns(profile: dict[str, Any], options: dict[str, Any]) -> dict[str, str | None]:
    """Columns the report focuses on: the user's choice where given, otherwise a documented default."""
    types = {c["name"]: c["type"] for c in profile["columns"]}

    def pick(key: str, kinds: tuple[str, ...], fallback: str | None) -> str | None:
        name = options.get(key)
        if not name:
            return fallback
        if name not in types:
            raise DataError(f"There is no column named “{name}” in this version.")
        if types[name] not in kinds:
            raise DataError(f"“{name}” is a {types[name]} column and cannot be used as the {key} column.")
        return str(name)

    return {
        "measure": pick("measure", ("integer", "decimal"), rules.default_measure(profile)),
        "date": pick("date", ("date", "datetime"), rules.default_date(profile)),
        "category": pick("category", ("text", "boolean"), next(iter(rules.category_columns(profile)), None)),
    }


def build_report(
    path: Path,
    profile: dict[str, Any],
    meta: dict[str, Any],
    options: dict[str, Any],
    context: AIContext,
    progress: Callable[[int, str], None],
) -> dict[str, Any]:
    chosen = choose_columns(profile, options)
    engine = Engine(path, profile)
    measure, date, category = chosen["measure"], chosen["date"], chosen["category"]
    sections: list[dict[str, Any]] = []

    def add(key: str, title: str, *queries: dict[str, Any], intro: str = "") -> None:
        progress(10 + 8 * len(sections), title)
        results = []
        for raw in queries:
            try:
                result = engine.run(parse_query(raw))
            except DataError as exc:
                results.append({"op": raw["op"], "title": title, "columns": [], "rows": [], "facts": [], "notes": [f"Not calculated: {exc}"], "chart": None})  # fmt: skip
                continue
            if result["chart"]:
                try:
                    result["chart_data"] = compute_chart(path, ChartSpec(**result["chart"]))
                except DataError as exc:
                    result["chart"] = None
                    result["notes"].append(f"No chart: {exc}")
            results.append(result)
        sections.append({"key": key, "title": title, "intro": intro, "results": results})

    add("overview", "Dataset overview", {"op": "overview"})
    add("quality", "Data quality", {"op": "missing"}, {"op": "duplicates"})
    add("statistics", "Key statistics", {"op": "describe"}) if _has_measures(profile) else None
    metric = {"agg": "sum", "column": measure} if measure else {"agg": "count"}
    if date:
        queries = [
            {"op": "trend", "date_column": date, "metric": metric, "grain": options.get("grain") or "auto"}
        ]
        add("trends", "Trends over time", *queries)
    others = [c for c in rules.category_columns(profile) if c != category]
    groups = [c for c in [category, *others[:1]] if c]
    if groups:
        add("groups", "Comparison of groups", *[{"op": "aggregate", "group_by": [{"column": g}], "metrics": [metric, *([{"agg": "count"}] if measure else [])]} for g in groups])  # fmt: skip
    if _has_measures(profile):
        add("anomalies", "Unusual values", {"op": "outliers"})
    if sum(rules.is_measure(c) for c in profile["columns"]) >= 2:
        add("relationships", "Relationships", {"op": "correlation"})

    progress(70, "Writing insights")
    results = [r for s in sections for r in s["results"]]
    ai = _insights(results, context)
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": meta,
        "columns": chosen,
        "quality": profile["quality"],
        "highlights": _highlights(sections),
        "sections": sections,
        "ai": ai,
        "limitations": _limitations(profile, meta, chosen, results, ai),
    }


def _has_measures(profile: dict[str, Any]) -> bool:
    return any(c["type"] in ("integer", "decimal") and not c["identifier"] for c in profile["columns"])


def _highlights(sections: list[dict[str, Any]]) -> list[str]:
    """The first computed sentence of the sections a reader cares about most."""
    out: list[str] = []
    for key, count in (("overview", 1), ("trends", 2), ("groups", 1), ("anomalies", 1), ("quality", 1)):
        section = next((s for s in sections if s["key"] == key), None)
        if section and section["results"]:
            facts = section["results"][0]["facts"]
            out += facts[1 : 1 + count] if key == "trends" else facts[:count]
    return out


def _insights(results: list[dict[str, Any]], context: AIContext) -> dict[str, Any]:
    if context.provider is None:
        note = context.unavailable or "No AI provider is configured."
        return {"status": "off", "provider": None, "model": None, "statements": [], "note": note}
    narrative = write_statements(INSIGHTS_PROMPT, results, context)
    return {
        "status": "used" if narrative.statements else "unavailable",
        "provider": context.provider.name,
        "model": context.provider.model,
        "statements": narrative.statements,
        "note": narrative.note,
    }


def _limitations(
    profile: dict[str, Any], meta: dict[str, Any], chosen: dict[str, str | None], results: list[dict[str, Any]], ai: dict[str, Any]
) -> list[str]:  # fmt: skip
    out = [
        "The report describes the records in this file. It does not show causes, and it cannot tell whether the "
        "records are complete or correct."
    ]
    if profile["missing_cells"]:
        out.append(f"{profile['missing_cells']:,} cells are missing. Missing values are left out of sums and averages, not replaced.")  # fmt: skip
    if profile["duplicate_rows"]:
        out.append(f"{profile['duplicate_rows']:,} duplicate rows are included in all totals. Remove them in Clean if they are errors.")  # fmt: skip
    if profile["invalid_values"]:
        out.append(f"{profile['invalid_values']:,} values do not fit the type of their column.")
    if not chosen["date"]:
        out.append("There is no usable date column, so changes over time are not covered.")
    if not chosen["measure"]:
        out.append("There is no numeric measure, so groups are compared by number of rows.")
    out += [n["message"] for n in meta.get("import_notes", []) if n.get("level") == "warning"][:5]
    out += [n for r in results for n in r["notes"] if "incomplete" in n][:2]
    if ai["status"] == "used":
        out.append(
            "AI statements were checked against the computed figures, and unsupported ones were removed. The check "
            "covers numbers, groups and direction, not every possible misreading."
        )
    return list(dict.fromkeys(out))
