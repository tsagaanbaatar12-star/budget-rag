"""Download Shilendans form 1116 for one organization:
"Цалингийн зардлаас бусад таван сая төгрөгөөс дээш үнийн дүн бүхий зарлагын мөнгөн гүйлгээ"
(spending transactions over 5,000,000 MNT, excluding salaries).

How the website loads one monthly table (found by reading its JavaScript):
  1. reportFormDatas/publishHistory  -> the data id of that month's submission
  2. reportFormDatas/bodyInfo/portal -> which lines exist (pages)
  3. reportFormDatas/bodies/portal   -> the cells (column letter, line, value)

IMPORTANT: this backend is NOT a documented public API. The project owner
approved using it on 2026-12-09. Rules this module follows:
- an honest User-Agent, one request per second, no login;
- every response is cached on disk, so a re-run never downloads twice;
- if the response shape changes, fail loudly instead of guessing.

Personal-data minimization: bank account numbers and addresses are not kept;
a citizen's registration number is replaced by a one-way hash (still usable
to group payments to the same person, but the number itself is not stored).
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

PROXY_URL = "https://back.shilendans.gov.mn/proxy"
REPORT_SERVICE = "/gap-report-service"
ORG_SERVICE = "/gap-organization-service"
PORTAL_URL = "https://shilendans.gov.mn/organization/{org}?ry={year}&group={group}&rfor={rfor}&rf={rf}&rm={month}"
USER_AGENT = "budget-rag-research/0.1 (public transparency data; low request rate)"
BUDGET_GROUP = 117  # "Төсвийн байгууллага": the report group of budget organizations
FORM_TRANSACTIONS = 1116
FORM_EXECUTION = 1590  # approved budget and its execution by economic code (from the treasury system)
BLANK_RECIPIENT = "(хүлээн авагч бичээгүй)"
MINISTRY_ID = 4076
MINISTRY_NAME = "Соёл, спорт, аялал жуулчлал, залуучуудын яам"

# Which organizations belong to the ministry's portfolio, by Shilendans budget type (refTypeId).
# 31    = the ministry's own type: the ministry, 2 central managers (ТТЗ) and its subordinates
#         (ТШЗ) - exactly the list on the ministry's Shilendans page, tab "Харьяа байгууллага".
# 16391 = sport: the State Committee for Physical Culture and Sport and its bodies. Evidence that
#         they belong to the ministry: its 2025 internal audit of Shilendans compliance covers
#         "Спортын салбарын 32 байгууллага" (corpus chunk AUD-03-P0001).
# Not included: soum/district culture centers (local budgets, other types) and the Tourism
# Development Center (Shilendans still files it under the environment ministry, type 13).
PORTFOLIO_TYPES = {31: "Соёл", 16391: "Спорт"}
# Aimag departments that Shilendans files under their aimag (refTypeId 89–104), while the National Audit Office's
# consolidated audit of the minister's 2025 budget lists them (printed pages 49–50): added by the owner's decision of
# 2026-12-16. The other aimags' departments are in type 31 / 16391 already.
AUDITED_ORGS = {
    6169: "Соёл",   # Өвөрхангай
    13084: "Соёл",  # Дархан-Уул
    19293: "Соёл",  # Дорноговь
    34842: "Соёл",  # Сэлэнгэ
    48209: "Соёл",  # Завхан
    34065: "Спорт",  # Орхон
}
UB_CITY_ID = 1  # Shilendans refCityId of Ulaanbaatar

# Column layout of form 1116, active since 2022-12-23 (reportFormHeaders).
COLUMNS = {
    "A": "transaction_date",     # Өдөр цаг
    "B": "payer_account",        # the paying org's own treasury account (public; matches form 1590)
    "C": "payer_account_name",   # Дансны нэр (which of the org's own accounts paid)
    "D": "econ_code",            # Эдийн засгийн ангиллын код
    "E": "econ_name",            # Эдийн засгийн ангилал
    "F": "recipient_name",       # Харилцагч байгууллагын нэр
    "G": "recipient_register",   # Регистрийн дугаар (converted, see recipient_id)
    "I": "amount",               # Дүн
    "J": "transaction_description",  # Гүйлгээний утга
    # H (recipient's bank account), K (address), L (attachment) are dropped.
}

CSV_FIELDS = [
    "report_month", "source_row_no", "transaction_date", "amount_mnt", "currency_unit",
    "recipient_name", "transaction_description", "source_url", "duplicate_candidate",
    "report_month_date_mismatch", "econ_code", "econ_name", "recipient_id",
    "payer_account_name", "org_id", "org_name", "data_id", "payer_account", "date_blank",
]
ORG_FIELDS = ["org_id", "org_name", "org_group", "sector", "location", "budget_governor", "register_no"]

Fetch = Callable[[str, dict[str, str]], str]


def _http_get(url: str, headers: dict[str, str]) -> str:
    """One answer. Now and then a connection is opened and never answered (2026-12-16: whole minutes were lost),
    so a silent one is given up after 20 seconds and tried twice more. An HTTP error is never repeated."""
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError:
            raise
        except OSError:  # URLError, a timeout, a reset connection
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


@dataclass
class Client:
    cache_dir: Path
    delay_seconds: float = 1.0
    fetch: Fetch = _http_get
    requests_made: int = 0
    _last_request: float = field(default=0.0, repr=False)

    def get(self, path: str, params: dict[str, object], org_id: int, service: str = REPORT_SERVICE,
            refresh: bool = False):
        """The cached answer, or a new request. `refresh` asks the portal again; an answer that changed
        replaces the cached one and the old text is kept in cache/superseded/."""
        url = f"{PROXY_URL}{service}{path}?{urllib.parse.urlencode(params)}"
        key = hashlib.sha256(f"{url}|{org_id}".encode()).hexdigest()[:24]
        cached = self.cache_dir / f"{key}.json"
        if cached.is_file() and not refresh:
            try:
                return json.loads(cached.read_text(encoding="utf-8"))
            except ValueError:  # the computer stopped while this file was written (2026-12-16): ask again
                cached.unlink()
        wait = self.delay_seconds - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        # "address: warn" is what the website itself sends when it cannot look up the visitor's IP.
        headers = {"User-Agent": USER_AGENT, "orgId": str(org_id), "address": "warn"}
        try:
            body = self.fetch(url, headers)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Shilendans HTTP {exc.code}: {url}") from None
        finally:
            self._last_request = time.monotonic()
            self.requests_made += 1
        data = json.loads(body)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        if cached.is_file() and (previous := cached.read_text(encoding="utf-8")) != body:
            old = self.cache_dir / "superseded"
            old.mkdir(exist_ok=True)
            (old / f"{key}.{hashlib.sha256(previous.encode()).hexdigest()[:8]}.json").write_text(previous, encoding="utf-8")
        whole = cached.with_suffix(".tmp")  # renamed when complete, so a crash leaves no half-written answer
        with whole.open("w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        whole.replace(cached)
        return data


# ---------------------------------------------------------------- organizations

@dataclass(frozen=True)
class Org:
    id: int
    name: str
    sector: str             # "Соёл" / "Спорт" (PORTFOLIO_TYPES)
    budget_governor: int    # 1 ТЕЗ (the minister), 2 ТТЗ, 3 ТШЗ (one budget organization)
    in_ulaanbaatar: bool
    register_no: str = ""

    @property
    def group(self) -> str:
        """Label shown next to every number (CLAUDE.md: label the portfolio level)."""
        if self.id == MINISTRY_ID:
            return "Яам"
        return f"{self.sector}ын харьяа" if self.sector == "Соёл" else f"{self.sector}ын салбар"

    @property
    def location(self) -> str:
        return "Улаанбаатар" if self.in_ulaanbaatar else "Аймаг"

    def as_row(self) -> dict:
        return {"org_id": self.id, "org_name": self.name, "org_group": self.group, "sector": self.sector,
                "location": self.location, "budget_governor": self.budget_governor,
                "register_no": self.register_no}


def find_portfolio_orgs(client: Client, types: dict[int, str] = PORTFOLIO_TYPES,
                        audited: dict[int, str] = AUDITED_ORGS) -> list[Org]:
    """Every active organization of the given budget types (the same query the website runs), and the ones only the
    audit names."""
    orgs: dict[int, Org] = {}
    wanted = [(f"refTypeId:{type_id}", sector) for type_id, sector in types.items()]
    wanted += [(f"id:{org_id}", sector) for org_id, sector in audited.items()]
    for condition, sector in wanted:
        search = " AND ".join(["status:true", "isActive:true", "isWish:false", "step:2", condition])
        data = client.get(
            "/orgs/findOrgListByRequestedFields",
            {"search": search, "size": 10000, "sort": "name",
             "requestedFields": "id,name,budgetGovernor,refCityId,registerNo"},
            MINISTRY_ID, service=ORG_SERVICE,
        )
        if data.get("totalElements", 0) > len(data.get("content", [])):
            raise RuntimeError(f"Organization list for {condition} is paged; not all orgs were returned")
        for row in data["content"]:
            orgs[int(row["id"])] = Org(
                id=int(row["id"]), name=" ".join(str(row["name"]).split()), sector=sector,
                budget_governor=int(row.get("budgetGovernor") or 0),
                in_ulaanbaatar=row.get("refCityId") == UB_CITY_ID,
                register_no=str(row.get("registerNo") or ""),
            )
    # The ministry first, then by name, so the run order is stable.
    return sorted(orgs.values(), key=lambda org: (org.id != MINISTRY_ID, org.name))


# ---------------------------------------------------------------- API steps

def find_recurring_id(client: Client, org_id: int, year: int, form_id: int = FORM_TRANSACTIONS,
                      refresh: bool = False, group: int = BUDGET_GROUP) -> int | None:
    data = client.get(
        "/reportFormOrganizationRecurrings/portal",
        {"year": year, "reportGroupId": group, "reportFormTypeId": 1},
        org_id, refresh=refresh,
    )
    for period in data.get("data", []):
        for recurring in period.get("reportFormOrganizationRecurrings") or []:
            # An org that joined Shilendans later gets the form template without its own
            # "id" for earlier years: there is no report form for it that year.
            if recurring.get("reportFormId") == form_id and recurring.get("id"):
                return int(recurring["id"])
    return None


def find_other_group(client: Client, org_id: int, year: int, form_id: int = FORM_TRANSACTIONS,
                     refresh: bool = False) -> tuple[int, int] | None:
    """(report group, recurring id) when the organization files the form outside the budget group: state-owned
    enterprises (Монгол кино, Үндэсний шигшээ багийн бэлтгэл, сургалтын төв) file in group 5 (2026-12-16)."""
    groups = client.get("/reportFormOrganizationGroups/findGroupFormTypes", {"orgId": org_id, "year": year}, org_id,
                        refresh=refresh)
    for entry in groups if isinstance(groups, list) else []:
        group = (entry.get("reportGroup") or entry).get("id")
        if group and group != BUDGET_GROUP:
            recurring_id = find_recurring_id(client, org_id, year, form_id, refresh, int(group))
            if recurring_id is not None:
                return int(group), recurring_id
    return None


def month_submission(client: Client, org_id: int, recurring_id: int, year: int, month: int,
                     refresh: bool = False) -> tuple[str, int | None]:
    """Status of one monthly report, from the latest valid submission (organizations resubmit).

    "submitted" + data id  - the report has lines
    "empty"                - the org reported "nothing to report" (no payment over 5M that month)
    "missing"              - no report at all
    The difference matters: only a *missing* month can explain a late payment.
    """
    history = client.get(
        "/reportFormDatas/publishHistory",
        {"reportFormOrgRecurringId": recurring_id, "year": year, "month": month},
        org_id, refresh=refresh,
    )
    valid = [h for h in history if h.get("status") and not h.get("isLog")]
    if not valid:
        return "missing", None
    latest = max(valid, key=lambda h: h.get("createdAt") or "")
    if latest.get("isEmptyReport"):
        return "empty", None
    return "submitted", int(latest["id"])


def month_lines(client: Client, org_id: int, recurring_id: int, data_id: int,
                page_size: int = 100, refresh: bool = False) -> dict[int, dict[str, str]]:
    """{line number: {column letter: cell text}} for one monthly submission."""
    info = client.get("/reportFormDatas/bodyInfo/portal", {"id": data_id, "size": page_size}, org_id, refresh=refresh)
    lines: dict[int, dict[str, str]] = {}
    for page in info.get("pages") or []:
        cells = client.get(
            "/reportFormDatas/bodies/portal",
            {"reportFormOrgRecurringId": recurring_id, "id": data_id,
             "beginLine": page["beginLine"], "endLine": page["endLine"]},
            org_id, refresh=refresh,
        )
        for cell in cells:
            if cell.get("isDelete"):
                continue
            lines.setdefault(int(cell["line"]), {})[cell["col"]] = str(cell.get("data") or "").strip()
    return lines


# ---------------------------------------------------------------- cleaning

_PERSON_REGISTER = re.compile(r"^[А-ЯӨҮЁ]{2}\d{8}$")
_ACCOUNT_NUMBER = re.compile(r"\d{8,}")
# IBAN-style treasury number: 2 check digits + bank code 0090 + the 12-digit account
# ("860090100110034010" in form 1590 = "100110034010" in form 1116).
_IBAN_ACCOUNT = re.compile(r"\d{2}0090(\d{12})")


def account_number(text: str) -> str:
    """The account number alone: some cells add a name ("Төрийн сан 100200208009") or write it
    in IBAN form; both forms of the same account must match."""
    found = _ACCOUNT_NUMBER.search(text or "")
    if not found:
        return (text or "").strip()
    iban = _IBAN_ACCOUNT.fullmatch(found.group())
    return iban.group(1) if iban else found.group()


def recipient_id(register: str) -> str:
    """Organization register (digits) is kept; a citizen's register is hashed;
    "***" (Shilendans hid a private person's register) becomes "person:hidden"."""
    value = register.replace(" ", "").upper()
    if not value:
        return ""
    if "*" in value:
        return "person:hidden"
    if _PERSON_REGISTER.match(value):
        return "person:" + hashlib.sha256(value.encode()).hexdigest()[:12]
    return value


def parse_amount(text: str) -> Decimal | None:
    cleaned = re.sub(r"[\s,₮]", "", text)
    try:
        return Decimal(cleaned) if cleaned else None
    except InvalidOperation:
        return None


def parse_date(text: str) -> str | None:
    """Return YYYY-MM-DD, trying the whole text and then its first 10 characters (drops a time)."""
    text = text.strip()
    for candidate in (text, text[:10]):
        for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%d.%m.%Y"):
            try:
                return datetime.strptime(candidate, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
    return None


SHIFTED_DESCRIPTION = "(утга бичээгүй, дүнг нь «Гүйлгээний утга» баганад бичсэн тайлан)"
MONTH_FIELDS = ["org_id", "report_month", "status", "line_count", "note"]


def shifted_amounts(lines: dict[int, dict[str, str]]) -> bool:
    """True when a whole report has its amounts one column to the right: every amount cell (I) is blank and
    every description cell (J) is a positive number. One exception and nothing is read from column J."""
    rows = [cells for cells in lines.values() if cells.get("F", "").strip()]
    return bool(rows) and all(not cells.get("I", "").strip() and (parse_amount(cells.get("J", "")) or 0) > 0
                              for cells in rows)


def describe_month(lines: dict[int, dict[str, str]], kept: int) -> str:
    """Why a submitted report gave no usable row, or how its rows were read; "" for an ordinary report."""
    filled = [cells for cells in lines.values() if any(cells.get(column, "").strip() for column in COLUMNS)]
    if kept:
        return "дүнг «Гүйлгээний утга» баганаас уншсан, «Дүн» багана бүхэлдээ хоосон" if shifted_amounts(lines) else ""
    if not filled:
        return "тайлан илгээсэн боловч мөр бичээгүй"
    if any("байхгүй" in cell.casefold() for cells in filled for cell in cells.values()):
        return "«байхгүй» гэж бичсэн"
    return f"{len(filled)} мөр бичсэн, төлбөрийн дүн алга"


def to_records(lines: dict[int, dict[str, str]], *, org_id: int, year: int, month: int,
               recurring_id: int, data_id: int, org_name: str = "",
               group: int = BUDGET_GROUP) -> tuple[list[dict], list[str]]:
    """Convert raw lines to CSV records. Returns (records, problems)."""
    records, problems = [], []
    url = PORTAL_URL.format(org=org_id, year=year, group=group, rfor=recurring_id, rf=FORM_TRANSACTIONS, month=month)
    shifted = shifted_amounts(lines)
    if shifted:
        problems.append(f"org {org_id} {year}-{month:02d}: amounts read from the description column (I blank in every line)")
    for line, cells in sorted(lines.items()):
        named = {name: cells.get(col, "") for col, name in COLUMNS.items()}
        if shifted:
            named["amount"], named["transaction_description"] = named["transaction_description"], SHIFTED_DESCRIPTION
        amount = parse_amount(named["amount"])
        date = parse_date(named["transaction_date"])
        if amount is None:  # nothing to count (blank line, or a recipient without an amount)
            if any(cells.values()):
                problems.append(f"org {org_id} {year}-{month:02d} line {line}: amount/recipient missing "
                                f"{ {name: named[name] for name in ('transaction_date', 'amount', 'transaction_description')} }")
            continue
        if not named["recipient_name"].strip():
            # Money was paid but the org left the recipient empty: keep it so totals stay
            # complete; it can never match a recipient question.
            problems.append(f"org {org_id} {year}-{month:02d} line {line}: recipient blank (kept)")
        if date is None:
            problems.append(f"org {org_id} {year}-{month:02d} line {line}: unreadable date {named['transaction_date']!r}")
        report_month = f"{year}-{month:02d}"
        records.append({
            "report_month": report_month,
            "source_row_no": line,
            "transaction_date": date or f"{report_month}-01",
            "date_blank": "true" if date is None else "false",  # date left empty at the source
            "amount_mnt": f"{amount:.2f}",
            "currency_unit": "MNT",
            "recipient_name": " ".join(named["recipient_name"].split()) or BLANK_RECIPIENT,
            "transaction_description": " ".join(named["transaction_description"].split()),
            "source_url": url,
            "duplicate_candidate": "false",
            "report_month_date_mismatch": "true" if date and date[:7] != report_month else "false",
            "econ_code": named["econ_code"],
            "econ_name": " ".join(named["econ_name"].split()),
            "recipient_id": recipient_id(named["recipient_register"]) or ("recipient:blank" if not named["recipient_name"].strip() else ""),
            "payer_account_name": " ".join(named["payer_account_name"].split()),
            "payer_account": account_number(named["payer_account"]),
            "org_id": org_id,
            "org_name": org_name,
            "data_id": data_id,
        })
    return records, problems


def flag_duplicates(records: list[dict]) -> None:
    """Same date, amount, recipient and description more than once -> duplicate_candidate."""
    def key(r: dict) -> tuple:
        # The name is always part of the key: all hidden people share the id "person:hidden".
        return (r["org_id"], r["transaction_date"], r["amount_mnt"], r["recipient_id"],
                r["recipient_name"].casefold(), r["transaction_description"].casefold())
    counts = Counter(key(r) for r in records)
    for r in records:
        r["duplicate_candidate"] = "true" if counts[key(r)] > 1 else "false"


# ---------------------------------------------------------------- whole run

def collect(client: Client, orgs: list[Org], years: list[int], *, last_month: dict[int, int] | None = None,
            log: Callable[[str], None] = print, refresh_gaps: bool = False) -> tuple[list[dict], list[dict], list[str]]:
    """Download form 1116 for every org and year. Returns (transactions, report months, problems).

    `refresh_gaps` asks the portal again about cached months with no form, no report or no usable row.

    Any error (HTTP failure, an unexpected response) stops only that org-year: it is
    written to problems and the run goes on. Re-running retries it, and everything
    already downloaded comes from the cache.
    """
    records: list[dict] = []
    months: list[dict] = []
    problems: list[str] = []
    for number, org in enumerate(orgs, 1):
        for year in years:
            try:
                recurring_id = find_recurring_id(client, org.id, year)
                if recurring_id is None and refresh_gaps:
                    recurring_id = find_recurring_id(client, org.id, year, refresh=True)
                group = BUDGET_GROUP
                if recurring_id is None and (other := find_other_group(client, org.id, year, refresh=refresh_gaps)):
                    group, recurring_id = other
                if recurring_id is None:
                    # The org publishes no form 1116 that year: a gap answers must mention,
                    # not a silent zero. One "no_form" row per month keeps it visible.
                    problems.append(f"org {org.id} {year}: form {FORM_TRANSACTIONS} not found")
                    months += [{"org_id": org.id, "report_month": f"{year}-{month:02d}", "status": "no_form",
                                "line_count": "", "note": "энэ онд маягт 1116 алга"}
                               for month in range(1, (last_month or {}).get(year, 12) + 1)]
                    log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: маягт {FORM_TRANSACTIONS} нийтлээгүй")
                    continue
                counts = Counter()
                year_records = []
                for month in range(1, (last_month or {}).get(year, 12) + 1):
                    status, data_id = month_submission(client, org.id, recurring_id, year, month)
                    if refresh_gaps and status == "missing":
                        status, data_id = month_submission(client, org.id, recurring_id, year, month, refresh=True)
                    row = {"org_id": org.id, "report_month": f"{year}-{month:02d}", "status": status,
                           "line_count": "", "note": ""}
                    months.append(row)
                    counts[status] += 1
                    if data_id is None:
                        continue

                    def read(number: int, refresh: bool = False) -> tuple[dict, list[dict], list[str]]:
                        lines = month_lines(client, org.id, recurring_id, number, refresh=refresh)
                        return lines, *to_records(lines, org_id=org.id, org_name=org.name, year=year, month=month,
                                                  recurring_id=recurring_id, data_id=number, group=group)

                    lines, month_records, month_problems = read(data_id)
                    if refresh_gaps and not month_records:  # a newer submission, or lines added since
                        status, data_id = month_submission(client, org.id, recurring_id, year, month, refresh=True)
                        row["status"] = status
                        lines, month_records, month_problems = read(data_id, True) if data_id else ({}, [], [])
                    if status == "submitted":
                        row["line_count"], row["note"] = len(lines), describe_month(lines, len(month_records))
                    year_records += month_records
                    problems += month_problems
                records += year_records
                log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: {len(year_records)} гүйлгээ; "
                    f"тайлантай {counts['submitted']}, хоосон {counts['empty']}, алга {counts['missing']} сар")
            except Exception as exc:  # noqa: BLE001 - a long batch must not die on one odd response
                problems.append(f"org {org.id} {year}: {type(exc).__name__}: {exc}")
                log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: АЛДАА {type(exc).__name__}: {exc}")
    flag_duplicates(records)
    return records, months, problems


def write_csv(records: list[dict], path: Path, fields: list[str] = CSV_FIELDS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)


# ---------------------------------------------------------------- form 1590: budget execution

# Columns of form 1590 ("Төсвийн байгууллагын батлагдсан төсөв, гүйцэтгэл ... эдийн засгийн ангиллаар").
# Amounts are cumulative from January ("өссөн дүнгээр"), so the year's last report covers the year.
EXECUTION_COLUMNS = {
    "A": "account",            # Данс (treasury account)
    "B": "econ_code",          # Эдийн засгийн ангиллын код
    "C": "econ_name",          # Эдийн засгийн ангилал
    "D": "approved_year",      # Батлагдсан төсөв жилээр
    "E": "approved_to_date",   # Батлагдсан төсөв тайлант үе /өссөн дүнгээр/
    "F": "executed_to_date",   # Батлагдсан төсвийн гүйцэтгэл /өссөн дүнгээр/
}
EXECUTION_FIELDS = [
    "org_id", "year", "report_month", "line_no", "account", "econ_code", "econ_name", "record_id", "parent_id",
    "approved_year", "approved_to_date", "executed_to_date", "source_url", "data_id",
]


def latest_submission(client: Client, org_id: int, recurring_id: int, year: int, last_month: int) -> tuple[int, int] | None:
    """(month, data id) of the newest report from `last_month` back to January, or None."""
    for month in range(last_month, 0, -1):
        _, data_id = month_submission(client, org_id, recurring_id, year, month)
        if data_id is not None:
            return month, data_id
    return None


def execution_records(lines: dict[int, dict[str, str]], *, org_id: int, year: int, month: int,
                      recurring_id: int, data_id: int) -> list[dict]:
    """Form 1590 lines as CSV records. recordId / parentId keep the tree (totals vs. detail lines)."""
    url = PORTAL_URL.format(org=org_id, year=year, group=BUDGET_GROUP, rfor=recurring_id, rf=FORM_EXECUTION, month=month)
    records = []
    account = ""
    for line, cells in sorted(lines.items()):
        named = {name: cells.get(col, "") for col, name in EXECUTION_COLUMNS.items()}
        # Some reports leave the account cell blank on random lines (e.g. the ministry's 2024
        # report, one account throughout): such a line belongs to the account of the line above.
        account = account_number(named["account"]) or account
        if not named["econ_code"].strip():
            continue

        def money(key: str) -> str:
            value = parse_amount(named[key])
            return f"{value:.2f}" if value is not None else "0.00"

        records.append({
            "org_id": org_id, "year": year, "report_month": f"{year}-{month:02d}", "line_no": line,
            "account": account, "econ_code": named["econ_code"].strip(),
            "econ_name": " ".join(named["econ_name"].split()),
            "record_id": cells.get("recordId", ""), "parent_id": cells.get("parentId", ""),
            "approved_year": money("approved_year"), "approved_to_date": money("approved_to_date"),
            "executed_to_date": money("executed_to_date"), "source_url": url, "data_id": data_id,
        })
    return records


def collect_execution(client: Client, orgs: list[Org], years: list[int], *, last_month: dict[int, int] | None = None,
                      log: Callable[[str], None] = print) -> tuple[list[dict], list[str]]:
    """The newest form 1590 report of every org and year. Returns (records, problems).

    Same rules as `collect`: an error skips only that org-year, and the cache makes re-runs cheap.
    """
    records: list[dict] = []
    problems: list[str] = []
    for number, org in enumerate(orgs, 1):
        for year in years:
            try:
                recurring_id = find_recurring_id(client, org.id, year, FORM_EXECUTION)
                found = latest_submission(client, org.id, recurring_id, year, (last_month or {}).get(year, 12)) \
                    if recurring_id else None
                if found is None:
                    reason = "no form" if recurring_id is None else "no report"
                    problems.append(f"org {org.id} {year}: form {FORM_EXECUTION} {reason}")
                    log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: гүйцэтгэлийн тайлан алга ({reason})")
                    continue
                month, data_id = found
                rows = execution_records(month_lines(client, org.id, recurring_id, data_id), org_id=org.id,
                                         year=year, month=month, recurring_id=recurring_id, data_id=data_id)
                records += rows
                log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: {month}-р сар хүртэлх гүйцэтгэл, {len(rows)} мөр")
            except Exception as exc:  # noqa: BLE001 - a long batch must not die on one odd response
                problems.append(f"org {org.id} {year}: {type(exc).__name__}: {exc}")
                log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: АЛДАА {type(exc).__name__}: {exc}")
    return records, problems


# ---------------------------------------------------------------- form 1590: every monthly report

# One row per organization and month asked for, whether or not a report exists.
EXECUTION_STATUS_FIELDS = [
    "org_id", "report_month", "status", "recurring_id", "data_id", "submitted_at", "submissions", "line_count",
    "source_url", "checked_on",
]
# The three amounts are kept exactly as the portal returned them ("" = the cell was blank, "0" = a reported zero,
# other text = not a number). `ingest` turns them into an amount and a state.
EXECUTION_MONTH_FIELDS = [
    "org_id", "report_month", "line_no", "account", "econ_code", "econ_name", "record_id", "parent_id",
    "approved_year", "approved_to_date", "executed_to_date", "data_id",
]
REFRESH_MODES = ("none", "missing", "all")


def month_history(client: Client, org_id: int, recurring_id: int, year: int, month: int,
                  refresh: str = "none") -> list[dict]:
    """Valid submissions of one month, oldest first. `refresh`: ask the portal again when the cached answer
    had no report ("missing") or always ("all", finds late revisions)."""
    params = {"reportFormOrgRecurringId": recurring_id, "year": year, "month": month}
    before = client.requests_made

    def valid(history: list[dict]) -> list[dict]:
        kept = [h for h in history if h.get("status") and not h.get("isLog")]
        return sorted(kept, key=lambda h: h.get("createdAt") or "")

    found = valid(client.get("/reportFormDatas/publishHistory", params, org_id))
    fresh = client.requests_made > before
    if not fresh and (refresh == "all" or (refresh == "missing" and not found)):
        found = valid(client.get("/reportFormDatas/publishHistory", params, org_id, refresh=True))
    return found


def execution_month_records(lines: dict[int, dict[str, str]], *, org_id: int, report_month: str,
                            data_id: int) -> list[dict]:
    """One monthly form 1590 report as CSV rows, amounts untouched."""
    records, account = [], ""
    for line, cells in sorted(lines.items()):
        named = {name: str(cells.get(col, "")).strip() for col, name in EXECUTION_COLUMNS.items()}
        account = account_number(named["account"]) or account  # a blank cell belongs to the account above
        if not named["econ_code"]:
            continue
        records.append({
            "org_id": org_id, "report_month": report_month, "line_no": line, "account": account,
            "econ_code": named["econ_code"], "econ_name": " ".join(named["econ_name"].split()),
            "record_id": cells.get("recordId", ""), "parent_id": cells.get("parentId", ""),
            "approved_year": named["approved_year"], "approved_to_date": named["approved_to_date"],
            "executed_to_date": named["executed_to_date"], "data_id": data_id,
        })
    return records


def collect_execution_months(client: Client, orgs: list[Org], periods: list[tuple[int, int]], *, today: str,
                             refresh: str = "none", log: Callable[[str], None] = print,
                             ) -> tuple[list[dict], list[dict], list[str]]:
    """Every form 1590 report of the given (year, month) periods -> (status rows, lines, problems).

    Statuses are those of form 1116 ("submitted", "empty", "missing", "no_form") plus "error": the portal did
    not answer, so nothing is known. The newest valid submission of a month wins; `submissions` counts them.
    """
    if refresh not in REFRESH_MODES:
        raise ValueError(f"refresh: {', '.join(REFRESH_MODES)}")
    statuses, records, problems = [], [], []
    for year, month in periods:
        report_month, counts = f"{year}-{month:02d}", Counter()
        for org in orgs:
            row = {"org_id": org.id, "report_month": report_month, "recurring_id": "", "data_id": "",
                   "submitted_at": "", "submissions": 0, "line_count": 0, "checked_on": today,
                   "source_url": f"https://shilendans.gov.mn/organization/{org.id}?ry={year}&group=117"}
            try:
                recurring_id = find_recurring_id(client, org.id, year, FORM_EXECUTION)
                if recurring_id is None:
                    row["status"] = "no_form"
                else:
                    row["recurring_id"] = recurring_id
                    row["source_url"] = PORTAL_URL.format(org=org.id, year=year, group=BUDGET_GROUP, rfor=recurring_id,
                                                          rf=FORM_EXECUTION, month=month)
                    history = month_history(client, org.id, recurring_id, year, month, refresh)
                    row["submissions"] = len(history)
                    if not history:
                        row["status"] = "missing"
                    else:
                        latest = history[-1]
                        row["submitted_at"] = str(latest.get("createdAt") or "")[:19]
                        row["data_id"] = latest["id"]
                        row["status"] = "empty" if latest.get("isEmptyReport") else "submitted"
                    if row["status"] == "submitted":
                        rows = execution_month_records(
                            month_lines(client, org.id, recurring_id, int(row["data_id"]), page_size=1000),
                            org_id=org.id, report_month=report_month, data_id=int(row["data_id"]))
                        row["line_count"] = len(rows)
                        records += rows
            except Exception as exc:  # noqa: BLE001 - one odd response must not stop a long batch
                row["status"] = "error"
                problems.append(f"org {org.id} {report_month}: {type(exc).__name__}: {exc}")
            counts[row["status"]] += 1
            statuses.append(row)
        log(f"{report_month}: " + ", ".join(f"{name} {n}" for name, n in sorted(counts.items()))
            + f" (нийт хүсэлт {client.requests_made})")
    return statuses, records, problems


def merge_csv(path: Path, rows: list[dict], fields: list[str], keys: set[tuple[str, str]]) -> int:
    """Replace the (org_id, report_month) keys just collected and keep every other row of the file."""
    kept = []
    if path.is_file():
        with path.open(encoding="utf-8", newline="") as handle:
            kept = [row for row in csv.DictReader(handle) if (row["org_id"], row["report_month"]) not in keys]
    merged = kept + [{field: str(row[field]) for field in fields} for row in rows]
    merged.sort(key=lambda r: (r["report_month"], int(r["org_id"]), int(r.get("line_no") or 0)))
    temporary = path.with_suffix(".csv.tmp")
    write_csv(merged, temporary, fields)
    temporary.replace(path)
    return len(merged)
