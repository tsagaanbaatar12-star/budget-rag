"""The owner's five policy questions about culture investment (2026-12-14): routing, the investment split by
place, search results without repeats and with law provisions, and the model's instruction for partial answers."""
from contextlib import closing

import pytest

from budget_rag import db
from budget_rag.generation import evidence_prompt
from budget_rag.investment_annex import AMENDMENT_STATUS, STATUS
from budget_rag.retrieval import _ASKS_LOCAL, RetrievedChunk, _distinct, _with_provisions
from budget_rag.routing import _NUMBER_REQUEST, route_question
from budget_rag.sql_answers import answer_sql, template_of

Q1 = ("Соёлын салбарын хөрөнгө оруулалтын төсөл хэрэгжүүлэхэд улсын болон орон нутгийн төсвийн оролцоог "
      "хэрхэн зохицуулах нь зүйтэй вэ?")
Q2 = ("Соёлын салбарын төсвийн хөрөнгө оруулалт хот, хөдөөгийн иргэдэд тэгш хүртээмжтэй хүрч байгаа эсэхийг "
      "хэрхэн тодорхойлох вэ?")
Q3 = ("Соёлын өвийг хамгаалах чиглэлээр төсөвлөсөн хөрөнгө оруулалт хангалтгүй байвал урт хугацаанд ямар эрсдэл "
      "үүсэх вэ?")
Q4 = ("Соёлын байгууллагын барилга ашиглалтад орсны дараа үйл ажиллагаа нь тогтвортой үргэлжлэхэд ямар хүчин "
      "зүйлс нөлөөлөх вэ?")
Q5 = ("Соёлын салбарын хөрөнгө оруулалтыг боловсрол, аялал жуулчлал болон орон нутгийн хөгжлийн бодлоготой "
      "уялдуулах нь ямар давуу талтай вэ?")


def test_how_much_is_a_word_not_the_ending_of_a_verb():
    # "үргэлжлэхэд", "хэрэгжүүлэхэд" end in "-хэд": not "хэд вэ?" (Q4 went to the project table)
    assert _NUMBER_REQUEST.search("үйл ажиллагаа нь тогтвортой үргэлжлэхэд нөлөөлөх") is None
    assert _NUMBER_REQUEST.search("төсөл хэрэгжүүлэхэд нөлөөлөх") is None
    assert _NUMBER_REQUEST.search("Яамны төсөв хэд вэ?")
    assert _NUMBER_REQUEST.search("хэдэн төсөл байна")


@pytest.mark.parametrize("question", [Q1, Q3, Q4, Q5])
def test_judgement_questions_search_documents_as_policy_questions(question):
    route = route_question(question)
    assert (route.kind, route.dataset, route.analysis) == ("rag", None, True)


def test_city_and_countryside_question_gets_the_split_and_the_law():
    route = route_question(Q2)
    assert (route.kind, route.dataset, route.analysis) == ("mixed", "investment_by_place", True)
    assert route_question("Хөрөнгө оруулалт аймгаар хэрхэн хуваарилагдсан бэ?").dataset == "investment_by_place"
    # a soum's culture centre keeps its own template
    assert route_question("Булган аймгийн Бугат суманд соёлын төв барихаар төсөвлөсөн үү?").dataset == "local_center"


@pytest.fixture
def annexes(tmp_path):
    with closing(db.connect(tmp_path / "index.sqlite3")) as connection:
        rows = [  # (sector, place, amount in million, year, status)
            ("Соёл", "Улаанбаатар", 300, 2026, AMENDMENT_STATUS),
            ("Соёл", "Завхан", 500, 2026, AMENDMENT_STATUS),
            ("Соёл", "Увс", 100, 2026, AMENDMENT_STATUS),
            ("Соёл", "Улсын хэмжээнд", 100, 2026, AMENDMENT_STATUS),
            ("Спорт", "Улаанбаатар", 900, 2026, AMENDMENT_STATUS),
            ("Соёл", "Улаанбаатар", 700, 2027, STATUS),
        ]
        for n, (sector, place, million, year, status) in enumerate(rows, 1):
            connection.execute(
                "INSERT INTO investments (csv_row,record_type,sector,project_id,project_name,province_or_city,"
                "soum_or_district,annual_funding_100th_mnt,source_url,source_status,kind,source_page,fiscal_year,"
                "budget_status) VALUES (?,'project',?,?,'Соёлын төвийн барилга',?,'',?,'https://example.org/annex',"
                "'эх','Барилга байгууламж',?,?,?)",
                (n, sector, f"УТ24000000{n:02d}", place, million * 10**8, 20 + n, year, status))
        connection.commit()
        yield connection


def test_split_by_place_keeps_each_annex_apart(annexes):
    result = answer_sql(annexes, "investment_by_place", Q2)
    first, second = result.summary.split("\n\n")[:2]
    assert "2026 оны" in first and "1.0 тэрбум" in first  # culture only: the sport project is left out
    assert "Улаанбаатар: 1 төсөл, 300.0 сая төгрөг (30.0%)" in first
    assert "Аймгууд: 2 төсөл, 2 аймагт, 600.0 сая төгрөг (60.0%)" in first
    assert "Улсын хэмжээний, бүсийн: 1 төсөл, 100.0 сая төгрөг (10.0%)" in first
    assert "2027 оны" in second and "700.0 сая" in second  # never added to 2026
    assert "бодит зарцуулалт биш" in result.summary and "хүн амын тоо" in result.summary
    assert len(result.source_lines) == 2
    assert "одоогийн санд алга" not in result.text  # a mixed answer would otherwise hide the table
    assert template_of(annexes, "investment_by_place", Q2) == "project_metrics"


def test_split_by_place_for_a_named_year_and_no_rows(annexes):
    assert "2027" not in answer_sql(annexes, "investment_by_place", "2026 онд соёлын хөрөнгө оруулалт аймгаар").summary
    assert answer_sql(annexes, "investment_by_place", "2025 онд соёлын хөрөнгө оруулалт аймгаар").text.startswith(
        "Энэ талаарх мэдээлэл одоогийн санд алга")


def _chunk(chunk_id, body, score):
    return RetrievedChunk(chunk_id, body, {}, score)


def test_a_provision_and_its_parts_fill_one_place():
    parent = _chunk("LEGAL-heritage:41.1", "41.1.Санхүүжүүлнэ:\n41.1.1.улсын төсөв;\n41.1.2.орон нутгийн төсөв;", 0.70)
    scored = [_chunk("LEGAL-heritage:41.1.1", "41.1.1.улсын төсөв;", 0.80), parent,
              _chunk("LEGAL-heritage:41.1.2", "41.1.2.орон  нутгийн төсөв;", 0.65),
              _chunk("LEGAL-culture:32.6", "32.6.Хандивт татварын хөнгөлөлт.", 0.60),
              _chunk("AUD-01", "Аудитын арга, аргачлал.", 0.55)]
    found, rest = _distinct(scored, 3)
    assert [c.chunk_id for c in found] == ["LEGAL-heritage:41.1", "LEGAL-culture:32.6", "AUD-01"]
    assert found[0].score == 0.80  # the longer text takes the place of the better match
    assert rest == []


def test_policy_question_gets_two_provisions():
    found = [_chunk("AUD-01", "Аудитын хууль эрх зүйн үндэслэл.", 0.76), _chunk("AUD-02", "Аудит 2.", 0.75),
             _chunk("LEGAL-budget:29.1", "29.1.Хөрөнгө оруулалт.", 0.74), _chunk("AUD-03", "Аудит 3.", 0.73),
             _chunk("AUD-04", "Аудит 4.", 0.72)]
    rest = [_chunk("LEGAL-budget:28.10", "28.10.Хөтөлбөр.", 0.71), _chunk("LEGAL-culture:32.3", "32.3.Зардал.", 0.70)]
    chosen = _with_provisions(found, rest, 5, 0.22)
    assert [c.chunk_id for c in chosen] == ["AUD-01", "AUD-02", "LEGAL-budget:29.1", "AUD-03", "LEGAL-budget:28.10"]
    assert _with_provisions(found, [_chunk("LEGAL-x", "Сул.", 0.1)], 5, 0.22) == found  # below the minimum


def test_local_government_level_is_not_a_local_body():
    assert not _ASKS_LOCAL.search("орон нутгийн хөгжлийн бодлоготой уялдуулах")
    assert not _ASKS_LOCAL.search("улсын болон орон нутгийн төсвийн оролцоо")
    assert _ASKS_LOCAL.search("орон нутгийн соёлын байгууллагын аудит")
    assert _ASKS_LOCAL.search("Дорнод аймгийн номын сан")


def test_policy_prompt_asks_for_the_covered_part_and_names_the_rest():
    prompt = evidence_prompt(Q5, [("C1", "3.3.6.15.Соёлыг аялал жуулчлалтай хослуулан хөгжүүлнэ.")], analysis=True)
    assert "зарим хэсэгт л хариулж байвал" in prompt and "огт хамааралгүй үед" in prompt
    assert "зарим хэсэгт" not in evidence_prompt(Q5, [("C1", "x")])


def test_place_question_with_criteria_keeps_table_and_prepared_policy_text(annexes):
    from budget_rag.answer import answer_layers
    from budget_rag.config import Settings

    # the three provisions the prepared answer cites (policy_analysis.ANSWERS, "хүртээмж … шалгуур")
    for chunk_id, section in (("LEGAL-culture:a", "5.1.6"), ("LEGAL-culture:b", "32.1"), ("LEGAL-budget:c", "29.2")):
        annexes.execute("INSERT INTO evidence_chunks VALUES (?, ?, '', ?, x'', 'none')",
                        (chunk_id, f"{section}.заалт", f'{{"page_or_section": "{section}"}}'))
    settings = Settings("gemini", "none", "none", "", None, None, 5, 20)
    answer, route = answer_layers(annexes, settings, "Соёлын хөрөнгө оруулалтыг аймгаар хуваарилахдаа хүртээмжийн "
                                                     "ямар шалгуур ашиглах вэ?")
    assert route.dataset == "investment_by_place"
    assert "Улаанбаатар: 1 төсөл" in answer.short and "**Баримтын тайлбар**" in answer.short
    assert "Үйлчлэх хүн амын тоо" in answer.short  # the prepared policy text


def test_split_by_place_per_person_with_population(annexes):
    rows = [("Улсын дүн", "all", 3000), ("Улсын дүн", "urban", 2000), ("Улсын дүн", "rural", 1000),
            ("Улаанбаатар", "all", 1500), ("Завхан", "all", 1000), ("Увс", "all", 400), ("Говьсүмбэр", "all", 100)]
    annexes.executemany("INSERT INTO population VALUES (2025, ?, ?, ?, '2025-04-13', 'https://example.org/nso')", rows)
    result = answer_sql(annexes, "investment_by_place", "2026 онд соёлын хөрөнгө оруулалт аймгаар")
    # Ulaanbaatar 300M / 1,500 people, the aimags 600M / 1,500 people (all three aimags, one without a project)
    assert "Улаанбаатар: 1 төсөл, 300.0 сая төгрөг (30.0%), нэг хүнд 200,000 төгрөг" in result.summary
    assert "нэг хүнд 400,000 төгрөг" in result.summary and "Төсөлгүй аймаг: 1" in result.summary
    assert "66.7% нь хотод" in result.summary and "2025 оны хүн амаар" in result.summary
    assert "Завхан: 500,000,000.00 төгрөг, хүн ам 1,000, нэг хүнд 500,000 төгрөг" in result.text
    assert "Төсөлгүй аймаг (1): Говьсүмбэр" in result.text
    assert "DT_NSO_0300_004V1" in result.source_lines[-1]
