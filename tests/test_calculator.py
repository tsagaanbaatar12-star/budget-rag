"""Regression cases for supplied quantities, as distinct from database lookups."""

import pytest

from budget_rag import generation
from budget_rag.answer import NO_INFO, answer_layers
from budget_rag.calculator import calculate
from budget_rag.config import Settings
from budget_rag.db import connect
from budget_rag.routing import route_question


@pytest.mark.parametrize(("question", "expected"), [
    ("17 соёлын төвд нийт 23 тэрбум төгрөг төсөвлөсөн бол нэг төвд дунджаар хэд ногдох вэ?", "1,352,941,176.47 төгрөг"),
    ("2027 онд 1,500,000 ₮-ийг 3 байгууллагад хуваахад дунджаар хэд вэ?", "500,000 төгрөг"),
    ("Анх 94.5 тэрбум төгрөг байсан бол 225.3 тэрбум төгрөг болж хэдээр өссөн бэ?", "130.8 тэрбум төгрөг"),
    ("Өртөг 94.5 тэрбумаас 225.3 тэрбум болж хэдэн хувиар нэмэгдсэн бэ?", "138.41%"),
    ("2,5 тэрбумаас 500 сая төгрөг болж хэдэн хувиар буурсан бэ?", "буурсан хэмжээ нь **80%"),
    ("46 төслөөс 33-ыг 2027 онд дуусгана. Нийт төслийн хэдэн хувь вэ?", "71.74%"),
    ("33 нь 46-ийн хэдэн хувь вэ?", "71.74%"),
    ("500 саяас 1 тэрбум болж хэд дахин өссөн бэ?", "2 дахин"),
    ("Хөрөнгө оруулалтын 52.2 хувийг музейн найман төсөл эзэлж байгаа нь юуг илэрхийлдэг вэ?", "47.8 төгрөг"),
])
def test_calculations_bypass_even_forced_rereading(question, expected, tmp_path, monkeypatch):
    def unexpected(*args):
        pytest.fail("User-supplied arithmetic must not be sent to the LLM")

    monkeypatch.setattr(generation, "classify", unexpected)
    settings = Settings("local", "fake", "gemini", "fake", None, None, 5, 5, reread="always")
    connection = connect(tmp_path / "index.sqlite3")
    answer, route = answer_layers(connection, settings, question)
    assert (route.kind, route.dataset, answer.topic, answer.need) == ("sql", "calculation", "calculation", "")
    assert expected in answer.short
    assert answer.sources == ("Таны асуултад өгсөн тоонууд",)


@pytest.mark.parametrize("question", [
    "0 төслөөс 3 нь хэдэн хувь вэ?",
    "0 саяас 5 сая болж хэдэн хувиар өссөн бэ?",
    "10 сая төгрөгийг 0 төвд хуваавал дунджаар хэд вэ?",
    "10 сая, 20 сая, 40 сая болж хэдэн хувиар өссөн бэ?",
    "10 саяас 3 хүн болж хэдэн хувиар өөрчлөгдсөн бэ?",
])
def test_undefined_or_ambiguous_calculations(question):
    assert route_question(question).dataset == "calculation"
    assert calculate(question).text == NO_INFO


@pytest.mark.parametrize("question", [
    "Яамны 2024, 2025 оны төсөв хэдэн хувиар өссөн бэ?",
    "2025 оноос 2026 онд төсөв хэдээр нэмэгдсэн бэ?",
    "Яамны 2025 оны төсөв улсын төсвийн хэдэн хувь вэ?",
    "Яамны 2026 оны дундаж зардал хэд вэ?",
])
def test_years_are_not_operands(question):
    assert route_question(question).dataset != "calculation"
