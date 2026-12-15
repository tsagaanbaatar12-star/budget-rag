"""The coverage catalog: what the index holds, told apart by fixed checks (sql_coverage.check_coverage)."""
from __future__ import annotations

import pytest
from conftest import execution_row, org, tx

from budget_rag.sql_coverage import CoverageQuery, _coverage_answer, check_coverage
from budget_rag.sql_reporting import _monthly_report_status

LIBRARY, THEATRE, MUSEUM = 21094, 25193, 30000
ORG_PAGE = f"[Шилэн данс — байгууллагын хуудас](https://shilendans.gov.mn/organization/{LIBRARY})"
ORGS = [org(LIBRARY, "Хүүхдийн төв номын сан"), org(THEATRE, "Ойрад театр"), org(MUSEUM, "Шинэ музей")]
MONTHS = [(LIBRARY, "2025-02", "submitted"), (LIBRARY, "2025-03", "empty"), (LIBRARY, "2025-04", "missing"),
          (LIBRARY, "2025-05", "submitted"), (THEATRE, "2025-03", "no_form")]
EXECUTION = [
    execution_row(LIBRARY, 2025, 1, "210101", "100", name="Цалин"),
    execution_row(THEATRE, 2025, 1, "210101", "-100", name="Цалин"),  # negative: the checks leave nothing to use
    execution_row(MUSEUM, 2025, 1, "210101", "100", name="Цалин", month=11),
]


@pytest.fixture
def index(load_transactions):
    connection = load_transactions([tx("2025-02", "9000000", "Нийлүүлэгч", org_id=LIBRARY)],
                                   orgs=ORGS, months=MONTHS, execution=EXECUTION)
    with connection:
        connection.executemany("INSERT INTO culture_statistics VALUES (?, ?, ?, ?, ?, ?)", [
            (2025, "Улсын дүн", "museum", 3650, 2, "https://mocsty.gov.mn/uploads/a.pdf"),
            (2025, "Увс", "arts", 70, 3, "https://mocsty.gov.mn/uploads/a.pdf"),
        ])
    return connection


def check(connection, dataset, **query):
    return check_coverage(connection, CoverageQuery(dataset, **query))


@pytest.mark.parametrize(("month", "status"), [
    (2, "available"), (3, "nothing_to_report"), (4, "not_published"), (5, "no_rows")])
def test_the_report_states_of_a_month_are_told_apart(index, month, status):
    found = check(index, "payments_1116", year=2025, month=month, org_id=LIBRARY)
    assert found.status == status and found.has_figure == (status == "available")
    assert found.periods == {status: (f"2025-{month:02d}",)}
    # these rows carry no form-1116 link to build the month's from: the organization's page, labelled as that
    assert found.sources == (ORG_PAGE,)
    assert ("тэг гэсэн үг биш" in found.message) == (status != "available")


def test_an_empty_report_names_its_month_and_the_nearest_payments(index):
    found = check(index, "payments_1116", year=2025, month=3, org_id=LIBRARY)
    assert "2025 оны 3-р сар" in found.message and "тайлагнах гүйлгээгүй гэж мэдэгдсэн" in found.message
    assert found.nearby[0].sources[0].startswith("[Шилэн данс](https://shilendans.gov.mn/test")
    assert [near.message for near in found.nearby] == ["Гүйлгээтэй хамгийн ойрын өмнөх сар: 2025-02."]


def test_a_missing_form_and_several_states(index):
    assert check(index, "payments_1116", year=2025, month=3, org_id=THEATRE).status == "form_not_found"
    year = check(index, "payments_1116", year=2025)
    assert year.status == "mixed" and year.has_figure
    assert year.facts["org_months"] == {"available": 1, "nothing_to_report": 1, "not_published": 1, "no_rows": 1,
                                        "form_not_found": 1}


@pytest.mark.parametrize("query", [{"year": 2022}, {"year": 2025, "month": 1, "org_id": LIBRARY},
                                   {"year": 2025, "org_id": 999}, {"year": 2025, "daily": True}])
def test_what_1116_does_not_hold(index, query):
    found = check(index, "payments_1116", **query)
    assert found.status == "not_in_index" and not found.has_figure
    assert found.message.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")


def test_an_unusable_1590_report_is_not_a_missing_one(index):
    assert check(index, "execution_1590", year=2025, org_id=LIBRARY).status == "available"
    found = check(index, "execution_1590", year=2025, org_id=THEATRE)
    assert found.status == "unusable" and not found.has_figure
    assert "1590 тайлан бий" in found.message and "одоогийн санд алга" in found.message
    assert "org=25193" in found.sources[0]
    assert check(index, "execution_1590", year=2025).status == "partial"


@pytest.mark.parametrize("query", [{"year": 2024}, {"year": 2025, "org_id": MUSEUM, "month": 12},
                                   {"year": 2025, "daily": True}])
def test_what_1590_does_not_hold(index, query):
    found = check(index, "execution_1590", **query)
    assert found.status == "not_in_index" and "одоогийн санд алга" in found.message


def test_a_1590_month_is_the_one_the_report_ends_at(index):
    assert check(index, "execution_1590", year=2025, org_id=MUSEUM, month=11).status == "available"


def test_daily_unique_visitors_are_never_made_from_a_yearly_total(index):
    found = check(index, "culture_statistics", year=2025, metric="museum", daily=True, unique_people=True)
    assert found.status == "not_in_index" and "одоогийн санд алга" in found.message
    assert "3,650" not in found.message and "10 " not in found.message  # no daily figure (3650 / 365)
    near = found.nearby[0]
    assert "2025 оны жилийн дүн" in near.message and "3,650" in near.message and "давхардалгүй" in near.message
    assert near.sources[0].startswith("[ССАЖЗЯ, 2025")


def test_statistics_indicators_and_places(index):
    found = check(index, "culture_statistics")
    assert found.facts["levels"] == {"Увс": ("arts",), "Улсын дүн": ("museum",)}
    assert check(index, "culture_statistics", scope="Увс", metric="arts").periods == {"arts": ("2025",)}
    assert check(index, "culture_statistics", scope="Увс", metric="museum").status == "not_in_index"
    assert check(index, "culture_statistics", year=2022).status == "not_in_index"


@pytest.mark.parametrize("query", [
    CoverageQuery("payments"), CoverageQuery("payments_1116", month=3), CoverageQuery("execution_1590", metric="x"),
    CoverageQuery("culture_statistics", metric="x"), CoverageQuery("budget_law", version="x")])
def test_a_caller_mistake_raises(index, query):
    with pytest.raises(ValueError):
        check_coverage(index, query)


def test_the_general_answer_tells_the_states_apart(index):
    answer = _coverage_answer(index)
    assert "«тайлагнах гүйлгээгүй» гэж мэдэгдсэн 1" in answer.summary and "маягт олдоогүй 1" in answer.summary
    assert "тайлангийн дүнг бүрэн ашиглах боломжгүй" in answer.summary
    assert "давхардалгүй хүний тоо алга" in answer.summary
    assert any("маягт 1116" in source for source in answer.source_lines[:3])
    assert ";" not in answer.summary


# --- a 1116 link is labelled by what it opens ---

def form_1116(month: int) -> str:
    return f"https://shilendans.gov.mn/organization/{LIBRARY}?ry=2025&group=117&rfor=83548&rf=1116&rm={month}"


def test_a_monthly_form_link_and_an_organization_page_get_their_own_labels(load_transactions):
    row = tx("2025-02", "9000000", "Нийлүүлэгч", org_id=LIBRARY) | {"source_url": form_1116(2)}
    connection = load_transactions([row], orgs=ORGS, months=MONTHS + [(LIBRARY, "2024-03", "empty")])
    found = check(connection, "payments_1116", year=2025, month=3, org_id=LIBRARY)
    assert found.status == "nothing_to_report" and "тэг гэсэн үг биш" in found.message
    assert found.sources == (f"[Шилэн данс, 2025-03, маягт 1116]({form_1116(3)})",)
    assert found.nearby[0].sources == (f"[Шилэн данс, 2025-02, маягт 1116]({form_1116(2)})",)
    # 2024 has no row to build a month's link from: the label names no month and no form
    older = check(connection, "payments_1116", year=2024, month=3, org_id=LIBRARY)
    assert older.sources == (ORG_PAGE,)
    chat = "Хүүхдийн төв номын сан {} оны 3-р сарын тайлангаа Шилэн дансанд мэдэгдсэн үү?"
    assert _monthly_report_status(connection, chat.format(2025)).source_lines == found.sources
    assert _monthly_report_status(connection, chat.format(2024)).source_lines == (ORG_PAGE,)


# --- form 1590: the portfolio at one cut-off month ---

def cut_off_index(load_transactions, *rows, orgs=ORGS):
    return load_transactions([tx("2026-01", "9000000", "Нийлүүлэгч", org_id=LIBRARY)], orgs=orgs,
                             execution=list(rows))


def report(org_id: int, month: int, amount: str = "100") -> dict:
    return execution_row(org_id, 2026, 1, "210101", amount, name="Цалин", month=month)


def test_a_portfolio_month_counts_only_the_reports_cut_off_at_it(load_transactions):
    without_report = org(40000, "Тайлангүй театр")
    connection = cut_off_index(load_transactions, report(LIBRARY, 10), report(THEATRE, 10, "-100"),
                               report(MUSEUM, 11), orgs=ORGS + [without_report])
    found = check(connection, "execution_1590", year=2026, month=10)
    assert found.status == "partial" and found.has_figure
    assert found.facts["covered_orgs"] == 2 and found.facts["portfolio_orgs"] == 4
    assert found.facts["org_ids"] == {"available": (LIBRARY,), "unusable": (THEATRE,)}  # the November one is out
    assert found.periods == {"available": ("2026-10",), "unusable": ("2026-10",)}
    assert "4 байгууллагаас 2 байгууллагынх" in found.message
    assert "бүрэн ашиглах 1, хэсэгчлэн 0, боломжгүй 1" in found.message
    assert "2026 оны эхнээс 10-р сар хүртэлх өссөн дүн" in found.message and "таслах сар" in found.message
    assert "бүх багцын дүн биш" in found.message
    assert "Хүүхдийн төв номын сан: дүнг бүрэн ашиглана" in found.message
    assert "Ойрад театр: дүнг ашиглах боломжгүй" in found.message and "Шинэ музей" not in found.message
    assert len(found.sources) == 2 and not any(f"org={MUSEUM}" in source for source in found.sources)
    assert "11-р сараар 1 байгууллага" in found.nearby[0].message
    assert "1 байгууллагын 2026 оны тайлан санд алга" in found.nearby[0].message


def test_a_portfolio_month_without_a_usable_or_any_report(load_transactions):
    connection = cut_off_index(load_transactions, report(THEATRE, 10, "-100"), report(MUSEUM, 11))
    unusable = check(connection, "execution_1590", year=2026, month=10)
    assert unusable.status == "unusable" and not unusable.has_figure
    assert unusable.message.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    absent = check(connection, "execution_1590", year=2026, month=5)
    assert absent.status == "not_in_index" and not absent.has_figure
    assert "11-р сараар 1 байгууллага, 10-р сараар 1 байгууллага" in absent.nearby[0].message


def test_a_portfolio_month_is_whole_only_when_every_organization_has_it(load_transactions):
    connection = cut_off_index(load_transactions, report(LIBRARY, 10), report(THEATRE, 10), report(MUSEUM, 10))
    found = check(connection, "execution_1590", year=2026, month=10)
    assert found.status == "available" and "бүх багцын дүн биш" not in found.message


def test_a_portfolio_year_names_every_cut_off_month(load_transactions):
    connection = cut_off_index(load_transactions, report(LIBRARY, 10), report(MUSEUM, 11))
    cutoffs = "11-р сараар 1 байгууллага, 10-р сараар 1 байгууллага"
    found = check(connection, "execution_1590", year=2026)
    assert cutoffs in found.message and "өссөн дүн" in found.message and "2026-11 хүртэл" not in found.message
    general = _coverage_answer(connection)
    assert cutoffs in general.text and "таслах сар байгууллага бүрд адилгүй" in general.summary


def test_chat_cutoff_excludes_other_months_and_unusable_rows(load_transactions):
    from budget_rag.answer import answer_layers
    from budget_rag.config import Settings

    db = cut_off_index(load_transactions, report(LIBRARY, 10, "100"), report(THEATRE, 11, "700"),
                      report(MUSEUM, 10, "-900"))
    settings = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    answer, route = answer_layers(
        db, settings, "Яамны багцын 2026 оны 10-р сараар тасалсан 1590 тайлангаар хэдэн төгрөг зарцуулсан бэ?"
    )
    assert route.dataset == "execution" and "1 байгууллага" in answer.short
    assert "100.00 төгрөг" in answer.short and "700.00" not in answer.short and "900.00" not in answer.short
    assert f"org={LIBRARY}" in answer.sources[0]
    assert "11-р сараар 1 байгууллага" in answer.details
    single, _ = answer_layers(db, settings, "Яамны багцын 2026 оны 10-р сард 1590 тайлангаар хэдийг зарцуулсан бэ?")
    assert single.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга")
    assert "дан зарлагыг" in single.short and "100.00 төгрөг" not in single.short


def test_chat_coverage_keeps_missing_reports_and_other_cutoff_months_apart(load_transactions):
    from budget_rag.answer import answer_layers
    from budget_rag.config import Settings

    db = cut_off_index(load_transactions, report(LIBRARY, 10), report(MUSEUM, 11))
    found = check(db, "execution_1590", year=2026)
    assert found.status == "partial" and found.facts["missing_orgs_by_year"] == {2026: 1}
    settings = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    answer, route = answer_layers(db, settings, "Яамны багцын 2026 оны 10-р сарын 1590 тайлан санд бий юу?")
    assert route.dataset == "coverage" and "3 байгууллагаас 1" in answer.short
    assert "11-р сараар 1 байгууллага" in answer.short and "1 байгууллагын 2026 оны тайлан санд алга" in answer.short


def test_zero_report_is_not_missing(load_transactions):
    line = execution_row(LIBRARY, 2026, 1, "21", "0", approved="0", name="НИЙТ ЗАРЛАГА", month=10)
    db = cut_off_index(load_transactions, line)
    found = check(db, "execution_1590", year=2026, month=10, org_id=LIBRARY)
    assert found.status == "available" and found.has_figure


def test_public_chat_does_not_invent_daily_or_unique_visitors(index):
    from budget_rag.answer import answer_layers
    from budget_rag.config import Settings

    settings = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    answer, route = answer_layers(index, settings, "2025 онд улсын музейн 3-р сарын өдөр бүрийн давхардалгүй үйлчлүүлэгч хэд вэ?")
    assert route.dataset == "coverage"
    first, other = answer.short.split("**Тусад нь", 1)
    assert first.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "3,650" not in first
    assert "жилийн дүн" in other and "3,650" in other
    assert any("a.pdf" in source for source in answer.sources)


def test_coverage_catalog_counts_audit_documents_not_chunks_and_labels_local(index):
    import json
    from budget_rag.answer import answer_layers
    from budget_rag.config import Settings

    with index:
        for key, source_id, kind in (("one", "AUD-17", "internal"), ("two", "AUD-17", "excerpt"),
                                     ("other", "AUD-18", "local_organization_audit_report")):
            meta = dict(source_id=source_id, fiscal_period="2025 H1", content_type=kind,
                        document_title=source_id, source_url=f"https://example.org/{source_id}")
            index.execute("INSERT INTO evidence_chunks VALUES (?, '', '', ?, X'', 'gemini-embedding-001')",
                          (key, json.dumps(meta)))
    assert check(index, "audit_documents", year=2025).facts["documents"] == 2
    settings = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    answer, _ = answer_layers(index, settings, "2025 оны аймгийн байгууллагын аудитын тайлан санд байгаа юу?")
    assert "Аймгийн байгууллагын аудит" in answer.short and "1 баримт" in answer.short
    assert len(answer.sources) == 1 and "AUD-18" in answer.sources[0]


def test_annex_versions_are_independent(index):
    from budget_rag.investment_annex import AMENDMENT_STATUS, STATUS

    with index:
        for i, (year, status, sector) in enumerate([(2026, AMENDMENT_STATUS, "Соёл"),
                                                    (2027, STATUS, "Соёл"), (2027, STATUS, "Спорт")], 1):
            index.execute(
                "INSERT INTO investments (csv_row, record_type, sector, project_id, project_name, province_or_city,"
                "soum_or_district, source_url, source_status, fiscal_year, budget_status, source_page) "
                "VALUES (?, 'project', ?, ?, 'Барилга', 'Увс', '', 'https://example.org/annex', 'төсөв', ?, ?, 3)",
                (i, sector, f"УТ{i}", year, status),
            )
    found = check(index, "investment_annex", year=2027, version=STATUS, scope="Соёл")
    assert found.status == "available" and "1 төсөл" in found.message
    assert found.periods == {STATUS: ("2027",)}
    local = check(index, "investment_annex", year=2027, place="Увс")
    assert local.status == "available" and "Увс" in local.message and "2 төсөл" in local.message
    assert check(index, "investment_annex", year=2027, place="Ховд").status == "not_in_index"
    not_held = check(index, "investment_annex", year=2027, version=AMENDMENT_STATUS)
    assert not_held.status == "not_in_index" and len(not_held.nearby) == 2


def test_monthly_link_ignores_closer_rows_with_invalid_form(load_transactions):
    from budget_rag.sql_common import monthly_report_url

    one = tx("2025-02", "9000000", "Нийлүүлэгч", org_id=LIBRARY) | {"source_url": form_1116(2)}
    wrong = tx("2025-03", "9000000", "Нийлүүлэгч", org_id=LIBRARY) | {
        "source_url": form_1116(3).replace("rf=1116", "rf=1590")
    }
    db = load_transactions([one, wrong], orgs=ORGS)
    assert monthly_report_url(db, LIBRARY, 2025, 3) == form_1116(3)
