from pathlib import Path

import pytest

from budget_rag import conversation
from budget_rag.budget_law import AMENDED, ORIGINAL
from budget_rag.config import Settings
from budget_rag.conversation import answer_turn
from budget_rag.investment_annex import STATUS
from budget_rag.sql_budget import MINISTER
from budget_rag.transliteration import Vocabulary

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
        # The ministry's budget law, in million MNT: (year, version, total, current, capital)
        for year, status, total, current, capital in [(2025, AMENDED, 400, 300, 100), (2026, ORIGINAL, 650, 400, 250),
                                                      (2026, AMENDED, 500, 350, 150)]:
            for article, governor, item, level, amount in [
                    ("6.1", MINISTER, "", 0, total), ("6.1", MINISTER, "Урсгал зардал", 1, current),
                    ("6.1", MINISTER, "Хөрөнгийн зардал", 1, capital), ("7", "", "", 0, total * 100)]:
                db.execute("INSERT INTO national_budget VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
                           (year, status, f"{year}-01-01", article, governor, item, level, amount * 100_000_000,
                            f"https://example.org/law-{year}"))
    return db


def question(org_name=MUSEUM):
    return f"{org_name} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?"


@pytest.mark.parametrize(("quoted", "verdict"), [
    ("101 сая", "тайлантай зөрж байна"),
    ("100 сая", "тайлантай таарч байна"),
    ("0.10 тэрбум", "тайлантай таарч байна"),
])
def test_checking_a_reported_approved_budget_answers_the_confirmation(index, quoted, verdict):
    asked = f"{MUSEUM} 2025 онд {quoted} төгрөгийн төсөв батлуулсан гэж сонслоо. Үнэн үү? Батлагдсан дүн нь хэд вэ?"
    answer, route, _ = answer_turn(index, OFFLINE, asked)
    assert route.dataset == "execution"
    assert verdict in answer.short and "100,000,000.00 төгрөг" in answer.short
    assert "org=1" in answer.sources[0]


def test_pure_definition_takes_priority_over_execution_and_model_reread(index, monkeypatch):
    from budget_rag import answer as answer_module

    def unexpected_reread(*args):
        pytest.fail("A standalone glossary definition should use the local glossary directly")

    monkeypatch.setattr(answer_module, "_checked_reading", unexpected_reread)
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15, reread="always")
    question = "Төсвийн тайланд гардаг «төсвийн гүйцэтгэл» гэсэн үгийг энгийнээр тайлбарлаач."
    answer, route, _ = answer_turn(index, settings, question)
    assert route.kind == "glossary" and answer.topic == "definition"
    assert "бодитоор" in answer.short and "2025" not in answer.short
    assert any("мөр 4" in source for source in answer.sources)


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
    for session in (app, other):  # the app opens on the Overview
        session.button(key="open-ask").click().run()
    app.chat_input[0].set_value(question()).run()
    app.chat_input[0].set_value("Харин 2024 онд?").run()
    assert not app.exception and any("50,000,000.00" in msg.value for msg in app.chat_message[-1].markdown)
    other.chat_input[0].set_value("Харин 2024 онд?").run()
    assert any("тодруулна уу" in msg.value for msg in other.chat_message[-1].markdown)
    next(button for button in app.button if button.label == "Чатыг цэвэрлэх").click().run()
    assert "conversation" not in app.session_state
    app.chat_input[0].set_value("Харин 2024 онд?").run()
    assert any("тодруулна уу" in msg.value for msg in app.chat_message[-1].markdown)


YEAR_2026 = "Яамны 2026 оны нийт төсөв хэд вэ?"


def chat(index, *questions, state=None):
    """Ask in one session; the last answer, route and context."""
    for request in questions:
        answer, route, state = answer_turn(index, OFFLINE, request, state)
    return answer, route, state


def test_bare_year_and_measure_recalculate_from_that_years_law(index):
    answer, route, state = chat(index, YEAR_2026, "2025 оных нь?")
    assert route.dataset == "budget" and "400.0 сая" in answer.short and "law-2025" in answer.sources[0]
    assert "яамны багц, 2025 он" in answer.note

    answer, _, state = chat(index, "урсгал зардал нь?", state=state)
    assert "300.0 сая" in answer.short and "law-2025" in answer.sources[0]
    answer, _, state = chat(index, "Тэгвэл хөрөнгө оруулалт нь хэд вэ?", state=state)
    assert "100.0 сая" in answer.short
    assert (state.years, state.measure, state.orgs) == ((2025,), "capital", ())


def test_execution_follows_the_ministry_and_an_organization(index):
    answer, route, _ = chat(index, "Яамны 2025 оны төсөв хэд вэ?", "гүйцэтгэл нь?")
    assert route.dataset == "execution" and "150.0 сая" in answer.short   # both museums' form 1590
    assert "яамны багц, 2025 он" in answer.note and answer.sources

    answer, route, _ = chat(index, question(), "гүйцэтгэл нь?")
    assert route.dataset == "execution" and "90.0 сая" in answer.short and "org=1" in answer.sources[0]


def test_new_values_in_the_message_replace_the_old_ones(index):
    _, _, state = chat(index, question())
    answer, _, state = chat(index, f"{THEATER}ынх нь?", state=state)
    assert "120,000,000.00" in answer.short and "org=2" in answer.sources[0]
    answer, _, state = chat(index, "Яамных нь?", state=state)
    assert "400.0 сая" in answer.short and state.orgs == ()
    answer, _, state = chat(index, "анх батлагдсан 2026 оных нь?", state=state)
    assert "650.0 сая" in answer.short and state.version == ORIGINAL
    answer, _, state = chat(index, f"{MUSEUM}н 2024 оных нь?", state=state)
    assert "50,000,000.00" in answer.short and state.orgs == ((1, MUSEUM),)


def test_change_between_years_of_the_ministry_budget(index):
    answer, route, _ = chat(index, YEAR_2026, "өмнөх оноос өссөн үү?")
    assert route.dataset == "budget" and "400.0 сая" in answer.short and "500.0 сая" in answer.short
    answer, _, _ = chat(index, YEAR_2026, "гүйцэтгэл нь өссөн үү?")
    assert "одоогийн санд алга" in answer.short and not answer.sources


@pytest.mark.parametrize("first", [
    f"{MUSEUM} болон {THEATER} 2025 онд хэдэн төгрөгийн төсөв батлуулсан бэ?",
    f"{MUSEUM}, {THEATER} хоёрын 2025 оны төсвийг харьцуул",
])
def test_two_organizations_are_asked_about_before_answering(index, first):
    _, _, state = chat(index, first)
    answer, route, state = chat(index, "гүйцэтгэл нь?", state=state)
    assert route.kind == "unsupported_sql" and not answer.sources and "тодруулна уу" in answer.short
    assert MUSEUM in answer.short and THEATER in answer.short
    answer, route, _ = chat(index, f"{THEATER}ынх нь?", state=state)
    assert route.dataset == "execution" and "60.0 сая" in answer.short and "org=2" in answer.sources[0]


@pytest.mark.parametrize(("request_text", "dataset"), [
    ("цалинд хэд зарцуулсан бэ?", "salary"),
    ("төлбөрийг харьцуул", "transactions"),
])
def test_two_org_salary_and_payments_clear_context(index, request_text, dataset):
    first = f"{MUSEUM}, {THEATER} хоёрын 2025 оны {request_text}"
    _, route, state = chat(index, question(), first)
    assert route.dataset == dataset and state is None
    for fragment in (f"{THEATER}ынх нь?", "гүйцэтгэл нь?", "2024 оных нь?"):
        answer, route, after = chat(index, fragment, state=state)
        assert route.kind == "unsupported_sql" and after is None
        assert "тодруулна уу" in answer.short and not answer.sources


def test_two_compared_years_are_asked_about(index):
    answer, _, state = chat(index, f"{MUSEUM}н 2025 оны батлагдсан төсөв 2024 оноос хэд өссөн бэ?")
    assert len(answer.sources) == 2 and sorted(state.years) == [2024, 2025]
    answer, _, state = chat(index, "гүйцэтгэл нь?", state=state)
    assert "2024 эсвэл 2025" in answer.short and not answer.sources
    answer, _, _ = chat(index, "2024 оных нь?", state=state)
    assert "40.0 сая" in answer.short


@pytest.mark.parametrize("unclear", ["Харин цалин нь?", "дуусах он нь?", f"Хөшөөцайдамын музейнх нь?",
                                     "урсгал зардал нь?"])
def test_what_cannot_be_answered_for_an_organization_is_said_so(index, unclear):
    """No document search for a fragment, no amount of another subject, and the context stays."""
    _, _, state = chat(index, question())
    answer, _, after = chat(index, unclear, state=state)
    assert not answer.sources and ("тодруулна уу" in answer.short or "одоогийн санд алга" in answer.short)
    assert after.orgs == state.orgs and after.years == state.years


@pytest.fixture
def latin_words(monkeypatch):
    """The real index's vocabulary reads these; the few rows of the test index do not."""
    words = Vocabulary(["Яамны нийт төсөв. Тэгвэл оны нь. Урсгал зардал нь."])
    monkeypatch.setattr(conversation, "index_vocabulary", lambda connection: words)


@pytest.mark.parametrize("request_", ["2025 оных нь?", "урсгал зардал нь?", "гүйцэтгэл нь?", "2024 oniih ni?"])
def test_a_fragment_without_context_asks_for_it(index, latin_words, request_):
    answer, route, state = chat(index, request_)
    assert route.kind == "unsupported_sql" and "тодруулна уу" in answer.short and state is None


@pytest.mark.parametrize("independent", ["Санд ямар мэдээлэл байна?", "Төсөв гэж юу вэ?", "Хэдэн музей байдаг вэ?",
                                         "Харин төсвийн хязгаар гэж юу вэ?"])
def test_an_independent_question_inherits_nothing(index, independent):
    _, _, state = chat(index, question())
    answer, _, state = chat(index, independent, state=state)
    assert not answer.note.startswith("Өмнөх асуултын") and state is None


def test_a_complete_new_question_does_not_take_the_old_organization(index):
    _, _, state = chat(index, question())
    answer, _, state = chat(index, "2026 оны төсөв хэд вэ?", state=state)
    assert "500.0 сая" in answer.short and not answer.note and state.orgs == ()
    answer, _, _ = chat(index, "Яамны 2025 оны урсгал төсөв хэд вэ?", state=state)
    assert "300.0 сая" in answer.short


def test_latin_follow_up(index, latin_words):
    answer, route, state = chat(index, "Yamnii 2026 onii niit tusuv hed ve?", "tegvel 2025 ond?")
    assert route.dataset == "budget" and "400.0 сая" in answer.short and "тэгвэл 2025 онд" in answer.note
    answer, _, _ = chat(index, "urgsal zardal ni?", state=state)
    assert "300.0 сая" in answer.short and "урсгал зардал нь" in answer.note


def test_the_context_keeps_values_only(index):
    _, _, state = chat(index, question(), "гүйцэтгэл нь?", "2024 оных нь?")
    assert "бэ" not in repr(state) and "нь?" not in repr(state) and "000000" not in repr(state)
