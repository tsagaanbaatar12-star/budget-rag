"""Mongolia's state budget from the budget law page (budget_law.py -> national_budget -> answers).

The page below is a tiny imitation of the legalinfo.mn page: two tabs ("Эрх зүйн акт" = the law in
force, "Анхны эх" = as first enacted) and the real page's quirks — amounts printed before their
labels, a label wrapped into two paragraphs, "үүнээс ..." lines. Amounts are in million MNT.
"""
import csv

import pytest

from budget_rag import budget_law, ingestion
from budget_rag.budget_law import AMENDED, ORIGINAL, parse_law
from budget_rag.db import connect
from budget_rag.routing import route_question
from budget_rag.sql_answers import MINISTER, answer_sql
from budget_rag.sql_coverage import CoverageQuery, check_coverage

URL = "https://legalinfo.mn/mn/detail?lawId=1"
AMENDMENT_NOTE = "<p>/Энэ зүйлд 2026 оны 10 дугаар сарын 16-ны өдрийн хуулиар өөрчлөлт оруулсан./</p>"


def _table(rows: list[list[str]]) -> str:
    header = "<tr><td><p>Д/д</p></td><td><p>Төсвийн ерөнхийлөн захирагч</p></td><td><p>Дүн</p><p>/сая төгрөгөөр/</p></td></tr>"
    body = "".join(f"<tr><td><p>{i}</p></td>" + "".join(f"<td><p>{text}</p></td>" for text in row) + "</tr>"
                   for i, row in enumerate(rows, 1))
    return f"<table>{header}{body}</table>"


def _version(ministry: tuple[str, str, str], expenditure: str, note: str = "",
             education: tuple[str, str, str] = ("700,000.0", "600,000.0", "100,000.0")) -> str:
    """One tab. ministry / education = (total, current, capital) in article 6.1."""
    def p(text: str) -> str:
        return f"<p>{text}</p>"

    return "".join([
        p("МОНГОЛ УЛСЫН ХУУЛЬ"), p("2025 оны 11 сарын 12 өдөр"),
        p("3 дугаар зүйл.Монгол Улсын төсөвт доор дурдсан хэмжээтэй орлогыг төвлөрүүлнэ:"),
        _table([["Сангийн сайд", "1,000,000.0", "Татварын ерөнхий газар", "600,000.0",
                 "үүнээс:Төсвийн тогтворжуулалтын санд", "50,000.0", "Гаалийн ерөнхий газар", "400,000.0"],
                [MINISTER, "1,000.0", "Харьяа төсөвт байгууллагын өөрийн", "орлого", "1,000.0"]]),
        p("4 дүгээр зүйл.Монгол Улсын төсөвт төвлөрүүлэх төсвийн тэнцвэржүүлсэн орлого 900,000.0 сая төгрөг байна."),
        note,
        p("5 дугаар зүйл.Төсвийн ерөнхийлөн захирагч доор дурдсан хэмжээтэй эргэн төлөх үндсэн төлбөрийг төлнө:"),
        _table([["Сангийн сайд", "100,000.0"]]),
        p("6 дугаар зүйл.Монгол Улсын төсвөөс төсвийг зарцуулна:"),
        p("6.1.Төсвийн ерөнхийлөн захирагчийн зарцуулах зардал доор дурдсан хэмжээтэй байна:"),
        _table([["Боловсролын сайд", education[0], "Урсгал зардал", education[1], "Хөрөнгийн зардал", education[2]],
                [MINISTER, *ministry, "Урсгал зардал", "Хөрөнгийн зардал"],  # amounts first, like the real page
                ["Сангийн сайд", "300,000.0", "Урсгал зардал", "300,000.0",
                 "үүнээс: Зээлийн хүүгийн төлбөрт", "100,000.0"]]),
        p("6.2.Эргэн төлөгдөх нөхцөлтэйгөөр доор дурдсан хэмжээтэй санхүүжилтийг олгоно:"),
        _table([["Боловсролын сайд", "20,000.0"]]),
        p(f"7 дугаар зүйл.Монгол Улсын төсвөөс зарцуулах төсвийн зарлагын хэмжээ {expenditure} сая төгрөг байна."),
        p("8 дугаар зүйл.Хөрөнгө оруулалтын төсөл, арга хэмжээг 120,000.0 сая төгрөгөөр санхүүжүүлнэ."),
        p("9 дүгээр зүйл.Бусад."),
    ])


def law_page(*, amended: bool = True, original_expenditure: str = "980,000.0", **original) -> str:
    """6.1 + 6.2 - 5 = 7: original 1,060,000 + 20,000 - 100,000 = 980,000; amended 970,000."""
    first = _version(("60,000.0", "40,000.0", "20,000.0"), original_expenditure, **original)
    in_force = _version(("50,000.0", "35,000.0", "15,000.0"), "970,000.0", AMENDMENT_NOTE) if amended else first
    return ('<ul><li><a href="#t1" class="nav-link" data-toggle="tab">Эрх зүйн акт</a></li>'
            '<li><a href="#t2" class="nav-link" data-toggle="tab">Анхны эх</a></li></ul>'
            f'<div class="tab-pane" id="t1">{in_force}</div><div class="tab-pane" id="t2">{first}</div>')


def parse(tmp_path, page: str):
    path = tmp_path / "law.html"
    path.write_text(page, encoding="utf-8")
    return parse_law(path, 2026, URL)


@pytest.fixture
def national(tmp_path, monkeypatch):
    """page -> open SQLite connection with the national_budget table loaded through ingestion."""

    def _load(page: str | None = None):
        path = tmp_path / "law.html"
        path.write_text(page or law_page(), encoding="utf-8")
        monkeypatch.setattr(budget_law, "BUDGET_LAWS", {2026: (path, URL)})
        connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
        with connection:
            ingestion._load_national_budget(connection)
        return connection

    return _load


def ask(connection, question: str):
    route = route_question(question)
    assert route.dataset == "national", route
    return answer_sql(connection, "national", question)


# --- parsing ---

def test_both_versions_are_read_with_their_dates(tmp_path):
    rows = parse(tmp_path, law_page())
    expenditure = {(r.status, r.as_of): r.amount_million for r in rows if r.article == "7"}
    assert expenditure == {(ORIGINAL, "2025-11-12"): 980000, (AMENDED, "2026-10-16"): 970000}


def test_quirky_rows_are_paired_and_nested(tmp_path):
    rows = [r for r in parse(tmp_path, law_page()) if r.status == AMENDED]
    ministry = {r.item: r.amount_million for r in rows if r.article == "6.1" and r.governor == MINISTER}
    # amounts printed before their labels still pair in order
    assert ministry == {"": 50000, "Урсгал зардал": 35000, "Хөрөнгийн зардал": 15000}
    revenue = [(r.item, r.level) for r in rows if r.article == "3"]
    assert ("үүнээс: Төсвийн тогтворжуулалтын санд", 2) in revenue  # normalized, part of the part above
    assert ("Харьяа төсөвт байгууллагын өөрийн орлого", 1) in revenue  # label wrapped into two paragraphs


def test_parts_that_do_not_add_up_stop_the_parse(tmp_path):
    with pytest.raises(ValueError, match="хэсгүүдийн нийлбэр"):
        parse(tmp_path, law_page(education=("700,000.0", "600,000.0", "50,000.0")))


def test_a_misread_table_stops_the_parse(tmp_path):
    # article 7 far from 6.1 + 6.2 - 5: a row was lost or doubled
    with pytest.raises(ValueError, match="буруу уншигдсан"):
        parse(tmp_path, law_page(original_expenditure="500,000.0"))


def test_law_never_amended_has_only_the_original(tmp_path):
    rows = parse(tmp_path, law_page(amended=False))
    assert {r.status for r in rows} == {ORIGINAL}


def _without_original_tab(page: str) -> str:
    """legalinfo serves no "Анхны эх" tab for some laws (2024, 2025)."""
    page = page.replace('<li><a href="#t2" class="nav-link" data-toggle="tab">Анхны эх</a></li>', "")
    return page[:page.index('<div class="tab-pane" id="t2">')]


def test_page_without_the_original_tab_gives_the_law_in_force_only(tmp_path):
    rows = parse(tmp_path, _without_original_tab(law_page()))
    assert {(r.status, r.as_of) for r in rows} == {(AMENDED, "2026-10-16")}
    never_amended = parse(tmp_path, _without_original_tab(law_page(amended=False)))
    assert {(r.status, r.as_of) for r in never_amended} == {(ORIGINAL, "2025-11-12")}


# --- answers ---

def test_national_total_shows_both_versions_and_the_ministry_share(national):
    result = ask(national(), "Монгол Улсын 2026 оны нийт төсөв хэд вэ?")
    assert "тодотгосон хууль (2026-10-16)" in result.text
    assert "Төсвийн зарлага (7-р зүйл): 970,000.0 сая төгрөг (анх баталсан хууль, 2025-11-12: 980,000.0" in result.text
    assert "зарлагаас 70,000.0 сая төгрөгөөр бага" in result.text
    # 50,000 / 970,000 and 60,000 / 980,000, computed by code
    assert "50,000.0 сая төгрөг — 7-р зүйлийн нийт зарлагын 5.15%" in result.text
    assert "6.12%" in result.text
    assert URL in result.source_lines[0]
    assert any("нэгдсэн төсөв биш" in caveat for caveat in result.caveats)


def test_ministry_share_question_answers_about_the_ministry_first(national):
    result = ask(national(), "2026 онд улсын төсвийн хэдэн хувийг Соёл, спорт, аялал жуулчлал, залуучуудын яаманд хуваарилсан бэ?")
    lines = result.text.splitlines()
    assert lines[1].startswith(f"{MINISTER}ын багц: 50,000.0 сая төгрөг — 7-р зүйлийн нийт зарлагын 5.15% (3 ТЕЗ-ийн дунд 3-р байр)")
    assert lines[2] == "Улсын төсвийн нийт дүн (харьцуулахад):"
    assert not any(line.startswith("Төсвийн ерөнхийлөн захирагчаар") for line in lines)  # no list of all 36


def test_ministry_revenue_question_gives_the_ministry_row_of_article_3(national):
    result = ask(national(), "Соёлын яамны орлого хэд вэ?")
    lines = result.text.splitlines()
    assert lines[1] == (f"{MINISTER}ын төвлөрүүлэх орлого (3-р зүйл): 1,000.0 сая төгрөг — Харьяа төсөвт байгууллагын "
                        "өөрийн орлого 1,000.0 сая төгрөг (3-р зүйлийн нийт орлогын 0.10%), анх баталсан хууль "
                        "(2025-11-12): 1,000.0 сая төгрөг.")
    assert lines[2].startswith("Харьцуулбал: улсын төсвийн орлогын 99.90%-ийг Сангийн сайд (Татварын ерөнхий газар, "
                               "Гаалийн ерөнхий газар г.м.) төвлөрүүлдэг")
    assert "Орлого төвлөрүүлэх төсвийн ерөнхийлөн захирагч" not in result.text  # no list of every collector
    assert "3, 4, 6.1, 7, 8-р зүйл" in result.source_lines[1]  # the original version's row is cited too


def test_ranking_question_lists_every_governor_sorted(national):
    result = ask(national(), "Улсын төсвийн зарлагыг төсвийн ерөнхийлөн захирагчаар эрэмбэлж харуул")
    lines = result.text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Төсвийн ерөнхийлөн захирагчаар"))
    assert lines[start + 1] == "1. Боловсролын сайд — 700,000.0 сая төгрөг (72.16%)"
    assert lines[start + 3].endswith("(5.15%) ← яамны багц")
    assert any("хувиудын нийлбэр 108.25%" in caveat for caveat in result.caveats)  # 1,050,000 / 970,000


def test_original_version_names_its_unexplained_gap(national):
    # 1,060,000 + 20,000 - 100,000 = 980,000, but article 7 says 979,950: small, so published as is and named
    connection = national(law_page(original_expenditure="979,950.0"))
    result = ask(connection, "Анх баталсан улсын төсвийн хэдэн хувийг яамд хуваарилсан бэ?")
    assert result.text.startswith("Монгол Улсын 2026 оны төсвийн тухай хууль — анх баталсан хууль")
    assert any("50.0 сая төгрөгөөр зөрж" in caveat for caveat in result.caveats)


def test_who_collects_revenue(national):
    result = ask(national(), "Улсын төсвийн орлогыг хамгийн их бүрдүүлдэг нь хэн бэ?")
    assert ("1. Сангийн сайд — 1,000,000.0 сая төгрөг (99.90%): Татварын ерөнхий газар 600,000.0 сая төгрөг "
            "(үүнээс: Төсвийн тогтворжуулалтын санд 50,000.0 сая төгрөг), Гаалийн ерөнхий газар 400,000.0") in result.text
    assert any("4-р зүйлийн тэнцвэржүүлсэн орлогоос 101,000.0 сая төгрөгөөр их" in caveat for caveat in result.caveats)
    assert any("татварын төрлөөрх задаргаа" in caveat for caveat in result.caveats)


def test_year_without_a_law_is_not_guessed(national):
    result = ask(national(), "Монгол Улсын 2024 оны нийт төсөв хэд вэ?")
    assert result.text.startswith("2024 оны улсын төсвийн хуулийн мэдээлэл одоогийн санд алга")


def test_ministry_budget_names_the_bill_next_to_the_enacted_law(tmp_path, monkeypatch):
    # Regression: the amendment bill's 456,810.9 was stored as the enacted "тодотгосон хууль".
    path = tmp_path / "budget.csv"
    fields = ["status", "agency", "year", "measure", "amount_mnt_million", "source_url", "as_of", "note"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(dict(zip(fields, ["тодотголын төсөл", "Яам", "2026", "нийт зардал", "456810.9", "u1", "2026-08-20", ""])))
        writer.writerow(dict(zip(fields, ["тодотгосон хууль", "Яам", "2026", "нийт зардал", "457548.4", "u2", "2026-10-16", ""])))
    monkeypatch.setattr(ingestion, "BUDGET_FACTS", path)
    connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
    with connection:
        ingestion._load_budget_facts(connection)
    result = answer_sql(connection, "budget", "2026 онд төсөв хэд вэ?")
    assert "тодотгосон хууль / нийт зардал: 457,548.4 сая төгрөг" in result.text
    assert any("өргөн мэдүүлсэн тодотголын төсөлд нийт зардал 456,810.9" in caveat for caveat in result.caveats)


def test_who_manages_the_budget_names_the_minister_the_amount_by_law_and_the_heads_of_organizations(national):
    question = "Яамны төсвийг хэн захиран зарцуулдаг вэ?"
    assert route_question(question).dataset == "governor"
    result = answer_sql(national(), "governor", question)
    assert result.text.startswith(f"Хуулиар яамны төсвийг **{MINISTER}** захиран зарцуулна.")
    assert "**төсвийн ерөнхийлөн захирагч** (ТЕЗ)" in result.text and "**төсвийн шууд захирагч** (ТШЗ)" in result.text
    # the law in force first, the first-enacted law beside it
    assert ("2026 онд сайдад 50.0 тэрбум төгрөг батлагдсан (тодотгосон хууль, 2026-10-16, анх баталсан хуулиар "
            "60.0 тэрбум төгрөг).") in result.text
    assert "legalinfo.mn/mn/detail/12254" in result.source_lines[0] and URL in result.source_lines[1]


def test_who_manages_a_year_without_a_law_says_so(national):
    result = answer_sql(national(), "governor", "2024 оны төсвийг хэн захиран зарцуулсан бэ?")
    assert "2024 оны төсвийн хуулийн мэдээлэл одоогийн санд алга." in result.text
    assert len(result.source_lines) == 1


# --- several years ---

def _only_in_force(in_force: str) -> str:
    """A page like the 2024 / 2025 laws: the law in force, no "Анхны эх" tab."""
    return ('<ul><li><a href="#t1" class="nav-link" data-toggle="tab">Эрх зүйн акт</a></li></ul>'
            f'<div class="tab-pane" id="t1">{in_force}</div>')


@pytest.fixture
def two_years(tmp_path, monkeypatch):
    """2025: amended only, the minister 40,000 (25,000 current, 15,000 capital); 2026: both versions."""
    old = tmp_path / "2025.html"
    old.write_text(_only_in_force(_version(("40,000.0", "25,000.0", "15,000.0"), "960,000.0", AMENDMENT_NOTE)),
                   encoding="utf-8")
    new = tmp_path / "2026.html"
    new.write_text(law_page(), encoding="utf-8")
    monkeypatch.setattr(budget_law, "BUDGET_LAWS", {2025: (old, URL + "2025"), 2026: (new, URL + "2026")})
    connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
    with connection:
        ingestion._load_national_budget(connection)
    return connection


def test_a_year_without_budget_facts_is_answered_from_its_law(two_years):
    result = answer_sql(two_years, "budget", "Яамны 2025 оны төсөв хэд вэ?")
    assert "40,000.0 сая төгрөг" in result.text and AMENDED in result.text
    assert result.source_lines == (f"[Монгол Улсын 2025 оны төсвийн тухай хууль — {AMENDED} (2026-10-16), 6.1, 7-р зүйл]"
                              f"({URL}2025)",)
    capital = answer_sql(two_years, "budget", "Яамны 2025 оны хөрөнгө оруулалтын зардал хэд вэ?")
    assert "15,000.0 сая төгрөг" in capital.text


def test_a_version_the_page_does_not_have_is_not_guessed(two_years):
    result = answer_sql(two_years, "budget", "Яамны 2025 оны анх баталсан төсөв хэд вэ?")
    assert "анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй" in result.summary
    assert "одоогийн санд алга" in result.summary and "40,000.0 сая төгрөг" in result.text


@pytest.mark.parametrize("question", [
    "2025 онд анх баталсан улсын төсөв хэд вэ?",
    "2025 онд анх баталсан улсын төсвийн орлогыг хэн бүрдүүлдэг вэ?",
    "2025 онд анх баталсан улсын төсөвт яам хэдэн хувь эзэлдэг вэ?",
])
def test_the_state_budget_also_says_the_first_enacted_text_is_missing(two_years, question):
    """2026-12-12: these raised IndexError, so the citizen got no answer at all."""
    result = ask(two_years, question)
    for text in (result.summary, result.text):
        assert text.startswith("2025 оны анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй")
        assert "одоогийн санд алга" in text.splitlines()[0]
    assert "960.0 тэрбум төгрөг" in result.summary and AMENDED in result.summary  # the law in force, named
    assert ORIGINAL not in result.source_lines[0]
    published = ask(two_years, question.replace("2025", "2026"))  # 2026 has both texts: no note
    assert "одоогийн санд алга" not in published.summary.splitlines()[0] and ORIGINAL in published.summary


def test_every_year_is_compared_in_the_law_in_force_with_the_other_version_beside(two_years):
    result = answer_sql(two_years, "budget", "Яамны төсөв жил бүр хэд байсан бэ?")
    lines = result.summary.splitlines()
    assert lines[1].startswith("- 2025:") and lines[2].startswith("- 2026:")
    assert "өмнөх оноос +25.0%" in lines[2] and "анх баталсан хуулиар" in lines[2]
    assert any("2025 оны анх баталсан хуулийн текст" in caveat for caveat in result.caveats)
    assert len(result.source_lines) == 3
    assert any("2026 оны" in source and ORIGINAL in source for source in result.source_lines)


def test_a_year_with_no_law_names_the_years_there_are(two_years):
    result = answer_sql(two_years, "budget", "Яамны 2027 оны төсөв хэд вэ?")
    assert result.text == "2027 оны тохирох төсвийн мөр одоогийн санд алга. Санд 2025, 2026 оны төсвийн хууль бий."


def test_overview_lists_every_version_of_every_year(two_years):
    from budget_rag.overview import budget_by_year

    table = budget_by_year(two_years)
    assert [(row["Он"], row["Нийт (тэрбум ₮)"], row["Өмнөх оноос"]) for row in table.rows] == [
        ("2025", 40.0, ""), ("2026", 60.0, ""), ("2026", 50.0, "+25.0%")]
    assert "2025 оны анх баталсан хуулийн текст" in table.notes[1]


def test_what_the_database_holds_is_counted_from_the_tables(two_years):
    result = answer_sql(two_years, "coverage", "Хэдэн жилийн төсөв санд байгаа вэ?")
    lines = result.summary.splitlines()
    assert lines[1] == ("- **Яамны төсөв** (Монгол Улсын төсвийн тухай хуулиар): 2 он — 2025, 2026 "
                        "(2025 оных зөвхөн тодотгосон хувилбар).")
    assert not any("Шилэн данс" in line for line in lines)   # no payments in this index: not claimed
    assert lines[-1].endswith("одоогийн санд алга.")
    assert result.source_lines[0].startswith("[Монгол Улсын 2026 оны төсвийн тухай хууль")  # the newest law first


def test_law_coverage_tells_years_and_versions_apart(two_years):
    held = check_coverage(two_years, CoverageQuery("budget_law"))
    assert held.periods == {ORIGINAL: ("2026",), AMENDED: ("2025", "2026")}
    missing = check_coverage(two_years, CoverageQuery("budget_law", year=2025, version=ORIGINAL))
    assert missing.status == "not_in_index" and "одоогийн санд алга" in missing.message
    assert AMENDED in missing.nearby[0].message and f"({URL}2025)" in missing.nearby[0].sources[0]
    year = check_coverage(two_years, CoverageQuery("budget_law", year=2027))
    assert year.status == "not_in_index" and "2025, 2026" in year.nearby[0].message
    month = check_coverage(two_years, CoverageQuery("budget_law", year=2026, month=3))
    assert month.status == "not_in_index"
    both = check_coverage(two_years, CoverageQuery("budget_law", year=2026, scope="state"))
    assert both.status == "available" and len(both.sources) == 2


# --- which sectors get the most money (owner's screenshot, 2026-12-12: "санд алга" although the law has it) ---

@pytest.mark.parametrize("question", [
    "Монгол улс ямар ямар салбарт хамгийн их мөнгө хуваарилж байна вэ?",
    "Монгол улс ямар салбарт хамгийн их мөнгө хувиарлаж байна вэ?",  # a common misspelling
    "Төрөөс ямар салбарт их мөнгө зарцуулдаг вэ?", "Засгийн газар юунд хамгийн их мөнгө зарцуулдаг вэ?",
    "Аль яам хамгийн их төсөвтэй вэ?", "Хамгийн бага төсөвтэй яам аль вэ?", "Ямар салбар хамгийн их мөнгө авсан бэ?",
    "Улсын төсвийг яамдад хэрхэн хуваарилдаг вэ?",
])
def test_sector_questions_go_to_the_state_budget_without_naming_it(question):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("sql", "national"), route


@pytest.mark.parametrize("question", [
    "Яам аль салбарт хамгийн их мөнгө хуваарилдаг вэ?", "Яамны аль байгууллага хамгийн их төсөвтэй вэ?",
    "Ямар салбар хамгийн их татвар төлдөг вэ?", "2024 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?",
    "Улсын драмын театр юунд хамгийн их мөнгө зарцуулсан бэ?", "Яагаад улс ийм салбарт мөнгө зарцуулдаг вэ?",
])
def test_our_own_and_other_rankings_keep_their_route(question):
    assert route_question(question).dataset != "national"


def test_the_ranking_comes_before_the_totals(national, tmp_path):
    connection = national(law_page())
    short = answer_sql(connection, "national", "Монгол улс ямар салбарт хамгийн их мөнгө хуваарилж байна вэ?").summary
    assert short.startswith("2026 оны улсын төсвөөс (тодотгосон хууль, 2026-10-16) хамгийн их мөнгө хуваарилсан нь:\n"
                            "1. Боловсролын сайд: **700.0 тэрбум төгрөг** (72.16%)\n2. Сангийн сайд: ")
    assert "Сангийн сайдын дүнд зээлийн хүүгийн төлбөр 100.0 тэрбум төгрөг орсон." in short
    assert "төлөвлөсөн дүн, бодитоор зарцуулсан дүн биш" in short  # the law is a plan
    assert short.index("Боловсролын сайд") < short.index("Улсын төсвийн зарлага") < short.index("Яамны багц")
    assert ";" not in short
    lowest = answer_sql(connection, "national", "Хамгийн бага төсөвтэй яам аль вэ?").summary
    assert "хамгийн бага мөнгө хуваарилсан нь:\n1. " + MINISTER in lowest


def test_the_ranking_of_an_unpublished_first_law_says_so_first(national):
    connection = national(law_page(amended=True))
    with connection:  # 2023-2025: legalinfo has the amended text only
        connection.execute("DELETE FROM national_budget WHERE status = ?", (ORIGINAL,))
    short = answer_sql(connection, "national", "Анх баталсан хуулиар аль салбарт хамгийн их мөнгө хуваарилсан бэ?").summary
    assert short.startswith("2026 оны анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй")
    assert short.index("одоогийн санд алга") < short.index("1. Боловсролын сайд") and AMENDED in short
