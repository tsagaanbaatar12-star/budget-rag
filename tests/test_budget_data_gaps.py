"""The December 2026 data gaps: the 2027 law and dated annexes, original laws, audited figures, form 1590 by month,
the other report group of form 1116 and the commission conclusions.

Collector tests use a fake fetch. Answer tests read the published index; their figures come from the source
documents (page or report named beside them), not from an earlier answer."""
from __future__ import annotations

import json
import sqlite3
import urllib.error
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from budget_rag import project_acceptance as acceptance
from budget_rag import shilendans as s
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect, connect_readonly
from budget_rag.execution_months import check_account, read_amount
from budget_rag.routing import route_question
from budget_rag.sql_execution_months import CutoffComparisonPlan, compare_cutoffs, month_spending
from budget_rag.planner import ExecutionCutoffPlan

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"


@pytest.fixture(scope="module")
def public():
    connection = connect_readonly(PUBLIC_INDEX_PATH)
    yield connection
    connection.close()


def ask(connection, question: str):
    return answer_turn(connection, OFFLINE, question)[0]


# --- collector ---------------------------------------------------------------------------------------------------

def test_silent_connection_is_tried_again_and_an_http_error_is_not(monkeypatch):
    calls = []

    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self): return b"{}"

    def silent_once(request, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise TimeoutError
        return Response()

    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    monkeypatch.setattr(s.urllib.request, "urlopen", silent_once)
    assert s._http_get("https://example.test", {}) == "{}" and len(calls) == 2

    def refused(request, timeout):
        calls.append(timeout)
        raise urllib.error.HTTPError("https://example.test", 500, "error", {}, None)

    calls.clear()
    monkeypatch.setattr(s.urllib.request, "urlopen", refused)
    with pytest.raises(urllib.error.HTTPError):
        s._http_get("https://example.test", {})
    assert len(calls) == 1


def test_state_enterprise_is_found_in_its_own_report_group(tmp_path):
    # Монгол кино нэгтгэл has no form 1116 in group 117, but files it in group 5.
    def fetch(url, headers):
        if "findGroupFormTypes" in url:
            return json.dumps([{"reportGroup": {"id": 117}}, {"reportGroup": {"id": 5}}])
        form = [{"reportFormId": 1116, "id": 108310}] if "reportGroupId=5&" in url else []
        return json.dumps({"data": [{"reportFormOrganizationRecurrings": form}]})

    client = s.Client(cache_dir=tmp_path, delay_seconds=0, fetch=fetch)
    assert s.find_recurring_id(client, 55033, 2025) is None
    assert s.find_other_group(client, 55033, 2025) == (5, 108310)


def test_merging_a_month_replaces_it_and_keeps_the_others(tmp_path):
    path, fields = tmp_path / "status.csv", ["org_id", "report_month", "status"]
    row = lambda month, status: {"org_id": 1, "report_month": month, "status": status}
    s.merge_csv(path, [row("2025-06", "submitted"), row("2025-09", "missing")], fields, set())
    again = [row("2025-09", "submitted")]
    for _ in range(2):  # a repeated run changes nothing
        assert s.merge_csv(path, again, fields, {("1", "2025-09")}) == 2
    assert path.read_text(encoding="utf-8").count("submitted") == 2


# --- form 1590 by month ------------------------------------------------------------------------------------------

def test_blank_zero_and_text_cells_stay_apart():
    assert [read_amount(cell) for cell in ("", "0", "12.5", "-")] == [(None, "b"), (0, "0"), (1250, "v"), (None, "x")]


def test_account_without_a_readable_total_is_rejected_with_its_reason():
    line = {"line_no": "1", "econ_code": "210101", "econ_name": "НИЙТ ЗАРЛАГА", "approved_year": "100",
            "approved_to_date": "", "executed_to_date": ""}
    account = check_account([line], set())
    assert account.basis == "rejected" and account.reason and account.amounts[2] is None


@pytest.fixture
def months(tmp_path: Path):
    """load({org: {"YYYY-MM": {account: (approved, plan to date, spent)}}}) in ₮ -> a connection."""
    connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)

    def load(reports):
        for org, held in reports.items():
            connection.execute("INSERT INTO organizations(org_id, org_name, org_group, sector, location, "
                               "budget_governor, register_no) VALUES (?, ?, '', 'Спорт', '', 3, '')", (org, f"Байгууллага {org}"))
            for month, accounts in held.items():
                connection.execute("INSERT INTO execution_reports VALUES (?, ?, 'submitted', 1, '', 1, 1, 'https://shilendans.gov.mn/t', '2026-12-16')",
                                   (org, month))
                for account, amounts in accounts.items():
                    connection.execute("INSERT INTO execution_accounts VALUES (?, ?, ?, 'total', '', ?, ?, ?, 'vvv')",
                                       (org, month, account, *(amount * 100 for amount in amounts)))
        return connection

    yield load
    connection.close()


def test_cutoff_comparison_leaves_out_an_organization_with_other_accounts(months):
    db = months({1: {"2025-09": {"100134010": (100, 80, 60)}, "2026-09": {"999934010": (100, 80, 66)}},
                 2: {"2025-09": {"100234010": (100, 80, 10)}, "2026-09": {"100234010": (100, 80, 10), "100235009": (900, 800, 700)}}})
    result = compare_cutoffs(db, CutoffComparisonPlan(2025, 2026, 9, None, "", "spent"))
    assert "ижил 1 байгууллага" in result.text and "+10.0%" in result.text
    assert any("Байгууллага 2" in note and "өөр данс" in note for note in result.caveats)
    named = compare_cutoffs(db, CutoffComparisonPlan(2025, 2026, 9, 2, "Байгууллага 2", "spent"))
    assert "өсөлт, бууралтыг бодоогүй" in named.text and "%" not in named.text


def test_one_month_is_the_difference_of_two_reports_never_their_sum(months):
    db = months({1: {"2026-08": {"A34010": (100, 50, 40)}, "2026-09": {"A34010": (100, 60, 55)}}})
    plan = ExecutionCutoffPlan(2026, 9, 1, False, ())
    assert "**15.00 төгрөг**" in month_spending(db, plan).text
    assert month_spending(db, replace(plan, month=8)) is None  # July is not held


def test_corrected_report_gives_no_month_figure(months):
    db = months({1: {"2026-08": {"A34010": (100, 50, 40)}, "2026-09": {"A34010": (100, 60, 30)}}})
    assert month_spending(db, ExecutionCutoffPlan(2026, 9, 1, False, ())) is None


def test_cutoff_questions_without_the_month_ending(public):
    answer = ask(public, "Яамны төв аппаратын 2025 оны 9 сар хүртэлх гүйцэтгэлийг 2026 оны 9 сар хүртэлхтэй харьцуулна уу")
    assert "5,167,732,830.01" in answer.short and "9,584,045,989.78" in answer.short  # reports rm=9, line НИЙТ ЗАРЛАГА
    assert "rm=9" in " ".join(answer.sources)
    plan = ask(public, "2026 оны 9 сар хүртэл төлөвлөснөөсөө хэдийг зарцуулсан бэ?")
    assert "Мөн хугацааны төлөвлөгөө" in plan.short


# --- laws and annexes ----------------------------------------------------------------------------------------------

def test_2027_question_uses_the_enacted_law(public):
    answer = ask(public, "Яамны 2027 оны батлагдсан төсөв хэд вэ?")
    assert "770.7 тэрбум" in answer.short and "lawId=17945013167532" in " ".join(answer.sources)
    row = public.execute("SELECT SUM(annual_funding_100th_mnt) FROM investments WHERE fiscal_year = 2027 "
                         "AND budget_status LIKE '5 дахь%' AND record_type = 'project'").fetchone()[0]
    assert abs(row / 1e8 - 319_733.1) < 0.6  # the law's capital spending, million ₮


def test_bill_and_enacted_annex_stay_apart(public):
    bill = ask(public, "Соёлын салбарын 2027 оны төсвийн төслийн хавсралтад хэдэн төсөл байсан бэ?")
    enacted = ask(public, "Соёлын салбарын 2027 онд хэдэн төсөл батлагдсан бэ?")
    assert "46 төсөл" in bill.short and "234.5" in bill.short
    assert "52 төсөл" in enacted.short and "204.1" in enacted.short


def test_2025_original_is_the_december_law(public):
    answer = ask(public, "Яамны 2025 оны анх баталсан төсөв тодотгосноос хэдээр ялгаатай вэ?")
    assert "2024-12-12" in answer.short and "525.4" in answer.short and "440.9" in answer.short


# --- audits ----------------------------------------------------------------------------------------------------------

def test_programme_question_never_gets_the_portfolio_total(public):
    for question in ("2025 оны аудитаар аялал жуулчлалын хөтөлбөрт хэдийг зарцуулсан бэ?",
                     "Аялал жуулчлалын хөтөлбөрт 2025 онд хэдийг зарцуулсан бэ?"):
        answer = ask(public, question)
        assert "4.5 тэрбум" in answer.short and "384" not in answer.short  # Table 10 of the 2025 audit
    assert NO_INFO in ask(public, "2024 оны аудитаар аялал жуулчлалын хөтөлбөрт хэдийг зарцуулсан бэ?").short


# --- reports and buildings -----------------------------------------------------------------------------------------

def test_report_status_of_one_month(public):
    assert "Тайлангаа ирүүлсэн" in ask(public, "Монгол кино нэгтгэлийн 2025 оны 5 сарын Шилэн дансны тайлан байгаа юу?").short
    assert NO_INFO in ask(public, "Чингис хаан музейн 2026 оны 12-р сарын Шилэн дансны тайлан байгаа юу?").short


def test_commission_conclusions_hold_no_person_and_no_unverified_code():
    records = acceptance.load_records()
    assert len(records) == 42
    for record in records:
        assert record["link"] in {"name_and_place", "unverified"} and record["url"].startswith("https://mocsty.gov.mn/")
        assert record["link"] == "name_and_place" or not record["project_ids"]
        assert date.fromisoformat(record["date"]).year in {2023, 2024, 2025}


def test_finished_building_cites_its_conclusion(public):
    answer = ask(public, "Завхан аймгийн театрын барилга дууссан уу?")
    assert "2025-08-28" in answer.short and "#page=1" in answer.sources[0]


def test_building_without_a_conclusion_shows_the_plan_as_a_plan(public):
    answer = ask(public, "Байгалийн түүхийн музейн барилга хэзээ дуусах вэ?")
    assert answer.short.startswith(NO_INFO) and "2020–2028" in answer.short and "төлөвлөгөө" in answer.short


def test_commission_list_keeps_to_the_aimag_asked(public):
    assert "**1** ажил" in ask(public, "Архангай аймагт ямар барилга ашиглалтад орсон бэ?").short
    assert NO_INFO in ask(public, "Орхон аймагт ямар барилга ашиглалтад орсон бэ?").short


def test_another_ministry_building_is_not_answered_here():
    assert route_question("Шинэ нисэх онгоцны буудлын барилга хэзээ дуусах вэ?").kind == "rag"
    assert route_question("Улаанбаатарын метроны төсөл хэзээ дуусах вэ?").dataset != "project_acceptance"


def test_coverage_report_counts_before_and_after(tmp_path):
    import sqlite3

    from budget_rag.coverage_report import report

    old = tmp_path / "old.sqlite3"
    sqlite3.connect(old).close()  # an index without the tables counts as 0
    text = report(PUBLIC_INDEX_PATH, old)
    assert "| 2027 | анх баталсан хууль | 0 | 176 |" in text and "Монголын байт харвааны холбоо" in text


def test_whole_report_pages_rank_lower_unless_asked_about():
    from budget_rag.retrieval import _ASKS_FULL_REPORT

    assert not _ASKS_FULL_REPORT.search("Соёлын салбарын хөрөнгө оруулалтыг хэрхэн зохицуулах вэ?")
    assert _ASKS_FULL_REPORT.search("Гадаадын зээл тусламжаар ямар төсөл хэрэгжүүлж байна вэ?")
    assert _ASKS_FULL_REPORT.search("Үндэсний аудит яамнаас ямар зөрчил илрүүлсэн бэ?")


@pytest.mark.parametrize("asked, expected", [
    ("Дархан-Уул аймгийн Соёл, урлагийн газар 2025 онд", 13084),  # the long name has tourism and youth in it
    ("Дархан-Уул аймгийн соёлын газрын төсөв", 13084),
    ("Өвөрхангай аймгийн соёл, урлагийн газрын төсөв", 6169),
    ("Орхон аймгийн биеийн тамир, спортын газрын төсөв", 34065),
    ("Соёл урлагийн газрын төсөв", 33702),
    ("Хан-Уул дүүргийн соёл урлагийн газрын төсөв", None),  # not in the portfolio: never the national agency
])
def test_department_names_are_not_confused(asked, expected):
    from budget_rag.recipients import find_mention, loose_key
    from budget_rag.sql_common import _named_orgs

    names = {13084: "Дархан-Уул аймгийн Соёл, урлаг, аялал жуулчлал, залуучуудын газар",
             6169: "Өвөрхангай аймгийн соёл, урлагийн газар", 33702: "Соёл урлагийн газар",
             34065: "Орхон аймгийн Биеийн тамир спортын газар"}
    found = find_mention(asked, {loose_key(name): str(number) for number, name in names.items()})
    assert (int(found.name) if found else None) == expected
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE organizations (org_id, org_name)")
        db.executemany("INSERT INTO organizations VALUES (?, ?)", names.items())
        assert [number for number, _ in _named_orgs(db, asked)] == ([expected] if expected else [])


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
def test_first_months_are_not_answered_with_the_whole_year():
    from budget_rag.db import connect_readonly

    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        answer, route, _ = answer_turn(db, OFFLINE, "2025 оны эхний 9 сард Чингис хаан музей хэдэн төгрөг зарцуулсан бэ?")
    assert route.dataset == "execution" and "2025-09" in " ".join(answer.sources)
