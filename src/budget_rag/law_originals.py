"""First-enacted budget laws that legalinfo no longer shows, as plain paragraphs for budget_law.parse_original.

legalinfo serves only the amended text of the 2023, 2024 and 2025 laws. Parliament published the texts as
enacted: 2023 as a Word file (lawforum.parliament.mn), 2024 and 2025 as PDFs (parliament.mn). `prepare` reads
them once (the PDFs need pdfplumber, requirements-extract.txt) and writes data/.../laws/<year>_original.txt,
one paragraph or table cell per line in reading order. `ingest` needs only those text files.

    PYTHONPATH=src python -m budget_rag.law_originals
"""
from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from .config import DATA_ROOT

LAWS_DIR = DATA_ROOT / "laws"


@dataclass(frozen=True)
class OriginalLaw:
    fiscal_year: int
    enacted_on: str
    url: str          # the official file
    file: str         # its saved copy in laws/
    sha256: str
    pages: tuple[int, int] | None  # PDF pages that hold articles 1-8; None for a Word file
    note: str         # what the copy is, for the source line

    @property
    def path(self) -> Path:
        return LAWS_DIR / self.file

    @property
    def text_path(self) -> Path:
        return LAWS_DIR / f"{self.fiscal_year}_original.txt"


# 2025: the law passed in November 2024 was vetoed whole by the President on 2024-11-20 and annulled by parliament on
# 2024-11-29 (montsame.mn/mn/read/357107). The government submitted the budget again on 2024-12-04 (gazette No. 48,
# resolutions 49 and 50) and it was enacted on 2024-12-12: only that law is the original. November's is not held.
ORIGINAL_LAWS = {
    2023: OriginalLaw(2023, "2022-11-11", "https://lawforum.parliament.mn/files/1831/?d=1",
                      "2023_tosviin_tuhai_huuli_original_2022-11-11.docx",
                      "e5e223962036f695199c34d095876106652b3a2a2e12e9f70f4258841825674f", None, "УИХ-ын «Эцсийн найруулга»"),
    2024: OriginalLaw(2024, "2023-11-10", "https://parliament.mn/files/e9df7a2f708549168879a74feac1952b/?d=1", "2024_tosviin_tuhai_huuli_original_2023-11-10.pdf",
                      "cbabb136ab1dc57d1b347c46e5271582ffdc85c5acd5cc6ae43b84a840ef833e", (1, 8), "УИХ-ын баталсан эх"),
    2025: OriginalLaw(2025, "2024-12-12", "https://parliament.mn/files/3aaa9676a90b48af8cffbd785f0550a6/?d=1", "2025_toriin_medeelel_48_2024-12-16.pdf",
                      "01260e74788a8391539b03ea8c96a6f6db08cfc9968887ad34489a2fc63910b1", (10, 19), "«Төрийн мэдээлэл» 2024 оны №48"),
}

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NEW_PARAGRAPH = re.compile(r"^(?:\d+\s+(?:дүгээр|дугаар)\s+зүйл|\d+\.\d+\.|[А-ЯӨҮЁ]+(?:ДУГААР|ДҮГЭЭР)\s+БҮЛЭГ)")
# Footnotes, the gazette's running title (its font has no Unicode map), printed page numbers with a dash.
_FURNITURE = re.compile(r"“Төрийн мэдээлэл” эмхэтгэлийн|^нийтлэгдсэн\.$|[ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖ×ØÙÚÛÜÝÞßàáâãäåæçèéêëìíîïðñòóôõö÷øùúûüýþÿ]{2}"
                        r"|^(?:\d{3,4}|Дүн|Д/д Төсвийн ерөнхийлөн захирагч.*|/?сая( төгрөгөөр/?)?|төгрөгөөр/?)$")
_HEADER_CELL = re.compile(r"^(?:Д/д|Дүн|/?сая$|төгрөгөөр/?|/сая)", re.IGNORECASE)


def read_docx(path: Path) -> list[str]:
    """Paragraphs and table cells of a Word file in reading order."""
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    texts = ("".join(node.text or "" for node in paragraph.iter(_W + "t")) for paragraph in root.iter(_W + "p"))
    return [" ".join(text.split()) for text in texts if text.strip()]


def _cell_lines(cells: list[str]) -> list[str]:
    """One table row -> its number, its labels (wrapped lines joined) and its amounts."""
    number, labels, amounts = (cell or "" for cell in cells)
    if _HEADER_CELL.match(number) or _HEADER_CELL.match(amounts):
        return []
    lines: list[str] = []
    for line in (" ".join(part.split()) for part in labels.split("\n")):
        if lines and line and line[0].islower() and not line.lower().startswith("үүнээс"):
            lines[-1] += " " + line
        elif line:
            lines.append(line)
    values = [value.strip() for value in amounts.split("\n") if value.strip()]
    # A wrapped name whose second line starts with a capital: the row has more labels than amounts. The name is
    # the first label, so the extra line belongs to it.
    while number.strip() and len(lines) > len(values) and len(lines) > 1:
        lines[0:2] = [f"{lines[0]} {lines[1]}"]
    return ([number.strip()] if number.strip() else []) + lines + values


def read_pdf(path: Path, pages: tuple[int, int]) -> list[str]:
    """Paragraphs between the tables and the tables' cells, top to bottom."""
    import pdfplumber

    result: list[str] = []
    with pdfplumber.open(path) as document:
        for number in range(pages[0], pages[1] + 1):
            page = document.pages[number - 1]
            tables = [table for table in page.find_tables() if len(table.rows[0].cells) == 3]
            seen: list[tuple[float, float]] = []
            blocks: list[tuple[float, list[str]]] = []
            for table in sorted(tables, key=lambda t: (t.bbox[1], -(t.bbox[3] - t.bbox[1]))):
                top, bottom = table.bbox[1], table.bbox[3]
                if any(a - 1 <= top and bottom <= b + 1 for a, b in seen):
                    continue  # the same table found twice
                seen.append((top, bottom))
                lines = []
                for row, cells in zip(table.rows, table.extract()):
                    if None in cells:
                        left, upper, right, lower = row.bbox
                        if any(cell and cell[0] >= right - 1 and cell[1] <= upper + 1 and cell[3] >= lower - 1
                               for other in table.rows for cell in other.cells):
                            continue  # the name cell above spans this row and was read with it
                        # borders missing at a page break: read the row's strip as text
                        strip = page.crop((table.bbox[0], row.bbox[1], table.bbox[2], row.bbox[3]))
                        lines += _loose_rows((strip.extract_text() or "").splitlines())
                    else:
                        lines += _cell_lines(cells)
                blocks.append((top, lines))
            edges = [0.0, *[value for pair in sorted(seen) for value in pair], float(page.height)]
            for top, bottom in zip(edges[::2], edges[1::2]):
                if bottom - top > 2:
                    text = page.crop((0, top, page.width, bottom)).extract_text() or ""
                    printed = text.splitlines()
                    if top == 0 and printed and printed[0].strip().isdigit():
                        printed = printed[1:]  # the page number
                    if bottom == page.height and printed and printed[-1].strip().isdigit():
                        printed = printed[:-1]
                    blocks.append((top, _loose_rows(printed)))
            for _, lines in sorted(blocks, key=lambda block: block[0]):
                result += lines
    return _join_headings(result)


def _loose_rows(lines: list[str]) -> list[str]:
    """Text outside the detected tables. The last row of a page may have no bottom border, so it arrives as text:
    its number stands between the two lines of a wrapped name ("... газрын" / "2" / "дарга 185.0")."""
    result: list[str] = []
    for line in (" ".join(line.split()) for line in lines):
        if not line or _FURNITURE.search(line):
            continue
        if numbered := re.fullmatch(r"(\d{1,2}) ([А-ЯӨҮЁ].*\d\.\d)", line):  # a whole row on one line
            result.append(numbered[1])
            line = numbered[2]
        row = re.fullmatch(r"(\D.*\S)\s+(-?\d{1,3}(?:,\d{3})*\.\d)", line)
        label, amount = row.groups() if row else (line, None)
        wrapped = len(result) > 1 and re.fullmatch(r"\d{1,2}", result[-1]) and label[0].islower()
        if wrapped and not re.search(r"\d\.\d$|зүйл", result[-2]):
            result[-2:] = [result[-1], f"{result[-2]} {label}"]
        else:
            result.append(label)
        if amount:
            result.append(amount)
    return result


def _join_headings(lines: list[str]) -> list[str]:
    """An article's sentence runs over several printed lines; the parser wants it as one paragraph."""
    result: list[str] = []
    open_heading = False
    for line in (" ".join(line.split()) for line in lines):
        if not line:
            continue
        if _NEW_PARAGRAPH.match(line):
            result.append(line)
            open_heading = True
        elif open_heading and not re.fullmatch(r"\d+|-?[\d,]+\.\d", line):
            result[-1] += " " + line
        else:
            open_heading = False
            result.append(line)
        if open_heading and re.search(r"(?:[.:;]|төгрөгөөр/)$", line):
            open_heading = False
    return result


def prepare(law: OriginalLaw) -> Path:
    data = law.path.read_bytes()
    if hashlib.sha256(data).hexdigest() != law.sha256:
        raise ValueError(f"{law.file} өөрчлөгдсөн байна. Хувилбарыг нягтална уу.")
    lines = read_pdf(law.path, law.pages) if law.pages else read_docx(law.path)
    law.text_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return law.text_path


if __name__ == "__main__":
    for original in ORIGINAL_LAWS.values():
        print(prepare(original))
