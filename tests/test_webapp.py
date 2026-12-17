"""The web app's layout (UI redesign, phase 1): the start screen, how an answer is drawn, the Overview's two parts and
the «Нягтлах» lists. The figures themselves are tested with the modules that calculate them."""
from pathlib import Path

import pytest

from budget_rag import review, webapp
from budget_rag.answer import NO_INFO
from budget_rag.budget_law import AMENDED, ORIGINAL
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.shilendans import MINISTRY_NAME
from budget_rag.sql_budget import MINISTER
from budget_rag.verification import RowClaim

from conftest import MINISTRY, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
M = 100_000_000  # one million tögrög, in hundredths
GAPS_2024, GAPS_2025 = 34, 13  # organizations with a month without a report
BUDGET = "Яамны 2026 оны төсөв хэд вэ?"


@pytest.fixture
def index(load_transactions):
    orgs = [MINISTRY, *(org(100 + i, f"Музей {i:02d}") for i in range(GAPS_2024))]
    months = [(100 + i, "2024-03", "missing") for i in range(GAPS_2024)]
    months += [(100 + i, "2025-03", "missing") for i in range(GAPS_2025)]
    rows = [tx("2024-05", "9000000", "Нийлүүлэгч ХХК", org_id=4076), tx("2025-05", "8000000", "Нийлүүлэгч ХХК", org_id=4076),
            tx("2025-12", "7000000", "Нийлүүлэгч ХХК", org_id=4076), tx("2026-01", "6000000", "Нийлүүлэгч ХХК", org_id=4076)]
    db = load_transactions(rows, orgs=orgs, months=months)
    with db:
        for i, (status, measure, amount, date) in enumerate([
                ("төсвийн хязгаар", "нийт зардал", 554_000, "2026"), (ORIGINAL, "нийт зардал", 511_000, "2025-11-12"),
                ("тодотголын төсөл", "нийт зардал", 456_800, "2026-08-20"), (AMENDED, "нийт зардал", 457_500, "2026-10-16")]):
            db.execute("INSERT INTO budget_facts(source_row, status, agency, fiscal_year, measure, amount_100th_mnt, "
                       "source_url, as_of, note) VALUES (?, ?, ?, 2026, ?, ?, ?, ?, '')",
                       (i, status, MINISTER.replace(",", ""), measure, amount * M, f"https://example.org/{i}", date))
        for status, amount, date in ((ORIGINAL, 511_000, "2025-11-12"), (AMENDED, 457_500, "2026-10-16")):
            for article, governor, total in (("6.1", MINISTER, amount), ("7", "", amount * 50)):
                db.execute("INSERT INTO national_budget VALUES (2026, ?, ?, ?, 0, ?, '', 0, ?, 'https://example.org/law')",
                           (status, date, article, governor, total * M))
    return db


@pytest.fixture
def app(index, monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    path = index.execute("PRAGMA database_list").fetchone()[2]
    index.close()
    monkeypatch.setenv("BUDGET_RAG_INDEX", path)
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setenv("BUDGET_RAG_USAGE", str(tmp_path / "usage.sqlite3"))
    webapp.st.cache_data.clear()
    started = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=60).run()
    assert not started.exception
    return started


def switch_tab(app, label):
    app.session_state["main_tab"] = label
    app.run()
    assert not app.exception


def button(app, label):
    return next(item for item in app.button if item.label == label)


def words(app):
    return " ".join(item.value for kind in (app.markdown, app.caption, app.info, app.warning, app.error) for item in kind)


# --- the start screen and the chat -----------------------------------------------------------------------------

def test_the_app_opens_on_the_budget_and_the_button_leads_to_the_questions(app):
    assert app.title[0].value == "Төсвийн туслах" and MINISTRY_NAME in words(app)
    assert [tab.label for tab in app.tabs[:3]] == ["Тойм", "AI-с асуух", "Нягтлах"]
    assert app.metric[0].value == "457.5 тэрбум ₮" and not app.chat_input
    app.button(key="open-ask").click().run()
    assert not app.exception and app.session_state["main_tab"] == webapp.ASK
    assert app.chat_input and not app.metric and not any(item.key == "open-ask" for item in app.button)
    switch_tab(app, "Тойм")
    assert app.metric[0].value == "457.5 тэрбум ₮" and app.button(key="open-ask")


def test_the_one_decoration_ships_with_the_app():
    from xml.etree import ElementTree

    assert ElementTree.parse(webapp.MASCOT).getroot().tag.endswith("svg")


def test_the_question_page_leads_with_the_question(app):
    app.button(key="open-ask").click().run()
    assert app.chat_input[0].placeholder == "Асуултаа бичээрэй" and app.chat_input[0].proto.max_chars == webapp.MAX_QUESTION
    labels = [item.label for item in app.tabs[1].button]
    assert labels[:3] == list(webapp.EXAMPLES) and labels[3:] == list(webapp.MORE_EXAMPLES)
    assert webapp.TYPING_GUIDE in words(app)
    assert not any(item.label == "Чатыг цэвэрлэх" for item in app.button)  # nothing to clear yet


def test_an_example_is_asked_once_and_the_examples_give_way(app, tmp_path):
    app.button(key="open-ask").click().run()
    from budget_rag.usage import daily

    button(app, BUDGET).click().run()
    assert not app.exception
    assert [message["role"] for message in app.session_state["messages"]] == ["user", "assistant"]
    assert "pending" not in app.session_state and not any(item.label in webapp.EXAMPLES for item in app.button)
    button(app, "Хариулт тустай байсан").click().run()  # the feedback asks nothing again
    assert len(app.session_state["messages"]) == 2
    [today] = daily(tmp_path / "usage.sqlite3")
    assert today["Асуулт"] == 1


def test_a_budget_figure_stands_out_with_its_year_and_law(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value(BUDGET).run()
    answer = app.chat_message[-1]
    [figure] = answer.metric
    assert (figure.label, figure.value) == ("2026 он · Тодотгосон хууль", "457.5 тэрбум ₮")
    text = " ".join(block.value for block in answer.markdown)
    assert "457.5 тэрбум төгрөг" in text and "2026-10-16" in text  # the whole answer stays under the figure
    assert "**Эх сурвалж**" in text and "https://example.org/3" in text


def test_follow_up_works_and_clearing_forgets_everything(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value(BUDGET).run()
    app.chat_input[0].set_value("Анх баталсан нь?").run()
    assert "511.0" in app.chat_message[-1].metric[0].value
    button(app, "Чатыг цэвэрлэх").click().run()
    assert app.session_state["messages"] == [] and not app.chat_message
    assert "conversation" not in app.session_state and "pending" not in app.session_state
    assert button(app, BUDGET)  # the examples are back
    app.chat_input[0].set_value("Анх баталсан нь?").run()
    assert "тодруулна уу" in app.chat_message[-1].markdown[0].value


def test_missing_information_uses_the_exact_sentence(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value("Сайдын цалин хэд вэ?").run()
    assert app.chat_message[-1].info[0].value.startswith(NO_INFO) and not app.chat_message[-1].metric


def test_several_requests_keep_each_source_beside_its_answer(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value(BUDGET + " Төсвийн хязгаар гэж юу вэ?").run()
    assert not app.exception
    blocks = [block.value for block in app.chat_message[-1].markdown]
    first, second = next(i for i, b in enumerate(blocks) if "1-р хэсэг" in b), next(i for i, b in enumerate(blocks) if "2-р хэсэг" in b)
    assert "https://example.org/3" in " ".join(blocks[first:second])
    assert "https://example.org/3" not in " ".join(blocks[second:second + 2])


def test_a_failure_is_said_plainly_and_its_reason_is_logged(app, monkeypatch, caplog):
    app.button(key="open-ask").click().run()
    def fail(*args, **kwargs):
        raise RuntimeError("/home/secret/index.sqlite3: EMBEDDING_PROVIDER")

    monkeypatch.setattr(webapp, "ask", fail)
    monkeypatch.setattr("budget_rag.webapp.answer_turn", fail)
    app.chat_input[0].set_value(BUDGET).run()
    assert not app.exception
    assert app.chat_message[-1].markdown[0].value == webapp.ANSWER_FAILED and "secret" not in words(app)
    assert "EMBEDDING_PROVIDER" in caplog.text


def test_marked_lines_stand_apart_in_their_order_and_nothing_is_lost():
    text = "Нийт 5.\n⚠ Үүнд алдаатай:\n- нэг\n- хоёр\n84 байгууллага.\nℹ Цалин ороогүй.\n" + NO_INFO + "."
    blocks = webapp.answer_blocks(text)
    assert [kind for kind, _ in blocks] == ["text", "warning", "text", "note", "missing"]
    assert "\n".join(block for _, block in blocks) == text


def test_a_line_after_a_list_is_not_joined_to_its_last_item():
    assert webapp.to_markdown("1. нэг\n2. хоёр\n84 байгууллага") == "1. нэг  \n2. хоёр\n\n84 байгууллага"
    assert webapp.to_markdown("- нэг\n  - дотор\n- хоёр") == "- нэг  \n  - дотор  \n- хоёр"


def test_only_one_or_two_distinct_budget_figures_become_a_headline():
    def claim(year, version, value, table="budget_facts"):
        return RowClaim(table, 1, year, version, "amount_100th_mnt", value * 1000 * M, "")

    assert webapp.headline_figures((claim(2026, ORIGINAL, 511), claim(2026, AMENDED, 457))) == [
        ("2026 он · Анх баталсан хууль", "511.0 тэрбум ₮"), ("2026 он · Тодотгосон хууль", "457.0 тэрбум ₮")]
    assert webapp.headline_figures(()) == []
    assert webapp.headline_figures((claim(2026, AMENDED, 457), claim(2026, AMENDED, 308))) == []  # total and a part
    assert webapp.headline_figures(tuple(claim(year, AMENDED, 1) for year in (2024, 2025, 2026))) == []


def test_more_than_three_sources_stay_reachable(monkeypatch):
    from streamlit.testing.v1 import AppTest

    def page():
        from budget_rag import webapp
        webapp._show_sources([f"[Тайлан {i}](https://example.org/{i})" for i in range(5)])

    shown = AppTest.from_function(page).run()
    assert shown.expander[0].label == "Бусад эх сурвалж (2)"
    text = " ".join(block.value for block in shown.markdown)
    assert all(f"https://example.org/{i}" in text for i in range(5))


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index (deploy/)")
def test_the_examples_reach_their_kind_of_answer_without_a_model():
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answers = {q: answer_turn(connection, OFFLINE, q, None) for q in webapp.EXAMPLES + webapp.MORE_EXAMPLES}
    kinds = [(route.kind, answer.topic) for answer, route, _ in answers.values()]
    assert kinds == [("sql", "ministry_budget"), ("sql", "ministry_budget_by_year"), ("glossary", "definition"),
                     ("sql", "top_recipients"), ("sql", "budget_execution"), ("sql", "national_revenue"), ("sql", "coverage")]
    assert all(NO_INFO not in answer.short and answer.sources for answer, _, _ in answers.values())
    assert answers[webapp.EXAMPLES[1]][0].charts


# --- the Overview ----------------------------------------------------------------------------------------------

def test_the_overview_keeps_the_law_and_the_payments_apart(app):
    switch_tab(app, "Тойм")
    tab = app.tabs[0]
    assert [header.value for header in tab.subheader] == [
        "Яамны төсөв хэд вэ?", "Төсөв жил бүр хэрхэн өөрчлөгдсөн бэ?", "Мөнгийг хэн, юунд зарцуулсан бэ?"]
    assert [figure.label for figure in tab.metric] == ["Яамны 2026 оны төсөв", "2026 оны улсын төсөвт эзлэх хувь",
                                                       "2025 онд тайлагнасан төлбөр"]
    assert "бүрэн гүйцэтгэл биш" in tab.info[0].value
    folded = [box.label for box in tab.expander]  # the tables are one click away, under the figures and the charts
    assert {"Оноор харьцуулсан хүснэгт", "2026 оны төсөв, хязгаараас тодотгосон хууль хүртэл",
            "Тайлагнасан төлбөр жил бүрээр"} <= set(folded)
    statuses = next(list(table.value["Төлөв"]) for table in tab.dataframe if "Төлөв" in table.value)
    assert statuses == ["Төсвийн хязгаар (батлагдсан төсөв биш)", "Анх баталсан хууль", "Тодотголын төсөл (батлагдаагүй)",
                        "Тодотгосон хууль — одоо хүчинтэй"]


def test_the_payment_year_changes_only_the_payments(app):
    switch_tab(app, "Тойм")
    before = [figure.value for figure in app.tabs[0].metric]
    year = app.selectbox(key="overview_year")
    assert year.label == "Төлбөрийн тайлангийн он" and year.options == ["2026", "2025", "2024"] and year.value == 2025
    year.set_value(2024).run()
    assert not app.exception
    assert any("2024 онд аль байгууллага" in block.value for block in app.tabs[0].markdown)
    assert [figure.value for figure in app.tabs[0].metric] == before


@pytest.mark.parametrize("view, heading", [
    (webapp.BY_PURPOSE, "юунд зарцуулсан"), (webapp.REPORTING, "тайлан бүрэн ирсэн үү"), (webapp.NOT_SPENDING, "зарлагад тооцоогүй")])
def test_every_payment_view_opens(app, view, heading):
    switch_tab(app, "Тойм")
    app.session_state["overview_view"] = view
    app.run()
    assert not app.exception and any(heading in block.value for block in app.tabs[0].markdown)


# --- «Нягтлах» -------------------------------------------------------------------------------------------------

def listed(app):
    return [item.label for item in app.tabs[2].expander if item.label.startswith("**Музей")]


def test_every_reporting_gap_can_be_reached_once_and_in_order(app, monkeypatch):
    switch_tab(app, "Нягтлах")
    with connect_readonly(Path(webapp.index_path())) as connection:
        expected = [item.title for item in review.reporting_gaps(connection)]
    assert len(expected) == GAPS_2024 + GAPS_2025 and len(listed(app)) == webapp.PAGE
    while any(item.key == "review-more" for item in app.button):
        app.button(key="review-more").click().run()
    assert [label.split("**")[1] for label in listed(app)] == expected and len(set(expected)) == len(expected)
    assert not app.exception and "python -m" not in words(app)  # no terminal command for a citizen


def test_the_gap_year_starts_the_list_again_and_changes_only_it(app):
    switch_tab(app, "Нягтлах")
    app.button(key="review-more").click().run()
    assert len(listed(app)) == 2 * webapp.PAGE
    app.selectbox(key="review_year").set_value(2025).run()
    assert len(listed(app)) == webapp.PAGE and all("— 2025" in label for label in listed(app))
    app.button(key="review-more").click().run()
    assert len(listed(app)) == GAPS_2025 and not any(item.key == "review-more" for item in app.button)
    switch_tab(app, "Тойм")
    assert app.selectbox(key="overview_year").value == 2025  # the Overview's own year is another control


@pytest.mark.parametrize("category", list(webapp.REVIEW_CATEGORIES))
def test_every_review_category_opens(app, category):
    switch_tab(app, "Нягтлах")
    app.session_state["review_category"] = category
    app.run()
    assert not app.exception and app.tabs[2].subheader[0].value == webapp.REVIEW_CATEGORIES[category][0]


def test_an_empty_list_a_missing_source_and_a_failure_are_three_different_things(app, monkeypatch, caplog):
    switch_tab(app, "Нягтлах")
    app.session_state["review_year"] = 2026  # payments of 2026, but no report statuses or execution report
    app.run()
    assert any(box.value.startswith(NO_INFO) for box in app.tabs[2].warning)
    app.session_state["review_category"] = "Алдаатай байж болзошгүй дүн"
    app.run()
    assert any("баталгаа биш" in box.value for box in app.tabs[2].info) and not app.tabs[2].warning

    def fail(connection):
        raise RuntimeError("no such table: secret")

    monkeypatch.setattr(review, "doubtful_payments", fail)
    webapp.st.cache_data.clear()
    app.run()
    assert [box.value for box in app.tabs[2].error] == [webapp.LIST_FAILED] and "secret" not in words(app)


def test_a_gap_says_its_reasons_and_keeps_its_source(index):
    item = review.reporting_gaps(index, 2025)[0]
    assert item.title == "Музей 00 — 2025" and item.summary == "1 сарын тайлан алга" and item.lines


# --- Lazy tabs and responsive charts / tables ------------------------------------------------------------

def test_chat_does_not_load_hidden_tabs_or_repeat_a_question(app, monkeypatch, tmp_path):
    app.button(key="open-ask").click().run()
    from budget_rag.usage import daily

    assert not app.dataframe and not app.selectbox and not app.tabs[2].subheader
    calls = []
    for name in ("overview_tab", "review_tab"):
        monkeypatch.setattr(webapp, name, lambda name=name: calls.append(name))
    app.chat_input[0].set_value(BUDGET).run()
    assert not calls
    switch_tab(app, "Тойм")
    switch_tab(app, "Нягтлах")
    switch_tab(app, webapp.ASK)
    assert calls == ["overview_tab", "review_tab"]
    assert len(app.chat_message) == 2 and "457.5" in app.metric[0].value
    app.chat_input[0].set_value("Анх баталсан нь?").run()
    assert "511.0" in app.chat_message[-1].metric[0].value
    assert daily(tmp_path / "usage.sqlite3")[0]["Асуулт"] == 2


def test_breakdown_button_uses_its_ranking_even_after_another_question(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value("Яамнаас 2026 онд хэнд хамгийн их мөнгө төлсөн бэ?").run()
    app.chat_input[0].set_value(BUDGET).run()
    app.selectbox(key="payment-recipient-1").set_value("Нийлүүлэгч ХХК").run()
    app.button(key="payment-breakdown-1").click().run()
    assert not app.exception
    last = app.session_state["messages"][-1]["text"]
    assert "2026 оны" in last and "1 гүйлгээ" in last and "6,000,000.00 төгрөг" in last
    assert "CSV мөр" in last and "https://shilendans.gov.mn/test?rm=01" in last


def test_filters_and_reporting_page_survive_switching_tabs(app):
    switch_tab(app, "Тойм")
    app.selectbox(key="overview_year").set_value(2024).run()
    app.session_state["overview_view"] = webapp.BY_PURPOSE
    app.run()
    switch_tab(app, "Нягтлах")
    app.selectbox(key="review_year").set_value(2025).run()
    app.button(key="review-more").click().run()
    app.session_state["review_category"] = "Ижил дүнтэй төлбөр"
    app.run()
    switch_tab(app, webapp.ASK)
    switch_tab(app, "Тойм")
    assert app.selectbox(key="overview_year").value == 2024
    assert "2024 онд мөнгийг юунд" in words(app)
    switch_tab(app, "Нягтлах")
    assert "Ижил дүнтэй төлбөр" in app.subheader[0].value
    app.session_state["review_category"] = "Тайлагналт"
    app.run()
    assert app.selectbox(key="review_year").value == 2025
    assert len(listed(app)) == GAPS_2025


def test_ranking_keeps_every_label_and_value_in_order():
    from budget_rag.charts import Chart, ChartRow

    name = "Бусдаар гүйцэтгүүлсэн бусад нийтлэг ажил үйлчилгээний төлбөр хураамж"
    chart = Chart("bars", "Зардал", "Төрөл", ("Зарцуулсан",),
                  (ChartRow(name, (2 * M,)), ChartRow(name, (3 * M,))))
    figure = webapp._chart_figure(chart)
    spec = figure.to_dict()
    assert spec["layer"][0]["mark"]["orient"] == "horizontal"
    points = figure.data.to_dict("records")
    assert [p["text"] for p in points] == [p["text"] for p in chart.points()]
    assert all("\n" in p["name"] and " ".join(p["name"].splitlines()) == name for p in points)
    assert points[0]["bar_y"] < points[1]["top"] < points[1]["bar_y"] < spec["height"]


def test_first_five_and_full_view_use_the_same_adjusted_ranking(monkeypatch):
    from budget_rag import overview

    rows = [{"Төрөл": str(i), overview.PUBLISHED: 2000 - i, overview.COUNT: i + 1,
             overview.DOUBTFUL: 1800 if i == 0 else 0} for i in range(16)]
    figures = []
    monkeypatch.setattr(webapp.st, "altair_chart", lambda fig, **kw: figures.append(fig.data))
    monkeypatch.setattr(webapp.st, "caption", lambda text: None)
    for expanded in (False, True):
        monkeypatch.setattr(webapp.st, "toggle", lambda *a, **kw: expanded)
        webapp._bar_chart(overview.Table(rows), "Төрөл")
    first, full = figures
    assert len(first) == 5 and len(full) == 15 and first.equals(full.head())
    assert full.iloc[-1]["value"] == 0.2 and "200.0 сая" in full.iloc[-1]["text"]
    assert rows[0][overview.PUBLISHED] == 2000


def test_requested_table_precedes_chart_and_preserves_missing_values_and_links():
    from streamlit.testing.v1 import AppTest

    def page():
        from budget_rag import webapp
        from budget_rag.charts import Chart, ChartRow

        chart = Chart("columns", "Төсөв", "Он", ("Анх баталсан хууль", "Тодотгосон хууль"),
                      (ChartRow("2025", (None, 300000000)), ChartRow("2026", (400000000, 0), url="https://example.org")))
        webapp._show_chart(chart, "test", "table")

    shown = AppTest.from_function(page).run()
    assert not shown.exception
    assert [box.label for box in shown.expander] == ["Хүснэгтээр харах", "Графикаар харах"]
    table = shown.dataframe[0]
    assert table.value.iloc[:, 1].isna().tolist() == [True, False]
    assert table.value.iloc[1, 2] == 0 and table.value.iloc[1, 3] == "https://example.org"
    assert table.proto.placeholder == "—"


def test_refreshing_the_index_refreshes_cached_years(index):
    path = index.execute("PRAGMA database_list").fetchone()[2]
    years = webapp._table("years", None, path, 1)
    assert 2026 in years
    with index:
        index.execute("DELETE FROM transactions WHERE report_month LIKE '2026-%'")
    assert webapp._table("years", None, path, 1) == years
    assert 2026 not in webapp._table("years", None, path, 2)


def test_selected_row_keeps_full_name_missing_cell_zero_and_source(monkeypatch):
    from types import SimpleNamespace

    from streamlit.testing.v1 import AppTest

    def page():
        from budget_rag import webapp
        rows = [{"Нэр": "А", "Дүн": 10.0, "Өмнөх": 11.0, "Эх": "https://example.org/a"},
                {"Нэр": "Байгууллагын бүтэн нэр", "Дүн": 0.0, "Өмнөх": None, "Эх": "https://example.org/b"}]
        webapp._responsive_table(rows, "example", link_column="Эх")

    monkeypatch.setattr(webapp.st, "dataframe", lambda *a, **kw: SimpleNamespace(selection=SimpleNamespace(rows=[1])))
    shown = AppTest.from_function(page).run()
    assert not shown.exception
    assert [m.value for m in shown.markdown] == [
        "**Нэр**　Байгууллагын бүтэн нэр", "**Дүн**　0.0", "**Өмнөх**　—"]
    assert shown.get("link_button")[0].proto.url == "https://example.org/b"
