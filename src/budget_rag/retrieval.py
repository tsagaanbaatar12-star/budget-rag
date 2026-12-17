from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, replace

import numpy as np

from .embeddings import Embedder
from .legal_corpus import requested_clause, source_hint

LOGGER = logging.getLogger(__name__)
WORDS_ONLY_NOTE = "(Утгаар хайх үйлчилгээ түр ажиллахгүй байсан тул баримтыг зөвхөн үгээр хайлаа. Үр дүн дутуу байж болно.)"

_WORD = re.compile(r"[0-9A-Za-zА-Яа-яЁёӨөҮү_]+", re.UNICODE)

# Internal audits of aimag-governed organizations (Dornod, Sukhbaatar): kept in the index, but outside the
# ministry's budget (CLAUDE.md, Scope). They are 8 of the 13 audits and filled the top 5 for questions about
# the ministry (evaluation E05, X01). Found by their cover page ("Хамрагдсан байгууллага: Дорнод аймгийн …"),
# so a new local audit is caught too; a question that names an aimag or a local body gets them as before.
_LOCAL_AUDIT = re.compile(r"хамрагдсан\s+байгууллага\s*:?\s*[^\n]{0,40}аймгийн", re.IGNORECASE)
# "орон нутгийн төсөв / хөгжил / бодлого" is a level of government, not a local body (owner's test questions,
# 2026-12-14: two Sukhbaatar audit pages answered a question about linking investment with local development).
_ASKS_LOCAL = re.compile(r"аймаг|аймг|орон\s+нутг(?!\w*\s+(?:төс|хөгж|бодлог))|сумын|дүүрг|дорнод|сүхбаатар",
                         re.IGNORECASE)
LOCAL_PENALTY = 0.05
# Investment-annex parts carry their governors (`ingestion.tag_governors`); other governors' parts are labelled in
# the sources and in the model's excerpts, not ranked lower: a −0.03 / −0.05 penalty left H16's top 5 almost the same
# (its best parts list both governors) and cost search Hit@1 73% → 70% (gemini) / 57% → 51% (e5) (2026-12-14).
# "Аудитын байгууллага яамны 2025 оны санхүүгийн тайланд ямар зөрчил илрүүлсэн бэ?" (owner's test question,
# 2026-12-14): the National Audit Office's report ranked 105th, below aimag audits and the ministry's internal ones.
# Not "төрийн аудит": an aimag's Төрийн аудитын газар audits the aimag's bodies (search question R15).
_ASKS_STATE_AUDIT = re.compile(r"үндэсний\s+аудит|аудитын\s+байгууллага|хараат\s+бус\s+аудит", re.I)
STATE_AUDIT = "Үндэсний аудитын газар"
STATE_AUDIT_BOOST = 0.1
# The whole text of two consolidated audits and of the foreign-aid monitoring report (2026-12-16, about 480 parts)
# pushed the law's provisions down for policy questions. The same step as for a local audit, unless the question is
# about an audit or foreign aid.
FULL_REPORTS = {"national_audit_report", "project_monitoring_report"}
_ASKS_FULL_REPORT = re.compile(r"аудит|зөрч|гадаад|олон\s+улс|зээл|тусламж|хандив|донор", re.IGNORECASE)
OUR_GOVERNOR = "ЗАЛУУЧУУДЫН САЙД"  # "СОЁЛ, СПОРТ, АЯЛАЛ ЖУУЛЧЛАЛ, ЗАЛУУЧУУДЫН САЙД", sometimes on two lines
_TITLE_WORDS = {"монгол", "улсын", "тэргүүн", "сайд", "дарга", "бөгөөд", "газрын", "ерөнхий"}
LEXICAL_WEIGHT = 0.18  # the rest (0.82) is the meaning-based (dense) score

# Citizens' words -> the documents' words, added to the meaning-based (dense) query only. The ministry's own
# reports call its budget the budget of the "төсвийн ерөнхийлөн захирагч" (the minister), and an unspent
# budget "гүйцэтгэл … дутуу зарцуулсан". Without them the National Audit Office's answer to "Яамны 2025 оны
# төсөв яагаад бүрэн зарцуулагдаагүй вэ?" ranked 73rd; with them, 2nd.
EXPANSIONS = (
    (re.compile(r"(?<!сангийн )яам\w*\s+(?:\S+\s+){0,3}төс(?:ө|в)", re.IGNORECASE), "Төсвийн ерөнхийлөн захирагчийн төсөв"),
    (re.compile(r"зарцуулагдаагүй|зарцуулаагүй|дутуу\s+зарцуул|үлдсэн\s+мөнгө", re.IGNORECASE),
     "төсвийн гүйцэтгэл дутуу зарцуулсан"),
)


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    body: str
    metadata: dict
    score: float
    local: bool = False  # an aimag organization's audit: not the ministry's budget


def other_governors(metadata: dict) -> list[str]:
    """The other governors whose projects an annex part lists, as they are written ("Зам, тээврийн сайд")."""
    return [name.lower().capitalize() for name in metadata.get("governors") or [] if OUR_GOVERNOR not in name]


def only_other_governors(metadata: dict) -> bool:
    names = metadata.get("governors") or []
    return bool(names) and not any(OUR_GOVERNOR in name for name in names)


def names_governor(question: str, governor: str) -> bool:
    """The question names that governor: "Зам тээврийн яамны …" for "ЗАМ, ТЭЭВРИЙН САЙД"."""
    words = [word for word in re.findall(r"[а-яөүё]+", governor.lower()) if word not in _TITLE_WORDS][:2]
    return bool(words) and all(word[:5] in question.lower() for word in words)


def expand_query(question: str) -> str:
    extra = [words for pattern, words in EXPANSIONS if pattern.search(question)]
    return " ".join([question, *extra])


# Match counts in prose to digits in a table. Keep the original text for embedding and quotations.
_NUMBER_WORDS = {
    "нэг": "1", "хоёр": "2", "гурав": "3", "гурван": "3", "дөрөв": "4", "дөрвөн": "4",
    "тав": "5", "таван": "5", "зургаа": "6", "зургаан": "6", "долоо": "7", "долоон": "7",
    "найм": "8", "найман": "8", "ес": "9", "есөн": "9", "арав": "10", "арван": "10",
}
_QUERY_MODIFIERS = {"чухал", "оновчтой", "зүйтэй", "хамгийн", "зохистой", "тохиромжтой", "шаардлагатай"}


def is_query_modifier(word: str) -> bool:
    return word in _QUERY_MODIFIERS or word in _NUMBER_WORDS


def _tokens(text: str) -> set[str]:
    words = _WORD.findall(text.casefold())
    return {_NUMBER_WORDS.get(word, word) for word in words if len(word) > 1 or word.isdigit()}


def embed_question(embedder: Embedder, question: str) -> np.ndarray | None:
    """The question's meaning vector, or None when the embedding service fails (Gemini down, out of quota,
    slow): the search then ranks by shared words alone instead of failing the citizen's answer."""
    try:
        return embedder.query(expand_query(question))
    except RuntimeError as error:
        LOGGER.warning("Утгын хайлт ажилласангүй, зөвхөн үгээр хайв: %s", error)
        return None


def retrieve(connection: sqlite3.Connection, embedder: Embedder, question: str, **options) -> list[RetrievedChunk]:
    """The best chunks for a question (options: see `rank`)."""
    return rank(connection, embedder.model_id, question, embed_question(embedder, question), **options)


# For questions about policy, an amount in an investment list is often the closest
# word match. Search for the relevant concept in the passage itself. The second
# expression includes terms used by the glossary and audits for that concept.
_ANALYSIS_TOPICS = (
    (r"ил тод|хариуцлагатай", r"ил тод|шилэн данс:"),
    (r"хүртээмж|хүн амын тоо", r"хүртээмж|хүн ам"),
    (r"ивээн тэтгэ|хувийн хэвш", r"ивээн тэтгэ|хувийн хэвш|өөрийн орлого:"),
    (r"үр аш[ги]", r"үр аш[ги]|хүрэх үр дүн"),
    (r"төсвийн гүйцэтгэл", r"төсвийн гүйцэтгэл"),
    (r"төсөвт өрт", r"төсөвт өрт(?:өг|г)\w*.{0,50}(?:нэмэг|өөрчл|өсс)|анхны гэрээний үнэ"),
    (r"хөрөнгө оруулалтаас гадна|ашиглалтын зард", r"урсгал зардал|ашиглалтын (?:тогтмол )?зардал"),
    (r"юунд зарцуулагддаг", r"эдийн засгийн ангилал|зардлын ангилал"),
    (r"өв соёл|соёлын өв", r"өв соёл|соёлын өв"),
    (r"соёлын төв", r"соёлын төв"),
    (r"музей", r"музей"),
)


def _analysis_terms(question: str) -> list[re.Pattern]:
    """Require both the subject and the requested aspect of a policy question."""
    terms = []
    for wording, evidence in _ANALYSIS_TOPICS:
        if re.search(wording, question, re.I):
            terms.append(re.compile(evidence, re.I))
            break
    if re.search(r"ач\s+холбогдол|ямар\s+ашиг|гол\s+зорилго", question, re.I):
        terms.append(re.compile(r"зорил[гт]|иргэдэд|үйлчилгээ үзүүл|чиг үүрэг|хүртээмж", re.I))
    if re.search(r"аргачлал|шалгуур|оновчтой.+хуваарил|ямар харьцаа", question, re.I):
        terms.append(re.compile(r"аргачлал|шалгуур|хуваарил|харьцаа", re.I))
    return terms


def rank(
    connection: sqlite3.Connection,
    model_id: str,
    question: str,
    query_vector: np.ndarray | None,
    *,
    top_k: int = 5,
    min_score: float = 0.22,
    fiscal_year: str | None = None,
    budget_status: str | None = None,
    lexical_weight: float = LEXICAL_WEIGHT,
    analysis: bool = False,
) -> list[RetrievedChunk]:
    """The chunks embedded with `model_id`, best first; `lexical_weight=0` ranks by meaning alone (the embedding
    comparison), `query_vector=None` by words alone (the embedding service failed)."""
    if query_vector is None:
        lexical_weight = 1.0
    query_tokens = _tokens(question) - _QUERY_MODIFIERS
    terms = _analysis_terms(question) if analysis else []
    candidates = connection.execute(
        "SELECT chunk_id, body, search_text, metadata_json, embedding "
        "FROM evidence_chunks WHERE embedding_model = ?",
        (model_id,),
    ).fetchall()
    if not candidates:
        others = [row[0] for row in connection.execute("SELECT DISTINCT embedding_model FROM evidence_chunks")]
        if others:  # a wrong setting would otherwise answer every document question "санд алга" without a word
            raise RuntimeError(f"Индексийн баримтууд {', '.join(others)} загвараар embed хийгдсэн, тохиргоо нь "
                               f"{model_id}. EMBEDDING_PROVIDER, EMBEDDING_MODEL-ийг индекстэй тааруулна уу.")
    hint = source_hint(question)
    clause = requested_clause(question) if hint else None
    if hint:
        named = [row for row in candidates if row["chunk_id"].startswith(hint + ":")]
        if named:
            candidates = named
            terms = []
    local_sources = {
        json.loads(row["metadata_json"]).get("source_id") for row in candidates if _LOCAL_AUDIT.search(row["body"])
    } - {None}
    penalty = 0.0 if _ASKS_LOCAL.search(question) else LOCAL_PENALTY
    report_penalty = 0.0 if _ASKS_FULL_REPORT.search(question) else LOCAL_PENALTY
    state_audit = bool(_ASKS_STATE_AUDIT.search(question))
    # Filter by stored model and vector width so incompatible embedding spaces never mix.
    scored: list[RetrievedChunk] = []
    for row in candidates:
        metadata = json.loads(row["metadata_json"])
        period = str(metadata.get("fiscal_period") or "")
        locator = str(metadata.get("page_or_section") or "").split(" · ", 1)[0]
        named_clause = clause if metadata.get("source_id") == hint else None
        if named_clause and locator != named_clause and not locator.startswith(named_clause + "."):
            continue
        if fiscal_year and period and fiscal_year not in period:
            span = re.fullmatch(r"(20\d{2})[–-](20\d{2})", period)
            if metadata.get("content_type") != "policy" or not span or not span[1] <= fiscal_year <= span[2]:
                continue
        if terms:
            body = " ".join(row["body"].split("Жишээ (хийсвэр)")[0].split())
            if not all(term.search(body) for term in terms):
                continue
            if metadata.get("source_id") in local_sources and penalty:
                continue
            # A project row lists spending but cannot explain a service's purpose or benefits.
            if row["chunk_id"].startswith("INV-"):
                continue
        status = str(metadata.get("budget_status") or "")
        if budget_status and status and budget_status.casefold() not in status.casefold():
            continue
        dense = 0.0
        if query_vector is not None:
            vector = np.frombuffer(row["embedding"], dtype=np.float32)
            if vector.size != query_vector.size:
                continue
            dense = float(np.dot(query_vector, vector))
        doc_tokens = _tokens(row["search_text"])
        lexical = len(query_tokens & doc_tokens) / max(1, len(query_tokens))
        if terms and query_vector is None:
            # Count an explicit subject phrase as two matched keywords, even when phrased differently.
            lexical = (len(query_tokens & doc_tokens) + 2) / (len(query_tokens) + 2)
        local = metadata.get("source_id") in local_sources
        combined = (1 - lexical_weight) * dense + lexical_weight * min(1.0, lexical) - (penalty if local else 0.0)
        if metadata.get("content_type") in FULL_REPORTS:
            combined -= report_penalty
        if state_audit and STATE_AUDIT in str(metadata.get("publisher") or ""):
            combined += STATE_AUDIT_BOOST
        if named_clause == locator:
            combined += 1.0
        scored.append(
            RetrievedChunk(
                chunk_id=row["chunk_id"],
                body=row["body"],
                metadata=metadata,
                score=combined,
                local=local,
            )
        )
    scored.sort(key=lambda item: item.score, reverse=True)
    found, rest = _distinct(scored, top_k)
    found = [item for item in found if item.score >= min_score]
    pool = found + rest
    found = _with_section_neighbour(found, rest)
    found = _with_table_rows(found, [item for item in pool if item not in found])
    if analysis:  # after the neighbour, which would otherwise push a provision out again
        found = _with_provisions(found, [item for item in pool if item not in found], top_k, min_score)
    return found


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold()


def _distinct(scored: list[RetrievedChunk], top_k: int) -> tuple[list[RetrievedChunk], list[RetrievedChunk]]:
    """The best `top_k` chunks without repeats: a law's provision is stored whole and in its sub-points
    (41.1 and 41.1.1, 41.1.2 …), and a chunk whose text is inside a chosen one adds nothing. Four of the five
    results for an owner's heritage question were 41.1 and its parts (2026-12-14). The longer text stays."""
    found: list[RetrievedChunk] = []
    for index, item in enumerate(scored):
        if len(found) == top_k:
            return found, scored[index:]
        text = _flat(item.body)
        inside = next((i for i, chosen in enumerate(found) if text and (text in _flat(chosen.body)
                       or _flat(chosen.body) in text)), None)
        if inside is None:
            found.append(item)
        elif len(text) > len(_flat(found[inside].body)):  # keep the place (and score) of the better match
            found[inside] = replace(item, score=found[inside].score)
    return found, []


LEGAL_SLOTS = 2  # a policy question gets at least this many law or programme provisions


def _with_provisions(found: list[RetrievedChunk], rest: list[RetrievedChunk], top_k: int,
                     min_score: float) -> list[RetrievedChunk]:
    """A policy question ("…хэрхэн зохицуулах нь зүйтэй вэ?", "…ямар давуу талтай вэ?") is answered from what the
    laws and the government's programmes say; audits' lists of laws and methods outranked them (owner's test
    questions, 2026-12-14). The best provisions not yet found replace the weakest other results."""
    have = sum(item.chunk_id.startswith("LEGAL-") for item in found)
    texts = [_flat(item.body) for item in found]
    extra = [item for item in rest if item.chunk_id.startswith("LEGAL-") and item.score >= min_score
             and not any(_flat(item.body) in text or text in _flat(item.body) for text in texts)]
    extra = extra[: max(0, LEGAL_SLOTS - have)]
    if not extra:
        return found
    others = [item for item in found if not item.chunk_id.startswith("LEGAL-")]
    surplus = max(0, len(found) + len(extra) - top_k)
    dropped = others[len(others) - surplus:] if surplus else []
    chosen = [item for item in found if item not in dropped] + extra
    chosen.sort(key=lambda item: item.score, reverse=True)
    return chosen


def _section(chunk: RetrievedChunk) -> tuple[str, str] | None:
    source, place = chunk.metadata.get("source_id"), chunk.metadata.get("page_or_section")
    return (str(source), str(place)) if source and place else None


# The last lines of a part that a table's rows follow: its heading ("Хүснэгт 5 /мянган төгрөгөөр/") or header
# ("№ Зардлын утга Мөнгөн дүн …").
_TABLE_START = re.compile(r"^(?:Хүснэгт\s*\d+|№\s)")
TABLE_PARTS = 2  # at most this many results make room for a table's rows


def _next_part(chunk_id: str) -> str | None:
    found = re.fullmatch(r"(.+::part)(\d+)", chunk_id)
    return f"{found[1]}{int(found[2]) + 1}" if found else None


def _with_table_rows(found: list[RetrievedChunk], rest: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """A part that ends with a table's heading has the rows in the next part of the page; without them the answer
    named the works but not the companies that did them (owner's question 2026-12-17: Хүснэгт 5 of the
    Nomadic festival's inspection was the next part, outside the first five). That part follows it; the weakest
    results make room."""
    have = {item.chunk_id for item in found}
    by_id = {item.chunk_id: item for item in rest}
    out = list(found)
    added = 0
    for item in found:
        lines = [line.strip() for line in item.body.splitlines() if line.strip()]
        following = by_id.get(_next_part(item.chunk_id) or "")
        if (added == TABLE_PARTS or following is None or following.chunk_id in have
                or not any(_TABLE_START.match(line) for line in lines[-2:])):
            continue
        out.insert(out.index(item) + 1, replace(following, score=item.score))
        have.add(following.chunk_id)
        added += 1
    return out[: len(found)]


def _with_section_neighbour(found: list[RetrievedChunk], rest: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """The best chunk's section continues in another chunk (a page split in parts, a section in two
    excerpts): that part comes second, the weakest result goes. The National Audit Office's two excerpts of
    section 3.5.2 say "the ministry spent 85.9%" and, in the second, why (evaluation E05)."""
    if not found or _section(found[0]) is None:
        return found
    neighbour = next((item for item in rest if _section(item) == _section(found[0])), None)
    if neighbour is None:
        return found
    return [found[0], neighbour, *found[1:]][: len(found)]
