"""Shilendans collector: cleaning rules and caching. No network: a fake fetch is used."""
from __future__ import annotations

import json

import pytest

from budget_rag import shilendans as s
from budget_rag.ingestion import register_conflicts, unify_by_recipient_id


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5112303", "5112303"),        # organization: kept
        (" 2 615 ", "2615"),
        ("***", "person:hidden"),      # Shilendans hid a private person
        ("", ""),
    ],
)
def test_recipient_id(raw, expected):
    assert s.recipient_id(raw) == expected


def test_citizen_register_is_hashed_not_stored():
    value = s.recipient_id("УБ12345678")
    assert value.startswith("person:")
    assert "12345678" not in value
    assert value == s.recipient_id("уб 12345678")  # same person -> same id


@pytest.mark.parametrize(
    ("text", "expected"),
    [("2025-01-31", "2025-01-31"), ("2025-01-31 21:35:27", "2025-01-31"), ("2025.03.07", "2025-03-07"), ("бичээгүй", None)],
)
def test_parse_date(text, expected):
    assert s.parse_date(text) == expected


def test_parse_amount():
    assert str(s.parse_amount("8 383 125.71")) == "8383125.71"
    assert s.parse_amount("") is None
    assert s.parse_amount("abc") is None


LINE = {"A": "2025-02-03", "B": "100900034001", "C": "Төрийн сан", "D": "210304", "E": "Байрны түрээс",
        "F": "Дипломат  байгууллагын үйлчилгээ эрхлэх газар", "G": "5112303", "H": "2705106394",
        "I": "18747120", "J": "Байрны түрээс", "K": "Хаяг", "L": ""}


def test_to_records_maps_columns_and_drops_accounts():
    records, problems = s.to_records({1: LINE, 2: {"A": "2025-01-05", "C": "Төрийн сан"}},
                                     org_id=4076, year=2025, month=1, recurring_id=6593, data_id=99)
    assert len(records) == 1 and len(problems) == 1  # line 2 has no amount -> reported, not guessed
    row = records[0]
    assert row["amount_mnt"] == "18747120.00"
    assert row["recipient_name"] == "Дипломат байгууллагын үйлчилгээ эрхлэх газар"  # spaces collapsed
    assert row["econ_code"] == "210304"
    assert row["report_month_date_mismatch"] == "true"  # paid in Feb, reported for Jan
    assert "rm=1" in row["source_url"] and "rfor=6593" in row["source_url"]
    assert "2705106394" not in json.dumps(row, ensure_ascii=False)  # recipient bank account not kept
    assert set(row) == set(s.CSV_FIELDS)


def test_flag_duplicates():
    rows, _ = s.to_records({1: LINE, 2: LINE, 3: {**LINE, "I": "5000000"}},
                           org_id=4076, year=2025, month=2, recurring_id=6593, data_id=1)
    s.flag_duplicates(rows)
    assert [r["duplicate_candidate"] for r in rows] == ["true", "true", "false"]


def test_client_caches_and_counts_requests(tmp_path):
    calls = []

    def fake_fetch(url, headers):
        calls.append((url, headers))
        return json.dumps([{"id": 7, "status": True, "createdAt": "2025-01-31"}])

    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=fake_fetch)
    first = client.get("/x", {"a": 1}, 4076)
    second = client.get("/x", {"a": 1}, 4076)
    assert first == second and len(calls) == 1 and client.requests_made == 1
    assert calls[0][1]["User-Agent"] == s.USER_AGENT and calls[0][1]["orgId"] == "4076"


def test_month_data_id_picks_latest_valid_submission(tmp_path):
    history = [
        {"id": 1, "status": True, "isLog": False, "createdAt": "2025-02-01"},
        {"id": 2, "status": True, "isLog": False, "createdAt": "2025-03-01"},   # resubmitted: wins
        {"id": 3, "status": False, "isLog": False, "createdAt": "2025-04-01"},  # withdrawn
        {"id": 4, "status": True, "isLog": True, "createdAt": "2025-05-01"},    # log copy
    ]
    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=lambda url, headers: json.dumps(history))
    assert s.month_data_id(client, 4076, 6593, 2025, 1) == 2


def rec(name, rid):
    return {"recipient_canonical": name, "recipient_id": rid}


def test_same_register_merges_only_company_type_variants():
    records = [rec("НИК ХХК", "2075261"), rec("НИК", "2075261"), rec("НИК ХХК", "2075261"),
               rec("Саммит компьютер технологи", "2789655"), rec("Чингис хаан музей", "2789655")]
    unify_by_recipient_id(records)
    assert {r["recipient_canonical"] for r in records[:3]} == {"НИК ХХК"}  # most common spelling
    # A register typed wrongly at the source must not merge two different bodies.
    assert records[3]["recipient_canonical"] != records[4]["recipient_canonical"]
    assert register_conflicts(records) == {"2789655": ["Саммит компьютер технологи", "Чингис хаан музей"]}


def test_hidden_people_are_never_merged_or_listed():
    records = [rec("Ганбат", "person:hidden"), rec("Тэмүүлэн", "person:hidden")]
    unify_by_recipient_id(records)
    assert [r["recipient_canonical"] for r in records] == ["Ганбат", "Тэмүүлэн"]
    assert register_conflicts(records) == {}


def test_two_hidden_people_paid_the_same_are_not_duplicates():
    person = {**LINE, "G": "***", "J": "Томилолт"}
    rows, _ = s.to_records({1: {**person, "F": "ДОРЖ А"}, 2: {**person, "F": "БОЛД Б"}},
                           org_id=4076, year=2025, month=3, recurring_id=6593, data_id=1)
    s.flag_duplicates(rows)
    assert [r["duplicate_candidate"] for r in rows] == ["false", "false"]
