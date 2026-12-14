"""Annual culture service counts transcribed from matching ministry survey forms."""

from __future__ import annotations

import csv
import re
import sqlite3
from decimal import Decimal

from .config import DATA_ROOT
from .sql_common import SqlResult, _YEAR

FILE = DATA_ROOT / "culture_statistics" / "annual_visits.csv"
METRICS = {
    "museum": ("Музейн нийт үйлчлүүлэгч", "А-М-2", 1),
    "museum_abroad": ("Музейн гадаад дахь нүүдлийн үйлчилгээний үйлчлүүлэгч", "А-М-2", 13),
    "center": ("Соёлын төв, ордны нийт үйлчлүүлэгч", "А-СТ-2", 1),
    "arts": ("Урлагийн байгууллагын нийт үйлчлүүлэгч", "А-УБ-2", 1),
}
NATIONAL = "Улсын дүн"
UVS = "Увс"
MISSING = SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())
_LIMIT = (
    "Энэ бол тайланд бүртгэсэн нийт үйлчлүүлэгчийн тоо. Нэг хүн дахин үйлчлүүлсэн байж болно. "
    "Шинэ барилга тус бүрийн үр нөлөөг хэмжихэд ашиглалтад орохын өмнөх ба дараах ижил хугацааны "
    "үйлчилгээний бүртгэл шаардлагатай."
)
_BASE = r"музей|соёлын\s+төв|урлагийн\s+байгууллаг|соёл(?:,?\s+урлагийн|ын)\s+салбар|соёлын\s+үйлчилгээ"
_VISITS = r"үйлчлүүлэгч|үзэгч"
_OPENED = r"шинээр\s+баригд|шинэ\s+барилга|ашиглалтад|ашиглалт\s+эхэл|нөлөөл|үр\s+нөлөө"


def is_statistics_question(question: str) -> bool:
    """Answer annual aggregate visits only when the requested population is explicit."""
    return bool(
        re.search(r"улсын\s+хэмжээнд|улсын\s+дүн|увс\s+айм", question, re.I)
        and re.search(_BASE, question, re.I)
        and re.search(_VISITS, question, re.I)
        and re.search(r"хэд|тоо|өөрчлөгд|өөрчлөлт|статистик|оноор|өссөн|буурсан", question, re.I)
        and not re.search(_OPENED, question, re.I)
    )


def load_statistics(connection: sqlite3.Connection) -> tuple[int, bool]:
    count = connection.execute("SELECT count(*) FROM culture_statistics").fetchone()[0]
    if not FILE.is_file():
        return count, False
    with FILE.open(encoding="utf-8", newline="") as f:
        rows = [
            (int(r["year"]), r["scope"], r["metric"], int(r["visits"]), int(r["page"]), r["source_url"])
            for r in csv.DictReader(f)
        ]
    if not rows or len({r[:3] for r in rows}) != len(rows):
        raise ValueError("Соёлын статистикийн мөр хоосон эсвэл давхардсан байна.")
    for year, scope, metric, visits, page, url in rows:
        if not (2000 <= year <= 2100 and scope in {NATIONAL, UVS} and metric in METRICS
                and visits >= 0 and page > 0 and url.startswith("https://mocsty.gov.mn/uploads/")
                and url.endswith(".pdf") and (scope != UVS or metric == "arts")):
            raise ValueError(f"Соёлын статистикийн мөр буруу байна: {year}, {scope}, {metric}")
    sorted_rows = sorted(rows)
    stored = [tuple(row) for row in connection.execute(
        "SELECT year, scope, metric, visits, page, source_url FROM culture_statistics ORDER BY year, scope, metric"
    )]
    if sorted_rows == stored:
        return count, False
    connection.execute("DELETE FROM culture_statistics")
    connection.executemany("INSERT INTO culture_statistics VALUES (?, ?, ?, ?, ?, ?)", sorted_rows)
    return len(rows), True


def _series(connection: sqlite3.Connection, scope: str, metric: str, years: set[int]) -> list[sqlite3.Row]:
    rows = connection.execute(
        "SELECT * FROM culture_statistics WHERE scope = ? AND metric = ? ORDER BY year", (scope, metric)
    ).fetchall()
    return [row for row in rows if not years or row["year"] in years]


def _source(row: sqlite3.Row) -> str:
    _, form, column = METRICS[row["metric"]]
    return (f"[ССАЖЗЯ, {row['year']} оны жилийн эцсийн статистик, х. {row['page']}, "
            f"{form}, «{row['scope']}», багана {column}]({row['source_url']}#page={row['page']})")


def _trend(rows: list[sqlite3.Row]) -> str:
    report = " → ".join(f"{row['year']} онд {row['visits']:,}" for row in rows)
    if len(rows) < 2:
        return report
    old, new = rows[0]["visits"], rows[-1]["visits"]
    change = new - old
    percent = f" ({Decimal(change) * 100 / old:+.1f}%)" if old else ""
    return f"{report}. Эхний ба сүүлийн оны зөрүү {change:+,}{percent}."


def statistics_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    if re.search(r"\bсум|дүүрэг|сараар|улирал|хагас жил|ойрад|байгалийн түүхийн|чингис хаан", question, re.I):
        return MISSING
    scope = UVS if re.search(r"увс\s+айм", question, re.I) else NATIONAL
    if scope == UVS and re.search(r"улсын\s+хэмжээнд|улсын\s+дүн", question, re.I):
        return MISSING
    years = {int(year) for year in _YEAR.findall(question)}
    targets = []
    if re.search(r"музей", question, re.I):
        targets.append("museum_abroad" if re.search(r"гадаад\w*.*нүүдлийн|нүүдлийн.*гадаад", question, re.I) else "museum")
    if re.search(r"соёлын\s+төв", question, re.I):
        targets.append("center")
    if re.search(r"урлагийн\s+байгууллаг", question, re.I):
        targets.append("arts")
    if not targets:
        targets = ["museum", "center", "arts"]
    if scope == UVS and targets != ["arts"]:
        return MISSING
    lines, sources = [], []
    for metric in targets:
        rows = _series(connection, scope, metric, years)
        if not rows or years - {row["year"] for row in rows}:
            return MISSING
        lines.append(f"- **{METRICS[metric][0]}** — {_trend(rows)}")
        sources.extend(map(_source, rows))
        if metric == "museum":
            abroad = _series(connection, scope, "museum_abroad", {rows[-1]["year"]})
            if abroad:
                row = abroad[0]
                lines.append(f"  {row['year']} оны нийт дүнд гадаад дахь нүүдлийн үйлчилгээний "
                             f"{row['visits']:,} үйлчлүүлэгч багтсан.")
                sources.append(_source(row))
    short = f"**{scope}** · ССАЖЗЯ-ны жилийн эцсийн статистик\n\n" + "\n".join(lines)
    return SqlResult(_LIMIT, tuple(sources), summary=short)


def impact_context(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Add measurement context to an unanswered project impact question."""
    if not re.search(_BASE + r"|театр", question, re.I):
        return MISSING
    # Do not substitute national figures for a specified location or a named facility.
    if re.search(r"\bаймаг|\bсум|\bдүүрэг|музейн нэр|ойрад|байгалийн түүхийн|чингис хаан", question, re.I):
        return MISSING
    year_rows = connection.execute(
        "SELECT DISTINCT year FROM culture_statistics WHERE scope=? ORDER BY year DESC LIMIT 2", (NATIONAL,)
    ).fetchall()
    if len(year_rows) < 2:
        return MISSING
    a, b = sorted(row[0] for row in year_rows)
    context = statistics_answer(connection, f"Улсын хэмжээнд соёлын салбарын үйлчлүүлэгч {a}, {b}")
    if not context.source_lines:
        return MISSING
    return SqlResult(f"{_LIMIT}\n\n**Салбарын өөрчлөлтийн баримжаа**\n\n{context.summary}", context.source_lines)
