from __future__ import annotations

import sqlite3
import re

from .config import GLOSSARY_PATH, Settings
from .embeddings import create_embedder
from .generation import evidence_prompt, generate
from .glossary import cached_glossary, find_terms, format_entries, format_related, is_definition_question
from .retrieval import RetrievedChunk, retrieve
from .routing import Route, route_question
from .sql_answers import SqlResult, answer_sql
from .transliteration import index_vocabulary, is_latin, understand


NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"

# Words a citizen writes -> the budget_status code used in corpus.jsonl metadata.
# retrieval.py matches the code as a substring, so "budget_ceiling" also matches
# "budget_ceiling_not_appropriation" and "budget_ceiling_rounding_difference".
STATUS_CODES = {
    "анх баталсан": "initially_enacted",
    "тодотгосон": "amended_enacted",
    "төсвийн хязгаар": "budget_ceiling",
}


def _source_label(chunk: RetrievedChunk, number: int) -> str:
    metadata = chunk.metadata
    title = metadata.get("document_title") or metadata.get("source_id") or chunk.chunk_id
    location = metadata.get("page_or_section") or "байршил тэмдэглэгдээгүй"
    url = metadata.get("source_url")
    local = metadata.get("local_file_path")
    target = f"[эх сурвалж]({url})" if url else str(local or "линк байхгүй")
    return f"[E{number}] {title} — {location} — {target}"


def _format_sql(result: SqlResult) -> str:
    parts = [result.text]
    if result.caveats:
        parts.append("Тайлбар: " + " ".join(result.caveats))
    if result.source_lines:
        parts.append("Эх сурвалж:\n" + "\n".join(f"- {line}" for line in result.source_lines))
    return "\n\n".join(parts)


def _evidence_text(chunk: RetrievedChunk) -> str:
    metadata = chunk.metadata
    fields = [
        f"Гарчиг: {metadata.get('document_title') or metadata.get('source_id') or chunk.chunk_id}",
        f"Төсвийн үе: {metadata.get('fiscal_period') or 'тэмдэглээгүй'}",
        f"Төлөв: {metadata.get('budget_status') or 'тэмдэглээгүй'}",
        f"Байршил: {metadata.get('page_or_section') or 'тэмдэглээгүй'}",
    ]
    if metadata.get("extraction_confidence"):
        fields.append(f"Текст олборлолтын итгэлцэл: {metadata['extraction_confidence']}")
    if metadata.get("OCR_required"):
        fields.append("OCR шалгалт шаардлагатай")
    if metadata.get("notes"):
        fields.append(f"Эх тэмдэглэл: {metadata['notes']}")
    return "\n".join(fields) + "\nЭх текст:\n" + chunk.body


def _format_rag(question: str, chunks: list[RetrievedChunk], settings: Settings, verbose: bool) -> str:
    if not chunks:
        return NO_INFO
    numbered = [(chunk.chunk_id, _evidence_text(chunk)[:3000]) for chunk in chunks]
    if settings.llm_provider == "none":
        answer = "Тохирох баримтын хэсгүүд олдлоо. API тохируулаагүй тул эх текстийг нь харууллаа."
        excerpts = [f"[E{i}] {chunk.body[:850].strip()}" for i, chunk in enumerate(chunks, 1)]
        answer += "\n\n" + "\n\n".join(excerpts)
    else:
        try:
            answer = generate(settings, evidence_prompt(question, numbered))
            answer += (f"\n\n(Энэ тайлбарыг {settings.llm_model} хиймэл оюун доорх эх сурвалжаас бичив; "
                       "тоо, нэрийг эх сурвалжтай нь тулгана уу.)")
        except RuntimeError as exc:
            answer = (
                f"LLM үйлчилгээ ажилласангүй ({exc}). Хариуг таамаглахгүйгээр олдсон эх текстийг харуулав.\n\n"
                + "\n\n".join(f"[E{i}] {chunk.body[:850].strip()}" for i, chunk in enumerate(chunks, 1))
            )
        if not any(f"[E{i}]" in answer for i in range(1, len(chunks) + 1)):
            answer += "\n\nЭх сурвалжийн тэмдэглэгээ: " + ", ".join(f"[E{i}]" for i in range(1, len(chunks) + 1))
    sources = "\n".join(_source_label(chunk, i) for i, chunk in enumerate(chunks, 1))
    if verbose:
        scores = "\n".join(f"- [E{i}] score={chunk.score:.3f}; chunk_id={chunk.chunk_id}" for i, chunk in enumerate(chunks, 1))
        sources += "\n\nХайлтын оноо:\n" + scores
    return answer + "\n\nЭх сурвалж:\n" + sources


def answer_question(
    connection: sqlite3.Connection,
    settings: Settings,
    question: str,
    *,
    verbose: bool = False,
) -> tuple[str, Route]:
    # A question typed in Latin letters is converted to Cyrillic first; the user sees how it was read.
    understood = understand(question, settings, index_vocabulary(connection)) if is_latin(question) else None
    if understood:
        question = understood.question
    route = route_question(question)
    terms = find_terms(question, cached_glossary(GLOSSARY_PATH))
    definition = is_definition_question(question)
    # "X гэж юу вэ?" about a glossary term -> answer from the glossary, exactly.
    if terms and definition and route.kind == "rag":
        text, route = format_entries(terms), Route("glossary", reason="Нэр томьёоны толиос шууд хариулав.")
    else:
        text, route = _answer_with_data(connection, settings, question, route, verbose)
        if terms and definition:  # a definition plus a number, e.g. "тодотгосон төсөв гэж юу вэ, хэд вэ?"
            text = "Нэр томьёоны тайлбар:\n\n" + format_entries(terms) + "\n\n---\n\n" + text
        elif terms and route.kind in {"rag", "mixed"}:  # e.g. "Яагаад тодотгол хийдэг вэ?"
            text += "\n\n" + format_related(terms)
    return (f"{understood.note}\n\n{text}" if understood else text), route


def _answer_with_data(
    connection: sqlite3.Connection,
    settings: Settings,
    question: str,
    route: Route,
    verbose: bool,
) -> tuple[str, Route]:
    sql_result: SqlResult | None = None
    if route.kind == "unsupported_sql":
        return f"{NO_INFO}. Энэ нийлбэр/эрэмбийг бодоход шаардлагатай бүтэцтэй хүснэгт санд алга.", route
    if route.dataset and route.kind in {"sql", "mixed"}:
        sql_result = answer_sql(connection, route.dataset, question)
        if route.kind == "sql":
            return _format_sql(sql_result), route

    embedder = create_embedder(settings)
    year_match = re.search(r"\b(20\d{2})\b", question)
    status_filter = None
    for words, code in STATUS_CODES.items():
        if words in question.casefold():
            status_filter = code
            break
    chunks = retrieve(
        connection,
        embedder,
        question,
        top_k=settings.top_k,
        fiscal_year=year_match.group(1) if year_match else None,
        budget_status=status_filter,
    )
    rag_result = _format_rag(question, chunks, settings, verbose)
    if sql_result is None:
        return rag_result, route
    return _format_sql(sql_result) + "\n\nБаримтын тайлбар:\n" + rag_result, route
