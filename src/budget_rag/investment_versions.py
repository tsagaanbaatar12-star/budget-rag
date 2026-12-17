"""Every dated version of the ministry's investment list, one small CSV per version.

investment_annex.py prepared the 2026 amendment and the 2027 bill. This registry adds the versions around them:
the annex enacted with each budget law (2023, 2024, 2025), the list as amended (2024, 2025) and the 2027 annex of
the fifth reading. A version is never merged into another: `investments.budget_status` names it, `governor` is the
budget governor as printed (culture and sport had separate ministers until 2024) and `as_of` is its date.

    pip install -r requirements-extract.txt        # pdfplumber, pymupdf: only to read the PDFs again
    PYTHONPATH=src python -m budget_rag.investment_versions

`ingest` needs only the CSVs. Every printed subtotal of funding is recomputed from the projects, so a lost row
stops the extraction.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .config import DATA_ROOT

FOLDER = DATA_ROOT / "investments"
ENACTED = "анх баталсан хуулийн хавсралт"
AMENDED_LIST = "тодотгосон төсвийн төслийн жагсаалт"
FIFTH_READING = "5 дахь хэлэлцүүлгийн хавсралт"
MINISTRY = "Соёл, спорт, аялал жуулчлал, залуучуудын сайд"
CULTURE = "Соёлын сайд"
OLYMPIC = "Монгол Улсын сайд, Олимп, нийтийн биеийн тамир, спортын Үндэсний хорооны дарга"
SECTORS = ("Аялал жуулчлал", "Соёл", "Спорт")
FIELDS = ("page", "governor", "law_no", "sector", "kind", "project_id", "project_name", "province_or_city",
          "soum_or_district", "start_year", "end_year", "initial_million", "latest_million", "total_million",
          "funding_million")
# Million MNT per project: each line is printed to 0.1, so a long list can miss its subtotal by a little.
ROUNDING = Decimal("0.01")


@dataclass(frozen=True)
class AnnexVersion:
    year: int
    status: str
    as_of: str
    file: str
    url: str
    sha256: str
    layout: str                       # how the columns stand, see _LAYOUTS
    pages: tuple[int, int] | None     # None: a Word file without fixed pages
    funding: dict[str, str]           # governor -> its capital budget in article 6.1 of the same version of the law
    count: int                        # projects found; a different number stops the ingest
    source_status: str                # what the source line says about the version
    sector_of: dict[str, str] = field(default_factory=dict)  # governors with one sector print no sector heading

    @property
    def path(self) -> Path:
        return FOLDER / self.file if not self.file.startswith("../") else (FOLDER / self.file).resolve()

    @property
    def csv(self) -> Path:
        return FOLDER / f"{self.year}_{self.as_of}_{'enacted' if self.status == ENACTED else 'list'}_projects.csv"

    @property
    def key(self) -> str:
        return f"investments_{self.year}_{self.as_of}"


_ONE_SECTOR = {CULTURE: "Соёл", OLYMPIC: "Спорт"}
VERSIONS = (
    # The enacted annex is a Word file without pages; the same list on the investment site is a PDF with pages. They
    # were compared row by row (names, places, years, amounts): `_check_2023` repeats it.
    AnnexVersion(2023, ENACTED, "2022-11-11", "2023_publicinvestment.pdf",
                 "https://publicinvestment.gov.mn/files/2023.pdf",
                 "8afa7f9a555079e6777a881aad88551457efe6277bde31b01fce6e7f3536c611", "no_code", (35, 56), {CULTURE: "144237.3", OLYMPIC: "48823.2"}, 112,
                 "төсвийн хөрөнгө оруулалтын сайт, УИХ-ын «Эцсийн найруулга»-тай тулгасан", _ONE_SECTOR),
    AnnexVersion(2024, ENACTED, "2023-11-10", "../laws/2024_tosviin_tuhai_huuli_original_2023-11-10.pdf",
                 "https://parliament.mn/files/e9df7a2f708549168879a74feac1952b/?d=1",
                 "cbabb136ab1dc57d1b347c46e5271582ffdc85c5acd5cc6ae43b84a840ef833e", "grid", (137, 212),
                 {CULTURE: "154881.0", OLYMPIC: "72353.4"}, 130, "УИХ-ын баталсан эх", _ONE_SECTOR),
    AnnexVersion(2024, AMENDED_LIST, "2024-08-30", "2024_publicinvestment.pdf",
                 "https://publicinvestment.gov.mn/files/2024.pdf",
                 "4048fc7f799a8dfef2a155d664306b1a6a7527e4e581e3a1c0ee3a5b7289aec8", "initial_total", (55, 64),
                 {MINISTRY: "244691.4"}, 141, "төсвийн хөрөнгө оруулалтын сайт, дүн нь тодотгосон хуультай тэнцсэн"),
    AnnexVersion(2025, ENACTED, "2024-12-12", "../laws/2025_toriin_medeelel_48_2024-12-16.pdf",
                 "https://parliament.mn/files/3aaa9676a90b48af8cffbd785f0550a6/?d=1",
                 "01260e74788a8391539b03ea8c96a6f6db08cfc9968887ad34489a2fc63910b1", "rotated", (125, 130),
                 {MINISTRY: "145245.7"}, 50, "«Төрийн мэдээлэл» 2024 оны №48"),
    AnnexVersion(2025, AMENDED_LIST, "2025-07-09", "2025_publicinvestment.pdf",
                 "https://publicinvestment.gov.mn/files/2025.pdf",
                 "bf4c88dc71a2ed65ec15ab4b52720abcd8b7aa124fcc1cb889ff0a58fd7e0229", "initial_total", (33, 37),
                 {MINISTRY: "125564.5"}, 48, "төсвийн хөрөнгө оруулалтын сайт, дүн нь тодотгосон хуультай тэнцсэн"),
    # Headed "Төсөл", but the ministry's total is the first-enacted law's capital budget to the last digit.
    AnnexVersion(2026, ENACTED, "2025-11-12",
                 "2026_tosviin_horongo_oruulaltiin_tusliin_huvilbar_publicinvestment.pdf",
                 "https://publicinvestment.gov.mn/files/2026.pdf",
                 "e167c64b51800e148eba6252f6c7da8c50ca73243b966a29c8dd345ff3d3df2c", "code_first", (20, 24),
                 {MINISTRY: "199661.3"}, 83, "төсвийн хөрөнгө оруулалтын сайт, дүн нь анх баталсан хуультай тэнцсэн"),
    AnnexVersion(2027, FIFTH_READING, "2026-11-13", "2027_budget_annex_2_5th_reading_2026-11-13.pdf",
                 "https://lawforum.parliament.mn/files/18590/?d=1",
                 "c29b8b3bf405735ecd585ce75b58e78dfb117e94489025ad8b52c8a0ae162c09", "code_first", (22, 26),
                 {MINISTRY: "319733.1"}, 94, "2026-11-13, нийт дүн нь баталсан хуультай тэнцсэн"),
)

# Where each printed column goes: law_no, label, code, start, end, initial, latest, total, funding.
_LAYOUTS = {
    "docx": ("law_no", "label", "start", "end", "total", "funding"),
    "no_code": ("law_no", "label", "start", "end", "total", "funding"),
    "grid": ("law_no", "label", "code", "start", "end", "initial", "total", "funding", "source"),
    "initial_total": ("law_no", "label", "code", "start", "end", "initial", "total", "funding", "source"),
    "rotated": ("law_no", "label", "code", "start", "end", "initial", "latest", "total", "funding"),
    "code_first": ("code", "label", "start", "end", "initial", "latest", "total", "funding"),
}
_GRID_2024 = (58, 127, 278, 367, 413, 464, 536, 614, 688, 779)  # the original 2024 annex: column borders in points
_KIND = re.compile(r"^(?:I|II|III|IV)\. (.+)$")
_GOVERNOR = re.compile(r"(?:САЙД|ДАРГА|АУДИТОР|ПРОКУРОР|ШҮҮГЧ)$")
_GROUPS = {"Шинэ", "Шилжих", "Үргэлжлүүлэн хэрэгжүүлэх", "Шинээр хэрэгжүүлэх", "Шинээр эхлэх"}


def _text(cell: str | None) -> str:
    """Cell text on one line; a hyphen at a line end belongs to the name (Баян-\\nӨлгий)."""
    return " ".join((cell or "").replace("-\n", "-").split())


def _docx_rows(path: Path) -> list[tuple[int, list[str]]]:
    import zipfile
    from xml.etree import ElementTree

    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    return [(0, [" ".join("".join(t.text or "" for t in cell.iter(w + "t")).split()) for cell in row.iter(w + "tc")])
            for row in root.iter(w + "tr")]


def _upright(path: Path, pages: tuple[int, int]) -> io.BytesIO:
    """The gazette prints the annex sideways: the same pages turned upright."""
    import pymupdf

    source, target = pymupdf.open(path), pymupdf.open()
    for number in range(pages[0] - 1, pages[1]):
        box = source[number].rect
        page = target.new_page(width=box.height, height=box.width)
        page.show_pdf_page(page.rect, source, number, rotate=270)
    return io.BytesIO(target.tobytes())


def _grid_rows(page) -> list[list[str]]:
    """The 2024 annex draws boxes inside its cells, which splits or hides cells: take each row's height from the
    detected table and cut the columns at their fixed borders."""
    rows = []
    for table in page.find_tables():
        if len(table.rows) < 3 or table.bbox[2] - table.bbox[0] < 600:
            continue  # the box around one project code
        tops = [row.bbox[1] for row in table.rows if row.cells[0]] + [table.bbox[3]]
        for top, bottom in zip(tops, tops[1:]):
            rows.append([page.crop((x0, top, x1, bottom)).extract_text() or ""
                         for x0, x1 in zip(_GRID_2024, _GRID_2024[1:])])
    return rows


def _pdf_rows(version: AnnexVersion) -> list[tuple[int, list[str]]]:
    import pdfplumber

    first, last = version.pages
    source = _upright(version.path, version.pages) if version.layout == "rotated" else version.path
    offset = first if version.layout == "rotated" else 1
    rows: list[tuple[int, list[str]]] = []
    with pdfplumber.open(source) as document:
        for number in range(first, last + 1):
            page = document.pages[number - offset]
            if version.layout == "grid":
                rows += [(number, row) for row in _grid_rows(page)]
            else:
                width = len(_LAYOUTS[version.layout])
                for table in page.extract_tables():
                    if len(table[0]) == width:
                        rows += [(number, row) for row in table]
                    else:  # a page whose grid has extra, always merged columns: a full row still has its own cells
                        cells = [[cell for cell in row if cell is not None] for row in table]
                        rows += [(number, row) for row in cells if len(row) == width]
            page.close()
    return rows


def _amount(text: str) -> Decimal | None:
    text = text.replace(",", "").replace(" ", "")
    return Decimal(text) if re.fullmatch(r"-?\d+(?:\.\d+)?", text) else None


def _split_place(label: str) -> tuple[str, str, str]:
    """'Name /Аймаг, сум/' -> name, aimag, soum. A name can hold slashes of its own: the last pair is the place."""
    match = re.fullmatch(r"(.+)/([^/]+)/([^/]*)", label) or re.fullmatch(r"(.+)/([^/]+)()", label)
    if not match:
        return label, "", ""
    province, _, district = match[2].partition(", ")
    name = " ".join(f"{match[1]} {match[3]}".split())
    return name, re.sub(r"-\s+", "-", province.strip(" ,")), district.strip()


def extract(version: AnnexVersion) -> list[dict]:
    """The projects of the version's governors. Raises when a printed funding subtotal is not their sum."""
    raw = _docx_rows(version.path) if version.layout == "docx" else _pdf_rows(version)
    wanted = {name.upper(): name for name in version.funding}
    columns = _LAYOUTS[version.layout]
    projects: list[dict] = []
    expected: list[tuple[str, tuple, Decimal]] = []  # (heading, the keys its projects share, printed funding)
    governor = sector = kind = group = ""
    for page, cells in raw:
        if len(cells) != len(columns):
            continue
        row = {name: _text(cell) for name, cell in zip(columns, cells)}
        label, funding = row["label"], _amount(row["funding"])
        code = row.get("code", "").replace(" ", "")
        if funding is None:
            # A name cut by a page break goes on in a row that holds nothing else.
            if governor and projects and label and not any(row[k] for k in columns if k != "label"):
                projects[-1]["_label"] += " " + label
            continue
        is_project = bool(re.fullmatch(r"\d{4}", row["start"]))
        if not is_project:
            if label.upper() in wanted:
                governor, kind, group = wanted[label.upper()], "", ""
                sector = version.sector_of.get(governor, "")
                expected.append((label, (governor,), funding))
            elif _GOVERNOR.search(label) and label == label.upper():
                governor = ""
            elif not governor:
                continue
            elif label in SECTORS:
                sector, kind, group = label, "", ""
                expected.append((label, (governor, sector), funding))
            elif match := _KIND.match(label):
                kind, group = match[1], ""
                expected.append((label, (governor, sector, kind), funding))
            elif label in _GROUPS:
                group = label
                expected.append((label, (governor, sector, kind, group), funding))
            else:
                raise ValueError(f"{version.file} х. {page}: танигдаагүй мөр «{label}».")
            continue
        if not governor:
            continue
        projects.append({
            "page": page or "", "governor": governor, "law_no": row.get("law_no", ""), "sector": sector, "kind": kind,
            "project_id": code, "_label": label, "start_year": row["start"], "end_year": row["end"],
            **{f"{column}_million": row.get(column, "").replace(",", "")
               for column in ("initial", "latest", "total", "funding")}, "_group": group})
    for project in projects:
        project["project_name"], project["province_or_city"], project["soum_or_district"] = _split_place(project["_label"])
    if {keys[0] for _, keys, _ in expected} != set(version.funding):
        raise ValueError(f"{version.file}: сайдын багц олдсонгүй.")
    for heading, keys, printed in expected:
        part = [Decimal(p["funding_million"]) for p in projects
                if (p["governor"], p["sector"], p["kind"], p["_group"])[:len(keys)] == keys]
        actual = sum(part, Decimal(0))
        if abs(actual - printed) > max(Decimal("0.5"), ROUNDING * len(part)):
            raise ValueError(f"{version.file}: {' / '.join(keys)} — {actual}, хэвлэсэн дүн {printed} сая ₮.")
        if len(keys) == 1 and abs(printed - Decimal(version.funding[keys[0]])) > Decimal("0.1"):
            raise ValueError(f"{version.file}: {heading} {printed}, хуулийн 6.1-д {version.funding[keys[0]]} сая ₮.")
    return projects


def _check_2023(projects: list[dict]) -> list[str]:
    """Rows of the PDF that differ from the enacted Word file (lawforum.parliament.mn/files/1835)."""
    word = AnnexVersion(2023, ENACTED, "2022-11-11", "2023_budget_annex_2_original_2022-11-11.docx",
                        "https://lawforum.parliament.mn/files/1835/?d=1",
                        "1183eda15c7d6a067a6b229f204e412b0549e244f17f596d2da0b71668159db0", "docx", None,
                        VERSIONS[0].funding, VERSIONS[0].count, "", _ONE_SECTOR)
    columns = ("project_name", "province_or_city", "soum_or_district", "start_year", "end_year", "total_million",
               "funding_million")

    def plain(row: dict) -> list[str]:
        return [re.sub(r"[\s\-–\"“”]", "", row[column]).casefold() for column in columns]

    enacted = {row["law_no"]: plain(row) for row in extract(word)}
    return [f"{row['law_no']}: {plain(row)} ≠ {enacted.get(row['law_no'])}" for row in projects
            if plain(row) != enacted.get(row["law_no"])]


def prepare(version: AnnexVersion) -> int:
    if hashlib.sha256(version.path.read_bytes()).hexdigest() != version.sha256:
        raise ValueError(f"{version.file} өөрчлөгдсөн байна. Хувилбарыг нягтална уу.")
    projects = extract(version)
    if version.year == 2023 and (different := _check_2023(projects)):
        raise ValueError("2023 оны хавсралт УИХ-ын эхээс зөрж байна: " + "; ".join(different))
    temporary = version.csv.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(projects)
    temporary.replace(version.csv)
    return len(projects)


if __name__ == "__main__":
    for annex in VERSIONS:
        print(f"{annex.year} {annex.status}: {prepare(annex)} төсөл — {annex.csv.name}")
