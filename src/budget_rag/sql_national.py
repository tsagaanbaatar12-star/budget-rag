"""State budget totals, revenue collectors and spending by budget governor."""

from __future__ import annotations

import re
import sqlite3

from .sql_budget import MINISTER, PREDECESSORS, _ASKS_ORIGINAL, _predecessor_note, _predecessors, _version_note, year_in_force
from .sql_common import SqlResult, _HIGHEST, _LOWEST, _YEAR, _as_list, _format_million, _percent, _readable
from .sql_revenue import _revenue_by_type, _state_tax_estimate, _state_tax_text
from .verification import RowClaim

# "НӨАТ-аас хэд орсон" names a tax without the word "татвар"
_REVENUE_QUESTION = re.compile(r"орлог|бүрдүүл|татвар|төвлөрүүл|НӨАТ|ААНОАТ|ХХОАТ|роялти|нөөц\s+ашигласны",
                               re.IGNORECASE)
_SPENDING_QUESTION = re.compile(r"хувь|эзл|хуваари|хувиар|салбар|юунд|хаашаа|яам|сайд|хамгийн|эрэмб|\bаль\b|зарцуул|соёл|спорт|аялал|залуучу",
                                re.IGNORECASE)
_LIST_QUESTION = re.compile(r"хамгийн|эрэмб|бүх|жагсаа|бусад|харьцуул", re.IGNORECASE)


def _ministry_revenue_lines(collected: list[sqlite3.Row], before: list[sqlite3.Row], other: str | None,
                            other_date: str) -> list[str]:
    """The ministry's row of article 3 (what it collects), with the biggest collector as context."""
    def total_and_parts(rows: list[sqlite3.Row]) -> tuple[sqlite3.Row | None, list[str]]:
        total = next((row for row in rows if row["governor"] == MINISTER and row["level"] == 0), None)
        parts = [f"{row['item']} {_format_million(row['amount_100th_mnt'])}" for row in rows
                 if total and row["row_no"] == total["row_no"] and row["level"] > 0]
        return total, parts

    total, parts = total_and_parts(collected)
    if total is None:
        return [f"{MINISTER} хуулийн 3-р зүйлд орлого төвлөрүүлэгчээр нэрлэгдээгүй."]
    whole = sum(int(row["amount_100th_mnt"]) for row in collected if row["level"] == 0)
    share = _percent(total["amount_100th_mnt"], whole)
    share = "0.01%-иас бага" if share == "0.00%" else share
    line = (f"{MINISTER}ын төвлөрүүлэх орлого (3-р зүйл): {_format_million(total['amount_100th_mnt'])}"
            + (f" — {', '.join(parts)}" if parts else "")
            + f" (3-р зүйлийн нийт орлогын {share})")
    earlier, _ = total_and_parts(before)
    if earlier:
        line += f", {other} ({other_date}): {_format_million(earlier['amount_100th_mnt'])}"
    top = max((row for row in collected if row["level"] == 0), key=lambda row: int(row["amount_100th_mnt"]))
    agencies = [row["item"] for row in collected if row["row_no"] == top["row_no"] and row["level"] == 1]
    return [
        line + ".",
        f"Харьцуулбал: улсын төсвийн орлогын {_percent(top['amount_100th_mnt'], whole)}-ийг {top['governor']} "
        f"({', '.join(agencies[:2])} г.м.) төвлөрүүлдэг. Яамны багц хуулиар зөвхөн дээрх орлогыг төвлөрүүлнэ.",
        "Улсын орлогыг бүх төвлөрүүлэгчээр нь, татварын төрлөөр харах бол яамыг дурдалгүй асууна уу "
        "(жишээ: \"Улсын төсвийн орлогыг хэн бүрдүүлдэг вэ?\").",
    ]


def _spending_ranking(spending: list[sqlite3.Row], parts: list[sqlite3.Row], expenditure: int, question: str,
                      whose: str) -> list[str]:
    """The short answer's first lines: the 5 governors with the most (or least) money in article 6.1."""
    lowest = bool(_LOWEST.search(question)) and not _HIGHEST.search(question)
    listed = (list(reversed(spending)) if lowest else spending)[:5]
    lines = [f"{whose} хамгийн {'бага' if lowest else 'их'} мөнгө хуваарилсан нь:"]
    lines += [f"{i}. {row['governor']}: **{_readable(row['amount_100th_mnt'])}** "
              f"({_percent(row['amount_100th_mnt'], expenditure)})" for i, row in enumerate(listed, 1)]
    lines += ["", "ℹ Хууль мөнгийг салбараар биш, салбарыг хариуцсан сайд, дарга нарт хуваарилдаг. Энэ нь төлөвлөсөн "
                  "дүн, бодитоор зарцуулсан дүн биш."]
    interest = next((row for row in parts if "хүүгийн төлбөр" in row["item"]
                     and row["governor"] in {shown["governor"] for shown in listed}), None)
    if interest:
        lines.append(f"{interest['governor']}ын дүнд зээлийн хүүгийн төлбөр "
                     f"{_readable(interest['amount_100th_mnt'])} орсон.")
    return lines


def _national_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Mongolia's state budget from the budget law: totals, every ТЕЗ's spending, who collects revenue.

    The law in force (amended) by default, the first-enacted law when the question says "анх";
    the other version's figure is shown next to each total (CLAUDE.md rule 5). A question that names
    the ministry gets the ministry's figures first and the national ones only as context.
    """
    from .budget_law import AMENDED, ORIGINAL, LAWS_DIR
    from .routing import mentions_ministry

    ministry_focus = mentions_ministry(question)

    years = [row[0] for row in connection.execute("SELECT DISTINCT fiscal_year FROM national_budget ORDER BY 1")]
    revenue_years = [int(row[0]) for row in connection.execute(
        "SELECT DISTINCT substr(period, 1, 4) FROM national_revenue ORDER BY 1")]
    year_match = _YEAR.search(question)
    year = int(year_match.group(1)) if year_match else (year_in_force(years) or (revenue_years or [0])[-1])
    if year not in years:
        missing = (f"{year} оны улсын төсвийн хуулийн мэдээлэл одоогийн санд алга. Санд "
                   f"{', '.join(map(str, years))} оных бий." if years and year_match else
                   "Улсын төсвийн хуулийн мэдээлэл одоогийн санд алга.")
        by_type = _revenue_by_type(connection, year) if _REVENUE_QUESTION.search(question) else None
        if by_type is None:
            return SqlResult(missing, (str(LAWS_DIR),))
        more, caveats, source, short, _ = by_type
        return SqlResult("\n".join([missing, *more]), (source,), tuple(caveats),
                         summary="\n".join(line for line in (missing, short) if line))
    versions = {row["status"]: row["as_of"] for row in connection.execute(
        "SELECT DISTINCT status, as_of FROM national_budget WHERE fiscal_year = ?", (year,))}
    wants_original = bool(_ASKS_ORIGINAL.search(question))
    status = ORIGINAL if AMENDED not in versions or (wants_original and ORIGINAL in versions) else AMENDED
    note = _version_note(year, ORIGINAL if wants_original else status, status)
    other = next((s for s in versions if s != status), None)

    def rows(article: str, version: str = status, level: int = 0) -> list[sqlite3.Row]:
        return connection.execute(
            "SELECT rowid AS source_id, row_no, governor, item, level, amount_100th_mnt, source_url FROM national_budget "
            "WHERE fiscal_year = ? AND status = ? AND article = ? AND level <= ? ORDER BY row_no, rowid",
            (year, version, article, level)).fetchall()

    def single(article: str, version: str = status) -> int:
        return int(rows(article, version)[0]["amount_100th_mnt"])

    def in_other(article: str) -> str:
        return f" ({other}, {versions[other]}: {_format_million(single(article, other))})" if other else ""

    expenditure, revenue = single("7"), single("4")
    law = f"Монгол Улсын {year} оны төсвийн тухай хууль"
    national_totals = [
        f"- Төсвийн зарлага (7-р зүйл): {_format_million(expenditure)}{in_other('7')}",
        f"- Төсвийн тэнцвэржүүлсэн орлого (4-р зүйл): {_format_million(revenue)}{in_other('4')}",
        f"- Хөрөнгө оруулалт (8-р зүйл): {_format_million(single('8'))}{in_other('8')}",
        f"- Тэнцвэржүүлсэн орлого зарлагаас {_format_million(expenditure - revenue)}өөр бага (4 ба 7-р зүйлийн зөрүү)."
        if expenditure > revenue else
        f"- Тэнцвэржүүлсэн орлого зарлагаас {_format_million(revenue - expenditure)}өөр их (4 ба 7-р зүйлийн зөрүү).",
    ]
    spending = sorted(rows("6.1"), key=lambda row: -int(row["amount_100th_mnt"]))
    ministry = next((row for row in spending if row["governor"] == MINISTER), None)
    ministry_lines: list[str] = []
    listed = sum(int(row["amount_100th_mnt"]) for row in spending)
    principal = sum(int(row["amount_100th_mnt"]) for row in rows("5"))
    lending = sum(int(row["amount_100th_mnt"]) for row in rows("6.2"))
    short_ministry: list[str] = []
    if ministry:
        rank = spending.index(ministry) + 1
        short_ministry.append(f"Яамны багц: **{_readable(ministry['amount_100th_mnt'])}** — улсын төсвийн зарлагын "
                              f"{_percent(ministry['amount_100th_mnt'], expenditure)} ({len(spending)} төсвийн ерөнхийлөн "
                              f"захирагчаас {rank}-р байр).")
        line = (f"{MINISTER}ын багц: {_format_million(ministry['amount_100th_mnt'])} — 7-р зүйлийн нийт "
                f"зарлагын {_percent(ministry['amount_100th_mnt'], expenditure)} ({len(spending)} ТЕЗ-ийн дунд {rank}-р байр)")
        before = next((r for r in rows("6.1", other) if r["governor"] == MINISTER), None) if other else None
        if before:
            line += (f", {other} ({versions[other]}): {_format_million(before['amount_100th_mnt'])} — "
                     f"{_percent(before['amount_100th_mnt'], single('7', other))}")
        ministry_lines.append(line + ".")
    elif year in PREDECESSORS:
        _, before_rows, _ = _predecessors(connection, year, asked=status)
        if before_rows:
            ministry_lines.append(_as_list(f"{_predecessor_note(year)} Тус тусын төсөв (6.1-р зүйл):", [
                f"{row['governor']}: {_format_million(row['amount_100th_mnt'])} "
                f"({_percent(row['amount_100th_mnt'], expenditure)})" for row in before_rows]))
            short_ministry.append(_as_list(
                f"{year} онд яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан:",
                [f"{row['governor']}: {_readable(row['amount_100th_mnt'])}" for row in before_rows]))
    cited = {"4", "7", "8", "6.1"}
    cited_other = {"4", "7", "8", "6.1"}
    ranking: list[str] = []  # "ямар салбарт хамгийн их": the list itself is the answer, so it comes first
    lines: list[str] = []  # the lists below the totals
    short_lists: list[str] = []  # their first rows, for the short answer
    revenue_source, state_sources = "", ()
    caveats = [
        "Хуулийн дүн бол улсын төсөв. Орон нутгийн төсөв, Нийгмийн даатгалын сан, Эрүүл мэндийн даатгалын сангийн төсвийг "
        "тусад нь баталдаг тул нэгдсэн төсөв биш. Яамны багцад харьяа байгууллагууд нь орно.",
    ]

    if _REVENUE_QUESTION.search(question) and ministry_focus:
        ministry_lines[:0] = _ministry_revenue_lines(rows("3", level=2), rows("3", other, level=2) if other else [],
                                                     other, versions.get(other, ""))
        short_ministry[:0] = ministry_lines[:2]
        cited.add("3")
        cited_other.add("3")
    elif _REVENUE_QUESTION.search(question):
        collected = rows("3", level=2)  # each ТЕЗ total, then its parts in the law's order
        totals = sorted((row for row in collected if row["level"] == 0), key=lambda row: -int(row["amount_100th_mnt"]))
        collected_total = sum(int(row["amount_100th_mnt"]) for row in totals)
        lines.append(f"Орлого төвлөрүүлэх төсвийн ерөнхийлөн захирагч ба байгууллага (3-р зүйл, нийт "
                     f"{_format_million(collected_total)}):")
        for i, total in enumerate(totals, 1):
            parts: list[str] = []
            for row in collected:
                if row["row_no"] != total["row_no"] or row["level"] == 0:
                    continue
                amount = f"{row['item']} {_format_million(row['amount_100th_mnt'])}"
                if row["level"] == 2 and parts:  # "үүнээс ..." belongs to the part before it
                    parts[-1] += f" ({amount})"
                else:
                    parts.append(amount)
            lines.append(f"{i}. {total['governor']} — {_format_million(total['amount_100th_mnt'])} "
                         f"({_percent(total['amount_100th_mnt'], collected_total)})"
                         + (f": {', '.join(parts)}" if parts else ""))
        cited.add("3")
        short_lists.append("Орлогыг хамгийн их төвлөрүүлдэг (3-р зүйл): " + ", ".join(
            f"{total['governor']} {_percent(total['amount_100th_mnt'], collected_total)}" for total in totals[:3]) + ".")
        if collected_total != revenue:
            caveats.append(f"3-р зүйлийн нийлбэр ({_format_million(collected_total)}) 4-р зүйлийн тэнцвэржүүлсэн "
                           f"орлогоос {_format_million(abs(collected_total - revenue))}өөр "
                           f"{'их' if collected_total > revenue else 'бага'}. Хуульд энэ зөрүүг тайлбарлаагүй.")
        by_type = _revenue_by_type(connection, year)
        estimate = next((found for found in (_state_tax_estimate(connection, y) for y in range(year, year - 3, -1))
                         if found), None)
        if estimate:  # the state budget's own taxes first; the consolidated table stays in the details
            state_short, state_lines, state_caveats = _state_tax_text(estimate, year)
            state_sources = estimate["sources"]
            short_lists.append(state_short)
            lines.extend(state_lines)
            caveats.extend(state_caveats)
        if by_type:
            more, more_caveats, revenue_source, short, period = by_type
            if estimate and period == f"{estimate['year']}-12":
                state_sources = state_sources[1:]  # the same NSO table and month is cited once
            lines.extend(more)
            if short and not estimate:
                short_lists.append(short)
            caveats.extend(more_caveats)
        else:
            caveats.append(f"Орлогын татварын төрлөөрх задаргаа (НӨАТ, ААНОАТ, ХХОАТ, роялти г.м.) {year} оны хувьд "
                           "одоогийн санд алга. Хууль зөвхөн аль байгууллага төвлөрүүлэхийг заадаг.")
    elif _SPENDING_QUESTION.search(question) and (not ministry_focus or _LIST_QUESTION.search(question)):
        lines.append("Төсвийн ерөнхийлөн захирагчаар (6.1-р зүйл), 7-р зүйлийн нийт зарлагад эзлэх хувиар:")
        lines.extend(
            f"{i}. {row['governor']} — {_format_million(row['amount_100th_mnt'])} "
            f"({_percent(row['amount_100th_mnt'], expenditure)})" + (" ← яамны багц" if row is ministry else "")
            for i, row in enumerate(spending, 1)
        )
        if ministry_focus:
            short_lists.append("Хамгийн их зарлагатай (6.1-р зүйл): " + ", ".join(
                f"{row['governor']} {_readable(row['amount_100th_mnt'])}" for row in spending[:3]) + ".")
        else:
            ranking = _spending_ranking(spending, rows("6.1", level=2), expenditure, question,
                                        f"{year} оны улсын төсвөөс ({status}, {versions[status]})")
        caveats.append(f"ТЕЗ-үүдийн дүнд өрийн үндсэн төлбөр (5-р зүйл, {_format_million(principal)}) орсон, эргэн "
                       f"төлөгдөх санхүүжилт (6.2, {_format_million(lending)}) ороогүй тул хувиудын нийлбэр "
                       f"{_percent(listed, expenditure)} байна.")
        cited |= {"5", "6.2"}
    # Every share is taken of article 7, so a gap between article 7 and its parts is named in any answer.
    gap = listed + lending - principal - expenditure
    if abs(gap) > 100_000_000:  # 1.0 million MNT in hundredths: more than the law's rounding
        caveats.append(f"Энэ хувилбарт ({status}, {versions[status]}) 6.1 + 6.2 − 5-р зүйлийн нийлбэр 7-р зүйлийн "
                       f"дүнгээс {_format_million(abs(gap))}өөр зөрж байна. Мөр бүр өөрийн хэсгүүдтэйгээ таарч байгаа "
                       f"тул хуулийн нийтлэгдсэн эх бичвэрт байгаа зөрүү байж болзошгүй.")
        cited |= {"5", "6.2"}
    header = f"{law} — {status} ({versions[status]}), улсын төсөв:"
    other_expenditure = f" ({other}: {_readable(single('7', other))})" if other else ""
    short_national = [f"Улсын төсвийн зарлага: **{_readable(expenditure)}**{other_expenditure}, тэнцвэржүүлсэн "
                      f"орлого {_readable(revenue)}."]
    summary = ([*note, f"{law} ({status}, {versions[status]}):", *short_ministry, *short_national, *short_lists]
               if ministry_focus else
               [*note, *ranking, *short_national, *short_ministry, *short_lists] if ranking else
               [*note, f"{law} ({status}, {versions[status]}):", *short_national, *short_ministry, *short_lists])
    if ministry_focus:  # the ministry first, the national totals after it as context
        lines = [*note, header, *ministry_lines, "Улсын төсвийн нийт дүн (харьцуулахад):", *national_totals, *lines]
    else:
        lines = [*note, header, *national_totals, *ministry_lines, *lines]
    url = rows("7")[0]["source_url"]

    def articles(numbers: set[str]) -> str:
        return ", ".join(sorted(numbers, key=float))

    sources = [f"[{law} — {status} ({versions[status]}), {articles(cited)}-р зүйл]({url})"]
    if other:
        other_url = rows("7", other)[0]["source_url"]
        sources.append(f"[{law} — {other} ({versions[other]}), {articles(cited_other)}-р зүйл]({other_url})")
    claims = []
    for i, (article, short_label) in enumerate((
        ("7", f"Улсын төсвийн зарлага: **{_readable(expenditure)}**"),
        ("4", f"тэнцвэржүүлсэн орлого {_readable(revenue)}"),
        ("8", ""),
    )):
        row = rows(article)[0]
        detail = national_totals[i].removesuffix(in_other(article)) if other else national_totals[i]
        claims.append(RowClaim("national_budget", row["source_id"], year, status, "amount_100th_mnt",
                               row["amount_100th_mnt"], sources[0], (header, detail), (short_label,) if short_label else ()))
        if other:
            row = rows(article, other)[0]
            claims.append(RowClaim("national_budget", row["source_id"], year, other, "amount_100th_mnt",
                                   row["amount_100th_mnt"], sources[1], (in_other(article),),
                                   (other_expenditure,) if article == "7" else ()))
    if revenue_source:
        sources.append(revenue_source)
    sources += [source for source in state_sources if source not in sources]
    return SqlResult("\n".join(lines).strip(), tuple(sources), tuple(caveats),
                     summary="\n".join(summary).strip(), claims=tuple(claims))
