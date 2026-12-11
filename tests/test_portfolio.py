"""Answers over several paying organizations (ministry + subordinates)."""
from budget_rag.sql_answers import answer_sql

from conftest import MINISTRY, org, tx

SPORT = org(33429, "Биеийн тамир спортын улсын хороо", "Спортын салбар")
PHIL = org(42217, "Улсын филармони")
ORGS = [MINISTRY, SPORT, PHIL]
ROWS = [
    tx("2025-03", "100000000.00", "БТСУХороо", org_id=4076),           # ministry -> sport committee (internal)
    tx("2025-03", "10000000.00", "Сангийн яам", org_id=4076),
    tx("2025-04", "50000000.00", "Шүтээн уул ХХК", org_id=33429),      # the committee spends
    tx("2025-04", "20000000.00", "Шүтээн уул ХХК", org_id=42217),
]


def ask(load_transactions, question):
    return answer_sql(load_transactions(ROWS, orgs=ORGS), "transactions", question)


def test_recipient_total_shows_who_paid(load_transactions):
    result = ask(load_transactions, "2025 онд Шүтээн уул ХХК-д нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "70,000,000.00 төгрөг" in result.text
    assert "Төлсөн байгууллагаар: Биеийн тамир спортын улсын хороо — 50,000,000.00" in result.text
    assert "харьяа 2 байгууллагын" in result.caveats[0]


def test_payer_named_in_question_filters_by_payer(load_transactions):
    result = ask(load_transactions, "Улсын филармони 2025 онд хэдэн төгрөг зарцуулсан бэ?")
    assert "20,000,000.00 төгрөг" in result.text
    assert "Төлсөн байгууллага: Улсын филармони." in result.text


def test_case_ending_decides_receiver_or_payer(load_transactions):
    received = ask(load_transactions, "Биеийн тамир, спортын улсын хороонд 2025 онд хэдэн төгрөг шилжүүлсэн бэ?")
    assert "100,000,000.00 төгрөг" in received.text
    paid = ask(load_transactions, "Биеийн тамир спортын улсын хороо 2025 онд хэдэн төгрөг зарцуулсан бэ?")
    assert "50,000,000.00 төгрөг" in paid.text


def test_bare_word_yam_means_the_ministry_but_not_inside_another_name(load_transactions):
    ministry = ask(load_transactions, "Яамнаас 2025 онд хэдэн төгрөг шилжүүлсэн бэ?")
    assert "110,000,000.00 төгрөг" in ministry.text
    finance = ask(load_transactions, "2025 онд Сангийн яаманд хэдэн төгрөг шилжүүлсэн бэ?")
    assert "10,000,000.00 төгрөг" in finance.text and "Төлсөн байгууллага:" not in finance.text


def test_portfolio_total_warns_about_internal_transfers(load_transactions):
    result = ask(load_transactions, "2025 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert "180,000,000.00 төгрөг" in result.text
    assert any("100,000,000.00 төгрөг (1 гүйлгээ) нь яамны багцын" in c for c in result.caveats)


def test_ranking_labels_portfolio_recipients(load_transactions):
    result = ask(load_transactions, "2025 онд хамгийн их мөнгө авсан хүлээн авагч?")
    assert "Биеийн тамир, спортын улсын хороо (яамны багцын байгууллага)" in result.text


def test_ranking_by_one_payer_names_the_payer_in_its_heading(load_transactions):
    result = ask(load_transactions, "2025 онд яамнаас хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?")
    lines = result.text.splitlines()
    assert "төлөгч нь Соёл, спорт, аялал жуулчлал, залуучуудын яам (" in lines[0]
    assert lines[1].startswith("1. Биеийн тамир, спортын улсын хороо")
    assert "Шүтээн уул" not in result.text  # paid by the committee and the philharmonic, not the ministry


def test_least_money_ranking_is_refused_not_answered_with_the_largest(load_transactions):
    # Regression: "хамгийн бага" returned the top-10 largest list. Payments under 5M need not be
    # reported, so the smallest recipients are mostly missing: say so instead of ranking.
    result = ask(load_transactions, "2025 онд хамгийн бага мөнгө хүлээн авсан хүлээн авагч хэн бэ?")
    assert result.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "5 сая төгрөгөөс дээш" in result.text
    assert "Сангийн яам" not in result.text


def test_same_payment_by_two_orgs_is_not_a_duplicate(load_transactions):
    rows = [tx("2025-04", "5000000.00", "Шүтээн уул ХХК", duplicate=True, org_id=33429),
            tx("2025-04", "5000000.00", "Шүтээн уул ХХК", duplicate=True, org_id=42217)]
    result = answer_sql(load_transactions(rows, orgs=ORGS), "transactions", "2025 онд Шүтээн уул ХХК-д хэдэн төгрөг?")
    assert "10,000,000.00 төгрөг" in result.text


def test_empty_report_is_not_a_missing_month(load_transactions):
    pair = [tx("2025-09", "5000000.00", "Шүтээн уул ХХК", duplicate=True, org_id=42217) for _ in range(2)]
    months = [(42217, "2025-07", "submitted"), (42217, "2025-08", "empty"), (42217, "2025-09", "submitted")]
    result = answer_sql(load_transactions(pair, orgs=ORGS, months=months), "transactions",
                        "2025 онд Шүтээн уул ХХК-д хэдэн төгрөг?")
    assert "5,000,000.00 төгрөг" in result.text  # August said "nothing to report": a real duplicate

    months[1] = (42217, "2025-08", "missing")
    result = answer_sql(load_transactions(pair, orgs=ORGS, months=months), "transactions",
                        "2025 онд Шүтээн уул ХХК-д хэдэн төгрөг?")
    assert "10,000,000.00 төгрөг" in result.text  # August report missing: a late payment
    assert any("Дараах сарын тайлан санд алга: 2025-08" in c for c in result.caveats)


def test_org_without_the_form_is_named_as_a_gap(load_transactions):
    months = [(42217, f"2025-{m:02d}", "no_form") for m in range(1, 13)]
    result = answer_sql(load_transactions(ROWS, orgs=ORGS, months=months), "transactions",
                        "Улсын филармони 2025 онд хэдэн төгрөг зарцуулсан бэ?")
    assert any("Дараах сарын тайлан санд алга: 2025-01" in c for c in result.caveats)


def test_impossible_amount_is_summed_as_published_and_warned_about(load_transactions):
    # Seen at the source: "14742197014742196" — more than the whole portfolio's yearly budget.
    # Owner (2026-12-09): answers report the data as published and say it may be wrong.
    rows = ROWS + [tx("2025-05", "14742197014742196.00", "Шүтээн уул ХХК", org_id=42217)]
    result = answer_sql(load_transactions(rows, orgs=ORGS), "transactions",
                        "2025 онд Шүтээн уул ХХК-д хэдэн төгрөг шилжүүлсэн бэ?")
    assert "14,742,197,084,742,196.00 төгрөг" in result.text          # 70M + the published amount
    assert "хасвал нийт дүн 70,000,000.00 төгрөг" in result.text
    assert any("14,742,197,014,742,196.00" in c and "2026 оны нийт төсөв 510,969.7 сая ₮-өөс их" in c
               for c in result.caveats)


def test_one_row_dominating_the_total_is_pointed_out(load_transactions):
    rows = [tx("2025-06", "6000000.00", "Шүтээн уул ХХК", row_no=str(i), org_id=42217) for i in range(1, 10)]
    rows.append(tx("2025-06", "96196160600.00", "Шүтээн уул ХХК", row_no="10", org_id=33429))
    result = answer_sql(load_transactions(rows, orgs=ORGS), "transactions", "2025 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert any("нийлбэрийн 99%-ийг дангаараа эзэлж" in c and "Биеийн тамир спортын улсын хороо" in c
               for c in result.caveats)


LOAN = "КУЗ Тушаал А/92 Эргэн төлөгдөх хөнгөлөлттэй зээл санхүүжилт"


def test_financing_received_and_repayable_loan_are_counted_as_published_and_labelled(load_transactions):
    # Owner (2026-12-10): both stay in the total; the answer says right away what they may be.
    rows = ROWS + [
        tx("2025-05", "418000000.00", "Сангийн яам", org_id=42217, econ_code="122005",
           description="8-р сарын санхүүжилт", row_no="5"),
        tx("2025-06", "1000000000.00", "ХААН БАНК", org_id=42217, description=LOAN, row_no="6"),
        tx("2025-06", "300000000.00", "Кино сан н.с", org_id=42217,
           description="Тушаал А/402 эргэн төлөгдөх нөхцөлгүй санхүүжилт", row_no="7"),  # a grant: no label
    ]
    connection = load_transactions(rows, orgs=ORGS)
    result = answer_sql(connection, "transactions", "2025 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert "нийлбэр нь 1,898,000,000.00 төгрөг" in result.text                      # as published
    assert ("код 122005 \"төсвөөс санхүүжих\"-ээр бүртгэсэн 1 гүйлгээ (418,000,000.00 төгрөг)" in result.text
            and "хасвал нийт дүн 1,480,000,000.00 төгрөг" in result.text)
    assert ("эргэн төлөгдөх зээл 1 гүйлгээ (1,000,000,000.00 төгрөг)" in result.text
            and "хасвал нийт дүн 898,000,000.00 төгрөг" in result.text)
    assert "Дээрх бүгдийг хасвал нийт дүн 480,000,000.00 төгрөг" in result.text
    [financing] = [c for c in result.caveats if c.startswith("⚠ Код 122005")]
    [loan] = [c for c in result.caveats if c.startswith("ℹ Эргэн төлөгдөх зээл")]
    assert "8-р сарын санхүүжилт" in financing and "ХААН БАНК" in loan and "Кино сан" not in loan
    ranking = answer_sql(connection, "transactions", "2025 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?")
    assert "ХААН БАНК — 1,000,000,000.00 төгрөг (1 мөр) ℹ эргэн төлөгдөх зээл" in ranking.text
    assert "Сангийн яам — 428,000,000.00 төгрөг (2 мөр) ⚠ код 122005" in ranking.text
    assert "сэжиг" not in result.text + " ".join(result.caveats) + ranking.text


def test_only_repayable_loans_are_labelled_as_loans():
    from budget_rag.ingestion import is_repayable_loan

    assert is_repayable_loan(LOAN)
    assert is_repayable_loan("Эргэж төлөгдөх зээл олгов")
    assert not is_repayable_loan("Тушаал А/402-2023 оны 1 ээлжийн эргэн төлөгдөх нөхцөлгүй санхүүжилт")
    assert not is_repayable_loan("США дэмжлэг Ипотек зээл төлөлт")     # an employee's mortgage support


def test_the_ministrys_sector_means_every_payer_but_the_ministry_paying_its_bodies_stays_the_ministry(load_transactions):
    # Evaluation N06: "яамны салбарын байгууллагууд" answered with the ministry's own payments only.
    sector = ask(load_transactions, "2025 онд яамны салбарын байгууллагууд нийт хэдэн төгрөг төлсөн бэ?")
    assert "180,000,000.00 төгрөг" in sector.text and "Төлсөн байгууллага: " not in sector.text
    bodies = ask(load_transactions, "Салбарын байгууллагууд 2025 онд нийт хэдэн төгрөг төлсөн бэ?")
    assert "180,000,000.00 төгрөг" in bodies.text
    ministry = ask(load_transactions, "Яам харьяа байгууллагууддаа 2025 онд хэдэн төгрөг шилжүүлсэн бэ?")
    assert "110,000,000.00 төгрөг" in ministry.text
