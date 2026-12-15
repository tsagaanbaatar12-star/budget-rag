import pytest

from budget_rag.answer import NO_INFO
from budget_rag.config import Settings
from budget_rag.conversation import answer_turn

from conftest import execution_row, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)


@pytest.fixture
def index(load_transactions):
    db = load_transactions(
        [tx("2025-01", "9000000", "Нийлүүлэгч ХХК", org_id=1)],
        orgs=[org(1, "Жишээ театр"), org(2, "Жишээ музей"), org(3, "Яамны төв аппарат", "Яам")],
        execution=[
            execution_row(1, 2024, 1, "21", "800000000", approved="1000000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(1, 2025, 1, "21", "1000000000", approved="1200000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(2, 2024, 1, "21", "9000000000", month=11, name="НИЙТ ЗАРЛАГА"),
            execution_row(2, 2025, 1, "21", "9000000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(3, 2024, 1, "21", "9990000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(3, 2025, 1, "21", "9990000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(1, 2026, 1, "21", "2000000000", month=11, name="НИЙТ ЗАРЛАГА"),
        ],
    )
    with db:
        db.executemany(
            "INSERT INTO culture_statistics VALUES (?, 'Улсын дүн', ?, ?, 2, ?)",
            [(2024, "museum", 100, "https://mocsty.gov.mn/uploads/a.pdf"),
             (2024, "museum_abroad", 10, "https://mocsty.gov.mn/uploads/a.pdf"),
             (2025, "museum", 200, "https://mocsty.gov.mn/uploads/b.pdf"),
             (2025, "museum_abroad", 125, "https://mocsty.gov.mn/uploads/b.pdf"),
             (2025, "center", 50, "https://mocsty.gov.mn/uploads/b.pdf")],
        )
    return db


def test_compares_same_organizations_and_keeps_national_visits_apart(index):
    q = "Соёлын салбарын 2024, 2025 оны төсөв ба музейн үзэгчдийн тоо хэр өөрчлөгдсөн бэ?"
    answer, route, _ = answer_turn(index, OFFLINE, q)
    assert (route.kind, route.dataset) == ("sql", "budget_outcomes")
    assert "ижил 1 байгууллага" in answer.short and "800.0 сая" in answer.short
    assert "+20.0%" in answer.short and "+25.0%" in answer.short
    assert "+100.0%" in answer.short and "-16.7%" in answer.short
    assert "Улсын дүн" in answer.short and "давтан үйлчлүүлэлт" in answer.short
    assert "Жишээ музей" in answer.details and "org=2" not in answer.text
    assert "Яамны төв аппарат" not in answer.text and "org=3" not in answer.text
    assert "2024-12" in answer.text and "2025-12" in answer.text
    assert "org=1" in answer.text and "a.pdf#page=2" in answer.text and "b.pdf#page=2" in answer.text


def test_missing_year_keeps_available_figures_without_using_partial_months(index):
    q = "Соёлын салбарын 2025, 2026 оны төсөв болон үйлчилгээний үр дүнг харьцуул."
    answer, _, _ = answer_turn(index, OFFLINE, q)
    assert "2026 оны харьцуулах боломжтой бүтэн жилийн" in answer.short
    assert NO_INFO in answer.short and "2025 онд батлагдсан" in answer.short
    assert "2026-11" not in answer.text
    assert "2025 онд 200" in answer.short and "2025 онд 50" in answer.short
    assert "b.pdf#page=2" in answer.text


@pytest.mark.parametrize("question", [
    "Соёлын салбарын 2025 онд нэг үйлчлүүлэлтэд ногдох зардал хэд вэ?",
    "Соёлын салбарын төсөв 2024, 2025 онд музейн үйлчлүүлэгчдийн тоонд хэр нөлөөлсөн бэ?",
])
def test_does_not_infer_unit_cost_or_causation_from_unmatched_populations(index, question):
    answer, route, _ = answer_turn(index, OFFLINE, question)
    assert route.dataset == "budget_outcomes" and answer.short.startswith(NO_INFO)
    assert "ижил байгууллагын ижил хугацааны" in answer.short
    assert answer.sources


@pytest.mark.parametrize("scope", ["Увс аймгийн", "Хан-Уул дүүргийн", "Жишээ театрын"])
def test_specific_scope_is_not_substituted_with_national_figures(index, scope):
    answer, route, _ = answer_turn(
        index, OFFLINE, f"{scope} соёлын салбарын 2025 оны төсөв ба үйлчилгээний үр дүнг харьцуул."
    )
    assert route.dataset == "budget_outcomes"
    assert answer.short.startswith(NO_INFO) and not answer.sources
