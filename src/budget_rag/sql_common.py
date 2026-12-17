"""Shared SQL result, amount formatting and question matching."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .charts import Chart
from .recipients import ALIASES, find_mention, is_receiver, loose_key, name_pattern, recipient_keys
from .shilendans import MINISTRY_ID, MINISTRY_NAME
from .verification import PaymentClaim, RowClaim

SHILENDANS_URL = "https://shilendans.gov.mn"
_YEAR = re.compile(r"\b(20\d{2})\b")
_LOWEST = re.compile(r"хамгийн\s+бага", re.IGNORECASE)
_HIGHEST = re.compile(r"хамгийн\s+их", re.IGNORECASE)
# "яамны салбарын байгууллагууд", "яамны харьяа", "яамны багц": the whole portfolio, not the ministry as payer
# (evaluation N06 answered 6.4bn, the ministry alone, instead of 79.2bn).
_PORTFOLIO = re.compile(r"(?<!сангийн )яам(?:ны|ын)\s+(?:бүх\s+)?(?:салбар|харьяа|багц)"
                        r"|(?:салбар|багц)\w*\s+(?:бүх\s+)?байгууллагууд(?!\w)"
                        r"|(?:салбар|багц)\w*\s+бүх\s+байгууллага", re.IGNORECASE)  # "салбарын бүх байгууллага нийлээд"


@dataclass(frozen=True)
class PaymentScope:
    year: int | None
    month: int | None
    payer: tuple[int, str] | None
    kind: str
    rent: bool


@dataclass(frozen=True)
class PaymentRanking:
    scope: PaymentScope
    recipients: tuple[str, ...] = ()


@dataclass(frozen=True)
class SqlResult:
    text: str  # the whole answer with exact amounts
    source_lines: tuple[str, ...]
    caveats: tuple[str, ...] = ()
    # The short answer a citizen reads first, in rounded amounts (answer.Answer.short); "" when `text`
    # is short already. `text` then goes to the folded details.
    summary: str = ""
    claims: tuple[RowClaim, ...] = ()
    payment_claim: PaymentClaim | None = None
    # The figures of this very result as a chart and a table (charts.py); None when there is nothing to compare.
    chart: Chart | None = None
    payment_ranking: PaymentRanking | None = None


def _named_orgs(connection: sqlite3.Connection, question: str) -> list[tuple[int, str]]:
    """Match full names in order of mention."""
    normalized = loose_key(question)
    mentions = []
    for org_id, name in connection.execute("SELECT org_id, org_name FROM organizations"):
        key = loose_key(name or "")
        if org_id != MINISTRY_ID and key:
            mentions.extend((found.start(), found.end(), int(org_id), name)
                            for found in re.finditer(r"\b" + (name_pattern(key) or re.escape(key)), normalized))
    selected = []
    for start, end, org_id, name in sorted(mentions, key=lambda item: (item[0], -item[1])):
        if not selected or start >= selected[-1][1]:
            selected.append((start, end, org_id, name))
    return list(dict.fromkeys((org_id, name) for _, _, org_id, name in selected))


# The ministry beside another organization: "яамны төв аппарат", "яам болон Х музей" (not "яамны харьяа Х музей")
_MINISTRY_TOO = re.compile(r"төв\s+аппарат|\bяам(?:ны|ын)?\s+(?:болон|ба)\b|\b(?:болон|ба)\s+яам(?:ны|ын)?\b", re.I)
EACH_SEPARATELY = "Нэрлэсэн байгууллага бүрийг тусад нь харуулав. Дүнг нь нэмээгүй."


def organizations_asked(connection: sqlite3.Connection, question: str) -> list[tuple[int, str]]:
    """Every organization the question names, the ministry too when it is named beside another one. A template
    that reads one name answered for the longest one and said nothing about the others."""
    named = _named_orgs(connection, question)
    if named and _MINISTRY_TOO.search(question):
        ministry = connection.execute("SELECT org_name FROM organizations WHERE org_id = ?", (MINISTRY_ID,)).fetchone()
        if ministry:
            return [(MINISTRY_ID, ministry[0]), *named]
    return named


def join_organizations(parts: list[tuple[str, SqlResult]]) -> SqlResult:
    """(name, its answer) from the same fixed calculation, one after another with their own sources, never added.
    A caveat that is not true of all of them is prefixed with its organization."""
    results = [result for _, result in parts]
    shared = [caveat for caveat in results[0].caveats if all(caveat in other.caveats for other in results[1:])]
    own = [f"{name}: {caveat}" for name, result in parts for caveat in result.caveats if caveat not in shared]
    sources = dict.fromkeys(result.source_lines[0] for result in results if result.source_lines)  # own report first
    sources.update(dict.fromkeys(line for result in results for line in result.source_lines))
    return SqlResult("\n\n".join(result.text for result in results), tuple(sources),
                     tuple(dict.fromkeys(shared + own)),
                     summary="\n\n".join([EACH_SEPARATELY, *(result.summary or result.text for result in results)]),
                     claims=tuple(claim for result in results for claim in result.claims))


def _format_mnt(value_100th_mnt: int | Decimal) -> str:
    amount = Decimal(value_100th_mnt) / 100
    return f"{amount:,.2f} төгрөг"


def _readable(value_100th_mnt: int | Decimal) -> str:
    """A rounded amount for the short answer: "72.3 тэрбум төгрөг", "721.5 сая төгрөг", "450,000 төгрөг"."""
    amount = Decimal(value_100th_mnt) / 100
    if abs(amount) >= 1_000_000_000:
        return f"{amount / 1_000_000_000:,.1f} тэрбум төгрөг"
    if abs(amount) >= 1_000_000:
        return f"{amount / 1_000_000:,.1f} сая төгрөг"
    return f"{amount:,.0f} төгрөг"


def _format_million(value_100th_mnt: int) -> str:
    amount = Decimal(value_100th_mnt) / 100_000_000
    return f"{amount:,.1f} сая төгрөг"


def _percent(part: int, whole: int) -> str:
    return f"{Decimal(part) * 100 / Decimal(whole):.2f}%"


def _as_list(head: str, items: list[str]) -> str:
    """A line and its items as a list. Names such as "Гэр бүл, хөдөлмөр, нийгмийн хамгааллын сайд" have commas
    of their own, so one line cannot keep them apart (and citizens read ";" as an error: owner, 2026-12-11).
    The blank line after the list ends it in Markdown; else the next line would join its last item."""
    return "\n".join([head, *(f"- {item}" for item in items)]) + "\n"


def _match_parties(connection: sqlite3.Connection, question: str) -> tuple[str | None, tuple[int, str] | None]:
    """Who received (recipient) and who paid (payer org) according to the question.

    Mongolian case endings decide when the same name could be either: "музейд" (dative)
    = received; "музей зарцуулсан", "музейн зарлага", "яамнаас" = paid.
    """
    names = [row[0] for row in connection.execute("SELECT DISTINCT recipient_canonical FROM transactions")]
    received = find_mention(question, recipient_keys(names))
    orgs = {int(row[0]): row[1] for row in connection.execute("SELECT org_id, org_name FROM organizations")}
    payer_keys = {loose_key(name): str(org_id) for org_id, name in orgs.items()}
    if MINISTRY_ID in orgs:  # citizens just say "яам"; also the ministry's verified abbreviations
        payer_keys["яам"] = str(MINISTRY_ID)
        payer_keys.update({loose_key(s): str(MINISTRY_ID) for s, c in ALIASES.items() if c == MINISTRY_NAME})
    paid = find_mention(question, payer_keys)
    if paid and int(paid.name) == MINISTRY_ID and _PORTFOLIO.search(question):
        paid = None
    if paid and is_receiver(question, paid) and not (received and received.overlaps(paid)):
        paid = None  # "театрт" names a receiver that is not in the data: not a payer
    if received and paid and received.overlaps(paid):
        same = loose_key(received.name) == loose_key(orgs[int(paid.name)])
        if same:
            if is_receiver(question, received):
                paid = None
            else:
                received = None
        elif (received.end - received.start) >= (paid.end - paid.start):
            paid = None  # "Сангийн яам" (a recipient) beats the bare word "яам"
        else:
            received = None
    payer = (int(paid.name), orgs[int(paid.name)]) if paid else None
    return (received.name if received else None), payer


def monthly_report_url(connection: sqlite3.Connection, org_id: int, year: int, month: int) -> str:
    """The Shilendans page of one month's form 1116. A month without rows has no stored link, so it is built
    from another month of the same organization and year; else the organization's page."""
    url = f"https://shilendans.gov.mn/organization/{org_id}"
    path = f"/organization/{org_id}"
    forms = connection.execute(
        "SELECT DISTINCT source_url, report_month FROM transactions WHERE org_id = ? AND report_month LIKE ? "
        "AND source_url LIKE ? ORDER BY ABS(CAST(substr(report_month, 6) AS INTEGER) - ?), report_month, source_url",
        (org_id, f"{year}-%", url + "?%", month),
    )
    for link, period in forms:
        parts = urlsplit(link)
        params = dict(parse_qsl(parts.query))
        if (parts.hostname == "shilendans.gov.mn" and parts.path == path and params.get("rf") == "1116"
                and params.get("ry") == str(year) and params.get("rm", "").isdecimal()
                and int(params["rm"]) == int(period[5:]) and params.get("rfor", "").isdecimal()):
            if int(params["rm"]) == month:
                return link
            params.update(rm=str(month))
            return urlunsplit(parts._replace(query=urlencode(params)))
    return url


def payment_source(url: str) -> str:
    """A form 1116 citation labelled by what the link really opens: one month's form, else (a month with no link
    of its own) the organization's page."""
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    year, month = params.get("ry", ""), params.get("rm", "")
    if (parts.hostname == "shilendans.gov.mn" and parts.path.startswith("/organization/")
            and params.get("rf") == "1116" and len(year) == 4 and year.isdecimal()
            and len(month) <= 2 and month.isdecimal() and 1 <= int(month) <= 12):
        label = f"Шилэн данс, {year}-{int(month):02d}, маягт 1116"
    elif parts.path.startswith("/organization/"):
        label = "Шилэн данс — байгууллагын хуудас"
    else:
        label = "Шилэн данс"
    return f"[{label}]({url})"
