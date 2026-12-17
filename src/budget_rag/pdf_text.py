"""PDF text without the PDF's line wrapping, for excerpts shown to citizens and given to the model.

A PDF table comes out of the text extractor one cell fragment per line:

    1
    Маркетингийн
    сурталчилгаа,
    контент бүтээх ажил
    СУГ/20250303057 195,000.0

so a row's name and its amount never stood on the same line (owner's screenshot, 2026-12-17). Here a line is
joined to the one before unless the one before ends a sentence or this one starts something new (a row number
followed by a capital letter, a numbered clause, "№", "Хүснэгт", a total, a bullet). Only line breaks change:
every word and figure stays as published.
"""

from __future__ import annotations

import re

# What starts a new line: a table row ("1", "3 Шууд …"; "1 байгууллага …" in lower case is the cell before it
# wrapping), a numbered clause ("12. ", "5.2.Өвлөн"), a table's header or total, a bullet.
_STARTS = re.compile(
    r"^(?:\d{1,3}(?:\s+[А-ЯЁӨҮA-Z«“\"]|$)"
    r"|\d{1,3}(?:\.\d{1,3})*\.\s*\S"
    r"|\d{1,3}\)\s"
    r"|№|Хүснэгт\b|Нийт\s+дүн\b|Тушаалын\s+дүн\b|Үүнд\b|[-•–]\s)"
)
_ENDS = (".", ":", ";", "!", "?")


def unwrap(text: str) -> str:
    lines: list[str] = []
    open_line = False  # the last line goes on in the next one
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line:
            if lines and lines[-1]:
                lines.append("")
            open_line = False
            continue
        if lines and lines[-1] and open_line and not _STARTS.match(line):
            lines[-1] += " " + line
        else:
            lines.append(line)
        open_line = not lines[-1].endswith(_ENDS)
    return "\n".join(lines).strip()
