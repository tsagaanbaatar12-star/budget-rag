"""Figures printed in the National Audit Office's consolidated audits, one CSV row per figure.

audits/audited_facts.csv is read from the saved PDFs by audit_tables.py. A printed percentage is
kept as printed; a rate computed from the amounts is never stored here, so the two cannot be confused.
"""
from __future__ import annotations

import csv
import sqlite3

from .config import DATA_ROOT

FILE = DATA_ROOT / "audits" / "audited_facts.csv"
CORPUS_NAME = "national_audits.jsonl"  # the reports' pages for search, written by audit_tables.py
FIELDS = ("fiscal_year", "section", "code", "item", "measure", "unit", "value", "page", "note", "source_title",
          "source_url")


def load(connection: sqlite3.Connection) -> tuple[int, bool]:
    from .ingestion import _amount_hundredths, _mark_sync, _needs_sync, _sha256

    count = connection.execute("SELECT COUNT(*) FROM audited_facts").fetchone()[0]
    if not FILE.is_file() or not _needs_sync(connection, "audited_facts", digest := _sha256(FILE)):
        return count, False
    rows = []
    with FILE.open(encoding="utf-8", newline="") as handle:
        for number, row in enumerate(csv.DictReader(handle), 2):
            if row["unit"] not in {"mnt", "million_mnt", "percent"} or not row["source_url"].startswith("https://"):
                raise ValueError(f"{FILE.name} мөр {number}: нэгж эсвэл эх сурвалж буруу.")
            million = row["unit"] == "million_mnt"
            rows.append((int(row["fiscal_year"]), row["section"], row["code"], row["item"], row["measure"],
                         "mnt" if million else row["unit"], _amount_hundredths(row["value"], million=million),
                         int(row["page"]), row["note"], row["source_title"], row["source_url"]))
    connection.execute("DELETE FROM audited_facts")
    connection.executemany(
        "INSERT INTO audited_facts(fiscal_year, section, code, item, measure, unit, value_100th, page, note, "
        "source_title, source_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    _mark_sync(connection, "audited_facts", digest)
    return len(rows), True
