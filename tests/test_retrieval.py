import json

import numpy as np

from budget_rag.answer import unknown_words
from budget_rag.db import connect
from budget_rag.ingestion import chunk_header
from budget_rag.retrieval import expand_query, retrieve
from budget_rag.transliteration import Vocabulary


class FakeEmbedder:
    model_id = "fake"

    def query(self, text):
        self.asked = text
        return np.array([1.0, 0.0], dtype=np.float32)


def chunk(chunk_id, similarity, body="", source=None, place="p.1"):
    vector = np.array([similarity, (1 - similarity ** 2) ** 0.5], dtype=np.float32)
    metadata = {"source_id": source or chunk_id.split("::")[0], "page_or_section": place}
    return (chunk_id, body or chunk_id, body or chunk_id, json.dumps(metadata), vector.tobytes(), "fake")


def index(tmp_path, rows):
    connection = connect(tmp_path / "i.sqlite3")
    connection.executemany("INSERT INTO evidence_chunks(chunk_id, body, search_text, metadata_json, embedding, "
                           "embedding_model) VALUES (?, ?, ?, ?, ?, ?)", rows)
    return connection


ROWS = [
    chunk("AUD-90::part1", 0.83, "Хамрагдсан байгууллага: Дорнод аймгийн музей", place="PDF page 1"),
    chunk("AUD-90::part2", 0.82, place="PDF page 5"),
    chunk("AUD-91::part1", 0.80, place="3.5.2"),
    chunk("AUD-91::part2", 0.60, place="3.5.2"),   # the same section, far down on its own
    chunk("LAW-02", 0.79),
    chunk("LAW-03", 0.78),
    chunk("LAW-04", 0.77),
]


def test_aimag_audits_go_down_for_ministry_questions_and_the_best_chunks_section_follows_it(tmp_path):
    connection = index(tmp_path, ROWS)
    found = retrieve(connection, FakeEmbedder(), "Яамны гүйцэтгэл ямар байна вэ?", top_k=4)
    # 0.83 and 0.82 similar, but an aimag's audit (-0.05) falls below 0.79-0.77; the 4th result gives way
    assert [c.chunk_id for c in found] == ["AUD-91::part1", "AUD-91::part2", "LAW-02", "LAW-03"]
    everything = retrieve(connection, FakeEmbedder(), "Яамны гүйцэтгэл ямар байна вэ?", top_k=7)
    assert [c.local for c in everything if c.chunk_id.startswith("AUD-90")] == [True, True]


def test_a_question_about_an_aimag_gets_its_audits_first(tmp_path):
    found = retrieve(index(tmp_path, ROWS), FakeEmbedder(), "Дорнод аймгийн музейн аудит", top_k=3)
    assert [c.chunk_id for c in found][:2] == ["AUD-90::part1", "AUD-90::part2"]


def test_the_ministrys_budget_is_searched_with_the_documents_words_too():
    assert "Төсвийн ерөнхийлөн захирагчийн төсөв" in expand_query("Яамны 2025 оны төсөв яагаад бүрэн зарцуулагдаагүй вэ?")
    assert "төсвийн гүйцэтгэл" in expand_query("Яамны 2025 оны төсөв яагаад бүрэн зарцуулагдаагүй вэ?")
    assert expand_query("Сангийн яамны төсөв") == "Сангийн яамны төсөв"
    assert expand_query("Нүүдэлчин наадам") == "Нүүдэлчин наадам"


def test_a_word_no_document_uses_is_named_but_verbs_and_inflections_are_not():
    vocabulary = Vocabulary(["Улаанбаатар хотын төсвийн төсөл дуусгах хийх тамирчин"])
    assert unknown_words("Улаанбаатарын метроны төсөл хэзээ дуусах вэ?", vocabulary) == ["метроны"]
    assert unknown_words("Яагаад тодотгол хийдэг вэ?", vocabulary) == ["тодотгол"]
    assert unknown_words("Тамирчдын төсвийг хэн хийдэг вэ?", vocabulary) == []


def test_chunk_header_names_the_document_period_and_place():
    entry = {"document_title": "САГ-2026/17  ТЕЗ", "fiscal_period": "2025", "page_or_section": "p.21"}
    assert chunk_header(entry) == "САГ-2026/17 ТЕЗ | 2025 | p.21"
    assert chunk_header({"document_title": "Хууль"}) == "Хууль"
