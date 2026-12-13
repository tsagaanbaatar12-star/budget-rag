"""Prepare the 2026 and 2027 investment annexes for ingest (requires pdfplumber only for extraction).

Run PYTHONPATH=src python -m budget_rag.investment_annex before ingest. The published
PDF's amount columns are initial cost, latest cost, proposed total cost and annual funding.
"""

from __future__ import annotations

import csv
import hashlib
import urllib.request
from decimal import Decimal
from pathlib import Path

from .config import DATA_ROOT

URL = "https://lawforum.parliament.mn/files/17949/?d=1"
SHA256 = "e74fbed7158abfd83ac8340f5a4d9d33f1c956827689762477aa1ffd287317be"
PDF = DATA_ROOT / "investments" / "2027_budget_bill_annex_2.pdf"
CSV = PDF.with_suffix(".csv")
YEAR = 2027
PROJECT_COUNT = 78
STATUS = "өргөн мэдүүлсэн төсөл"
SUBMITTED = "2026-08-31"
AMENDMENT_URL = "https://lawforum.parliament.mn/files/18368/?d=1"
AMENDMENT_SHA256 = "275380ba7bfaf06c277e17e69557a19813feb69886c90d36722f6e2c49682146"
AMENDMENT_PDF = PDF.with_name("2026_tosviin_todotgol_horongo_oruulaltiin_havsralt_2026-10-06.pdf")
AMENDMENT_CSV = PDF.with_name("2026_budget_amendment_annex_2.csv")
AMENDMENT_STATUS = "тодотголын 4, 5 дахь хэлэлцүүлгийн хавсралт"
AMENDMENT_COUNT = 79
PORTFOLIO = "СОЁЛ, СПОРТ, АЯЛАЛ ЖУУЛЧЛАЛ, ЗАЛУУЧУУДЫН САЙД"
SECTORS = ("Аялал жуулчлал", "Соёл", "Спорт")
FIELDS = (
    "page", "sector", "kind", "project_id", "project_name", "province_or_city", "soum_or_district",
    "start_year", "end_year", "initial_million", "latest_million", "total_million", "funding_million",
)


def _page_rows(page, amendment: bool, page_number: int) -> list[list[str]]:
    table = page.find_table()
    rows = table.extract()
    if not amendment:
        return rows[3:]
    if 22 <= page_number <= 24:
        # The first row on these pages lacks a top border, so the table detector omits it.
        _, top, _, _ = table.bbox
        leading = page.crop((0, 0, page.width, top))
        cells = [leading.crop((left, 0, right, top)).extract_text() for left, _, right, _ in table.rows[0].cells]
        if not cells[0].startswith("УТ"):
            raise ValueError(f"{page_number}-р хуудасны эхний мөрийг уншиж чадсангүй.")
        return [cells, *rows]
    return rows


def extract(path: Path, *, amendment: bool = False) -> list[tuple]:
    import pdfplumber

    projects = []
    totals = {}
    sector = kind = ""
    active = False
    portfolio_funding = None
    pages = range(21, 25) if amendment else range(31, 36)
    with pdfplumber.open(path) as document:
        for page in pages:
            for cells in _page_rows(document.pages[page - 1], amendment, page):
                code, label, start, end, initial, latest, total, funding = cells
                label = label.replace("-\n", "-").replace("\n", " ")
                if label == PORTFOLIO:
                    active = True
                    portfolio_funding = Decimal(funding.replace(",", ""))
                if not active:
                    continue
                if label.startswith("ХОТ БАЙГУУЛАЛТ, БАРИЛГА"):
                    break
                if label in SECTORS:
                    sector = label
                    totals[sector] = Decimal(funding.replace(",", ""))
                    kind = ""
                elif sector and label.startswith(("I.", "II.", "III.", "IV.")):
                    kind = label.split(". ", 1)[1]
                elif sector and code:
                    name, _, place = label.partition(" /")
                    province, _, district = place.rstrip("/").partition(", ")
                    amounts = [cell.replace(",", "") for cell in (initial, latest, total, funding)]
                    projects.append((page, sector, kind, code, name, province, district, start, end, *amounts))

    for name in SECTORS:
        actual = sum(Decimal(row[-1]) for row in projects if row[1] == name)
        if actual != totals[name]:
            raise ValueError(f"{name} — {actual} сая ₮, хавсралтын дүн {totals[name]} сая ₮.")
    if sum(totals.values()) != portfolio_funding:
        raise ValueError("Салбаруудын нийлбэр сайдын багцын дүнтэй таарахгүй байна.")
    return projects


def prepare(*, amendment: bool = False) -> None:
    pdf, csv_path, url, digest = (AMENDMENT_PDF, AMENDMENT_CSV, AMENDMENT_URL, AMENDMENT_SHA256) if amendment else (
        PDF, CSV, URL, SHA256)
    pdf.parent.mkdir(parents=True, exist_ok=True)
    if pdf.exists():
        data = pdf.read_bytes()
    else:
        with urllib.request.urlopen(url, timeout=45) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{pdf.name} өөрчлөгдсөн байна. Хувилбарыг нягтална уу.")
    if not pdf.exists():
        pdf.write_bytes(data)
    rows = extract(pdf, amendment=amendment)
    temporary = csv_path.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        writer.writerows(rows)
    temporary.replace(csv_path)
    print(f"{len(rows)} төсөл — {csv_path}")


if __name__ == "__main__":
    prepare(amendment=True)
    prepare()
