from collections import Counter

import pytest

from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.investment_annex import STATUS
from budget_rag.multipart import grouped_parts

from conftest import MINISTRY, execution_row, org, tx

SETTINGS = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
MUSEUM = "Хөшөөцайдам музей"
THEATER = "Хүүхэд залуучуудын театр"


@pytest.fixture
def index(load_transactions):
    db = load_transactions(
        [tx("2025-03", "6000000.00", "Тайз ХХК", org_id=1),
         tx("2025-02", "7000000.00", "Бичиг ХХК", org_id=2)],
        orgs=[MINISTRY, org(1, MUSEUM), org(2, THEATER)],
        months=[(1, "2025-03", "submitted"), (1, "2025-02", "empty")],
        execution=[
            execution_row(1, 2024, 1, "21", "60000000", approved="75000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(1, 2025, 1, "21", "90000000", approved="100000000", name="НИЙТ ЗАРЛАГА"),
            execution_row(2, 2025, 1, "21", "110000000", approved="115000000", name="НИЙТ ЗАРЛАГА"),
        ],
    )
    with db:
        db.execute(
            "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
            "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,fiscal_year,"
            "budget_status,end_year,source_page) VALUES (1,'project','Соёл','УТ2103400029','Олон угсаатны театрын барилга',"
            "'Ховд','Жаргалант сум',2092310000000,516460000000,'https://example.org/annex','хавсралт',2027,?,2028,32)",
            (STATUS,),
        )
    return db


@pytest.mark.parametrize("text", [
    "Хөшөөцайдам музейн 2025 оны батлагдсан төсөв хэд байсан бэ? Хэдийг зарцуулсан бэ? Үлдсэн мөнгө хэд вэ?",
    "Хөшөөцайдам музейн 2025 оны батлагдсан төсөв хэд байсан, хэдийг зарцуулсан, хэд нь үлдсэн бэ?",
])
def test_approved_spending_and_remaining_use_the_same_report(index, text):
    answer, route = answer_layers(index, SETTINGS, text)
    assert route.dataset == "execution"
    assert len(answer.short.split("---")) == 3
    for value in ("100,000,000.00", "90,000,000.00", "10,000,000.00"):
        assert value in answer.short
    assert len(answer.sources) == 1 and "org=1" in answer.sources[0]
    assert "2-р хэсэг" in answer.details and not answer.partially_answered


def test_project_funding_and_end_year_in_two_clauses(index):
    q = ("2027 оны төсвийн төсөлд Ховдын Олон угсаатны театрын барилгад хэдэн төгрөг санхүүжүүлэхээр тусгасан бэ? "
         "Төслийг хэдэн онд дуусгахаар төлөвлөсөн бэ?")
    answer, route = answer_layers(index, SETTINGS, q)
    assert route.dataset == "project_metrics"
    assert "5,164,600,000.00" in answer.short and "Дуусахаар төлөвлөсөн он — **2028**" in answer.short
    assert "УТ2103400029" in answer.sources[0] and "#page=32" in answer.sources[0]


def test_independent_parts_keep_separate_sources(index):
    q = ("Хөшөөцайдам музей 2025 оны 3-р сард Шилэн дансаар хэдэн төгрөг төлсөн бэ? "
         "Хүүхэд залуучуудын театрын 2025 оны батлагдсан төсөв хэд вэ?")
    answer, route = answer_layers(index, SETTINGS, q)
    assert route.kind == "mixed"
    assert "6.0 сая" in answer.short and "115,000,000.00" in answer.short
    assert len(answer.sources) == 2 and "org=2" in answer.sources[1]
    assert "1-р хэсэг" in answer.details and "2-р хэсэг" in answer.details


def test_partial_answer_keeps_known_number_and_missing_statement(index):
    q = ("Хүүхэд залуучуудын театрын 2025 оны батлагдсан төсөв хэд вэ? "
         "Соёлын сайд өөрөө 2025 онд хэдэн төгрөгийн цалин авсан бэ?")
    answer, route = answer_layers(index, SETTINGS, q)
    assert route.kind == "mixed" and answer.partially_answered
    assert "115,000,000.00" in answer.short and "Энэ талаарх мэдээлэл одоогийн санд алга" in answer.short
    assert len(answer.sources) == 2


def test_previous_year_within_one_message(index):
    q = "Хөшөөцайдам музейн 2025 оны батлагдсан төсөв хэд вэ? Өмнөх онтой харьцуулбал ямар байна?"
    answer, _ = answer_layers(index, SETTINGS, q)
    assert "25,000,000.00 төгрөгөөр өссөн" in answer.short
    assert all(any(date in src for src in answer.sources) for date in ("2024-12", "2025-12"))


def test_report_questions_share_status_and_keep_a_third_request(index):
    q = ("Хөшөөцайдам музей 2025 оны 2 дугаар сарын Шилэн дансны гүйлгээний тайлангаа өгсөн үү? "
         "Гүйлгээтэй байсан уу? Хүүхэд залуучуудын театрын 2025 оны батлагдсан төсөв хэд вэ?")
    answer, _ = answer_layers(index, SETTINGS, q)
    assert "гүйлгээгүй гэж мэдэгдсэн" in answer.short and "115,000,000.00" in answer.short
    assert len(answer.short.split("---")) == 2
    assert "байгууллагын хуудас" in answer.sources[0] and "org=2" in answer.sources[1]


def test_bare_followup_does_not_inherit_a_non_budget_measure(index):
    q = "Хөшөөцайдам музей 2025 оны 3-р сард Шилэн дансаар хэдэн төгрөг төлсөн бэ? Хэд нь үлдсэн бэ?"
    answer, _ = answer_layers(index, SETTINGS, q)
    assert "6.0 сая" in answer.short and "тодруулна уу" in answer.short
    assert answer.partially_answered and "маягт 1590" not in answer.short


def test_markup_does_not_split_project_title_or_a_list_of_fields():
    assert grouped_parts('«Музейн нэр юу вэ?» төслийн нийт өртөг хэд вэ?') == []
    assert grouped_parts("Яамны батлагдсан төсөв, зарцуулалт, гүйцэтгэлийн хувь хэд вэ?") == []
    assert len(grouped_parts("Музейн төсөв хэд вэ мөн улсын төсөв хэд вэ?")) == 2
    assert len(grouped_parts("1. Музейн төсөв хэд вэ?\n2. Улсын төсөв хэд вэ?")) == 2


def test_two_parts_keep_distinct_document_citation_numbers(index, monkeypatch):
    from budget_rag import answer as engine
    from budget_rag.routing import Route

    def stub(connection, settings, question, verbose):
        url = "https://example.org/one" if "аудит" in question else "https://example.org/two"
        return engine.Answer("Баримтаар [E1].", sources=(f"[E1] Хэсэг ({url})",)), Route("rag"), question, None

    monkeypatch.setattr(engine, "_read_and_answer", stub)
    answer, _ = answer_layers(index, SETTINGS, "Яамны аудит юу илрүүлсэн бэ? Ажлын журам юу гэж заасан бэ?")
    assert "[1-E1]" in answer.short and "[2-E1]" in answer.short
    assert Counter(s.split("]")[0] for s in answer.sources) == {"[1-E1": 1, "[2-E1": 1}



def test_followup_does_not_replace_the_asked_budget_category(index):
    question = "Хүүхэд залуучуудын театрын 2025 оны урсгал зардал хэд вэ? Хэдийг зарцуулсан бэ?"
    answer, _ = answer_layers(index, SETTINGS, question)
    second = answer.short.split("---", 1)[1]
    assert "тодруулна уу" in second and "110,000,000.00" not in second
