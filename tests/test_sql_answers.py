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


def test_duplicate_candidates_are_excluded_and_reported(load_transactions):
    connection = load_transactions([
        tx("2025-02", "5000000.00", DIPLOMAT, duplicate=True, row_no="1"),
        tx("2025-02", "5000000.00", DIPLOMAT, duplicate=True, row_no="2"),
        tx("2025-03", "1000000.00", DIPLOMAT),
    ])
    result = answer_sql(connection, "transactions", f"2025 онд {DIPLOMAT}т нийт хэдэн төгрөг шилжүүлсэн бэ?")
    assert "1,000,000.00 төгрөг" in result.text
    assert any("2 мөрийг" in caveat for caveat in result.caveats)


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
    assert first_line.startswith("1. ЗГБНҮГазар") and "8,000,000.00" in first_line


def test_year_not_in_data_is_reported_not_guessed(load_transactions):
    connection = load_transactions([tx("2025-01", "1000000.00", "Сангийн яам")])
    result = answer_sql(connection, "transactions", "2023 онд нийт хэдэн төгрөг зарцуулсан бэ?")
    assert "2023 оны гүйлгээний мөр одоогийн санд алга" in result.text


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
