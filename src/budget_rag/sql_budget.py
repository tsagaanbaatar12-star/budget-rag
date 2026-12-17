"""Ministry budgets, budget law versions, investment projects and budget governors."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from .charts import ChartRow, make_chart
from .config import DATA_ROOT
from .verification import RowClaim
from .sql_common import SqlResult, _YEAR, _as_list, _format_million, _format_mnt, _percent, _readable

BUDGET_FILE = DATA_ROOT / "2026_tosviin_tovch.csv"
INVESTMENT_FILE = DATA_ROOT / "investments" / "2026_soyol_horongo_oruulaltiin_tuuv.csv"
MINISTER = "Соёл, спорт, аялал жуулчлал, залуучуудын сайд"  # the ministry's budget governor in the law
# The budget roles are defined in the Budget Law (the owner's glossary rows cite these articles).
BUDGET_LAW_ROLES = "[Төсвийн тухай хууль, 4.1.36–4.1.38 (төсвийн захирагчид)](https://legalinfo.mn/mn/detail/12254)"

# "жил бүр", "оноор", "өмнөх жил", "өссөн үү" ask for several years; "тодотголоор буурсан" compares versions
_MANY_YEARS = re.compile(r"жил\s+бүр|он\s+бүр|оноор|жилээр|жилүүд|онууд|сүүлийн\s+(?:\w+\s+)?(?:жил|он)|"
                         r"өмнөх\s+(?:жил|он)|өнгөрсөн\s+(?:жил|он)|өссөн|буурсан|өсөлт|бууралт", re.IGNORECASE)
# "Яамны 2026 оны төсөв хэд вэ? Өнгөрсөн оноос нэмэгдсэн үү, буурсан уу?" (owner's test question, 2026-12-14): one
# year named and a change asked about -> that year and the one before, as "2025, 2026 оны төсөв" is answered.
_FROM_LAST_YEAR = re.compile(r"өнгөрсөн\s+(?:жил|он)|өмнөх\s+(?:жил|он)|нэмэгдс|өссөн|буурс|өөрчлөгдс", re.IGNORECASE)


def years_compared(question: str) -> set[int]:
    """The years a budget question names; one year and a change word -> that year and the year before."""
    years = {int(found) for found in _YEAR.findall(question)}
    if len(years) == 1 and _FROM_LAST_YEAR.search(question) and not re.search(r"тодотг|анх\s+батал", question, re.I):
        year = years.pop()
        return {year - 1, year}
    return years


# budget_facts measure -> the item of the minister's row in article 6.1 ("" = the total)
_LAW_ITEM = {"нийт зардал": "", "нийт": "", "урсгал зардал": "Урсгал зардал", "хөрөнгө оруулалтын зардал": "Хөрөнгийн зардал"}


def _citations(rows: list[sqlite3.Row], csv_path: Path, *, row_label: str,
               title: str = "") -> tuple[str, ...]:
    """One line per source row. With `title` (a row's own words, e.g. its status and date) the link reads
    as that title and the file row follows as "(CSV мөрүүд: …)", which the short answer leaves out."""
    result: list[str] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        url = str(row["source_url"] or "")
        source_row = str(row[row_label]) if row_label in row.keys() else ""
        key = (url, source_row)
        if key in seen:
            continue
        seen.add(key)
        label = csv_path.relative_to(DATA_ROOT.parent)
        location = f"{label} мөр {source_row}" if source_row else str(label)
        if title and url:
            result.append(f"[{title.format(**dict(row))}]({url}) (CSV мөрүүд: {location})")
            continue
        result.append(f"[{location}]({url})" if url else location)
    return tuple(result)


def ministry_law_by_year(connection: sqlite3.Connection) -> dict[int, dict[str, dict]]:
    """The minister's spending in article 6.1 of each year's budget law: {year: {status: {as_of, url, state,
    items: {"": total, "Урсгал зардал": ..., "Хөрөнгийн зардал": ...}}}}; state = article 7 of that version."""
    result: dict[int, dict[str, dict]] = {}
    for row in connection.execute(
        "SELECT m.rowid AS source_id, m.fiscal_year, m.status, m.as_of, m.item, m.amount_100th_mnt, m.source_url, "
        "t.amount_100th_mnt AS state "
        "FROM national_budget m JOIN national_budget t ON t.fiscal_year = m.fiscal_year AND t.status = m.status "
        "AND t.article = '7' AND t.row_no = 0 "
        "WHERE m.article = '6.1' AND m.governor = ? AND m.level <= 1 ORDER BY m.fiscal_year", (MINISTER,)):
        entry = result.setdefault(int(row["fiscal_year"]), {}).setdefault(row["status"], {
            "as_of": row["as_of"], "url": row["source_url"], "state": row["state"], "items": {}, "source_ids": {}})
        entry["items"][row["item"]] = row["amount_100th_mnt"]
        entry["source_ids"][row["item"]] = row["source_id"]
    return result


# The law names "Соёл, спорт, аялал жуулчлал, залуучуудын сайд" from the 2024 (amended) law on. In 2023 culture
# and sport had budget governors of their own; tourism sat with the environment minister and youth with
# other work, mixed in, so they cannot be taken out. Shown apart, never added into one "ministry" figure.
_CULTURE_AND_SPORT = ("Соёлын сайд", "Монгол Улсын сайд, Олимп, нийтийн биеийн тамир, спортын Үндэсний хорооны дарга")
PREDECESSORS = {2023: _CULTURE_AND_SPORT, 2024: _CULTURE_AND_SPORT}  # 2024: the first-enacted law only
DEFAULT_YEAR = 2026  # the fiscal year a question without a year is about; next year's enacted law is already held


def year_in_force(years: list[int]) -> int | None:
    """The year for a question that names none: the current fiscal year, not next year's law already enacted."""
    begun = [year for year in years if year <= DEFAULT_YEAR]
    return max(begun or years) if years else None


def _predecessor_note(year: int) -> str:
    if year == 2024:
        return ("2024 оны анх баталсан хуульд (2023-11-10) соёл, спорт тус тусдаа төсвийн ерөнхийлөн захирагчтай байсан. "
                "2024-08-30-ны тодотголоор нэг сайдын багц болж, аялал жуулчлал, залуучуудын ажил нэмэгдсэн. Хамрах хүрээ нь "
                "өөр тул хоёр дүнг нэмээгүй, тодотголын дүнтэй шууд харьцуулж болохгүй.")
    return (f"{year} онд Соёл, спорт, аялал жуулчлал, залуучуудын яам одоогийн бүтцээрээ байгаагүй (хуульд 2024 оноос "
            "нэрлэгддэг). Соёл, спорт тус тусдаа төсвийн ерөнхийлөн захирагчтай байсан. Аялал жуулчлал, залуучуудын "
            "асуудал бусад сайдын багцад холилдсон тул салгах боломжгүй. Тиймээс нэг дүн болгон нэмээгүй.")


def _predecessors(connection: sqlite3.Connection, year: int, item: str = "",
                  asked: str | None = None) -> tuple[str, list[sqlite3.Row], int]:
    """(status, the predecessors' rows of article 6.1 for `item`, article 7) of `year`'s law: the version `asked`
    for when it is held, else the law in force."""
    from .budget_law import AMENDED, ORIGINAL

    names = PREDECESSORS.get(year, ())
    statuses = {row[0] for row in connection.execute(
        "SELECT DISTINCT status FROM national_budget WHERE fiscal_year = ?", (year,))}
    if not names or not statuses:
        return "", [], 0
    status = asked if asked in statuses else AMENDED if AMENDED in statuses else ORIGINAL
    rows = connection.execute(
        f"SELECT governor, item, amount_100th_mnt, as_of, source_url FROM national_budget WHERE fiscal_year = ? "
        f"AND status = ? AND article = '6.1' AND item = ? AND governor IN ({','.join('?' for _ in names)}) "
        f"ORDER BY row_no", (year, status, item, *names)).fetchall()
    total = connection.execute("SELECT amount_100th_mnt FROM national_budget WHERE fiscal_year = ? AND status = ? "
                               "AND article = '7'", (year, status)).fetchone()
    return status, rows, int(total[0]) if total else 0


_ASKS_ORIGINAL = re.compile(r"\bанх|эхний\s+батал", re.IGNORECASE)  # "анх баталсан": the first-enacted law


def _version_note(year: int, asked: str, shown: str) -> list[str]:
    """A version asked for but not held is said to be missing, never guessed, and the law in force is shown under
    its own name. Empty when it is there."""
    if asked == shown:
        return []
    if asked.startswith("тодотгосон"):  # e.g. 2027, enacted and never amended
        return [f"{year} оны тодотгосон хууль одоогийн санд алга. Доорх нь {shown.replace('хууль', 'хуулийн')} дүн."]
    return [f"{year} оны {asked.replace('хууль', 'хуулийн')} текст legalinfo.mn дээр нийтлэгдээгүй тул энэ талаарх "
            "мэдээлэл одоогийн санд алга. Доорх нь хүчин төгөлдөр хуулийн дүн."]


def _predecessor_budget(connection: sqlite3.Connection, year: int, item: str, label: str,
                        asked: str) -> SqlResult | None:
    """The ministry's budget asked for a year before it existed (2023): its predecessors, each on its own.
    `asked`: the version of the law the question wants."""
    status, rows, expenditure = _predecessors(connection, year, item, asked)
    if not rows:
        return None
    from .budget_law import AMENDED, ORIGINAL

    note = _version_note(year, asked, status)
    as_of, url = rows[0]["as_of"], rows[0]["source_url"]
    lines = [_predecessor_note(year), f"{year} оны төсвийн тухай хууль ({status}, {as_of}), 6.1-р зүйл — {label}:"]
    items = []
    for row in rows:
        share = f" — улсын төсвийн зарлагын {_percent(row['amount_100th_mnt'], expenditure)}" if item == "" and expenditure else ""
        lines.append(f"- {row['governor']}: {_format_million(row['amount_100th_mnt'])}{share}")
        items.append(f"{row['governor']}: **{_readable(row['amount_100th_mnt'])}**")
    short = [_as_list(f"{year} онд яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан "
                      f"({status}, {as_of}):", items),
             "Аялал жуулчлал, залуучуудын хэсгийг салгах боломжгүй тул нэг дүн болгон нэмээгүй."]
    amended = ministry_law_by_year(connection).get(year, {}).get(AMENDED)
    if status == ORIGINAL and amended and item in amended["items"]:  # 2024: the amendment joined them
        joined = (f"Тодотголоор ({amended['as_of']}) нэг сайдын багц болсон: {{}}. Аялал жуулчлал, залуучуудын ажил "
                  "нэмэгдсэн тул дээрх дүнтэй шууд харьцуулж болохгүй.")
        short.append(joined.format(f"**{_readable(amended['items'][item])}**"))
        lines.append(joined.format(_format_million(amended["items"][item])))
    sources = [f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({as_of}), 6.1, 7-р зүйл]({url})"]
    if status == ORIGINAL and amended and item in amended["items"]:
        sources.append(_law_citation(year, amended, AMENDED))
    return SqlResult("\n".join(note + lines), tuple(sources),
                     ("Хуулийн дүн, нэрлэсэн үнээр — үнийн өсөлтийг (инфляц) тооцоогүй.",), summary="\n".join(note + short))


def _law_citation(year: int, version: dict, status: str) -> str:
    return f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({version['as_of']}), 6.1, 7-р зүйл]({version['url']})"


def _budget_by_year(connection: sqlite3.Connection, item: str, label: str,
                    years: set[int] | None = None, *, show_amount_change: bool = False) -> SqlResult | None:
    """The ministry's budget in every year we have a budget law for: the law in force first, the first-enacted
    figure beside it where the page has it (rule 5), the change between years, the share of the state budget."""
    from .budget_law import AMENDED, ORIGINAL

    laws = {year: versions for year, versions in ministry_law_by_year(connection).items() if not years or year in years}
    if not laws:
        return None
    lines, short, sources, previous, claims = [], [], [], None, []
    separate: list[str] = []  # years whose first-enacted law had culture and sport apart
    figures, before_ministry = [], []  # the chart's rows: (year, status, as_of, url, amount, other, share)
    for year in sorted(PREDECESSORS):  # before the ministry existed: its predecessors, not added together
        status, rows, _ = _predecessors(connection, year, item)
        if rows and (not years or year in years) and year < min(laws):
            before_ministry.append(year)
            short.append(f"- {year}: яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан (нэмээгүй):")
            short += [f"  - {row['governor']}: {_readable(row['amount_100th_mnt'])}" for row in rows]
            lines.append(_as_list(f"{_predecessor_note(year)} Тус тусын төсөв ({status}):", [
                f"{row['governor']}: {_format_million(row['amount_100th_mnt'])}" for row in rows]))
            sources.append(f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({rows[0]['as_of']}), 6.1-р зүйл]"
                           f"({rows[0]['source_url']})")
    for year, versions in sorted(laws.items()):
        status = AMENDED if AMENDED in versions else ORIGINAL
        main = versions[status]
        amount = main["items"].get(item)
        if amount is None:
            continue
        other = versions.get(ORIGINAL) if status == AMENDED else None
        beside = f", анх баталсан хуулиар {_readable(other['items'][item])}" if other and item in other["items"] else ""
        change = ""
        amount_change = ""
        if previous is not None:
            delta = amount - previous
            if previous:
                baseline = "өмнөх оноос" if year - previous_year == 1 else f"{previous_year} оноос"
                change = f", {baseline} {(Decimal(delta) * 100 / previous):+.1f}%"
            if show_amount_change:
                difference = Decimal(abs(delta)) / 100_000_000_000
                amount_change = (f"{previous_year} оноос **{difference:,.4f} тэрбум ₮**-өөр "
                                 f"{'өссөн' if delta > 0 else 'буурсан'}.") if delta else f"{previous_year} оноос өөрчлөгдөөгүй."
        _, apart, _ = _predecessors(connection, year, item, ORIGINAL) if status == AMENDED and not other else ("", [], 0)
        if apart:
            separate.append(str(year))
        share = f" — улсын төсвийн зарлагын {_percent(amount, main['state'])}" if item == "" else ""
        figures.append((year, status, main, amount, other if beside else None, _percent(amount, main["state"]) if item == "" else ""))
        short.append(f"- {year}: **{_readable(amount)}** ({status}, {main['as_of']}{beside}){change}")
        lines.append(f"{year} оны {label}: {_format_million(amount)} ({status}, {main['as_of']}){share}"
                     + (f". Анх баталсан хууль: {_format_million(other['items'][item])}" if beside else "") + ".")
        sources.append(_law_citation(year, main, status))
        claims.append(RowClaim("national_budget", main["source_ids"][item], year, status, "amount_100th_mnt",
                               amount, sources[-1], (lines[-1],), (short[-1],)))
        if beside:
            sources.append(_law_citation(year, other, ORIGINAL))
            other_amount = other["items"][item]
            claims.append(RowClaim("national_budget", other["source_ids"][item], year, ORIGINAL, "amount_100th_mnt",
                                   other_amount, sources[-1], (f"Анх баталсан хууль: {_format_million(other_amount)}",),
                                   (beside,)))
        if apart:
            short.append("  - Анх баталсан хуульд соёл, спорт тусдаа байсан (нэмээгүй): "
                         + ", ".join(_readable(row["amount_100th_mnt"]) for row in apart))
            lines.append(_as_list(_predecessor_note(year), [
                f"{row['governor']}: {_format_million(row['amount_100th_mnt'])}" for row in apart]))
            sources.append(f"[Монгол Улсын {year} оны төсвийн тухай хууль — {ORIGINAL} ({apart[0]['as_of']}), 6.1-р зүйл]"
                           f"({apart[0]['source_url']})")
        if amount_change:
            short.append("  " + amount_change)
            lines.append(amount_change)
        previous, previous_year = amount, year
    if not short:
        return None
    without_original = [str(year) for year, versions in sorted(laws.items())
                        if ORIGINAL not in versions and str(year) not in separate]
    caveats = ["Хуулийн дүн нь сайдын багц (яам болон харьяа байгууллагууд), нэрлэсэн үнээр — үнийн өсөлтийг "
               "(инфляц) тооцоогүй."]
    if without_original:
        caveats.append(f"{', '.join(without_original)} оны анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй "
                       "тул хүчин төгөлдөр (тодотгосон) хуулийн дүнг харууллаа.")
    heading = f"Яамны {label} оноор, төсвийн тухай хуулиар:"
    return SqlResult("\n".join([heading, *lines]), tuple(sources), tuple(caveats),
                     summary="\n".join([heading, *short]), claims=tuple(claims),
                     chart=_law_chart(item, label, figures, without_original, before_ministry, separate))


def _law_chart(item: str, label: str, figures: list, without_original: list[str], before_ministry: list[int],
               separate: list[str]):
    """The ministry's budget by year as a chart: the law in force and, where the page has it, the first-enacted
    law beside it (rule 5: two versions are two series, never one number). A missing version stays empty."""
    from .budget_law import AMENDED, ORIGINAL

    series = [name for name in (ORIGINAL, AMENDED)
              if any(row[1] == name or (name == ORIGINAL and row[4]) for row in figures)]
    rows = []
    for year, status, main, amount, other, share in figures:
        by_status = {status: amount}
        if other:
            by_status[ORIGINAL] = other["items"][item]
        dates = " · ".join(f"{name.capitalize()}: {(other if name == ORIGINAL and other and status != ORIGINAL else main)['as_of']}"
                           for name in series if name in by_status)
        cells = (dates, share) if item == "" else (dates,)
        rows.append(ChartRow(str(year), tuple(by_status.get(name) for name in series), cells, main["url"] or ""))
    notes = ["Хуулийн дүн нь сайдын багц (яам болон харьяа байгууллагууд). Нэрлэсэн үнээр, инфляцыг тооцоогүй."]
    if without_original:
        notes.append(f"{', '.join(without_original)} оны анх баталсан хуулийн текст нийтлэгдээгүй тул тэр жилүүдэд "
                     "зөвхөн хүчин төгөлдөр хуулийн дүн харагдана. Байхгүй дүнг тэгээр нөхөөгүй.")
    if separate:
        notes.append(f"{', '.join(separate)} оны анх баталсан хуульд соёл, спорт тусдаа захирагчтай байсан тул тэр дүнг "
                     "графикт оруулаагүй.")
    if before_ministry:
        notes.append(f"{', '.join(map(str, before_ministry))} онд яам одоогийн бүтцээрээ байгаагүй (соёл, спорт тусдаа "
                     "захирагчтай байсан) тул харьцуулалтад оруулаагүй.")
    return make_chart(
        "columns", f"Яамны {label} оноор", "Он", [name.capitalize() for name in series], rows,
        columns=("Хуулийн огноо", "Улсын зарлагад эзлэх хувь") if item == "" else ("Хуулийн огноо",),
        subtitle="Төсвийн тухай хууль, 6.1-р зүйл · сайдын багц", notes=tuple(notes),
        source="Монгол Улсын төсвийн тухай хууль")


def _budget_from_law(connection: sqlite3.Connection, year: int, status: str, item: str, label: str) -> SqlResult | None:
    """A year that budget_facts lacks (2024, 2025): the minister's row of that year's budget law."""
    from .budget_law import AMENDED, ORIGINAL

    versions = ministry_law_by_year(connection).get(year)
    if not versions:
        return None
    caveats = ["Энэ дүн Төсвийн ерөнхийлөн захирагчийн нэгтгэсэн багц бөгөөд зөвхөн яамны төв аппаратаар хязгаарлагдахгүй."]
    asked = status
    if asked == ORIGINAL and ORIGINAL not in versions and _predecessors(connection, year, item, ORIGINAL)[1]:
        return _predecessor_budget(connection, year, item, label, ORIGINAL)  # 2024: enacted with two governors
    if status not in versions:
        status = AMENDED if AMENDED in versions else ORIGINAL
    note = _version_note(year, asked, status)
    main = versions[status]
    if item not in main["items"]:
        return None
    amount = main["items"][item]
    other_status = ORIGINAL if status == AMENDED else AMENDED
    other = versions.get(other_status)
    text = list(note)
    text.append(f"{MINISTER} — {status} / {label}: {_format_million(amount)} (эх сурвалжийн огноо: {main['as_of']})"
                + (f", улсын төсвийн зарлагын {_percent(amount, main['state'])}" if item == "" else "") + ".")
    short = list(note)
    short.append(f"{year} оны {label}: **{_readable(amount)}** ({status}, {main['as_of']}).")
    sources = [_law_citation(year, main, status)]
    claims = [RowClaim("national_budget", main["source_ids"][item], year, status, "amount_100th_mnt", amount,
                       sources[0], (text[-1],), (short[-1],))]
    if other and item in other["items"]:
        other_amount = other["items"][item]
        text.append(f"Харьцуулбал {other_status} ({other['as_of']}): {_format_million(other_amount)}.")
        sources.append(_law_citation(year, other, other_status))
        claims.append(RowClaim("national_budget", other["source_ids"][item], year, other_status, "amount_100th_mnt",
                               other_amount, sources[-1], (text[-1],)))
    short.append("Яам болон харьяа байгууллагуудын төсөв нийлээд (сайдын багц).")
    return SqlResult("\n".join(text), tuple(sources), tuple(caveats), summary="\n".join(short), claims=tuple(claims))


def is_budget_version_comparison(question: str) -> bool:
    return bool(
        len(set(_YEAR.findall(question))) == 1
        and re.search(r"\bанх\b.{0,85}батал|анхны\s+(?:(?:баталсан|батлагдсан)\s+)?төсөв|төсөв.{0,30}анх\b", question, re.I)
        and re.search(r"тодотго", question, re.I)
        and not re.search(r"тодотголын\s+төсөл|өргөн\s+мэдүүл|хавсралт", question, re.I)
    )


def _compare_enacted_versions(connection: sqlite3.Connection, year: int, item: str, label: str) -> SqlResult:
    from .budget_law import AMENDED, ORIGINAL

    law = ministry_law_by_year(connection).get(year, {})
    if ORIGINAL not in law and _predecessors(connection, year, item, ORIGINAL)[1]:
        return _compare_predecessors(connection, year, item, label)
    lines, short, sources, amounts, claims = [], [], [], [], []
    head = f"{year} оны сайдын багцын {label}"
    for status in (ORIGINAL, AMENDED):
        version = law.get(status)
        amount = version["items"].get(item) if version else None
        if amount is None:
            lines.append(f"- {status.capitalize()}: Энэ талаарх мэдээлэл одоогийн санд алга")
            short.append(lines[-1])
        else:
            amounts.append(amount)
            lines.append(f"- {status.capitalize()} ({version['as_of']}): **{_format_mnt(amount)}**.")
            short.append(f"- {status.capitalize()} ({version['as_of']}): **{_readable(amount)}**.")
            sources.append(_law_citation(year, version, status))
            claims.append(RowClaim("national_budget", version["source_ids"][item], year, status, "amount_100th_mnt",
                                   amount, sources[-1], (head, lines[-1]), (head, short[-1])))
    if not amounts:
        return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())
    if len(amounts) == 2:
        change = amounts[1] - amounts[0]
        lines.append(f"Тодотголоор **{_format_mnt(abs(change))}өөр {'өссөн' if change > 0 else 'буурсан'}**."
                     if change else "Тодотголоор дүн хэвээр үлдсэн.")
        short.append(f"Тодотголоор **{_readable(abs(change))}өөр {'өссөн' if change > 0 else 'буурсан'}**."
                     if change else "Тодотголоор дүн хэвээр үлдсэн.")
    return SqlResult("\n\n".join([head, "\n".join(lines)]), tuple(sources),
                     summary="\n\n".join([head, "\n".join(short)]), claims=tuple(claims))


def _compare_predecessors(connection: sqlite3.Connection, year: int, item: str, label: str) -> SqlResult:
    """The two versions of a year whose first-enacted law had culture and sport apart. In 2023 each governor is
    compared with itself; in 2024 the amendment changed the scope, so no difference is computed."""
    from .budget_law import AMENDED, ORIGINAL

    status, amended, _ = _predecessors(connection, year, item, AMENDED)
    if status != AMENDED or not amended:
        return _predecessor_budget(connection, year, item, label, ORIGINAL)
    _, original, _ = _predecessors(connection, year, item, ORIGINAL)
    later = {row["governor"]: row for row in amended}
    items = []
    for row in original:
        new = later.get(row["governor"])
        change = new["amount_100th_mnt"] - row["amount_100th_mnt"] if new else None
        items.append(f"{row['governor']}: **{_readable(row['amount_100th_mnt'])}** → " + (
            f"**{_readable(new['amount_100th_mnt'])}**" + (
                f" ({_readable(abs(change))}өөр {'өссөн' if change > 0 else 'буурсан'})" if change else " (хэвээр)")
            if new else "тодотголд алга"))
    sources = tuple(f"[Монгол Улсын {year} оны төсвийн тухай хууль — {name} ({rows[0]['as_of']}), 6.1-р зүйл]"
                    f"({rows[0]['source_url']})" for name, rows in ((ORIGINAL, original), (AMENDED, amended)))
    head = (f"{year} оны {label}, анх баталсан хууль ({original[0]['as_of']}) → тодотгосон хууль "
            f"({amended[0]['as_of']}). Соёл, спорт тусдаа багцтай байсан:")
    text = _as_list(head, items) + f"\n{_predecessor_note(year)}"
    return SqlResult(text, sources, summary=_as_list(head, items))


# "«Тодотгосон төсөв» гэж юу вэ, анх баталсан төсвөөс юугаараа ялгаатай вэ?" (owner's test question, 2026-12-14):
# the glossary defines it; the ministry's two enacted figures of the newest year with both show the difference.
_VERSION_DIFFERENCE = re.compile(r"ялгаа|юугаараа|харьцуул|зөрүү|өөрчлөгд", re.IGNORECASE)


def version_difference(connection: sqlite3.Connection, question: str) -> SqlResult | None:
    """The ministry's first-enacted and amended totals, when a definition question asks how the two differ."""
    from .budget_law import AMENDED, ORIGINAL

    if not (re.search(r"тодотг", question, re.I) and re.search(r"\bанх", question, re.I)
            and _VERSION_DIFFERENCE.search(question)):
        return None
    law = ministry_law_by_year(connection)
    both = [year for year, versions in law.items() if {ORIGINAL, AMENDED} <= set(versions)]
    named = [int(found) for found in _YEAR.findall(question)]
    year = named[0] if named else (max(both) if both else None)
    if year is None:
        return None
    result = _compare_enacted_versions(connection, year, "", "нийт зардал")
    if not result.summary:
        return None
    return replace(result, summary="Жишээ нь, яамны багцын төсөв:\n\n" + result.summary)


def asks_budget_breakdown(question: str) -> bool:
    return bool(
        re.search(r"урсгал|өдөр\s+тутмын\s+(?:үйл\s+ажиллагаа|зардал)", question, re.I)
        and re.search(r"хөрөнгийн\s+зардал|хөрөнгө\s+оруулалт", question, re.I)
        and re.search(r"тус\s+бүр|задаргаа|нийт\s+(?:хэд|зардал|төсөв)", question, re.I)
    )


def _budget_answer(connection: sqlite3.Connection, question: str, *, fiscal_year: int | None = None,
                   version: str | None = None, measure: str | None = None) -> SqlResult:
    year_match = _YEAR.search(question)
    year = fiscal_year or (int(year_match.group(1)) if year_match else 2026)
    status_filter = "тодотгосон хууль"
    if version is not None:
        status_filter = version
    elif _ASKS_ORIGINAL.search(question):
        status_filter = "анх баталсан хууль"
    elif re.search(r"өргөн\s+мэдүүл|тодотголын\s+төсөл", question, re.I):
        status_filter = "тодотголын төсөл"  # the amendment bill as submitted, not the enacted law
    elif re.search(r"хязгаар", question, re.I):
        status_filter = "төсвийн хязгаар"
    elif re.search(r"хавсралт|хэлэлцүүлэг", question, re.I):
        status_filter = "тодотголын хөрөнгө оруулалтын хавсралт"

    from .budget_law import AMENDED, ORIGINAL

    if status_filter == AMENDED and not re.search(r"тодотг", question, re.I) and version is None:
        held = ministry_law_by_year(connection).get(year, {})
        if ORIGINAL in held and AMENDED not in held:  # 2027: enacted, not amended
            status_filter = ORIGINAL

    if measure is not None:
        measures = ["нийт зардал", "нийт"] if measure == "нийт зардал" else [measure]
    elif re.search(r"урсгал", question, re.I):
        measures = ["урсгал зардал"]
    elif re.search(r"хөрөнгө\s+оруулалт|хөрөнгийн\s+зард(?:ал|л)", question, re.I):
        measures = ["хөрөнгө оруулалтын зардал"]
        if status_filter == "тодотголын хөрөнгө оруулалтын хавсралт":
            measures = ["2026 оны санхүүжилт", "төслүүдийн олон жилийн нийт өртөг"]
    else:
        measures = ["нийт зардал", "нийт"]

    if status_filter in (AMENDED, ORIGINAL) and asks_budget_breakdown(question) and len(years_compared(question)) <= 1 \
            and not is_budget_version_comparison(question):
        law = ministry_law_by_year(connection).get(year, {}).get(status_filter)
        if law:
            asked = (("", "Нийт төсөв"), ("Урсгал зардал", "Урсгал зардал"),
                     ("Хөрөнгийн зардал", "Хөрөнгийн зардал"))
            lines = [f"**{year} оны яам болон харьяа байгууллагуудын төсөв** ({status_filter})", ""]
            source = _law_citation(year, law, status_filter)
            claims = []
            for key, name in asked:
                amount = law["items"].get(key)
                value = _format_million(amount) if amount is not None else "Энэ талаарх мэдээлэл одоогийн санд алга"
                lines.append(f"- {name} — **{value}**.")
                if amount is not None:
                    claims.append(RowClaim("national_budget", law["source_ids"][key], year, status_filter,
                                           "amount_100th_mnt", amount, source, (lines[0], lines[-1])))
            return SqlResult("\n".join(lines), (source,), claims=tuple(claims))
        return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())

    label, item = measures[0], _LAW_ITEM.get(measures[0])
    if item is not None and is_budget_version_comparison(question):
        return _compare_enacted_versions(connection, year, item, label)
    years_named = years_compared(question)
    many_years = len(years_named) >= 2 or (not years_named and _MANY_YEARS.search(question)
                                           and not re.search(r"тодотг|анх\s+батал", question, re.I))
    if item is not None and status_filter in (AMENDED, ORIGINAL) and many_years:
        by_year = _budget_by_year(connection, item, label, years_named,
                                  show_amount_change=bool(re.search(r"хэд(?:эн)?\s+(?:тэрбум|сая|төгрөг)\w*"
                                                                    r"|мөнгөн\s+дүн\w*\s+зөрүү", question, re.I)))
        if by_year:
            return by_year

    placeholders = ",".join("?" for _ in measures)
    rows = connection.execute(
        f"SELECT rowid AS source_id, source_row, status, agency, fiscal_year, measure, amount_100th_mnt, "
        f"source_url, as_of, note "
        f"FROM budget_facts WHERE fiscal_year = ? AND status = ? AND measure IN ({placeholders}) ORDER BY source_row",
        [year, status_filter, *measures],
    ).fetchall()
    if not rows:
        from_law = (_budget_from_law(connection, year, status_filter, item, label)
                    if item is not None and status_filter in (AMENDED, ORIGINAL) else None)
        if from_law:
            return from_law
        before = (_predecessor_budget(connection, year, item, label, status_filter)
                  if item is not None and status_filter in (AMENDED, ORIGINAL) else None)
        if before:
            return before
        law_years = [row[0] for row in connection.execute("SELECT DISTINCT fiscal_year FROM national_budget ORDER BY 1")]
        known = f" Санд {', '.join(map(str, law_years))} оны төсвийн хууль бий." if law_years else ""
        return SqlResult(f"{year} оны тохирох төсвийн мөр одоогийн санд алга.{known}",
                         (str(BUDGET_FILE.relative_to(DATA_ROOT.parent)),))
    lines, short = [], []
    for row in rows:
        lines.append(
            f"{row['agency']} — {row['status']} / {row['measure']}: {_format_million(row['amount_100th_mnt'])} "
            f"(эх сурвалжийн огноо: {row['as_of']})."
        )
        short.append(f"{year} оны {row['measure']}: **{_readable(row['amount_100th_mnt'])}** "
                     f"({row['status']}, {row['as_of']}).")
    if status_filter != "тодотголын хөрөнгө оруулалтын хавсралт":
        short.append("Яам болон харьяа байгууллагуудын төсөв нийлээд (сайдын багц).")
    caveats: list[str] = []
    if status_filter == "тодотголын хөрөнгө оруулалтын хавсралт":
        caveats.append("Энэ хавсралт 2026-10-06-ны хэлэлцүүлгийн хувилбар. Яамны багцын 2026 оны санхүүжилт нь "
                       "2026-10-16-нд баталсан тодотгосон хуулийн хөрөнгийн зардалтай таарна.")
    else:
        caveats.append("Энэ дүн Төсвийн ерөнхийлөн захирагчийн нэгтгэсэн багц бөгөөд зөвхөн яамны төв аппаратаар хязгаарлагдахгүй.")
    if status_filter == "тодотгосон хууль":  # until 2026-12-10 our data called the bill's figures the law's
        bill = connection.execute(
            f"SELECT measure, amount_100th_mnt, as_of FROM budget_facts WHERE fiscal_year = ? AND status = ? "
            f"AND measure IN ({placeholders}) ORDER BY source_row", [year, "тодотголын төсөл", *measures],
        ).fetchall()
        if bill:
            caveats.append(
                f"Харьцуулбал: {bill[0]['as_of']}-нд УИХ-д өргөн мэдүүлсэн тодотголын төсөлд "
                + ", ".join(f"{row['measure']} {_format_million(row['amount_100th_mnt'])}" for row in bill)
                + " байсан. Энэ нь батлагдсан хууль биш. Дээрх дүн хүчин төгөлдөр хуулийнх.")
    if status_filter == "төсвийн хязгаар":
        caveats.append("Төсвийн хязгаар нь батлагдсан төсвийн гүйцэтгэл эсвэл батлагдсан төсвийн дүн биш.")
    claims = []
    sources = []
    for row, detail, headline in zip(rows, lines, short):
        source, = _citations([row], BUDGET_FILE, row_label="source_row",
                             title="{fiscal_year} оны төсвийн баримт — {status}, {as_of}")
        sources.append(source)
        claims.append(RowClaim("budget_facts", row["source_id"], year, status_filter, "amount_100th_mnt",
                               row["amount_100th_mnt"], source, (detail,), (headline,)))
    return SqlResult("\n".join(lines), tuple(dict.fromkeys(sources)), tuple(caveats),
                     summary="\n".join(short), claims=tuple(claims))


def _investment_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    project_id = re.search(r"УТ\s*\d{10}", question, re.I)
    params: list[object] = []
    where = "record_type = 'project' AND fiscal_year = 2026 AND source_page IS NULL"
    if project_id:
        where += " AND project_id = ?"
        params.append(re.sub(r"\s+", "", project_id.group(0)).upper())
    elif re.search(r"Сүхбаатар|Онгон|Баруун.?Урт", question, re.I):
        where += " AND (province_or_city LIKE ? OR soum_or_district LIKE ? OR project_name LIKE ?)"
        term = next(
            term
            for term, pattern in (("Сүхбаатар", "Сүхбаатар"), ("Онгон", "Онгон"), ("Баруун-Урт", r"Баруун.?Урт"))
            if re.search(pattern, question, re.I)
        )
        params.extend([f"%{term}%"] * 3)
    elif re.search(r"жагсаалт|ямар\s+төсл|аль\s+төсл", question, re.I):
        pass
    else:
        # A request for an authorized capital appropriation belongs to the enacted budget table.
        return _budget_answer(connection, question)

    if set(_YEAR.findall(question)) - {"2026"}:
        return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())
    rows = connection.execute(
        f"SELECT csv_row, record_type, sector, project_id, project_name, province_or_city, soum_or_district, "
        f"total_cost_100th_mnt, annual_funding_100th_mnt, source_url, source_status FROM investments WHERE {where} ORDER BY csv_row",
        params,
    ).fetchall()
    if not rows:
        return SqlResult("Тохирох төслийн мөр одоогийн санд алга.", (str(INVESTMENT_FILE.relative_to(DATA_ROOT.parent)),))
    lines = [
        f"{row['project_id']} — {row['project_name']} ({row['province_or_city']} {row['soum_or_district']}): "
        f"2026 оны санхүүжилт {_format_million(row['annual_funding_100th_mnt'] or 0)}, "
        f"олон жилийн нийт өртөг {_format_million(row['total_cost_100th_mnt'] or 0)}."
        for row in rows
    ]
    if re.search(r"нийт|нийлбэр|хэдэн төгрөг|sum|total", question, re.I):
        total_funding = sum(int(row["annual_funding_100th_mnt"] or 0) for row in rows)
        total_cost = sum(int(row["total_cost_100th_mnt"] or 0) for row in rows)
        lines = [
            f"Одоогийн жишээ төслийн CSV-д таарсан {len(rows)} төслийн мөрийн санхүүжилтийн нийлбэр "
            f"{_format_million(total_funding)}, олон жилийн нийт өртгийн нийлбэр {_format_million(total_cost)}."
        ]
    return SqlResult(
        "\n".join(lines),
        _citations(rows, INVESTMENT_FILE, row_label="csv_row"),
        ("Энэ CSV нь хавсралтаас уншсан жишээ төслүүдийг агуулдаг. Бүрэн төслийн жагсаалт биш.",),
    )


def _format_billion(value_100th_mnt: int) -> str:
    amount = Decimal(value_100th_mnt) / 100_000_000_000
    return f"{amount:,.1f} тэрбум төгрөг"


def _governor_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Who manages the ministry's budget by law: the minister as budget governor (ТЕЗ) with the amount
    the state budget law gives the minister (article 6.1), and the heads of the organizations as direct
    managers (ТШЗ). The law in force first, the first-enacted law beside it (CLAUDE.md rule 5)."""
    from .budget_law import AMENDED, ORIGINAL

    rows = connection.execute(
        "SELECT fiscal_year, status, as_of, amount_100th_mnt, source_url FROM national_budget "
        "WHERE article = '6.1' AND governor = ? AND item = '' AND level = 0", (MINISTER,)).fetchall()
    years = sorted({int(row["fiscal_year"]) for row in rows})
    asked = _YEAR.search(question)
    year = int(asked.group(1)) if asked else year_in_force(years)
    text = [f"Хуулиар яамны төсвийг **{MINISTER}** захиран зарцуулна. Сайд нь салбарынхаа **төсвийн ерөнхийлөн "
            "захирагч** (ТЕЗ): төсвийг төлөвлөж, харьяа байгууллагуудад хуваарилж, зарцуулалтад хяналт тавьж, "
            "гүйцэтгэлийг тайлагнана."]
    sources = [BUDGET_LAW_ROLES]
    by_status = {row["status"]: row for row in rows if int(row["fiscal_year"]) == year}
    main = by_status.get(AMENDED) or by_status.get(ORIGINAL)
    if main:
        line = f"{year} онд сайдад {_format_billion(main['amount_100th_mnt'])} батлагдсан ({main['status']}, {main['as_of']}"
        if main["status"] == AMENDED and ORIGINAL in by_status:
            line += f", анх баталсан хуулиар {_format_billion(by_status[ORIGINAL]['amount_100th_mnt'])}"
        text.append(line + ").")
        sources.append(f"[Монгол Улсын {year} оны төсвийн тухай хууль, 6.1-р зүйл]({main['source_url']})")
    elif year is not None:
        text.append(f"{year} оны төсвийн хуулийн мэдээлэл одоогийн санд алга.")
    text.append("Харьяа байгууллага бүрийн дарга (жишээ нь музей, театр, спортын газрын дарга) сайдаас хуваарилсан "
                "өөрийн байгууллагын төсвийг **төсвийн шууд захирагч** (ТШЗ) болж захиран зарцуулж, тайлагнана. "
                "Сайд болон шууд захирагчийн хооронд **төсвийн төвлөрүүлэн захирагч** (ТТЗ) байж болно — жишээ нь "
                "зарим агентлагийн дарга.")
    return SqlResult("\n\n".join(text), tuple(sources))
