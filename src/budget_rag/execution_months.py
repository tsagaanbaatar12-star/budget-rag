"""Monthly form 1590 reports: every published cut-off, with its three amounts kept apart.

    D  approved_year      the year's approved budget
    E  approved_to_date   the part of it planned from January to the report month (the period plan)
    F  executed_to_date   spent from January to the report month

`collect-execution-months` saves the reports as published (execution_1590_status.csv, execution_1590_monthly.csv).
Here each treasury account is checked against its own "НИЙТ ЗАРЛАГА" line and loaded beside, never into,
`budget_execution`, which keeps one report per year. All amounts are cumulative: two months are never added.

A cell is a number ("v"), a reported zero ("0"), blank ("b") or something else ("x"). Blank and unreadable cells
stay NULL, so an answer can say that the plan was not published instead of showing 0.
"""
from __future__ import annotations

import csv
import hashlib
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path

from .completeness import SPENDING_PREFIXES, detail_lines
from .config import TRANSACTIONS_PATH

STATUS_CSV = TRANSACTIONS_PATH.parent / "execution_1590_status.csv"
LINES_CSV = TRANSACTIONS_PATH.parent / "execution_1590_monthly.csv"
AMOUNTS = ("approved_year", "approved_to_date", "executed_to_date")
TOTAL_NAME = "НИЙТ ЗАРЛАГА"

# Why an account's figures are not used, in words a citizen can read.
NO_TOTAL_MISMATCH = "нийт дүнгийн мөргүй, задаргаа нь бүлгийн дүнтэй таарахгүй"
NEGATIVE = "зарлагын нийлбэр сөрөг"
UNREADABLE = "зарлагын дүн тоо биш эсвэл хоосон"
NO_SPENDING = "зарлагын мөр нийтлээгүй"
TOTAL_DIFFERS = "задаргааны нийлбэр «НИЙТ ЗАРЛАГА»-аас зөрдөг, тайлангийн өөрийн нийт дүнг авав"


def read_amount(text: str) -> tuple[int | None, str]:
    """Hundredths of a tögrög and the state of the cell."""
    text = (text or "").strip()
    if not text:
        return None, "b"
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None, "x"
    if not value.is_finite():
        return None, "x"
    hundredths = int((value * 100).to_integral_value(rounding="ROUND_HALF_UP"))
    return hundredths, "v" if hundredths else "0"


@dataclass(frozen=True)
class Account:
    basis: str        # "total", "lines", "rejected", "none" (no spending lines at all)
    reason: str
    amounts: tuple[int | None, int | None, int | None]
    states: str


def check_account(lines: list[dict], details: set[int]) -> Account:
    """The account's approved budget, period plan and spending, or why they cannot be used.

    Same rule as `sql_execution.execution_by_org`: the report's own total line first, else the spending lines
    when they add up to the 4-digit groups."""
    read = {int(row["line_no"]): [read_amount(row[name]) for name in AMOUNTS] for row in lines}

    def is_spending(row: dict) -> bool:
        return row["econ_code"].startswith(SPENDING_PREFIXES)

    parts = [read[int(row["line_no"])] for row in lines if int(row["line_no"]) in details and is_spending(row)]
    groups = [read[int(row["line_no"])] for row in lines if len(row["econ_code"]) == 4 and is_spending(row)]
    total = next((read[int(row["line_no"])] for row in lines if row["econ_name"].strip().upper() == TOTAL_NAME), None)

    def added(cells: list, column: int) -> tuple[int | None, str]:
        states = {cell[column][1] for cell in cells}
        if "x" in states:
            return None, "x"
        numbers = [cell[column][0] for cell in cells if cell[column][0] is not None]
        if not numbers:
            return None, "b"
        return sum(numbers), "v" if any(numbers) else "0"

    spent = sum(cell[2][0] or 0 for cell in parts)
    if total is not None:
        amounts, states = tuple(cell[0] for cell in total), "".join(cell[1] for cell in total)
        if amounts[2] is None:
            return Account("rejected", UNREADABLE, amounts, states)
        return Account("total", TOTAL_DIFFERS if parts and abs(spent - amounts[2]) >= 100 else "", amounts, states)
    if not parts:
        return Account("none", NO_SPENDING, (None, None, None), "bbb")
    columns = [added(parts, column) for column in range(3)]
    amounts, states = tuple(cell[0] for cell in columns), "".join(cell[1] for cell in columns)
    if amounts[2] is None:
        return Account("rejected", UNREADABLE, amounts, states)
    if groups and abs(sum(cell[2][0] or 0 for cell in groups) - spent) >= 100:
        return Account("rejected", NO_TOTAL_MISMATCH, amounts, states)
    if amounts[2] < 0 or (amounts[0] or 0) < 0:
        return Account("rejected", NEGATIVE, amounts, states)
    return Account("lines", "", amounts, states)


def _rows(path: Path):
    with path.open(encoding="utf-8", newline="") as handle:
        yield from csv.DictReader(handle)


def load(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Replace the monthly tables from the two CSVs. Returns the number of submitted reports."""
    from .ingestion import _mark_sync, _needs_sync, _sha256

    def count() -> int:
        return connection.execute("SELECT COUNT(*) FROM execution_reports WHERE status = 'submitted'").fetchone()[0]

    if not (STATUS_CSV.is_file() and LINES_CSV.is_file()):
        return count(), False
    digest = hashlib.sha256((_sha256(STATUS_CSV) + _sha256(LINES_CSV) + _sha256(Path(__file__))).encode()).hexdigest()
    if not _needs_sync(connection, "execution_months", digest):
        return count(), False
    for table in ("execution_lines", "execution_accounts", "execution_reports", "execution_names"):
        connection.execute(f"DELETE FROM {table}")
    connection.executemany(
        "INSERT INTO execution_reports(org_id, report_month, status, data_id, submitted_at, submissions, line_count, "
        "source_url, checked_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(int(r["org_id"]), r["report_month"], r["status"], int(r["data_id"]) if r["data_id"] else None,
          r["submitted_at"], int(r["submissions"] or 0), int(r["line_count"] or 0), r["source_url"], r["checked_on"])
         for r in _rows(STATUS_CSV)])
    names: dict[str, int] = {}
    # merge_csv keeps the file sorted by month, organization and line: one report is in memory at a time.
    for (month, org), report in groupby(_rows(LINES_CSV), key=lambda r: (r["report_month"], int(r["org_id"]))):
        accounts: dict[str, list[dict]] = defaultdict(list)
        for row in report:
            accounts[row["account"]].append(row)
        for account, lines in accounts.items():
            details = detail_lines(lines)
            checked = check_account(lines, details)
            connection.execute(
                "INSERT INTO execution_accounts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (org, month, account, checked.basis, checked.reason, *checked.amounts, checked.states))
            kept = []
            for row in lines:
                line_no = int(row["line_no"])
                is_detail = line_no in details and row["econ_code"].startswith(SPENDING_PREFIXES)
                if not (is_detail or row["econ_name"].strip().upper() == TOTAL_NAME):
                    continue
                cells = [read_amount(row[name]) for name in AMOUNTS]
                if row["econ_name"] not in names:
                    names[row["econ_name"]] = len(names) + 1
                    connection.execute("INSERT INTO execution_names(id, name) VALUES (?, ?)",
                                       (names[row["econ_name"]], row["econ_name"]))
                kept.append((org, month, line_no, account, row["econ_code"], names[row["econ_name"]], int(is_detail),
                             *(cell[0] for cell in cells), "".join(cell[1] for cell in cells)))
            connection.executemany("INSERT INTO execution_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", kept)
    _mark_sync(connection, "execution_months", digest)
    return count(), True
