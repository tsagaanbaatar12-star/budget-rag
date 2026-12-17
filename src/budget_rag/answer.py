from __future__ import annotations

import logging
import sqlite3
import re
from dataclasses import dataclass, replace

from .audit_contracts import answer as audit_contract_answer
from .charts import Chart
from .config import GLOSSARY_PATH, Settings
from .coverage_requests import statistics_limits
from .culture_statistics import impact_context
from .embeddings import create_embedder
from .generation import LOCAL_AUDIT, OTHER_GOVERNOR, evidence_prompt, generate
from .glossary import (
    cached_glossary, entry_layers, find_terms, format_related, is_definition_question, standalone_definition,
)
from . import question_types
from .policy_analysis import find_answer as find_policy_answer
from .interpretation import asks_figure, interpret, keeps_subject, unclear_reason
from .recipients import loose_key, named_payment
from .retrieval import (WORDS_ONLY_NOTE, RetrievedChunk, embed_question, is_query_modifier, names_governor,
                        only_other_governors, other_governors, rank)
from .multipart import Part, grouped_parts, resolve_part
from .pdf_text import unwrap
from .payment_requests import latin_names
from .planner import execution_candidate, plan_question, plan_route
from .routing import Route, is_org_budget_breakdown, route_question
from .sql_answers import SqlResult, answer_sql, check_quoted_budget, execute_plan
from .sql_audit import programme_answer
from .sql_budget import version_difference
from .sql_common import PaymentRanking, organizations_asked
from .sql_transactions import payment_rank_dimension
from .transliteration import index_vocabulary, needs_conversion, understand
from .verification import RowClaim

LOGGER = logging.getLogger(__name__)

NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"
# Unknown words can signal a missing subject, but often just express how the user wants the answer.
_VERB_ENDING = re.compile(r"(?:даг|дэг|дог|дөг|сан|сэн|сон|сөн|ах|эх|ох|өх|на|нэ|но|нө|ж|ч|аад|ээд|оод|өөд|вал|вэл|гүй)$")


def unknown_words(question: str, vocabulary) -> list[str]:
    words = re.findall(r"[А-Яа-яЁёӨөҮү]+", question)
    return [w for w in words if len(w) >= 5 and not is_query_modifier(w.casefold())
            and not _VERB_ENDING.search(w.casefold()) and not vocabulary.knows(w)]


def _missing_subject(question: str, unknown: list[str], chunks: list[RetrievedChunk]) -> bool:
    """An absent project name (e.g. 'метроны төсөл') cannot be supported by unrelated project hits."""
    for word in unknown:
        if re.search(rf"\b{re.escape(word)}\s+(?:төсөл|төсл|барилг|байгууламж|музей|театр)", question, re.I):
            stem = word[:5].casefold()
            if not any(stem in chunk.body.casefold() for chunk in chunks):
                return True
    return False


CHECK_SOURCES = "Та доорх эх сурвалжаас нягтална уу."  # ends every explanation the model wrote (owner, 2026-12-10)
# When the model's text is not shown and the excerpt is: the check refused it, or the service did not answer.
# The evaluation counts both (evaluation.EXCERPT_SHOWN).
UNCHECKED = "Хиймэл оюуны бичсэн тайлбарыг эх баримттай тулгаж чадсангүй."
LLM_FAILED = "Хиймэл оюуны үйлчилгээ түр ажилласангүй"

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
    location = (metadata.get("page_or_section") or "байршил тэмдэглэгдээгүй").replace("; ", ", ")  # "sheet=sheet1; row=1"
    url = metadata.get("source_url")
    local = metadata.get("local_file_path")
    target = f"[эх сурвалж]({url})" if url else str(local or "линк байхгүй")
    scope = f" ({LOCAL_AUDIT} — яамны төсөвт хамаарахгүй)" if chunk.local else ""
    others = ", ".join(other_governors(metadata))
    if others:
        scope = (f" ({OTHER_GOVERNOR}: {others} — яамны төсөвт хамаарахгүй)" if only_other_governors(metadata)
                 else f" (хэсэг нь {OTHER_GOVERNOR}: {others})")
    return f"[E{number}] {title}{scope} — {location} — {target}"


VISIBLE_SOURCES = 3  # sources shown under the short answer; all of them are in the details


@dataclass(frozen=True)
class Answer:
    """One answer in layers (owner, 2026-12-10): `short` is read first, `sources` stay visible under it
    (rule 2), `details` is folded in the web app ("Дэлгэрэнгүй"): exact amounts, breakdowns, caveats,
    the other sources. `note` says how a Latin-letter question was read; `written_by` names the model that
    wrote `short` (shown under the answer, not inside it). `evidence` lists the document chunks found, in
    search order ("GLOSSARY" for a glossary entry); the evaluation (`evaluation.py`) checks them."""

    short: str
    details: str = ""
    sources: tuple[str, ...] = ()
    note: str = ""
    written_by: str = ""
    evidence: tuple[str, ...] = ()
    reread_by: str = ""  # the model that re-read an unclear question (interpretation.py); "" = not re-read
    # What kind of question it was, for the anonymous counts (question_types.py, usage.py); never its text.
    topic: str = ""
    need: str = ""
    year: int = 0
    partially_answered: bool = False
    charts: tuple[Chart, ...] = ()  # drawn under the answer from the verified result's own figures (charts.py)
    view: str = ""  # "chart" | "table" | "both": the citizen asked to see the figures that way (opened at once)
    # For the web app's layout only (never in `text`): the verified figures of one table answer, and the answers
    # of a message with several requests, each with its own sources and charts.
    claims: tuple[RowClaim, ...] = ()
    parts: tuple[Answer, ...] = ()
    payment_ranking: PaymentRanking | None = None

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


def _sql_layers(result: SqlResult, connection: sqlite3.Connection | None = None) -> Answer:
    if result.claims or result.payment_claim:
        from .verification import verify_payments, verify_rows

        if connection is None or verify_rows(connection, result) or verify_payments(connection, result):
            return Answer(f"{NO_INFO}. Мөнгөн дүн, он, хувилбар эсвэл эшлэл эх мөртэй таараагүй тул дүнг харуулахгүй.")
    sources, all_sources = _sources(result.source_lines)
    details = []
    if result.summary:
        details.append("**Бүрэн хариулт (яг дүнгээр)**\n" + result.text)
    if result.caveats:
        details.append("**Тайлбар**\n" + "\n".join(f"- {caveat}" for caveat in result.caveats))
    if all_sources:
        details.append(all_sources)
    # a chart only beside a real figure: never under an answer that says the information is missing
    chart = result.chart if result.chart and NO_INFO not in (result.summary or result.text)[:120] else None
    return Answer(result.summary or result.text, "\n\n".join(details), sources, charts=(chart,) if chart else (),
                  claims=result.claims, payment_ranking=result.payment_ranking)


def _join(*answers: Answer) -> Answer:
    """Several answers in one (a definition and a figure; a figure and its explanation)."""
    return Answer("\n\n---\n\n".join(a.short for a in answers),
                  "\n\n".join(a.details for a in answers if a.details),
                  tuple(line for a in answers for line in a.sources),
                  written_by=next((a.written_by for a in answers if a.written_by), ""),
                  evidence=tuple(chunk for a in answers for chunk in a.evidence),
                  charts=tuple(chart for a in answers for chart in a.charts))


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
    if chunk.local:
        fields.append(f"Хамрах хүрээ: {LOCAL_AUDIT}, яамны төсөвт хамаарахгүй")
    others = ", ".join(other_governors(metadata))
    if others and only_other_governors(metadata):
        fields.append(f"Хамрах хүрээ: {OTHER_GOVERNOR} ({others}), Соёл, спорт, аялал жуулчлал, залуучуудын яамны "
                      "төсөвт хамаарахгүй")
    elif others:
        fields.append(f"Хамрах хүрээ: яамны болон {OTHER_GOVERNOR} ({others}) холилдсон. ТЕЗ бүрийн төсөл түүний "
                      "их үсгээр бичсэн гарчгийн доор, эхний гарчгаас өмнөх мөрүүд өмнөх ТЕЗ-ийнх")
    return "\n".join(fields) + "\nЭх текст:\n" + _without_made_up_example(chunk)


def _without_made_up_example(chunk: RetrievedChunk) -> str:
    """A glossary entry without its "Жишээ (хийсвэр)": the model wrote the made-up example as a real project
    ("соёлын өвийг дижитал хэлбэрт оруулах төсөл …", evaluation E06 with Gemini). The reader still sees it,
    labelled, in the excerpts."""
    if not chunk.chunk_id.startswith("GLOSSARY"):
        return unwrap(chunk.body)
    return re.split(r"\s*Жишээ\s*\(хийсвэр\)", chunk.body)[0]


def _rag_layers(
    question: str, chunks: list[RetrievedChunk], settings: Settings, verbose: bool, *, analysis: bool = False,
) -> Answer:
    """The model's explanation (or the first excerpt) first; the other excerpts in the details."""
    if not chunks:
        return Answer(NO_INFO)
    # Only other governors' projects were found (H16): said first, whatever the model writes.
    foreign = (f"Олдсон баримтууд бүгд {OTHER_GOVERNOR} бөгөөд Соёл, спорт, аялал жуулчлал, залуучуудын яамны "
               "төсөвт хамаарахгүй.\n\n" if all(only_other_governors(chunk.metadata) for chunk in chunks)
               and not any(names_governor(question, name) for chunk in chunks for name in chunk.metadata["governors"])
               else "")
    numbered = [(chunk.chunk_id, _evidence_text(chunk)[:3000]) for chunk in chunks]
    excerpts = [f"[E{i}] {unwrap(chunk.body)[:850].strip()}" for i, chunk in enumerate(chunks, 1)]
    details, written_by = [], ""
    if settings.llm_provider == "none":
        short = (foreign + "Тохирох баримтын хэсгүүд олдлоо. Хиймэл оюун холбогдоогүй тул эх текстийг нь харуулав.\n\n"
                 + excerpts[0])
        details = excerpts[1:]
    else:
        try:
            prompt = evidence_prompt(question, numbered, analysis=analysis)
            written = generate(settings, prompt).strip()
            if written.startswith(NO_INFO):  # the excerpts do not answer it: no sources to check (X01)
                found = "**Хайлтаар олдсон хамгийн ойр хэсгүүд** (асуултад хариулаагүй)\n\n" + "\n\n".join(excerpts)
                laws = [i for i, chunk in enumerate(chunks, 1) if chunk.chunk_id.startswith("LEGAL-")]
                if analysis and laws:
                    # A policy question: the model sometimes refuses what it answered in part a minute earlier
                    # (owner's test questions, 2026-12-14). The provisions found are named, not explained.
                    return Answer(NO_INFO + ". Асуултад шууд хариулаагүй ч дараах хуулийн заалтууд холбогдоно.",
                                  found, tuple(_source_label(chunks[i - 1], i) for i in laws),
                                  written_by=settings.llm_model, evidence=tuple(chunk.chunk_id for chunk in chunks))
                return Answer(NO_INFO + ".", found, written_by=settings.llm_model,
                              evidence=tuple(chunk.chunk_id for chunk in chunks))
            from .verification import verify_rag

            if verify_rag(written, [text for _, text in numbered]):
                short = foreign + written + "\n\n" + CHECK_SOURCES
                details, written_by = excerpts, settings.llm_model
            else:
                short = (foreign + UNCHECKED + " Иймд баримтын "
                         f"холбогдох хэсгийг үгийг нь өөрчлөхгүйгээр харуулав.\n\n{excerpts[0]}")
                details = excerpts[1:]
        except RuntimeError as exc:
            # The reason (HTTP 429, a missing key …) is for the developer: the server log and `ask --verbose`.
            LOGGER.warning("Хиймэл оюуны үйлчилгээ ажилласангүй: %s", exc)
            reason = f" ({exc})" if verbose else ""
            short = (f"{LLM_FAILED}{reason}. Хариуг таамаглахгүйгээр олдсон эх текстийг "
                     f"харуулав.\n\n{excerpts[0]}")
            details = excerpts[1:]
    details = ["**Баримтын эх текст**\n\n" + "\n\n".join(details)] if details else []
    if verbose:
        details.append("Хайлтын оноо:\n" + "\n".join(
            f"- [E{i}] score={chunk.score:.3f}; chunk_id={chunk.chunk_id}" for i, chunk in enumerate(chunks, 1)))
    sources = tuple(_source_label(chunk, i) for i, chunk in enumerate(chunks, 1))
    return Answer(short, "\n\n".join(details), sources, written_by=written_by,
                  evidence=tuple(chunk.chunk_id for chunk in chunks))


def _glossary_layers(terms) -> Answer:
    short, details, sources = entry_layers(terms)
    return Answer(short, details, sources, evidence=("GLOSSARY",))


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


def budget_confirmation(connection: sqlite3.Connection, question: str) -> tuple[Answer, Route] | None:
    result = check_quoted_budget(connection, question)
    if result is None:
        return None
    route = Route("sql", "execution", "Хэлсэн дүнг батлагдсан төсөвтэй тулгав.")
    return _with_kind(connection, _sql_layers(result, connection), route, question, None), route


def answer_layers(
    connection: sqlite3.Connection,
    settings: Settings,
    question: str,
    *,
    verbose: bool = False,
) -> tuple[Answer, Route]:
    if confirmation := budget_confirmation(connection, question):
        return confirmation
    parts = grouped_parts(question)
    if parts:
        return _answer_parts(connection, settings, parts, verbose)
    layers, route, answered, reading = _read_and_answer(connection, settings, question, verbose)
    return _with_kind(connection, layers, route, answered, reading), route


def _answer_parts(connection: sqlite3.Connection, settings: Settings, parts: list[str | tuple[Answer, Route]],
                  verbose: bool) -> tuple[Answer, Route]:
    """Answer each request from its own data and keep its sources beside the matching detail. A part that the
    conversation has already answered comes as (answer, route)."""
    sections: list[Answer] = []
    short: list[str] = []
    details: list[str] = []
    routes: list[Route] = []
    completed = 0
    previous = ""
    lead = ""
    answered_queries: set[str] = set()
    partial = False
    for text in parts:
        ready = text if isinstance(text, tuple) else None
        part = Part() if ready else resolve_part(connection, text, previous)
        if part.plan is None and part.query and part.query != text:
            if part.query in answered_queries:
                continue
            answered_queries.add(part.query)
        number = len(sections) + 1
        if ready:
            layers, route = ready
        elif part.plan:
            layers, route = _sql_layers(execute_plan(connection, part.plan), connection), plan_route(part.plan)
        elif part.query:
            layers, route, _, _ = _read_and_answer(connection, settings, part.query, verbose)
        else:
            layers = Answer(f"{NO_INFO}. Аль байгууллага, хугацаа эсвэл үзүүлэлтийг хэлж байгаагаа тодруулна уу.")
            route = Route("unsupported_sql", reason="Асуултын энэ хэсэгт тодруулах нөхцөл байна.")
        routes.append(route)
        if part.query:
            previous = part.query
            if not lead:
                lead = part.query

        def scoped_citations(value: str) -> str:
            return re.sub(r"\[E(\d+)\]", lambda match: f"[{number}-E{match[1]}]", value)

        sources = tuple(scoped_citations(line) for line in layers.sources)
        sections.append(replace(layers, sources=sources))
        title = f"**{number}-р хэсэг**"
        body = scoped_citations(layers.short)
        marker = "Тохирох баримтын хэсгүүд олдлоо"
        excerpts_only = body.startswith(marker)
        if excerpts_only:
            body = "Холбогдох баримтын хэсгийг «Дэлгэрэнгүй»-д харуулав."
        partial = partial or layers.partially_answered
        completed += layers.partially_answered or (bool(body.strip()) and "одоогийн санд алга" not in body
                                                   and not excerpts_only and not (ready and route.kind == "unsupported_sql"))
        short.append("\n\n".join(filter(None, (title, layers.note, body))))
        extra = scoped_citations(layers.details)
        if excerpts_only:
            extra = "\n\n".join(filter(None, (scoped_citations(layers.short), extra)))
        if extra or sources:
            detail_sources = "\n".join(f"- {source}" for source in sources)
            details.append("\n\n".join(filter(None, (title, detail_sources, extra))))
    route = routes[0]
    if any((item.kind, item.dataset) != (route.kind, route.dataset) for item in routes[1:]):
        route = Route("mixed", reason="Хүсэлт тус бүрийг тохирох эх сурвалжаас хариулав.")
    sources, extra_sources = _sources(tuple(dict.fromkeys(
        source for section in sections for source in section.sources
    )))
    if extra_sources:
        details.append(extra_sources)
    charts = [tuple(chart.with_title(f"{n}-р хэсэг · {chart.title}") if len(sections) > 1 else chart
                    for chart in section.charts) for n, section in enumerate(sections, 1)]
    answer = Answer("\n\n---\n\n".join(short), "\n\n".join(details), sources,
                    written_by=next((x.written_by for x in sections if x.written_by), ""),
                    evidence=tuple(dict.fromkeys(chunk for x in sections for chunk in x.evidence)),
                    reread_by=next((x.reread_by for x in sections if x.reread_by), ""),
                    partially_answered=0 < completed < len(sections) or partial,
                    charts=tuple(chart for of_part in charts for chart in of_part),
                    parts=tuple(Answer(text, sources=section.sources, charts=of_part)
                                for text, section, of_part in zip(short, sections, charts)))
    return _with_kind(connection, answer, route, lead, None), route


def _with_kind(connection: sqlite3.Connection, layers: Answer, route: Route, answered: str, reading) -> Answer:
    """Label the answer with its kind for the counts: the template used, and a calculation no template
    makes (Gemini's `need` when it was asked anyway, else a keyword guess; "other" when unanswered)."""
    need = (reading.need if reading else "") or question_types.guess_need(answered, question_types.known_years(connection))
    unanswered = ("одоогийн санд алга" in layers.short or route.kind == "unsupported_sql"
                  or (route.kind == "rag" and asks_figure(answered)))
    if not need and unanswered:
        need = "other"
    topic = question_types.topic(connection, route, answered)
    if topic in {"calculation", "project_metrics"} and not unanswered:
        need = ""
    if topic == "budget_execution" and need == "plan_vs_actual":
        need = ""  # the template answers it (2026-12-11); the need stays for questions it cannot answer
    return replace(layers, topic=topic, need=need, year=question_types.first_year(answered))


def _read_and_answer(connection: sqlite3.Connection, settings: Settings, question: str, verbose: bool):
    """-> (answer, route, the question actually answered, Gemini's reading or None)."""
    # A question typed in Latin letters is converted to Cyrillic first; the user sees how it was read.
    original = question
    vocabulary = index_vocabulary(connection)
    understood = None
    if needs_conversion(question, vocabulary):
        names = latin_names(connection, question) if connection is not None else ()
        understood = understand(question, settings, vocabulary, names)
        question = understood.question
    if definition := _standalone_glossary(question):
        layers, route = definition
        return replace(layers, note=understood.note if understood else ""), route, question, None
    # Contractors named in the internal audits (audit_contracts.json): a fixed list, not the model's reading of
    # an excerpt; document search found the festival's inspection for an additional-work question (2026-12-17).
    if contracts := audit_contract_answer(question):
        result, chunks = contracts
        route = Route("sql", "audit_contracts", "Дотоод аудитын тайланд нэрлэсэн гэрээ, гүйцэтгэгчийг харуулна.")
        layers = replace(_sql_layers(result), evidence=chunks, note=understood.note if understood else "")
        return layers, route, question, None
    route = route_question(question)
    if route.dataset == "transactions" and payment_rank_dimension(question):
        layers = _sql_layers(answer_sql(connection, "transactions", question), connection)
        partial = bool(layers.payment_ranking and NO_INFO in layers.short)
        return replace(layers, note=understood.note if understood else "", partially_answered=partial), route, question, None
    if route.dataset not in {"impact", "coverage", "funded_organizations", "received_funding", "sector_share"} and statistics_limits(question):
        route = Route("sql", "coverage", reason="Статистикийн давтамж, хамрах хүрээг шалгав.")
        return _sql_layers(answer_sql(connection, "coverage", question), connection), route, question, None
    # Every template Gemini can pick names one organization, so a question naming two is never re-read.
    breakdown = route.dataset == "spending_kind" and is_org_budget_breakdown(question)
    rereadable = not breakdown and (settings.llm_provider != "gemini"
                                   or len(organizations_asked(connection, question)) < 2)
    plan = plan_question(connection, question, route)
    if plan is not None:
        layers = _sql_layers(execute_plan(connection, plan), connection)
        if understood:
            layers = replace(layers, note=understood.note)
        return layers, plan_route(plan), question, None
    # An unclear question is re-read by Gemini into one of the fixed templates (never a number, never SQL).
    # LLM_REREAD=always: every question is read; a clear one changes only when the reading picks another template.
    # Unknown words count only for document search: a table question often names a company the index never saw.
    unknown = unknown_words(question, vocabulary) if route.kind == "rag" else []
    reason = unclear_reason(question, route, unknown, bool(understood and understood.unsure))
    candidate = None
    if settings.llm_provider == "gemini" and settings.reread != "off" and route.allow_reread and rereadable:
        candidate = execution_candidate(connection, question, route)
    asked = settings.reread == "always" or (settings.reread == "unclear" and bool(reason or candidate))
    reading = _checked_reading(settings, original, question) if asked and route.allow_reread and rereadable else None
    if reading and reading.organization_execution and candidate:
        year, name = reading.organization_execution
        if year == candidate.year and loose_key(name) == loose_key(candidate.org_name):
            result = _sql_layers(execute_plan(connection, candidate), connection)
            if not result.short.startswith(NO_INFO):
                note = f"Таны асуултыг ингэж ойлголоо. {candidate.org_name}, {candidate.year} оны төсвийн гүйцэтгэл."
                return replace(result, note=note, reread_by=settings.llm_model), plan_route(candidate), question, reading
    # A table answer is replaced only by another template; a document search or a missing template by any reading.
    replaces = route.kind in {"rag", "unsupported_sql"} and bool(reason)
    if reading and reading.canonical and reading.canonical != question and (replaces or _elsewhere(reading, question, route)):
        layers, route = _layers(connection, settings, reading.canonical, verbose)
        return (replace(layers, note=_reread_note(settings, reading.canonical), reread_by=settings.llm_model), route,
                reading.canonical, reading)
    layers, route = _layers(connection, settings, question, verbose)
    # A table that found nothing may have been the wrong one: re-read once, and use the reading only if it finds data.
    if (route.allow_reread and rereadable and reading is None and route.kind in {"sql", "mixed"} and "одоогийн санд алга" in layers.short
            and settings.llm_provider == "gemini" and settings.reread != "off"):
        reading = _checked_reading(settings, original, question)
        if reading and reading.canonical and reading.canonical != question:
            other, other_route = _layers(connection, settings, reading.canonical, verbose)
            if "одоогийн санд алга" not in other.short:
                return (replace(other, note=_reread_note(settings, reading.canonical), reread_by=settings.llm_model),
                        other_route, reading.canonical, reading)
    if understood:
        layers = replace(layers, note=understood.note)
    return layers, route, question, reading


def _checked_reading(settings: Settings, original: str, question: str):
    """Gemini's reading of the question as typed; one that lost the question's subject is not used (its `need`
    still counts). `question` is the Cyrillic form, so a Latin "tsalind" is checked too."""
    reading = interpret(settings, original, cached_glossary(GLOSSARY_PATH))
    if reading and reading.intent == "payments_total" and named_payment(question):
        return replace(reading, canonical="")
    if reading and reading.canonical and not keeps_subject(question, reading.canonical):
        return replace(reading, canonical="")
    return reading


def _elsewhere(reading, question: str, route: Route) -> bool:
    """The reading sends a clear question to another template than the router did."""
    if reading.intent == "definition":
        return not is_definition_question(question)
    other = route_question(reading.canonical)
    return (other.kind, other.dataset) != (route.kind, route.dataset)


def _reread_note(settings: Settings, canonical: str) -> str:
    # No model name: citizens do not need it (owner, 2026-12-11); `Answer.reread_by` keeps it for the counts.
    return f"Таны асуултыг ингэж ойлголоо: «{canonical}». Буруу ойлгосон бол өөрөөр асууна уу."


def _standalone_glossary(question: str) -> tuple[Answer, Route] | None:
    terms = standalone_definition(question, cached_glossary(GLOSSARY_PATH))
    if terms:
        return _glossary_layers(terms), Route("glossary", reason="Нэр томьёоны толиос шууд хариулав.")
    return None


def _layers(connection: sqlite3.Connection, settings: Settings, question: str, verbose: bool) -> tuple[Answer, Route]:
    """The answer to a Cyrillic question: glossary, tables and/or documents."""
    if definition := _standalone_glossary(question):
        return definition
    route = route_question(question)
    if route.dataset in {"calculation", "project_metrics", "culture_statistics", "local_center", "place_projects",
                         "project_acceptance"}:
        return _sql_layers(answer_sql(connection, route.dataset, question), connection), route
    if route.dataset == "policy_analysis":
        return _answer_with_data(connection, settings, question, route, verbose)
    if route.dataset == "budget_balance":
        terms = find_terms("тэнцвэржүүлсэн нийт тэнцэл", cached_glossary(GLOSSARY_PATH))
        explanation = _glossary_layers(terms)
        short = "\n\n".join(filter(None, (NO_INFO + ".", explanation.short)))
        return Answer(short, sources=explanation.sources), route
    terms = find_terms(question, cached_glossary(GLOSSARY_PATH))
    definition = is_definition_question(question)
    # "X гэж юу вэ?" about a glossary term -> answer from the glossary, exactly.
    if terms and definition and route.kind == "rag":
        layers, route = _glossary_layers(terms), Route("glossary", reason="Нэр томьёоны толиос шууд хариулав.")
        example = version_difference(connection, question)
        if example:  # "… анх баталсан төсвөөс юугаараа ялгаатай вэ?": the ministry's two figures after the definition
            layers = _join(layers, _sql_layers(example, connection))
    else:
        layers, route = _answer_with_data(connection, settings, question, route, verbose,
                                          defined=bool(terms and definition))
        if terms and definition:  # a definition plus a number, e.g. "тодотгосон төсөв гэж юу вэ, хэд вэ?"
            layers = _join(_glossary_layers(terms), layers)
        elif terms and route.kind in {"rag", "mixed"}:  # e.g. "Яагаад тодотгол хийдэг вэ?"
            related = format_related(terms)
            layers = replace(layers, details="\n\n".join(p for p in (layers.details, related) if p))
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
        if route.dataset == "impact":
            context = impact_context(connection, question)
            if context.summary:
                return Answer(NO_INFO + "\n\n" + context.summary, context.text, context.source_lines), route
            details = ("Өөрчлөлтийг хэмжихэд ашиглалтад орохын өмнөх ба дараах ижил хугацааны "
                       "үйлчлүүлэгчдийн тоо, үйлчлэх хүн ам, үйлчилгээний давтамж зэрэг мэдээлэл шаардлагатай.")
            if context.source_lines:
                details = context.text + "\n\n**Статистикийн эх сурвалж**\n" + "\n".join(
                    f"- {source}" for source in context.source_lines)
            return Answer(NO_INFO, details), route
        if route.dataset == "programme":
            if audited := programme_answer(connection, question):
                return _sql_layers(audited, connection), route
            return Answer(f"{NO_INFO}. Санд хөтөлбөр, арга хэмжээгээр задалсан зардал байхгүй. Шилэн дансны төлбөр "
                          "хүлээн авагчаар, төсвийн гүйцэтгэлийн тайлан эдийн засгийн ангиллаар (цалин, халаалт, үйлчилгээ "
                          "гэх мэт) л бий, мөнгө аль хөтөлбөрт зориулагдсаныг заадаггүй."), route
        if route.dataset == "event":
            return Answer(f"{NO_INFO}. Арга хэмжээ, наадам тус бүрийн батлагдсан төсөв санд байхгүй тул гүйцэтгэлийн "
                          "хувийг бодох боломжгүй. Төсвийн гүйцэтгэлийн тайлан байгууллага, эдийн засгийн ангиллаар, "
                          "Шилэн дансны төлбөр хүлээн авагчаар л бий. Төлбөрийн утгад наадам дурдсан ч тухайн арга "
                          "хэмжээний төлөвлөгөөтэй холбоогүй."), route
        return Answer(f"{NO_INFO}. Энэ нийлбэр/эрэмбийг бодоход шаардлагатай бүтэцтэй хүснэгт санд алга."), route
    if route.dataset and route.kind in {"sql", "mixed"}:
        sql_result = answer_sql(connection, route.dataset, question)
        if route.kind == "sql":
            layers = _sql_layers(sql_result, connection)
            if route.dataset == "sector_share" and sql_result.summary:
                layers = replace(layers, partially_answered=True)
            return layers, route

    if route.analysis:
        policy = find_policy_answer(connection, question)
        if policy:
            answer, evidence = policy
            text = answer.finding
            if answer.advice:
                text += "\n\n**Санал**\n\n" + answer.advice
            sources = tuple(_source_label(chunk, i) for i, chunk in enumerate(evidence, 1))
            excerpts = "\n\n".join(f"[E{i}] {unwrap(chunk.body)}" for i, chunk in enumerate(evidence, 1))
            prepared = Answer(text, excerpts, sources, evidence=tuple(chunk.chunk_id for chunk in evidence))
            if sql_result is None:
                return prepared, route
            # a table answer keeps its table (investment_by_place); the prepared text explains it
            return _join(_sql_layers(sql_result, connection), replace(prepared, short="**Баримтын тайлбар**\n\n" + text)), route
        if route.dataset == "policy_analysis":
            return Answer(NO_INFO), route

    try:
        embedder = create_embedder(settings)
        model_id, query_vector = embedder.model_id, embed_question(embedder, question)
    except RuntimeError:  # no Gemini key, or the local model cannot load: search by words alone
        model_id, query_vector = settings.embedding_model, None
    year_match = re.search(r"\b(20\d{2})\b", question)
    status_filter = None
    for words, code in STATUS_CODES.items():
        if words in question.casefold():
            status_filter = code
            break
    chunks = rank(  # query_vector None: the embedding service failed, words only
        connection,
        model_id,
        question,
        query_vector,
        top_k=settings.top_k,
        fiscal_year=year_match.group(1) if year_match else None,
        budget_status=status_filter,
        analysis=route.analysis,
    )
    if route.kind == "rag":
        unknown = unknown_words(question, index_vocabulary(connection))
        if _missing_subject(question, unknown, chunks):
            return Answer(NO_INFO), route
    rag = _rag_layers(question, chunks, settings, verbose, analysis=route.analysis)
    if query_vector is None and chunks and not rag.short.startswith(NO_INFO):
        rag = replace(rag, short=f"{rag.short}\n\n{WORDS_ONLY_NOTE}")
    if sql_result is None:
        return rag, route
    if "одоогийн санд алга" in sql_result.text and rag.evidence:
        # "2025 оны тохирох төсвийн мөр одоогийн санд алга" first, the documents' answer second, read as
        # "no answer" (evaluation E05): the documents answer, the tables' gap is a note in the details.
        note = "**Хүснэгтээс:** " + sql_result.text
        return replace(rag, details="\n\n".join(p for p in (rag.details, note) if p)), route
    figure = _sql_layers(sql_result, connection)
    if rag.short.startswith(NO_INFO):  # the documents add nothing to a table's answer (owner's test question 3)
        return figure, route
    if defined:
        details = "\n\n".join(p for p in (figure.details, "**Баримтын тайлбар**\n\n" + rag.short, rag.details) if p)
        return Answer(figure.short, details, figure.sources + rag.sources, evidence=rag.evidence,
                      charts=figure.charts), route
    explained = replace(rag, short="**Баримтын тайлбар**\n\n" + rag.short)
    return _join(figure, explained), route
