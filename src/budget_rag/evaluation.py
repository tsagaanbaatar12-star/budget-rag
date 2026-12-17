"""The 20-question evaluation (Phase 2): eval/questions.csv -> pass / fail per question and per category.

Three kinds of questions (8 / 8 / 4):
- numeric      fixed answers: the expected route, every key figure in the short answer, a cited source.
- explanation  documents, the glossary or a fixed text: the expected route, a gold document among the
               found chunks (Hit@k, for document search), every key fact in what the reader is shown,
               a cited source.
- not_in_db    the answer must say the data is not there ("одоогийн санд алга", rule 3).

Gemini is off unless asked (`eval --llm`): free, repeatable, and the document search is what is measured.
Without the model the reader is shown the found excerpts, so key facts are looked for in the short answer
and the details; with the model, only in its text (the short answer).
"""

from __future__ import annotations

import csv
import re
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from .answer import LLM_FAILED, UNCHECKED, Answer, answer_layers
from .config import PROJECT_ROOT, Settings
from .routing import Route

QUESTIONS_PATH = PROJECT_ROOT / "eval" / "questions.csv"
HARD_QUESTIONS_PATH = PROJECT_ROOT / "eval" / "hard_questions.csv"
RETRIEVAL_PATH = PROJECT_ROOT / "eval" / "retrieval_questions.csv"
RESULTS_DIR = PROJECT_ROOT / "eval" / "results"
CATEGORIES = {"numeric": "Тоон", "explanation": "Тайлбар", "not_in_db": "Санд байхгүй"}
NOT_THERE = "одоогийн санд алга"


@dataclass(frozen=True)
class EvalQuestion:
    id: str
    category: str
    question: str
    expected_routes: tuple[str, ...]
    key_facts: tuple[str, ...]
    gold_sources: tuple[str, ...]
    expected_answer: str
    review_status: str


@dataclass(frozen=True)
class EvalResult:
    question: EvalQuestion
    route: str
    passed: bool
    problems: tuple[str, ...]
    gold_rank: int | None  # 1-based rank of the first gold chunk among the found ones; None = not found
    evidence: tuple[str, ...]
    short: str
    reread: str = ""  # how Gemini re-read an unclear question (interpretation.py); "" = not re-read
    # the model wrote an explanation but the excerpt was shown: "unchecked" (the citation check refused it) or
    # "llm_failed" (the service did not answer); "" = not so
    excerpt_shown: str = ""


def _split(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in re.split(r"[;|]", value or "") if part.strip())


def load_questions(path: Path = QUESTIONS_PATH) -> list[EvalQuestion]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    questions = [
        EvalQuestion(
            id=row["id"].strip(),
            category=row["category"].strip(),
            question=row["question"].strip(),
            expected_routes=_split(row["expected_route"]),
            key_facts=_split(row["key_facts"]),
            gold_sources=_split(row["gold_sources"]),
            expected_answer=row["expected_answer"].strip(),
            review_status=row["review_status"].strip(),
        )
        for row in rows
    ]
    unknown = {q.category for q in questions} - set(CATEGORIES)
    if unknown:
        raise ValueError(f"{path}: үл мэдэгдэх ангилал {sorted(unknown)}")
    return questions


def _plain(text: str) -> str:
    """Lower case, no markdown bold, single spaces: "**457.5 тэрбум**" matches "457.5 тэрбум"."""
    return re.sub(r"\s+", " ", text.replace("**", "").replace(" ", " ")).casefold()


def gold_rank(evidence: tuple[str, ...], gold_sources: tuple[str, ...]) -> int | None:
    """A chunk is gold when its id starts with a gold source id ("AUD-03-P0001::part1" for "AUD-03")."""
    for rank, chunk_id in enumerate(evidence, 1):
        if any(chunk_id == gold or chunk_id.startswith(gold + "-") or chunk_id.startswith(gold + "::")
               for gold in gold_sources):
            return rank
    return None


def judge(question: EvalQuestion, answer: Answer, route: Route) -> EvalResult:
    problems: list[str] = []
    if question.expected_routes and route.kind not in question.expected_routes:
        problems.append(f"зам {route.kind} (хүлээсэн {'/'.join(question.expected_routes)})")
    rank = gold_rank(answer.evidence, question.gold_sources) if question.gold_sources else None
    if question.category == "not_in_db":
        if NOT_THERE not in _plain(answer.short):
            problems.append("«санд алга» гэж хэлсэнгүй, өөр баримт харуулав")
    else:
        if question.gold_sources and rank is None:
            problems.append(f"зөв баримт ({', '.join(question.gold_sources)}) олдсонгүй")
        shown = answer.short if answer.written_by else answer.short + "\n" + answer.details
        missing = [fact for fact in question.key_facts if _plain(fact) not in _plain(shown)]
        if missing:
            problems.append("хариултад алга: " + ", ".join(missing))
        if not answer.sources:
            problems.append("эх сурвалж заагаагүй")
    reread = answer.note if answer.reread_by else ""
    return EvalResult(question, route.kind, not problems, tuple(problems), rank, answer.evidence, answer.short, reread,
                      excerpt_shown(answer))


def excerpt_shown(answer: Answer) -> str:
    """Why the citizen saw a raw excerpt instead of the model's explanation (owner's screenshot 2026-12-17: such
    answers read as unclear, and the evaluation passed them because the excerpt held the key facts)."""
    if UNCHECKED in answer.short:
        return "unchecked"
    return "llm_failed" if LLM_FAILED in answer.short else ""


def run(connection: sqlite3.Connection, settings: Settings, *, use_llm: bool = False,
        questions: list[EvalQuestion] | None = None, pause: float = 0.0) -> list[EvalResult]:
    """`pause`: seconds between questions, so Gemini's free per-minute limit is not hit (a 429 would quietly
    fall back to the fixed router and spoil the comparison)."""
    import time

    if not use_llm:
        settings = replace(settings, llm_provider="none")
    results = []
    for number, question in enumerate(questions or load_questions()):
        if number and pause:
            time.sleep(pause)
        answer, route = answer_layers(connection, settings, question.question)
        results.append(judge(question, answer, route))
    return results


def retrieval_questions() -> list[tuple[str, str, tuple[str, ...]]]:
    """(id, question, gold sources): eval/retrieval_questions.csv plus every evaluation question with a gold
    document (questions.csv, hard_questions.csv)."""
    found = []
    for path in (RETRIEVAL_PATH, QUESTIONS_PATH, HARD_QUESTIONS_PATH):
        if path.is_file():
            with path.open(encoding="utf-8", newline="") as handle:
                found += [(row["id"], row["question"], _split(row["gold_sources"]))
                          for row in csv.DictReader(handle) if row.get("gold_sources", "").strip()]
    return found


class _CachedQueries:
    """One query embedding per question, although both rankings ask for it (Gemini: one request)."""

    def __init__(self, embedder) -> None:
        self._embedder, self.model_id, self._seen = embedder, embedder.model_id, {}

    def query(self, text: str):
        if text not in self._seen:
            self._seen[text] = self._embedder.query(text)
        return self._seen[text]


def retrieval_scores(connection: sqlite3.Connection, settings: Settings, depth: int = 10,
                     questions: list[tuple[str, str, tuple[str, ...]]] | None = None) -> dict[str, dict]:
    """Search alone, no answer: the gold chunk's rank among the first `depth` for each question, by the app's
    mixed score and by meaning alone. -> {"hybrid" | "dense": {"ranks": {id: rank or None}, "hit1", "hit5", "mrr"}}."""
    from .embeddings import create_embedder
    from .retrieval import retrieve

    embedder = _CachedQueries(create_embedder(settings))
    questions = questions if questions is not None else retrieval_questions()
    out = {}
    for name, weight in (("hybrid", None), ("dense", 0.0)):
        ranks = {}
        for question_id, question, gold in questions:
            extra = {} if weight is None else {"lexical_weight": weight}
            found = retrieve(connection, embedder, question, top_k=depth, min_score=-1.0, **extra)
            ranks[question_id] = gold_rank(tuple(chunk.chunk_id for chunk in found[:depth]), gold)
        total = max(1, len(ranks))
        out[name] = {"ranks": ranks, "hit1": sum(rank == 1 for rank in ranks.values()) / total,
                     "hit5": sum(rank is not None and rank <= 5 for rank in ranks.values()) / total,
                     "mrr": sum(1 / rank for rank in ranks.values() if rank) / total}
    return out


def summary(results: list[EvalResult]) -> dict[str, tuple[int, int]]:
    """{category: (passed, total)} plus "all" and "retrieval" (gold document found / questions with one)."""
    out = {}
    for category in CATEGORIES:
        group = [r for r in results if r.question.category == category]
        out[category] = (sum(r.passed for r in group), len(group))
    out["all"] = (sum(r.passed for r in results), len(results))
    searched = [r for r in results if r.question.gold_sources and r.route in {"rag", "mixed", "glossary"}]
    out["retrieval"] = (sum(r.gold_rank is not None for r in searched), len(searched))
    out["unchecked"] = (sum(r.excerpt_shown == "unchecked" for r in results), len(results))
    out["llm_failed"] = (sum(r.excerpt_shown == "llm_failed" for r in results), len(results))
    return out


def save(results: list[EvalResult], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "category", "passed", "route", "problems", "gold_rank", "found_chunks", "short_answer",
                         "reread", "excerpt_shown"])
        for r in results:
            writer.writerow([r.question.id, r.question.category, int(r.passed), r.route, "; ".join(r.problems),
                             r.gold_rank or "", " ".join(r.evidence[:5]), r.short[:300].replace("\n", " "), r.reread,
                             r.excerpt_shown])
