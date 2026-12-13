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


def test_ranking_by_meaning_alone_ignores_shared_words(tmp_path):
    rows = [chunk("A", 0.70, "театрын барилга засвар"), chunk("B", 0.75, "өөр сэдэв")]
    connection = index(tmp_path, rows)
    question = "театрын барилга засвар"
    assert retrieve(connection, FakeEmbedder(), question, top_k=2)[0].chunk_id == "A"  # words lift A
    assert retrieve(connection, FakeEmbedder(), question, top_k=2, lexical_weight=0.0)[0].chunk_id == "B"


def test_search_scores_give_the_gold_rank_hits_and_mrr(tmp_path, monkeypatch):
    from budget_rag import embeddings, evaluation

    connection = index(tmp_path, [chunk("AUD-01-P0001", 0.9), chunk("AUD-02-P0003::part1", 0.8),
                                  chunk("LAW-02", 0.7)])
    monkeypatch.setattr(embeddings, "create_embedder", lambda settings: FakeEmbedder())
    questions = [("R1", "асуулт нэг", ("AUD-01",)), ("R2", "асуулт хоёр", ("AUD-02-P0003",)),
                 ("R3", "асуулт гурав", ("EXT-01",))]
    scores = evaluation.retrieval_scores(connection, None, questions=questions)
    assert scores["dense"]["ranks"] == {"R1": 1, "R2": 2, "R3": None}
    assert (scores["dense"]["hit1"], scores["dense"]["hit5"]) == (1 / 3, 2 / 3)
    assert scores["dense"]["mrr"] == (1 + 1 / 2) / 3


def test_the_free_tier_limit_is_waited_out_then_given_up():
    from budget_rag.embeddings import RateLimited, _with_retry

    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RateLimited("HTTP 429")
        return "vector"

    assert _with_retry(flaky, waits=(0, 0)) == "vector" and len(calls) == 3
    calls.clear()
    try:
        _with_retry(lambda: (_ for _ in ()).throw(RateLimited("HTTP 429")), waits=(0,))
    except RateLimited:
        pass
    else:
        raise AssertionError("RateLimited expected")


def test_reembed_saves_each_batch_and_goes_on_when_run_again(tmp_path, monkeypatch):
    from budget_rag import ingestion

    connection = index(tmp_path, [chunk(f"DOC-{n}", 0.5) for n in range(5)])
    calls = []

    class DailyLimited:
        model_id = "new-model"

        def documents(self, texts):
            calls.append(len(texts))
            if len(calls) == 2:
                raise RuntimeError("өдрийн үнэгүй хязгаар дууслаа")
            return [np.array([0.0, 1.0], dtype=np.float32) for _ in texts]

    monkeypatch.setattr(ingestion, "create_embedder", lambda settings: DailyLimited())
    settings = type("S", (), {"embedding_model": "new-model"})()
    messages = []
    assert ingestion.reembed(connection, settings, batch=2, report=messages.append) == (2, 3)
    assert "Зогслоо (2 хийгдэж, 3 үлдэв)" in messages[0]
    models = dict(connection.execute("SELECT chunk_id, embedding_model FROM evidence_chunks"))
    assert sorted(models.values()) == ["fake", "fake", "fake", "new-model", "new-model"]
    assert ingestion.reembed(connection, settings, batch=2, report=messages.append) == (3, 0)
    assert {model for (model,) in connection.execute("SELECT embedding_model FROM evidence_chunks")} == {"new-model"}


def test_the_daily_quota_is_said_at_once_not_waited_for(monkeypatch):
    import io
    import urllib.error

    from budget_rag import embeddings

    body = b'{"error": {"message": "Quota exceeded", "details": [{"violations": [{"quotaId": "EmbedContentRequestsPerDayPerUserPerProjectPerModel-FreeTier"}]}]}}'

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, io.BytesIO(body))

    monkeypatch.setattr(embeddings.urllib.request, "urlopen", refuse)
    try:
        embeddings._post_json("https://example.test", {}, {}, 5)
    except embeddings.RateLimited:
        raise AssertionError("a daily limit must not be retried")
    except RuntimeError as error:
        assert "өдрийн үнэгүй хязгаар" in str(error)


class BrokenEmbedder(FakeEmbedder):
    def query(self, text):
        raise RuntimeError("Embedding API HTTP 503: unavailable")


def test_a_failed_question_embedding_ranks_by_words_instead_of_failing(tmp_path):
    rows = [chunk("A", 0.70, "театрын барилга засвар"), chunk("B", 0.95, "өөр сэдэв")]
    found = retrieve(index(tmp_path, rows), BrokenEmbedder(), "театрын барилга засвар", top_k=2)
    assert [item.chunk_id for item in found] == ["A"]  # B shares no word; its meaning score is not used


def test_an_index_made_with_another_model_is_said_not_answered_empty(tmp_path):
    class OtherModel(FakeEmbedder):
        model_id = "gemini-embedding-001"

    try:
        retrieve(index(tmp_path, ROWS), OtherModel(), "Яамны гүйцэтгэл", top_k=3)
    except RuntimeError as error:
        assert "fake" in str(error) and "EMBEDDING_PROVIDER" in str(error)
    else:
        raise AssertionError("a model mismatch must be reported")


def test_a_question_embedding_is_tried_once_with_a_short_timeout(monkeypatch):
    from budget_rag import embeddings

    calls = []

    def busy(url, payload, headers, timeout):
        calls.append(timeout)
        raise embeddings.RateLimited("Embedding API HTTP 429: per minute")

    monkeypatch.setattr(embeddings, "_post_json", busy)
    embedder = embeddings.GeminiEmbedder.__new__(embeddings.GeminiEmbedder)
    embedder.model_id, embedder.api_key, embedder.timeout = "gemini-embedding-001", "test", 60
    try:
        embedder.query("төсөв")
    except embeddings.RateLimited:
        pass
    assert calls == [embeddings.QUERY_TIMEOUT]


def test_the_answer_says_when_documents_were_found_by_words_only(tmp_path, monkeypatch):
    from budget_rag import answer
    from budget_rag.config import Settings
    from budget_rag.retrieval import WORDS_ONLY_NOTE

    connection = index(tmp_path, [chunk("A", 0.70, "театрын барилгын засварын аудит")])
    monkeypatch.setattr(answer, "create_embedder", lambda settings: BrokenEmbedder())
    monkeypatch.setenv("LLM_PROVIDER", "none")
    layers, _ = answer._layers(connection, Settings.load(), "Театрын барилгын засварын аудит юу гэсэн бэ?", False)
    assert layers.short.endswith(WORDS_ONLY_NOTE)


def test_the_web_app_reads_questions_with_the_model_the_index_was_made_with(tmp_path, monkeypatch):
    from budget_rag import webapp

    row = chunk("A", 0.9)
    index(tmp_path, [(*row[:5], "gemini-embedding-001")]).commit()
    for name in ("EMBEDDING_PROVIDER", "EMBEDDING_MODEL"):  # setenv first, so pytest removes what the app sets
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    webapp.follow_index_embedding(tmp_path / "i.sqlite3")
    assert (webapp.os.environ["EMBEDDING_PROVIDER"], webapp.os.environ["EMBEDDING_MODEL"]) == ("gemini", "gemini-embedding-001")
    monkeypatch.setenv("EMBEDDING_MODEL", "intfloat/multilingual-e5-small")  # a setting in the Secrets wins
    webapp.follow_index_embedding(tmp_path / "i.sqlite3")
    assert webapp.os.environ["EMBEDDING_MODEL"] == "intfloat/multilingual-e5-small"
    webapp.follow_index_embedding(tmp_path / "missing.sqlite3")  # no index: nothing to follow, no error


def test_ingest_embeds_only_new_or_changed_chunks(tmp_path, monkeypatch):
    from budget_rag import ingestion

    corpus = tmp_path / "corpus.jsonl"

    def write(texts):
        corpus.write_text("\n".join(json.dumps({"chunk_id": f"DOC-{n}", "original_text": text, "document_title": "Т"},
                                               ensure_ascii=False) for n, text in enumerate(texts)), encoding="utf-8")

    embedded = []

    class Counting:
        model_id = "fake"

        def documents(self, texts):
            embedded.append(list(texts))
            return [np.array([1.0, 0.0], dtype=np.float32) for _ in texts]

    monkeypatch.setattr(ingestion, "CORPUS", corpus)
    monkeypatch.setattr(ingestion, "create_embedder", lambda settings: Counting())
    settings = type("S", (), {"embedding_model": "fake"})()
    connection = connect(tmp_path / "i.sqlite3")
    write(["Театрын засвар", "Музейн төсөв"])
    ingestion._load_corpus(connection, settings, None)
    write(["Театрын засвар", "Музейн төсөв шинэ", "Спортын ордон"])
    assert ingestion._load_corpus(connection, settings, None) == (3, True)
    assert [len(batch) for batch in embedded] == [2, 2]  # the unchanged chunk kept its vector
    assert ingestion._load_corpus(connection, settings, None) == (3, False)  # nothing changed: nothing embedded


def test_question_modifiers_do_not_prevent_retrieval(tmp_path, monkeypatch):
    from budget_rag import answer
    from budget_rag.config import Settings

    connection = index(tmp_path, [chunk("AUD-01", 0.8, "Төсвийн ил тод байдлыг хангах зөвлөмж")])
    monkeypatch.setattr(answer, "create_embedder", lambda settings: BrokenEmbedder())
    settings = Settings("local", "fake", "none", "", None, None, 5, 5)
    question = "Төсвийн ил тод байдлыг хангахад ямар арга хэмжээ хамгийн чухал вэ?"
    result, route = answer.answer_layers(connection, settings, question)
    assert route.kind == "rag" and result.evidence == ("AUD-01",)
    assert unknown_words("найман чухал оновчтой", Vocabulary([])) == []


def test_number_words_match_digits_in_search(tmp_path):
    connection = index(tmp_path, [chunk("A", 0.8, "8 музей"), chunk("B", 0.9, "9 музей")])
    found = retrieve(connection, BrokenEmbedder(), "найман музей", top_k=1)
    assert found[0].chunk_id == "A"


def test_unrelated_project_hits_do_not_answer_a_missing_subject(tmp_path, monkeypatch):
    from budget_rag import answer
    from budget_rag.config import Settings

    connection = index(tmp_path, [chunk("INV-01", 0.9, "Улаанбаатарын театрын төсөл")])
    monkeypatch.setattr(answer, "create_embedder", lambda settings: FakeEmbedder())
    settings = Settings("local", "fake", "none", "", None, None, 5, 5)
    result, _ = answer.answer_layers(connection, settings, "Улаанбаатарын метроны төсөл хэзээ дуусах вэ?")
    assert result.short == answer.NO_INFO and not result.sources
