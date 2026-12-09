"""Payments that are not spending (balance returns, own-account and revenue transfers) are left out
of spending totals; late payments after "empty" months."""
from budget_rag.ingestion import is_balance_return, non_spending_kind
from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql

from conftest import MINISTRY, org, tx

THEATRE = org(13150, "Хүүхэд залуучуудын театр")
ORGS = [MINISTRY, THEATRE]


def test_balance_return_wording_from_the_real_data():
    for text in ("Үлдэгдэл төвлөрүүлэв", "9007822- Үлдэгдэл төвлөрүүлэв", "төвлөрүүлэх шилжүүлэг",
                 "Нэмэлт санхүүжилтийн зарцуулагдаагүй үлдэгдэл төвлөрүүлэв", "санхүүжилт буцаан татав",
                 "захирамж буцаан төвлөрүүлэх шилжүүлэг", "төлвөрүүлэх гүйлгээ"):
        assert is_balance_return(text), text
    for text in ("ССАЖЗЯ тендерийн гэрээний үлдэгдэл төлбөр", "Чингис хаан музей 6-р сар дэлгүүрийн буцаалт",
                 "Ахмадын санд төвлөрүүлсэн", "орлого төвлөрүүлэв", "халаалтын төлбөрийн үлдэгдэл шилжүүлэв"):
        assert not is_balance_return(text), text
    assert is_balance_return("төв т", econ_code="261090")


def test_non_spending_kinds_from_the_real_data():
    for text in ("6854001 - Данс хооронд шилжүүлэв", "Данс хооронд шилжүүлэв.",
                 "9007822 - Данс солигдсон үлдэгдэл шинэ дансанд шилжүүлэв",
                 "А/76-Орлого нэмэлтийн дансанд төвлөрүүлэв"):
        assert non_spending_kind(text) == "own_transfer", text
    for text in ("Орлого төвлөрүүлэв", "9077448 - МАРАФОН ОРЛОГО ТӨВЛӨРҮҮЛЭХ", "Орлогоос 20% төвөлрүүлэв",
                 "9057137 - Сэ. Биеийн тамир, спортын газар орлогоос төвлөрүүлэв",
                 "2025 оны үндсэн ү,а-ны давсан орлогыг шилжүүлэв", "9017917 - орлого хаав",
                 "9077448 - орлого төвлөрүүлэлт захирамж а/1059,а/1061"):
        assert non_spending_kind(text) == "revenue_transfer", text
    for text in ("2024 оны орлогоос нэг удаагийн буцалтгүй тусламж", "Нэр данс зөрүү орлого буцаав",
                 "2024 оны нэмэлт орлогоос урамшуулал шилжүүлэв", "Спорт уралдаан буцсан орлогоос гүйлгээ хийв",
                 "ССАЖЗЯ Ахмадын сан төвлөрүүлэв", "Тоглолтын орлого", "усны төлбөр арена сар торгууль",
                 # money received by mistake: paid back to a person, or moved to the right own account
                 "6524311 - Чингис хаан музей - 04-р сар Нэр данс зөрүү орлого", "НДЗ орлого",
                 "4024346 Соёл, урлагийн газар-Нэр данс зөрүү орлого шилжүүлэв"):
        assert non_spending_kind(text) == "", text
    assert non_spending_kind("Үлдэгдэл төвлөрүүлэв") == "balance_return"
    # typing variants of "төвлөрүүл" at the source
    assert non_spending_kind("Захирамж А/1059 буцаан төвөлрүүлэв 12-р сар") == "balance_return"
    assert non_spending_kind("төврөрүүлэлт", recipient="Төрийн сан") == "balance_return"
    assert non_spending_kind("ТӨБЗГ-т түрээсийн төлбөр 3% төвлөрүүлэлт") == "revenue_transfer"
    # to a governor's office it may be a return or revenue: left as spending
    assert non_spending_kind("төвлөрүүлэх", recipient="Бх.Засаг дарга") == ""


def test_transfers_are_left_out_of_spending_and_answered_on_their_own(load_transactions):
    rows = returns_rows() + [
        tx("2025-11", "7404152000.00", "Хүүхэд залуучуудын театр н.с", row_no="4", org_id=13150,
           description="Данс хооронд шилжүүлэв"),
        tx("2025-06", "88611697.99", "Бх.Орон нутгийн ерөнхий орлого", row_no="5", org_id=13150,
           description="Орлого төвлөрүүлэв"),
    ]
    connection = load_transactions(rows, orgs=ORGS)
    result = answer_sql(connection, "transactions", "2025 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert "50,000,000.00 төгрөг" in result.text
    notes = [c for c in result.caveats if c.startswith("Нийлбэрт оруулаагүй")]
    assert len(notes) == 3 and any("өөрийн данс хооронд шилжүүлэг" in n and "7,404,152,000.00" in n for n in notes)
    question = "2025 онд хэдэн төгрөгийн орлого төвлөрүүлсэн бэ?"
    assert route_question(question).dataset == "transactions"
    answer = answer_sql(connection, "transactions", question)
    assert "орлого төвлөрүүлэлт" in answer.text and "1 гүйлгээ, нийт 88,611,697.99 төгрөг" in answer.text


def returns_rows():
    return [
        tx("2025-03", "50000000.00", "Түрээслүүлэгч ХХК", org_id=13150),
        tx("2025-12", "423268998.00", "Төв төрийн сан", row_no="2", org_id=13150, description="Үлдэгдэл төвлөрүүлэв."),
        tx("2025-12", "20000000.00", "Төрийн сан", row_no="3", org_id=4076, description="төвлөрүүлэх шилжүүлэг"),
    ]


def test_spending_total_leaves_balance_returns_out_and_lists_them_per_org_year(load_transactions):
    connection = load_transactions(returns_rows(), orgs=ORGS)
    result = answer_sql(connection, "transactions", "2025 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert "50,000,000.00 төгрөг" in result.text
    [note] = [c for c in result.caveats if c.startswith("Нийлбэрт оруулаагүй")]
    assert "2 гүйлгээ, 443,268,998.00 төгрөг" in note
    assert "Хүүхэд залуучуудын театр (2025) — 423,268,998.00 төгрөг (1)" in note


def test_question_about_balance_returns_is_answered_from_them(load_transactions):
    question = "2025 онд хэдэн төгрөгийн үлдэгдэл буцаасан бэ?"
    assert route_question(question).dataset == "transactions"
    result = answer_sql(load_transactions(returns_rows(), orgs=ORGS), "transactions", question)
    assert "2 гүйлгээ, нийт 443,268,998.00 төгрөг" in result.text
    assert "Соёл, спорт, аялал жуулчлал, залуучуудын яам (2025) — 20,000,000.00 төгрөг (1)" in result.text


def test_regular_payment_absent_in_an_empty_month_is_a_late_payment(load_transactions):
    # The ministry's real 2024 case: monthly rent, August reported "empty", two rents on 09-11.
    rows = [tx(f"2024-{m:02d}", "15662600.00", "ЗГБНҮГазар", row_no=str(m), org_id=4076) for m in (6, 7, 10)]
    rows += [tx("2024-09", "15662600.00", "ЗГБНҮГазар", row_no=str(n), org_id=4076, duplicate=True) for n in (20, 21)]
    months = [(4076, f"2024-{m:02d}", "empty" if m == 8 else "submitted") for m in range(6, 11)]
    connection = load_transactions(rows, orgs=ORGS, months=months)
    result = answer_sql(connection, "transactions", "2024 онд яам хэдэн төгрөг зарцуулсан бэ?")
    assert "78,313,000.00 төгрөг" in result.text  # 5 rents, none left out
    [note] = [c for c in result.caveats if c.startswith("⚠ Хоцорсон")]
    assert "2024-08" in note and "5 саяас дээш гүйлгээгүй" in note


def test_one_off_repeat_after_an_empty_month_stays_a_duplicate(load_transactions):
    rows = [tx("2024-09", "15662600.00", "Нэг удаагийн ХХК", row_no=str(n), org_id=4076, duplicate=True) for n in (1, 2)]
    months = [(4076, "2024-08", "empty"), (4076, "2024-09", "submitted")]
    result = answer_sql(load_transactions(rows, orgs=ORGS, months=months), "transactions",
                        "2024 онд яам хэдэн төгрөг зарцуулсан бэ?")
    assert "15,662,600.00 төгрөг" in result.text
    assert any(c.startswith("⚠ Давхардсан") for c in result.caveats)


def test_returns_answer_warns_only_about_its_own_duplicates(load_transactions):
    rows = returns_rows() + [tx("2025-03", "50000000.00", "Түрээслүүлэгч ХХК", row_no=str(n), org_id=13150,
                                duplicate=True) for n in (8, 9)]
    result = answer_sql(load_transactions(rows, orgs=ORGS), "transactions", "2025 онд хэдэн төгрөгийн үлдэгдэл буцаасан бэ?")
    assert not any(c.startswith("⚠ Давхардсан") for c in result.caveats)
