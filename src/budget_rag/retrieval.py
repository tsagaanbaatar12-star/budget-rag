from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass

import numpy as np

from .embeddings import Embedder

LOGGER = logging.getLogger(__name__)
WORDS_ONLY_NOTE = "(Утгаар хайх үйлчилгээ түр ажиллахгүй байсан тул баримтыг зөвхөн үгээр хайлаа. Үр дүн дутуу байж болно.)"

_WORD = re.compile(r"[0-9A-Za-zА-Яа-яЁёӨөҮү_]+", re.UNICODE)

# Internal audits of aimag-governed organizations (Dornod, Sukhbaatar): kept in the index, but outside the
# ministry's budget (CLAUDE.md, Scope). They are 8 of the 13 audits and filled the top 5 for questions about
# the ministry (evaluation E05, X01). Found by their cover page ("Хамрагдсан байгууллага: Дорнод аймгийн …"),
# so a new local audit is caught too; a question that names an aimag or a local body gets them as before.
_LOCAL_AUDIT = re.compile(r"хамрагдсан\s+байгууллага\s*:?\s*[^\n]{0,40}аймгийн", re.IGNORECASE)
_ASKS_LOCAL = re.compile(r"аймаг|аймг|орон\s+нутг|сумын|дүүрг|дорнод|сүхбаатар", re.IGNORECASE)
LOCAL_PENALTY = 0.05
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


def expand_query(question: str) -> str:
    extra = [words for pattern, words in EXPANSIONS if pattern.search(question)]
    return " ".join([question, *extra])


def _tokens(text: str) -> set[str]:
    return {token.casefold() for token in _WORD.findall(text) if len(token) > 1}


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
) -> list[RetrievedChunk]:
    """The chunks embedded with `model_id`, best first; `lexical_weight=0` ranks by meaning alone (the embedding
    comparison), `query_vector=None` by words alone (the embedding service failed)."""
    if query_vector is None:
        lexical_weight = 1.0
    query_tokens = _tokens(question)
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
    local_sources = {
        json.loads(row["metadata_json"]).get("source_id") for row in candidates if _LOCAL_AUDIT.search(row["body"])
    } - {None}
    penalty = 0.0 if _ASKS_LOCAL.search(question) else LOCAL_PENALTY
    # Filter by stored model and vector width so incompatible embedding spaces never mix.
    scored: list[RetrievedChunk] = []
    for row in candidates:
        metadata = json.loads(row["metadata_json"])
        period = str(metadata.get("fiscal_period") or "")
        if fiscal_year and period and fiscal_year not in period:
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
        local = metadata.get("source_id") in local_sources
        combined = (1 - lexical_weight) * dense + lexical_weight * min(1.0, lexical) - (penalty if local else 0.0)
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
    found = [item for item in scored[:top_k] if item.score >= min_score]
    return _with_section_neighbour(found, scored[top_k:])


def _section(chunk: RetrievedChunk) -> tuple[str, str] | None:
    source, place = chunk.metadata.get("source_id"), chunk.metadata.get("page_or_section")
    return (str(source), str(place)) if source and place else None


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
