"""Approved budget vs execution (form 1590): sql_answers._execution_answer and its route."""
import json

import pytest

from budget_rag.interpretation import parse_reading
from budget_rag.routing import route_question
from budget_rag.sql_answers import MINISTER, answer_sql, template_of

from conftest import MINISTRY, execution_row, org, tx

THEATRE = org(42217, "Улсын филармони")
MUSEUM = org(43233, "Монголын театрын музей")
SPORT = org(33429, "Биеийн тамир спортын улсын хороо", "Спортын салбар")
OIRAD = org(25193, "Ойрад хөгжимт жүжгийн театр")
LIBRARY = org(21094, "Хүүхдийн төв номын сан")  # no form 1590 at all
ORGS = [MINISTRY, THEATRE, MUSEUM, SPORT, OIRAD, LIBRARY]
M = "000000"  # million, in the CSV's tögrög

PHONE_GAP = ("2025 онд батлагдсан төсөв болон бодит зарцуулалт (гүйцэтгэл)-ын хоорондох ямар зөрүү байна вэ? "
             "Төсөв хэмнэсэн үү, эсвэл хэтрүүлсэн үү?")
PHONE_RANK = ("2025 онд хамгийн бага төсөв авсан эсвэл төсвийн гүйцэтгэл нь хамгийн бага хувьтай гарсан харьяа "
              "байгууллага аль нь вэ?")


def _rows():
    return [
        # The ministry: its own total, listed twice as some reports do; the detail line repeats it.
        execution_row(4076, 2025, 1, "", "900" + M, approved="1000" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(4076, 2025, 2, "", "900" + M, approved="1000" + M, name="НИЙТ ЗАРЛАГА"),
        execution_row(4076, 2025, 3, "210101", "900" + M, approved="1000" + M, name="Үндсэн цалин"),
        # The philharmonic: no total line, so its spending lines are added (financing received is not spending).
        execution_row(42217, 2025, 1, "122005", "-200" + M, approved="-400" + M, account="B1", name="Төсвөөс санхүүжих"),
        execution_row(42217, 2025, 2, "210101", "150" + M, approved="300" + M, account="B1", name="Үндсэн цалин"),
        execution_row(42217, 2025, 3, "220101", "50" + M, approved="100" + M, account="B1", name="Барилга"),
        # The museum spent more than its approved budget.
        execution_row(43233, 2025, 1, "", "120" + M, approved="100" + M, account="C1", name="НИЙТ ЗАРЛАГА"),
        # The sport committee reported nothing spent: kept in the totals, left out of the ranking.
        execution_row(33429, 2025, 1, "", "0", approved="50" + M, account="D1", name="НИЙТ ЗАРЛАГА"),
        # Oirad: no total, and its lines do not add up to their group line: not usable.
        execution_row(25193, 2025, 1, "2101", "500" + M, account="E1", name="Цалин хөлс"),
        execution_row(25193, 2025, 2, "210101", "100" + M, account="E1", name="Үндсэн цалин"),
        # 2026 so far: up to November.
        execution_row(4076, 2026, 1, "", "600" + M, approved="1200" + M, month=11, name="НИЙТ ЗАРЛАГА"),
    ]


@pytest.fixture
def index(load_transactions):
    payment = tx("2025-03", "10000000.00", "Түрээслүүлэгч ХХК", org_id=4076)  # loading needs one payment
    connection = load_transactions([payment], orgs=ORGS, execution=_rows())
    with connection:  # the 2025 budget law: the minister's article 6.1 and the state total
        connection.execute("INSERT INTO national_budget VALUES (2025, 'тодотгосон хууль', '2025-07-09', '6.1', 31, ?, "
                           "'', 0, ?, 'https://legalinfo.mn/law')", (MINISTER, 440_866_400_000_00))
        connection.execute("INSERT INTO national_budget VALUES (2025, 'тодотгосон хууль', '2025-07-09', '7', 0, '', '', "
                           "0, ?, 'https://legalinfo.mn/law')", (22_564_282_900_000_00,))
    return connection


def _ask(index, question):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("sql", "execution")
    return answer_sql(index, "execution", question)


def test_the_phone_question_gets_the_gap_and_whether_the_budget_was_overspent(index):
    result = _ask(index, PHONE_GAP)
    short = result.summary
    assert "2025 онд яамны багцын 4 байгууллагын" in short
    # 1,000 + 400 + 100 + 50 approved; 900 + 200 + 120 + 0 spent: each total line counted once
    assert "батлагдсан төсөв 1,550.0 сая төгрөг, гүйцэтгэл 1,220.0 сая төгрөг (78.7%)" in result.text
    assert "Зарцуулагдаагүй: **330.0 сая төгрөг**. Нийтдээ төсвөө хэтрүүлээгүй." in short
    assert "1 байгууллага батлагдсан төсвөөсөө их зарцуулсан (Монголын театрын музей)" in short
    assert "хэмнэлт ч, хийгдээгүй ажил ч байж болно" in short  # no judgement of why
    # rule 5: the law's figure beside it, never merged
    assert "хуулиар яамны багцын 2025 оны төсөв 440.9 тэрбум төгрөг (тодотгосон хууль, 2025-07-09)" in short
    assert "хоёрыг нэгтгэхгүй" in short
    assert result.source_lines[0].startswith("[Шилэн данс, маягт 1590")
    assert any("legalinfo.mn" in line for line in result.source_lines)


def test_lowest_execution_first_without_zero_or_unreadable_reports(index):
    result = _ask(index, PHONE_RANK)
    short = result.summary
    lowest = short.split("Гүйцэтгэл хамгийн бага хувьтай:")[1]
    assert lowest.index("Улсын филармони: 50.0%") < lowest.index(f"{MINISTRY['org_name']}: 90.0%")
    assert "Биеийн тамир" not in lowest.split("Хамгийн бага төсөвтэй:")[0]  # reported 0 spent
    assert "Хамгийн бага төсөвтэй:\n1. Биеийн тамир спортын улсын хороо: 50.0 сая төгрөг" in short
    caveats = " ".join(result.caveats)
    assert "гүйцэтгэлийг 0 гэж тайлагнасан тул эрэмбэд оруулаагүй" in caveats and "Биеийн тамир" in caveats
    assert "нийлбэртэйгээ таарахгүй" in caveats and "Ойрад хөгжимт жүжгийн театр" in caveats
    assert "маягт 1590 санд алга: Хүүхдийн төв номын сан" in caveats
    assert "1 дансанд «НИЙТ ЗАРЛАГА» мөр байхгүй" in caveats  # the philharmonic's lines were added


def test_one_named_organization_and_its_place(index):
    result = _ask(index, "2025 онд Улсын филармони төсвөө хэдэн хувь гүйцэтгэсэн бэ?")
    assert "Батлагдсан төсөв: **400.0 сая төгрөг**" in result.summary
    assert "Зарцуулсан (гүйцэтгэл): **200.0 сая төгрөг**, 50.0%" in result.summary
    assert "3 байгууллагаас гүйцэтгэлийн хувиар доороосоо 1-т" in result.summary
    assert result.source_lines[0].startswith("[Улсын филармони — Шилэн дансны 2025-12 төсвийн гүйцэтгэлийн тайлан")


def test_the_ministry_means_its_whole_portfolio_unless_the_central_office_is_named(index):
    assert "яамны багцын 4 байгууллагын" in _ask(index, "Яамны 2025 оны төсвийн гүйцэтгэл хэд вэ?").summary
    central = _ask(index, "Яамны төв аппаратын 2025 оны төсвийн гүйцэтгэл хэдэн хувь вэ?").summary
    assert f"2025 онд {MINISTRY['org_name']}" in central and "90.0%" in central


def test_an_unreadable_report_is_named_not_called_missing(index):
    text = _ask(index, "2025 онд Ойрад хөгжимт жүжгийн театр төсвөө хэдэн хувь гүйцэтгэсэн бэ?").text
    assert "санд бий" in text and "тооцоолоогүй" in text and "санд алга" not in text


def test_the_newest_full_year_by_default_and_a_partial_year_is_said(index):
    assert "2025 онд" in _ask(index, "Яам төсвөө хэтрүүлсэн үү?").summary
    partial = _ask(index, "2026 онд төсвийн гүйцэтгэл хэд байсан бэ?")
    assert "2026 оны 1–11 сард" in partial.summary and "50.0%" in partial.summary
    assert any("жилийн эцсийн дүн биш" in caveat for caveat in partial.caveats)


def test_a_year_without_reports_says_so(index):
    text = _ask(index, "2022 оны төсвийн гүйцэтгэл хэд вэ?").text
    assert text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "2025, 2026 оных бий" in text


@pytest.mark.parametrize("question", [
    "Яамны 2025 оны төсөв яагаад бүрэн зарцуулагдаагүй вэ?",  # why: the documents (eval E05)
    "Төсвийн гүйцэтгэл гэж юу вэ?",                           # the glossary
    "ХХК-ийн гүйцэтгэсэн ажилд хэдэн төгрөг төлсөн бэ?",      # a payment, no budget word
    "Хөрөнгө оруулалтын төслүүдийн гүйцэтгэл хэдэн хувь вэ?",  # projects
])
def test_other_questions_keep_their_route(question):
    assert route_question(question).dataset != "execution"


def test_gemini_reading_and_the_count_topic(index):
    for fields, expected in [({"intent": "budget_execution", "year": 2025, "rank": "бага"},
                              "2025 онд төсвийн гүйцэтгэл хамгийн бага хувьтай байгууллага аль вэ?"),
                             ({"intent": "budget_execution", "name": "Улсын филармони", "year": 2025},
                              "2025 онд Улсын филармони төсвөө хэдэн хувь гүйцэтгэсэн бэ?"),
                             ({"intent": "budget_execution"}, "Яамны багцын төсвийн гүйцэтгэл хэд вэ?")]:
        reading = parse_reading(json.dumps(fields, ensure_ascii=False), ())
        assert reading.canonical == expected and route_question(expected).dataset == "execution"
    assert template_of(index, "execution", PHONE_GAP) == "budget_execution"
