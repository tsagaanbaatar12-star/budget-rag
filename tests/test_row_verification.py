from dataclasses import replace

import pytest

from budget_rag.answer import NO_INFO, _sql_layers, answer_layers
from budget_rag.budget_law import AMENDED, ORIGINAL
from budget_rag.config import Settings
from budget_rag.db import connect
from budget_rag.investment_annex import STATUS
from budget_rag.sql_answers import answer_sql
from budget_rag.sql_budget import MINISTER
from budget_rag.sql_investments import project_fields
from budget_rag.verification import verify_rows

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)


@pytest.fixture
def index(tmp_path):
    db = connect(tmp_path / 'verification.sqlite3')
    with db:
        for version, value, name in [(ORIGINAL, 100, "initial"), (AMENDED, 150, "amended")]:
            for article in ("4", "7", "8", "6.1"):
                db.execute("INSERT INTO national_budget VALUES (2025, ?, '2025-05-01', ?, 0, ?, '', 0, ?, ?)",
                           (version, article, MINISTER if article == "6.1" else "", value * 10**8,
                            f"https://example.org/{name}"))
        db.execute("INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                   "soum_or_district,total_cost_100th_mnt,annual_funding_100th_mnt,source_url,source_status,"
                   "fiscal_year,budget_status,end_year,source_page) "
                   "VALUES (1,'project','Соёл','УТ2103400029','Олон угсаатны театрын барилга','Ховд','',"
                   "20000000000,11000000000,'https://example.org/annex','өргөн мэдүүлсэн',2027,?,2028,32)", (STATUS,))
    return db


def version_result(index):
    return answer_sql(index, "budget", "Яамны 2025 оны анх баталсан төсөв хэд байсан бэ? Тодотголоор хэд болсон бэ?")


def test_both_budget_versions_have_separate_row_claims_and_sources(index):
    result = version_result(index)
    assert [c.version for c in result.claims] == [ORIGINAL, AMENDED]
    assert not verify_rows(index, result)
    assert "150.0 сая" in _sql_layers(result, index).short


@pytest.mark.parametrize(("field", "wrong", "problem"), [
    ("year", 2024, "year"), ("version", AMENDED, "version"), ("value", 15000000000, "value"),
    ("row_id", -1, "row"), ("field", "end_year", "field"),
])
def test_conflicting_row_claim_withholds_amount(index, field, wrong, problem):
    result = version_result(index)
    result = replace(result, claims=(replace(result.claims[0], **{field: wrong}), *result.claims[1:]))
    assert problem in verify_rows(index, result)
    answer = _sql_layers(result, index)
    assert answer.short.startswith(NO_INFO) and "150.0 сая" not in answer.text and not answer.sources


def test_changed_render_or_link_is_rejected(index):
    result = version_result(index)
    assert "render" in verify_rows(index, replace(result, summary=result.summary.replace("150.0 сая", "999.0 сая")))
    assert "citation" in verify_rows(index, replace(result, source_lines=result.source_lines[1:]))
    wrong = replace(result.claims[0], summary=("999.0 сая төгрөг",))
    changed = replace(result, claims=(wrong,), summary="999.0 сая төгрөг")
    assert "displayed_value" in verify_rows(index, changed)


def test_project_funding_and_cost_are_verified_separately(index):
    result = project_fields(index, 2027, STATUS, "УТ2103400029", ("funding", "cost", "end_year"))
    assert [c.field for c in result.claims] == ["annual_funding_100th_mnt", "total_cost_100th_mnt", "end_year"]
    assert not verify_rows(index, result)
    assert "110,000,000.00" in _sql_layers(result, index).short
    wrong = replace(result, source_lines=tuple(s.replace("page=32", "page=33") for s in result.source_lines))
    assert "citation" in verify_rows(index, wrong)
    wrong_amounts = result.text.replace("110,000,000.00", "<tmp>").replace("200,000,000.00", "110,000,000.00")
    assert "render" in verify_rows(index, replace(result, text=wrong_amounts.replace("<tmp>", "200,000,000.00")))
    scope = result.claims[0].scope.replace("2027", "2026")
    assert "displayed_scope" in verify_rows(index, replace(result, claims=(replace(result.claims[0], scope=scope),)))


def test_national_versions_cite_their_own_urls(index):
    result = answer_sql(index, "national", "Монгол Улсын 2025 оны нийт төсөв хэд вэ?")
    assert len(result.claims) == 6 and not verify_rows(index, result)
    assert result.source_lines[0].endswith("/amended)") and result.source_lines[1].endswith("/initial)")


def test_shared_entry_point_withholds_corrupted_verified_result(index, monkeypatch):
    from budget_rag import answer as engine

    execute = engine.execute_plan

    def corrupted(connection, plan):
        result = execute(connection, plan)
        return replace(result, summary=result.summary.replace("150.0 сая", "900.0 сая"))

    monkeypatch.setattr(engine, "execute_plan", corrupted)
    answer, _ = answer_layers(index, OFFLINE, "Яамны багцын 2025 оны тодотгосон хуулиар баталсан нийт зарлага хэд вэ?")
    assert answer.short.startswith(NO_INFO) and not answer.sources



def test_budget_csv_citation_checks_real_row_number(index):
    with index:
        index.execute("INSERT INTO budget_facts (source_row,status,agency,fiscal_year,measure,amount_100th_mnt,"
                      "source_url,as_of,note) VALUES ('21',?,'Яам',2026,'нийт зардал',35000000000,"
                      "'https://example.org/csv','2026-10-16','')", (AMENDED,))
    task = "Яамны 2026 оны нийт төсөв хэд вэ?"
    result = answer_sql(index, "budget", task)
    assert result.claims and not verify_rows(index, result)
    assert "350.0 сая" in _sql_layers(result, index).short

    cite = result.source_lines[0].replace("мөр 21)", "мөр 22)")
    changed = replace(result, source_lines=(cite,), claims=(replace(result.claims[0], citation=cite),))
    assert "citation" in verify_rows(index, changed)


def test_verifier_rereads_the_index_row(index):
    result = version_result(index)
    with index:
        index.execute("UPDATE national_budget SET amount_100th_mnt = amount_100th_mnt + 1 WHERE rowid = ?",
                      (result.claims[0].row_id,))
    assert "value" in verify_rows(index, result)
