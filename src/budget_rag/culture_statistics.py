"""Annual culture service counts transcribed from matching ministry survey forms."""

from __future__ import annotations

import csv
import re
import sqlite3
from decimal import Decimal

from .config import DATA_ROOT
from .population import COUNTRY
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
_VISITS = r"үйлчлүүлэгч|үйлчлүүл|үзэгч"
_NATIONAL_SUBJECT = re.compile(
    r"^(?:(?:20\d{2}\s+он(?:д|ы)|нийт)\s+)*(?:соёлын\s+төвүүд|музейн\s+(?:нийт\s+)?(?:үйлчлүүлэгч|үзэгч))", re.I
)
_PREVIOUS_YEAR = re.compile(r"өмнөх\s+(?:он|жил)|өнгөрсөн\s+он(?:той|оос)", re.I)
_ABROAD_INCLUDED = re.compile(r"гадаад\w*.*(?:үзэсгэлэн|нүүдл).*?(?:орсон|багтсан|тооцсон)", re.I)
_ABROAD_SHARE = re.compile(r"хэд(?:эн)?\s+хув|хувь\s+хэмжээ|хувь\s+эз|эзлэх\s+хувь", re.I)
_OPENED = r"шинээр\s+баригд|шинэ\s+барилга|ашиглалтад|ашиглалт\s+эхэл|нөлөөл|үр\s+нөлөө"
_PER_THOUSAND = re.compile(r"(?<!\d)(?:1[ ,]?000|мянган)\s+(?:хүн|оршин\s+суугч)\w*\s+тутам", re.I)


def is_statistics_question(question: str) -> bool:
    """Answer annual aggregate visits only when the requested population is explicit."""
    return bool(
        (re.search(r"улсын\s+хэмжээнд|улсын\s+дүн|увс\s+айм", question, re.I)
         or _NATIONAL_SUBJECT.search(question.strip()))
        and re.search(_BASE, question, re.I)
        and re.search(_VISITS, question, re.I)
        and re.search(r"\bхэд|тоо|өөрчлөгд|өөрчлөлт|статистик|оноор|өссөн|буурсан|нэмэгдсэн", question, re.I)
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
    compare_previous = bool(_PREVIOUS_YEAR.search(question))
    abroad_in_total = bool(_ABROAD_INCLUDED.search(question))
    if scope == NATIONAL and re.search(r"музей", question, re.I) and _ABROAD_SHARE.search(question) \
            and re.search(r"гадаад\w*.*нүүдл|нүүдл\w*.*гадаад", question, re.I):
        totals = _series(connection, NATIONAL, "museum", years)
        selected = totals if years else totals[-1:]
        foreign = {row["year"]: row for row in _series(connection, NATIONAL, "museum_abroad",
                                                     {row["year"] for row in selected})}
        lines, sources, answered_years = [], [], set()
        for total in selected:
            year = total["year"]
            abroad = foreign.get(year)
            if not abroad or not 0 <= abroad["visits"] <= total["visits"] or not total["visits"]:
                continue
            share = Decimal(abroad["visits"]) * 100 / total["visits"]
            lines.append(f"{year} онд гадаад дахь нүүдлийн үйлчилгээ **{share:.1f}%** эзэлсэн "
                         f"({abroad['visits']:,} ÷ {total['visits']:,} × 100).")
            sources.extend((_source(total), _source(abroad)))
            answered_years.add(year)
        missing = years - answered_years
        if not lines:
            return MISSING
        if missing:
            lines.append(f"{', '.join(map(str, sorted(missing)))} оны хувьд. Энэ талаарх мэдээлэл одоогийн санд алга")
        return SqlResult(_LIMIT, tuple(sources), summary="**Улсын дүн**\n\n" + "\n\n".join(lines))

    targets = []
    if re.search(r"музей", question, re.I):
        abroad_only = not abroad_in_total and re.search(r"гадаад\w*.*нүүдлийн|нүүдлийн.*гадаад", question, re.I)
        targets.append("museum_abroad" if abroad_only else "museum")
    if re.search(r"соёлын\s+төв", question, re.I):
        targets.append("center")
    if re.search(r"урлагийн\s+байгууллаг", question, re.I):
        targets.append("arts")
    if not targets:
        targets = ["museum", "center", "arts"]
    if scope == UVS and targets != ["arts"]:
        return MISSING
    lines, sources = [], []
    per_thousand = bool(_PER_THOUSAND.search(question))
    for metric in targets:
        selected_years = years
        if compare_previous and len(years) <= 1:
            available = _series(connection, scope, metric, years)
            if not available:
                return MISSING
            selected_year = available[-1]["year"]
            selected_years = {selected_year - 1, selected_year}
        rows = _series(connection, scope, metric, selected_years)
        if not rows or selected_years - {row["year"] for row in rows}:
            return MISSING
        lines.append(f"- **{METRICS[metric][0]}** — {_trend(rows)}")
        sources.extend(map(_source, rows))
        if per_thousand:
            for row in rows:
                year = row["year"]
                population = connection.execute(
                    "SELECT people, source_url FROM population WHERE year = ? AND place = ? AND area = 'all'",
                    (year, COUNTRY if scope == NATIONAL else scope),
                ).fetchone()
                if not population or not population["people"]:
                    lines.append(f"  {year} оны тохирох хүн амын дүн. Энэ талаарх мэдээлэл одоогийн санд алга")
                    continue
                people = population["people"]
                rate = Decimal(row["visits"]) * 1000 / people
                lines.append(f"  {year} онд 1,000 оршин суугч тутамд **{rate:,.0f} бүртгэгдсэн үйлчлүүлэлт** "
                             f"({row['visits']:,} ÷ {people:,} × 1,000).")
                sources.append(f"[ҮСХ, {year} оны жилийн эцсийн хүн ам, {scope}]({population['source_url']})")
        if metric == "museum" and len(rows) >= 2:
            # "2025 онд музейн үзэгчдийн тоо өмнөх оноос хэд өссөн бэ?" (owner's test question, 2026-12-14): the
            # total grew 237% because 4.1 million visitors abroad were added; without them it fell. Both are shown.
            foreign = {row["year"]: row["visits"] for row in _series(connection, scope, "museum_abroad",
                                                                       {row["year"] for row in rows})}
            if set(foreign) >= {row["year"] for row in rows} and all(foreign[row["year"]] <= row["visits"] for row in rows):
                home = [{"year": row["year"], "visits": row["visits"] - foreign[row["year"]]} for row in rows]
                lines.append(f"- **Гадаад дахь нүүдлийн үйлчилгээг хасвал** — {_trend(home)}")
                sources.extend(_source(row) for row in _series(connection, scope, "museum_abroad",
                                                               {row["year"] for row in rows}))
                grew = rows[-1]["visits"] > rows[0]["visits"]
                if (home[-1]["visits"] > home[0]["visits"]) != grew and home[-1]["visits"] != home[0]["visits"]:
                    lines.append(f"  ⚠ Гадаад дахь үзэгчдийг хасвал {'буурсан' if grew else 'өссөн'}. Нийт дүнгийн "
                                 f"{'өсөлт' if grew else 'бууралт'} гадаад дахь нүүдлийн үйлчилгээнээс гарсан.")
        if metric == "museum":
            abroad = _series(connection, scope, "museum_abroad", {rows[-1]["year"]})
            if abroad_in_total and not abroad:
                return MISSING
            if abroad:
                row = abroad[0]
                message = (f"{row['year']} оны музейн нийт дүнд гадаад дахь нүүдлийн үйлчилгээний "
                           f"{row['visits']:,} үйлчлүүлэгч багтсан.")
                if abroad_in_total:
                    lines.insert(0, "Тийм. " + message + " Тайлан энэ дүнг гадаад дахь нүүдлийн үйлчилгээгээр нэгтгэсэн.")
                else:
                    lines.append("  " + message)
                sources.append(_source(row))
    short = f"**{scope}** · ССАЖЗЯ-ны жилийн эцсийн статистик\n\n" + "\n".join(lines)
    if per_thousand:
        short += "\n\nЭнэ нь хүн амд харьцуулсан үзүүлэлт. Нэг хүн давтан үйлчлүүлсэн байж болно."
    return SqlResult(_LIMIT, tuple(sources), summary=short)


def is_oirad_impact_question(question: str) -> bool:
    return bool(
        re.search(r"ойрад", question, re.I)
        and re.search(r"театр", question, re.I)
        and re.search(r"шинэ\s+байр|шинэ\s+барилга|ашиглалтад|нээснээс|нээгд", question, re.I)
        and re.search(r"\bхэд|хэр\s+хэмжээ|үр\s+нөлөө|өөрчлөгд|өссөн|нэмэгд", question, re.I)
    )


def is_local_center_impact_question(question: str) -> bool:
    return bool(re.search(r"\bсум\w*.*соёлын\s+төв|соёлын\s+төв.*\bсум", question, re.I)
                and re.search(r"шинэ\s+байр|шинээр\s+баригд|шинэ\s+барилга|ашиглалтад", question, re.I)
                and re.search(_VISITS, question, re.I))


def impact_context(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Add measurement context to an unanswered project impact question."""
    if not re.search(_BASE + r"|театр", question, re.I):
        return MISSING
    if is_oirad_impact_question(question):
        rows = _series(connection, UVS, "arts", {2024, 2025})
        if not rows:
            return MISSING
        summary = ("**Тусад нь · Увс аймгийн урлагийн байгууллагуудын жилийн нийт үзүүлэлт**\n\n"
                   f"{_trend(rows)}\n\nЭнэ дүн аймгийн урлагийн байгууллагуудыг хамарна. "
                   "Шинэ байр нээгдсэн өдрөөр хуваасан театрын бүртгэл шаардлагатай.")
        details = ("Ойрад театрын үзэгчдийн тооны өөрчлөлтийг хэмжихэд шинэ байр ашиглалтад орохын өмнөх "
                   "ба дараах ижил саруудын театрын өөрийн бүртгэл хэрэгтэй. Аймгийн жилийн дүнгээр "
                   "шинэ барилгын нөлөөг тусад нь тооцох боломжгүй.")
        return SqlResult(details, tuple(map(_source, rows)), summary=summary)

    if is_local_center_impact_question(question):
        details = ("Шинэ байр ашиглалтад орсон огноог тогтоож, өмнөх ба дараах ижил саруудын тухайн төвийн "
                   "үйлчлүүлэгчийн бүртгэлийг адил аргаар тоолж харьцуулна. Давтан үйлчлүүлэлт болон "
                   "арга хэмжээний тоог хамтад нь нягтална.")
        clarification = ("Аль аймгийн, аль сумын соёлын төвийг асууж байна вэ? "
                         if re.search(r"\b(?:манай|танай|энэ|аль)\s+сум", question, re.I) else "")
        summary = (clarification + "Санд тухайн төвийн шинэ байрны өмнөх ба дараах бүртгэл алга. "
                   "Ашиглалтад орсон өдрийн өмнөх, дараах ижил саруудын үйлчлүүлэгчийн тоог харьцуулж шалгана.")
        rows = _series(connection, NATIONAL, "center", set())[-2:]
        if rows:
            summary += ("\n\n**Тусад нь · Улсын хэмжээний соёлын төв, ордны жилийн дүн**\n\n"
                        + _trend(rows) + " Энэ нь тухайн сумын төвийн өөрчлөлтийг тогтоох дүн биш.")
        return SqlResult(details, tuple(map(_source, rows)), summary=summary)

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
