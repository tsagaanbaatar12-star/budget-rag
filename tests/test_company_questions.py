"""Public-index chat checks. Expected CSV rows are independent of the name resolver."""
import re

import pytest

from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.sql_answers import answer_sql

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
SCREEN = "Hurel soyombo company-aar 2024 ond ymar ajil hiilgesen ym be"
H = (17032, 17057, 17075)
CASES = [
    ("Hurelsoyombo 2024 ond yu hiisen be", H),
    ("Hurel soyombo 2024 ond yamar ajil hiilgesen be", H),
    ("Хүрэлсоёмбо 2024 онд юу хийж өгсөн бэ?", H),
    ("Хүрэл Соёмбо компаниас 2024 онд ямар үйлчилгээ авсан бэ?", H),
    ("Хүрэл соёмбо ХХК-аар 2024 онд юу хийлгэж хэдэн төгрөг төлсөн бэ?", H),
    ("Хүрэл Соёмбо 2024 онд ямар тендер авсан бэ?", H),
    ("2024 онд Хүрэл соёмбо-д нийт хэдэн төгрөг шилжүүлсэн бэ?", H),
    ("2024 онд Хүрэл Соёмбо ХХК-д хэдийг төлсөн бэ?", H),
    ("Чингис хаан музей Хүрэл Соёмбо компаниар 2024 онд ямар ажил хийлгэсэн бэ?", H),
    ("ХҮРЭЛСОЁМБО ХХК 2024 онд ямар ажлын төлөө мөнгө авсан бэ?", H),
    ("Хүрэл Соёмбо ХХК 2024 ond ymar ajil hiilgesen ym be", H),
    ("Хүрэл Соёмбо 2024 оны гүйлгээний задаргаа", H),
    ("Хүрэлсоёмбо 2024 оны 8-р сард ямар ажил хийсэн бэ?", (17032,)),
    ("Хүрэл соёмбо компаниас 2024 оны 10-р сард юу худалдаж авсан бэ?", (17057,)),
    ("Хүрэл Соёмбо ХХК-д 2024 оны 11-р сард хэдэн төгрөг төлсөн бэ?", (17075,)),
    ("2025 онд Хүрэл Соёмбо ХХК ямар ажил гүйцэтгэсэн бэ?", (17158, 17171)),
    ("2025 онд Хүрэлсоёмбо компаниар юу хийлгэсэн бэ?", (17158, 17171)),
    ("2026 онд Хүрэл Соёмбо ХХК юу хийсэн бэ?", (17561, 17596)),
    ("2026 оны 8-р сарын Хүрэл Соёмбо ХХК-ийн задаргаа", (17561,)),
    ("Хүрэл Соёмбо ХХК 2026 оны 10-р сард ямар үйлчилгээ үзүүлсэн бэ?", (17596,)),
    ("Гранд Макс ХХК-аар 2024 онд ямар ажил хийлгэсэн бэ?", (3119, 3130, 7768)),
    ("Грандмакс компаниас 2024 онд юу худалдаж авсан бэ?", (3119, 3130, 7768)),
    ("2024 онд Гранд Макс ХХК-д хэдэн төгрөг төлсөн бэ?", (3119, 3130, 7768)),
    ("Дот Сервис ХХК 2024 онд ямар ажил хийсэн бэ?", (9298, 9321, 9372, 9373)),
    ("Дотсервис ХХК 2024 онд ямар үйлчилгээ үзүүлсэн бэ?", (9298, 9321, 9372, 9373)),
    ("2024 онд Дот Сервис компаниар юу хийлгэж хэдийг төлсөн бэ?", (9298, 9321, 9372, 9373)),
    ("ГЭСҮ ХХК 2024 онд юу хийсэн бэ?", (9277, 9322, 11615, 11664)),
    ("ГЭСҮ ХХК-д 2024 онд хэдэн төгрөг шилжүүлсэн бэ?", (9277, 9322, 11615, 11664)),
    ("Саннилайф ХХК-ийн 2024 оны төлбөрийн задаргаа", (149, 15694)),
    ("Саннилайф компани 2024 онд ямар тендер авсан бэ?", (149, 15694)),
    ("Провесс ХХК-аар 2024 онд ямар ажил хийлгэв?", (9483, 9500)),
    ("Провесс 2024 онд ямар ажлын төлөө мөнгө авсан бэ?", (9483, 9500)),
    ("Номадик Контент компани 2024 онд юу хийж өгсөн бэ?", (7742, 7743)),
    ("2024 онд Номадикконтент ХХК ямар ажил гүйцэтгэсэн бэ?", (7742, 7743)),
    ("Санаа Мед Трейд ХХК-аас 2024 онд юу худалдаж авсан бэ?", (11658, 11682)),
    ("Санаа мед трейд 2024 онд ямар бараа нийлүүлсэн бэ?", (11658, 11682)),
    ("Эгшиглэн Магнай ХХК 2024 онд юу хийсэн бэ?", (9267, 9271)),
    ("2024 онд Эгшиглэнмагнай компаниас ямар үйлчилгээ авсан бэ?", (9267, 9271)),
    ("Хай Пэймэнт Солюшнс ХХК 2024 онд юу хийсэн бэ?", (8680, 8681, 8693)),
    ("Эрдэм Оч Очир 2024 онд ямар ажил хийлгэсэн бэ?", (9175, 9415, 9476)),
    ("Яам Хүрэл Соёмбо ХХК-д 2024 онд хэдэн төгрөг төлсөн бэ?", ()),
    ("2023 онд Хүрэл Соёмбо компаниар юу хийлгэсэн бэ?", ()),
    ("2024 оны 7-р сард Хүрэл Соёмбо ХХК юу хийсэн бэ?", ()),
    ("Хүрэл Соёмбо 2025 оны 3-р сард ямар ажил хийсэн бэ?", ()),
    ("Олдохгүй Цэнхэр ХХК-д 2024 онд хэдэн төгрөг төлсөн бэ?", None),
    ("Чингис хаан музей Үлмэдэх Алмаз ХХК-аар 2024 онд юу хийлгэсэн бэ?", None),
    ("2024 онд Тодорхойгүй Нэр-д нийт хэдэн төгрөг шилжүүлсэн бэ?", None),
    ("2024 онд Хаадын гэр компаниар юу хийлгэсэн бэ?", None),
    ("Хүрэл Соёмбо болон Гранд Макс 2024 онд ямар ажил хийсэн бэ?", None),
    ("Үлмэдэх Солонго компаниас 2024 онд ямар үйлчилгээ авсан бэ?", None),
]


@pytest.fixture(scope="module")
def db():
    if not PUBLIC_INDEX_PATH.exists():
        pytest.skip("requires public index")
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        yield connection


def check(db, question, expected):
    answer, route, _ = answer_turn(db, OFFLINE, question)
    text = answer.short
    assert "102.6 тэрбум" not in text and "5251 гүйлгээ" not in text
    if expected is None:
        assert route.kind == "unsupported_sql" and "нэр" in text.lower() and not re.search(r"\d+ гүйлгээ", text)
        return
    assert route.dataset == "transactions", (answer.note, text[:120])
    if not expected:
        assert "Энэ талаарх мэдээлэл одоогийн санд алга" in text and "CSV мөр" not in text
        return
    main = text.partition("**Нягтлах**")[0]
    assert sorted(map(int, re.findall(r"CSV мөр (\d+)\]", main))) == sorted(expected)
    rows = [db.execute("SELECT * FROM transactions WHERE csv_row=?", (n,)).fetchone() for n in expected]
    total = sum(row["amount_100th_mnt"] for row in rows)
    assert f"{total // 100:,}.{total % 100:02d}" in answer.details
    for row in rows:
        assert row["source_url"] in main and row["org_name"] in main
    if not re.search("задаргаа|шилжүүлсэн|хэдийг төлсөн|хэдэн төгрөг төлсөн", question):
        assert "Хийсэн ажлын гүйцэтгэл" in text
    return answer


def test_screenshot(db):
    answer = check(db, SCREEN, H)
    assert "компаниар" in answer.note and "хийлгэсэн юм" in answer.note
    assert "798,524,386.00" in answer.details
    assert "918,515,154.00" in answer.short.partition("**Нягтлах**")[2]
    assert "Тендерийн гүйцэтгэл 30%" in answer.short
    assert answer.partially_answered and "Энэ талаарх мэдээлэл одоогийн санд алга" in answer.short
    assert "Хүндэтгэлийн өргөө" in answer.short and "70 хувьд" in answer.short
    assert "лабораторийн засварыг бүрэн дуусгасан" in answer.short
    assert "ЧХМ/20240101005-01" in answer.short and "Нягтлах" in answer.short


@pytest.mark.parametrize("question,expected", CASES, ids=[f"C{i:02d}" for i in range(1, 51)])
def test_company(db, question, expected):
    check(db, question, expected)


def test_payment_template_cannot_drop_company(db):
    for question in ("2024 онд Үлмэдэх Жишээ-д нийт хэдэн төгрөг шилжүүлсэн бэ?",
                     "Чингис хаан музей 2024 онд Олдохгүй Цэнхэр ХХК-д хэдэн төгрөг төлсөн бэ?"):
        result = answer_sql(db, "transactions", question)
        assert "тодруулна уу" in result.text and result.payment_claim is None
    result = answer_sql(db, "transactions", CASES[6][0])
    assert sorted(result.payment_claim.csv_rows) == sorted(H)


def test_company_work_follow_up(db):
    _, _, context = answer_turn(db, OFFLINE, CASES[7][0])
    answer, _, _ = answer_turn(db, OFFLINE, "Ямар ажил хийлгэсэн бэ?", context)
    assert "798,524,386.00" in answer.details and "Хийсэн ажлын гүйцэтгэл" in answer.short


def test_amount_without_legal_form(db):
    answer, route, _ = answer_turn(db, OFFLINE, "2024 онд Хүрэл Соёмбо хэдэн төгрөг авсан бэ?")
    assert route.dataset == "transactions" and "798,524,386.00" in answer.details


def test_same_name_conflicting_registers(load_transactions):
    from conftest import tx

    connection = load_transactions([tx("2024-05", "10000000", "Гурван уул ХХК"),
                                    tx("2024-06", "20000000", "Гурван уул ХХК")])
    connection.execute("UPDATE transactions SET recipient_id = CASE WHEN report_month='2024-05' "
                       "THEN '1234567' ELSE '2345678' END")
    answer, _, _ = answer_turn(connection, OFFLINE, "2024 онд Гурван уул ХХК-аар юу хийлгэсэн бэ?")
    assert "регистр" in answer.short and "30.0 сая" not in answer.short


def test_law_article_is_not_a_recipient():
    from budget_rag.recipients import named_payment

    assert not named_payment("Шилэн дансны тухай хуулийн 6.4.5-д ямар гүйлгээг нийтлэх вэ?")
