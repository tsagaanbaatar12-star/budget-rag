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

_LOCAL_CENTER = re.compile(r"соёлын\s+төв", re.I)
_LOCAL_BUILDING = re.compile(r"төсөвлө|төсөвт\s+тус|төсл\w*\s+тус|барихаар|барих", re.I)
_PLACE_NAME = r"[А-Яа-яЁёӨөҮү]+(?:[-–][А-Яа-яЁёӨөҮү]+)*"
_PROVINCE = re.compile(rf"\b({_PLACE_NAME})\s+айм(?:гийн|аг|агт)\b", re.I)
_SOUM = re.compile(rf"\b({_PLACE_NAME})\s+сум(?:ын|анд|д)?\b", re.I)
_UNNAMED = {"манай", "танай", "тухайн", "энэ", "тэр", "аль"}


def is_local_center_question(question: str) -> bool:
    return bool(_LOCAL_CENTER.search(question) and _LOCAL_BUILDING.search(question) and _SOUM.search(question))


def local_center_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Look up a named soum's building projects in the full annexes."""
    province = _PROVINCE.search(question)
    soum = _SOUM.search(question)
    if not province or not soum or province[1].casefold() in _UNNAMED or soum[1].casefold() in _UNNAMED:
        return SqlResult("Аль аймгийн, аль сумын соёлын төвийг асууж байна вэ? Аймаг, сумын нэрээ бичээрэй. "
                         "Жишээ нь «[Аймгийн нэр] аймгийн [сумын нэр] суманд соёлын төв барихаар "
                         "төсөвлөсөн үү?» гэж асуугаарай. Оныг мэдэж байвал нэмээрэй.", ())
    years = {int(year) for year in _YEAR.findall(question)}
    status = None
    if re.search(r"анх\s+батал|батлагд|гүйцэтгэл", question, re.I):
        return _MISSING
    if re.search(r"тодотго", question, re.I):
        status = AMENDMENT_STATUS
    elif re.search(r"өргөн\s+мэдүүл|төсвийн\s+төсөл", question, re.I):
        status = STATUS
    rows = connection.execute(
        "SELECT * FROM investments WHERE record_type='project' AND source_page IS NOT NULL "
        "AND kind='Барилга байгууламж' AND budget_status IN (?, ?) ORDER BY fiscal_year, csv_row",
        (AMENDMENT_STATUS, STATUS),
    )
    place = (province[1].casefold(), soum[1].casefold())
    matches = [
        row for row in rows
        if (row["province_or_city"].strip().casefold(), row["soum_or_district"].casefold().split(" сум", 1)[0].strip()) == place
        and _LOCAL_CENTER.search(row["project_name"])
        and (not years or row["fiscal_year"] in years)
        and (status is None or row["budget_status"] == status)
    ]
    if not matches:
        return _MISSING
    lines = [f"{province[1]} аймаг, {soum[1]} сумын соёлын төвийн барилгад дараах жилийн санхүүжилтийг тусгажээ.", ""]
    for row in matches:
        lines.append(f"- {row['fiscal_year']} он · {row['budget_status']} · {row['project_id']} — "
                     f"{_format_mnt(row['annual_funding_100th_mnt'])}.")
    if years - {row["fiscal_year"] for row in matches}:
        missing = ", ".join(map(str, sorted(years - {row["fiscal_year"] for row in matches})))
        lines.append(f"\n{missing} оны хувьд. Энэ талаарх мэдээлэл одоогийн санд алга")
    return SqlResult("\n".join(lines), tuple(dict.fromkeys(source for row in matches for source in _source([row]))))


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
        asks_equipment = bool(re.search(r"үзмэр|тоног|үзүүлэг", question, re.I))
        asks_building = bool(re.search(r"барилг", question, re.I))
        if asks_building and asks_equipment:
            buildings = [row for row in matches if row["kind"] == "Барилга байгууламж"]
            equipment = [row for row in matches if row["kind"] == "Тоног төхөөрөмж"]
            if len(buildings) != 1 or len(equipment) != 1:
                return _MISSING
            building, equipment_row = buildings[0], equipment[0]
            short = (
                f"{label} — Байгалийн түүхийн музей.\n"
                f"- Барилгын санхүүжилт: **{_format_mnt(building['annual_funding_100th_mnt'])}**.\n"
                f"- Үзмэрийн тоноглол, тоног төхөөрөмжийн санхүүжилт: "
                f"**{_format_mnt(equipment_row['annual_funding_100th_mnt'])}**.\n\n"
                "Хавсралтад тоноглолыг тусдаа төслийн кодоор тусгасан. Тоноглолын дүн барилгын дүнд багтаагүй."
            )
            return SqlResult(f"{_detail(building)}\n{_detail(equipment_row)}",
                             _source([building]) + _source([equipment_row]), summary=short)
        if asks_equipment:
            matches = [r for r in matches if r["kind"] == "Тоног төхөөрөмж"]
        elif asks_building:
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
