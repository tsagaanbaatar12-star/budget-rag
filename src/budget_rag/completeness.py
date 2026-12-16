"""Reporting completeness: how much of an organization's spending shows up as Shilendans payments.

Two Shilendans forms describe the same money from two sides:
- form 1590 (budget execution, filled from the treasury system) says how much an organization
  spent, by treasury account and economic code;
- form 1116 (filled by the organization) lists its payments over 5 million MNT.

Salaries are never in form 1116 (by law) and payments under 5M need not be, so 100% is not
expected. A low share, a large spending line with no payment reported, a missing month, or a
regular monthly payment that vanishes in an "empty" month are reasons to look closer
("нягтлах") — never proof that anything is wrong, and never called "suspicious".
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from .privacy import payment_description

# Spending codes: 21.. current, 22.. capital. Other lines (1.. income, 26.., 3.. balances and
# financing) are not spending. Checked on the ministry's 2025 report: its 21.. detail lines add up
# exactly to "НИЙТ ЗАРЛАГА" (7,075,728,586.03).
SPENDING_PREFIXES = ("21", "22")
# Wages (2101..) and the employer's social insurance (2102..) are excluded from form 1116 by law.
SALARY_PREFIXES = ("2101", "2102")
# Shilendans law 6.4.5: non-salary payments over 5 million MNT must be reported in form 1116.
MUST_REPORT_100TH_MNT = 5_000_000 * 100
# A spending line is flagged when it is so large that even equal monthly payments would each be over
# 5M (months covered x 5M, i.e. 60M for a full year) and still not one payment is reported. Smaller
# lines (electricity, water) are often paid in instalments under 5M, which need not be reported.
# Reported more than spent: flagged when the excess is at least 20M (the direct-purchase ceiling,
# Government resolution No. 02 of 2024-01-03) and at least 10%, to skip timing differences.
EXCESS_MIN_100TH_MNT = 20_000_000 * 100
EXCESS_MIN_SHARE = 1.10
# A "regular" payment: the same amount (over 5M) to the same recipient in at least this many months.
SERIES_MIN_MONTHS = 3


@dataclass
class CodeGap:
    econ_code: str
    econ_name: str
    executed_100th_mnt: int


@dataclass
class SeriesGap:
    recipient: str
    amount_100th_mnt: int
    month: str
    status: str  # what the org reported for that month: "empty" / "missing"


@dataclass
class Payment:
    month: str
    amount_100th_mnt: int
    recipient: str
    recipient_id: str
    description: str
    source_url: str
    doubtful: str = ""                    # why the amount may be wrong (doubtful_amounts), '' if not


# A treasury account ending "34410" is the payment account of the budget account with the same
# leading digits and the ending "34010" (owner, 2026-12-09): payments from it count as payments from
# the budget account. Other endings that look like pairs ("34401" / "34001", ...) are not verified.
PAYMENT_ACCOUNT_ENDINGS = {"34410": "34010"}

# Not spending (ingestion.non_spending_kind): left out of the comparison and named separately.
NON_SPENDING_NAMES = {"balance_return": "Үлдэгдэл буцаалт", "own_transfer": "Өөрийн данс хооронд шилжүүлэг",
                      "revenue_transfer": "Орлого төвлөрүүлэлт"}


def budget_account(account: str) -> str:
    """The budget account a payment account belongs to; any other account is returned unchanged."""
    budget_ending = PAYMENT_ACCOUNT_ENDINGS.get(account[-5:]) if len(account) == 12 and account.isdigit() else None
    return account[:-5] + budget_ending if budget_ending else account


@dataclass
class OrgYear:
    org_id: int
    org_name: str
    year: int
    executed_100th_mnt: int | None        # non-salary spending (form 1590); None = no execution report
    reported_100th_mnt: int               # form 1116 payments on the same treasury accounts (incl. ...34410)
    other_accounts_100th_mnt: int         # form 1116 payments on accounts form 1590 does not list
    execution_month: str = ""             # the 1590 report used (cumulative to this month)
    execution_url: str = ""
    code_gaps: list[CodeGap] = field(default_factory=list)
    series_gaps: list[SeriesGap] = field(default_factory=list)
    missing_months: list[str] = field(default_factory=list)
    empty_months: int = 0
    no_form: bool = False                 # the org publishes no form 1116 that year
    largest: list[Payment] = field(default_factory=list)  # biggest payments on the same accounts
    execution_ok: bool = True             # False: a 1590 account's lines do not add up to its own total
    non_spending_100th_mnt: dict[str, int] = field(default_factory=dict)  # by kind; not in "reported"
    payment_accounts_100th_mnt: int = 0   # part of "reported" paid from a payment account (...34410)
    doubtful_100th_mnt: int = 0           # part of "reported" whose amount may be wrong (doubtful_amounts)

    @property
    def share(self) -> float | None:
        """Reported / executed, or None when there is nothing (reliable) to compare."""
        if not self.execution_ok or not self.executed_100th_mnt or self.executed_100th_mnt <= 0:
            return None
        return self.reported_100th_mnt / self.executed_100th_mnt

    @property
    def excess_100th_mnt(self) -> int:
        """How much more was reported than spent (same accounts and months), when clearly more."""
        if self.share is None or self.share < EXCESS_MIN_SHARE:
            return 0
        excess = self.reported_100th_mnt - (self.executed_100th_mnt or 0)
        return excess if excess >= EXCESS_MIN_100TH_MNT else 0

    @property
    def needs_review(self) -> bool:
        return bool(self.no_form or self.missing_months or self.code_gaps or self.series_gaps
                    or self.excess_100th_mnt)

    @property
    def unreported_100th_mnt(self) -> int:
        """Money in large spending lines with no payment reported (or all of it, if no form)."""
        if self.no_form:
            return self.executed_100th_mnt or 0
        return sum(gap.executed_100th_mnt for gap in self.code_gaps)


def detail_lines(lines: list[dict]) -> set[int]:
    """line_no of the detail lines of ONE report's ONE treasury account (form 1590 rows as dicts).

    Shilendans uses two layouts:
    - with tree ids (recordId / parentId): a line is a detail line when no line names it as parent.
      Needed because parts sometimes come before their group line. Some reports list every line
      twice (same ids, same amounts): each record id counts once.
    - without ids (most 2023 reports): group lines either have 4-digit codes ("2108") or carry the
      code of their first part, which follows right after. So a 6-digit line is a detail line
      unless the next line has the same code. The same code may repeat in several programme
      blocks of one account; each block's line counts.
    - a flat list without ids, capital-letter totals or 4-digit codes (e.g. the sport committee's
      2025 report: one line per programme, the same code on consecutive lines): every line counts.
    Only 6-digit codes are detail lines, and never a line named in capitals ("УРСГАЛ ЗАРДАЛ",
    "НИЙТ ЗАРЛАГА"): those are totals, sometimes out of place. `check_account` tests the result.
    """
    ordered = sorted(lines, key=lambda row: int(row["line_no"]))
    parents = {row["parent_id"] for row in ordered if row.get("parent_id")}
    has_groups = any(_is_total_name(row.get("econ_name", "")) or len(row["econ_code"]) == 4 for row in ordered)
    result, seen = set(), set()
    for index, row in enumerate(ordered):
        code, name = row["econ_code"], row.get("econ_name", "")
        if len(code) != 6 or _is_total_name(name):
            continue
        if parents:
            record = row.get("record_id")
            if record and (record in parents or record in seen):
                continue
            seen.add(record)
        elif has_groups and index + 1 < len(ordered) and ordered[index + 1]["econ_code"] == code:
            continue
        result.add(int(row["line_no"]))
    return result


def _is_total_name(name: str) -> bool:
    return name.upper() == name and any(ch.isalpha() for ch in name)


_SPENDING_CODE = re.compile(r"(?<!\d)2[12]\d{4}(?!\d)")


def payment_code(econ_code: str, econ_name: str) -> str:
    """The economic code of a form 1116 payment. Some reports shift the columns: the code column
    holds a programme code ("80101") and the name column the economic code ("210101")."""
    for text in (econ_code, econ_name):
        found = _SPENDING_CODE.search(text or "")
        if found:
            return found.group()
    return econ_code


def _is_spending(code: str) -> bool:
    return code.startswith(SPENDING_PREFIXES)


def check_account(lines: list[dict], details: set[int]) -> str:
    """Do the detail lines add up to the report's own total? "match" / "mismatch" / "unchecked".

    The reference is the "НИЙТ ЗАРЛАГА" line, or (older layout without it) the 4-digit group lines.
    Amounts in tögrög (strings or numbers); a difference under 1 ₮ counts as a match.
    """
    def amount(row):
        return float(row["executed_to_date"])

    detail = sum(amount(r) for r in lines if int(r["line_no"]) in details and _is_spending(r["econ_code"]))
    totals = [amount(r) for r in lines if r.get("econ_name", "").strip().upper() == "НИЙТ ЗАРЛАГА"]
    groups = [amount(r) for r in lines if len(r["econ_code"]) == 4 and _is_spending(r["econ_code"])]
    if totals:
        reference = totals[0]
    elif groups:
        reference = sum(groups)
    else:
        return "unchecked"
    return "match" if abs(detail - reference) < 1 else "mismatch"


def _is_salary(code: str) -> bool:
    return code.startswith(SALARY_PREFIXES)


def yearly_budget(connection: sqlite3.Connection) -> dict[tuple[int, int], int]:
    """Each organization's whole budget for a year (form 1590, all its accounts): per account the larger
    of the approved and the spent "НИЙТ ЗАРЛАГА", or of its detail lines when the account has no total."""
    totals: dict[tuple[int, int, str], int] = {}
    details: dict[tuple[int, int, str], int] = defaultdict(int)
    for org, year, account, code, name, approved, executed, is_detail in connection.execute(
        "SELECT org_id, year, account, econ_code, econ_name, approved_year_100th_mnt, executed_100th_mnt, "
        "is_detail FROM budget_execution"
    ):
        key = (int(org), int(year), account)
        if (name or "").strip().upper() == "НИЙТ ЗАРЛАГА":
            totals[key] = max(totals.get(key, 0), int(approved), int(executed))
        elif is_detail and (code or "")[:1] in ("2", "3"):  # expenses and capital spending
            details[key] += max(int(approved), int(executed), 0)
    budget: dict[tuple[int, int], int] = defaultdict(int)
    for key in set(totals) | set(details):
        budget[key[:2]] += totals.get(key) or details.get(key, 0)
    return dict(budget)


PORTFOLIO_BUDGET_TEXT = "яамны багцын 2026 оны нийт төсөв 510,969.7 сая ₮"  # ingestion.IMPOSSIBLE_PAYMENT_100TH_MNT


def doubtful_amounts(connection: sqlite3.Connection) -> dict[int, str]:
    """csv_row -> why the published amount may be wrong (Mongolian), for
    - impossible amounts (amount_error: more than the whole portfolio's 2026 budget), and
    - payments larger than the payer's whole budget for that year (form 1590, all accounts): one payment
      cannot be more than everything the organization had (e.g. 96.2bn from a 2.2bn sport department).
    Owner (2026-12-09): answers keep such rows as published and say they may be wrong; the ML leaves them out."""
    budget = yearly_budget(connection)
    found = {}
    for csv_row, org, month, amount, error, kind in connection.execute(
        "SELECT csv_row, org_id, report_month, amount_100th_mnt, amount_error, non_spending FROM transactions"
    ):
        limit = budget.get((int(org), int(month[:4]))) if str(org).isdigit() else None
        if error:
            found[int(csv_row)] = f"{PORTFOLIO_BUDGET_TEXT}-өөс их"
        elif limit and int(amount) > limit and not kind:  # a transfer can move money saved over years
            found[int(csv_row)] = f"төлсөн байгууллагын тэр оны бүх төсөв {_million(limit)}-аас их"
    return found


def org_years(connection: sqlite3.Connection, year: int | None = None, org_id: int | None = None) -> list[OrgYear]:
    """One OrgYear per organization and year that has execution data or transaction reports."""
    names = dict(connection.execute("SELECT org_id, org_name FROM organizations"))
    where, params = "1=1", []
    if year is not None:
        where += " AND year = ?"
        params.append(year)
    if org_id is not None:
        where += " AND org_id = ?"
        params.append(org_id)

    # Form 1590: detail lines of spending (codes 2...), salaries left out.
    execution: dict[tuple[int, int], dict] = {}
    for row in connection.execute(
        f"SELECT org_id, year, report_month, account, econ_code, econ_name, executed_100th_mnt, source_url, "
        f"account_check "
        f"FROM budget_execution WHERE {where} AND is_detail = 1 AND length(econ_code) = 6 "
        f"AND (econ_code LIKE '21%' OR econ_code LIKE '22%') ORDER BY line_no",
        params,
    ):
        key = (int(row[0]), int(row[1]))
        entry = execution.setdefault(key, {"month": row[2], "url": row[7], "accounts": set(), "codes": {},
                                           "ok": True})
        entry["accounts"].add(row[3])
        entry["ok"] = entry["ok"] and row[8] != "mismatch"
        if _is_salary(row[4]) or row[6] <= 0:
            continue
        code = entry["codes"].setdefault(row[4], [row[5], 0])
        code[1] += int(row[6])

    # Form 1116: counted payments by org, year, account and code.
    paid: dict[tuple[int, int], list[tuple[str, str, str, int, Payment]]] = defaultdict(list)
    tx_where = where.replace("year = ?", "substr(report_month, 1, 4) = ?")
    tx_params = [str(p) if i == 0 and year is not None else p for i, p in enumerate(params)]
    not_spent: dict[tuple[int, int], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    doubtful = doubtful_amounts(connection)  # kept as published, named in the review lines
    for csv_row, org, month, account, code, name, amount, recipient, recipient_id, description, url, kind in connection.execute(
        f"SELECT csv_row, org_id, report_month, payer_account, econ_code, econ_name, amount_100th_mnt, "
        f"recipient_canonical, recipient_id, transaction_description, source_url, non_spending FROM transactions "
        f"WHERE {tx_where} AND duplicate_of IS NULL",
        tx_params,
    ):
        if kind:  # e.g. unspent money sent back: form 1590 books it apart from expenses (261090)
            not_spent[(int(org), int(month[:4]))][kind] += int(amount)
            continue
        code = payment_code(code or "", name or "")
        if _is_salary(code):  # salaries and social insurance are left out on the form 1590 side too
            continue
        payment = Payment(month, int(amount), recipient, recipient_id or "", description, url,
                          doubtful.get(int(csv_row), ""))
        paid[(int(org), int(month[:4]))].append((month, account, code, int(amount), payment))

    # Report months: missing / empty / no form.
    months: dict[tuple[int, int], dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for org, month, status in connection.execute(
        f"SELECT org_id, report_month, status FROM report_months WHERE {tx_where}", tx_params
    ):
        months[(int(org), int(month[:4]))][status].append(month)

    result = []
    for key in sorted(set(execution) | set(paid) | set(months) | set(not_spent)):
        org, yr = key
        entry = execution.get(key)
        # Same period on both sides: form 1590 may end before December (e.g. 2026 through October).
        rows = [r for r in paid.get(key, []) if not entry or r[0] <= entry["month"]]
        accounts = entry["accounts"] if entry else set()
        # Older transaction files have no payer account: then every payment counts as matched.
        on_accounts = [r for r in rows if not r[1] or budget_account(r[1]) in accounts] if entry else []
        # A code gap needs no payment with that code on ANY account: some orgs pay through other
        # treasury accounts that form 1590 does not list and whose link is not verified.
        reported_by_code: dict[str, int] = defaultdict(int)
        for _, _, code, amount, _ in rows:
            reported_by_code[code] += amount
        status = months.get(key, {})
        item = OrgYear(
            org_id=org, org_name=names.get(org, str(org)), year=yr,
            executed_100th_mnt=sum(v[1] for v in entry["codes"].values()) if entry else None,
            reported_100th_mnt=sum(r[3] for r in on_accounts),
            other_accounts_100th_mnt=sum(r[3] for r in rows if r[1] and budget_account(r[1]) not in accounts)
            if entry else 0,
            execution_month=entry["month"] if entry else "", execution_url=entry["url"] if entry else "",
            missing_months=sorted(status.get("missing", [])),
            empty_months=len(status.get("empty", [])),
            no_form=bool(status.get("no_form")) and not status.get("submitted"),
            largest=[r[4] for r in sorted(on_accounts, key=lambda r: -r[3])[:3]],
            execution_ok=entry["ok"] if entry else True,
            non_spending_100th_mnt=dict(not_spent.get(key, {})),
            payment_accounts_100th_mnt=sum(r[3] for r in on_accounts if r[1] and r[1] not in accounts),
            doubtful_100th_mnt=sum(r[3] for r in on_accounts if r[4].doubtful),
        )
        if entry and entry["ok"] and not item.no_form:
            large = int(entry["month"][-2:]) * MUST_REPORT_100TH_MNT
            item.code_gaps = sorted(
                (CodeGap(code, name, amount) for code, (name, amount) in entry["codes"].items()
                 if amount >= large and not reported_by_code.get(code)),
                key=lambda gap: -gap.executed_100th_mnt,
            )
        item.series_gaps = series_gaps(connection, org, yr, status)
        result.append(item)
    return result


def series_gaps(connection: sqlite3.Connection, org_id: int, year: int,
                status: dict[str, list[str]] | None = None) -> list[SeriesGap]:
    """Months where a regular payment (same recipient and amount over 5M in 3+ months) is absent
    and the org reported the month as "empty" or did not report it at all. A month whose payment
    was counted as paid late (ingestion.mark_duplicates) is not a gap: the report was right."""
    if status is None:
        status = defaultdict(list)
        for month, state in connection.execute(
            "SELECT report_month, status FROM report_months WHERE org_id = ? AND report_month LIKE ?",
            (org_id, f"{year}-%"),
        ):
            status[state].append(month)
    quiet = {month: state for state in ("empty", "missing") for month in status.get(state, [])}
    if not quiet:
        return []
    series: dict[tuple[str, int], set[str]] = defaultdict(set)
    for recipient, amount, month in connection.execute(
        "SELECT recipient_canonical, amount_100th_mnt, report_month FROM transactions "
        "WHERE org_id = ? AND report_month LIKE ? AND amount_100th_mnt > ?",
        (org_id, f"{year}-%", MUST_REPORT_100TH_MNT),
    ):
        series[(recipient, int(amount))].add(month)
    paid_late = {tuple(row) for row in connection.execute(
        "SELECT recipient_canonical, amount_100th_mnt, late_payment_for FROM transactions "
        "WHERE org_id = ? AND late_payment_for IS NOT NULL", (org_id,))}
    gaps = []
    for (recipient, amount), seen in series.items():
        if len(seen) < SERIES_MIN_MONTHS:
            continue
        first, last = min(seen), max(seen)
        gaps += [SeriesGap(recipient, amount, month, state) for month, state in sorted(quiet.items())
                 if first < month < last and month not in seen and (recipient, amount, month) not in paid_late]
    return gaps


def review_list(connection: sqlite3.Connection, year: int | None = None) -> list[OrgYear]:
    """Org-years with a reporting gap, the largest possibly unreported money first."""
    items = [item for item in org_years(connection, year) if item.needs_review]
    return sorted(items, key=lambda i: (-max(i.unreported_100th_mnt, i.excess_100th_mnt),
                                        -len(i.missing_months), -len(i.series_gaps)))


# ---------------------------------------------------------------- wording (Mongolian)

def _million(value_100th_mnt: int) -> str:
    return f"{value_100th_mnt / 100_000_000:,.1f} сая ₮"


def coverage_sentence(item: OrgYear) -> str:
    """'Spent X (form 1590), reported Y (Z%)' — the core fact, with the 1590 report it came from."""
    if item.executed_100th_mnt is None:
        text = f"{item.year} оны төсвийн гүйцэтгэлийн тайлан (маягт 1590) санд алга"
        if item.no_form:
            return text + (". Гүйлгээний тайлан (маягт 1116) ч алга. Шилэн дансны төсвийн байгууллагын "
                           "бүлэгт маягтгүй — төрийн өмчит үйлдвэрийн газар зэрэг бол өөр бүлгээр тайлагнадаг байж болно.")
        return text + "."
    month = item.execution_month[-2:].lstrip("0")
    if not item.execution_ok:
        return (f"{item.year} оны гүйцэтгэлийн тайлан (маягт 1590, {month}-р сар хүртэл)-гийн мөрүүд өөрийнх нь "
                "\"НИЙТ ЗАРЛАГА\"-тай таарахгүй байгаа тул тайлагнасан гүйлгээтэй харьцуулаагүй.")
    text = (f"{item.year} оны цалингаас бусад гүйцэтгэл (маягт 1590, {month}-р сар хүртэл) "
            f"{_million(item.executed_100th_mnt)}. ")
    if item.no_form:
        return text + "Гүйлгээний тайлан (маягт 1116) нийтлээгүй."
    share = item.share
    text += (f"Үүнээс ижил дансаар Шилэн дансны гүйлгээгээр {_million(item.reported_100th_mnt)}"
             + (f" ({share:.0%})" if share is not None else "") + " тайлагнасан")
    if item.payment_accounts_100th_mnt:
        text += (f" (үүнд төсвийн дансны …34410 төлбөрийн данснаас {_million(item.payment_accounts_100th_mnt)})")
    if item.other_accounts_100th_mnt:
        text += f". Үүнээс гадна маягт 1590-д байхгүй данснаас {_million(item.other_accounts_100th_mnt)} төлсөн"
    return text + "."


def excess_sentence(item: OrgYear) -> str:
    """Why reported payments can exceed spending: possible causes only, never a judgement."""
    causes = ("эх сурвалжид дүн буруу бичигдсэн, зардлыг өөр ангиллаар (жишээ нь цалин) тайлагнасан, эсвэл "
              "зарлага биш гүйлгээ (зээл олгох, андуурч орсон мөнгийг буцаах) байж болно")
    if item.doubtful_100th_mnt >= item.excess_100th_mnt:
        causes = (f"үүний {_million(item.doubtful_100th_mnt)} нь дүн алдаатай бичигдсэн байж болзошгүй гүйлгээ "
                  "(байгууллагын жилийн бүх төсвөөс их), Шилэн дансанд нийтэлснээр нь харуулав")
    elif item.payment_accounts_100th_mnt >= item.excess_100th_mnt:
        # Without the payment account the org-year would not be over: that account probably also pays
        # money that is not in this budget account (e.g. event funding from elsewhere). Not verified.
        causes = (f"үүний {_million(item.payment_accounts_100th_mnt)}-ийг …34410 төлбөрийн данснаас төлсөн. "
                  "Энэ данс төсвийн дансны мөнгөөс гадна өөр эх үүсвэрийн (жишээ нь тусгай арга хэмжээний "
                  "санхүүжилт) мөнгийг төлдөг байж болно. Мөн " + causes)
    return f"Тайлагнасан гүйлгээ гүйцэтгэлээс {_million(item.excess_100th_mnt)}-өөр ИХ — {causes}."


def describe(item: OrgYear, display_name=lambda name, recipient_id="": name) -> list[str]:
    """Bullet lines for the review list. `display_name` hides private individuals."""
    lines = [coverage_sentence(item)]
    if item.code_gaps:
        gaps = ", ".join(f"{g.econ_code} {g.econ_name} — {_million(g.executed_100th_mnt)}" for g in item.code_gaps[:5])
        more = f" … +{len(item.code_gaps) - 5}" if len(item.code_gaps) > 5 else ""
        lines.append("Сар бүр тэнцүү төлсөн ч төлбөр бүр 5 саяас давах хэмжээний зардалтай боловч нэг ч "
                     f"гүйлгээ тайлагнаагүй ангилал: {gaps}{more}")
    if item.excess_100th_mnt:
        lines.append(excess_sentence(item) + " Хамгийн том гүйлгээ:")
        lines += [f"  {p.month} — {_million(p.amount_100th_mnt)} — {display_name(p.recipient, p.recipient_id)}: "
                  f"\"{payment_description(p.description, p.recipient, p.recipient_id)}\" ({p.source_url})"
                  + (f" ⚠ дүн алдаатай байж болзошгүй: {p.doubtful}" if p.doubtful else "") for p in item.largest]
    if item.missing_months:
        lines.append(f"Гүйлгээний тайлангүй сар: {', '.join(item.missing_months)}")
    if item.series_gaps:
        gaps = ", ".join(
            f"{g.month} ({'хоосон тайлан' if g.status == 'empty' else 'тайлангүй'}): {display_name(g.recipient)} "
            f"{_million(g.amount_100th_mnt)}" for g in item.series_gaps[:5])
        lines.append(f"Сар бүр төлдөг төлбөр алга болсон сар: {gaps}")
    for kind, amount in item.non_spending_100th_mnt.items():
        lines.append(f"{NON_SPENDING_NAMES.get(kind, kind)} {_million(amount)} — зарлага биш тул харьцуулалтад оруулаагүй")
    if item.other_accounts_100th_mnt:
        lines.append("Маягт 1590-д байхгүй дансны гүйлгээ: дансны дугаар буруу бичигдсэн, эсвэл төсвийн дансны "
                     "холбоо нь баталгаажаагүй өөр дансаар төлсөн байж болно — эдгээрийг харьцуулалтад оруулаагүй")
    if item.execution_url:
        lines.append(f"Эх сурвалж: {item.execution_url}")
    return lines


DISCLAIMER = ("Цалинг хуулиар, 5 саяас бага төлбөрийг заавал тайлагнадаггүй тул 100% байх албагүй. "
              "Энэ жагсаалт тайлагналтыг нягтлах шаардлагатайг л харуулна. Зөрчил гэсэн үг БИШ.")
