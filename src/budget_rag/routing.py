from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .legal_corpus import source_hint as legal_source_hint
from .budget_outcomes import is_budget_outcomes_question
from .culture_statistics import is_local_center_impact_question, is_oirad_impact_question, is_statistics_question
from .calculator import is_calculation
from .policy_analysis import direct_answer as direct_policy_answer, provision_requested
from .project_acceptance import is_acceptance_question, is_completion_question
from .sql_budget import asks_budget_breakdown, is_budget_version_comparison
from .sql_investments import (
    is_heritage_projects_question, is_investment_by_place_question, is_local_center_question, is_place_projects_question,
    is_project_cost_change,
)
from .sql_reporting import is_monthly_report_status_question, is_reporting_gap_question
from .sql_transactions import is_reported_balance_return_question, is_reported_rent_question, payment_rank_dimension, spending_category_limit


RouteKind = Literal["sql", "rag", "mixed", "unsupported_sql", "glossary"]

_AGGREGATION = re.compile(
    r"нийт|нийлбэр|дундаж|дунджаар|хамгийн\s+(их|бага)|эрэмб|top\s*\d*|average|sum|total|rank|ranking|сколько|средн",
    re.IGNORECASE,
)
_NUMBER_REQUEST = re.compile(
    r"\bхэд|(?<!үр )\bдүн|төгрөг|сая|хувь|\bтоо(?:г|ны|гоор)?\b|эрэмб|нийт|дундаж|дунджаар|average|sum|total|rank|\b20\d{2}\b",
    re.IGNORECASE,
)
_EXPLANATION = re.compile(
    r"гэж\s+(юу|юуг)|юу\s+гэсэн|тайлбар|журам|яагаад|хэрхэн|ямар\s+(утга|учир|ялгаа)|юу\s+вэ",
    re.IGNORECASE,
)
# A fiscal balance cannot be answered from the approved spending or receipts alone.
_BALANCED_BUDGET_BALANCE = re.compile(r"\bтэнцвэржүүлсэн\s+(?:нийт\s+)?тэнц(?:эл|л)\w*\b", re.I)
_TRANSACTION = re.compile(
    r"гүйлгээ|шилжүүл|төлсөн|төлбөр|хүлээн\s+авагч|компан|нийлүүлэгч|зарцуулсан|зарцуулалт"
    r"|үлдэгд\w*\s+(?:\S+\s+)?(?:буцаа|төвлөрүүл)"  # balance returns: "үлдэгдэл буцаасан"
    r"|орлог\w*\s+(?:\S+\s+)?төвлөрүүл",              # revenue passed on to the budget
    re.IGNORECASE,
)
# "Who received the most money?" asked with the verb ("мөнгө хүлээн авсан байгууллага") instead of
# the noun "хүлээн авагч". "Мөнгө" must come first: "төсөв хүлээн авсан", "санхүүжилт авсан" ask
# about budget allocations, which the payment table does not hold. Used for rankings only: a sum
# for a name the payment table does not know must not turn into the total of all payments.
_RECEIVED_MONEY = re.compile(r"мөнг\w*\s+(?:хүлээн\s+|хүлээж\s+)?ав(?:сан|даг)", re.IGNORECASE)
_RANKING = re.compile(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", re.IGNORECASE)
# "төсв" covers inflected forms where ө drops: төсвийн, төсвөөс, төсвөө (but not "төсөл" = project).
_BUDGET = re.compile(r"төсөв|төсв|урсгал\s+зардал|батлагдсан\s+хуули", re.IGNORECASE)
# Mongolia's state budget as a whole ("Монгол Улсын 2026 оны нийт төсөв", "улсын төсвийн орлого"), not the
# ministry's. Answered from the budget law (national_budget), also for "who" questions without a number.
# "Монголын төсөв нийтдээ хэд вэ?" is the state budget too (hard eval H11)
# "Улсын нийт мөнгөнөөс соёлын салбарт хэдэн хувь ногдож байна?" (hard eval H05) says "мөнгө" for the budget.
_NATIONAL = re.compile(r"(?:улсын|монголын)\s+(?:\d{4}\s+оны\s+)?(?:нийт\s+|нэгдсэн\s+)?(?:төс(?:ө|в)|мөнг)", re.IGNORECASE)
_PROJECT = re.compile(r"төсл|УТ\s*\d", re.IGNORECASE)  # investment projects stay with the investment table
# The ministry, its sectors or its organizations. The assistant is the ministry's: such a question is
# answered about the ministry first ("Яам НӨАТ хэд төлсөн бэ?" asks for its payments, not Mongolia's VAT).
# "Сангийн яам" (Ministry of Finance) is not ours, "аль яам", "ямар яам" ask about all of them.
_MINISTRY = re.compile(r"соёл|спорт|аялал\s+жуулчлал|залуучу|(?<!сангийн )(?<!аль )(?<!ямар )яам(?!д|\s+аль\s+(?:вэ|бэ|нь))"
                       r"|музей|театр",
                       re.IGNORECASE)
# "яамд", "яамдад", "яамдын" = ministries in general (plural), not ours.

# "Яамны төсөв хаанаас бүрддэг вэ?", "хэний халааснаас", "юунаас бүрддэг": where the money comes from
# (owner, 2026-12-11). Answered from the law, the NSO tables and form 1590 (sql_answers._revenue_sources_answer).
_SOURCES = re.compile(r"хаанаас|халааснаас|хэний\s+(?:\w+\s+)?(?:халаас|мөнг|татвар)|юунаас\s+(?:\w+\s+)?бүрд"
                      r"|эх\s+үүсвэр|бүрддэг|санхүүж(?:дэг|үүлдэг)"
                      r"|татвар\w*\s+(?:\S+\s+){0,3}(?:хэр|хэдэн?\s+хувь|хэсэг)\s+(?:\S+\s+)?(?:орж|ордог|очдог)",
                      re.IGNORECASE)
_MONEY_WORDS = re.compile(r"төсөв|төсв|орлог|мөнг|санхүүж", re.IGNORECASE)
_PAYMENT_WORDS = re.compile(r"гүйлгээ|төлсөн|шилжүүлсэн|хүлээн\s+ав", re.IGNORECASE)
# "Улсын төсөв яамдад хэрхэн хуваарилагддаг вэ?": the law's article 6.1, even when asked with "хэрхэн".
_DISTRIBUTION = re.compile(r"хуваарил|хувиарл", re.IGNORECASE)  # "хувиарл": a common misspelling

# "Монгол улс ямар салбарт хамгийн их мөнгө хуваарилж байна вэ?" (owner, 2026-12-12): the state budget by
# governor, although the question never says "улсын төсөв". Answered from the budget law's article 6.1.
_WHICH_SECTOR = re.compile(r"(?:ямар|аль)\s+(?:(?:ямар|аль|нэг)\s+)?(?:салбар|яам|сайд)|салбар(?:ууд|\s+бүр)"
                           r"|(?:салбар|яам|сайд)\s+аль\s+(?:вэ|бэ|нь)"
                           r"|(?<!\w)яамд(?!аа)", re.IGNORECASE)
_STATE = re.compile(r"монгол\s+улс|(?<!\w)монгол(?!\w)|(?<!\w)улс(?:аас|ын|ад)?(?!\w)|(?<!\w)төр(?:өөс|ийн)?(?!\w)"
                    r"|засгийн\s+газ", re.IGNORECASE)
_WHERE_TO = re.compile(r"юунд|хаана(?!ас)|хаашаа|хуваарил|хувиарл", re.IGNORECASE)
_SPENT_MONEY = re.compile(r"мөнг|төсөв|төсв|зардал|зарлага|зарцуул|хуваарил|хувиарл|санхүүж", re.IGNORECASE)
_OTHER_SUBJECT = re.compile(r"яагаад|шалтгаан|гэж\s+юу|аудит|орлог|татвар|цалин|ажилтан|компан|гүйлгээ", re.IGNORECASE)


_PORTFOLIO_SECTOR = re.compile(
    r"(?:спортын|соёлын|аялал\s+жуулчлалын|залуучуудын)\s+салбар\w*|"
    r"(?:аль|ямар)\s+салбар\w*|салбар(?:ууд\w*|\s+бүр\w*|аар)", re.I,
)


def is_ministry_sector_share(question: str) -> bool:
    if _NATIONAL.search(question) or _PROJECT.search(question) or _OTHER_SUBJECT.search(question):
        return False
    if not (_PORTFOLIO_SECTOR.search(question) and _SPENT_MONEY.search(question)
            and re.search(r"хув(?:ь|ий|иа)|эзлэх\s+жин|%", question, re.I)):
        return False
    if mentions_ministry(question) or not _STATE.search(question):
        return bool(not re.search(r"гүйцэтгэлийн\s+хувь", question, re.I)
                    or re.search(r"эзлэх|хувь\s+нь", question, re.I))
    return False


def is_spending_by_sector_question(question: str) -> bool:
    """Which sectors or ministries the state gives its money to; not our ministry's own sectors."""
    if mentions_ministry(question) or _OTHER_SUBJECT.search(question) or _PROJECT.search(question):
        return False
    return bool(_SPENT_MONEY.search(question) and (
        _WHICH_SECTOR.search(question) or (_STATE.search(question) and _WHERE_TO.search(question))))


# "Миний төлсөн татвар үүнд хэр орж байгаа вэ?" (owner's test question, 2026-12-14): the citizen's tax, not a
# payment; "Яам НӨАТ хэд төлсөн бэ?" stays a payment question.
_TAX_PAID = re.compile(r"(?:төлсөн|төлдөг|төлж\s+буй|төлөх)\s+татвар", re.IGNORECASE)


_FUNDING_RECIPIENT = re.compile(
    r"санхүүждэг|санхүүжсэн|"
    r"санхүүжилт\w*\s+(?:ав\w*|хүлээн\s+ав\w*)|"
    r"төсөв\w*\s+(?:авдаг|авсан)", re.I,
)
_ORGANIZATION_LIST = re.compile(
    r"\b(?:ямар|аль)\s+(?:албан\s+)?байгууллаг|байгууллаг\w*.*(?:нэр\w*|жагсаа\w*)|"
    r"(?:нэр\w*|жагсаа\w*).*байгууллаг", re.I,
)


def is_funded_organization_list(question: str) -> bool:
    ministry_funds = re.search(r"\bяамнаас\b|байгууллаг(?:уудыг|ыг|уудад|ад)\b", question, re.I) and re.search(
        r"санхүүжүүл(?:дэг|сэн)|санхүүжилт\s+олгосон", question, re.I)
    if not (_FUNDING_RECIPIENT.search(question) or ministry_funds):
        return False
    if not (_ORGANIZATION_LIST.search(question) or
            re.search(r"байгууллагууд", question, re.I)
            and not re.search(r"хэд|ямар\s+дүн|эх\s+үүсвэр|хаанаас", question, re.I)):
        return False
    return not re.search(r"яагаад|хэрхэн|гэж\s+юу|хамгийн|эрэмб", question, re.I)


_RECEIVED_FUNDING = re.compile(
    r"санхүүжилт\w*\s+(?:(?:хэр\s+их|хэд(?:эн)?(?:\s+төгрөг\w*)?)\s+)?(?:хүлээн\s+)?ав(?:сан|ч\s+байгаа)\b",
    re.I,
)
_FUNDING_AMOUNT = re.compile(r"\b(?:хэр\s+их|хэчнээн|хэд(?:эн|ийг)?|санхүүжилт\w*\s+хэмжээ)\b", re.I)


def is_received_funding_amount(question: str) -> bool:
    return bool(_RECEIVED_FUNDING.search(question) and _FUNDING_AMOUNT.search(question)
                and not re.search(r"хэдэн\s+байгууллаг|хамгийн|эрэмб|харьцуул|хэдэн\s+хувь|улирал|"
                                  r"хандив|тэтгэлэг|хөрөнгө\s+оруулалт|орон\s+нутгийн\s+төсвөөс", question, re.I)
                and not _PROJECT.search(question))


# "Энэ жил хамгийн их санхүүжилт авсан байгууллагууд юу юу байна" (owner's screenshot, 2026-12-17) got "санд алга":
# the list above refuses rankings, and "санхүүжилт" is neither "төсөв" nor "мөнгө". Form 1590's «Төсвөөс санхүүжих»
# lines rank the organizations (sql_execution.funding_ranking). Payments to companies and associations stay with
# the payment table ("хамгийн их мөнгө хүлээн авсан").
_FUNDING_RECEIVED = re.compile(
    r"санхүүжилт\w*\s+(?:\S+\s+)?(?:хүлээн\s+|хүлээж\s+)?ав(?:сан|даг|ч)|санхүүжилттэй|санхүүж(?:сэн|дэг)\b", re.I)
_NOT_FUNDING_RANKING = re.compile(
    r"холбоо|компани|ХХК|ТӨХК|хувь\s+хүн|тамирчин|салбар|хөтөлбөр|тэтгэлэг|грант|хандив|улсын\s+төсөв|\bяамд"
    r"|аль\s+яам|ямар\s+яам|сайд|аймаг|аймгаас|сум|орон\s+нутгийн\s+төсөв|төсөл|барилг", re.I)


def is_funding_ranking(question: str) -> bool:
    """Which portfolio organizations received the most (or least) budget funding."""
    return bool(_RANKING.search(question) and _FUNDING_RECEIVED.search(question)
                and not _NOT_FUNDING_RANKING.search(question) and not _PROJECT.search(question)
                and not _TRANSACTION.search(question))


def is_revenue_sources_question(question: str) -> bool:
    question = _TAX_PAID.sub("татвар", question)
    return bool(_SOURCES.search(question) and _MONEY_WORDS.search(question)
                and not _PAYMENT_WORDS.search(question) and not _PROJECT.search(question))


def mentions_ministry(question: str) -> bool:
    return bool(_MINISTRY.search(question))


# "Яамны төсвийг хэн захиран зарцуулдаг вэ?": who manages the budget by law. Answered from the Budget
# Law's roles and the state budget law's article 6.1, not with the budget's amount alone. "Хэнд" (to whom)
# asks for recipients; "хамгийн" / "хэд" ask for rankings and amounts; another ministry is not ours.
_GOVERNOR = re.compile(r"захиран\s+зарцуул|захирагч|захирдаг|зарцуулдаг|хариуцдаг|удирддаг", re.IGNORECASE)
_WHO = re.compile(r"(?<!\w)хэн(?!\w)|ямар\s+(?:албан|байгууллага|хүн)|аль\s+(?:албан|байгууллага)", re.IGNORECASE)
_OTHER_BODY = re.compile(r"яам|сайд|газар|хороо|агентлаг", re.IGNORECASE)


def is_governor_question(question: str) -> bool:
    if not (_GOVERNOR.search(question) and _WHO.search(question)):
        return False
    if _EXPLANATION.search(question) or re.search(r"хамгийн|\bхэд", question, re.IGNORECASE):
        return False
    return mentions_ministry(question) or not _OTHER_BODY.search(question)


# Revenue of a tax type ("НӨАТ-аас хэд орсон", "роялтийн орлого"): answered with the national revenue by type.
# "төлбөр" in "нөөц ашигласны төлбөр" must not send it to the payment table.
_TAX_REVENUE = re.compile(
    r"татварын\s+орлог|нэмэгдсэн\s+өртгийн|НӨАТ|ААНОАТ|ХХОАТ|орлогын\s+албан\s+татвар|роялти"
    r"|нөөц\s+ашигласны\s+төлбөр|гаалийн\s+(?:албан\s+)?татвар|онцгой\s+албан\s+татвар",
    re.IGNORECASE,
)
_INVESTMENT = re.compile(r"хөрөнгө\s+оруулалт|төслийн\s+код|төслийн\s+өртөг|хөрөнгө\s+оруулалтын\s+төсөл", re.IGNORECASE)
_DOCUMENT_SCOPE = re.compile(r"аудит|тайлан|журам|хууль|баримт|нэр\s+томьёо|шилэн\s+данс", re.IGNORECASE)


# Approved budget vs what was spent ("гүйцэтгэл", "хэмнэсэн үү, хэтрүүлсэн үү"): form 1590 (owner, 2026-12-11).
# A budget word is needed too ("гүйцэтгэсэн ажил" in a payment is not one); "яагаад" / "шалтгаан" ask the
# documents why (eval E05), "гэж юу" the glossary, "аудит" an audit's findings.
_EXECUTION = re.compile(r"гүйцэтгэ|биелэлт|хэмнэс|хэмнэв|хэтрүүл|хэтэрс|зарцуулагдаагүй|дутуу\s+зарцуул"
                        r"|бүрэн\s+зарцуул", re.IGNORECASE)
_PLANNED = re.compile(r"төсөв|төсв|батлагдсан|төлөвлөгөө|төлөвлөс", re.IGNORECASE)
_WHY = re.compile(r"яагаад|шалтгаан|гэж\s+(?:юу|юуг)|юу\s+гэсэн|аудит", re.IGNORECASE)


# "Харьяа байгууллагуудаас хамгийн бага төсөвтэй нь аль вэ?" (owner's test question, 2026-12-14): the organizations'
# approved budgets are in form 1590 only. Not "аль яам" (the state budget's governors).
_BUDGET_SIZE = re.compile(r"хамгийн\s+(?:бага|их)\s+(?:\w+\s+)?төс(?:ө|в)", re.IGNORECASE)


def is_budget_size_question(question: str) -> bool:
    return bool(_BUDGET_SIZE.search(question) and re.search(r"байгууллаг|харьяа", question, re.I)
                and not re.search(r"\bяамд|аль\s+яам|ямар\s+яам|сайд|улсын\s+төсөв|салбарт", question, re.I))


# "Залуучуудын хөгжлийг дэмжих хөтөлбөрт хэдэн төгрөг зарцуулсан бэ?" (owner's test question, 2026-12-14) got the
# total of all payments: neither the payments (by receiver) nor form 1590 (by economic code) says which programme
# money was for. A figure for a programme is "санд алга"; what a programme says stays with the documents.
_PROGRAMME = re.compile(r"хөтөлбөр", re.IGNORECASE)


def is_programme_question(question: str) -> bool:
    return bool(_PROGRAMME.search(question) and re.search(r"зарцуул|зардал|мөнг|төгрөг|санхүүж|төсөв|төсв", question, re.I)
                and re.search(r"\bхэд|хэр\s+их|нийт|дүн", question, re.I)
                and not re.search(r"гэж\s+юу|яагаад|зорилго|хэрхэн|ямар\s+заалт|хуул", question, re.I))


# Owner's test questions (2026-12-14): "…наадмуудын … төсвийн гүйцэтгэл хэдэн хувьтай гарсан бэ?" got the whole
# portfolio's execution; no table has an event's plan, so its execution is "санд алга". "…уран бүтээлчдэд олгох
# тэтгэлэг, санхүүжилтийн төсөв хэд вэ?" led with the ministry's whole budget; no table names grants, so the
# documents answer what the law says and the figure is "санд алга".
_EVENT = re.compile(r"наадам|наадм|арга\s+хэмжээ|фестивал|баяр\s+наадам", re.IGNORECASE)


def is_event_execution_question(question: str) -> bool:
    return bool(_EVENT.search(question) and re.search(r"гүйцэтгэл", question, re.I)
                and not re.search(r"гэж\s+юу|хөрөнгө\s+оруулалт", question, re.I))


def is_grant_question(question: str) -> bool:
    return bool(re.search(r"тэтгэлэг|грант|бүтээлч\s+үйлдвэрлэл", question, re.I)
                and re.search(r"\bхэд|төсөв|төсв|санхүүж|хамрагд|хэрхэн", question, re.I)
                and not _PAYMENT_WORDS.search(question))


# Figures the National Audit Office printed for the whole portfolio (sql_audit.py). What an audit found, and why, is
# in the documents.
def is_audited_figure_question(question: str) -> bool:
    if (re.search(r"зөрч|илэр|илрүүл|дүгнэлт|зөвлөмж|яагаад|шалтгаан|гэж\s+юу|театр|музей|номын\s+сан|дотоод\s+аудит",
                  question, re.I)
            or _NATIONAL.search(question) and not mentions_ministry(question)
            or not re.search(r"\bхэд|хэр\s+их|хувь|хэмжээ|дүн", question, re.I)):
        return False
    audited = re.search(r"аудит", question, re.I)
    return bool(audited and re.search(r"гүйцэтгэл|зарцуул|санхүүж|зард", question, re.I)
                or (audited or mentions_ministry(question)) and (
                    re.search(r"нэмэлт\s+(?:төсв\w*\s+)?санхүүж", question, re.I)
                    or re.search(r"хөрөнгийн\s+зард", question, re.I) and _EXECUTION.search(question)))


def is_execution_question(question: str) -> bool:
    if is_budget_size_question(question):
        return True
    compares_return = (re.search(r"дутуу\s+зарцуул|зарцуулагдаагүй", question, re.I)
                       and re.search(r"буцаа|буцаан\s+төвлөрүүл", question, re.I)
                       and re.search(r"ялгаа|яагаад|өөр\s+бай", question, re.I))
    if not (_EXECUTION.search(question) and _PLANNED.search(question)) or (_WHY.search(question) and not compares_return):
        return False
    if _NATIONAL.search(question) and not mentions_ministry(question):
        return False  # the state budget's execution is not in the database
    return not (_INVESTMENT.search(question) or _PROJECT.search(question))


# Salaries ("Яам ажилчдынхаа цалинд хэдэн төгрөг зарцуулдаг вэ?"): form 1590 (salary.py; owner, 2026-12-12).
# The payment table has none by law, so "цалинд … зарцуулсан" must never reach it. "Цалингаас бусад" is not one.
_SALARY = re.compile(r"(?<!\w)цалин(?!гаас\s+(?:бусад|гадна)|гүй)", re.IGNORECASE)
_SPENDING = re.compile(r"зарцуул|зардал|зарлага|төсөв|төсв|мөнг", re.IGNORECASE)
_AUDIT = re.compile(r"аудит|зөрчил", re.IGNORECASE)
_BY_YEAR = re.compile(r"(?<!\w)оноор|жил\s+бүр|жилээр|өссөн|өөрчлөгд", re.IGNORECASE)
# One person's or position's salary, or an average: form 1590 has organizations' totals only. "Сайдын багц" is
# the ministry with its organizations, not the minister.
_INDIVIDUAL = re.compile(
    r"(?<!\w)(?:сайд(?!\w*\s+багц)|дарг(?:а|ын|ад)|захир(?:ал|л)(?!\w*га)|нарийн\s+бичг|жүжигч|дууч|бүжигч|хөгжимч"
    r"|уран\s+бүтээлч|тамирч|дасгалжуулагч|багш|мэргэжилт|нягтлан|жолооч|зөвлөх|номын\s+санч|хүн(?:ий|д)?(?!\w)"
    r"|нэг\s+(?:ажил|албан)|цалинтай|дундаж|дунджаар)", re.IGNORECASE)


def is_individual_salary_question(question: str) -> bool:
    return bool(_SALARY.search(question) and _INDIVIDUAL.search(question))


def is_salary_question(question: str) -> bool:
    if not _SALARY.search(question) or _WHY.search(question) or _AUDIT.search(question):
        return False
    if _BY_YEAR.search(question):  # "оноор хэрхэн өөрчлөгдсөн бэ?" asks for figures, not an explanation
        return True
    return not _EXPLANATION.search(question) and bool(
        _NUMBER_REQUEST.search(question) or _SPENDING.search(question) or _RANKING.search(question)
        or _INDIVIDUAL.search(question))


# What the money was spent on, by kind (spending_kind.py, form 1590; owner's test question 4, 2026-12-14): "Театр
# 2024 онд юунд хамгийн их мөнгө зарцуулсан бэ?", "зардлын бүтэц", "томилолтод хэд зарцуулсан бэ?". Not who
# received it (the payments), not why, not the state budget, not "Шилэн дансанд … ямар зардал" (payments by category).
_WHAT_FOR = re.compile(
    r"юунд|ямар\s+(?:ямар\s+)?(?:зүйлд|зүйлс|зардал|зориулалт)|зардл(?:ын|аа)?\s+(?:бүтэц|төрл|төрөл|ангилал)"
    r"|зарлагын\s+(?:бүтэц|төрөл|ангилал)", re.IGNORECASE)
_KIND = re.compile(r"томилолт|шатахуун|цахилгаан|халаалт|түлш|түрээс|урсгал\s+засвар|бичиг\s+хэрэг|интернэт|шуудан"
                   r"|нийгмийн\s+даатгал|шагнал|тэтгэмж", re.IGNORECASE)
# "ямар зардал гарах вэ?" about a new building is a policy question: a spending word or a structure word is needed.
_KIND_MONEY = re.compile(r"зарцуул|зарлага|мөнг|төгрөг|бүтэц|ангилал|төрөл|төрл", re.IGNORECASE)
_TO_WHOM = re.compile(r"хэнд|хүлээн\s+авагч|компани|аж\s+ахуйн\s+нэгж|хэн\s+авсан", re.IGNORECASE)
_NOT_KIND = re.compile(r"яагаад|шалтгаан|гэж\s+юу|аудит|зөрчил|шилэн\s+данс|улсын\s+төсөв|монгол\s+улс|засгийн\s+газ(?:ар|р)"
                       r"|\bяамд\b|аль\s+яам|ямар\s+яам|хөрөнгө\s+оруулалт|төсл|төсөл", re.IGNORECASE)


_BUDGET_BREAKDOWN = re.compile(r"\bтөс(?:вийн|өв(?:ийн)?)\s+(?:зарлагын\s+|зардлын\s+)?задаргаа\w*", re.I)
_BREAKDOWN_EXCLUDED = re.compile(
    r"хөтөлбөр|арга\s+хэмжээ|орлог|анх\s+батал|тодотго|харьцуул|оноор|жил\s+бүр|"
    r"\b(?:энэ|ирэх|өмнөх|өнгөрсөн)\s+(?:жил|он)|\bсар\w*|улирал|улирлын|хагас\s+жил", re.I)


def is_org_budget_breakdown(question: str) -> bool:
    return bool(_BUDGET_BREAKDOWN.search(question) and not (_NATIONAL.search(question)
                                                          or _BREAKDOWN_EXCLUDED.search(question)))


def is_spending_kind_question(question: str) -> bool:
    if _TO_WHOM.search(question) or _NOT_KIND.search(question):
        return False
    if is_org_budget_breakdown(question):
        return True
    if not _KIND_MONEY.search(question):
        return False
    if _WHAT_FOR.search(question):
        return True
    return bool(_KIND.search(question) and re.search(r"зарцуул|зардал|зардл", question, re.IGNORECASE)
                and (_NUMBER_REQUEST.search(question) or re.search(r"\bхэд|хэр\s+их|нийт", question, re.IGNORECASE)))


@dataclass(frozen=True)
class Route:
    kind: RouteKind
    dataset: str | None = None
    reason: str = ""
    analysis: bool = False  # look for explanatory evidence, not a numeric template

    @property
    def allow_reread(self) -> bool:
        return not self.analysis and self.dataset not in {"calculation", "project_metrics", "impact", "culture_statistics", "local_center",
                                                          "place_projects", "programme", "event", "budget_outcomes",
                                                          "funded_organizations", "received_funding", "budget_balance", "sector_share"}


# "Хэдэн жилийн төсөв санд байгаа вэ?", "Таны санд ямар мэдээлэл байна?": what the database holds, not a figure.
# A year or period word with a database word; "санд хэдэн төгрөг" (a fund) is not one.
_COVERAGE = re.compile(
    r"(?:хэдэн|ямар|аль)\s+(?:\w+\s+)?(?:жил|он)\w*\s+(?:\w+\s+){0,4}?"
    r"(?:санд|сан(?!\w)|мэдээлэл|өгөгдөл|нийтэд|орсон|бий|(?:гүйлгээ|төсөв|төсв|тайлан|хууль)\w*\s+(?:байгаа|байна|бий))"
    r"|(?:чиний|таны|танай|энэ|туслахын)\s+санд"
    r"|санд\s+(?:\w+\s+){0,3}?(?:ямар|юу|аль|хэдэн)\s+(?:\w+\s+){0,2}?(?:мэдээлэл|өгөгдөл|баримт|жил|он|юм)"
    r"|(?:ямар|юу)\s+(?:\w+\s+)?(?:мэдээлэл|өгөгдөл)\s+(?:\w+\s+)?(?:байгаа|байна|бий|орсон)"
    r"|хамрах\s+хүрээ",
    re.IGNORECASE)


def is_coverage_question(question: str) -> bool:
    """What years, sources and data the assistant has (answered from the tables themselves)."""
    return bool(_COVERAGE.search(question) or (
        re.search(r"санд\s+(?:бий|байгаа|байна|байдаг|ордог|хадгалсан)|индекст\s+(?:бий|байгаа|байна)", question, re.I)
        and re.search(r"тайлан|статистик|аудит|хууль|1590|1116|хавсралт|төс[өв]", question, re.I)
    ))


# A request for criteria or advice can mention amounts, execution or income as context.
_ANALYSIS = re.compile(
    r"ач\s+холбогдол|ямар\s+(?:ашиг|ач|зард|үр\s+дүн|асууд|арга|шалгуур|харьцаа|механизм)"
    r"|(?:ямар|аль)\s+үзүүлэлт|юуг\s+(?:шалгах|илэрхийл)|хамгийн\s+чухал|оновчтой"
    r"|зүйтэй|аргачлал|механизм|гол\s+зорилго|яагаад.+хангалтгүй|нэн\s+түрүүнд"
    r"|юунд\s+зарцуулагддаг"
    # Judgement, forecast or benefit (owner's test questions, 2026-12-14): the sources answer part of it at most.
    r"|давуу\s+тал|сул\s+тал|ямар\s+эрсдэл|эрсдэл\s+үүс|хүчин\s+зүйл"
    r"|хэрхэн\s+(?:тодорхойл|зохицуул|үнэл|хэмж)|уялдуул|тогтвортой\s+(?:үргэлж|ажилл)",
    re.IGNORECASE,
)
_IMPACT = re.compile(r"хүртээмж|үйлчилгээ\s+авах\s+боломж", re.IGNORECASE)
_PROJECT_FIGURE = re.compile(
    r"хэдэн\s+(?:хөрөнгө\s+оруулалтын\s+)?төсөл|төсл\w*.*хэдэн\s+хув|хэдэн\s+хув\w*.*төсө?л"
    r"|(?:барилг|төслийн\s+өртөг).*(?:санхүүжилт|\bхэд|төгрөг)"
    r"|(?:соёл|спорт|аялал\s+жуулчлал)ын\s+салбарын\s+(?:20\d{2}\s+оны\s+)?"
    r"(?:(?:анх\s+баталсан|батлагдсан|тодотголын|тодотгосон|төсвийн\s+төслийн)\s+)?"
    r"(?:нийт\s+)?хөрөнгө\s+оруулалт"
    r"|музей\w*\s+.*төсө?л\w*.*хэдэн\s+хув",
    re.IGNORECASE,
)


def route_question(question: str) -> Route:
    """Route known numeric domains to fixed SQL templates; never accept SQL from the model."""
    if is_local_center_impact_question(question):
        return Route("unsupported_sql", "impact", "Тухайн төвийн өмнөх ба дараах бүртгэл шаардлагатай.")
    if is_coverage_question(question):
        return Route("sql", dataset="coverage", reason="Санд ямар он, ямар мэдээлэл байгааг харуулна.")
    if is_calculation(question):
        return Route("sql", "calculation", "Асуултад өгсөн тоонуудаар бодно.")
    if _BALANCED_BUDGET_BALANCE.search(question):
        return Route("unsupported_sql", "budget_balance", "Тэнцвэржүүлсэн нийт тэнцлийн дүн санд алга.")
    if is_ministry_sector_share(question):
        from .salary import _OTHER_MINISTRY

        if not _OTHER_MINISTRY.search(question):
            return Route("sql", "sector_share", "Ижил сар хүртэлх гүйцэтгэлийн тайланг салбараар тооцно.")
    if is_funded_organization_list(question):
        from .salary import _OTHER_MINISTRY

        if _OTHER_MINISTRY.search(question):
            return Route("unsupported_sql", "funded_organizations")
        return Route("sql", "funded_organizations", "Байгууллага бүрийн тайлагнасан төсвийн санхүүжилтийг шалгана.")
    if is_funding_ranking(question):
        from .salary import _OTHER_MINISTRY

        if not _OTHER_MINISTRY.search(question):
            return Route("sql", "funded_organizations", "Байгууллагуудыг төсвөөс авсан санхүүжилтээр нь эрэмбэлнэ.")
    if is_received_funding_amount(question):
        return Route("sql", "received_funding", "Авсан төсвийн санхүүжилтийг байгууллагын тайлангаас шалгана.")
    if is_oirad_impact_question(question):
        return Route("unsupported_sql", "impact", "Театрын өмнөх ба дараах хэмжилт шаардлагатай.")
    if is_project_cost_change(question):
        return Route("sql", "project_metrics", "Нэг төслийн анхны ба санал болгосон өртгийг хавсралтаас харьцуулна.")
    if is_acceptance_question(question) or is_completion_question(question):
        return Route("sql", "project_acceptance", "Улсын комиссын нийтлэгдсэн дүгнэлтээс хайна.")
    if is_budget_outcomes_question(question):
        return Route("sql", "budget_outcomes", "Соёлын байгууллагын төсөв болон үйлчилгээний статистикийг харуулна.")
    if provision_requested(question) or direct_policy_answer(question):
        return Route("rag", "policy_analysis", "Хуулийн холбогдох заалтыг эшилж тайлбарлана.", analysis=True)
    if (legal_source_hint(question)
            and not is_governor_question(question)
            and not re.search(r"(?:хэдэн\s+(?:төгрөг|тэрбум|сая)|(?:нийт|баталсан)\s+төсөв\s+хэд)", question, re.I)):
        return Route("rag", reason="Хууль, бодлогын заалтыг баримтаас хайна.")
    if (re.search(r"\b(?:яамны|соёлын\s+сайдын)\b", question, re.I)
            and re.search(r"\b20\d{2}\b", question)
            and re.search(r"\b(?:урсгал|хөрөнгийн)\s+зард(?:ал|л)\b", question, re.I)
            and re.search(r"\b(?:хэд\w*|хд)\b", question, re.I)
            and not re.search(r"гүйцэтгэл|зарцуул|улсын\s+төсөв|байгууллага|яагаад|хэрхэн", question, re.I)):
        return Route("sql", "budget", "Сайдын багцын тухайн оны зардлыг хуулиас харуулна.")
    if mentions_ministry(question) and not _NATIONAL.search(question) and not _PROJECT.search(question) \
            and asks_budget_breakdown(question):
        return Route("sql", "budget", "Яамны нийт төсөв, урсгал ба хөрөнгийн зардлыг хуулиар харуулна.")
    if mentions_ministry(question) and not _NATIONAL.search(question) and not _PROJECT.search(question) \
            and is_budget_version_comparison(question):
        return Route("sql", "budget", "Анх баталсан болон тодотгосон хуулийн дүнг харьцуулна.")
    # "Яамны төсөв өмнөх жилээс өссөн үү?" (hard eval H13) names no number; it went to document search unless Gemini
    # re-read it, which failed now and then. The budget template lists the years with each year's change.
    if mentions_ministry(question) and _BUDGET.search(question) and not _NATIONAL.search(question) \
            and not _PROJECT.search(question) and not _WHY.search(question) \
            and re.search(r"(?:өмнөх|өнгөрсөн)\s+(?:жил|он)", question, re.I) \
            and re.search(r"өсс|өссөн|буурс|нэмэгдс|өөрчлөгдс|хэд|ялгаа", question, re.I):
        return Route("sql", "budget", "Яамны төсвийг өмнөх онтой нь харьцуулна.")
    if is_audited_figure_question(question):
        return Route("sql", "audited", "Үндэсний аудитын газрын нэгтгэсэн аудитын дүнг харуулна.")
    if is_monthly_report_status_question(question):
        return Route("sql", "reporting_gaps", "Нэрлэсэн байгууллагын сарын тайлангийн төлөвийг шалгана.")
    if is_reported_balance_return_question(question):
        return Route("sql", "transactions", "Тайлагнасан үлдэгдэл буцаалтыг гүйлгээнээс тооцно.")
    if is_reported_rent_question(question):
        return Route("sql", "transactions", "Байрны түрээсийн гүйлгээг сар бүрийн тайлангаас шүүнэ.")
    if spending_category_limit(question) is not None:
        return Route("sql", "transactions", "Шилэн дансны гүйлгээг зардлын ангиллаар эрэмбэлнэ.")
    if payment_rank_dimension(question) == "recipient" and _TRANSACTION.search(question):
        return Route("sql", "transactions", "Шилэн дансны гүйлгээг хүлээн авагчаар эрэмбэлнэ.")
    if is_reporting_gap_question(question):  # the table of month statuses + the audits' findings on late reports
        return Route("mixed", dataset="reporting_gaps", reason="Шилэн дансны тайлангийн байдлыг сар бүрээр, хугацаа "
                     "хоцроосныг аудитын тайлангаас харуулна.")
    if is_spending_kind_question(question):
        return Route("sql", dataset="spending_kind", reason="Зардлыг төрлөөр нь төсвийн гүйцэтгэлийн тайлангаас (маягт "
                     "1590) тооцно.")
    if is_investment_by_place_question(question):
        return Route("mixed", "investment_by_place", "Хөрөнгө оруулалтын хавсралтыг Улаанбаатар, аймгаар задалж, "
                     "холбогдох хуулийг баримтаас хайна.", analysis=True)
    if _ANALYSIS.search(question) and not re.search(r"\bхэд(?:эн|ийг|ээр)?\b", question, re.I):
        return Route("rag", reason="Асуултын тайлбар, үндэслэлийг баримтаас хайна.", analysis=True)
    if _IMPACT.search(question) and re.search(r"хэр\s+хэмжээ|\bхэд|хувиар", question, re.I):
        return Route("unsupported_sql", "impact", "Үйлчилгээний өмнөх ба дараах хэмжилт шаардлагатай.")
    if is_statistics_question(question):
        return Route("sql", "culture_statistics", "Соёлын салбарын жилийн статистикийг харуулна.")
    if is_local_center_question(question):
        return Route("sql", "local_center", "Аймаг, сумаар хөрөнгө оруулалтын хавсралтыг шалгана.")
    if is_place_projects_question(question) and not _TRANSACTION.search(question):
        return Route("sql", "place_projects", "Нэрлэсэн аймгийн төслүүдийг хөрөнгө оруулалтын хавсралтаас жагсаана.")
    if is_programme_question(question):
        return Route("unsupported_sql", "programme", "Хөтөлбөр, арга хэмжээгээр задалсан зардал санд алга.")
    if is_event_execution_question(question):
        return Route("unsupported_sql", "event", "Арга хэмжээ тус бүрийн төсөв, гүйцэтгэл санд алга.")
    if is_heritage_projects_question(question):
        return Route("sql", "project_metrics", "Түүх, соёлын өвийн сэргээн засварын төслүүдийг хавсралтаас жагсаана.")
    if is_grant_question(question):
        return Route("rag", reason="Тэтгэлэг, санхүүжилтийн дүн санд алга. Журмыг хуулиас хайна.")
    # Isolate project funding from the minister's appropriation and the older sample.
    if not _TRANSACTION.search(question) and (
        (_PROJECT_FIGURE.search(question) and _NUMBER_REQUEST.search(question)
         and not re.search(r"жагсаалт|ямар\s+төсл|аль\s+төсл", question, re.I))
        or re.search(r"байгалийн\s+түүхийн\s+музей.*(?:санхүүжилт|хэдэн\s+төгрөг)", question, re.I)
        or re.search(r"\b(?:УТ|OT|ОТ)\s*\d{9,10}\b", question, re.I)
    ):
        return Route("sql", "project_metrics", "Төслийн хавсралтаас тухайн жилийн санхүүжилтийг тооцно.")
    if is_governor_question(question):
        return Route("sql", dataset="governor", reason="Хуулиар төсвийг хэн захиран зарцуулдгийг харуулна.")
    if is_salary_question(question):
        return Route("sql", dataset="salary", reason="Цалингийн зардлыг төсвийн гүйцэтгэлийн тайлангаас (маягт 1590) "
                     "тооцно.")
    if is_execution_question(question):
        return Route("sql", dataset="execution", reason="Батлагдсан төсөв ба гүйцэтгэлийг маягт 1590-аас тооцно.")
    if is_revenue_sources_question(question):
        return Route("sql", dataset="revenue_sources", reason="Төсвийн мөнгө хаанаас бүрддэгийг хууль, ҮСХ-ны "
                     "хүснэгтээр харуулна.")
    if is_spending_by_sector_question(question):
        return Route("sql", dataset="national", reason="Улсын төсвийн хуваарилалтыг хуулийн 6.1-р зүйлээр харуулна.")
    received_ranking = bool(_RANKING.search(question) and _RECEIVED_MONEY.search(question))
    ministry = mentions_ministry(question)
    tax_revenue = bool(_TAX_REVENUE.search(question)) and not ministry
    # "Яамны орлого хэд вэ?": the law's article 3 says what the ministry collects.
    ministry_revenue = ministry and bool(re.search(r"орлог", question, re.I)) and not _PROJECT.search(question)
    transaction = (bool(_TRANSACTION.search(question)) and not tax_revenue) or received_ranking
    budget = bool(_BUDGET.search(question))
    investment = bool(_INVESTMENT.search(question))
    numeric = bool(_NUMBER_REQUEST.search(question))
    aggregate = bool(_AGGREGATION.search(question))
    explanation = bool(_EXPLANATION.search(question))
    document_scope = bool(_DOCUMENT_SCOPE.search(question))
    national = bool(_NATIONAL.search(question) or tax_revenue) and not _PROJECT.search(question) or ministry_revenue

    if national and _DISTRIBUTION.search(question):
        return Route("sql", dataset="national", reason="Улсын төсвийн хуваарилалтыг хуулийн 6.1-р зүйлээр харуулна.")
    # "Улсын төсвийн гол бүрдүүлэгч хэн бэ?" names no number, but the law's tables answer it.
    if not numeric and not aggregate and not (national and not explanation):
        return Route("rag", reason="Нэр томьёо, журам эсвэл баримтын агуулга хайна.")
    if transaction:
        dataset = "transactions"
    elif national:
        dataset = "national"
    elif budget and not investment:
        dataset = "budget"
    elif investment:
        dataset = "investment"
    else:
        dataset = None

    if aggregate and dataset is None:
        return Route(
            "unsupported_sql",
            reason="Нэгтгэх тоон өгөгдөл одоогийн бүтэцтэй хүснэгтүүдэд алга.",
        )
    if dataset is None:
        return Route("rag", reason="Нэг баримтад дурдсан тоог эх сурвалжаас хайна.")
    no_template = r"дундаж|дунджаар|average|эрэмб|rank|хамгийн\s+(их|бага)"
    if dataset == "national":  # every ТЕЗ is listed sorted, so "хамгийн их / бага" is answered; an average is not
        no_template = r"дундаж|дунджаар|average"
    if dataset != "transactions" and re.search(no_template, question, re.I):
        return Route("unsupported_sql", reason="Дундаж/эрэмбийн энэ асуултад тохирох бүрэн бүтэцтэй хүснэгт алга.")
    if explanation or (document_scope and not aggregate):
        return Route("mixed", dataset=dataset, reason="Тоог тогтмол тооцоогоор, тайлбарыг баримтын хайлтаар хариулна.")
    return Route("sql", dataset=dataset, reason="Тоон хариуг урьдчилан тодорхойлсон тооцоогоор гаргана.")
