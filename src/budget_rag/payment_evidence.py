"""What work a payment was for: documents that can be linked to that payment, and nothing looser.

Reviewed form 1116 attachments use the exact published payment fingerprint. Other documents use
the following two paths:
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
from .procurement import catalog, fingerprint, purchase_pointers, reviewed_reports, scan_note, separate_reports
from .privacy import payment_description

MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"
HEADING = "**Хийсэн ажлын гүйцэтгэл**"
DOCUMENTS = Path(__file__).with_name("payment_documents.json")
STATUS = {"plan": "Төлөвлөсөн нь", "completion": "Гүйцэтгэснээ тайлагнасан нь", "acceptance": "Хүлээн авсан нь"}
# A payment may come before the work (an advance) or some months after it.
STATUS.update({"record": "Баримтад дурдсан ажил", "progress": "Ажлын явц", "contract": "Гэрээ", "tender": "Тендерийн тайлан",
               "review": "Нягтлах", "purchase": "Худалдан авалтын тайлан"})
FINISHED = {"completion", "acceptance"}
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
    payment_key: str = ""
    sha256: str = ""
    data_id: int = 0
    work_name: str = ""
    contract_mnt: int | None = None
    progress_pct: int | None = None
    accepted_on: str = ""
    handed_over_on: str = ""
    needs_review: bool = False
    funding_mnt: tuple[int, ...] = ()
    support_key: str = ""
    support_sha256: str = ""
    # Separately filed, manually checked PDF. Never used to match another payment.
    extra_title: str = ""
    extra_url: str = ""
    extra_report: str = ""
    extra_sha256: str = ""
    report_552: str = ""
    report_line: int = 0
    report_digest: str = ""

    def __post_init__(self):
        if self.report_552 or self.report_line or self.report_digest:
            if not (self.payment_key and self.data_id and self.report_line > 0
                    and re.fullmatch(r"[a-f0-9]{64}", self.report_digest)
                    and re.fullmatch(r"[a-f0-9]{64}", self.sha256)
                    and re.fullmatch(r"https://shilendans[.]gov[.]mn/organization/\d+[?]ry=\d{4}&group=117&rfor=\d+&rf=552&rm=\d+", self.report_552)):
                raise ValueError("Incomplete form 552 review")
        if any((self.extra_title, self.extra_url, self.extra_report, self.extra_sha256)):
            if not (self.extra_title and self.payment_key and self.sha256 and self.data_id
                    and re.fullmatch(r"[a-f0-9]{64}", self.extra_sha256)
                    and re.fullmatch(r"https://back[.]shilendans[.]gov[.]mn/proxy/gap-file-service/files/download[?]uuid=[a-f0-9-]{36}#page=[1-9][0-9]*", self.extra_url)
                    and self.extra_report.startswith("https://shilendans.gov.mn/organization/")):
                raise ValueError("Incomplete supplementary evidence")
        if bool(self.support_key) != bool(self.support_sha256):
            raise ValueError("Missing corroborating document")
        if self.funding_mnt and (not self.work_name or self.status != "record" or
                                 any(type(x) is not int or x <= 0 for x in self.funding_mnt)):
            raise ValueError("Expected positive funding rows from a report")
        if not any((self.work_name, self.contract_mnt is not None, self.progress_pct is not None,
                    self.accepted_on, self.handed_over_on)):
            return
        if not (self.work_name and self.payment_key and self.sha256 and self.data_id and self.section):
            raise ValueError("Work fields require a reviewed attachment")
        if self.contract_mnt is not None and (type(self.contract_mnt) is not int or self.contract_mnt <= 0):
            raise ValueError("Expected positive whole MNT")
        if self.progress_pct is not None and (type(self.progress_pct) is not int or
                not 0 <= self.progress_pct <= 100 or self.status not in {"progress", "acceptance", "review", "completion", "record"}):
            raise ValueError("Invalid measured progress")
        if self.accepted_on and self.status != "acceptance":
            raise ValueError("Acceptance requires an acceptance document")
        for day in (self.accepted_on, self.handed_over_on):
            if day:
                date.fromisoformat(day)

    def work_lines(self):
        if not self.work_name:
            return []
        lines = [f"  - Ажлын нэр · {_plain(self.work_name)}"]
        if self.funding_mnt:
            parts = " + ".join(f"{x:,}" for x in self.funding_mnt)
            lines.append(f"  - Тайлангийн санхүүжилт · {parts} төгрөг")
        if self.contract_mnt is not None:
            lines.append(f"  - Гэрээний нийт дүн · {self.contract_mnt:,} төгрөг")
        if self.progress_pct is not None:
            lines.append(f"  - Баримтад заасан гүйцэтгэл · {self.progress_pct}%")
        if self.accepted_on:
            lines.append(f"  - Хүлээн авсан огноо · {self.accepted_on}")
        if self.handed_over_on:
            lines.append(f"  - Актад бичсэн хүлээлгэж өгсөн өдөр · {self.handed_over_on}")
        if self.status in {"acceptance", "progress", "review"} and re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.published):
            lines.append(f"  - Акт үйлдсэн өдөр · {self.published}")
        return lines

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
    key: str = ""
    org: int = 0
    period: str = ""
    register: str = ""
    url: str = ""
    line: str = ""
    amount: int = 0
    references: frozenset[str] = frozenset()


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


def supporting_document(document, documents):
    # Lot lists and acceptance acts may be attached to another payment. Use them
    # while the exact corroborating submission and PDF remain in the published catalog.
    if not document.support_key or catalog()[2].get(document.support_key) != document.support_sha256:
        return None
    return next((d for d in documents if d.payment_key == document.support_key
                 and d.sha256 == document.support_sha256 and d.issuer == document.issuer
                 and d.payment_key != document.payment_key and not d.support_key
                 and (not document.accepted_on or (
                     d.accepted_on == document.accepted_on
                     and d.data_id == document.data_id
                     and d.contract_mnt == document.contract_mnt
                     and set(d.identifiers).intersection(document.identifiers)))), None)


def linked_documents(payment: Payment, documents: tuple[Document, ...]) -> tuple[Document, ...]:
    from .procurement import _data

    def reviewed(d):
        if d.report_552:
            return _data().get("form552", {}).get(payment.key) == [
                d.report_552, d.report_line, d.report_digest, d.data_id, d.url, d.sha256]
        digest = catalog()[2].get(payment.key)
        return digest and (not d.sha256 or d.sha256 == digest)

    direct = tuple(d for d in documents if d.payment_key == payment.key and reviewed(d)
                   and (not d.funding_mnt or sum(d.funding_mnt) * 100 == payment.amount)
                   and (not d.support_key or supporting_document(d, documents)))
    numbers = payment.references or identifiers(payment.description)
    if not numbers:
        return direct
    same_work = [d for d in documents if not d.payment_key and _same_work(payment, d)]
    projects = {document.project for document in same_work
                if document.project and numbers & identifiers(" ".join(document.identifiers))}
    return direct + tuple(document for document in same_work if document.project in projects)


def indexed_documents(connection: sqlite3.Connection, payment: Payment) -> tuple[Document, ...]:
    """Indexed chunks that carry the payment's contract or tender number, quoted as they are. Order numbers are
    left out: "А/97" exists every year at every organization."""
    numbers = {number for number in (payment.references or identifiers(payment.description)) if _CONTRACT.fullmatch(number)}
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
    result = []
    for row in connection.execute(
        f"SELECT csv_row, transaction_date, recipient_canonical, transaction_description, org_id, report_month, "
        f"source_row_no, recipient_id, recipient_name, amount_100th_mnt, source_url FROM transactions "
        f"WHERE csv_row IN ({marks}) ORDER BY report_month, org_id, csv_row", csv_rows):
        csv_row, day, canonical, desc, org, period, line, reg, name, amount, url = row
        safe = payment_description(desc, name, reg)
        key = fingerprint(org, period, line, day, reg, name, amount, safe, url)
        result.append(Payment(csv_row, date.fromisoformat(day), canonical, safe, key, org, period, reg, url, line, amount,
                              identifiers(desc)))
    return result


def _plain(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", " ".join(text.split()))


def work_section(connection: sqlite3.Connection, csv_rows: tuple[int, ...],
                 documents: tuple[Document, ...] | None = None, *,
                 fields: frozenset[str] = frozenset()) -> WorkSection:
    """The "what work was done" part of a payment breakdown, payment by payment."""
    documents = load_documents() if documents is None else documents
    rows = payments(connection, csv_rows)
    links = {row.csv_row: found for row in rows
             if (found := indexed_documents(connection, row) + linked_documents(row, documents))}
    from .sql_common import _format_mnt

    labels = {"accepted_on": "Хүлээн авсан огноо", "progress_pct": "Гүйцэтгэлийн хувь",
              "contract_mnt": "Гэрээний дүн", "work_name": "Ажлын нэр"}
    # Requests for a contract price or title don't require a final acceptance act.
    fields_only = bool(fields) and fields <= labels.keys()
    incomplete = False
    supporting = []
    lines = [HEADING]
    scoped_request = fields in ({"purpose"}, {"purchase"})
    awards = {}
    if "award" in fields:
        for found in links.values():
            for doc in found:
                if doc.status == "tender" and doc.identifiers and doc.url:
                    awards[doc.identifiers] = doc
        lines += ["", "**Тендерийн тайланд баталгаажсан гэрээ**"]
        for numbers, doc in awards.items():
            lines.append(f"- {', '.join(numbers)} · {doc.statement} {doc.citation}")
        if not awards:
            lines.append(MISSING)
        lines += ["", "**Төлбөр бүрийн баримт**"]
    for row in rows:
        if not (found := links.get(row.csv_row)):
            continue
        lines += ["", f"**{row.day} өдрийн төлбөр** · {_format_mnt(row.amount)} · {_plain(row.description)}", ""]
        for document in sorted(found, key=lambda doc: doc.published):
            lines.append(f"- {STATUS[document.status]} · {document.statement} {document.citation}")
            if document.report_552:
                source = f"[Шилэн данс · маягт 552, мөр {document.report_line}]({document.report_552})"
                lines.append(f"  - {source}")
                supporting.append(source)
            if support := supporting_document(document, documents):
                label = "Ижил гэрээний хүлээн авалтын акт" if document.accepted_on else "Багц ба нийлүүлэгч"
                lines.append(f"  - {label} · {support.citation}")
                supporting.append(support.citation)
            if document.extra_url:
                citation = f"[{document.extra_title}]({document.extra_url})"
                report = f"[Тайлангийн мөр]({document.extra_report})"
                lines.append(f"  - Нэмэлт баримт · {citation} · {report}")
                supporting.extend((citation, report))
            lines.extend(document.work_lines())
        for field, label in labels.items():
            if field in fields and not any(getattr(doc, field) not in (None, "") for doc in found):
                lines.append(f"- {label} · {MISSING}")
                incomplete = True
        if fields_only:
            if any(d.needs_review or d.status == "review" for d in found):
                incomplete = True
            continue
        if scoped_request:
            continue
        if not any(d.status in FINISHED for d in found):
            lines += ["", "**Ажил дууссан эсэх**", "", MISSING]
        elif not any(d.status == "acceptance" for d in found):
            lines += ["", "ℹ Ажлыг хүлээн авсан акт олдоогүй. Дээрх нь гүйцэтгэгчийн өөрийн мэдээлэл бөгөөд төлбөрийн "
                          "дүнг дурдаагүй." if all(loose_key(d.issuer) in loose_key(row.recipient) for d in found)
                      else "ℹ Ажлыг хүлээн авсан акт олдоогүй."]
    citations = [d.citation for found in links.values() for d in found]
    citations.extend(supporting)
    pending = [row for row in rows if row.key in catalog()[0] and row.csv_row not in links]
    if pending:
        lines += ["", "**Гүйлгээний хавсралтын мэдээлэл**", ""]
        for row in pending:
            citation = f"[{row.period} сарын тайлан, мөр {row.line}, L багана]({row.url})"
            lines.append(f"- {row.day} · Дээрх {row.period} сарын тайлангийн {row.line}-р мөр, L багана. "
                         f"{scan_note(row)}".rstrip())
            citations.append(citation)
            for report in reviewed_reports(row):
                source = f"[Маягт {report['form']}, мөр {report['line']}]({report['url']})"
                price = report.get("contract_mnt")
                label = f"Гэрээний нийт дүн · {price:,} төгрөг" if price else "Тулгаж нягтлах тайлан"
                if report["form"] == 1116:
                    label = "Ижил хавсралттай өөр төлбөр"
                lines.append(f"  - {label} · {report['note']} {source}")
                citations.append(source)
    numbers = {n for found in links.values() for doc in found for n in doc.identifiers}
    shown = {(r["url"], r["line"]) for row in pending for r in reviewed_reports(row)}
    related = [item for item in separate_reports(rows, numbers) if (item["url"], item["line"]) not in shown]
    if related:
        lines += ["", "**Тусдаа тайлагнасан худалдан авалт**",
                  "Захиалагч, он, нийлүүлэгчийн нэр таарч байна. Дээрх төлбөртэй шууд холбоо тогтоогдоогүй.", ""]
        for item in related:
            kind = "Тендер" if item["form"] == 1831 else "Худалдан авалт"
            citation = f"[{kind} · {item['year']} он, мөр {item['line']}]({item['url']})"
            lines.append(f"- {_plain(item['title'])} · {item['number']} {citation}")
            citations.append(citation)
    from .procurement import tender_comparisons
    comparisons = list(tender_comparisons(connection, rows))
    if comparisons:
        lines += ["", "**Нягтлах · Тендерийн дүнтэй тулгасан нь**",
                  "Тухайн жилийн төлбөрүүдийг тулгав. Асуусан хугацааны нийлбэрт нэмж тооцоогүй. "
                  "Дүн таарсан ч төлбөр бүрийн зориулалт, ажил дууссаныг дангаар батлахгүй.", ""]
        lines.extend(f"- {s}" for s in comparisons)
        citations.extend(comparisons)
    pointers = list(purchase_pointers(rows))
    if pointers:
        lines += ["", "**Тулгаж нягтлах худалдан авалтын мөрүүд**",
                  "Төлөгч, тайлангийн сар, нийлүүлэгчийн нэр, дүн таарсан. "
                  "Дээрх дүнд нэмж тооцоогүй. Ажил дууссаныг эдгээр мөрөөр батлахгүй.", ""]
        lines.extend(f"- {pointer}" for pointer in pointers)
        citations.extend(pointers)
    from .procurement import purchase_links
    supported = set()
    for active, link, selected_rows, refs in purchase_links(connection, rows):
        factual = link["kind"] in {"purchase", "purpose"}
        if factual and (fields == {"purpose"} or link["kind"] == "purchase"):
            supported.update(active)
        label = "Тайлагнасан зориулалт" if factual else "Тулгаж нягтлах мэдээлэл"
        lines += ["", f"**{label} · {link['title']}**", f"1116 маягт · {selected_rows}",
                  link["note"], *[f"- {ref}" for ref in refs]]
        citations.extend(refs)
    if supported:
        lines.append("Тайлангийн дүнг гүйлгээнд нэмж тооцоогүй. Эдгээр мөр дангаараа хүлээн авалтыг батлахгүй.")
    if supported and not scoped_request and not fields_only:
        lines += ["", "**Эдгээр ажлын эцсийн гүйцэтгэл**", MISSING]
    # A reported purpose never fills an independently requested contract field.
    if fields_only:
        supported.clear()
    missing = sum(row.csv_row not in links and row.key not in supported for row in rows)
    if missing and (links or pending or pointers or related or fields):
        lines += ["", "**Баримттай тулгаж чадаагүй төлбөрүүд**"]
        for row in rows:
            if row.csv_row in links or row.key in supported:
                continue
            citation = f"[{row.period} · 1116 маягт, мөр {row.line}]({row.url})"
            citations.append(citation)
            lines.append(f"- {row.day} · {_format_mnt(row.amount)} · {citation}")
        if fields_only:
            for field, label in labels.items():
                if field in fields:
                    lines.append(f"- {label} · {MISSING}")

        if "award" in fields and not awards:
            lines.append("Тендерийн шийдвэрийг төлбөрийн тайлбараас тогтоох боломжгүй.")
        if links and not fields_only:
            lines += ["", f"**Бусад {missing} төлбөрөөр хийсэн ажил**"]
        elif not fields_only and (related or pending or pointers):
            lines += ["", "**Ажил дууссан эсэх**"]
        if not fields_only:
            lines += ["", MISSING]
    elif missing:
        lines += ["", MISSING]
    done = all(any(d.status in FINISHED for d in links.get(row.csv_row, ())) for row in rows)
    sources = tuple(dict.fromkeys(citations))
    complete = bool(rows) and (not missing if fields_only else done) and not incomplete
    if scoped_request:
        complete = bool(rows) and all(row.key in supported for row in rows)
    if "award" in fields:
        # An ambiguous payment cannot establish a new award. Keep the warning,
        # and require each payment to reference a separately documented tender.
        covered = bool(awards) and all(
            any(doc.identifiers in awards for doc in links.get(row.csv_row, ()))
            for row in rows)
        complete = covered if fields == {"award"} else covered and complete
    return WorkSection("\n".join(lines), sources, complete, links)
