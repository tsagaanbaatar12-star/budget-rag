"""Answer a short follow-up ("2025 оных нь?", "урсгал зардал нь?") from the last question in this chat.

The context holds typed values only (years, organizations, measure, budget version, project), never the
question's words or an amount: every follow-up is calculated again. A message is a follow-up only when
all of its words are understood here; anything else is an independent question and inherits nothing.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, replace

from .answer import Answer, _answer_parts, _sql_layers, _with_kind, answer_layers, budget_confirmation
from .budget_law import AMENDED, ORIGINAL
from .charts import view_request
from .config import Settings
from .multipart import _FULL_SUBJECT, grouped_parts
from .payment_evidence import work_section
from .payment_requests import (
    AskBack, PaymentRequest, asks_company_amount, asks_for_payments, company_request, follow_up, latin_names,
    merged, standalone, without_subject,
)
from .planner import (
    MISSING, BudgetPlan, ExecutionComparisonPlan, ExecutionComponentPlan, ExecutionPlan, ProjectPlan, _named_org,
    _named_orgs, _project_measures, plan_question, plan_route,
)
from .recipients import loose_key, named_payment
from .routing import Route, mentions_ministry, route_question
from .salary import _OTHER_MINISTRY
from .shilendans import MINISTRY_ID
from .sql_answers import answer_sql, execute_plan, payment_breakdown
from .sql_budget import ministry_law_by_year
from .sql_common import PaymentRanking, _YEAR
from .sql_transactions import MONTH
from .transliteration import index_vocabulary, needs_conversion, to_cyrillic

SavedPlan = BudgetPlan | ExecutionComponentPlan | ExecutionPlan | ProjectPlan
Org = tuple[int, str]

# Standalone questions that start a context (`_explicit_plan`)
_APPROVED = re.compile(r"батлагдсан\s+төсөв|төсөв\s+батлуул|төсөв\s+хэд", re.I)
_RATE = re.compile(r"(?:хувийг|хувьтай|хувь|хувиар).*(?:зарцуул|ашигла|биел|гүйцэтгэ)|гүйцэтгэл\w*.{0,20}хув", re.I)
_SPENT = re.compile(r"зарцуулсан|зарцуулав|ашигласан", re.I)
_UNSPENT = re.compile(r"үлдсэн|үлдэгдэл|зарцуулагдаагүй", re.I)
_CHANGE = re.compile(r"өссөн|буурсан|нэмэгдсэн|өөрчлөгд|зөрүү", re.I)
_UNSUPPORTED = re.compile(
    r"шилэн\s+дансаар|гүйлгээ|төлбөр|шилжүүл|цалин|халаалт|түрээс|шатахуун|хөрөнгө\s+оруул|урсгал\s+зард|"
    r"төслийн|төсвийн\s+төсөл|хөтөлбөр|арга\s+хэмжээ|наад(?:ам|м)|тэтгэлэг|аудит|шалтгаан|яагаад|хэрхэн|зориулалт|"
    r"байгууллагууд|салбар\s+бүр|хамгийн|эрэмб|дундаж|улирал|сарын|сар\s+бүр|өдөр|эхний\s+хагас|"
    r"тодотг|анх\s+батал|хязгаар|өөр\s+байгууллага|өөр\s+байгууллагын", re.I,
)
_EXPLICIT_SCOPE = re.compile(r"улсын\s+төс[өв]|монгол\s+улс|орон\s+нутг|төв\s+аппарат", re.I)

# The words of a follow-up, matched on `loose_key` text (lower case, no punctuation) and removed one kind
# after another. Whatever is left afterwards is something this module does not understand.
_MINISTRY_WORDS = re.compile(
    r"(?:соёл спорт аялал жуулчлал залуучуудын )?\b(?:яам(?!д)\w*|сайдын багц\w*|багц\w*|харьяа байгууллаг\w*)")
_CENTRAL_WORDS = re.compile(r"\bтөв аппарат\w*")
_VERSIONS = ((ORIGINAL, re.compile(r"\bанх(?:ны)?(?: нь)?(?: батал\w*)?\b")),
             (AMENDED, re.compile(r"\bтодотг(?!ол\w* төс(?:өл|л))\w*")))
_PREVIOUS = re.compile(r"\b(?:өмнөх|урд) (?:он|жил)\w*")
_CHANGES = re.compile(r"\b(?:өс(?:сөн|өв|өх|өлт)|буур|нэмэгд|өөрчл|ихэс|багас|зөрүү|ялгаа|харьцуул)\w*|"
                      r"\bаль\w*(?: нь)? (?:их|бага|илүү)\b")
_MEASURES = (  # in this order: each removes its words before the next looks
    ("unspent", re.compile(r"\b(?:үлдсэн|үлдэгдэл|зарцуулагдаагүй|ашиглагдаагүй|ашиглаагүй)\w*")),
    ("rate", re.compile(r"\bхув(?:ь|ий|иа)\w*")),
    ("current", re.compile(r"\bурсгал(?: зард\w*| төсөв\w*| төсв\w*)?")),
    ("capital", re.compile(r"\bхөрөнгийн зард\w*|\bхөрөнгө оруулалт\w*(?: зард\w*)?")),
    ("spent", re.compile(r"\b(?:зарцуул|ашигл)\w*")),
    ("execution", re.compile(r"\b(?:гүйцэтгэл|биел|хэтрүүл|хэмнэ)\w*")),
    ("budget", re.compile(r"\b(?:батлагдсан|батлуул\w*|төсөв\w*|төсв\w*|зардал\w*|зардл\w*)")),
)
_FILLER = re.compile(
    r"харин|тэгвэл|тэгээд|тэгэхээр|мөн|бас|за|аа|тэр|тухайн|энэ|үүний|үүнээс|түүний|түүнээс|нь|юм|бэ|вэ|уу|үү|"
    r"юу|юү|бол|болсон|болов|хэд\w*|хэчнээн|хэр|яг|бодитоор|нийт|төгрөг\w*|мөнгө\w*|дүн\w*|хэл(?:ээч|ээрэй)?|"
    r"харуул\w*|өгөөч|байгууллага|байгууллагын\w*|байгууллагаас|он|онд|оны|оных\w*|оныг|оноос|ондоо|жил|жилд|"
    r"жилийн\w*|ых|ийх|ынх|ийнх|ын|ийн|ыг|ийг|байсан|байна|байв|гарсан|гарав|билээ|хувьд|талаар")
# The message points back at something: a leading "харин", "нь", "тэр …"
_MARKER = re.compile(r"^(?:харин|тэгвэл|тэгээд|тэгэхээр|мөн|бас|яг)\b|"
                     r"\b(?:нь|үүний|үүнээс|түүний|түүнээс|тэр|тухайн|оных\w*|төсвийнхөө)\b")
_LEAD_WORD = re.compile(r"^(?:харин|тэгвэл|тэгээд|тэгэхээр|мөн|бас)\b")
_REFERENCE = re.compile(r"^(?:үүний|үүнээс|тэр (?:онд|байгууллаг\w*)|тухайн (?:онд|байгууллаг\w*))")
# Subjects the context cannot answer for; a fragment made of these alone must not go to document search
_NARROW_WORD = re.compile(r"(?:цалин|түрээс|халаалт|шатахуун|томилолт|цахилгаан|гүйлгээ|төлбөр|шилжүүл|хөтөлбөр|"
                          r"тэтгэлэг|аудит|дуус|өртөг)\w*")
_PROJECT_FOLLOW = re.compile(r"^(?:төслийн|тухайн\s+төсөл|дуусах|нийт\s+өртөг|хэзээ\s+дуус|хэдэн\s+онд\s+дуус)", re.I)

_LAW_MEASURES = {"budget": "total", "current": "current", "capital": "capital"}  # the budget law's figures
_LABELS = {"budget": "батлагдсан төсөв", "current": "урсгал зардал", "capital": "хөрөнгө оруулалтын зардал",
           "spent": "зарцуулсан дүн", "rate": "гүйцэтгэлийн хувь", "unspent": "зарцуулагдаагүй дүн",
           "execution": "төсвийн гүйцэтгэл"}
_CLARIFY = "Аль байгууллага, төсөл эсвэл оны ямар үзүүлэлтийг асууж байгаагаа тодруулна уу."
_CLARIFY_NAME = "Байгууллагын бүтэн нэрийг бичиж тодруулна уу."
_CLARIFY_MEASURE = ("Энэ үзүүлэлтийг үргэлжлүүлэн асуух боломжгүй. Байгууллага, он, үзүүлэлтээ бүтнээр нь "
                    "бичиж тодруулна уу.")


@dataclass(frozen=True)
class ConversationContext:
    """What the next short question may refer to."""
    years: tuple[int, ...]           # two after a comparison of years; empty when no year was named
    orgs: tuple[Org, ...] = ()       # empty = the ministry's whole portfolio
    measure: str = "budget"          # a key of _LABELS
    version: str = AMENDED           # of the budget law
    previous_year: int | None = None
    project: ProjectPlan | None = None
    payment_ranking: PaymentRanking | None = None
    payment_recipient: str | None = None

    @property
    def plan(self) -> SavedPlan | None:
        """The calculation these values stand for, when exactly one does."""
        if self.payment_ranking:
            return None
        if self.project:
            return self.project
        if len(self.years) != 1 or len(self.orgs) > 1:
            return None
        year = self.years[0]
        if not self.orgs:
            law = _LAW_MEASURES.get(self.measure)
            return BudgetPlan(year, self.version, law) if law else None
        report = ExecutionPlan(year, *self.orgs[0])
        if self.measure == "execution":
            return report
        component = "approved" if self.measure == "budget" else self.measure
        return ExecutionComponentPlan(report, component) if component not in _LAW_MEASURES else None


@dataclass(frozen=True)
class _Asked:
    """The values a message names itself, and the words that are left."""
    years: tuple[int, ...]
    orgs: tuple[Org, ...]
    ministry: bool
    measure: str
    version: str
    previous: bool
    change: bool
    marker: bool
    budget_word: bool
    rest: tuple[str, ...]

    @property
    def subject(self) -> bool:
        return self.ministry or bool(self.orgs)

    @property
    def named(self) -> bool:
        return bool(self.years or self.subject or self.measure or self.version or self.change or self.previous)

    @property
    def complete(self) -> bool:
        """Enough to be read without any earlier question."""
        return bool(self.measure) and bool(self.years or self.subject)

    @property
    def standalone(self) -> bool:
        """A new question of its own, which must not inherit anything."""
        return not self.marker and ((self.budget_word and bool(self.years or self.subject))
                                    or (self.complete and bool(self.years) and self.subject))


def _read(connection: sqlite3.Connection, question: str) -> _Asked | None:
    """None for what is never a follow-up: two questions in one message, another ministry."""
    if grouped_parts(question) or "?" in question.strip().rstrip("?") or _OTHER_MINISTRY.search(question):
        return None
    text = loose_key(question)
    marker = bool(_MARKER.search(text))
    orgs = tuple(_named_orgs(connection, question))
    for _, name in orgs:
        text = re.sub(r"\b" + re.escape(loose_key(name)) + r"\w*", " ", text)

    def take(pattern: re.Pattern) -> bool:
        nonlocal text
        text, found = pattern.subn(" ", text)
        return bool(found)

    if take(_CENTRAL_WORDS):
        row = connection.execute("SELECT org_name FROM organizations WHERE org_id = ?", (MINISTRY_ID,)).fetchone()
        orgs += ((MINISTRY_ID, row[0] if row else "Яамны төв аппарат"),)
    ministry = take(_MINISTRY_WORDS)
    years = tuple(dict.fromkeys(int(year) for year in re.findall(r"(?<!\d)20\d{2}(?!\d)", text)))
    text = re.sub(r"(?<!\d)20\d{2}(?!\d)", " ", text)
    previous = take(_PREVIOUS)
    change = take(_CHANGES) or len(years) == 2
    if change:  # "хэдэн хувиар өссөн" names the unit of the change, not the execution rate
        text = re.sub(r"(?<!гүйцэтгэлийн )\bхув(?:ь|иар)\b", " ", text)
    approved_and_spent = bool(re.search(r"батлагдсан", text) and re.search(r"зарцуулсан (?:дүн|мөнгө)", text))
    versions = [version for version, pattern in _VERSIONS if take(pattern)]
    found = [name for name, pattern in _MEASURES if take(pattern)]
    split = [name for name in found if name in ("current", "capital")]
    if split:  # "урсгал зардлын гүйцэтгэл" or both kinds at once: no calculation for that
        measure = split[0] if len(split) == 1 and not {"unspent", "rate", "spent", "execution"} & set(found) else "?"
    elif approved_and_spent:
        measure = "execution"
    else:  # "гүйцэтгэлийн хувь" asks the share, "төсвөөс зарцуулсан" the amount spent
        measure = found[0] if found else ""
    text = re.sub(r"\bхэр их\b", " ", text)
    rest = tuple(word for word in text.split() if not _FILLER.fullmatch(word))
    return _Asked(years, orgs, ministry, measure, versions[0] if len(versions) == 1 else "", previous,
                  change, marker, bool({"budget", "current", "capital"} & set(found)), rest)


def _latest_law_year(connection: sqlite3.Connection) -> tuple[int, ...]:
    years = ministry_law_by_year(connection)
    return (max(years),) if years else ()


def _from_plan(plan: SavedPlan) -> ConversationContext:
    if isinstance(plan, ProjectPlan):
        return ConversationContext((plan.year,), project=plan)
    if isinstance(plan, BudgetPlan):
        measure = "budget" if plan.measure == "total" else plan.measure
        return ConversationContext((plan.year,), measure=measure, version=plan.version)
    measure = "budget" if plan.component == "approved" else plan.component
    return ConversationContext((plan.report.year,), ((plan.report.org_id, plan.report.org_name),), measure)


def _from_turn(connection: sqlite3.Connection, asked: _Asked | None, route: Route) -> ConversationContext | None:
    """Context after a question the planner did not resolve itself."""
    # Salary and payments must not become form 1590 amounts when the user picks one of two organizations.
    if asked is None or route.dataset not in {"budget", "execution"}:
        return None
    if len(asked.orgs) > 1:  # remember both, so that the next "гүйцэтгэл нь?" asks which one
        return ConversationContext(asked.years, asked.orgs, asked.measure if asked.measure in _LABELS else "budget")
    if asked.rest or asked.measure not in _LABELS:
        return None
    years = asked.years
    if not years and not asked.orgs and asked.measure in _LAW_MEASURES:
        years = _latest_law_year(connection)  # the year such an answer shows
    return ConversationContext(years, asked.orgs, asked.measure, asked.version or AMENDED)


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
        # "урсгал төсөв хэд" names another measure than the total
        measure = ("current" if re.search(r"урсгал", question, re.I)
                   else "capital" if re.search(r"хөрөнгийн", question, re.I) else "total")
        return BudgetPlan(year, AMENDED, measure)
    return None


def _note(context: ConversationContext, years: tuple[int, ...]) -> str:
    if context.project:
        return f"Өмнөх асуултын нөхцөлөөр · {context.project.project_id}, {context.project.year} он."
    subject = ", ".join(name for _, name in context.orgs) or "яамны багц"
    when = ", ".join(map(str, years))
    return f"Өмнөх асуултын нөхцөлөөр · {subject}, {when} он, {_LABELS[context.measure]}."


def _planned_answer(connection: sqlite3.Connection, plan, question: str, note: str = "") -> tuple[Answer, Route]:
    route = plan_route(plan)
    answer = _sql_layers(execute_plan(connection, plan), connection)
    return _with_kind(connection, replace(answer, note=note), route, question, None), route


def _fixed_answer(connection: sqlite3.Connection, dataset: str, canonical: str, note: str) -> tuple[Answer, Route]:
    """A fixed template asked in the words it knows (no plan type covers the ministry's portfolio)."""
    route = Route("sql", dataset, "Өмнөх асуултын нөхцөлөөр тооцов.")
    answer = _sql_layers(answer_sql(connection, dataset, canonical), connection)
    return _with_kind(connection, replace(answer, note=note), route, canonical, None), route


def _ask_back(message: str, context: ConversationContext | None, note: str = ""):
    return Answer(message, note=note), Route("unsupported_sql", reason="Үргэлжлүүлэх асуултын нөхцөл дутуу байна."), context


def _compare(connection: sqlite3.Connection, context: ConversationContext, asked: _Asked, merged: ConversationContext,
             question: str, note: str):
    """A change between two years, or a difference between the two organizations asked about."""
    orgs, measure = merged.orgs, merged.measure
    if len(orgs) > 2:
        return _ask_back("Нэг удаад хоёрыг харьцуулна. Аль хоёрыг гэдгийг тодруулна уу.", merged, note)
    executed = {"budget": "approved", "spent": "spent", "rate": "rate", "execution": "spent"}.get(measure)
    if len(orgs) == 2:
        if len(merged.years) != 1:
            return _ask_back("Аль онд харьцуулахаа тодруулна уу.", merged, note)
        years = merged.years * 2
    else:
        if len(asked.years) == 2:
            years = asked.years
        elif asked.years and len(context.years) == 1 and asked.years != context.years:
            years = asked.years + context.years
        elif len(merged.years) == 2:
            years = merged.years
        elif len(merged.years) != 1:
            return _ask_back("Аль оны дүнг харьцуулахаа тодруулна уу.", merged, note)
        elif context.previous_year and not asked.years and not asked.previous:
            years = (context.previous_year, *merged.years)
        else:  # "өссөн үү?" after one year: against the year before
            years = (merged.years[0] - 1, merged.years[0])
        years = tuple(sorted(years))
    note = _note(merged, tuple(dict.fromkeys(years))) + (f" {note}" if note else "")

    if not orgs and measure in _LAW_MEASURES:
        label = {"budget": "батлагдсан төсөв", "current": "урсгал зардал", "capital": "хөрөнгө оруулалтын зардал"}
        version = "анх баталсан " if merged.version == ORIGINAL else ""
        answer, route = _fixed_answer(connection, "budget", f"Яамны багцын {years[0]}, {years[1]} оны {version}"
                                      f"{label[measure]} хэдэн төгрөгөөр өөрчлөгдсөн бэ?", note)
    elif orgs and executed:
        first, last = orgs[0], orgs[-1]
        plan = ExecutionComparisonPlan(ExecutionPlan(years[0], *first), ExecutionPlan(years[1], *last), executed)
        answer, route = _planned_answer(connection, plan, question, note)
    else:
        return _ask_back(f"{MISSING}. Энэ үзүүлэлтийг хооронд нь харьцуулсан тооцоо байхгүй тул тус бүрээр нь "
                         "асууна уу.", merged, note)
    # The year the user was looking at stays the subject of the next question.
    kept = context.years if orgs == context.orgs and context.years else merged.years
    return answer, route, replace(merged, years=kept, previous_year=context.previous_year)


def _follow_up(connection: sqlite3.Connection, context: ConversationContext, asked: _Asked, question: str,
               note: str):
    """Fill what the message leaves out from the context, then calculate again."""
    if context.project and not asked.subject:
        return _ask_back("Төслийн хувьд нийт өртөг, дуусах он, санхүүжилтийг үргэлжлүүлэн асууж болно. Өөр зүйл "
                         "асуух бол бүтнээр нь бичиж тодруулна уу.", context, note)
    if asked.measure == "?" or not asked.named:
        return _ask_back(_CLARIFY_MEASURE if asked.measure == "?" else _CLARIFY, context, note)
    orgs = asked.orgs or (() if asked.ministry else context.orgs)
    years = asked.years or context.years
    if asked.previous and not asked.years and not asked.change and len(years) == 1:
        years = (years[0] - 1,)
    measure = asked.measure or context.measure
    if asked.version and not asked.measure and measure not in _LAW_MEASURES:
        measure = "budget"  # "анх батлагдсан нь?" after an execution answer
    merged = ConversationContext(years, orgs, measure, asked.version or context.version)

    if asked.change:
        return _compare(connection, context, asked, merged, question, note)
    if len(orgs) > 1:
        names = " эсвэл ".join(f"«{name}»" for _, name in orgs)
        return _ask_back(f"Аль байгууллагыг хэлж байна вэ: {names}? Нэрийг нь бичиж тодруулна уу.", merged, note)
    if len(years) != 1:
        which = " эсвэл ".join(map(str, sorted(years)))
        return _ask_back(f"Аль оныг хэлж байна вэ{': ' + which if which else ''}? Оноо тодруулна уу.", merged, note)

    same = orgs == context.orgs and len(context.years) == 1
    previous = (context.years[0] if same and context.years != years
                else context.previous_year if orgs == context.orgs else None)
    updated = replace(merged, previous_year=previous)
    note = _note(updated, years) + (f" {note}" if note else "")
    if orgs and asked.version:
        message = (f"{MISSING}. Байгууллагын гүйцэтгэлийн тайлан (маягт 1590) анх баталсан, тодотгосон "
                   "хувилбарыг ялгадаггүй.")
        return Answer(message, note=note), Route("sql", "execution"), updated
    if plan := updated.plan:
        answer, route = _planned_answer(connection, plan, question, note)
    elif not orgs:  # the portfolio's execution: approved, spent and unspent in one answer
        answer, route = _fixed_answer(connection, "execution",
                                      f"Яамны багцын {years[0]} оны төсвийн гүйцэтгэл хэд вэ?", note)
    else:
        answer = Answer(f"{MISSING}. Урсгал болон хөрөнгийн зардлын задаргааг зөвхөн яамны багцын төсвөөр "
                        "(төсвийн хуулиар) харуулна.", note=note)
        route = Route("sql", "execution")
    return replace(answer, year=years[0]), route, updated


def _payment_note(request: PaymentRequest) -> str:
    payer = request.scope.payer[1] if request.scope.payer else "яамны багц"
    when = f"{request.scope.year} он" if request.scope.year else "бүх он"
    when += f", {request.scope.month}-р сар" if request.scope.month else ""
    return f"Өмнөх асуултын нөхцөлөөр · {request.recipient}, {when}, төлөгч нь {payer}."


def _payment_answer(connection: sqlite3.Connection, request: PaymentRequest) -> tuple[Answer, Route]:
    """Every payment with its published description, and what the linked documents say about the work."""
    route = Route("sql", "transactions", "Хүлээн авагчийн гүйлгээг нэг бүрчлэн задална.")
    result = payment_breakdown(connection, request.scope, request.recipient)
    answer = replace(_sql_layers(result, connection), topic="payments_to", year=request.scope.year or 0,
                     note=_payment_note(request) if request.carried else "")
    if request.work and result.payment_claim and not answer.short.startswith(MISSING):
        section = work_section(connection, result.payment_claim.csv_rows, fields=request.fields)
        answer = replace(answer, short=f"{answer.short}\n\n{section.text}",
                         sources=tuple(dict.fromkeys(answer.sources + section.sources)),
                         partially_answered=not section.complete)
    return answer, route


def _payment_turn(connection: sqlite3.Connection, settings: Settings, question: str,
                  context: ConversationContext | None):
    """Answer a message that asks for a recipient's payments one by one, alone or beside other questions.

    Each request of the message is read in order. What it leaves out about the recipient, payer and period comes
    from the request before it, else from the last answer. None: no part of the message asks for payments."""
    ranking = context.payment_ranking if context else None
    recipient = context.payment_recipient if context else None
    if not (ranking or asks_for_payments(question) or named_payment(question) or asks_company_amount(question)):
        return None
    sections: list[PaymentRequest | AskBack | str] = []
    for part in grouped_parts(question) or [question]:
        request = company_request(connection, part)
        if ranking and not isinstance(request, AskBack):
            if isinstance(request, PaymentRequest) and not _YEAR.search(part) and not request.scope.payer:
                request = replace(request, scope=replace(ranking.scope, month=request.scope.month or ranking.scope.month),
                                  carried=True)
            elif not request:
                request = follow_up(connection, part, ranking, recipient)
        request = request or standalone(connection, part) or (None if ranking else without_subject(part))
        if isinstance(request, PaymentRequest):
            ranking, recipient = request.ranking, request.recipient
        elif request is None and (subject := standalone(connection, part, subject_only=True)):
            ranking, recipient = subject.ranking, subject.recipient
        sections.append(request or part)
    if all(isinstance(section, str) for section in sections):
        return None

    after = ConversationContext((ranking.scope.year,) if ranking.scope.year else (), payment_ranking=ranking,
                                payment_recipient=recipient) if ranking else None
    requests = merged([section for section in sections if isinstance(section, PaymentRequest)])
    parts: list[str | tuple[Answer, Route]] = []
    for section in sections:
        if isinstance(section, str):
            parts.append(section)
        elif isinstance(section, AskBack):
            parts.append(_ask_back(section.message, None)[:2])
        elif requests and (section.scope, section.recipient) == (requests[0].scope, requests[0].recipient):
            parts.append(_payment_answer(connection, requests.pop(0)))
    if len(parts) == 1:
        return *parts[0], after
    return *_answer_parts(connection, settings, parts, False), after


def answer_turn(connection: sqlite3.Connection, settings: Settings, question: str,
                context: ConversationContext | None = None) -> tuple[Answer, Route, ConversationContext | None]:
    """Answer a chat turn and return temporary typed context, without retaining user text.

    «… графикаар харуул» / «… хүснэгтээр харуул» is not part of the question: it is cut off before the question
    is read and only says which view of the answer's own figures is opened (`Answer.view`, charts.py)."""
    asked, view = view_request(question)
    answer, route, after = _answer_turn(connection, settings, asked or question, context)
    return (replace(answer, view=view) if view and answer.charts else answer), route, after


def _answer_turn(connection: sqlite3.Connection, settings: Settings, question: str,
                 context: ConversationContext | None = None) -> tuple[Answer, Route, ConversationContext | None]:
    vocabulary = index_vocabulary(connection)
    normal = converted = question
    if needs_conversion(question, vocabulary):  # a name copied from an answer is Cyrillic, the request may be Latin
        conversion = to_cyrillic(question, vocabulary, keep=latin_names(connection, question))
        converted = conversion.text
        if conversion.confident:
            normal = converted
    reading = f"Таны асуултыг ингэж ойлголоо. «{normal}»" if normal != question else ""
    if payment := _payment_turn(connection, settings, converted, context):
        answer, route, after = payment
        reading = f"Таны асуултыг ингэж ойлголоо. «{converted}»" if converted != question else ""
        return replace(answer, note=" ".join(filter(None, (reading, answer.note)))), route, after
    if context and context.payment_ranking:
        context = None
    if confirmation := budget_confirmation(connection, normal):
        answer, route = confirmation
        return replace(answer, note=reading), route, None
    explicit = _explicit_plan(connection, normal)
    if explicit:
        answer, route = _planned_answer(connection, explicit, normal)
        if reading:
            answer = replace(answer, note=reading)
        return answer, route, _from_plan(explicit)

    bare = re.sub(r"^(?:(?:харин|тэгвэл|тэгээд|тэгэхээр|мөн|бас)\s+)+", "", normal.strip(), flags=re.I)
    if (context and context.project and not _YEAR.search(bare) and not _FULL_SUBJECT.search(bare)
            and _PROJECT_FOLLOW.match(bare) and (measures := _project_measures(bare))):
        project = replace(context.project, measures=measures)
        updated = replace(context, project=project)
        answer, route = _planned_answer(connection, project, normal, _note(updated, updated.years))
        return answer, route, updated

    asked = _read(connection, normal)
    if asked and not asked.rest:
        if context and not asked.standalone:
            return _follow_up(connection, context, asked, normal, reading)
        if not context and asked.marker and not asked.complete:
            return _ask_back(_CLARIFY, None, reading)
    if asked and asked.rest and not asked.orgs:
        text = loose_key(normal)
        if asked.marker and all(_NARROW_WORD.fullmatch(word) for word in asked.rest):
            return _ask_back(_CLARIFY_MEASURE if context else _CLARIFY, context, reading)
        if _REFERENCE.match(text) or (context and _LEAD_WORD.match(text) and _REFERENCE.match(loose_key(bare))):
            return _ask_back(_CLARIFY, context, reading)
        # "Чойжин музейнх нь?": a shortened name is not clear enough to pick an organization
        if context and asked.marker and len(asked.rest) <= 3 and _FULL_SUBJECT.match(asked.rest[-1]):
            return _ask_back(_CLARIFY_NAME, context, reading)

    answer, route = answer_layers(connection, settings, question)
    if ranking := answer.payment_ranking:
        years = (ranking.scope.year,) if ranking.scope.year is not None else ()
        return answer, route, ConversationContext(years, payment_ranking=ranking)
    # A total paid to one recipient: the next message may ask for its payments.
    if route.dataset == "transactions" and (subject := standalone(connection, normal, subject_only=True)):
        years = (subject.scope.year,) if subject.scope.year else ()
        return answer, route, ConversationContext(years, payment_ranking=subject.ranking,
                                                  payment_recipient=subject.recipient)
    # An independent question replaces the context, or clears it.
    return answer, route, _from_turn(connection, asked, route)
