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
def test_screenshot_question_on_published_index(monkeypatch):
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answer, route, _ = answer_turn(connection, OFFLINE, LATIN)
    assert route.dataset == "funded_organizations"
    assert "2026 онд" in answer.short and "rf=1590" in answer.short
    assert "Улсын төсвийн зарлага" not in answer.short
