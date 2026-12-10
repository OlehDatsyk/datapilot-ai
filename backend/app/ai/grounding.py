"""Checks that text written by a model is backed by computed results.

A statement is kept only if

* every number in it appears in the results (allowing for rounding), written in digits or as a word;
* a number stated next to a named group belongs to that group;
* "highest"/"lowest" claims about a named group match a table, and "rose"/"fell" match the computed change;
* it contains no links or markup.

Anything else is dropped, never repaired. The computed facts are always shown as well, so a dropped statement
loses wording, not information. These are mechanical checks: they catch invented and misattributed figures, not
every possible misreading, which is why surviving opinions are labelled as AI interpretation.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

_NUMBER = re.compile(
    r"(?<![\w.])[-−+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.,])[-−+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
)
_SCALE = {
    "k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9, "trillion": 1e12,
}  # fmt: skip
_AFTER = re.compile(r"\s?(k|thousand|mn|m|million|bn|b|billion|trillion)\b", re.IGNORECASE)
_UNITS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty"
)
_WORDS = {word: i for i, word in enumerate(_UNITS.split())}
_WORDS |= {
    w: 10 * (i + 3)
    for i, w in enumerate(["thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred"])
}
_DERIVED = re.compile(
    r"\b(doubl\w+|tripl\w+|quadrupl\w+|twice|thrice|halv\w+|half|thirds? of|quarters? of|\w+fold|times|two[- ]thirds|"
    r"majority|dozens?|hundreds|thousands|millions)\b",
    re.IGNORECASE,
)
_UNSAFE = re.compile(r"https?:|www\.|[<>\[\]`{}]|\*\*|javascript:", re.IGNORECASE)
_CLAUSE = re.compile(
    r";|,(?=\s)|\.(?=\s)|\s[–—-]\s|\b(?:and|while|but|whereas|followed by|versus|vs|than|compared|ahead of|behind)\b",
    re.IGNORECASE,
)
_HIGH = re.compile(
    r"\b(highest|largest|biggest|most|top|leads?|leading|best|greatest|maximum|peak\w*|strongest|dominat\w+)\b",
    re.IGNORECASE,
)
_LOW = re.compile(r"\b(lowest|smallest|least|fewest|worst|minimum|trough|weakest|bottom)\b", re.IGNORECASE)
_UP = re.compile(
    r"\b(rose|rising|rise|rises|grew|grow|grows|grown|growing|growth|increas\w+|climb\w*|upward|surg\w+|improv\w+)\b",
    re.IGNORECASE,
)
_DOWN = re.compile(
    r"\b(fell|fall|falls|falling|fallen|declin\w+|decreas\w+|drop|drops|dropped|dropping|downward|shr[aiu]nk\w*|worsen\w*)\b",
    re.IGNORECASE,
)
_HEDGE = re.compile(r"\b(second|third|fourth|fifth|among|one of|except|excluding|after|not)\b", re.IGNORECASE)
_PERIOD = re.compile(r"\d{4}(-\d{2}(-\d{2}( \d{2}:\d{2}.*)?)?|-Q[1-4])?")


def _is_period(text: str) -> bool:
    return _PERIOD.fullmatch(text.strip()) is not None


def _is_number(text: str) -> bool:
    return _NUMBER.fullmatch(text.strip()) is not None


def _contains(text: str, label: str) -> bool:
    return len(label) > 1 and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text) is not None


def _numeric(cell: Any) -> bool:
    return isinstance(cell, int | float) and not isinstance(cell, bool)


def claims(text: str) -> list[tuple[float, float]]:
    """Numbers stated in a text, with the rounding their notation implies: "1.3 million" allows 50,000."""
    out = []
    for match in _NUMBER.finditer(text):
        raw = match.group(0).replace(",", "").replace("−", "-")
        decimals = len(re.split(r"[eE]", raw)[0].partition(".")[2])
        scale = _AFTER.match(text, match.end())
        factor = _SCALE[scale.group(1).lower()] if scale else 1.0
        out.append((float(raw) * factor, 0.5 * 10.0**-decimals * factor))
    return out


def numbers_in(text: str) -> list[float]:
    return [value for value, _ in claims(text)]


def _close(stated: float, actual: float, tolerance: float) -> bool:
    if not math.isfinite(actual):
        return False
    # The sign may be carried by a word ("fell by 12%").
    return abs(abs(stated) - abs(actual)) <= tolerance + 1e-9 * max(1.0, abs(actual))


@dataclass
class _Unit:
    """Numbers that belong together, and the group names they belong to (none = the whole dataset)."""

    labels: set[str]
    numbers: list[float]


@dataclass
class Evidence:
    units: list[_Unit] = field(default_factory=list)
    labels: set[str] = field(default_factory=set)
    highs: set[str] = field(default_factory=set)
    lows: set[str] = field(default_factory=set)
    up: bool = False
    down: bool = False
    max_rows: int = 0

    @classmethod
    def build(cls, results: list[dict[str, Any]]) -> Evidence:
        ev = cls()
        for result in results:
            ev.max_rows = max(ev.max_rows, len(result["rows"]))
            for row in result["rows"]:
                labels = {c.strip().lower() for c in row if isinstance(c, str) and c.strip() and (_is_period(c) or not _is_number(c))}  # fmt: skip
                ev.labels |= labels
                numbers = [float(c) for c in row if _numeric(c)]
                numbers += [n for c in row if isinstance(c, str) and not _is_period(c) for n in numbers_in(c)]
                ev.units.append(_Unit(labels, numbers))
        for result in results:
            ev._extremes(result)
            for text in [*result["facts"], *result["notes"]]:
                # A fact about two groups is stored clause by clause, so its numbers stay with their group.
                everything = ev.mentioned(text)
                for part in _CLAUSE.split(text):
                    if part:
                        labels = ev.mentioned(part) or everything
                        ev.units.append(_Unit(labels, numbers_in(ev.without_labels(part))))
                ev.up |= _UP.search(text) is not None
                ev.down |= _DOWN.search(text) is not None
        return ev

    def _extremes(self, result: dict[str, Any]) -> None:
        for i in range(len(result["columns"])):
            rows = [r for r in result["rows"] if i < len(r) and _numeric(r[i])]
            if len(rows) < 2:
                continue
            high, low = max(r[i] for r in rows), min(r[i] for r in rows)
            for r in rows:
                labels = {c.strip().lower() for c in r if isinstance(c, str)}
                if r[i] == high:
                    self.highs |= labels
                if r[i] == low:
                    self.lows |= labels
        for fact in result["facts"]:
            for part in re.split(r"; ", fact):
                if _HIGH.search(part):
                    self.highs |= self.mentioned(part)
                if _LOW.search(part):
                    self.lows |= self.mentioned(part)

    def mentioned(self, text: str) -> set[str]:
        lowered = text.lower()
        found = {x for x in self.labels if _contains(lowered, x)}
        # "North America" also contains "America": keep only the longest labels.
        return {x for x in found if not any(x != y and x in y for y in found)}

    def without_labels(self, text: str) -> str:
        """Blank out label text such as "2024-01" or "Area 51", whose digits are not figures."""
        for label in sorted(self.mentioned(text), key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(label)}(?!\w)", " " * len(label), text, flags=re.IGNORECASE)
        return text

    # -- checks
    def check(self, statement: str) -> str | None:
        """Return the reason a statement is rejected, or None if it is supported."""
        if _UNSAFE.search(statement):
            return "contains links or markup"
        if _DERIVED.search(self.without_labels(statement)):
            return "states a ratio that was not computed"
        everything = self.mentioned(statement)
        for clause in _CLAUSE.split(statement):
            if clause and (problem := self._check_clause(clause, everything)):
                return problem
        up, down = _UP.search(statement) is not None, _DOWN.search(statement) is not None
        if (self.up or self.down) and (
            (up and not down and not self.up) or (down and not up and not self.down)
        ):
            return "describes a change in the wrong direction"
        return None

    def _check_clause(self, clause: str, everything: set[str]) -> str | None:
        labels = self.mentioned(clause)
        plain = self.without_labels(clause)
        scope = labels or everything
        for number, tolerance in claims(plain):
            if not self._supported(number, tolerance, scope):
                return f"uses the number {number:g}, which the results do not show" + (" for that group" if scope else "")  # fmt: skip
        for word in re.findall(r"[a-z]+", plain.lower()):
            if _WORDS.get(word, 1) != 1 and not self._count_supported(_WORDS[word]):
                return f"uses the number “{word}”, which the results do not show"
        if len(labels) == 1 and not _HEDGE.search(clause):
            label = next(iter(labels))
            high, low = _HIGH.search(plain) is not None, _LOW.search(plain) is not None
            if high and not low and label not in self.highs:
                return "claims a maximum that the results do not show"
            if low and not high and label not in self.lows:
                return "claims a minimum that the results do not show"
        return None

    def _count_supported(self, value: int) -> bool:
        return value <= self.max_rows or self._supported(float(value), 0.0, set())

    def _supported(self, number: float, tolerance: float, labels: set[str]) -> bool:
        return any(
            _close(number, n, tolerance)
            for unit in self.units
            if not (labels and unit.labels and not labels & unit.labels)
            for n in unit.numbers
        )
