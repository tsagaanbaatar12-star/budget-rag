"""Anonymous question counts and answer likes for the web app (owner decisions 2026-12-10: "зөвхөн тоо", then the kind of
question so that the next fixed SQL templates follow what citizens ask).

Counted per day (Mongolian time) and kind, nothing else: the way it was answered (tables, documents,
glossary ...), the template (`topic`), "одоогийн санд алга" or not, for an unanswered question what it asked
for (`need`, question_types.NEEDS), the first year named, Latin letters, Gemini phrasing or re-reading.
Never the question's text, a name, the time of day, a session, an IP address or anything about the browser:
a citizen may type a name or a register number into a question.

Two stores, both counts only:
- a small SQLite file (data/usage/question_counts.sqlite3, or BUDGET_RAG_USAGE), lost on Streamlit
  Community Cloud whenever the app restarts;
- Supabase (free tier), when SUPABASE_URL and SUPABASE_KEY (the project's publishable key) are set: one
  call of the function `record_question` (deploy/supabase_question_counts.sql), which can only add 1 to a
  count; the key cannot read or change anything. Sent in the background, so the answer never waits.
Optional likes use the same SQLite file and store only counts by day, route and topic.
SUPABASE_ANSWER_LIKES=1 also mirrors likes to the separate record_answer_like RPC.
BUDGET_RAG_USAGE=off turns all counting off. Counting must never break an answer, so every error is swallowed.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import PROJECT_ROOT
from .question_types import NEEDS, TOPICS

DEFAULT_PATH = PROJECT_ROOT / "data" / "usage" / "question_counts.sqlite3"
MONGOLIA = timezone(timedelta(hours=8))  # Ulaanbaatar time; Mongolia has no daylight saving time
ANSWERED, NO_INFO, ERROR = "answered", "no_info", "error"
OUTCOMES = (ANSWERED, NO_INFO, ERROR)
ROUTES = ("sql", "rag", "mixed", "glossary", "unsupported_sql", "none")  # "none": an error before routing
SUPABASE_FUNCTION = "record_question"
DIMENSIONS = ("day", "route", "topic", "outcome", "need", "year", "latin", "llm", "reread")
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS counts (
    day TEXT NOT NULL,            -- YYYY-MM-DD, Mongolian time
    route TEXT NOT NULL,          -- {" / ".join(ROUTES)}
    topic TEXT NOT NULL,          -- the template (question_types.TOPICS); "" after an error
    outcome TEXT NOT NULL,        -- answered / no_info / error
    need TEXT NOT NULL,           -- what an unanswered question asked for (question_types.NEEDS); "" otherwise
    year INTEGER NOT NULL,        -- the first year named; 0 = none
    latin INTEGER NOT NULL,       -- 1 = typed in Latin letters and converted
    llm INTEGER NOT NULL,         -- 1 = Gemini phrased the answer
    reread INTEGER NOT NULL,      -- 1 = Gemini re-read an unclear question (interpretation.py)
    count INTEGER NOT NULL,
    PRIMARY KEY ({", ".join(DIMENSIONS)})
)
"""


LIKE_SCHEMA = """
CREATE TABLE IF NOT EXISTS answer_likes (
    day TEXT NOT NULL,
    route TEXT NOT NULL,
    topic TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (day, route, topic)
)
"""


@dataclass(frozen=True)
class Count:
    """One question, as counted: categories only."""

    day: str
    route: str
    topic: str = ""
    outcome: str = ANSWERED
    need: str = ""
    year: int = 0
    latin: bool = False
    llm: bool = False
    reread: bool = False


def usage_path() -> Path | None:
    """Where the counts go; None when counting is turned off (BUDGET_RAG_USAGE=off)."""
    configured = os.environ.get("BUDGET_RAG_USAGE", "").strip()
    if configured.lower() in {"off", "0", "none"}:
        return None
    return Path(configured) if configured else DEFAULT_PATH


def supabase_target() -> tuple[str, str] | None:
    """(project URL, publishable key) when both are set; None otherwise."""
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = os.environ.get("SUPABASE_KEY", "").strip()
    return (url, key) if url.startswith("https://") and key else None


def today() -> str:
    return datetime.now(MONGOLIA).date().isoformat()


def record(route: str, outcome: str, *, topic: str = "", need: str = "", year: int = 0, latin: bool = False,
           llm: bool = False, reread: bool = False, path: Path | None = None, day: str | None = None) -> bool:
    """Add one question to today's counts. False when counting is off or the local file failed."""
    path = path or usage_path()
    if path is None:
        return False
    count = Count(day or today(), route if route in ROUTES else "none", topic if topic in TOPICS else "",
                  outcome if outcome in OUTCOMES else ERROR, need if need in NEEDS else "",
                  year if 2000 <= year <= 2100 else 0, bool(latin), bool(llm), bool(reread))
    target = supabase_target()
    if target:
        threading.Thread(target=send_to_supabase, args=(count, *target), daemon=True).start()
    return _record_local(count, path)


def _record_local(count: Count, path: Path) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
            _prepare(connection)
            values = asdict(count)
            connection.execute(
                f"INSERT INTO counts ({', '.join(DIMENSIONS)}, count) VALUES ({', '.join('?' * len(DIMENSIONS))}, 1) "
                f"ON CONFLICT({', '.join(DIMENSIONS)}) DO UPDATE SET count = count + 1",
                [int(values[name]) if isinstance(values[name], bool) else values[name] for name in DIMENSIONS])
        return True
    except (sqlite3.Error, OSError):
        return False


def _prepare(connection: sqlite3.Connection) -> None:
    """Create the table; counts of the first version (no topic / need / year) move into it once."""
    connection.execute(SCHEMA)
    connection.execute(LIKE_SCHEMA)
    old = {row[1] for row in connection.execute("PRAGMA table_info(question_counts)")}
    if old:
        reread = "reread" if "reread" in old else "0"
        connection.execute(
            f"INSERT INTO counts ({', '.join(DIMENSIONS)}, count) "
            f"SELECT day, route, '', outcome, '', 0, latin, llm, {reread}, count FROM question_counts WHERE true "
            f"ON CONFLICT({', '.join(DIMENSIONS)}) DO UPDATE SET count = counts.count + excluded.count")
        connection.execute("DROP TABLE question_counts")


def record_like(route: str, topic: str, *, path: Path | None = None) -> bool:
    """Increment an anonymous count. A failed local write leaves the like available to retry."""
    path = path or usage_path()
    if path is None:
        return False
    day = today()
    route = route if route in ROUTES else "none"
    topic = topic if topic in TOPICS else ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
            connection.execute(LIKE_SCHEMA)
            connection.execute(
                "INSERT INTO answer_likes (day, route, topic, count) VALUES (?, ?, ?, 1) "
                "ON CONFLICT(day, route, topic) DO UPDATE SET count = count + 1", (day, route, topic))
    except (sqlite3.Error, OSError):
        return False
    target = supabase_target() if os.environ.get("SUPABASE_ANSWER_LIKES") == "1" else None
    if target:
        payload = {"p_day": day, "p_route": route, "p_topic": topic}
        threading.Thread(target=_send_count, args=("record_answer_like", payload, *target), daemon=True).start()
    return True


def send_to_supabase(count: Count, url: str, key: str, timeout: float = 5.0) -> bool:
    """One call of record_question. The key is never logged."""
    payload = {f"p_{name}": value for name, value in asdict(count).items()}
    return _send_count(SUPABASE_FUNCTION, payload, url, key, timeout)


def _send_count(function: str, payload: dict[str, object], url: str, key: str, timeout: float = 5.0) -> bool:
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):  # a legacy anon key (a JWT) also goes in Authorization; new keys must not
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(f"{url}/rest/v1/rpc/{function}", method="POST", headers=headers,
                                     data=json.dumps(payload).encode("utf-8"))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300
    except urllib.error.HTTPError as error:
        logging.getLogger(__name__).warning("Supabase тоог хүлээж авсангүй: HTTP %s", error.code)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        logging.getLogger(__name__).warning("Supabase-д холбогдсонгүй: %s", getattr(error, "reason", error))
    return False


def _since(days: int | None) -> str:
    return (date.fromisoformat(today()) - timedelta(days=days - 1)).isoformat() if days else ""


def _read(path: Path | None, sql: str, params: tuple) -> list[tuple]:
    path = path or usage_path()
    if path is None or not path.is_file():
        return []
    with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
        _prepare(connection)
        return connection.execute(sql, params).fetchall()


def daily(path: Path | None = None, days: int | None = None) -> list[dict[str, object]]:
    """One row per day, newest first: total and its parts. Empty when nothing was counted yet."""
    rows = _read(path, (
        "SELECT day, SUM(count), "
        "SUM(CASE WHEN route IN ('sql', 'unsupported_sql') THEN count ELSE 0 END), "
        "SUM(CASE WHEN route = 'rag' THEN count ELSE 0 END), "
        "SUM(CASE WHEN route = 'mixed' THEN count ELSE 0 END), "
        "SUM(CASE WHEN route = 'glossary' THEN count ELSE 0 END), "
        "SUM(CASE WHEN outcome = 'no_info' THEN count ELSE 0 END), "
        "SUM(CASE WHEN outcome = 'error' THEN count ELSE 0 END), "
        "SUM(CASE WHEN latin = 1 THEN count ELSE 0 END), "
        "SUM(CASE WHEN llm = 1 THEN count ELSE 0 END), "
        "SUM(CASE WHEN reread = 1 THEN count ELSE 0 END) "
        "FROM counts WHERE day >= ? GROUP BY day ORDER BY day DESC"), (_since(days),))
    columns = ("Өдөр", "Асуулт", "Хүснэгтээс", "Баримтаас", "Холимог", "Нэр томьёо", "«Санд алга»", "Алдаа",
               "Латин үсгээр", "Gemini бичсэн", "Gemini дахин уншсан")
    return [dict(zip(columns, row)) for row in rows]


def kinds(path: Path | None = None, days: int | None = None) -> dict[str, list[dict[str, object]]]:
    """What was asked: per template, what the unanswered questions wanted (the next templates to build),
    and which years. Most frequent first."""
    since = (_since(days),)
    topics = _read(path, "SELECT topic, SUM(count), SUM(CASE WHEN outcome = 'no_info' THEN count ELSE 0 END) "
                         "FROM counts WHERE day >= ? AND topic != '' GROUP BY topic ORDER BY 2 DESC, 1", since)
    needs = _read(path, "SELECT need, SUM(count) FROM counts WHERE day >= ? AND need != '' "
                        "GROUP BY need ORDER BY 2 DESC, 1", since)
    years = _read(path, "SELECT year, SUM(count), SUM(CASE WHEN outcome = 'no_info' THEN count ELSE 0 END) "
                        "FROM counts WHERE day >= ? AND year != 0 GROUP BY year ORDER BY 1 DESC", since)
    return {
        "topics": [{"Төрөл": TOPICS.get(topic, topic), "Асуулт": n, "«Санд алга»": missing}
                   for topic, n, missing in topics],
        "needs": [{"Хүссэн тооцоо": NEEDS[need][0] if need in NEEDS else need, "Асуулт": n} for need, n in needs],
        "years": [{"Он": year, "Асуулт": n, "«Санд алга»": missing} for year, n, missing in years],
    }


def like_statistics(path: Path | None = None, days: int | None = None) -> dict[str, list[dict[str, object]]]:
    """Local likes grouped by day and by the topic of the rated answer."""
    since = (_since(days),)
    try:
        daily_rows = _read(path, "SELECT day, SUM(count) FROM answer_likes WHERE day >= ? "
                                 "GROUP BY day ORDER BY day DESC", since)
        topic_rows = _read(path, "SELECT topic, SUM(count) FROM answer_likes WHERE day >= ? "
                                 "GROUP BY topic ORDER BY 2 DESC, 1", since)
    except (sqlite3.Error, OSError):
        daily_rows, topic_rows = [], []
    return {
        "days": [{"Өдөр": day, "Таалагдсан": count} for day, count in daily_rows],
        "topics": [{"Төрөл": TOPICS.get(topic, "Ангилаагүй"), "Таалагдсан": count}
                   for topic, count in topic_rows],
    }
