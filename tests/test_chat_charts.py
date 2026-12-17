"""Task 18: a chart and a table under a numeric comparison in the chat, drawn from the answer's own verified figures."""
from decimal import Decimal
from pathlib import Path

import pytest

from budget_rag.budget_law import AMENDED, ORIGINAL
from budget_rag.charts import Chart, ChartRow, make_chart, view_request
from budget_rag.config import Settings
from budget_rag.conversation import answer_turn
from budget_rag.sql_budget import MINISTER
from budget_rag.sql_execution import execution_by_org

from conftest import execution_row, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
MUSEUM = "Хөшөөцайдам музей"
THEATER = "Хүүхэд залуучуудын театр"
M = 100_000_000  # one million tögrög, in hundredths

MINISTRY_YEARS = "Яамны төсвийг 2024, 2025, 2026 онуудаар харьцуул"
MUSEUM_YEARS = f"{MUSEUM} 2023, 2024, 2025, 2026 онд төсөв хэд байсан бэ?"
SMALLEST = "2025 онд хамгийн бага төсөвтэй байгууллага аль нь вэ?"


@pytest.fixture
def index(load_transactions):
    rows = [execution_row(1, year, 1, "21", spent, approved=budget, name="НИЙТ ЗАРЛАГА", month=month)
            for year, month, spent, budget in [(2023, 12, "30000000", "40000000"), (2024, 12, "40000000", "50000000"),
                                               (2025, 12, "90000000", "100000000"), (2026, 11, "20000000", "110000000")]]
    rows += [execution_row(2, 2025, 1, "21", "60000000", approved="120000000", name="НИЙТ ЗАРЛАГА"),
             execution_row(2, 2024, 1, "21", "10000000", approved="20000000", name="НИЙТ ЗАРЛАГА", month=9)]
    db = load_transactions([tx("2025-01", "9000000", "Нийлүүлэгч ХХК", org_id=1)],
                           orgs=[org(1, MUSEUM), org(2, THEATER)], execution=rows)
    with db:
        for year, status, total, date in [(2024, AMENDED, 575, "2024-08-30"), (2025, AMENDED, 440, "2025-07-09"),
                                          (2026, ORIGINAL, 511, "2025-11-12"), (2026, AMENDED, 457, "2026-10-16")]:
            for article, governor, item, level, amount in [("6.1", MINISTER, "", 0, total), ("7", "", "", 0, total * 100)]:
                db.execute("INSERT INTO national_budget VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
                           (year, status, date, article, governor, item, level, amount * 1000 * M,
                            f"https://example.org/law-{year}"))
    return db


def ask(index, question, state=None):
    return answer_turn(index, OFFLINE, question, state)


# --- the ministry's budget by year ---------------------------------------------------------------------------

def test_ministry_budget_by_year_charts_the_law_figures_without_filling_gaps(index):
    answer, route, _ = ask(index, MINISTRY_YEARS)
    [chart] = answer.charts
    assert route.dataset == "budget" and chart.kind == "columns"
    assert chart.series == ("Анх баталсан хууль", "Тодотгосон хууль")
    assert [(row.label, row.values) for row in chart.rows] == [
        ("2024", (None, 575_000 * M)), ("2025", (None, 440_000 * M)), ("2026", (511_000 * M, 457_000 * M))]
    # the same numbers the text says, and nothing for a version that was not published (no zero)
    for text in ("575.0", "440.0", "457.0", "511.0"):
        assert text in answer.short
    table = chart.table()
    assert table[0]["Анх баталсан хууль (тэрбум төгрөг)"] is None and table[2]["Тодотгосон хууль (тэрбум төгрөг)"] == 457.0
    assert [row["Эх сурвалж"] for row in table] == [f"https://example.org/law-{y}" for y in (2024, 2025, 2026)]
    assert any("анх баталсан хуулийн текст нийтлэгдээгүй" in note for note in chart.notes)
    assert "тэрбум төгрөг" in chart.unit_label


def test_table_and_chart_use_one_set_of_rows(index):
    [chart] = ask(index, MINISTRY_YEARS)[0].charts
    shown = {(point["label"], point["series"]): point["value"] for point in chart.points()}
    for line in chart.table():
        for name in chart.series:
            value = line[f"{name} (тэрбум төгрөг)"]
            assert shown.get((line["Он"], name)) == value


def test_one_year_and_no_information_get_no_chart(index):
    assert ask(index, "Яамны 2025 оны төсөв хэд вэ?")[0].charts == ()
    answer, _, _ = ask(index, "Яамны 2019 оны төсөв хэд вэ?")
    assert "санд алга" in answer.short and answer.charts == ()


# --- one organization over the years -------------------------------------------------------------------------

def test_organization_years_chart_only_reports_of_the_same_months(index):
    answer, route, _ = ask(index, MUSEUM_YEARS)
    [chart] = answer.charts
    assert route.dataset == "budget"
    assert chart.series == ("Батлагдсан төсөв", "Зарцуулсан")
    expected = {y: execution_by_org(index, y, org_id=1)[0] for y in (2023, 2024, 2025)}
    assert [(row.label, row.values) for row in chart.rows] == [
        (str(y), (item.approved, item.executed)) for y, item in expected.items()]
    assert [row.cells[0] for row in chart.rows] == ["2023-12", "2024-12", "2025-12"]
    assert all(row.url.startswith("https://shilendans.gov.mn/") for row in chart.rows)
    # 2026 is a report to November: said in the text and in the chart's notes, not drawn
    assert "2026-11 хүртэлх тайлан" in answer.short and any("2026" in note for note in chart.notes)
    assert "2026" not in [row.label for row in chart.rows]
    assert answer.sources and all("org=1" in line or "Шилэн данс" in line for line in answer.sources)


def test_a_single_comparable_year_gets_no_chart(index):
    # the theatre has a full 2025 report and a 2024 one only to September
    answer, _, _ = ask(index, f"{THEATER} 2024, 2025 онд төсөв хэд байсан бэ?")
    assert answer.charts == () and "2024-09" in answer.short


def test_a_year_without_a_report_is_named_never_zero(index):
    answer, _, _ = ask(index, f"{MUSEUM} 2022, 2024, 2025 онд төсөв хэд байсан бэ?")
    [chart] = answer.charts
    assert "2022" in answer.short and "санд алга" in answer.short
    assert [row.label for row in chart.rows] == ["2024", "2025"] and any("2022" in note for note in chart.notes)


# --- a ranking -----------------------------------------------------------------------------------------------

def test_ranking_chart_follows_the_text_order_and_values(index):
    answer, route, _ = ask(index, SMALLEST)
    [chart] = answer.charts
    assert route.dataset == "execution" and chart.kind == "bars"
    approved = {item.name: item.approved for item in execution_by_org(index, 2025)}
    assert [row.label for row in chart.rows] == sorted(approved, key=approved.get)
    assert [row.values[0] for row in chart.rows] == sorted(approved.values())
    names = [row.label for row in chart.rows]
    assert answer.short.index(names[0]) < answer.short.index(names[1])  # the text lists them in the same order
    assert chart.table()[0]["Байгууллага"] == names[0] and chart.table()[0]["Эх сурвалж"]


def test_verification_failure_leaves_no_chart(index, monkeypatch):
    from budget_rag import verification

    assert ask(index, MINISTRY_YEARS)[0].charts                                 # drawn when the figures check out ...
    monkeypatch.setattr(verification, "verify_rows", lambda connection, result: ["value"])
    answer, _, _ = ask(index, MINISTRY_YEARS)                                   # ... never when they do not
    assert "санд алга" in answer.short and answer.charts == ()


# --- the chart itself ------------------------------------------------------------------------------------------

def test_make_chart_refuses_what_says_nothing():
    one = [ChartRow("2025", (5 * M,))]
    assert make_chart("columns", "t", "Он", ["Дүн"], one) is None
    assert make_chart("columns", "t", "Он", ["Дүн"], [ChartRow("a", (None,)), ChartRow("b", (3 * M,))]) is None
    assert make_chart("columns", "t", "Он", ["Дүн"], [ChartRow("a", (Decimal("NaN"),)), ChartRow("b", (3 * M,))]) is None
    assert make_chart("columns", "t", "Он", ["Дүн"], [ChartRow("a", (1, 2)), ChartRow("b", (3,))]) is None
    assert make_chart("columns", "t", "Он", ["Дүн"], [ChartRow(str(i), (i * M,)) for i in range(1, 30)]) is None
    chart = make_chart("bars", "t", "Он", ["Дүн"], [ChartRow("a", (1_500 * M * 1000,)), ChartRow("b", (3_000 * M * 1000,))])
    assert isinstance(chart, Chart) and chart.unit_label == "тэрбум төгрөг" and chart.text(1_500 * M * 1000) == "1,500.0"


@pytest.mark.parametrize("question, rest, view", [
    ("Яамны төсвийг оноор харьцуул, графикаар харуул", "Яамны төсвийг оноор харьцуул", "chart"),
    ("Яамны төсөв хэд вэ? Хүснэгтээр харуул.", "Яамны төсөв хэд вэ?", "table"),
    ("График болон хүснэгтээр харуул", "", "both"),
    ("хүснэгтээр харуул", "", "table"),
    ("Тодотголын хүснэгтэд яамны төсөв хэд вэ?", "Тодотголын хүснэгтэд яамны төсөв хэд вэ?", ""),
    ("Яамны 2025 оны төсөв хэд вэ?", "Яамны 2025 оны төсөв хэд вэ?", ""),
])
def test_explicit_requests_are_cut_off_the_question(question, rest, view):
    assert view_request(question) == (rest, view)


def test_explicit_request_opens_that_view_and_asks_the_same_question(index):
    plain, _, _ = ask(index, MINISTRY_YEARS)
    asked, _, _ = ask(index, MINISTRY_YEARS + ", хүснэгтээр харуул")
    assert asked.view == "table" and plain.view == "" and asked.short == plain.short and asked.charts == plain.charts
    assert ask(index, "Яамны 2025 оны төсөв хэд вэ? графикаар харуул")[0].charts == ()  # nothing to draw


# --- the web app -----------------------------------------------------------------------------------------------

@pytest.fixture
def app(index, monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    path = index.execute("PRAGMA database_list").fetchone()[2]
    index.close()
    monkeypatch.setenv("BUDGET_RAG_INDEX", path)
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setenv("BUDGET_RAG_USAGE", str(tmp_path / "usage.sqlite3"))
    return AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=60).run()


def _folds(app):
    return [(e.label, e.proto.expanded) for e in app.chat_message[-1].expander]


def test_app_draws_the_chart_folds_the_table_and_keeps_working(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value(MINISTRY_YEARS).run()
    assert not app.exception
    assert ("Хүснэгтээр харах", False) in _folds(app) and ("Дэлгэрэнгүй", False) in _folds(app)
    assert any(b.key == "answer-like-1" for b in app.button)                   # the 👍 button is still there
    message = app.session_state["messages"][-1]
    [chart] = message["charts"]
    assert [row.label for row in chart.rows] == ["2024", "2025", "2026"] and message["sources"]
    app.chat_input[0].set_value("Яамны 2025 оны төсөв хэд вэ?").run()         # the next question: no chart, no error
    assert not app.exception and _folds(app) == [("Дэлгэрэнгүй", False)]
    app.chat_input[0].set_value(MUSEUM_YEARS).run()
    assert not app.exception and ("Хүснэгтээр харах", False) in _folds(app)


def test_app_opens_the_table_when_asked_and_can_show_the_last_one_again(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value(MUSEUM_YEARS + " хүснэгтээр харуул").run()
    assert not app.exception and ("Хүснэгтээр харах", True) in _folds(app)
    app.chat_input[0].set_value("Яамны төсвийг 2024, 2025, 2026 онуудаар харьцуул").run()
    assert ("Хүснэгтээр харах", False) in _folds(app)
    app.chat_input[0].set_value("хүснэгтээр харуул").run()                      # alone: the answer just above, as it was
    assert not app.exception and ("Хүснэгтээр харах", True) in _folds(app)
    assert app.session_state["messages"][-1]["charts"] == app.session_state["messages"][-3]["charts"]
    app.chat_input[0].set_value("Яамны 2025 оны төсөв хэд вэ?").run()
    app.chat_input[0].set_value("графикаар харуул").run()                       # nothing to show: said, not invented
    assert any("харуулах график, хүснэгт" in m.value.lower() for m in app.chat_message[-1].markdown)
    assert not app.exception
