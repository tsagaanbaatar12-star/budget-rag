from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "Soyolyn_yam_2026_tosov"
INDEX_PATH = PROJECT_ROOT / "data" / "index" / "budget_rag.sqlite3"
# The public copy of the index for the web app (in git; made by `publish-index`, see db.publish_index).
PUBLIC_INDEX_PATH = PROJECT_ROOT / "deploy" / "budget_rag.sqlite3"
GLOSSARY_PATH = PROJECT_ROOT / "data" / "glossary" / "glossary.csv"
# Transactions: the newest file that exists, in this order:
# 1. `budget_rag collect` for the whole portfolio (ministry + subordinates, with
#    organizations.csv and report_months.csv next to it);
# 2. the earlier ministry-only download; 3. the original 82-row 2025 pilot CSV.
SHILENDANS_DIR = DATA_ROOT / "shilendans_raw"
ORGANIZATIONS_PATH = SHILENDANS_DIR / "organizations.csv"
REPORT_MONTHS_PATH = SHILENDANS_DIR / "report_months.csv"
_TRANSACTION_FILES = [
    SHILENDANS_DIR / "transactions_portfolio.csv",
    SHILENDANS_DIR / "transactions_4076.csv",
    DATA_ROOT / "transactions_2025" / "transactions_2025.csv",
]
TRANSACTIONS_PATH = next((path for path in _TRANSACTION_FILES if path.is_file()), _TRANSACTION_FILES[-1])


def _load_dotenv() -> None:
    """Load simple KEY=value entries without requiring a dotenv dependency."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.is_file() and (PROJECT_ROOT / ".git").is_file():
        # Linked worktrees can use the main checkout's ignored .env.
        try:
            git_dir = subprocess.run(
                ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            return
        common_dir = Path(os.fsdecode(git_dir.stdout.rstrip(b"\r\n")))
        if common_dir.name == ".git":
            env_file = common_dir.parent / ".env"
    if not env_file.is_file():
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
    # When Gemini re-reads a question (interpretation.py): "unclear" (default), "always" or "off"
    reread: str = "unclear"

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
        reread = os.getenv("LLM_REREAD", "unclear").strip().lower()
        if reread not in {"off", "unclear", "always"}:
            raise ValueError("LLM_REREAD нь off, unclear эсвэл always байна.")
        return cls(
            embedding_provider=embedding_provider,
            embedding_model=os.getenv("EMBEDDING_MODEL", default_embedding).strip(),
            llm_provider=llm_provider,
            llm_model=os.getenv("LLM_MODEL", default_llm).strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY"),
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            top_k=max(1, min(int(os.getenv("TOP_K", "5")), 20)),
            timeout_seconds=max(5, int(os.getenv("API_TIMEOUT_SECONDS", "45"))),
            reread=reread,
        )
