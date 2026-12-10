"""Reporting completeness: budget execution (form 1590) vs. reported payments (form 1116)."""
from budget_rag.completeness import budget_account, describe, detail_lines, org_years, payment_code, review_list

from conftest import MINISTRY, execution_row, org, tx

THEATRE = org(42217, "Улсын филармони")
MUSEUM = org(43233, "Монголын театрын музей")
ORGS = [MINISTRY, THEATRE, MUSEUM]


def theatre_execution():
    # Like the real reports: a group line carries the code of its first part, which comes later.
    return [
        execution_row(42217, 2025, 1, "210101", "688000000", name="НИЙТ ЗАРЛАГА"),        # total = 500+120+60+8
        execution_row(42217, 2025, 2, "210101", "500000000", name="Үндсэн цалин"),        # wages: never in 1116
        execution_row(42217, 2025, 3, "210304", "120000000", name="Байр ашиглалт"),       # group of rent
        execution_row(42217, 2025, 4, "210304", "120000000", name="Байрны түрээс"),       # rent
        execution_row(42217, 2025, 5, "2108", "60000000", name="Бусдаар гүйцэтгүүлсэн"),   # 4-digit group code
        execution_row(42217, 2025, 6, "210801", "60000000", name="Үйлчилгээ"),            # nothing reported
        execution_row(42217, 2025, 7, "210401", "8000000"),                                # small line
        execution_row(42217, 2025, 8, "261090", "450000000"),                              # balance, not spending
        execution_row(42217, 2025, 9, "210304", "999000000", account="Z9"),               # same code, other account
    ]


def test_share_counts_only_detail_lines_without_salaries(load_transactions):
    rows = [tx(f"2025-{m:02d}", "10000000.00", "Түрээслүүлэгч ХХК", row_no=str(m), org_id=42217,
               econ_code="210304", account="A1") for m in range(1, 10)]
    rows.append(tx("2025-05", "7000000.00", "Өөр данс ХХК", row_no="20", org_id=42217, econ_code="210304", account="B2"))
    connection = load_transactions(rows, orgs=ORGS, execution=theatre_execution())
    [item] = org_years(connection, 2025, org_id=42217)
    assert item.executed_100th_mnt == 1_187_000_000 * 100     # 120M + 60M + 8M + 999M (Z9); totals, wages, balance out
    assert item.reported_100th_mnt == 90_000_000 * 100        # nine rent payments on account A1
    assert item.other_accounts_100th_mnt == 7_000_000 * 100   # account B2 is not in form 1590
    assert round(item.share, 4) == 0.0758
    assert [gap.econ_code for gap in item.code_gaps] == ["210801"]  # 60M = 12 x 5M, nothing reported; 8M is too small


def test_org_without_form_1116_is_listed_with_its_spending(load_transactions):
    months = [(43233, f"2025-{m:02d}", "no_form") for m in range(1, 13)]
    execution = [execution_row(43233, 2025, 1, "210304", "45000000")]
    connection = load_transactions([tx("2025-01", "6000000.00", "Х ХХК", org_id=42217)], orgs=ORGS,
                                   months=months, execution=execution)
    [item] = [i for i in review_list(connection, 2025) if i.org_id == 43233]
    assert item.no_form and item.unreported_100th_mnt == 45_000_000 * 100


def test_month_paid_late_is_not_a_reporting_gap(load_transactions):
    rows = [tx(f"2024-{m:02d}", "15662600.00", "Түрээслүүлэгч ХХК", row_no=str(m), org_id=4076) for m in (6, 7, 10)]
    rows += [tx("2024-09", "15662600.00", "Түрээслүүлэгч ХХК", row_no=str(n), org_id=4076, duplicate=True) for n in (8, 9)]
    months = [(4076, f"2024-{m:02d}", "empty" if m == 8 else "submitted") for m in range(6, 11)]
    [item] = org_years(load_transactions(rows, orgs=ORGS, months=months), 2024, org_id=4076)
    assert item.series_gaps == []   # August's rent was paid on 09-xx together with September's


def test_regular_payment_missing_in_an_empty_month(load_transactions):
    # Rent every month, August reported as "empty", and no second payment later.
    rows = [tx(f"2024-{m:02d}", "15662600.00", "Түрээслүүлэгч ХХК", row_no=str(m), org_id=4076)
            for m in (6, 7, 9, 10)]
    months = [(4076, f"2024-{m:02d}", "empty" if m == 8 else "submitted") for m in range(6, 11)]
    connection = load_transactions(rows, orgs=ORGS, months=months)
    [item] = org_years(connection, 2024, org_id=4076)
    assert [(gap.month, gap.status) for gap in item.series_gaps] == [("2024-08", "empty")]
    assert item.needs_review


def test_complete_reporting_is_not_listed(load_transactions):
    execution = [execution_row(42217, 2025, 1, "210304", "30000000")]
    rows = [tx("2025-03", "30000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1")]
    connection = load_transactions(rows, orgs=ORGS, months=[(42217, "2025-03", "submitted")], execution=execution)
    assert review_list(connection, 2025) == []


def test_payer_answer_compares_with_budget_execution(load_transactions):
    from budget_rag.sql_answers import answer_sql
    rows = [tx("2025-03", "30000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1")]
    connection = load_transactions(rows, orgs=ORGS, execution=theatre_execution())
    result = answer_sql(connection, "transactions", "Улсын филармони 2025 онд хэдэн төгрөг зарцуулсан бэ?")
    [note] = [c for c in result.caveats if c.startswith("Харьцуулбал")]
    assert "1,187.0 сая ₮" in note and "30.0 сая ₮ (3%)" in note and "rf=1590" in note


def test_review_wording_masks_people_and_never_says_suspicious(load_transactions):
    from budget_rag.anomaly import display_name
    from budget_rag.completeness import DISCLAIMER, describe
    rows = [tx(f"2024-{m:02d}", "6000000.00", "Б.Дулмаа", row_no=str(m), org_id=4076) for m in (1, 2, 4)]
    months = [(4076, f"2024-{m:02d}", "empty" if m == 3 else "submitted") for m in range(1, 5)]
    [item] = org_years(load_transactions(rows, orgs=ORGS, months=months), 2024, org_id=4076)
    text = " ".join(describe(item, display_name)) + DISCLAIMER
    assert "Б.Дулмаа" not in text and "Хувь хүн" in text and "сэжиг" not in text.lower()


def test_payments_after_the_execution_report_month_are_left_out(load_transactions):
    execution = [execution_row(42217, 2026, 1, "210304", "100000000", month=10)]   # 1590 only through October
    rows = [tx(f"2026-{m:02d}", "10000000.00", "Түрээслүүлэгч ХХК", row_no=str(m), org_id=42217,
               econ_code="210304", account="A1") for m in range(1, 12)]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2026, org_id=42217)
    assert item.reported_100th_mnt == 100_000_000 * 100 and item.share == 1.0   # November's payment not counted


def test_reported_more_than_spent_is_listed_with_the_largest_payment(load_transactions):
    execution = [execution_row(42217, 2023, 1, "210304", "100000000")]
    rows = [tx("2023-05", "90000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1"),
            tx("2023-12", "96200000000.00", "Улсын хороо", row_no="2", org_id=42217, econ_code="210304", account="A1")]
    [item] = review_list(load_transactions(rows, orgs=ORGS, execution=execution), 2023)
    assert item.excess_100th_mnt == (96_290_000_000 - 100_000_000) * 100
    assert item.largest[0].amount_100th_mnt == 96_200_000_000 * 100


def test_small_excess_is_a_timing_difference_not_listed(load_transactions):
    execution = [execution_row(42217, 2025, 1, "210304", "100000000")]
    rows = [tx("2025-05", "105000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1")]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2025, org_id=42217)
    assert item.excess_100th_mnt == 0 and not item.needs_review


def test_regular_payments_under_5m_are_not_expected_in_empty_months(load_transactions):
    rows = [tx(f"2024-{m:02d}", "3000000.00", "Түрээслүүлэгч ХХК", row_no=str(m), org_id=4076) for m in (6, 7, 9)]
    months = [(4076, f"2024-{m:02d}", "empty" if m == 8 else "submitted") for m in range(6, 10)]
    [item] = org_years(load_transactions(rows, orgs=ORGS, months=months), 2024, org_id=4076)
    assert item.series_gaps == []


def _lines(*rows):
    """(line_no, code, record_id, parent_id[, name]) -> form 1590 rows."""
    return [{"line_no": row[0], "econ_code": row[1], "record_id": row[2], "parent_id": row[3],
             "econ_name": row[4] if len(row) > 4 else "мөр"} for row in rows]


def test_detail_lines_with_tree_ids_even_when_a_part_comes_first():
    lines = _lines((1, "210101", "T", ""), (2, "210101", "W1", "S"), (3, "210101", "S", "T"), (4, "210102", "W2", ""))
    assert detail_lines(lines) == {2, 4}   # 3 is the salary group: line 2 names it as parent


def test_detail_lines_without_ids_both_layouts():
    first_child_code = _lines((1, "210101", "", "", "НИЙТ ЗАРЛАГА"), (2, "210101", "", ""), (3, "210401", "", ""),
                              (4, "210401", "", ""), (5, "210402", "", ""))
    assert detail_lines(first_child_code) == {2, 4, 5}
    # 4-digit group codes; the same code in two programme blocks counts twice
    blocks = _lines((1, "2108", "", ""), (2, "210801", "", ""), (3, "1220", "", ""), (4, "2108", "", ""), (5, "210801", "", ""))
    assert detail_lines(blocks) == {2, 5}


def test_detail_lines_count_a_repeated_record_once():
    doubled = _lines((1, "210101", "T", ""), (2, "210101", "W", "T"), (3, "210101", "T", ""), (4, "210101", "W", "T"))
    assert detail_lines(doubled) == {2}


def test_execution_that_does_not_add_up_is_not_compared(load_transactions):
    from budget_rag.completeness import coverage_sentence
    execution = [execution_row(42217, 2025, 1, "210304", "500000000", name="НИЙТ ЗАРЛАГА"),   # own total: 500M
                 execution_row(42217, 2025, 2, "210304", "100000000", name="Байрны түрээс")]   # details: 100M
    rows = [tx("2025-05", "400000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1")]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2025, org_id=42217)
    assert not item.execution_ok and item.share is None and item.excess_100th_mnt == 0
    assert "харьцуулаагүй" in coverage_sentence(item)


def test_balance_return_is_not_compared_as_spending(load_transactions):
    execution = [execution_row(42217, 2025, 1, "210304", "100000000")]
    rows = [tx("2025-05", "100000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1"),
            tx("2025-12", "400000000.00", "УТБ-ын татан төвлөрүүлэлт", row_no="2", org_id=42217, account="A1",
               description="Үлдэгдэл төвлөрүүлэв")]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2025, org_id=42217)
    assert item.share == 1.0 and not item.needs_review
    assert item.non_spending_100th_mnt == {"balance_return": 400_000_000 * 100}


def test_own_account_transfer_is_not_compared_as_spending(load_transactions):
    # The film fund's real case: a transfer between its own accounts looked like 7.4bn of extra spending.
    execution = [execution_row(42217, 2025, 1, "210304", "100000000")]
    rows = [tx("2025-05", "100000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1"),
            tx("2025-11", "7404152000.00", "Улсын филармони н.с", row_no="2", org_id=42217, account="A1",
               description="6854001 - Данс хооронд шилжүүлэв")]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2025, org_id=42217)
    assert item.share == 1.0 and item.excess_100th_mnt == 0
    assert any(line.startswith("Өөрийн данс хооронд шилжүүлэг 7,404.2 сая ₮") for line in describe(item))


def test_payment_account_34410_counts_as_its_budget_account(load_transactions):
    assert budget_account("100110034410") == "100110034010"
    assert budget_account("100110034401") == "100110034401"   # other pairs are not verified
    assert budget_account("1002001134410") == "1002001134410"  # 13 digits: a typing error, left alone
    execution = [execution_row(42217, 2025, 1, "210304", "100000000", account="100110034010")]
    rows = [tx("2025-05", "60000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="100110034010"),
            tx("2025-06", "40000000.00", "Түрээслүүлэгч ХХК", row_no="2", org_id=42217, econ_code="210304",
               account="100110034410"),
            tx("2025-07", "9000000.00", "Өөр ХХК", row_no="3", org_id=42217, econ_code="210304", account="100110034401")]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2025, org_id=42217)
    assert item.reported_100th_mnt == 100_000_000 * 100 and item.share == 1.0
    assert item.payment_accounts_100th_mnt == 40_000_000 * 100
    assert item.other_accounts_100th_mnt == 9_000_000 * 100
    assert "…34410 төлбөрийн данснаас 40.0 сая ₮" in describe(item)[0]


def test_flat_list_without_group_lines_counts_every_line():
    flat = [{"line_no": n, "econ_code": code, "econ_name": "Бусдаар гүйцэтгүүлэх ажил", "record_id": "", "parent_id": ""}
            for n, code in ((1, "210801"), (2, "210801"), (3, "210901"))]
    assert detail_lines(flat) == {1, 2, 3}


def test_payment_code_reads_shifted_columns():
    assert payment_code("80101", "210101") == "210101"
    assert payment_code("210304", "Байрны түрээс") == "210304"
    assert payment_code("71702/80101/0000/261090", "") == "71702/80101/0000/261090"


def test_social_insurance_payments_are_not_compared_with_non_salary_spending(load_transactions):
    execution = [execution_row(42217, 2025, 1, "210304", "100000000")]
    rows = [tx("2025-05", "100000000.00", "Түрээслүүлэгч ХХК", org_id=42217, econ_code="210304", account="A1"),
            tx("2025-06", "60000000.00", "НДГ", row_no="2", org_id=42217, econ_code="80101", account="A1",
               description="НДШ")]
    rows[1]["econ_name"] = "210201"
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2025, org_id=42217)
    assert item.share == 1.0


def test_excess_from_the_payment_account_names_that_account(load_transactions):
    # Real pattern (e.g. a culture agency's festival costs): the payment account pays more than the
    # budget account spent; the money probably came from elsewhere. Stated as a possible cause only.
    execution = [execution_row(42217, 2024, 1, "210101", "900000000", account="100900034010", name="НИЙТ ЗАРЛАГА"),
                 execution_row(42217, 2024, 2, "210101", "800000000", account="100900034010", name="Үндсэн цалин"),
                 execution_row(42217, 2024, 3, "210801", "100000000", account="100900034010", name="Үйлчилгээ")]
    rows = [tx("2024-05", "60000000.00", "Наадам ХХК", org_id=42217, econ_code="210801", account="100900034010"),
            tx("2024-07", "200000000.00", "Наадам ХХК", row_no="2", org_id=42217, econ_code="210801",
               account="100900034410")]
    [item] = org_years(load_transactions(rows, orgs=ORGS, execution=execution), 2024, org_id=42217)
    assert item.excess_100th_mnt == 160_000_000 * 100 and item.needs_review
    [line] = [l for l in describe(item) if l.startswith("Тайлагнасан гүйлгээ")]
    assert "…34410 төлбөрийн данснаас төлсөн" in line and "сэжиг" not in line


def test_payment_larger_than_the_whole_yearly_budget_is_named_and_kept_out_of_the_ml(load_transactions):
    # The real case: a sport department with a 2.2bn yearly budget "paid" 96.2bn, code 122005, no description.
    from budget_rag.anomaly import load_transactions as ml_rows
    from budget_rag.sql_answers import answer_sql

    execution = [execution_row(42217, 2023, 1, "210101", "2220000000", name="НИЙТ ЗАРЛАГА")]
    rows = [tx("2023-06", "96196160600.00", "БТСУХороо", org_id=42217, econ_code="122005"),
            tx("2023-06", "20000000.00", "Түрээслүүлэгч ХХК", row_no="2", org_id=42217)]
    connection = load_transactions(rows, orgs=ORGS, execution=execution)
    assert list(ml_rows(connection)["amount_100th_mnt"]) == [20_000_000 * 100]
    result = answer_sql(connection, "transactions", "2023 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    # As published first, then at once the total without the doubtful row (owner, 2026-12-09).
    assert "нийлбэр нь 96,216,160,600.00 төгрөг" in result.text
    assert "алдаатай бичигдсэн байж болзошгүй 1 гүйлгээ" in result.text and "хасвал нийт дүн 20,000,000.00" in result.text
    [note] = [c for c in result.caveats if c.startswith("⚠ Дүн алдаатай бичигдсэн байж болзошгүй")]
    assert "96,196,160,600.00" in note and "тэр оны бүх төсөв 2,220.0 сая ₮-аас их" in note
    assert "сэжиг" not in note + result.text
    # The short answer (web app): the same two figures, rounded, in two lines (owner, 2026-12-10).
    assert result.summary.splitlines()[:2] == [
        "2023 оны Шилэн дансны 2 гүйлгээний нийлбэр нь 96.2 тэрбум төгрөг байна.",
        "⚠ Үүнд дүн нь алдаатай байж болзошгүй 1 гүйлгээ Шилэн дансанд нийтэлснээр нь орсон; тэдгээрийг хасвал "
        "нийт дүн 20.0 сая төгрөг."]



def test_own_account_transfer_larger_than_the_budget_is_not_doubtful(load_transactions):
    # The film fund moved 7.4bn between its own accounts with a 2.7bn yearly budget: money saved over years.
    from budget_rag.completeness import doubtful_amounts

    execution = [execution_row(42217, 2023, 1, "210101", "2695800000", name="НИЙТ ЗАРЛАГА")]
    rows = [tx("2023-11", "7404152000.00", "Улсын филармони н.с", org_id=42217, description="Данс хооронд шилжүүлэв")]
    assert doubtful_amounts(load_transactions(rows, orgs=ORGS, execution=execution)) == {}
