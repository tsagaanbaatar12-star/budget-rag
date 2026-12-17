"""National figures from the State Budget Law page saved from legalinfo.mn.

The page has two tabs we use: "Эрх зүйн акт" (the law in force, amendments included) and
"Анхны эх" (the text as first enacted). Both hold the same articles. legalinfo does not serve
"Анхны эх" for every law (the 2023, 2024 and 2025 laws have none): the text as enacted then comes from
parliament's own files (law_originals.py), and where no file is saved the figures are simply absent.

  3    revenue each budget governor (ТЕЗ) collects, with the collecting agencies
  4    balanced revenue (one figure)
  5    principal repayments of debt per ТЕЗ
  6.1  spending per ТЕЗ (current / capital ...)
  6.2  repayable financing given to a ТЕЗ (on-lending)
  7    total expenditure (one figure)
  8    capital investment (one figure)

The tables are irregular HTML (merged cells, several paragraphs in one cell, an amount printed
before its label), so we read the text paragraphs in order: a row number, the ТЕЗ name, then
labels and amounts. The first amount of a row is the ТЕЗ total; the other amounts belong to the
labels in the same order. Every row is checked (its parts add up to its total) and so is the whole
expenditure (article 7 = 6.1 + 6.2 - 5); any mismatch raises, so a wrong reading never reaches an
answer. Amounts are in million MNT at the source and stored as integer hundredths of a tögrög.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .config import DATA_ROOT

LAWS_DIR = DATA_ROOT / "laws"
# fiscal year -> (saved page, its address). Add a year by saving its legalinfo page here.
BUDGET_LAWS = {
    2023: (LAWS_DIR / "2023_tosviin_tuhai_huuli_legalinfo.html",   # amended 2023-06-16; no "Анхны эх" tab
           "https://legalinfo.mn/mn/detail?lawId=16532001935011"),
    2024: (LAWS_DIR / "2024_tosviin_tuhai_huuli_legalinfo.html",
           "https://legalinfo.mn/mn/detail?lawId=16960457247471"),
    2025: (LAWS_DIR / "2025_tosviin_tuhai_huuli_legalinfo.html",
           "https://legalinfo.mn/mn/detail?lawId=17333359498301"),
    2026: (LAWS_DIR / "2026_tosviin_tuhai_huuli_legalinfo.html",
           "https://legalinfo.mn/mn/detail?lawId=17434225418322"),
    2027: (LAWS_DIR / "2027_tosviin_tuhai_huuli_legalinfo.html",   # enacted 2026-11-13, never amended so far
           "https://legalinfo.mn/mn/detail?lawId=17945013167532"),
}
ORIGINAL = "анх баталсан хууль"
AMENDED = "тодотгосон хууль"
TABLE_ARTICLES = ("3", "5", "6.1", "6.2")
SINGLE_ARTICLES = ("4", "7", "8")
MAX_ROUNDING = Decimal("1.0")  # million MNT: the law's own totals are rounded to 0.1 per line

_AMOUNT = re.compile(r"-?\d{1,3}(?:,\d{3})*\.\d")
_ARTICLE = re.compile(r"^(\d+)\s+(?:дүгээр|дугаар)\s+зүйл\.", re.IGNORECASE)
_SKIP = re.compile(r"^(?:/|\[|#|Хэвлэх$|Д/д$|Дүн|/?сая төгрөг|Төсвийн ерөнхийлөн захирагч$)", re.IGNORECASE)
_AMENDED_ON = re.compile(r"(\d{4}) оны (\d{1,2}) дугаар сарын (\d{1,2})-н\w* өдрийн хуулиар")
_ENACTED_ON = re.compile(r"^(\d{4}) оны (\d{1,2}) сарын (\d{1,2}) өдөр$")


@dataclass(frozen=True)
class LawRow:
    fiscal_year: int
    status: str          # ORIGINAL / AMENDED
    as_of: str           # date of that version, YYYY-MM-DD
    article: str         # "3", "4", "5", "6.1", "6.2", "7", "8"
    row_no: int          # Д/д in the article's table; 0 = the article's single figure
    governor: str        # төсвийн ерөнхийлөн захирагч; "" for a single figure
    item: str            # "" = the governor's total; else a part ("Урсгал зардал", "Татварын ерөнхий газар")
    level: int           # 0 total, 1 part of the total, 2 "үүнээс ..." = part of the part above it
    amount_million: Decimal
    source_url: str


def parse_law(path: Path, fiscal_year: int, url: str) -> list[LawRow]:
    """All rows of both versions (the in-force tab only when the law was amended)."""
    page = path.read_text(encoding="utf-8")
    rows: list[LawRow] = []
    in_force = _paragraphs(_tab(page, "Эрх зүйн акт"))
    amended_on = sorted("{}-{:0>2}-{:0>2}".format(*m) for m in _AMENDED_ON.findall("\n".join(in_force)))
    if _has_tab(page, "Анхны эх"):
        original = _paragraphs(_tab(page, "Анхны эх"))
        rows += _version(original, fiscal_year, ORIGINAL, _enacted_on(original), url)
    elif not amended_on:  # no "Анхны эх" tab, never amended: the in-force text is the original one
        rows += _version(in_force, fiscal_year, ORIGINAL, _enacted_on(in_force), url)
    if amended_on:  # never amended -> the in-force text is the original one
        rows += _version(in_force, fiscal_year, AMENDED, amended_on[-1], url)
    return rows


def parse_original(law) -> list[LawRow]:
    """The first-enacted version from the text law_originals.py prepared."""
    lines = law.text_path.read_text(encoding="utf-8").splitlines()
    return _version(lines, law.fiscal_year, ORIGINAL, law.enacted_on, law.url)


def _has_tab(page: str, label: str) -> bool:
    return re.search(r'href="#([\w-]+)"[^>]*>\s*(?:<[^>]+>\s*)*' + label, page) is not None


def _tab(page: str, label: str) -> str:
    """The HTML of the tab whose link text is `label`."""
    link = re.search(r'href="#([\w-]+)"[^>]*>\s*(?:<[^>]+>\s*)*' + label, page)
    if not link:
        raise ValueError(f"Хуулийн хуудсанд \"{label}\" таб олдсонгүй.")
    start = page.index(f'id="{link.group(1)}"')
    end = page.find("tab-pane", start + 20)
    return page[start:end if end > 0 else len(page)]


def _paragraphs(fragment: str) -> list[str]:
    """Text paragraphs in reading order, one per HTML element."""
    fragment = re.sub(r"(?is)<(script|style).*?</\1>", " ", fragment)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", "\n", fragment))
    return [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]


def _enacted_on(lines: list[str]) -> str:
    match = next((m for m in map(_ENACTED_ON.match, lines) if m), None)
    if not match:
        raise ValueError("Хуулийн баталсан огноо олдсонгүй.")
    year, month, day = match.groups()
    return f"{year}-{month:0>2}-{day:0>2}"


def _version(lines: list[str], fiscal_year: int, status: str, as_of: str, url: str) -> list[LawRow]:
    rows: list[LawRow] = []

    def add(article: str, row_no: int, governor: str, item: str, level: int, amount: Decimal) -> None:
        rows.append(LawRow(fiscal_year, status, as_of, article, row_no, governor, item, level, amount, url))

    for article in SINGLE_ARTICLES:
        heading = lines[_article_start(lines, article)]
        amount = _AMOUNT.search(heading.split("сая төгрөг")[0][-25:])
        if not amount:
            raise ValueError(f"{status}: {article}-р зүйлийн дүн олдсонгүй: {heading[:80]}")
        add(article, 0, "", "", 0, _million(amount.group(0)))
    for article in TABLE_ARTICLES:
        for row_no, governor, total, parts in _table(_article_lines(lines, article), f"{status} {article}"):
            add(article, row_no, governor, "", 0, total)
            for item, amount in parts:
                part_of_part = item.lower().startswith("үүнээс")
                item = re.sub(r"^үүнээс:\s*", "үүнээс: ", item, flags=re.IGNORECASE)  # "үүнээс:Зээл" = "үүнээс: Зээл"
                add(article, row_no, governor, item, 2 if part_of_part else 1, amount)
    _check_expenditure(rows, status)
    return rows


def _article_start(lines: list[str], article: str) -> int:
    for i, line in enumerate(lines):
        if "." in article and line.startswith(article + "."):
            return i
        match = _ARTICLE.match(line)
        if match and match.group(1) == article:
            return i
    raise ValueError(f"Хуулийн {article}-р зүйл олдсонгүй.")


def _article_lines(lines: list[str], article: str) -> list[str]:
    """Paragraphs from the article's heading to the next article (or 6.1 -> 6.2)."""
    start = _article_start(lines, article)
    following = {"3": "4", "5": "6", "6.1": "6.2", "6.2": "7"}[article]
    return lines[start + 1:_article_start(lines, following)]


def _table(lines: list[str], where: str) -> list[tuple[int, str, Decimal, list[tuple[str, Decimal]]]]:
    """(row number, ТЕЗ, total, [(part, amount)]) for each numbered row; rows are numbered 1, 2, 3 ..."""
    raw: list[dict] = []
    for token in lines:
        if token == str(len(raw) + 1):
            raw.append({"no": len(raw) + 1, "name": "", "labels": [], "amounts": []})
        elif not raw or _SKIP.match(token):
            continue
        elif _AMOUNT.fullmatch(token):
            raw[-1]["amounts"].append(_million(token))
        elif not raw[-1]["name"]:
            raw[-1]["name"] = token
        elif token[0].islower() and not token.lower().startswith("үүнээс"):
            # a long label wrapped into two paragraphs: "...сангаас улсын" + "эмнэлэгт олгох ..."
            if raw[-1]["labels"]:
                raw[-1]["labels"][-1] += " " + token
            else:
                raw[-1]["name"] += " " + token
        else:
            raw[-1]["labels"].append(token)
    if not raw:
        raise ValueError(f"{where}: хүснэгтийн мөр олдсонгүй.")
    result = []
    for row in raw:
        name, labels, amounts = row["name"], row["labels"], row["amounts"]
        if not name or not amounts or len(labels) != len(amounts) - 1:
            raise ValueError(f"{where} мөр {row['no']} ({name}): {len(labels)} нэр, {len(amounts)} дүн — уншиж чадсангүй.")
        total, parts = amounts[0], list(zip(labels, amounts[1:]))
        main_parts = [amount for label, amount in parts if not label.lower().startswith("үүнээс")]
        if main_parts and abs(sum(main_parts) - total) > MAX_ROUNDING:
            raise ValueError(f"{where} мөр {row['no']} ({name}): хэсгүүдийн нийлбэр {sum(main_parts)} ≠ {total}.")
        result.append((row["no"], name, total, parts))
    return result


def expenditure_gap(rows: list[LawRow]) -> Decimal:
    """(6.1 + 6.2 - 5) - article 7, in million MNT, for the rows of one version.

    Article 7 (expenditure) = ТЕЗ spending (6.1) + on-lending (6.2) - debt principal repayments (5):
    exact to 0.2 million in the amended 2026 law. The 2026 law as first enacted is 5,799.2 million
    off although every row adds up — the published text itself; answers name such a gap.
    """
    def total(article: str) -> Decimal:
        return sum((r.amount_million for r in rows if r.article == article and r.level == 0), Decimal(0))

    return total("6.1") + total("6.2") - total("5") - total("7")


def _check_expenditure(rows: list[LawRow], status: str) -> None:
    """A gap above 0.1% of article 7 means a table was misread (a whole row lost or doubled)."""
    expenditure = next(r.amount_million for r in rows if r.article == "7")
    gap = expenditure_gap(rows)
    if abs(gap) > expenditure / 1000:
        raise ValueError(f"{status}: 6.1 + 6.2 - 5 нь 7-р зүйлээс {gap} саяар зөрж байна — хүснэгт буруу уншигдсан байж болзошгүй.")


def _million(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))
