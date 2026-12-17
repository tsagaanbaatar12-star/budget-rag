"""Who did the work, from the ministry's internal audit reports: fixed answers, no model.

The owner's question "Yam nemelteer ajil guitsetguulsen yamar baiguullaguud baina" (2026-12-17) asks which
companies the ministry gave additional work to. The answer is in AUD-02, the internal audit of 2026-03-03 on five
buildings whose 2026 additional work goes to the original contractor without a tender; document search found the
Nomadic festival's inspection (AUD-04) instead. Both audits' contractor tables are typed into
audit_contracts.json (amounts and names as printed, individuals included: owner 2026-12-17); every percentage and
total is checked against its parts when the file is read (`problems`).
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from .sql_common import SqlResult

RECORDS = Path(__file__).with_name("audit_contracts.json")

# additional work (нэмэлт ажил) and who did it / got the contract
_ADDITIONAL = re.compile(r"нэмэлт\w*\s+ажи?л", re.I)
_FESTIVAL = re.compile(r"нүүдэлчин", re.I)
_DIRECT = re.compile(r"шууд\s+гэрээ", re.I)
# how the law treats it, not who got it: left to document search
_RULE = re.compile(r"тохиолдол|болох\s+вэ|болох\s+уу|болдог|журам|хуул|гэж\s+юу|яагаад|шалтгаан", re.I)
_WHO = re.compile(r"байгууллаг|компани|гүйцэтгэгч|гүйцэтгүүл|гэрээлс|гэрээ\s*байгуул|хэн\b|хэнд|хэнтэй|ямар|аль\b|"
                  r"нийлүүлэгч|жагсаалт", re.I)


@lru_cache(maxsize=1)
def records() -> dict:
    return json.loads(RECORDS.read_text(encoding="utf-8"))


def problems(data: dict | None = None) -> list[str]:
    """Figures in the file that do not agree with their own parts (the audit's rounding allows 0.1)."""
    data = data or records()
    found = []
    for work in data["additional_works"]:
        original = Decimal(work["original_mnt"]) / 1_000_000
        added, before = Decimal(work["added_2026_million"]), Decimal(work["added_before_million"])
        if abs(added / original * 100 - Decimal(work["added_percent"])) > Decimal("0.1"):
            found.append(f"{work['project']}: {work['added_percent']}% ≠ {added} / {original:.1f}")
        if abs((added + before) / original * 100 - Decimal(work["added_total_percent"])) > Decimal("0.1"):
            found.append(f"{work['project']}: нийт {work['added_total_percent']}% ≠ ({before} + {added}) / {original:.1f}")
    contracted = sum(Decimal(row["amount_thousand"]) for row in data["festival_contracts"])
    if contracted != Decimal(data["festival_totals"]["contracted_thousand"]):
        found.append(f"Хүснэгт 5: мөрүүдийн нийлбэр {contracted} ≠ {data['festival_totals']['contracted_thousand']}")
    return found


def asked(question: str) -> set[str]:
    """Which tables the question is about: "additional" (AUD-02), "festival" (AUD-04 Table 5), none."""
    if not _WHO.search(question) or _RULE.search(question):
        return set()
    kinds = set()
    if _ADDITIONAL.search(question):
        kinds.add("additional")
    if _FESTIVAL.search(question) and re.search(r"гүйцэтгэгч|гүйцэтгүүл|гэрээ|нийлүүлэгч|компани|байгууллаг|хэн|хийлгэ",
                                                question, re.I):
        kinds.add("festival")
    if _DIRECT.search(question) and not kinds:
        kinds = {"additional", "festival"}
    return kinds


def _million(value: Decimal) -> str:
    return f"{value:,.1f} сая ₮"


def _source(document: str, pages: list[int]) -> str:
    doc = records()["documents"][document]
    when = f", {doc['date']}" if doc["date"] else ""
    return (f"{doc['publisher']}: {doc['title']}{when} — PDF х. {', '.join(map(str, sorted(set(pages))))} — "
            f"[эх сурвалж]({doc['url']})")


def _additional() -> tuple[list[str], list[str], list[str], list[str]]:
    """(short lines, detail lines, sources, chunk ids)."""
    works = records()["additional_works"]
    short = [f"Яамны дотоод аудит ({records()['documents']['AUD-02']['date']}) 2026 оны хөрөнгө оруулалтын жагсаалтад "
             f"нэмэлт ажлын төсөв батлагдсан {len(works)} барилгын нэмэлт ажлыг анхны гүйцэтгэгчтэй нь тендергүйгээр, "
             "шууд гэрээгээр хийлгэх боломжийг шалгасан. Хуулиар нэмэлт ажил анхны гэрээний 15%-иас хэтрэхгүй бол шууд "
             "гэрээ байгуулж болно (Төрийн болон орон нутгийн өмчийн хөрөнгөөр бараа, ажил, үйлчилгээ худалдан авах тухай "
             "хуулийн 36.1.4)."]
    details = []
    for work in works:
        verdict = "шууд гэрээ байгуулах үндэслэлтэй" if work["lawful"] else "шууд гэрээ байгуулах үндэслэлгүй, тендер зарлах"
        short.append(f"- **{work['contractor']}**: {work['project']} ({work['place']}), 2026 оны нэмэлт ажил "
                     f"{_million(Decimal(work['added_2026_million']))}, анхны гэрээний {work['added_percent']}%. "
                     f"Аудитын дүгнэлт: {verdict}.")
        lines = [f"**{work['project']}** ({work['place']}, {work['project_code']}, {work['sector'].lower()})",
                 f"- Гүйцэтгэгч: {work['contractor']}",
                 f"- Анхны гэрээ: {work['original_contract']}, {work['original_date']}, "
                 f"{work['original_mnt']:,} ₮" + (f" ({work['original_note']})" if work.get("original_note") else ""),
                 f"- 2026 оны нэмэлт ажил: {_million(Decimal(work['added_2026_million']))}, анхны гэрээний "
                 f"{work['added_percent']}%"]
        if Decimal(work["added_before_million"]):
            lines.append(f"- Өмнө нь нэмсэн: {_million(Decimal(work['added_before_million']))}. Бүгдийг нь нэмбэл анхны "
                         f"гэрээний {work['added_total_percent']}%")
        lines.append(f"- Аудитын дүгнэлт: {work['verdict']}")
        if work.get("note"):
            lines.append(f"- {work['note']}")
        if work.get("original_date_note"):
            lines.append(f"- {work['original_date_note']}")
        details.append("\n".join(lines))
    pages = [page for work in works for page in work["pages"]] + [1, 6]
    chunks = [chunk for work in works for chunk in work["chunks"]]
    return short, details, [_source("AUD-02", pages)], chunks


def _festival() -> tuple[list[str], list[str], list[str], list[str]]:
    rows = records()["festival_contracts"]
    totals = records()["festival_totals"]
    thousand = lambda value: Decimal(value) / 1000  # noqa: E731 — the audit's tables are in thousand ₮
    short = [f"«Нүүдэлчин» наадмын хяналт шалгалтын {totals['table']}-д Соёл, урлагийн газар «Өвлөн уламжлагчдыг "
             f"алдаршуулах зардал»-аар {len(rows)} иргэн, аж ахуйн нэгжтэй гэрээ байгуулсан (тушаалаар {_million(thousand(totals['ordered_thousand']))}, "
             f"гэрээгээр {_million(thousand(totals['contracted_thousand']))}):"]
    short += [f"- **{row['contractor']}**: {row['item'].lower()}, {_million(thousand(row['amount_thousand']))} "
              f"({row['contract']}, {row['date']})" for row in rows]
    short.append("Мөн тендер нь амжилтгүй болсон 3 ажлыг (303.3 сая ₮) шууд гэрээгээр гүйцэтгүүлсэн гэж аудит бичсэн боловч "
                 "тэдгээрийн гүйцэтгэгчийг нэрлээгүй.")
    pages = [page for row in rows for page in row["pages"]]
    chunks = [chunk for row in rows for chunk in row["chunks"]] + totals["chunks"] + ["AUD-04-P0013::part2"]
    return short, [], [_source("AUD-04", pages)], chunks


def answer(question: str) -> tuple[SqlResult, tuple[str, ...]] | None:
    """(the fixed answer, the audit excerpts it rests on) or None when the question is not about these tables."""
    kinds = asked(question)
    if not kinds:
        return None
    short: list[str] = []
    details: list[str] = []
    sources: list[str] = []
    chunks: list[str] = []
    for kind, build in (("additional", _additional), ("festival", _festival)):
        if kind in kinds:
            part = build()
            short += part[0] + [""]
            details += part[1]
            sources += part[2]
            chunks += part[3]
    caveats = ("Эдгээр нь яамны дотоод аудитын тайланд нэрлэсэн гэрээнүүд, яамны бүх гүйцэтгэгчийн жагсаалт биш. "
               "Нэрийг аудитад бичсэнээр нь харуулав.",
               "Дүнг аудитын тайлангаас гараар хуулж оруулсан, тайлантай тулгаж нягтална уу.")
    listed = "\n".join(short).strip()
    # the short answer lists every contractor; the details add each contract's numbers, dates and notes
    if details:
        return (SqlResult("\n\n".join(details), tuple(sources), caveats, summary=listed),
                tuple(dict.fromkeys(chunks)))
    return SqlResult(listed, tuple(sources), caveats), tuple(dict.fromkeys(chunks))
