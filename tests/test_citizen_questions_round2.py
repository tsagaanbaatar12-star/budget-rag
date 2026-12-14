"""The owner's second set of citizen test questions (2026-12-14): seven fixes. The data are small fixtures,
never data/."""
import pytest

from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.interpretation import keeps_subject
from budget_rag.investment_annex import STATUS
from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql

from conftest import MINISTRY, execution_row, org, tx

SETTINGS = Settings("local", "e5", "none", "", None, None, 5, 20)
SMALL = org(91001, "Тэс сумын соёлын төв")
OPERA = org(33676, "Дуурь бүжгийн эрдмийн театр")
SPORT = {**org(30002, "Багануур дүүргийн биеийн тамир спортын хороо", "Спортын салбар"), "sector": "Спорт"}
M = "000000"
SALARY = "Цалин хөлс болон нэмэгдэл урамшил"


@pytest.fixture
def index(load_transactions):
    payments = [tx("2025-12", "300000000.00", "Түрээслүүлэгч ХХК", org_id=4076, row_no="1"),
                tx("2025-12", "200000000.00", "Хэвлэх үйлдвэр ХХК", org_id=4076, row_no="2"),
                tx("2025-11", "900000000.00", "Барилга ХХК", org_id=4076, row_no="3")]
    execution = [
        execution_row(91001, 2025, 1, "210101", "200" + M, approved="240" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(91001, 2025, 2, "210101", "200" + M, approved="240" + M, name="Үндсэн цалин"),
        execution_row(33676, 2025, 1, "210101", "7000" + M, approved="7500" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(33676, 2025, 2, "2101", "7000" + M, approved="7500" + M, name=SALARY),
        execution_row(33676, 2025, 3, "210101", "7000" + M, approved="7500" + M, name="Үндсэн цалин"),
        execution_row(30002, 2025, 1, "210101", "1000" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(30002, 2025, 2, "2101", "1000" + M, name=SALARY),
        execution_row(30002, 2025, 3, "210101", "1000" + M, name="Үндсэн цалин"),
    ]
    connection = load_transactions(payments, orgs=[MINISTRY, SMALL, OPERA, SPORT], execution=execution)
    with connection:
        for year, metric, visits in [(2024, "museum", 1_646_963), (2024, "museum_abroad", 17_554),
                                     (2025, "museum", 5_552_772), (2025, "museum_abroad", 4_087_687)]:
            connection.execute("INSERT INTO culture_statistics VALUES (?,'Улсын дүн',?,?,2,?)",
                               (year, metric, visits, f"https://mocsty.gov.mn/{year}.pdf"))
        for n, (code, name, kind, start, end, total, initial, page) in enumerate([
            ("УТ2003400774", "Байгалийн түүхийн музейн барилга", "Барилга байгууламж", 2020, 2028, 225_289.7, 94_460.1, 32),
            ("УТ2603400590", "Байгалийн түүхийн музейн үзмэрийн тоноглол", "Тоног төхөөрөмж", 2026, 2029, 178_000.0,
             178_368.0, 34),
        ], 1):
            connection.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,kind,"
                "source_page,fiscal_year,budget_status,start_year,end_year,initial_cost_100th_mnt) "
                "VALUES (?,'project','Соёл',?,?,'Улаанбаатар','',?,?,'https://lawforum.parliament.mn/annex',"
                "'өргөн мэдүүлсэн',?,?,2027,?,?,?,?)",
                (n, code, name, int(total * 10**8), 63_320 * 10**8, kind, page, STATUS, start, end,
                 int(initial * 10**8)))
    return connection


# (2) the smallest budgets are form 1590's approved budgets
def test_smallest_budget_leads_with_the_list(index):
    question = "2025 онд яамны харьяа байгууллагуудаас хамгийн бага төсөвтэй нь аль вэ?"
    assert route_question(question).dataset == "execution"
    summary = answer_sql(index, "execution", question).summary
    assert summary.startswith("2025 онд яамны багцын") and "хамгийн бага батлагдсан төсөвтэй" in summary
    assert "1. Тэс сумын соёлын төв: 240.0 сая төгрөг" in summary
    assert "Гүйцэтгэл хамгийн бага хувьтай" not in summary  # the size was asked, not the execution


def test_aль_яам_stays_with_the_state_budget():
    assert route_question("Аль яам хамгийн их төсөвтэй вэ?").dataset == "national"


# (3) one month of payments
def test_one_month_of_payments(index):
    summary = answer_sql(index, "transactions", "Яам 2025 оны 12-р сард Шилэн дансаар хэдэн төгрөг төлсөн бэ?")
    text = summary.summary or summary.text
    assert "2025 оны 12-р сарын" in text and "500.0 сая" in text and "1.4 тэрбум" not in text
    missing = answer_sql(index, "transactions", "Яам 2025 оны 3-р сард хэд төлсөн бэ?")
    assert missing.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "2025-03" in missing.text


def test_a_reading_that_drops_the_month_or_the_programme_is_not_used():
    assert not keeps_subject("Яам 2025 оны 12-р сард хэд төлсөн бэ?", "2025 онд яам Шилэн дансаар хэд төлсөн бэ?")
    assert keeps_subject("Яам 2025 оны 12 дугаар сард хэд төлсөн бэ?", "Яам 2025 оны 12-р сард хэд төлсөн бэ?")
    assert not keeps_subject("Залуучуудын хөтөлбөрт хэд зарцуулсан бэ?", "Яам хэдэн төгрөг зарцуулсан бэ?")


# (5) a programme's spending is not in the database
def test_programme_spending_is_not_in_the_database(index):
    question = "Залуучуудын хөгжлийг дэмжих хөтөлбөрт хэдэн төгрөг зарцуулсан бэ?"
    route = route_question(question)
    assert (route.kind, route.dataset) == ("unsupported_sql", "programme") and not route.allow_reread
    answer, _ = answer_layers(index, SETTINGS, question)
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "хөтөлбөр" in answer.short
    assert route_question("Засгийн газрын хөтөлбөрт соёлын талаар юу гэж заасан бэ?").dataset != "programme"


# (6) a named organization's budget
def test_a_budget_outside_the_portfolio_is_not_the_ministrys(index):
    result = answer_sql(index, "budget", "Нийслэлийн соёлын газрын 2025 оны төсөв хэд вэ?")
    assert result.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "орон нутгийн төсвөөр" in result.text


def test_a_portfolio_organizations_budget_comes_from_form_1590(index):
    result = answer_sql(index, "budget", "Дуурь бүжгийн эрдмийн театрын 2025 оны төсөв хэд вэ?")
    assert "Дуурь бүжгийн эрдмийн театр" in result.summary and "7.5 тэрбум" in result.summary


# (7) museum visitors without those abroad
def test_museum_growth_without_visitors_abroad(index):
    summary = answer_sql(index, "culture_statistics", "2025 онд музейн үзэгчдийн тоо өмнөх оноос хэд өссөн бэ?").summary
    assert "+237.2%" in summary and "1,629,409 → 2025 онд 1,465,085" in summary and "-10.1%" in summary
    assert "Гадаад дахь үзэгчдийг хасвал буурсан" in summary


# (8) a project's years and total cost
def test_project_years_and_total_cost(index):
    question = "Байгалийн түүхийн музейн шинэ барилга хэзээ ашиглалтад орох вэ, нийт хэдэн төгрөг шаардлагатай вэ?"
    assert route_question(question).dataset == "project_metrics"
    summary = answer_sql(index, "project_metrics", question).summary
    assert "2020–2028 он" in summary and "**225.3 тэрбум төгрөг**" in summary and "94.5 тэрбум" in summary
    assert "Тусдаа төсөл" in summary and "178.0 тэрбум" in summary and "Барилгын өртөгт ороогүй" in summary


# (9) culture and sport side by side
def test_culture_and_sport_salaries_side_by_side(index):
    summary = answer_sql(index, "salary", "Спорт, соёлын салбарын аль нь цалинд илүү их мөнгө зарцуулдаг вэ?").summary
    assert "соёлын салбарын 2 байгууллага: **7.2 тэрбум төгрөг**" in summary
    assert "спортын салбарын 1 байгууллага: **1.0 тэрбум төгрөг**" in summary
    assert "Соёлын салбарынх 7.2 дахин их" in summary and ";" not in summary


def test_a_reading_that_drops_the_organization_is_not_used():
    assert not keeps_subject("Нийслэлийн соёлын газрын 2025 оны төсөв хэд вэ?", "Яамны 2025 оны нийт төсөв хэд вэ?")
    assert keeps_subject("Ховд аймгийн театр", "Ховд аймагт театр")


def test_explain_simply_is_a_definition_question():
    from budget_rag.glossary import is_definition_question
    assert is_definition_question("Төсвийн хязгаарыг энгийнээр ойлгуулаад өгөөч")

@pytest.mark.parametrize("question,dataset", [
    (
        "Яамны батлагдсан төсөв 2024 оноос 2025 онд хэдэн тэрбум төгрөгөөр өссөн эсвэл буурсан бэ?",
        "budget",
    ),
    (
        "2025 онд улсын төсөвт хамгийн их орлого бүрдүүлсэн татвар аль нь вэ? Нийт татварын хэдэн "
        "хувийг эзэлсэн бэ?",
        "national",
    ),
    (
        "2025 онд яамны харьяа байгууллагуудаас цалинд хамгийн их мөнгө зарцуулсан гурван "
        "байгууллага аль нь вэ?",
        "salary",
    ),
    (
        "Хүүхдийн төв номын сан 2025 оны 3-р сарын Шилэн дансны гүйлгээний тайлангаа нийтэлсэн үү? "
        "Тэр сард тайлагнах гүйлгээгүй гэж мэдэгдсэн үү?",
        "reporting_gaps",
    ),
    (
        "Хүүхдийн төв номын сан 2025 онд ашиглаагүй мөнгө төсөвт буцаасан уу? Буцаасан дүн хэд вэ?",
        "transactions",
    ),
    (
        "2027 оны төсвийн төсөлд Ховдын Олон угсаатны театрын барилгад хэдэн төгрөг санхүүжүүлэхээр "
        "тусгасан бэ? Төслийг хэдэн онд дуусгахаар төлөвлөсөн бэ?",
        "project_metrics",
    ),
    (
        "Нэг нийлүүлэгчид долоо хоногийн дотор хэд хэдэн удаа төлбөр хийсэн нь худалдан авалтын "
        "журам зөрчсөнийг батлах уу? Иргэн ямар баримт тулгах вэ?",
        "policy_analysis",
    ),
    (
        "2025 онд Соёл, спорт, аялал жуулчлал, залуучуудын сайд өөрөө хэдэн төгрөгийн цалин авсан бэ?",
        "salary",
    ),
    (
        "2025 онд Увс аймгийн урлагийн байгууллагуудын үйлчлүүлэгчийн тоо 1000 оршин суугч тутамд "
        "ойролцоогоор хэд байсан бэ?",
        "culture_statistics",
    ),
    (
        "Төсвийн хязгаар гэж юу вэ? Хязгаарт тусгасан мөнгийг байгууллага шууд зарцуулж болох уу?",
        "policy_analysis",
    ),
])
def test_verbatim_second_set_routes(question, dataset):
    assert route_question(question).dataset == dataset
