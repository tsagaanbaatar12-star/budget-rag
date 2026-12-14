"""Repeatable citizen benchmark. Run with python -m budget_rag.benchmark.

The frozen expectations come from the public index and hand-defined criteria,
never from the assistant's output. A pass is a text/source check, not human review.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .answer import Answer, answer_layers
from .config import PROJECT_ROOT, PUBLIC_INDEX_PATH, Settings
from .db import connect_readonly

BANK = PROJECT_ROOT / "eval" / "citizens500.csv"
LABELS = {
    "B": "Төсөв, гүйцэтгэл", "T": "Шилэн данс", "I": "Хөрөнгө оруулалт",
    "L": "Хууль, нэр томьёо", "C": "Харьцуулалт, тооцоо", "M": "Олон нөхцөл",
    "P": "Бодлого, үр дүн", "R": "Галиг, бичгийн алдаа", "X": "Санд байхгүй",
    "D": "Ярианы үргэлжлэл", "A": "Буруу таамаг",
}
MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"
SCALES = {"мянга": 1000, "мянган": 1000, "сая": 10**6, "тэрбум": 10**9, "их наяд": 10**12}
NUMBER = re.compile(
    r"(?<![\w.,+-])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?!\d|[.,]\d)"
    r"(?:\s*(их наяд|тэрбум|сая|мянган?)(?!\w))?"
    r"(?:\s*(төгрөг|₮|%|хувь|хувиар))?"
)


@dataclass(frozen=True)
class Case:
    id: str
    split: str
    category: str
    context: str
    question: str
    targets: str
    facts: str
    sources: str
    basis: str

    @property
    def checks(self) -> list[str]:
        return self.facts.split(";") if self.facts else []


def load_bank(path: Path = BANK) -> list[Case]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        cases = [Case(**row) for row in csv.DictReader(handle)]
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ValueError("Хоосон сан эсвэл давхардсан ID")
    if len({(c.context, c.question) for c in cases}) != len(cases):
        raise ValueError("Асуулт давхардсан")
    for c in cases:
        if (c.category not in LABELS or c.split not in {"dev", "holdout"} or not c.question.strip()
                or not c.basis or bool(c.context) != (c.category == "D")
                or (c.category != "X" and not (c.targets and c.sources and c.facts))):
            raise ValueError(c.id)
        for check in c.checks:
            kind, value = check.split(":", 1)
            if kind == "text":
                if re.compile(value).search(""):
                    raise ValueError(check)
            elif kind not in {"mnt", "pct", "n"} or not Decimal(value).is_finite():
                raise ValueError(check)
    return cases


def number_matches(kind: str, expected: Decimal, text: str) -> bool:
    """Accept display rounding at the stated unit, never a bare amount as a percent."""
    for whole, fraction, scale, unit in NUMBER.findall(text):
        if unit in ("%", "хувь", "хувиар"):
            actual_kind = "pct"
        elif unit or scale:
            actual_kind = "mnt"
        else:
            actual_kind = "n"
        if kind != actual_kind:
            continue
        value = Decimal(whole.replace(",", "") + fraction)
        factor = SCALES.get(scale, 1)
        if value * factor == expected:
            return True
        if kind != "n" and fraction and value:
            tolerance = Decimal(factor).scaleb(1 - len(fraction)) / 2
            if abs(value * factor - expected) <= tolerance:
                return True
    return False


def matches(check: str, text: str) -> bool:
    kind, value = check.split(":", 1)
    if kind == "text":
        return bool(re.search(value, text, re.I))
    return number_matches(kind, Decimal(value), text)


def source_matches(expected: str, citations: str) -> bool:
    # No prefix matches between months 1 / 10, pages 3 / 32, or clauses 6.1 / 6.1.2.
    return bool(re.search(r"(?<!\w)" + re.escape(expected) + r"(?!\w|\.\d)", citations, re.I))


def judge(case: Case, answer: Answer, route) -> dict:
    """Check the short answer, separately from the links in the expanded source list."""
    body = " ".join(answer.short.replace("**", "").split())
    # Never borrow facts from appended excerpts. A SQL answer can precede them.
    lead, marker, _ = body.partition("Тохирох баримтын хэсгүүд олдлоо")
    excerpts = bool(marker and not lead.strip())
    body = lead.strip()
    missing = body.startswith(MISSING)
    target = route.dataset or route.kind
    if case.category == "X":
        other = "одоогийн санд алга" in body
        return dict(status="pass" if missing else "partial" if other else "fail",
                    reason="" if missing else "wording" if other else "no_refusal",
                    target=target, route_ok=None, facts_ok=None, numeric_ok=None, sources_ok=None,
                    missed=[], absent=[])
    route_ok = bool({target, route.kind} & set(case.targets.split("|")))
    citations = "\n".join(answer.sources)
    if "**Бүх эх сурвалж**" in answer.details:
        citations += "\n" + answer.details.split("**Бүх эх сурвалж**", 1)[1]
    # For a law or investment entry the section / project must belong to the cited URL.
    expected = case.sources.split(";")
    if len(expected) == 2 and expected[0].startswith("https://") and not expected[1].startswith("https://"):
        citations = "\n".join(line for line in citations.splitlines() if source_matches(expected[0], line))
    absent = [s for s in expected if not source_matches(s, citations)]
    missed = [f for f in case.checks if not matches(f, body)]
    numbers = [f for f in case.checks if not f.startswith("text:")]
    if missing:
        status, reason = "fail", "unexpected_refusal"
    elif excerpts:
        status, reason = ("partial" if not absent else "fail"), "excerpts_only"
    elif not missed and not absent:
        status, reason = "pass", ""
    elif not missed:
        status, reason = "partial", "source"
    elif len(missed) < len(case.checks):
        status, reason = "partial", "incomplete"
    else:
        status, reason = "fail", "fact" if route_ok else "route"
    return dict(status=status, reason=reason, target=target, route_ok=route_ok,
                facts_ok=not (missed or missing or excerpts), sources_ok=not absent,
                numeric_ok=not (missing or excerpts or any(f in missed for f in numbers)) if numbers else None,
                missed=missed, absent=absent)


def run(connection, cases: list[Case], settings: Settings) -> list[dict]:
    results = []
    for c in cases:
        if len(cases) >= 50 and len(results) % 50 == 0:
            print(f"{len(results)}/{len(cases)} · {c.id}", flush=True)
        start = time.perf_counter()
        row = dict(id=c.id, split=c.split, category=c.category, question=c.question, context=c.context)
        try:
            if c.context:
                # Streamlit renders history, but currently sends only the new question to answer_layers.
                previous, _ = answer_layers(connection, settings, c.context)
                row["previous"] = previous.short
                start = time.perf_counter()
            answer, route = answer_layers(connection, settings, c.question)
            row["ms"] = round((time.perf_counter() - start) * 1000, 2)
            row.update(judge(c, answer, route))
            row.update(short=answer.short, sources=answer.sources, note=answer.note,
                       route=route.kind, evidence=answer.evidence)
        except Exception as exc:
            # Keep failures in the denominator. Never write API keys or exception payloads.
            row.update(status="fail", reason="error", exception=type(exc).__name__,
                       route_ok=False if c.targets else None, sources_ok=False if c.sources else None,
                       facts_ok=False if c.facts else None,
                       numeric_ok=False if any(not f.startswith("text:") for f in c.checks) else None)
        results.append(row)
    return results


def summary(results: list[dict]) -> dict:
    stats = Counter(r["status"] for r in results)
    metrics = {}
    for name in ["route_ok", "facts_ok", "numeric_ok", "sources_ok"]:
        values = [r[name] for r in results if r[name] is not None]
        metrics[name] = [sum(values), len(values)]
    times = sorted(r["ms"] for r in results if "ms" in r)
    return dict(total=len(results), passed=stats["pass"], partial=stats["partial"], failed=stats["fail"],
                reasons=dict(Counter(r["reason"] for r in results if r["reason"])),
                p95_ms=times[math.ceil(.95 * len(times)) - 1] if times else None, **metrics)


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    parser.add_argument("--index", type=Path, default=PUBLIC_INDEX_PATH)
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "eval" / "results" / "citizens500")
    args = parser.parse_args()
    cases = [c for c in load_bank() if args.split == "all" or c.split == args.split]
    # No Settings.load(), no .env, no remote embedding or generation. Production fallback to lexical search.
    settings = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    with closing(connect_readonly(args.index)) as db:
        results = run(db, cases, settings)
    return save_report(results, args.index, args.out, args.split)


def save_report(results: list[dict], index: Path, out: Path, split: str) -> int:
    groups = {"all": results}
    for key in ("split", "category"):
        for value in dict.fromkeys(r[key] for r in results):
            groups[value] = [r for r in results if r[key] == value]
    report = {k: summary(group) for k, group in groups.items()}
    out.mkdir(parents=True, exist_ok=True)
    for name, data in [("answers", results), ("summary", dict(index=digest(index), bank=digest(BANK),
                                                            mode="offline", groups=report))]:
        path = out / f"{split}-{name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Бүлэг | Нийт | Тэнцсэн | Дутуу | Тэнцээгүй | Тэнцсэн хувь")
    for key, s in report.items():
        print(f"{LABELS.get(key, key)} | {s['total']} | {s['passed']} | {s['partial']} | {s['failed']} "
              f"| {s['passed'] / s['total']:.1%}")
    print(report["all"])
    print(out)
    return int(any(r["reason"] == "error" for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
