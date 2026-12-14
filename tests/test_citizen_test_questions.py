"""The owner's 10 citizen test questions (2026-12-14): the three answered wrongly."""
import json
from contextlib import closing

import numpy as np
import pytest

from budget_rag import answer, db
from budget_rag.generation import LOCAL_AUDIT, evidence_prompt
from budget_rag.investment_annex import AMENDMENT_STATUS, STATUS
from budget_rag.retrieval import RetrievedChunk, rank
from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql, template_of
from budget_rag.sql_investments import place_named

Q5 = "Ховд аймагт соёлын салбарт ямар барилга барих гэж байна, хэдэн төгрөг төсөвлөсөн бэ?"
Q6 = "Яамны төсөв ямар орлогоос бүрддэг вэ? Миний төлсөн татвар үүнд хэр орж байгаа вэ?"
Q7 = "Аудитын байгууллага яамны 2025 оны санхүүгийн тайланд ямар зөрчил илрүүлсэн бэ?"


@pytest.mark.parametrize("question, dataset", [
    (Q5, "place_projects"),
    ("Баянхонгор аймагт ямар барилга барих вэ?", "place_projects"),
    ("Говь-Алтайд аялал жуулчлалын төсөл бий юу?", "place_projects"),
    ("Улаанбаатарын метроны төсөл хэзээ дуусах вэ?", None),  # another ministry's object
    ("Ховд аймгийн спортын газар хэдэн төгрөг төлсөн бэ?", "transactions"),
    (Q6, "revenue_sources"),
    ("Миний төлсөн татвар яамны төсөвт хэр орж байгаа вэ?", "revenue_sources"),
    ("Яам НӨАТ хэд төлсөн бэ?", "transactions"),  # the ministry paid it: still a payment
])
def test_routes(question, dataset):
    assert route_question(question).dataset == dataset


def test_place_names():
    assert place_named("Ховдод") == "Ховд" and place_named("Төв аймгийн спорт") == "Төв"
    assert place_named("Соёлын төвийн барилга") is None and place_named("Сүхбаатар дүүрэгт") is None


@pytest.fixture
def annexes(tmp_path):
    with closing(db.connect(tmp_path / "index.sqlite3")) as connection:
        rows = [("Соёл", "Ховд", "Театрын барилга", 2000, 2026, AMENDMENT_STATUS),
                ("Спорт", "Ховд", "Спорт заал", 150, 2026, AMENDMENT_STATUS),
                ("Соёл", "Ховд", "Театрын барилга", 5200, 2027, STATUS),
                ("Соёл", "Увс", "Музей", 900, 2026, AMENDMENT_STATUS)]
        for n, (sector, place, name, million, year, status) in enumerate(rows, 1):
            connection.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,annual_funding_100th_mnt,source_url,source_status,kind,source_page,fiscal_year,"
                "budget_status,start_year,end_year) VALUES (?,'project',?,?,?,?,'Жаргалант сум',?,"
                "'https://example.org/annex','эх','Барилга байгууламж',?,?,?,2022,?)",
                (n, sector, f"УТ24000000{n:02d}", name, place, million * 10**8, 20 + n, year, status, year))
        connection.commit()
        yield connection


def test_an_aimags_projects_each_annex_apart(annexes):
    result = answer_sql(annexes, "place_projects", Q5)
    first, second = result.summary.split("\n\n")[:2]
    assert first.startswith("**2026 оны") and "Театрын барилга (Жаргалант сум, соёл): 2026 онд 2.0 тэрбум" in first
    assert "2027 оны" in second and "5.2 тэрбум" in second and "Спорт заал" not in first + second
    assert "спортын 1 төсөл бий" in result.summary and "Спорт заал" in result.text
    assert "бодит зарцуулалт биш" in result.summary and len(result.source_lines) == 2
    assert template_of(annexes, "place_projects", Q5) == "project_metrics"


def test_another_sector_is_named_and_an_empty_aimag_is_rule_3(annexes):
    sport = answer_sql(annexes, "place_projects", "Увс аймагт спортын ямар барилга барих вэ?")
    assert sport.summary.startswith("Увс аймагт спортын салбарын төсөл хавсралтуудад алга. Бусад салбарын")
    empty = answer_sql(annexes, "place_projects", "Баянхонгор аймагт ямар барилга барих вэ?")
    assert empty.text.startswith("Энэ талаарх мэдээлэл одоогийн санд алга. ")


class _Fake:
    model_id = "fake"

    def query(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _chunk(chunk_id, similarity, publisher, body):
    vector = np.array([similarity, (1 - similarity ** 2) ** 0.5], dtype=np.float32)
    metadata = {"source_id": chunk_id.split("-P")[0], "publisher": publisher, "page_or_section": "p.1"}
    return (chunk_id, body, body, json.dumps(metadata, ensure_ascii=False), vector.tobytes(), "fake")


def test_the_national_audit_office_comes_first_when_asked(tmp_path):
    with closing(db.connect(tmp_path / "i.sqlite3")) as connection:
        connection.executemany("INSERT INTO evidence_chunks VALUES (?, ?, ?, ?, ?, ?)", [
            _chunk("AUD-01-P0001", 0.80, "Яам — Дотоод аудит", "Дотоод аудитын дүгнэлт"),
            _chunk("AUD-13-EXEC-01", 0.72, "Үндэсний аудитын газар", "Гүйцэтгэл 85.9 хувь"),
        ])
        found = rank(connection, "fake", Q7, _Fake().query(Q7), top_k=2, min_score=-1.0)
        assert found[0].chunk_id == "AUD-13-EXEC-01"
        other = "Дотоод аудит юу гэж дүгнэсэн бэ?"
        assert rank(connection, "fake", other, _Fake().query(other), top_k=2, min_score=-1.0)[0].chunk_id == "AUD-01-P0001"


def test_an_aimag_audit_is_marked_for_the_model():
    local = RetrievedChunk("AUD-08-P0005", "Дорнод аймгийн музей зөрчилгүй", {"document_title": "Дотоод аудит"}, 0.7,
                           local=True)
    text = answer._evidence_text(local)
    assert f"{LOCAL_AUDIT}, яамны төсөвт хамаарахгүй" in text
    assert "хариулт болгож бүү бич" in evidence_prompt(Q7, [("C", text)])
    assert "хариулт болгож бүү бич" not in evidence_prompt(Q7, [("C", "Гүйцэтгэл 85.9 хувь")])


# Fixes 4–6 (2026-12-14): last year's change, a sector's salaries, the two enacted figures under a definition.
from budget_rag import salary  # noqa: E402
from budget_rag.sql_budget import version_difference, years_compared  # noqa: E402


def test_one_year_and_a_change_word_compares_with_the_year_before():
    assert years_compared("Яамны 2026 оны төсөв хэд вэ? Өнгөрсөн оноос нэмэгдсэн үү, буурсан уу?") == {2025, 2026}
    assert years_compared("Яамны 2025 оны төсөв өмнөх жилээс өссөн үү?") == {2024, 2025}
    assert years_compared("Яамны 2026 оны төсөв хэд вэ?") == {2026}
    assert years_compared("2026 оны төсөв тодотголоор буурсан уу?") == {2026}  # the two versions, not two years


@pytest.mark.parametrize("question, sector", [
    ("Спортын салбарын байгууллагууд ажилчдынхаа цалинд жилд хэдэн төгрөг зарцуулдаг вэ?", "спорт"),
    ("Соёлын байгууллагууд 2024 онд цалинд хэд зарцуулсан бэ?", "соёл"),
    ("Яам цалинд хэд зарцуулдаг вэ?", None),
])
def test_salary_sector_words(question, sector):
    found = salary._SECTOR.search(question)
    assert (found[1].lower() if found else None) == sector


def test_version_difference_needs_both_words_and_a_difference():
    assert version_difference(None, "Тодотгосон төсөв гэж юу вэ?") is None
    assert version_difference(None, "Анх баталсан төсөв гэж юу вэ?") is None
