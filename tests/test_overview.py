"""Overview tab figures (overview.py) and the Streamlit app itself (webapp.py), without data/."""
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


def test_yearly_totals_keep_the_published_sum_and_name_what_may_be_wrong(index):
    rows = {row["Он"]: row for row in overview.payments_by_year(index).rows}
    year = rows["2025"]
    assert year["Нийтэлсэн дүн (сая ₮)"] == 6_000_000_000 + 1_210.0  # every published amount is summed
    assert year["Үүнээс алдаатай байж болзошгүй"] == 6_000_000_000
    assert year["Үүнээс код 122005"] == 30.0
    assert year["Үүнээс эргэн төлөгдөх зээл"] == 1_000.0
    assert year["Эдгээрийг хассан дүн"] == 180.0
    assert year["Үүнээс багц доторх шилжүүлэг"] == 100.0
    assert year["Гүйлгээ"] == 7 and year["Төлсөн байгууллага"] == 3  # the balance return is not spending
    assert list(rows) == ["2025", "2024"]
    assert rows["2024"]["Сүүлийн тайлан"] == "2024-02"


def test_partial_years_and_the_scope_of_form_1116_are_stated(index):
    notes = " ".join(overview.payments_by_year(index).notes)
    assert "5 сая төгрөгөөс дээш" in notes and "цалин ороогүй" in notes
    assert "2024 (2024-02 хүртэл)" in notes
    assert "2025 (" not in notes  # December has only a balance return, but it was reported


def test_payers_are_sorted_by_the_published_amount_and_linked_to_shilendans(index):
    rows = overview.payments_by_payer(index, 2025).rows
    assert [row["Төлсөн байгууллага"] for row in rows] == [PHIL["org_name"], MINISTRY["org_name"], SPORT["org_name"]]
    assert rows[0]["Үүнээс алдаатай байж болзошгүй"] == 6_000_000_000
    assert rows[0]["Шилэн данс"].startswith("https://shilendans.gov.mn/")


def test_categories_group_by_economic_code(index):
    rows = overview.payments_by_category(index, 2025).rows
    codes = {row["Ангиллын код"]: row["Нийтэлсэн дүн (сая ₮)"] for row in rows}
    assert codes["122005"] == 30.0 and codes["(бичээгүй)"] == 6_000_000_000 + 1_180.0


def test_report_status_names_missing_months_and_organizations_without_the_form(index):
    table = overview.report_status(index, 2025)
    counts = {row["Төлөв"]: row["Байгууллага-сар"] for row in table.rows}
    assert counts["Тайлан ирүүлсэн"] == 1 and counts["Тайлан ирүүлээгүй"] == 1
    assert "Улсын филармони (01-р сар)" in table.notes[0]
    assert "Маягт 1116 огт нийтлээгүй: Биеийн тамир спортын улсын хороо." in table.notes[1]


def test_non_spending_is_listed_apart(index):
    rows = overview.non_spending(index, 2025).rows
    assert len(rows) == 1 and rows[0]["Дүн (сая ₮)"] == 5.0 and rows[0]["Байгууллага"] == SPORT["org_name"]


def test_ministry_budget_shows_every_status_apart_with_its_share(index):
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
    table = overview.ministry_budget(index, 2026)
    rows = {row["Төлөв"]: row for row in table.rows}
    assert list(rows) == ["анх баталсан хууль", "тодотголын төсөл", "тодотгосон хууль"]
    assert rows["тодотгосон хууль"]["Нийт зардал (сая ₮)"] == 457_548.4
    assert rows["тодотгосон хууль"]["Урсгал зардал"] == 308_756.8
    assert rows["тодотгосон хууль"]["Улсын төсөвт эзлэх хувь"] == "1.91%"
    assert rows["анх баталсан хууль"]["Улсын төсөвт эзлэх хувь"] == "2.23%"
    assert rows["тодотголын төсөл"]["Тайлбар"].endswith("батлагдсан хууль биш")
    assert len(table.sources) == 3


def test_answers_keep_their_line_breaks_in_markdown():
    assert to_markdown("Нийт: 5\n⚠ Анхаар\n\nЭх сурвалж") == "Нийт: 5  \n⚠ Анхаар\n\nЭх сурвалж"
    assert to_markdown("$5 ~ 6") == r"\$5 \~ 6"


@pytest.fixture
def app(index, monkeypatch):
    from streamlit.testing.v1 import AppTest

    path = index.execute("PRAGMA database_list").fetchone()[2]
    index.close()
    monkeypatch.setenv("BUDGET_RAG_INDEX", path)
    monkeypatch.setenv("LLM_PROVIDER", "none")  # never call an LLM from a test
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=60)
    return app.run()


def test_app_starts_with_both_tabs_and_examples(app):
    assert not app.exception
    assert app.title[0].value == TITLE
    assert [tab.label for tab in app.tabs] == ["Асуулт хариулт", "Тойм"]
    assert any(button.label == "Яамны 2026 оны төсөв хэд вэ?" for button in app.button)
    assert len(app.dataframe) >= 4  # overview tables


def test_app_answers_a_question_with_sql_and_shows_how(app):
    app.chat_input[0].set_value("2025 онд Шүтээн уул ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?").run()
    assert not app.exception
    texts = [block.value for message in app.chat_message for block in message.markdown]
    assert any("Шүтээн уул ХХК" in text and "нийлбэр" in text for text in texts)
    assert any(caption.value == "Тоог урьдчилан бичсэн SQL асуулгаар тооцов" for caption in app.caption)


def test_app_reads_a_latin_question(app):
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
    assert result["hidden_registers"] == 1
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
