from dataclasses import replace

import pytest

from budget_rag import answer
from budget_rag.config import Settings
from budget_rag.retrieval import RetrievedChunk
from budget_rag.sql_answers import answer_sql
from budget_rag.verification import verify_payments, verify_rag

from conftest import org, tx

SETTINGS = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15)
CHUNKS = [
    RetrievedChunk("AUD-X", "Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан.", {"source_url": "https://example.org/a"}, 1),
    RetrievedChunk("AUD-Y", "Театрын санхүүжилт 2025 онд 12 сая төгрөг байсан.", {"source_url": "https://example.org/b"}, 1),
]


@pytest.fixture
def payments(load_transactions):
    return load_transactions([
        tx("2025-03", "6000000", "Тайз ХХК", org_id=1),
        tx("2025-03", "7000000", "Гэрэл ХХК", org_id=1, row_no="2"),
        tx("2025-03", "9000000", "Төрийн сан", org_id=1, row_no="3", description="Үлдэгдэл төвлөрүүлэв"),
        tx("2025-03", "20000000", "Тайз ХХК", org_id=2),
        tx("2025-04", "10000000", "Хөгжим ХХК", org_id=1),
    ], orgs=[org(1, "Хүүхдийн төв номын сан"), org(2, "Монголын Үндэсний музей")])


def assertion_result(db):
    return answer_sql(db, "transactions",
                      "Хүүхдийн төв номын сан 2025 оны 3-р сард Шилэн дансаар хэдэн гүйлгээгээр хэдэн төгрөг төлсөн бэ?")


def test_total_recomputed_from_scoped_published_rows(payments):
    result = assertion_result(payments)
    assert result.payment_claim.value == 1300000000 and len(result.payment_claim.csv_rows) == 2
    assert not verify_payments(payments, result)
    assert "13,000,000.00" in answer._sql_layers(result, payments).short
    assert "мөрүүд" in result.source_lines[0] and "2025-03" in result.source_lines[0]


@pytest.mark.parametrize("tamper", ["total", "month", "rows", "citation", "render", "duplicate"])
def test_total_is_withheld_when_a_check_fails(payments, tamper):
    result = assertion_result(payments)
    old = result.payment_claim
    if tamper == "total":
        result = replace(result, payment_claim=replace(old, value=old.value + 1))
    elif tamper == "month":
        result = replace(result, payment_claim=replace(old, month=4))
    elif tamper == "rows":
        result = replace(result, payment_claim=replace(old, csv_rows=old.csv_rows[:-1]))
    elif tamper == "citation":
        result = replace(result, source_lines=(result.source_lines[0].replace("2025-03", "2025-02"),))
    elif tamper == "render":
        result = replace(result, summary=result.summary.replace("13,000,000.00", "22,000,000.00"))
    else:
        payments.execute("UPDATE transactions SET duplicate_of = 1 WHERE csv_row = ?", (old.csv_rows[0],))
    assert verify_payments(payments, result)
    layer = answer._sql_layers(result, payments)
    assert layer.short.startswith(answer.NO_INFO) and not layer.sources


@pytest.mark.parametrize(("text", "expected"), [
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан [E1].", True),
    ("Музейн санхүүжилт 2025 онд 8,000,000 төгрөг байсан [E1].", True),
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан. [E1]", True),
    ("Музейн санхүүжилт 2025 онд 9 сая төгрөг байсан [E1].", False),
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан [E2].", False),
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан [E9].", False),
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан.", False),
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан [E1]. Театрын санхүүжилт 98 сая төгрөг байсан.", False),
    ("Нийслэлийн метро ашиглалтад орсон [E1].", False),
    ("Музейн санхүүжилт 2025 онд 8 сая төгрөг байгаагүй [E1].", False),
    ("Музейн санхүүжилт 2026 онд 8 сая төгрөг байсан [E1].", False),
])
def test_rag_checks_each_statement_against_its_cited_text(text, expected):
    assert verify_rag(text, [chunk.body for chunk in CHUNKS]) is expected


def test_rag_fallback_drops_the_unsupported_output(monkeypatch):
    monkeypatch.setattr(answer, "generate", lambda *args: "Музейн санхүүжилт 2025 онд 98 сая төгрөг байсан [E1].")
    result = answer._rag_layers("Музейн санхүүжилт хэд вэ?", CHUNKS, SETTINGS, False)
    assert "98 сая" not in result.text and not result.written_by
    assert "[E1] Музейн санхүүжилт 2025 онд 8 сая төгрөг байсан." in result.short
    assert "https://example.org/a" in result.sources[0]
