"""Salary spending of the ministry and its organizations, from Shilendans form 1590 (owner, 2026-12-12:
"Yam maani ajilchidiinhaa tsalind heden tugrug zartsuuldag we" got the ministry's whole budget).

Payments (form 1116) leave salaries out by law, so they can never answer this. Form 1590 has, per treasury
account, the organization's own line "Цалин хөлс болон нэмэгдэл урамшил" and its parts (basic pay, additions,
transport and meals, bonuses, contract work). Only organizations' totals exist: no person's or position's
salary and no number of employees, so those questions get "санд алга", never a guess.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal

from .charts import ChartRow, make_chart
from .recipients import find_mention, loose_key
from .routing import _NATIONAL, is_individual_salary_question, mentions_ministry
from .shilendans import MINISTRY_ID
from .sql_common import (
    SqlResult, _HIGHEST, _LOWEST, _PORTFOLIO, _YEAR, _format_million, _readable, join_organizations,
    organizations_asked,
)
from .sql_execution import EXECUTION_SOURCE, _execution_source

NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"
WHAT_COUNTS = ("Үүнд үндсэн цалин, нэмэгдэл, унаа хоолны хөнгөлөлт, урамшуулал орсон. Ажил олгогчийн төлдөг нийгмийн "
               "даатгалын шимтгэл ороогүй.")
NO_PERSON = "ℹ Энэ нь байгууллагын нийт дүн. Ажилтны тоо, нэг хүний цалин санд байхгүй."
ROUNDING = 100_000_000  # 1 million MNT in hundredths
LISTED = 5

# The organization's own salary line: "Цалин хөлс болон нэмэгдэл урамшил" (spelled in a dozen ways, also with
# "є"). Its parts start with other words ("Үндсэн цалин", "Нэмэгдэл") and have codes 210101..210105.
_GROUP = re.compile(r"^\s*цалин", re.IGNORECASE)
_PART = re.compile(r"2101\d\d$")
_CAPITALS = re.compile(r"\s*[А-ЯЁӨҮ]{3,}(?!\w)")  # "НИЙТ ЗАРЛАГА ба ЦЭВЭР ЗЭЭЛИЙН ДҮН": a total with a part's code
_TREASURY_ACCOUNT = re.compile(r"\d{9,}$")  # some reports put a row number or a code in the account column

# "Яамны харьяа", "салбарын байгууллагууд", "бүх байгууллага", "хамгийн их": all organizations
# "Спортын салбарын байгууллагууд ажилчдынхаа цалинд жилд хэдэн төгрөг зарцуулдаг вэ?" (owner's test question,
# 2026-12-14) got all 81 organizations, culture ones on top. organizations.sector: Shilendans' budget types (31 = the
# ministry + culture, 16391 = sport); the ministry's central office covers every sector and is left out of either.
_SECTOR = re.compile(r"(спорт|соёл)\w*\s+(?:\S+\s+)?(?:салбар|байгууллаг)", re.IGNORECASE)
_ALL = re.compile(r"харьяа|салбар|багц|байгууллагууд|бүх\s+байгууллага|нийлээд|хамгийн|эрэмб", re.IGNORECASE)
# An organization is named; when the portfolio has none of that name, the total of all must not be given for it.
_SOME_ORG = re.compile(r"музей|театр|чуулга|цирк|филармони|галерей|хүрээлэн|сургууль|холбоо|номын\s+сан|хороо"
                       r"|(?<!\w)газ(?:ар|р)|(?<!\w)төв(?!\s+аппарат)", re.IGNORECASE)
_OTHER_MINISTRY = re.compile(
    r"(?:сангийн|боловсрол\w*|эрүүл\s+мэнд\w*|хууль\s+зүй\w*|хэргийн|батлан\s+хамгаал\w*|гадаад\s+харилцаа\w*|хөдөлмөр\w*"
    r"|хамгаал\w*|тээвр\w*|эрчим\s+хүч\w*|аж\s+ахуй\w*|үйлдвэр\w*|баялг\w*|байгаль\s+орч\w*|өөрчлөлт\w*|барилг\w*"
    r"|орон\s+сууц\w*|цахим\w*|холбоо\w*|эдийн\s+засаг\w*|хөгжл\w*)\s+яам", re.IGNORECASE)


@dataclass
class OrgSalary:
    """One organization's year: the approved yearly salary budget and what was spent of it."""
    org_id: int
    name: str
    year: int
    report_month: str  # the newest report of the year; amounts are cumulative to this month
    source_url: str
    approved: int = 0
    executed: int = 0
    found: bool = False  # the report has a salary line
    parts_differ: bool = False  # the parts do not add up to the organization's own line (the line is used)
    unusable: bool = False  # a negative amount: the report's columns are shifted, nothing is computed


def _account_salary(lines: list[sqlite3.Row]) -> tuple[int, int, bool] | None:
    """(approved, spent, parts differ) of one treasury account, or None without a salary line."""
    # Some reports list the whole account two or three times: the same line with the same amounts counts once.
    # (The ministry's own two programme blocks have different amounts, so both stay.)
    groups = {(row["econ_name"].strip(), int(row["approved"]), int(row["executed"]))
              for row in lines if _GROUP.match(row["econ_name"] or "")}
    parts = {(row["econ_code"], row["econ_name"], int(row["approved"]), int(row["executed"])) for row in lines
             if row["is_detail"] and _PART.search(row["econ_code"] or "") and not _GROUP.match(row["econ_name"] or "")
             and not _CAPITALS.match(row["econ_name"] or "")}
    parts_spent = sum(part[3] for part in parts)
    if not groups:  # no line of its own: the parts are all there is
        return (sum(part[2] for part in parts), parts_spent, False) if parts else None
    spent = sum(group[2] for group in groups)
    differ = bool(parts) and abs(spent - parts_spent) > ROUNDING
    return sum(group[1] for group in groups), spent, differ


def salary_by_org(connection: sqlite3.Connection, year: int) -> list[OrgSalary]:
    """Every organization with a form 1590 report in `year` (its newest one), all its treasury accounts."""
    orgs: dict[int, OrgSalary] = {}
    accounts: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for row in connection.execute(
        "SELECT e.org_id, o.org_name, e.report_month, e.account, e.econ_code, e.econ_name, e.is_detail, "
        "e.approved_year_100th_mnt AS approved, e.executed_100th_mnt AS executed, e.source_url "
        "FROM budget_execution e LEFT JOIN organizations o ON o.org_id = e.org_id "
        "WHERE e.year = ? ORDER BY e.org_id, e.line_no", (year,)):
        org = int(row["org_id"])
        orgs.setdefault(org, OrgSalary(org, row["org_name"] or str(org), year, row["report_month"], row["source_url"]))
        account = row["account"] if _TREASURY_ACCOUNT.search(row["account"] or "") else ""
        accounts.setdefault((org, account), []).append(row)
    for (org, _), lines in accounts.items():
        salary = _account_salary(lines)
        if salary is None:
            continue
        approved, executed, differ = salary
        item = orgs[org]
        item.found = True
        if approved < 0 or executed < 0:
            item.unusable = True
            continue
        item.approved += approved
        item.executed += executed
        item.parts_differ = item.parts_differ or differ
    for item in orgs.values():
        if item.unusable:
            item.approved = item.executed = 0
    return list(orgs.values())


def _usable(item: OrgSalary) -> bool:
    return item.found and not item.unusable and item.executed > 0


def _reported_zero(item: OrgSalary) -> bool:
    """An approved salary budget, but nothing reported as spent: said as it is, never read as "no salaries"."""
    return item.found and not item.unusable and item.executed == 0 and item.approved > 0


def _share(item: OrgSalary) -> str:
    return f"{Decimal(item.executed) * 100 / Decimal(item.approved):.1f}%" if item.approved > 0 else ""


def _period(year: int, month: str) -> str:
    return f"{year} онд" if month.endswith("-12") else f"{year} оны эхний {int(month[5:])} сард"


def _named_org(connection: sqlite3.Connection, question: str) -> int | None:
    """The portfolio organization the question names ("яам" = the ministry itself), whatever its case ending:
    salaries have no receiver, so "музейд" and "музейн" ask the same."""
    keys = {loose_key(row[1]): str(row[0]) for row in connection.execute("SELECT org_id, org_name FROM organizations")}
    keys["яам"] = str(MINISTRY_ID)
    found = find_mention(question, keys)
    return int(found.name) if found else None


def _no_info(reason: str) -> SqlResult:
    return SqlResult(f"{NO_INFO}. {reason}", (EXECUTION_SOURCE,))


def salary_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """The ministry's own staff (with all organizations beside it), one named organization, or all of them."""
    if is_individual_salary_question(question):
        return _no_info("Нэг хүний, албан тушаалын болон дундаж цалин санд байхгүй. Шилэн дансны тайланд зөвхөн "
                        "байгууллагын нийт цалингийн зардал бий.")
    if _OTHER_MINISTRY.search(question) or (_NATIONAL.search(question) and not mentions_ministry(question)):
        return _no_info("Санд зөвхөн Соёл, спорт, аялал жуулчлал, залуучуудын яам, түүний харьяа байгууллагуудын "
                        "цалингийн зардал бий.")
    years = {year: salary_by_org(connection, year) for (year,) in connection.execute(
        "SELECT DISTINCT year FROM budget_execution ORDER BY year").fetchall()}
    asked = {int(named) for named in _YEAR.findall(question)}
    year = asked.pop() if len(asked) == 1 else None  # none or several: every year is listed
    if not years or (year is not None and year not in years):
        held = f" Санд {', '.join(map(str, years))} оных бий." if years else ""
        return _no_info(f"{f'{year} оны төсвийн' if year else 'Төсвийн'} гүйцэтгэлийн тайлан санд байхгүй.{held}")

    named = organizations_asked(connection, question)
    if len(named) > 1:
        return join_organizations([(name, _one_organization(years, year, org, connection)) for org, name in named])
    org = _named_org(connection, question)
    everyone = _PORTFOLIO.search(question) or (_ALL.search(question) and org in (None, MINISTRY_ID))
    if not everyone and org is None:
        if _SOME_ORG.search(question):
            return _no_info("Асуултад нэрлэсэн байгууллагыг яамны харьяа байгууллагуудаас таньсангүй. Бүтэн нэрээр нь "
                            "асууна уу.")
        org = MINISTRY_ID  # "Цалинд хэдэн төгрөг зарцуулдаг вэ?": the assistant is the ministry's
    # "Соёлын байгууллагууд" also reads as the ministry's name ("Соёл, спорт, …"): the sector wins unless "яам" is said.
    sector = _SECTOR.search(question) if org is None or (org == MINISTRY_ID and not re.search(r"\bяам", question, re.I)) else None
    if sector and re.search(r"спорт", question, re.I) and re.search(r"соёл", question, re.I):
        return _compare_sectors(connection, years, year)  # "Спорт, соёлын салбарын аль нь …?"
    if sector:
        name = "Спорт" if sector[1].casefold().startswith("спорт") else "Соёл"
        members = {row[0] for row in connection.execute(
            "SELECT org_id FROM organizations WHERE sector = ? AND org_group != 'Яам'", (name,))}
        if members:
            part = {y: [item for item in items if item.org_id in members] for y, items in years.items()}
            return _all_organizations(part, year, question, sector=name.lower() + "ын салбарын", whole=years)
    if everyone:
        return _all_organizations(years, year, question)
    return _one_organization(years, year, org, connection)


def _compare_sectors(connection: sqlite3.Connection, years: dict[int, list[OrgSalary]], year: int | None) -> SqlResult:
    """Culture and sport side by side (owner's test question, 2026-12-14, got culture only)."""
    if year is None:
        full = [y for y, items in years.items() if any(i.report_month.endswith("-12") and _usable(i) for i in items)]
        year = max(full) if full else max(years)
    totals, every, details = [], [], []
    for name in ("Соёл", "Спорт"):
        members = {row[0] for row in connection.execute(
            "SELECT org_id FROM organizations WHERE sector = ? AND org_group != 'Яам'", (name,))}
        part = [item for item in years[year] if item.org_id in members]
        used = [item for item in part if _usable(item)]
        every += part
        totals.append((name, len(used), sum(item.executed for item in used)))
        details.append(f"{name}ын салбар, {len(used)} байгууллага: зарцуулсан "
                       f"{_format_million(sum(item.executed for item in used))}")
    if not all(total for _, _, total in totals):
        return _no_info(f"{year} оны тайлангуудад аль нэг салбарын цалингийн дүн алга.")
    last = max(item.report_month for item in every if _usable(item))
    (big, big_n, big_total), (small, small_n, small_total) = sorted(totals, key=lambda item: -item[2])
    ratio = Decimal(big_total) / Decimal(small_total)
    short = [f"{_period(year, last)} ажилчдынхаа цалинд:"]
    short += [f"- {name.lower()}ын салбарын {n} байгууллага: **{_readable(total)}**" for name, n, total in totals]
    short += ["", f"{big}ын салбарынх {ratio:.1f} дахин их. {big}ын салбарт {big_n}, {small.lower()}ын салбарт "
              f"{small_n} байгууллага байна. Ажилтан олонтой салбарынх их гардаг, нэг хүний цалин өндөр гэсэн үг биш."]
    central = next((item for item in years[year] if item.org_id == MINISTRY_ID and _usable(item)), None)
    if central:
        short.append(f"Яамны төв аппарат бүх салбарыг хамардаг тул аль алинд нь ороогүй ({_readable(central.executed)}).")
    short += [WHAT_COUNTS, NO_PERSON]
    return SqlResult(f"{year} он, цалин хөлс болон нэмэгдэл урамшуулал (Шилэн данс, маягт 1590):\n" + "\n".join(details),
                     (EXECUTION_SOURCE,), tuple(_caveats(every)), summary="\n".join(short))


def _full_year(items: dict[int, OrgSalary]) -> int:
    full = [year for year, item in items.items() if item.report_month.endswith("-12")]
    return max(full) if full else max(items)


def _one_organization(years: dict[int, list[OrgSalary]], year: int | None, org: int,
                      connection: sqlite3.Connection) -> SqlResult:
    reports = {y: item for y, items in years.items() for item in items if item.org_id == org}
    held = {y: item for y, item in reports.items() if _usable(item)}
    name = connection.execute("SELECT org_name FROM organizations WHERE org_id = ?", (org,)).fetchone()
    name = name[0] if name else str(org)
    if not held or (year is not None and year not in held):
        when = f"{year} оны " if year else ""
        report = reports.get(year)
        why = "цалингийн дүн санд байхгүй"
        if report and report.unusable:
            why = "цалингийн мөр нь сөрөг дүнтэй, тайлан нь алдаатай байж болох тул тооцоолоогүй"
        elif report and _reported_zero(report):
            why = (f"тайланд ({report.report_month} хүртэл) цалинд зарцуулсан дүнг 0 гэж бичсэн, батлагдсан төсөв нь "
                   f"{_readable(report.approved)}. Бодит зарлага нь тайланд ороогүй байж болно")
        others = f" Санд {', '.join(map(str, held))} оных бий." if held else ""
        sources = (_execution_source(reports[year]),) if year in reports else (EXECUTION_SOURCE,)
        return SqlResult(f"{NO_INFO}. {name}: {when}{why}.{others}", sources)
    chosen = held[year if year is not None else _full_year(held)]
    whose = "яамны төв аппарат" if org == MINISTRY_ID else name
    spent = (f"{_period(chosen.year, chosen.report_month)} {whose} ажилчдынхаа цалинд **{_readable(chosen.executed)}** "
             f"зарцуулсан.")
    short = [spent]
    if chosen.approved > 0:
        short.append(f"Жилийн батлагдсан цалингийн төсөв нь {_readable(chosen.approved)}, гүйцэтгэл {_share(chosen)}.")
    zero = {y: item for y, item in reports.items() if _reported_zero(item)}
    if year is None and len(held) + len(zero) > 1:
        short += ["", "Оноор:"]
        short += [f"- {y}{'' if item.report_month.endswith('-12') else f' (эхний {int(item.report_month[5:])} сар)'}: "
                  f"{_readable(item.executed)}" for y, item in sorted(held.items())]
        short += [f"- {y}: тайланд зарцуулсан дүнг 0 гэж бичсэн" for y in sorted(zero)]
        short.append("")
    if org == MINISTRY_ID:
        items = [item for item in years[chosen.year] if _usable(item)]
        if len(items) > 1:
            total = sum(item.executed for item in items)
            short.append(f"{_period(chosen.year, max(item.report_month for item in items))} харьяа байгууллагуудтайгаа "
                         f"нийлээд {len(items)} байгууллагын цалин {_readable(total)}.")
    short += [WHAT_COUNTS, NO_PERSON]
    lines = [f"{name}, цалин хөлс болон нэмэгдэл урамшуулал (Шилэн данс, маягт 1590):"]
    lines += [f"- {y} ({item.report_month} хүртэл): батлагдсан {_format_million(item.approved)}, зарцуулсан "
              f"{_format_million(item.executed)}" + (f" ({_share(item)})" if _share(item) else "")
              for y, item in sorted(held.items()) if year is None or y == year]
    shown = [item for y, item in sorted(held.items()) if year is None or y == year]
    sources = [_execution_source(chosen)]
    if org == MINISTRY_ID:
        sources.append(EXECUTION_SOURCE)  # the total of all organizations
    sources += [_execution_source(item) for item in reversed(shown) if item is not chosen]
    return SqlResult("\n".join(lines), tuple(sources), tuple(_caveats(shown)), summary="\n".join(short))


def salary_ranking(connection: sqlite3.Connection, year: int, organization_type: str, descending: bool,
                   limit: int) -> SqlResult:
    """Rank salary expenditure at the same report month in the requested group."""
    items = salary_by_org(connection, year)
    group = [item for item in items if item.org_id != MINISTRY_ID and (
        organization_type == "байгууллага"
        or re.search(r"\b" + re.escape(organization_type) + r"\b", loose_key(item.name)))]
    usable = [item for item in group if _usable(item)]
    if not usable:
        return _no_info(f"{year} онд энэ бүлэгт ашиглах боломжтой цалингийн дүн алга.")
    last = max(item.report_month for item in usable)
    peers = [item for item in usable if item.report_month == last]
    listed = sorted(peers, key=lambda item: (
        -item.executed if descending else item.executed, item.name, item.org_id))[:limit]
    direction = "их" if descending else "бага"
    group_label = {
        "байгууллага": "байгууллага", "музей": "музей", "театр": "театр", "номын сан": "номын сан",
    }[organization_type]
    short = [f"{_period(year, last)} яамны харьяанд цалингийн зардал хамгийн {direction} "
             f"{len(listed)} {group_label} (Шилэн данс, маягт 1590):"]
    short += [f"{i}. {item.name} — {_readable(item.executed)}" for i, item in enumerate(listed, 1)]
    if len(listed) < limit:
        short.append(f"Ижил тайлант сард эрэмбэлэх боломжтой {len(listed)} байгууллага байна.")
    if organization_type != "байгууллага":
        short.append("Байгууллагыг Шилэн дансанд бүртгэсэн нэрээр нь бүлэглэв.")
    exact = [f"{item.name} — {_format_million(item.executed)}" for item in listed]
    chart = _ranking_chart(listed, f"Цалингийн зардал хамгийн {direction} {len(listed)} {group_label} · {year}",
                           year, last, len(peers))
    return SqlResult("\n".join(exact), tuple(_execution_source(item) for item in listed),
                     tuple(_caveats(group)), summary="\n".join(short), chart=chart)


def _ranking_chart(listed: list[OrgSalary], title: str, year: int, last: str, population: int):
    """The listed organizations' salary spending as bars, in the text's order."""
    rows = [ChartRow(item.name, (item.executed,), (_readable(item.approved), item.report_month), item.source_url)
            for item in listed]
    return make_chart(
        "bars", title, "Байгууллага", ["Цалинд зарцуулсан"], rows, columns=("Цалингийн батлагдсан төсөв", "Тайлан"),
        subtitle=f"Шилэн дансны маягт 1590 · {_period(year, last)} · ижил тайлант сарын {population} байгууллагаас",
        notes=("Байгууллагын нийт дүн. Ажилтны тоо, нэг хүний цалин санд байхгүй.",
               "Ажил олгогчийн төлдөг нийгмийн даатгалын шимтгэл ороогүй."),
        source="Шилэн данс, маягт 1590")


def _all_organizations(years: dict[int, list[OrgSalary]], year: int | None, question: str,
                       sector: str = "", whole: dict[int, list[OrgSalary]] | None = None) -> SqlResult:
    """All organizations, or one sector's (`whole`: every organization, for the portfolio's total beside it)."""
    if year is None:
        full = [y for y, items in years.items() if any(i.report_month.endswith("-12") and _usable(i) for i in items)]
        year = max(full) if full else max(years)
    every = years[year]
    items = sorted((item for item in every if _usable(item)), key=lambda item: -item.executed)
    if not items:
        return _no_info(f"{year} оны тайлангуудад цалингийн мөр алга.")
    last = max(item.report_month for item in items)
    approved, executed = sum(i.approved for i in items), sum(i.executed for i in items)
    who = f"{sector} байгууллагууд" if sector else "яам болон харьяа байгууллагууд"
    short = [f"{_period(year, last)} {who}, нийт {len(items)} байгууллага, ажилчдынхаа цалинд "
             f"**{_readable(executed)}** зарцуулсан."]
    ministry = next((item for item in items if item.org_id == MINISTRY_ID), None)
    if sector:
        everyone = sum(item.executed for item in (whole or {}).get(year, []) if _usable(item))
        short.append("Яамны төв аппарат бүх салбарыг хамардаг тул үүнд ороогүй."
                     + (f" Яамны багцын бүх байгууллагынх {_readable(everyone)}." if everyone else ""))
    if ministry:
        short.append(f"Үүнээс яамны төв аппаратынх {_readable(ministry.executed)}.")
    left_out = len(every) - len(items)
    if left_out:
        short.append(f"⚠ Өөр {left_out} байгууллагын тайланд ашиглаж болох цалингийн дүн алга тул нийлбэрт ороогүй.")
    # Ranked among reports of the same month only: an older one covers fewer months of pay.
    lowest = bool(_LOWEST.search(question)) and not _HIGHEST.search(question)
    listed = [item for item in items if item.report_month == last]
    listed = list(reversed(listed))[:LISTED] if lowest else listed[:LISTED]
    short += ["", f"Цалингийн нийт зардал хамгийн {'бага' if lowest else 'их'}:"]
    short += [f"{i}. {item.name}: {_readable(item.executed)}" for i, item in enumerate(listed, 1)]
    short += ["", "Ажилтан олонтой байгууллагынх их гардаг, нэг хүний цалин өндөр гэсэн үг биш.", WHAT_COUNTS, NO_PERSON]
    lines = [f"{year} он, цалин хөлс болон нэмэгдэл урамшуулал (Шилэн данс, маягт 1590), {len(items)} байгууллага: "
             f"батлагдсан {_format_million(approved)}, зарцуулсан {_format_million(executed)}."]
    lines += [f"{i}. {item.name}: батлагдсан {_format_million(item.approved)}, зарцуулсан {_format_million(item.executed)}"
              + ("" if item.report_month == last else f", ℹ хамгийн сүүлийн тайлан нь {item.report_month}")
              for i, item in enumerate(items, 1)]
    sources = [EXECUTION_SOURCE] + [_execution_source(item) for item in listed]
    chart = _ranking_chart(listed, f"Цалингийн зардал хамгийн {'бага' if lowest else 'их'} {len(listed)} байгууллага · {year}",
                           year, last, len([i for i in items if i.report_month == last]))
    return SqlResult("\n".join(lines), tuple(sources), tuple(_caveats(every)), summary="\n".join(short), chart=chart)


def _caveats(items: list[OrgSalary]) -> list[str]:
    caveats = ["Маягт 1590-ийн «Цалин хөлс болон нэмэгдэл урамшил» мөрийг байгууллагын бүх дансаар нэмэв. Ийм мөргүй "
               "дансанд задаргааны мөрүүдийг (үндсэн цалин, нэмэгдэл, унаа хоол, урамшуулал, гэрээт ажил) нэмсэн.",
               "Шилэн дансны төлбөрийн тайланд (маягт 1116) цалин ордоггүй тул эндхийн дүнг тэндхийн төлбөртэй "
               "нийлүүлэхгүй."]

    def named(found: list[OrgSalary]) -> str:
        return ", ".join(dict.fromkeys(f"{item.name} ({item.year})" for item in found))

    newest = {item.year: max(other.report_month for other in items if other.year == item.year) for item in items}
    older = [item for item in items if _usable(item) and item.report_month < newest[item.year]]
    if older:
        caveats.append(f"Хамгийн сүүлийн тайлан нь бусдынхаас эрт, цөөн сарын цалинтай: {named(older)}.")
    differ = [item for item in items if _usable(item) and item.parts_differ]
    if differ:
        caveats.append("Цалингийн нийлбэр мөр нь өөрийн задаргаатайгаа таарахгүй тул байгууллагын бичсэн нийлбэрийг "
                       f"авсан: {named(differ)}.")
    unusable = [item for item in items if item.unusable]
    if unusable:
        caveats.append(f"Цалингийн мөр нь сөрөг дүнтэй (тайлангийн алдаа байж болно) тул тооцоонд оруулаагүй: "
                       f"{named(unusable)}.")
    zero = [item for item in items if _reported_zero(item)]
    if zero:
        caveats.append(f"Тайландаа цалинд зарцуулсан дүнг 0 гэж бичсэн тул нийлбэрт ороогүй: {named(zero)}.")
    absent = [item for item in items if not item.unusable and not _usable(item) and not _reported_zero(item)]
    if absent:
        caveats.append("Тайланд нь «цалин» гэсэн мөр алга тул нийлбэрт ороогүй (зарим тайлан зөвхөн халаалт, "
                       f"цахилгааны зэрэг нэг дансыг хамардаг): {named(absent)}.")
    return caveats
