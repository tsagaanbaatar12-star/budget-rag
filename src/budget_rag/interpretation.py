"""Gemini re-reads a question the fixed router may have misread (owner, 2026-12-10: "Yes, build it").

The model never writes SQL and never gives a number (CLAUDE.md rule 1). It only picks one of the fixed
intents below and fills its slots: a year, a law version, a measure, an organization's or recipient's name,
a glossary term. Code checks every field and builds a plain Cyrillic question (`canonical`) that the regex
router sends to the same fixed template as always; the reader sees that reading above the answer.

Asked only for an unclear question (`unclear_reason`): the router found no template although the question
asks for a figure, a word of the question is unknown to the index, a Latin-letter question was converted
with doubt, or a table found nothing although the database holds that year. A reading that is "documents"
or "other" changes nothing.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date

from .config import Settings
from .glossary import GlossaryEntry, find_terms
from .question_types import NEEDS
from .routing import Route, is_individual_salary_question, route_question

# intent -> what it means (shown to the model)
INTENTS = {
    "ministry_budget": "яамны (багцын) нэг жилийн батлагдсан төсөв: нийт, урсгал эсвэл хөрөнгө оруулалтын зардал",
    "ministry_budget_by_year": "яамны төсөв оноор, жил бүр, өссөн/буурсан эсэх",
    "ministry_share": "яамны төсөв улсын төсвийн хэдэн хувь",
    "national_budget": "Монгол Улсын (улсын) нийт төсөв, зарлага; аль салбар, яам, сайдад хамгийн их/бага мөнгө "
                       "хуваарилдаг бол rank",
    "national_revenue": "улсын төсвийн орлого, түүнийг хэн бүрдүүлдэг, татварын төрлүүд",
    "revenue_sources": "яамны (эсвэл улсын) төсөв хаанаас, хэний халааснаас, ямар татвараас бүрддэг",
    "payments_total": "Шилэн дансаар төлсөн нийт мөнгө: яамны бүх байгууллага, эсвэл name-д нэрлэсэн нэг төлөгч байгууллага",
    "payments_to": "name-д нэрлэсэн хүлээн авагчид (компани, холбоо, байгууллага) шилжүүлсэн нийт мөнгө",
    "top_recipients": "Шилэн дансаар хамгийн их мөнгө (төлбөр) хүлээн авсан компани, холбоо, байгууллагууд",
    "funding_ranking": "яамны харьяа байгууллагуудаас төсвөөс хамгийн их/бага санхүүжилт авсан нь (rank); "
                       "төлбөр хүлээн авагч компани, холбоо биш",
    "balance_returns": "ашиглаагүй үлдэгдэл мөнгийг буцаасан (төвлөрүүлсэн) дүн",
    "governor": "яамны төсвийг хуулиар хэн захиран зарцуулдаг, хэн хариуцдаг",
    "budget_execution": "батлагдсан төсөв ба бодит зарцуулалт (гүйцэтгэл): зөрүү, хэдэн хувь, хэмнэсэн эсвэл "
                        "хэтрүүлсэн; name-д нэг байгууллага; гүйцэтгэл хамгийн бага/их байгууллага бол rank",
    "organization_execution": "нэрлэсэн нэг байгууллагын жилийн төсвийн гүйцэтгэл буюу төсвөөс бодитоор "
                              "зарцуулсан дүн эсвэл хувь. year-д асуултад ил бичсэн он, name-д бүтэн нэрийг тэр "
                              "хэвээр нь тавина. Төлбөр, хөтөлбөр, олон он эсвэл олон байгууллага асуувал үүнийг бүү сонго.",
    "salary": "яам эсвэл name-д нэрлэсэн байгууллага ажилчдынхаа цалинд зарцуулсан нийт мөнгө (нэг хүний, албан "
              "тушаалын цалин биш)",
    "spending_kind": "яам эсвэл name-д нэрлэсэн байгууллага мөнгөө юунд, ямар төрлийн зардалд (цалин, халаалт, "
                     "засвар, үйлчилгээ) хамгийн их зарцуулсан (хэнд төлсөн биш)",
    "reporting_gaps": "Шилэн дансанд тайлангаа оруулаагүй, хоцроосон, тайлагналт дутуу байгууллагууд",
    "coverage": "санд (туслахад) ямар он, ямар мэдээлэл байгаа",
    "definition": "нэр томьёоны тайлбар (term-д нэр томьёо)",
    "documents": "аудит, тайлан, шалтгаан, тайлбар зэрэг баримт бичгээс хайх асуулт",
    "other": "дээрхийн аль нь ч биш",
}
TEMPLATE_INTENTS = set(INTENTS) - {"documents", "other"}
VERSIONS = {"анх": "анх баталсан", "тодотгосон": "тодотгосон"}
MEASURES = {"нийт": "", "урсгал": "урсгал зардал", "хөрөнгө оруулалт": "хөрөнгө оруулалтын зардал"}
_NAME = re.compile(r"^[А-Яа-яЁёӨөҮү0-9 .,\"'«»\-]{2,80}$")


@dataclass(frozen=True)
class Reading:
    intent: str
    canonical: str  # the question the router answers instead; "" = keep the original
    need: str = ""  # what a question no template answers asks for (question_types.NEEDS), for the counts only
    organization_execution: tuple[int, str] | None = None  # resolved against the original question and the index


def instructions(today: date) -> str:
    intents = "\n".join(f"- {name}: {meaning}" for name, meaning in INTENTS.items())
    needs = "\n".join(f"- {name}: {meaning}" for name, (_, meaning) in NEEDS.items())
    return f"""Чи асуулт ангилагч. Хэрэглэгчийн асуултыг (кирилл эсвэл латин үсгээр бичсэн монгол хэл) уншаад доорх
зорилгуудын аль нэгийг сонгож, зөвхөн JSON буцаа. Асуултад бүү хариул, тоо бүү зохио, SQL бүү бич.
Өнөөдөр {today.isoformat()}: "энэ жил" = {today.year}, "өнгөрсөн жил" = {today.year - 1}, "ирэх жил" = {today.year + 1}.
"Яам" = Соёл, спорт, аялал жуулчлал, залуучуудын яам (харьяа байгууллагуудын хамт). "Улсын", "Монгол Улсын",
"Монголын" төсөв = улсын төсөв (national_budget).
Зорилгууд:
{intents}
JSON: {{"intent": "<дээрх нэр>", "year": <он эсвэл null>, "version": "анх" | "тодотгосон" | null,
"measure": "нийт" | "урсгал" | "хөрөнгө оруулалт" | null, "name": "<байгууллагын нэр кириллээр>" | null,
"term": "<нэр томьёо>" | null, "rank": "бага" | "их" | null, "need": "<доорх нэр>" | null}}
Асуултад байхгүй утгыг null болго; оныг асуултаас эсвэл "энэ жил" гэх мэт үгээс л ав.
Асуултын гол сэдэв зорилгод яг таарахгүй бол (жишээ нь нэг хүний цалин, метро, нэг төсөл, хүний нэр, өөр яам) "other"
эсвэл "documents" сонго: "Сайдын цалин хэд вэ?" -> other; "Яагаад төсөв дутуу зарцуулагдсан бэ?" -> documents;
"Төсөв хэмнэсэн үү, хэтрүүлсэн үү?" -> budget_execution; "Яам ажилчиддаа хэдэн төгрөгийн цалин өгдөг вэ?" -> salary.
Асуулт дээрх зорилгоор бүрэн хариулагдахгүй тусгай тооцоо хүсвэл (жишээ нь дундаж, сараар, бүх музей нийлээд)
need-ийг доорхоос сонго, эс бөгөөс null:
{needs}"""


def parse_reading(reply: str, glossary: tuple[GlossaryEntry, ...] | list[GlossaryEntry]) -> Reading | None:
    """The model's JSON -> a checked Reading; None when anything is missing or not allowed."""
    text = re.sub(r"^```(?:json)?|```$", "", reply.strip()).strip()
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if (not isinstance(data, dict) or not isinstance(data.get("intent"), str)
            or data["intent"] not in INTENTS):
        return None
    intent = data["intent"]
    need = data["need"] if isinstance(data.get("need"), str) and data["need"] in NEEDS else ""
    if intent not in TEMPLATE_INTENTS:
        return Reading(intent, "", need)
    year = data.get("year")
    if intent == "organization_execution":
        name = data.get("name")
        if (type(year) is not int or not 2000 <= year <= 2099 or not isinstance(name, str)
                or not _NAME.fullmatch(name)
                or any(value is not None for key, value in data.items()
                       if key not in {"intent", "year", "name", "need"})):
            return None
        return Reading(intent, "", need, (year, name))
    if isinstance(year, str) and len(year) == 4 and year.isdecimal():
        year = int(year)
    year = year if isinstance(year, int) and 2000 <= year <= 2100 else None
    version = VERSIONS.get(str(data.get("version") or ""), "")
    measure = MEASURES.get(str(data.get("measure") or ""), "")
    name = str(data.get("name") or "").strip()
    name = name if _NAME.match(name) else ""
    rank = str(data.get("rank") or "")
    rank = rank if rank in {"бага", "их"} else ""
    term = ""
    if intent == "definition":
        found = find_terms(str(data.get("term") or ""), glossary)
        if not found:
            return None
        term = found[0].term
    canonical = _capitalized(_canonical(intent, year, version, measure, name, term, rank))
    return Reading(intent, canonical, need) if canonical else None


def _canonical(intent: str, year: int | None, version: str, measure: str, name: str, term: str, rank: str = "") -> str:
    """A plain question the regex router sends to the intent's fixed template (tests check each one)."""
    of_year = f"{year} оны " if year else ""
    in_year = f"{year} онд " if year else ""
    if intent == "ministry_budget":
        what = measure or "нийт төсөв"
        return " ".join(f"Яамны {of_year}{version + ' ' if version else ''}{what} хэд вэ?".split())
    if intent == "ministry_budget_by_year":
        return f"Яамны {measure or 'төсөв'} жил бүр хэд байсан бэ?"
    if intent == "ministry_share":
        return f"Яамны {of_year}төсөв улсын төсвийн хэдэн хувь вэ?"
    if intent == "national_budget" and rank:
        return f"{in_year}улсын төсвөөс аль салбарт хамгийн {rank} мөнгө хуваарилсан бэ?"
    if intent == "national_budget":
        return f"Монгол Улсын {of_year}нийт төсөв хэд вэ?"
    if intent == "national_revenue":
        return f"Улсын {of_year}төсвийн орлогыг хэн бүрдүүлдэг вэ?"
    if intent == "revenue_sources":
        return f"Яамны {of_year}төсөв хаанаас бүрддэг вэ?"
    if intent == "payments_total":
        if name:
            return f"{in_year}{name} нийт хэдэн төгрөг зарцуулсан бэ?"
        return f"{in_year}яамны салбарын байгууллагууд Шилэн дансаар нийт хэдэн төгрөг төлсөн бэ?"
    if intent == "payments_to":
        return f"{in_year}{name}-д нийт хэдэн төгрөг шилжүүлсэн бэ?" if name else ""
    if intent == "top_recipients":
        return f"{in_year}хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?"
    if intent == "funding_ranking":
        return f"{in_year}хамгийн {rank or 'их'} санхүүжилт авсан байгууллагууд аль вэ?"
    if intent == "balance_returns":
        return f"{in_year}хэдэн төгрөгийн үлдэгдэл төвлөрүүлсэн бэ?"
    if intent == "governor":
        return f"Яамны {of_year}төсвийг хэн захиран зарцуулдаг вэ?"
    if intent == "salary":
        return f"{in_year}{name or 'яам'} ажилчдынхаа цалинд хэдэн төгрөг зарцуулсан бэ?"
    if intent == "budget_execution":
        if rank:
            return f"{in_year}төсвийн гүйцэтгэл хамгийн {rank} хувьтай байгууллага аль вэ?"
        if name:
            return f"{in_year}{name} төсвөө хэдэн хувь гүйцэтгэсэн бэ?"
        return f"Яамны багцын {of_year}төсвийн гүйцэтгэл хэд вэ?"
    if intent == "spending_kind":
        return f"{in_year}{name or 'яам'} юунд хамгийн их мөнгө зарцуулсан бэ?"
    if intent == "reporting_gaps":
        return f"{in_year}Шилэн дансанд тайлангаа оруулаагүй байгууллага байна уу?"
    if intent == "coverage":
        return "Санд ямар онуудын мэдээлэл байгаа вэ?"
    if intent == "definition":
        return f"{term} гэж юу вэ?"
    return ""


def _capitalized(question: str) -> str:
    return question[:1].upper() + question[1:]


# Money or budget words: a document search about them may have missed a table ("Яамны мөнгийг хэн мэдэж байна?")
_MONEY = re.compile(r"мөнг|төсөв|төсв|зардал|санхүү|төгрөг|орлог", re.IGNORECASE)
# A figure is asked: "хэд", "хэдэн", "хэдий", "дүн", "хувь", "төгрөг", "нийт"
_ASKS_FIGURE = re.compile(r"(?<!\w)(?:хэд|хэдэн|хэдий|хэдээр|хэдийг)(?!\w)|дүн|хувь|төгрөг|нийт", re.IGNORECASE)


def asks_figure(question: str) -> bool:
    return bool(_ASKS_FIGURE.search(question))


# Words that name the one thing a question is about. No template but the salary one knows them, so a reading
# without the word answers another question: "Yam … tsalind heden tugrug zartsuuldag we" was read as "Яамны нийт
# төсөв хэд вэ?" and got the whole budget, although the instructions say that a salary is not a budget (2026-12-12).
# "анх" (the first-enacted law): the law in force is not an answer to it without saying so.
# A month ("12-р сард") and a programme ("хөтөлбөрт") too (owner's test questions, 2026-12-14).
_SUBJECTS = re.compile(r"цалин|томилолт|шатахуун|түрээс|цахилгаан|урамшуулал|шагнал|тэтгэмж|(?<!\w)анх|хөтөлбөр"
                       r"|(?<!\d)\d{1,2}\s*-?\s*(?:р|дугаар|дүгээр)\s+сар"
                       # an organization or a place: "Нийслэлийн соёлын газрын төсөв" is not the ministry's (2026-12-14)
                       r"|газ(?=ар|р)|музей|театр|чуулга|цирк|филармони|номын\s+сан|хүрээлэн|нийслэл|айма(?=г)|аймг"
                       r"|дүүр(?=эг|г)|(?<!\w)сум(?=ын|д|\b)", re.IGNORECASE)


def keeps_subject(question: str, canonical: str) -> bool:
    """False when the reading lost a word the question is about, or turned one person's salary into a total."""
    if is_individual_salary_question(question) and not is_individual_salary_question(canonical):
        return False
    def words(text: str) -> set[str]:
        found = {re.sub(r"\s*-?\s*(?:р|дугаар|дүгээр)\s+", "-р ", word.lower()) for word in _SUBJECTS.findall(text)}
        return {"айма" if word == "аймг" else word for word in found}
    return words(question) <= words(canonical)


def unclear_reason(question: str, route: Route, unknown: list[str], latin_unsure: bool) -> str:
    """Why the fixed router may have misread the question; "" when it is clear."""
    if latin_unsure:
        return "латин үсгийн хөрвүүлэлт эргэлзээтэй"
    if route.kind == "unsupported_sql":
        return "тохирох тогтмол тооцоо олдсонгүй"
    if unknown:
        return "санд огт гардаггүй үг: " + ", ".join(unknown)
    if route.kind == "rag" and (_ASKS_FIGURE.search(question) or re.search(r"\b20\d{2}\b", question)):
        return "тоо асуусан ч тогтмол тооцоо олдсонгүй"
    if route.kind == "rag" and _MONEY.search(question):
        return "мөнгө, төсвийн тухай асуултыг баримтаас хайх гэж байна"
    return ""


def interpret(settings: Settings, question: str, glossary, today: date | None = None) -> Reading | None:
    """One Gemini request; None when Gemini is off, fails or answers something unusable."""
    if settings.llm_provider != "gemini":
        return None
    from .generation import LlmError, classify

    try:
        reply = classify(settings, instructions(today or date.today()), question)
    except LlmError as error:  # e.g. the free tier's per-minute limit: the fixed router's reading stays
        logging.getLogger(__name__).warning("Gemini асуултыг дахин уншиж чадсангүй: %s", error)
        return None
    reading = parse_reading(reply, glossary)
    if reading is None:
        logging.getLogger(__name__).warning("Gemini-ийн уншлагыг ашиглах боломжгүй.")
    if reading and reading.canonical and route_question(reading.canonical).kind not in {"sql", "mixed", "rag"}:
        return None
    return reading
