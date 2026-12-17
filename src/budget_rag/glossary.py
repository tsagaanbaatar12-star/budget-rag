"""Plain-language glossary of budget terms (data/glossary/glossary.csv).

Used in two ways:
1. Exact lookup: "Төсвийн гүйцэтгэл гэж юу вэ?" is answered straight from the
   glossary row — no embedding search, no LLM, always the same answer.
2. RAG: ingestion also embeds each row, so other phrasings can find it.

Mongolian words change form ("төсөв" -> "төсвийн", "үлдэгдэл" -> "үлдэгдлийн"),
so a term is matched by the *beginning* (stem) of each of its words.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class GlossaryEntry:
    term: str
    explanation: str
    example: str
    source: str
    row: int  # CSV line number, for citations

    @property
    def source_url(self) -> str | None:
        match = re.search(r"https?://[^\s)]+", self.source)
        return match.group(0) if match else None


# Abbreviations and other names -> glossary term. Only add a pair when both
# really mean the same thing.
ALIASES: dict[str, str] = {
    "ТЕЗ": "төсвийн ерөнхийлөн захирагч",
    "ТШЗ": "төсвийн шууд захирагч",
    "ТТЗ": "төсвийн төвлөрүүлэн захирагч",
    "тодотгол": "тодотгосон төсөв",
    "тэнцвэржүүлсэн тэнцэл": "тэнцвэржүүлсэн нийт тэнцэл",
}

_DEFINITION = re.compile(
    # "Төсвийн хязгаарыг энгийнээр ойлгуулаад өгөөч" (hard eval H10) needed Gemini's re-reading, which failed at times
    r"гэж\s+(юу|хэн)|гэдэг\s+(нь\s+)?(юу|хэн|ямар)|юу\s+гэсэн\s+үг|тайлбарла|ялгаа|утгыг|ойлгуул|"
    r"^\s*\S+(\s+\S+){0,4}\s+(юу|хэн)\s+(вэ|бэ)\s*\??\s*$",
    re.IGNORECASE,
)


def load_glossary(path: Path) -> list[GlossaryEntry]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [
            GlossaryEntry(
                term=row["term"].strip(),
                explanation=row["plain_explanation_mn"].strip(),
                example=row["example"].strip(),
                source=row["source"].strip(),
                row=line,
            )
            for line, row in enumerate(csv.DictReader(handle), start=2)
            if row.get("term", "").strip() and row.get("plain_explanation_mn", "").strip()
        ]


@lru_cache(maxsize=4)
def cached_glossary(path: Path) -> tuple[GlossaryEntry, ...]:
    return tuple(load_glossary(path))


def _normalize(text: str) -> str:
    # "төсөв" loses its ө when a suffix is added ("төсвийн"); compare both as "төсв".
    return " ".join(text.casefold().replace("төсөв", "төсв").split())


def _term_pattern(term: str) -> re.Pattern[str]:
    """Each word must appear in order; only its first letters (stem) must match."""
    if term.isupper() and len(term) <= 5:
        # Abbreviation such as "ТЕЗ": whole word only, so "тезис" does not match.
        return re.compile(r"(?<!\w)" + re.escape(_normalize(term)) + r"(?!\w)")
    stems = []
    for word in re.findall(r"\w+", _normalize(term)):
        stem = word if len(word) <= 4 else word[: max(4, len(word) - 2)]
        stems.append(re.escape(stem) + r"\w*")
    return re.compile(r"(?<!\w)" + r"[\s,.-]+".join(stems))


def is_definition_question(question: str) -> bool:
    return bool(_DEFINITION.search(question))


_STANDALONE_DEFINITION = re.compile(
    r"^\s*(?:төсвийн\s+тайланд\s+гардаг\s+)?(?P<term>.+?)\s+"
    r"(?:(?:гэж|гэдэг(?:\s+нь)?)\s+(?:юу|хэн|ямар\s+утгатай)\s+(?:вэ|бэ)|"
    r"(?:гэсэн\s+(?:үгийг|нэр\s+томьёог)\s+)?(?:энгийнээр\s+)?"
    r"(?:тайлбарла(?:ач|ж\s+өгөөч)?|ойлгуулаад\s+өгөөч))\s*[.?!]*\s*$",
    re.IGNORECASE,
)


def standalone_definition(question: str, entries: tuple[GlossaryEntry, ...]) -> list[GlossaryEntry]:
    """Find a whole-term request before its words can be mistaken for a calculation."""
    match = _STANDALONE_DEFINITION.fullmatch(question)
    if match is None:
        return []
    subject = _normalize(match["term"].strip(" «»“”\"'"))
    matching_term = next((_normalize(term) for alias, term in ALIASES.items()
                          if _normalize(alias) == subject), subject)
    return [entry for entry in entries if _normalize(entry.term) == matching_term]


def find_terms(question: str, entries: tuple[GlossaryEntry, ...] | list[GlossaryEntry]) -> list[GlossaryEntry]:
    """All glossary entries mentioned in the question, in the order they appear.

    If one match lies inside a longer one ("санхүүжилт" inside "гадаад зээл,
    тусламжийн санхүүжилт"), only the longer term is kept.
    """
    by_term = {entry.term.casefold(): entry for entry in entries}
    names = [(entry.term, entry) for entry in entries]
    names += [(alias, by_term[target.casefold()]) for alias, target in ALIASES.items() if target.casefold() in by_term]
    text = _normalize(question)
    spans: list[tuple[int, int, GlossaryEntry]] = []
    for name, entry in names:
        for match in _term_pattern(name).finditer(text):
            spans.append((match.start(), match.end(), entry))
    kept: list[tuple[int, int, GlossaryEntry]] = []
    for start, end, entry in sorted(spans, key=lambda s: (s[0], -(s[1] - s[0]))):
        if any(start >= k_start and end <= k_end for k_start, k_end, _ in kept):
            continue
        kept.append((start, end, entry))
    result: list[GlossaryEntry] = []
    for _, _, entry in kept:
        if entry not in result:
            result.append(entry)
    return result


def format_related(entries: list[GlossaryEntry], limit: int = 3) -> str:
    """Short 'related terms' block: first sentence only, without the [type] tag."""
    lines = []
    for entry in entries[:limit]:
        text = re.sub(r"^\[[^\]]*\]\s*", "", entry.explanation)
        first_sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
        lines.append(f"- **{entry.term}**: {first_sentence} [Нэр томьёоны толь, мөр {entry.row}]")
    return "Холбогдох нэр томьёо:\n" + "\n".join(lines)


def entry_layers(entries: list[GlossaryEntry]) -> tuple[str, str, tuple[str, ...]]:
    """(the definitions, the examples for the details, the sources) of glossary entries."""
    short = "\n\n".join(f"**{entry.term}** — {entry.explanation}" for entry in entries)
    details = "\n\n".join(f"**{entry.term}** — {entry.example}" for entry in entries if entry.example)
    # two sources in one cell of the CSV are parted by ";", which citizens read as an error (owner, 2026-12-11)
    sources = tuple(f"{entry.source.replace('; ', ' ба ')} [Нэр томьёоны толь, мөр {entry.row}]"
                    + (f" ({entry.source_url})" if entry.source_url and entry.source_url not in entry.source else "")
                    for entry in entries)
    return short, details, sources
