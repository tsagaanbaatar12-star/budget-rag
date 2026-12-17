"""Overview tab figures (overview.py) and the Streamlit app itself (webapp.py), without data/."""
from collections import Counter
from pathlib import Path

import pytest

from budget_rag import overview
from budget_rag.sql_answers import MINISTER
from budget_rag.webapp import TITLE, to_markdown

from conftest import MINISTRY, org, tx

SPORT = org(33429, "Биеийн тамир спортын улсын хороо", "Спортын салбар")
PHIL = org(42217, "Улсын филармони")
ORGS = [MINISTRY, SPORT, PHIL]
ROWS = [
    tx("2025-03", "100000000.00", "БТСУХороо", org_id=4076),           # internal transfer to the committee
    tx("2025-03", "10000000.00", "Сангийн яам", org_id=4076),
    tx("2025-04", "50000000.00", "Шүтээн уул ХХК", org_id=33429),
    tx("2025-04", "20000000.00", "Шүтээн уул ХХК", org_id=42217),
    tx("2025-05", "6000000000000000.00", "Шүтээн уул ХХК", org_id=42217),  # impossible: 6 quadrillion
    tx("2025-05", "30000000.00", "Сангийн яам", org_id=33429, econ_code="122005"),
    tx("2025-06", "1000000000.00", "ХААН банк", org_id=42217, description="Эргэн төлөгдөх хөнгөлөлттэй зээл"),
    tx("2025-12", "5000000.00", "Төрийн сан", org_id=33429, description="Үлдэгдэл төвлөрүүлэв"),
    tx("2024-02", "7000000.00", "Шүтээн уул ХХК", org_id=4076),
]
MONTHS = [(4076, "2025-01", "submitted"), (4076, "2025-02", "empty"), (42217, "2025-01", "missing"),
          (33429, "2025-01", "no_form")]


@pytest.fixture
def index(load_transactions):
    return load_transactions(ROWS, orgs=ORGS, months=MONTHS)


def test_yearly_totals_lead_without_doubtful_amounts_and_keep_the_published_sum_in_details(index):
    table = overview.payments_by_year(index)
    rows = {row["Он"]: row for row in table.rows}
    assert list(rows) == ["2025", "2024"]
    assert rows["2025"]["Тайлагнасан төлбөр (тэрбум ₮)"] == 1.2  # 1,210M: 122005 and the loan stay counted
    assert rows["2025"][overview.COUNT] == 7 and rows["2025"]["Байгууллагын тоо"] == 3  # a balance return is not spending
    notes = " ".join(table.notes)
    assert "2025 онд 6,000,000.0 тэрбум ₮" in notes and "«Дэлгэрэнгүй»" in notes  # named, not hidden
    assert "хүлээн авсан санхүүжилт" in notes and "буцааж төлөгдөх зээл" in notes

    details = {row["Он"]: row for row in table.details.rows}
    year = details["2025"]
    assert year[overview.PUBLISHED] == 6_000_000_000 + 1_210.0  # every published amount is summed
    assert year[overview.DOUBTFUL] == 6_000_000_000
    assert year[overview.FINANCING] == 30.0
    assert year[overview.LOAN] == 1_000.0
    assert year[overview.WITHOUT] == 180.0
    assert year[overview.INTERNAL] == 100.0
    assert overview.COUNT not in year  # counts and the period are in the table above, not repeated


def test_partial_years_and_the_scope_of_form_1116_are_stated(index):
    table = overview.payments_by_year(index)
    periods = {row["Он"]: row["Хугацаа"] for row in table.rows}
    assert periods == {"2025": "1–12 сар", "2024": "1–2 сар (бүтэн биш)"}  # December 2025: a balance return only
    notes = " ".join(table.notes)
    assert "5 сая төгрөгөөс бага" in notes and "цалин" in notes
    assert overview.FORM_1116_NOTE in table.notes
    assert not any("1116" in note or "122005" in note.split("(")[0] for note in table.notes)  # no form numbers up front


def test_headline_figures_name_the_law_in_force_and_the_newest_full_year(index):
    _insert_budget(index)
    figures = {figure.label: figure for figure in overview.key_figures(index)}
    budget = figures["Яамны 2026 оны төсөв"]
    assert budget.value == "457.5 тэрбум ₮"
    assert budget.note == "тодотгосон хууль, 2026-10-16. Анх баталсан хууль: 511.0 тэрбум ₮"  # both laws shown
    assert figures["2026 оны улсын төсөвт эзлэх хувь"].value == "1.91%"
    payments = figures["2025 онд тайлагнасан төлбөр"]  # 2024 ends in February: not a full year
    assert payments.value == "1.2 тэрбум ₮" and "Бичилтийн алдаа бололтой дүнг хассан" in payments.note


def test_payers_are_sorted_by_the_published_amount_and_linked_to_shilendans(index):
    rows = overview.payments_by_payer(index, 2025).rows
    assert [row["Төлсөн байгууллага"] for row in rows] == [PHIL["org_name"], MINISTRY["org_name"], SPORT["org_name"]]
    assert rows[0][overview.DOUBTFUL] == 6_000_000_000
    assert rows[0]["Шилэн данс"].startswith("https://shilendans.gov.mn/")


def test_categories_group_by_economic_code(index):
    rows = overview.payments_by_category(index, 2025).rows
    codes = {row["Ангиллын код"]: row for row in rows}
    assert codes["122005"][overview.PUBLISHED] == 30.0
    assert codes["(бичээгүй)"][overview.PUBLISHED] == 6_000_000_000 + 1_180.0
    assert codes["(бичээгүй)"]["Зориулалт"] == "(код бичээгүй)"


def test_economic_codes_written_in_the_name_column_are_merged_and_named_from_form_1590(load_transactions):
    from conftest import execution_row

    rows = [tx("2025-03", "10000000.00", "А ХХК", org_id=4076, econ_code="210801",
               econ_name="Бусад нийтлэг АҮТХураамж"),
            tx("2025-03", "20000000.00", "Б ХХК", org_id=4076, econ_code="70702", econ_name="210801"),
            tx("2025-03", "30000000.00", "В ХХК", org_id=4076, econ_code="71702/80101/0000/210801",
               econ_name="Бусад нийтлэг АҮТХураамж"),
            tx("2025-03", "40000000.00", "Г ХХК", org_id=4076, econ_code="",
               econ_name="Бараа үйлчилгээний бусад зардал"),
            tx("2025-03", "5000000.00", "Д ХХК", org_id=4076, econ_code="300015", econ_name="Нэр данс зөрүү")]
    official = "Бусдаар гүйцэтгүүлсэн бусад нийтлэг ажил үйлчилгээний төлбөр хураамж"
    index = load_transactions(rows, orgs=[MINISTRY],
                              execution=[execution_row(4076, 2025, 1, "210801", "60000000", name=official)])
    table = overview.payments_by_category(index, 2025)
    by_code = {row["Ангиллын код"]: row for row in table.rows}
    assert by_code["210801"][overview.PUBLISHED] == 60.0 and by_code["210801"]["Зориулалт"] == official
    assert by_code["(бичээгүй)"]["Зориулалт"] == "(код бичээгүй)"  # not the name of one of its rows
    assert by_code["300015"]["Зориулалт"] == "Нэр данс зөрүү"
    assert any(note.startswith("«Нэр данс зөрүү»") for note in table.notes)
    assert overview.econ_key("2109", "210901") == "210901" and overview.econ_key("80101", "Цалин") == "80101"


def test_report_status_names_missing_months_and_organizations_without_the_form(index):
    table = overview.report_status(index, 2025)
    counts = {row["Төлөв"]: row["Сарын тайлан"] for row in table.rows}
    assert counts["Тайлан ирүүлсэн"] == 1 and counts["Тайлан ирүүлээгүй"] == 1
    assert "Улсын филармони (01-р сар)" in table.notes[1]
    assert "(маягт 1116) огт нийтлээгүй: Биеийн тамир спортын улсын хороо." in table.notes[2]


def test_non_spending_is_listed_apart_by_kind_and_by_organization(index):
    table = overview.non_spending(index, 2025)
    assert table.rows == [{"Төрөл": "Үлдэгдэл буцаалт", "Байгууллага": 1, "Гүйлгээ": 1, "Дүн (сая ₮)": 5.0}]
    assert "«Үлдэгдэл буцаалт»: ашиглаагүй мөнгийг" in " ".join(table.notes)
    assert table.details.rows[0]["Байгууллага"] == SPORT["org_name"]


def _insert_budget(index) -> None:
    """The 2026 figures of the ministry (budget_facts) and of the state budget law (national_budget)."""
    facts = [("анх баталсан хууль", "нийт зардал", 510_969.7, "2025-11-12"),
             ("тодотголын төсөл", "нийт зардал", 456_810.9, "2026-08-20"),
             ("тодотгосон хууль", "нийт зардал", 457_548.4, "2026-10-16"),
             ("тодотгосон хууль", "урсгал зардал", 308_756.8, "2026-10-16")]
    with index:
        for i, (status, measure, amount, as_of) in enumerate(facts):
            index.execute("INSERT INTO budget_facts (source_row, status, agency, fiscal_year, measure, "
                          "amount_100th_mnt, source_url, as_of, note) VALUES (?, ?, ?, 2026, ?, ?, ?, ?, '')",
                          (i, status, MINISTER.replace(",", ""), measure, round(amount * 100_000_000),
                           f"https://example.test/{i}", as_of))
        for status, ministry, total in (("анх баталсан хууль", 510_969.7, 22_885_159.5),
                                        ("тодотгосон хууль", 457_548.4, 23_950_824.8)):
            index.execute("INSERT INTO national_budget VALUES (2026, ?, '', '6.1', 31, ?, '', 0, ?, '')",
                          (status, MINISTER, round(ministry * 100_000_000)))
            index.execute("INSERT INTO national_budget VALUES (2026, ?, '', '7', 0, '', '', 0, ?, '')",
                          (status, round(total * 100_000_000)))


def test_the_next_years_enacted_budget_is_a_headline_compared_with_the_law_in_force(index):
    _insert_budget(index)
    assert not [figure for figure in overview.key_figures(index) if figure.kind == "next"]  # no 2027 law: nothing said
    with index:
        for article, governor, amount in (("6.1", overview.MINISTER, 770_700), ("7", "", 30_000_000)):
            index.execute("INSERT INTO national_budget VALUES (2027, 'анх баталсан хууль', '2026-11-13', ?, 0, ?, '', 0, ?, "
                          "'https://example.org/2027')", (article, governor, amount * 100_000_000))
    [figure] = [figure for figure in overview.key_figures(index) if figure.kind == "next"]
    assert (figure.label, figure.value) == ("Яамны 2027 оны төсөв", "770.7 тэрбум ₮")
    assert figure.note.startswith("анх баталсан хууль, 2026-11-13. 2026 оны тодотгосон хуулийн дүнгээс 68.4 хувиар их")


def test_ministry_budget_shows_every_status_apart_with_its_share(index):
    _insert_budget(index)
    table = overview.ministry_budget(index, 2026)
    rows = {row["Төлөв"]: row for row in table.rows}
    amended = "Тодотгосон хууль — одоо хүчинтэй"
    assert list(rows) == ["Анх баталсан хууль", "Тодотголын төсөл (батлагдаагүй)", amended]
    assert rows[amended]["Нийт (тэрбум ₮)"] == 457.5
    assert rows[amended]["Урсгал (тэрбум ₮)"] == 308.8
    assert rows[amended]["Улсын төсөвт эзлэх хувь"] == "1.91%"
    assert rows["Анх баталсан хууль"]["Улсын төсөвт эзлэх хувь"] == "2.23%"
    assert len(table.sources) == 3


def test_answers_keep_their_line_breaks_in_markdown():
    assert to_markdown("Нийт: 5\n⚠ Анхаар\n\nЭх сурвалж") == "Нийт: 5  \n⚠ Анхаар\n\nЭх сурвалж"
    assert to_markdown("$5 ~ 6") == r"\$5 \~ 6"


@pytest.fixture
def app(index, monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    path = index.execute("PRAGMA database_list").fetchone()[2]
    index.close()
    monkeypatch.setenv("BUDGET_RAG_INDEX", path)
    monkeypatch.setenv("LLM_PROVIDER", "none")  # never call an LLM from a test
    monkeypatch.setenv("BUDGET_RAG_USAGE", str(tmp_path / "usage.sqlite3"))  # never data/usage
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=60)
    return app.run()


def test_app_starts_with_its_tabs_and_examples(app):
    assert not app.exception
    assert app.title[0].value == TITLE
    assert [tab.label for tab in app.tabs] == ["Тойм", "AI-с асуух", "Нягтлах"]
    assert len(app.dataframe) >= 2  # overview tables: payments by year, by organization
    assert [metric.label for metric in app.metric] == ["2025 онд тайлагнасан төлбөр"]  # no budget law in the test index
    app.button(key="open-ask").click().run()
    assert any(button.label == "Яамны 2026 оны төсөв хэд вэ?" for button in app.button)
    assert not app.dataframe
    app.session_state["main_tab"] = "Нягтлах"
    app.run()
    review_tab = app.tabs[2]
    assert "зөрчил тогтоосон гэсэн үг **биш**" in review_tab.info[0].value  # rule 4, said first
    assert [header.value for header in review_tab.subheader] == ["Тайлагналт дутуу байж болзошгүй байгууллагууд"]


def test_app_answers_a_question_from_the_tables_without_jargon(app, tmp_path):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value("2025 онд Шүтээн уул ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?").run()
    assert not app.exception
    from budget_rag.usage import daily

    [today] = daily(tmp_path / "usage.sqlite3")
    assert (today["Асуулт"], today["Хүснэгтээс"], today["«Санд алга»"]) == (1, 1, 0)  # counted ...
    assert "Шүтээн".encode() not in (tmp_path / "usage.sqlite3").read_bytes()      # ... the text is not kept
    texts = [block.value for message in app.chat_message for block in message.markdown]
    assert any("Шүтээн уул ХХК" in text and "нийлбэр" in text for text in texts)
    assert not any("SQL" in caption.value for caption in app.caption)  # means nothing to a citizen
    # the short answer first, the exact figures and caveats folded under "Дэлгэрэнгүй"
    [details] = [expander for expander in app.expander if expander.label == "Дэлгэрэнгүй"]
    assert any("Бүрэн хариулт (яг дүнгээр)" in block.value for block in details.markdown)


def test_app_reads_a_latin_question(app):
    app.button(key="open-ask").click().run()
    app.chat_input[0].set_value("Yamnii 2025 ond hed tulsun be?").run()
    texts = [block.value for message in app.chat_message for block in message.markdown]
    assert any(text.startswith("Таны асуултыг ингэж ойлголоо") for text in texts)


def test_public_index_copy_hides_citizen_register_hashes(index, tmp_path):
    from budget_rag.db import publish_index

    with index:
        index.execute("UPDATE transactions SET recipient_id = 'person:0123456789ab' WHERE id = (SELECT MIN(id) FROM transactions)")
    source = Path(index.execute("PRAGMA database_list").fetchone()[2])
    index.close()
    result = publish_index(source, tmp_path / "public" / "index.sqlite3")
    assert result["hidden_registers"] == 1 and result["private_rows"] >= 1
    raw = (tmp_path / "public" / "index.sqlite3").read_bytes()
    assert b"person:0123456789ab" not in raw and b"person:hidden" in raw
    assert b"person:0123456789ab" in source.read_bytes()  # the local index is unchanged


def test_the_server_uses_the_public_copy_when_there_is_no_local_index(monkeypatch, tmp_path):
    from budget_rag import webapp

    monkeypatch.delenv("BUDGET_RAG_INDEX", raising=False)
    monkeypatch.setattr(webapp, "INDEX_PATH", tmp_path / "missing.sqlite3")
    monkeypatch.setattr(webapp, "PUBLIC_INDEX_PATH", tmp_path / "public.sqlite3")
    assert webapp.index_path() == tmp_path / "public.sqlite3"


def test_settings_come_from_streamlit_secrets_on_the_server(monkeypatch):
    import os

    from budget_rag import webapp

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "none")  # an existing setting is not overwritten
    monkeypatch.setattr(webapp.st, "secrets", {"GEMINI_API_KEY": "from-secrets", "LLM_PROVIDER": "gemini"})
    webapp.load_secrets()
    assert os.environ["GEMINI_API_KEY"] == "from-secrets" and os.environ["LLM_PROVIDER"] == "none"
    monkeypatch.delenv("GEMINI_API_KEY")


def test_cut_names_are_completed_and_short_forms_written_out():
    variants = Counter({"Бараа үйлчилгээний бусад зарда": 5, "Бараа үйлчилгээний бусад зардал": 1})
    assert overview.readable_name("Бараа үйлчилгээний бусад зарда", variants) == "Бараа үйлчилгээний бусад зардал"
    assert overview.readable_name("Бусад нийтлэг АҮТХураамж", Counter()) == "Бусад нийтлэг ажил үйлчилгээний төлбөр хураамж"
    assert overview.readable_name("Төрөөс иргэдэд олгох тэт, урам", Counter()) == "Төрөөс иргэдэд олгох тэтгэмж, урамшуулал"
    # a short name is a whole word, not a cut one
    assert overview.readable_name("Түрээс", Counter({"Түрээсийн төлбөр": 3})) == "Түрээс"


def test_optional_answer_like_is_saved_once_and_shown_in_usage(app, tmp_path, monkeypatch):
    from budget_rag import usage

    app.query_params["usage"] = "1"
    app.button(key="open-ask").click().run()
    question = "2025 онд Шүтээн уул ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?"
    app.chat_input[0].set_value(question).run()
    path = tmp_path / "usage.sqlite3"
    assert usage.like_statistics(path)["days"] == []
    like = next(button for button in app.chat_message[-1].button if button.label == "Хариулт тустай байсан")
    assert not like.disabled
    saved = usage.record_like
    monkeypatch.setattr(usage, "record_like", lambda route, topic: False)
    like.click().run()
    like = next(button for button in app.chat_message[-1].button if button.label == "Хариулт тустай байсан")
    assert not like.disabled and usage.like_statistics(path)["days"] == []
    assert any("Дахин дарж болно" in item.value for item in app.chat_message[-1].caption)

    monkeypatch.setattr(usage, "record_like", saved)
    like.click().run()
    assert not app.exception
    assert next(button for button in app.chat_message[-1].button if button.label == "Үнэлгээ хадгалагдсан").disabled
    assert next(metric for metric in app.metric if metric.label == "Нийт 👍").value == "1"

    app.chat_input[0].set_value(question).run()
    assert not next(button for button in app.chat_message[-1].button if button.label == "Хариулт тустай байсан").disabled
    next(button for button in app.button if button.label == "Чатыг цэвэрлэх").click().run()
    assert not app.chat_message
    assert usage.like_statistics(path)["days"] == [{"Өдөр": usage.today(), "Таалагдсан": 1}]
    assert "Шүтээн".encode() not in path.read_bytes()
