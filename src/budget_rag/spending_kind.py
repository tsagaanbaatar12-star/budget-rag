"""What an organization spent its budget on, by kind, from Shilendans form 1590 (owner's test question 4,
2026-12-14: "Улсын драмын эрдмийн театр 2024 онд юунд хамгийн их мөнгө зарцуулсан бэ?" got the 10 largest
receivers of its payments, not what the money was for).

Form 1590 lists, per treasury account, the budget and its execution by economic code: salaries, social insurance,
heating and electricity, supplies, travel, services, grants. Its detail lines (`budget_execution.is_detail`) are
added up by the first 4 digits of the code (`GROUPS`). Payments (form 1116) say who received money; this says what
for. An account whose detail lines do not add up to its own total (`account_check` "mismatch") or that has a
negative amount is left out and named, never guessed.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
from decimal import Decimal

from .charts import ChartRow, make_chart
from .completeness import SPENDING_PREFIXES
from .routing import _WHAT_FOR, is_org_budget_breakdown
from .salary import _OTHER_MINISTRY, _SECTOR, _SOME_ORG, _named_org, _no_info, _period
from .shilendans import MINISTRY_ID
from .sql_common import SqlResult, _YEAR, _format_million, _format_mnt, _readable, join_organizations, organizations_asked
from .sql_execution import EXECUTION_SOURCE, _execution_source

LISTED = 5

# The 4-digit groups of the economic classification, in plain words (the reports' own group lines, shortened).
GROUPS = {
    "2101": "Цалин хөлс, нэмэгдэл, урамшуулал",
    "2102": "Ажил олгогчийн нийгмийн даатгалын шимтгэл",
    "2103": "Байрны тогтмол зардал (цахилгаан, халаалт, ус)",
    "2104": "Хангамж, бараа материал (бичиг хэрэг, холбоо, шатахуун)",
    "2105": "Нормативт зардал (хоол, эм, хувцас)",
    "2106": "Эд хогшил, урсгал засвар",
    "2107": "Томилолт, зочны зардал",
    "2108": "Бусдаар гүйцэтгүүлсэн ажил, үйлчилгээ",
    "2109": "Бараа үйлчилгээний бусад зардал",
    "2121": "Татаас",
    "2122": "Татаас",
    "2131": "Засгийн газрын урсгал шилжүүлэг",
    "2132": "Тэтгэмж, шагнал урамшуулал, бусад урсгал шилжүүлэг",
}
STAFF = ("2101", "2102")  # salaries and the employer's social insurance

# One kind named in the question ("томилолтод хэд зарцуулсан бэ?"): (question words, what the report's line
# is called, a name for it). A group's whole code when the kind is a group, else words of the detail lines.
KINDS = (  # the question words are also in routing._KIND
    (r"томилолт", ("2107",), None, "томилолт, зочны зардал"),
    (r"шатахуун|тээвэр,?\s+шатахуун", None, r"шатахуун", "тээвэр, шатахуун"),
    (r"цахилгаан", None, r"цахилгаан", "гэрэл, цахилгаан"),
    (r"халаалт|түлш", None, r"халаалт|түлш", "түлш, халаалт"),
    (r"түрээс", None, r"түрээс", "түрээс"),
    (r"урсгал\s+засвар", None, r"урсгал\s+засвар", "урсгал засвар"),
    (r"бичиг\s+хэрэг", None, r"бичиг\s+хэрэг", "бичиг хэрэг"),
    (r"интернэт|шуудан", None, r"шуудан|интернэт", "шуудан, холбоо, интернэт"),
    (r"нийгмийн\s+даатгал", ("2102",), None, "нийгмийн даатгалын шимтгэл"),
    (r"шагнал|тэтгэмж", ("2132",), None, "тэтгэмж, шагнал урамшуулал"),
)
_CAPITALS = re.compile(r"\s*[А-ЯЁӨҮ]{3,}(?!\w)")  # a total line that carries a part's code


@dataclass
class OrgSpending:
    """One organization's year: spending per 4-digit group and per detail line (code, name)."""
    org_id: int
    name: str
    year: int
    report_month: str
    source_url: str
    groups: dict[str, list[int]] = field(default_factory=dict)  # group -> [approved, executed]
    lines: dict[tuple[str, str], list[int]] = field(default_factory=dict)
    skipped_accounts: int = 0

    @property
    def executed(self) -> int:
        return sum(amounts[1] for amounts in self.groups.values())


def spending_by_org(connection: sqlite3.Connection, year: int) -> list[OrgSpending]:
    """Every organization's newest form 1590 report of `year`, detail lines by group (all usable accounts)."""
    orgs: dict[int, OrgSpending] = {}
    accounts: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for row in connection.execute(
        "SELECT e.org_id, o.org_name, e.report_month, e.account, e.account_check, e.econ_code, e.econ_name, "
        "e.is_detail, e.approved_year_100th_mnt AS approved, e.executed_100th_mnt AS executed, e.source_url "
        "FROM budget_execution e LEFT JOIN organizations o ON o.org_id = e.org_id "
        "WHERE e.year = ? ORDER BY e.org_id, e.line_no", (year,)):
        org = int(row["org_id"])
        orgs.setdefault(org, OrgSpending(org, row["org_name"] or str(org), year, row["report_month"], row["source_url"]))
        accounts.setdefault((org, row["account"] or ""), []).append(row)
    for (org, _), rows in accounts.items():
        details = [row for row in rows if row["is_detail"] and (row["econ_code"] or "").startswith(SPENDING_PREFIXES)
                   and not _CAPITALS.match(row["econ_name"] or "")]
        if not details:
            continue
        if rows[0]["account_check"] == "mismatch" or any(int(row["executed"]) < 0 or int(row["approved"]) < 0
                                                          for row in details):
            orgs[org].skipped_accounts += 1
            continue
        item = orgs[org]
        for row in details:
            code = row["econ_code"]
            group = item.groups.setdefault(code[:4], [0, 0])
            line = item.lines.setdefault((code, (row["econ_name"] or code).strip()), [0, 0])
            for amounts in (group, line):
                amounts[0] += int(row["approved"])
                amounts[1] += int(row["executed"])
    return list(orgs.values())


def group_name(group: str) -> str:
    return GROUPS.get(group, f"Бусад зардал (код {group})")


def kind_named(question: str):
    for words, groups, line_words, label in KINDS:
        if re.search(words, question, re.IGNORECASE):
            return groups, line_words, label
    return None


def _members(connection: sqlite3.Connection, question: str) -> tuple[set[int] | None, str, str]:
    """(organizations or None for one named, who in words, its name) — None set = every organization."""
    org = _named_org(connection, question)
    central = bool(re.search(r"төв\s+аппарат", question, re.IGNORECASE))
    sector = _SECTOR.search(question) if org is None or (org == MINISTRY_ID and not re.search(
        r"\bяам", question, re.IGNORECASE)) else None
    if sector:
        name = "Спорт" if sector[1].casefold().startswith("спорт") else "Соёл"
        members = {row[0] for row in connection.execute(
            "SELECT org_id FROM organizations WHERE sector = ? AND org_group != 'Яам'", (name,))}
        return members, f"{name.lower()}ын салбарын байгууллагууд", ""
    if org is not None and (org != MINISTRY_ID or central):
        name = connection.execute("SELECT org_name FROM organizations WHERE org_id = ?", (org,)).fetchone()
        name = name[0] if name else str(org)
        return {org}, "яамны төв аппарат" if org == MINISTRY_ID else name, name
    return None, "яам болон харьяа байгууллагууд", ""


def spending_kind_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    years = [year for (year,) in connection.execute("SELECT DISTINCT year FROM budget_execution ORDER BY year")]
    asked = {int(named) for named in _YEAR.findall(question)}
    if is_org_budget_breakdown(question):
        if _OTHER_MINISTRY.search(question):
            return _no_info("Тухайн яамны төсвийн задаргаа санд байхгүй.")
        if len(asked) > 1:
            return SqlResult("Төсвийн задаргааг аль оноор харах вэ?", (EXECUTION_SOURCE,))
    year = asked.pop() if len(asked) == 1 else None
    if not years or (year is not None and year not in years):
        held = f" Санд {', '.join(map(str, years))} оных бий." if years else ""
        return _no_info(f"{f'{year} оны төсвийн' if year else 'Төсвийн'} гүйцэтгэлийн тайлан санд байхгүй.{held}")
    named = organizations_asked(connection, question)
    if len(named) > 1:
        parts = []
        for org, name in named:
            who = "яамны төв аппарат" if org == MINISTRY_ID else name
            parts.append((name, _spending_of(connection, question, years, year, ({org}, who, name))))
        return join_organizations(parts)
    scope = _members(connection, question)
    if is_org_budget_breakdown(question) and not scope[2]:
        return _no_info("Байгууллагын бүтэн нэрийг бичиж төсвийн задаргааг асууна уу.")
    if scope[0] is None and _SOME_ORG.search(question) and not re.search(r"\bяам|харьяа|байгууллагууд", question, re.I):
        return _no_info("Асуултад нэрлэсэн байгууллагыг яамны харьяа байгууллагуудаас таньсангүй. Бүтэн нэрээр нь "
                        "асууна уу.")
    return _spending_of(connection, question, years, year, scope)


def _spending_of(connection: sqlite3.Connection, question: str, years: list[int], year: int | None,
                 scope: tuple[set[int] | None, str, str]) -> SqlResult:
    """One scope's answer: `scope` is what `_members` returns."""
    members, who, name = scope
    breakdown = is_org_budget_breakdown(question)
    default_year = year is None
    if year is None:  # the newest complete reporting year, or the newest partial year if none is complete
        if breakdown and members and name:
            latest = connection.execute(
                "SELECT year FROM budget_execution WHERE org_id = ? "
                "ORDER BY (report_month LIKE '%-12') DESC, year DESC LIMIT 1",
                (next(iter(members)),),
            ).fetchone()
            if latest is None:
                return _no_info(f"{name}: маягт 1590-ийн төсвийн задаргаа санд байхгүй.")
            year = latest[0]
        else:
            full = [y for (y,) in connection.execute(
                "SELECT DISTINCT year FROM budget_execution WHERE report_month LIKE '%-12' ORDER BY year")]
            year = max(full) if full else max(years)
    items = [item for item in spending_by_org(connection, year) if members is None or item.org_id in members]
    used = [item for item in items if item.groups]
    if not used:
        if breakdown and items:
            skipped = any(item.skipped_accounts for item in items)
            reason = ("Задаргааны мөрүүд нийт дүнтэйгээ таарахгүй эсвэл сөрөг дүнтэй тул тооцоолоогүй."
                      if skipped else "Зардлын задаргааны мөр алга.")
            return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {name or who}, {year} оны тайлан. {reason}",
                             _sources(items, len(items) > 1))
        return _no_info(f"{name or who}: {year} оны төсвийн гүйцэтгэлийн тайланд зардлын задаргаа алга.")
    if breakdown:
        result = _budget_breakdown(used[0], who)
        if default_year and name:
            return replace(result, summary=f"Он заагаагүй тул {used[0].report_month} тайланг ашиглав.\n\n"
                           + result.summary)
        return result
    kind = kind_named(question)
    if kind and not _WHAT_FOR.search(question):
        return _one_kind(used, items, year, who, kind)
    return _by_kind(used, items, year, who)


def _sum(items: list[OrgSpending], key: str, of: str = "groups") -> list[int]:
    total = [0, 0]
    for item in items:
        amounts = getattr(item, of).get(key)
        if amounts:
            total[0] += amounts[0]
            total[1] += amounts[1]
    return total


def _share(part: int, whole: int) -> str:
    return f"{Decimal(part) * 100 / Decimal(whole):.1f}%" if whole > 0 else ""


def _when(used: list[OrgSpending], year: int) -> str:
    return _period(year, max(item.report_month for item in used))


def _sources(used: list[OrgSpending], many: bool) -> tuple[str, ...]:
    ranked = sorted(used, key=lambda item: -item.executed)
    return tuple(([EXECUTION_SOURCE] if many else []) + [_execution_source(item) for item in ranked[:3]])


def _budget_breakdown(item: OrgSpending, who: str) -> SqlResult:
    amounts = item.groups
    ranked = sorted(amounts, key=lambda group: (-amounts[group][0], group))
    approved = sum(value[0] for value in amounts.values())
    executed = item.executed
    coverage = " (тооцоонд орсон мөрөөр)" if item.skipped_accounts else ""
    short = [f"{who}. Зардлын задаргаа (Шилэн данс, маягт 1590).",
             f"- Жилийн батлагдсан төсөв{coverage}: **{_readable(approved)}**",
             f"- Зарцуулсан ({_period(item.year, item.report_month)}){coverage}: **{_readable(executed)}**",
             "", "Батлагдсан дүнгээр хамгийн том ангиллууд:"]
    short += [f"- {group_name(group)}. Батлагдсан {_readable(amounts[group][0])}, "
              f"зарцуулсан {_readable(amounts[group][1])}." for group in ranked[:LISTED]]
    if len(ranked) > LISTED:
        short += ["", "Бүх ангиллыг «Дэлгэрэнгүй» хэсгээс харна уу."]
    details = [f"{who}, {item.report_month} тайлан. Эдийн засгийн ангиллаар батлагдсан ба зарцуулсан дүн.",
               f"- Нийт. Батлагдсан {_format_mnt(approved)}, зарцуулсан {_format_mnt(executed)}."]
    details += [f"- {group} {group_name(group)}. Батлагдсан {_format_mnt(amounts[group][0])}, "
                f"зарцуулсан {_format_mnt(amounts[group][1])}." for group in ranked]
    return SqlResult("\n".join(details), (_execution_source(item),), tuple(_caveats([item], [item])),
                     summary="\n".join(short))


def _by_kind(used: list[OrgSpending], items: list[OrgSpending], year: int, who: str) -> SqlResult:
    groups = sorted({group for item in used for group in item.groups}, key=lambda g: -_sum(used, g)[1])
    total = sum(_sum(used, group)[1] for group in groups)
    many = len(used) > 1
    count = f", {len(used)} байгууллага" if many else ""
    short = [f"{_when(used, year)} {who}{count} төсвөөсөө нийт **{_readable(total)}** зарцуулсан. Зардлын төрлөөр, "
             f"хамгийн их нь:"]
    short += [f"{i}. {group_name(group)}: {_readable(_sum(used, group)[1])} ({_share(_sum(used, group)[1], total)})"
              for i, group in enumerate(groups[:LISTED], 1)]
    lines = {key for item in used for key in item.lines}
    other = sorted((key for key in lines if key[0][:4] not in STAFF), key=lambda key: -_sum(used, key, "lines")[1])
    other = [key for key in other if _sum(used, key, "lines")[1] > 0][:LISTED]
    if other:
        short += ["", "Цалин, нийгмийн даатгалаас бусад зардлаас хамгийн их нь:"]
        short += [f"- {key[1]}: {_readable(_sum(used, key, 'lines')[1])}" for key in other]
    short += ["", "Энэ нь мөнгө юунд зарцуулагдсаныг эдийн засгийн ангиллаар харуулна, хэнд төлснийг биш. Хэнд "
              "төлснийг «… хэнд хамгийн их мөнгө төлсөн бэ?» гэж асууна уу. Барилга, хөрөнгө оруулалтын төсөл энэ "
              "тайланд ордоггүй, хөрөнгө оруулалтын хавсралтаар тусдаа санхүүждэг."]
    details = [f"{year} он, төсвийн гүйцэтгэл зардлын төрлөөр (Шилэн данс, маягт 1590), {who}{count}:"]
    details += [f"- {group} {group_name(group)}: батлагдсан {_format_million(_sum(used, group)[0])}, зарцуулсан "
                f"{_format_million(_sum(used, group)[1])}" for group in groups]
    if many:
        ranked = sorted(used, key=lambda item: -item.executed)
        details += ["", "Байгууллагаар, зарцуулсан нийт дүнгээр:"]
        details += [f"{i}. {item.name}: {_format_million(item.executed)}"
                    + ("" if item.report_month.endswith("-12") else f" ({item.report_month} хүртэл)")
                    for i, item in enumerate(ranked, 1)]
    rows = [ChartRow(group_name(group), (_sum(used, group)[1],), (_share(_sum(used, group)[1], total), group))
            for group in groups[:LISTED]]
    chart = make_chart(
        "bars", f"Хамгийн их зарцуулсан {len(rows)} төрөл · {who} · {year}", "Зардлын төрөл", ["Зарцуулсан"], rows,
        columns=("Нийт зарцуулсанд эзлэх хувь", "Ангиллын код"),
        subtitle=f"Шилэн дансны маягт 1590 · {_when(used, year)} · зардлын эдийн засгийн ангилал (4 оронтой код)",
        notes=("Энэ нь мөнгө юунд зарцуулагдсаныг харуулна, хэнд төлснийг биш.",
               "Барилга, хөрөнгө оруулалтын төсөл энэ тайланд ордоггүй."),
        source="Шилэн данс, маягт 1590")
    return SqlResult("\n".join(details), _sources(used, many), tuple(_caveats(used, items)), summary="\n".join(short),
                     chart=chart)


def _one_kind(used: list[OrgSpending], items: list[OrgSpending], year: int, who: str, kind) -> SqlResult:
    groups, line_words, label = kind

    def amounts(item: OrgSpending) -> list[int]:
        if groups:
            return _sum([item], groups[0])
        total = [0, 0]
        for (code, name), (approved, executed) in item.lines.items():
            if re.search(line_words, name, re.IGNORECASE):
                total[0] += approved
                total[1] += executed
        return total

    per_org = [(item, amounts(item)) for item in used]
    approved = sum(found[0] for _, found in per_org)
    spent = sum(found[1] for _, found in per_org)
    many = len(used) > 1
    count = f", {len(used)} байгууллага" if many else ""
    if not approved and not spent:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {year} оны төсвийн гүйцэтгэлийн тайланд {who} "
                         f"«{label}» гэсэн мөр алга.", _sources(used, many), tuple(_caveats(used, items)))
    whole = sum(item.executed for item in used)
    short = [f"{_when(used, year)} {who}{count} {label}д **{_readable(spent)}** зарцуулсан"
             + (f", нийт зарцуулсан мөнгөний {_share(spent, whole)}." if whole else ".")]
    if approved:
        short.append(f"Жилийн батлагдсан төсөв нь {_readable(approved)}, гүйцэтгэл {_share(spent, approved)}.")
    details = [f"{year} он, «{label}» (Шилэн данс, маягт 1590), {who}{count}: батлагдсан "
               f"{_format_million(approved)}, зарцуулсан {_format_million(spent)}."]
    if many:
        ranked = sorted((pair for pair in per_org if pair[1][1] > 0), key=lambda pair: -pair[1][1])
        short += ["", "Хамгийн их зарцуулсан:"]
        short += [f"{i}. {item.name}: {_readable(found[1])}" for i, (item, found) in enumerate(ranked[:LISTED], 1)]
        details += [f"{i}. {item.name}: батлагдсан {_format_million(found[0])}, зарцуулсан {_format_million(found[1])}"
                    for i, (item, found) in enumerate(ranked, 1)]
    short.append("")
    short.append("Төсвийн гүйцэтгэлийн тайлангийн (маягт 1590) эдийн засгийн ангиллын мөрөөр тооцов.")
    return SqlResult("\n".join(details), _sources(used, many), tuple(_caveats(used, items)), summary="\n".join(short))


def _caveats(used: list[OrgSpending], items: list[OrgSpending]) -> list[str]:
    caveats = ["Байгууллага бүрийн тухайн оны хамгийн сүүлийн тайлангийн (маягт 1590) задаргааны мөрүүдийг бүх дансаар "
               "нэмэв. Шилэн дансны төлбөрийн тайлантай (маягт 1116) нийлүүлэхгүй."]
    newest = max(item.report_month for item in used)
    older = [item for item in used if item.report_month < newest]
    if older:
        caveats.append("Хамгийн сүүлийн тайлан нь бусдынхаас эрт, цөөн сарын зардалтай: "
                       + ", ".join(f"{item.name} ({item.report_month})" for item in older) + ".")
    skipped = [item for item in items if item.skipped_accounts]
    if skipped:
        caveats.append("Задаргааны мөрүүд нь өөрийн нийт дүнтэйгээ таарахгүй эсвэл сөрөг дүнтэй данс тооцоонд ороогүй: "
                       + ", ".join(f"{item.name} ({item.skipped_accounts} данс)" for item in skipped) + ".")
    empty = [item for item in items if not item.groups and not item.skipped_accounts]
    if empty:
        caveats.append("Тайланд нь зардлын задаргаа алга: " + ", ".join(item.name for item in empty) + ".")
    return caveats
