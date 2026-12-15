"""A question that names two organizations is answered for each of them, never for the longest name alone
(2026-12-15: "Хөшөөцайдам музей болон Чойжин ламын сүм музей 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?"
showed Чойжин ламын сүм музей only and said nothing about the other)."""
import pytest

from budget_rag import answer
from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.planner import BudgetPlan, ExecutionCutoffPlan, plan_question
from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql
from budget_rag.sql_common import EACH_SEPARATELY, organizations_asked

from conftest import MINISTRY, execution_row, org, tx

HUSHUU = org(12904, "Хөшөөцайдам музей")
CHOIJIN = org(15105, "Чойжин ламын сүм музей")
NO_REPORT = org(15999, "Хар хорум музей")
ORGS = [MINISTRY, HUSHUU, CHOIJIN, NO_REPORT]
BOTH = f"{HUSHUU['org_name']} болон {CHOIJIN['org_name']}"
M = "000000"
NONE = Settings(embedding_provider="local", embedding_model="e5", llm_provider="none", llm_model="",
                gemini_api_key=None, openai_api_key=None, top_k=5, timeout_seconds=5)
GEMINI = Settings(embedding_provider="local", embedding_model="e5", llm_provider="gemini", llm_model="x",
                  gemini_api_key="test-key", openai_api_key=None, top_k=5, timeout_seconds=5, reread="always")


def _execution():
    return [
        execution_row(12904, 2025, 1, "2101", "450" + M, approved="650" + M, name="Цалин хөлс болон нэмэгдэл урамшил"),
        execution_row(12904, 2025, 2, "210101", "450" + M, approved="650" + M, name="Үндсэн цалин"),
        execution_row(15105, 2025, 1, "2101", "550" + M, approved="880" + M, name="Цалин хөлс болон нэмэгдэл урамшил"),
        execution_row(15105, 2025, 2, "210101", "550" + M, approved="880" + M, name="Үндсэн цалин"),
    ]


@pytest.fixture
def index(load_transactions):
    months = [(12904, "2025-03", "empty"), (15105, "2025-03", "submitted")]
    payment = tx("2025-03", "10000000.00", "Түрээслүүлэгч ХХК", org_id=15105)
    return load_transactions([payment], orgs=ORGS, months=months, execution=_execution())


def ask(index, question, settings=NONE):
    layers, route = answer_layers(index, settings, question)
    return layers, route


def test_both_organizations_are_found_in_order(index):
    assert [org_id for org_id, _ in organizations_asked(index, f"{BOTH} 2025 онд хэд вэ?")] == [12904, 15105]


def test_the_ministry_is_named_beside_another_organization_only_by_name(index):
    assert [i for i, _ in organizations_asked(index, f"Яамны төв аппарат болон {CHOIJIN['org_name']}")] == [4076, 15105]
    assert [i for i, _ in organizations_asked(index, f"Яамны харьяа {CHOIJIN['org_name']} хэд вэ?")] == [15105]


@pytest.mark.parametrize("question", [
    f"{BOTH} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?",
    f"{BOTH} 2025 оны төсөв хэд вэ?",
    f"{HUSHUU['org_name']}, {CHOIJIN['org_name']} хоёрын 2025 оны төсвийн гүйцэтгэл хэд вэ?",
])
def test_budget_and_execution_show_each_organization_with_its_own_source(index, question):
    layers, route = ask(index, question)
    assert route.kind == "sql"
    assert EACH_SEPARATELY in layers.short
    assert "Хөшөөцайдам музей" in layers.short and "Чойжин ламын сүм музей" in layers.short
    assert "650.0 сая" in layers.short and "880.0 сая" in layers.short  # each approved budget
    assert "1,530" not in layers.short and "1.5 тэрбум" not in layers.short  # never added together
    sources = " ".join(layers.sources)
    assert "organization/12904" in sources or "org=12904" in sources
    assert "organization/15105" in sources or "org=15105" in sources


def test_an_organization_without_a_report_is_named_as_missing(index):
    layers, _ = ask(index, f"{HUSHUU['org_name']} болон {NO_REPORT['org_name']} 2025 оны төсөв хэд вэ?")
    assert "880.0" not in layers.short and "650.0 сая" in layers.short
    assert "одоогийн санд алга" in layers.short and "Хар хорум музей" in layers.short


def test_one_named_organization_is_answered_as_before(index):
    layers, _ = ask(index, f"{CHOIJIN['org_name']} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?")
    assert EACH_SEPARATELY not in layers.short and "880.0 сая" in layers.short and "650.0" not in layers.short


def test_salary_shows_each_organization(index):
    layers, route = ask(index, f"{BOTH} 2025 онд цалинд хэд зарцуулсан бэ?")
    assert route.dataset == "salary" and EACH_SEPARATELY in layers.short
    assert "450.0 сая" in layers.short and "550.0 сая" in layers.short
    assert len(layers.sources) == 2


def test_spending_by_kind_shows_each_organization(index):
    layers, route = ask(index, f"{BOTH} 2025 онд юунд хамгийн их мөнгө зарцуулсан бэ?")
    assert route.dataset == "spending_kind" and EACH_SEPARATELY in layers.short
    assert "Хөшөөцайдам музей" in layers.short and "Чойжин ламын сүм музей" in layers.short
    assert "450.0 сая" in layers.short and "550.0 сая" in layers.short


def test_monthly_report_status_shows_each_organization(index):
    layers, _ = ask(index, f"{BOTH} 2025 оны 3-р сард Шилэн дансанд тайлангаа нийтэлсэн үү?")
    assert "Хөшөөцайдам музей · 2025 оны 3-р сар" in layers.short and "Чойжин ламын сүм музей · 2025 оны 3-р сар" in layers.short
    assert "5 сая төгрөгөөс дээш тайлагнах гүйлгээгүй" in layers.short and "Тайлагнасан гүйлгээний мөр бий" in layers.short
    assert len(layers.sources) == 2


def test_a_month_asked_of_two_organizations_is_not_answered_with_the_year(index):
    plan = plan_question(index, f"{BOTH} 2025 оны 6-р сарын байдлаар төсвийн гүйцэтгэл хэд вэ?",
                         route_question(f"{BOTH} 2025 оны 6-р сарын байдлаар төсвийн гүйцэтгэл хэд вэ?"))
    assert isinstance(plan, ExecutionCutoffPlan) and [i for i, _ in plan.organizations] == [12904, 15105]
    layers, _ = ask(index, f"{BOTH} 2025 оны 6-р сарын байдлаар төсвийн гүйцэтгэл хэд вэ?")
    assert "650.0 сая" not in layers.short and layers.short.count("одоогийн санд алга") == 2


def test_the_ministrys_law_budget_is_not_the_answer_for_two_named_organizations(index):
    question = f"Яамны багцын {BOTH} 2025 оны тодотгосон төсөв хэд вэ?"
    plan = plan_question(index, question, route_question(question))
    assert not isinstance(plan, BudgetPlan)


def test_a_payment_answer_says_which_named_organization_it_leaves_out(index):
    layers, _ = ask(index, f"{BOTH} 2025 онд Шилэн дансаар хэдэн төгрөг төлсөн бэ?")
    assert "Төлсөн байгууллага: Чойжин ламын сүм музей" in layers.short
    assert "ялгаж тооцоогүй: «Хөшөөцайдам музей»" in layers.short
    assert "«Чойжин ламын сүм музей»" not in layers.short


def test_a_payment_answer_with_one_named_organization_has_no_note(index):
    result = answer_sql(index, "transactions", f"{CHOIJIN['org_name']} 2025 онд Шилэн дансаар хэдэн төгрөг төлсөн бэ?")
    assert "ялгаж тооцоогүй" not in result.text


def test_gemini_never_re_reads_a_question_that_names_two_organizations(index, monkeypatch):
    """Every template Gemini can pick names one organization: its reading would drop the other."""
    calls = []
    monkeypatch.setattr(answer, "interpret", lambda *args, **kwargs: calls.append(args))
    layers, _ = ask(index, f"{BOTH} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?", GEMINI)
    assert not calls and EACH_SEPARATELY in layers.short
    ask(index, f"{CHOIJIN['org_name']} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?", GEMINI)
    assert calls  # the guard is only for two names
