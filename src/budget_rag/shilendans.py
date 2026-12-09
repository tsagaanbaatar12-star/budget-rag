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
PORTAL_URL = "https://shilendans.gov.mn/organization/{org}?ry={year}&group=117&rfor={rfor}&rf={rf}&rm={month}"
USER_AGENT = "budget-rag-research/0.1 (public transparency data; low request rate)"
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
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


@dataclass
class Client:
    cache_dir: Path
    delay_seconds: float = 1.0
    fetch: Fetch = _http_get
    requests_made: int = 0
    _last_request: float = field(default=0.0, repr=False)

    def get(self, path: str, params: dict[str, object], org_id: int, service: str = REPORT_SERVICE):
        url = f"{PROXY_URL}{service}{path}?{urllib.parse.urlencode(params)}"
        key = hashlib.sha256(f"{url}|{org_id}".encode()).hexdigest()[:24]
        cached = self.cache_dir / f"{key}.json"
        if cached.is_file():
            return json.loads(cached.read_text(encoding="utf-8"))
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
        cached.write_text(body, encoding="utf-8")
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


def find_portfolio_orgs(client: Client, types: dict[int, str] = PORTFOLIO_TYPES) -> list[Org]:
    """Every active organization of the given budget types (the same query the website runs)."""
    orgs: dict[int, Org] = {}
    for type_id, sector in types.items():
        search = " AND ".join(["status:true", "isActive:true", "isWish:false", "step:2", f"refTypeId:{type_id}"])
        data = client.get(
            "/orgs/findOrgListByRequestedFields",
            {"search": search, "size": 10000, "sort": "name",
             "requestedFields": "id,name,budgetGovernor,refCityId,registerNo"},
            MINISTRY_ID, service=ORG_SERVICE,
        )
        if data.get("totalElements", 0) > len(data.get("content", [])):
            raise RuntimeError(f"Organization list for type {type_id} is paged; not all orgs were returned")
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

def find_recurring_id(client: Client, org_id: int, year: int, form_id: int = FORM_TRANSACTIONS) -> int | None:
    data = client.get(
        "/reportFormOrganizationRecurrings/portal",
        {"year": year, "reportGroupId": 117, "reportFormTypeId": 1},
        org_id,
    )
    for period in data.get("data", []):
        for recurring in period.get("reportFormOrganizationRecurrings") or []:
            # An org that joined Shilendans later gets the form template without its own
            # "id" for earlier years: there is no report form for it that year.
            if recurring.get("reportFormId") == form_id and recurring.get("id"):
                return int(recurring["id"])
    return None


def month_submission(client: Client, org_id: int, recurring_id: int, year: int, month: int) -> tuple[str, int | None]:
    """Status of one monthly report, from the latest valid submission (organizations resubmit).

    "submitted" + data id  - the report has lines
    "empty"                - the org reported "nothing to report" (no payment over 5M that month)
    "missing"              - no report at all
    The difference matters: only a *missing* month can explain a late payment.
    """
    history = client.get(
        "/reportFormDatas/publishHistory",
        {"reportFormOrgRecurringId": recurring_id, "year": year, "month": month},
        org_id,
    )
    valid = [h for h in history if h.get("status") and not h.get("isLog")]
    if not valid:
        return "missing", None
    latest = max(valid, key=lambda h: h.get("createdAt") or "")
    if latest.get("isEmptyReport"):
        return "empty", None
    return "submitted", int(latest["id"])


def month_lines(client: Client, org_id: int, recurring_id: int, data_id: int) -> dict[int, dict[str, str]]:
    """{line number: {column letter: cell text}} for one monthly submission."""
    info = client.get("/reportFormDatas/bodyInfo/portal", {"id": data_id, "size": 100}, org_id)
    lines: dict[int, dict[str, str]] = {}
    for page in info.get("pages") or []:
        cells = client.get(
            "/reportFormDatas/bodies/portal",
            {"reportFormOrgRecurringId": recurring_id, "id": data_id,
             "beginLine": page["beginLine"], "endLine": page["endLine"]},
            org_id,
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


def to_records(lines: dict[int, dict[str, str]], *, org_id: int, year: int, month: int,
               recurring_id: int, data_id: int, org_name: str = "") -> tuple[list[dict], list[str]]:
    """Convert raw lines to CSV records. Returns (records, problems)."""
    records, problems = [], []
    url = PORTAL_URL.format(org=org_id, year=year, rfor=recurring_id, rf=FORM_TRANSACTIONS, month=month)
    for line, cells in sorted(lines.items()):
        named = {name: cells.get(col, "") for col, name in COLUMNS.items()}
        amount = parse_amount(named["amount"])
        date = parse_date(named["transaction_date"])
        if amount is None:  # nothing to count (blank line, or a recipient without an amount)
            if any(cells.values()):
                problems.append(f"org {org_id} {year}-{month:02d} line {line}: amount/recipient missing {cells}")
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
            log: Callable[[str], None] = print) -> tuple[list[dict], list[dict], list[str]]:
    """Download form 1116 for every org and year. Returns (transactions, report months, problems).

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
                if recurring_id is None:
                    # The org publishes no form 1116 that year: a gap answers must mention,
                    # not a silent zero. One "no_form" row per month keeps it visible.
                    problems.append(f"org {org.id} {year}: form {FORM_TRANSACTIONS} not found")
                    months += [{"org_id": org.id, "report_month": f"{year}-{month:02d}", "status": "no_form"}
                               for month in range(1, (last_month or {}).get(year, 12) + 1)]
                    log(f"[{number}/{len(orgs)}] {org.name[:45]} {year}: маягт {FORM_TRANSACTIONS} нийтлээгүй")
                    continue
                counts = Counter()
                year_records = []
                for month in range(1, (last_month or {}).get(year, 12) + 1):
                    status, data_id = month_submission(client, org.id, recurring_id, year, month)
                    counts[status] += 1
                    months.append({"org_id": org.id, "report_month": f"{year}-{month:02d}", "status": status})
                    if data_id is None:
                        continue
                    month_records, month_problems = to_records(
                        month_lines(client, org.id, recurring_id, data_id), org_id=org.id, org_name=org.name,
                        year=year, month=month, recurring_id=recurring_id, data_id=data_id)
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
    url = PORTAL_URL.format(org=org_id, year=year, rfor=recurring_id, rf=FORM_EXECUTION, month=month)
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
