"""Planner behavior through the same answer function used by Streamlit."""
import json

import pytest

from budget_rag import generation
from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.interpretation import parse_reading
from budget_rag.investment_annex import AMENDMENT_STATUS, STATUS
from budget_rag.planner import ExecutionPlan, ProjectPlan, plan_question
from budget_rag.routing import route_question
from budget_rag.sql_budget import MINISTER

from conftest import MINISTRY, execution_row, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
GEMINI = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15)
THEATER = "Хүүхэд залуучуудын театр"


@pytest.fixture
def index(load_transactions):
    organizations = [(1, THEATER, 40, 10, 12), (2, "Хархорум музей", 120, 20, 12),
                     (3, "Хөшөөцайдам музей", 90, 30, 12), (4, "Байгалийн түүхийн музей", 95, 40, 11)]
    execution = []
    for org_id, _, expense, salary, month in organizations:
        execution.extend([
            execution_row(org_id, 2025, 1, "21", f"{expense}000000", approved="200000000",
                          name="НИЙТ ЗАРЛАГА", month=month),
            execution_row(org_id, 2025, 2, "2101", f"{salary}000000", name="Цалин хөлс болон нэмэгдэл урамшил",
                          month=month),
        ])
    db = load_transactions([tx("2025-11", "7000000", "Тайз ХХК", org_id=1)],
                           orgs=[MINISTRY, *[org(x[0], x[1]) for x in organizations]], execution=execution)
    with db:
        projects = [
            (2027, STATUS, "УТ211400216", "Соёлын төвийн барилга", "Өмнөговь", "Булган сум", 900, 300, 2030, 32),
            (2027, STATUS, "УТ2403401084", "Соёлын төвийн барилга", "Булган", "Бугат сум", 800, 200, 2032, 33),
            (2027, STATUS, "УТ2703401261", "Музейн барилгын дуусгал", "Дорнод", "Хэрлэн сум", 400, 100, 2029, 34),
            (2026, AMENDMENT_STATUS, "УТ211400216", "Соёлын төвийн барилга", "Өмнөговь", "Булган сум", 700, 150, 2031, 4),
        ]
        for i, (year, version, code, name, province, locality, cost, funding, end, page) in enumerate(projects, 1):
            db.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,fiscal_year,"
                "budget_status,end_year,source_page) VALUES (?,'project','Соёл',?,?,?,?,?,?,'https://example.org/annex',"
                "'хавсралт',?,?,?,?)",
                (i, code, name, province, locality, cost * 10**8, funding * 10**8, year, version, end, page),
            )
        for status, amount, source in [("анх баталсан хууль", 333, "initial"), ("тодотгосон хууль", 555, "amended")]:
            for article, governor, item in [("7", "", ""), ("6.1", MINISTER, "Хөрөнгийн зардал")]:
                db.execute("INSERT INTO national_budget VALUES (2025, ?, '2025-01-01', ?, 0, ?, ?, 0, ?, ?)",
                           (status, article, governor, item, amount * 10**8, f"https://example.org/{source}"))
    return db


def plan(db, question):
    return plan_question(db, question, route_question(question))


def test_org_budget_share_preserves_the_organization(index, monkeypatch):
    def fail(*args):
        pytest.fail("A validated plan must not require Gemini")

    monkeypatch.setattr(generation, "classify", fail)
    question = f"2025 онд {THEATER} төсвийнхөө хэдэн хувийг зарцуулсан бэ?"
    assert plan(index, question) == ExecutionPlan(2025, 1, THEATER)
    answer, route = answer_layers(index, GEMINI, question)
    assert route.dataset == "execution"
    assert "20.0%" in answer.short and "7.0 сая" not in answer.short
    assert "/test?rf=1590&org=1" in answer.sources[0]


def test_report_uses_the_named_orgs_month(index):
    answer, route = answer_layers(index, OFFLINE, "2025 онд Байгалийн түүхийн музей төсвийнхөө хэдэн хувийг зарцуулсан бэ?")
    assert route.dataset == "execution"
    assert "2025 оны 1–11 сард" in answer.short


def test_one_named_project_uses_hierarchical_place_and_exact_figures(index):
    question = ("2027 оны төсвийн төсөлд «Соёлын төвийн барилга» (Өмнөговь, Булган сум) төслийн "
                "нийт өртөг, тэр онд санхүүжүүлэх дүн хэд вэ?")
    assert plan(index, question) == ProjectPlan(2027, STATUS, "УТ211400216", ("funding", "cost"))
    answer, route = answer_layers(index, OFFLINE, question)
    assert route.dataset == "project_metrics"
    assert "300,000,000.00" in answer.short and "900,000,000.00" in answer.short
    assert "150,000,000" not in answer.short
    assert "УТ211400216" in answer.sources[0] and "#page=32" in answer.sources[0]


def test_multiple_candidate_projects_ask_for_place_or_code(index):
    question = "2027 оны төсвийн төсөлд «Соёлын төвийн барилга» ажлын нийт өртөг хэд вэ?"
    answer, _ = answer_layers(index, OFFLINE, question)
    assert "Аймаг, сум эсвэл төслийн кодыг бичнэ үү" in answer.short
    assert len(answer.sources) == 2


def test_project_code_and_requested_field(index):
    answer, route = answer_layers(index, OFFLINE, "2027 оны төсвийн төсөлд УТ2703401261 кодтой төслийг хэдэн онд дуусгах вэ?")
    assert route.dataset == "project_metrics" and "2030" not in answer.short and "**2029**" in answer.short
    question = "2027 оны төсвийн төсөлд «Музейн барилгын дуусгал» төслийн санхүүжилт хэд вэ?"
    answer, _ = answer_layers(index, OFFLINE, question)
    assert "100,000,000.00" in answer.short and "2029" not in answer.short


def test_budget_law_version(index):
    amended, _ = answer_layers(index, OFFLINE, "Яамны багцын 2025 оны тодотгосон хуулиар баталсан хөрөнгийн зардал хэд вэ?")
    initial, _ = answer_layers(index, OFFLINE, "Яамны багцын 2025 оны анх баталсан хөрөнгийн зардал хэд вэ?")
    assert "555.0 сая" in amended.short and amended.sources[0].endswith("/amended)")
    assert "333.0 сая" in initial.short and initial.sources[0].endswith("/initial)")


def test_salary_ranking_uses_limit_group_direction_and_equal_period(index):
    answer, route = answer_layers(index, OFFLINE, "2025 онд хамгийн бага цалингийн зардал гаргасан хоёр музей аль вэ?")
    assert route.dataset == "salary"
    assert answer.short.index("Хархорум музей") < answer.short.index("Хөшөөцайдам музей")
    assert "Байгалийн түүхийн музей" not in answer.short and THEATER not in answer.short
    assert len(answer.sources) == 2
    high, _ = answer_layers(index, OFFLINE, "2025 онд хамгийн их цалингийн зардал гаргасан нэг музейг харуул.")
    assert "Хөшөөцайдам музей" in high.short and "Хархорум музей" not in high.short and len(high.sources) == 1


@pytest.mark.parametrize("question", [
    f"2025 онд {THEATER} Шилэн дансаар хэдэн гүйлгээ хийсэн бэ?",
    f"2025 оны 3-р сард {THEATER} төсвийнхөө хэдэн хувийг зарцуулсан бэ?",
    f"2024, 2025 онд {THEATER} төсвийнхөө хэдэн хувийг зарцуулсан бэ?",
    f"2025 онд {THEATER} шатахуунд хэдэн төгрөг зарцуулсан бэ?",
    f"2025 онд {THEATER} болон Хархорум музей төсвийнхөө хэдэн хувийг зарцуулсан бэ?",
    "2025 онд Сангийн яамны багцын тодотгосон хуульд хөрөнгийн зардал хэд вэ?",
    "2025 онд музейн захирал хэдэн төгрөгийн цалин авсан бэ?",
    "2027 онд УТ211400216 кодтой төслийн батлагдсан хуулийн нийт өртөг хэд вэ?",
])
def test_planner_does_not_broaden_scope(index, question):
    assert plan(index, question) is None


def test_gemini_proposal_validates_name_and_year(index, monkeypatch):
    received = []
    proposal = {"intent": "organization_execution", "name": THEATER, "year": 2025}

    def classify(settings, prompt, question):
        received.append(question)
        return json.dumps(proposal, ensure_ascii=False)

    monkeypatch.setattr(generation, "classify", classify)
    question = f"2025 онд {THEATER} төсвөөс хэдэн төгрөг ашигласан бэ?"
    assert plan(index, question) is None
    answer, route = answer_layers(index, GEMINI, question)
    assert received == [question] and "40.0 сая" in answer.short and route.dataset == "execution" and answer.reread_by
    for key, value in [("name", "Хархорум музей"), ("year", 2026)]:
        proposal[key] = value
        other, _ = answer_layers(index, GEMINI, question)
        assert not other.reread_by
        proposal.update(name=THEATER, year=2025)


@pytest.mark.parametrize("extra", [{"year": True}, {"name": "SELECT * FROM data"}, {"sql": "SELECT 1"},
                                   {"version": "анх"}, {"intent": []}])
def test_untrusted_model_output_is_rejected(extra):
    fields = {"intent": "organization_execution", "year": 2025, "name": THEATER} | extra
    assert parse_reading(json.dumps(fields), ()) is None
