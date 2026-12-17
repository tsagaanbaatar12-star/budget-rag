"""Resolve supported questions to typed requests for fixed budget calculations."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .sql_execution_months import CutoffComparisonPlan

from .budget_law import AMENDED, ORIGINAL
from . import annex_choice
from .recipients import loose_key
from .routing import Route, is_individual_salary_question, mentions_ministry
from .salary import _OTHER_MINISTRY
from .shilendans import MINISTRY_ID
from .sql_common import _YEAR, _named_orgs, organizations_asked

BudgetMeasure = Literal["total", "current", "capital"]
ProjectMeasure = Literal["funding", "cost", "end_year"]
ExecutionMeasure = Literal["approved", "spent", "rate"]

MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"


@dataclass(frozen=True)
class BudgetPlan:
    year: int
    version: str
    measure: BudgetMeasure


@dataclass(frozen=True)
class ExecutionPlan:
    year: int
    org_id: int
    org_name: str


@dataclass(frozen=True)
class ExecutionCutoffPlan:
    year: int
    month: int
    org_id: int | None
    cumulative: bool
    organizations: tuple[tuple[int | None, str], ...] = ()  # two or more named: each is answered on its own


@dataclass(frozen=True)
class ExecutionComponentPlan:
    report: ExecutionPlan
    component: Literal["approved", "spent", "rate", "unspent"]


@dataclass(frozen=True)
class ExecutionComparisonPlan:
    baseline: ExecutionPlan
    comparison: ExecutionPlan
    measure: ExecutionMeasure


@dataclass(frozen=True)
class ProjectPlan:
    year: int
    version: str
    project_id: str
    measures: tuple[ProjectMeasure, ...]


@dataclass(frozen=True)
class SalaryRankingPlan:
    year: int
    organization_type: str
    descending: bool
    limit: int


@dataclass(frozen=True)
class Clarification:
    dataset: str
    message: str
    sources: tuple[str, ...] = ()


QueryPlan = (  # and sql_execution_months.CutoffComparisonPlan
    BudgetPlan | ExecutionPlan | ExecutionCutoffPlan | ExecutionComponentPlan | ExecutionComparisonPlan | ProjectPlan
    | SalaryRankingPlan | Clarification
)


def plan_route(plan: QueryPlan) -> Route:
    from .sql_execution_months import CutoffComparisonPlan

    match plan:
        case CutoffComparisonPlan():
            return Route("sql", "execution", "Хоёр оны ижил сар хүртэлх гүйцэтгэлийг маягт 1590-өөс харьцуулав.")
        case BudgetPlan():
            return Route("sql", "budget", "Төсвийн хуулийн он, хувилбар, үзүүлэлтээр сонгов.")
        case ExecutionPlan() | ExecutionCutoffPlan() | ExecutionComponentPlan():
            return Route("sql", "execution", "Байгууллагын төсвийн гүйцэтгэлийг маягт 1590-өөс сонгов.")
        case ExecutionComparisonPlan():
            return Route("sql", "execution", "Ижил үзүүлэлтийг маягт 1590-ийн хоёр тайлангаас харьцуулав.")
        case ProjectPlan():
            return Route("sql", "project_metrics", "Хавсралт, төслийн код, хүссэн үзүүлэлтээр сонгов.")
        case SalaryRankingPlan():
            return Route("sql", "salary", "Ижил тайлант сарын цалингийн зардлыг эрэмбэлэв.")
        case Clarification(dataset, _, _):
            return Route("sql", dataset, "Тооцоо хийх нөхцөлийг тодруулна.")
    raise TypeError(type(plan).__name__)

_ASK = re.compile(r"\b(?:хэд\w*|хэчнээн|хэр\s+их)\b", re.I)
_PERIOD_OR_SCOPE = re.compile(
    r"(?<!\w)(?:\d{1,2}\s*[-–]?\s*(?:р|дугаар|дүгээр)\s+сар|сар(?:ын|д|аар|ууд| бүр)?|"
    r"улирал\w*|улирлын|тайлант\s+үе|сүүлийн|өмнөх|өнгөрсөн|энэ\s+жил|ирэх\s+жил|оноор|жил\s+бүр|"
    r"өөрчлөгд|харьцуул|ялгаа|хамгийн|эрэмб|дундаж)", re.I,
)
_EXPLANATION = re.compile(r"яагаад|шалтгаан|юунаас|хэрхэн|гэж\s+юу|ямар\s+утга|тайлбарла", re.I)
_BUDGET = re.compile(r"төс[өв]", re.I)
_RATE = re.compile(r"хэд(?:эн)?\s+хув|гүйцэтгэл(?:ийн)?\s+хув", re.I)
_EXECUTION = re.compile(r"гүйцэтгэ|зарцуул|зарлага|зарлагын|зардал|ашигла", re.I)
_EXECUTION_EXCLUDED = re.compile(
    r"хөрөнгө\s+оруул|(?:\bбарилга|\bзасвар)\w*\s+(?:төсл|төсөл|ажл)|төсл|төсөл|аудит|дансанд|"
    r"гүйлгээ|төлбөр|шилжүүл|ашиглаагүй|буцаа|хэмн|хэтр|цалин|түрээс|шатахуун|халаалт|орлог|"
    r"томилолт|цахилгаан|тэтгэлэг|хөтөлбөр|арга\s+хэмжээ|наад(?:ам|м)|улсын\s+төс[өв]|"
    r"байгууллаг(?:ууд|аас)|(?:ба|болон)\s+.*(?:музей|театр|номын\s+сан|филармони|газар)", re.I,
)
_MINISTRY = re.compile(r"(?:^|\s)(?:яамны\s+багц\w*|соёл спорт аялал жуулчлал залуучуудын (?:сайд|яам)\w*)")
_BUDGET_EXCLUDED = re.compile(
    r"гүйцэтгэ|зарцуул|санхүүжилт|төсл|төсөл|хавсралт|хязгаар|заалт|хуваарь|эзлэх\s+хув|харьцуул|"
    r"төв\s+аппарат|төв\s+байгууллага|харьяа\s+байгууллаг|хөтөлбөр|салбар\w*\s+(?:тус\s+бүр|бүрээр)", re.I,
)
_PROJECT_CODE = re.compile(r"\b(?:УТ|ОТ|OT)\s*\d{8,10}\b", re.I)
_PROJECT_COST = re.compile(r"(?:нийт\s+)?(?:төсөвт\s+)?өрт(?:өг|г)\w*", re.I)
_PROJECT_END = re.compile(r"дуус|хэзээ|ашиглалтад|хэрэгжих\s+хугацаа", re.I)
_PROJECT_FUNDING = re.compile(r"санхүүж|төсөвлө|олгохоор|хэдийг\s+тусга", re.I)
_PROJECT_EXCLUDED = re.compile(
    r"анхны\s+өртөг|анх\s+батал|анхны\s+төсөв|сүүлийн\s+өртөг|нэмэгд|өсс|буур|өөрчлөгд|"
    r"зөрүү|харьцуул|гүйцэтгэл|бодитоор|зарцуулсан|батлагдсан|төлбөр|гүйлгээ|хэдэн\s+хув|"
    r"төсөл\s+бүр|(?:бүх|аль|ямар)\s+төсл", re.I,
)
_PLACE = r"[а-яёөү]+(?:[-–][а-яёөү]+)*"
_PROVINCE = re.compile(rf"\b({_PLACE})\s+айм(?:аг|гийн|агт)\b", re.I)
_LOCALITY = re.compile(rf"\b({_PLACE})\s+(сум|дүүрэг)(?:ын|ийн|анд|т|д|аас)?\b", re.I)
_PLACE_PAIR = re.compile(rf"\(\s*({_PLACE})\s*,\s*{_PLACE}\s+(?:сум|дүүрэг)", re.I)

_SALARY = re.compile(r"\bцалин(?:д|гийн)\b|\bцалин\s+хөлс", re.I)
_RANK = re.compile(r"хамгийн\s+(их|бага)", re.I)
_UNSUPPORTED_RANK_FILTER = re.compile(
    r"\b(?:улсын\s+хэмжээнд|орон\s+нутгийн|хувийн|төрийн\s+өмчит|соёлын\s+салбарын|спортын\s+салбарын|"
    rf"{_PLACE}\s+(?:аймгийн|сумын|дүүргийн))\b", re.I,
)
_COUNT_WORDS = {"нэг": 1, "хоёр": 2, "гурван": 3, "гурав": 3, "дөрвөн": 4, "дөрөв": 4,
                "таван": 5, "тав": 5, "зургаан": 6, "долоон": 7, "найман": 8, "есөн": 9, "арван": 10, "арав": 10}
_GROUP_LIMIT = re.compile(
    r"\b(\d{1,3}|нэг|хоёр|гурван|гурав|дөрвөн|дөрөв|таван|тав|зургаан|долоон|найман|есөн|арван|арав)"
    r"\s+(музей|театр|байгууллаг|номын\s+сан)(?:а|г|ыг|ийг|йг|аас|ээс|н|ын|ийн|гаас|нгаас)?\b", re.I,
)


def _named_org(connection: sqlite3.Connection, question: str) -> tuple[int, str] | None:
    matches = _named_orgs(connection, question)
    return matches[0] if len(matches) == 1 else None


def _budget_plan(question: str, year: int) -> BudgetPlan | None:
    if (not (_MINISTRY.search(loose_key(question)) and _ASK.search(question))
            or _OTHER_MINISTRY.search(question) or _BUDGET_EXCLUDED.search(question)
            or re.search(r"улсын\s+төс[өв]|бусад\s+яам", question, re.I)):
        return None
    versions = (bool(re.search(r"\bанх\s+батал", question, re.I)), bool(re.search(r"тодотгосон", question, re.I)))
    if sum(versions) != 1:
        return None
    current = bool(re.search(r"урсгал", question, re.I))
    capital = bool(re.search(r"хөрөнгийн\s+зардал|хөрөнгө\s+оруулалт", question, re.I))
    if sum((current, capital)) > 1 or ((current or capital) and re.search(r"нийт\s+төсөв|нийт\s+зарлага", question, re.I)):
        return None
    return BudgetPlan(year, ORIGINAL if versions[0] else AMENDED, "current" if current else "capital" if capital else "total")


def _salary_plan(connection: sqlite3.Connection, question: str, year: int) -> SalaryRankingPlan | None:
    rank = _RANK.search(question)
    count = _GROUP_LIMIT.search(question)
    if (not (rank and count and _SALARY.search(question)) or is_individual_salary_question(question)
            or _UNSUPPORTED_RANK_FILTER.search(question) or _named_orgs(connection, question)):
        return None
    if _OTHER_MINISTRY.search(question):
        return None
    raw, kind = count.groups()
    limit = int(raw) if raw.isdecimal() else _COUNT_WORDS[raw.casefold()]
    kind = "байгууллага" if kind.casefold() == "байгууллаг" else " ".join(kind.casefold().split())
    return SalaryRankingPlan(year, kind, rank[1].casefold() == "их", limit) if 1 <= limit <= 20 else None


def _organization_plan(connection: sqlite3.Connection, question: str, year: int, *, proposed: bool = False
                       ) -> ExecutionPlan | None:
    if _EXECUTION_EXCLUDED.search(question) or not _ASK.search(question):
        return None
    report = re.search(r"гүйцэтгэл|\b1590\b", question, re.I)
    if not (_EXECUTION.search(question) and (
            (_RATE.search(question) and (_BUDGET.search(question) or report))
            or report
            or (proposed and _BUDGET.search(question)))):
        return None
    org = _named_org(connection, question)
    return ExecutionPlan(year, *org) if org else None


_CHANGE = re.compile(
    r"\b(?:харьцуул|өөрчлөгд|зөрүү|ялгаа|өсс|өсө[лх]|буур|нэмэгд|ихэс|багас)\w*|"
    r"\bөөр\s+(?:байсан|байв|байна)\b|(?:хэд|аль)\w*\s+(?:нь\s+)?"
    r"(?:(?:хувиар|төгрөгөөр)\s+)?(?:их|бага|илүү)|(?:хэд|аль)\w*.{0,35}\bилүү\b", re.I,
)
_BASE_YEAR = re.compile(r"\b(20\d{2})\s+он(?:оос|ыхоос|той|ыхтой|ыхтойгоо|ыхтой нь)\b", re.I)
_PREVIOUS_YEAR = re.compile(r"\bөмнөх\s+(?:он|жил)(?:той|тэй|ийн|ын|ээс|өөс|оос|ыхоос)\b", re.I)
_COMPARISON_EXCLUDED = re.compile(
    r"\b(?:сар\w*|улир(?:ал|лын|лаар)\w*|хагас\s+жил|улирлаар|жил\s+бүр|"
    r"ирэх\s+жил|энэ\s+жил|өнгөрсөн\s+(?:он|жил)|дундаж|салбар\w*\s+бүр|"
    r"анх\s+батал\w*|тодотг\w*|хязгаар|урсгал\s+зард|хөрөнгийн\s+зард|"
    r"зардлын\s+(?:төрөл|ангилал)|тоног\s+төхөөрөмж|сургалт|тээвэр|бодит\s+үнэ|инфляц\w*|нэг\s+хүнд)\b", re.I,
)


def _comparison_plan(connection: sqlite3.Connection, question: str, years: tuple[int, ...],
                     route: Route) -> ExecutionComparisonPlan | Clarification | None:
    if (route.dataset not in {"budget", "execution", "transactions", None}
            or len(years) not in {1, 2} or not _CHANGE.search(question)
            or not _BUDGET.search(question)):
        return None
    # Scope words from the single-org planner also apply, apart from connectors between the two names.
    names = _named_orgs(connection, question)
    scope_text = loose_key(question)
    for _, name in names:
        scope_text = scope_text.replace(loose_key(name), " ")
    if (_EXECUTION_EXCLUDED.search(scope_text) or _COMPARISON_EXCLUDED.search(scope_text)
            or re.search(r"хүлээн\s+авагч|\bхэнд\b", scope_text, re.I)):
        return None
    approved = bool(re.search(r"батлагдсан\s+төс[өв]|баталсан\s+төс[өв]|төсвийн\s+хэмжээ", question, re.I))
    execution = bool(re.search(r"гүйцэтгэл|зарцуул", question, re.I))
    if approved and execution:
        return None
    measure: ExecutionMeasure = "approved"
    if execution:
        measure = "rate" if re.search(
            r"гүйцэтгэлийн\s+хув|хувийн\s+пункт|нэгж\s+хув|төсвийнхөө\s+хэдэн\s+хув", question, re.I
        ) else "spent"

    if len(names) == 1 and (len(years) == 2 or _PREVIOUS_YEAR.search(question)):
        if re.search(r"\bболон\b", scope_text, re.I) and not re.search(r"\b20\d{2}\s+болон\s+20\d{2}\b", question, re.I):
            return None
        if len(years) == 1:
            first, second = years[0] - 1, years[0]
        else:
            if _PREVIOUS_YEAR.search(question):
                return None
            first, second = sorted(years)
            named_base = set(int(year) for year in _BASE_YEAR.findall(question))
            if len(named_base) > 1:
                return Clarification("execution", "Аль оны дүнг суурь болгож харьцуулах вэ?")
            if named_base == {second}:
                first, second = second, first
        targets = ExecutionPlan(first, *names[0]), ExecutionPlan(second, *names[0])
    elif len(names) == 2 and not _PREVIOUS_YEAR.search(question):
        if len(years) == 2:
            return Clarification("execution", "Хоёр байгууллагыг аль нэг онд харьцуулах уу, эсвэл нэг байгууллагын "
                                 "хоёр оны дүнг харьцуулах уу? Байгууллага, оноо тодруулна уу.")
        baseline, compared = names
        normalized = loose_key(question)
        named_base = [org for org in names if re.search(
            r"\b" + re.escape(loose_key(org[1])) + r"\s*(?:аас|ээс|оос|өөс|тай|тэй|той)\b", normalized,
        )]
        if len(named_base) == 1 and named_base[0] == compared:
            baseline, compared = compared, baseline
        targets = ExecutionPlan(years[0], *baseline), ExecutionPlan(years[0], *compared)
    else:
        return None
    return ExecutionComparisonPlan(*targets, measure)


def _project_measures(question: str) -> tuple[ProjectMeasure, ...]:
    fields: list[ProjectMeasure] = []
    if _PROJECT_FUNDING.search(question):
        fields.append("funding")
    if _PROJECT_COST.search(question):
        fields.append("cost")
    if _PROJECT_END.search(question):
        fields.append("end_year")
    return tuple(fields)


def _match_project_place(rows: list[sqlite3.Row], question: str) -> list[sqlite3.Row]:
    province = _PROVINCE.search(question) or _PLACE_PAIR.search(question)
    locality = _LOCALITY.search(question)
    if province:
        rows = [row for row in rows if loose_key(row["province_or_city"]) == loose_key(province[1])]
    if locality:
        key = loose_key(locality[0])
        # Normalize the suffix on the locality type independently of the actual name.
        name, unit = loose_key(locality[1]), loose_key(locality[2])
        rows = [row for row in rows if key == loose_key(row["soum_or_district"] or "")
                or re.search(rf"\b{re.escape(name)} {unit}", loose_key(row["soum_or_district"] or ""))]
    return rows


def _project_plan(connection: sqlite3.Connection, question: str, year: int) -> ProjectPlan | Clarification | None:
    measures = _project_measures(question)
    if not measures or _PROJECT_EXCLUDED.search(question):
        return None
    amended = bool(re.search(r"тодотгол|тодотгосон", question, re.I))
    draft = bool(re.search(r"төсвийн\s+төс(?:өл|л)|өргөн\s+мэдүүл", question, re.I))
    original = bool(annex_choice.ASKS_ORIGINAL.search(question))
    enacted = bool(annex_choice.ASKS_ENACTED.search(question))
    if amended + draft + original > 1 or not (amended or draft or original or enacted):
        return None
    version = annex_choice.choose(annex_choice.held_versions(connection), year, question)
    if version is None:
        return None
    rows = list(connection.execute(
        "SELECT * FROM investments WHERE fiscal_year = ? AND budget_status = ? AND record_type = 'project' "
        "AND source_page IS NOT NULL AND project_id != '' ORDER BY project_id", (year, version)))
    codes = {re.sub(r"\s+", "", match[0]).casefold().replace("ot", "от")
             for match in _PROJECT_CODE.finditer(question)}
    if len(codes) > 1:
        return None
    code = next(iter(codes), "")
    normalized = loose_key(question)
    if code:
        matches = [row for row in rows if row["project_id"].casefold().replace("ot", "от") == code]
    else:
        matches = [row for row in rows if len(loose_key(row["project_name"]).split()) >= 3
                   and re.search(r"\b" + re.escape(loose_key(row["project_name"])), normalized)]
    if not matches:
        return None
    # Resolve place separately. "Булган сум" does not select Булган аймаг.
    matches = _match_project_place(matches, question)
    if not code and matches:
        longest = max(len(loose_key(row["project_name"])) for row in matches)
        matches = [row for row in matches if len(loose_key(row["project_name"])) == longest]
    if len(matches) == 1:
        row = matches[0]
        # For example, "барилгын дуусгал" in the title does not ask for the end year.
        title = loose_key(row["project_name"])
        requested = _project_measures(re.sub(r"\b" + re.escape(title), " ", normalized))
        return ProjectPlan(year, version, row["project_id"], requested) if requested else None
    if not matches:
        return Clarification("project_metrics", f"{MISSING}. Хавсралтын төслийн байршлыг тодруулна уу.")
    from .sql_investments import _source

    return Clarification("project_metrics", "Ижил нэртэй хэд хэдэн төсөл байна. Аймаг, сум эсвэл төслийн кодыг бичнэ үү.",
                         tuple(source for row in matches for source in _source([row])))


# "Оны эхний 9 сард төлөвлөснөөс хэдийг зарцуулсан бэ?": form 1590 prints the plan to date beside the spending.
_PERIOD_PLAN = re.compile(
    r"төлөвлө\w*.{0,60}(?:зарцуул|гүйцэтгэ|биел)|(?:зарцуул|гүйцэтгэ)\w*.{0,60}төлөвлө|төлөвлөгөөний\s+биелэлт", re.I)
# "9 сар хүртэл", "эхний 9 сард" without "-р": a window from January, so it is read only for cumulative figures.
_WINDOW_MONTH = re.compile(r"(?:эхний\s+(\d{1,2})\s+сар|(?<!\d)(\d{1,2})\s+сар\w*\s+хүртэл)", re.I)
# A period-plan question with no subject at all is about the whole portfolio, the assistant's only scope.
_BARE_PERIOD_PLAN = re.compile(
    r"\s*(?:20\d{2}\s+он\w*|эхний|\d{1,2}(?:\s*-?\s*(?:р|дугаар|дүгээр))?\s+сар\w*|хүртэл\w*|төлөвлө\w*|төсв\w*|төсөв\w*|"
    r"хэд\w*|хэр|хувь\w*|хувийг|төгрөг\w*|зарцуул\w*|гүйцэтгэ\w*|биел\w*|вэ|бэ|нь|байна|байсан|[?.,\s]+)+", re.I)
_SAME_WINDOW = re.compile(r"зарцуул|гүйцэтгэл|\b1590\b|зарлага", re.I)
_WINDOW_EXCLUDED = re.compile(
    r"цалин|урсгал\s+зард|хөрөнг|ангилал|задаргаа|улсын\s+төсөв|дансанд|төлбөр|гүйлгээ|шилжүүл|улирал|улирл|хагас|"
    r"салбар|томилолт|түрээс|цахилгаан|халаалт|шатахуун|төсл|төсөл|хөтөлбөр|орлог", re.I)


def _months(pattern: re.Pattern[str], question: str) -> set[int]:
    """The months named, also «9 сар хүртэл» / «эхний 9 сар» when no month is written with its ending."""
    return ({int(month) for month in pattern.findall(question)}
            or {int(first or second) for first, second in _WINDOW_MONTH.findall(question)})


def _cutoff_comparison_plan(connection: sqlite3.Connection, question: str, years: tuple[int, ...],
                            route: Route) -> "CutoffComparisonPlan | None":
    """"2025, 2026 оны 9-р сар хүртэлх гүйцэтгэлийг харьцуул": the same January-to-month window of two years."""
    from .sql_execution_months import PORTFOLIO, CutoffComparisonPlan
    from .sql_transactions import MONTH

    months = _months(MONTH, question)
    if (route.dataset not in {"execution", "budget", "transactions", None} or len(months) != 1
            or not 1 <= (month := next(iter(months))) <= 12 or not _SAME_WINDOW.search(question)
            or _WINDOW_EXCLUDED.search(question) or _OTHER_MINISTRY.search(question)):
        return None
    previous = re.search(r"\b(?:өмнөх|өнгөрсөн)\s+(?:он|жил)", question, re.I)
    if not (len(years) == 2 and (_CHANGE.search(question) or re.search(r"\bхэд", question, re.I))
            or len(years) == 1 and previous):
        return None
    first, second = sorted(years) if len(years) == 2 else (years[0] - 1, years[0])
    orgs = organizations_asked(connection, question)
    central = bool(re.search(r"төв\s+аппарат", question, re.I))
    if len(orgs) > 1:
        return None
    if not (orgs or central):
        from .salary import _SOME_ORG

        if _SOME_ORG.search(question) or not (mentions_ministry(question) or re.search(r"\b1590\b", question)):
            return None
    org_id, name = orgs[0] if orgs else (MINISTRY_ID, "Яамны төв аппарат") if central else (None, PORTFOLIO)
    if org_id == MINISTRY_ID and not central:  # "яам" is the whole portfolio unless its central office is named
        org_id, name = None, PORTFOLIO
    measure = "rate" if re.search(r"гүйцэтгэлийн\s+хув|хэдэн\s+хув", question, re.I) else "spent"
    return CutoffComparisonPlan(first, second, month, org_id, name, measure)


def _execution_cutoff_plan(connection: sqlite3.Connection, question: str, year: int,
                           route: Route) -> ExecutionCutoffPlan | None:
    from .sql_transactions import MONTH

    # "2025 оны эхний 9 сард Х музей хэдийг зарцуулсан бэ?" got the whole year's payments (2026-12-16)
    spent_to_month = bool(_WINDOW_MONTH.search(question) and re.search(r"зарцуул", question, re.I)
                          and not _WINDOW_EXCLUDED.search(question) and not re.search(r"хэнд|юунд", question, re.I))
    if not _ASK.search(question) or not (re.search(r"\b1590\b|төсвийн\s+гүйцэтгэл", question, re.I)
                                         or _PERIOD_PLAN.search(question) or spent_to_month):
        return None
    if route.dataset not in {"execution", "budget", "transactions", None}:
        return None
    if re.search(r"цалин|урсгал\s+зард|хөрөнгийн\s+зард|ангилал|задаргаа|данс\w*\s+хооронд|"
                 r"харьцуул|ялгаа|ямар\s+байгууллаг|улсын\s+төсөв", question, re.I):
        return None
    months = _months(MONTH, question)
    if len(months) != 1 or not 1 <= (month := next(iter(months))) <= 12:
        return None
    orgs = organizations_asked(connection, question)
    if _OTHER_MINISTRY.search(question):
        return None
    central = bool(re.search(r"төв\s+аппарат", question, re.I))
    if not (orgs or central):
        from .salary import _SOME_ORG

        if _SOME_ORG.search(question) or not (mentions_ministry(question) or re.search(r"\b1590\b", question)
                                              or _BARE_PERIOD_PLAN.fullmatch(question)):
            return None
    org_id = orgs[0][0] if orgs else MINISTRY_ID if central else None
    cumulative = bool(spent_to_month or _PERIOD_PLAN.search(question) or re.search(r"сараар\s+тасал|сарын\s+эцэс|сар\s+хүртэл|өссөн\s+дүн|сарын\s+байдлаар", question, re.I))
    # "яам" is the whole portfolio unless its central office is named (org_id None)
    each = tuple((None if org == MINISTRY_ID and not central else org, name) for org, name in orgs)
    return ExecutionCutoffPlan(year, month, org_id, cumulative, each if len(orgs) > 1 else ())


def plan_question(connection: sqlite3.Connection, question: str, route: Route) -> QueryPlan | None:
    """Handle one supported calculation, or let the existing router proceed."""
    years = tuple(dict.fromkeys(int(year) for year in _YEAR.findall(question)))
    if (route.analysis or route.dataset in
            {"calculation", "coverage", "policy_analysis", "impact", "programme", "event", "culture_statistics"}
            or _EXPLANATION.search(question) or question.count("?") > 1):
        return None
    if window := _cutoff_comparison_plan(connection, question, years, route):
        return window
    comparison = _comparison_plan(connection, question, years, route)
    if comparison is not None:
        return comparison
    if len(years) != 1:
        return None
    year = years[0]
    if cutoff := _execution_cutoff_plan(connection, question, year, route):
        return cutoff
    if route.dataset == "salary" and not _PERIOD_OR_SCOPE.search(_RANK.sub("", question)):
        return _salary_plan(connection, question, year)
    if _PERIOD_OR_SCOPE.search(question):
        return None
    if route.dataset in {"place_projects", "local_center", "project_metrics", "investment", "budget", None}:
        project = _project_plan(connection, question, year)
        if project is not None:
            return project
    if route.dataset in {"budget", "investment", None}:
        budget = _budget_plan(question, year)
        if budget is not None:   # Another organization must never become the portfolio.
            if not _named_orgs(connection, question):
                return budget
    if route.dataset in {"execution", "budget", "transactions", None}:
        return _organization_plan(connection, question, year)
    return None


def execution_candidate(connection: sqlite3.Connection, question: str, route: Route) -> ExecutionPlan | None:
    """An unclear annual budget question Gemini may classify more precisely."""
    years = set(_YEAR.findall(question))
    if (route.analysis or route.dataset not in {"budget", "transactions", None}
            or len(years) != 1 or _PERIOD_OR_SCOPE.search(question)
            or _EXPLANATION.search(question) or question.count("?") > 1):
        return None
    return _organization_plan(connection, question, int(years.pop()), proposed=True)
