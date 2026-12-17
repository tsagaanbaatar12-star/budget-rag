"""Audited figures of the ministry's whole portfolio, as the National Audit Office printed them (`audited_facts`).

The reports cover about 490 organizations, form 1590 only the 94 we collect, so the two are never added. A printed
percentage is shown as printed. A rate is computed only from the approved and spent amounts of the same table, and
is said to be ours.
"""
from __future__ import annotations

import re
import sqlite3
from decimal import Decimal

from .sql_common import SqlResult, _YEAR, _format_million, _readable

NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"
TOTAL, CAPITAL, CURRENT = "II", "22", "21"
_ADDITIONAL = re.compile(r"нэмэлт\s+(?:төсв\w*\s+)?санхүүж", re.IGNORECASE)
_CAPITAL = re.compile(r"хөрөнгийн\s+зард", re.IGNORECASE)
_EACH_PROGRAMME = re.compile(r"хөтөлбөр\w*\s+(?:тус\s+)?бүр|хөтөлбөрүүд|(?:аль|ямар)\s+(?:\w+\s+)?хөтөлбөр|хөтөлбөрөөр",
                             re.IGNORECASE)
# The budget programmes of the 2025 report's Table 10, and how a question names them.
_PROGRAMMES = {
    "71701": r"биеийн\s+тамир\w*(?:,?\s+спорт\w*)?|спорт\w*",
    "71702": r"соёл,?\s+урлаг\w*",
    "71703": r"аялал\s+жуулчлал\w*",
    "71706": r"соёлын\s+өв\w*",
    "71707": r"(?:соёлын\s+)?бүтээлч\s+үйлдвэрлэл\w*",
    "72209": r"залуучууд\w*",
}


def _facts(connection: sqlite3.Connection, year: int, section: str) -> dict[str, dict[str, sqlite3.Row]]:
    """{code: {measure: row}}; a row without a code is kept under its item."""
    found: dict[str, dict[str, sqlite3.Row]] = {}
    for row in connection.execute("SELECT * FROM audited_facts WHERE fiscal_year = ? AND section = ? ORDER BY id",
                                  (year, section)):
        found.setdefault(row["code"] or row["item"], {})[row["measure"]] = row
    return found


def _source(row: sqlite3.Row, what: str) -> str:
    return (f"[Үндэсний аудитын газар, {row['fiscal_year']} оны нэгтгэсэн аудит, {what}, {row['page']}-р хуудас]"
            f"({row['source_url']}#page={row['page']})")


def _percent(value_100th: int) -> str:
    return f"{Decimal(value_100th) / 100:.1f}%"


def audited_years(connection: sqlite3.Connection, section: str = "execution") -> list[int]:
    return [row[0] for row in connection.execute(
        "SELECT DISTINCT fiscal_year FROM audited_facts WHERE section = ? ORDER BY fiscal_year", (section,))]


def audited_execution(connection: sqlite3.Connection, year: int) -> SqlResult | None:
    """The portfolio's approved budget and spending: the report's own sentence (section 3.5.2) when it has one,
    else the total line of its execution statement."""
    statement = _facts(connection, year, "execution")
    total = statement.get(TOTAL, {})
    sentence = next(iter(_facts(connection, year, "summary").values()), {})
    main = sentence or total
    if not {"approved", "executed"} <= main.keys():
        return None
    approved, spent = main["approved"]["value_100th"], main["executed"]["value_100th"]
    gap = approved - spent
    status = "төсвөө бүрэн зарцуулаагүй" if gap > 0 else "төсвөө бүрэн зарцуулсан" if gap == 0 else "төсвөө хэтрүүлсэн"

    def billions(value: int) -> str:
        return f"{Decimal(value) / 100_000_000_000:,.4f} тэрбум ₮"

    comparison = (f" Батлагдсан дүнгээс {'дутуу' if gap > 0 else 'илүү'} зарцуулсан зөрүү "
                  f"**{billions(abs(gap))}**.") if gap else ""
    short = (f"**Яамны багцын {year} оны нэгтгэсэн аудит**\n\n"
             f"Яамны багц {status}. Батлагдсан төсөв **{billions(approved)}**, зарцуулсан дүн "
             f"**{billions(spent)}**.{comparison}")
    if {"funded", "returned"} <= main.keys():
        short += (f"\n\nОлгосон санхүүжилт **{billions(main['funded']['value_100th'])}**. Үүнээс ашиглаагүй "
                  f"**{billions(main['returned']['value_100th'])}**-ийг улсын төсөвт буцаан төвлөрүүлсэн гэж аудитад "
                  "тайлагнажээ. Зөрүүг батлагдсан төсвөөс, буцаалтыг бодитоор олгосон санхүүжилтээс тооцдог тул хоёр "
                  "дүн өөр.")
    sources = [_source(main["executed"], "3.5.2 ба хүснэгт 10" if sentence else "төсвийн гүйцэтгэлийн тайлан")]
    notes = _rate_notes(main, approved, spent)
    if sentence and "executed" in total and total["executed"]["value_100th"] != spent:
        printed = f" ({_percent(total['rate']['value_100th'])})" if "rate" in total else ""
        notes.append(f"Мөн тайлангийн төсвийн гүйцэтгэлийн маягтад нийт зарлагыг "
                     f"{_format_million(total['executed']['value_100th'])}{printed} гэж бичсэн. Аудит хоёр дүнгийн "
                     "зөрүүг тайлбарлаагүй тул хоёуланг нь харуулав.")
        sources.append(_source(total["executed"], "төсвийн гүйцэтгэлийн тайлан"))
    if CAPITAL in statement:
        notes.append(_capital_line(statement[CAPITAL]))
    return SqlResult(short, tuple(sources), tuple(notes), summary=short)


def _rate_notes(facts: dict[str, sqlite3.Row], approved: int, spent: int) -> list[str]:
    if "rate" not in facts or approved <= 0:
        return []
    published, computed = Decimal(facts["rate"]["value_100th"]) / 100, Decimal(spent) * 100 / approved
    if abs(computed - published) < Decimal("0.1"):
        return []
    return [f"Аудитад гүйцэтгэлийн хувийг {published:.1f}% гэж нийтэлсэн. Хүснэгтэд буй зарцуулалтыг батлагдсан дүнд "
            f"хуваахад {computed:.1f}% гарна. Дүнгийн зөрүүг хүснэгтийн мөнгөн дүнгээр бодсон."]


def _capital_line(facts: dict[str, sqlite3.Row]) -> str:
    approved, spent = facts["approved"]["value_100th"], facts["executed"]["value_100th"]
    return (f"Хөрөнгийн зардал: батлагдсан {_format_million(approved)}, гүйцэтгэл {_format_million(spent)} "
            f"({_percent(facts['rate']['value_100th'])} гэж хэвлэсэн).")


def _capital(connection: sqlite3.Connection, year: int) -> SqlResult:
    facts = _facts(connection, year, "execution")
    rows = facts[CAPITAL]
    approved, spent = rows["approved"]["value_100th"], rows["executed"]["value_100th"]
    short = (f"{year} онд яамны багцын хөрөнгийн зардлын аудитлагдсан гүйцэтгэл **{_readable(spent)}**. Батлагдсан "
             f"нь {_readable(approved)}, гүйцэтгэл {_percent(rows['rate']['value_100th'])}.")
    lines = [short, ""]
    for code, name in ((CURRENT, "Урсгал зардал"), (CAPITAL, "Хөрөнгийн зардал")):
        if code in facts:
            part = facts[code]
            lines.append(f"- {name}: батлагдсан {_format_million(part['approved']['value_100th'])}, гүйцэтгэл "
                         f"{_format_million(part['executed']['value_100th'])} ({_percent(part['rate']['value_100th'])})")
    lines += [f"- {code} {part['executed']['item']}: батлагдсан {_format_million(part['approved']['value_100th'])}, "
              f"гүйцэтгэл {_format_million(part['executed']['value_100th'])}"
              for code, part in facts.items() if len(code) == 6 and code.startswith("22")]
    notes = [*_rate_notes(rows, approved, spent), *_printed_notes(rows)]
    return SqlResult("\n".join(lines), (_source(rows["executed"], "төсвийн гүйцэтгэлийн тайлан"),), tuple(notes),
                     summary=short)


def _printed_notes(rows: dict[str, sqlite3.Row]) -> list[str]:
    """What the extraction found odd in the report itself ("задаргааны нийлбэрээс … зөрдөг")."""
    return [f"{row['item'].capitalize()}: {row['note']}. Тайланд хэвлэснээр нь харуулав."
            for row in rows.values() if "задаргааны" in row["note"]]


def _additional(connection: sqlite3.Connection, year: int) -> SqlResult:
    rows = connection.execute("SELECT * FROM audited_facts WHERE fiscal_year = ? AND section = 'additional_financing' "
                              "AND measure = 'executed' ORDER BY id", (year,)).fetchall()
    spent = next(row for row in rows if row["item"].startswith("НИЙТ ЗАРЛАГА"))
    income = next(row for row in rows if row["code"] == "1" or row["item"] == "Нэмэлт санхүүжилтийн орлого")
    short = (f"{year} онд яамны багцын байгууллагууд төсвөөс гадуур **{_readable(income['value_100th'])}** нэмэлт "
             f"санхүүжилт авч, **{_readable(spent['value_100th'])}** зарцуулсан гэж аудитлагдсан тайланд бичжээ.")
    parts = [row for row in rows if row["code"].startswith("3500") or not row["code"] and row["item"].startswith(
        ("Төрийн болон орон нутгийн өмчит бус", "ЗГНХ", "Дээд шатны", "Төсвийн байгууллагын үндсэн"))]
    lines = [short, "", "Хаанаас:", *(f"- {row['item']}: {_format_million(row['value_100th'])}" for row in parts)]
    return SqlResult("\n".join(lines), tuple(dict.fromkeys(
        _source(row, "нэмэлт төсвийн гүйцэтгэлийн тайлан") for row in (income, spent))),
        ("Энэ нь улсын төсвөөс баталсан төсвөөс тусдаа тайлан. Дээд шатны төсвийн захирагч болон нөөц хөрөнгөөс "
         "хуваарилсан мөнгө орсон тул батлагдсан төсөвтэй нэмж болохгүй.",), summary=short)


def programme_answer(connection: sqlite3.Connection, question: str) -> SqlResult | None:
    """Plan against actual by budget programme (Table 10), or None when the table cannot say anything."""
    held = audited_years(connection, "programme")
    named = [int(year) for year in _YEAR.findall(question)]
    if not held or any(year not in held for year in named):
        return None
    year = named[0] if named else held[-1]
    facts = _facts(connection, year, "programme")
    programmes = {code: rows for code, rows in facts.items() if code.isdigit()}

    def line(code: str) -> str:
        rows = programmes[code]
        return (f"{rows['executed']['item']}: төлөвлөсөн {_readable(rows['approved']['value_100th'])}, гүйцэтгэл "
                f"{_readable(rows['executed']['value_100th'])} ({_percent(rows['rate']['value_100th'])})")

    asked = [code for code, words in _PROGRAMMES.items() if code in programmes
             and re.search(rf"(?<!\w)(?:{words})\s+(?:төсвийн\s+)?хөтөлбөр", question, re.IGNORECASE)]
    near = [code for code, words in _PROGRAMMES.items()
            if code in programmes and re.search(rf"(?<!\w)(?:{words})", question, re.IGNORECASE)]
    if asked:
        short = f"{year} онд төсвийн хөтөлбөрөөр (аудитлагдсан):\n\n" + "\n".join(f"- **{line(code)}**" for code in asked)
    elif _EACH_PROGRAMME.search(question):
        ordered = sorted(programmes, key=lambda code: -programmes[code]["executed"]["value_100th"])
        asked = ordered
        short = (f"{year} онд яамны багцын зардал төсвийн {len(ordered)} хөтөлбөрөөр (аудитлагдсан):\n\n"
                 + "\n".join(f"{i}. {line(code)}" for i, code in enumerate(ordered, 1)))
    elif near:  # "Залуучуудын хөгжлийг дэмжих хөтөлбөр" is not a budget programme of this name
        asked = near[:2]
        short = (f"{NO_INFO}. Ийм нэртэй хөтөлбөрийн зардал тусдаа бүртгэгдээгүй.\n\nОйролцоо нь {year} оны төсвийн "
                 "хөтөлбөрийн ангиллаар (аудитлагдсан), асуусан хөтөлбөрийн дүн биш:\n"
                 + "\n".join(f"- {line(code)}" for code in asked))
    else:
        return None
    details = [short, ""]
    for code in asked:
        details.append(f"**{programmes[code]['executed']['item']}** ({code})")
        details += [f"- {rows['executed']['item'].split(': ', 1)[-1]}: {_format_million(rows['approved']['value_100th'])}"
                    f" → {_format_million(rows['executed']['value_100th'])}"
                    for key, rows in facts.items() if key.startswith(f"{code}/")]
    pages = {rows["executed"]["page"]: rows["executed"] for code, rows in programmes.items() if code in asked}
    return SqlResult("\n".join(details), tuple(_source(row, "хүснэгт 10") for row in pages.values()),
                     ("Хөтөлбөр гэдэг нь төсвийн ангиллын хөтөлбөр. Аль байгууллага, хэнд зарцуулсныг энэ хүснэгт "
                      "заадаггүй.",), summary=short)


def audit_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """"2025 оны аудитаар хөрөнгийн зардлын гүйцэтгэл хэд вэ?", "… нэмэлт санхүүжилт хэд вэ?" """
    if re.search(r"хөтөлбөр", question, re.IGNORECASE):  # never the portfolio's total in place of one programme
        if programme := programme_answer(connection, question):
            return programme
        years = audited_years(connection, "programme")
        note = f"{NO_INFO}: хөтөлбөрөөр задалсан аудитын дүн." + (f" Санд {', '.join(map(str, years))} оных бий." if years else "")
        return SqlResult(note, (), summary=note)
    kind = "additional_financing" if _ADDITIONAL.search(question) else "execution"
    held = audited_years(connection, kind)
    named = list(dict.fromkeys(int(year) for year in _YEAR.findall(question)))
    years = named or held[-1:]
    missing = [year for year in years if year not in held]
    results = [_additional(connection, year) if kind == "additional_financing"
               else _capital(connection, year) if _CAPITAL.search(question) else audited_execution(connection, year)
               for year in years if year in held]
    if missing or not results:
        note = f"{NO_INFO}: " + (f"{', '.join(map(str, missing))} оны " if missing else "") + "нэгтгэсэн аудитын дүн."
        if held:
            note += f" Санд {', '.join(map(str, held))} оных бий."
        results.append(SqlResult(note, (), summary=note))
    return SqlResult("\n\n".join(result.text for result in results),
                     tuple(dict.fromkeys(line for result in results for line in result.source_lines)),
                     tuple(dict.fromkeys(note for result in results for note in result.caveats)),
                     summary="\n\n".join(result.summary for result in results))
