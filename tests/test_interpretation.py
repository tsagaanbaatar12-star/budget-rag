"""Gemini re-reads unclear questions (interpretation.py); Gemini is replaced by a stub, never called."""
import json
from dataclasses import replace

import pytest

from budget_rag import generation
from budget_rag.answer import answer_layers
from budget_rag.config import GLOSSARY_PATH, Settings
from budget_rag.generation import LlmError
from budget_rag.glossary import cached_glossary
from budget_rag.interpretation import Reading, parse_reading, unclear_reason
from budget_rag.routing import Route, route_question

from conftest import tx

GLOSSARY = cached_glossary(GLOSSARY_PATH)
GEMINI = Settings(embedding_provider="local", embedding_model="e5", llm_provider="gemini",
                  llm_model="gemini-3.5-flash-lite", gemini_api_key="test-key", openai_api_key=None,
                  top_k=5, timeout_seconds=5)


def reading(**fields) -> Reading | None:
    return parse_reading(json.dumps(fields, ensure_ascii=False), GLOSSARY)


# --- the model's reply -> a checked question ---

@pytest.mark.parametrize(("fields", "dataset"), [
    ({"intent": "ministry_budget", "year": 2025}, "budget"),
    ({"intent": "ministry_budget", "year": 2025, "measure": "хөрөнгө оруулалт"}, "investment"),
    ({"intent": "ministry_budget_by_year"}, "budget"),
    ({"intent": "ministry_share", "year": 2026}, "national"),
    ({"intent": "national_budget", "year": 2026}, "national"),
    ({"intent": "national_budget", "year": 2024, "rank": "их"}, "national"),
    ({"intent": "national_revenue"}, "national"),
    ({"intent": "revenue_sources", "year": 2025}, "revenue_sources"),
    ({"intent": "payments_total", "year": 2025}, "transactions"),
    ({"intent": "payments_total", "year": 2024, "name": "Чингис хаан музей"}, "transactions"),
    ({"intent": "payments_to", "year": 2025, "name": "Шүтээн уул ХХК"}, "transactions"),
    ({"intent": "top_recipients", "year": 2024}, "transactions"),
    ({"intent": "funding_ranking", "year": 2025}, "funded_organizations"),
    ({"intent": "funding_ranking", "year": 2026, "rank": "бага"}, "funded_organizations"),
    ({"intent": "balance_returns", "year": 2024}, "transactions"),
    ({"intent": "governor", "year": 2025}, "governor"),
    ({"intent": "salary", "year": 2025}, "salary"),
    ({"intent": "salary", "name": "Чингис хаан музей"}, "salary"),
    ({"intent": "spending_kind", "year": 2024, "name": "Драмын эрдмийн театр"}, "spending_kind"),
    ({"intent": "spending_kind"}, "spending_kind"),
    ({"intent": "reporting_gaps", "year": 2025}, "reporting_gaps"),
    ({"intent": "coverage"}, "coverage"),
])
def test_every_template_intent_becomes_a_question_the_router_sends_to_its_template(fields, dataset):
    found = reading(**fields)
    assert found and not found.canonical[0].islower()  # starts with a capital or a year
    route = route_question(found.canonical)
    kind = "mixed" if dataset == "reporting_gaps" else "sql"  # the table and the audits' findings on late reports
    assert (route.kind, route.dataset) == (kind, dataset), found.canonical


def test_a_definition_names_a_glossary_term_or_nothing():
    assert reading(intent="definition", term="төсвийн хязгаар").canonical == "Төсвийн хязгаар гэж юу вэ?"
    assert reading(intent="definition", term="метроны төсөл") is None


@pytest.mark.parametrize("reply", [
    "not json", "[]", json.dumps({"intent": "write_sql"}), json.dumps({"intent": "payments_to", "year": 2025}),
])
def test_an_unusable_reply_is_dropped(reply):
    assert parse_reading(reply, GLOSSARY) is None


def test_slots_are_checked_not_trusted():
    assert reading(intent="ministry_budget", year=1890).canonical == "Яамны нийт төсөв хэд вэ?"   # no such year
    assert reading(intent="ministry_budget", year="2025").canonical == "Яамны 2025 оны нийт төсөв хэд вэ?"
    assert reading(intent="ministry_budget", version="нэмэлт").canonical == "Яамны нийт төсөв хэд вэ?"
    assert reading(intent="payments_total", name="DROP TABLE x;").canonical.startswith("Яамны салбарын")
    assert parse_reading('```json\n{"intent": "coverage"}\n```', GLOSSARY).intent == "coverage"


def test_documents_and_other_change_nothing():
    assert reading(intent="documents") == Reading("documents", "")
    assert reading(intent="other") == Reading("other", "")


# --- when a question is unclear ---

def test_clear_and_unclear_questions():
    clear = route_question("Яамны 2026 оны нийт төсөв хэд вэ?")
    assert unclear_reason("Яамны 2026 оны нийт төсөв хэд вэ?", clear, [], False) == ""
    figure = "Өнгөрсөн жил яамны мөнгө хэд байсан бэ?"
    assert unclear_reason(figure, route_question(figure), [], False).startswith("тоо асуусан")
    assert unclear_reason("x", Route("unsupported_sql"), [], False)
    assert unclear_reason("x", Route("rag"), ["метроны"], False).startswith("санд огт гардаггүй")
    assert unclear_reason("x", Route("sql", "budget"), [], True).startswith("латин")
    who = "Яамны мөнгийг хэн мэдэж байна вэ?"   # no figure asked, but money searched in the documents
    assert unclear_reason(who, route_question(who), [], False).startswith("мөнгө, төсвийн")
    assert route_question("Монголын төсөв нийтдээ хэд вэ 2026 онд?").dataset == "national"


# --- inside the answer ---

@pytest.fixture
def returns(load_transactions):
    return load_transactions([
        tx("2025-12", "300000000", "Төрийн сан", description="Үлдэгдэл төвлөрүүлэв"),
        tx("2025-03", "50000000", "Дэлгүүр ХХК", row_no="2"),
    ])


def stub(monkeypatch, reply):
    calls = []

    def classify(settings, instructions, question):
        calls.append(question)
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply, ensure_ascii=False)

    monkeypatch.setattr(generation, "classify", classify)
    return calls


def test_an_unclear_question_is_answered_from_the_template_gemini_picked(returns, monkeypatch):
    calls = stub(monkeypatch, {"intent": "balance_returns", "year": 2025})
    answer, route = answer_layers(returns, GEMINI, "2025 онд ашиглаагүй үлдсэн мөнгөө хэдийг буцаасан бэ?")
    assert calls and (route.kind, route.dataset) == ("sql", "transactions")
    assert "300.0 сая төгрөг" in answer.short
    assert answer.note.startswith("Таны асуултыг ингэж ойлголоо: "
                                  "«2025 онд хэдэн төгрөгийн үлдэгдэл төвлөрүүлсэн бэ?»")
    assert answer.reread_by == "gemini-3.5-flash-lite"


def test_a_clear_question_never_asks_gemini(returns, monkeypatch):
    calls = stub(monkeypatch, AssertionError("Gemini must not be asked"))
    answer, route = answer_layers(returns, GEMINI, "2025 онд Дэлгүүр ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert not calls and "50.0 сая төгрөг" in answer.short and not answer.reread_by


def test_a_failing_gemini_leaves_the_fixed_reading(returns, monkeypatch):
    stub(monkeypatch, LlmError("429"))
    answer, route = answer_layers(returns, GEMINI, "Яамны 2027 оны төсөв хэд вэ?")
    assert "одоогийн санд алга" in answer.short and not answer.reread_by


def test_a_reading_that_also_finds_nothing_is_not_used(returns, monkeypatch):
    calls = stub(monkeypatch, {"intent": "ministry_budget", "year": 2027})
    answer, route = answer_layers(returns, GEMINI, "Яамны 2027 оны төсөв хэд вэ?")
    assert calls and "2027 оны тохирох төсвийн мөр одоогийн санд алга" in answer.short and not answer.note


def test_always_mode_changes_a_clear_question_only_for_another_template(returns, monkeypatch):
    always = replace(GEMINI, reread="always")
    question = "2025 онд Дэлгүүр ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?"
    calls = stub(monkeypatch, {"intent": "payments_total", "year": 2025})       # same template: kept
    answer, _ = answer_layers(returns, always, question)
    assert calls and "50.0 сая төгрөг" in answer.short and not answer.reread_by
    stub(monkeypatch, {"intent": "coverage"})                                   # another template: used
    answer, route = answer_layers(returns, always, question)
    assert answer.reread_by and route.dataset == "coverage" and "Санд дараах мэдээлэл бий" in answer.short


def test_rereading_can_be_turned_off(returns, monkeypatch):
    calls = stub(monkeypatch, {"intent": "balance_returns", "year": 2025})
    answer_layers(returns, replace(GEMINI, reread="off"), "Яамны 2027 оны төсөв хэд вэ?")
    assert not calls


def test_a_reading_that_drops_the_first_enacted_version_is_not_used(load_transactions, monkeypatch):
    connection = load_transactions([tx("2025-03", "50000000", "Дэлгүүр ХХК")])
    with connection:  # 2024: the amended text only
        for article, amount in (("4", 80), ("7", 100), ("8", 10), ("6.1", 100)):
            connection.execute("INSERT INTO national_budget VALUES (2024, 'тодотгосон хууль', '2024-08-30', ?, 1, "
                               "'Сангийн сайд', '', 0, ?, 'https://legalinfo.mn/law')", (article, amount * 100_000_000))
    stub(monkeypatch, {"intent": "national_budget", "year": 2024})
    answer, _ = answer_layers(connection, GEMINI, "2024 оны анх баталсан улсын төсөв хэд вэ?")
    assert answer.short.startswith("2024 оны анх баталсан хуулийн текст") and not answer.reread_by
