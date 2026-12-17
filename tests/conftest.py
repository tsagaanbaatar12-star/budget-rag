"""Shared test helpers.

Tests never read data/ (it is not in git). Instead they write a tiny CSV with
the same columns as transactions_2025.csv and load it through the real
ingestion code, so the whole path CSV -> SQLite -> SQL answer is tested.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from budget_rag import ingestion
from budget_rag.db import connect

COLUMNS = [
    "report_month", "source_row_no", "transaction_date", "amount_mnt", "currency_unit",
    "recipient_name", "transaction_description", "source_url", "duplicate_candidate",
    "report_month_date_mismatch", "org_id", "org_name", "econ_code", "econ_name", "payer_account",
    "date_blank",
]
MINISTRY = {"org_id": 4076, "org_name": "Соёл, спорт, аялал жуулчлал, залуучуудын яам", "org_group": "Яам"}


@pytest.fixture(autouse=True)
def no_supabase(monkeypatch: pytest.MonkeyPatch):
    """Tests never send counts to Supabase, even when the owner's .env has SUPABASE_URL."""
    from budget_rag import usage

    monkeypatch.setattr(usage, "supabase_target", lambda: None)


@pytest.fixture(autouse=True)
def no_real_budget_files(monkeypatch: pytest.MonkeyPatch):
    """The original laws and annex versions saved under data/ never reach a test's own index."""
    from budget_rag import investment_versions

    monkeypatch.setattr(ingestion, "ORIGINAL_LAWS", {})
    monkeypatch.setattr(investment_versions, "VERSIONS", ())


def tx(month: str, amount: str, recipient: str, *, duplicate: bool = False, row_no: str = "1",
       org_id: int | str = "", econ_code: str = "", account: str = "", description: str = "test",
       date_blank: bool = False, econ_name: str = "") -> dict[str, str]:
    """One fake transaction row with sensible defaults."""
    return {
        "report_month": month,
        "source_row_no": row_no,
        "transaction_date": f"{month}-15",
        "amount_mnt": amount,
        "currency_unit": "MNT",
        "recipient_name": recipient,
        "transaction_description": description,
        "source_url": f"https://shilendans.gov.mn/test?rm={month[-2:]}",
        "duplicate_candidate": "true" if duplicate else "false",
        "report_month_date_mismatch": "false",
        "org_id": str(org_id),  # "" = the old single-organization files (the ministry)
        "org_name": "",
        "econ_code": econ_code,
        "econ_name": econ_name,
        "payer_account": account,
        "date_blank": "true" if date_blank else "false",
    }


def execution_row(org_id: int, year: int, line_no: int, code: str, executed: str, *, account: str = "A1",
                  record_id: str = "", parent_id: str = "", month: int = 12, name: str = "", approved: str = "") -> dict:
    """One form 1590 line (budget execution, cumulative to `month`); the approved budget equals `executed`
    unless `approved` is given."""
    return {"org_id": org_id, "year": year, "report_month": f"{year}-{month:02d}", "line_no": line_no,
            "account": account, "econ_code": code, "econ_name": name or code, "record_id": record_id,
            "parent_id": parent_id, "approved_year": approved or executed, "approved_to_date": approved or executed,
            "executed_to_date": executed, "source_url": f"https://shilendans.gov.mn/test?rf=1590&org={org_id}",
            "data_id": 1}


def org(org_id: int, name: str, group: str = "Соёлын харьяа") -> dict:
    return {"org_id": org_id, "org_name": name, "org_group": group}


@pytest.fixture
def load_transactions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Return a function: rows -> open SQLite connection with those rows loaded."""

    def _load(rows: list[dict[str, str]], *, orgs: list[dict] | None = None, months: list[tuple] | None = None,
              execution: list[dict] | None = None):
        """orgs / months (org_id, "YYYY-MM", status) / execution (form 1590 rows, see execution_row)
        imitate organizations.csv / report_months.csv / execution_1590.csv."""
        csv_path = tmp_path / "transactions.csv"
        _write(csv_path, COLUMNS, rows)
        if orgs:
            fields = ["org_id", "org_name", "org_group", "sector", "location", "budget_governor", "register_no"]
            _write(tmp_path / "organizations.csv", fields,
                   [{"sector": "Соёл", "location": "Улаанбаатар", "budget_governor": 3, "register_no": "", **o}
                    for o in orgs])
        if months:
            _write(tmp_path / "report_months.csv", ["org_id", "report_month", "status"],
                   [dict(zip(["org_id", "report_month", "status"], m)) for m in months])
        if execution:
            from budget_rag.shilendans import EXECUTION_FIELDS
            _write(tmp_path / "execution_1590.csv", EXECUTION_FIELDS, execution)
        monkeypatch.setattr(ingestion, "TRANSACTIONS", csv_path)
        connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
        with connection:
            ingestion._load_transactions(connection)
            ingestion._load_execution(connection)
        return connection

    return _load


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
