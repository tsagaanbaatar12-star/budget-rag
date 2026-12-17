"""What the money was spent on (spending_kind.py, form 1590) and which organizations did not report (sql_reporting.py):
the owner's test questions 4 and 8 (2026-12-14)."""
import pytest

from budget_rag import generation
from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.routing import route_question
from budget_rag.spending_kind import spending_by_org
from budget_rag.sql_answers import answer_sql, template_of

from conftest import MINISTRY, execution_row, org, tx

DRAMA = org(47094, "Драмын эрдмийн театр")
MUSEUM = org(20758, "Чингис хаан музей")
SPORT = {**org(30002, "Багануур дүүргийн биеийн тамир спортын хороо", "Спортын салбар"), "sector": "Спорт"}
BROKEN = org(25193, "Ойрад хөгжимт жүжгийн театр")
FILM = org(55033, "Монгол кино нэгтгэл")
ORGS = [MINISTRY, DRAMA, MUSEUM, SPORT, BROKEN, FILM]
M = "000000"


def _execution():
    return [
        # The drama theatre: a total line, the salary group and its parts, heating, repairs, a one-off grant.
        execution_row(47094, 2024, 1, "210101", "4300" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(47094, 2024, 2, "210101", "3100" + M, name="Цалин хөлс болон нэмэгдэл урамшил"),
        execution_row(47094, 2024, 3, "210101", "3100" + M, name="Үндсэн цалин"),
        execution_row(47094, 2024, 4, "210201", "400" + M, name="Тэтгэврийн даатгал"),
        execution_row(47094, 2024, 5, "210302", "300" + M, name="Түлш, халаалт"),
        execution_row(47094, 2024, 6, "210604", "200" + M, name="Урсгал засвар"),
        execution_row(47094, 2024, 7, "213207", "250" + M, name="Тэтгэвэрт гарахад олгох нэг удаагийн мөнгөн тэтгэмж"),
        execution_row(47094, 2024, 8, "210701", "50" + M, approved="40" + M, name="Дотоод албан томилолт"),
        execution_row(47094, 2024, 9, "122005", "4300" + M, name="Төсвөөс санхүүжих"),  # revenue: not spending
        execution_row(20758, 2024, 1, "210101", "900" + M, name="Үндсэн цалин"),
        execution_row(20758, 2024, 2, "210701", "30" + M, name="Дотоод албан томилолт"),
        execution_row(30002, 2024, 1, "210301", "80" + M, name="Гэрэл, цахилгаан"),
        # Oirad's lines do not add up to its total: left out and named.
        execution_row(25193, 2024, 1, "210101", "999" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(25193, 2024, 2, "210101", "10" + M, name="Үндсэн цалин"),
    ]


@pytest.fixture
def index(load_transactions):
    months = [(47094, "2024-01", "submitted"), (47094, "2024-02", "missing"), (47094, "2024-03", "missing"),
              (47094, "2024-05", "missing"), (20758, "2024-01", "empty"), (55033, "2024-01", "no_form"),
              (55033, "2024-02", "no_form")]
    payment = tx("2024-01", "10000000.00", "Түрээслүүлэгч ХХК", org_id=47094)
    connection = load_transactions([payment], orgs=ORGS, months=months, execution=_execution())
    with connection:  # check_account runs on the CSV's own totals; the fixture states Oirad's result
        connection.execute("UPDATE budget_execution SET account_check = 'mismatch' WHERE org_id = 25193")
    return connection


@pytest.mark.parametrize("question", [
    "Улсын драмын эрдмийн театр 2024 онд юунд хамгийн их мөнгө зарцуулсан бэ?",
    "Яамны зардлын бүтэц ямар вэ?",
    "Яам томилолтод хэд зарцуулсан бэ?",
    "Цахилгаанд хэдэн төгрөг зарцуулсан бэ?",
    "Яамны төв аппарат 2025 онд ямар зардалд хамгийн их мөнгө зарцуулсан бэ?",
])
def test_what_for_questions_go_to_form_1590(question):
    assert route_question(question).dataset == "spending_kind"


@pytest.mark.parametrize("question", [
    "Яам хэнд хамгийн их мөнгө төлсөн бэ?",  # who received it: the payments
    "Засгийн газар юунд хамгийн их мөнгө зарцуулдаг вэ?",  # the state budget
    "Шинэ соёлын төв барьсны дараа жил бүр ямар зардал гарах вэ?",  # a policy question
    "Хүүхдийн төв номын сан 2025 онд Шилэн дансанд ямар зардлууд мэдээлсэн бэ? Хамгийн их гурвыг нь харуул.",
    "Яам ажилчдынхаа цалинд хэд зарцуулдаг вэ?",
    "Улсын төсвийн задаргаа байна уу?",
    "Театрын хөрөнгө оруулалтын төслийн төсвийн задаргаа байна уу?",
    "Театрын төлбөрийн задаргаа байна уу?",
])
def test_other_questions_keep_their_route(question):
    assert route_question(question).dataset != "spending_kind"


def test_budget_breakdown_from_mixed_script_uses_latest_full_year_and_cites_report(index):
    with index:
        index.execute(
            "INSERT INTO budget_execution SELECT org_id, 2025, '2025-11', line_no, account, econ_code, econ_name, "
            "is_detail, account_check, approved_year_100th_mnt, executed_100th_mnt, source_url "
            "FROM budget_execution WHERE org_id = 47094 AND year = 2024"
        )
    settings = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    answer, route = answer_layers(index, settings, "Драмын эрдмийн театр tusuwiin zadargaa baina uu")
    assert route.dataset == "spending_kind"
    assert "2024-12" in answer.short
    assert "Драмын эрдмийн театр" in answer.short
    assert "Батлагдсан 40,000,000.00" in answer.details and "зарцуулсан 50,000,000.00" in answer.details
    assert "rf=1590&org=47094" in answer.sources[0]

    explicit, _ = answer_layers(index, settings, "Драмын эрдмийн театрын 2025 оны төсвийн задаргаа")
    assert "2025 оны эхний 11 сард" in explicit.short


def test_budget_breakdown_names_unusable_report(index, monkeypatch):
    def fail(*args):
        pytest.fail("An unusable breakdown must not change to an unrelated query")

    monkeypatch.setattr(generation, "classify", fail)
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15)
    question = "Ойрад хөгжимт жүжгийн театрын 2024 оны төсвийн задаргаа байна уу?"
    result, route = answer_layers(index, settings, question)
    assert route.dataset == "spending_kind"
    assert result.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "нийт дүнтэйгээ таарахгүй" in result.short
    assert "rf=1590&org=25193" in result.sources[0]


def test_detail_lines_are_added_by_group_and_broken_accounts_left_out(index):
    items = {item.org_id: item for item in spending_by_org(index, 2024)}
    drama = items[47094]
    assert drama.groups["2101"][1] == 3100 * 10**8  # the parts, not the group line or the total
    assert "1220" not in drama.groups  # revenue lines are not spending
    assert drama.executed == 4300 * 10**8
    assert items[25193].skipped_accounts == 1 and not items[25193].groups


def test_one_organization_by_kind(index):
    question = "Улсын драмын эрдмийн театр 2024 онд юунд хамгийн их мөнгө зарцуулсан бэ?"
    result = answer_sql(index, "spending_kind", question)
    assert "Драмын эрдмийн театр" in result.summary and "**4.3 тэрбум төгрөг**" in result.summary
    assert "1. Цалин хөлс, нэмэгдэл, урамшуулал: 3.1 тэрбум төгрөг (72.1%)" in result.summary
    # beyond salaries and social insurance, the largest lines
    assert result.summary.index("- Түлш, халаалт: 300.0 сая") < result.summary.index("- Тэтгэвэрт гарахад")
    assert "хэнд төлснийг биш" in result.summary
    assert "rf=1590&org=47094" in result.source_lines[0]
    assert template_of(index, "spending_kind", question) == "budget_execution"


def test_one_kind_for_all_organizations_names_the_left_out(index):
    result = answer_sql(index, "spending_kind", "Яам 2024 онд томилолтод хэд зарцуулсан бэ?")
    assert "томилолт, зочны зардалд **80.0 сая төгрөг**" in result.summary
    assert "1. Драмын эрдмийн театр: 50.0 сая төгрөг" in result.summary
    assert any("Ойрад хөгжимт жүжгийн театр (1 данс)" in caveat for caveat in result.caveats)


def test_a_sector_and_a_missing_kind(index):
    sport = answer_sql(index, "spending_kind", "Спортын байгууллагууд 2024 онд цахилгаанд хэдэн төгрөг зарцуулсан бэ?")
    assert "спортын салбарын байгууллагууд гэрэл, цахилгаанд **80.0 сая төгрөг**" in sport.summary
    rent = answer_sql(index, "spending_kind", "Драмын эрдмийн театр 2024 онд түрээсэнд хэд зарцуулсан бэ?")
    assert rent.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "«түрээс»" in rent.text


def test_a_year_without_reports(index):
    result = answer_sql(index, "spending_kind", "Драмын эрдмийн театр 2019 онд юунд мөнгө зарцуулсан бэ?")
    assert result.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "2024" in result.text


# ---------------------------------------------------------------- reporting gaps (question 8)

@pytest.mark.parametrize("question", [
    "Шилэн дансанд тайлангаа цаг тухайд нь оруулаагүй байгууллага байна уу?",
    "2025 онд Шилэн дансанд тайлангаа оруулаагүй байгууллага аль вэ?",
    "Тайлагналт дутуу байгууллагууд хэд байна?",
])
def test_reporting_gap_questions_get_the_table_and_the_documents(question):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("mixed", "reporting_gaps")


@pytest.mark.parametrize("question", [
    "Шилэн дансны тайлан гэж юу вэ?",
    "Яагаад тайлангаа хугацаанд нь оруулаагүй вэ?",
    "Манай яам 2025 онд төсвөө бүрэн зарцуулж чадсан уу?",
])
def test_other_report_questions_are_not_gaps(question):
    assert route_question(question).dataset != "reporting_gaps"


def test_reporting_gaps_from_month_statuses(index):
    result = answer_sql(index, "reporting_gaps", "2024 онд Шилэн дансанд тайлангаа оруулаагүй байгууллага байна уу?")
    assert "- Драмын эрдмийн театр: 2024-02 – 2024-03, 2024-05 (3 сар)" in result.summary
    assert "  - Монгол кино нэгтгэл" in result.summary  # no form at all, one name per line
    assert "хоосон тайлагнасан сар 1" in result.summary and "зөрчил биш" in result.summary
    assert any("огноо санд алга" in caveat for caveat in result.caveats)  # lateness is not in our data
    assert ";" not in result.summary
    assert template_of(index, "reporting_gaps", "Шилэн дансанд тайлангаа оруулаагүй байгууллага байна уу?") == "coverage"


def test_reporting_gaps_outside_the_data(index):
    result = answer_sql(index, "reporting_gaps", "2019 онд Шилэн дансанд тайлангаа оруулаагүй байгууллага байна уу?")
    assert result.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")


# Two hard-eval phrasings that needed Gemini's re-reading, which failed now and then (2026-12-14)
@pytest.mark.parametrize("question, dataset", [
    ("Яамны төсөв өмнөх жилээс өссөн үү?", "budget"),
    ("Улсын нийт мөнгөнөөс соёлын салбарт хэдэн хувь ногдож байна?", "national"),
])
def test_hard_phrasings_route_without_gemini(question, dataset):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("sql", dataset)
