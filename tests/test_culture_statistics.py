from contextlib import closing

from budget_rag import culture_statistics as stats, db
from budget_rag.answer import NO_INFO, answer_layers
from budget_rag.config import Settings


SETTINGS = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 10)


def test_annual_change_is_computed_with_sources_and_scope(tmp_path, monkeypatch):
    p = tmp_path / "annual.csv"
    p.write_text(
        "year,scope,metric,visits,page,source_url\n"
        "2024,Улсын дүн,museum,100,2,https://mocsty.gov.mn/uploads/a.pdf\n"
        "2025,Улсын дүн,museum,125,2,https://mocsty.gov.mn/uploads/b.pdf\n"
        "2025,Улсын дүн,museum_abroad,25,2,https://mocsty.gov.mn/uploads/b.pdf\n", encoding="utf8",
    )
    monkeypatch.setattr(stats, "FILE", p)
    with closing(db.connect(tmp_path / "index.sqlite3")) as conn:
        with conn:
            assert stats.load_statistics(conn) == (3, True)
            assert stats.load_statistics(conn) == (3, False)
        result, route = answer_layers(conn, SETTINGS, "Улсын хэмжээнд 2024, 2025 онд музейн үзэгчдийн тоо хэд вэ?")
        assert route.dataset == "culture_statistics"
        assert "125" in result.short and "+25.0%" in result.short
        assert "гадаад дахь нүүдлийн үйлчилгээний 25" in result.short
        assert any("b.pdf#page=2" in source for source in result.sources)
        result, _ = answer_layers(conn, SETTINGS, "Улсын хэмжээнд 2027 онд музейн үзэгчдийн тоо хэд вэ?")
        assert result.short == NO_INFO
        result, _ = answer_layers(conn, SETTINGS, "Улсын хэмжээнд Байгалийн түүхийн музейн үзэгчдийн тоо хэд вэ?")
        assert result.short == NO_INFO


def test_project_effect_keeps_the_unknown_answer_with_sector_context(tmp_path):
    with closing(db.connect(tmp_path / "index.sqlite3")) as conn:
        for year, visits in [(2024, 100), (2025, 125)]:
            for metric in ("museum", "center", "arts"):
                conn.execute(
                    "INSERT INTO culture_statistics VALUES (?, ?, ?, ?, ?, ?)",
                    (year, stats.NATIONAL, metric, visits, 2, "https://mocsty.gov.mn/uploads/a.pdf"),
                )
        question = "Шинээр баригдсан соёлын төв, театр, музей ашиглалтад орсноос хойш соёлын үйлчилгээ авах боломж хэр хэмжээгээр нэмэгдсэн бэ?"
        answer, route = answer_layers(conn, SETTINGS, question)
        assert route.dataset == "impact" and answer.short == NO_INFO
        assert "Салбарын өөрчлөлтийн баримжаа" in answer.details
        assert "+25.0%" in answer.details and "a.pdf#page=2" in answer.details
        assert "өмнөх ба дараах ижил хугацааны" in answer.details
