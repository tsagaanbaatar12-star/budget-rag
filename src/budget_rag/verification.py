"""Verify row-backed claims against the SQLite snapshot before displaying them."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import sqlite3
    from .sql_common import SqlResult

Table = Literal["national_budget", "budget_facts", "investments"]
# Neither the question nor the model chooses a SQL identifier.
_LOOKUP = {
    "national_budget": "SELECT *, status AS version FROM national_budget WHERE rowid = ?",
    "budget_facts": "SELECT *, status AS version FROM budget_facts WHERE rowid = ?",
    "investments": "SELECT *, budget_status AS version FROM investments WHERE rowid = ?",
}
_FIELDS = {
    "national_budget": {"amount_100th_mnt"},
    "budget_facts": {"amount_100th_mnt"},
    "investments": {"annual_funding_100th_mnt", "total_cost_100th_mnt", "end_year"},
}


@dataclass(frozen=True)
class RowClaim:
    table: Table
    row_id: int
    year: int
    version: str
    field: str
    value: int
    citation: str
    # Complete generated lines, or complete clauses when the line contains several claims.
    text: tuple[str, ...] = ()
    summary: tuple[str, ...] = ()
    scope: str = ""


_MONEY = re.compile(r"(?<![\d.,])(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
                    r"(?:(их наяд|тэрбум|сая|мянган?)\s+)?(?:төгрөг|₮)")
_SCALE = {None: 1, "мянга": 1000, "мянган": 1000, "сая": 10**6, "тэрбум": 10**9, "их наяд": 10**12}


def _shows_value(fragments: tuple[str, ...], field: str, value: int) -> bool:
    text = fragments[-1].replace("**", "")
    if field == "end_year":
        return bool(re.search(rf"\b{value}\b", text))
    for number, scale in _MONEY.findall(text):
        literal = Decimal(number.replace(",", ""))
        precision = Decimal(1).scaleb(literal.as_tuple().exponent)
        exact = Decimal(value) / 100 / _SCALE[scale or None]
        if literal == exact.quantize(precision):
            return True
    return False


def verify_rows(connection: sqlite3.Connection, result: SqlResult) -> tuple[str, ...]:
    """Verify identifiers, scoped rendering, and the exact citation, including an annex page."""
    issues = []
    for claim in result.claims:
        allowed = _FIELDS.get(claim.table, set())
        if claim.field not in allowed:
            issues.append("field")
            continue
        row = connection.execute(_LOOKUP[claim.table], (claim.row_id,)).fetchone()
        if row is None:
            issues.append("row")
            continue
        if row["fiscal_year"] != claim.year:
            issues.append("year")
        if row["version"] != claim.version:
            issues.append("version")
        scope = claim.scope or claim.citation
        if not re.search(rf"\b{row['fiscal_year']}\b", scope) or row["version"] not in scope:
            issues.append("displayed_scope")
        if row[claim.field] != claim.value:
            issues.append("value")
        url = row["source_url"]
        if claim.table == "investments":
            url = f"{url}#page={row['source_page']}" if url and row["source_page"] else ""
        tail = re.search(r"\]\(([^)]+)\)(?: \(CSV мөрүүд: ([^)]+)\))?$", claim.citation)
        csv_row = row["source_row"] if claim.table == "budget_facts" else None
        if (not url or not tail or tail[1] != url or claim.citation not in result.source_lines
                or (csv_row is not None and not (tail[2] or "").endswith(f" мөр {csv_row}"))):
            issues.append("citation")
        if claim.table == "investments" and row["project_id"] not in claim.citation:
            issues.append("project")
        if (claim.text and not _shows_value(claim.text, claim.field, claim.value)
                or claim.summary and not _shows_value(claim.summary, claim.field, claim.value)):
            issues.append("displayed_value")
        if any(part not in result.text for part in claim.text) or any(
            part not in (result.summary or result.text) for part in claim.summary
        ):
            issues.append("render")
    return tuple(dict.fromkeys(issues))


@dataclass(frozen=True)
class PaymentClaim:
    year: int | None
    month: int | None
    payer_id: int | None
    recipient: str | None
    kind: str
    rent: bool
    csv_rows: tuple[int, ...]
    value: int
    text: str
    summary: str


def verify_payments(connection: sqlite3.Connection, result: SqlResult) -> tuple[str, ...]:
    """Re-select the reported payments using an independent fixed query and re-add them."""
    claim = result.payment_claim
    if claim is None:
        return ()
    from .sql_transactions import _monthly_sources
    from .recipients import payment_names

    names = payment_names(connection, claim.recipient, claim.year, claim.month) if claim.recipient else (None,)
    placeholders = ",".join("?" for _ in names)

    rows = connection.execute(
        "SELECT csv_row, report_month, source_row_no, amount_100th_mnt, source_url, org_id, org_name "
        "FROM transactions WHERE (? IS NULL OR substr(report_month, 1, 4) = ?) "
        "AND (? IS NULL OR substr(report_month, 6, 2) = ?) "
        f"AND (? IS NULL OR org_id = ?) AND (? IS NULL OR recipient_canonical IN ({placeholders})) "
        "AND non_spending = ? AND duplicate_of IS NULL AND (? = 0 OR econ_code = '210304' OR econ_name = '210304') "
        "ORDER BY report_month, org_id, csv_row",
        (claim.year, str(claim.year), claim.month, f"{claim.month or 0:02d}", claim.payer_id, claim.payer_id,
         claim.recipient, *names, claim.kind, int(claim.rent)),
    ).fetchall()
    issues = []
    if tuple(row["csv_row"] for row in rows) != claim.csv_rows:
        issues.append("payment_rows")
    if sum(row["amount_100th_mnt"] for row in rows) != claim.value:
        issues.append("payment_total")
    if (any(not row["source_url"] for row in rows)
            or result.source_lines != _monthly_sources(rows, named_orgs=len({row["org_id"] for row in rows}) > 1)):
        issues.append("payment_citations")
    if (not result.text.startswith(claim.text) or not result.summary.startswith(claim.summary)
            or not _shows_value((claim.text,), "amount_100th_mnt", claim.value)
            or not _shows_value((claim.summary,), "amount_100th_mnt", claim.value)):
        issues.append("payment_display")
    return tuple(issues)


_RAG_CITATION = re.compile(r"\[E(\d+)\]")
_RAG_VALUE = re.compile(
    r"(?<![\w.,])(-?\d[\d,]*(?:\.\d+)*)(?:\s*(их наяд|тэрбум|сая|мянган?))?"
    r"(?:\s*(%|хувь|төгрөг|₮))?", re.I,
)
_RAG_WORD = re.compile(r"[а-яёөү]{4,}", re.I)
_STOP_WORDS = {"байна", "байга", "дагуу", "гэсэн", "гэж", "тухай", "холбо", "дараа", "дээрх", "болон", "тусад",
               "барим", "хэсэг", "үзүүл", "талаа", "эхийг"}


def _rag_values(text: str) -> set[tuple[str, Decimal | str]]:
    values: set[tuple[str, Decimal | str]] = set()
    for raw, scale, unit in _RAG_VALUE.findall(text.replace("**", "")):
        raw = raw.rstrip(",").replace(",", "")
        if raw.count(".") > 1:
            values.add(("identifier", raw))
            continue
        amount = Decimal(raw)
        unit = unit.casefold()
        if unit in ("%", "хувь"):
            values.add(("percent", amount))
        elif scale or unit in ("төгрөг", "₮"):
            values.add(("money" if unit else "scaled", amount * _SCALE[scale.casefold() if scale else None]))
        else:
            values.add(("number", amount))
    return values


def _rag_words(text: str) -> set[str]:
    return {word[:5] for word in _RAG_WORD.findall(text.casefold())} - _STOP_WORDS


# "зарлаагүй", also "зарлахгүйгээр" (without announcing)
_NEGATIVE = re.compile(r"\b(?:[а-яёөү]+гүй(?:гээр)?|үгүй|хоригло\w*)\b", re.I)
# "[E1, E2]" and "[E1,E2]": the model writes both forms; one label each is what the check reads.
_CITATION_GROUP = re.compile(r"\[E(\d+)((?:\s*,\s*E?\d+)+)\]")
# A table's unit stated once above it ("Хүснэгт 4 /мянган төгрөгөөр/"): its cells are bare numbers.
_TABLE_UNIT = re.compile(r"(мянган|сая|тэрбум)\s+төгрөгөөр", re.I)


def _split_citations(text: str) -> str:
    return _CITATION_GROUP.sub(
        lambda m: " ".join(f"[E{n}]" for n in [m.group(1), *re.findall(r"\d+", m.group(2))]), text)


def _in_table_unit(values: set, unit: str | None) -> set:
    """A bare number in a passage below a table's unit line also counts as money in that unit, so "195,000.0
    мянган төгрөг" in the answer matches the cell "195,000.0" of a table "/мянган төгрөгөөр/"."""
    if not unit:
        return values
    scale = _SCALE["мянга" if unit.casefold().startswith("мянга") else unit.casefold()]
    extra = {(kind, value[1] * scale) for value in values if value[0] == "number" for kind in ("money", "scaled")}
    return values | extra


def _same_polarity(body: str, passage: str) -> bool:
    """A negated claim needs a negative passage. A positive claim may stand on a passage with a negative word
    elsewhere in it (a table row's remark "1 байгууллага тендерт оролцсон боловч шалгараагүй" beside the work's
    name and amount), but not when the passage negates a word of the claim that it does not also state as
    written ("зарласан" against "зарлаагүй"; "мэдээллийг" stands in the passage, so "мэдээлээгүй" beside it is
    another statement)."""
    if _NEGATIVE.search(body):
        return bool(_NEGATIVE.search(passage))
    negated = {word[:5] for word in _NEGATIVE.findall(passage.casefold())}
    written = set(_RAG_WORD.findall(passage.casefold()))
    return not negated & {word[:5] for word in _RAG_WORD.findall(body.casefold()) if word not in written}


def _as_money(values: set) -> set:
    """"30,306.4 сая" in a budget document and "30,306.4 сая төгрөг" in the answer are the same amount."""
    return {("money", value[1]) if value[0] == "scaled" else value for value in values}


# The sentence the prompt asks for when the excerpts leave part of a question open (evidence_prompt): a gap,
# not a fact, so it needs no citation as long as it states no figure.
_GAP = "одоогийн санд алга"
# A sentence of the answer may join up to this many lines or sentences of the source (two sentences in one, or a
# table row that still runs over two lines).
_WINDOW = 3


def _windows(source: str) -> list[tuple[str, set]]:
    """The source's sentences and lines, alone and joined with the next ones, each with its values."""
    passages = re.split(r"(?<=[.!?])\s+|\n+", source)
    # the unit line above the passage, else the chunk's own (a chunk can start in a table's middle)
    first = _TABLE_UNIT.search(source)
    unit = None
    valued = []
    for passage in passages:
        if found := _TABLE_UNIT.search(passage):
            unit = found.group(1)
        valued.append((passage, _as_money(_in_table_unit(_rag_values(passage), unit or (first and first.group(1))))))
    return [(" ".join(text for text, _ in valued[i:i + size]), set().union(*(values for _, values in valued[i:i + size])))
            for size in range(1, _WINDOW + 1) for i in range(len(valued) - size + 1)]


def verify_rag(text: str, evidence: list[str]) -> bool:
    """Conservative citation and evidence check. It does not prove semantic entailment."""
    if not text.strip() or re.search(r"https?://|www\.", text, re.I):
        return False
    bare = _split_citations(text.replace("**", ""))
    # Permit citations immediately after the sentence's punctuation.
    bare = re.sub(r"([.!?])\s+((?:\[E\d+\]\s*)+)(?=\s|$)", r" \2\1 ", bare)
    bare = re.sub(r"(?m)^\s*\d+[.)]\s+", "", bare)
    parts = re.split(r"(?<=[.!?])\s+|\n+", bare)
    checked = False
    for part in parts:
        part = part.strip(" #-•*\t")
        if not part or part.casefold() in {"санал", "дүгнэлт", "тайлбар", "эх сурвалж"}:
            continue
        labels = {int(i) for i in _RAG_CITATION.findall(part)}
        body = _RAG_CITATION.sub("", part).strip(" .!?")
        # A lead-in to a list ("… дараах баримтууд байна:", "Үүнд:") or the part left open states no fact.
        if not labels and (part.endswith(":") or _GAP in body.casefold()) and not _rag_values(body):
            continue
        if not labels or not body or not labels <= set(range(1, len(evidence) + 1)):
            return False
        words = _rag_words(body)
        facts = _as_money(_rag_values(body))
        # Match in a cited passage, not the question or an uncited search result.
        supported = False
        for label in labels:
            chunk = evidence[label - 1]
            header, marker, source = chunk.partition("\nЭх текст:\n")
            # Only typed title/period metadata and the supplied document text are evidence.
            context = "\n".join(header.splitlines()[:2]) if marker else ""
            period = {value for value in _rag_values(context)
                      if value[0] == "number" and isinstance(value[1], Decimal) and 1900 <= value[1] <= 2100}
            for passage, source_values in _windows(source if marker else chunk):
                if (words and len(words & _rag_words(passage)) >= min(len(words), max(2, (len(words) + 1) // 2))
                        and _same_polarity(body, passage)
                        and all(value in source_values or value in period for value in facts)):
                    supported = True
                    break
            if supported:
                break
        if not supported:
            return False
        checked = True
    return checked
