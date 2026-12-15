"""LLM wiring (generation.py, `llm-check`, the RAG fallback) without the network: HTTP is faked."""
import io
import json
import urllib.error

import pytest

from budget_rag import answer, cli, generation, webapp
from budget_rag.config import Settings
from budget_rag.generation import LlmError, generate
from budget_rag.retrieval import RetrievedChunk

GEMINI = Settings(embedding_provider="local", embedding_model="e5", llm_provider="gemini",
                  llm_model="gemini-3.5-flash-lite", gemini_api_key="test-key", openai_api_key=None,
                  top_k=5, timeout_seconds=5)


def fake_gemini(monkeypatch, response: dict) -> list[tuple]:
    calls: list[tuple] = []

    def _http_json(url, headers, timeout, payload=None):
        calls.append((url, headers, payload))
        return response

    monkeypatch.setattr(generation, "_http_json", _http_json)
    return calls


def test_gemini_answer_keeps_the_answer_not_the_thoughts(monkeypatch):
    calls = fake_gemini(monkeypatch, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": "эхлээд бодъё", "thought": True}, {"text": "Яамны төсөв 2026 онд батлагдсан [E1]."}]}}]})
    assert generate(GEMINI, "асуулт") == "Яамны төсөв 2026 онд батлагдсан [E1]."
    url, headers, payload = calls[0]
    assert url.endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert headers == {"x-goog-api-key": "test-key"}  # the key travels in a header, never in the URL
    assert "залуучуудын яамны" in payload["systemInstruction"]["parts"][0]["text"]


def test_gemini_text_parts_are_joined_as_one_text(monkeypatch):
    fake_gemini(monkeypatch, {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": "Тий"}, {"text": "м ээ, [E1]."}]}}]})
    assert generate(GEMINI, "асуулт") == "Тийм ээ, [E1]."  # a part may end inside a word (2026-12-14)


@pytest.mark.parametrize(("response", "reason"), [
    ({"promptFeedback": {"blockReason": "SAFETY"}}, "SAFETY"),
    ({"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}]}, "MAX_TOKENS"),
])
def test_blocked_or_empty_answers_raise_a_plain_message(monkeypatch, response, reason):
    fake_gemini(monkeypatch, response)
    with pytest.raises(LlmError, match=reason):
        generate(GEMINI, "асуулт")


def test_free_tier_limit_becomes_a_plain_mongolian_message(monkeypatch):
    def urlopen(request, timeout):
        body = io.BytesIO(json.dumps({"error": {"message": "Quota exceeded"}}).encode())
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, body)

    monkeypatch.setattr(generation.urllib.request, "urlopen", urlopen)
    with pytest.raises(LlmError, match=r"HTTP 429: үнэгүй хэрэглээний хязгаар .* \(Quota exceeded\)"):
        generate(GEMINI, "асуулт")


def test_missing_key_is_named():
    no_key = Settings(**{**GEMINI.__dict__, "gemini_api_key": None})
    with pytest.raises(LlmError, match="GEMINI_API_KEY"):
        generate(no_key, "асуулт")


CHUNK = RetrievedChunk("C1", "Яамны 2026 оны төсвийн танилцуулга.", {"document_title": "Танилцуулга"}, 0.9)


def test_rag_answer_says_the_llm_wrote_it(monkeypatch):
    monkeypatch.setattr(answer, "generate", lambda settings, prompt: "Яамны 2026 оны төсвийн танилцуулга [E1].")
    layers = answer._rag_layers("асуулт", [CHUNK], GEMINI, verbose=False)
    # the answer asks to check the sources; the model is named under the answer, not inside it (owner, 2026-12-10)
    assert layers.short == "Яамны 2026 оны төсвийн танилцуулга [E1].\n\nТа доорх эх сурвалжаас нягтална уу."
    assert layers.written_by == "gemini-3.5-flash-lite"
    assert webapp._how("rag", layers.written_by) == "Баримт бичгээс хайв, тайлбарыг хиймэл оюун бичив"
    assert layers.sources[0].startswith("[E1] Танилцуулга")
    assert "[E1] Яамны 2026 оны төсвийн танилцуулга." in layers.details  # the excerpt, folded


def test_rag_answer_falls_back_to_the_evidence_when_the_llm_fails(monkeypatch, caplog):
    def fail(settings, prompt):
        raise LlmError("HTTP 429: үнэгүй хэрэглээний хязгаар")

    monkeypatch.setattr(answer, "generate", fail)
    layers = answer._rag_layers("асуулт", [CHUNK], GEMINI, verbose=False)
    assert layers.short.startswith("Хиймэл оюуны үйлчилгээ түр ажилласангүй.") and not layers.written_by
    assert "HTTP 429" not in layers.text  # the reason is for the developer: the log and `ask --verbose`
    assert "HTTP 429" in caplog.text
    assert "HTTP 429" in answer._rag_layers("асуулт", [CHUNK], GEMINI, verbose=True).short
    assert "[E1] Яамны 2026 оны төсвийн танилцуулга." in layers.short


def test_when_the_model_finds_no_answer_the_reply_is_rule_3_without_sources(monkeypatch):
    monkeypatch.setattr(answer, "generate", lambda settings, prompt: "Энэ талаарх мэдээлэл одоогийн санд алга.")
    layers = answer._rag_layers("Соёлын сайдын цалин хэд вэ?", [CHUNK], GEMINI, verbose=False)
    assert layers.short == "Энэ талаарх мэдээлэл одоогийн санд алга." and layers.sources == ()
    assert "асуултад хариулаагүй" in layers.details and layers.evidence == ("C1",)


def test_the_model_never_sees_a_glossary_entrys_made_up_example(monkeypatch):
    prompts = []
    monkeypatch.setattr(answer, "generate", lambda settings, prompt: prompts.append(prompt) or "Олон улсын байгууллагаас авсан зээл [E1].")
    entry = RetrievedChunk("GLOSSARY::32", "гадаад зээл: Олон улсын байгууллагаас авсан зээл.\n"
                           "Жишээ (хийсвэр): Соёлын өвийг дижитал хэлбэрт оруулах төсөл.", {}, 0.8)
    layers = answer._rag_layers("Гадаадын зээлээр ямар төсөл байна?", [entry], GEMINI, verbose=False)
    assert "Олон улсын байгууллагаас" in prompts[0] and "дижитал" not in prompts[0]
    assert "Жишээ (хийсвэр)" in layers.details  # the reader still sees it, labelled


def test_llm_check_names_the_models_this_key_can_use(monkeypatch, capsys):
    monkeypatch.setattr(generation, "gemini_models", lambda settings: ["gemini-3.6-flash", "gemini-embedding-001"])
    assert cli._llm_check(GEMINI) == 1
    assert "'gemini-3.5-flash-lite' загвар энэ түлхүүрт алга. Боломжтой: gemini-3.6-flash" in capsys.readouterr().out


def test_llm_check_passes_with_a_cited_reply(monkeypatch, capsys):
    monkeypatch.setattr(generation, "gemini_models", lambda settings: ["gemini-3.5-flash-lite"])
    monkeypatch.setattr(generation, "generate", lambda settings, prompt: "Яамны төсвийн асуултад хариулна [E1].")
    assert cli._llm_check(GEMINI) == 0
    out = capsys.readouterr().out
    assert "OK: LLM холбогдсон" in out and "Анхаар" not in out


def test_a_refused_policy_question_names_the_provisions_found(monkeypatch):
    monkeypatch.setattr(answer, "generate", lambda settings, prompt: "Энэ талаарх мэдээлэл одоогийн санд алга.")
    law = RetrievedChunk("LEGAL-heritage:1", "41.1.Улсын төсөв.", {"document_title": "Соёлын өвийг хамгаалах тухай хууль",
                                                               "page_or_section": "41.1"}, 0.8)
    layers = answer._rag_layers("Өвийн хөрөнгө оруулалт хангалтгүй бол ямар эрсдэл үүсэх вэ?", [CHUNK, law], GEMINI,
                                verbose=False, analysis=True)
    assert layers.short.startswith("Энэ талаарх мэдээлэл одоогийн санд алга. Асуултад шууд хариулаагүй ч")
    assert len(layers.sources) == 1 and layers.sources[0].startswith("[E2] Соёлын өвийг хамгаалах тухай хууль")
    # not a policy question, or no provision found: rule 3 alone, as before
    assert answer._rag_layers("асуулт", [CHUNK, law], GEMINI, verbose=False).sources == ()
