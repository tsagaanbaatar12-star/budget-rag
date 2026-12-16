import pytest

from budget_rag.db import connect
from budget_rag.ingestion import _amount_hundredths
from budget_rag.sql_answers import answer_sql

from conftest import tx

DIPLOMAT = "Дипломат байгууллагын үйлчилгээ эрхлэх газар"


def test_total_merges_all_spellings_of_one_recipient(load_transactions):
    connection = load_transactions([
        tx("2025-01", "1000000.00", DIPLOMAT),
        tx("2025-04", "2000000.00", "ДБҮЭГазар"),
        tx("2025-07", "3000000.00", "ДБҮЭГ"),
        tx("2025-07", "9000000.00", "Сангийн яам"),  # other recipient: not counted
    ])
    result = answer_sql(connection, "transactions", f"2025 онд {DIPLOMAT}т нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "6,000,000.00 төгрөг" in result.text
    assert any("3 янзаар" in caveat for caveat in result.caveats)


QUESTION = f"2025 онд {DIPLOMAT}т нийт хэдэн төгрөг шилжүүлсэн бэ?"


def test_repeated_payment_is_counted_once_and_flagged(load_transactions):
    connection = load_transactions([
        tx("2025-02", "5000000.00", DIPLOMAT, duplicate=True, row_no="1"),  # csv row 2: counted
        tx("2025-02", "5000000.00", DIPLOMAT, duplicate=True, row_no="2"),  # csv row 3: copy, left out
        tx("2025-03", "1000000.00", DIPLOMAT),
    ])
    result = answer_sql(connection, "transactions", QUESTION)
    assert "6,000,000.00 төгрөг" in result.text  # 5M once + 1M
    warning = next(c for c in result.caveats if "Давхардсан байж болзошгүй" in c)
    assert "CSV мөр 3 = мөр 2" in warning
    assert "5,000,000.00 төгрөгөөр их" in warning  # the total if they were separate payments


def test_three_copies_count_once(load_transactions):
    connection = load_transactions([
        tx("2025-02", "5000000.00", DIPLOMAT, duplicate=True) for _ in range(3)
    ])
    result = answer_sql(connection, "transactions", QUESTION)
    assert "5,000,000.00 төгрөг" in result.text
    assert any("2 мөрийг" in c for c in result.caveats)


def test_flagged_row_without_identical_partner_is_counted(load_transactions):
    connection = load_transactions([
        tx("2025-02", "5000000.00", DIPLOMAT, duplicate=True),
        tx("2025-02", "7000000.00", DIPLOMAT, duplicate=True),  # different amount: not a copy
    ])
    result = answer_sql(connection, "transactions", QUESTION)
    assert "12,000,000.00 төгрөг" in result.text
    assert not any("Давхардсан" in c for c in result.caveats)


def test_average_is_not_divided_twice(load_transactions):
    # Regression test: the average used to be shown 100x too small.
    connection = load_transactions([
        tx("2025-01", "10000000.00", "Сангийн яам"),
        tx("2025-02", "20000000.00", "Сангийн яам"),
    ])
    result = answer_sql(connection, "transactions", "2025 онд гүйлгээний дундаж дүн хэд вэ?")
    assert "15,000,000.00 төгрөг" in result.text


def test_ranking_groups_case_variants(load_transactions):
    connection = load_transactions([
        tx("2025-05", "4000000.00", "ЗГБНҮГазар"),
        tx("2025-06", "4000000.00", "ЗГБНҮГАЗАР"),
        tx("2025-06", "5000000.00", "Сангийн яам"),
    ])
    result = answer_sql(connection, "transactions", "2025 онд хамгийн их мөнгө авсан хүлээн авагч?")
    first_line = result.text.splitlines()[1]
    # Case variants merge, and the verified alias shows the full name.
    assert first_line.startswith("1. Засгийн газрын байруудын нийтлэг үйлчилгээний газар")
    assert "8,000,000.00" in first_line


def test_year_not_in_data_is_reported_not_guessed(load_transactions):
    connection = load_transactions([tx("2025-01", "1000000.00", "Сангийн яам")])
    result = answer_sql(connection, "transactions", "2023 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert result.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга. 2023 оны")


def test_unknown_recipient_is_not_matched_to_another(load_transactions):
    connection = load_transactions([tx("2025-01", "1000000.00", "Сангийн яам")])
    result = answer_sql(connection, "transactions", "2025 онд Улсын драмын театрт нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "яг таарсангүй" in result.text


@pytest.mark.parametrize(
    ("text", "million", "expected"),
    [("1,234.56", False, 123456), ("0.1", True, 10_000_000), ("456810.9", True, 45_681_090_000_000)],
)
def test_amount_hundredths(text, million, expected):
    assert _amount_hundredths(text, million=million) == expected


def test_amount_with_too_many_decimals_is_rejected():
    with pytest.raises(ValueError):
        _amount_hundredths("1.005")


def test_outdated_index_asks_for_reingest(tmp_path):
    path = tmp_path / "old.sqlite3"
    old = connect(path)
    old.execute("PRAGMA user_version = 1")
    old.close()
    with pytest.raises(RuntimeError, match="ingest"):
        connect(path)
    connect(path, rebuild_if_outdated=True).close()  # ingest path rebuilds it


def test_no_year_means_whole_period_and_gaps_are_reported(load_transactions):
    connection = load_transactions([
        tx("2024-06", "1000000.00", DIPLOMAT),
        tx("2024-09", "2000000.00", DIPLOMAT),  # 2024-07 and 2024-08 have no report
        tx("2025-01", "4000000.00", DIPLOMAT),
    ])
    result = answer_sql(connection, "transactions", f"{DIPLOMAT}т нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "2024-06 – 2025-01 хугацааны" in result.text
    assert "7,000,000.00 төгрөг" in result.text
    assert any("2024-07, 2024-08" in caveat for caveat in result.caveats)


def test_year_outside_data_says_which_period_exists(load_transactions):
    connection = load_transactions([tx("2025-01", "1000000.00", DIPLOMAT)])
    result = answer_sql(connection, "transactions", f"2019 онд {DIPLOMAT}т хэдэн төгрөг шилжүүлсэн бэ?")
    assert result.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга. 2019 оны")
    assert "2025-01 – 2025-01" in result.text


def test_copy_after_missing_month_is_counted_as_late_payment(load_transactions):
    connection = load_transactions([
        tx("2024-07", "12000000.00", DIPLOMAT),
        # no 2024-08 report at all
        tx("2024-09", "12000000.00", DIPLOMAT, duplicate=True, row_no="1"),
        tx("2024-09", "12000000.00", DIPLOMAT, duplicate=True, row_no="2"),  # csv row 4: August's rent, late
    ])
    result = answer_sql(connection, "transactions", f"2024 онд {DIPLOMAT}т нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "36,000,000.00 төгрөг" in result.text  # all three counted
    warning = next(c for c in result.caveats if "Хоцорсон төлбөр" in c)
    assert "CSV мөр 4 нь 2024-08 сарынх байж болно" in warning
    assert "12,000,000.00 төгрөгөөр бага" in warning  # the total if it was a duplicate after all
    assert not any("Давхардсан" in c for c in result.caveats)


def test_one_late_copy_per_missing_month_the_rest_are_duplicates(load_transactions):
    connection = load_transactions([
        tx("2024-07", "12000000.00", DIPLOMAT),
        tx("2024-09", "12000000.00", DIPLOMAT, duplicate=True),
        tx("2024-09", "12000000.00", DIPLOMAT, duplicate=True),
        tx("2024-09", "12000000.00", DIPLOMAT, duplicate=True),  # only 1 month missing -> duplicate
    ])
    result = answer_sql(connection, "transactions", f"2024 онд {DIPLOMAT}т нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "36,000,000.00 төгрөг" in result.text
    assert any("Хоцорсон төлбөр" in c for c in result.caveats)
    assert any("Давхардсан байж болзошгүй" in c and "CSV мөр 5 = мөр 3" in c for c in result.caveats)
