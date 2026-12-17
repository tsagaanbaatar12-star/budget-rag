"""Approved budgets and actual spending by organization (Shilendans form 1590)."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .planner import ExecutionComparisonPlan, ExecutionComponentPlan, ExecutionCutoffPlan

from .charts import PERCENT, ChartRow, make_chart
from .shilendans import MINISTRY_ID
from .sql_audit import audited_execution
from .sql_budget import _law_citation, ministry_law_by_year
from .sql_common import (
    SHILENDANS_URL, SqlResult, _HIGHEST, _LOWEST, _YEAR, _format_million, _format_mnt, _match_parties, _readable,
    join_organizations, organizations_asked,
)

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
    used_accounts: int = 0  # distinguishes a reported zero from a report with no usable figures
    # Only monthly reports (sql_execution_months.at_month) fill these.
    planned: int | None = None  # approved from January to the report month; None: not published as a number
    accounts: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()  # why accounts were skipped

    @property
    def share(self) -> Decimal | None:
        return Decimal(self.executed) * 100 / Decimal(self.approved) if self.approved > 0 else None


def execution_by_org(connection: sqlite3.Connection, year: int, *, org_id: int | None = None) -> list[OrgExecution]:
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
        "WHERE e.year = ? AND (? IS NULL OR e.org_id = ?) ORDER BY e.org_id, e.account, e.line_no",
        (year, org_id, org_id),
    ):
        org = int(row["org_id"])
        orgs.setdefault(org, OrgExecution(org, row["org_name"] or str(org), row["report_month"], row["source_url"]))
        account = accounts.setdefault((org, row["account"]), {"total": None, "lines": [0, 0], "check": row["account_check"]})
        if (row["econ_name"] or "").strip().upper() == "НИЙТ ЗАРЛАГА":
            if account["total"] is None:  # some reports list every line twice
                account["total"] = (int(row["approved"]), int(row["executed"]))
        elif row["is_detail"] and (row["econ_code"] or "").startswith(SPENDING_PREFIXES):
            account["lines"][0] += int(row["approved"])
            account["lines"][1] += int(row["executed"])
    for (org, number), account in accounts.items():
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
        orgs[org].used_accounts += 1
        orgs[org].accounts += (number,)
    return list(orgs.values())


def _percent_of(item: OrgExecution) -> str:
    return f"{item.share:.1f}%" if item.share is not None else "батлагдсан төсөвгүй"


def _execution_source(item: OrgExecution) -> str:
    return f"[{item.name} — Шилэн дансны {item.report_month} төсвийн гүйцэтгэлийн тайлан (маягт 1590)]({item.source_url})"


def _report_year(question: str) -> int | None:
    from .usage import today

    years = {int(year) for year in re.findall(r"\b(?:19|20)\d{2}\b", question)}
    if years:
        return next(iter(years)) if len(years) == 1 else None
    year = int(today()[:4])
    return year - 1 if re.search(r"(?:өнгөрсөн|өмнөх)\s+(?:жил|он)\w*", question, re.I) else year


def _funding_rows(connection: sqlite3.Connection, year: int,
                  org_id: int | None = None, report_month: str | None = None) -> list[sqlite3.Row]:
    # Require the funding label as well as its code because the same code appears on unrelated report totals.
    labels = {"төсвөөс санхүүжих", "улсын төсвөөс санхүүжих", "төсвөөс сахнүүжих"}
    rows = connection.execute(
        "WITH latest AS (SELECT org_id, MAX(report_month) AS month FROM budget_execution "
        "WHERE year = ? AND (? IS NULL OR org_id = ?) AND (? IS NULL OR report_month = ?) GROUP BY org_id) "
        "SELECT o.org_id, o.org_name, e.report_month, e.econ_name, e.source_url, e.line_no,"
        " e.account, e.executed_100th_mnt FROM latest "
        "JOIN budget_execution e ON e.org_id = latest.org_id AND e.report_month = latest.month "
        "JOIN organizations o ON o.org_id = e.org_id "
        "WHERE e.year = ? AND e.econ_code = '122005' ORDER BY o.org_name, o.org_id, e.line_no",
        (year, org_id, org_id, report_month, report_month, year),
    )
    return [row for row in rows if " ".join(row["econ_name"].casefold().replace("ї", "ү").split()) in labels]


_FUNDING_LISTED = 10
# "Яамнаас хамгийн их санхүүжилт авсан": funded by the ministry, so its own central office is not among them.
_FROM_MINISTRY = re.compile(r"\bяамнаас\b", re.IGNORECASE)


@dataclass
class _Funding:
    org_id: int
    name: str
    report_month: str
    source_url: str
    accounts: dict[str, set[int]]

    @property
    def unclear(self) -> bool:  # one account reports different amounts on its funding lines
        return any(len(values) > 1 for values in self.accounts.values())

    @property
    def total(self) -> int:  # identical repeated lines of an account once, the accounts added
        return sum(next(iter(values)) for values in self.accounts.values())


def funding_ranking(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Organizations ranked by the actual funding they received from the budget (form 1590, «Төсвөөс
    санхүүжих», cumulative to the newest report of the year). Only reports of the same month are ranked
    together (the month most organizations reach); an organization whose newest report is of another month, whose account reports different amounts, or
    that received nothing is named, not ranked (owner, 2026-12-17)."""
    year = _report_year(question)
    if year is None:
        return SqlResult("Санхүүжилтийн эрэмбийг аль оноор харах вэ? Нэг оныг бичнэ үү.", ())
    lowest = bool(_LOWEST.search(question)) and not _HIGHEST.search(question)
    without_ministry = bool(_FROM_MINISTRY.search(question))
    found: dict[int, _Funding] = {}
    for row in _funding_rows(connection, year):
        if without_ministry and row["org_id"] == MINISTRY_ID:
            continue
        url = row["source_url"] or f"{SHILENDANS_URL}/organization/{row['org_id']}"
        item = found.setdefault(row["org_id"], _Funding(row["org_id"], row["org_name"], row["report_month"], url, {}))
        item.accounts.setdefault(row["account"], set()).add(int(row["executed_100th_mnt"]))
    if not found:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {year} оны тайлангаас төсвийн санхүүжилтийн "
                         "мөр олдсонгүй.", (EXECUTION_SOURCE,))

    unclear = [item for item in found.values() if item.unclear]
    clear = [item for item in found.values() if not item.unclear]
    none_received = [item for item in clear if item.total <= 0]
    positive = [item for item in clear if item.total > 0]
    # The month most organizations' newest report reaches (the newer on a tie): one early report must not
    # leave everybody else out of the ranking.
    months = [item.report_month for item in positive]
    last = max(set(months), key=lambda month: (months.count(month), month), default="")
    ranked = sorted((item for item in positive if item.report_month == last),
                    key=lambda item: (item.total, item.name), reverse=not lowest)
    other_month = sorted((item for item in positive if item.report_month != last), key=lambda item: item.name)
    if not ranked:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {year} оны тайлангаас эрэмбэлэх боломжтой "
                         "санхүүжилтийн дүн олдсонгүй.", (EXECUTION_SOURCE,))

    single = (re.search(r"\bбайгууллаг(?:а|ыг)\b", question, re.I)
              and not re.search(r"\b(?:топ|эхний|жагсаа\w*|\d{1,3})\b", question, re.I))
    listed = ([item for item in ranked if item.total == ranked[0].total]
              if single else ranked[:_FUNDING_LISTED])
    full_year = last.endswith("-12")
    period = f"{year} онд" if full_year else f"{year} оны 1–{int(last[5:])} сард"
    who = "яамнаас санхүүждэг" if without_ministry else "яамны багцын"
    word = "бага" if lowest else "их"
    heading = (f"{period} төсвөөс хамгийн {word} санхүүжилт авсан {len(listed)} байгууллага "
               f"({who} {len(ranked)} байгууллагаас, Шилэн данс, маягт 1590, «Төсвөөс санхүүжих» мөр):")
    total = sum(item.total for item in ranked)
    tail = [f"Эрэмбэлсэн {len(ranked)} байгууллага нийлээд {_readable(total)} санхүүжилт авсан."]
    notes = []
    if not full_year:
        notes.append(f"Дүн нь оны эхнээс {last} хүртэлх өссөн дүн.")
    if other_month:
        notes.append(f"{len(other_month)} байгууллагын хамгийн сүүлийн тайлан {last}-ынхаас өөр сарынх тул эрэмбэд "
                     "оруулаагүй.")
    if unclear:
        notes.append(f"{len(unclear)} байгууллагын нэг дансны санхүүжилтийн мөрүүд өөр өөр дүнтэй тул эрэмбэд "
                     "оруулаагүй.")
    if none_received:
        notes.append(f"{len(none_received)} байгууллага санхүүжилтийг 0 гэж тайлагнасан, эрэмбэд оруулаагүй.")
    pointer = ("ℹ Компани, холбоо зэрэг төлбөр хүлээн авагчдыг «хамгийн их мөнгө хүлээн авсан байгууллага» гэж "
               "асуувал Шилэн дансны гүйлгээнээс харуулна.")

    short = [heading, *(f"{number}. {item.name}: {_readable(item.total)}" for number, item in enumerate(listed, 1)),
             "", *tail, *(f"ℹ {note}" for note in notes), pointer]
    if single:
        names = ", ".join(item.name for item in listed)
        short = [f"**{names}** · {_readable(listed[0].total)}" + (" тус бүр" if len(listed) > 1 else ""),
                 f"{period} {who} {len(ranked)} байгууллагаас төсвөөс хамгийн {word} санхүүжилт авсан "
                 + ("байгууллагууд." if len(listed) > 1 else "байгууллага."),
                 "Шилэн данс, маягт 1590, «Төсвөөс санхүүжих» мөр.", *notes]
    lines = [f"{period} {who} {len(ranked)} байгууллагын санхүүжилтийн эрэмбэ (маягт 1590)", *(f"{number}. [{item.name}]({item.source_url}): {_format_mnt(item.total)} · {item.report_month}"
                        for number, item in enumerate(ranked, 1)), "", *tail]
    for title, items in (("Сүүлийн тайлан нь өөр сарынх", other_month), ("Дансны мөрүүд зөрүүтэй", unclear),
                         ("Санхүүжилтийг 0 гэж тайлагнасан", none_received)):
        if items:
            lines += ["", f"{title}:", *(f"- [{item.name}]({item.source_url}) · {item.report_month}" for item in items)]
    caveats = (
        "«Төсвөөс санхүүжих» мөр нь байгууллагад төсвөөс бодитоор орж ирсэн санхүүжилт. Байгууллагын өөрийн орлого "
        "үүнд ороогүй, барилгын хөрөнгө оруулалтын төслүүд хавсралтаар тусдаа санхүүждэг.",
        "Маягт 1590 нь байгууллагуудын өөрийн дансны тайлан тул хуулийн 6.1-р зүйлийн яамны төсөвтэй нэгтгэхгүй.",
        "Шилэн дансны гүйлгээ (маягт 1116) нь байгууллага хэнд төлснийг харуулдаг, энэ нь өөр асуулт.",
    )
    sources = (*(f"[{item.name} — Шилэн дансны {item.report_month} төсвийн гүйцэтгэлийн тайлан (маягт 1590)]"
                 f"({item.source_url})" for item in listed[:3]), EXECUTION_SOURCE)
    chart = make_chart(
        "bars", f"Хамгийн {word} санхүүжилт авсан {len(listed)} байгууллага · {year}", "Байгууллага",
        ["Төсвөөс авсан санхүүжилт"],
        [ChartRow(item.name, (item.total,), (item.report_month,), item.source_url) for item in listed],
        columns=("Тайлан",),
        subtitle=f"Шилэн дансны маягт 1590 · «Төсвөөс санхүүжих» · {_cutoff_text(year, last)}",
        notes=("Тухайн оны хамгийн сүүлийн тайлан нь ижил сарынх байгууллагуудыг л эрэмбэлсэн.",),
        source="Шилэн данс, маягт 1590")
    return SqlResult("\n".join(lines), sources, caveats, summary="\n".join(short), chart=chart)


def funded_organizations(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Organizations with a positive actual budget funding line in their latest report for the year."""
    if _HIGHEST.search(question) or _LOWEST.search(question):
        return funding_ranking(connection, question)
    year = _report_year(question)
    if year is None:
        return SqlResult("Санхүүжилт авсан байгууллагуудыг аль оноор харах вэ? Нэг оныг бичнэ үү.", ())
    confirmed = {}
    for row in _funding_rows(connection, year):
        if row["org_id"] != MINISTRY_ID and row["executed_100th_mnt"] > 0:
            confirmed.setdefault(row["org_id"], row)

    if not confirmed:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {year} оны тайлангаар төсвийн санхүүжилт "
                         "авсан байгууллагыг баталгаажуулах мөр олдсонгүй.", (EXECUTION_SOURCE,))

    lines = [f"**{year} онд төсвийн санхүүжилт авсан яамны багцын {len(confirmed)} байгууллага**", "",
             "Байгууллага бүрийн санд байгаа хамгийн сүүлийн тайлангийн «Төсвөөс санхүүжих» мөрийн "
             "гүйцэтгэлийг шалгав.", ""]
    for row in confirmed.values():
        url = row["source_url"] or f"{SHILENDANS_URL}/organization/{row['org_id']}"
        lines.append(f"- [{row['org_name']}]({url}) · {row['report_month']}")
    caveats = ("Тайланд төсвөөс санхүүжилт авсан нь бүртгэгдсэн. Яам өөрөө шууд шилжүүлсэн эсэхийг тогтооход "
               "төлөгчийн гүйлгээний баримт шаардлагатай.",
               "Тайлангийн сар байгууллага бүрээр өөр байж болно. Санд тайлан нь дутуу байгууллагын "
               "санхүүжилтийг энэ жагсаалтаар тогтоох боломжгүй.")
    return SqlResult("\n".join(lines), (EXECUTION_SOURCE,), caveats)


def received_funding(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Use actual funding recorded by one named organization, with the report's cumulative cutoff."""
    from .sql_transactions import MONTH

    year = _report_year(question)
    if year is None:
        return SqlResult("Санхүүжилтийн дүнг аль оноор харах вэ? Нэг оныг бичнэ үү.", ())
    organizations = organizations_asked(connection, question)
    if len(organizations) != 1:
        return SqlResult("Санхүүжилтийн дүнг харах байгууллагын бүтэн нэрийг бичнэ үү.", ())
    (org_id, name), = organizations
    requested_month = MONTH.search(question) or re.search(r"\b(\d{1,2})\s+сар(?:д|ын|аар)?\b", question, re.I)
    report_month = f"{year}-{int(requested_month[1]):02d}" if requested_month else None
    rows = _funding_rows(connection, year, org_id, report_month)
    if not rows:
        url = f"{SHILENDANS_URL}/organization/{org_id}"
        period = f"{report_month} сарын" if report_month else f"{year} оны"
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {name} · {period} "
                         "тайлангаас санхүүжилтийн гүйцэтгэлийг тогтоох мөр олдсонгүй.",
                         (f"[{name} · Шилэн данс]({url})",))

    month = rows[0]["report_month"]
    amounts: dict[str, dict[int, sqlite3.Row]] = {}
    source_rows: dict[str, list[int]] = {}
    for row in rows:
        amounts.setdefault(row["account"], {}).setdefault(row["executed_100th_mnt"], row)
        url = row["source_url"] or f"{SHILENDANS_URL}/organization/{org_id}"
        source_rows.setdefault(url, []).append(row["line_no"])
    citations = tuple(
        f"[{name} · Шилэн данс, маягт 1590 · {month} · «Төсвөөс санхүүжих», мөр "
        f"{', '.join(map(str, line_numbers))}]({url})"
        for url, line_numbers in source_rows.items()
    )

    heading = f"**{name} · {year} оны 1–{int(month[-2:])}-р сарын өссөн дүн**"
    if any(len(values) > 1 for values in amounts.values()):
        details = [
            f"- {row['econ_name']}, мөр {row['line_no']} · {_format_mnt(value)}"
            for values in amounts.values() if len(values) > 1 for value, row in values.items()
        ]
        return SqlResult("\n".join([heading, "", "Нэг дансны санхүүжилтийн мөрүүд өөр өөр дүнтэй тайлагнагджээ.",
                                     *details, "", "Нийт дүнг тогтоохын тулд эдгээр мөрийг нягтална уу."]), citations)

    total = sum(next(iter(values)) for values in amounts.values())
    return SqlResult(f"{heading}\n\nТөсвөөс авсан санхүүжилтийн гүйцэтгэл **{_format_mnt(total)}**.", citations,
                     ("Дүнг байгууллагын гүйцэтгэлийн тайлангийн «Төсвөөс санхүүжих» мөрөөс авав.",))


def _execution_answer(connection: sqlite3.Connection, question: str, *, fiscal_year: int | None = None,
                      organization: tuple[int, str] | None = None) -> SqlResult:
    """Show audited portfolio execution and the account-level results from form 1590."""
    from .budget_law import AMENDED, ORIGINAL

    named = [] if organization else organizations_asked(connection, question)
    if len(named) > 1:
        years = [fiscal_year] if fiscal_year else [int(found) for found in dict.fromkeys(_YEAR.findall(question))]
        return join_organizations([
            (org[1], _execution_answer(connection, question, fiscal_year=year, organization=org))
            for org in named for year in years or [None]])
    newest = dict(connection.execute("SELECT year, MAX(report_month) FROM budget_execution GROUP BY year").fetchall())
    asked = _YEAR.search(question)
    full_years = [int(year) for year, month in newest.items() if str(month).endswith("-12")]
    year = fiscal_year or (int(asked.group(1)) if asked else max(full_years or list(newest), default=0))
    if organization:
        payer = organization
    else:
        _, payer = _match_parties(connection, question)
    if payer and payer[0] == MINISTRY_ID and not _CENTRAL.search(question):
        payer = None
    years_asked = sorted({int(found) for found in _YEAR.findall(question)})
    if payer and fiscal_year is None and not organization and len(years_asked) > 1:
        return _org_execution_years(connection, payer, years_asked)
    asks_ranking = bool(_HIGHEST.search(question) or _LOWEST.search(question) or _BY_SIZE.search(question))
    audit = audited_execution(connection, year) if not payer and not asks_ranking else None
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
        if organization:
            item = next((item for item in every if item.org_id == payer[0]), None)
            if item and not item.report_month.endswith("-12"):
                period = f"{year} оны 1–{int(item.report_month[5:])} сард"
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
    chart = None
    if not audit and _BY_SIZE.search(question):
        chart = _size_chart(by_size, largest, year, last, len(current))
    elif not audit and asks_ranking and not size_only:
        chart = _share_chart(listed[:_LISTED], highest, year, last, len(ranked))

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
    return SqlResult("\n".join(lines), tuple(sources), tuple(caveats), summary="\n".join(short), chart=chart)


def _cutoff_text(year: int, last: str) -> str:
    return f"{year} оны жилийн эцсийн тайлан ({last})" if last.endswith("-12") else f"{year} оны 1–{int(last[5:])} сарын тайлан ({last})"


def _size_chart(items: list[OrgExecution], largest: bool, year: int, last: str, population: int):
    """The listed organizations' approved budgets, largest first, as bars: the very items of the text's list."""
    rows = [ChartRow(item.name, (item.approved,), (_percent_of(item), item.report_month), item.source_url)
            for item in items]
    return make_chart(
        "bars", f"Хамгийн {'их' if largest else 'бага'} батлагдсан төсөвтэй {len(rows)} байгууллага · {year}",
        "Байгууллага", ["Батлагдсан төсөв"], rows, columns=("Гүйцэтгэл", "Тайлан"),
        subtitle=f"Шилэн дансны маягт 1590 · {_cutoff_text(year, last)} · яамны багцын {population} байгууллагаас",
        notes=("Тухайн оны хамгийн сүүлийн тайлан нь ижил сарынх байгууллагуудыг л эрэмбэлсэн.",),
        source="Шилэн данс, маягт 1590")


def _share_chart(items: list[OrgExecution], highest: bool, year: int, last: str, population: int):
    """The listed organizations' execution % (percent of the yearly approved budget), as bars."""
    rows = [ChartRow(item.name, (item.share,), (_readable(item.approved), _readable(item.executed), item.report_month),
                     item.source_url) for item in items]
    return make_chart(
        "bars", f"Гүйцэтгэл хамгийн {'их' if highest else 'бага'} хувьтай {len(rows)} байгууллага · {year}",
        "Байгууллага", ["Гүйцэтгэлийн хувь"], rows, unit=PERCENT, columns=("Батлагдсан", "Зарцуулсан", "Тайлан"),
        subtitle=f"Шилэн дансны маягт 1590 · {_cutoff_text(year, last)} · зарцуулсан ÷ жилийн батлагдсан төсөв",
        notes=("Гүйцэтгэлийг 0 гэж тайлагнасан тайланг эрэмбэд оруулаагүй.",
               "Зарцуулагдаагүй мөнгө нь хэмнэлт ч, хийгдээгүй ажил ч байж болно."),
        source="Шилэн данс, маягт 1590")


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


def _usable(item: OrgExecution) -> bool:
    return bool(item.used_accounts) and not item.skipped_accounts and item.approved >= 0 and item.executed >= 0


def _org_execution_years(connection: sqlite3.Connection, payer: tuple[int, str], years: list[int]) -> SqlResult:
    """One organization's approved budget and execution over several years (owner's task 18). Only reports that
    cover the same months are put on one chart (the full-year ones, else the most common cut-off month): a
    report to November is not a year. Years without a usable report, and partial ones, are named, never zero."""
    reports = {}
    for year in years:
        found = execution_by_org(connection, year, org_id=payer[0])
        if found:
            reports[year] = found[0]
    name = next(iter(reports.values())).name if reports else payer[1]
    held = [y for y in years if y in reports]
    missing = [y for y in years if y not in reports]
    if not held:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга: {name}, {', '.join(map(str, years))} оны "
                         "төсвийн гүйцэтгэлийн тайлан (маягт 1590).", (EXECUTION_SOURCE,))
    usable = [y for y in held if _usable(reports[y])]
    by_month: dict[str, list[int]] = {}
    for y in usable:
        by_month.setdefault(reports[y].report_month[5:], []).append(y)
    cutoff = "12" if len(by_month.get("12", ())) > 1 else max(by_month, key=lambda m: (len(by_month[m]), m), default="")
    same = by_month.get(cutoff, [])
    apart = [y for y in held if y not in same]
    lines, short, previous = [], [f"{name} · батлагдсан төсөв ба зарцуулалт (Шилэн данс, маягт 1590):"], None
    for year in same:
        item = reports[year]
        change = ""
        if previous and previous.approved > 0:
            change = f", батлагдсан төсөв өмнөх оноос {Decimal(item.approved - previous.approved) * 100 / previous.approved:+.1f}%"
        short.append(f"- {year}: батлагдсан **{_readable(item.approved)}**, зарцуулсан **{_readable(item.executed)}** "
                     f"({_percent_of(item)}){change}")
        lines.append(f"{year} ({item.report_month} тайлан): батлагдсан {_format_million(item.approved)}, зарцуулсан "
                     f"{_format_million(item.executed)} ({_percent_of(item)}){change}.")
        previous = item
    caveats = ["Шилэн дансны маягт 1590-ийн «НИЙТ ЗАРЛАГА» мөрөөр тооцов. Цалин орсон, зээл ороогүй. Жил бүрийн "
               "тайлангийн сүүлийн сарыг дээр бичив."]
    for year in apart:
        item = reports[year]
        why = (f"{item.report_month} хүртэлх тайлан тул бусад жилтэй харьцуулаагүй" if _usable(item)
               else "тайлангийн дансны мөрүүд нийлбэртэйгээ таарахгүй тул тооцоолоогүй")
        zero = " Гүйцэтгэлийг 0 гэж тайлагнасан." if item.approved > 0 and item.executed == 0 else ""
        short.append(f"- {year}: {why}. Батлагдсан {_readable(item.approved)}, зарцуулсан {_readable(item.executed)}.{zero}"
                     if _usable(item) else f"- {year}: {why}.")
        caveats.append(f"{year} он: {why}.")
    if missing:
        short.append(f"- {', '.join(map(str, missing))}: энэ талаарх мэдээлэл одоогийн санд алга.")
    if any(reports[y].executed == 0 for y in same):
        caveats.append("Гүйцэтгэлийг 0 гэж тайлагнасан жил байна, тайлангийн алдаа байж болно.")
    sources = tuple(_execution_source(reports[y]) for y in held) + (EXECUTION_SOURCE,)
    rows = [ChartRow(str(y), (reports[y].approved, reports[y].executed),
                     (f"{reports[y].report_month}", _percent_of(reports[y])), reports[y].source_url) for y in same]
    notes = [f"{y} онд {reports[y].report_month} хүртэлх тайлан тул энэ графикт оруулаагүй." for y in apart if _usable(reports[y])]
    notes += [f"{y} онд ашиглах боломжтой тайлан алга." for y in apart if not _usable(reports[y])]
    notes += [f"{y} оны тайлан санд алга." for y in missing]
    chart = make_chart(
        "columns", f"{name} · батлагдсан төсөв ба зарцуулалт", "Он", ["Батлагдсан төсөв", "Зарцуулсан"], rows,
        columns=("Тайлан", "Гүйцэтгэл"),
        subtitle=f"Шилэн дансны маягт 1590 · {'жилийн эцсийн (12-р сар) тайлан' if cutoff == '12' else f'{int(cutoff)}-р сар хүртэлх тайлан'}",
        notes=tuple(notes), source="Шилэн данс, маягт 1590") if same else None
    return SqlResult("\n".join([short[0], *lines]) if lines else short[0], sources, tuple(caveats),
                     summary="\n".join(short), chart=chart)


def execution_cutoff(connection: sqlite3.Connection, plan: ExecutionCutoffPlan) -> SqlResult:
    """Use only the organization reports and accounts covered by the requested cut-off."""
    from .sql_coverage import NO_INFO, CoverageQuery, check_coverage, coverage_result

    query = CoverageQuery("execution_1590", plan.year, plan.month, plan.org_id)
    found = check_coverage(connection, query)
    context = coverage_result(found)
    from .sql_execution_months import at_month, month_spending, plan_to_date

    if not plan.cumulative:
        if (difference := month_spending(connection, plan)) is not None:
            return difference
        return SqlResult(f"{NO_INFO}. {plan.month}-р сарын дан зарлагыг энэ тайлангаас салгаж тооцох боломжгүй. "
                         "1590 маягт нь оны эхнээс тайлангийн таслах сар хүртэлх өссөн дүнтэй.\n\n"
                         f"**Тусад нь · тайлангийн хамрах хүрээ**\n\n{context.text}", context.source_lines)
    if not found.has_figure:
        return context
    by_status = found.facts.get("org_ids", {})
    eligible = {plan.org_id} if plan.org_id is not None else {
        *by_status.get("available", ()), *by_status.get("partial", ()),
    }
    cutoff = f"{plan.year}-{plan.month:02d}"
    items = [item for item in at_month(connection, cutoff, plan.org_id).values()
             if item.org_id in eligible and item.used_accounts]
    if not items:
        return context
    approved = sum(item.approved for item in items)
    spent = sum(item.executed for item in items)
    rate = f", гүйцэтгэл **{Decimal(spent) * 100 / approved:.1f}%**" if approved else ""
    heading = (f"**{plan.year} оны 1–{plan.month}-р сарын өссөн дүн · {len(items)} байгууллага (маягт 1590)**"
               if plan.org_id is None else f"**{items[0].name} · {plan.year} оны 1–{plan.month}-р сарын өссөн дүн (маягт 1590)**")
    short = (f"{heading}\n\nЖилийн батлагдсан төсөв **{_format_mnt(approved)}**. "
             f"Таслах сар хүртэл зарцуулсан **{_format_mnt(spent)}**{rate}.")
    if period_plan := plan_to_date(items):
        short += f" {period_plan}"
    if found.status == "partial":
        short += " Дүн нь ашиглах боломжтой тайлан, дансаар хязгаарлагдсан."
    sources = tuple(dict.fromkeys((*(_execution_source(item) for item in items), *context.source_lines)))
    return SqlResult(f"{short}\n\n{context.text}", sources, summary=short)


def execution_component(connection: sqlite3.Connection, plan: ExecutionComponentPlan, *,
                        quoted_budget: tuple[Decimal, Decimal] | None = None) -> SqlResult:
    """Read one requested component of a named organization's published form 1590."""
    from .planner import MISSING

    report = plan.report
    items = execution_by_org(connection, report.year, org_id=report.org_id)
    if not items:
        return SqlResult(f"{MISSING}. {report.org_name}, {report.year} оны маягт 1590 санд байхгүй.",
                         (EXECUTION_SOURCE,))
    item = items[0]
    source = (_execution_source(item),)
    if not item.used_accounts or item.skipped_accounts or item.approved < 0 or item.executed < 0:
        return SqlResult(f"{MISSING}. {report.org_name}-ийн тайланд ашиглах боломжгүй дансны дүн байна.", source)
    if plan.component == "rate" and item.share is None:
        return SqlResult(f"{MISSING}. Батлагдсан дүн 0 тул гүйцэтгэлийн хувийг бодох боломжгүй.", source)
    gap = item.approved - item.executed
    fields = {
        "approved": ("Жилийн батлагдсан төсөв", _format_mnt(item.approved)),
        "spent": ("Тайлант сар хүртэл зарцуулсан дүн", _format_mnt(item.executed)),
        "rate": ("Жилийн батлагдсан төсөвтэй харьцуулсан гүйцэтгэл", _percent_of(item)),
        "unspent": ("Батлагдсан төсвөөс зарцуулагдаагүй дүн" if gap >= 0 else "Батлагдсан төсвөөс илүү зарцуулсан дүн",
                    _format_mnt(abs(gap))),
    }
    label, value = fields[plan.component]
    text = f"**{item.name} · {item.report_month}-ын тайлан**\n\n{label} **{value}**."
    if quoted_budget is not None:
        quoted, half_unit = quoted_budget
        difference = abs(item.approved - quoted)
        if not difference:
            check = "Таны хэлсэн дүн тайлантай таарч байна."
        elif difference < half_unit:
            check = "Таны хэлсэн дүн тайлангийн дүнг тоймлосонтой таарч байна."
        else:
            check = "Таны хэлсэн дүн тайлантай зөрж байна."
        text = f"{check}\n\n{text}"
    caveats = []
    if not item.report_month.endswith("-12"):
        caveats.append("Энэ нь тухайн сар хүртэлх тайлангийн дүн.")
    if plan.component == "unspent":
        caveats.append("Зөрүүг тухайн байгууллагын нэг тайлан дахь батлагдсан төсөв, бодит гүйцэтгэлээс тооцов.")
    if item.executed == 0 and plan.component != "approved":
        caveats.append("Гүйцэтгэлийг 0 гэж тайлагнасан.")
    return SqlResult(text, source, tuple(caveats))


def compare_execution(connection: sqlite3.Connection, plan: ExecutionComparisonPlan) -> SqlResult:
    """Compare one measure on two organization-year reports, in the stated baseline order."""
    from .planner import MISSING

    labels = {"approved": "жилийн батлагдсан төсөв", "spent": "зарцуулсан дүн", "rate": "төсвийн гүйцэтгэлийн хувь"}
    measure = plan.measure
    rows: list[OrgExecution] = []
    values: list[Decimal] = []
    lines: list[str] = []
    sources: list[str] = []

    def format_value(value: Decimal) -> str:
        return f"{value:.2f}%" if measure == "rate" else _format_mnt(value)

    for target in (plan.baseline, plan.comparison):
        label = f"{target.year} он · {target.org_name}"
        candidates = execution_by_org(connection, target.year, org_id=target.org_id)
        if not candidates:
            lines.append(f"- {label} — 1590 тайлан санд алга.")
            continue
        item = candidates[0]
        rows.append(item)
        sources.append(_execution_source(item))
        if not item.used_accounts or item.skipped_accounts or item.approved < 0 or item.executed < 0:
            lines.append(f"- {label} ({item.report_month}) — тайлангийн бүх данснаас харьцуулах дүнг тогтоох боломжгүй.")
            continue
        if measure == "rate" and item.share is None:
            lines.append(f"- {label} ({item.report_month}) — батлагдсан дүн 0 тул гүйцэтгэлийн хувийг бодох боломжгүй.")
            continue
        value = item.share if measure == "rate" else Decimal(item.approved if measure == "approved" else item.executed)
        values.append(value)
        lines.append(f"- {label} ({item.report_month} тайлан) — **{format_value(value)}**.")

    if len(values) != 2:
        return SqlResult("\n".join([f"{MISSING}. Хоёр талын {labels[measure]} бүрэн байж зөрүүг тооцно.", *lines]),
                         tuple(sources) or (EXECUTION_SOURCE,))
    if measure != "approved" and rows[0].report_month[-2:] != rows[1].report_month[-2:]:
        if plan.baseline.org_id == plan.comparison.org_id:  # the earlier cut-off may be held for both years
            from .sql_execution_months import CutoffComparisonPlan, at_month, compare_cutoffs, usable

            month = min(int(item.report_month[-2:]) for item in rows)
            org = plan.baseline.org_id
            if all(usable(at_month(connection, f"{target.year}-{month:02d}", org).get(org))
                   for target in (plan.baseline, plan.comparison)):
                return compare_cutoffs(connection, CutoffComparisonPlan(
                    plan.baseline.year, plan.comparison.year, month, org, plan.baseline.org_name, measure))
        return SqlResult("\n".join([f"{MISSING}. Ижил сар хүртэлх хоёр тайлан хэрэгтэй тул зөрүүг тооцоогүй. "
                                    "Санд байгаа дүнг тусад нь харуулав.", *lines]), tuple(sources))

    baseline, comparison = values
    diff = comparison - baseline
    label = (f"{plan.comparison.year} он {plan.baseline.year} оноос" if plan.comparison.org_id == plan.baseline.org_id
             else f"{plan.baseline.org_name} байгууллагын дүнтэй харьцуулахад {plan.comparison.org_name} байгууллагынх")
    if diff:
        if plan.comparison.org_id == plan.baseline.org_id:
            direction = "өссөн" if diff > 0 else "буурсан"
        else:
            direction = "их" if diff > 0 else "бага"
        delta = f"{abs(diff):.2f} нэгж хувиар" if measure == "rate" else f"{_format_mnt(abs(diff))}өөр"
        lines.append(f"{label} **{delta} {direction}**.")
        if baseline:
            change = abs(diff * 100 / baseline)
            lines.append(f"Суурь дүнтэй харьцуулсан өөрчлөлт **{change:.2f}%**.")
        else:
            lines.append("Суурь дүн 0 тул харьцангуй өөрчлөлтийн хувийг бодох боломжгүй.")
    else:
        same = "өөрчлөгдөөгүй" if plan.comparison.org_id == plan.baseline.org_id else "ижил дүнтэй"
        delta = "0 нэгж хувь" if measure == "rate" else _format_mnt(0)
        lines.append(f"{label} {same}. Зөрүү **{delta}**.")
    notes = ["Шилэн дансны 1590 маягтын дүнг тайлан тус бүрийн хэмжээнд харьцуулав."]
    if measure == "approved" and any(not item.report_month.endswith("-12") for item in rows):
        notes.append("Жилийн батлагдсан дүнг тайланд бичсэнээр харьцуулсан. Дунд хугацааны тайлангийн дүн "
                     "жилийн эцсийн тайланд өөрчлөгдөж болно.")
    if measure != "approved" and any(item.executed == 0 for item in rows):
        notes.append("Тайланд орсон 0 дүнг нийтэлснээр нь ашигласан.")
    text = "\n".join([f"**{labels[measure].capitalize()} · Шилэн дансны маягт 1590**", "", *lines])
    return SqlResult(text, tuple(sources), tuple(notes), summary=text)


def sector_share(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Use comparable form 1590 reports for spending shares by organization sector."""
    from .planner import MISSING
    from .sql_transactions import MONTH

    year = _report_year(question)
    if year is None:
        return SqlResult("Салбаруудын хувийг аль оноор харах вэ? Нэг оныг бичнэ үү.", ())
    if re.search(r"анх\s+батал|тодотгосон|төсвийн\s+хуулиар|улирал", question, re.I):
        return SqlResult(f"{MISSING}. Маягт 1590-өөр байгууллагуудын жилийн тайлагнасан төсөв эсвэл ижил "
                         "сар хүртэлх өссөн зарлагыг салбараар харуулж болно.", (EXECUTION_SOURCE,))

    sport, culture, central = "Спортын салбар", "Соёлын салбар", "Яамны төв аппарат"
    asked = [label for label in (sport, culture, "Аялал жуулчлалын салбар", "Залуучуудын салбар")
             if re.search(rf"\b{label.casefold()}", question, re.I)]
    known = [label for label in asked if label in {sport, culture}]
    unavailable = [label for label in asked if label not in known]
    if unavailable and not known:
        return SqlResult(f"{MISSING}. {', '.join(unavailable)} · тайлангийн бүртгэлд тусдаа байгууллагын "
                         "бүлэг байхгүй.", (EXECUTION_SOURCE,))

    sectors = {row[0]: central if row[1] == "Яам" else {"Соёл": culture, "Спорт": sport}.get(row[2])
               for row in connection.execute("SELECT org_id, org_group, sector FROM organizations")}
    by_month: dict[str, list[OrgExecution]] = {}
    for item in execution_by_org(connection, year):
        if _usable(item) and sectors.get(item.org_id):
            by_month.setdefault(item.report_month, []).append(item)
    requested = MONTH.search(question) or re.search(r"\b(\d{1,2})\s+сар(?:д|ын|аар)?\b", question, re.I)
    common = [month for month, items in by_month.items()
              if {culture, sport} <= {sectors[item.org_id] for item in items}]
    cutoff = f"{year}-{int(requested[1]):02d}" if requested else max(common, default="")
    if cutoff not in common:
        return SqlResult(f"{MISSING}. {cutoff or year} хугацаанд соёл, спортын байгууллагуудын ашиглах боломжтой "
                         "ижил сар хүртэлх тайлан хэрэгтэй.", (EXECUTION_SOURCE,))

    selected = by_month[cutoff]
    approved = bool(re.search(r"батлагдсан|төлөвлө|хуваарил|ногд", question, re.I)
                    and not re.search(r"зарцуул|бодит|гүйцэтгэл", question, re.I))
    measure = "Жилийн тайлагнасан батлагдсан төсөв" if approved else "Тайлагнасан зарлага"
    amounts: dict[str, list[int]] = {}
    for item in selected:
        bucket = amounts.setdefault(sectors[item.org_id], [0, 0])
        bucket[0] += item.approved if approved else item.executed
        bucket[1] += 1
    total = sum(value for value, _ in amounts.values())
    if not total:
        return SqlResult(f"{MISSING}. Хамрагдсан тайлангийн нийлбэр 0 тул хувь бодох боломжгүй.",
                         tuple(_execution_source(item) for item in selected))

    month = int(cutoff[-2:])
    percentages = {label: Decimal(value) * 100 / total for label, (value, _) in amounts.items()}
    ranked = sorted(amounts, key=percentages.get, reverse=True)
    heading = f"**{year} оны 1–{month}-р сарын тайлан · {measure}**"
    coverage = f"Ижил сар хүртэлх ашиглах боломжтой {len(selected)}/{len(sectors)} байгууллагын тайланг хамруулав."
    lines = [heading, "", coverage, f"Хувь тооцох суурь дүн **{_format_mnt(total)}**.", ""]
    for label in known or ranked:
        value, count = amounts[label]
        lines.append(f"- {label} · **{percentages[label]:.1f}%** · {_format_mnt(value)} · {count} байгууллага")
    lines.extend(("", f"**Яамны нийт төсвийн салбарын задаргаа.** {MISSING}."))
    if unavailable:
        lines.append(f"{', '.join(unavailable)}-ын тусдаа хувь. {MISSING}.")
    caveats = (
        "Байгууллагыг бүртгэсэн салбараар нь бүлэглэв. Яамны төв аппаратыг тусад нь харуулав. "
        "Салбар хоорондын шилжүүлэг давхар бүртгэгдсэн байж болно.",
        "Аялал жуулчлал, залуучуудын чиглэлийн тусдаа байгууллагын бүлэг энэ тайлангийн бүртгэлд байхгүй.",
    )
    chart = make_chart(
        "bars", f"{measure} · салбараар", "Салбар", ["Хамрагдсан дүнд эзлэх хувь (%)"],
        [ChartRow(label, (percentages[label],), (_format_mnt(amounts[label][0]), str(amounts[label][1])))
         for label in ranked],
        unit=PERCENT, columns=("Дүн", "Тайлангийн тоо"), subtitle=cutoff, source="Шилэн данс, маягт 1590",
    )
    ordered = sorted(selected, key=lambda item: (sectors[item.org_id] not in known, item.name))
    sources = tuple(_execution_source(item) for item in ordered)
    text = "\n".join(lines)
    return SqlResult(text, sources, caveats, summary=text, chart=chart)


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

    from .sql_execution_months import same_accounts

    usable_both = [org for org in before if usable(before[org]) and usable(after.get(org))]
    # One account in one year and two in the next is a change of reporting, not of the budget (2026-12-16).
    both = [org for org in usable_both if same_accounts(before[org], after[org])]
    other_accounts = sorted(after[org].name for org in usable_both if org not in both)
    left_out = sorted((after.get(org) or before[org]).name for org in set(before) | set(after) if org not in usable_both)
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
    if other_accounts:
        notes.append(f"Хоёр онд өөр данснуудаар тайлагнасан {len(other_accounts)} байгууллагыг харьцуулаагүй: "
                     + ", ".join(other_accounts) + ".")
    if left_out:
        notes.append(f"Аль нэг жилд тайлангүй эсвэл тайлан нь нийлбэрээ таардаггүй {len(left_out)} байгууллагыг "
                     "харьцуулаагүй: " + ", ".join(left_out) + ".")
    text = short + "\n\n" + "\n".join(notes)
    return SqlResult(text, (f"[Шилэн данс, маягт 1590 — төсвийн гүйцэтгэл, {year - 1}, {year}](https://shilendans.gov.mn)",),
                     summary=short + "\n" + notes[0])
