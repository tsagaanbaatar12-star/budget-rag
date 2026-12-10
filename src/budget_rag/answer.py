from __future__ import annotations

import sqlite3
import re
from dataclasses import dataclass

from .config import GLOSSARY_PATH, Settings
from .embeddings import create_embedder
from .generation import evidence_prompt, generate
from .glossary import cached_glossary, entry_layers, find_terms, format_related, is_definition_question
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


VISIBLE_SOURCES = 3  # sources shown under the short answer; all of them are in the details


@dataclass(frozen=True)
class Answer:
    """One answer in layers (owner, 2026-12-10): `short` is read first, `sources` stay visible under it
    (rule 2), `details` is folded in the web app ("Дэлгэрэнгүй"): exact amounts, breakdowns, caveats,
    the other sources. `note` says how a Latin-letter question was read."""

    short: str
    details: str = ""
    sources: tuple[str, ...] = ()
    note: str = ""

    @property
    def text(self) -> str:
        """The whole answer as one text (CLI)."""
        parts = [self.note, self.short]
        if self.sources:
            parts.append("Эх сурвалж:\n" + "\n".join(f"- {line}" for line in self.sources))
        if self.details:
            parts.append("Дэлгэрэнгүй:\n\n" + self.details)
        return "\n\n".join(part for part in parts if part)


def _short_source(line: str) -> str:
    """A source line without row numbers ("тайлангийн мөрүүд 1, 2", "(CSV мөрүүд: 227, 228)"): those are
    for the details."""
    line = re.sub(r" \(CSV мөрүүд: [^)]*\)$", "", line)
    return re.sub(r" тайлангийн мөрүүд [\d, ]+\]", " тайлан]", line)


def _sources(lines: tuple[str, ...] | list[str]) -> tuple[tuple[str, ...], str]:
    """(the first sources, shortened; a details block with every source when anything was left out)."""
    shown = tuple(_short_source(line) for line in lines[:VISIBLE_SOURCES])
    if len(lines) <= VISIBLE_SOURCES and shown == tuple(lines[:VISIBLE_SOURCES]):
        return shown, ""
    return shown, "**Бүх эх сурвалж** (мөрийн дугаартай):\n" + "\n".join(f"- {line}" for line in lines)


def _sql_layers(result: SqlResult) -> Answer:
    sources, all_sources = _sources(result.source_lines)
    details = []
    if result.summary:
        details.append("**Бүрэн хариулт (яг дүнгээр)**\n" + result.text)
    if result.caveats:
        details.append("**Тайлбар**\n" + "\n".join(f"- {caveat}" for caveat in result.caveats))
    if all_sources:
        details.append(all_sources)
    return Answer(result.summary or result.text, "\n\n".join(details), sources)


def _join(*answers: Answer) -> Answer:
    """Several answers in one (a definition and a figure; a figure and its explanation)."""
    return Answer("\n\n---\n\n".join(a.short for a in answers),
                  "\n\n".join(a.details for a in answers if a.details),
                  tuple(line for a in answers for line in a.sources))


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


def _rag_layers(question: str, chunks: list[RetrievedChunk], settings: Settings, verbose: bool) -> Answer:
    """The model's explanation (or the first excerpt) first; the other excerpts in the details."""
    if not chunks:
        return Answer(NO_INFO)
    numbered = [(chunk.chunk_id, _evidence_text(chunk)[:3000]) for chunk in chunks]
    excerpts = [f"[E{i}] {chunk.body[:850].strip()}" for i, chunk in enumerate(chunks, 1)]
    details = []
    if settings.llm_provider == "none":
        short = "Тохирох баримтын хэсгүүд олдлоо. Хиймэл оюун холбогдоогүй тул эх текстийг нь харуулав.\n\n" + excerpts[0]
        details = excerpts[1:]
    else:
        try:
            short = generate(settings, evidence_prompt(question, numbered))
            short += (f"\n\n(Энэ тайлбарыг {settings.llm_model} хиймэл оюун доорх эх сурвалжаас бичив; "
                      "тоо, нэрийг эх сурвалжтай нь тулгана уу.)")
            details = excerpts
        except RuntimeError as exc:
            short = (f"Хиймэл оюуны үйлчилгээ ажилласангүй ({exc}). Хариуг таамаглахгүйгээр олдсон эх текстийг "
                     f"харуулав.\n\n{excerpts[0]}")
            details = excerpts[1:]
        if not any(f"[E{i}]" in short for i in range(1, len(chunks) + 1)):
            short += "\n\nЭх сурвалжийн тэмдэглэгээ: " + ", ".join(f"[E{i}]" for i in range(1, len(chunks) + 1))
    details = ["**Баримтын эх текст**\n\n" + "\n\n".join(details)] if details else []
    if verbose:
        details.append("Хайлтын оноо:\n" + "\n".join(
            f"- [E{i}] score={chunk.score:.3f}; chunk_id={chunk.chunk_id}" for i, chunk in enumerate(chunks, 1)))
    sources = tuple(_source_label(chunk, i) for i, chunk in enumerate(chunks, 1))
    return Answer(short, "\n\n".join(details), sources)


def _glossary_layers(terms) -> Answer:
    short, details, sources = entry_layers(terms)
    return Answer(short, details, sources)


def answer_question(
    connection: sqlite3.Connection,
    settings: Settings,
    question: str,
    *,
    verbose: bool = False,
) -> tuple[str, Route]:
    """The whole answer as one text (CLI); the web app uses answer_layers."""
    layers, route = answer_layers(connection, settings, question, verbose=verbose)
    return layers.text, route


def answer_layers(
    connection: sqlite3.Connection,
    settings: Settings,
    question: str,
    *,
    verbose: bool = False,
) -> tuple[Answer, Route]:
    # A question typed in Latin letters is converted to Cyrillic first; the user sees how it was read.
    understood = understand(question, settings, index_vocabulary(connection)) if is_latin(question) else None
    if understood:
        question = understood.question
    route = route_question(question)
    terms = find_terms(question, cached_glossary(GLOSSARY_PATH))
    definition = is_definition_question(question)
    # "X гэж юу вэ?" about a glossary term -> answer from the glossary, exactly.
    if terms and definition and route.kind == "rag":
        layers, route = _glossary_layers(terms), Route("glossary", reason="Нэр томьёоны толиос шууд хариулав.")
    else:
        layers, route = _answer_with_data(connection, settings, question, route, verbose,
                                          defined=bool(terms and definition))
        if terms and definition:  # a definition plus a number, e.g. "тодотгосон төсөв гэж юу вэ, хэд вэ?"
            layers = _join(_glossary_layers(terms), layers)
        elif terms and route.kind in {"rag", "mixed"}:  # e.g. "Яагаад тодотгол хийдэг вэ?"
            related = format_related(terms)
            layers = Answer(layers.short, "\n\n".join(p for p in (layers.details, related) if p), layers.sources)
    if understood:
        layers = Answer(layers.short, layers.details, layers.sources, understood.note)
    return layers, route


def _answer_with_data(
    connection: sqlite3.Connection,
    settings: Settings,
    question: str,
    route: Route,
    verbose: bool,
    *,
    defined: bool = False,
) -> tuple[Answer, Route]:
    """`defined`: the glossary explains the asked term already, so documents found for a figure's
    explanation go to the details only."""
    sql_result: SqlResult | None = None
    if route.kind == "unsupported_sql":
        return Answer(f"{NO_INFO}. Энэ нийлбэр/эрэмбийг бодоход шаардлагатай бүтэцтэй хүснэгт санд алга."), route
    if route.dataset and route.kind in {"sql", "mixed"}:
        sql_result = answer_sql(connection, route.dataset, question)
        if route.kind == "sql":
            return _sql_layers(sql_result), route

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
    rag = _rag_layers(question, chunks, settings, verbose)
    if sql_result is None:
        return rag, route
    figure = _sql_layers(sql_result)
    if defined:
        details = "\n\n".join(p for p in (figure.details, "**Баримтын тайлбар**\n\n" + rag.short, rag.details) if p)
        return Answer(figure.short, details, figure.sources + rag.sources), route
    explained = Answer("**Баримтын тайлбар**\n\n" + rag.short, rag.details, rag.sources)
    return _join(figure, explained), route
