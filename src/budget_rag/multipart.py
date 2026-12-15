"""Split explicit requests within one message and carry only identifiable context."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, replace

from .planner import (
    ExecutionComponentPlan, ExecutionPlan, ProjectPlan, QueryPlan, _named_org, _project_measures, plan_question,
)
from .routing import mentions_ministry, route_question
from .sql_budget import is_budget_version_comparison
from .sql_common import _YEAR
from .sql_reporting import is_monthly_report_status_question
from .sql_transactions import MONTH, spending_category_limit

_ASK = re.compile(
    r"\b(?:хэд\w*|хэчнээн|хэн|аль|ямар|яаж|хэрхэн|яагаад|хаана\w*|хэзээ|"
    r"уу|үү|юу|юү|үнэн\s+үү|боломжтой\s+юу|хүснэгтээр|харуул|тайлбарла)\b", re.I,
)
_CLAIM = re.compile(r"(?:гэж\s+сонс|гэж\s+унш|үнэн\s+үү|зөв\s+үү)", re.I)
_POLICY_RELATED = re.compile(
    r"^(?:яагаад|(?:яаж|хэрхэн)\s+(?:нягтлах|шалгах)(?:\s+вэ)?|"
    r"(?:иргэн\s+)?ямар\s+баримт\s+(?:тулгах|шалгах)(?:\s+вэ)?|"
    r"(?:хязгаарт\s+тусгасан\s+мөнгийг\s+)?(?:байгууллага\s+)?шууд\s+зарцуулж\s+болох\s+уу)[? ]*$", re.I,
)
_REPORT_RELATED = re.compile(
    r"^(?:тэр\s+сард\s+|тухайн\s+сард\s+)?(?:тайлагнах\s+)?"
    r"гүйлгээ(?:тэй|гүй)\s+(?:байсан\s+уу|гэж\s+мэдэгдсэн\s+үү)[? ]*$", re.I,
)
_LIST_PREFIX = re.compile(r"^(?:\d{1,2}[.)]\s+|[-•]\s+)")
_LEAD = re.compile(r"^(?:харин|тэгвэл|мөн|бас|тэгээд)\s+", re.I)
_ONLY_YEAR = re.compile(r"^(20\d{2})\s+(?:онд|оныг|оных)?[ ?]*$", re.I)
_SAME_PROJECT = re.compile(r"^(?:тухайн\s+|тэр\s+)?(?:төслийг|төслийн|төсөл|дуусах\s+он|хэзээ\s+дуус|хэдэн\s+онд\s+дуус|нийт\s+өртөг)", re.I)
_SAME_MONTH = re.compile(r"^(?:тэр|тухайн)\s+сард\s+", re.I)
_PREVIOUS = re.compile(r"^өмнөх\s+(?:он|жил)\w*\s+(?:харьцуул|ялгаа|хэд|өс|буур)", re.I)
_SHORT_FOLLOW = re.compile(
    r"^(?:яг\s+)?(?:хэд\w*\b|төсвийн\s+гүйцэтгэл|гүйцэтгэл\w*|зарцуулсан\s+дүн|"
    r"батлагдсан\s+дүн|үлдсэн\s+(?:дүн|мөнгө)|энэ\s+нь|энэ\s+мөнгө|үүний|тэр\s+байгууллаг\w*|тухайн\s+байгууллаг\w*)", re.I,
)
_FULL_SUBJECT = re.compile(r"музей|театр|номын\s+сан|филармони|чуулга|"
                           r"(?:газар|газрын)|хүрээлэн|аймаг|дүүрэг|сумын", re.I)
_NATIONAL = re.compile(r"улсын\s+төс[өв]|монгол\s+улс", re.I)
_NARROW_BUDGET = re.compile(r"урсгал\s+зард|хөрөнгийн\s+зард|хөрөнгө\s+оруул|хөтөлбөр|цалин|"
                            r"түрээс|шатахуун|төсвийн\s+хязгаар|тодотголын\s+төсл|анх\s+батал", re.I)


@dataclass(frozen=True)
class Part:
    query: str = ""
    plan: QueryPlan | None = None


def _boundaries(question: str) -> list[tuple[int, str]]:
    """Question punctuation outside quoted titles, brackets, and parentheses."""
    closers: list[str] = []
    pairs = {"«": "»", "“": "”", '"': '"', "(": ")", "[": "]"}
    boundaries = []
    for index, character in enumerate(question):
        if closers and character == closers[-1]:
            closers.pop()
        elif character in pairs:
            closers.append(pairs[character])
        elif not closers:
            if character in "?,;\n":
                boundaries.append((index, character))
            elif character == " " and re.match(r"(?:мөн|харин)\s", question[index + 1:], re.I):
                boundaries.append((index, ","))
    return boundaries


def split_question(question: str) -> list[str]:
    """Respect lists of subjects and measures unless both sides contain a request."""
    parts = []
    start = 0
    for index, mark in _boundaries(question):
        first = _LIST_PREFIX.sub("", question[start:index].strip())
        if not _ASK.search(first):
            continue
        if mark == "," and (not _ASK.search(question[index + 1:]) or not re.search(
                r"(?:вэ|бэ|уу|үү|юу|юү|хэд\s+(?:байсан|болсон)|хэдийг\s+зарцуулсан|хэд(?:\s+нь)?\s+үлдсэн|харуул|тайлбарла)\s*$", first, re.I)):
            continue
        parts.append(first + ("?" if mark == "?" else ""))
        start = index + 1
    rest = _LIST_PREFIX.sub("", question[start:].strip())
    if rest:
        if parts and not _ASK.search(rest):
            parts[-1] += " " + rest
        else:
            parts.append(rest)
    return parts


def _shared_answer(first: str, second: str) -> bool:
    """True when a fixed template needs both clauses to answer the same question."""
    combined = f"{first} {second}"
    if _REPORT_RELATED.fullmatch(second):
        return is_monthly_report_status_question(first)
    if _POLICY_RELATED.fullmatch(second):
        from .policy_analysis import direct_answer

        return direct_answer(combined) is not None
    if re.fullmatch(r"(?:төсвийн\s+)?тодотголоор\s+хэд(?:эн\s+төгрөг)?\s+болсон\s+бэ\??", second, re.I):
        return is_budget_version_comparison(combined)
    if re.fullmatch(r"(?:хамгийн\s+(?:их|бага)|топ)\s+.{1,24}\s+харуул[?.]?", second, re.I):
        return spending_category_limit(combined) is not None
    if re.fullmatch(r"хэдээр\s+өөрчлөгдсөн\s+бэ\??", second, re.I):
        return route_question(combined).dataset == "culture_statistics"
    if re.fullmatch(r"үзмэрийн\s+тоноглолын\s+мөнгө\s+үүнд\s+багтсан\s+уу\??", second, re.I):
        return route_question(combined).dataset == "project_metrics"
    return False


def grouped_parts(question: str) -> list[str]:
    """Keep requests answered by the same report/policy together."""
    parts = split_question(question)
    if len(parts) < 2 or _CLAIM.search(parts[0]):
        return []
    grouped = []
    for part in parts:
        bare = _LEAD.sub("", part)
        if grouped and _shared_answer(grouped[-1], bare):
            grouped[-1] += " " + part
        else:
            grouped.append(part)
    return grouped if len(grouped) >= 2 else []


def resolve_part(connection: sqlite3.Connection, question: str, previous: str) -> Part:
    """Bind a short reference to explicit context in a preceding clause."""
    bare = _LEAD.sub("", question)
    old_years = set(_YEAR.findall(previous))
    new_years = set(_YEAR.findall(bare))
    if (len(new_years) == 1 and not MONTH.search(bare)
            and re.search(r"батлагдсан\s+төсөв\s+хэд", bare, re.I)
            and not re.search(r"яагаад|анх|тодотг|төсл|төсөл|харьцуул|өмнөх|зөрүү|өссөн|буурс|урсгал|хөрөнг|"
                              r"зарцуул|гүйцэтгэл|үлдсэн|хувь|хувиар|батлагдсан\s+хууль", bare, re.I)
            and route_question(bare).dataset in {"budget", "execution"}):
        if org := _named_org(connection, bare):
            report = ExecutionPlan(int(next(iter(new_years))), *org)
            return Part(bare, ExecutionComponentPlan(report, "approved"))
    if not previous:
        return Part(question)
    if year_only := _ONLY_YEAR.fullmatch(bare):
        old_route = route_question(previous)
        if len(old_years) == 1 and old_route.dataset in {"budget", "execution", "salary", "transactions"}:
            return Part(_YEAR.sub(year_only[1], previous))
        return Part()
    if not new_years and _SAME_PROJECT.search(bare):
        project = plan_question(connection, previous, route_question(previous))
        if isinstance(project, ProjectPlan) and (measures := _project_measures(bare)):
            return Part(plan=replace(project, measures=measures))
        if re.match(r"^(?:тэр\s+|тухайн\s+)?төслийг|^дуусах\s+он", bare, re.I):
            return Part()
    if _SAME_MONTH.search(bare):
        months = set(MONTH.findall(previous))
        org = _named_org(connection, previous)
        if len(old_years) == len(months) == 1 and org and not new_years and re.search(
                r"(?:хэд|нийлбэр).*(?:төл|гүйлгээ)|гүйлгээ.*(?:хэд|нийлбэр)", bare, re.I):
            scope = f"{next(iter(old_years))} оны {int(next(iter(months)))}-р сард {org[1]} Шилэн дансаар"
            return Part(f"{scope} {_SAME_MONTH.sub('', bare)}")
        return Part()
    if _PREVIOUS.search(bare):
        org = _named_org(connection, previous)
        if _NARROW_BUDGET.search(previous):
            return Part()
        if len(old_years) == 1 and re.search(r"батлагдсан\s+төсөв|нийт\s+төсөв|төсөв\s+хэд", previous, re.I):
            portfolio = mentions_ministry(previous) and not (
                _NATIONAL.search(previous) or _FULL_SUBJECT.search(previous) or re.search(r"төв\s+аппарат", previous, re.I)
            )
            name = org[1] if org else "Яамны багцын" if portfolio else ""
            if name:
                return Part(f"{name} {next(iter(old_years))} оны батлагдсан төсөв өмнөх оноос "
                                      "хэдэн төгрөгөөр өөрчлөгдсөн бэ?")
        return Part()
    if not _SHORT_FOLLOW.search(bare):
        return Part(question)
    if _FULL_SUBJECT.search(bare) and not re.match(r"^(?:тэр|тухайн)\s+байгууллаг", bare, re.I):
        return Part(question)
    if new_years or mentions_ministry(bare) or _NATIONAL.search(bare):
        return Part(question)
    if len(old_years) != 1 or MONTH.search(previous):
        return Part()

    year = int(next(iter(old_years)))
    org = _named_org(connection, previous)
    if route_question(previous).dataset not in {"budget", "execution"} or _NARROW_BUDGET.search(previous):
        return Part()
    if re.search(r"үлдсэн|үлдэгдэл|зарцуулагдаагүй|ашиглаагүй", bare, re.I):
        component = "unspent"
    elif re.search(r"гүйцэтгэл.*хув|хэдэн\s+хувийг\s+зарцуул", bare, re.I):
        component = "rate"
    elif re.search(r"зарцуулсан|зарцуулжээ|гүйцэтгэл", bare, re.I):
        component = "spent"
    elif re.search(r"батлагдсан\s+дүн", bare, re.I):
        component = "approved"
    else:
        return Part()
    if org:
        return Part(plan=ExecutionComponentPlan(ExecutionPlan(year, *org), component))
    if mentions_ministry(previous) and not (_NATIONAL.search(previous) or _FULL_SUBJECT.search(previous)
                                             or re.search(r"төв\s+аппарат", previous, re.I)):
        return Part(f"Яамны багцын {year} оны төсвийн гүйцэтгэл хэд вэ?")
    return Part()
