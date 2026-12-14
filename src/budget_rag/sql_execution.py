"""Approved budgets and actual spending by organization (Shilendans form 1590)."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal

from .shilendans import MINISTRY_ID
from .sql_budget import _law_citation, ministry_law_by_year
from .sql_common import SHILENDANS_URL, SqlResult, _HIGHEST, _LOWEST, _YEAR, _format_million, _match_parties, _readable

# Owner, 2026-12-11: a citizen asked "Төсөв хэмнэсэн үү, хэтрүүлсэн үү?" and got the budget alone.
EXECUTION_SOURCE = f"[Шилэн данс, маягт 1590 — төсвийн гүйцэтгэл]({SHILENDANS_URL})"
# "хамгийн бага төсөв авсан", "хамгийн их төсөвтэй": the size of the budget, not how much of it was spent
_BY_SIZE = re.compile(r"хамгийн\s+(?:бага|их)\s+(?:\w+\s+)?төс(?:ө|в)", re.IGNORECASE)
_CENTRAL = re.compile(r"төв\s+аппарат", re.IGNORECASE)
_LISTED = 5


@dataclass
class OrgExecution:
    """One organization's year in form 1590: the approved yearly budget and what was spent of it."""
    org_id: int
    name: str
    report_month: str  # the newest report of the year; amounts are cumulative to this month
    source_url: str
    approved: int = 0
    executed: int = 0
    summed_accounts: int = 0  # accounts without a "НИЙТ ЗАРЛАГА" line: their spending lines were added
    skipped_accounts: int = 0  # no total line, and the lines do not add up (or are negative): left out

    @property
    def share(self) -> Decimal | None:
        return Decimal(self.executed) * 100 / Decimal(self.approved) if self.approved > 0 else None


def execution_by_org(connection: sqlite3.Connection, year: int) -> list[OrgExecution]:
    """Each organization's approved budget and execution in `year` (form 1590, the newest report of the
    year, all its treasury accounts): per account its own "НИЙТ ЗАРЛАГА" line (expenditure, salaries
    included, loans not), or, when the account has none, the sum of its spending lines (codes 21.., 22..).
    An account without a total whose lines do not add up (`account_check` "mismatch") or sum below zero is
    left out and counted in `skipped_accounts` (e.g. a 2025 report whose funding lines are negative).
    Organizations with a report but nothing usable are returned too, with zero amounts."""
    from .completeness import SPENDING_PREFIXES

    orgs: dict[int, OrgExecution] = {}
    accounts: dict[tuple[int, str], dict] = {}
    for row in connection.execute(
        "SELECT e.org_id, o.org_name, e.report_month, e.account, e.account_check, e.econ_code, e.econ_name, e.is_detail, "
        "e.approved_year_100th_mnt AS approved, e.executed_100th_mnt AS executed, e.source_url "
        "FROM budget_execution e LEFT JOIN organizations o ON o.org_id = e.org_id "
        "WHERE e.year = ? ORDER BY e.org_id, e.account, e.line_no", (year,)):
        org = int(row["org_id"])
        orgs.setdefault(org, OrgExecution(org, row["org_name"] or str(org), row["report_month"], row["source_url"]))
        account = accounts.setdefault((org, row["account"]), {"total": None, "lines": [0, 0], "check": row["account_check"]})
        if (row["econ_name"] or "").strip().upper() == "НИЙТ ЗАРЛАГА":
            if account["total"] is None:  # some reports list every line twice
                account["total"] = (int(row["approved"]), int(row["executed"]))
        elif row["is_detail"] and (row["econ_code"] or "").startswith(SPENDING_PREFIXES):
            account["lines"][0] += int(row["approved"])
            account["lines"][1] += int(row["executed"])
    for (org, _), account in accounts.items():
        approved, executed = account["total"] or account["lines"]
        if account["total"] is None:
            if not (approved or executed):
                continue
            if account["check"] == "mismatch" or approved < 0 or executed < 0:
                orgs[org].skipped_accounts += 1
                continue
            orgs[org].summed_accounts += 1
        orgs[org].approved += approved
        orgs[org].executed += executed
    return list(orgs.values())


def _percent_of(item: OrgExecution) -> str:
    return f"{item.share:.1f}%" if item.share is not None else "батлагдсан төсөвгүй"


def _execution_source(item: OrgExecution) -> str:
    return f"[{item.name} — Шилэн дансны {item.report_month} төсвийн гүйцэтгэлийн тайлан (маягт 1590)]({item.source_url})"


_AUDIT_AMOUNTS = re.compile(
    r"([\d,.]+)\s+сая төгрөгийн санхүүжилт батлагдаж,\s*гүйцэтгэлээр\s*([\d,.]+)\s+сая төгрөгийн "
    r"санхүүжилт авч,\s*([\d,.]+)\s+сая төгрөгийг зарцуулж,\s*зарцуулагдаагүй\s*([\d,.]+)\s+сая"
)
_AUDIT_RATE = re.compile(r"нийт зардлын гүйцэтгэл\s+([\d,.]+)\s+сая төгрөг буюу\s+([\d.]+)\s+хувь")


def _audited_execution(connection: sqlite3.Connection, year: int) -> SqlResult | None:
    """Read the audited portfolio totals from the tagged excerpt of section 3.5.2."""
    rows = connection.execute(
        "SELECT body, metadata_json FROM evidence_chunks "
        "WHERE json_extract(metadata_json, '$.fiscal_period') = ? "
        "AND json_extract(metadata_json, '$.content_type') IN "
        "('audited_budget_execution_excerpt', 'audited_execution_rate_excerpt') "
        "AND json_extract(metadata_json, '$.page_or_section') LIKE '%3.5.2%'",
        (str(year),),
    ).fetchall()
    parsed = []
    for body, raw in rows:
        match = _AUDIT_AMOUNTS.search(" ".join(body.split()))
        if match:
            parsed.append((match, json.loads(raw)))
    if len(parsed) != 1:
        return None
    match, meta = parsed[0]
    url = meta.get("source_url", "")
    if not url.startswith("https://audit.mn/"):
        return None

    approved, funded, spent, returned = (Decimal(amount.replace(",", "")) for amount in match.groups())
    gap = approved - spent
    status = "төсвөө бүрэн зарцуулаагүй" if gap > 0 else "төсвөө бүрэн зарцуулсан" if gap == 0 else "төсвөө хэтрүүлсэн"

    def billions(value: Decimal) -> str:
        return f"{value / 1000:,.4f} тэрбум ₮"

    comparison = (f" Батлагдсан дүнгээс {'дутуу' if gap > 0 else 'илүү'} зарцуулсан зөрүү "
                  f"**{billions(abs(gap))}**.") if gap else ""
    short = (
        f"**Яамны багцын {year} оны нэгтгэсэн аудит**\n\n"
        f"Яамны багц {status}. Батлагдсан төсөв **{billions(approved)}**, зарцуулсан дүн "
        f"**{billions(spent)}**.{comparison}\n\n"
        f"Олгосон санхүүжилт **{billions(funded)}**. Үүнээс ашиглаагүй **{billions(returned)}**-ийг "
        "улсын төсөвт буцаан төвлөрүүлсэн гэж аудитад тайлагнажээ. "
        "Зөрүүг батлагдсан төсвөөс, буцаалтыг бодитоор олгосон санхүүжилтээс тооцдог тул хоёр дүн өөр."
    )
    notes = []
    rates = set()
    for body, raw in rows:
        if json.loads(raw).get("source_id") != meta.get("source_id"):
            continue
        rate = _AUDIT_RATE.search(" ".join(body.split()))
        if rate and Decimal(rate[1].replace(",", "")) == spent:
            rates.add(Decimal(rate[2]))
    if approved and len(rates) == 1:
        published = next(iter(rates))
        computed = spent * 100 / approved
        if abs(computed - published) >= Decimal("0.05"):
            notes.append(
                f"Аудитад гүйцэтгэлийн хувийг {published}% гэж нийтэлсэн. Хүснэгтэд буй зарцуулалтыг "
                f"батлагдсан дүнд хуваахад {computed:.1f}% гарна. Дүнгийн зөрүүг хүснэгтийн мөнгөн дүнгээр бодсон."
            )
    source = f"[Үндэсний аудитын газар, {year} оны нэгтгэсэн аудит, 3.5.2 ба хүснэгт 10]({url}#page=22)"
    return SqlResult(short, (source,), tuple(notes), summary=short)


def _execution_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Show audited portfolio execution and the account-level results from form 1590."""
    from .budget_law import AMENDED, ORIGINAL

    newest = dict(connection.execute("SELECT year, MAX(report_month) FROM budget_execution GROUP BY year").fetchall())
    asked = _YEAR.search(question)
    full_years = [int(year) for year, month in newest.items() if str(month).endswith("-12")]
    year = int(asked.group(1)) if asked else (max(full_years) if full_years else max(newest, default=0))
    _, payer = _match_parties(connection, question)
    if payer and payer[0] == MINISTRY_ID and not _CENTRAL.search(question):
        payer = None
    asks_ranking = bool(_HIGHEST.search(question) or _LOWEST.search(question) or _BY_SIZE.search(question))
    audit = _audited_execution(connection, year) if not payer and not asks_ranking else None
    if year not in newest:
        if audit:
            return audit
        held = ", ".join(str(y) for y in sorted(newest))
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга: {year} оны төсвийн гүйцэтгэлийн тайлан "
                         f"(маягт 1590) санд байхгүй." + (f" Санд {held} оных бий." if held else ""), (EXECUTION_SOURCE,))
    last = str(newest[year])
    full_year = last.endswith("-12")
    period = f"{year} онд" if full_year else f"{year} оны 1–{int(last[5:])} сард"
    every = execution_by_org(connection, year)
    items = [item for item in every if item.approved or item.executed]
    current = [item for item in items if item.report_month == last]  # an older newest report covers fewer months
    # A report whose execution column is all zero (e.g. 2026: two organizations) would lead every "lowest"
    # list; it stays in the totals as published and is named instead.
    zero = [item for item in items if item.approved > 0 and item.executed == 0]
    ranked = sorted((item for item in current if item.share is not None and item not in zero),
                    key=lambda item: item.share)

    caveats = ["Шилэн дансны маягт 1590-ийн «Батлагдсан төсөв жилээр» ба «Батлагдсан төсвийн гүйцэтгэл (өссөн "
               "дүнгээр)» баганаас, байгууллагын бүх дансны «НИЙТ ЗАРЛАГА» мөрөөр тооцов. Цалин орсон, зээл ороогүй."]
    if not full_year:
        caveats.append(f"{year} оны {int(last[5:])}-р сар хүртэлх гүйцэтгэлийг жилийн төсөвтэй харьцуулсан тул жилийн "
                       "эцсийн дүн биш.")
    skipped = [item for item in every if item.skipped_accounts]
    if payer:
        return _org_execution(payer, every, ranked, year, period, caveats)

    approved = sum(item.approved for item in items)
    executed = sum(item.executed for item in items)
    share = Decimal(executed) * 100 / Decimal(approved) if approved else Decimal(0)
    short = [f"{period} яамны багцын {len(items)} байгууллагын төсвийн гүйцэтгэл (Шилэн данс, маягт 1590):",
             f"- Батлагдсан төсөв: **{_readable(approved)}**",
             f"- Зарцуулсан (гүйцэтгэл): **{_readable(executed)}**, {share:.1f}%"]
    if executed <= approved:
        short.append(f"- Зарцуулагдаагүй: **{_readable(approved - executed)}**. Нийтдээ төсвөө хэтрүүлээгүй.")
    else:
        short.append(f"- Батлагдсан төсвөөс **{_readable(executed - approved)}** илүү зарцуулсан.")
    short.append("")  # a blank line ends a list: Markdown would pull the next line into its last item
    over = [item for item in items if item.executed > item.approved]
    if over:
        names = ", ".join(item.name for item in over[:3]) + (" …" if len(over) > 3 else "")
        short.append(f"ℹ {len(over)} байгууллага батлагдсан төсвөөсөө их зарцуулсан ({names}). Шалтгааныг тайлан "
                     "заадаггүй.")
    if executed < approved:
        short.append("Зарцуулагдаагүй мөнгө нь хэмнэлт ч, хийгдээгүй ажил ч байж болно. Тайлан шалтгааныг заадаггүй.")

    highest = bool(_HIGHEST.search(question)) and not _LOWEST.search(question)
    by_share = list(reversed(ranked)) if highest else ranked
    listed = by_share[:_LISTED]
    # "хамгийн бага төсөвтэй нь аль вэ?" asks the size alone: no list by execution %
    size_only = bool(_BY_SIZE.search(question)) and not re.search(r"гүйцэтгэ|хэмн|хэтр|зарцуул", question, re.I)
    if asks_ranking and not size_only:
        short += ["", f"Гүйцэтгэл хамгийн {'их' if highest else 'бага'} хувьтай:"]
        short += [f"{i}. {item.name}: {_percent_of(item)}" for i, item in enumerate(listed, 1)]
    if _BY_SIZE.search(question):
        largest = bool(re.search(r"хамгийн\s+их\s+(?:\w+\s+)?төс(?:ө|в)", question, re.IGNORECASE))
        by_size = sorted(current, key=lambda item: item.approved, reverse=largest)[:_LISTED]
        block = [f"Хамгийн {'их' if largest else 'бага'} төсөвтэй:"]
        block += [f"{i}. {item.name}: {_readable(item.approved)}, гүйцэтгэл {_percent_of(item)}"
                  for i, item in enumerate(by_size, 1)]
        if size_only:  # the asked list first, the portfolio's totals after it
            listed = []
            block[0] = f"{period} яамны багцын {len(items)} байгууллагаас хамгийн {'их' if largest else 'бага'} " \
                       "батлагдсан төсөвтэй нь (Шилэн данс, маягт 1590):"
            short = block + ["", "Харьцуулахад нийт багц:"] + short[1:]
        else:
            short += [""] + block
        listed += [item for item in by_size if item not in listed]

    sources = [EXECUTION_SOURCE]
    laws = ministry_law_by_year(connection).get(year, {})
    status = AMENDED if AMENDED in laws else ORIGINAL if ORIGINAL in laws else ""
    if status and "" in laws[status]["items"]:
        if not audit:
            short += ["", f"ℹ Харьцуулахад хуулиар яамны багцын {year} оны төсөв {_readable(laws[status]['items'][''])} "
                         f"({status}, {laws[status]['as_of']}). Маягт 1590 нь зөвхөн эдгээр байгууллагын өөрийн дансны "
                         "гүйцэтгэл тул хоёрыг нэгтгэхгүй."]
        sources.append(_law_citation(year, laws[status], status))
    if audit:
        short = [audit.summary, "", f"**Тусад нь · Шилэн дансны 1590 маягтаар хамрагдсан {len(items)} байгууллага**", "",
                 f"Батлагдсан {_readable(approved)}, зарцуулсан {_readable(executed)}. "
                 f"Тайлангийн зөрүү {_format_million(approved - executed)}. "
                 "Эдгээр нь хамрагдсан байгууллагуудын дансны дүн."]
        sources = [*audit.source_lines, *sources]
        caveats.extend(audit.caveats)
    sources += [_execution_source(item) for item in listed]

    lines = [f"{period}: батлагдсан төсөв {_format_million(approved)}, гүйцэтгэл {_format_million(executed)} "
             f"({share:.1f}%), зөрүү {_format_million(approved - executed)}.",
             f"Байгууллага бүрээр, гүйцэтгэлийн хувиар өсөхөөр ({len(items)}):"]
    if audit:
        lines[:0] = [audit.text, "", "**Шилэн дансны маягт 1590**", ""]
    ordered = ranked + [item for item in items if item not in ranked]
    for i, item in enumerate(ordered, 1):
        line = (f"{i}. {item.name}: батлагдсан {_format_million(item.approved)}, гүйцэтгэл "
                f"{_format_million(item.executed)} ({_percent_of(item)})")
        if item.report_month != last:
            line += f", ℹ хамгийн сүүлийн тайлан нь {item.report_month}"
        if item in zero:
            line += ", ℹ гүйцэтгэлийг 0 гэж тайлагнасан"
        lines.append(line)
    summed = sum(item.summed_accounts for item in items)
    if summed:
        caveats.append(f"{summed} дансанд «НИЙТ ЗАРЛАГА» мөр байхгүй тул зардлын мөрүүдийг нь нэмж тооцов.")
    if zero:
        caveats.append(f"{len(zero)} байгууллага гүйцэтгэлийг 0 гэж тайлагнасан тул эрэмбэд оруулаагүй (тайлангийн "
                       "алдаа байж болно): " + ", ".join(item.name for item in zero) + ".")
    if skipped:
        caveats.append(f"{sum(item.skipped_accounts for item in skipped)} дансны мөрүүд нийлбэртэйгээ таарахгүй (эсвэл "
                       "сөрөг дүнтэй) тул тооцоонд оруулаагүй: " + ", ".join(item.name for item in skipped) + ".")
    behind = [item for item in items if item.report_month != last]
    if behind:
        caveats.append(f"{len(behind)} байгууллагын {year} оны хамгийн сүүлийн тайлан {last}-аас өмнөх сарынх тул "
                       "эрэмбэд оруулаагүй: " + ", ".join(f"{item.name} ({item.report_month})" for item in behind) + ".")
    reported = {item.org_id for item in every}
    absent = [name for org, name in connection.execute("SELECT org_id, org_name FROM organizations ORDER BY org_name")
              if int(org) not in reported]
    if absent:
        caveats.append(f"{len(absent)} байгууллагын {year} оны маягт 1590 санд алга: " + ", ".join(absent[:5])
                       + (" …" if len(absent) > 5 else "") + ".")
    return SqlResult("\n".join(lines), tuple(sources), tuple(caveats), summary="\n".join(short))


def _org_execution(payer: tuple[int, str], every: list[OrgExecution], ranked: list[OrgExecution], year: int,
                   period: str, caveats: list[str]) -> SqlResult:
    """One named organization's approved budget and execution, and its place among the portfolio."""
    item = next((entry for entry in every if entry.org_id == payer[0]), None)
    if item is None:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга: {payer[1]}, {year} оны төсвийн гүйцэтгэлийн "
                         "тайлан (маягт 1590).", (EXECUTION_SOURCE,), tuple(caveats))
    if not (item.approved or item.executed):
        return SqlResult(f"{item.name}: {year} оны төсвийн гүйцэтгэлийн тайлан (маягт 1590) санд бий, гэхдээ мөрүүд нь "
                         "өөрийн нийлбэртэйгээ таарахгүй (эсвэл сөрөг дүнтэй) тул тооцоолоогүй. Эх тайланг шалгана уу.",
                         (_execution_source(item), EXECUTION_SOURCE), tuple(caveats))
    if item.skipped_accounts:
        caveats.append(f"{item.skipped_accounts} дансны мөрүүд нийлбэртэйгээ таарахгүй (эсвэл сөрөг дүнтэй) тул "
                       "тооцоонд оруулаагүй.")
    short = [f"{period} {item.name} (Шилэн данс, маягт 1590):",
             f"- Батлагдсан төсөв: **{_readable(item.approved)}**",
             f"- Зарцуулсан (гүйцэтгэл): **{_readable(item.executed)}**, {_percent_of(item)}"]
    if item.approved > 0 and item.executed == 0:
        short += ["", "ℹ Гүйцэтгэлийг 0 гэж тайлагнасан, тайлангийн алдаа байж болно. Эх тайланг шалгана уу."]
    elif item.executed <= item.approved:
        short.append(f"- Зарцуулагдаагүй: **{_readable(item.approved - item.executed)}**. Төсвөө хэтрүүлээгүй.")
    else:
        short.append(f"- Батлагдсан төсвөөс **{_readable(item.executed - item.approved)}** илүү зарцуулсан. "
                     "Шалтгааныг тайлан заадаггүй.")
    if item in ranked:
        short += ["", f"Яамны багцын {len(ranked)} байгууллагаас гүйцэтгэлийн хувиар доороосоо {ranked.index(item) + 1}-т."]
    elif item.executed:
        caveats.append(f"Хамгийн сүүлийн тайлан нь {item.report_month} тул бусадтай эрэмбэлээгүй.")
    if item.summed_accounts:
        caveats.append(f"{item.summed_accounts} дансанд «НИЙТ ЗАРЛАГА» мөр байхгүй тул зардлын мөрүүдийг нь нэмж тооцов.")
    text = (f"{period} {item.name}: батлагдсан төсөв {_format_million(item.approved)}, гүйцэтгэл "
            f"{_format_million(item.executed)} ({_percent_of(item)}), тайлан {item.report_month}.")
    return SqlResult(text, (_execution_source(item), EXECUTION_SOURCE), tuple(caveats), summary="\n".join(short))


# "Өнгөрсөн онтой харьцуулахад … төсөв хэдэн хувиар өссөн … Ямар салбарт хамгийн их өөрчлөлт орсон бэ?" (owner's test
# question, 2026-12-14): the law gives the ministry one total, so the change by sector comes from form 1590's
# approved budgets. Only organizations with a usable report in both years are compared (otherwise a missing report
# looks like a cut); the others are named. These are the organizations' own accounts, far below the law's total.
def sector_budget_change(connection: sqlite3.Connection, year: int | None = None) -> SqlResult | None:
    years = [row[0] for row in connection.execute("SELECT DISTINCT year FROM budget_execution ORDER BY year")]
    if year is None and years:
        year = years[-1]
    if year is None or year - 1 not in years or year not in years:
        return None
    sectors = {row[0]: ("Яамны төв аппарат" if row[1] == "Яам" else f"{row[2]}ын салбар") for row in connection.execute(
        "SELECT org_id, org_group, sector FROM organizations")}
    before = {item.org_id: item for item in execution_by_org(connection, year - 1)}
    after = {item.org_id: item for item in execution_by_org(connection, year)}

    def usable(item: OrgExecution | None) -> bool:
        return bool(item and item.approved > 0 and not item.skipped_accounts)

    both = [org for org in before if usable(before[org]) and usable(after.get(org))]
    left_out = sorted((after.get(org) or before[org]).name for org in set(before) | set(after) if org not in both)
    totals: dict[str, list[int]] = {}
    for org in both:
        part = totals.setdefault(sectors.get(org, "Бусад"), [0, 0, 0])
        part[0] += before[org].approved
        part[1] += after[org].approved
        part[2] += 1
    if not totals:
        return None
    ranked = sorted(totals.items(), key=lambda item: -abs(item[1][1] - item[1][0]))
    lines = []
    for name, (old, new, count) in ranked:
        change = f"{(Decimal(new - old) * 100 / old):+.1f}%" if old else "шинэ"
        lines.append(f"- {name} ({count} байгууллага): {_readable(old)} → {_readable(new)}, "
                     f"{'+' if new >= old else '−'}{_readable(abs(new - old))} ({change})")
    biggest = ranked[0]
    short = (f"Салбараар (байгууллагуудын батлагдсан төсөв, Шилэн данс, маягт 1590, {year - 1} ба {year} онд "
             f"хоёуланд нь тайлагнасан {len(both)} байгууллага):\n" + "\n".join(lines)
             + f"\nХамгийн их өөрчлөгдсөн нь {biggest[0].lower()}.")
    notes = ["Энэ нь байгууллагуудын өөрийн дансны батлагдсан төсөв. Хуулийн нийт дүнгээс бага, хоёрыг нэмээгүй.",
             "Аялал жуулчлал, залуучуудын чиглэлийн тусдаа байгууллага маягт 1590-д байхгүй."]
    if left_out:
        notes.append(f"Аль нэг жилд тайлангүй эсвэл тайлан нь нийлбэрээ таардаггүй {len(left_out)} байгууллагыг "
                     "харьцуулаагүй: " + ", ".join(left_out) + ".")
    text = short + "\n\n" + "\n".join(notes)
    return SqlResult(text, (f"[Шилэн данс, маягт 1590 — төсвийн гүйцэтгэл, {year - 1}, {year}](https://shilendans.gov.mn)",),
                     summary=short + "\n" + notes[0])
