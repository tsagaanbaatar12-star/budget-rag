from pathlib import Path

import pytest

from budget_rag.config import Settings
from budget_rag.conversation import answer_turn
from budget_rag.investment_annex import STATUS

from conftest import execution_row, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
MUSEUM = "Хөшөөцайдам музей"
THEATER = "Хүүхэд залуучуудын театр"


@pytest.fixture
def index(load_transactions):
    db = load_transactions(
        [tx("2025-01", "9000000", "Нийлүүлэгч ХХК", org_id=1),
         tx("2025-02", "8000000", "Үйлчилгээ ХХК", org_id=2)],
        orgs=[org(1, MUSEUM), org(2, THEATER)],
        execution=[execution_row(ident, year, 1, "21", spent, approved=budget, name="НИЙТ ЗАРЛАГА")
                   for ident, year, spent, budget in [(1, 2024, "40000000", "50000000"),
                                                       (1, 2025, "90000000", "100000000"),
                                                       (2, 2025, "60000000", "120000000")]],
    )
    with db:
        db.execute(
            "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
            "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,fiscal_year,"
            "budget_status,end_year,source_page) VALUES (1,'project','Соёл','УТ2103400029','Олон угсаатны театрын барилга',"
            "'Ховд','Жаргалант сум',2092310000000,516460000000,'https://example.org/annex','хавсралт',2027,?,2028,32)",
            (STATUS,),
        )
    return db


def question(org_name=MUSEUM):
    return f"{org_name} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?"


def test_followup_keeps_organization_year_and_uses_matching_report(index):
    _, _, context = answer_turn(index, OFFLINE, question())
    rate, route, last = answer_turn(index, OFFLINE, "Үүний хэдэн хувийг зарцуулсан юм бэ?", context)
    assert route.dataset == "execution" and "90.0%" in rate.short
    assert MUSEUM in rate.note and "2025" in rate.note and "org=1" in rate.sources[0]

    previous, _, _ = answer_turn(index, OFFLINE, "Харин 2024 онд?", last)
    assert "80.0%" in previous.short and "2024-12" in previous.sources[0]


def test_new_year_and_metric_can_be_requested_in_one_turn(index):
    _, _, context = answer_turn(index, OFFLINE, question())
    answer, _, updated = answer_turn(index, OFFLINE, "Харин 2024 онд хэдийг зарцуулсан бэ?", context)
    assert "40,000,000.00" in answer.short and "2024-12" in answer.sources[0]
    assert updated.plan.report.year == 2024 and updated.plan.component == "spent"


def test_two_years_can_be_compared_after_a_followup(index):
    _, _, state = answer_turn(index, OFFLINE, question())
    _, _, state = answer_turn(index, OFFLINE, "Харин 2024 онд?", state)
    answer, route, _ = answer_turn(index, OFFLINE, "Хэдэн хувиар өссөн юм?", state)
    assert route.dataset == "execution" and "50,000,000.00" in answer.short and "100.00%" in answer.short
    assert len(answer.sources) == 2


def test_new_subject_replaces_scope_and_unrelated_request_clears(index):
    _, _, state = answer_turn(index, OFFLINE, question())
    _, _, state = answer_turn(index, OFFLINE, question(THEATER), state)
    answer, _, _ = answer_turn(index, OFFLINE, "Яг хэдэн төгрөг зарцуулсан бэ?", state)
    assert "60,000,000.00" in answer.short and "org=2" in answer.sources[0]
    _, _, cleared = answer_turn(index, OFFLINE, "Санд ямар мэдээлэл байна?", state)
    assert cleared is None
    answer, route, _ = answer_turn(index, OFFLINE, "Харин 2024 онд?")
    assert route.kind == "unsupported_sql" and not answer.sources


def test_multiple_explicit_metrics_keep_the_full_execution_answer(index):
    request = (f"{MUSEUM} 2025 онд батлагдсан төсөв, зарцуулсан дүн, "
               "гүйцэтгэлийн хувь хэд байсан бэ?")
    answer, route, _ = answer_turn(index, OFFLINE, request)
    assert route.dataset == "execution" and answer.sources
    assert all(value in answer.text for value in ("100.0 сая", "90.0 сая", "90.0%")), answer.text


def test_incompatible_narrow_measure_does_not_adopt_prior_org_total(index):
    _, _, state = answer_turn(index, OFFLINE, question())
    answer, route, _ = answer_turn(index, OFFLINE, "Харин цалинд хэд зарцуулсан бэ?", state)
    # A narrow request without an explicit organization requires clarification.
    assert route.kind == "unsupported_sql" and not answer.sources and "90,000,000" not in answer.short


def test_project_timing_reuses_project_code_and_budget_version(index):
    initial = "2027 оны төсвийн төсөлд УТ2103400029 кодтой төслийн санхүүжилт хэд вэ?"
    _, _, state = answer_turn(index, OFFLINE, initial)
    answer, route, _ = answer_turn(index, OFFLINE, "Тэгвэл хэзээ дуусахаар төлөвлөсөн бэ?", state)
    assert route.dataset == "project_metrics" and "**2028**" in answer.short
    assert "УТ2103400029" in answer.sources[0] and "#page=32" in answer.sources[0]


def test_streamlit_context_is_session_local_and_clear_resets_it(index, monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    path = index.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setenv("BUDGET_RAG_INDEX", path)
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setenv("BUDGET_RAG_USAGE", str(tmp_path / "usage.sqlite3"))
    app_file = Path(__file__).resolve().parents[1] / "streamlit_app.py"
    app = AppTest.from_file(str(app_file), default_timeout=60).run()
    other = AppTest.from_file(str(app_file), default_timeout=60).run()
    app.chat_input[0].set_value(question()).run()
    app.chat_input[0].set_value("Харин 2024 онд?").run()
    assert not app.exception and any("50,000,000.00" in msg.value for msg in app.chat_message[-1].markdown)
    other.chat_input[0].set_value("Харин 2024 онд?").run()
    assert any("тодруулна уу" in msg.value for msg in other.chat_message[-1].markdown)
    next(button for button in app.button if button.label == "Чатыг цэвэрлэх").click().run()
    assert "conversation" not in app.session_state
    app.chat_input[0].set_value("Харин 2024 онд?").run()
    assert any("тодруулна уу" in msg.value for msg in app.chat_message[-1].markdown)
