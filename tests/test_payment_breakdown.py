
import pytest

from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly

from conftest import MINISTRY, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
RECIPIENT = "АЯЛАЛ ЖУУЛЧЛАЛЫН МЭРГЭЖЛИЙН ХОЛБОО НИЙТИЙН ЭРХ ЗҮЙН ХУУЛИЙН ЭТГЭЭД"


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
def test_questions_from_screenshots():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        first = "2026 ond yamnii hamgiin ih mungu zartsuulsan uil ajillagaa tusuwuudiig nadad heleech"
        ranking, route, context = answer_turn(db, OFFLINE, first)
        assert route.dataset == "transactions"
        assert "зардлын ангилал" in ranking.short and "мөнгө хүлээн авсан" not in ranking.short
        assert "2026-11" in ranking.short
        for request in ("zadargaa bolon yu hiisen tuhai medeelel uguuch", "zadargaag uguuch"):
            question = f"{RECIPIENT} — 1.9 тэрбум төгрөг gesen baina. Ene tusuwiin yronhii {request}"
            answer, route, context = answer_turn(db, OFFLINE, question, context)
            assert route.dataset == "transactions"
            assert answer.year == 2026 and context.payment_ranking.scope.payer[0] == 4076
            assert "4 гүйлгээ" in answer.short
            assert answer.short.partition("**Тулгаж нягтлах")[0].count("https://shilendans.gov.mn/organization/4076") == 4
            assert all(f"CSV мөр {row}]" in answer.short for row in (351, 353, 354, 363))
            assert "1,887,243,100.00" in answer.details
            assert answer.partially_answered == ("yu hiisen" in request)

        ranking, route, _ = answer_turn(db, OFFLINE, "2026 ond yamnaas hamgiin ih mungu khend tulsun be?")
        assert route.dataset == "transactions"
        assert "мөнгө хүлээн авсан" in ranking.short and ranking.payment_ranking.recipients[0] == RECIPIENT


def test_breakdown_reuses_month_payer_and_counted_rows(load_transactions):
    db = load_transactions([
        tx("2026-07", "9000000", RECIPIENT, org_id=4076, description="Оруулах мөр"),
        tx("2026-07", "9000000", RECIPIENT, org_id=4076, row_no="2", description="Давхардсан мөр"),
        tx("2026-08", "8000000", RECIPIENT, org_id=4076, description="Өөр сар"),
        tx("2025-07", "7000000", RECIPIENT, org_id=4076, description="Өөр он"),
        tx("2026-07", "6000000", RECIPIENT, org_id=1, description="Өөр төлөгч"),
    ], orgs=[MINISTRY, org(1, "Өөр төлөгч музей")])
    db.execute("UPDATE transactions SET duplicate_of = 1 WHERE source_row_no = '2'")
    question = "Яамнаас 2026 оны 7-р сард хэнд хамгийн их мөнгө төлсөн бэ?"
    _, _, context = answer_turn(db, OFFLINE, question)
    answer, _, context = answer_turn(db, OFFLINE, f"{RECIPIENT} гүйлгээний задаргааг харуул", context)
    assert "2026 оны 7-р сарын" in answer.short
    assert "9,000,000.00 төгрөг" in answer.details
    assert "Оруулах мөр" in answer.short and "Давхардсан мөр" not in answer.short
    assert "Өөр сар" not in answer.short and "Өөр он" not in answer.short and "Өөр төлөгч" not in answer.short
    assert answer.short.count("https://shilendans.gov.mn/test?rm=07") == 1
    repeated, _, _ = answer_turn(db, OFFLINE, "Задаргаа нь?", context)
    assert repeated.short == answer.short

    _, route, context = answer_turn(db, OFFLINE, "Яамны 2026 оны батлагдсан төсөв хэд вэ?", context)
    assert route.dataset == "budget" and context.payment_ranking is None
