"""What work a payment was for: documents that can be linked to that payment, and nothing looser.

Two places are searched, the index first:
1. `indexed_documents`: indexed chunks with the payment's own contract or tender number ("ССАЖЗЯ/20260102049").
2. `payment_documents.json`: public documents collected for this question. A person read each one and wrote down
   what it says, its page, and the identifiers, performer, activity and dates that make a link checkable.

A reviewed document is linked when the payment's recipient is its performer, every word of its activity stands in
the payment's description, the dates fit, and it carries the order or contract number of the payment. A document
without the number is linked only through another document of the same project that has it. The same recipient, a
similar title or an equal amount is never enough. One order can cover several activities (А/97 paid for a hotel
programme, a website and a training), so the number alone is not enough either.

A plan says what was planned. Only a completion report or an acceptance record says what was done.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from .recipients import loose_key

MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"
HEADING = "**Хийсэн ажлын гүйцэтгэл**"
DOCUMENTS = Path(__file__).with_name("payment_documents.json")
STATUS = {"plan": "Төлөвлөсөн нь", "completion": "Гүйцэтгэснээ тайлагнасан нь", "acceptance": "Хүлээн авсан нь"}
# A payment may come before the work (an advance) or some months after it.
BEFORE, AFTER = timedelta(days=60), timedelta(days=120)

_LOOKALIKE = str.maketrans("ABCEHKMOPTXY", "АВСЕНКМОРТХУ")  # Latin capitals typed for Cyrillic ones
_CONTRACT = re.compile(r"[А-ЯӨҮЁ]{2,}/\d{6,}|[А-ЯӨҮЁ]{2,}/\d{2}/\d+")  # unique by itself
_ORDER = re.compile(r"(?<![А-ЯӨҮЁа-яөүё/])[АБ]/\s?\d{1,4}(?!\d)")  # starts again from 1 every year
_REPORT_TITLE = re.compile(r"гүйцэтгэл|тайлан", re.I)
_ACCEPTANCE_TITLE = re.compile(r"хүлээн\s+авсан|хүлээлгэн\s+өгсөн|\bакт\b", re.I)
_PLAN_TITLE = re.compile(r"төлөвлөгөө|төсөв|тендер|худалдан\s+авах", re.I)
_DONE = re.compile(r"дууссан|дуусгасан|гүйцэтгэсэн|хийсэн|зохион\s+байгуулсан|нийлүүлсэн|хүлээн\s+авсан|"
                   r"хүлээлгэн\s+өгсөн", re.I)
_NOT_DONE = re.compile(r"аагүй|ээгүй|оогүй|өөгүй|цуцал|зогс|хийгдэж\s+байна|үргэлжилж", re.I)


@dataclass(frozen=True)
class Document:
    title: str
    issuer: str
    url: str
    published: str
    section: str
    status: str  # a key of STATUS
    statement: str  # what the document says, no more
    project: str = ""
    performer: str = ""
    identifiers: tuple[str, ...] = ()
    activity: tuple[str, ...] = ()  # word stems that must all stand in the payment's description
    start: str = ""
    end: str = ""

    @property
    def citation(self) -> str:
        label = ", ".join(filter(None, (self.title, self.issuer, self.published, self.section)))
        label = label.replace("[", "(").replace("]", ")")
        return f"[{label}]({self.url})" if self.url else label


@dataclass(frozen=True)
class Payment:
    csv_row: int
    day: date
    recipient: str
    description: str


@dataclass(frozen=True)
class WorkSection:
    text: str
    sources: tuple[str, ...] = ()
    complete: bool = False  # every payment has a completion or acceptance document
    documents: dict[int, tuple[Document, ...]] = field(default_factory=dict)  # by CSV row


def identifiers(text: str) -> frozenset[str]:
    """Contract, tender and order numbers in a text, written one way."""
    text = text.translate(_LOOKALIKE)
    return frozenset(re.sub(r"\s", "", found) for pattern in (_CONTRACT, _ORDER) for found in pattern.findall(text))


@lru_cache(maxsize=1)
def load_documents(path: Path = DOCUMENTS) -> tuple[Document, ...]:
    return tuple(Document(**{key: tuple(value) if isinstance(value, list) else value for key, value in row.items()})
                 for row in json.loads(path.read_text(encoding="utf-8")))


def _same_work(payment: Payment, document: Document) -> bool:
    description = loose_key(payment.description)
    return (bool(document.activity) and loose_key(document.performer) == loose_key(payment.recipient)
            and all(re.search(rf"\b{re.escape(stem)}", description) for stem in document.activity)
            and date.fromisoformat(document.start) - BEFORE <= payment.day
            <= date.fromisoformat(document.end) + AFTER)


def linked_documents(payment: Payment, documents: tuple[Document, ...]) -> tuple[Document, ...]:
    numbers = identifiers(payment.description)
    if not numbers:
        return ()
    same_work = [document for document in documents if _same_work(payment, document)]
    projects = {document.project for document in same_work
                if document.project and numbers & identifiers(" ".join(document.identifiers))}
    return tuple(document for document in same_work if document.project in projects)


def indexed_documents(connection: sqlite3.Connection, payment: Payment) -> tuple[Document, ...]:
    """Indexed chunks that carry the payment's contract or tender number, quoted as they are. Order numbers are
    left out: "А/97" exists every year at every organization."""
    numbers = {number for number in identifiers(payment.description) if _CONTRACT.fullmatch(number)}
    found = []
    for number in sorted(numbers):
        tail = number.split("/", 1)[1]  # the letters may be typed in either alphabet
        for body, raw in connection.execute(
                "SELECT body, metadata_json FROM evidence_chunks WHERE instr(body, ?) ORDER BY chunk_id", (tail,)):
            metadata = json.loads(raw)
            title = str(metadata.get("document_title") or "")
            for sentence in re.split(r"(?<=[.!?])\s+|\n", body):
                if number not in identifiers(sentence):
                    continue
                done = bool(_DONE.search(sentence)) and not _NOT_DONE.search(sentence)
                status = ("acceptance" if done and _ACCEPTANCE_TITLE.search(title)
                          else "completion" if done and _REPORT_TITLE.search(title)
                          else "plan" if _PLAN_TITLE.search(title) and not _REPORT_TITLE.search(title) else "")
                if status:
                    found.append(Document(
                        title, str(metadata.get("publisher") or ""), str(metadata.get("source_url") or ""),
                        str(metadata.get("publication_date") or ""), str(metadata.get("page_or_section") or ""),
                        status, f"«{' '.join(sentence.split())}»", identifiers=(number,)))
    return tuple(dict.fromkeys(found))


def payments(connection: sqlite3.Connection, csv_rows: tuple[int, ...]) -> list[Payment]:
    marks = ",".join("?" * len(csv_rows))
    return [Payment(row[0], date.fromisoformat(row[1]), row[2], row[3]) for row in connection.execute(
        f"SELECT csv_row, transaction_date, recipient_canonical, transaction_description FROM transactions "
        f"WHERE csv_row IN ({marks}) ORDER BY report_month, org_id, csv_row", csv_rows)]


def _plain(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", " ".join(text.split()))


def work_section(connection: sqlite3.Connection, csv_rows: tuple[int, ...],
                 documents: tuple[Document, ...] | None = None) -> WorkSection:
    """The "what work was done" part of a payment breakdown, payment by payment."""
    documents = load_documents() if documents is None else documents
    rows = payments(connection, csv_rows)
    links = {row.csv_row: found for row in rows
             if (found := indexed_documents(connection, row) + linked_documents(row, documents))}
    lines = [HEADING]
    for row in rows:
        if not (found := links.get(row.csv_row)):
            continue
        lines += ["", f"**{row.day} өдрийн төлбөр** · {_plain(row.description)}", ""]
        lines += [f"- {STATUS[document.status]} · {document.statement} {document.citation}"
                  for document in sorted(found, key=lambda document: document.published)]
        if all(document.status == "plan" for document in found):
            lines += ["", "**Ажил дууссан эсэх**", "", MISSING]
        elif not any(document.status == "acceptance" for document in found):
            lines += ["", "ℹ Ажлыг хүлээн авсан акт олдоогүй. Дээрх нь гүйцэтгэгчийн өөрийн мэдээлэл бөгөөд төлбөрийн "
                          "дүнг дурдаагүй." if all(loose_key(d.issuer) in loose_key(row.recipient) for d in found)
                      else "ℹ Ажлыг хүлээн авсан акт олдоогүй."]
    missing = len(rows) - len(links)
    if missing:
        lines += ["", *([f"**Бусад {missing} төлбөрөөр хийсэн ажил**", ""] if links else []), MISSING]
    done = all(any(d.status != "plan" for d in links.get(row.csv_row, ())) for row in rows)
    sources = tuple(dict.fromkeys(d.citation for found in links.values() for d in found))
    return WorkSection("\n".join(lines), sources, bool(rows) and done, links)
