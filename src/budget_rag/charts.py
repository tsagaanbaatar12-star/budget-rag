"""Chart and table of one verified answer (task 18).

A fixed SQL/Python calculation hands over the figures it already computed for its text, as `Chart` rows. The
web app draws the chart and the table from these rows only: no number is read back from the answer's text and
no model writes a value. A missing value is `None` and stays empty (never 0). `make_chart` returns None when
there is nothing to compare (fewer than two rows), so a single figure never gets an empty chart.

This module imports nothing from the SQL modules: they import it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal

ChartKind = Literal["columns", "bars"]  # columns: by year (vertical, grouped); bars: a ranking (horizontal)
MAX_ROWS = 12
BILLION = Decimal(100) * 1_000_000_000  # in 100th of a tögrög, the unit the index stores money in
MILLION = Decimal(100) * 1_000_000
SOURCE_HEADER = "Эх сурвалж"
MONEY, PERCENT = "mnt", "percent"


@dataclass(frozen=True)
class ChartRow:
    """One label of the chart (a year, an organization, a category) and its values, one per series."""
    label: str
    values: tuple[int | Decimal | None, ...]  # money in 100th MNT, or a percent; None = not published
    cells: tuple[str, ...] = ()               # the extra table cells, one per `Chart.columns`
    url: str = ""                             # the row's source (a Shilendans report, a law page)


@dataclass(frozen=True)
class Chart:
    kind: ChartKind
    title: str
    label_header: str                 # the table's first column: "Он", "Байгууллага", "Зардлын төрөл"
    series: tuple[str, ...]           # what the values are: "Тодотгосон хууль", "Зарцуулсан"
    rows: tuple[ChartRow, ...]
    unit: str = MONEY
    columns: tuple[str, ...] = ()     # extra table columns: "Тайлан", "Хууль"
    subtitle: str = ""                # unit, version and the report's cut-off, said where they apply
    notes: tuple[str, ...] = ()       # what is left out and why, partial coverage
    source: str = ""                  # the source in a few words, shown under the chart

    @property
    def scale(self) -> tuple[Decimal, str]:
        """(divisor, unit label): billions only when every value is at least one billion."""
        if self.unit == PERCENT:
            return Decimal(1), "%"
        shown = [abs(Decimal(v)) for row in self.rows for v in row.values if v]
        if shown and min(shown) >= BILLION:
            return BILLION, "тэрбум төгрөг"
        if shown and max(shown) >= MILLION:
            return MILLION, "сая төгрөг"
        return Decimal(100), "төгрөг"

    @property
    def unit_label(self) -> str:
        return self.scale[1]

    def shown(self, value: int | Decimal) -> Decimal:
        """A value as the chart and the table show it: one decimal, as `sql_common._readable` rounds it."""
        divisor, _ = self.scale
        return (Decimal(value) / divisor).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)

    def text(self, value: int | Decimal) -> str:
        """"575.3" / "88.9%": the value in the chart's unit, with thousands separators."""
        return f"{self.shown(value):,.1f}" + ("%" if self.unit == PERCENT else "")

    def points(self) -> list[dict]:
        """The chart's data in long form, in the rows' order; missing values are left out."""
        return [{"label": row.label, "series": name, "value": float(self.shown(value)),
                 "text": self.text(value) + ("" if self.unit == PERCENT else f" {self.unit_label}")}
                for row in self.rows for name, value in zip(self.series, row.values) if value is not None]

    def table(self) -> list[dict]:
        """The same rows as a table: label, one column per series (empty when not published), the extra cells and
        the source. The values are the chart's, so the table and the chart cannot differ."""
        unit = f" ({self.unit_label})" if self.unit != PERCENT else ""
        rows = []
        for row in self.rows:
            line = {self.label_header: row.label}
            for name, value in zip(self.series, row.values):
                line[name + unit] = None if value is None else float(self.shown(value))
            line.update(zip(self.columns, row.cells))
            line[SOURCE_HEADER] = row.url or None
            rows.append(line)
        return rows

    @property
    def has_sources(self) -> bool:
        return any(row.url for row in self.rows)

    def with_title(self, title: str) -> Chart:
        return replace(self, title=title)


def _numeric(value: object) -> bool:
    try:
        return Decimal(value).is_finite()
    except (ArithmeticError, TypeError, ValueError):
        return False


def make_chart(kind: ChartKind, title: str, label_header: str, series: tuple[str, ...] | list[str],
               rows: list[ChartRow], **fields) -> Chart | None:
    """The chart, or None when it would say nothing: fewer than two labels with a value, a value that is not a
    finite number, a row that does not match the series, or more than MAX_ROWS rows (a long list is a table, not a chart)."""
    series = tuple(series)
    rows = [row for row in rows if any(value is not None for value in row.values)]
    if len(rows) < 2 or len(rows) > MAX_ROWS:
        return None
    for row in rows:
        if len(row.values) != len(series) or len(row.cells) != len(fields.get("columns", ())):
            return None
        if not all(value is None or _numeric(value) for value in row.values):
            return None
    return Chart(kind, title, label_header, series, tuple(rows), **fields)


# What the citizen asked to see ("хүснэгтээр харуул", "графикаар харуул"): that view is opened
_SHOW = (r"(?:(?:харуул|үзүүл|гарга|зур)\w*(?:\s+(?:уу|үү))?|харъя|хараач|өгөөч|өгнө\s+үү|хийж\s+өг\w*|болго\w*"
         r"|хэлбэр\w*)")
_CHART_WORD = r"(?:график\w*|диаграм\w*|зургаар)"
_TABLE_WORD = r"хүснэгт\w*"
_REQUEST = re.compile(
    rf"[,;.]?\s*(?:(?:мөн|бас|тэгээд|болон)\s+)?"
    rf"(?:(?:{_CHART_WORD}|{_TABLE_WORD})(?:\s+хэлбэр\w*)?(?:\s*(?:,|ба|болон|эсвэл|ч)\s*(?:{_CHART_WORD}|{_TABLE_WORD})"
    rf"(?:\s+хэлбэр\w*)?)*)\s*(?:{_SHOW}(?:\s+{_SHOW})?)?[?.!]*", re.I)


def view_request(question: str) -> tuple[str, str]:
    """(the question without the request to show it, "chart" | "table" | "both" | "").

    "Яамны төсвийг оноор харьцуул, графикаар харуул" -> ("Яамны төсвийг оноор харьцуул", "chart"). A message
    that is nothing but the request gives an empty question: it asks for the last answer to be shown that way."""
    found = None
    for match in _REQUEST.finditer(question):
        phrase = match.group(0)
        if re.search(_SHOW, phrase, re.I) or re.search(r"(?:аар|ээр|өөр)\b", phrase, re.I):
            found = match
    if found is None:
        return question, ""
    phrase = found.group(0)
    chart = bool(re.search(_CHART_WORD, phrase, re.I))
    table = bool(re.search(_TABLE_WORD, phrase, re.I))
    view = "both" if chart and table else "chart" if chart else "table"
    rest = (question[:found.start()] + " " + question[found.end():]).strip(" ,;.\n")
    rest = re.sub(r"\s{2,}", " ", rest)
    return (rest + "?" if rest and question.rstrip().endswith("?") and not rest.endswith("?") else rest), view
