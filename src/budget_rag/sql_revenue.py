"""Ministry funding sources and revenue by tax type from the national and local accounts."""

from __future__ import annotations

import sqlite3

from .sql_budget import MINISTER, PREDECESSORS, _ASKS_ORIGINAL, _predecessor_note, _predecessors, _version_note, year_in_force
from .sql_common import SHILENDANS_URL, SqlResult, _YEAR, _as_list, _format_million, _percent, _readable

# Who pays each tax, in plain words (fixed text, the owner reviews it): from the tax's own name or the NSO's
# own sub-lines (excise: alcohol, tobacco, beer, fuel, cars), never a guess. Keyed by the NSO code (TREE).
WHO_PAYS = {
    "14": "бараа, үйлчилгээний үнэд багтдаг — эцэст нь худалдан авагч төлдөг",
    "7": "аж ахуйн нэгжийн ашиг, иргэдийн цалин, орлогоос",
    "33": "уул уурхайн компаниуд олборлосон ашигт малтмалынхаа төлөө",
    "29": "импортын бараанаас",
    "18": "архи, тамхи, пиво, шатахуун, суудлын автомашинаас",
    "31": "төрийн байгууллагын үйлчилгээний хураамж",
}


ROUNDING = 100_000_000  # 1 million MNT in hundredths: the NSO tables are rounded to 0.1M


def _revenue_by_type(connection: sqlite3.Connection, year: int) -> tuple[list[str], list[str], str, str, str] | None:
    """Consolidated budget revenue by type, January..the latest month of `year` (NSO): (lines, caveats,
    source, one short line, that month "YYYY-MM"); None when absent.

    These are actual figures of the consolidated budget, so they are shown apart from the law's
    planned state budget and never added to it (CLAUDE.md rule 5).
    """
    from .national_revenue import BALANCED, TABLE_ID, TAX, TOTAL

    period = connection.execute("SELECT MAX(period) FROM national_revenue WHERE period LIKE ?",
                                (f"{year}-%",)).fetchone()[0]
    if period is None:
        return None
    items = {row["code"]: row for row in connection.execute(
        "SELECT code, item, parent_code, amount_100th_mnt, updated, source_url FROM national_revenue "
        "WHERE period = ?", (period,))}

    def amount(code: str) -> int:
        return int(items[code]["amount_100th_mnt"])

    def name(code: str) -> str:
        item = items[code]["item"]
        return item.capitalize() if item.isupper() else item

    def parts(code: str) -> list[str]:  # in the NSO's order
        return sorted((c for c in items if items[c]["parent_code"] == code), key=int)

    month = int(period[5:])
    lines = [f"Орлого төрлөөр — нэгдсэн төсвийн гүйцэтгэл, {year} оны 1–{month} сар, өссөн дүнгээр "
             f"(Сангийн яамны мэдээ, ҮСХ):"]
    caveats = [
        "Төрлөөрх орлого бол нэгдсэн төсвийн (улсын болон орон нутгийн төсөв, Нийгмийн даатгалын болон Эрүүл "
        "мэндийн даатгалын сан) гүйцэтгэл. Хуулийн 3, 4-р зүйл зөвхөн улсын төсвийн төлөвлөгөө тул хоёрыг нэмж, "
        "хооронд нь хувь бодож болохгүй. Хууль орлогыг татварын төрлөөр задалдаггүй.",
        f"Татварын төрлөөрх {year} оны төлөвлөгөө (батлагдсан / тодотгосон) одоогийн санд алга. Дээрх нь гүйцэтгэл.",
    ]
    if month != 12:
        caveats.append(f"{year} оны {month}-р сар хүртэлх гүйцэтгэл, жилийн эцсийн дүн биш.")
    if TOTAL in items:
        funds = [c for c in parts(TOTAL) if c != BALANCED]
        lines.append(f"- Нийт орлого ба тусламж: {_format_million(amount(TOTAL))}"
                     + (f". Үүнээс тэнцвэржүүлсэн орлогод ороогүй: "
                        + ", ".join(f"{name(c)} {_format_million(amount(c))}" for c in funds) if funds else ""))
    if BALANCED in items:
        lines.append(f"- Тэнцвэржүүлсэн орлого ба тусламж: {_format_million(amount(BALANCED))} — "
                     + ", ".join(f"{name(c).lower()} {_format_million(amount(c))} "
                                 f"({_percent(amount(c), amount(BALANCED))})" for c in parts(BALANCED)))
    short = ""
    if TAX in items:
        tax = amount(TAX)
        biggest = sorted(parts(TAX), key=lambda c: -amount(c))[:3]
        short = (f"Нэгдсэн төсвийн татварын орлого ({year} оны 1–{month} сар, гүйцэтгэл) {_readable(tax)}. Үүнд "
                 "нийгмийн даатгал, орон нутгийн татвар орсон. Хамгийн их нь: "
                 + ", ".join(f"{name(c).lower()} {_percent(amount(c), tax)}" for c in biggest) + ".")
        lines.append(f"Татварын орлого {_format_million(tax)} — төрлөөр, татварын орлогод эзлэх хувиар:")
        for i, code in enumerate(sorted(parts(TAX), key=lambda c: -amount(c)), 1):
            inner = ", ".join(f"{name(c)} {_format_million(amount(c))}" for c in parts(code))
            lines.append(f"{i}. {name(code)} — {_format_million(amount(code))} ({_percent(amount(code), tax)})"
                         + (f": {inner}" if inner else ""))
        if "11" in items:
            caveats.append("Нийгмийн даатгалын орлого (шимтгэл) энэ ангиллаар татварын орлогод багтдаг ч улсын "
                           "төсөвт биш, Нийгмийн даатгалын санд ордог.")
    for code in sorted(items, key=int):  # parts that do not add up are shown as published, and named
        kids = parts(code)
        gap = amount(code) - sum(amount(c) for c in kids) if kids else 0
        if abs(gap) > 100_000_000:  # 1.0 million MNT in hundredths: more than the table's rounding
            where = "төрлөөр нэрлэгдээгүй" if code == TAX else "хэсгүүдэд нь задлаагүй"
            if gap > 0:
                caveats.append(f"ҮСХ-ны хүснэгтэд {name(code).lower()} ({_format_million(amount(code))}) нэрлэсэн "
                               f"хэсгүүдийнхээ нийлбэрээс {_format_million(gap)}өөр их — энэ хэсэг {where}.")
            else:
                caveats.append(f"ҮСХ-ны хүснэгтэд {name(code).lower()} ({_format_million(amount(code))}) нэрлэсэн "
                               f"хэсгүүдийнхээ нийлбэрээс {_format_million(-gap)}өөр бага. Хүснэгтэд тайлбаргүй.")
    any_row = next(iter(items.values()))
    source = (f"[ҮСХ {TABLE_ID} — Монгол Улсын нэгдсэн төсвийн орлого, нэр төрлийн ангиллаар, сараар, өссөн "
              f"дүнгээр (Сангийн яамны мэдээ), {period}, ҮСХ шинэчилсэн {any_row['updated']}]({any_row['source_url']})")
    return lines, caveats, source, short, period


def _state_tax_estimate(connection: sqlite3.Connection, year: int) -> dict | None:
    """The tax revenue that reached the state budget in `year`, by type — approximate: the consolidated
    budget's taxes (NSO 002V1, whole year) minus the local budgets' taxes (NSO 004V1) and the social
    insurance contributions (their own fund). The NSO does not publish this split; it is computed from two
    published tables, so answers call it "тооцоолсон, ойролцоо". None when a table lacks the whole year or a
    check fails (a local part larger than the whole), so a wrong split never reaches an answer."""
    from .national_revenue import LOCAL_TAX, SOCIAL_INSURANCE, STATE_TAX_LINES, TAX

    consolidated = {row["code"]: row for row in connection.execute(
        "SELECT code, item, amount_100th_mnt, updated, source_url FROM national_revenue WHERE period = ?",
        (f"{year}-12",))}
    local = {row["code"]: row for row in connection.execute(
        "SELECT code, item, amount_100th_mnt, updated, source_url FROM local_revenue WHERE year = ?", (year,))}
    if TAX not in consolidated or LOCAL_TAX not in local:
        return None
    whole_tax = int(consolidated[TAX]["amount_100th_mnt"])
    social = int(consolidated[SOCIAL_INSURANCE]["amount_100th_mnt"]) if SOCIAL_INSURANCE in consolidated else 0
    local_tax = int(local[LOCAL_TAX]["amount_100th_mnt"])
    state = whole_tax - social - local_tax
    lines = []
    for code, local_code in STATE_TAX_LINES.items():
        if code not in consolidated:
            continue
        whole = int(consolidated[code]["amount_100th_mnt"])
        part = int(local[local_code]["amount_100th_mnt"]) if local_code in local else 0
        if 0 < part - whole <= ROUNDING:  # wholly local; the two tables round differently (2024 land fee: 0.1M)
            part = whole
        if part < 0 or part > whole:
            return None
        lines.append({"code": code, "name": consolidated[code]["item"], "whole": whole, "local": part,
                      "state": whole - part})
    named = sum(line["state"] for line in lines)
    if state <= 0 or named > state:
        return None
    lines.sort(key=lambda line: -line["state"])
    return {"year": year, "state": state, "lines": lines, "other": state - named, "whole_tax": whole_tax,
            "social": social, "local_tax": local_tax,
            "sources": (f"[ҮСХ DT_NSO_0800_002V1 — нэгдсэн төсвийн орлого төрлөөр, {year}-12 (өссөн дүн), ҮСХ "
                        f"шинэчилсэн {consolidated[TAX]['updated']}]({consolidated[TAX]['source_url']})",
                        f"[ҮСХ DT_NSO_0800_004V1 — орон нутгийн төсвийн орлого төрлөөр, {year} он, ҮСХ шинэчилсэн "
                        f"{local[LOCAL_TAX]['updated']}]({local[LOCAL_TAX]['source_url']})")}


def _state_tax_text(estimate: dict, asked_year: int) -> tuple[str, list[str], list[str]]:
    """(short line, full lines, caveats) for a state tax estimate."""
    year, state = estimate["year"], estimate["state"]
    later = f"{asked_year} оных жилээр гараагүй" if year != asked_year else ""
    shown = [line for line in estimate["lines"] if line["state"] > 0]
    short = (f"Улсын төсөвт орсон татвар төрлөөр ({year} оны гүйцэтгэл, тооцоолсон, ойролцоо): "
             + ", ".join(f"{line['name'].lower()} {_percent(line['state'], state)}" for line in shown[:5]) + "."
             + (f" {later}." if later else ""))
    full = [f"Улсын төсөвт орсон татварын орлого, төрлөөр ({year} оны гүйцэтгэл{', ' + later if later else ''}): "
            f"нэгдсэн төсвийн татварын орлогоос ({_format_million(estimate['whole_tax'])}) орон "
            f"нутгийн төсвийн татвар ({_format_million(estimate['local_tax'])}), "
            f"нийгмийн даатгалын шимтгэлийг ({_format_million(estimate['social'])}) хассан үлдэгдэл "
            f"{_format_million(state)}:"]
    for i, line in enumerate(shown, 1):
        who = WHO_PAYS.get(line["code"])
        full.append(f"{i}. {line['name']} — {_format_million(line['state'])} ({_percent(line['state'], state)})"
                    + (f": {who}" if who else ""))
    if estimate["other"]:
        full.append(f"{len(shown) + 1}. Бусад татвар, хураамж — {_format_million(estimate['other'])} "
                    f"({_percent(estimate['other'], state)})")
    local_parts = [f"{line['name'].lower()} {_percent(line['local'], line['whole'])}" for line in estimate["lines"]
                   if line["local"]]
    caveats = [
        "Татварын төрлөөрх хувийг ҮСХ-ны хоёр хүснэгтээс тооцоолов: нэгдсэн төсвийн татварын орлогоос орон нутгийн "
        "төсвийн татвар ба нийгмийн даатгалын шимтгэлийг (Нийгмийн даатгалын санд ордог) хассан. ҮСХ үүнийг шууд "
        "нийтэлдэггүй тул ойролцоо. Хуулийн 3, 4-р зүйлийн төлөвлөгөөтэй нэмж, хооронд нь хувь бодоогүй.",
    ]
    if local_parts:
        caveats.append(f"{year} онд орон нутгийн төсөвт очсон хэсэг: " + ", ".join(local_parts) + " — эдгээр нь яамдыг "
                       "санхүүжүүлдэггүй тул дээрх хувьд ороогүй.")
    return short, full, caveats


def _portfolio_financing(connection: sqlite3.Connection, year: int) -> tuple[int, int, int, str] | None:
    """Form 1590, the newest report of `year`: (financing from the state budget, all revenue, organizations,
    latest month) over the portfolio accounts that have both lines. The first line of a name counts once
    per account (some layouts repeat lines); None when nothing adds up."""
    wanted = {"ТӨСВӨӨС САНХҮҮЖИХ": "financing", "НИЙТ ОРЛОГО БА ТУСЛАМЖИЙН ДҮН": "total"}
    found: dict[tuple, dict[str, int]] = {}
    months: dict[tuple, str] = {}
    for org, account, name, amount, month in connection.execute(
            "SELECT org_id, account, econ_name, executed_100th_mnt, report_month FROM budget_execution "
            "WHERE year = ? ORDER BY org_id, account, line_no", (year,)):
        kind = wanted.get((name or "").strip().upper().replace("Ї", "Ү"))
        if kind:
            found.setdefault((org, account), {}).setdefault(kind, int(amount or 0))
            months[(org, account)] = month
    pairs = {key: value for key, value in found.items() if len(value) == 2 and 0 <= value["financing"] <= value["total"]}
    total = sum(value["total"] for value in pairs.values())
    if not total:
        return None
    financing = sum(value["financing"] for value in pairs.values())
    return financing, total, len({org for org, _ in pairs}), max(months[key] for key in pairs)


def _revenue_sources_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Where the budget's money comes from (owner, 2026-12-11: tell citizens from whose pocket the ministry's
    budget comes — briefly, without an LLM): the ministry's budget and its own revenue (law 6.1, 3), the state
    budget's revenue and the part not covered by it (4, 7), who collects the revenue (3), which taxes (NSO,
    actual, the state budget's part computed), how the spending is divided (6.1). Every figure keeps its source,
    status and scope; plan and actual stand side by side, never added or multiplied (rule 5)."""
    from .budget_law import AMENDED, LAWS_DIR, ORIGINAL
    from .routing import mentions_ministry

    years = [int(row[0]) for row in connection.execute("SELECT DISTINCT fiscal_year FROM national_budget ORDER BY 1")]
    year_match = _YEAR.search(question)
    year = int(year_match.group(1)) if year_match else (year_in_force(years) or 0)
    if year not in years:
        known = f" Санд {', '.join(map(str, years))} оных бий." if years else ""
        return SqlResult(f"{year} оны улсын төсвийн хуулийн мэдээлэл одоогийн санд алга.{known}" if year_match
                         else "Энэ талаарх мэдээлэл одоогийн санд алга.", (str(LAWS_DIR),))
    versions = {row["status"]: row["as_of"] for row in connection.execute(
        "SELECT DISTINCT status, as_of FROM national_budget WHERE fiscal_year = ?", (year,))}
    wants_original = bool(_ASKS_ORIGINAL.search(question))
    status = ORIGINAL if AMENDED not in versions or (wants_original and ORIGINAL in versions) else AMENDED
    note = _version_note(year, ORIGINAL if wants_original else status, status)

    def rows(article: str, level: int = 0) -> list[sqlite3.Row]:
        return connection.execute(
            "SELECT row_no, governor, item, level, amount_100th_mnt, source_url FROM national_budget WHERE fiscal_year = ? "
            "AND status = ? AND article = ? AND level <= ? ORDER BY row_no, rowid", (year, status, article, level)).fetchall()

    expenditure, revenue = int(rows("7")[0]["amount_100th_mnt"]), int(rows("4")[0]["amount_100th_mnt"])
    url = rows("7")[0]["source_url"]
    spending = sorted(rows("6.1"), key=lambda row: -int(row["amount_100th_mnt"]))
    collected = rows("3", level=1)
    own = {row["governor"]: int(row["amount_100th_mnt"]) for row in collected if row["level"] == 0}
    caveats: list[str] = []
    sources = [f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({versions[status]}), 3, 4, 6.1, 7-р зүйл]({url})"]

    # 1. the ministry's budget: its own revenue, the rest from the common pool
    ministry_short: list[str] = []
    ministry_full: list[str] = []
    ministry = next((row for row in spending if row["governor"] == MINISTER), None)
    if ministry:
        budget = int(ministry["amount_100th_mnt"])
        own_amount = own.get(MINISTER, 0)
        if own_amount:
            share = _percent(own_amount, budget)
            ministry_short.append(
                f"Яамны багцын төсөв **{_readable(budget)}** (6.1-р зүйл). Харьяа байгууллагууд нь өөрийн орлогоор "
                f"{_readable(own_amount)} ({'0.01%-иас бага' if share == '0.00%' else share}) төвлөрүүлнэ (3-р "
                f"зүйл). Бусад **{_percent(budget - own_amount, budget)}** нь улсын төсвийн нийтлэг сангаас.")
        else:
            ministry_short.append(f"Яамны багцын төсөв **{_readable(budget)}** (6.1-р зүйл) бүхэлдээ улсын төсвийн нийтлэг "
                                  "сангаас: хуулийн 3-р зүйлд яамны багц орлого төвлөрүүлэгчээр нэрлэгдээгүй.")
        ministry_full.append(f"{MINISTER}ын багц: {_format_million(budget)} (6.1-р зүйл). Өөрийн орлого (3-р зүйл): "
                             f"{_format_million(own_amount)}.")
    elif year in PREDECESSORS:
        _, before_rows, _ = _predecessors(connection, year, asked=status)
        if before_rows:
            ministry_short.append(_as_list(
                f"{year} онд яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан, хоёулаа улсын "
                "төсвөөс санхүүждэг:",
                [f"{row['governor']}: {_readable(row['amount_100th_mnt'])}" for row in before_rows]))
            ministry_full.append(_as_list(f"{_predecessor_note(year)} Тус тусын төсөв (6.1-р зүйл):", [
                f"{row['governor']}: {_format_million(row['amount_100th_mnt'])} (3-р зүйлийн өөрийн орлого "
                f"{_format_million(own.get(row['governor'], 0))})" for row in before_rows]))
    actual = _portfolio_financing(connection, year)
    if actual:
        financing, total, orgs, month = actual
        ministry_full.append(f"Бодит гүйцэтгэлээр (Шилэн данс, маягт 1590, яамны багцын {orgs} байгууллага, {month} хүртэл): "
                             f"орлогын {_percent(financing, total)} нь \"Төсвөөс санхүүжих\" ({_format_million(financing)} / "
                             f"{_format_million(total)}).")
        if ministry_short:  # after a list this starts a paragraph of its own
            ministry_short[-1] += ("\n" if ministry_short[-1].endswith("\n") else " ") + (
                f"Бодит гүйцэтгэлд (маягт 1590) орлогын {_percent(financing, total)} нь төсвөөс санхүүжилт.")
        sources.append(f"[Шилэн данс, маягт 1590 (төсвийн гүйцэтгэл), {year}]({SHILENDANS_URL})")
        caveats.append("Маягт 1590-ийн дүн нь яамны багцын, уг маягтыг нийтэлсэн байгууллагуудын гүйцэтгэл. Энэ нь "
                       "хуулийн багцын нийт төсвөөс бага (хөрөнгө оруулалт г.м. бусад сувгаар санхүүждэг).")

    # 2. the state budget: revenue and the part it does not cover
    gap = expenditure - revenue
    national_short = [f"Улсын төсвийн зарлага **{_readable(expenditure)}**: {_percent(revenue, expenditure)} нь тэнцвэржүүлсэн "
                      f"орлогоор ({_readable(revenue)}, 4-р зүйл)"
                      + (f", {_percent(gap, expenditure)} ({_readable(gap)}) нь орлогоос давсан зарлага буюу алдагдал "
                         "(4 ба 7-р зүйлийн зөрүү)." if gap > 0 else ". Орлого зарлагаас их.")]
    national_full = [f"Улсын төсвийн зарлага (7-р зүйл): {_format_million(expenditure)}. Тэнцвэржүүлсэн орлого (4-р зүйл): "
                     f"{_format_million(revenue)}." + (f" Зөрүү {_format_million(gap)}." if gap else "")]

    # 3. who collects the revenue (article 3): agencies across all budget governors
    agencies: dict[str, int] = {}
    for total_row in (row for row in collected if row["level"] == 0):
        parts = [row for row in collected if row["row_no"] == total_row["row_no"] and row["level"] == 1]
        for part in parts or [total_row]:
            name = part["item"] or part["governor"]
            agencies[name] = agencies.get(name, 0) + int(part["amount_100th_mnt"])
    collected_total = sum(own.values())
    if agencies:
        ranked = sorted(agencies.items(), key=lambda pair: -pair[1])
        national_short.append(_as_list("Орлогыг хамгийн их төвлөрүүлдэг (3-р зүйл, төлөвлөгөө):", [
            f"{name}: {_percent(amount, collected_total)}" for name, amount in ranked[:3]]))
        national_full.append(f"Орлого төвлөрүүлэгч байгууллагаар (3-р зүйл, нийт {_format_million(collected_total)}):")
        national_full += [f"{i}. {name} — {_format_million(amount)} ({_percent(amount, collected_total)})"
                          for i, (name, amount) in enumerate(ranked, 1)]
        if collected_total != revenue:
            caveats.append(f"3-р зүйлийн нийлбэр ({_format_million(collected_total)}) 4-р зүйлийн тэнцвэржүүлсэн орлогоос "
                           f"{_format_million(abs(collected_total - revenue))}өөр {'их' if collected_total > revenue else 'бага'}. "
                           "Хуульд энэ зөрүүг тайлбарлаагүй.")
        caveats.append("\"Харьяа төсөвт байгууллагын өөрийн орлого\" нь бүх яамдын харьяа байгууллагынхыг нийлүүлсэн дүн.")

    # 4. which taxes: the state budget's part, computed from two NSO tables (latest whole year up to `year`)
    tax_years = [int(row[0]) for row in connection.execute(
        "SELECT DISTINCT year FROM local_revenue WHERE year <= ? ORDER BY 1 DESC", (year,))]
    estimate = next((found for found in (_state_tax_estimate(connection, y) for y in tax_years) if found), None)
    if estimate:
        short, full, more = _state_tax_text(estimate, year)
        national_short.append(short)
        national_full += full
        caveats += more
        sources += estimate["sources"]
    else:
        caveats.append(f"Улсын төсөвт орсон татварын төрлөөрх задаргаа {year} оны хувьд одоогийн санд алга "
                       "(ҮСХ-ны орон нутгийн төсвийн хүснэгт хэрэгтэй).")

    # 5. how the spending is divided (article 6.1)
    top = [f"{row['governor']}{' (яамны багц)' if row is ministry else ''}: "
           f"{_percent(row['amount_100th_mnt'], expenditure)}" for row in spending[:3]]
    if ministry and ministry not in spending[:3]:
        top.append(f"Яамны багц ({spending.index(ministry) + 1}-р байр): "
                   f"{_percent(ministry['amount_100th_mnt'], expenditure)}")
    national_short.append(_as_list("Зарлагын хуваарилалт (6.1-р зүйл), хамгийн их:", top))
    caveats[:0] = [
        "Улсын төсөв бол нэг нийтлэг сан: аль нэг татвар аль нэг яамыг санхүүжүүлдэггүй. Иймээс \"яамны төсвийн X нь "
        "НӨАТ-аас\" гэж хэлэх боломжгүй. Дээрх хувь бол улсын төсвийн орлогын ерөнхий бүтэц.",
        "Хуулийн дүн (3, 4, 6.1, 7-р зүйл) нь улсын төсвийн төлөвлөгөө. Татварын төрлөөрх хувь болон маягт 1590 нь "
        "гүйцэтгэл. Тэдгээрийг хооронд нь нэмж, үржүүлээгүй, зэрэгцүүлж харуулав.",
    ]
    head = f"Монгол Улсын {year} оны төсвийн тухай хууль ({status}, {versions[status]}):"
    if mentions_ministry(question):
        short_lines = [*note, head, *ministry_short, *national_short]
        full_lines = [*note, head, *ministry_full, "Улсын төсөв:", *national_full]
    else:
        short_lines = [*note, head, *national_short, *ministry_short]
        full_lines = [*note, head, *national_full, "Яамны багц:", *ministry_full]
    return SqlResult("\n".join(full_lines).strip(), tuple(sources), tuple(caveats),
                     summary="\n".join(short_lines).strip())
