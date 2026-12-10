"""The contract between a question and the analysis engine: what a plan looks like and how it is validated.

A plan produced by a model is untrusted input. It is accepted only after conversion to the engine's strict
query types (unknown operations, columns, fields and oversized limits are rejected).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import polars as pl

from app.data.analytics import OPERATIONS, parse_query
from app.data.filters import Condition
from app.data.frames import DataError, collect, scan

MAX_STEPS = 4


@dataclass
class Plan:
    answerable: bool
    interpretation: str = ""
    reason: str = ""
    steps: list[Any] = field(default_factory=list)  # validated engine queries
    notes: list[str] = field(default_factory=list)


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _array(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


_TEXT = {"type": "string"}
_GRAINS = ("hour", "day", "week", "month", "quarter", "year")
_STEP = _object(
    {
        "op": _enum(*OPERATIONS),
        "group_by": _array(_object({"column": _TEXT, "grain": _enum("none", *_GRAINS)})),
        "metrics": _array(
            _object(
                {
                    "agg": _enum("count", "sum", "mean", "median", "min", "max", "count_distinct", "std"),
                    "column": _TEXT,
                }
            )
        ),
        "date_column": _TEXT,
        "grain": _enum("auto", *_GRAINS),
        "columns": _array(_TEXT),
        "filters": _array(
            _object(
                {
                    "column": _TEXT,
                    "op": _enum(
                        *("eq", "neq", "gt", "gte", "lt", "lte", "between", "in", "not_in", "contains"),
                        *("is_missing", "not_missing"),
                    ),
                    "values": _array(_TEXT),
                }
            )
        ),
        "match": _enum("all", "any"),
        "sort_by": _TEXT,
        "order": _enum("descending", "ascending"),
        "limit": {"type": "integer"},
    }
)

# Every field is required and nothing is nullable, which the structured-output modes of all three providers
# support. "" and [] mean "not used".
PLAN_SCHEMA: dict[str, Any] = _object(
    {
        "answerable": {"type": "boolean"},
        "reason": {
            "type": "string",
            "description": "If not answerable: what the dataset lacks, in one or two sentences.",
        },
        "interpretation": {"type": "string", "description": "One sentence: how the question is understood."},
        "steps": _array(_STEP),
    }
)


def _filters(raw: Any) -> list[dict[str, Any]]:
    out = []
    for f in raw or []:
        if not isinstance(f, dict):
            raise DataError("A filter is not an object.")
        item: dict[str, Any] = {"column": f.get("column"), "op": f.get("op")}
        values = f.get("values") or []
        if item["op"] in ("between", "in", "not_in"):
            item["values"] = values
        elif item["op"] not in ("is_missing", "not_missing"):
            if len(values) != 1:
                raise DataError(f"The filter on “{item['column']}” needs exactly one value.")
            item["value"] = values[0]
        out.append(item)
    return out


def _limit(step: dict[str, Any], default: int, maximum: int) -> int:
    value = step.get("limit")
    return min(value, maximum) if isinstance(value, int) and value > 0 else default


def to_query(step: Any) -> Any:
    """Convert one flat model step into a strict engine query, keeping only the fields its operation uses."""
    if not isinstance(step, dict):
        raise DataError("A step is not an object.")
    op = step.get("op")
    descending = step.get("order") != "ascending"
    columns = [c for c in step.get("columns") or [] if c]
    metrics = [
        {
            "agg": m.get("agg"),
            **({"column": m["column"]} if m.get("column") and m.get("agg") != "count" else {}),
        }
        for m in step.get("metrics") or []
        if isinstance(m, dict)
    ]
    query: dict[str, Any] = {"op": op}
    if op in ("aggregate", "trend", "describe", "outliers", "correlation", "distribution", "records"):
        query |= {"filters": _filters(step.get("filters")), "match": step.get("match") or "all"}
    if op == "aggregate":
        groups = [g for g in step.get("group_by") or [] if isinstance(g, dict)]
        query["group_by"] = [
            {
                "column": g.get("column"),
                **({"grain": g["grain"]} if g.get("grain") not in (None, "", "none") else {}),
            }
            for g in groups
        ]
        query["metrics"] = metrics or [{"agg": "count"}]
        query["descending"] = descending
        query["limit"] = _limit(step, 10, 50)
    elif op == "trend":
        query["date_column"] = step.get("date_column")
        query["metric"] = metrics[0] if metrics else {"agg": "count"}
        query["grain"] = step.get("grain") or "auto"
    elif op in ("describe", "missing", "duplicates", "outliers", "correlation"):
        query["columns"] = columns
    elif op == "distribution":
        query["column"] = columns[0] if columns else step.get("sort_by")
    elif op == "records":
        query |= {"columns": columns, "descending": descending, "limit": _limit(step, 10, 20)}
        if step.get("sort_by"):
            query["sort_by"] = step["sort_by"]
    return parse_query(query)


def parse_plan(raw: dict[str, Any]) -> Plan:
    plan = Plan(
        answerable=raw.get("answerable") is True,
        interpretation=str(raw.get("interpretation") or "")[:400],
        reason=str(raw.get("reason") or "")[:600],
    )
    if not plan.answerable:
        plan.reason = plan.reason or "The question cannot be answered from this dataset."
        return plan
    steps = raw.get("steps")
    if not isinstance(steps, list) or not steps:
        raise DataError("The plan has no steps.")
    plan.steps = [to_query(s) for s in steps[:MAX_STEPS]]
    return plan


# --------------------------------------------------------------------------- filter values


def resolve_values(plan: Plan, path: Any, schema: dict[str, str]) -> None:
    """Match filter values to the spelling used in the data ("north" -> "North"); say when nothing matches."""
    for step in plan.steps:
        for cond in getattr(step, "filters", []):
            if schema.get(cond.column) != "text" or cond.op not in ("eq", "neq", "in", "not_in"):
                continue
            wanted = [str(v) for v in (cond.values if cond.op in ("in", "not_in") else [cond.value]) or []]
            resolved: list[str] = []
            for value in wanted:
                found = _spellings(path, cond.column, value)
                if not found:
                    plan.notes.append(f"No cell in “{cond.column}” equals “{value[:80]}”.")
                    resolved.append(value)
                elif value in found:
                    resolved.append(value)
                else:
                    resolved.extend(found)
                    shown = ", ".join(f"“{f}”" for f in found[:5])
                    plan.notes.append(f"“{value[:80]}” was matched to {shown} in “{cond.column}”.")
            _assign(cond, resolved)


def _spellings(path: Any, column: str, value: str) -> list[str]:
    match = pl.col(column).str.strip_chars().str.to_lowercase() == value.strip().lower()
    df = collect(scan(path).filter(match).select(column).unique().limit(20))
    return sorted(df[column].to_list())


def _assign(cond: Condition, resolved: list[str]) -> None:
    if len(resolved) == 1 and cond.op in ("eq", "neq"):
        cond.value = resolved[0]
        return
    cond.op = "not_in" if cond.op in ("neq", "not_in") else "in"
    cond.value, cond.values = None, [*resolved[:200]]
