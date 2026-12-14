import json
from contextlib import closing

import pytest

from budget_rag import db
from budget_rag.answer import answer_layers
from budget_rag.budget_law import AMENDED, ORIGINAL
from budget_rag.config import Settings
from budget_rag.investment_annex import STATUS
from budget_rag.routing import route_question
from budget_rag.sql_budget import MINISTER


SETTINGS = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 20)


@pytest.fixture
def index(tmp_path):
    with closing(db.connect(tmp_path / "index.sqlite3")) as conn:
        for status, date, amount in [(ORIGINAL, "2025-11-12", 200), (AMENDED, "2026-10-16", 175)]:
            conn.executemany(
                "INSERT INTO national_budget VALUES (2026, ?, ?, ?, ?, ?, '', 0, ?, 'https://legalinfo.mn/budget')",
                [(status, date, "7", 0, "", amount * 200),
                 (status, date, "6.1", 31, MINISTER, amount * 100)],
            )
        conn.execute(
            "INSERT INTO organizations VALUES (1, 'Хүүхдийн төв номын сан', 'Соёлын харьяа', "
            "'Соёл', 'Улаанбаатар', 3, '')"
        )
        # The same category appears under two names. A duplicate and another payer must not count.
        for row, org, code, name, amount, duplicate in [
            (1, 1, "210304", "Байрны түрээс", 40_000_000, None),
            (2, 1, "213207", "Нэг удаагийн тэтгэмж", 20_000_000, None),
            (3, 1, "213207", "Тэтгэвэрт гарах үеийн тэтгэмж", 15_000_000, None),
            (4, 1, "210901", "Бараа үйлчилгээний бусад зардал", 8_000_000, None),
            (5, 1, "210601", "Багаж", 6_000_000, None),
            (6, 1, "213207", "Давхардсан", 20_000_000, 2),
            (7, 2, "210601", "Өөр төлөгч", 80_000_000, None),
        ]:
            conn.execute(
                "INSERT INTO transactions(csv_row,report_month,source_row_no,transaction_date,amount_100th_mnt,"
                "recipient_name,recipient_canonical,transaction_description,source_url,duplicate_candidate,"
                "date_month_mismatch,duplicate_of,org_id,org_name,econ_code,econ_name) "
                "VALUES (?,'2025-04',?,'2025-04-01',?,'Байгууллага','Байгууллага','',?,0,0,?,?,?,?,?)",
                (row, str(row), amount * 100, f"https://shilendans.gov.mn/organization/{org}", duplicate,
                 org, "Хүүхдийн төв номын сан" if org == 1 else "Өөр төлөгч", code, name),
            )
        for n, (code, name, kind, mnt, page) in enumerate([
            ("УТ2003400774", "Байгалийн түүхийн музейн барилга", "Барилга байгууламж", 80_000_000, 32),
            ("УТ2603400590", "Байгалийн түүхийн музейн тоноглол", "Тоног төхөөрөмж", 20_000_000, 34),
        ], 1):
            conn.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,annual_funding_100th_mnt,source_url,source_status,kind,source_page,"
                "fiscal_year,budget_status) VALUES (?,'project','Соёл',?,?,'Улаанбаатар','',?,"
                "'https://lawforum.parliament.mn/annex','өргөн мэдүүлсэн',?,?,2027,?)",
                (n, code, name, mnt * 100, kind, page, STATUS),
            )
        for year, metric, visits, page in [
            (2024, "center", 100, 7), (2025, "center", 125, 7),
            (2025, "museum", 500, 2), (2025, "museum_abroad", 200, 2),
        ]:
            conn.execute("INSERT INTO culture_statistics VALUES (?,'Улсын дүн',?,?,?,?)",
                         (year, metric, visits, page, f"https://mocsty.gov.mn/uploads/{year}.pdf"))
        yield conn


@pytest.mark.parametrize("question,dataset,expected,source", [
    ("Соёл, спорт, аялал жуулчлал, залуучуудын яаманд 2026 онд анх хэдэн төгрөг баталсан бэ? Тодотголоор хэд болсон бэ?", "budget", ["**200 төгрөг**","**175 төгрөг**","**25 төгрөг"], "6.1"),
    ("Хүүхдийн төв номын сан 2025 онд Шилэн дансанд ямар зардлууд мэдээлсэн бэ? Хамгийн их гурвыг нь харуул.", "transactions", ["40.0 сая","35.0 сая","8.0 сая"], "CSV мөрүүд"),
    ("Байгалийн түүхийн музейн барилгад 2027 оны төсвийн төслөөр хэдэн төгрөг тавьсан бэ? Үзмэрийн тоноглолын мөнгө үүнд багтсан уу?", "project_metrics", ["80,000,000.00","20,000,000.00","багтаагүй"], "#page=34"),
    ("2025 онд соёлын төвүүдээр өмнөх жилээс олон хүн үйлчлүүлсэн үү? Хэдээр өөрчлөгдсөн бэ?", "culture_statistics", ["100","125","+25.0%"], "#page=7"),
    ("2025 онд музейн үйлчлүүлэгчийн тоо их өссөн гэсэн. Энэ тоонд гадаадад гаргасан үзэсгэлэнгийн үзэгчид орсон уу?", "culture_statistics", ["Тийм","500","200"], "багана 13"),
    ("2026 онд яамны анхны батлагдсан төсөв хэд байсан, төсвийн тодотголоор хэд болсон бэ?", "budget", ["**200 төгрөг**","**175 төгрөг**"], "6.1"),
    ("Соёлын төвүүд 2025 онд өмнөх оноос хэдэн үйлчлүүлэгчээр нэмэгдсэн бэ?", "culture_statistics", ["+25","+25.0%"], "2024.pdf"),
])
def test_citizen_questions_use_stored_values(index, question, dataset, expected, source):
    answer, route = answer_layers(index, SETTINGS, question)
    assert (route.kind, route.dataset) == ("sql", dataset)
    assert not answer.written_by
    assert all(value in answer.short for value in expected)
    if dataset == "budget":  # the short answer rounds; the exact amounts stay in the details
        assert "200.00" in answer.details
    assert answer.sources
    assert source in answer.details or any(source in line for line in answer.sources)
    if dataset == "transactions":
        assert "210601" not in answer.short
        assert all("organization/1?" in line or "organization/1)" in line for line in answer.sources)
    if dataset == "project_metrics":
        assert any("#page=32" in line for line in answer.sources)


def test_named_museum_never_receives_national_statistics(index):
    question = "Улсын хэмжээнд Чингис хаан музейн 2025 оны үзэгчдийн тоо хэд вэ?"
    answer, route = answer_layers(index, SETTINGS, question)
    assert route.dataset == "culture_statistics"
    assert answer.short == "Энэ талаарх мэдээлэл одоогийн санд алга"


def test_citizen_execution_uses_portfolio_audit(index):
    metadata = json.dumps({
        "source_id": "AUD-13",
        "fiscal_period": "2025",
        "content_type": "audited_budget_execution_excerpt",
        "page_or_section": "printed p.21, section 3.5.2 Төсвийн гүйцэтгэл",
        "source_url": "https://audit.mn/uploads/example.pdf",
    })
    index.executemany(
        "INSERT INTO evidence_chunks VALUES (?, ?, '', ?, X'', 'gemini-embedding-001')",
        [
            ("execution-1", "120,000.0 сая төгрөгийн санхүүжилт батлагдаж, гүйцэтгэлээр 100,000.0 сая төгрөгийн "
             "санхүүжилт авч, 90,000.0 сая төгрөгийг зарцуулж, зарцуулагдаагүй 10,000.0 сая төгрөгийг "
             "улсын төсөвт буцаан төвлөрүүлсэн байна.", metadata),
            ("execution-2", "нийт зардлын гүйцэтгэл 90,000.0 сая төгрөг буюу 70.0 хувь",
             metadata.replace("audited_budget_execution_excerpt", "audited_execution_rate_excerpt")),
        ],
    )
    answer, route = answer_layers(index, SETTINGS, "2025 онд яамныхаа төсвийг бүрэн зарцуулсан уу? Хэд нь үлдсэн бэ?")
    assert route.dataset == "execution"
    assert "30.0000 тэрбум ₮" in answer.short
    assert "10.0000 тэрбум ₮**-ийг улсын төсөвт буцаан" in answer.short
    assert "70.0%" in answer.details and "75.0%" in answer.details
    assert any("audit.mn" in source and "#page=22" in source for source in answer.sources)


def test_citizen_culture_center_requires_both_place_names(index):
    insert = ("INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
              "soum_or_district,annual_funding_100th_mnt,source_url,source_status,kind,source_page,"
              "fiscal_year,budget_status) VALUES (?,'project','Соёл',?,'Соёлын төвийн барилга',?,'Бугат сум',?,"
              "'https://lawforum.parliament.mn/annex','өргөн мэдүүлсэн','Барилга байгууламж',?,2027,?)")
    index.executemany(insert, [
        (3, "УТ2403400001", "Булган", 150_000_000 * 100, 38, STATUS),
        (4, "УТ2403400002", "Говь-Алтай", 200_000_000 * 100, 40, STATUS),
    ])
    answer, route = answer_layers(index, SETTINGS, "Манай суманд соёлын төв барихаар төсөвлөсөн үү?")
    assert route.dataset == "local_center"
    assert answer.short.startswith("Аль аймгийн, аль сумын")
    assert not answer.sources
    answer, _ = answer_layers(index, SETTINGS, "2027 онд Булган аймгийн Бугат суманд соёлын төв барихаар төсөвлөсөн үү?")
    assert "УТ2403400001" in answer.short and "150,000,000.00" in answer.short
    assert "УТ2403400002" not in answer.short
    assert len(answer.sources) == 1 and "#page=38" in answer.sources[0]
    answer, _ = answer_layers(index, SETTINGS, "2025 онд Булган аймгийн Бугат суманд соёлын төв барихаар төсөвлөсөн үү?")
    assert answer.short == "Энэ талаарх мэдээлэл одоогийн санд алга"


def test_citizen_theatre_impact_keeps_provincial_counts_separate(index):
    index.executemany(
        "INSERT INTO culture_statistics VALUES (?, 'Увс', 'arts', ?, 12, ?)",
        [(2024, 75, "https://mocsty.gov.mn/uploads/2024.pdf"), (2025, 125, "https://mocsty.gov.mn/uploads/2025.pdf")],
    )
    answer, route = answer_layers(index, SETTINGS, "Увсын Ойрад театр шинэ байртай болсноор үзэгчдийн тоо яг хэдээр нэмэгдсэн бэ?")
    assert route.dataset == "impact"
    assert answer.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга\n\n**Тусад нь")
    assert "Увс аймгийн урлагийн байгууллагууд" in answer.short
    assert "+50" in answer.short and "өмнөх ба дараах ижил сарууд" in answer.details
    assert len(answer.sources) == 2 and all("#page=12" in source for source in answer.sources)


@pytest.mark.parametrize("question,dataset", [
    ("2026 оны тодотгосон төсвөөр Соёл, спорт, аялал жуулчлал, залуучуудын яам болон харьяа байгууллагуудад нийт хэдэн төгрөг баталсан бэ? Үүнээс өдөр тутмын үйл ажиллагаанд, хөрөнгө оруулалтад тус бүр хэдийг төсөвлөсөн бэ?", "budget"),
    ("Яамны 2026 оны тодотгосон төсөв улсын нийт төсвийн зарлагын хэдэн хувийг эзэлж байна вэ?", "national"),
    ("2025 онд яам төсөвлөсөн мөнгөнөөсөө хэдийг зарцуулсан бэ? Төсвөөс дутуу зарцуулсан дүн, улсын төсөвт буцаасан мөнгө хоёр яагаад өөр байна вэ?", "execution"),
    ("Хүүхдийн төв номын сан 2025 онд байрны түрээсэнд хэдэн төгрөг төлсөн гэж Шилэн дансанд мэдээлсэн бэ? Аль сарын тайлангаас харж болох вэ?", "transactions"),
    ("Шилэн дансанд нэг байгууллагын тухайн сард хийсэн төлбөр харагдахгүй байвал тэр байгууллага мөнгө зарцуулаагүй гэж ойлгож болох уу?", "policy_analysis"),
    ("2027 оны төсвийн төсөлд Сүхбаатар аймгийн Онгон сумын соёлын төвийн барилгад хэдэн төгрөг тусгасан бэ? Энэ нь тухайн жилийн санхүүжилт үү, барилгын нийт өртөг үү?", "local_center"),
    ("Байгалийн түүхийн музейн барилгын өртөг анхны тооцооноос хэдээр өссөн бэ? Энэ өөрчлөлтийг нягтлахын тулд иргэн ямар баримтуудыг харьцуулж үзэх вэ?", "project_metrics"),
    ("Сумын соёлын төв тасалбар зарж орлого олбол төсвөөс авах санхүүжилт нь багасах уу? Төв нь хэний өмч вэ гэдгээс хариулт өөрчлөгдөх үү?", "policy_analysis"),
    ("2025 онд музейн нийт үйлчлүүлэгчдийн хэдэн хувийг гадаадад зохион байгуулсан нүүдлийн үйлчилгээний үйлчлүүлэгчид эзэлсэн бэ?", "culture_statistics"),
    ("Манай сумын соёлын төв шинэ байртай болсноор илүү олон иргэн үйлчлүүлдэг болсон эсэхийг яаж мэдэх вэ? Үүнийг шалгах тоо танай санд байна уу?", "impact"),
])
def test_verbatim_citizen_question_routes(question, dataset):
    assert route_question(question).dataset == dataset

