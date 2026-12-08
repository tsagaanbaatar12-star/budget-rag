from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

import numpy as np

from .embeddings import Embedder


_WORD = re.compile(r"[0-9A-Za-zА-Яа-яЁёӨөҮү_]+", re.UNICODE)


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    body: str
    metadata: dict
    score: float


def _tokens(text: str) -> set[str]:
    return {token.casefold() for token in _WORD.findall(text) if len(token) > 1}


def retrieve(
    connection: sqlite3.Connection,
    embedder: Embedder,
    question: str,
    *,
    top_k: int = 5,
    min_score: float = 0.22,
    fiscal_year: str | None = None,
    budget_status: str | None = None,
) -> list[RetrievedChunk]:
    query_vector = embedder.query(question)
    query_tokens = _tokens(question)
    candidates = connection.execute(
        "SELECT chunk_id, body, search_text, metadata_json, embedding "
        "FROM evidence_chunks WHERE embedding_model = ?",
        (embedder.model_id,),
    ).fetchall()
    # Filter by stored model and vector width so incompatible embedding spaces never mix.
    scored: list[RetrievedChunk] = []
    for row in candidates:
        metadata = json.loads(row["metadata_json"])
        period = str(metadata.get("fiscal_period") or "")
        if fiscal_year and period and fiscal_year not in period:
            continue
        status = str(metadata.get("budget_status") or "")
        if budget_status and status and budget_status.casefold() not in status.casefold():
            continue
        vector = np.frombuffer(row["embedding"], dtype=np.float32)
        if vector.size != query_vector.size:
            continue
        dense = float(np.dot(query_vector, vector))
        doc_tokens = _tokens(row["search_text"])
        lexical = len(query_tokens & doc_tokens) / max(1, len(query_tokens))
        combined = 0.82 * dense + 0.18 * min(1.0, lexical)
        scored.append(
            RetrievedChunk(
                chunk_id=row["chunk_id"],
                body=row["body"],
                metadata=metadata,
                score=combined,
            )
        )
    scored.sort(key=lambda item: item.score, reverse=True)
    return [item for item in scored[:top_k] if item.score >= min_score]
