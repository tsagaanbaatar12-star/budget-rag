"""What the current index holds: a catalog by dataset, year, month, organization and indicator.

Two things live here: `check_coverage` (for the Structured Query Planner) and `_coverage_answer`, the answer to
"Санд ямар мэдээлэл байна?". Both use fixed SQL/Python only; no number or report state comes from an LLM.

Input: `check_coverage(connection, CoverageQuery(...))`. Only `dataset` is required; None means "not narrowed".

    dataset        "budget_law" | "payments_1116" | "execution_1590" | "culture_statistics" |
                   "investment_annex" (optional sector and annex version) | "audit_documents"
                   (optional scope "ministry" or "local")
    year           fiscal / report / statistics year
    month          1-12, needs `year` (payments_1116: the report month; execution_1590: the month a report is cut
                   off at, its figures running from January to that month; budget_law and culture_statistics are
                   yearly, so a month is never held)
    org_id         Shilendans organization id (payments_1116, execution_1590), e.g.
                   `sql_common._match_parties(connection, question)[1]` -> (org_id, name). That returns None both when
                   no organization is named and when a named one is not in the portfolio: the caller must not read
                   the second case as "every organization".
    metric         budget_law: "total" (default) | "current" | "capital"
                   execution_1590: "total" (default: approved and spent) | "by_kind" (by economic code)
                   culture_statistics: "museum" | "museum_abroad" | "center" | "arts"
    scope          budget_law: "ministry" (default) | "state";  culture_statistics: "Улсын дүн" (default) | "Увс"
    version        budget_law: "анх баталсан хууль" | "тодотгосон хууль". For investment_annex use the stored status.
    daily          a figure per day is asked (no dataset here publishes one as a coverage unit)
    unique_people  different people are asked, not registered visits (culture_statistics)
    place          province or capital of an investment-annex entry

An unknown dataset, metric, scope of budget_law, version or month raises ValueError (a caller's mistake). A year,
organization or place the index does not hold is an answer: status "not_in_index".

Output: `Coverage`.

    status     "available"          a figure can be taken (payments: the report has payment rows)
               "partial"            only part can (some accounts, organizations or years are unusable)
               "unusable"           a form 1590 report exists but the index's checks leave nothing to use
               "nothing_to_report"  form 1116 was filed as "no payment to report" (not zero spending)
               "not_published"      form 1116 had no report for that month when the data was collected
               "form_not_found"     the organization had no form 1116 when the data was collected
               "no_rows"            form 1116 was filed, but the index kept no payment row of it
               "mixed"              several organizations or months with different 1116 states
               "not_in_index"       the index holds nothing for this query
    has_figure  True for "available" and "partial", and for "mixed" when some month has payment rows
    message     Mongolian text, safe to show to a citizen
    periods     {state, law version or metric: ("2025-03", ...) or ("2025", ...)}
    sources     Markdown links for what `message` states
    facts       counts behind the message (keys differ by dataset)
    nearby      (Nearby(message, sources), ...): related data that does NOT answer the query. Show it apart.

A status says what the index holds, not that money was or was not spent: no payment rows never means zero.

A month of form 1590 without `org_id` is checked organization by organization: only reports cut off at that month
count (a later report does not give the earlier month). The status
is "available" only when every organization of the portfolio has a usable report at that month, else "partial": a
figure then covers facts["org_ids"]["available"] and ["partial"] alone, never the whole portfolio. facts also has
"cutoff", "covered_orgs", "portfolio_orgs" and "report_months" (how many organizations per cut-off month).

Example (the Children's Central Library, March 2025):

    found = check_coverage(connection, CoverageQuery("payments_1116", year=2025, month=3, org_id=21094))
    found.status      # "nothing_to_report"
    found.has_figure  # False
    found.message     # "Хүүхдийн төв номын сан · 2025 оны 3-р сар: ... тайлагнах гүйлгээгүй гэж мэдэгдсэн. ..."
    found.sources     # ("[Шилэн данс, 2025-03, маягт 1116](https://shilendans.gov.mn/organization/21094?...)",)
    found.nearby      # the closest months of the same organization that do have payment rows
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from .budget_law import AMENDED, ORIGINAL
from .culture_statistics import METRICS, NATIONAL, UVS, _source as _statistics_source
from .spending_kind import spending_by_org
from .sql_budget import PREDECESSORS, _law_citation, _predecessors, ministry_law_by_year
from .sql_common import SHILENDANS_URL, SqlResult, monthly_report_url, payment_source
from .sql_execution import EXECUTION_SOURCE, _execution_source, execution_by_org
from .sql_execution_months import at_month, report_state

NSO_REVENUE_URL = "https://www2.1212.mn/tables.aspx?TBL_ID=DT_NSO_0800_002V1"
STATISTICS_SOURCE = "[ССАЖЗЯ, салбарын статистик мэдээлэл](https://mocsty.gov.mn/news/statistic)"
PAYMENTS_SOURCE = f"[Шилэн данс, маягт 1116]({SHILENDANS_URL})"
NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"
NOT_ZERO = "Гүйлгээний мөр байхгүй нь зарлага тэг гэсэн үг биш."

DATASETS = ("budget_law", "payments_1116", "execution_1590", "culture_statistics", "investment_annex", "audit_documents")
_LAW_METRICS = {"total": "", "current": "Урсгал зардал", "capital": "Хөрөнгийн зардал"}
_LAW_LABELS = {"total": "нийт зардал", "current": "урсгал зардал", "capital": "хөрөнгийн зардал"}
_EXECUTION_METRICS = ("total", "by_kind")
# report_months.status (+ whether the index kept a row of a submitted report) -> Coverage.status
_REPORT_STATES = {"empty": "nothing_to_report", "missing": "not_published", "no_form": "form_not_found"}
_STATE_WORDS = {
    "available": "гүйлгээтэй тайлан",
    "nothing_to_report": "«тайлагнах гүйлгээгүй» гэж мэдэгдсэн",
    "not_published": "тайлан нийтлэгдээгүй",
    "form_not_found": "маягт олдоогүй",
    "no_rows": "тайлантай боловч санд гүйлгээний мөргүй",
}


@dataclass(frozen=True)
class CoverageQuery:
    dataset: str
    year: int | None = None
    month: int | None = None
    org_id: int | None = None
    metric: str | None = None
    scope: str | None = None
    version: str | None = None
    daily: bool = False
    unique_people: bool = False
    place: str | None = None


@dataclass(frozen=True)
class Nearby:
    message: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Coverage:
    query: CoverageQuery
    status: str
    message: str
    sources: tuple[str, ...] = ()
    periods: dict[str, tuple[str, ...]] = field(default_factory=dict)
    facts: dict = field(default_factory=dict)
    nearby: tuple[Nearby, ...] = ()

    @property
    def has_figure(self) -> bool:
        if self.status == "mixed":  # some organization-months have payment rows
            return self.facts.get("payment_rows", 0) > 0
        return self.status in {"available", "partial"}


def check_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    """Whether the index holds what `query` asks for (module docstring: inputs, outputs, example)."""
    checks = {"budget_law": _law_coverage, "payments_1116": _payments_coverage,
              "execution_1590": _execution_coverage, "culture_statistics": _statistics_coverage,
              "investment_annex": _investment_coverage, "audit_documents": _audit_coverage}
    if query.dataset not in checks:
        raise ValueError(f"Unknown dataset: {query.dataset!r}. Expected one of {DATASETS}.")
    if query.month is not None and (query.year is None or not 1 <= query.month <= 12):
        raise ValueError("`month` must be 1-12 and needs `year`.")
    return checks[query.dataset](connection, query)


def coverage_result(found: Coverage) -> SqlResult:
    """Present the status first and list nearby evidence separately."""
    lines = [found.message]
    if found.nearby:
        lines.extend(["", "**Тусад нь · санд байгаа ойролцоо мэдээлэл**"])
        lines.extend(f"- {item.message}" for item in found.nearby)
    sources = tuple(dict.fromkeys((*found.sources, *(source for item in found.nearby for source in item.sources))))
    return SqlResult("\n".join(lines), sources)


def _years(values) -> tuple[str, ...]:
    return tuple(str(value) for value in sorted(values))


def _org_name(connection: sqlite3.Connection, org_id: int) -> str | None:
    row = connection.execute("SELECT org_name FROM organizations WHERE org_id = ?", (org_id,)).fetchone()
    return row[0] if row else None


# --- budget law ---

def _law_versions(connection: sqlite3.Connection, scope: str, item: str) -> dict[int, dict[str, str]]:
    """{year: {version: source link}} for the ministry's article 6.1 `item`, or the state's article 7."""
    if scope == "ministry":
        return {year: {status: _law_citation(year, version, status) for status, version in versions.items()
                       if item in version["items"]}
                for year, versions in ministry_law_by_year(connection).items()}
    result: dict[int, dict[str, str]] = {}
    for year, status, as_of, url in connection.execute(
            "SELECT fiscal_year, status, as_of, source_url FROM national_budget WHERE article = '7' AND row_no = 0"):
        result.setdefault(int(year), {})[status] = \
            f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({as_of}), 7-р зүйл]({url})"
    return result


def _law_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    scope, metric = query.scope or "ministry", query.metric or "total"
    if scope not in {"ministry", "state"} or metric not in _LAW_METRICS:
        raise ValueError("budget_law: scope is 'ministry' or 'state', metric is 'total', 'current' or 'capital'.")
    if query.version not in {None, ORIGINAL, AMENDED}:
        raise ValueError(f"budget_law: version is {ORIGINAL!r} or {AMENDED!r}.")
    if scope == "state" and metric != "total":
        raise ValueError("budget_law: the catalog tracks only the state's total expenditure.")
    held = {year: versions for year, versions in
            _law_versions(connection, scope, _LAW_METRICS[metric]).items() if versions}
    label = f"{'Яамны' if scope == 'ministry' else 'Улсын'} төсвийн {_LAW_LABELS[metric]}"
    periods = {version: _years(year for year in held if version in held[year])
               for version in (ORIGINAL, AMENDED) if any(version in v for v in held.values())}
    span = ", ".join(_years(held))
    newest = tuple(list(held[max(held)].values())[-1:]) if held else ()
    other_statuses = [row[0] for row in connection.execute(
        "SELECT DISTINCT status FROM budget_facts WHERE fiscal_year = ? AND status NOT IN (?, ?) ORDER BY status",
        (query.year, ORIGINAL, AMENDED))] if query.year and scope == "ministry" else []
    facts = {"other_statuses": tuple(other_statuses)}

    def answer(status, message, sources=(), nearby=(), shown=periods):
        return Coverage(query, status, message, tuple(sources), shown, facts, tuple(nearby))

    if not held:
        return answer("not_in_index", f"{NO_INFO}. {label}: төсвийн хуулийн мөр санд алга.")
    year = query.year
    if year is not None and year not in held:
        nearby = [Nearby(f"{label} хуулиар {span} онуудад бий.", newest)]
        _, rows, _ = _predecessors(connection, year, _LAW_METRICS[metric]) if scope == "ministry" else ("", [], 0)
        if rows:
            nearby.insert(0, Nearby(
                f"{year} онд яам одоогийн бүтцээрээ байгаагүй. Тусдаа төсөвтэй байсан (нэмэхгүй): "
                + ", ".join(row["governor"] for row in rows) + ".",
                (f"[Монгол Улсын {year} оны төсвийн тухай хууль, 6.1-р зүйл]({rows[0]['source_url']})",)))
        return answer("not_in_index", f"{NO_INFO}. {year} оны {label.lower()} санд алга.", nearby=nearby)
    if query.month is not None or query.daily:
        nearby = [Nearby(f"Хуулийн дүн жилээр бий: {span}.", newest)]
        return answer("not_in_index", f"{NO_INFO}. Төсвийн хууль жилийн дүн баталдаг тул сар, өдрийн дүн алга.",
                      nearby=nearby)
    wanted = [year] if year is not None else sorted(held)
    if query.version and not any(query.version in held[y] for y in wanted):
        _, rows, _ = (_predecessors(connection, year, _LAW_METRICS[metric], query.version)
                      if scope == "ministry" and year is not None else ("", [], 0))
        if rows and query.version == ORIGINAL:  # 2024: enacted with culture and sport apart
            return answer("available", f"{year} оны {label.lower()}: {query.version} санд бий. Соёл, спорт тусдаа багцтай "
                          "байсан, нэмээгүй: " + ", ".join(row["governor"] for row in rows) + ".",
                          (f"[Монгол Улсын {year} оны төсвийн тухай хууль — {ORIGINAL}, 6.1-р зүйл]({rows[0]['source_url']})",))
        nearby = [Nearby(f"{y} оны {', '.join(held[y])} санд бий.", tuple(held[y].values())) for y in wanted[-1:]]
        return answer("not_in_index", f"{NO_INFO}. {', '.join(map(str, wanted))} оны {query.version} санд алга.",
                      nearby=nearby)
    if year is None:
        covered = periods[query.version] if query.version else _years(held)
        status = "available" if len(covered) == len(held) else "partial"
        sources = [held[int(y)].get(query.version) or list(held[int(y)].values())[-1] for y in covered]
        return answer(status, f"{label}: {', '.join(covered)} оны {query.version or 'төсвийн хууль'} санд бий.",
                      sources)
    versions = [query.version] if query.version else [v for v in (ORIGINAL, AMENDED) if v in held[year]]
    message = f"{year} оны {label.lower()}: {', '.join(versions)} санд бий."
    if other_statuses:
        message += f" Өөр төлөвийн дүн: {', '.join(other_statuses)}."
    return answer("available", message, [held[year][v] for v in versions],
                  shown={v: (str(year),) for v in versions})


# --- form 1116 ---

def _report_states(connection: sqlite3.Connection, year: int | None, month: int | None,
                   org_id: int | None) -> list[tuple[int, str, str]]:
    """(org_id, "YYYY-MM", state) for every organization-month the index knows about."""
    like = f"{year or '%'}-{f'{month:02d}' if month else '%'}"
    where, values = "report_month LIKE ?", [like]
    if org_id is not None:
        where, values = where + " AND org_id = ?", values + [org_id]
    with_rows = {(int(o), m) for o, m in connection.execute(
        f"SELECT DISTINCT org_id, report_month FROM transactions WHERE {where}", values)}
    states = {(int(o), m): _REPORT_STATES.get(status, "available" if (int(o), m) in with_rows else "no_rows")
              for o, m, status in connection.execute(
                  f"SELECT org_id, report_month, status FROM report_months WHERE {where}", values)}
    for key in with_rows - states.keys():  # an older single-organization file has no report_months table
        states[key] = "available"
    return sorted((o, m, state) for (o, m), state in states.items())


def _payments_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    org_id, year, month = query.org_id, query.year, query.month
    name = _org_name(connection, org_id) if org_id is not None else None
    if org_id is not None and name is None:
        return Coverage(query, "not_in_index", f"{NO_INFO}. Энэ байгууллага санд алга.", (PAYMENTS_SOURCE,))
    who = name or "Яам болон харьяа байгууллагууд"
    when = f"{year} оны {month}-р сар" if month else f"{year} он" if year else "бүх хугацаа"
    states = [] if query.daily else _report_states(connection, year, month, org_id)
    if not states:
        first, last = connection.execute(
            "SELECT MIN(report_month), MAX(report_month) FROM report_months WHERE ? IS NULL OR org_id = ?",
            (org_id, org_id)).fetchone()
        nearby = (Nearby(f"{who}: {first} – {last} хугацааны тайлангийн төлөв санд бий.", (PAYMENTS_SOURCE,)),) \
            if first else ()
        reason = "Энэ маягт сарын тайлан тул өдрийн хамрах хүрээг тогтоохгүй." if query.daily else \
            f"{who} · {when}: тайлан санд алга."
        return Coverage(query, "not_in_index", f"{NO_INFO}. {reason}", (PAYMENTS_SOURCE,), nearby=nearby)

    counts = Counter(state for _, _, state in states)
    periods = {state: tuple(sorted({m for _, m, s in states if s == state})) for state in counts}
    status = next(iter(counts)) if len(counts) == 1 else "mixed"
    like = f"{year or '%'}-{f'{month:02d}' if month else '%'}"
    rows, spending = connection.execute(
        "SELECT COUNT(*), COALESCE(SUM(duplicate_of IS NULL AND non_spending = ''), 0) FROM transactions "
        "WHERE report_month LIKE ? AND (? IS NULL OR org_id = ?)", (like, org_id, org_id)).fetchone()
    facts = {"org_months": dict(counts), "payment_rows": rows, "spending_rows": spending}

    nearby: tuple[Nearby, ...] = ()
    if org_id is not None and month:
        url = monthly_report_url(connection, org_id, year, month)
        sources = (payment_source(url),)
        sentence = {
            "available": f"тайлантай, санд {rows} гүйлгээний мөр бий.",
            "nothing_to_report": "тайлангаа ирүүлж, тайлагнах гүйлгээгүй гэж мэдэгдсэн.",
            "not_published": f"{NO_INFO}. Мэдээ цуглуулах үед тайлан нийтлэгдээгүй байсан.",
            "form_not_found": f"{NO_INFO}. Мэдээ цуглуулах үед төлбөрийн тайлангийн маягт олдоогүй.",
            "no_rows": f"тайлан ирүүлсэн боловч гүйлгээний мөрийн {NO_INFO[0].lower()}{NO_INFO[1:]}.",
        }[status]
        message = f"{name} · {when}: {sentence}"
        if status != "available":
            message += f" {NOT_ZERO}"
            nearby = _nearest_payments(connection, org_id, f"{year}-{month:02d}")
    else:
        sources = (PAYMENTS_SOURCE,)
        unit = "сар" if org_id is not None else "байгууллага-сар"
        parts = ", ".join(f"{words} {counts[state]:,}" for state, words in _STATE_WORDS.items() if counts[state])
        message = f"{who} · {when}, {unit}: {parts}."
        if set(counts) != {"available"}:
            message += f" {NOT_ZERO}"
    return Coverage(query, status, message, sources, periods, facts, nearby)


def _nearest_payments(connection: sqlite3.Connection, org_id: int, period: str) -> tuple[Nearby, ...]:
    """The closest earlier and later month of the organization that does have payment rows."""
    result = []
    for order, comparison in (("DESC", "<"), ("ASC", ">")):
        row = connection.execute(
            f"SELECT report_month, source_url FROM transactions WHERE org_id = ? AND report_month {comparison} ? "
            f"ORDER BY report_month {order} LIMIT 1", (org_id, period)).fetchone()
        if row:
            result.append(Nearby(f"Гүйлгээтэй хамгийн ойрын {'өмнөх' if comparison == '<' else 'дараах'} сар: {row[0]}.",
                                 (payment_source(row[1]),)))
    return tuple(result)


# --- form 1590 ---

def _execution_states(connection: sqlite3.Connection, year: int, metric: str,
                      month: int | None = None) -> dict[int, tuple]:
    """{org_id: (state, the reading of its report)}, by the same checks the answers use. With `month`, the report
    cut off at that month where the index holds it, else the newest of the year."""
    if metric == "total":
        newest = {item.org_id: item for item in execution_by_org(connection, year)}
        if month is not None:
            newest.update(at_month(connection, f"{year}-{month:02d}"))
        items = list(newest.values())
        usable = {item.org_id: item.used_accounts > 0 and item.approved >= 0 and item.executed >= 0 for item in items}
    else:
        items = spending_by_org(connection, year)
        usable = {item.org_id: bool(item.groups) for item in items}
    return {item.org_id: ("unusable" if not usable[item.org_id] else
                          "partial" if item.skipped_accounts else "available", item) for item in items}


def _cutoffs(report_months) -> str:
    """"11-р сараар 78 байгууллага, 10-р сараар 3 байгууллага", the latest cut-off first."""
    return ", ".join(f"{int(period[5:])}-р сараар {count} байгууллага"
                     for period, count in sorted(Counter(report_months).items(), reverse=True))


def _cumulative(period: str) -> str:
    """What a form 1590 report cut off at "YYYY-MM" holds."""
    return f"{period[:4]} оны эхнээс {int(period[5:])}-р сар хүртэлх өссөн дүн"


def _execution_month(connection: sqlite3.Connection, query: CoverageQuery, states: dict[int, tuple]) -> Coverage:
    """The portfolio at one cut-off month: only the reports cut off at that month, organization by organization."""
    year, month = query.year, query.month
    period = f"{year}-{month:02d}"
    who = "Яам болон харьяа байгууллагууд"
    portfolio = max(connection.execute("SELECT COUNT(*) FROM organizations").fetchone()[0], len(states))
    at = sorted((found for found in states.values() if found[1].report_month == period), key=lambda f: f[1].name)
    counts = Counter(state for state, _ in at)
    meaning = (f"{month}-р сар нь таслах сар: дүн нь {_cumulative(period)}, дан ганц {month}-р сарын "
               "зарцуулалт биш.")
    facts = {"cutoff": period, "covered_orgs": len(at), "portfolio_orgs": portfolio,
             "reports": {year: dict(counts)},
             "report_months": {year: dict(Counter(item.report_month for _, item in states.values()))},
             "org_ids": {state: tuple(sorted(item.org_id for s, item in at if s == state)) for state in counts}}

    apart = []  # what the index holds of the year at other cut-offs: never counted in this month
    others = [item.report_month for _, item in states.values() if item.report_month != period]
    if others:
        apart.append(f"{year} оны өөр сараар тасалсан тайлан: {_cutoffs(others)}. Эдгээр нь {month}-р сарын "
                     "хамрах хүрээнд ороогүй.")
    if portfolio > len(states):
        apart.append(f"{portfolio - len(states)} байгууллагын {year} оны тайлан санд алга.")
    nearby = (Nearby(" ".join(apart), (EXECUTION_SOURCE,)),) if apart else ()

    if not at:
        return Coverage(query, "not_in_index",
                        f"{NO_INFO}. {who}: {year} оны {month}-р сараар тасалсан 1590 тайлан алга. {meaning}",
                        (EXECUTION_SOURCE,), facts=facts, nearby=nearby)
    usable = counts["available"] + counts["partial"]
    status = "unusable" if not usable else "available" if counts["available"] == portfolio else "partial"
    message = (f"{who} · {year} оны {month}-р сараар тасалсан 1590 тайлан: багцын {portfolio} байгууллагаас "
               f"{len(at)} байгууллагынх санд бий. Дүнг бүрэн ашиглах {counts['available']}, хэсэгчлэн "
               f"{counts['partial']}, боломжгүй {counts['unusable']}. {meaning}")
    if len(at) < portfolio:
        message += f" Энэ нь бүх багцын дүн биш: үлдсэн {portfolio - len(at)} байгууллага ороогүй."
    if not usable:
        message = f"{NO_INFO}: ашиглах боломжтой дүн алга. {message}"
    sources: tuple[str, ...] = (EXECUTION_SOURCE,)
    if len(at) <= 5:  # few enough to name, each with its own report
        words = {"available": "дүнг бүрэн ашиглана", "partial": "дүнг хэсэгчлэн ашиглана",
                 "unusable": "дүнг ашиглах боломжгүй"}
        message += "".join(f"\n- {item.name}: {words[state]}" for state, item in at)
        sources = tuple(_execution_source(item) for _, item in at)
    periods = {state: (period,) for state in ("available", "partial", "unusable") if counts[state]}
    return Coverage(query, status, message, sources, periods, facts, nearby)


def _execution_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    metric = query.metric or "total"
    if metric not in _EXECUTION_METRICS:
        raise ValueError(f"execution_1590: metric is one of {_EXECUTION_METRICS}.")
    org_id, year, month = query.org_id, query.year, query.month
    name = _org_name(connection, org_id) if org_id is not None else None
    if org_id is not None and name is None:
        return Coverage(query, "not_in_index", f"{NO_INFO}. Энэ байгууллага санд алга.", (EXECUTION_SOURCE,))
    who = name or "Яам болон харьяа байгууллагууд"
    newest = {int(y): m for y, m in connection.execute(
        "SELECT year, MAX(report_month) FROM budget_execution WHERE ? IS NULL OR org_id = ? GROUP BY year",
        (org_id, org_id))}
    held = f"{who}: {', '.join(_years(newest))} оны гүйцэтгэлийн тайлан санд бий." if newest else ""
    nearby_held = (Nearby(held, (EXECUTION_SOURCE,)),) if newest else ()
    if (year is not None and year not in newest) or not newest or query.daily:
        what = "өдрийн гүйцэтгэл" if query.daily else f"{f'{year} оны ' if year else ''}гүйцэтгэлийн тайлан (маягт 1590)"
        return Coverage(query, "not_in_index", f"{NO_INFO}. {who}: {what} санд алга.", (EXECUTION_SOURCE,),
                        nearby=nearby_held)

    years = [year] if year is not None else sorted(newest)
    found = {y: _execution_states(connection, y, metric, month) for y in years}
    if org_id is None and month is not None:
        return _execution_month(connection, query, found[year])
    if org_id is not None:
        found = {y: {org_id: states[org_id]} for y, states in found.items()}
    counts = {y: dict(Counter(state for state, _ in states.values())) for y, states in found.items()}
    every = {state for per_year in counts.values() for state in per_year}
    portfolio = connection.execute("SELECT COUNT(*) FROM organizations").fetchone()[0] if org_id is None else 1
    incomplete_orgs = {y: max(0, portfolio - len(states)) for y, states in found.items()}
    incomplete_window = org_id is None and any(
        len({item.report_month for _, item in states.values()}) > 1 for states in found.values()
    )
    if every == {"unusable"}:
        status = "unusable"
    elif every == {"available"} and not any(incomplete_orgs.values()) and not incomplete_window:
        status = "available"
    else:
        status = "partial"
    periods = {state: _years(y for y in years if state in counts[y])
               for state in ("available", "partial", "unusable") if state in every}
    facts = {"reports": counts, "newest_report_month": {y: newest[y] for y in years},
             "missing_orgs_by_year": incomplete_orgs,
             "report_months": {y: dict(Counter(item.report_month for _, item in states.values()))
                               for y, states in found.items()}}

    if org_id is not None and year is not None:
        state, item = found[year][org_id]
        report_month = item.report_month
        source = f"[{name} — Шилэн дансны {report_month} төсвийн гүйцэтгэлийн тайлан (маягт 1590)]({item.source_url})"
        if month is not None and month != int(report_month[5:]):
            return Coverage(
                query, "not_in_index",
                f"{NO_INFO}. {name}: {year} оны {month}-р сараар тасалсан гүйцэтгэл алга."
                + (f" {state_words}." if (state_words := report_state(connection, org_id, f"{year}-{month:02d}")) else ""),
                (source,),
                nearby=(Nearby(f"Санд {report_month} хүртэлх өссөн дүнтэй тайлан л бий.", (source,)),))
        cutoff = "" if month is None else f" {month}-р сар нь таслах сар, дан ганц {month}-р сарын зарцуулалт биш."
        if state == "unusable":
            why = ("данс нь тайлангийн нийт дүнтэйгээ таарахгүй эсвэл сөрөг дүнтэй" if item.skipped_accounts else
                   "индекс уншиж чадах нийт дүн, задаргааны мөр алга")
            others = {y: s for y in sorted(newest) if y != year
                      for s in [_execution_states(connection, y, metric).get(org_id)] if s and s[0] != "unusable"}
            nearby = tuple(Nearby(f"{y} оны тайлан ашиглах боломжтой ({'бүрэн' if s[0] == 'available' else 'хэсэгчлэн'}).",
                                  (_execution_source(s[1]) if metric == "total" else
                                   f"[{name} — маягт 1590, {s[1].report_month}]({s[1].source_url})",))
                           for y, s in list(others.items())[-1:])
            return Coverage(query, state, f"{NO_INFO}. {name} · {year} он: 1590 тайлан бий, гэхдээ дүнг ашиглах "
                            f"боломжгүй — {why}.{cutoff}", (source,), periods, facts, nearby)
        message = f"{name} · {year} он: 1590 тайлангийн дүнг ашиглах боломжтой ({_cumulative(report_month)})."
        if state == "partial":
            message = (f"{name} · {year} он: 1590 тайлангийн дүнг хэсэгчлэн ашиглана — {item.skipped_accounts} данс "
                       f"шалгалтад тэнцээгүй тул ороогүй ({_cumulative(report_month)}).")
        if metric == "total" and item.approved > 0 and item.executed == 0:
            message += " Гүйцэтгэлийг 0 гэж нийтэлсэн."
        return Coverage(query, state, message + cutoff, (source,), periods, facts)

    lines = []
    for y, c in counts.items():
        when = (_cumulative(newest[y]) if org_id is not None else
                f"таслах сар: {_cutoffs(item.report_month for _, item in found[y].values())}")
        lines.append(f"{y} он ({when}): бүрэн ашиглах {c.get('available', 0)}, хэсэгчлэн {c.get('partial', 0)}, "
                     f"боломжгүй {c.get('unusable', 0)}"
                     + (f", тайлангүй {incomplete_orgs[y]}" if incomplete_orgs[y] else ""))
    unit = "тайлангийн" if org_id is not None else "байгууллагын"
    return Coverage(query, status, f"{who}, 1590 тайлан ({unit} тоо). Дүн нь оны эхнээс таслах сар хүртэлх өссөн "
                    "дүн. " + ". ".join(lines) + ".", (EXECUTION_SOURCE,), periods, facts)


# --- culture statistics ---

def _statistics_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    if query.metric is not None and query.metric not in METRICS:
        raise ValueError(f"culture_statistics: metric is one of {tuple(METRICS)}.")
    scope = query.scope or NATIONAL
    rows = connection.execute("SELECT * FROM culture_statistics ORDER BY year, scope, metric").fetchall()
    levels = {place: tuple(sorted({row["metric"] for row in rows if row["scope"] == place}))
              for place in sorted({row["scope"] for row in rows})}
    facts = {"levels": levels, "granularity": "year", "unique_people": False}
    matching = [row for row in rows if row["scope"] == scope and query.metric in (None, row["metric"])]
    selected = [row for row in matching if query.year in (None, row["year"])]
    periods = {metric: _years(row["year"] for row in selected if row["metric"] == metric)
               for metric in METRICS if any(row["metric"] == metric for row in selected)}

    def annual(candidates) -> tuple[Nearby, ...]:
        """The yearly registered visits closest to the query: never divided into days or people."""
        year = max((row["year"] for row in candidates), default=None)
        return tuple(Nearby(f"{row['year']} оны жилийн дүн, {row['scope']}, {METRICS[row['metric']][0]}: "
                            f"{row['visits']:,} бүртгэгдсэн үйлчлүүлэлт (давхардалгүй хүний тоо биш).",
                            (_statistics_source(row),))
                     for row in candidates if row["year"] == year)

    asked = [what for what, wanted in (("давхардалгүй хүний тоо", query.unique_people),
                                       ("өдрийн дүн", query.daily),
                                       ("сарын дүн", query.month is not None and not query.daily)) if wanted]
    if asked:
        return Coverage(query, "not_in_index",
                        f"{NO_INFO}. Соёлын статистикт {', '.join(asked)} алга. Зөвхөн жилийн бүртгэгдсэн "
                        "үйлчлүүлэлтийн тоо бий. Жилийн дүнг өдөр, сард хуваах, хүний тоо болгох боломжгүй.",
                        (STATISTICS_SOURCE,), periods, facts, annual(selected or matching))
    if not selected:
        nearby = annual(matching or [row for row in rows if row["scope"] == NATIONAL
                                     and query.metric in (None, row["metric"])])
        label = METRICS[query.metric][0] if query.metric else "соёлын статистик"
        return Coverage(query, "not_in_index",
                        f"{NO_INFO}. {scope}, {f'{query.year} он, ' if query.year else ''}{label}: мөр алга.",
                        (STATISTICS_SOURCE,), facts=facts, nearby=nearby)
    names = ", ".join(f"{METRICS[metric][0]} ({', '.join(years)})" for metric, years in periods.items())
    sources = tuple(dict.fromkeys(_statistics_source(row) for row in selected))
    return Coverage(query, "available", f"{scope}, жилийн бүртгэгдсэн үйлчлүүлэлт: {names}.", sources, periods, facts)


# --- "Санд ямар мэдээлэл байна?" ---

def _span(first: str, last: str) -> str:
    return first if first == last else f"{first} – {last}"


def _coverage_answer(connection: sqlite3.Connection) -> SqlResult:
    """What the database holds: which years of each kind of data, counted from the tables themselves."""
    import json

    short, lines, sources, older_laws, annexes = ["Санд дараах мэдээлэл бий:"], [], [], [], []
    laws = ministry_law_by_year(connection)
    if laws:
        years = sorted(laws)
        only_final = [str(year) for year in years if ORIGINAL not in laws[year]]
        statuses = sorted({row[0] for row in connection.execute("SELECT DISTINCT status FROM budget_facts")})
        line = (f"- **Яамны төсөв** (Монгол Улсын төсвийн тухай хуулиар): {len(years)} он — "
                f"{', '.join(map(str, years))}")
        if only_final:
            line += f" ({', '.join(only_final)} оных зөвхөн тодотгосон хувилбар)"
        before = [year for year in PREDECESSORS if year < years[0] and _predecessors(connection, year)[1]]
        if before:
            line += (f". {', '.join(map(str, before))} онд яам одоогийн бүтцээрээ байгаагүй — соёл, спортын төсөв "
                     "тусдаа (хуулиас)")
        short.append(line + ".")
        lines.append(line + "." + (f" {max(years)} онд мөн: {', '.join(s for s in statuses if s not in (AMENDED, ORIGINAL))}."
                                   if statuses else ""))
        citations = [_law_citation(year, laws[year][AMENDED if AMENDED in laws[year] else ORIGINAL],
                                   AMENDED if AMENDED in laws[year] else ORIGINAL) for year in years]
        sources.append(citations[-1])  # the newest law; one source of each kind stays visible (3 are shown)
        older_laws = citations[:-1]
    state = check_coverage(connection, CoverageQuery("budget_law", scope="state"))
    if state.has_figure:
        for version, years in state.periods.items():
            lines.append(f"  - Улсын төсвийн дүн, {version}: {', '.join(years)}.")
    for row in connection.execute(
        "SELECT fiscal_year, budget_status, source_url, COUNT(*) AS projects FROM investments "
        "WHERE source_page IS NOT NULL AND record_type = 'project' GROUP BY fiscal_year, budget_status, source_url"):
        line = (f"- **Хөрөнгө оруулалт** — {row['fiscal_year']} оны төсвийн {row['budget_status']}, "
                f"сайдын багцын {row['projects']} төсөл.")
        short.append(line)
        lines.append(line)
        annexes.append(f"[{row['fiscal_year']} оны төсвийн {row['budget_status']}, 2-р хавсралт]({row['source_url']})")
    first, last = connection.execute("SELECT MIN(year), MAX(year) FROM culture_statistics").fetchone()
    if first:
        levels = check_coverage(connection, CoverageQuery("culture_statistics")).facts["levels"]
        line = (f"- **Соёлын үйлчилгээний статистик** — {_span(str(first), str(last))} оны жилийн бүртгэгдсэн "
                f"үйлчлүүлэлт ({', '.join(sorted(levels, key=lambda place: place != NATIONAL))}). Сайдын багцаас өргөн "
                "хамрах хүрээтэй. Өдрийн болон давхардалгүй хүний тоо алга.")
        short.append(line)
        lines.append(line)
        for scope, metrics in levels.items():
            names = [METRICS[metric][0] for metric in METRICS if metric in metrics]
            lines.append(f"  - {scope}: {', '.join(names)}.")
        sources.append(STATISTICS_SOURCE)
    first, last, count, orgs = connection.execute(
        "SELECT MIN(report_month), MAX(report_month), COUNT(*), COUNT(DISTINCT org_id) FROM transactions").fetchone()
    if count:
        line = (f"- **Шилэн дансны төлбөр** (маягт 1116): {_span(first, last)}, {orgs} байгууллагын {count:,} гүйлгээ "
                "(5 саяас дээш, цалингүй)")
        short.append(line + ".")
        lines.append(line + ".")
        sources.append(PAYMENTS_SOURCE)
    if connection.execute("SELECT 1 FROM report_months LIMIT 1").fetchone():
        reports = check_coverage(connection, CoverageQuery("payments_1116"))
        counted = reports.facts["org_months"]
        parts = ", ".join(f"{words} {counted[key]:,}" for key, words in _STATE_WORDS.items() if counted.get(key))
        span = sorted(month for months in reports.periods.values() for month in months)
        line = (f"  - Сарын тайлангийн төлөв, {_span(span[0], span[-1])}, байгууллага-сар: {parts}. {NOT_ZERO}")
        short.append(line)
        lines.append(line)
        if not count:
            sources.append(PAYMENTS_SOURCE)
    execution = check_coverage(connection, CoverageQuery("execution_1590"))
    if execution.status != "not_in_index":
        months = execution.facts["newest_report_month"]
        newest = max(months)
        counted = execution.facts["reports"]
        unusable = sum(per_year.get("unusable", 0) + per_year.get("partial", 0) for per_year in counted.values())
        line = (f"- **Төсвийн гүйцэтгэл** (Шилэн данс, маягт 1590): {_span(str(min(months)), str(newest))} он. "
                "Дүн нь оны эхнээс тайлангийн таслах сар хүртэлх өссөн дүн, таслах сар байгууллага бүрд адилгүй "
                f"(хамгийн сүүлийнх нь {months[newest]}).")
        if unusable:
            line += f" Байгууллага-жилийн {unusable} тайлангийн дүнг бүрэн ашиглах боломжгүй."
        short.append(line)
        lines.append(line)
        for year, per_year in counted.items():
            cutoffs = _cutoffs(Counter(execution.facts["report_months"][year]).elements())
            lines.append(f"  - {year} он (таслах сар: {cutoffs}): бүрэн ашиглах {per_year.get('available', 0)}, "
                         f"хэсэгчлэн {per_year.get('partial', 0)}, боломжгүй {per_year.get('unusable', 0)} байгууллага.")
        sources.append(EXECUTION_SOURCE)
    first, last = connection.execute("SELECT MIN(period), MAX(period) FROM national_revenue").fetchone()
    if first:
        line = f"- **Улсын төсвийн орлого татварын төрлөөр** (ҮСХ, гүйцэтгэл): {_span(first, last)}"
        short.append(line + ".")
        lines.append(line + ".")
        sources.append(f"[ҮСХ, DT_NSO_0800_002V1]({NSO_REVENUE_URL})")
    first, last = connection.execute("SELECT MIN(year), MAX(year) FROM local_revenue").fetchone()
    if first:
        lines.append(f"- **Орон нутгийн төсвийн орлого төрлөөр** (ҮСХ, гүйцэтгэл, жилээр): {_span(str(first), str(last))} — "
                     "улсын төсөвт орсон татварыг тооцоход.")
    documents: dict[str, dict] = {}
    for (metadata,) in connection.execute("SELECT metadata_json FROM evidence_chunks"):
        meta = json.loads(metadata)
        if meta.get("source_id") and meta.get("content_type") != "glossary":
            documents.setdefault(meta["source_id"], meta)
    if documents:
        audits = [m for key, m in documents.items() if key.startswith("AUD")]
        local = sum(1 for m in audits if m.get("content_type") == "local_organization_audit_report")
        periods = sorted({str(m.get("fiscal_period", ""))[:4] for m in documents.values()
                          if str(m.get("fiscal_period", ""))[:4].isdigit()})
        line = f"- **Баримт бичиг**: {len(documents)} ({len(audits)} нь аудитын тайлан"
        line += f", үүнээс {local} нь аймгийн байгууллагынх" if local else ""
        line += f"), голдуу {_span(periods[0], periods[-1])} оных" if periods else ")"
        short.append(line + ".")
        lines.append(line + ":")
        lines += [f"  - {key}: {meta.get('document_title', '')} ({str(meta.get('fiscal_period', '')).replace('; ', ', ')})"
                  for key, meta in sorted(documents.items())]
    if len(short) == 1:
        return SqlResult(f"{NO_INFO}.", ())
    note = "Эдгээрээс өөр он, өөр төрлийн мэдээлэл (жишээ нь 2022 оны төлбөр) одоогийн санд алга."
    short.append(note)
    return SqlResult("\n".join(["Санд байгаа мэдээлэл:", *lines]), tuple(sources + annexes + older_laws),
                     ("Он бүрийн хамрах хүрээг хүснэгтүүдээс шууд тоолов.",), summary="\n".join(short))


def _investment_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    """Published annexes kept in the index, grouped by year and budget status."""
    from .annex_choice import IN_FORCE_FIRST

    if query.version not in {None, *IN_FORCE_FIRST}:
        raise ValueError("investment_annex: unknown version")
    rows = connection.execute(
        "SELECT fiscal_year, budget_status, source_url, COUNT(*) "
        "FROM investments WHERE record_type = 'project' AND source_page IS NOT NULL "
        "AND (? IS NULL OR sector = ?) "
        "AND (? IS NULL OR province_or_city = ?) "
        "GROUP BY fiscal_year, budget_status, source_url ORDER BY fiscal_year, as_of",
        (query.scope, query.scope, query.place, query.place),
    ).fetchall()
    selected = [row for row in rows if query.year in (None, row[0]) and query.version in (None, row[1])]
    if not selected or query.month is not None or query.daily:
        nearby = tuple(Nearby(f"{year} он · {status} · {count} төсөл.", (f"[{status}]({url})",))
                       for year, status, url, count in rows)
        return Coverage(query, "not_in_index", f"{NO_INFO}. Асуусан хүрээний хөрөнгө оруулалтын хавсралт алга."
                        + (" Хавсралтад жилийн санхүүжилт бий." if query.month is not None or query.daily else ""),
                        nearby=nearby)
    scope = f"{query.scope} салбар" if query.scope else "Сайдын багц"
    if query.place:
        scope += f" · {query.place}"
    sources = tuple(f"[{year} он · {status}]({url})" for year, status, url, _ in selected)
    periods = {status: _years({y for y, s, *_ in selected if status == s}) for status in {r[1] for r in selected}}
    lines = "\n".join(f"- {year} он · {status} · {count} төсөл." for year, status, _, count in selected)
    return Coverage(query, "available", f"{scope} · санд байгаа хөрөнгө оруулалтын хавсралт\n\n{lines}",
                    sources, periods)


def _audit_coverage(connection: sqlite3.Connection, query: CoverageQuery) -> Coverage:
    """Count documents once even when several excerpts cite the same report."""
    import json
    import re

    if query.scope not in {None, "ministry", "local"}:
        raise ValueError("audit_documents: scope is 'ministry' or 'local'")
    documents = {}
    for (raw,) in connection.execute(
        "SELECT metadata_json FROM evidence_chunks WHERE json_extract(metadata_json, '$.source_id') LIKE 'AUD-%' "
        "ORDER BY chunk_id"
    ):
        meta = json.loads(raw)
        key = meta["source_id"]
        local = meta.get("content_type") == "local_organization_audit_report"
        periods = set(map(int, re.findall(r"\b20\d{2}\b", meta.get("fiscal_period") or "")))
        if key in documents:
            documents[key][3].update(periods)
        else:
            documents[key] = (meta.get("document_title") or key, meta.get("source_url"), local, periods)
    selected = [row for row in documents.values() if (query.year is None or query.year in row[3])
                and (query.scope is None or row[2] == (query.scope == "local"))]
    if not selected or query.month is not None or query.daily:
        held = _years({year for _, _, _, periods in documents.values() for year in periods})
        nearby = (Nearby(f"Санд индексэлсэн аудитын хугацаанд {', '.join(held)} он багтсан.", ()),) if held else ()
        return Coverage(query, "not_in_index", f"{NO_INFO}. Асуусан он, хамрах хүрээнд тохирох аудитын баримт алга.",
                        nearby=nearby)
    parts = []
    sources = []
    for local in (False, True):
        group = [row for row in selected if row[2] == local]
        if group:
            label = "Аймгийн байгууллагын аудит, яамны багцад хамаарахгүй" if local else "Яамны багц, салбарын аудит"
            parts.append(f"- {label} · {len(group)} баримт.")
        for title, url, _, _ in group:
            if url:
                sources.append(f"[{title}{' (аймгийн байгууллагын аудит)' if local else ''}]({url})")
    return Coverage(query, "available", "Санд индексэлсэн аудитын баримтууд\n\n" + "\n".join(parts),
                    tuple(dict.fromkeys(sources)), facts={"documents": len(selected)})
