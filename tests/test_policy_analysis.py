import json

import pytest
from contextlib import closing

from budget_rag import answer, db
from budget_rag.config import Settings
from budget_rag.retrieval import RetrievedChunk


SETTINGS = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 20)
ALLOCATION = "Соёлын хөрөнгө оруулалтыг хүн амын тоо, үйлчилгээний хүртээмжтэй уялдуулж хуваарилах ямар шалгуур хэрэгтэй вэ?"


def test_policy_recommendation_cites_provisions_and_keeps_advice_separate(tmp_path):
    with closing(db.connect(tmp_path / "test.sqlite3")) as conn:
        for name, clause in [("culture", "5.1.6"), ("culture", "32.1"), ("budget", "29.2")]:
            metadata = {
                "source_id": f"LEGAL-{name}",
                "document_title": "Хуулийн жишээ",
                "page_or_section": f"{clause} · Заалт",
                "source_url": "https://legalinfo.mn/example",
            }
            conn.execute(
                "INSERT INTO evidence_chunks VALUES (?, ?, ?, ?, ?, ?)",
                (f"LEGAL-{name}:{clause}", f"{clause}. Заалтын эх", "", json.dumps(metadata),
                 b"", SETTINGS.embedding_model),
            )
        response, route = answer.answer_layers(conn, SETTINGS, ALLOCATION)
        assert route.analysis
        facts, advice = response.short.split("**Санал**")
        assert all(f"[E{i}]" in facts for i in (1, 2, 3))
        assert "зорчих хугацаа" in advice and "%" not in advice
        assert all(clause in source for clause, source in zip(("5.1.6", "32.1", "29.2"), response.sources))
        conn.execute("DELETE FROM evidence_chunks WHERE chunk_id='LEGAL-budget:29.2'")
        assert answer.find_policy_answer(conn, ALLOCATION) is None


def test_policy_generation_falls_back_when_llm_cites_an_unknown_source(monkeypatch):
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 20)
    chunk = RetrievedChunk("x", "Баримт", {"source_url": "https://legalinfo.mn/example"}, 1.0)
    monkeypatch.setattr(answer, "generate", lambda *args: "Таамагласан дүн [E9]")
    response = answer._rag_layers("Ямар арга хэмжээ хэрэгтэй вэ?", [chunk], settings, False, analysis=True)
    assert not response.written_by
    assert "Таамагласан дүн" not in response.short and "[E1] Баримт" in response.short


@pytest.mark.parametrize("question,claim,refs", [
    ("Шилэн дансанд цалингийн гүйлгээ харагдахгүй байна. Яагаад?", "цалингийн зардлыг хасахаар", [["10497","6.4.5"],["10497","6.1.2"]]),
    ("Шинэ соёлын төв барьсны дараа жил бүр ямар зардал гарах вэ?", "ашиглалтын урсгал зардал", [["12254","29.2"]]),
    ("Хоёр сум хоёулаа соёлын төв хүссэн бол алийг нь түрүүлж санхүүжүүлэхээ яаж шийдэх вэ?", "тэгш, хүртээмжтэй", [["16230709374521","5.1.6"],["16230709374521","32.1"],["12254","29.2"]]),
    ("Соёлын төв тасалбар зарж, ивээн тэтгэгчээс мөнгө авбал улсын төсвөөс өгөх мөнгийг нь багасгах уу?", "Төрийн өмчит", [["16230709374521","32.4"],["16230709374521","32.2"]]),
    ("Барилгын төсөв анхны тооцооноос огцом өссөн бол иргэн ямар баримтыг эхэлж шалгаж болох вэ?", "анхны батлагдсан зураг төсөв", [["12254","29.4"],["12254","29.7"],["12254","29.8"]]),
    ("Шилэн дансны жагсаалтад цалингийн гүйлгээ яагаад байхгүй вэ?", "цалингийн зардлыг хасахаар", [["10497","6.4.5"],["10497","6.1.2"]]),
    ("Соёлын төв ашиглалтад орсны дараа ямар урсгал зардал гарах вэ?", "ашиглалтын урсгал зардал", [["12254","29.2"]]),
    ("Соёлын төв барих хүсэлттэй аймгуудыг санхүүжүүлэхдээ ямар шалгуураар эрэмбэлэх вэ?", "зорчих хугацаа", [["16230709374521","5.1.6"],["16230709374521","32.1"],["12254","29.2"]]),
    ("Музей өөрийн орлоготой бол төсвийн санхүүжилтийг бууруулах уу?", "багасгаж төлөвлөхийг", [["16230709374521","32.4"],["16230709374521","32.2"]]),
    ("Барилгын төсөв өссөн бол ямар баримт шалгах вэ?", "гэрээний нэмэлт өөрчлөлт", [["12254","29.4"],["12254","29.7"],["12254","29.8"]]),
])
def test_direct_policy_questions_return_the_exact_law_citations(tmp_path, question, claim, refs):
    documents = {"10497": "glass", "12254": "budget", "16230709374521": "culture"}
    with closing(db.connect(tmp_path / "law.sqlite3")) as conn:
        for law_id, clause in refs:
            name = documents[law_id]
            conn.execute(
                "INSERT INTO evidence_chunks VALUES (?, ?, ?, ?, ?, ?)",
                (f"LEGAL-{name}:{clause}", f"{clause}. Заалтын эх текст.", "", json.dumps({
                    "document_title": name, "page_or_section": f"{clause} · Заалт",
                    "source_url": f"https://legalinfo.mn/mn/detail?lawId={law_id}",
                }), b"", SETTINGS.embedding_model),
            )
        response, route = answer.answer_layers(conn, SETTINGS, question)
        assert (route.kind, route.dataset, route.analysis) == ("rag", "policy_analysis", True)
        assert claim in response.short
        assert len(response.sources) == len(refs)
        for i, (law_id, clause) in enumerate(refs, 1):
            assert f"[E{i}]" in response.short
            assert any(f"[E{i}]" in line and f"{clause} ·" in line and law_id in line for line in response.sources)
            assert f"{clause}. Заалтын эх текст." in response.details

        conn.execute("DELETE FROM evidence_chunks")
        missing, _ = answer.answer_layers(conn, SETTINGS, question)
        assert missing.short == answer.NO_INFO
        assert not missing.sources


def test_direct_policy_does_not_capture_numeric_spending():
    question = "Соёлын төвийн ашиглалтын зардал 2025 онд хэдэн төгрөг байсан бэ?"
    assert answer.route_question(question).dataset != "policy_analysis"
