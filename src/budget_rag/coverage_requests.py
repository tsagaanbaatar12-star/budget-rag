"""Map an explicit question about what is held to a coverage query."""
from __future__ import annotations

import re
import sqlite3

from .budget_law import AMENDED, ORIGINAL
from .culture_statistics import NATIONAL
from . import annex_choice
from .investment_annex import AMENDMENT_STATUS, STATUS
from .investment_versions import ENACTED
from .planner import _named_orgs
from .salary import _OTHER_MINISTRY, _SOME_ORG
from .shilendans import MINISTRY_ID
from .sql_common import SqlResult, _YEAR
from .sql_coverage import CoverageQuery, _coverage_answer, check_coverage, coverage_result
from .sql_investments import AIMAGS
from .sql_transactions import MONTH

_DAILY = re.compile(r"өдөр\s+(?:бүр|тутам)|өдрийн\s+дүн|өдрөөр|өдрийг", re.I)
_UNIQUE = re.compile(r"давхардалгүй|давтаагүй|ялгаатай\s+хүн", re.I)
_STATISTICS = re.compile(r"статистик|үйлчлүүлэгч|үйлчлүүл|үзэгч|үзвэр\s+үз|үйлчилгээ\s+авсан", re.I)


def statistics_limits(question: str) -> bool:
    """An annual series cannot answer daily or unique-person questions."""
    return bool(_STATISTICS.search(question) and (_DAILY.search(question) or _UNIQUE.search(question)))


def _place(question: str) -> str:
    for name in AIMAGS:
        if re.search(rf"\b{re.escape(name)}\s+айм", question, re.I) or (
            name == "Улаанбаатар" and re.search(r"\bУлаанбаатар(?:ын|т| хотын)?\b", question, re.I)
        ):
            return name
    return NATIONAL


def statistics_query(question: str, year: int | None, month: int | None) -> CoverageQuery:
    matched = []
    if re.search(r"музей", question, re.I):
        matched.append("museum_abroad" if re.search(r"гадаадад|гадаад\s+дахь|нүүдлийн", question, re.I) else "museum")
    if re.search(r"соёлын\s+төв", question, re.I):
        matched.append("center")
    if re.search(r"урлагийн\s+байгууллаг|театр", question, re.I):
        matched.append("arts")
    return CoverageQuery("culture_statistics", year, month, metric=matched[0] if len(matched) == 1 else None,
                         scope=_place(question), daily=bool(_DAILY.search(question)),
                         unique_people=bool(_UNIQUE.search(question)))


def coverage_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Answer either the overall inventory or the scope explicitly requested."""
    years = {int(y) for y in _YEAR.findall(question)}
    months = {int(m) for m in MONTH.findall(question)}
    if len(years) > 1 or len(months) > 1:
        return SqlResult("Хамрах хүрээг шалгах нэг он, шаардлагатай бол нэг сарыг бичнэ үү.", ())
    year = next(iter(years), None)
    month = next(iter(months), None)
    if month is not None and (year is None or not 1 <= month <= 12):
        return SqlResult("Хэдэн оны 1–12 дугаар сарын аль тайланг шалгахыг тодруулна уу.", ())

    is_audit = bool(re.search(r"аудит", question, re.I))
    law = re.search(r"төсвийн\s+(?:тухай\s+)?хууль|(?:анх\s+батал|тодотгосон).*төс[өв]", question, re.I)
    is_annex = bool(re.search(r"хавсралт", question, re.I) or
                    not law and re.search(r"хөрөнгө\s+оруулалт", question, re.I))
    daily = bool(_DAILY.search(question))
    place = _place(question)
    if is_audit:
        if place != NATIONAL or _named_orgs(connection, question):
            return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга. Аудитын каталогт аймаг, байгууллага тус бүрийн "
                             "хамрах хүрээг баталгаажуулах бүртгэл алга. Он болон яамны багц, аймгийн байгууллагын "
                             "аудит гэсэн хүрээгээр шалгаж болно.", ())
        local = re.search(r"орон\s+нутгийн|аймгийн\s+байгууллаг", question, re.I)
        scope = "local" if local else "ministry" if re.search(r"яамны\s+багц|сайдын\s+багц", question, re.I) else None
        query = CoverageQuery("audit_documents", year, month, scope=scope, daily=daily)
    elif is_annex and not re.search(r"\b(?:1590|1116)\b|гүйцэтгэл", question, re.I):
        sector = next((name for name, pattern in (
            ("Соёл", r"соёлын\s+салбар"), ("Спорт", r"спортын\s+салбар"),
            ("Аялал жуулчлал", r"аялал\s+жуулчлалын\s+салбар"),
        ) if re.search(pattern, question, re.I)), None)
        version = (AMENDMENT_STATUS if re.search(r"тодотгол", question, re.I)
                   else STATUS if re.search(r"төсвийн\s+төс(?:өл|л)|өргөн\s+мэдүүл", question, re.I) else None)
        if year is not None and (annex_choice.ASKS_ORIGINAL.search(question) or annex_choice.ASKS_ENACTED.search(question)
                                 or version == AMENDMENT_STATUS):
            version = annex_choice.choose(annex_choice.held_versions(connection), year, question) or version or ENACTED
        query = CoverageQuery("investment_annex", year, month, scope=sector, version=version, daily=daily,
                              place=None if place == NATIONAL else place)
    elif _STATISTICS.search(question):
        query = statistics_query(question, year, month)
        if not (query.daily or query.unique_people) and _named_orgs(connection, question):
            near = coverage_result(check_coverage(connection, query))
            return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга. Статистикт нэрлэсэн байгууллагыг "
                             "тусад нь задалж өгөөгүй.\n\n**Тусад нь · статистикийн хамрах хүрээ**\n\n"
                             + near.text, near.source_lines)
    else:
        is_execution = bool(re.search(r"\b1590\b|төсвийн\s+гүйцэтгэл", question, re.I))
        is_payment = bool(re.search(r"\b1116\b|шилэн\s+данс|гүйлгээний\s+тайлан", question, re.I))
        if is_execution or is_payment:
            found = _named_orgs(connection, question)
            central = re.search(r"төв\s+аппарат", question, re.I)
            if _OTHER_MINISTRY.search(question) or len(found) > 1:
                return SqlResult("Шилэн дансны хамрах хүрээг шалгах яамны харьяа нэг байгууллагыг тодруулна уу.", ())
            if not (found or central) and _SOME_ORG.search(question):
                return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга. Байгууллагын бүтэн нэрийг тодруулна уу.", ())
            org_id = found[0][0] if found else MINISTRY_ID if central else None
            query = CoverageQuery("execution_1590" if is_execution else "payments_1116", year, month, org_id,
                                  metric="by_kind" if is_execution and re.search(r"эдийн\s+засгийн\s+ангилал|зарлагын\s+задаргаа",
                                                                                 question, re.I) else None,
                                  daily=daily)
        elif law:
            version = (ORIGINAL if re.search(r"\bанх\s+батал|анхны\s+эх", question, re.I)
                       else AMENDED if re.search(r"тодотгосон", question, re.I) else None)
            scope = "state" if re.search(r"улсын\s+төс[өв]", question, re.I) else "ministry"
            metric = ("current" if re.search(r"урсгал\s+зард", question, re.I) else
                      "capital" if re.search(r"хөрөнгийн\s+зард", question, re.I) else "total")
            if scope == "state" and metric != "total":
                return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга. Каталогт улсын төсвийн нийт зарлагыг "
                                 "хуулийн 7-р зүйлээр шалгана.", ())
            query = CoverageQuery("budget_law", year, month, metric=metric, scope=scope, version=version, daily=daily)
        else:
            return _coverage_answer(connection)
    return coverage_result(check_coverage(connection, query))
