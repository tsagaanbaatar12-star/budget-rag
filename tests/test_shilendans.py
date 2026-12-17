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
    other_org, _ = s.to_records({1: LINE}, org_id=42217, year=2025, month=2, recurring_id=7, data_id=2)
    rows += other_org  # same payment by ANOTHER organization is not a duplicate
    s.flag_duplicates(rows)
    assert [r["duplicate_candidate"] for r in rows] == ["true", "true", "false", "false"]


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


@pytest.mark.parametrize(
    ("history", "expected"),
    [
        ([{"id": 1, "status": True, "isLog": False, "createdAt": "2025-02-01"},
          {"id": 2, "status": True, "isLog": False, "createdAt": "2025-03-01"},     # resubmitted: wins
          {"id": 3, "status": False, "isLog": False, "createdAt": "2025-04-01"},    # withdrawn
          {"id": 4, "status": True, "isLog": True, "createdAt": "2025-05-01"}],     # log copy
         ("submitted", 2)),
        ([{"id": 5, "status": True, "isLog": False, "isEmptyReport": True, "createdAt": "2025-02-01"}],
         ("empty", None)),                                                          # "nothing to report"
        ([], ("missing", None)),
    ],
)
def test_month_submission_status(tmp_path, history, expected):
    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=lambda url, headers: json.dumps(history))
    assert s.month_submission(client, 4076, 6593, 2025, 1) == expected


def test_find_portfolio_orgs_labels_each_org(tmp_path):
    def fake_fetch(url, headers):
        assert "gap-organization-service" in url
        if "refTypeId%3A" not in url:  # an organization only the audit names is asked for by its id
            org_id = int(url.split("+id%3A")[1].split("&")[0])
            return json.dumps({"content": [{"id": org_id, "name": "Газар ", "budgetGovernor": 3, "refCityId": 12}]})
        if "refTypeId%3A31" in url:
            content = [{"id": 4076, "name": "Яам", "budgetGovernor": 1, "refCityId": 1},
                       {"id": 15686, "name": "Монголын  Үндэсний музей", "budgetGovernor": 3, "refCityId": 1},
                       {"id": 8001, "name": "Хархорум музей", "budgetGovernor": 3, "refCityId": 13}]
        else:
            content = [{"id": 33429, "name": "Биеийн тамир спортын улсын хороо", "budgetGovernor": 2, "refCityId": 1}]
        return json.dumps({"content": content, "totalElements": len(content)})

    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=fake_fetch)
    orgs = s.find_portfolio_orgs(client)
    assert orgs[0].id == 4076 and orgs[0].group == "Яам"  # the ministry always first
    by_id = {org.id: org for org in orgs}
    assert by_id[15686].name == "Монголын Үндэсний музей"
    assert (by_id[8001].group, by_id[8001].location) == ("Соёлын харьяа", "Аймаг")
    assert by_id[33429].group == "Спортын салбар"
    assert set(s.AUDITED_ORGS) <= set(by_id) and len(s.AUDITED_ORGS) == 6
    assert (by_id[34065].group, by_id[6169].group) == ("Спортын салбар", "Соёлын харьяа")


def test_collect_records_month_status_and_continues_after_errors(tmp_path):
    org_ok = s.Org(id=1, name="Театр", sector="Соёл", budget_governor=3, in_ulaanbaatar=True)
    org_bad = s.Org(id=2, name="Музей", sector="Соёл", budget_governor=3, in_ulaanbaatar=True)

    def fake_fetch(url, headers):
        if headers["orgId"] == "2":
            raise s.urllib.error.HTTPError(url, 500, "error", None, None)
        if "Recurrings" in url:
            return json.dumps({"data": [{"reportFormOrganizationRecurrings": [{"reportFormId": 1116, "id": 9}]}]})
        if "publishHistory" in url:
            month = int(s.urllib.parse.parse_qs(s.urllib.parse.urlparse(url).query)["month"][0])
            return json.dumps([] if month == 2 else [{"id": 100 + month, "status": True, "isLog": False,
                                                       "isEmptyReport": month == 3, "createdAt": "x"}])
        if "bodyInfo" in url:
            return json.dumps({"pages": [{"beginLine": 1, "endLine": 1}]})
        return json.dumps([{"col": c, "line": 1, "data": v} for c, v in LINE.items()])

    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=fake_fetch)
    records, months, problems = s.collect(client, [org_ok, org_bad], [2025], last_month={2025: 3}, log=lambda _: None)
    assert [r["org_name"] for r in records] == ["Театр"]  # only month 1 has lines
    assert [m["status"] for m in months] == ["submitted", "missing", "empty"]
    assert len(problems) == 1 and problems[0].startswith("org 2 2025")  # the failing org did not stop the run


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


def test_form_template_without_id_means_no_form_that_year(tmp_path):
    # Seen for an org that joined Shilendans in 2024: the 2023 list has the form but no "id".
    body = {"data": [{"reportFormOrganizationRecurrings": [{"reportFormId": 1116, "name": "…"}]}]}
    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=lambda url, headers: json.dumps(body))
    assert s.find_recurring_id(client, 97404, 2023) is None


def test_unexpected_response_skips_only_that_org_year(tmp_path):
    org_x = s.Org(id=3, name="Холбоо", sector="Соёл", budget_governor=3, in_ulaanbaatar=True)
    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=lambda url, headers: json.dumps({"data": "??"}))
    records, months, problems = s.collect(client, [org_x], [2024, 2025], log=lambda _: None)
    assert records == [] and len(problems) == 2  # both years reported, the run did not crash


def test_org_without_the_form_is_recorded_as_no_form_months(tmp_path):
    # Seen for Монгол кино нэгтгэл: listed in the portfolio but no form 1116 in any year.
    org_x = s.Org(id=5, name="Нэгтгэл", sector="Соёл", budget_governor=3, in_ulaanbaatar=True)
    client = s.Client(cache_dir=tmp_path, delay_seconds=0,
                      fetch=lambda url, headers: json.dumps({"data": [{"reportFormOrganizationRecurrings": []}]}))
    logged = []
    records, months, problems = s.collect(client, [org_x], [2025], last_month={2025: 3}, log=logged.append)
    assert records == [] and [m["status"] for m in months] == ["no_form"] * 3
    assert "маягт 1116 нийтлээгүй" in logged[0] and len(problems) == 1


def test_payment_without_recipient_is_kept_as_blank():
    line = {**LINE, "F": " ", "G": ""}  # no name and no register
    records, problems = s.to_records({1: line}, org_id=7, year=2025, month=6, recurring_id=1, data_id=2)
    assert records[0]["recipient_name"] == s.BLANK_RECIPIENT and records[0]["recipient_id"] == "recipient:blank"
    assert "recipient blank (kept)" in problems[0]


EXEC_LINES = {
    1: {"A": "100900034001", "B": "210101", "C": "НИЙТ ЗАРЛАГА", "D": "7718681800", "F": "7075728586.03",
        "recordId": "131208"},
    2: {"A": "100900034001", "B": "210304", "C": "Байрны түрээс", "D": "349197800", "E": "349197800",
        "F": "349197800", "parentId": "131208", "recordId": "221011", "sourceFrom": "integration"},
    3: {"A": "", "B": "", "C": "Тайлбар мөр"},
}


def test_execution_records_keep_tree_and_amounts():
    rows = s.execution_records(EXEC_LINES, org_id=4076, year=2025, month=12, recurring_id=6598, data_id=7140936)
    assert [r["econ_code"] for r in rows] == ["210101", "210304"]  # a line without a code is skipped
    rent = rows[1]
    assert rent["executed_to_date"] == "349197800.00" and rent["parent_id"] == "131208"
    assert rows[0]["approved_to_date"] == "0.00"  # empty cell -> 0, never a guess
    assert "rf=1590" in rent["source_url"] and "rm=12" in rent["source_url"]


def test_collect_execution_uses_the_newest_report_of_the_year(tmp_path):
    org_x = s.Org(id=9, name="Театр", sector="Соёл", budget_governor=3, in_ulaanbaatar=True)

    def fake_fetch(url, headers):
        if "Recurrings" in url:
            return json.dumps({"data": [{"reportFormOrganizationRecurrings": [{"reportFormId": 1590, "id": 5}]}]})
        if "publishHistory" in url:
            month = int(s.urllib.parse.parse_qs(s.urllib.parse.urlparse(url).query)["month"][0])
            return json.dumps([{"id": 700 + month, "status": True, "isLog": False, "createdAt": "x"}] if month <= 10 else [])
        if "bodyInfo" in url:
            return json.dumps({"pages": [{"beginLine": 1, "endLine": 3}]})
        return json.dumps([{"col": c, "line": n, "data": v} for n, cells in EXEC_LINES.items() for c, v in cells.items()])

    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=fake_fetch)
    records, problems = s.collect_execution(client, [org_x], [2025], log=lambda _: None)
    assert problems == [] and {r["report_month"] for r in records} == {"2025-10"}  # Nov, Dec not filed yet


def test_payer_account_is_kept():
    records, _ = s.to_records({1: LINE}, org_id=4076, year=2025, month=2, recurring_id=1, data_id=2)
    assert records[0]["payer_account"] == "100900034001"


def test_blank_account_cell_takes_the_account_above():
    lines = {1: {"A": "100900034001", "B": "2101", "C": "Цалин"}, 2: {"A": "", "B": "210102", "C": "Нэмэгдэл", "F": "5"}}
    rows = s.execution_records(lines, org_id=4076, year=2024, month=12, recurring_id=1, data_id=2)
    assert [r["account"] for r in rows] == ["100900034001", "100900034001"]


def test_account_number_forms():
    assert s.account_number("Төрийн сан 100200208009") == "100200208009"
    assert s.account_number("860090100110034010") == "100110034010"
    assert s.account_number("100900034001 Улсын дуурь") == "100900034001"
    assert s.account_number("80101") == "80101"   # a programme code, not an account: left as is
