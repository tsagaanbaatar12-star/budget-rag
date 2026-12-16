import pytest

from budget_rag import usage
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly

from conftest import MINISTRY, execution_row, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
SCREENSHOT = "Yamnii tusuw sportiin salbart heden huwi ni zartsuulagddag we"


@pytest.fixture
def index(load_transactions, monkeypatch):
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    return load_transactions(
        [tx("2026-10", "5000001", "Жишээ ХХК")],
        orgs=[MINISTRY, org(1, "Жишээ музей"), dict(org(2, "Спортын ордон", "Спортын салбар"), sector="Спорт"),
              dict(org(3, "Өөр спортын ордон", "Спортын салбар"), sector="Спорт")],
        execution=[
            execution_row(4076, 2026, 1, "21", "10", approved="100", month=11, name="НИЙТ ЗАРЛАГА"),
            execution_row(1, 2026, 1, "21", "60", approved="100", month=11, name="НИЙТ ЗАРЛАГА"),
            execution_row(2, 2026, 1, "21", "30", approved="200", month=11, name="НИЙТ ЗАРЛАГА"),
            execution_row(3, 2026, 1, "21", "9000", approved="12000", month=10, name="НИЙТ ЗАРЛАГА"),
        ],
    )


def test_share_uses_the_same_report_month_for_both_sides(index):
    answer, route, _ = answer_turn(index, OFFLINE, "Яамны төсвийн хэдэн хувийг аль салбарт зарцуулсан бэ?")
    assert route.dataset == "sector_share" and answer.partially_answered
    assert "1–11-р сарын" in answer.short and "3/4" in answer.short
    assert "**30.0%**" in answer.short and "**60.0%**" in answer.short and "**10.0%**" in answer.short
    assert "Яамны нийт төсвийн салбарын задаргаа.** Энэ талаарх мэдээлэл одоогийн санд алга" in answer.short
    assert {row.label for row in answer.charts[0].rows} == {"Спортын салбар", "Соёлын салбар", "Яамны төв аппарат"}
    assert all("2026-11" in source for source in answer.sources)
    assert "org=3" not in answer.details


def test_share_gives_no_number_for_an_uncovered_sector_or_month(index):
    for question in (
        "Яамны төсвийн хэдэн хувийг аялал жуулчлалын салбарт зарцуулсан бэ?",
        "Яамны төсвийн хэдэн хувийг 2026 оны 10-р сард спортын салбарт зарцуулсан бэ?",
        "Яамны 2026 оны төсвийн хуулиар спортын салбарт хэдэн хувь ногдсон бэ?",
    ):
        answer, route, _ = answer_turn(index, OFFLINE, question)
        assert route.dataset == "sector_share"
        assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга.")
        assert not answer.charts


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
def test_screenshot_answers_with_spending_share_and_sources(monkeypatch):
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        answer, route, _ = answer_turn(connection, OFFLINE, SCREENSHOT)
    assert route.dataset == "sector_share"
    assert "38.3%" in answer.short and "72/88" in answer.short
    assert "457.5" not in answer.short
    assert answer.charts and all("rf=1590" in source for source in answer.sources)
