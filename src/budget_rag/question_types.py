"""What kind of question was asked, for the anonymous counts (usage.py): never the question's text.

The owner wants to see which fixed SQL templates citizens need next (2026-12-10). Each question gets:
- `topic`: the template that answered it (the names of interpretation.INTENTS), "documents" for a document
  search, "definition" for the glossary, "none" when no template fits;
- `need`: a calculation no template makes (an average, by month, a group of organizations ...), from the
  fixed list `NEEDS`, also when a template answered something near it ("Яамны дундаж төлбөр" gets the
  total); "other" for an unanswered question that names none (no data, no template, or a figure asked of
  the documents). Gemini names it when it re-read the question anyway (no extra request); otherwise
  `guess_need` looks for keywords;
- `year`: the first year named (0 = none), to see which years people look for.
Nothing here can hold a name, a number other than a year, or any words of the question.
"""
from __future__ import annotations

import re
import sqlite3

from .routing import Route

TOPICS = {
    "calculation": "Асуултад өгсөн тоогоор бодсон",
    "project_metrics": "Төсвийн төслийн хөрөнгө оруулалт",
    "ministry_budget": "Яамны төсөв",
    "ministry_budget_by_year": "Яамны төсөв оноор",
    "ministry_share": "Улсын төсөвт эзлэх хувь",
    "national_budget": "Улсын төсөв",
    "national_revenue": "Улсын төсвийн орлого",
    "revenue_sources": "Төсөв хаанаас бүрддэг",
    "payments_total": "Шилэн дансны нийт төлбөр",
    "payments_to": "Нэг хүлээн авагчид шилжүүлсэн",
    "top_recipients": "Хамгийн их хүлээн авагчид",
    "balance_returns": "Буцаалт, данс хоорондын шилжүүлэг",
    "governor": "Төсвийн захирагч",
    "budget_execution": "Төсвийн гүйцэтгэл",
    "salary": "Цалингийн зардал",
    "coverage": "Санд юу байгаа",
    "definition": "Нэр томьёо",
    "documents": "Баримт бичиг",
    "none": "Тохирох тооцоо алга",
}

# need -> (label for the owner, meaning for Gemini); the order of `_NEED_WORDS` decides a keyword guess
NEEDS = {
    "other_years": ("Санд байхгүй он", "санд байхгүй оны мэдээлэл"),
    "salary_staff": ("Цалин, ажилтан", "цалин, ажилтны тоо, орон тоо"),
    "other_body": ("Өөр яам, орон нутаг", "өөр яам, аймаг, нийслэл, дүүрэг, сумын төсөв"),
    "average": ("Дундаж", "дундаж дүн"),
    "by_month": ("Сар, улирлаар", "сар эсвэл улирлаар задалсан дүн"),
    "compare": ("Харьцуулалт", "байгууллага эсвэл оныг хооронд нь харьцуулах"),
    "plan_vs_actual": ("Төлөвлөгөө ба гүйцэтгэл", "батлагдсан төсөв ба бодит зарцуулалт, гүйцэтгэл, хэмнэлт"),
    "group_total": ("Бүлэг байгууллагын нийлбэр", "бүх музей, театр, спортын байгууллага гэх мэт бүлгийн нийлбэр"),
    "by_category": ("Зардлын төрлөөр", "зардлын төрөл: цахилгаан, түрээс, томилолт, шагнал гэх мэт"),
    "project": ("Төсөл, барилга", "нэг төсөл, барилга, хөрөнгө оруулалтын явц"),
    "other": ("Бусад", "дээрхийн аль нь ч биш"),
}
_ORGS = r"(?:музей|театр|чуулга|холбоо|сургууль|номын\s+сан|спортын\s+газар|байгууллага)"
_NEED_WORDS = {
    "salary_staff": r"цалин|ажилтан|ажилчид|орон\s+тоо",
    "other_body": r"айма?г|нийслэл|дүүрэ?г|\bсум(?:ын|д|аас)?\b|(?:сангийн|боловсрол\w*|эрүүл\s+мэнд\w*|хууль\s+зүй\w*)\s+яам",
    "average": r"дундаж|дунджаар",
    "by_month": r"сар\s+бүр|сараар|улирал|\d{1,2}\s*-?\s*(?:р|дүгээр|дугаар)\s+сар",
    "compare": r"харьцуул|аль\s+нь\s+(?:их|бага|илүү)|ялгаа",
    "plan_vs_actual": r"гүйцэтгэл|зарцуулагдаагүй|хэмнэ|төлөвлөгөө|биелэлт",
    "group_total": rf"бүх\s+{_ORGS}|{_ORGS}(?:нууд|нүүд|ууд|үүд)",
    "by_category": r"цахилгаан|түрээс|томилолт|шатахуун|урамшуулал|шагнал|тэтгэмж|юунд|зардлын\s+төр",
    "project": r"барилг|төсөл|төсл|явц|хэзээ\s+дуус",
}
_YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")


def first_year(question: str) -> int:
    found = _YEAR.search(question)
    return int(found.group(1)) if found else 0


def known_years(connection: sqlite3.Connection) -> set[int]:
    """Every year the database has figures for (budget laws, budget rows, Shilendans payments)."""
    if connection is None:
        return set()
    try:
        rows = connection.execute(
            "SELECT fiscal_year FROM national_budget UNION SELECT fiscal_year FROM budget_facts "
            "UNION SELECT CAST(substr(report_month, 1, 4) AS INTEGER) FROM transactions").fetchall()
    except sqlite3.Error:
        return set()
    return {int(row[0]) for row in rows if row[0]}


def guess_need(question: str, years: set[int]) -> str:
    """The calculation a question asks for that no template makes, by keywords; "" when none."""
    asked = {int(year) for year in _YEAR.findall(question)}
    if years and asked and not asked & years:
        return "other_years"
    for need, words in _NEED_WORDS.items():
        if re.search(words, question, re.IGNORECASE):
            return need
    return ""


def topic(connection: sqlite3.Connection, route: Route, question: str) -> str:
    """The template that answers `question` (the question actually answered, after any re-reading)."""
    if route.kind == "glossary":
        return "definition"
    if route.kind == "rag":
        return "documents"
    if route.kind not in {"sql", "mixed"}:
        return "none"
    from .sql_answers import template_of

    return template_of(connection, route.dataset or "", question)
