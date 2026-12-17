"""Read the financial tables of the National Audit Office's consolidated audits into audits/audited_facts.csv.

    python -m budget_rag.audit_tables        (needs pdfplumber: requirements-extract.txt)

Two reports, both saved as published: 2025 (САГ-2026/17/НА-СТА-ТЕЗ, 66 pages) and the 2024 summary
(СНАГ-2025/020/НА-СТА-ТЕЗ, 26 pages). Sections:

    execution              2.5, the audited budget execution by economic code
    additional_financing   2.6, money received and spent outside the budget law
    programme              2025 only, Table 10: programmes and activities, planned and executed
    summary                2025 only, section 3.5.2: the totals of the text, with the percentage it prints

It also writes both reports' pages for the search index (CORPUS_NAME beside corpus.jsonl): every page with text
except the cover (staff names and phone numbers) and the contents, and the 2025 opinion pages 3-4, which are scans
transcribed by a person into audits/2025_audit_scanned_pages.json.

Every figure is stored as printed. Where the printed lines do not add up, or the printed percentage is not
executed / approved, the row's note says so: nothing is corrected.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .audited_facts import CORPUS_NAME, FIELDS, FILE
from .config import DATA_ROOT, PROJECT_ROOT

AUDITS = DATA_ROOT / "audits"
CORPUS = DATA_ROOT / "research_dataset_v2" / "data" / "processed" / "rag" / CORPUS_NAME
FOREIGN_PROJECTS = DATA_ROOT / "evidence_2026-12" / "ministry_projects_list.pdf"
FOREIGN_PROJECTS_URL = "https://mocsty.gov.mn/uploads/aROGfiNS3TmlLzDmOz3t6wi1Ox8Ae7i8rVkldbiSkPX11ok3eGWmgqboNIieKTpN.pdf"
EXECUTION, ADDITIONAL, PROGRAMME, SUMMARY = "execution", "additional_financing", "programme", "summary"
PRINTED_RATE_DIFFERS = "хэвлэсэн хувь нь гүйцэтгэл/төлөвлөгөө харьцаанаас зөрдөг"
_NUMBER = re.compile(r"\(?-?[\d,]+(?:\.\d+)?\)?")


@dataclass(frozen=True)
class Audit:
    year: int
    file: str
    title: str
    url: str
    execution_pages: tuple[int, ...]
    additional_pages: tuple[int, ...]


AUDITS_READ = (
    Audit(2024, "2024_tez_consolidated_audit_summary.pdf", "2024 оны нэгтгэсэн санхүүгийн тайлан, төсвийн гүйцэтгэлийн аудит "
          "(СНАГ-2025/020/НА-СТА-ТЕЗ)", "https://www.audit.mn/uploads/df803335a81340fe0f8c8d091c8caef9.pdf", (9, 10, 11), (12,)),
    Audit(2025, "2025_tez_consolidated_audit.pdf", "2025 оны нэгтгэсэн санхүүгийн тайлан, төсвийн гүйцэтгэлийн аудит "
          "(САГ-2026/17/НА-СТА-ТЕЗ)", "https://audit.mn/uploads/7097f2db6cea0d01aade3cacc6ce3c0d.pdf", (8, 9, 10), (11, 12)),
)


def number(text: str) -> Decimal | None:
    """A printed amount; brackets mean minus; "-" and "#DIV/0!" are not numbers."""
    text = text.strip()
    if not _NUMBER.fullmatch(text):
        return None
    value = Decimal(text.strip("()").replace(",", ""))
    return -value if text.startswith("(") else value


_FIRST_ROW = re.compile(r"(II|\d{2,6})\b(.*?)((?:\s+(?:\(?-?[\d,]+(?:\.\d+)?\)?|-)){4})$")


def _row_above(page, table) -> list[str]:
    """A table that goes on from the page before has no line above its first row: that row is read as text."""
    lines = (page.crop((0, 0, page.width, table.bbox[1])).extract_text() or "").splitlines()
    for line in lines:
        if found := _FIRST_ROW.match(line.strip()):
            name = [part for part in lines if part != line and not part.startswith(("САГ", "СНАГ"))]
            own = found[2].strip()
            words = [*name[:1], own, *name[1:]] if own else name
            return [found[1], " ".join(" ".join(words).split()), *found[3].split()]
    return []


def _rows(pdf, pages: tuple[int, ...]):
    for page in pages:
        for table in pdf.pages[page - 1].find_tables():
            if above := _row_above(pdf.pages[page - 1], table):
                yield page, above
            for row in table.extract():
                yield page, [" ".join(cell.split()) for cell in row if cell and cell.strip()]


def _rate_note(approved: Decimal | None, executed: Decimal | None, rate: Decimal | None, step: Decimal) -> str:
    if not approved or executed is None or rate is None:
        return ""
    computed = executed * 100 / approved
    return f"{PRINTED_RATE_DIFFERS} ({computed:.1f}%)" if abs(computed - rate) > step else ""


def _facts(section: str, code: str, item: str, page: int, unit: str, values: dict[str, Decimal | None],
           note: str = "") -> list[dict]:
    return [{"section": section, "code": code, "item": item, "measure": measure,
             "unit": "percent" if measure == "rate" else unit, "value": "" if value is None else str(value),
             "page": page, "note": note if measure in ("rate", "executed") else ""} for measure, value in values.items()]


def execution(pdf, audit: Audit) -> list[dict]:
    facts, amounts = [], {}
    for page, cells in _rows(pdf, audit.execution_pages):
        code = cells[0] if cells else ""
        if len(cells) < 6 or not re.fullmatch(r"II|\d{2,6}", code):
            continue
        item, (approved, executed, _, rate) = " ".join(cells[1:-4]), map(number, cells[-4:])
        if not (code == "II" or code.startswith(("21", "22", "12"))) or approved is None or executed is None:
            continue
        amounts[code] = (approved, executed)
        facts += _facts(EXECUTION, code, item, page, "mnt", {"approved": approved, "executed": executed, "rate": rate},
                        _rate_note(approved, executed, rate, Decimal("0.6")))
    for code, gaps in _tree_gaps(amounts).items():  # kept as printed, and said
        for fact in facts:
            if fact["code"] == code and fact["measure"] in gaps:
                gap = f"задаргааны нийлбэрээс {abs(gaps[fact['measure']]) / 1_000_000:,.1f} сая төгрөгөөр зөрдөг"
                fact["note"] = ", ".join(filter(None, (fact["note"], gap)))
    return facts


def _tree_gaps(amounts: dict[str, tuple[Decimal, Decimal]]) -> dict[str, dict[str, Decimal]]:
    """{code: {measure: printed amount minus the sum of its printed parts}} where they differ."""
    def children(code: str) -> list[str]:
        if code == "II":
            return [c for c in ("21", "22") if c in amounts]
        longer = [c for c in amounts if c != code and c.startswith(code)]
        return [c for c in longer if not any(o != c and c.startswith(o) for o in longer)]

    result: dict[str, dict[str, Decimal]] = {}
    for code, values in amounts.items():
        if below := children(code):
            for i, measure in enumerate(("approved", "executed")):
                gap = values[i] - sum(amounts[c][i] for c in below)
                if abs(gap) >= 1:
                    result.setdefault(code, {})[measure] = gap
    return result


def additional(pdf, audit: Audit) -> list[dict]:
    facts = []
    for page, cells in _rows(pdf, audit.additional_pages):
        values = [number(cell) for cell in cells]
        if len(cells) < 2 or values[-1] is None:
            continue
        code = cells[0] if re.fullmatch(r"[IVX]+|\d{1,6}", cells[0]) else ""
        item = " ".join(cell for cell in cells[1 if code else 0:-1] if cell != "-")
        if item:
            facts += _facts(ADDITIONAL, code, item, page, "mnt", {"executed": values[-1]})
    return facts


def programmes(pdf) -> list[dict]:
    """Table 10 on pages 22-23. Each programme's activities must add up to its "Дүн" line, and those to the total."""
    facts, programme, name, sums, groups = [], "", "", [Decimal(0)] * 2, [Decimal(0)] * 2
    started = False
    for page, cells in _rows(pdf, (22, 23)):
        if cells and cells[0] == "д/д":
            started = True
            continue
        if not started or not cells:
            continue
        if found := re.match(r"(\d{5})\s*-\s*(.+)", cells[0]):
            programme, name = found.groups()
            sums = [Decimal(0)] * 2
            continue
        if len(cells) == 1 and facts:  # the rest of the activity's name
            for fact in facts[-3:]:
                fact["item"] = f"{fact['item']} {cells[0]}"
            continue
        total = cells[0] in ("Дүн", "Нийт дүн")
        if len(cells) < (5 if total else 7):
            continue
        approved, executed, _, rate = (number(cell) for cell in cells[-4:])
        note = _rate_note(approved, executed, rate, Decimal("0.6"))
        if cells[0] == "Нийт дүн":
            code, item, expected = "", "Нийт", groups
        elif total:
            code, item, expected = programme, name, sums
            groups = [groups[0] + approved, groups[1] + executed]
        else:
            code, item, expected = f"{programme}/{cells[1]}", f"{name}: {' '.join(cells[2:-4])}", None
            sums = [sums[0] + approved, sums[1] + executed]
        if expected and any(abs(a - b) > 1 for a, b in zip(expected, (approved, executed))):
            raise ValueError(f"Хүснэгт 10 {code or 'нийт'}: мөрүүдийн нийлбэр {expected} ≠ {approved}, {executed}")
        facts += _facts(PROGRAMME, code, item, page, "million_mnt",
                        {"approved": approved, "executed": executed, "rate": rate}, note)
    return facts


_SUMMARY = re.compile(
    r"улсын төсвөөс ([\d,.]+) сая төгрөгийн санхүүжилт батлагдаж, гүйцэтгэлээр ([\d,.]+) сая төгрөгийн санхүүжилт авч, "
    r"([\d,.]+) сая төгрөгийг зарцуулж, зарцуулагдаагүй ([\d,.]+) сая төгрөгийг улсын төсөвт буцаан төвлөрүүлсэн.*?"
    r"Төсвийн нийт зардлын гүйцэтгэл ([\d,.]+) сая төгрөг буюу ([\d.]+) хувь")


def summary(pdf) -> list[dict]:
    text = " ".join((pdf.pages[21].extract_text() or "").split())
    found = _SUMMARY.search(text)
    if not found:
        raise ValueError("2025 оны аудит, 22-р хуудас: 3.5.2-ын дүн олдсонгүй")
    approved, funded, executed, returned, again, rate = (Decimal(value.replace(",", "")) for value in found.groups())
    if executed != again or funded - executed != returned:
        raise ValueError("2025 оны аудит, 3.5.2: дүнгүүд хоорондоо таарахгүй")
    return _facts(SUMMARY, "", "Төсвийн ерөнхийлөн захирагчийн төсвийн зарцуулалт", 22, "million_mnt", {
        "approved": approved, "funded": funded, "executed": executed, "returned": returned, "rate": rate},
        _rate_note(approved, executed, rate, Decimal("0.6")))


_IDS = {2024: "AUD-14", 2025: "AUD-13"}  # AUD-13 already has three excerpts of the 2025 report
_FOOTER = re.compile(r"^(?:САГ|СНАГ)-\S+\s+\d+$")


def corpus_records(pdf, audit: Audit) -> list[dict]:
    scanned = {}
    if audit.year == 2025:
        scanned = json.loads((AUDITS / "2025_audit_scanned_pages.json").read_text(encoding="utf-8"))["pages"]
    records = []
    for number_, page in enumerate(pdf.pages, 1):
        text = scanned.get(str(number_)) or "\n".join(
            line for line in (page.extract_text() or "").splitlines() if not _FOOTER.match(line.strip()))
        if number_ == 1 or "АГУУЛГА" in text[:40] or len(text) < 200:
            continue
        records.append({
            "chunk_id": f"{_IDS[audit.year]}-P{number_:04d}", "source_id": _IDS[audit.year],
            "document_title": f"Үндэсний аудитын газар, {audit.title}", "publisher": "Үндэсний аудитын газар",
            "source_url": audit.url, "local_file_path": str((AUDITS / audit.file).relative_to(PROJECT_ROOT)),
            "fiscal_period": str(audit.year), "page_or_section": f"PDF page {number_}",
            "content_type": "national_audit_report", "original_text": text, "budget_status": "source_document_text",
            "extraction_method": "visual transcription" if str(number_) in scanned else "pdfplumber.extract_text",
        })
    return records


def foreign_project_records() -> list[dict]:
    """The ministry's own monitoring report on its eight foreign-funded projects (dated 2024-12-10, "2025 он"):
    funder, amount in the currency of the agreement, progress. It stands in for adb.org, which refuses automated
    visitors. Pages with text only."""
    import pdfplumber

    records = []
    with pdfplumber.open(FOREIGN_PROJECTS) as pdf:
        for number_, page in enumerate(pdf.pages, 1):
            text = (page.extract_text() or "").strip()
            if number_ == 1 or len(text) < 200:
                continue
            records.append({
                "chunk_id": f"MON-01-P{number_:04d}", "source_id": "MON-01",
                "document_title": "Гадаадын зээл, тусламжаар хэрэгжүүлж байгаа төслийн хяналт-шинжилгээ, үнэлгээний "
                                  "тайлан (2025 он)",
                "publisher": "Соёл, спорт, аялал жуулчлал, залуучуудын яам", "source_url": FOREIGN_PROJECTS_URL,
                "local_file_path": str(FOREIGN_PROJECTS.relative_to(PROJECT_ROOT)), "fiscal_period": "2024-2025",
                "page_or_section": f"PDF page {number_}", "content_type": "project_monitoring_report",
                "original_text": text, "budget_status": "source_document_text",
                "extraction_method": "pdfplumber.extract_text",
            })
    return records


def prepare(target: Path = FILE) -> int:
    import pdfplumber

    rows, records = [], []
    for audit in AUDITS_READ:
        with pdfplumber.open(AUDITS / audit.file) as pdf:
            facts = execution(pdf, audit) + additional(pdf, audit)
            if audit.year == 2025:
                facts += programmes(pdf) + summary(pdf)
            records += corpus_records(pdf, audit)
        rows += [{"fiscal_year": audit.year, "source_title": audit.title, "source_url": audit.url, **fact} for fact in facts]
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    if FOREIGN_PROJECTS.is_file():
        records += foreign_project_records()
    CORPUS.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
    return len(rows)


if __name__ == "__main__":
    print(prepare(), FILE)
