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
    "report_month_date_mismatch",
]


def tx(month: str, amount: str, recipient: str, *, duplicate: bool = False, row_no: str = "1") -> dict[str, str]:
    """One fake transaction row with sensible defaults."""
    return {
        "report_month": month,
        "source_row_no": row_no,
        "transaction_date": f"{month}-15",
        "amount_mnt": amount,
        "currency_unit": "MNT",
        "recipient_name": recipient,
        "transaction_description": "test",
        "source_url": f"https://shilendans.gov.mn/test?rm={month[-2:]}",
        "duplicate_candidate": "true" if duplicate else "false",
        "report_month_date_mismatch": "false",
    }


@pytest.fixture
def load_transactions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Return a function: rows -> open SQLite connection with those rows loaded."""

    def _load(rows: list[dict[str, str]]):
        csv_path = tmp_path / "transactions.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        monkeypatch.setattr(ingestion, "TRANSACTIONS", csv_path)
        connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
        with connection:
            ingestion._load_transactions(connection)
        return connection

    return _load
