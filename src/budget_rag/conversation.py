"""Resolve references to the last supported scope in this chat session."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, replace

from .answer import Answer, _sql_layers, _with_kind, answer_layers
from .budget_law import AMENDED
from .config import Settings
from .multipart import _FULL_SUBJECT, grouped_parts
from .planner import (
    BudgetPlan, ExecutionComparisonPlan, ExecutionComponentPlan, ExecutionPlan, ProjectPlan, _named_org,
    _project_measures, plan_question, plan_route,
)
from .recipients import loose_key
from .routing import Route, mentions_ministry, route_question
from .salary import _OTHER_MINISTRY
from .sql_answers import execute_plan
from .sql_common import _YEAR
from .sql_transactions import MONTH
from .transliteration import index_vocabulary, is_latin, to_cyrillic

SavedPlan = BudgetPlan | ExecutionComponentPlan | ProjectPlan
_LEAD = re.compile(r"^(?:(?:харин|тэгвэл|тэгээд|тэгэхээр|мөн|бас)\s+)+", re.I)
_YEAR_ONLY = re.compile(r"^(20\d{2})(?:\s+(?:онд|оных|оныг))?[? .]*$", re.I)
_APPROVED = re.compile(r"батлагдсан\s+төсөв|төсөв\s+батлуул|төсөв\s+хэд", re.I)
_RATE = re.compile(r"(?:хувийг|хувьтай|хувь|хувиар).*(?:зарцуул|ашигла|биел|гүйцэтгэ)|гүйцэтгэл\w*.{0,20}хув", re.I)
_SPENT = re.compile(r"зарцуулсан|зарцуулав|ашигласан", re.I)
_UNSPENT = re.compile(r"үлдсэн|үлдэгдэл|зарцуулагдаагүй", re.I)
_SHIFT = re.compile(r"^(?:яг\s+)?(?:хэд\w*|үүний|үүнээс|тэр\s+(?:онд|байгууллаг\w*)|тухайн\s+(?:онд|байгууллаг\w*)|"
                    r"төсвийн\s+гүйцэтгэл|гүйцэтгэл\w*|төсвийнхөө|зарцуулсан\s+дүн|үлдсэн\s+мөнгө|"
                    r"батлагдсан\s+дүн|дуусах\s+он|нийт\s+өртөг|төслийн|тухайн\s+төсөл)", re.I)
_REFERENCE = re.compile(r"^(?:үүний|үүнээс|тэр\s+(?:онд|байгууллаг\w*)|тухайн\s+(?:онд|байгууллаг\w*))", re.I)
_CHANGE = re.compile(r"өссөн|буурсан|нэмэгдсэн|өөрчлөгд|зөрүү", re.I)
_UNSUPPORTED = re.compile(
    r"шилэн\s+дансаар|гүйлгээ|төлбөр|шилжүүл|цалин|халаалт|түрээс|шатахуун|хөрөнгө\s+оруул|урсгал\s+зард|"
    r"төслийн|төсвийн\s+төсөл|хөтөлбөр|арга\s+хэмжээ|наад(?:ам|м)|тэтгэлэг|аудит|шалтгаан|яагаад|хэрхэн|зориулалт|"
    r"байгууллагууд|салбар\s+бүр|хамгийн|эрэмб|дундаж|улирал|сарын|сар\s+бүр|өдөр|эхний\s+хагас|"
    r"тодотг|анх\s+батал|хязгаар|өөр\s+байгууллага|өөр\s+байгууллагын", re.I,
)
_EXPLICIT_SCOPE = re.compile(r"улсын\s+төс[өв]|монгол\s+улс|орон\s+нутг|төв\s+аппарат", re.I)


@dataclass(frozen=True)
class ConversationContext:
    plan: SavedPlan
    previous_year: int | None = None


def _usable(answer: Answer) -> bool:
    return bool(answer.sources) and "одоогийн санд алга" not in answer.short


def _component(question: str):
    if _UNSPENT.search(question):
        return "unspent"
    if _RATE.search(question):
        return "rate"
    if _SPENT.search(question):
        return "spent"
    if _APPROVED.search(question) or re.search(r"батлагдсан\s+дүн", question, re.I):
        return "approved"
    return None


def _explicit_plan(connection: sqlite3.Connection, question: str) -> SavedPlan | None:
    route = route_question(question)
    plan = plan_question(connection, question, route)
    if isinstance(plan, (BudgetPlan, ProjectPlan)):
        return plan
    years = set(_YEAR.findall(question))
    if len(years) != 1 or MONTH.search(question) or "?" in question.strip().rstrip("?") or grouped_parts(question):
        return None
    year = int(next(iter(years)))
    org = _named_org(connection, question)
    scope_text = loose_key(question)
    if org:
        scope_text = scope_text.replace(loose_key(org[1]), " ", 1)
    if (_UNSUPPORTED.search(scope_text) or _EXPLICIT_SCOPE.search(scope_text) or _CHANGE.search(scope_text)
            or _OTHER_MINISTRY.search(scope_text)):
        return None
    component = _component(scope_text)
    if component != "approved" and _APPROVED.search(scope_text):
        return None
    if component in {"rate", "unspent"} and re.search(r"зарцуулсан\s+(?:дүн|мөнгө)", scope_text):
        return None
    if isinstance(plan, ExecutionPlan) and component:
        return ExecutionComponentPlan(plan, component)
    if org and component == "approved":
        return ExecutionComponentPlan(ExecutionPlan(year, *org), "approved")
    if route.dataset == "budget" and component == "approved" and mentions_ministry(question) and not _FULL_SUBJECT.search(question):
        return BudgetPlan(year, AMENDED, "total")
    return None


def _note(plan: SavedPlan) -> str:
    if isinstance(plan, ExecutionComponentPlan):
        return f"Өмнөх асуултын нөхцөлөөр · {plan.report.org_name}, {plan.report.year} он."
    if isinstance(plan, ProjectPlan):
        return f"Өмнөх асуултын нөхцөлөөр · {plan.project_id}, {plan.year} он."
    return f"Өмнөх асуултын нөхцөлөөр · яамны багц, {plan.year} он."


def _planned_answer(connection: sqlite3.Connection, plan, question: str, note: str = "") -> tuple[Answer, Route]:
    route = plan_route(plan)
    answer = _sql_layers(execute_plan(connection, plan), connection)
    return _with_kind(connection, replace(answer, note=note), route, question, None), route


def answer_turn(connection: sqlite3.Connection, settings: Settings, question: str,
                context: ConversationContext | None = None) -> tuple[Answer, Route, ConversationContext | None]:
    """Answer a chat turn and return temporary typed context, without retaining user text."""
    normal = question
    if is_latin(question):
        converted = to_cyrillic(question, index_vocabulary(connection))
        if converted.confident:
            normal = converted.text
    explicit = _explicit_plan(connection, normal)
    if explicit:
        answer, route = _planned_answer(connection, explicit, normal)
        if normal != question:
            answer = replace(answer, note=f"Таны асуултыг ингэж ойлголоо. «{normal}»")
        return answer, route, ConversationContext(explicit) if _usable(answer) else None

    bare = _LEAD.sub("", normal.strip())
    year_only = _YEAR_ONLY.fullmatch(bare)
    year_prefix = re.match(r"^(20\d{2})\s+онд\s+", bare, re.I)
    requested_year = int(year_prefix[1]) if year_prefix else None
    if year_prefix:
        bare = bare[year_prefix.end():]
    shifted = bool(_SHIFT.search(bare))
    changed = bool(_CHANGE.search(bare))
    project_followup = bool(context and isinstance(context.plan, ProjectPlan)
                            and not _YEAR.search(bare) and not _FULL_SUBJECT.search(bare)
                            and re.match(r"^(?:төслийн|тухайн\s+төсөл|дуусах|нийт\s+өртөг|хэзээ\s+дуус|хэдэн\s+онд\s+дуус)", bare, re.I))
    new_scope = _FULL_SUBJECT.search(bare) or _EXPLICIT_SCOPE.search(bare) or mentions_ministry(bare)
    if (shifted or changed) and new_scope or grouped_parts(normal) or "?" in bare.rstrip("?"):
        answer, route = answer_layers(connection, settings, question)
        return answer, route, None
    if context and not _OTHER_MINISTRY.search(bare):
        saved = context.plan
        if year_only:
            year = int(year_only[1])
            updated: SavedPlan | None = None
            previous_year = context.previous_year
            if isinstance(saved, ExecutionComponentPlan):
                updated = replace(saved, report=replace(saved.report, year=year))
                if saved.report.year != year:
                    previous_year = saved.report.year
            elif isinstance(saved, BudgetPlan):
                updated = replace(saved, year=year)
            if updated:
                answer, route = _planned_answer(connection, updated, normal, _note(updated))
                new_context = ConversationContext(updated, previous_year) if _usable(answer) else context
                return answer, route, new_context
        if isinstance(saved, ExecutionComponentPlan) and not (_YEAR.search(bare) or _UNSUPPORTED.search(bare)):
            if shifted and changed and requested_year is None and context.previous_year is not None and saved.component in {"approved", "spent", "rate"}:
                first, second = sorted((context.previous_year, saved.report.year))
                metric = {"approved": "approved", "spent": "spent", "rate": "rate"}[saved.component]
                plan = ExecutionComparisonPlan(replace(saved.report, year=first), replace(saved.report, year=second), metric)
                answer, route = _planned_answer(connection, plan, normal, _note(saved))
                return answer, route, context
            component = _component(bare)
            if shifted and not changed and component:
                report = replace(saved.report, year=requested_year) if requested_year else saved.report
                updated = ExecutionComponentPlan(report, component)
                answer, route = _planned_answer(connection, updated, normal, _note(updated))
                comparison = saved.report.year if report.year != saved.report.year else context.previous_year
                new_context = (ConversationContext(updated, comparison if component == saved.component else None)
                               if _usable(answer) else context)
                return answer, route, new_context
        if project_followup and isinstance(saved, ProjectPlan) and (measures := _project_measures(bare)):
            updated = replace(saved, measures=measures)
            answer, route = _planned_answer(connection, updated, normal, _note(updated))
            return answer, route, ConversationContext(updated) if _usable(answer) else context

    needs_context = (year_only or project_followup or _REFERENCE.search(bare)
                     or (context and _LEAD.match(normal.strip()) and not new_scope and _UNSUPPORTED.search(bare))
                     or (shifted and not new_scope and (_LEAD.match(normal.strip()) or context or bare.casefold().startswith("яг "))))
    if needs_context:
        return (Answer("Аль байгууллага, төсөл эсвэл оны ямар үзүүлэлтийг асууж байгаагаа тодруулна уу."),
                Route("unsupported_sql", reason="Үргэлжлүүлэх асуултын нөхцөл дутуу байна."), context)
    answer, route = answer_layers(connection, settings, question)
    # A new question outside the supported scope must not leave the previous organization active.
    return answer, route, None
