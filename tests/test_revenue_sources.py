"""Where the budget's money comes from (sql_answers._revenue_sources_answer), the state budget's taxes computed
from two NSO tables (_state_tax_estimate), the local budget table (national_revenue.parse_local_text) and the
2023 predecessors of the ministry (PREDECESSORS). Amounts are in million MNT, as the sources print them."""
import json

import pytest

from budget_rag import budget_law, ingestion, national_revenue
from budget_rag.db import connect
from budget_rag.national_revenue import LOCAL_LABELS, LOCAL_TABLE_ID, parse_local_text
from budget_rag.routing import mentions_ministry, route_question
from budget_rag.sql_answers import MINISTER, _state_tax_estimate, answer_sql
from test_national_budget import AMENDMENT_NOTE, URL, _only_in_force, _version, law_page
from test_national_revenue import TABLE, nso_json

# year -> local code -> million MNT. 2025: income tax 200 of the consolidated 380 went to local budgets.
LOCAL = {"2024": {"2": 150.0, "3": 150.0}, "2025": {"2": 200.0, "3": 200.0}}


def local_json(table: dict[str, dict[str, float]] = LOCAL, labels: dict[str, str] = LOCAL_LABELS) -> str:
    codes = sorted(labels, key=int)
    years = list(table)
    return json.dumps({
        "version": "2.0", "class": "dataset", "updated": "2026-08-21T00:00:00Z",
        "id": ["Үзүүлэлт", "Он"], "size": [len(codes), len(years)],
        "dimension": {
            "Үзүүлэлт": {"category": {"index": {c: i for i, c in enumerate(codes)}, "label": labels}},
            "Он": {"category": {"index": {str(i): i for i in range(len(years))},
                                "label": {str(i): year for i, year in enumerate(years)}}},
        },
        "extension": {"px": {"tableid": LOCAL_TABLE_ID}},
        "value": [table[year].get(code) for code in codes for year in years],
    }, ensure_ascii=False)


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Laws ({year: page}), the NSO tables and form 1590 lines -> an open connection with every table loaded."""

    def _load(laws: dict[int, str] | None = None, *, revenue: str | None = None, local: str | None = None,
              execution: list[tuple] = ()):
        registered = {}
        for year, page in (laws or {2026: law_page()}).items():
            path = tmp_path / f"law_{year}.html"
            path.write_text(page, encoding="utf-8")
            registered[year] = (path, URL)
        monkeypatch.setattr(budget_law, "BUDGET_LAWS", registered)
        saved = tmp_path / "nso.json"
        saved.write_text(revenue or nso_json(), encoding="utf-8")
        monkeypatch.setattr(national_revenue, "SAVED_FILE", saved)
        saved_local = tmp_path / "nso_local.json"
        saved_local.write_text(local or local_json(), encoding="utf-8")
        monkeypatch.setattr(national_revenue, "LOCAL_SAVED_FILE", saved_local)
        connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
        with connection:
            ingestion._load_national_budget(connection)
            ingestion._load_national_revenue(connection)
            ingestion._load_local_revenue(connection)
            connection.executemany(
                "INSERT INTO budget_execution(org_id, year, report_month, line_no, account, econ_code, econ_name, "
                "is_detail, account_check, approved_year_100th_mnt, executed_100th_mnt, source_url) "
                "VALUES (?, ?, ?, ?, ?, '', ?, 0, 'unchecked', 0, ?, '')", execution)
        return connection

    return _load


def ask(connection, question: str):
    route = route_question(question)
    assert route.dataset == "revenue_sources", route
    return answer_sql(connection, "revenue_sources", question)


# --- routing ---

@pytest.mark.parametrize("question", [
    "Яамны төсөв хэний халааснаас бүрддэг вэ?",
    "Монгол Улсын төсвийн орлого хаанаас бүрддэг вэ?",
    "Музейн санхүүжилт хаанаас ирдэг вэ?",
    "Улсын төсөв юунаас бүрддэг вэ?",
    "Яамны төсвийн эх үүсвэр юу вэ?",
])
def test_where_the_money_comes_from_goes_to_its_template(question):
    assert route_question(question).dataset == "revenue_sources"


@pytest.mark.parametrize("question", [
    "Яамд төлсөн мөнгө хаанаас бүрддэг вэ?",      # a payment question
    "Яамны төсөв хэд вэ?",                         # no "where from"
    "Яамны 2025 оны төлбөр хаанаас гарсан бэ?",   # no budget/revenue word
])
def test_other_questions_do_not(question):
    assert route_question(question).dataset != "revenue_sources"


def test_distribution_among_ministries_is_the_law_not_a_document_search():
    route = route_question("Улсын төсөв яамдад хэрхэн хуваарилагддаг вэ?")
    assert (route.kind, route.dataset) == ("sql", "national")
    assert not mentions_ministry("Улсын төсөв яамдад хэрхэн хуваарилагддаг вэ?")  # "яамд" = ministries in general
    assert mentions_ministry("Яамны төсөв хэд вэ?") and mentions_ministry("Яаманд хэд хуваарилсан бэ?")


# --- the local budget table ---

def test_the_local_table_is_read_by_year_and_its_labels_are_checked():
    rows = {(r.year, r.code): r for r in parse_local_text(local_json())}
    assert str(rows[(2025, "3")].amount_million) == "200.0" and rows[(2025, "3")].updated == "2026-08-21"
    assert (2025, "15") not in rows  # an empty cell
    with pytest.raises(ValueError, match="өөрчлөгдсөн"):
        parse_local_text(local_json(labels={**LOCAL_LABELS, "3": "Хүн амын орлогын албан татвар"}))
    with pytest.raises(ValueError, match=LOCAL_TABLE_ID):
        parse_local_text(local_json().replace(LOCAL_TABLE_ID, "DT_NSO_0800_001V1"))


# --- the state budget's taxes: consolidated - social insurance - local ---

def test_the_state_part_of_each_tax_is_the_consolidated_minus_the_local_part(load):
    estimate = _state_tax_estimate(load(), 2025)
    # 2025-12: tax 880 - social insurance 150 - local taxes 200 = 530; VAT 320, income 380 - 200, royalties 30
    assert estimate["state"] == 530 * 100_000_000
    assert [(line["code"], line["state"] // 100_000_000) for line in estimate["lines"]] == [
        ("14", 320), ("7", 180), ("33", 30)]
    assert estimate["other"] == 0
    assert _state_tax_estimate(load(), 2026) is None  # 2026 has no whole year in either table


def test_a_rounding_difference_is_not_an_error_but_a_larger_local_part_is(load):
    table = {"2025-12": {**TABLE["2025-12"], "6": 890.0, "12": 10.0}}
    # the local table rounds property tax to 10.1 (wholly local): counted as 10.0
    rounded = load(revenue=nso_json(table),
                   local=local_json({"2025": {"2": 210.0, "3": 200.0, "13": 10.1}}))
    estimate = _state_tax_estimate(rounded, 2025)
    assert estimate and next(line for line in estimate["lines"] if line["code"] == "12")["state"] == 0
    wrong = load(local=local_json({"2025": {"2": 500.0, "3": 500.0}}))  # local income tax 500 > the whole 380
    assert _state_tax_estimate(wrong, 2025) is None


# --- the answer ---

FORM_1590 = [  # (org, year, month, line, account, name, executed in hundredths)
    (1, 2026, "2026-11", 1, "A", "НИЙТ ОРЛОГО БА ТУСЛАМЖИЙН ДҮН", 100 * 100_000_000),
    (1, 2026, "2026-11", 2, "A", "Төсвөөс санхүүжих", 99 * 100_000_000),
    (1, 2026, "2026-11", 3, "A", "Төсвөөс санхүүжих", 99 * 100_000_000),  # a repeated line counts once
    (2, 2026, "2026-10", 1, "B", "НИЙТ ОРЛОГО БА ТУСЛАМЖИЙН ДҮН", 50 * 100_000_000),
    (2, 2026, "2026-10", 2, "B", "Төсвөөс санхүүжих", 50 * 100_000_000),
    (3, 2026, "2026-11", 1, "C", "Төсвөөс санхүүжих", 7 * 100_000_000),  # no total line: left out
]


def test_the_ministry_question_starts_with_the_ministry_and_labels_every_figure(load):
    result = ask(load(execution=FORM_1590), "Яамны төсөв хэний халааснаас бүрддэг вэ?")
    short = result.summary.splitlines()
    assert short[0] == "Монгол Улсын 2026 оны төсвийн тухай хууль (тодотгосон хууль, 2026-10-16):"
    # 6.1: 50,000; its own revenue (article 3) 1,000 = 2.00%; the rest 98.00% from the common pool
    assert short[1].startswith("Яамны багцын төсөв **50.0 тэрбум төгрөг** (6.1-р зүйл). Харьяа байгууллагууд нь "
                               "өөрийн орлогоор 1.0 тэрбум төгрөг (2.00%)")
    assert "Бусад **98.00%** нь улсын төсвийн нийтлэг сангаас" in short[1]
    assert "орлогын 99.33% нь төсвөөс санхүүжилт" in short[1]  # (99 + 50) / (100 + 50), form 1590
    # 7: 970,000; 4: 900,000 -> 92.78% from revenue, 70,000 = 7.22% not covered
    assert "92.78% нь тэнцвэржүүлсэн орлогоор" in short[2] and "7.22% (70.0 тэрбум төгрөг)" in short[2]
    # names with commas of their own are a list, and a blank line ends it (Markdown)
    assert short[3:6] == ["Орлогыг хамгийн их төвлөрүүлдэг (3-р зүйл, төлөвлөгөө):", "- Татварын ерөнхий газар: 59.94%",
                          "- Гаалийн ерөнхий газар: 39.96%"]
    taxes = next(i for i, line in enumerate(short) if line.startswith("Улсын төсөвт орсон татвар"))
    assert short[taxes - 1] == ""
    assert short[taxes] == ("Улсын төсөвт орсон татвар төрлөөр (2025 оны гүйцэтгэл, тооцоолсон, ойролцоо): нэмэгдсэн "
                            "өртгийн албан татвар 60.38%, орлогын албан татвар 33.96%, ашигт малтмалын нөөц ашигласны "
                            "төлбөр 5.66%. 2026 оных жилээр гараагүй.")
    assert short[-2:] == ["- Сангийн сайд: 30.93%", f"- {MINISTER} (яамны багц): 5.15%"]  # 3rd: named once
    assert "уул уурхайн компаниуд" in result.text  # who pays, from the fixed list
    assert any("нэг нийтлэг сан" in caveat for caveat in result.caveats)
    assert any("орлогын албан татвар 52.63%" in caveat for caveat in result.caveats)  # 200 / 380 went local
    assert URL in result.source_lines[0] and any(LOCAL_TABLE_ID in line for line in result.source_lines)


def test_a_national_question_starts_with_the_state_budget(load):
    result = ask(load(), "Монгол Улсын төсвийн орлого хаанаас бүрддэг вэ?")
    short = result.summary.splitlines()
    assert short[1].startswith("Улсын төсвийн зарлага **970.0 тэрбум төгрөг**")
    assert short[-1].startswith("Яамны багцын төсөв")
    assert "маягт 1590" not in result.summary  # no form 1590 lines loaded: nothing said about them


def test_the_national_revenue_answer_gives_the_state_budgets_taxes_not_the_consolidated_ones(load):
    question = "Улсын төсвийн орлогыг хэн бүрдүүлдэг вэ?"
    assert route_question(question).dataset == "national"
    result = answer_sql(load(), "national", question)
    assert "Улсын төсөвт орсон татвар төрлөөр (2025 оны гүйцэтгэл, тооцоолсон, ойролцоо" in result.summary
    assert "Нэгдсэн төсвийн татварын орлого" not in result.summary  # social insurance 150 of 880 is not the state's
    assert "Татварын орлого" in result.text  # the consolidated table stays in the details
    assert sum(LOCAL_TABLE_ID in line for line in result.source_lines) == 1


def test_financing_does_not_pick_the_first_enacted_law(load):
    """"санхүүжилт" contains "анх" (as first enacted): only the word "анх" itself picks that version."""
    connection = load()
    assert "**50.0 тэрбум төгрөг**" in ask(connection, "Музейн санхүүжилт хаанаас ирдэг вэ?").summary
    assert "**60.0 тэрбум төгрөг**" in ask(connection, "Анх баталсан төсөв хаанаас бүрддэг вэ?").summary


def test_a_first_enacted_law_that_is_not_published_is_said_to_be_missing(load):
    """2023-2025: legalinfo has the amended text only; before, the amended figures came without a word."""
    page = _only_in_force(_version(("40,000.0", "25,000.0", "15,000.0"), "960,000.0", AMENDMENT_NOTE))
    connection = load({2023: page.replace(MINISTER, "Соёлын сайд"), 2025: page})
    for question in ("2025 онд анх баталсан төсөв хаанаас бүрддэг вэ?", "2025 онд анх баталсан яамны төсөв юунаас бүрддэг вэ?"):
        result = ask(connection, question)
        assert result.summary.startswith("2025 оны анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй")
        assert "**40.0 тэрбум төгрөг**" in result.summary and "(тодотгосон хууль, " in result.summary
    before = answer_sql(connection, "budget", "2023 онд анх баталсан яамны төсөв хэд вэ?")
    assert before.summary.startswith("2023 оны анх баталсан хуулийн текст") and "Соёлын сайд" in before.summary
    plain = answer_sql(connection, "budget", "2023 онд яамны төсөв хэд вэ?")
    assert "одоогийн санд алга" not in plain.summary


def test_the_same_nso_table_and_month_is_cited_once(load):
    question = "{} онд улсын төсвийн орлогыг хэн бүрдүүлдэг вэ?"

    def cited(connection, year):
        lines = answer_sql(connection, "national", question.format(year)).source_lines
        return [line for line in lines if "DT_NSO_0800_002V1" in line]

    connection = load({2025: law_page(), 2026: law_page()}, revenue=nso_json({**TABLE, "2024-12": TABLE["2025-12"]}))
    assert len(cited(connection, 2025)) == 1  # the table by type and the estimate both use 2025-12
    assert len(cited(connection, 2026)) == 2  # 2026 so far, and the estimate's 2025-12
    connection.execute("DELETE FROM local_revenue WHERE year = 2025")  # the estimate falls back to 2024
    assert len(cited(connection, 2025)) == 2  # another month: both stay


def test_a_year_without_a_law_says_so(load):
    result = ask(load(), "2022 онд яамны төсөв хаанаас бүрдсэн бэ?")
    assert result.text.startswith("2022 оны улсын төсвийн хуулийн мэдээлэл одоогийн санд алга. Санд 2026 оных бий.")


# --- 2023: before the ministry existed ---

def predecessor_page() -> str:
    return law_page().replace(MINISTER, "Соёлын сайд")


def test_2023_names_the_predecessors_apart(load):
    connection = load({2023: predecessor_page(), 2026: law_page()})
    budget = answer_sql(connection, "budget", "Яамны 2023 оны төсөв хэд вэ?")
    assert "2023 онд яам одоогийн бүтцээрээ байгаагүй" in budget.summary
    assert "- Соёлын сайд: **50.0 тэрбум төгрөг**" in budget.summary
    assert "нэг дүн болгон нэмээгүй" in budget.summary
    by_year = answer_sql(connection, "budget", "Яамны төсөв жил бүр хэд байсан бэ?")
    lines = by_year.summary.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("- 2023: яам одоогийн бүтцээрээ байгаагүй."))
    assert lines[first + 1] == "  - Соёлын сайд: 50.0 тэрбум төгрөг"
    assert not any("өмнөх оноос" in line for line in lines if line.startswith("- 2026"))  # never vs. a predecessor
    sources = ask(connection, "2023 онд яамны төсөв хаанаас санхүүждэг байсан бэ?")
    assert ("2023 онд яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан, хоёулаа улсын төсвөөс "
            "санхүүждэг:\n- Соёлын сайд: 50.0 тэрбум төгрөг\n") in sources.summary


# --- no semicolons in what citizens read (owner, 2026-12-11: they look like an error) ---

@pytest.mark.parametrize(("dataset", "question"), [
    ("revenue_sources", "Яамны төсөв хаанаас бүрддэг вэ?"),
    ("revenue_sources", "Улсын төсөв юунаас бүрддэг вэ?"),
    ("revenue_sources", "Анх баталсан төсөв хаанаас бүрддэг вэ?"),
    ("revenue_sources", "2023 онд яамны төсөв хаанаас бүрддэг вэ?"),
    ("national", "Улсын төсвийн орлогыг хэн бүрдүүлдэг вэ?"),
    ("national", "2023 онд улсын төсөв хэд вэ?"),
    ("budget", "Яамны 2023 оны төсөв хэд вэ?"),
    ("budget", "Яамны төсөв жил бүр хэд байсан бэ?"),
    ("coverage", "Таны санд ямар мэдээлэл байна?"),
])
@pytest.mark.parametrize("with_local_taxes", [True, False])  # False: the consolidated taxes are shown instead
def test_the_answers_have_no_semicolons(load, dataset, question, with_local_taxes):
    execution = FORM_1590 + [(org, 2023, "2023-12", *rest) for org, _, _, *rest in FORM_1590]
    connection = load({2023: predecessor_page(), 2026: law_page()}, execution=execution)
    if not with_local_taxes:
        connection.execute("DELETE FROM local_revenue")
    connection.execute("INSERT INTO evidence_chunks VALUES ('EXT-01', '', '', ?, x'', '')", (json.dumps(
        {"source_id": "EXT-01", "document_title": "Тайлан", "fiscal_period": "2025 projects; a note"}),))
    assert route_question(question).dataset == dataset
    result = answer_sql(connection, dataset, question)
    assert "одоогийн санд алга" not in result.text.splitlines()[0]
    for text in (result.summary, result.text, *result.caveats, *result.source_lines):
        assert ";" not in text


# --- the index upgrade: version 13 only lacks the new table ---

def test_a_version_13_index_keeps_its_rows_and_gains_the_new_table(tmp_path):
    from budget_rag import db

    path = tmp_path / "index.sqlite3"
    old = db.connect(path)
    old.execute("DROP TABLE local_revenue")
    old.execute("INSERT INTO national_budget VALUES (2026, 'x', '', '7', 0, '', '', 0, 1, '')")
    old.execute("PRAGMA user_version = 13")
    old.commit()
    old.close()
    with pytest.raises(RuntimeError):  # the web app's read-only copy must be published again
        db.connect_readonly(path)
    upgraded = db.connect(path, rebuild_if_outdated=True)  # no rebuild: the embedded chunks stay
    assert upgraded.execute("SELECT COUNT(*) FROM national_budget").fetchone()[0] == 1
    assert upgraded.execute("SELECT COUNT(*) FROM local_revenue").fetchone()[0] == 0
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    upgraded.execute("PRAGMA user_version = 12")
    upgraded.commit()
    upgraded.close()
    rebuilt = db.connect(path, rebuild_if_outdated=True)  # an older version is still rebuilt
    assert rebuilt.execute("SELECT COUNT(*) FROM national_budget").fetchone()[0] == 0
