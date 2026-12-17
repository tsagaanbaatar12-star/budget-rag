import pytest

from budget_rag import usage
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.routing import route_question

from conftest import MINISTRY, execution_row, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
LATIN = "Yamnaas sanhuujdeg alban baiguullaguudiin nersiig uguuch"


@pytest.fixture
def index(load_transactions, monkeypatch):
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    names = [org(1, "Нэгдүгээр музей"), org(2, "Хоёрдугаар музей"), org(3, "Гуравдугаар музей"),
             org(4, "Дөрөвдүгээр музей"), org(5, "Тавдугаар музей")]
    rows = [
        execution_row(1, 2026, 1, "122005", "100", month=11, name="Төсвөөс санхүүжих"),
        execution_row(1, 2026, 2, "122005", "100", month=11, name="Төсвөөс санхүүжих", account="B2"),
        execution_row(2, 2026, 1, "122005", "0", approved="200", name="Төсвөөс санхүүжих"),
        execution_row(3, 2026, 1, "122005", "500", name="НИЙТ ОРЛОГО БА ТУСЛАМЖИЙН ДҮН"),
        execution_row(4, 2026, 1, "122005", "100", name="Орон нутгийн төсвөөс санхүүжих"),
        execution_row(5, 2026, 1, "122005", "100", month=6, name="Төсвөөс санхүүжих"),
        execution_row(5, 2026, 2, "122005", "0", month=11, name="Төсвөөс санхүүжих"),
        execution_row(4076, 2026, 1, "122005", "1000", name="Төсвөөс санхүүжих"),
        execution_row(2, 2025, 1, "122005", "300", name="Улсын төсвөөс санхүүжих"),
    ]
    # A synthetic earlier positive report must not override the newest one for that organization.
    return load_transactions([tx("2026-01", "5000001", "Жишээ ХХК")], orgs=[MINISTRY, *names], execution=rows)


def test_defaults_to_current_year_and_uses_positive_actual_funding(index):
    answer, route, _ = answer_turn(index, OFFLINE, LATIN)
    assert route.dataset == "funded_organizations"
    assert "нэрсийг" in answer.note
    assert "2026 онд" in answer.short and "багцын 1 байгууллага" in answer.short
    assert answer.short.count("Нэгдүгээр музей") == 1 and "org=1" in answer.short
    for name in ("Хоёрдугаар", "Гуравдугаар", "Дөрөвдүгээр", "Тавдугаар", MINISTRY["org_name"]):
        assert name not in answer.short


def test_explicit_year_is_used_even_when_no_report_exists(index):
    answer, route, _ = answer_turn(index, OFFLINE, "2025 онд яамнаас санхүүжилт авсан байгууллагуудын нэрсийг өгөөч")
    assert route.dataset == "funded_organizations"
    assert "2025 онд" in answer.short and "Хоёрдугаар музей" in answer.short and "org=2" in answer.short
    assert "Нэгдүгээр музей" not in answer.short

    missing, route, _ = answer_turn(index, OFFLINE, "2024 онд яамнаас санхүүжсэн ямар байгууллага байна?")
    assert route.dataset == "funded_organizations"
    assert missing.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга.")
    assert "2024 оны" in missing.short and "Нэгдүгээр музей" not in missing.short


def test_new_calendar_year_does_not_fall_back_to_last_available_year(index, monkeypatch):
    monkeypatch.setattr(usage, "today", lambda: "2027-01-01")
    answer, _, _ = answer_turn(index, OFFLINE, LATIN)
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга.")
    assert "2027 оны" in answer.short and "Нэгдүгээр музей" not in answer.short


def test_revenue_sources_stays_a_distinct_question():
    assert route_question("Яамны төсөв хаанаас бүрддэг вэ?").dataset == "revenue_sources"
    assert not route_question("Эрүүл мэндийн яамнаас санхүүждэг байгууллагуудын нэрс").allow_reread


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
@pytest.mark.parametrize("question", [
    LATIN,
    "Yamnaas sanhuujdeg gol baiguullaguudiig haruulaach",
    "Яамнаас санхүүждэг гол байгууллагуудыг харуулаач",
])
def test_screenshot_question_on_published_index(monkeypatch, question):
    from budget_rag import answer as answer_module

    def unexpected(*args):
        pytest.fail("The funded-organization route should use the published reports directly")

    monkeypatch.setattr(answer_module, "_checked_reading", unexpected)
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15, reread="always")
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answer, route, _ = answer_turn(connection, settings, question)
    assert route.dataset == "funded_organizations"
    assert "2026 онд" in answer.short and "rf=1590" in answer.short
    assert "Улсын төсвийн зарлага" not in answer.short


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
@pytest.mark.parametrize(("question", "year", "month", "amount"), [
    ("Монгол улсын үндэсний номын сан hir ih sanhuujilt awsan be", 2026, 10, "3,160,141,800.00"),
    ("Монгол улсын үндэсний номын сан 2025 онд хэдэн төгрөгийн санхүүжилт авсан бэ?", 2025, 12, "4,306,631,100.00"),
])
def test_library_funding_amount_uses_form_1590(monkeypatch, question, year, month, amount):
    from budget_rag import answer as answer_module

    def unexpected(*args):
        pytest.fail("Actual funding is read directly from form 1590")

    monkeypatch.setattr(answer_module, "_checked_reading", unexpected)
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15, reread="always")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answer, route, _ = answer_turn(connection, settings, question)
    assert route.dataset == "received_funding"
    assert f"{year} оны 1–{month}-р сарын өссөн дүн" in answer.short and amount in answer.short
    assert f"ry={year}" in answer.sources[0] and f"rm={month}" in answer.sources[0]
    assert "40340" in answer.sources[0] and "мөр " in answer.sources[0]
    if "hir" in question:
        assert "хэр их" in answer.note


def test_received_amount_deduplicates_only_matching_values_in_the_same_account(index):
    index.execute(
        """INSERT INTO budget_execution
           SELECT org_id,year,report_month,3,account,econ_code,econ_name,is_detail,account_check,
                  approved_year_100th_mnt,executed_100th_mnt,source_url
           FROM budget_execution WHERE org_id=1 AND year=2026 AND line_no=1"""
    )
    question = "Нэгдүгээр музей хэр их санхүүжилт авсан бэ?"
    answer, route, _ = answer_turn(index, OFFLINE, question)
    assert route.dataset == "received_funding" and "200.00 төгрөг" in answer.short

    index.execute("UPDATE budget_execution SET executed_100th_mnt = 30000 WHERE org_id=1 AND year=2026 AND line_no=3")
    answer, _, _ = answer_turn(index, OFFLINE, question)
    assert "өөр өөр дүнтэй" in answer.short
    assert "100.00 төгрөг" in answer.short and "300.00 төгрөг" in answer.short
    assert "400.00 төгрөг" not in answer.short


def test_requested_month_does_not_substitute_a_different_report(index):
    question = "Нэгдүгээр музей 2026 оны 10 сард хэр их санхүүжилт авсан бэ?"
    answer, route, _ = answer_turn(index, OFFLINE, question)
    assert route.dataset == "received_funding"
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга.")
    assert "2026-10" in answer.short


def test_reported_zero_is_distinct_from_missing_funding(index):
    answer, route, _ = answer_turn(index, OFFLINE, "Хоёрдугаар музей 2026 онд хэр их санхүүжилт авсан бэ?")
    assert route.dataset == "received_funding"
    assert "**0.00 төгрөг**" in answer.short and "org=2" in answer.sources[0]


# Owner's screenshot, 2026-12-17: "Ene jil hamgiin ih sanhuujilt awsan baiguullaguud yu yu baina" said "санд алга".
RANKING = "Энэ жил хамгийн их санхүүжилт авсан байгууллагууд юу юу байна"


@pytest.mark.parametrize("question", [
    RANKING,
    "2025 онд хамгийн бага санхүүжилт авсан байгууллага аль вэ?",
    "Хамгийн их санхүүжилттэй байгууллага аль вэ?",
])
def test_funding_ranking_questions_go_to_form_1590(question):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("sql", "funded_organizations")


@pytest.mark.parametrize("question", [
    "Энэ жил хамгийн их мөнгө хүлээн авсан байгууллагууд",   # payments: the payment table
    "Хамгийн их санхүүжилт авсан спортын холбоо аль вэ?",    # an association is paid, not funded
    "Хамгийн их санхүүжилт авсан төсөл аль вэ?",             # a project: the investment annex
    "Эрүүл мэндийн яамнаас хамгийн их санхүүжилт авсан байгууллага",
])
def test_other_rankings_are_not_funding_rankings(question):
    assert route_question(question).dataset != "funded_organizations"


def test_funding_ranking_ranks_the_newest_reports_and_names_the_rest(index):
    # An organization whose newest report is older is named, not ranked against November's cumulative amounts.
    index.execute("INSERT INTO organizations SELECT 6, 'Зургаадугаар музей', org_group, sector, location, budget_governor, '' FROM organizations WHERE org_id = 1")
    index.execute(
        """INSERT INTO budget_execution
           SELECT 6,year,'2026-10',line_no,account,econ_code,econ_name,is_detail,account_check,
                  approved_year_100th_mnt,90000000,source_url
           FROM budget_execution WHERE org_id=1 AND year=2026 AND line_no=1"""
    )
    # The ministry's report is December's in the fixture: November is the month most reports reach.
    index.execute("UPDATE budget_execution SET report_month = '2026-11' WHERE org_id = 4076 AND year = 2026")
    answer, route, _ = answer_turn(index, OFFLINE, RANKING)
    assert route.dataset == "funded_organizations"
    short = answer.short
    assert "2026 оны 1–11 сард" in short and "хамгийн их санхүүжилт" in short
    assert short.index(MINISTRY["org_name"]) < short.index("Нэгдүгээр музей")   # 1,000 before 100 + 100
    assert "Зургаадугаар музей" not in short and "1 байгууллагын хамгийн сүүлийн тайлан" in short
    assert "санхүүжилтийг 0 гэж тайлагнасан" in short                              # the 2nd and 5th museums
    for name in ("Гуравдугаар", "Дөрөвдүгээр"):  # other funding labels are not the budget's
        assert name not in answer.text
    assert answer.charts and [row.label for row in answer.charts[0].rows] == [MINISTRY["org_name"], "Нэгдүгээр музей"]
    assert answer.charts[0].rows[1].values == (20000,)

    from_ministry, _, _ = answer_turn(index, OFFLINE, "Яамнаас хамгийн их санхүүжилт авсан байгууллагууд аль вэ?")
    assert MINISTRY["org_name"] not in from_ministry.short and "Нэгдүгээр музей" in from_ministry.short


def test_funding_ranking_leaves_out_an_account_with_different_amounts(index):
    index.execute(
        """INSERT INTO budget_execution
           SELECT org_id,year,report_month,3,account,econ_code,econ_name,is_detail,account_check,
                  approved_year_100th_mnt,30000,source_url
           FROM budget_execution WHERE org_id=1 AND year=2026 AND line_no=1"""
    )
    answer, _, _ = answer_turn(index, OFFLINE, RANKING)
    assert "Нэгдүгээр музей" not in answer.short and "өөр өөр дүнтэй" in answer.short


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
def test_screenshot_funding_ranking_on_published_index(monkeypatch):
    from budget_rag import answer as answer_module

    def unexpected(*args):
        pytest.fail("The funding ranking is read directly from form 1590")

    monkeypatch.setattr(answer_module, "_checked_reading", unexpected)
    monkeypatch.setattr(usage, "today", lambda: "2026-12-17")
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15, reread="always")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answer, route, _ = answer_turn(connection, settings, "Ene jil hamgiin ih sanhuujilt awsan baiguullaguud yu yu baina")
    assert route.dataset == "funded_organizations"
    assert "санд алга" not in answer.short
    assert "1. Биеийн тамир спортын улсын хороо" in answer.short


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
@pytest.mark.parametrize("question", [
    "2026 onii hamgiin ih sanhuujilt awsan baiguullagiig helj uguuch",
    "2026 оны хамгийн их санхүүжилт авсан байгууллагыг хэлж өгөөч",
])
def test_single_funding_leader_on_published_index(question):
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        answer, route, _ = answer_turn(db, OFFLINE, question)
    assert route.dataset == "funded_organizations"
    assert "Биеийн тамир спортын улсын хороо" in answer.short.splitlines()[0]
    assert "20.8 тэрбум" in answer.short and "2026 оны 1–11" in answer.short
    assert "10 байгууллага" not in answer.short
    assert "1590" in str(answer.sources)
