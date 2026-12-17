import pytest

from budget_rag import answer as answer_module
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.routing import route_question


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
@pytest.mark.parametrize("question", [
    "Yamnii tusuwiin ene jiliin tentswerjuulsen niit tentsel ni hed we",
    "Яамны 2026 оны тэнцвэржүүлсэн нийт тэнцэл хэд вэ?",
    "Улсын нэгдсэн төсвийн 2026 оны тэнцвэржүүлсэн тэнцэл хэд вэ?",
])
def test_balance_question_does_not_show_approved_spending(monkeypatch, question):
    def unexpected(*args, **kwargs):
        pytest.fail("A balance question must not be re-read or sent to the spending template")

    monkeypatch.setattr(answer_module, "_checked_reading", unexpected)
    monkeypatch.setattr(answer_module, "answer_sql", unexpected)
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15, reread="always")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answer, route, context = answer_turn(connection, settings, question)

    assert route.dataset == "budget_balance"
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга.")
    assert "нийт зарлагыг хассан зөрүү" in answer.short
    assert any("legalinfo.mn/mn/detail/503" in source for source in answer.sources)
    assert "457.5" not in answer.text
    assert not answer.charts
    assert context is None


def test_approved_spending_question_still_routes_to_budget():
    assert route_question("Яамны 2026 оны нийт төсөв хэд вэ?").dataset == "budget"
