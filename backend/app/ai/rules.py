"""Built-in question planner that needs no AI provider.

It understands a limited set of question patterns and only uses columns it can actually match. When it cannot
map a question to the dataset it says so instead of guessing.
"""

from __future__ import annotations

import re
from typing import Any

from app.ai.plan import Plan
from app.data.analytics import parse_query
from app.data.stats import agg_label

Step = dict[str, Any]
Choice = tuple[list[Step], str, str]  # steps, interpretation, reason when there are no steps

_MEASURE_WORDS = (
    "revenue", "sale", "amount", "total", "profit", "income", "turnover", "spend", "cost", "price", "value",
    "quantity", "unit", "score",
)  # fmt: skip
_NOT_MEASURES = {
    "id", "code", "zip", "postal", "postcode", "phone", "year", "month", "day", "index", "lat", "lon", "lng", "latitude",
    "longitude", "number", "no",
}  # fmt: skip
# Words a question may use for a column with a different name (stemmed).
_SYNONYMS = [
    {"revenue", "sale", "turnover", "income", "amount", "total"},
    {"quantity", "unit", "qty"},
    {"customer", "client", "buyer"},
    {"category", "type", "segment", "department"},
    {"region", "area", "territory"},
    {"cost", "expense", "spend"},
]
_STOP = {"the", "a", "an", "of", "in", "by", "for", "and", "or", "to", "is", "are", "on", "at", "per", "with"}
EXAMPLES = (
    "Try questions such as “Which category has the highest revenue?”, “What changed over time?”, "
    "“Which records have missing values?” or “Are there unusual values?”."
)


def words(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return [_stem(w) for w in re.findall(r"[^\W_]+", text.lower())]


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


# --------------------------------------------------------------------------- choosing columns


def is_measure(column: dict[str, Any]) -> bool:
    return (
        column["type"] in ("integer", "decimal")
        and not column["identifier"]
        and not set(words(column["name"])) & _NOT_MEASURES
    )


def default_measure(profile: dict[str, Any]) -> str | None:
    """The most likely business measure: numeric, not an identifier, preferring names such as revenue."""
    candidates = [c for c in profile["columns"] if is_measure(c) and c["missing"] < profile["rows"]]
    if not candidates:
        return None

    def rank(column: dict[str, Any]) -> int:
        tokens = words(column["name"])
        return min((i for i, w in enumerate(_MEASURE_WORDS) if w in tokens), default=99)

    return str(min(candidates, key=rank)["name"])


def default_date(profile: dict[str, Any]) -> str | None:
    dates = [c for c in profile["columns"] if c["type"] in ("date", "datetime") and c["unique"] > 1]
    return str(min(dates, key=lambda c: c["missing"])["name"]) if dates else None


def category_columns(profile: dict[str, Any]) -> list[str]:
    """Columns that split the rows into a readable number of groups."""
    out = [
        c
        for c in profile["columns"]
        if c["type"] in ("text", "boolean")
        and 2 <= c["unique"] <= 50
        and c["unique"] <= max(3, 0.5 * profile["rows"])
        and c["missing_pct"] < 50
    ]
    out.sort(key=lambda c: (c["type"] == "boolean", not 3 <= c["unique"] <= 20))
    return [str(c["name"]) for c in out]


class Matcher:
    """Finds which columns, values and years a question mentions."""

    def __init__(self, question: str, profile: dict[str, Any]) -> None:
        self.question = question
        self.lower = question.lower()
        self.tokens = words(question)
        self.profile = profile
        self.columns = {c["name"]: c for c in profile["columns"]}
        self.mentioned = self._mentioned()

    def has(self, pattern: str) -> bool:
        return re.search(rf"\b(?:{pattern})\b", self.lower) is not None

    def _mentioned(self) -> list[str]:
        """Columns in order of appearance. A full name wins over one word of it, which wins over a synonym."""
        best: dict[int, tuple[int, int, str]] = {}  # token position -> (rank, name length, column)
        claimed: set[int] = set()
        matched: set[str] = set()
        for name in sorted(self.columns, key=lambda n: -len(words(n))):
            tokens = words(name)
            position = _find(self.tokens, tokens)
            span = set(range(position, position + len(tokens))) if position is not None else set()
            if position is not None and not span & claimed:
                claimed |= span
                matched.add(name)
                best[position] = (0, len(name), name)
        for rank in (1, 2):
            for name in self.columns:
                if name in matched:
                    continue
                tokens = [t for t in words(name) if t not in _STOP and len(t) > 2]
                for i, word in enumerate(self.tokens):
                    if i in claimed or word in ("number", "count", "total") or (rank == 2 and word in _STOP):
                        continue
                    if rank == 1:
                        hit = word in tokens
                    else:
                        hit = any(word in g and g & set(tokens) for g in _SYNONYMS)
                    if hit:
                        candidate = (rank, len(name), name)
                        if i not in best or candidate < best[i]:
                            best[i] = candidate
                        break
            claimed |= set(best)
            matched |= {b[2] for b in best.values()}
        return [best[i][2] for i in sorted(best)]

    def _of(self, *kinds: str) -> list[str]:
        return [n for n in self.mentioned if self.columns[n]["type"] in kinds]

    def measures(self) -> list[str]:
        return [n for n in self.mentioned if is_measure(self.columns[n])]

    def groups(self) -> list[str]:
        return self._of("text", "boolean")

    def dates(self) -> list[str]:
        return self._of("date", "datetime")

    def filters(self, exclude: list[str] | None = None) -> list[Step]:
        """Values of text columns that appear in the question ("in the North region"), and years."""
        out: list[Step] = []
        for name, column in self.columns.items():
            if column["type"] != "text" or name in (exclude or []):
                continue
            hits = []
            for top in column.get("top_values") or []:
                value = str(top["value"]).strip()
                if len(value) < 2 or set(words(value)) & set(words(name)):
                    continue
                if re.search(rf"(?<!\w){re.escape(value.lower())}(?!\w)", self.lower):
                    hits.append(str(top["value"]))
            if hits:
                out.append({"column": name, "op": "in", "values": hits})
        year = re.search(r"\b(?:19|20)\d{2}\b", self.question)
        date_column = self.date_column()
        if year and date_column:
            last = f"{year.group(0)}-12-31"
            if self.columns[date_column]["type"] == "datetime":
                last += " 23:59:59.999999"
            out.append({"column": date_column, "op": "between", "values": [f"{year.group(0)}-01-01", last]})
        return out

    def date_column(self) -> str | None:
        dates = self.dates()
        return dates[0] if dates else default_date(self.profile)


def _find(haystack: list[str], needle: list[str]) -> int | None:
    if needle:
        for i in range(len(haystack) - len(needle) + 1):
            if haystack[i : i + len(needle)] == needle:
                return i
    return None


# --------------------------------------------------------------------------- question patterns

_AGG_PATTERNS = [
    ("median", "median"),
    ("mean", "average|avg|mean|typical"),
    ("count_distinct", "distinct|unique|different"),
    ("sum", "sum|total|overall|combined"),
    ("min", "minimum|smallest|lowest|min|cheapest|earliest"),
    ("max", "maximum|largest|biggest|highest|max|latest"),
]
_HIGH = "highest|most|top|best|largest|biggest|greatest|maximum|max|leading|strongest"
_LOW = "lowest|least|worst|smallest|fewest|bottom|minimum|min|weakest"
_GRAINS = [
    ("hour", "hourly|by hour|per hour|each hour"),
    ("day", "daily|by day|per day|each day"),
    ("week", "weekly|by week|per week|each week"),
    ("month", "monthly|by month|per month|each month|month over month|which month|what month"),
    ("quarter", "quarterly|by quarter|per quarter|each quarter|which quarter|what quarter"),
    ("year", "yearly|annual|annually|by year|per year|each year|year over year|which year|what year"),
]
_TIME = (
    r"over time|trends?|chang\w+|growth|grow\w*|evol\w+|history|develop\w*|increas\w+|decreas\w+|declin\w+|"
    r"rising|falling|timeline"
)
_MISSING = "missing|null|nulls|empty|blank|blanks|incomplete|not filled"
_UNUSUAL = r"unusual|outlier|outliers|anomal\w*|abnormal|strange|extreme|weird|suspicious|unexpected"
_RELATION = r"correlat\w*|relationships?|related|relate|associat\w*|affects?|influences?|depends? on"
_SPREAD = "distribution|distributed|spread|histogram|frequency|most common|breakdown of"
_SUMMARY = (
    r"summar\w+|overview|describe|about|insights?|key (?:figures|statistics|stats|facts)|statistics|stats|"
    r"analy[sz]e|explain"
)
_RECORDS = "records?|rows?|entries|entry|observations|lines"


def plan(question: str, profile: dict[str, Any]) -> Plan:
    """Turn a question into a validated plan, or explain why that is not possible."""
    if not profile["rows"]:
        return Plan(False, reason="The dataset has no rows, so there is nothing to analyse.")
    steps, interpretation, reason = _choose(Matcher(question, profile), profile)
    if not steps:
        fallback = f"This question did not match anything the built-in analyst understands. {EXAMPLES}"
        return Plan(False, reason=reason or fallback)
    return Plan(True, interpretation=interpretation, steps=[parse_query(s) for s in steps])


def _available(profile: dict[str, Any], *kinds: str) -> str:
    names = [c["name"] for c in profile["columns"] if not kinds or c["type"] in kinds][:12]
    return ", ".join(f"“{n}”" for n in names) or "none"


def _label(metric: Step) -> str:
    return agg_label(metric["agg"], metric.get("column"))


def _choose(m: Matcher, profile: dict[str, Any]) -> Choice:
    if m.has(_MISSING):
        return _missing(m, profile)
    if m.has("duplicates?|duplicated|repeated|copies"):
        return [{"op": "duplicates", "columns": m.mentioned}], "Rows that repeat.", ""
    if m.has(_UNUSUAL):
        step = {"op": "outliers", "columns": m.measures(), "filters": m.filters()}
        return [step], "Unusually high or low numbers.", ""
    if m.has(_RELATION):
        return _relation(m, profile)
    grain = next((g for g, pattern in _GRAINS if m.has(pattern)), None)
    if grain or m.has(_TIME):
        return _over_time(m, profile, grain)
    if m.has(_SPREAD) and m.mentioned:
        return _distribution(m)

    measures, groups = m.measures(), m.groups()
    superlative = m.has(_HIGH) or m.has(_LOW)
    asks_group = superlative and m.has("which|what|who")
    if groups and (superlative or m.has("by|per|for each|each|across|between")):
        return _compare_groups(m, profile, groups[0], measures)
    if superlative and measures and m.has(f"{_RECORDS}|orders?|transactions?"):
        return _top_records(m, measures[0])
    agg = next((a for a, pattern in _AGG_PATTERNS if m.has(pattern)), None)
    if asks_group and not (measures and agg in ("min", "max") and not m.has("which|who")):
        reason = (
            "The question compares groups, but no column in this dataset matches what it names. "
            f"Columns that can be compared: {_available(profile, 'text', 'boolean')}."
        )
        return [], "", reason
    if m.has("how many|number of|count of|count") and not measures:
        return _count(m, profile, agg)
    if measures and agg and not (superlative and _top_n(m)):
        metrics = [{"agg": agg, "column": c} for c in measures[:4]]
        step = {"op": "aggregate", "metrics": metrics, "filters": m.filters()}
        return [step], "; ".join(_label(x) for x in metrics) + ".", ""
    if superlative and measures:
        return _top_records(m, measures[0])
    if m.has(_SUMMARY):
        steps: list[Step] = [{"op": "overview"}]
        if any(is_measure(c) for c in profile["columns"]):
            steps.append({"op": "describe", "columns": measures[:12]})
        return steps, "A summary of the dataset.", ""
    if m.has("show|list|display|give me|find") and m.filters():
        return [{"op": "records", "filters": m.filters(), "limit": 10}], "Matching records.", ""
    if len(m.mentioned) == 1 and len(m.tokens) <= 6:
        return _distribution(m)
    return [], "", ""


def _missing(m: Matcher, profile: dict[str, Any]) -> Choice:
    columns = m.mentioned
    steps: list[Step] = [{"op": "missing", "columns": columns}]
    affected = sorted((c for c in profile["columns"] if c["missing"]), key=lambda c: -c["missing"])
    if affected and m.has(f"{_RECORDS}|show|list|which"):
        targets = columns or [c["name"] for c in affected]
        conditions = [{"column": c, "op": "is_missing"} for c in targets[:10]]
        steps.append({"op": "records", "filters": conditions, "match": "any", "limit": 10})
    where = f" in {', '.join(columns)}" if columns else " in every column"
    return steps, f"Missing values{where}.", ""


def _relation(m: Matcher, profile: dict[str, Any]) -> Choice:
    if sum(c["type"] in ("integer", "decimal") for c in profile["columns"]) < 2:
        return [], "", "A relationship needs at least two numeric columns, and this dataset has fewer."
    columns = m.measures()
    if len(columns) == 1:
        others = [c["name"] for c in profile["columns"] if is_measure(c) and c["name"] != columns[0]]
        columns = [*columns, *others[:5]]
    step = {"op": "correlation", "columns": columns[:8], "filters": m.filters()}
    return [step], "How numeric columns move together.", ""


def _distribution(m: Matcher) -> Choice:
    column = m.mentioned[0]
    step = {"op": "distribution", "column": column, "filters": m.filters([column])}
    return [step], f"How the values of {column} are distributed.", ""


def _over_time(m: Matcher, profile: dict[str, Any], grain: str | None) -> Choice:
    date_column = m.date_column()
    if date_column is None:
        reason = "Changes over time need a date column, and this dataset has none."
        texts = [c["name"] for c in profile["columns"] if c["type"] == "text" and (c.get("looks_like") == "date" or "date" in words(c["name"]))]  # fmt: skip
        if texts:
            reason += f" “{texts[0]}” is stored as text: convert it to a date in Clean → Change type."
        return [], "", reason
    measures = m.measures()
    counting = not measures and m.has("how many|number of|count")
    if not measures and not counting and (unknown := _unknown_words(m, extra=_TIME_WORDS)):
        return [], "", _no_match(unknown, profile)
    fallback = None if counting else default_measure(profile)
    agg = next(
        (a for a, pattern in _AGG_PATTERNS if a in ("mean", "median", "sum") and m.has(pattern)), "sum"
    )
    steps: list[Step] = []
    chosen: list[str | None] = [*measures[:2]] or [fallback]
    for column in chosen:
        metric = {"agg": agg, "column": column} if column else {"agg": "count"}
        steps.append({
            "op": "trend", "date_column": date_column, "metric": metric, "grain": grain or "auto", "filters": m.filters(),
        })  # fmt: skip
    label = " and ".join(_label(s["metric"]) for s in steps)
    if m.has("trends") and not measures:
        category = next(iter([*m.groups(), *category_columns(profile)]), None)
        if category:
            metric = {"agg": "sum", "column": fallback} if fallback else {"agg": "count"}
            steps.append({"op": "aggregate", "group_by": [{"column": category}], "metrics": [metric], "filters": m.filters([category])})  # fmt: skip
            label += f", and by {category}"
    return steps, f"{label} over time, using {date_column}.", ""


def _compare_groups(m: Matcher, profile: dict[str, Any], group: str, measures: list[str]) -> Choice:
    counting = m.has("how many|number of|count|common|frequent|popular|often")
    average = next((a for a in ("mean", "median") if m.has(dict(_AGG_PATTERNS)[a])), None)
    if measures:
        # "highest revenue by category" asks for totals; only an explicit "average"/"median" changes that.
        metric: Step = {"agg": average or "sum", "column": measures[0]}
    elif counting or m.has(f"{_RECORDS}|orders?|transactions?"):
        metric = {"agg": "count"}
    else:
        if unknown := _unknown_words(m):
            return [], "", _no_match(unknown, profile)
        column = default_measure(profile)
        metric = {"agg": average or "sum", "column": column} if column else {"agg": "count"}
    low = m.has(_LOW) and not m.has(_HIGH)
    step = {
        "op": "aggregate", "group_by": [{"column": group}], "metrics": [metric], "descending": not low,
        "limit": _top_n(m) or 10, "filters": m.filters([group]),
    }  # fmt: skip
    return [step], f"{_label(metric)} for each {group}, {'lowest' if low else 'highest'} first.", ""


def _count(m: Matcher, profile: dict[str, Any], agg: str | None) -> Choice:
    filters = m.filters()
    if m.mentioned and (agg == "count_distinct" or (not filters and not m.has(_RECORDS))):
        metric = {"agg": "count_distinct", "column": m.mentioned[0]}
        return [{"op": "aggregate", "metrics": [metric]}], f"Different values of {m.mentioned[0]}.", ""
    if filters or m.has(_RECORDS):
        return [{"op": "aggregate", "metrics": [{"agg": "count"}], "filters": filters}], "Number of rows.", ""
    return [], "", f"No column matches what should be counted. Columns: {_available(profile)}."


def _top_n(m: Matcher) -> int | None:
    match = re.search(
        r"\b(?:top|bottom|best|worst|first|highest|lowest|largest|smallest)\s+(\d{1,2})\b", m.lower
    )
    return max(1, min(int(match.group(1)), 20)) if match else None


def _top_records(m: Matcher, measure: str) -> Choice:
    low = m.has(_LOW) and not m.has(_HIGH)
    step = {"op": "records", "sort_by": measure, "descending": not low, "limit": _top_n(m) or 5, "filters": m.filters()}  # fmt: skip
    return [step], f"Records with the {'lowest' if low else 'highest'} {measure}.", ""


# Ordinary question words. Anything else that matches no column is probably a measure the dataset lacks.
_ORDINARY = set(
    [
        "which",
        "what",
        "who",
        "how",
        "does",
        "did",
        "do",
        "have",
        "has",
        "had",
        "generate",
        "produce",
        "show",
        "give",
        "me",
        "highest",
        "most",
        "top",
        "best",
        "largest",
        "biggest",
        "greatest",
        "lowest",
        "least",
        "worst",
        "smallest",
        "fewest",
        "bottom",
        "perform",
        "performing",
        "performed",
        "performance",
        "sell",
        "selling",
        "sold",
        "compare",
        "comparison",
        "each",
        "across",
        "between",
        "be",
        "was",
        "were",
        "been",
        "there",
        "that",
        "this",
        "these",
        "data",
        "dataset",
        "table",
        "average",
        "avg",
        "mean",
        "median",
        "total",
        "sum",
        "number",
        "many",
        "much",
        "overall",
        "breakdown",
        "split",
        "bring",
        "make",
        "made",
        "from",
        "i",
        "we",
        "our",
        "please",
        "can",
        "you",
        "tell",
        "list",
        "maximum",
        "minimum",
        "max",
        "min",
        "leading",
        "strongest",
        "weakest",
        "result",
        "value",
        "see",
        "group",
        "it",
        "its",
        "their",
        "all",
        "any",
    ]
)
_TIME_WORDS = set(
    [
        "trend",
        "over",
        "time",
        "change",
        "changed",
        "changing",
        "growth",
        "grow",
        "growing",
        "grew",
        "evolve",
        "evolved",
        "evolution",
        "history",
        "develop",
        "developed",
        "development",
        "increase",
        "increasing",
        "increased",
        "decrease",
        "decreasing",
        "decreased",
        "decline",
        "declining",
        "declined",
        "rising",
        "falling",
        "timeline",
        "main",
        "key",
        "important",
        "hourly",
        "daily",
        "weekly",
        "monthly",
        "quarterly",
        "yearly",
        "annual",
        "annually",
        "hour",
        "day",
        "week",
        "month",
        "quarter",
        "year",
        "happened",
        "happen",
    ]
)


def _unknown_words(m: Matcher, extra: set[str] | None = None) -> list[str]:
    known = {_stem(w) for w in _ORDINARY | (extra or set())} | _STOP
    for name in m.mentioned:
        tokens = set(words(name))
        known |= tokens
        for group in _SYNONYMS:
            if tokens & group:
                known |= group
    for condition in m.filters():
        known |= {t for v in condition["values"] for t in words(str(v))} | set(words(condition["column"]))
    return [t for t in m.tokens if t not in known and not t.isdigit() and len(t) > 2]


def _no_match(unknown: list[str], profile: dict[str, Any]) -> str:
    names = ", ".join(f"“{w}”" for w in unknown[:3])
    return f"No column matches {names}. Numeric columns in this dataset: {_available(profile, 'integer', 'decimal')}."
