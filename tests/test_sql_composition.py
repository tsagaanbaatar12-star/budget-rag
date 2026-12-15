import pytest

from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.planner import ExecutionComparisonPlan, plan_question
from budget_rag.routing import route_question

from conftest import execution_row, org, tx

SETTINGS = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
MUSEUM = "Хөшөөцайдам музей"
REGIONAL = "Увс аймгийн Соёл, урлагийн газар"
LOCAL = "Соёл, урлагийн газар"


@pytest.fixture
def index(load_transactions):
    reports = [
        (1, 2023, "0", "0", 12), (1, 2024, "60000000", "80000000", 12),
        (1, 2025, "99000000", "110000000", 12), (1, 2026, "55000000", "110000000", 11),
        (2, 2024, "25000000", "40000000", 12), (2, 2025, "28000000", "35000000", 12),
        (3, 2025, "8000000", "12000000", 12),
    ]
    spending = [execution_row(i, y, 1, "21", spent, approved=budget, month=month, name="НИЙТ ЗАРЛАГА")
                for i, y, spent, budget, month in reports]
    spending.append(execution_row(3, 2025, 2, "210101", "-10", account="A2", name="Үндсэн цалин"))
    return load_transactions([tx("2025-02", "6000000.00", "Тайз ХХК", org_id=1),
                              tx("2025-02", "9000000.00", "Хэвлэл ХХК", org_id=1, row_no="2"),
                              tx("2025-02", "8000000.00", "Төрийн сан", org_id=1, row_no="3",
                                 description="Үлдэгдэл төвлөрүүлэв"),
                              tx("2024-05", "16000000.00", "Бусад ХХК", org_id=1)],
                             orgs=[org(1, MUSEUM), org(2, REGIONAL), org(3, LOCAL)], execution=spending)


def ask(index, question):
    return answer_layers(index, SETTINGS, question)


def test_compare_approved_in_two_years_and_cite_both(index):
    question = f"2024 оноос 2025 онд {MUSEUM} байгууллагын батлагдсан төсөв хэдэн төгрөгөөр өөрчлөгдсөн бэ?"
    plan = plan_question(index, question, route_question(question))
    assert isinstance(plan, ExecutionComparisonPlan)
    assert (plan.baseline.year, plan.comparison.year, plan.measure) == (2024, 2025, "approved")
    answer, route = ask(index, question)
    assert route.dataset == "execution"
    assert "30,000,000.00 төгрөгөөр өссөн" in answer.short and "37.50%" in answer.short
    assert "2024-12" in answer.sources[0] and "2025-12" in answer.sources[1]


def test_longest_name_and_explicit_reverse_baseline(index):
    question = f"{REGIONAL} байгууллагын 2024 оны батлагдсан төсөв 2025 оныхоос хэдэн төгрөгөөр өөр байсан бэ?"
    plan = plan_question(index, question, route_question(question))
    assert isinstance(plan, ExecutionComparisonPlan)
    assert (plan.baseline.year, plan.baseline.org_id, plan.comparison.year, plan.comparison.org_id) == (2025, 2, 2024, 2)
    answer, _ = ask(index, question)
    assert "5,000,000.00 төгрөгөөр өссөн" in answer.short


def test_spending_value_and_percentage_points_are_distinct(index):
    spent, _ = ask(index, f"2024, 2025 онд {MUSEUM} төсвөөс зарцуулсан дүн хэдэн хувиар өссөн бэ?")
    assert "39,000,000.00 төгрөгөөр өссөн" in spent.short and "65.00%" in spent.short
    rate, _ = ask(index, f"2024, 2025 онд {MUSEUM} төсвийн гүйцэтгэлийн хувь хэдэн нэгж хувиар өөрчлөгдсөн бэ?")
    assert "15.00 нэгж хувиар өссөн" in rate.short and "20.00%" in rate.short


def test_same_year_two_organizations(index):
    answer, _ = ask(index, f"2025 онд {MUSEUM} болон {REGIONAL} хоёрын батлагдсан төсвийн зөрүү хэд вэ?")
    assert "75,000,000.00 төгрөгөөр бага" in answer.short
    assert all("2025-12" in src for src in answer.sources)
    assert len(answer.sources) == 2


def test_different_report_months_show_available_spending_without_subtracting(index):
    answer, _ = ask(index, f"2025, 2026 онд {MUSEUM} төсвөөс зарцуулсан дүн хэр өөрчлөгдсөн бэ?")
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "99,000,000.00" in answer.short and "55,000,000.00" in answer.short
    assert "Ижил сар" in answer.short and "44,000,000.00" not in answer.short
    assert len(answer.sources) == 2


def test_missing_year_does_not_become_a_zero(index):
    answer, _ = ask(index, f"2022, 2024 онд {MUSEUM} батлагдсан төсөв хэдэн төгрөгөөр өөрчлөгдсөн бэ?")
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "2022 он" in answer.short and "80,000,000.00" in answer.short
    assert "өссөн" not in answer.short and len(answer.sources) == 1


def test_reported_zero_can_produce_difference_but_not_relative_percent(index):
    answer, _ = ask(index, f"2023, 2024 онд {MUSEUM} батлагдсан төсөв хэр өөрчлөгдсөн бэ?")
    assert "80,000,000.00 төгрөгөөр өссөн" in answer.short
    assert "Суурь дүн 0" in answer.short
    rate, _ = ask(index, f"2023, 2024 онд {MUSEUM} төсвийн гүйцэтгэлийн хувь хэдэн нэгж хувиар өөрчлөгдсөн бэ?")
    assert rate.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "батлагдсан дүн 0" in rate.short


def test_explicit_year_and_previous_year(index):
    answer, _ = ask(index, f"{MUSEUM} 2025 оны батлагдсан төсөв өмнөх оныхоос хэдэн төгрөгөөр өссөн бэ?")
    assert "30,000,000.00 төгрөгөөр өссөн" in answer.short


def test_more_than_one_axis_requires_clarification(index):
    answer, _ = ask(index, f"2024, 2025 онд {MUSEUM} болон {REGIONAL} хоёрын батлагдсан төсвийн зөрүү хэд вэ?")
    assert "Байгууллага, оноо тодруулна уу" in answer.short


def test_transaction_count_and_sum_share_the_same_subset(index):
    question = f"{MUSEUM} 2025 оны 2-р сард Шилэн дансаар хэдэн гүйлгээгээр хэдэн төгрөг төлсөн бэ?"
    answer, route = ask(index, question)
    assert route.dataset == "transactions"
    assert "2 гүйлгээ" in answer.short and "15,000,000.00" in answer.short
    assert "23,000,000" not in answer.short and "2025-02" in answer.sources[0]
    count, _ = ask(index, f"{MUSEUM} 2025 онд Шилэн дансаар хэдэн гүйлгээ хийсэн бэ?")
    assert "2 гүйлгээ" in count.short and "15,000,000.00" not in count.short


def test_same_year_explicit_base_controls_relative_percentage(index):
    question = f"2025 онд {REGIONAL} байгууллагын батлагдсан төсөв {MUSEUM}-ээс хэдэн хувиар бага байсан бэ?"
    answer, _ = ask(index, question)
    assert "75,000,000.00 төгрөгөөр бага" in answer.short
    assert "68.18%" in answer.short


def test_incomplete_accounts_are_not_subtracted(index):
    answer, _ = ask(index, f"2025 онд {MUSEUM} болон {LOCAL} хоёрын батлагдсан төсвийн зөрүү хэд вэ?")
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "бүх данснаас харьцуулах дүнг тогтоох боломжгүй" in answer.short
    assert "110,000,000.00" in answer.short and len(answer.sources) == 2
