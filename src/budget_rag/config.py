from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "Soyolyn_yam_2026_tosov"
INDEX_PATH = PROJECT_ROOT / "data" / "index" / "budget_rag.sqlite3"
GLOSSARY_PATH = PROJECT_ROOT / "data" / "glossary" / "glossary.csv"
# Transactions: the file made by `budget_rag collect` (2022-12 .. 2026-11) if it exists,
# otherwise the original 82-row 2025 pilot CSV.
_COLLECTED_TRANSACTIONS = DATA_ROOT / "shilendans_raw" / "transactions_4076.csv"
_PILOT_TRANSACTIONS = DATA_ROOT / "transactions_2025" / "transactions_2025.csv"
TRANSACTIONS_PATH = _COLLECTED_TRANSACTIONS if _COLLECTED_TRANSACTIONS.is_file() else _PILOT_TRANSACTIONS


def _load_dotenv() -> None:
    """Load simple KEY=value entries without requiring a dotenv dependency."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("\"'")
        os.environ.setdefault(key.strip(), value)


@dataclass(frozen=True)
class Settings:
    embedding_provider: str
    embedding_model: str
    llm_provider: str
    llm_model: str
    gemini_api_key: str | None
    openai_api_key: str | None
    top_k: int
    timeout_seconds: int

    @classmethod
    def load(cls) -> "Settings":
        _load_dotenv()
        embedding_provider = os.getenv("EMBEDDING_PROVIDER", "local").strip().lower()
        if embedding_provider not in {"local", "gemini"}:
            raise ValueError("EMBEDDING_PROVIDER нь local эсвэл gemini байна.")
        default_embedding = (
            "intfloat/multilingual-e5-small"
            if embedding_provider == "local"
            else "gemini-embedding-001"
        )
        llm_provider = os.getenv("LLM_PROVIDER", "none").strip().lower()
        if llm_provider not in {"none", "openai", "gemini"}:
            raise ValueError("LLM_PROVIDER нь none, openai эсвэл gemini байна.")
        default_llm = "gpt-6-luna" if llm_provider == "openai" else "gemini-3.5-flash-lite"
        return cls(
            embedding_provider=embedding_provider,
            embedding_model=os.getenv("EMBEDDING_MODEL", default_embedding).strip(),
            llm_provider=llm_provider,
            llm_model=os.getenv("LLM_MODEL", default_llm).strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY"),
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            top_k=max(1, min(int(os.getenv("TOP_K", "5")), 20)),
            timeout_seconds=max(5, int(os.getenv("API_TIMEOUT_SECONDS", "45"))),
        )
