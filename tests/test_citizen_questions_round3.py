"""The owner's third set of citizen test questions (2026-12-14): six fixes. Small fixtures, never data/."""
import pytest

from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.investment_annex import AMENDMENT_STATUS, STATUS
from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql
from budget_rag.sql_execution import sector_budget_change

from conftest import MINISTRY, execution_row, org, tx

SETTINGS = Settings("local", "e5", "none", "", None, None, 5, 20)
OPERA = org(33676, "Дуурь бүжгийн эрдмийн театр")
SPORT = {**org(30002, "Багануур дүүргийн биеийн тамир спортын хороо", "Спортын салбар"), "sector": "Спорт"}
M = "000000"


@pytest.fixture
def index(load_transactions):
    execution = []
    for year, opera, sport in [(2025, "7000", "3000"), (2026, "7500", "1000")]:
        execution += [execution_row(33676, year, 1, "210101", "1" + M, approved=opera + M, name="НИЙТ ЗАРЛАГА"),
                      execution_row(30002, year, 1, "210101", "1" + M, approved=sport + M, name="НИЙТ ЗАРЛАГА")]
    connection = load_transactions([tx("2025-12", "9000000.00", "Хэвлэх үйлдвэр ХХК", org_id=4076)], orgs=[MINISTRY, OPERA, SPORT], execution=execution)
    with connection:
        rows = [  # (year, status, sector, kind, category, name, place, funding, total)
            (2026, AMENDMENT_STATUS, "Соёл", "Барилга байгууламж", "", "Соёлын төвийн барилга", "Ховд", 2000, 4000),
            (2026, AMENDMENT_STATUS, "Соёл", "Их засвар", "", "Таравчамбуулин хийдийн Авга дуганыг сэргээн засварлах",
             "Архангай", 645.7, 1750.4),
            (2026, AMENDMENT_STATUS, "Соёл", "Барилга байгууламж", "Музей", "Музейн барилга", "Улаанбаатар", 3000, 9000),
            (2026, AMENDMENT_STATUS, "Спорт", "Барилга байгууламж", "", "Спорт заал", "Увс", 900, 1800),
            (2027, STATUS, "Соёл", "Барилга байгууламж", "", "Соёлын төвийн барилга", "Завхан", 1500, 3000),
        ]
        for n, (year, status, sector, kind, category, name, place, funding, total) in enumerate(rows, 1):
            connection.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,kind,category,"
                "source_page,fiscal_year,budget_status) VALUES (?,'project',?,?,?,?,'',?,?,'https://lawforum.parliament.mn/a',"
                "'хавсралт',?,?,3,?,?)",
                (n, sector, f"УТ{n:010d}", name, place, int(total * 10**8), int(funding * 10**8), kind, category,
                 year, status))
    return connection


# (1) the change by sector, from form 1590, beside the law's totals
def test_sector_change_compares_organizations_in_both_years(index):
    result = sector_budget_change(index, 2026)
    assert "Спортын салбар (1 байгууллага): 3.0 тэрбум төгрөг → 1.0 тэрбум төгрөг" in result.summary
    assert "Хамгийн их өөрчлөгдсөн нь спортын салбар" in result.summary
    assert "Хуулийн нийт дүнгээс бага" in result.summary


# (2) a sector's building and repair projects, each annex apart
def test_buildings_and_repairs_by_annex(index):
    question = "Улсын хэмжээнд соёлын төв, театр, музей зэрэг шинэ барилга барих, засварлахад хэчнээн төгрөг төсөвлөсөн бэ?"
    assert route_question(question).dataset == "project_metrics"
    summary = answer_sql(index, "project_metrics", question).summary
    assert "2026 оны тодотголын хавсралт" in summary and "соёлын салбарын 3 төсөл, 2026 онд **5.6 тэрбум" in summary
    assert "барилга байгууламж: 2 төсөл, 5.0 тэрбум" in summary and "үүнээс музейн 1 төсөл 3.0 тэрбум" in summary
    assert "2027 оны төсвийн төсөл" in summary and "Хоёр хавсралтыг нэмээгүй" in summary
    assert "Спорт заал" not in summary


# (3) grants: the documents, never the ministry's whole budget
def test_grant_question_goes_to_the_documents():
    route = route_question("Уран бүтээлчдэд олгох тэтгэлэг, санхүүжилтийн төсөв хэд вэ? Иргэд хэрхэн хамрагдах вэ?")
    assert (route.kind, route.dataset) == ("rag", None)


# (4) historic and cultural sites: the restoration projects of the law in force
def test_heritage_restoration_projects(index):
    question = "Түүх, соёлын дурсгалт газруудыг хамгаалах, сэргээн засварлах ажилд энэ жил хэдэн төгрөг зарцуулж байна вэ?"
    assert route_question(question).dataset == "project_metrics"
    summary = answer_sql(index, "project_metrics", question).summary
    assert "Таравчамбуулин" in summary and "645.7 сая" in summary and "2027" not in summary
    assert "бодит зарцуулалт биш" in summary


# (5) an event's execution is not in the database
def test_event_execution_is_not_in_the_database(index):
    question = ("Соёлын яамнаас зохион байгуулсан томоохон арга хэмжээ, наадмуудын (жишээ нь: Үндэсний их баяр "
                "наадмын соёлын арга хэмжээ) төсвийн гүйцэтгэл хэдэн хувьтай гарсан бэ?")
    route = route_question(question)
    assert (route.kind, route.dataset) == ("unsupported_sql", "event") and not route.allow_reread
    answer, _ = answer_layers(index, SETTINGS, question)
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "наадам" in answer.short
    assert route_question("Яамны 2025 оны төсвийн гүйцэтгэл хэдэн хувьтай вэ?").dataset == "execution"


# (7) how to check the Glass Account: the law's provisions
def test_how_to_check_the_glass_account():
    assert route_question("Соёлын яамны Шилэн дансны мэдээллийг яаж шалгах вэ?").dataset == "policy_analysis"


def test_heritage_leaves_out_parks_and_names_the_whole_sector_repair(index):
    with index:
        for n, name, funding in [(90, "Хүүхэд залуучуудын “Зүүн наран” хүрээлэн", 3100),
                                 (91, "Соёл, спорт, аялал жуулчлалын салбарын төрийн өмчийн барилга байгууламжийн "
                                      "сэргээн засварлах, их засвар", 4047)]:
            index.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,kind,category,"
                "source_page,fiscal_year,budget_status) VALUES (?,'project','Соёл',?,?,'','',?,?,"
                "'https://lawforum.parliament.mn/a','хавсралт','Их засвар','',3,2026,?)",
                (n, f"УТ{n:010d}", name, funding * 10**8, funding * 10**8, AMENDMENT_STATUS))
    summary = answer_sql(index, "project_metrics", "Түүх, соёлын дурсгалт газрыг сэргээн засварлахад энэ жил хэдэн "
                                                   "төгрөг төсөвлөсөн бэ?").summary
    assert "Зүүн наран" not in summary and "1 төсөлд 2026 онд **645.7 сая" in summary
    assert "Үүнээс гадна" in summary and "4.0 тэрбум" in summary and "дээрх дүнд нэмээгүй" in summary
