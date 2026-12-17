"""Which dated investment annex answers a question.

The index keeps every version apart (investment_annex, investment_versions). A question that names none is answered
from the version in force: the amended list, else the enacted one, and the submitted bill only when nothing was
enacted for that year or when the question asks for the bill.
"""
from __future__ import annotations

import re
import sqlite3

from .investment_annex import AMENDMENT_STATUS, STATUS as BILL
from .investment_versions import AMENDED_LIST, ENACTED, FIFTH_READING
from .sql_common import _YEAR

IN_FORCE_FIRST = (AMENDMENT_STATUS, AMENDED_LIST, FIFTH_READING, ENACTED, BILL)
ORIGINALS = (ENACTED, FIFTH_READING)
AMENDED = (AMENDMENT_STATUS, AMENDED_LIST)
CURRENT_FROM = 2026  # without a year only these fiscal years are listed; older annexes are used when named

ASKS_BILL = re.compile(r"өргөн\s+мэдүүл|(?:төсвийн|хуулийн)\s+төс(?:өл|л)", re.I)
ASKS_AMENDED = re.compile(r"тодотго|4,?\s*5\s+дахь\s+хэлэлц", re.I)
ASKS_ORIGINAL = re.compile(r"\bанх\s+батал|\bанхны\s+(?:хавсралт|хууль|батлагдсан)", re.I)
ASKS_ENACTED = re.compile(r"батлагдсан|баталсан|батлагдаж", re.I)


def held_versions(connection: sqlite3.Connection) -> set[tuple[int, str]]:
    return {(row[0], row[1]) for row in connection.execute(
        "SELECT DISTINCT fiscal_year, budget_status FROM investments "
        "WHERE record_type = 'project' AND source_page IS NOT NULL")}


def choose(held: set[tuple[int, str]], year: int, question: str) -> str | None:
    """The status of the annex the question is about in `year`, or None when that version is not held."""
    if ASKS_AMENDED.search(question):
        wanted = AMENDED
    elif ASKS_BILL.search(question):
        wanted = (BILL,)
    elif ASKS_ORIGINAL.search(question):
        wanted = ORIGINALS
    elif ASKS_ENACTED.search(question):
        wanted = IN_FORCE_FIRST[:-1]
    else:
        wanted = IN_FORCE_FIRST
    return next((status for status in wanted if (year, status) in held), None)


def annexes_asked(connection: sqlite3.Connection, question: str, *, years: set[int] | None = None
                  ) -> list[tuple[int, str]]:
    """One version for each year the question names, or for the current years when it names none."""
    held = held_versions(connection)
    years = {int(year) for year in _YEAR.findall(question)} if years is None else years
    wanted = years or {year for year, _ in held if year >= CURRENT_FROM}
    return [(year, status) for year in sorted(wanted) if (status := choose(held, year, question))]


def annex_name(year: int, status: str) -> str:
    return {
        AMENDMENT_STATUS: f"{year} оны тодотголын хавсралт (батлагдсан)",
        AMENDED_LIST: f"{year} оны тодотгосон төсвийн төслийн жагсаалт",
        ENACTED: f"{year} оны анх баталсан төсвийн хавсралт",
        FIFTH_READING: f"{year} оны баталсан төсвийн хавсралт (5 дахь хэлэлцүүлгийн эх)",
        BILL: f"{year} оны төсвийн төсөл (УИХ-д өргөн мэдүүлсэн)",
    }.get(status, f"{year} оны {status}")


def annex_notes(annexes: list[tuple[int, str]]) -> str:
    """What a reader must know about the versions shown, one sentence each."""
    notes = []
    for year, status in annexes:
        if status == AMENDMENT_STATUS:
            notes.append(f"{year} оных нь тодотголын хавсралт.")
        elif status == BILL:
            notes.append(f"{year} оных нь УИХ-д өргөн мэдүүлсэн төслийн хавсралт.")
        elif status == FIFTH_READING:
            notes.append(f"{year} оных нь 5 дахь хэлэлцүүлгийн хавсралт, нийт дүн нь баталсан хуультай тэнцсэн.")
        elif status == ENACTED and year < 2025:
            notes.append(f"{year} оны анх баталсан төсөвт соёл, спорт тусдаа сайдын багцад байсан. Аялал жуулчлал, "
                         "залуучуудын төслийг өөр сайдын багцаас ялгаж болохгүй тул оруулаагүй.")
    if len(annexes) > 1:
        notes.append("Өөр оны хавсралтуудыг нэмээгүй.")
    return " ".join(notes)
