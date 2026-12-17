from __future__ import annotations

import csv
import hashlib
import re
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
from .law_originals import ORIGINAL_LAWS
from . import (audited_facts, budget_law, culture_statistics, execution_months, investment_annex, investment_versions,
               legal_corpus, national_revenue, population, recipients)
from .recipients import base_key, canonical_recipient, loose_key, name_key
from .shilendans import MINISTRY_ID, MINISTRY_NAME
from .months import shift_month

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


# 2 (2026-12-10): each chunk is embedded and searched with its document's title, period and section in front
# ("contextual chunk header"). A chunk alone ("Төсвийн нийт зардлын гүйцэтгэл 85.9 хувь …") does not say whose
# report it is; with the title the right document came first in 3 more of the 20 evaluation questions.
# 3 (2026-12-14): investment-annex parts carry the governor(s) whose projects they list (`governors`); the text
# that is embedded did not change, so no vector is made again.
CHUNK_FORMAT = 3

# The investment annexes list every governor's projects: 457 of their 515 page parts are other ministries' (H16,
# "Шинэ нисэх онгоцны буудал" got the transport minister's airports). A governor's heading is a run of capital-letter
# lines ending in "САЙД" or "ДАРГА", with its two totals after it ("ЗАМ, ТЭЭВРИЙН САЙД   1,234.5   678.9").
_CAPITAL_LINE = re.compile(r"([А-ЯӨҮЁ][А-ЯӨҮЁ ,]*?)(?:\s+[\d,.]+)*\s*")
_GOVERNOR_END = re.compile(r"(?:САЙД|ДАРГА)$")
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})*\.\d\b")  # a project or total row: "3,249.9"
# The superseded draft's title was taken from its first page's lines ("сая төгрөг — Анхны Сүүлийн 2026 онд — …").
_ANNEX_TITLES = {"superseded_draft_investment_annex": "2026 оны төсвийн хөрөнгө оруулалтын хавсралтын өмнөх төсөл"}


def annex_headings(text: str) -> tuple[list[str], bool]:
    """The governors' headings in one annex part, in order, and whether project rows come before the first one
    (they belong to the governor of the part before)."""
    headings: list[str] = []
    run: list[str] = []
    rows_before = False
    for line in text.splitlines():
        match = _CAPITAL_LINE.fullmatch(line.strip())
        if match:
            run.append(match[1].strip())
            if _GOVERNOR_END.search(run[-1]):
                headings.append(" ".join(run))
                run = []
            continue
        run = []
        if not headings and _AMOUNT.search(line):
            rows_before = True
    return headings, rows_before or not headings


def tag_governors(entries: list[dict]) -> None:
    """Give each investment-annex page part its governors (`governors`), walking each document in page order."""
    def order(entry: dict) -> tuple:
        page = re.search(r"(\d+)", str(entry.get("page_or_section") or ""))
        part = re.search(r"::part(\d+)$", entry["_chunk_id"])
        return str(entry.get("source_id")), int(page[1]) if page else 0, int(part[1]) if part else 0

    current: dict[str, str] = {}
    pages = [entry for entry in entries if "investment_annex" in str(entry.get("content_type") or "")
             and not str(entry.get("content_type")).startswith("derived")]
    for entry in sorted(pages, key=order):
        source = str(entry.get("source_id"))
        headings, rows_before = annex_headings(entry["_body"])
        names = ([current[source]] if rows_before and source in current else []) + headings
        if headings:
            current[source] = headings[-1]
        if names:
            entry["governors"] = list(dict.fromkeys(names))
        title = _ANNEX_TITLES.get(str(entry.get("content_type")))
        if title:
            entry["document_title"] = title


def chunk_header(entry: dict) -> str:
    parts = (entry.get("document_title"), entry.get("fiscal_period"), entry.get("page_or_section"))
    return " | ".join(" ".join(str(part).split()) for part in parts if part)


def _load_corpus(connection: sqlite3.Connection, settings: Settings, limit: int | None) -> tuple[int, bool]:
    sources = [CORPUS]
    for name in (legal_corpus.CORPUS_NAME, audited_facts.CORPUS_NAME):
        if limit is None and CORPUS.with_name(name).is_file():
            sources.append(CORPUS.with_name(name))
    digest = ":".join([*(_sha256(path) for path in sources), f"format{CHUNK_FORMAT}"])
    scope = f"corpus:{limit if limit is not None else 'all'}"
    model = settings.embedding_model
    if not _needs_sync(connection, scope, digest, model):
        return connection.execute(
            f"SELECT COUNT(*) FROM evidence_chunks WHERE chunk_id NOT LIKE '{GLOSSARY_PREFIX}%'"
        ).fetchone()[0], False

    entries: list[dict] = []
    source_count = 0
    from fileinput import FileInput

    with FileInput(sources, encoding="utf-8") as lines:
        for raw_line in lines:
            if not raw_line.strip():
                continue
            entry = json.loads(raw_line)
            original = (entry.get("original_text") or entry.get("normalized_text") or "").strip()
            if not entry.get("chunk_id") or not original:
                continue
            source_count += 1
            passages = _passages(original)
            header = chunk_header(entry)
            for part_index, passage in enumerate(passages, 1):
                item = dict(entry)
                item["_search_text"] = " ".join(f"{header}\n{passage}".split())
                item["_body"] = passage
                item["_chunk_id"] = str(entry["chunk_id"]) if len(passages) == 1 else f"{entry['chunk_id']}::part{part_index}"
                entries.append(item)
            if limit is not None and source_count >= limit:
                break

    tag_governors(entries)  # after the search text is made: the embedded text stays the same
    # A chunk whose text is unchanged keeps its vector: Gemini's free tier embeds 1,000 texts a day and the corpus
    # has more, so a new document must not re-embed all the others (2026-12-11).
    known = {
        search_text: embedding
        for search_text, embedding in connection.execute(
            f"SELECT search_text, embedding FROM evidence_chunks WHERE embedding_model = ? "
            f"AND chunk_id NOT LIKE '{GLOSSARY_PREFIX}%'", (model,))
    }
    new_texts = list(dict.fromkeys(entry["_search_text"] for entry in entries if entry["_search_text"] not in known))
    if new_texts:
        fresh = create_embedder(settings).documents(new_texts)
        if len(fresh) != len(new_texts):
            raise RuntimeError("Embedding болон баримтын хэсгийн тоо таарахгүй байна.")
        known.update((text, vector.astype("float32").tobytes()) for text, vector in zip(new_texts, fresh, strict=True))
    connection.execute(f"DELETE FROM evidence_chunks WHERE chunk_id NOT LIKE '{GLOSSARY_PREFIX}%'")
    rows = []
    for entry in entries:
        metadata = {key: value for key, value in entry.items() if not key.startswith("_") and key not in {"original_text", "normalized_text"}}
        rows.append(
            (
                str(entry["_chunk_id"]),
                entry["_body"],
                entry["_search_text"],
                json.dumps(metadata, ensure_ascii=False),
                known[entry["_search_text"]],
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


# Balance returns ("үлдэгдэл буцаалт"): unspent money sent back to the state treasury or to the
# parent organization, mostly at year end. Not spending, so totals leave them out (owner decision
# 2026-12-09) and answers list them per organization and year. Form 1590 books them under code
# 261090 "Төвлөрүүлэх шилжүүлэг", apart from expenses; form 1116 codes them inconsistently, so the
# description decides. Reviewed on all 18,456 rows: "гэрээний үлдэгдэл төлбөр" (the rest of a
# contract), "дэлгүүрийн буцаалт" (shop returns), "Ахмадын санд төвлөрүүлсэн" (veterans' fund) and
# "орлого төвлөрүүлэв" (own revenue passed on) are NOT balance returns.
_BALANCE_RETURN = re.compile(
    r"үлдэгд\w*\s+(?:\S+\s+){0,2}төвлөрүүл"         # үлдэгдэл төвлөрүүлэв, ... буцаан / татан төвлөрүүлэв
    r"|(?:буцаан|татан)\s+төвлөрүүл"
    r"|(?:төвлөрүүлэх|төлвөрүүлэх)\s+(?:шилжүүл|гүйлгээ)"  # төвлөрүүлэх шилжүүлэг; typo "төлвөрүүлэх гүйлгээ"
    r"|санхүүжилт\w*\s+(?:\S+\s+)?буцаа",           # санхүүжилт буцаан татав, санхүүжилтийг буцаав
    re.IGNORECASE,
)


# Typing variants of "төвлөрүүл" (to centralize) seen at the source.
_CENTRALIZE_TYPOS = re.compile(r"төвөлрүүл|төврөрүүл|төлвөрүүл")


def _normalized(text: str) -> str:
    return _CENTRALIZE_TYPOS.sub("төвлөрүүл", (text or "").lower())


def is_balance_return(description: str, econ_code: str = "", econ_name: str = "", recipient: str = "") -> bool:
    text = _normalized(description)
    if "орлог" in text or "ахмадын сан" in text:
        return False
    if "төвлөрүүл" in text and "төрийн сан" in (recipient or "").lower():
        return True  # money centralized to the State Treasury: "Төрийн сан" — "төвлөрүүлэлт" on 12-31
    return bool(_BALANCE_RETURN.search(text)) or econ_code == "261090" or "261090" in econ_name \
        or "төвлөрүүлэх шилжүүлэг" in econ_name.lower()


# Money moved between the paying organization's own accounts: it never leaves the organization.
_OWN_TRANSFER = re.compile(
    r"данс\w*\s+хооронд"                                  # "Данс хооронд шилжүүлэв"
    r"|өөрийн\s+данс"
    r"|(?:шинэ|нэмэлтийн|зөв)\s+дансанд\s+(?:шилжүүл|төвлөрүүл)"  # "Орлого нэмэлтийн дансанд төвлөрүүлэв"
    r"|данс\s+солигдсон",                                  # "Данс солигдсон үлдэгдэл шинэ дансанд шилжүүлэв"
    re.IGNORECASE,
)
# Revenue the organization earned (tickets, rent, asset sales), passed on to the budget.
_REVENUE_TRANSFER = re.compile(
    r"орлог\w*\s+(?:\S+\s+){0,2}(?:төвлөрүүл|төвөлрүүл)"    # "Орлого төвлөрүүлэв", "Орлогоос 20% төвлөрүүлэв"
    r"|орлог(?:ыг|о)\s+шилжүүл"                            # "давсан орлогыг шилжүүлэв" (not "орлогоос урамшуулал")
    r"|орлог\w*\s+хаа"                                    # "орлого хаав"
    r"|түрээс\w*\s+(?:\S+\s+){0,3}төвлөрүүл",              # "түрээсийн төлбөр 3% төвлөрүүлэлт" (rent collected)
    re.IGNORECASE,
)


def is_financing_received(econ_code: str = "", econ_name: str = "") -> bool:
    """Code 122005 "Төсвөөс санхүүжих". Form 1590 lists it among revenue and grants (financing the
    organization receives); in form 1116 such rows read like "8-р сарын санхүүжилт" "paid" to Сангийн яам
    or Төрийн сан, so they are probably money received. Counted as published, warned about, out of the ML."""
    name = (econ_name or "").lower()
    return "122005" in (econ_code or "") or "122005" in name or "төсвөөс санхүүжих" in name


_REPAYABLE_LOAN = re.compile(r"(?:эргэн|эргэж)\s+төлөгд\w*\s+(?:\S+\s+){0,2}зээл")


def is_repayable_loan(description: str) -> bool:
    """A loan that must be paid back ("эргэн төлөгдөх хөнгөлөлттэй зээл", e.g. the film fund's 1bn through
    ХААН банк). Form 1590 books loans apart from expenses ("ЗАРЛАГА ба ЦЭВЭР ЗЭЭЛ", 230001). Counted as
    published and labelled (owner, 2026-12-10). "эргэн төлөгдөх нөхцөлгүй" (no repayment) is a grant."""
    text = (description or "").lower()
    return bool(_REPAYABLE_LOAN.search(text)) and "нөхцөлгүй" not in text


def non_spending_kind(description: str, econ_code: str = "", econ_name: str = "", recipient: str = "") -> str:
    """'' for spending, else the kind of payment that is not spending (owner decisions 2026-12-09).
    Money received by mistake ("буцсан орлого", "нэр данс зөрүү орлого", "НДЗ") stays as it is: the
    same words are used for paying it back to the sender and for moving it to the right own account."""
    if is_balance_return(description, econ_code, econ_name, recipient):
        return "balance_return"
    text = _normalized(description).strip(" .")
    if re.search(r"зөрүү|ндз|буцсан", text):
        return ""
    if _OWN_TRANSFER.search(text) and "буца" not in text:
        return "own_transfer"
    if _REVENUE_TRANSFER.search(text):
        return "revenue_transfer"
    return ""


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
            "date_blank": int((row.get("date_blank") or "false").strip().lower() == "true"),
            # Only in the collected file; the 2025 pilot CSV leaves them empty.
            "econ_code": row.get("econ_code", "") or "",
            "econ_name": row.get("econ_name", "") or "",
            "payer_account": row.get("payer_account", "") or "",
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
        # source has typing errors such as "14742197014742196". Summed as published, always warned about.
        record["amount_error"] = int(record["amount_100th_mnt"] > IMPOSSIBLE_PAYMENT_100TH_MNT)
        record["non_spending"] = non_spending_kind(
            record["transaction_description"], record["econ_code"], record["econ_name"], record["recipient_name"])
    empty = {}
    for row in month_rows:
        if row["status"] == "empty":
            empty.setdefault(int(row["org_id"]), set()).add(row["report_month"])
    mark_duplicates(records, reported=_reported_by_org(month_rows, records), empty=empty)
    columns = list(records[0]) if records else []
    connection.execute("DELETE FROM transactions")
    connection.executemany(
        f"INSERT INTO transactions({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        [tuple(record[column] for column in columns) for record in records],
    )
    _mark_sync(connection, "transactions", digest)
    return len(records), True


def _load_execution(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Form 1590 (budget execution) from execution_1590.csv next to the transactions file, if present.

    Group lines ("НИЙТ ЗАРЛАГА", "Цалин хөлс ...") repeat the money of their parts; only detail
    lines are summed (`completeness.detail_lines` explains the two layouts).
    """
    from .completeness import check_account, detail_lines
    path = TRANSACTIONS.parent / "execution_1590.csv"
    digest = hashlib.sha256(((_sha256(path) if path.is_file() else "none") + _sha256(Path(__file__))).encode()).hexdigest()
    if not _needs_sync(connection, "budget_execution", digest):
        return connection.execute("SELECT COUNT(*) FROM budget_execution").fetchone()[0], False
    rows = [row for _, row in _csv_rows(path)] if path.is_file() else []
    by_account: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        by_account.setdefault((row["org_id"], row["year"], row["account"]), []).append(row)
    details: set[tuple[tuple[str, str, str], int]] = set()
    checks: dict[tuple[str, str, str], str] = {}
    for key, lines in by_account.items():
        lines_of_key = detail_lines(lines)
        details |= {(key, line) for line in lines_of_key}
        checks[key] = check_account(lines, lines_of_key)
    connection.execute("DELETE FROM budget_execution")
    connection.executemany(
        "INSERT INTO budget_execution(org_id, year, report_month, line_no, account, econ_code, econ_name, is_detail, "
        "account_check, approved_year_100th_mnt, executed_100th_mnt, source_url) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(int(row["org_id"]), int(row["year"]), row["report_month"], int(row["line_no"]), row["account"],
          row["econ_code"], row["econ_name"],
          int(((row["org_id"], row["year"], row["account"]), int(row["line_no"])) in details),
          checks[(row["org_id"], row["year"], row["account"])],
          _amount_hundredths(row["approved_year"]) or 0, _amount_hundredths(row["executed_to_date"]) or 0,
          row["source_url"]) for row in rows],
    )
    _mark_sync(connection, "budget_execution", digest)
    return len(rows), True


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
        "INSERT OR REPLACE INTO report_months(org_id, report_month, status, line_count, note) VALUES (?, ?, ?, ?, ?)",
        [(int(row["org_id"]), row["report_month"], row["status"], int(row["line_count"]) if row.get("line_count") else None,
          row.get("note") or "") for row in rows],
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


# A regular payment: same paying org, recipient and amount over 5M (must be reported) in this
# many different report months.
REGULAR_MIN_MONTHS = 3
MUST_REPORT_100TH_MNT = 5_000_000 * 100


def _late_months(month: str, reported: set[str], empty: set[str], regular: bool) -> list[str]:
    """Months right before `month` whose payment may have been made late, closest first.

    A month counts when its report is missing, or - for a regular payment only - when the
    org reported it "empty" (nothing over 5M) although the payment is due every month.
    """
    if not reported:
        return []
    first, found, previous = min(reported), [], shift_month(month, -1)
    while previous >= first and (previous not in reported or (regular and previous in empty)):
        found.append(previous)
        previous = shift_month(previous, -1)
    return found


def mark_duplicates(records: list[dict], reported: dict[int, set[str]] | None = None,
                    empty: dict[int, set[str]] | None = None) -> None:
    """Decide which copies of a repeated payment are counted in totals.

    A group = rows flagged duplicate_candidate in the source that have the same
    date, amount, recipient and description. The first row is always counted.
    A later copy is either
    - a late payment for a missing month, or for an "empty" month when the payment is a
      regular one (late_payment_for = "YYYY-MM", counted), or
    - a duplicate (duplicate_of = first row's csv_row, left out of totals).
    A flagged row with no identical partner is counted normally. Answers warn
    about both cases and say how the total would change under the other reading.
    """
    if reported is None:  # months that have a report, per paying organization
        reported = _reported_by_org([], records)
    empty = empty or {}
    months_seen: dict[tuple, set[str]] = {}
    for record in records:
        if record["amount_100th_mnt"] > MUST_REPORT_100TH_MNT:
            key = (record.get("org_id", MINISTRY_ID), record["recipient_canonical"], record["amount_100th_mnt"])
            months_seen.setdefault(key, set()).add(record["report_month"])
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
        # Owner decisions 2026-12-09: if the report(s) right before this month are
        # missing - or "empty" while this is a regular monthly payment - a copy is probably
        # that month's payment made late (the ministry's 2024-08 report is "empty", yet two
        # rents were paid on 2024-09-11). One copy per such month is counted; any further
        # copy is a duplicate.
        org = first.get("org_id", MINISTRY_ID)
        regular = len(months_seen.get((org, first["recipient_canonical"], first["amount_100th_mnt"]), ())) \
            >= REGULAR_MIN_MONTHS
        missing = _late_months(first["report_month"], reported.get(org, set()), empty.get(org, set()), regular)
        for number, record in enumerate(copies):
            if number < len(missing):
                record["late_payment_for"] = missing[number]
            else:
                record["duplicate_of"] = first["csv_row"]


def _load_national_budget(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Every saved State Budget Law page (budget_law.BUDGET_LAWS); a year whose page is missing is skipped."""
    present = {year: (path, url) for year, (path, url) in budget_law.BUDGET_LAWS.items() if path.is_file()}
    originals = [law for law in ORIGINAL_LAWS.values() if law.text_path.is_file()]
    digest = hashlib.sha256(" ".join([f"{year}:{_sha256(path)}" for year, (path, _) in sorted(present.items())]
                                     + [f"{law.fiscal_year}:{_sha256(law.text_path)}" for law in originals])
                            .encode()).hexdigest()
    if not _needs_sync(connection, "national_budget", digest):
        return connection.execute("SELECT COUNT(*) FROM national_budget").fetchone()[0], False
    parsed = [row for year, (path, url) in sorted(present.items()) for row in budget_law.parse_law(path, year, url)]
    held = {(row.fiscal_year, row.status) for row in parsed}
    for law in originals:  # legalinfo shows these years' amended text only
        if (law.fiscal_year, budget_law.ORIGINAL) not in held:
            parsed += budget_law.parse_original(law)
    rows = [
        (r.fiscal_year, r.status, r.as_of, r.article, r.row_no, r.governor, r.item, r.level,
         _amount_hundredths(str(r.amount_million), million=True), r.source_url)
        for r in parsed
    ]
    connection.execute("DELETE FROM national_budget")
    connection.executemany(
        "INSERT INTO national_budget(fiscal_year, status, as_of, article, row_no, governor, item, level, "
        "amount_100th_mnt, source_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "national_budget", digest)
    return len(rows), True


def _load_national_revenue(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Revenue by type from the saved NSO table (collect-revenue); nothing when it was never collected."""
    path = national_revenue.SAVED_FILE
    digest = _sha256(path) if path.is_file() else "missing"
    if not _needs_sync(connection, "national_revenue", digest):
        return connection.execute("SELECT COUNT(*) FROM national_revenue").fetchone()[0], False
    rows = [
        (r.period, r.code, r.item, r.parent_code, r.level, _amount_hundredths(str(r.amount_million), million=True),
         r.updated, national_revenue.PAGE_URL)
        for r in (national_revenue.parse(path) if path.is_file() else [])
    ]
    connection.execute("DELETE FROM national_revenue")
    connection.executemany(
        "INSERT INTO national_revenue(period, code, item, parent_code, level, amount_100th_mnt, updated, source_url) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "national_revenue", digest)
    return len(rows), True


def _load_investment_bill(connection: sqlite3.Connection, *, amendment: bool = False) -> tuple[int, bool]:
    """Load a complete version independently of the older sample and the embedding index."""
    if amendment:
        year, status, path = 2026, investment_annex.AMENDMENT_STATUS, investment_annex.AMENDMENT_CSV
        url, expected = investment_annex.AMENDMENT_URL, investment_annex.AMENDMENT_COUNT
        source_status = "4, 5 дахь хэлэлцүүлгийн эх"
    else:
        year, status, path = investment_annex.YEAR, investment_annex.STATUS, investment_annex.CSV
        url, expected = investment_annex.URL, investment_annex.PROJECT_COUNT
        source_status = f"{investment_annex.SUBMITTED}, {status}"
    key = "investments_2026_amendment" if amendment else f"investments_{year}_bill"
    version = (year, status)
    where = "fiscal_year = ? AND budget_status = ?"
    count = connection.execute(f"SELECT COUNT(*) FROM investments WHERE {where}", version).fetchone()[0]
    if not path.is_file():
        return count, False
    digest = _sha256(path)
    if count == expected and not _needs_sync(connection, key, digest):
        return count, False

    rows = []
    for csv_row, row in _csv_rows(path):
        initial, latest, total, funding = (
            _amount_hundredths(row[field], million=True)
            for field in ("initial_million", "latest_million", "total_million", "funding_million")
        )
        if not row["project_id"] or not row["project_name"] or total is None or funding is None:
            raise ValueError(f"{path.name} мөр {csv_row} дутуу байна.")
        name = row["project_name"]
        category = "Музей" if "музей" in name.casefold() else ""
        rows.append((csv_row, row["sector"], row["project_id"], name, row["province_or_city"],
                     row["soum_or_district"], total, funding, url,
                     source_status, year, status, category, row["kind"],
                     int(row["start_year"]), int(row["end_year"]), initial, latest, int(row["page"])))
    if len(rows) != expected or len({row[2] for row in rows}) != len(rows):
        raise ValueError(f"{path.name} төслийн жагсаалт дутуу эсвэл давхардсан байна.")
    connection.execute(f"DELETE FROM investments WHERE {where}", version)
    connection.executemany(
        "INSERT INTO investments(csv_row, record_type, sector, project_id, project_name, province_or_city, "
        "soum_or_district, total_cost_100th_mnt, annual_funding_100th_mnt, source_url, source_status, "
        "fiscal_year, budget_status, category, kind, start_year, end_year, initial_cost_100th_mnt, "
        "latest_cost_100th_mnt, source_page) "
        "VALUES (?, 'project', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    _mark_sync(connection, key, digest)
    return len(rows), True


def _load_investment_versions(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Each dated annex of investment_versions.VERSIONS as rows of its own; a missing CSV is skipped."""
    total, changed = 0, False
    for version in investment_versions.VERSIONS:
        where, key = "fiscal_year = ? AND budget_status = ? AND as_of = ?", (version.year, version.status, version.as_of)
        count = connection.execute(f"SELECT COUNT(*) FROM investments WHERE {where}", key).fetchone()[0]
        if version.csv.is_file():
            digest = _sha256(version.csv)
            if count != version.count or _needs_sync(connection, version.key, digest):
                rows = _annex_version_rows(version)
                connection.execute(f"DELETE FROM investments WHERE {where}", key)
                connection.executemany(
                    "INSERT INTO investments(csv_row, record_type, sector, project_id, project_name, province_or_city, "
                    "soum_or_district, total_cost_100th_mnt, annual_funding_100th_mnt, source_url, source_status, "
                    "fiscal_year, budget_status, category, kind, start_year, end_year, initial_cost_100th_mnt, "
                    "latest_cost_100th_mnt, source_page, governor, as_of, law_no) "
                    "VALUES (?, 'project', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
                _mark_sync(connection, version.key, digest)
                count, changed = len(rows), True
        total += count
    return total, changed


def _annex_version_rows(version: investment_versions.AnnexVersion) -> list[tuple]:
    rows, funding = [], {}
    for csv_row, row in _csv_rows(version.csv):
        initial, latest, total, year_funding = (
            _amount_hundredths(row[f"{field}_million"], million=True) for field in ("initial", "latest", "total", "funding"))
        if not row["project_name"] or not row["page"] or total is None or year_funding is None:
            raise ValueError(f"{version.csv.name} мөр {csv_row} дутуу байна.")
        funding[row["governor"]] = funding.get(row["governor"], 0) + year_funding
        rows.append((csv_row, row["sector"], row["project_id"], row["project_name"], row["province_or_city"],
                     row["soum_or_district"], total, year_funding, version.url, version.source_status, version.year,
                     version.status, "Музей" if "музей" in row["project_name"].casefold() else "", row["kind"],
                     int(row["start_year"]), int(row["end_year"]), initial, latest, int(row["page"]), row["governor"],
                     version.as_of, row["law_no"]))
    if len(rows) != version.count:
        raise ValueError(f"{version.csv.name}: {len(rows)} төсөл, {version.count} байх ёстой.")
    for governor, expected in version.funding.items():
        gap = abs(funding.get(governor, 0) - _amount_hundredths(expected, million=True))
        if gap > _amount_hundredths("1", million=True):  # printed lines are rounded to 0.1 million
            raise ValueError(f"{version.csv.name}: {governor} — төслүүдийн нийлбэр хуулийн дүнгээс зөрж байна.")
    return rows


def _load_investments(connection: sqlite3.Connection) -> tuple[int, bool]:
    digest = _sha256(INVESTMENTS)
    if not _needs_sync(connection, "investments", digest):
        return connection.execute("SELECT COUNT(*) FROM investments WHERE fiscal_year = 2026 AND source_page IS NULL").fetchone()[0], False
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
    connection.execute("DELETE FROM investments WHERE fiscal_year = 2026 AND source_page IS NULL")
    connection.executemany(
        "INSERT INTO investments(csv_row, record_type, sector, project_id, project_name, province_or_city, soum_or_district, total_cost_100th_mnt, annual_funding_100th_mnt, source_url, source_status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "investments", digest)
    return len(rows), True


def reembed(connection: sqlite3.Connection, settings: Settings, batch: int = 16, report=print) -> tuple[int, int]:
    """Embed again, with the configured model, every chunk whose vector comes from another model, batch by
    batch, each batch saved at once. Gemini's free tier embeds 1,000 texts a day and the corpus has more, so
    `ingest` (all or nothing) cannot switch models in one go; this stops at the daily limit without losing
    work and goes on when run again. The texts are the ones `ingest` embeds. -> (embedded now, still to do)."""
    model = settings.embedding_model
    rows = connection.execute(
        f"SELECT chunk_id, CASE WHEN chunk_id LIKE '{GLOSSARY_PREFIX}%' THEN body ELSE search_text END "
        "FROM evidence_chunks WHERE embedding_model != ? ORDER BY rowid", (model,)).fetchall()
    embedder = create_embedder(settings)
    done = 0
    for start in range(0, len(rows), batch):
        part = rows[start:start + batch]
        try:
            vectors = embedder.documents([text for _, text in part])
        except RuntimeError as error:
            report(f"Зогслоо ({done} хийгдэж, {len(rows) - done} үлдэв): {error}")
            break
        with connection:
            connection.executemany(
                "UPDATE evidence_chunks SET embedding = ?, embedding_model = ? WHERE chunk_id = ?",
                [(vector.astype("float32").tobytes(), model, chunk_id) for (chunk_id, _), vector in zip(part, vectors, strict=True)])
        done += len(part)
        if done % (batch * 10) == 0:
            report(f"  {done}/{len(rows)}")
    if done == len(rows):
        with connection:  # every chunk is in the new model: a later `ingest` sees nothing to redo
            connection.execute("UPDATE sync_state SET embedding_model = ? WHERE dataset LIKE 'corpus%' "
                               "OR dataset = 'glossary'", (model,))
    return done, len(rows) - done


def _load_local_revenue(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Local budget revenue by type from the saved NSO table (collect-revenue); nothing when never collected."""
    path = national_revenue.LOCAL_SAVED_FILE
    digest = _sha256(path) if path.is_file() else "missing"
    if not _needs_sync(connection, "local_revenue", digest):
        return connection.execute("SELECT COUNT(*) FROM local_revenue").fetchone()[0], False
    rows = [
        (r.year, r.code, r.item, _amount_hundredths(str(r.amount_million), million=True), r.updated,
         national_revenue.LOCAL_PAGE_URL)
        for r in (national_revenue.parse_local(path) if path.is_file() else [])
    ]
    connection.execute("DELETE FROM local_revenue")
    connection.executemany(
        "INSERT INTO local_revenue(year, code, item, amount_100th_mnt, updated, source_url) VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    _mark_sync(connection, "local_revenue", digest)
    return len(rows), True


def _load_population(connection: sqlite3.Connection) -> tuple[int, bool]:
    """Population by aimag from the saved NSO table (collect-population); nothing when never collected."""
    path = population.SAVED_FILE
    digest = _sha256(path) if path.is_file() else "missing"
    if not _needs_sync(connection, "population", digest):
        return connection.execute("SELECT COUNT(*) FROM population").fetchone()[0], False
    rows = [(r.year, r.place, r.area, r.people, r.updated, population.PAGE_URL)
            for r in (population.parse(path) if path.is_file() else [])]
    connection.execute("DELETE FROM population")
    connection.executemany(
        "INSERT INTO population(year, place, area, people, updated, source_url) VALUES (?, ?, ?, ?, ?, ?)", rows)
    _mark_sync(connection, "population", digest)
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
                "national_budget": _load_national_budget(connection),
                "national_revenue": _load_national_revenue(connection),
                "local_revenue": _load_local_revenue(connection),
                "population": _load_population(connection),
                "transactions": _load_transactions(connection),
                "budget_execution": _load_execution(connection),
                "investments": _load_investments(connection),
                "investment_bill": _load_investment_bill(connection),
                "investment_amendment": _load_investment_bill(connection, amendment=True),
                "investment_versions": _load_investment_versions(connection),
                "execution_months": execution_months.load(connection),
                "audited_facts": audited_facts.load(connection),
                "culture_statistics": culture_statistics.load_statistics(connection),
            }
    finally:
        connection.close()
