import pytest

from budget_rag.routing import route_question


@pytest.mark.parametrize(
    ("question", "kind", "dataset"),
    [
        # Term explanation -> document search
        ("Төсвийн хязгаар гэж юу вэ?", "rag", None),
        # Sum over transactions -> fixed SQL, never the LLM
        ("2025 онд Дипломат байгууллагын үйлчилгээ эрхлэх газарт нийт хэдэн төгрөг шилжүүлсэн бэ?", "sql", "transactions"),
        # Enacted budget total -> fixed SQL. Regression: genitive "төсвийн" was not recognized.
        ("2026 оны тодотгосон төсвийн нийт зардал хэд вэ?", "sql", "budget"),
        ("2026 онд төсөв хэд вэ?", "sql", "budget"),
        # Ranking with no table that supports it -> refuse instead of guessing
        ("Хамгийн их цалинтай ажилтан хэн бэ?", "unsupported_sql", None),
    ],
)
def test_route_question(question, kind, dataset):
    route = route_question(question)
    assert route.kind == kind
    assert route.dataset == dataset
