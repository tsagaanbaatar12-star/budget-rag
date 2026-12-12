"""Salary spending from form 1590 (salary.py), its route, and the guard on Gemini's re-reading: "Yam maani
ajilchidiinhaa tsalind heden tugrug zartsuuldag we" was answered with the ministry's whole budget (2026-12-12)."""
import json

import pytest

from budget_rag import generation
from budget_rag.answer import answer_layers
from budget_rag.config import Settings
from budget_rag.interpretation import keeps_subject
from budget_rag.routing import route_question
from budget_rag.salary import salary_by_org
from budget_rag.sql_answers import answer_sql, template_of

from conftest import MINISTRY, execution_row, org, tx

THEATRE = org(42217, "Улсын филармони")
MUSEUM = org(20758, "Чингис хаан музей")
DUNDGOVI = org(30001, "Дундговь аймгийн Соёл урлагийн газар")
BAGANUUR = org(30002, "Багануур дүүргийн биеийн тамир спортын хороо", "Спортын салбар")
OIRAD = org(25193, "Ойрад хөгжимт жүжгийн театр")
ARKHANGAI = org(20060, "Архангай аймгийн биеийн тамир, спортын газар", "Спортын салбар")
ORGS = [MINISTRY, THEATRE, MUSEUM, DUNDGOVI, BAGANUUR, OIRAD, ARKHANGAI]
M = "000000"  # million, in the CSV's tögrög
GROUP = "Цалин хөлс болон нэмэгдэл урамшил"
A, B, C, D, E, F = (f"10090003{n}010" for n in range(1, 7))
GEMINI = Settings(embedding_provider="local", embedding_model="e5", llm_provider="gemini",
                  llm_model="gemini-3.5-flash-lite", gemini_api_key="test-key", openai_api_key=None,
                  top_k=5, timeout_seconds=5)


def _rows():
    rows = [
        # The ministry: two programme blocks on one account, each with its own line and part: both count.
        execution_row(4076, 2025, 1, "2101", "900" + M, approved="1000" + M, account=A, name=GROUP),
        execution_row(4076, 2025, 2, "210101", "900" + M, approved="1000" + M, account=A, name="Үндсэн цалин"),
        execution_row(4076, 2025, 3, "2101", "100" + M, account=A, name=GROUP),
        execution_row(4076, 2025, 4, "210102", "100" + M, account=A, name="Нэмэгдэл"),
        execution_row(4076, 2025, 5, "210201", "70" + M, account=A, name="Тэтгэврийн даатгал"),  # not salary
        execution_row(4076, 2024, 1, "2101", "800" + M, account=A, name=GROUP),
        execution_row(4076, 2026, 1, "2101", "950" + M, approved="1200" + M, account=A, month=11, name=GROUP),
        # The philharmonic's parts add up to less than its own line: its own line is used and named.
        execution_row(42217, 2025, 1, "2101", "2000" + M, account=B, name="Цалин, хєлс болон нэмэгдэл урамшил"),
        execution_row(42217, 2025, 2, "210101", "1500" + M, account=B, name="Үндсэн цалин"),
        execution_row(20758, 2025, 1, "2101", "300" + M, account=C, name=GROUP),
        # 2026: an approved salary budget, nothing reported as spent.
        execution_row(20758, 2026, 1, "2101", "0", approved="400" + M, account=C, month=11, name=GROUP),
        # Baganuur has no line of its own, only the parts; the capitals total is not one of them.
        execution_row(30002, 2025, 1, "210101", "999" + M, account=E, name="НИЙТ ЗАРЛАГА ба ЦЭВЭР ЗЭЭЛИЙН ДҮН"),
        execution_row(30002, 2025, 2, "210101", "40" + M, account=E, name="Үндсэн цалин"),
        execution_row(30002, 2025, 3, "210102", "10" + M, account=E, name="Нэмэгдэл"),
        # Oirad: shifted columns put a negative amount on the salary line.
        execution_row(25193, 2025, 1, "210102", "-2500" + M, account=F, name=GROUP),
        # Arkhangai reports its heating account only.
        execution_row(20060, 2025, 1, "210302", "467" + M, account="100010035009", name="Түлш, халаалт"),
    ]
    for copy in range(3):  # Dundgovi 2023-style: the whole report listed three times
        rows += [execution_row(30001, 2025, 10 * copy + 1, "210101", "170" + M, account=D, name=GROUP),
                 execution_row(30001, 2025, 10 * copy + 2, "210101", "130" + M, account=D, name="Үндсэн цалин"),
                 execution_row(30001, 2025, 10 * copy + 3, "210102", "40" + M, account=D, name="Нэмэгдэл")]
    return rows


@pytest.fixture
def index(load_transactions):
    payment = tx("2025-03", "10000000.00", "Түрээслүүлэгч ХХК", org_id=4076)  # loading needs one payment
    return load_transactions([payment], orgs=ORGS, execution=_rows())


def _ask(index, question):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("sql", "salary"), route
    return answer_sql(index, "salary", question)


def test_each_reporting_style_gives_one_salary_total(index):
    found = {item.name: item for item in salary_by_org(index, 2025)}
    spent = {name: item.executed // 100_000_000 for name, item in found.items()}
    assert spent[MINISTRY["org_name"]] == 1000  # two blocks with different amounts
    assert spent["Дундговь аймгийн Соёл урлагийн газар"] == 170  # listed three times, counted once
    assert spent["Багануур дүүргийн биеийн тамир спортын хороо"] == 50  # parts only
    assert spent["Улсын филармони"] == 2000 and found["Улсын филармони"].parts_differ
    assert found["Ойрад хөгжимт жүжгийн театр"].unusable
    assert not found["Архангай аймгийн биеийн тамир, спортын газар"].found


def test_the_ministry_is_its_central_office_by_year_with_the_portfolio_beside_it(index):
    result = _ask(index, "Яам манай ажилчдынхаа цалинд хэдэн төгрөг зарцуулдаг вэ")
    short = result.summary
    assert short.startswith("2025 онд яамны төв аппарат ажилчдынхаа цалинд **1.0 тэрбум төгрөг** зарцуулсан.")
    assert "Жилийн батлагдсан цалингийн төсөв нь 1.1 тэрбум төгрөг, гүйцэтгэл 90.9%." in short
    assert "- 2024: 800.0 сая төгрөг" in short and "- 2026 (эхний 11 сар): 950.0 сая төгрөг" in short
    # 1,000 + 2,000 + 300 + 170 + 50; Oirad (negative) and Arkhangai (no line) are left out
    assert "2025 онд харьяа байгууллагуудтайгаа нийлээд 5 байгууллагын цалин 3.5 тэрбум төгрөг." in short
    assert "нийгмийн даатгалын шимтгэл ороогүй" in short and "нэг хүний цалин санд байхгүй" in short
    assert ";" not in short + " ".join(result.caveats)
    assert "rf=1590&org=4076" in result.source_lines[0] and "маягт 1590" in result.source_lines[1]


def test_the_payment_table_never_answers_a_salary_question(index):
    result = _ask(index, "Яам 2024 онд цалинд хэдэн төгрөг зарцуулсан бэ?")
    assert "2024 онд яамны төв аппарат ажилчдынхаа цалинд **800.0 сая төгрөг**" in result.summary
    assert "Оноор:" not in result.summary and "2025" not in result.text


def test_all_organizations_name_what_is_left_out(index):
    result = _ask(index, "Яамны харьяа байгууллагууд цалинд хэд зарцуулсан бэ?")
    assert "нийт 5 байгууллага, ажилчдынхаа цалинд **3.5 тэрбум төгрөг**" in result.summary
    assert "⚠ Өөр 2 байгууллагын тайланд ашиглаж болох цалингийн дүн алга" in result.summary
    assert result.summary.index("1. Улсын филармони") < result.summary.index("2. Соёл, спорт")
    caveats = " ".join(result.caveats)
    assert "сөрөг дүнтэй" in caveats and "Ойрад хөгжимт жүжгийн театр (2025)" in caveats
    assert "мөр алга" in caveats and "Архангай аймгийн биеийн тамир, спортын газар (2025)" in caveats
    assert "задаргаатайгаа таарахгүй" in caveats and "Улсын филармони (2025)" in caveats


def test_a_named_organization_and_a_year_reported_as_zero(index):
    assert "2025 онд Чингис хаан музей ажилчдынхаа цалинд **300.0 сая төгрөг**" in _ask(
        index, "Чингис хаан музейн цалин хэд вэ?").summary
    assert "- 2026: тайланд зарцуулсан дүнг 0 гэж бичсэн" in _ask(index, "Чингис хаан музейн цалин хэд вэ?").summary
    zero = _ask(index, "2026 онд Чингис хаан музей цалинд хэд зарцуулсан бэ?").text
    assert zero.startswith("Энэ талаарх мэдээлэл одоогийн санд алга") and "0 гэж бичсэн" in zero


@pytest.mark.parametrize(("question", "why"), [
    ("Сайдын цалин хэд вэ?", "Нэг хүний"),
    ("Соёлын сайд сард хэдэн төгрөгийн цалин авдаг вэ?", "Нэг хүний"),
    ("Чингис хаан музейн захирлын цалин хэд вэ?", "Нэг хүний"),
    ("Жүжигчдийн цалин хэд вэ?", "Нэг хүний"),
    ("Хамгийн их цалинтай ажилтан хэн бэ?", "Нэг хүний"),
    ("Ажилчдын дундаж цалин хэд вэ?", "Нэг хүний"),
    ("Боловсролын яамны цалин хэд вэ?", "Санд зөвхөн Соёл, спорт"),
    ("Улсын төсвөөс цалинд хэдэн төгрөг зарцуулдаг вэ?", "Санд зөвхөн Соёл, спорт"),
    ("Улсын драмын театрын цалин хэд вэ?", "таньсангүй"),
    ("2022 онд яам цалинд хэд зарцуулсан бэ?", "2022 оны төсвийн гүйцэтгэлийн тайлан санд байхгүй"),
])
def test_what_the_reports_do_not_say_is_said_to_be_missing(index, question, why):
    text = _ask(index, question).text
    assert text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга.") and why in text


@pytest.mark.parametrize("question", [
    "Цалин гэж юу вэ?", "Яагаад багш нарын цалин бага байдаг вэ?", "Аудит цалингийн зардалд ямар зөрчил илрүүлсэн бэ?",
    "Яам цалингаас бусад зардалд хэд зарцуулсан бэ?", "Яамны 2025 оны төсвийн гүйцэтгэл хэд вэ?",
])
def test_other_questions_keep_their_route(question):
    assert route_question(question).dataset != "salary"


@pytest.mark.parametrize("question", ["Яамны цалин оноор хэрхэн өөрчлөгдсөн бэ?", "2024, 2025 онд яам цалинд хэд зарцуулсан бэ?"])
def test_several_years_are_listed(index, question):
    assert "Оноор:\n- 2024: 800.0 сая төгрөг\n- 2025: 1.0 тэрбум төгрөг" in _ask(index, question).summary


def test_the_minister_portfolio_is_not_the_minister(index):
    assert "нийт 5 байгууллага" in _ask(index, "Сайдын багцын цалингийн зардал хэд вэ?").summary


def test_counts_know_the_template(index):
    assert template_of(index, "salary", "Яамны цалин хэд вэ?") == "salary"


# --- the guard: a reading that lost what the question is about is not used ---

def test_a_reading_must_keep_the_subject():
    budget = "Яамны нийт төсөв хэд вэ?"
    assert not keeps_subject("Яам ажилчдынхаа цалинд хэдэн төгрөг зарцуулдаг вэ", budget)
    assert not keeps_subject("Яам томилолтод хэд зарцуулсан бэ?", "Яам хэдэн төгрөг зарцуулсан бэ?")
    assert not keeps_subject("Сайдын цалин хэд вэ?", "Яам ажилчдынхаа цалинд хэдэн төгрөг зарцуулсан бэ?")
    assert keeps_subject("Яам ажилчиддаа хэдэн төгрөгийн цалин өгдөг вэ", "Яам ажилчдынхаа цалинд хэд зарцуулсан бэ?")
    assert keeps_subject("Яам энэ жил хэдэн төгрөгөөр ажиллаж байгаа вэ?", budget)


@pytest.mark.parametrize("reread", ["unclear", "always"])
def test_gemini_cannot_turn_a_salary_question_into_the_budget(index, monkeypatch, reread):
    from dataclasses import replace

    monkeypatch.setattr(generation, "classify",
                        lambda *args, **kwargs: json.dumps({"intent": "ministry_budget", "year": None}))
    answer, route = answer_layers(index, replace(GEMINI, reread=reread),
                                  "Yam maani ajilchidiinhaa tsalind heden tugrug zartsuuldag we")
    assert route.dataset == "salary" and not answer.reread_by
    assert "цалинд **1.0 тэрбум төгрөг** зарцуулсан" in answer.short
