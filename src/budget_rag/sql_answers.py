"""Dispatch fixed SQL answers and identify the template for anonymous usage counts."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import replace
from decimal import Decimal

from .planner import (
    MISSING, BudgetPlan, Clarification, ExecutionComparisonPlan, ExecutionComponentPlan, ExecutionCutoffPlan, ExecutionPlan,
    ProjectPlan,
    QueryPlan, SalaryRankingPlan,
)
from .budget_outcomes import budget_outcomes_answer
from .calculator import calculate
from .culture_statistics import statistics_answer
from .salary import salary_answer, salary_ranking
from .spending_kind import spending_kind_answer
from .sql_audit import audit_answer
from .sql_reporting import reporting_gaps_answer
from .sql_budget import (
    MINISTER, PREDECESSORS, _MANY_YEARS, years_compared, _budget_answer, _governor_answer, _investment_answer, ministry_law_by_year,
)
from .sql_common import PaymentScope, SqlResult, _YEAR, _match_parties, _readable, join_organizations, organizations_asked
from .coverage_requests import coverage_answer
from .recipients import loose_key
from .shilendans import MINISTRY_ID
from .sql_execution_months import CutoffComparisonPlan, compare_cutoffs
from .sql_execution import (
    EXECUTION_SOURCE, OrgExecution, _execution_answer, compare_execution, execution_by_org, execution_component,
    execution_cutoff, funded_organizations, received_funding, sector_share,
)
from .project_acceptance import acceptance_answer
from .sql_investments import investment_by_place_answer, local_center_answer, place_projects_answer, project_answer, project_fields
from .sql_national import _REVENUE_QUESTION, _national_answer
from .sql_revenue import _revenue_sources_answer, _state_tax_estimate
from .sql_transactions import NON_SPENDING_LABELS, _NON_SPENDING_QUESTIONS, _transaction_answer, spending_category_limit

# Keep the original imports available to callers of sql_answers.
__all__ = [
    "answer_sql", "template_of", "SqlResult", "MINISTER", "PREDECESSORS", "ministry_law_by_year",
    "NON_SPENDING_LABELS", "OrgExecution", "execution_by_org", "_readable", "_state_tax_estimate",
]


def template_of(connection: sqlite3.Connection, dataset: str, question: str) -> str:
    """Which template `answer_sql` uses for the question, by the names of question_types.TOPICS (for the
    anonymous counts in usage.py; the same tests as the templates themselves)."""
    if dataset in {"coverage", "governor", "revenue_sources", "salary", "calculation", "project_metrics"}:
        return dataset
    if dataset in {"investment_by_place", "place_projects", "project_acceptance"}:  # project templates: no new topic in the Supabase check
        return "project_metrics"
    if dataset in {"execution", "audited", "spending_kind", "budget_outcomes", "funded_organizations", "received_funding", "sector_share"}:  # both from form 1590: no new topic in the Supabase check
        return "budget_execution"
    if dataset == "reporting_gaps":
        return "coverage"
    if dataset == "audit_contracts":  # read from the audit reports: no new topic in the Supabase check
        return "documents"
    if dataset in {"budget", "investment"}:
        years_named = years_compared(question)
        many = len(years_named) >= 2 or (not years_named and _MANY_YEARS.search(question)
                                         and not re.search(r"тодотг|анх\s+батал", question, re.I))
        return "ministry_budget_by_year" if many else "ministry_budget"
    if dataset == "national":
        from .routing import mentions_ministry

        if mentions_ministry(question) and re.search(r"хувь|эзэл|эзл", question, re.I):
            return "ministry_share"
        return "national_revenue" if _REVENUE_QUESTION.search(question) else "national_budget"
    if dataset == "transactions":
        if spending_category_limit(question) is not None:
            return "payments_total"
        if re.search(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", question, re.I):
            return "top_recipients"
        if any(pattern.search(question) for pattern in _NON_SPENDING_QUESTIONS.values()):
            return "balance_returns"
        recipient, _ = _match_parties(connection, question)
        return "payments_to" if recipient else "payments_total"
    return "none"


def execute_plan(connection: sqlite3.Connection, plan: QueryPlan) -> SqlResult:
    """Dispatch a resolved plan to fixed computations."""
    match plan:
        case BudgetPlan(year, version, measure):
            label = {"total": "нийт зардал", "current": "урсгал зардал", "capital": "хөрөнгө оруулалтын зардал"}[measure]
            result = _budget_answer(connection, "", fiscal_year=year, version=version, measure=label)
            if result.summary or result.text.startswith(MISSING):
                return result
            return SqlResult(f"{MISSING}. {result.text}", result.source_lines, result.caveats)
        case ExecutionPlan(year, org_id, org_name):
            return _execution_answer(connection, "", fiscal_year=year, organization=(org_id, org_name))
        case ExecutionCutoffPlan(organizations=()):
            return execution_cutoff(connection, plan)
        case ExecutionCutoffPlan():
            return join_organizations([
                (name, execution_cutoff(connection, replace(plan, org_id=org, organizations=())))
                for org, name in plan.organizations])
        case ExecutionComponentPlan():
            return execution_component(connection, plan)
        case ExecutionComparisonPlan():
            return compare_execution(connection, plan)
        case CutoffComparisonPlan():
            return compare_cutoffs(connection, plan)
        case ProjectPlan(year, version, project_id, measures):
            return project_fields(connection, year, version, project_id, measures)
        case SalaryRankingPlan(year, kind, descending, limit):
            return salary_ranking(connection, year, kind, descending, limit)
        case Clarification(_, message, sources):
            return SqlResult(message, sources)
    raise TypeError(type(plan).__name__)


_BUDGET_CHECK = re.compile(r"\b(?:үнэн|зөв)\s+үү|\bбайсан\s+уу|таарч\s+байна\s+уу", re.I)
_APPROVED_QUOTE = re.compile(r"батлагдсан\s+төс[өв]\w*|төсөв\s+батлуул", re.I)
_QUOTED_MNT = re.compile(
    r"(?<![\w.,+-])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*"
    r"(?:(тэрбум|сая|мянга|мянган)\b(?:\s+төгрөг\w*)?|төгрөг\w*|₮)", re.I,
)
_QUOTE_FOLLOWUP = re.compile(
    r"(?:батлагдсан\s+дүн\s+нь\s+хэд\s+вэ|яг\s+хэд\s+вэ|"
    r"буруу\s+бол\s+зөв\s+дүнг\s+нь\s+хэлнэ\s+үү)[.?!]*", re.I,
)
_MNT_SCALE = {"мянга": 1_000, "мянган": 1_000, "сая": 1_000_000, "тэрбум": 1_000_000_000}


def check_quoted_budget(connection: sqlite3.Connection, question: str) -> SqlResult | None:
    """Compare one stated amount with one named organization's approved budget."""
    confirmation = _BUDGET_CHECK.search(question)
    if not (confirmation and _APPROVED_QUOTE.search(question[:confirmation.start()])):
        return None
    tail = question[confirmation.end():].strip(" ,.!?")
    if tail and not _QUOTE_FOLLOWUP.fullmatch(tail):
        return None
    years = set(_YEAR.findall(question))
    amounts = list(_QUOTED_MNT.finditer(question[:confirmation.start()]))
    if len(years) != 1 or len(amounts) != 1:
        return None
    organizations = organizations_asked(connection, question)
    if len(organizations) != 1:
        return None
    whole, fraction, scale = amounts[0].groups()
    value = Decimal(whole.replace(",", "") + ("." + fraction if fraction else ""))
    multiplier = _MNT_SCALE.get((scale or "").casefold(), 1) * 100
    half_unit = Decimal(multiplier).scaleb(-len(fraction or "")) / 2
    report = ExecutionPlan(int(next(iter(years))), *organizations[0])
    return execution_component(connection, ExecutionComponentPlan(report, "approved"),
                               quoted_budget=(value * multiplier, half_unit))


def payment_breakdown(connection: sqlite3.Connection, scope: PaymentScope, recipient: str) -> SqlResult:
    return _transaction_answer(connection, "", breakdown=(scope, recipient))


def answer_sql(connection: sqlite3.Connection, dataset: str, question: str) -> SqlResult:
    if dataset == "budget_outcomes":
        return budget_outcomes_answer(connection, question)
    if dataset == "culture_statistics":
        return statistics_answer(connection, question)
    if dataset == "project_acceptance":
        return acceptance_answer(connection, question)
    if dataset == "local_center":
        return local_center_answer(connection, question)
    if dataset == "project_metrics":
        return project_answer(connection, question)
    if dataset == "investment_by_place":
        return investment_by_place_answer(connection, question)
    if dataset == "place_projects":
        return place_projects_answer(connection, question)
    if dataset == "calculation":
        return calculate(question)
    if dataset == "coverage":
        return coverage_answer(connection, question)
    if dataset == "governor":
        return _governor_answer(connection, question)
    if dataset == "execution":
        return _execution_answer(connection, question)
    if dataset == "audited":
        return audit_answer(connection, question)
    if dataset == "sector_share":
        return sector_share(connection, question)
    if dataset == "funded_organizations":
        return funded_organizations(connection, question)
    if dataset == "received_funding":
        return received_funding(connection, question)
    if dataset == "salary":
        return salary_answer(connection, question)
    if dataset == "spending_kind":
        return spending_kind_answer(connection, question)
    if dataset == "reporting_gaps":
        return reporting_gaps_answer(connection, question)
    if dataset == "transactions":
        return _name_left_out(connection, question, _transaction_answer(connection, question))
    if dataset == "national":
        return _national_answer(connection, question)
    if dataset == "revenue_sources":
        return _revenue_sources_answer(connection, question)
    if dataset == "budget":
        named = _named_org_budget(connection, question)
        if named:
            return named
        result = _budget_answer(connection, question)
        if _SECTOR_CHANGE.search(question):
            return _with_sector_change(connection, result, question)
        return result
    if dataset == "investment":
        return _investment_answer(connection, question)
    return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга.", ())


def _name_left_out(connection: sqlite3.Connection, question: str, result: SqlResult) -> SqlResult:
    """A payment answer filters by one payer and one recipient. Another organization the question names is said to
    be left out. The note goes after the figures: verification checks how `text` and `summary` begin."""
    named = organizations_asked(connection, question)
    if len(named) < 2:
        return result
    recipient, payer = _match_parties(connection, question)
    received = loose_key(recipient or "")
    left = [name for org, name in named
            if not (payer and payer[0] == org) and not (received and loose_key(name) in received)]
    if not left:
        return result
    note = (f"⚠ Энэ хариултад дараах байгууллагыг ялгаж тооцоогүй: {', '.join(f'«{name}»' for name in left)}. "
            "Нэг байгууллагаар тусад нь асууна уу.")
    return replace(result, text=f"{result.text}\n\n{note}",
                   summary=f"{result.summary}\n\n{note}" if result.summary else "")


_LOCAL = re.compile(r"нийслэл|аймгийн|дүүргийн|сумын|хотын", re.IGNORECASE)
_MANY_ORGS = re.compile(r"харьяа|байгууллагууд|бүх\s+байгууллага|сайдын\s+багц|яамны\s+багц", re.IGNORECASE)


# "… Ямар салбарт хамгийн их өөрчлөлт орсон бэ?" (owner's test question, 2026-12-14): the law's totals by year,
# then the change by sector from form 1590 (sql_execution.sector_budget_change), never added together.
_SECTOR_CHANGE = re.compile(r"(?:ямар|аль|салбар\w*\s+бүр).{0,20}салбар|салбар\w*\s+(?:бүр|хооронд)", re.I)


def _with_sector_change(connection: sqlite3.Connection, result: SqlResult, question: str) -> SqlResult:
    from .sql_execution import sector_budget_change

    years = [int(year) for year in _YEAR.findall(question)]
    sectors = sector_budget_change(connection, max(years) if years else None)
    if sectors is None:
        return SqlResult(result.text + "\n\nСалбараар задалсан өөрчлөлт: " + "Энэ талаарх мэдээлэл одоогийн санд алга" + ".", result.source_lines,
                         result.caveats, (result.summary or result.text) + "\n\nСалбараар: " + "Энэ талаарх мэдээлэл одоогийн санд алга" + ".", result.claims)
    return SqlResult(result.text + "\n\n" + sectors.text, result.source_lines + sectors.source_lines, result.caveats,
                     (result.summary or result.text) + "\n\n" + sectors.summary, result.claims)


def _named_org_budget(connection: sqlite3.Connection, question: str) -> SqlResult | None:
    """"Нийслэлийн соёлын газрын 2025 оны төсөв хэд вэ?" (owner's test question, 2026-12-14) got the ministry's
    budget. A portfolio organization's budget is its approved budget in form 1590; an organization outside the
    portfolio (a city's or aimag governor's own body) is not in the database. None: the ministry's budget is asked."""
    from .salary import _SOME_ORG, _named_org

    org = _named_org(connection, question)
    if org is not None and org != MINISTRY_ID:
        return _execution_answer(connection, question)
    if org is None and _SOME_ORG.search(question) and not _MANY_ORGS.search(question):
        local = (" Нийслэл, аймаг, дүүрэг, сумын засаг даргын харьяа байгууллагууд орон нутгийн төсвөөр санхүүждэг "
                 "тул тэдний төсөв санд байхгүй.") if _LOCAL.search(question) else ""
        return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга. Асуултад нэрлэсэн байгууллагыг яамны багцын "
                         f"байгууллагуудаас олсонгүй.{local} Яамны харьяа байгууллага бол бүтэн нэрээр нь асууна уу.",
                         (EXECUTION_SOURCE,))
    return None
