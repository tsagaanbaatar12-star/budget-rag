"""The kind of each question for the anonymous counts (question_types.py): categories only, never text."""
import json
from dataclasses import replace

import pytest

from budget_rag import generation
from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.question_types import NEEDS, TOPICS, first_year, guess_need, topic
from budget_rag.routing import Route, route_question

from conftest import tx

NONE = Settings(embedding_provider="local", embedding_model="e5", llm_provider="none",
                llm_model="gemini-3.5-flash-lite", gemini_api_key=None, openai_api_key=None,
                top_k=5, timeout_seconds=5)
YEARS = {2023, 2024, 2025, 2026}


@pytest.mark.parametrize(("question", "need"), [
    ("Музейнүүд нийлээд хэдэн төгрөг зарцуулсан бэ?", "group_total"),
    ("Бүх театр 2025 онд хэд төлсөн бэ?", "group_total"),
    ("Яамны дундаж төлбөр хэд вэ?", "average"),
    ("Сар бүр хэдэн төгрөг төлдөг вэ?", "by_month"),
    ("9-р сард хэд төлсөн бэ?", "by_month"),
    ("Соёлын сайдын цалин хэд вэ?", "salary_staff"),
    ("Хөвсгөл аймгийн соёлын төв хэд авсан бэ?", "other_body"),
    ("Боловсролын яамны төсөв хэд вэ?", "other_body"),
    ("2024, 2025 оны төсвийг харьцуулаач", "compare"),
    ("Төсвийн гүйцэтгэл хэд хувьтай байна?", "plan_vs_actual"),
    ("Цахилгаанд хэдэн төгрөг зарцуулсан бэ?", "by_category"),
    ("Шинэ театрын барилга хэзээ дуусах вэ?", "project"),
    ("2019 онд яам хэдэн төгрөг зарцуулсан бэ?", "other_years"),
    ("Яамны 2025 оны нийт төсөв хэд вэ?", ""),
])
def test_a_calculation_no_template_makes_is_named(question, need):
    assert guess_need(question, YEARS) == need


def test_a_year_the_database_has_is_not_a_missing_year():
    assert guess_need("2025, 2019 оны төсөв", YEARS) == ""        # one of the years is there
    assert guess_need("2019 оны төсөв", set()) == ""              # years unknown: no guess
    assert (first_year("2019 ба 2025 онд"), first_year("өнгөрсөн жил")) == (2019, 0)


@pytest.fixture
def index(load_transactions):
    return load_transactions([tx("2025-03", "50000000", "Дэлгүүр ХХК")])


@pytest.mark.parametrize(("question", "expected"), [
    ("Яамны 2025 оны нийт төсөв хэд вэ?", "ministry_budget"),
    ("Яамны хөрөнгө оруулалтын зардал хэд вэ?", "ministry_budget"),
    ("Яамны төсөв жил бүр хэд байсан бэ?", "ministry_budget_by_year"),
    ("Яамны төсөв улсын төсвийн хэдэн хувь вэ?", "ministry_share"),
    ("Улсын төсвийн орлогыг хэн бүрдүүлдэг вэ?", "national_revenue"),
    ("Улсын төсөв 2026 онд хэд вэ?", "national_budget"),
    ("2025 онд Дэлгүүр ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?", "payments_to"),
    ("2025 онд яамны салбарын байгууллагууд нийт хэдэн төгрөг төлсөн бэ?", "payments_total"),
    ("2024 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?", "top_recipients"),
    ("2024 онд хэдэн төгрөгийн үлдэгдэл төвлөрүүлсэн бэ?", "balance_returns"),
    ("Яамны төсвийг хэн захиран зарцуулдаг вэ?", "governor"),
    ("Санд ямар онуудын мэдээлэл байгаа вэ?", "coverage"),
])
def test_the_topic_is_the_template_that_answers(index, question, expected):
    assert topic(index, route_question(question), question) == expected


def test_routes_without_a_template():
    assert topic(None, Route("glossary"), "") == "definition"
    assert topic(None, Route("rag"), "") == "documents"
    assert topic(None, Route("unsupported_sql"), "") == "none"


def test_every_kind_has_a_label():
    assert all(TOPICS.values()) and all(label and meaning for label, meaning in NEEDS.values())


def test_every_answer_carries_its_kind(index):
    answer, _ = answer_layers(index, NONE, "2025 онд Дэлгүүр ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert (answer.topic, answer.need, answer.year) == ("payments_to", "", 2025)
    answer, _ = answer_layers(index, NONE, "Яамны 2027 оны төсөв хэд вэ?")
    assert (answer.topic, answer.need, answer.year) == ("ministry_budget", "other_years", 2027)
    answer, _ = answer_layers(index, NONE, "Яамны 2025 оны дундаж төлбөр хэд вэ?")  # answered with the total
    assert (answer.topic, answer.need) == ("payments_total", "average")


def test_gemini_names_the_need_when_it_read_the_question_anyway(index, monkeypatch):
    calls = []

    def classify(settings, instructions, question):
        calls.append(question)
        return json.dumps({"intent": "other", "need": "salary_staff"})

    monkeypatch.setattr(generation, "classify", classify)
    gemini = replace(NONE, llm_provider="gemini", gemini_api_key="test-key")
    answer, route = answer_layers(index, gemini, "Яамны 2027 оны төсөв хэд вэ?")  # nothing found: re-read once
    assert len(calls) == 1 and answer.need == "salary_staff" and not answer.reread_by
