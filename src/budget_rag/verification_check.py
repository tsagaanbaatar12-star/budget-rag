"""How well the RAG citation check (`verification.verify_rag`) tells a true answer from a reversed one.

`eval/verification_cases.jsonl` holds answers Gemini really wrote, each with the numbered evidence it was checked
against (captured 2026-12-17; public documents only). For every cited sentence of an answer the check accepts,
one copy of the answer has that sentence's main verb turned around ("гүйцэтгүүлсэн" → "гүйцэтгүүлээгүй",
"ирүүлээгүй" → "ирүүлсэн"). A good check accepts the true answers and refuses the reversed ones.
`python -m budget_rag eval --verification` prints both rates.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .config import PROJECT_ROOT
from .verification import verify_rag

CASES_PATH = PROJECT_ROOT / "eval" / "verification_cases.jsonl"

_POSITIVE = {"аа": "сан", "ээ": "сэн", "оо": "сон", "өө": "сөн"}


def _harmony(stem: str) -> str:
    """The vowel a suffix takes after this stem (the stem's last vowel; и is neutral)."""
    for letter in reversed(stem):
        if letter in "ау":
            return "а"
        if letter in "эү":
            return "э"
        if letter in "оө":
            return letter
    return "э"

# a verb's finite forms the model ends a sentence with: past -сан, -жээ/-чээ, -лаа (the vowel kept for harmony)
_PAST = re.compile(r"([а-яёөү]{2,}?)(?:с([аэоө])н|[жч](э)э|л([аэоө])\4)(?=[^а-яёөү]|$)")
_NEGATIVE = re.compile(r"([а-яёөү]{3,}?)(аа|ээ|оо|өө)гүй(?=[^а-яёөү]|$)")


def _negated(stem: str) -> str:
    """"гүйцэтгүүл" → "гүйцэтгүүлээгүй"; a long vowel takes г ("заа" → "заагаагүй"), a short one merges."""
    vowel = _harmony(stem)
    if re.search(r"(аа|ээ|оо|өө|уу|үү)$", stem):
        return stem + "г" + vowel * 2 + "гүй"
    return re.sub(r"[аэоөуү]$", "", stem) + vowel * 2 + "гүй"  # "шалга" → "шалгаагүй"


def _turn(sentence: str) -> tuple[str, str] | None:
    """(the sentence with its last verb turned around, that verb as written), or None."""
    found = [(m.start(), m.end(), _negated(m.group(1))) for m in _PAST.finditer(sentence)]
    found += [(m.start(), m.end(), m.group(1) + _POSITIVE[m.group(2)]) for m in _NEGATIVE.finditer(sentence)]
    if not found:
        return None
    start, end, word = max(found)
    return sentence[:start] + word + sentence[end:], sentence[start:end]


def flip(sentence: str) -> str | None:
    """The sentence with its last verb turned around, or None when it has none the rule knows."""
    turned = _turn(sentence)
    return turned[0] if turned else None


def _cited_sentences(text: str) -> list[str]:
    return [line for line in re.split(r"(?<=[.!?])\s+|\n+", text) if re.search(r"\[E\d", line)]


def _cited(sentence: str, evidence: list[str]) -> str:
    labels = {int(n) for group in re.findall(r"\[E[\dE, ]+\]", sentence) for n in re.findall(r"\d+", group)}
    return "\n".join(evidence[label - 1] for label in labels if 0 < label <= len(evidence)).casefold()


@dataclass(frozen=True)
class Measure:
    answers: int
    accepted: int
    stated: int  # reversed verbs the cited excerpt itself states
    stated_refused: int
    framing: int  # reversed verbs only the model wrote ("заасан", "дүгнэжээ"): no word check can see them
    framing_refused: int

    def lines(self) -> list[str]:
        share = (lambda a, b: f"{a}/{b} ({a / b:.0%})" if b else "0/0")
        return [f"Үнэн хариултыг хүлээн авсан: {share(self.accepted, self.answers)}",
                f"Эх баримтад байгаа үйл үгийг эсрэгээр нь эргүүлсэн хувилбарыг татгалзсан: "
                f"{share(self.stated_refused, self.stated)}",
                f"Зөвхөн загварын бичсэн үйл үгийг эргүүлсэн хувилбарыг татгалзсан: "
                f"{share(self.framing_refused, self.framing)} (эх баримтад тэр үг байхгүй тул үгээр шалгах боломжгүй)"]


def measure(cases: list[dict]) -> Measure:
    counts = {"answers": len(cases), "accepted": 0, "stated": 0, "stated_refused": 0, "framing": 0,
              "framing_refused": 0}
    for case in cases:
        text, evidence = case["text"], case["evidence"]
        if not verify_rag(text, evidence):
            continue
        counts["accepted"] += 1
        for sentence in _cited_sentences(text):
            turned = _turn(sentence)
            if turned is None or turned[0] == sentence:
                continue
            kind = "stated" if turned[1].casefold() in _cited(sentence, evidence) else "framing"
            counts[kind] += 1
            counts[kind + "_refused"] += not verify_rag(text.replace(sentence, turned[0], 1), evidence)
    return Measure(**counts)


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
