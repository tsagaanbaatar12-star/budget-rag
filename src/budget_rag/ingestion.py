from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable

from .config import DATA_ROOT, GLOSSARY_PATH, TRANSACTIONS_PATH, Settings
from .db import connect
from .embeddings import create_embedder
from .glossary import load_glossary
from . import recipients
from .recipients import base_key, canonical_recipient, loose_key, name_key
from .shilendans import MINISTRY_ID, MINISTRY_NAME
from .months import missing_months_before

GLOSSARY_PREFIX = "GLOSSARY::"


CORPUS = DATA_ROOT / "research_dataset_v2" / "data" / "processed" / "rag" / "corpus.jsonl"
TRANSACTIONS = TRANSACTIONS_PATH
BUDGET_FACTS = DATA_ROOT / "2026_tosviin_tovch.csv"
INVESTMENTS = DATA_ROOT / "investments" / "2026_soyol_horongo_oruulaltiin_tuuv.csv"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _amount_hundredths(value: str | None, *, million: bool = False) -> int | None:
    if value is None or not value.strip():
        return None
    try:
        amount = Decimal(value.replace(",", "").strip())
    except InvalidOperation as exc:
        raise ValueError(f"Мөнгөн дүн тоо биш байна: {value!r}") from exc
    if million:
        amount *= Decimal(1_000_000)
    scaled = amount * 100
    if scaled != scaled.to_integral_value():
        raise ValueError(f"Мөнгөн дүн 0.01 төгрөгийн нарийвчлалаас хэтэрлээ: {value!r}")
    return int(scaled)


def _csv_rows(path: Path) -> Iterable[tuple[int, dict[str, str]]]:
    if not path.is_file():
        raise FileNotFoundError(f"Оролтын файл олдсонгүй: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for csv_row, row in enumerate(csv.DictReader(handle), start=2):
            yield csv_row, row


def _needs_sync(connection: sqlite3.Connection, key: str, digest: str, model: str = "") -> bool:
    current = connection.execute(
        "SELECT sha256, embedding_model FROM sync_state WHERE dataset = ?", (key,)
    ).fetchone()
    return current is None or current["sha256"] != digest or current["embedding_model"] != model


def _mark_sync(connection: sqlite3.Connection, key: str, digest: str, model: str = "") -> None:
    connection.execute(
        "INSERT INTO sync_state(dataset, sha256, embedding_model, loaded_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(dataset) DO UPDATE SET sha256=excluded.sha256, "
        "embedding_model=excluded.embedding_model, loaded_at=excluded.loaded_at",
        (key, digest, model, datetime.now(timezone.utc).isoformat()),
    )


def _split_long_line(line: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    remaining = line.strip()
    while len(remaining) > max_chars:
        end = remaining.rfind(" ", 1, max_chars + 1)
        if end <= 0:
            end = max_chars
        pieces.append(remaining[:end].strip())
        remaining = remaining[max(0, end - 100):].strip()
    if remaining:
        pieces.append(remaining)
    return pieces


def _passages(text: str, max_chars: int = 650) -> list[str]:
    """Split long PDF pages into embedding-sized passages while retaining line context."""
    lines: list[str] = []
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            lines.extend(_split_long_line(cleaned, max_chars))
    if not lines:
        return [text.strip()] if text.strip() else []
    passages: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        added = len(line) + (1 if current else 0)
        if current and size + added > max_chars:
            passages.append("\n".join(current))
            carry = current[-1] if len(current[-1]) <= 240 and len(current[-1]) + len(line) + 1 <= max_chars else ""
            current = [carry] if carry else []
            size = len(carry)
            added = len(line) + (1 if current else 0)
        current.append(line)
        size += added
    if current:
        passages.append("\n".join(current))
    return passages


def _load_corpus(connection: sqlite3.Connection, settings: Settings, limit: int | None) -> tuple[int, bool]:
    digest = _sha256(CORPUS)
    scope = f"corpus:{limit if limit is not None else 'all'}"
    model = settings.embedding_model
    if not _needs_sync(connection, scope, digest, model):
        return connection.execute(
            f"SELECT COUNT(*) FROM evidence_chunks WHERE chunk_id NOT LIKE '{GLOSSARY_PREFIX}%'"
        ).fetchone()[0], False

    entries: list[dict] = []
    source_count = 0
    with CORPUS.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            if not raw_line.strip():
                continue
            entry = json.loads(raw_line)
            original = (entry.get("original_text") or entry.get("normalized_text") or "").strip()
            if not entry.get("chunk_id") or not original:
                continue
            source_count += 1
            passages = _passages(original)
            for part_index, passage in enumerate(passages, 1):
                item = dict(entry)
                item["_search_text"] = " ".join(passage.split())
                item["_body"] = passage
                item["_chunk_id"] = str(entry["chunk_id"]) if len(passages) == 1 else f"{entry['chunk_id']}::part{part_index}"
                entries.append(item)
            if limit is not None and source_count >= limit:
                break

    embedder = create_embedder(settings)
    vectors = embedder.documents([entry["_search_text"] for entry in entries])
    if len(vectors) != len(entries):
        raise RuntimeError("Embedding болон баримтын хэсгийн тоо таарахгүй байна.")
    connection.execute(f"DELETE FROM evidence_chunks WHERE chunk_id NOT LIKE '{GLOSSARY_PREFIX}%'")
    rows = []
    for entry, vector in zip(entries, vectors, strict=True):
        metadata = {key: value for key, value in entry.items() if not key.startswith("_") and key not in {"original_text", "normalized_text"}}
        rows.append(
            (
                str(entry["_chunk_id"]),
                entry["_body"],
                entry["_search_text"],
                json.dumps(metadata, ensure_ascii=False),
                vector.astype("float32").tobytes(),
                model,
            )
        )
    connection.executemany(
        "INSERT INTO evidence_chunks(chunk_id, body, search_text, metadata_json, embedding, embedding_model) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.execute("DELETE FROM sync_state WHERE dataset LIKE 'corpus:%'")
    _mark_sync(connection, scope, digest, model)
    return len(rows), True


def _load_glossary(connection: sqlite3.Connection, settings: Settings) -> tuple[int, bool]:
    """Embed each glossary row as one evidence chunk so RAG can find definitions.

    fiscal_period and budget_status are left empty on purpose: definitions are
    valid for every year, so year/status filters in retrieval.py never hide them.
    """
    if not GLOSSARY_PATH.is_file():
        return 0, False
    digest = _sha256(GLOSSARY_PATH)
    model = settings.embedding_model
    if not _needs_sync(connection, "glossary", digest, model):
        return connection.execute(
            f"SELECT COUNT(*) FROM evidence_chunks WHERE chunk_id LIKE '{GLOSSARY_PREFIX}%'"
        ).fetchone()[0], False
    entries = load_glossary(GLOSSARY_PATH)
    texts = [f"{entry.term}: {entry.explanation}\n{entry.example}" for entry in entries]
    vectors = create_embedder(settings).documents(texts) if entries else []
    connection.execute(f"DELETE FROM evidence_chunks WHERE chunk_id LIKE '{GLOSSARY_PREFIX}%'")
    rows = []
    for entry, text, vector in zip(entries, texts, vectors, strict=True):
        metadata = {
            "source_id": "GLOSSARY",
            "document_title": f"Нэр томьёоны толь — {entry.term}",
            "page_or_section": f"glossary.csv мөр {entry.row}",
            "source_url": entry.source_url,
            "local_file_path": str(GLOSSARY_PATH.relative_to(GLOSSARY_PATH.parents[2])),
            "content_type": "glossary",
            "fiscal_period": "",
            "budget_status": "",
            "notes": f"Эх сурвалж: {entry.source}. Жишээний тоо хийсвэр бөгөөд бодит төсвийн дүн биш.",
        }
        rows.append((
            f"{GLOSSARY_PREFIX}{entry.row}",
            text,
            " ".join(text.split()),
            json.dumps(metadata, ensure_ascii=False),
            vector.astype("float32").tobytes(),
            model,
        ))
    connection.executemany(
        "INSERT INTO evidence_chunks(chunk_id, body, search_text, metadata_json, embedding, embedding_model) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "glossary", digest, model)
    return len(rows), True


def _load_budget_facts(connection: sqlite3.Connection) -> tuple[int, bool]:
    digest = _sha256(BUDGET_FACTS)
    if not _needs_sync(connection, "budget_facts", digest):
        return connection.execute("SELECT COUNT(*) FROM budget_facts").fetchone()[0], False
    rows = []
    for csv_row, row in _csv_rows(BUDGET_FACTS):
        amount = _amount_hundredths(row.get("amount_mnt_million"), million=True)
        if amount is None:
            continue
        rows.append(
            (
                csv_row,
                row.get("status", ""),
                row.get("agency", ""),
                int(row.get("year", "0")),
                row.get("measure", ""),
                amount,
                row.get("source_url", ""),
                row.get("as_of", ""),
                row.get("note", ""),
            )
        )
    connection.execute("DELETE FROM budget_facts")
    connection.executemany(
        "INSERT INTO budget_facts(source_row, status, agency, fiscal_year, measure, amount_100th_mnt, source_url, as_of, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "budget_facts", digest)
    return len(rows), True


# The whole ministry portfolio's approved 2026 budget: 510,969.7 million MNT ("анх баталсан хууль",
# нийт зардал, 2026_tosviin_tovch.csv). No single payment by a portfolio organization can exceed it.
IMPOSSIBLE_PAYMENT_100TH_MNT = 510_969_700_000 * 100


def _load_transactions(connection: sqlite3.Connection) -> tuple[int, bool]:
    # Reload when the CSV changes OR the name/duplicate rules change (aliases live in
    # recipients.py, merging and duplicate logic in this file).
    # organizations.csv / report_months.csv are read only when they sit next to the
    # transactions file (the collector writes all three together).
    orgs_file, months_file = TRANSACTIONS.parent / "organizations.csv", TRANSACTIONS.parent / "report_months.csv"
    sources = [TRANSACTIONS] + [path for path in (orgs_file, months_file) if path.is_file()]
    rules = "".join(_sha256(Path(module)) for module in (__file__, recipients.__file__))
    digest = hashlib.sha256(("".join(_sha256(path) for path in sources) + rules).encode()).hexdigest()
    if not _needs_sync(connection, "transactions", digest):
        return connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], False
    orgs = _load_organizations(connection, orgs_file)
    month_rows = _load_report_months(connection, months_file)
    org_keys = {loose_key(org["org_name"]): org_id for org_id, org in orgs.items()}
    records: list[dict] = []
    # Case-only variants ("ЗГБНҮГазар" / "ЗГБНҮГАЗАР") get the first spelling seen.
    first_spelling: dict[str, str] = {}
    for csv_row, row in _csv_rows(TRANSACTIONS):
        amount = _amount_hundredths(row.get("amount_mnt"))
        if amount is None:
            continue
        raw_name = row.get("recipient_name", "")
        canonical = canonical_recipient(raw_name)
        canonical = first_spelling.setdefault(name_key(canonical), canonical)
        records.append({
            "csv_row": csv_row,
            "report_month": row.get("report_month", ""),
            "source_row_no": row.get("source_row_no", ""),
            "transaction_date": row.get("transaction_date", ""),
            "amount_100th_mnt": amount,
            "recipient_name": raw_name,
            "recipient_canonical": canonical,
            "transaction_description": row.get("transaction_description", ""),
            "source_url": row.get("source_url", ""),
            "duplicate_candidate": int(row.get("duplicate_candidate", "false").strip().lower() == "true"),
            "date_month_mismatch": int(row.get("report_month_date_mismatch", "false").strip().lower() == "true"),
            # Only in the collected file; the 2025 pilot CSV leaves them empty.
            "econ_code": row.get("econ_code", "") or "",
            "econ_name": row.get("econ_name", "") or "",
            "recipient_id": row.get("recipient_id", "") or "",
            # The pilot and ministry-only files have no org column: they are all the ministry.
            "org_id": int(row.get("org_id") or MINISTRY_ID),
        })
    unify_by_recipient_id(records)
    for record in records:
        org = orgs.get(record["org_id"], {})
        record["org_name"] = org.get("org_name", "")
        record["org_group"] = org.get("org_group", "")
        # Money sent to another portfolio organization (e.g. ministry -> sport committee).
        # Recognised by name only: register numbers have typing errors at the source.
        record["internal_transfer"] = int(loose_key(record["recipient_canonical"]) in org_keys)
        # One payment larger than the whole portfolio's yearly budget cannot be right; the
        # source has typing errors such as "14742197014742196". Kept and shown, never summed.
        record["amount_error"] = int(record["amount_100th_mnt"] > IMPOSSIBLE_PAYMENT_100TH_MNT)
    mark_duplicates(records, reported=_reported_by_org(month_rows, records))
    columns = list(records[0]) if records else []
    connection.execute("DELETE FROM transactions")
    connection.executemany(
        f"INSERT INTO transactions({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        [tuple(record[column] for column in columns) for record in records],
    )
    _mark_sync(connection, "transactions", digest)
    return len(records), True


def _load_organizations(connection: sqlite3.Connection, path: Path) -> dict[int, dict]:
    """Portfolio organizations from organizations.csv; without it, only the ministry."""
    rows = [row for _, row in _csv_rows(path)] if path.is_file() else []
    if not rows:
        rows = [{"org_id": MINISTRY_ID, "org_name": MINISTRY_NAME, "org_group": "Яам", "sector": "Соёл",
                 "location": "Улаанбаатар", "budget_governor": 1, "register_no": ""}]
    orgs = {int(row["org_id"]): row for row in rows}
    connection.execute("DELETE FROM organizations")
    connection.executemany(
        "INSERT INTO organizations(org_id, org_name, org_group, sector, location, budget_governor, register_no) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(org_id, row["org_name"], row["org_group"], row["sector"], row["location"],
          int(row["budget_governor"] or 0), row["register_no"] or "") for org_id, row in orgs.items()],
    )
    return orgs


def _load_report_months(connection: sqlite3.Connection, path: Path) -> list[dict]:
    rows = [row for _, row in _csv_rows(path)] if path.is_file() else []
    connection.execute("DELETE FROM report_months")
    connection.executemany(
        "INSERT OR REPLACE INTO report_months(org_id, report_month, status) VALUES (?, ?, ?)",
        [(int(row["org_id"]), row["report_month"], row["status"]) for row in rows],
    )
    return rows


def _reported_by_org(month_rows: list[dict], records: list[dict]) -> dict[int, set[str]]:
    """Same rule as db.reported_months, before the rows are in the database."""
    source = ([(int(r["org_id"]), r["report_month"]) for r in month_rows if r["status"] in ("submitted", "empty")]
              if month_rows else [(r["org_id"], r["report_month"]) for r in records])
    result: dict[int, set[str]] = {}
    for org_id, month in source:
        result.setdefault(org_id, set()).add(month)
    return result


def unify_by_recipient_id(records: list[dict]) -> None:
    """Merge "НИК" and "НИК ХХК" when both rows carry the same registration number.

    Two conditions, both required:
    - the same registration number, AND
    - the same name once case and a trailing company-type word are ignored.
    The register alone is NOT enough: Shilendans has typing errors (one number
    used for "Саммит компьютер технологи" and "Чингис хаан музей"). Such
    conflicts stay separate; `register_conflicts` lists them for a human.
    Within a group the most common spelling wins (ties: the longest).
    """
    groups: dict[tuple[str, str], Counter] = {}
    for record in records:
        if record["recipient_id"]:
            key = (record["recipient_id"], base_key(record["recipient_canonical"]))
            groups.setdefault(key, Counter())[record["recipient_canonical"]] += 1
    chosen = {key: max(names.items(), key=lambda item: (item[1], len(item[0])))[0] for key, names in groups.items()}
    for record in records:
        if record["recipient_id"]:
            record["recipient_canonical"] = chosen[(record["recipient_id"], base_key(record["recipient_canonical"]))]


def register_conflicts(records: list[dict]) -> dict[str, list[str]]:
    """Registration numbers used for names we did not merge (needs a human check)."""
    names: dict[str, set[str]] = {}
    for record in records:
        if record["recipient_id"] and not record["recipient_id"].startswith("person:"):
            names.setdefault(record["recipient_id"], set()).add(record["recipient_canonical"])
    return {rid: sorted(found) for rid, found in sorted(names.items()) if len(found) > 1}


def mark_duplicates(records: list[dict], reported: dict[int, set[str]] | None = None) -> None:
    """Decide which copies of a repeated payment are counted in totals.

    A group = rows flagged duplicate_candidate in the source that have the same
    date, amount, recipient and description. The first row is always counted.
    A later copy is either
    - a late payment for a missing month (late_payment_for = "YYYY-MM", counted), or
    - a duplicate (duplicate_of = first row's csv_row, left out of totals).
    A flagged row with no identical partner is counted normally. Answers warn
    about both cases and say how the total would change under the other reading.
    """
    if reported is None:  # months that have a report, per paying organization
        reported = _reported_by_org([], records)
    groups: dict[tuple, list[dict]] = {}
    for record in records:
        record["duplicate_of"] = None
        record["late_payment_for"] = None
        if not record["duplicate_candidate"]:
            continue
        key = (
            record.get("org_id", MINISTRY_ID),  # the same payment by two organizations is not a repeat
            record["transaction_date"],
            record["amount_100th_mnt"],
            record["recipient_canonical"],
            record["transaction_description"],
        )
        groups.setdefault(key, []).append(record)
    for first, *copies in groups.values():
        # Owner decision 2026-12-09: if the report(s) right before this month are
        # missing, a copy is probably the missing month's payment made late
        # (2024-08 report missing -> two rents paid on 2024-09-11). One copy per
        # missing month is counted; any further copy is a duplicate.
        missing = missing_months_before(first["report_month"], reported.get(first.get("org_id", MINISTRY_ID), set()))
        for number, record in enumerate(copies):
            if number < len(missing):
                record["late_payment_for"] = missing[number]
            else:
                record["duplicate_of"] = first["csv_row"]


def _load_investments(connection: sqlite3.Connection) -> tuple[int, bool]:
    digest = _sha256(INVESTMENTS)
    if not _needs_sync(connection, "investments", digest):
        return connection.execute("SELECT COUNT(*) FROM investments").fetchone()[0], False
    rows = []
    for csv_row, row in _csv_rows(INVESTMENTS):
        rows.append(
            (
                csv_row,
                row.get("record_type", ""),
                row.get("sector", ""),
                row.get("project_id", ""),
                row.get("project_name", ""),
                row.get("province_or_city", ""),
                row.get("soum_or_district", ""),
                _amount_hundredths(row.get("total_project_cost_mnt_million"), million=True),
                _amount_hundredths(row.get("funding_2026_mnt_million"), million=True),
                row.get("source_url", ""),
                row.get("source_status", ""),
            )
        )
    connection.execute("DELETE FROM investments")
    connection.executemany(
        "INSERT INTO investments(csv_row, record_type, sector, project_id, project_name, province_or_city, soum_or_district, total_cost_100th_mnt, funding_2026_100th_mnt, source_url, source_status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "investments", digest)
    return len(rows), True


def ingest_all(index_path: Path, settings: Settings, limit: int | None = None) -> dict[str, tuple[int, bool]]:
    if limit is not None and limit < 1:
        raise ValueError("--limit 1 буюу түүнээс их бүхэл тоо байна.")
    for path in (CORPUS, BUDGET_FACTS, TRANSACTIONS, INVESTMENTS):
        if not path.is_file():
            raise FileNotFoundError(f"Шаардлагатай өгөгдөл олдсонгүй: {path}")
    connection = connect(index_path, rebuild_if_outdated=True)
    try:
        with connection:
            return {
                "corpus": _load_corpus(connection, settings, limit),
                "glossary": _load_glossary(connection, settings),
                "budget_facts": _load_budget_facts(connection),
                "transactions": _load_transactions(connection),
                "investments": _load_investments(connection),
            }
    finally:
        connection.close()
