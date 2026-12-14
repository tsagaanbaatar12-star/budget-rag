"""Investment-annex parts tagged with their governor (H16, 2026-12-14)."""
from budget_rag import answer
from budget_rag.config import Settings
from budget_rag.generation import OTHER_GOVERNOR, evidence_prompt
from budget_rag.ingestion import annex_headings, tag_governors
from budget_rag.retrieval import RetrievedChunk, names_governor, only_other_governors, other_governors

OURS = "СОЁЛ, СПОРТ, АЯЛАЛ ЖУУЛЧЛАЛ, ЗАЛУУЧУУДЫН САЙД"
ROAD = "ЗАМ, ТЭЭВРИЙН САЙД"


def _part(page, part, body, kind="capital_investment_annex_pre_enactment"):
    return {"source_id": "INV-01", "page_or_section": f"PDF page {page}", "content_type": kind,
            "_chunk_id": f"INV-01-P{page:04d}::part{part}", "_body": body, "document_title": "Хавсралт"}


def test_headings_with_totals_and_on_two_lines():
    text = ("сая төгрөг\nАнхны  Сүүлийн  2026 онд\nУТ2002800921 Нисэх буудлын барилга 2020 2026  5,000.0  1,359.6\n"
            "СОЁЛ, СПОРТ, АЯЛАЛ ЖУУЛЧЛАЛ,\nЗАЛУУЧУУДЫН САЙД   868,682.9 148,791.6\nI. Барилга байгууламж  3,866.3")
    headings, rows_before = annex_headings(text)
    assert headings == [OURS] and rows_before  # the airport row belongs to the governor before
    assert annex_headings(f"{ROAD}  70,812.6 22,203.7\nТээвэр  70,812.6") == ([ROAD], False)


def test_parts_follow_page_order_and_carry_the_governor_over():
    parts = [_part(21, 10, "УТ2401300895 Соёмбо цогцолбор 2024 2026  2,166.3  852.1"),
             _part(21, 2, f"Гүүр 2026 2027  3,012.8  1,202.5\n{OURS}  868,682.9 148,791.6"),
             _part(20, 1, f"{ROAD}  70,812.6 22,203.7\nГүүр 2026 2027  3,012.8  1,202.5"),
             _part(21, 1, "Гүүр 2026 2027  4,717.2  1,765.3"),
             {"source_id": "INV-CURRENT", "content_type": "derived_investment_annex_row", "_chunk_id": "X", "_body": ""}]
    tag_governors(parts)
    tags = {part["_chunk_id"]: part.get("governors") for part in parts}
    assert tags["INV-01-P0020::part1"] == [ROAD] and tags["INV-01-P0021::part1"] == [ROAD]
    assert tags["INV-01-P0021::part2"] == [ROAD, OURS]
    assert tags["INV-01-P0021::part10"] == [OURS]  # part10 after part2, not after part1
    assert tags["X"] is None


def test_the_drafts_title_from_its_first_lines_is_replaced():
    part = _part(1, 1, f"{ROAD}  1.0  1.0", kind="superseded_draft_investment_annex")
    tag_governors([part])
    assert part["document_title"] == "2026 оны төсвийн хөрөнгө оруулалтын хавсралтын өмнөх төсөл"


def test_other_governors_and_named_governor():
    assert only_other_governors({"governors": [ROAD]}) and not only_other_governors({"governors": [ROAD, OURS]})
    assert not only_other_governors({}) and other_governors({"governors": [ROAD, OURS]}) == ["Зам, тээврийн сайд"]
    assert names_governor("Зам тээврийн яамны гүүр", ROAD)
    assert not names_governor("Шинэ нисэх онгоцны буудал хэзээ дуусах вэ?", ROAD)
    assert not names_governor("Засгийн газрын хөрөнгө оруулалт", ROAD)


ROAD_PART = RetrievedChunk("INV-01-P0020::part1", "Чойбалсан нисэх буудал 2026 2028",
                           {"document_title": "Хавсралт", "page_or_section": "PDF page 20", "governors": [ROAD]}, 0.7)
GEMINI = Settings(embedding_provider="local", embedding_model="e5", llm_provider="gemini",
                  llm_model="gemini-3.5-flash-lite", gemini_api_key="test-key", openai_api_key=None,
                  top_k=5, timeout_seconds=5)


def test_sources_and_the_models_text_name_the_other_governor():
    label = answer._source_label(ROAD_PART, 1)
    assert "өөр ТЕЗ-ийн хөрөнгө оруулалтын төсөл: Зам, тээврийн сайд — яамны төсөвт хамаарахгүй" in label
    text = answer._evidence_text(ROAD_PART)
    assert OTHER_GOVERNOR in text
    assert "нэрээрээ байхгүй" in evidence_prompt("асуулт", [("C", text)])
    assert "нэрээрээ байхгүй" not in evidence_prompt("асуулт", [("C", "Соёлын тухай хууль")])


def test_only_other_governors_found_is_said_first(monkeypatch):
    monkeypatch.setattr(answer, "generate", lambda settings, prompt: "Чойбалсан 2026–2028 [E1].")
    layers = answer._rag_layers("Нисэх буудал хэзээ дуусах вэ?", [ROAD_PART], GEMINI, verbose=False)
    assert layers.short.startswith("Олдсон баримтууд бүгд өөр ТЕЗ-ийн хөрөнгө оруулалтын төсөл")
    named = answer._rag_layers("Зам тээврийн сайдын нисэх буудал", [ROAD_PART], GEMINI, verbose=False)
    assert named.short.startswith("Чойбалсан")  # asked about that governor: no need to say it
