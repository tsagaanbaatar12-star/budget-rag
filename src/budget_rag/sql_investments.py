"""Annual investment funding in the submitted budget bill, by sector or project."""

from __future__ import annotations

import re
import sqlite3
from decimal import Decimal

from .investment_annex import AMENDMENT_STATUS, STATUS
from .sql_common import SqlResult, _YEAR, _format_mnt, _readable

_MISSING = SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())
_PROJECT_CODE = re.compile(r"\b(?:УТ|OT|ОТ)\s*\d{9,10}\b", re.I)
_NATURAL_HISTORY = re.compile(r"байгалийн\s+түүхийн\s+музей", re.I)


def _source(rows: list[sqlite3.Row]) -> tuple[str, ...]:
    first = rows[0]
    pages = sorted({row["source_page"] for row in rows})
    location = ", ".join(map(str, pages))
    code = f", {first['project_id']}" if len(rows) == 1 else ""
    source = "төсвийн тодотгол" if first["budget_status"] == AMENDMENT_STATUS else "төсвийн тухай хуулийн төсөл"
    return (f"[{first['fiscal_year']} оны {source}, {first['source_status']}, "
            f"2-р хавсралт, х. {location}{code}]({first['source_url']}#page={pages[0]})",)


def _detail(row: sqlite3.Row) -> str:
    return (f"- {row['project_id']} · {row['project_name']} ({row['province_or_city']}) — "
            f"{_format_mnt(row['annual_funding_100th_mnt'])}, х. {row['source_page']}")


def _one_project(rows: list[sqlite3.Row], question: str, label: str) -> SqlResult:
    code = _PROJECT_CODE.search(question)
    if code:
        requested = re.sub(r"\s+", "", code[0]).upper()
        matches = [r for r in rows if r["project_id"] == requested]
    else:
        matches = [r for r in rows if _NATURAL_HISTORY.search(r["project_name"])]
        if re.search(r"үзмэр|тоног|үзүүлэг", question, re.I):
            matches = [r for r in matches if r["kind"] == "Тоног төхөөрөмж"]
        elif re.search(r"барилг", question, re.I):
            matches = [r for r in matches if r["kind"] == "Барилга байгууламж"]
    if len(matches) != 1:
        return _MISSING
    row = matches[0]
    amount = row["annual_funding_100th_mnt"]
    short = f"{label} — {row['project_name']}. Тухайн жилд санхүүжүүлэх дүн **{_readable(amount)}**."
    return SqlResult(_detail(row), _source(matches), summary=short)


def project_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Use one complete annex for project metrics."""
    years = set(_YEAR.findall(question))
    if len(years) > 1 or re.search(r"батлагд|баталсан|гүйцэтгэл|бодитоор|өртөг", question, re.I):
        return _MISSING
    code = _PROJECT_CODE.search(question)
    amendment = bool(re.search(r"тодотго|4,?\s*5\s+дахь\s+хэлэлц", question, re.I))
    draft = bool(re.search(r"өргөн\s+мэдүүл|төсвийн\s+төсөл", question, re.I))
    year = int(next(iter(years))) if years else (2026 if amendment else None)
    if (amendment and year != 2026) or (draft and year == 2026 and not amendment):
        return _MISSING
    if year is None:
        project = re.sub(r"\s+", "", code[0]).upper() if code else None
        year = connection.execute(
            "SELECT MAX(fiscal_year) FROM investments WHERE record_type = 'project' "
            "AND (source_page IS NOT NULL OR ? IS NOT NULL) AND (? IS NULL OR project_id = ?) "
            "AND (? = 0 OR budget_status = ?)",
            (project, project, project, int(draft), STATUS)).fetchone()[0]
    status = AMENDMENT_STATUS if year == 2026 else STATUS
    rows = connection.execute(
        "SELECT * FROM investments WHERE fiscal_year = ? AND budget_status = ? AND record_type = 'project' "
        "ORDER BY csv_row", (year, status)).fetchall()
    if not rows:
        if year == 2026 and code and not amendment and not draft:
            from .sql_budget import _investment_answer

            return _investment_answer(connection, question)
        return _MISSING
    label = f"{year} оны төсвийн {status}"
    if _PROJECT_CODE.search(question) or _NATURAL_HISTORY.search(question):
        return _one_project(rows, question, label)

    # 'Соёл, спорт цогцолбор' is classified by its section in the annex, not by words in its name.
    sectors = {row["sector"] for row in rows if row["sector"].casefold() in question.casefold()}
    if len(sectors) != 1:
        return _MISSING
    sector = sectors.pop()
    projects = [row for row in rows if row["sector"] == sector]
    total = sum(row["annual_funding_100th_mnt"] for row in projects)
    label += f" — {sector.lower()}ын салбар"
    if re.search(r"музей", question, re.I):
        museums = [row for row in projects if row["category"] == "Музей"]
        if not museums or not total or not re.search(r"хув|эзэл|эзл", question, re.I):
            return _MISSING
        part = sum(row["annual_funding_100th_mnt"] for row in museums)
        share = Decimal(part) * 100 / total
        short = (f"{label}. Музейн {len(museums)} төсөлд **{_readable(part)}** буюу салбарын "
                 f"хөрөнгө оруулалтын **{share:.1f}%**-ийг төлөвлөсөн.")
        detail = (f"{_format_mnt(part)} ÷ {_format_mnt(total)} × 100 = {share:.2f}%.\n"
                  "Төслийн нэрэнд «музей» орсон мөрүүдийг хамруулсан. Үүнд хамтарсан цогцолбор, "
                  "сэргээн засвар, үзмэрийн тоноглол багтана.")
        selected = museums
    else:
        if re.search(r"хувь|хувийг|хэдэн хув|барилг|театр|соёлын төв|дундаж|дуус|айм(?:аг|гийн)|сумын|дүүргийн", question, re.I):
            return _MISSING
        short = (f"{label}. Хөрөнгө оруулалтын **{len(projects)} төсөлд** тухайн жилд нийт "
                 f"**{_readable(total)}** санхүүжилт тусгасан.")
        detail = f"{len(projects)} төслийн {year} онд санхүүжих дүнг нэмбэл {_format_mnt(total)}."
        selected = projects
    return SqlResult("\n".join([detail, *map(_detail, selected)]), _source(projects), summary=short)
