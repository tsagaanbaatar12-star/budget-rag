"""Annual investment funding in the submitted budget bill, by sector or project."""

from __future__ import annotations

import re
import sqlite3
from decimal import Decimal

from .investment_annex import AMENDMENT_STATUS, STATUS
from .population import CAPITAL, COUNTRY
from .verification import RowClaim
from .sql_common import SqlResult, _YEAR, _format_mnt, _readable

_MISSING = SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())
_PROJECT_CODE = re.compile(r"\b(?:УТ|OT|ОТ)\s*\d{9,10}\b", re.I)
_NATURAL_HISTORY = re.compile(r"байгалийн\s+түүхийн\s+музей", re.I)

_LOCAL_CENTER = re.compile(r"соёлын\s+төв", re.I)
_LOCAL_BUILDING = re.compile(r"төсөвлө|төсөвт\s+тус|төсл\w*\s+тус|барихаар|барих|барилг\w*.*тусга", re.I)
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
    asks_total = bool(re.search(r"нийт\s+өртөг|барилг\w*\s+өртөг", question, re.I))
    for row in matches:
        lines.append(f"- {row['fiscal_year']} он · {row['budget_status']} · {row['project_id']} — "
                     f"{_format_mnt(row['annual_funding_100th_mnt'])} тухайн жилийн санхүүжилт.")
        if asks_total:
            cost = row["total_cost_100th_mnt"]
            lines.append(f"  Барилгын нийт төсөвт өртөг — {_format_mnt(cost)}." if cost else
                         "  Барилгын нийт өртөг. Энэ талаарх мэдээлэл одоогийн санд алга")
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


def project_fields(connection: sqlite3.Connection, year: int, version: str, project_id: str,
                   measures: tuple[str, ...]) -> SqlResult:
    """Read only the requested fields of one identified project and annex."""
    rows = connection.execute(
        "SELECT * FROM investments WHERE fiscal_year = ? AND budget_status = ? AND project_id = ? "
        "AND record_type = 'project' AND source_page IS NOT NULL", (year, version, project_id)
    ).fetchall()
    if len(rows) != 1:
        return _MISSING
    row = rows[0]
    place = ", ".join(part for part in (row["province_or_city"], row["soum_or_district"]) if part)
    heading = f"**{row['project_name']}** ({place}, {project_id}) · {year} оны төсвийн {version}"
    lines = [heading, ""]
    fields = {
        "funding": (f"{year} онд санхүүжүүлэхээр тусгасан дүн", "annual_funding_100th_mnt", _format_mnt),
        "cost": ("Нийт төсөвт өртөг", "total_cost_100th_mnt", _format_mnt),
        "end_year": ("Дуусахаар төлөвлөсөн он", "end_year", str),
    }
    claims = []
    source, = _source(rows)
    for measure in measures:
        label, column, format_value = fields[measure]
        value = row[column]
        known = value is not None and (measure == "funding" or value > 0)
        lines.append(f"- {label} — **{format_value(value)}**." if known else f"- {label} — {_MISSING.text}.")
        if known:
            claims.append(RowClaim("investments", row["id"], year, version, column, value,
                                   source, (heading, lines[-1]), scope=heading))
    if "end_year" in measures:
        lines.append("Хавсралтад төлөвлөсөн оныг бичсэн. Ашиглалтад орох өдрийг тусгаагүй.")
    return SqlResult("\n".join(lines), (source,), claims=tuple(claims))


def _detail(row: sqlite3.Row) -> str:
    return (f"- {row['project_id']} · {row['project_name']} ({row['province_or_city']}) — "
            f"{_format_mnt(row['annual_funding_100th_mnt'])}, х. {row['source_page']}")


def _one_project(rows: list[sqlite3.Row], question: str, label: str,
                 named: list[sqlite3.Row] | None = None) -> SqlResult:
    code = _PROJECT_CODE.search(question)
    if code:
        requested = re.sub(r"\s+", "", code[0]).upper()
        matches = [r for r in rows if r["project_id"] == requested]
    elif named is not None:
        matches = named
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
    funding = _format_mnt(amount) if named is not None else _readable(amount)
    short = f"{label} — {row['project_name']}. Тухайн жилд санхүүжүүлэх дүн **{funding}**."
    if _WHEN_OR_TOTAL.search(question):
        short += "\n\n" + _span_and_cost(row)
        others = [other for other in rows if other is not row and other["kind"] != row["kind"]
                  and not code and named is None and _NATURAL_HISTORY.search(other["project_name"])]
        for other in others:  # the exhibits' equipment is a project of its own, not in the building's cost
            short += (f"\n\nТусдаа төсөл: {other['project_name']}. " + _span_and_cost(other, opening=False)
                      + " Барилгын өртөгт ороогүй.")
            matches = [*matches, other]
    return SqlResult("\n".join(map(_detail, matches)), _source(matches), summary=short)


# "… хэзээ ашиглалтад орох вэ, нийт хэдэн төгрөг шаардлагатай вэ?" (owner's test question, 2026-12-14) got one
# year's funding only. The annex has the planned years and the costs; no opening date.
_WHEN_OR_TOTAL = re.compile(r"хэзээ|дуус|ашиглалт|нийт|өртөг|шаардлагатай|хугацаа|хэдэн\s+жил", re.IGNORECASE)


def _span_and_cost(row: sqlite3.Row, opening: bool = True) -> str:
    text = ""
    if row["start_year"] and row["end_year"]:
        text = f"Хэрэгжих хугацаа {row['start_year']}–{row['end_year']} он (хавсралтын төлөвлөгөөгөөр). "
        if opening:
            text += (f"Ашиглалтад орох өдрийг хавсралт заадаггүй, {row['end_year']} он нь төлөвлөсөн дуусах он. ")
    if row["total_cost_100th_mnt"]:
        text += f"Энэ хавсралтаар санал болгосон нийт төсөвт өртөг **{_readable(row['total_cost_100th_mnt'])}**"
        if row["initial_cost_100th_mnt"]:
            text += f", анхны төсөвт өртөг {_readable(row['initial_cost_100th_mnt'])}"
        text += "."
    return text.strip()


def is_project_cost_change(question: str) -> bool:
    return bool((_NATURAL_HISTORY.search(question) or _PROJECT_CODE.search(question))
                and re.search(r"өртөг|өртгийн", question, re.I)
                and re.search(r"анх|эхний", question, re.I)
                and re.search(r"өсс|нэмэгд|зөрүү|өөрчлөгд|буур", question, re.I))


def _project_cost_change(connection: sqlite3.Connection, question: str) -> SqlResult:
    code = _PROJECT_CODE.search(question)
    project = re.sub(r"\s+", "", code[0]).upper() if code else None
    years = {int(year) for year in _YEAR.findall(question)}
    status = None
    if re.search(r"тодотго|4,?\s*5\s+дахь\s+хэлэлц", question, re.I):
        status = AMENDMENT_STATUS
    elif re.search(r"өргөн\s+мэдүүл|төсвийн\s+төсөл", question, re.I):
        status = STATUS
    matches = [row for row in connection.execute(
        "SELECT * FROM investments WHERE record_type='project' AND source_page IS NOT NULL "
        "AND budget_status IN (?, ?) ORDER BY fiscal_year DESC, csv_row", (AMENDMENT_STATUS, STATUS))
        if (row["project_id"] == project if project else
            row["kind"] == "Барилга байгууламж" and _NATURAL_HISTORY.search(row["project_name"]))
        and (not years or row["fiscal_year"] in years)
        and (status is None or row["budget_status"] == status)]
    if not matches:
        return _MISSING
    latest_year = matches[0]["fiscal_year"]
    selected = [row for row in matches if row["fiscal_year"] == latest_year]
    if len(selected) != 1:
        return _MISSING
    row = selected[0]
    initial, latest, proposed = (row[key] for key in (
        "initial_cost_100th_mnt", "latest_cost_100th_mnt", "total_cost_100th_mnt"))
    if not initial or not proposed:
        return _MISSING
    change = proposed - initial
    comparison = (f"Анхны дүнгээс **{_format_mnt(abs(change))}**-өөр "
                  f"{'өссөн' if change > 0 else 'буурсан'}.") if change else "Өртгийн зөрүү 0 төгрөг."
    text = (f"**{row['project_name']} · {latest_year} оны {row['budget_status']}**\n\n"
            f"Анхны төсөвт өртөг **{_format_mnt(initial)}**, энэ хавсралтаар санал болгосон нийт өртөг "
            f"**{_format_mnt(proposed)}**. {comparison}")
    if latest and latest != proposed:
        text += (f"\n\nХавсралтын «сүүлийн төсөвт өртөг» баганад **{_format_mnt(latest)}** "
                 f"гэж бичсэн. Анхны өртөгтэй харьцуулсан зөрүү {_format_mnt(latest - initial)}.")
    sources = list(_source([row]))
    if re.search(r"баримт|нягтл|харьцуулж|шалгах", question, re.I):
        from .policy_analysis import find_answer

        policy = find_answer(connection, "Төсөвт өртөг өссөн бол ямар баримт шалгах вэ?")
        if policy:
            advice, evidence = policy
            text += "\n\n" + advice.advice
            sources.extend(f"[Төсвийн тухай хууль, {chunk.metadata['page_or_section']}]"
                           f"({chunk.metadata['source_url']})" for chunk in evidence)
        else:
            text += "\n\nХолбогдох хуулийн заалтын тухай. Энэ талаарх мэдээлэл одоогийн санд алга"
    return SqlResult(text, tuple(sources))


def project_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Use one complete annex for project metrics."""
    if is_heritage_projects_question(question):
        return heritage_projects_answer(connection, question)
    years = set(_YEAR.findall(question))
    if len(years) > 1 or re.search(r"анх\s+баталсан\s+хууль|батлагдсан\s+хууль|гүйцэтгэл|бодитоор", question, re.I):
        return _MISSING
    if is_project_cost_change(question):
        return _project_cost_change(connection, question)
    if re.search(r"батлагд|баталсан", question, re.I) or (
            re.search(r"өртөг", question, re.I) and not (_NATURAL_HISTORY.search(question) or _PROJECT_CODE.search(question))):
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
    if code or _NATURAL_HISTORY.search(question):
        return _one_project(rows, question, label)
    place = place_named(question)
    named = [row for row in rows if row["source_page"] is not None
             and (not place or row["province_or_city"].strip() == place)
             and len(row["project_name"].split()) >= 3
             and re.search(r"\b" + re.escape(row["project_name"].casefold()), question.casefold())]
    if named:
        return _one_project(rows, question, label, named=named)

    # 'Соёл, спорт цогцолбор' is classified by its section in the annex, not by words in its name.
    sectors = {row["sector"] for row in rows if row["sector"].casefold() in question.casefold()}
    if len(sectors) != 1:
        return _MISSING
    sector = sectors.pop()
    projects = [row for row in rows if row["sector"] == sector]
    total = sum(row["annual_funding_100th_mnt"] for row in projects)
    label += f" — {sector.lower()}ын салбар"
    if _BUILD_OR_REPAIR.search(question) and not re.search(r"хув|эзэл|эзл|дундаж", question, re.I):
        return sector_works_answer(connection, sector, question)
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


# "Хөрөнгө оруулалт хот, хөдөөгийн иргэдэд тэгш хүрч байна уу?": how the annex splits the sector's investment
# between Ulaanbaatar, the aimags and national projects (owner, 2026-12-14). A plan, not spending, and no
# population: the answer says that fairness cannot be judged from these figures alone.
_BY_PLACE = re.compile(
    r"хот\w*[\s,]+(?:болон\s+|ба\s+)?хөдөө|хөдөө\w*[\s,]+(?:болон\s+|ба\s+)?хот|нийслэл\w*\s+(?:болон|ба)\s+(?:орон\s+нутаг|айма?г)"
    r"|(?:айма?г|орон\s+нутаг)\w*\s+(?:болон|ба)\s+(?:нийслэл|улаанбаатар)|тэгш\s+хүртээмж|аймаг\s+(?:аймгаар|бүрээр)"
    r"|аймгаар|бүс\s+нутгаар|газар\s+зүйн",
    re.IGNORECASE,
)
_INVESTMENT_WORD = re.compile(r"хөрөнгө\s+оруулалт|барилг|төсөл\w*\s+хуваарил", re.IGNORECASE)
_SECTORS = (("Соёл", r"соёл"), ("Спорт", r"спорт"), ("Аялал жуулчлал", r"аялал\s+жуулчлал"))
_NATIONAL_PLACES = {"улсын хэмжээнд", "хангайн бүс", ""}


def is_investment_by_place_question(question: str) -> bool:
    return bool(_BY_PLACE.search(question) and _INVESTMENT_WORD.search(question))


def _population(connection: sqlite3.Connection) -> tuple[int | None, dict[tuple[str, str], int], str]:
    """The newest year of the NSO population table: {(place, area): people} and its source; empty when the
    table was never collected (population.py)."""
    year = connection.execute("SELECT MAX(year) FROM population").fetchone()[0]
    if year is None:
        return None, {}, ""
    rows = connection.execute("SELECT place, area, people, source_url FROM population WHERE year = ?", (year,)).fetchall()
    return year, {(row["place"], row["area"]): row["people"] for row in rows}, rows[0]["source_url"]


def _per_person(amount_100th_mnt: int, people: int) -> str:
    return f"{Decimal(amount_100th_mnt) / 100 / people:,.0f} төгрөг"


def investment_by_place_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """The investment annexes split by place: Ulaanbaatar, the aimags, national or regional projects, and per
    person with the NSO's population (owner, 2026-12-14). Each annex (the 2026 amendment, the 2027 bill) is shown
    on its own, never added to the other."""
    sectors = [name for name, pattern in _SECTORS if re.search(pattern, question, re.I)]
    years = {int(year) for year in _YEAR.findall(question)}
    rows = connection.execute(
        "SELECT * FROM investments WHERE record_type = 'project' AND source_page IS NOT NULL "
        "AND budget_status IN (?, ?) ORDER BY fiscal_year, csv_row", (AMENDMENT_STATUS, STATUS)).fetchall()
    rows = [row for row in rows if (not sectors or row["sector"] in sectors) and (not years or row["fiscal_year"] in years)]
    if not rows:
        return _MISSING
    what = " ба ".join(name.lower() for name in sectors) + "ын салбарын" if sectors else "яамны багцын"
    people_year, people, people_url = _population(connection)
    aimags = {place for place, area in people if area == "all" and place not in {COUNTRY, CAPITAL}}
    aimag_people = sum(people[(place, "all")] for place in aimags)
    short, lines, sources = [], [], []
    for (year, status) in dict.fromkeys((row["fiscal_year"], row["budget_status"]) for row in rows):
        annex = [row for row in rows if (row["fiscal_year"], row["budget_status"]) == (year, status)]
        total = sum(row["annual_funding_100th_mnt"] for row in annex)
        groups = {"Улаанбаатар": [], "Аймгууд": [], "Улсын хэмжээний, бүсийн": []}
        for row in annex:
            place = row["province_or_city"].strip()
            key = ("Улаанбаатар" if place.casefold() == "улаанбаатар"
                   else "Улсын хэмжээний, бүсийн" if place.casefold() in _NATIONAL_PLACES else "Аймгууд")
            groups[key].append(row)
        label = f"{year} оны {status}"
        parts = []
        for name, members in groups.items():
            if not members:
                continue
            amount = sum(row["annual_funding_100th_mnt"] for row in members)
            share = Decimal(amount) * 100 / total if total else Decimal(0)
            where = (f", {len({row['province_or_city'].strip() for row in members})} аймагт"
                     if name == "Аймгууд" else "")
            head = people.get((CAPITAL, "all")) if name == "Улаанбаатар" else aimag_people if name == "Аймгууд" else 0
            each = f", нэг хүнд {_per_person(amount, head)}" if head else ""
            parts.append(f"{name}: {len(members)} төсөл{where}, {_readable(amount)} ({share:.1f}%){each}")
        short.append(f"**{label}**, {what} хөрөнгө оруулалт {_readable(total)}.\n"
                     + "\n".join(f"- {part}" for part in parts))
        by_place: dict[str, int] = {}
        for row in groups["Улаанбаатар"] + groups["Аймгууд"]:
            place = row["province_or_city"].strip()
            by_place[place] = by_place.get(place, 0) + row["annual_funding_100th_mnt"]
        if people:
            without = sorted(aimags - set(by_place))
            ranked = sorted(by_place.items(), key=lambda item: -Decimal(item[1]) / people.get((item[0], "all"), 1))
            detail = [f"- {place}: {_format_mnt(amount)}, хүн ам {people[(place, 'all')]:,}, нэг хүнд "
                      f"{_per_person(amount, people[(place, 'all')])}" if (place, "all") in people
                      else f"- {place}: {_format_mnt(amount)} (хүн амын тоо олдсонгүй)" for place, amount in ranked]
            if without:
                detail.append(f"- Төсөлгүй аймаг ({len(without)}): {', '.join(without)}")
                short[-1] += f"\n- Төсөлгүй аймаг: {len(without)}"
        else:
            detail = [f"- {place}: {_format_mnt(amount)}" for place, amount in sorted(by_place.items(), key=lambda i: -i[1])]
        lines.append(f"**{label}** ({len(annex)} төсөл, нийт {_format_mnt(total)})\n" + "\n".join(detail))
        sources.extend(_source(annex))
    note = "Эдгээр нь тухайн жилд олгохоор төлөвлөсөн санхүүжилт, бодит зарцуулалт биш. Аймгийн дүнд аймгийн төв, сумын " \
           "төслүүд хамт орсон, улсын хэмжээний төслийг аль нэг газарт хуваагаагүй."
    if people:
        country, urban, rural = (people.get((COUNTRY, area), 0) for area in ("all", "urban", "rural"))
        note += (f" Нэг хүнд ногдохыг ҮСХ-ны {people_year} оны хүн амаар бодов (Улаанбаатар {people[(CAPITAL, 'all')]:,}, "
                 f"{len(aimags)} аймаг {aimag_people:,} хүн)."
                 + (f" Тэр онд хүн амын {Decimal(urban) * 100 / country:.1f}% нь хотод, {Decimal(rural) * 100 / country:.1f}% нь "
                    f"хөдөөд амьдарч байв." if country else "")
                 + " Нэг жилийн барилгын санхүүжилт тэгш хүртээмжийг дангаараа хэмжихгүй: үйлчилгээ хүртэх зай, одоо "
                   "байгаа барилгын хүчин чадал, олон жилийн хөрөнгө оруулалт хэрэгтэй, тэдгээр санд ороогүй.")
        sources.append(f"[ҮСХ, хүн амын тоо аймаг, нийслэл, хот/хөдөөгөөр (DT_NSO_0300_004V1), {people_year}]({people_url})")
    else:
        note += (" Тэгш хүртээмжтэй эсэхийг дүгнэхэд хүн амын тоо, үйлчилгээ хүртэх зай, одоо байгаа барилгын хүчин "
                 "чадал хэрэгтэй. Тэдгээр мэдээлэл санд ороогүй.")
    summary = "\n\n".join(short) + "\n\n" + note
    return SqlResult("\n\n".join(lines) + "\n\n" + note, tuple(sources), summary=summary)


# "Ховд аймагт соёлын салбарт ямар барилга барих гэж байна, хэдэн төгрөг төсөвлөсөн бэ?" (owner's test question,
# 2026-12-14): it got "санд алга" although the annexes list the aimag's projects. One aimag (or the capital), each
# annex apart. "Төв" needs "аймаг" after it (the word also means a centre); "Сүхбаатар дүүрэг" is in the capital.
AIMAGS = ("Архангай", "Баян-Өлгий", "Баянхонгор", "Булган", "Говь-Алтай", "Говьсүмбэр", "Дархан-Уул", "Дорноговь",
          "Дорнод", "Дундговь", "Завхан", "Орхон", "Өвөрхангай", "Өмнөговь", "Сүхбаатар", "Сэлэнгэ", "Төв", "Увс",
          "Ховд", "Хөвсгөл", "Хэнтий", "Улаанбаатар")
_PLACE_PROJECT = re.compile(r"барилг|барих|хөрөнгө\s+оруулалт|төсл|төсөл|байгууламж", re.IGNORECASE)


def place_named(question: str) -> str | None:
    for name in AIMAGS:
        pattern = r"\bтөв\s+айм" if name == "Төв" else rf"\b{re.escape(name)}(?!\w*\s+дүүр)"
        if re.search(pattern, question, re.IGNORECASE):
            return name
    return None


# A sector of the ministry or a general "ямар барилга / төсөл", so that "Улаанбаатарын метроны төсөл" (another
# ministry's object) is not answered with the ministry's projects there.
_GENERAL_ASK = re.compile(r"(?:ямар|аль)\s+(?:\S+\s+)?(?:барилг|төсл|төсөл|байгууламж|хөрөнгө)|төсөл\s+(?:бий|байгаа)"
                          r"|соёл|спорт|аялал\s+жуулчлал|залуучууд", re.IGNORECASE)


def is_place_projects_question(question: str) -> bool:
    return bool(place_named(question) and _PLACE_PROJECT.search(question) and _GENERAL_ASK.search(question))


def place_projects_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """The named aimag's projects in the 2026 amendment annex and the 2027 bill, each annex apart, the sector asked
    about first; another sector's projects are named when the one asked about has none."""
    place = place_named(question)
    sectors = [name for name, pattern in _SECTORS if re.search(pattern, question, re.I)]
    years = {int(year) for year in _YEAR.findall(question)}
    rows = [row for row in connection.execute(
        "SELECT * FROM investments WHERE record_type = 'project' AND source_page IS NOT NULL "
        "AND budget_status IN (?, ?) ORDER BY fiscal_year, csv_row", (AMENDMENT_STATUS, STATUS))
        if row["province_or_city"].strip() == place and (not years or row["fiscal_year"] in years)]
    where = place if place == "Улаанбаатар" else f"{place} аймаг"
    asked = [row for row in rows if not sectors or row["sector"] in sectors]
    if not rows:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. Хөрөнгө оруулалтын хавсралтуудад (2026 оны "
                         f"тодотгол, 2027 оны төсөл) {where}т яамны багцын төсөл алга.", ())
    what = " ба ".join(name.lower() for name in sectors) + "ын салбарын" if sectors else "яамны багцын"
    short, lines = [], []
    if sectors and not asked:
        short.append(f"{where}т {what} төсөл хавсралтуудад алга. Бусад салбарын төслүүд:")
    shown = asked or rows
    for (year, status) in dict.fromkeys((row["fiscal_year"], row["budget_status"]) for row in shown):
        annex = [row for row in shown if (row["fiscal_year"], row["budget_status"]) == (year, status)]
        total = sum(row["annual_funding_100th_mnt"] for row in annex)
        head = f"**{year} оны {status}**, {where}, {what if asked else 'бусад салбарын'} {len(annex)} төсөл, {_readable(total)}:"
        items = [f"- {row['project_name']} ({row['soum_or_district'] or 'сум бичээгүй'}, {row['sector'].lower()}): "
                 f"{year} онд {_readable(row['annual_funding_100th_mnt'])}"
                 + (f", {row['start_year']}–{row['end_year']} онд хэрэгжинэ" if row["start_year"] and row["end_year"] else "")
                 for row in annex]
        short.append(head + "\n" + "\n".join(items))
        lines.append(f"**{year} оны {status}**\n" + "\n".join(_detail(row) for row in annex))
    others = [row for row in rows if asked and row not in asked]
    if others:
        names = ", ".join(sorted({row["sector"].lower() for row in others}))
        short.append(f"Үүнээс гадна {names}ын {len(others)} төсөл бий (дэлгэрэнгүйд).")
        lines.append("**Бусад салбар**\n" + "\n".join(_detail(row) for row in others))
    note = ("Эдгээр нь тухайн жилд олгохоор төлөвлөсөн санхүүжилт, бодит зарцуулалт биш. 2026 оных нь тодотголын "
            "хавсралт, 2027 оных нь УИХ-д өргөн мэдүүлсэн төслийн хавсралт, хоёрыг нэмээгүй.")
    sources = tuple(dict.fromkeys(source for year in dict.fromkeys(row["fiscal_year"] for row in rows)
                                  for source in _source([row for row in rows if row["fiscal_year"] == year])))
    return SqlResult("\n\n".join(lines) + "\n\n" + note, sources, summary="\n\n".join(short) + "\n\n" + note)


# "Улсын хэмжээнд соёлын төв, театр, музей зэрэг шинэ барилга барих, засварлахад хэчнээн төгрөг төсөвлөсөн бэ?" and
# "Түүх, соёлын дурсгалт газруудыг … сэргээн засварлах ажилд энэ жил хэдэн төгрөг …" (owner's test questions,
# 2026-12-14): the first said "санд алга", the second listed a superseded draft beside the law. Each annex apart
# (the 2026 amendment, the 2027 bill), never added; one year's funding, not the multi-year cost.
_BUILD_OR_REPAIR = re.compile(r"барилг|барих|засвар", re.IGNORECASE)
_KINDS = (("Барилга байгууламж", "барилга байгууламж"), ("Их засвар", "их засвар, сэргээн засварлалт"),
          ("Тоног төхөөрөмж", "тоног төхөөрөмж"), ("ТЭЗҮ", "ТЭЗҮ, зураг төсөв"))
_ANNEXES = ((2026, AMENDMENT_STATUS, "2026 оны тодотголын хавсралт (батлагдсан)"),
            (2027, STATUS, "2027 оны төсвийн төсөл (УИХ-д өргөн мэдүүлсэн)"))
_HERITAGE = re.compile(r"дурсгал|соёлын\s+өв|түүх(?:эн|ийн)?,?\s+соёлын|хийд|дуган|сүм", re.IGNORECASE)
_HERITAGE_PROJECT = re.compile(r"сэргээн\s+засвар|соёлын\s+өв|хийд|дуган|ордон|дурсгал|хүрээ(?!лэн)", re.IGNORECASE)
_WHOLE_SECTOR = re.compile(r"салбарын\s+төрийн\s+өмчийн", re.IGNORECASE)  # all the sector's buildings, not heritage
_THIS_YEAR = re.compile(r"энэ\s+(?:он|жил)", re.IGNORECASE)


def _annexes(question: str) -> list[tuple[int, str, str]]:
    years = {int(year) for year in _YEAR.findall(question)}
    if _THIS_YEAR.search(question):
        years.add(2026)
    chosen = [annex for annex in _ANNEXES if not years or annex[0] in years]
    return chosen


def _annex_rows(connection: sqlite3.Connection, year: int, status: str, sector: str | None) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM investments WHERE record_type = 'project' AND source_page IS NOT NULL AND fiscal_year = ? "
        "AND budget_status = ? AND (? IS NULL OR sector = ?) ORDER BY csv_row", (year, status, sector, sector)).fetchall()


def sector_works_answer(connection: sqlite3.Connection, sector: str, question: str) -> SqlResult:
    """A sector's building, repair and equipment projects in each annex, by kind."""
    short, details, sources = [], [], []
    for year, status, name in _annexes(question):
        rows = _annex_rows(connection, year, status, sector)
        if not rows:
            continue
        total = sum(row["annual_funding_100th_mnt"] for row in rows)
        short.append(f"**{name}**, {sector.lower()}ын салбарын {len(rows)} төсөл, {year} онд **{_readable(total)}**:")
        for kind, label in _KINDS:
            part = [row for row in rows if row["kind"] == kind]
            if part:
                museums = [row for row in part if row["category"] == "Музей"]
                of_which = (f", үүнээс музейн {len(museums)} төсөл {_readable(sum(r['annual_funding_100th_mnt'] for r in museums))}"
                            if museums else "")
                short.append(f"- {label}: {len(part)} төсөл, {_readable(sum(r['annual_funding_100th_mnt'] for r in part))}"
                             f"{of_which}")
        other = [row for row in rows if row["kind"] not in {kind for kind, _ in _KINDS}]
        if other:
            short.append(f"- бусад: {len(other)} төсөл, {_readable(sum(r['annual_funding_100th_mnt'] for r in other))}")
        short.append("")
        details += [f"{name}:", *map(_detail, rows), ""]
        sources += _source(rows)
    if not short:
        return _MISSING
    short.append("Эдгээр нь тухайн жилд олгохоор төлөвлөсөн санхүүжилт, бодит зарцуулалт биш. Олон жилийн төслийн нийт "
                 "өртөг нь илүү (дэлгэрэнгүйд). Хоёр хавсралтыг нэмээгүй. Улаанбаатар, бүх аймаг, улсын хэмжээний "
                 "төслүүд орсон.")
    return SqlResult("\n".join(details).strip(), tuple(sources), summary="\n".join(short))


def is_heritage_projects_question(question: str) -> bool:
    return bool(_HERITAGE.search(question) and re.search(r"сэргээн|засвар|хамгаал", question, re.I)
                and re.search(r"\bхэд|хэчнээн|төгрөг|төсөв|төсв|зарцуул|санхүүж", question, re.I)
                and not re.search(r"гэж\s+юу|яагаад|хууль|журам|хариуцлага", question, re.I))


def heritage_projects_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Restoration of historic and cultural sites: the annex projects whose names say so."""
    short, details, sources = [], [], []
    for year, status, name in _annexes(question):
        found = [row for row in _annex_rows(connection, year, status, None)
                 if _HERITAGE_PROJECT.search(row["project_name"]) and row["sector"] == "Соёл"]
        rows = [row for row in found if not _WHOLE_SECTOR.search(row["project_name"])]
        whole = [row for row in found if _WHOLE_SECTOR.search(row["project_name"])]
        if not found:
            continue
        total = sum(row["annual_funding_100th_mnt"] for row in rows)
        short.append(f"**{name}**: түүх, соёлын өв, дурсгалын {len(rows)} төсөлд {year} онд **{_readable(total)}**:")
        short += [f"- {row['project_name']} ({row['province_or_city'].strip() or 'улсын хэмжээнд'}): "
                  f"{_readable(row['annual_funding_100th_mnt'])}, нийт өртөг {_readable(row['total_cost_100th_mnt'])}"
                  for row in sorted(rows, key=lambda row: -row["annual_funding_100th_mnt"])]
        short += [f"Үүнээс гадна «{row['project_name']}» төсөлд {_readable(row['annual_funding_100th_mnt'])}. Салбарын "
                  "бүх төрийн өмчийн барилгад зориулсан тул аль нь дурсгалт барилга болохыг хавсралт заагаагүй, "
                  "дээрх дүнд нэмээгүй." for row in whole]
        rows = found
        short.append("")
        details += [f"{name}:", *map(_detail, rows), ""]
        sources += _source(rows)
    if not short:
        return _MISSING
    short.append("Хөрөнгө оруулалтын хавсралтаас нэрэндээ сэргээн засвар, соёлын өв, хийд, ордон гэсэн төслүүдийг "
                 "авсан. Дурсгалт газар хамгаалах байгууллагуудын урсгал зардал үүнд ороогүй. Тухайн жилд олгохоор "
                 "төлөвлөсөн дүн, бодит зарцуулалт биш." + (" Хоёр хавсралтыг нэмээгүй." if len(sources) > 1 else ""))
    return SqlResult("\n".join(details).strip(), tuple(sources), summary="\n".join(short))
