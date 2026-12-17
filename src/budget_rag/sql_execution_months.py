"""Answers from form 1590's monthly reports: the plan to date, one month's spending, the same cut-off in two years.

The amounts of a report run from January to its month, so reports are never added. One month's spending is the
difference of two successive reports, and only for organizations whose two reports use the same accounts.
Two years are compared only between the same kinds of account: some organizations publish one account in one year and
two in the next (Сүхбаатар district's sport committee: 27.7M to 2025-11, 436.7M to 2026-11), which is not growth.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from .sql_common import SqlResult, _format_mnt
from .sql_execution import EXECUTION_SOURCE, OrgExecution, _execution_source, execution_by_org

if TYPE_CHECKING:
    from .planner import ExecutionCutoffPlan

MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"
PORTFOLIO = "Яамны багцын байгууллагууд"
_STATUS = {"missing": "тайлан нийтлэгдээгүй", "no_form": "маягт олдоогүй", "empty": "хоосон тайлан илгээсэн",
           "error": "портал хариу өгөөгүй тул төлөв тодорхойгүй"}


@dataclass(frozen=True)
class CutoffComparisonPlan:
    """The same January-to-month window of two years."""
    first_year: int
    second_year: int
    month: int
    org_id: int | None
    org_name: str
    measure: str  # "spent" or "rate"


def at_month(connection: sqlite3.Connection, period: str, org_id: int | None = None) -> dict[int, OrgExecution]:
    """{org_id: its report cut off at `period`}, "YYYY-MM". The yearly table answers for a month the monthly
    collection does not hold."""
    found: dict[int, OrgExecution] = {}
    for row in connection.execute(
        "SELECT r.org_id, o.org_name, r.source_url, a.* FROM execution_reports r "
        "JOIN execution_accounts a ON a.org_id = r.org_id AND a.report_month = r.report_month "
        "LEFT JOIN organizations o ON o.org_id = r.org_id "
        "WHERE r.report_month = ? AND r.status = 'submitted' AND (? IS NULL OR r.org_id = ?) "
        "ORDER BY r.org_id, a.account", (period, org_id, org_id)):
        item = found.setdefault(row["org_id"], OrgExecution(
            row["org_id"], row["org_name"] or str(row["org_id"]), period, row["source_url"], planned=0))
        if row["basis"] == "none":
            continue
        approved, planned, executed = (row[name] for name in (
            "approved_year_100th_mnt", "approved_to_date_100th_mnt", "executed_100th_mnt"))
        if row["basis"] == "rejected" or approved is None or executed is None:
            item.skipped_accounts += 1
            item.reasons += (row["reason"] or "батлагдсан төсөв эсвэл гүйцэтгэл нь тоогоор нийтлэгдээгүй",)
            continue
        if row["basis"] == "lines" and not (approved or executed):
            continue
        item.approved += approved
        item.executed += executed
        item.planned = None if planned is None or item.planned is None else item.planned + planned
        item.summed_accounts += row["basis"] == "lines"
        item.used_accounts += 1
        item.accounts += (row["account"],)
    if not found:
        found = {item.org_id: item for item in execution_by_org(connection, int(period[:4]), org_id=org_id)
                 if item.report_month == period}
    return found


def usable(item: OrgExecution | None) -> bool:
    return bool(item and item.used_accounts and not item.skipped_accounts and item.approved >= 0 and item.executed >= 0)


def same_accounts(first: OrgExecution, second: OrgExecution) -> bool:
    """The last five digits name the kind of account ("34010" budget, "35009" own income …); the digits before them
    may change between years. A blank account name cannot be matched."""
    kinds = [sorted(account[-5:] for account in item.accounts) for item in (first, second)]
    return kinds[0] == kinds[1] and all(kinds[0])


def report_state(connection: sqlite3.Connection, org_id: int, period: str) -> str:
    """Why a month has no report, in the portal's own terms; "" when it was never asked for."""
    row = connection.execute("SELECT status, checked_on FROM execution_reports WHERE org_id = ? AND report_month = ?",
                             (org_id, period)).fetchone()
    if row is None or row["status"] not in _STATUS:
        return ""
    return f"{period}: {_STATUS[row['status']]} ({row['checked_on']}-нд шалгасан)"


def plan_to_date(items: list[OrgExecution]) -> str:
    """How spending stands against the plan for the same months, when every report publishes that plan."""
    if not items or any(item.planned is None for item in items):
        return ""
    planned, spent = sum(item.planned for item in items), sum(item.executed for item in items)
    if planned <= 0:
        return ""
    text = f"Мөн хугацааны төлөвлөгөө **{_format_mnt(planned)}**, биелэлт **{Decimal(spent) * 100 / planned:.1f}%**"
    gap = planned - spent
    if gap:
        text += f". Төлөвлөснөөс {_format_mnt(abs(gap))} {'бага' if gap > 0 else 'их'} зарцуулсан"
    return text + "."


def _scope(plan_org: int | None, items: dict[int, OrgExecution]) -> str:
    return PORTFOLIO if plan_org is None else next(iter(items.values())).name


def month_spending(connection: sqlite3.Connection, plan: ExecutionCutoffPlan) -> SqlResult | None:
    """One month's spending from two successive cumulative reports; None when the index has no such pair."""
    period = f"{plan.year}-{plan.month:02d}"
    current = {org: item for org, item in at_month(connection, period, plan.org_id).items() if usable(item)}
    if plan.month == 1:
        before = {org: None for org in current}
    else:
        earlier = at_month(connection, f"{plan.year}-{plan.month - 1:02d}", plan.org_id)
        before = {org: item for org, item in earlier.items() if usable(item)}
    both = {org for org in current if org in before
            and (plan.month == 1 or (current[org].accounts and current[org].accounts == before[org].accounts))}
    # A smaller cumulative figure means the report was corrected: the difference is not that month's spending.
    corrected = {org for org in both if before[org] is not None and current[org].executed < before[org].executed}
    used = sorted(both - corrected, key=lambda org: current[org].name)
    if not used:
        return None
    spent = sum(current[org].executed - (before[org].executed if before[org] else 0) for org in used)
    total = connection.execute("SELECT COUNT(*) FROM organizations").fetchone()[0] if plan.org_id is None else 1
    who = f"{PORTFOLIO} ({len(used)}/{total})" if plan.org_id is None else current[used[0]].name
    how = ("1-р сарын тайлангийн дүн." if plan.month == 1 else
           f"{plan.month}-р сар хүртэлх өссөн дүнгээс {plan.month - 1}-р сар хүртэлх өссөн дүнг хасав.")
    short = f"**{who} · {plan.year} оны {plan.month}-р сарын зарцуулалт (маягт 1590)**\n\n**{_format_mnt(spent)}**. {how}"
    notes = []
    if plan.org_id is None and len(used) < total:
        notes.append(f"Хоёр сарын тайлан нь ижил данстай, шалгалтад тэнцсэн {len(used)} байгууллагыг л нэмэв. Бүх багцын дүн биш.")
    if corrected:
        notes.append(f"{len(corrected)} байгууллагын өссөн дүн өмнөх сараасаа буурсан (тайлангаа зассан байж болно) тул хасав.")
    if notes:
        short += " " + " ".join(notes)
    sources = [_execution_source(item) for org in used for item in (current[org], before[org]) if item is not None]
    detail = "\n".join(f"- {current[org].name}: "
                       f"{_format_mnt(current[org].executed - (before[org].executed if before[org] else 0))}" for org in used)
    return SqlResult(f"{short}\n\n{detail}" if plan.org_id is None else short, tuple(sources), summary=short)


def compare_cutoffs(connection: sqlite3.Connection, plan: CutoffComparisonPlan) -> SqlResult:
    """Spending to the same month of two years, over the organizations that can be used in both."""
    years = (plan.first_year, plan.second_year)
    reports = [at_month(connection, f"{year}-{plan.month:02d}", plan.org_id) for year in years]
    usable_both = [org for org in reports[0] if usable(reports[0][org]) and usable(reports[1].get(org))]
    both = sorted((org for org in usable_both if same_accounts(reports[0][org], reports[1][org])),
                  key=lambda org: reports[1][org].name)
    label = plan.org_name if plan.org_id is not None else PORTFOLIO
    if plan.org_id is not None and usable_both and not both:
        lines = [f"**{label} · 1–{plan.month}-р сарын өссөн зарцуулалт (маягт 1590)**", ""]
        for year, held in zip(years, reports):
            item = held[plan.org_id]
            lines.append(f"- {year}-{plan.month:02d}: {_format_mnt(item.executed)}, {item.used_accounts} данс "
                         f"({', '.join(account or 'дансны дугааргүй' for account in item.accounts)}).")
        lines.append("Хоёр тайлан өөр данснуудыг хамарсан тул өсөлт, бууралтыг бодоогүй.")
        return SqlResult("\n".join(lines), tuple(_execution_source(held[plan.org_id]) for held in reports))
    if not both:
        lines = [f"{MISSING}. {label}: {years[0]}, {years[1]} оны {plan.month}-р сар хүртэлх ашиглах боломжтой хоёр "
                 "тайлан хэрэгтэй."]
        for year, held in zip(years, reports):
            if plan.org_id is not None:
                period = f"{year}-{plan.month:02d}"
                item = held.get(plan.org_id)
                state = report_state(connection, plan.org_id, period)
                lines.append(f"- {state}." if state else f"- {period}: ашиглах боломжтой тайлан бий." if usable(item)
                             else f"- {period}: " + (
                    f"тайлан бий, дүнг ашиглах боломжгүй ({', '.join(item.reasons) or 'зарлагын нийт дүн алга'})."
                    if item else "тайлан санд алга."))
        sources = tuple(_execution_source(item) for held in reports for item in held.values())[:2]
        return SqlResult("\n".join(lines), sources or (EXECUTION_SOURCE,))
    sums = [(sum(held[org].approved for org in both), sum(held[org].executed for org in both)) for held in reports]
    counted = "" if plan.org_id is not None else f" · хоёр онд тайлагнасан ижил {len(both)} байгууллага"
    lines = [f"**{label} · 1–{plan.month}-р сарын өссөн зарцуулалт (маягт 1590){counted}**", ""]
    for year, (approved, spent) in zip(years, sums):
        rate = f", жилийн батлагдсан төсвийн {Decimal(spent) * 100 / approved:.1f}%" if approved else ""
        lines.append(f"- {year}-{plan.month:02d}: **{_format_mnt(spent)}**{rate}.")
    (approved_a, spent_a), (approved_b, spent_b) = sums
    if plan.measure == "rate" and approved_a and approved_b:
        gap = Decimal(spent_b) * 100 / approved_b - Decimal(spent_a) * 100 / approved_a
        lines.append(f"Гүйцэтгэлийн хувь **{abs(gap):.1f} нэгж хувиар {'өссөн' if gap >= 0 else 'буурсан'}**.")
    change = spent_b - spent_a
    percent = f" ({Decimal(change) * 100 / spent_a:+.1f}%)" if spent_a else ""
    lines.append(f"Зарцуулалт {years[0]} оны мөн үеэс **{_format_mnt(abs(change))} {'өссөн' if change >= 0 else 'буурсан'}**{percent}."
                 if change else "Зарцуулалт өөрчлөгдөөгүй.")
    plans = [plan_to_date([held[org] for org in both]) for held in reports]
    details = [f"{year}: {text}" for year, text in zip(years, plans) if text]
    notes = ["Хоёр тайлан хоёулаа оны эхнээс ижил сар хүртэлх дүн. Үнийн өсөлтийг тооцоогүй."]
    if plan.org_id is None:
        other = sorted(reports[1][org].name for org in usable_both if org not in both)
        if other:
            notes.append(f"Хоёр онд өөр данснуудаар тайлагнасан {len(other)} байгууллагыг хасав: " + ", ".join(other) + ".")
        left = {held[org].name for held in reports for org in held if org not in usable_both}
        if left:
            notes.append(f"Аль нэг онд тайлангүй эсвэл дүн нь шалгалтад тэнцээгүй {len(left)} байгууллагыг хасав: "
                         + ", ".join(sorted(left)) + ".")
    short = "\n".join(lines)
    sources = tuple(_execution_source(held[org]) for org in both for held in reports)
    return SqlResult("\n\n".join([short, *details]), sources, tuple(notes), summary=short)
