"""Renders a finished report as PDF: vector charts, tables, and AI text clearly separated from computed facts."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.data.analytics import fmt

FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
INK, MUTED, LINE, ACCENT, PANEL = (
    HexColor(c) for c in ("#1b1b1a", "#5f5e5a", "#dcdad3", "#257de0", "#f5f4f0")
)
WIDTH = A4[0] - 36 * mm - 12  # page margins and the frame's padding


@lru_cache
def _styles() -> dict[str, ParagraphStyle]:
    pdfmetrics.registerFont(TTFont("DP", str(FONTS / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DP-Bold", str(FONTS / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFontFamily("DP", normal="DP", bold="DP-Bold", italic="DP", boldItalic="DP-Bold")
    base = ParagraphStyle("base", fontName="DP", fontSize=9, leading=13.5, textColor=INK, splitLongWords=True)
    small = ParagraphStyle("small", parent=base, fontSize=7.5, leading=10.5, textColor=MUTED)
    return {
        "base": base,
        "small": small,
        "title": ParagraphStyle("title", parent=base, fontName="DP-Bold", fontSize=20, leading=26, spaceAfter=4),
        "h1": ParagraphStyle("h1", parent=base, fontName="DP-Bold", fontSize=13, leading=18, spaceBefore=14, spaceAfter=5),
        "h2": ParagraphStyle("h2", parent=base, fontName="DP-Bold", fontSize=9.5, leading=14, spaceBefore=8, spaceAfter=3),
        "bullet": ParagraphStyle("bullet", parent=base, leftIndent=10, bulletIndent=0, spaceAfter=2),
        "cell": ParagraphStyle("cell", parent=base, fontSize=7.5, leading=10),
        "cellr": ParagraphStyle("cellr", parent=base, fontSize=7.5, leading=10, alignment=2),
        "headr": ParagraphStyle("headr", parent=base, fontName="DP-Bold", fontSize=7.5, leading=10, alignment=2),
        "head": ParagraphStyle("head", parent=base, fontName="DP-Bold", fontSize=7.5, leading=10),
    }  # fmt: skip


def _p(text: Any, style: str = "base", bullet: str | None = None) -> Paragraph:
    """User text is escaped: ReportLab paragraphs interpret markup."""
    clean = "".join(c if c in "\n\t" or ord(c) >= 32 else " " for c in str(text))
    return Paragraph(escape(clean), _styles()[style], bulletText=bullet)


def _short(value: Any, limit: int = 60) -> str:
    text = value if isinstance(value, str) else fmt(value) if value is not None else "—"
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _decimals(values: list[Any]) -> int:
    """One number of decimals for a whole column, so that its digits line up."""
    floats = [v for v in values if isinstance(v, float) and not v.is_integer()]
    if not floats:
        return 0
    return 3 if all(abs(v) < 1 for v in values if v is not None) else 2


def _table(columns: list[str], rows: list[list[Any]], max_rows: int = 15) -> list[Flowable]:
    if not rows:
        return []
    columns, shown = columns[:8], [r[:8] for r in rows[:max_rows]]
    cells: list[list[Paragraph]] = [[] for _ in range(len(shown) + 1)]
    weights: list[float] = []
    for i, name in enumerate(columns):
        values = [r[i] for r in shown]
        numeric = all((isinstance(v, int | float) and not isinstance(v, bool)) or v is None for v in values)
        places = _decimals(values) if numeric else 0
        texts = [f"{v:,.{places}f}" if numeric and v is not None else _short(v, 160) for v in values]
        cells[0].append(_p(_short(name, 40), "headr" if numeric else "head"))
        for row, text in zip(cells[1:], texts, strict=True):
            row.append(_p(text, "cellr" if numeric else "cell"))
        weights.append(1.0 if numeric else min(4.0, 1 + max(len(t) for t in texts) / 18))
    table = Table(cells, colWidths=[WIDTH * w / sum(weights) for w in weights], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, MUTED),
                ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (0, -1), 0),
            ]
        )
    )
    out: list[Flowable] = [Spacer(1, 4), table, Spacer(1, 4)]
    if len(rows) > max_rows:
        out.append(_p(f"{len(rows) - max_rows} more rows are in the online report.", "small"))
    return out


# --------------------------------------------------------------------------- charts


def _ticks(low: float, high: float, count: int = 4) -> list[float]:
    if high <= low:
        high = low + 1
    raw = (high - low) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(s * power for s in (1, 2, 2.5, 5, 10) if s * power >= raw)
    first = math.floor(low / step) * step
    return [first + i * step for i in range(round((math.ceil(high / step) * step - first) / step) + 1)]


def _compact(value: float) -> str:
    for size, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= size:
            return f"{value / size:.4g}{suffix}"
    return f"{value:.4g}"


def _text(
    x: float, y: float, text: str, anchor: str = "start", size: float = 6.5, color: Any = MUTED
) -> String:
    return String(x, y, text, fontName="DP", fontSize=size, fillColor=color, textAnchor=anchor)


def _bars(chart: dict[str, Any]) -> Drawing:
    """Horizontal bars, so that long group names stay readable."""
    data = [d for d in chart["data"] if d["v"][0] is not None][:20]
    row, left = 15, 130
    d = Drawing(WIDTH, row * len(data) + 8)
    low, high = min(0, *(x["v"][0] for x in data)), max(0, *(x["v"][0] for x in data))
    scale = (WIDTH - left - 62) / ((high - low) or 1)
    zero = left + (0 - low) * scale
    for i, item in enumerate(data):
        y = row * (len(data) - 1 - i) + 6
        value = item["v"][0]
        width = abs(value) * scale
        x = zero if value >= 0 else zero - width
        d.add(_text(left - 6, y + 2, _short(item["x"], 24), "end", color=INK))
        d.add(Rect(x, y, max(width, 0.5), 9, fillColor=ACCENT, strokeColor=None, rx=1.5, ry=1.5))
        d.add(_text(zero + max(value, 0) * scale + 4, y + 2, _compact(value)))
    d.add(Line(zero, 2, zero, row * len(data) + 4, strokeColor=LINE, strokeWidth=0.6))
    return d


def _plot(chart: dict[str, Any]) -> Drawing:
    """Line for time series, columns for histograms. The value axis of columns always starts at zero."""
    height, left, bottom = 150, 40, 20
    d = Drawing(WIDTH, height)
    data = chart["data"]
    values = [x["v"][0] for x in data if x["v"][0] is not None]
    if not values:
        return d
    histogram = chart["type"] == "histogram"
    ticks = _ticks(0 if histogram or min(values) >= 0 else min(values), max(*values, 0))
    low, high = ticks[0], ticks[-1]
    w, h = WIDTH - left - 8, height - bottom - 10
    for t in ticks:
        y = bottom + h * (t - low) / (high - low)
        d.add(Line(left, y, left + w, y, strokeColor=LINE, strokeWidth=0.4))
        d.add(_text(left - 5, y - 2, _compact(t), "end"))
    step = w / len(data)
    points: list[float] = []

    def flush() -> None:
        if len(points) == 2:  # a single period between gaps
            d.add(Rect(points[0] - 1.5, points[1] - 1.5, 3, 3, fillColor=ACCENT, strokeColor=None))
        elif points:
            d.add(PolyLine(list(points), strokeColor=ACCENT, strokeWidth=1.6))
        points.clear()

    for i, item in enumerate(data):
        value = item["v"][0]
        x = left + step * (i + 0.5)
        if value is None:
            flush()
            continue
        y = bottom + h * (value - low) / (high - low)
        if histogram:
            d.add(Rect(x - step / 2 + 0.75, bottom, max(step - 1.5, 0.5), max(y - bottom, 0), fillColor=ACCENT, strokeColor=None))  # fmt: skip
        else:
            points += [x, y]
    flush()
    every = max(1, math.ceil(len(data) / 8))
    for i in range(0, len(data), every):
        d.add(_text(left + step * (i + 0.5), 7, _short(str(data[i]["x"]), 18), "middle"))
    return d


def _chart(result: dict[str, Any]) -> list[Flowable]:
    chart = result.get("chart_data")
    if not chart or not chart["data"] or chart["type"] not in ("bar", "time_series", "line", "histogram"):
        return []
    drawing = _bars(chart) if chart["type"] == "bar" else _plot(chart)
    return [_p(f"{chart['y_label']} by {chart['x_label']}", "small"), drawing, Spacer(1, 4)]


# --------------------------------------------------------------------------- document


def render_pdf(title: str, content: dict[str, Any], dest: Path) -> None:
    meta = content["dataset"]
    story: list[Flowable] = [_p(title, "title")]
    made = content["generated_at"].replace("T", " ").replace("+00:00", " UTC")
    story.append(_p(f"{meta['name']} · version {meta['version']} · {meta['rows']:,} rows · {made}", "small"))
    if meta.get("is_sample"):
        story.append(_p("This report uses the synthetic sample dataset, not real business data.", "small"))

    story.append(_p("Highlights", "h1"))
    story += [_p(h, "bullet", "•") for h in content["highlights"]]

    ai = content["ai"]
    story.append(_p("AI insights", "h1"))
    if ai["statements"]:
        by = f"Written by {ai['provider']} ({ai['model']}) from the computed results. “Interpretation” marks opinions, not facts."  # fmt: skip
        story.append(_p(by, "small"))
        for s in ai["statements"]:
            label = "Interpretation: " if s["kind"] == "interpretation" else "Fact: "
            story.append(_p(label + s["text"], "bullet", "•"))
    if ai["note"]:
        story.append(_p(ai["note"], "small"))

    quality = content["quality"]
    for section in content["sections"]:
        blocks: list[Flowable] = [_p(section["title"], "h1")]
        if section["key"] == "quality" and quality["score"] is not None:
            blocks.append(_p(f"Quality score: {quality['score']} out of 100", "h2"))
            parts = [[c["label"], c["points"], c["weight"], c["explanation"]] for c in quality["components"]]
            blocks += _table(["Part", "Points", "Out of", "Explanation"], parts)
        many = len(section["results"]) > 1
        for result in section["results"]:
            part: list[Flowable] = [_p(result["title"], "h2")] if many else []
            part += [_p(f, "bullet", "•") for f in result["facts"]]
            part += _chart(result)
            story.append(KeepTogether([*blocks, *part]))
            blocks = []
            story += _table(result["columns"], result["rows"])
            story += [_p(n, "small") for n in result["notes"]]
        story += blocks

    story.append(_p("Limitations", "h1"))
    story += [_p(x, "bullet", "•") for x in content["limitations"]]

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("DP", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(18 * mm, 10 * mm, "DataPilot AI")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    _styles()
    SimpleDocTemplate(
        str(dest), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=18 * mm,
        title=title, author="DataPilot AI", creator="DataPilot AI",
    ).build(story, onFirstPage=footer, onLaterPages=footer)  # fmt: skip
