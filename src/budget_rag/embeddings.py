from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Protocol

import numpy as np

from .config import Settings


class Embedder(Protocol):
    model_id: str

    def documents(self, texts: list[str]) -> list[np.ndarray]: ...

    def query(self, text: str) -> np.ndarray: ...


def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: int) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            detail = str(body.get("error", {}).get("message", ""))[:300]
        except Exception:
            pass
        raise RuntimeError(f"Embedding API HTTP {exc.code}: {detail or 'provider error'}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Embedding API-д холбогдож чадсангүй: {exc.reason if hasattr(exc, 'reason') else exc}") from None


class LocalE5Embedder:
    def __init__(self, model_id: str) -> None:
        self.model_id = model_id
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "sentence-transformers суулгаагүй байна. requirements.txt доторх багцуудыг суулгана уу."
            ) from exc
        try:
            # The downloaded copy first: asking the Hub for updates can hang for minutes on a slow network.
            try:
                self._model = SentenceTransformer(model_id, local_files_only=True)
            except Exception:  # not downloaded yet
                self._model = SentenceTransformer(model_id)
        except Exception as exc:
            raise RuntimeError(
                f"Орон нутгийн embedding загварыг татаж/ачаалж чадсангүй ({model_id}): {exc}"
            ) from exc

    def documents(self, texts: list[str]) -> list[np.ndarray]:
        values = self._model.encode(
            [f"passage: {text}" for text in texts],
            normalize_embeddings=True,
            convert_to_numpy=True,
            batch_size=16,
            show_progress_bar=len(texts) > 32,
        )
        return [np.asarray(row, dtype=np.float32) for row in values]

    def query(self, text: str) -> np.ndarray:
        value = self._model.encode(
            f"query: {text}", normalize_embeddings=True, convert_to_numpy=True
        )
        return np.asarray(value, dtype=np.float32)


class GeminiEmbedder:
    """Optional text embedding adapter. PDF pages are already parsed in corpus.jsonl."""

    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY байхгүй байна; .env-д аюулгүй хадгална уу.")
        if settings.embedding_model not in {"gemini-embedding-001", "gemini-embedding-2"}:
            raise RuntimeError("Gemini embedding model нь gemini-embedding-001 эсвэл gemini-embedding-2 байна.")
        self.model_id = settings.embedding_model
        self.api_key = settings.gemini_api_key
        self.timeout = settings.timeout_seconds

    def _formatted_text(self, text: str, *, query: bool) -> tuple[str, str | None]:
        content = text
        task_type = None
        if self.model_id == "gemini-embedding-001":
            task_type = "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT"
        elif query:
            content = f"task: search result | query: {text}"
        else:
            content = f"title: none | text: {text}"
        return content, task_type

    @staticmethod
    def _vector(values: list[float]) -> np.ndarray:
        vector = np.asarray(values, dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        if norm:
            vector /= norm
        return vector

    def _one(self, text: str, *, query: bool) -> np.ndarray:
        content, task_type = self._formatted_text(text, query=query)
        request: dict = {"content": {"parts": [{"text": content}]}}
        if task_type:
            request["taskType"] = task_type
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:embedContent"
        result = _post_json(url, request, {"x-goog-api-key": self.api_key}, self.timeout)
        vector = result.get("embedding", {}).get("values")
        if not vector:
            raise RuntimeError("Gemini embedding API хоосон embedding буцаалаа.")
        return self._vector(vector)

    def documents(self, texts: list[str]) -> list[np.ndarray]:
        vectors: list[np.ndarray] = []
        for start in range(0, len(texts), 64):
            batch = texts[start:start + 64]
            requests = []
            for text in batch:
                content, task_type = self._formatted_text(text, query=False)
                item: dict = {
                    "model": f"models/{self.model_id}",
                    "content": {"parts": [{"text": content}]},
                }
                if task_type:
                    item["taskType"] = task_type
                requests.append(item)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:batchEmbedContents"
            result = _post_json(url, {"requests": requests}, {"x-goog-api-key": self.api_key}, self.timeout)
            embeddings = result.get("embeddings", [])
            if len(embeddings) != len(batch):
                raise RuntimeError("Gemini embedding API-аас хүссэн тооны vector ирсэнгүй.")
            if any(not item.get("values") for item in embeddings):
                raise RuntimeError("Gemini embedding API-аас хоосон vector ирлээ.")
            vectors.extend(self._vector(item.get("values", [])) for item in embeddings)
        return vectors

    def query(self, text: str) -> np.ndarray:
        return self._one(text, query=True)


_LOCAL_MODELS: dict[str, LocalE5Embedder] = {}


def create_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "gemini":
        return GeminiEmbedder(settings)
    # Loading the local model takes seconds, so each model is loaded once per process (chat, web app).
    if settings.embedding_model not in _LOCAL_MODELS:
        _LOCAL_MODELS[settings.embedding_model] = LocalE5Embedder(settings.embedding_model)
    return _LOCAL_MODELS[settings.embedding_model]
