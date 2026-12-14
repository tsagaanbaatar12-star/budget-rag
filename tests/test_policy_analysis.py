import json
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
