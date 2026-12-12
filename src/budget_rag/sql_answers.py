from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .config import DATA_ROOT
from .ingestion import is_financing_received, is_repayable_loan
from .months import missing_months
from .recipients import ALIASES, find_mention, is_receiver, loose_key, recipient_keys
from .shilendans import MINISTRY_ID, MINISTRY_NAME


MAX_SOURCE_MONTHS = 12  # longer periods list the first 12 monthly reports, then a count
BUDGET_FILE = DATA_ROOT / "2026_tosviin_tovch.csv"
# Where "no data" answers point: the public source, never a local path (the web app runs on a server).
TRANSACTION_SOURCE = "[Шилэн данс, маягт 1116](https://shilendans.gov.mn)"
INVESTMENT_FILE = DATA_ROOT / "investments" / "2026_soyol_horongo_oruulaltiin_tuuv.csv"
_YEAR = re.compile(r"\b(20\d{2})\b")


@dataclass(frozen=True)
class SqlResult:
    text: str  # the whole answer with exact amounts
    source_lines: tuple[str, ...]
    caveats: tuple[str, ...] = ()
    # The short answer a citizen reads first, in rounded amounts (answer.Answer.short); "" when `text`
    # is short already. `text` then goes to the folded details.
    summary: str = ""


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


def _citations(rows: list[sqlite3.Row], csv_path: Path, *, row_label: str,
               title: str = "") -> tuple[str, ...]:
    """One line per source row. With `title` (a row's own words, e.g. its status and date) the link reads
    as that title and the file row follows as "(CSV мөрүүд: …)", which the short answer leaves out."""
    result: list[str] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        url = str(row["source_url"] or "")
        source_row = str(row[row_label]) if row_label in row.keys() else ""
        key = (url, source_row)
        if key in seen:
            continue
        seen.add(key)
        label = csv_path.relative_to(DATA_ROOT.parent)
        location = f"{label} мөр {source_row}" if source_row else str(label)
        if title and url:
            result.append(f"[{title.format(**dict(row))}]({url}) (CSV мөрүүд: {location})")
            continue
        result.append(f"[{location}]({url})" if url else location)
    return tuple(result)


def _has_named_recipient(question: str) -> bool:
    return bool(re.search(r"компан|байгууллаг|газарт|театр|музей|номын\s+сан|хэнд|хүлээн\s+авагч", question, re.I))




# Payments that are not spending (ingestion.non_spending_kind): left out of every spending total,
# listed in a note instead; a question about one kind ("хэдэн төгрөгийн үлдэгдэл буцаасан бэ?")
# is answered from that kind alone.
NON_SPENDING_LABELS = {
    "balance_return": "үлдэгдэл буцаалт (ашиглаагүй мөнгийг төрийн сан эсвэл дээд байгууллагад буцаасан)",
    "own_transfer": "өөрийн данс хооронд шилжүүлэг (мөнгө байгууллагаасаа гараагүй)",
    "revenue_transfer": "орлого төвлөрүүлэлт (байгууллагын олсон орлогыг төсөвт шилжүүлсэн)",
}
_NON_SPENDING_NOUNS = {"balance_return": "үлдэгдэл буцаалтын", "own_transfer": "данс хоорондын шилжүүлгийн",
                       "revenue_transfer": "орлого төвлөрүүлэлтийн"}
_NON_SPENDING_QUESTIONS = {
    "balance_return": re.compile(r"үлдэгд\w*\s+(?:\S+\s+)?(?:буцаа|төвлөрүүл)|буцаасан\s+үлдэгд", re.IGNORECASE),
    "own_transfer": re.compile(r"данс\w*\s+хооронд|өөрийн\s+данс", re.IGNORECASE),
    "revenue_transfer": re.compile(r"орлог\w*\s+(?:\S+\s+)?төвлөрүүл", re.IGNORECASE),
}


def _transaction_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    years = [int(match) for match in _YEAR.findall(question)]
    year = years[0] if years else None  # no year in the question -> the whole period in the data
    available = sorted(row[0] for row in connection.execute("SELECT DISTINCT report_month FROM transactions"))
    if not available:
        return SqlResult("Гүйлгээний мэдээлэл одоогийн санд алга.", (TRANSACTION_SOURCE,))
    if year is not None and not any(month.startswith(f"{year}-") for month in available):
        return SqlResult(
            f"{year} оны гүйлгээний мөр одоогийн санд алга. Санд {available[0]} – {available[-1]} хугацааны гүйлгээ байна.",
            (TRANSACTION_SOURCE,),
        )
    period = f"{year} оны" if year else f"{available[0]} – {available[-1]} хугацааны"
    recipient, payer = _match_parties(connection, question)
    rank_question = re.search(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", question, re.I)
    # No "who got the least" ranking: only payments over 5M must be reported, so most recipients of small
    # amounts are not in the data; the smallest reported ones (tens of thousands of tögrög) were reported
    # voluntarily by a few organizations, and ranking them would mislead.
    if re.search(r"хамгийн\s+бага", question, re.I) and not re.search(r"хамгийн\s+их", question, re.I) \
            and not recipient:
        return SqlResult(
            "Энэ талаарх мэдээлэл одоогийн санд алга. Шилэн дансанд зөвхөн 5 сая төгрөгөөс дээш төлбөрийг заавал "
            "тайлагнадаг тул бага дүн хүлээн авсан хүлээн авагчдын ихэнх нь санд байхгүй. Тайлагнасан хамгийн бага "
            "дүнгээр эрэмбэлбэл буруу дүгнэлт гарна.",
            (TRANSACTION_SOURCE,),
        )
    # "Which recipient got the most?" mentions "хүлээн авагч" but names nobody.
    if _has_named_recipient(question) and not recipient and not payer and not rank_question \
            and not _PORTFOLIO.search(question):  # "салбарын байгууллагууд" are the payers, not a recipient
        return SqlResult(
            "Асуултад дурдсан хүлээн авагчийн нэр одоогийн гүйлгээний хүснэгтэд яг таарсангүй. Өөр нэрээр таамаглан нэгтгээгүй.",
            (TRANSACTION_SOURCE,),
        )
    scope_where = "report_month LIKE ?"
    params: list[object] = [f"{year}-%" if year else "%"]
    if recipient:
        scope_where += " AND recipient_canonical = ?"
        params.append(recipient)
    if payer:
        scope_where += " AND org_id = ?"
        params.append(payer[0])
    # Counted rows: everything except copies judged to be duplicates (see ingestion.mark_duplicates).
    # Amounts that may be wrong at the source are counted as published and named (owner, 2026-12-09).
    # Balance returns and transfers are not spending: counted only when the question asks about them.
    # `asked` is one of our own keys, so it is safe inside the SQL text.
    asked = next((kind for kind, pattern in _NON_SPENDING_QUESTIONS.items() if pattern.search(question)), "")
    counted_where = scope_where + " AND duplicate_of IS NULL"
    where = counted_where + f" AND non_spending = '{asked}'"
    matched = connection.execute(
        f"SELECT csv_row, report_month, source_row_no, amount_100th_mnt, recipient_name, source_url, "
        f"date_month_mismatch, late_payment_for, org_id, org_name, internal_transfer, econ_code, econ_name, "
        f"transaction_description FROM transactions WHERE {where} ORDER BY report_month, org_id, csv_row",
        params,
    ).fetchall()
    left_out = connection.execute(
        f"SELECT csv_row, duplicate_of, amount_100th_mnt FROM transactions "
        f"WHERE {scope_where} AND duplicate_of IS NOT NULL AND non_spending = '{asked}' "
        f"ORDER BY csv_row",
        params,
    ).fetchall()
    if not matched:
        subject = period
        if payer:
            subject += f" {payer[1]} (төлөгч)"
        if recipient:
            subject += f" {recipient} хүлээн авагчийн"
        what = _NON_SPENDING_NOUNS.get(asked, "гүйлгээний")
        note = _missing_reports_note(connection, available, year, payer[0]) if payer else ""
        return SqlResult(f"{subject} {what} мэдээлэл одоогийн санд алга." + (f" {note}" if note else ""),
                         (TRANSACTION_SOURCE,))

    total = sum(int(row["amount_100th_mnt"]) for row in matched)
    payers = {int(row["org_id"]) for row in matched}
    from .completeness import doubtful_amounts  # impossible, or larger than the payer's yearly budget

    doubtful = doubtful_amounts(connection)
    flagged = [row for row in matched if int(row["csv_row"]) in doubtful]
    flagged_total = sum(int(row["amount_100th_mnt"]) for row in flagged)
    # Counted as published but maybe not spending (owner, 2026-12-10): code 122005 (financing received?)
    # and repayable loans. Only for spending questions; each row is named under one warning only.
    financing = [row for row in matched if not asked and int(row["csv_row"]) not in doubtful
                 and is_financing_received(row["econ_code"], row["econ_name"])]
    loans = [row for row in matched if not asked and int(row["csv_row"]) not in doubtful
             and row not in financing and is_repayable_loan(row["transaction_description"])]
    month_mismatches = sum(int(row["date_month_mismatch"]) for row in matched)
    amount_question = re.search(r"дундаж|average", question, re.I)
    count_question = re.search(r"хэдэн\s+гүйлгээ|гүйлгээний\s+тоо|тоо\s+хэд", question, re.I)
    scope = f"{period} Шилэн дансны {len(matched)} гүйлгээний"
    if recipient:
        scope += f" {recipient} хүлээн авагчийн"
    if asked:
        text = (f"{period} {NON_SPENDING_LABELS[asked]}: {len(matched)} гүйлгээ, нийт {_format_mnt(total)}.\n"
                + _by_org_year(matched, top=15))
    elif count_question:
        text = f"{scope} бүртгэлд давхардсан байж болзошгүй мөрийг хасаад {len(matched)} гүйлгээ байна."
    elif amount_question:
        avg_100th_mnt = Decimal(total) / len(matched)  # _format_mnt converts hundredths to MNT
        text = f"{scope} нэг гүйлгээний дундаж дүн {_format_mnt(avg_100th_mnt)} байна."
    elif rank_question and not recipient:
        grouped = connection.execute(
            f"SELECT recipient_canonical, SUM(amount_100th_mnt) AS amount, COUNT(*) AS n, "
            f"MAX(internal_transfer) AS internal, GROUP_CONCAT(csv_row) AS csv_rows "
            f"FROM transactions WHERE {where} GROUP BY recipient_canonical ORDER BY amount DESC LIMIT 10",
            params,
        ).fetchall()
        # "яамнаас ..." ranks only that payer's payments; outside the brackets, since names contain commas
        paid_by = f" — төлөгч нь {payer[1]}" if payer else ""
        lines = [f"{period} хамгийн их мөнгө хүлээн авсан 10{paid_by} (давхардсан байж болзошгүй мөрийг хассан):"]
        lines.extend(
            f"{i}. {row['recipient_canonical']}{' (яамны багцын байгууллага)' if row['internal'] else ''}"
            f" — {_format_mnt(row['amount'])} ({row['n']} мөр)" + _marks(row["csv_rows"], doubtful, financing, loans)
            for i, row in enumerate(grouped, 1)
        )
        text = "\n".join(lines)
        short = [lines[0]]
        for i, row in enumerate(grouped, 1):
            marks = _marks(row["csv_rows"], doubtful, financing, loans)
            sign = " ⚠" if "⚠" in marks else " ℹ" if "ℹ" in marks else ""
            short.append(f"{i}. {row['recipient_canonical']}{' (яамны багцын байгууллага)' if row['internal'] else ''}"
                         f" — {_readable(row['amount'])}{sign}")
        if any(line.endswith(("⚠", "ℹ")) for line in short):
            short.append("⚠ / ℹ тэмдгийн учрыг «Дэлгэрэнгүй» хэсгээс харна уу.")
    else:
        text = f"{scope} нийлбэр нь {_format_mnt(total)} байна."
    if not count_question and not (rank_question and not recipient):
        # The published figure stays the headline; the figure without each kind of row follows at once.
        def without(rows: list[sqlite3.Row]) -> str:
            part, rest = sum(int(row["amount_100th_mnt"]) for row in rows), len(matched) - len(rows)
            if amount_question and rest:
                return f"дундаж {_format_mnt(Decimal(total - part) / rest)}"
            return f"нийт дүн {_format_mnt(total - part)}"

        def amount(rows: list[sqlite3.Row]) -> str:
            return _format_mnt(sum(int(row["amount_100th_mnt"]) for row in rows))

        if flagged:
            text += (f"\n⚠ Үүнд дүн нь алдаатай бичигдсэн байж болзошгүй {len(flagged)} гүйлгээ "
                     f"({amount(flagged)}) Шилэн дансанд нийтэлснээр нь орсон. Тэдгээрийг хасвал {without(flagged)}.")
        if financing:
            text += (f"\n⚠ Үүнд код 122005 \"төсвөөс санхүүжих\"-ээр бүртгэсэн {len(financing)} гүйлгээ "
                     f"({amount(financing)}) орсон — төлбөр биш, хүлээн авсан санхүүжилт байж болзошгүй (тэгвэл тэр "
                     f"мөнгийг зарцуулсан төлбөртэй хамт давхар тоологдоно). Тэдгээрийг хасвал {without(financing)}.")
        if loans:
            text += (f"\nℹ Үүнд эргэн төлөгдөх зээл {len(loans)} гүйлгээ ({amount(loans)}) орсон — зээлдэгч буцааж "
                     f"төлөх мөнгө тул зарлага биш байж болзошгүй. Тэдгээрийг хасвал {without(loans)}.")
        if sum(map(bool, (flagged, financing, loans))) > 1:
            text += f"\nДээрх бүгдийг хасвал {without(flagged + financing + loans)}."
    if payer:
        text += f"\nТөлсөн байгууллага: {payer[1]}."
    elif len(payers) > 1 and not asked:
        text += "\n" + _by_payer(matched)

    # The short answer (webapp): rounded amounts, one line for the rows that may not belong, no breakdowns.
    if asked:
        short = [f"{period} {NON_SPENDING_LABELS[asked]}: {len(matched)} гүйлгээ, нийт {_readable(total)}."]
    elif count_question:
        short = [text.split("\n", 1)[0]]
    elif amount_question:
        short = [f"{scope} нэг гүйлгээний дундаж дүн {_readable(Decimal(total) / len(matched))} байна."]
    elif not (rank_question and not recipient):
        short = [f"{scope} нийлбэр нь {_readable(total)} байна."]
    unsure = flagged + financing + loans
    if unsure and not count_question and not (rank_question and not recipient):
        kinds = [f"{label} {len(rows)}" for label, rows in (
            ("дүн нь алдаатай байж болзошгүй", flagged), ("код 122005-аар бүртгэсэн (төлбөр биш байж болзошгүй)", financing),
            ("эргэн төлөгдөх зээлийн", loans)) if rows]
        part, rest = sum(int(row["amount_100th_mnt"]) for row in unsure), len(matched) - len(unsure)
        value = (f"дундаж нь {_readable(Decimal(total - part) / rest)}" if amount_question and rest
                 else f"нийт дүн {_readable(total - part)}")
        short.append(f"{'⚠' if flagged or financing else 'ℹ'} Үүнд {', '.join(kinds)} гүйлгээ Шилэн дансанд "
                     f"нийтэлснээр нь орсон. Тэдгээрийг хасвал {value}.")
    if payer:
        short.append(f"Төлсөн байгууллага: {payer[1]}.")
    elif len(payers) > 1 and not asked:
        short.append(f"{len(payers)} байгууллага төлсөн. Байгууллага бүрээр нь «Дэлгэрэнгүй» хэсэгт.")
    if not asked:
        short.append("ℹ Цалин болон 5 сая төгрөгөөс бага төлбөрийг заавал тайлагнадаггүй тул энэ нь нийт зарлага биш.")

    org_count = connection.execute("SELECT COUNT(*) FROM organizations").fetchone()[0]
    if org_count > 1:
        caveats = [
            f"Зөвхөн яам болон харьяа {org_count - 1} байгууллагын Шилэн дансанд тайлагнасан цалингаас бусад "
            "зарлагын гүйлгээ: 5 сая төгрөгөөс дээшхийг заавал тайлагнадаг, зарим байгууллага бага дүнтэйг ч "
            "оруулсан. Нийт зарлага гэж үзэж болохгүй."
        ]
    else:
        caveats = [
            "Зөвхөн яамны Шилэн дансанд тайлагнасан 5 сая төгрөгөөс дээш (цалингаас бусад) зарлагын гүйлгээ. "
            "Үүнийг яамны нийт зарлага гэж үзэж болохгүй."
        ]
    if payer and year:
        from .completeness import coverage_sentence, excess_sentence, org_years  # form 1590 vs. 1116

        for item in org_years(connection, year, org_id=payer[0]):
            if item.executed_100th_mnt is not None:
                excess = f" {excess_sentence(item)}" if item.excess_100th_mnt else ""
                caveats.append(f"Харьцуулбал: {payer[1]} — {coverage_sentence(item)}{excess} Цалин, 5 саяас бага "
                               f"төлбөрийг заавал тайлагнадаггүй тул 100% байх албагүй. Эх сурвалж: {item.execution_url}")
    for kind, label in NON_SPENDING_LABELS.items():
        if kind == asked:
            continue
        left = connection.execute(
            f"SELECT csv_row, report_month, amount_100th_mnt, org_id, org_name FROM transactions "
            f"WHERE {counted_where} AND non_spending = '{kind}' ORDER BY report_month, org_id, csv_row", params,
        ).fetchall()
        if left:
            left_total = sum(int(row["amount_100th_mnt"]) for row in left)
            rows_cited = ", ".join(str(row["csv_row"]) for row in left[:10]) + (" …" if len(left) > 10 else "")
            caveats.append(
                f"Нийлбэрт оруулаагүй — {label}: {len(left)} гүйлгээ, {_format_mnt(left_total)}. "
                f"{_by_org_year(left, top=8)} (CSV мөр {rows_cited})"
            )
    missing_note = _missing_reports_note(connection, available, year, payer[0] if payer else None)
    if missing_note:
        caveats.append(missing_note)
    internal = [row for row in matched if row["internal_transfer"]]
    if internal and not recipient and len(payers) > 1:
        internal_total = sum(int(row["amount_100th_mnt"]) for row in internal)
        caveats.append(
            f"⚠ Үүнээс {_format_mnt(internal_total)} ({len(internal)} гүйлгээ) нь яамны багцын байгууллага "
            "хооронд шилжүүлсэн мөнгө (жишээ нь яамнаас харьяа байгууллагад). Хүлээн авсан байгууллага уг "
            "мөнгийг дахин зарцуулсан бол нийлбэрт давхар орж болзошгүй."
        )
    if left_out:
        left_out_total = sum(int(row["amount_100th_mnt"]) for row in left_out)
        pairs = ", ".join(f"CSV мөр {row['csv_row']} = мөр {row['duplicate_of']}" for row in left_out[:10])
        if len(left_out) > 10:
            pairs += f" … +{len(left_out) - 10}"
        caveats.append(
            f"⚠ Давхардсан байж болзошгүй: ижил огноо, дүн, хүлээн авагчтай төлбөр давтагдсан ({pairs}). "
            f"Нэгийг нь тооцож, {len(left_out)} мөрийг ({_format_mnt(left_out_total)}) хасав. "
            f"Хэрэв эдгээр нь тусдаа төлбөр бол нийт дүн {_format_mnt(left_out_total)}өөр их байна."
        )
    late = [row for row in matched if row["late_payment_for"]]
    if late:
        late_total = sum(int(row["amount_100th_mnt"]) for row in late)
        rows = ", ".join(f"CSV мөр {row['csv_row']} нь {row['late_payment_for']} сарынх байж болно" for row in late[:10])
        if len(late) > 10:
            rows += f" … +{len(late) - 10}"
        status = {(int(org), month): state for org, month, state in connection.execute(
            "SELECT org_id, report_month, status FROM report_months")}
        empty = sorted({row["late_payment_for"] for row in late
                        if status.get((int(row["org_id"]), row["late_payment_for"])) == "empty"})
        absent = sorted({row["late_payment_for"] for row in late} - set(empty))
        reasons = []
        if absent:
            reasons.append(f"өмнөх сарын ({', '.join(absent)}) тайлан санд алга")
        if empty:
            reasons.append(f"өмнөх сарын ({', '.join(empty)}) тайланг \"5 саяас дээш гүйлгээгүй\" гэж илгээсэн ч "
                           "сар бүр төлдөг энэ төлбөр тэр сард алга")
        caveats.append(
            f"⚠ Хоцорсон төлбөр байж болзошгүй: ижил огноо, дүн, хүлээн авагчтай төлбөр давтагдсан ({rows}), "
            f"харин {', '.join(reasons)}. Тусдаа төлбөр гэж тооцов. "
            f"Хэрэв давхардал бол нийт дүн {_format_mnt(late_total)}өөр бага байна."
        )
    if flagged:
        listed = ", ".join(
            f"CSV мөр {row['csv_row']}: {_format_mnt(row['amount_100th_mnt'])} ({row['org_name']} — "
            f"{doubtful[int(row['csv_row'])]}, {row['source_url']})" for row in flagged[:5])
        more = f" … +{len(flagged) - 5}" if len(flagged) > 5 else ""
        caveats.append(
            f"⚠ Дүн алдаатай бичигдсэн байж болзошгүй гүйлгээ (Шилэн дансанд нийтэлснээр нь тоолсон): {listed}{more}. "
            f"Эх сурвалжийг шалгана уу. Эдгээрийг хасвал нийт дүн {_format_mnt(total - flagged_total)}."
        )
    if financing:
        caveats.append(
            "⚠ Код 122005 \"төсвөөс санхүүжих\" нь маягт 1590-д орлого, тусламжийн хэсгийн мөр (байгууллагын "
            "хүлээн авсан санхүүжилт). Шилэн дансны төлбөрийн тайланд энэ кодоор бүртгэсэн гүйлгээг нийтэлснээр нь "
            f"нийлбэрт оруулсан: {_listed(financing)}."
        )
    if loans:
        caveats.append(
            f"ℹ Эргэн төлөгдөх зээл (нийтэлснээр нь нийлбэрт оруулсан): {_listed(loans)}. Маягт 1590 зээлийг "
            "зарлагаас тусад нь бүртгэдэг (\"НИЙТ ЗАРЛАГА ба ЦЭВЭР ЗЭЭЛ\", 230001 \"Эргэж төлөгдөх зээл\")."
        )
    biggest = max(matched, key=lambda row: int(row["amount_100th_mnt"]))
    if len(matched) >= 10 and total and int(biggest["amount_100th_mnt"]) * 4 > total:
        share = 100 * int(biggest["amount_100th_mnt"]) // total  # rounded down: 99.9% must not read "100%"
        caveats.append(
            f"⚠ Нэг гүйлгээ (CSV мөр {biggest['csv_row']}, {_format_mnt(biggest['amount_100th_mnt'])}, "
            f"төлөгч {biggest['org_name']}) нийлбэрийн {share}%-ийг дангаараа эзэлж байна. "
            f"Дүнг эх сурвалжаас шалгана уу: {biggest['source_url']}"
        )
    if month_mismatches:
        caveats.append(f"report_month ба transaction_date сар зөрсөн {month_mismatches} мөр байна. Тайлангийн сарыг хугацааны шүүлтэд ашиглав.")
    spellings = sorted({row["recipient_name"] for row in matched})
    if recipient and len(spellings) > 1:
        caveats.append(
            f"Эх сурвалжид энэ хүлээн авагчийг {len(spellings)} янзаар бичсэн ({', '.join(spellings)}). "
            "Нэг байгууллага гэж нэгтгэж тооцов."
        )
    return SqlResult(text, _monthly_sources(matched, named_orgs=len(payers) > 1), tuple(caveats),
                     summary="\n".join(short))


# "яамны салбарын байгууллагууд", "яамны харьяа", "яамны багц": the whole portfolio, not the ministry as payer
# (evaluation N06 answered 6.4bn, the ministry alone, instead of 79.2bn).
_PORTFOLIO = re.compile(r"(?<!сангийн )яам(?:ны|ын)\s+(?:бүх\s+)?(?:салбар|харьяа|багц)"
                        r"|(?:салбар|багц)\w*\s+(?:бүх\s+)?байгууллагууд(?!\w)"
                        r"|(?:салбар|багц)\w*\s+бүх\s+байгууллага", re.IGNORECASE)  # "салбарын бүх байгууллага нийлээд"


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


def _marks(csv_rows: str, doubtful: dict[int, str], financing: list[sqlite3.Row], loans: list[sqlite3.Row]) -> str:
    """Warnings next to one recipient in a ranking (csv_rows = GROUP_CONCAT of its rows)."""
    rows = {int(r) for r in str(csv_rows).split(",")}
    marks = []
    if rows & set(doubtful):
        marks.append("⚠ дүн алдаатай байж болзошгүй мөртэй")
    if rows & {int(row["csv_row"]) for row in financing}:
        marks.append("⚠ код 122005 (хүлээн авсан санхүүжилт байж болзошгүй) мөртэй")
    if rows & {int(row["csv_row"]) for row in loans}:
        marks.append("ℹ эргэн төлөгдөх зээл")
    return "".join(f" {mark}" for mark in marks)


def _listed(rows: list[sqlite3.Row], top: int = 5) -> str:
    """The largest rows, each with payer, recipient, description and source link."""
    largest = sorted(rows, key=lambda row: -int(row["amount_100th_mnt"]))
    listed = ", ".join(
        f"CSV мөр {row['csv_row']}: {_format_mnt(row['amount_100th_mnt'])} ({row['org_name']} → "
        f"{row['recipient_name']}, \"{row['transaction_description']}\", {row['source_url']})" for row in largest[:top])
    return listed + (f" … +{len(rows) - top}" if len(rows) > top else "")


def _by_payer(rows: list[sqlite3.Row], top: int = 5) -> str:
    """"Төлсөн байгууллагаар: Яам — X (n), ..." so every number keeps its source organization."""
    totals: dict[str, list[int]] = {}
    for row in rows:
        entry = totals.setdefault(row["org_name"] or str(row["org_id"]), [0, 0])
        entry[0] += int(row["amount_100th_mnt"])
        entry[1] += 1
    ordered = sorted(totals.items(), key=lambda item: -item[1][0])
    parts = [f"{name} — {_format_mnt(amount)} ({n})" for name, (amount, n) in ordered[:top]]
    if len(ordered) > top:
        rest = ordered[top:]
        parts.append(f"бусад {len(rest)} байгууллага — {_format_mnt(sum(a for _, (a, _) in rest))}")
    return "Төлсөн байгууллагаар: " + ", ".join(parts) + "."


def _by_org_year(rows: list[sqlite3.Row], top: int = 8) -> str:
    """"Байгууллага, оноор: Театр (2024) — X (n), ..." — each organization's year marked separately."""
    totals: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        entry = totals.setdefault((row["org_name"] or str(row["org_id"]), row["report_month"][:4]), [0, 0])
        entry[0] += int(row["amount_100th_mnt"])
        entry[1] += 1
    ordered = sorted(totals.items(), key=lambda item: -item[1][0])
    parts = [f"{name} ({year}) — {_format_mnt(amount)} ({n})" for (name, year), (amount, n) in ordered[:top]]
    if len(ordered) > top:
        rest = ordered[top:]
        parts.append(f"бусад {len(rest)} байгууллага-он — {_format_mnt(sum(a for _, (a, _) in rest))}")
    return "Байгууллага, оноор: " + ", ".join(parts) + "."


def _missing_reports_note(connection: sqlite3.Connection, available: list[str], year: int | None,
                          org_id: int | None) -> str:
    """Which monthly reports are missing in the asked period (from report_months when we have it)."""
    if not connection.execute("SELECT 1 FROM report_months LIMIT 1").fetchone():
        missing = _missing_months(available, year)  # older single-organization files
        return f"Дараах сарын тайлан санд алга: {', '.join(missing)}." if missing else ""
    sql = ("SELECT o.org_name, r.report_month FROM report_months r JOIN organizations o USING (org_id) "
           "WHERE r.status IN ('missing', 'no_form') AND r.report_month LIKE ?")
    params: list[object] = [f"{year}-%" if year else "%"]
    if org_id is not None:
        sql += " AND r.org_id = ?"
        params.append(org_id)
    rows = connection.execute(sql + " ORDER BY r.org_id, r.report_month", params).fetchall()
    if not rows:
        return ""
    by_org: dict[str, list[str]] = {}
    for name, month in rows:
        by_org.setdefault(name, []).append(month)
    if len(by_org) == 1:
        return f"Дараах сарын тайлан санд алга: {', '.join(next(iter(by_org.values())))}."
    examples = ", ".join(f"{name} ({', '.join(months[:3])}{' …' if len(months) > 3 else ''})"
                         for name, months in list(by_org.items())[:3])
    return (f"{len(by_org)} байгууллагын нийт {len(rows)} сарын тайлан Шилэн дансанд алга "
            f"(жишээ нь: {examples}).")


def _monthly_sources(rows: list[sqlite3.Row], *, named_orgs: bool) -> tuple[str, ...]:
    """One citation per (organization, report month), each linking to that Shilendans page."""
    groups: dict[tuple[str, int], dict[str, object]] = {}
    for row in rows:
        key = (row["report_month"], int(row["org_id"]))
        group = groups.setdefault(key, {"url": row["source_url"], "org": row["org_name"], "src": [], "csv": []})
        group["src"].append(str(row["source_row_no"]))
        group["csv"].append(str(row["csv_row"]))
    lines = []
    for (month, _), group in sorted(groups.items())[:MAX_SOURCE_MONTHS]:
        who = f"{group['org']} — " if named_orgs and group["org"] else ""
        lines.append(
            f"[{who}Шилэн дансны {month} тайлангийн мөрүүд {', '.join(group['src'])}]({group['url']}) "
            f"(CSV мөрүүд: {', '.join(group['csv'])})"
        )
    if len(groups) > MAX_SOURCE_MONTHS:
        lines.append(f"… болон өөр {len(groups) - MAX_SOURCE_MONTHS} сарын тайлан (Шилэн данс, маягт 1116)")
    return tuple(lines)


def _missing_months(available: list[str], year: int | None) -> list[str]:
    """Months with no report between the first and last month we have (e.g. 2024-08)."""
    first, last = available[0], available[-1]
    if year is not None:
        first, last = max(first, f"{year}-01"), min(last, f"{year}-12")
    return missing_months(set(available), first, last)


# "жил бүр", "оноор", "өмнөх жил", "өссөн үү" ask for several years; "тодотголоор буурсан" compares versions
_MANY_YEARS = re.compile(r"жил\s+бүр|он\s+бүр|оноор|жилээр|жилүүд|онууд|сүүлийн\s+(?:\w+\s+)?(?:жил|он)|"
                         r"өмнөх\s+(?:жил|он)|өнгөрсөн\s+(?:жил|он)|өссөн|буурсан|өсөлт|бууралт", re.IGNORECASE)
# budget_facts measure -> the item of the minister's row in article 6.1 ("" = the total)
_LAW_ITEM = {"нийт зардал": "", "нийт": "", "урсгал зардал": "Урсгал зардал", "хөрөнгө оруулалтын зардал": "Хөрөнгийн зардал"}


def ministry_law_by_year(connection: sqlite3.Connection) -> dict[int, dict[str, dict]]:
    """The minister's spending in article 6.1 of each year's budget law: {year: {status: {as_of, url, state,
    items: {"": total, "Урсгал зардал": ..., "Хөрөнгийн зардал": ...}}}}; state = article 7 of that version."""
    result: dict[int, dict[str, dict]] = {}
    for row in connection.execute(
        "SELECT m.fiscal_year, m.status, m.as_of, m.item, m.amount_100th_mnt, m.source_url, t.amount_100th_mnt AS state "
        "FROM national_budget m JOIN national_budget t ON t.fiscal_year = m.fiscal_year AND t.status = m.status "
        "AND t.article = '7' AND t.row_no = 0 "
        "WHERE m.article = '6.1' AND m.governor = ? AND m.level <= 1 ORDER BY m.fiscal_year", (MINISTER,)):
        entry = result.setdefault(int(row["fiscal_year"]), {}).setdefault(row["status"], {
            "as_of": row["as_of"], "url": row["source_url"], "state": row["state"], "items": {}})
        entry["items"][row["item"]] = row["amount_100th_mnt"]
    return result


# The law names "Соёл, спорт, аялал жуулчлал, залуучуудын сайд" from the 2024 (amended) law on. In 2023 culture
# and sport had budget governors of their own; tourism sat with the environment minister and youth with
# other work, mixed in, so they cannot be taken out. Shown apart, never added into one "ministry" figure.
PREDECESSORS = {
    2023: ("Соёлын сайд", "Монгол Улсын сайд, Олимп, нийтийн биеийн тамир, спортын Үндэсний хорооны дарга"),
}


def _predecessor_note(year: int) -> str:
    return (f"{year} онд Соёл, спорт, аялал жуулчлал, залуучуудын яам одоогийн бүтцээрээ байгаагүй (хуульд 2024 оноос "
            "нэрлэгддэг). Соёл, спорт тус тусдаа төсвийн ерөнхийлөн захирагчтай байсан. Аялал жуулчлал, залуучуудын "
            "асуудал бусад сайдын багцад холилдсон тул салгах боломжгүй. Тиймээс нэг дүн болгон нэмээгүй.")


def _as_list(head: str, items: list[str]) -> str:
    """A line and its items as a list. Names such as "Гэр бүл, хөдөлмөр, нийгмийн хамгааллын сайд" have commas
    of their own, so one line cannot keep them apart (and citizens read ";" as an error: owner, 2026-12-11).
    The blank line after the list ends it in Markdown; else the next line would join its last item."""
    return "\n".join([head, *(f"- {item}" for item in items)]) + "\n"


def _predecessors(connection: sqlite3.Connection, year: int, item: str = "") -> tuple[str, list[sqlite3.Row], int]:
    """(status, the predecessors' rows of article 6.1 for `item`, article 7) of `year`'s law in force."""
    from .budget_law import AMENDED, ORIGINAL

    names = PREDECESSORS.get(year, ())
    statuses = {row[0] for row in connection.execute(
        "SELECT DISTINCT status FROM national_budget WHERE fiscal_year = ?", (year,))}
    if not names or not statuses:
        return "", [], 0
    status = AMENDED if AMENDED in statuses else ORIGINAL
    rows = connection.execute(
        f"SELECT governor, item, amount_100th_mnt, as_of, source_url FROM national_budget WHERE fiscal_year = ? "
        f"AND status = ? AND article = '6.1' AND item = ? AND governor IN ({','.join('?' for _ in names)}) "
        f"ORDER BY row_no", (year, status, item, *names)).fetchall()
    total = connection.execute("SELECT amount_100th_mnt FROM national_budget WHERE fiscal_year = ? AND status = ? "
                               "AND article = '7'", (year, status)).fetchone()
    return status, rows, int(total[0]) if total else 0


_ASKS_ORIGINAL = re.compile(r"\bанх|эхний\s+батал", re.IGNORECASE)  # "анх баталсан": the first-enacted law


def _version_note(year: int, asked: str, shown: str) -> list[str]:
    """legalinfo shows only the final amended text of 2023-2025: a version asked for but not published is said
    to be missing, never guessed, and the law in force is shown under its own name. Empty when it is there."""
    if asked == shown:
        return []
    return [f"{year} оны {asked.replace('хууль', 'хуулийн')} текст legalinfo.mn дээр нийтлэгдээгүй тул энэ талаарх "
            "мэдээлэл одоогийн санд алга. Доорх нь хүчин төгөлдөр хуулийн дүн."]


def _predecessor_budget(connection: sqlite3.Connection, year: int, item: str, label: str,
                        asked: str) -> SqlResult | None:
    """The ministry's budget asked for a year before it existed (2023): its predecessors, each on its own.
    `asked`: the version of the law the question wants."""
    status, rows, expenditure = _predecessors(connection, year, item)
    if not rows:
        return None
    note = _version_note(year, asked, status)
    as_of, url = rows[0]["as_of"], rows[0]["source_url"]
    lines = [_predecessor_note(year), f"{year} оны төсвийн тухай хууль ({status}, {as_of}), 6.1-р зүйл — {label}:"]
    items = []
    for row in rows:
        share = f" — улсын төсвийн зарлагын {_percent(row['amount_100th_mnt'], expenditure)}" if item == "" and expenditure else ""
        lines.append(f"- {row['governor']}: {_format_million(row['amount_100th_mnt'])}{share}")
        items.append(f"{row['governor']}: **{_readable(row['amount_100th_mnt'])}**")
    short = [_as_list(f"{year} онд яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан "
                      f"({status}, {as_of}):", items),
             "Аялал жуулчлал, залуучуудын хэсгийг салгах боломжгүй тул нэг дүн болгон нэмээгүй."]
    source = f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({as_of}), 6.1, 7-р зүйл]({url})"
    return SqlResult("\n".join(note + lines), (source,),
                     ("Хуулийн дүн, нэрлэсэн үнээр — үнийн өсөлтийг (инфляц) тооцоогүй.",), summary="\n".join(note + short))


def _law_citation(year: int, version: dict, status: str) -> str:
    return f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({version['as_of']}), 6.1, 7-р зүйл]({version['url']})"


def _budget_by_year(connection: sqlite3.Connection, item: str, label: str,
                    years: set[int] | None = None) -> SqlResult | None:
    """The ministry's budget in every year we have a budget law for: the law in force first, the first-enacted
    figure beside it where the page has it (rule 5), the change between years, the share of the state budget."""
    from .budget_law import AMENDED, ORIGINAL

    laws = {year: versions for year, versions in ministry_law_by_year(connection).items() if not years or year in years}
    if not laws:
        return None
    lines, short, sources, previous = [], [], [], None
    for year in sorted(PREDECESSORS):  # before the ministry existed: its predecessors, not added together
        status, rows, _ = _predecessors(connection, year, item)
        if rows and (not years or year in years) and year < min(laws):
            short.append(f"- {year}: яам одоогийн бүтцээрээ байгаагүй. Соёл, спортын төсөв тусдаа байсан (нэмээгүй):")
            short += [f"  - {row['governor']}: {_readable(row['amount_100th_mnt'])}" for row in rows]
            lines.append(_as_list(f"{_predecessor_note(year)} Тус тусын төсөв ({status}):", [
                f"{row['governor']}: {_format_million(row['amount_100th_mnt'])}" for row in rows]))
            sources.append(f"[Монгол Улсын {year} оны төсвийн тухай хууль — {status} ({rows[0]['as_of']}), 6.1-р зүйл]"
                           f"({rows[0]['source_url']})")
    for year, versions in sorted(laws.items()):
        status = AMENDED if AMENDED in versions else ORIGINAL
        main = versions[status]
        amount = main["items"].get(item)
        if amount is None:
            continue
        other = versions.get(ORIGINAL) if status == AMENDED else None
        beside = f", анх баталсан хуулиар {_readable(other['items'][item])}" if other and item in other["items"] else ""
        change = ""
        if previous:
            change = f", өмнөх оноос {(Decimal(amount) / Decimal(previous) - 1) * 100:+.1f}%"
        share = f" — улсын төсвийн зарлагын {_percent(amount, main['state'])}" if item == "" else ""
        short.append(f"- {year}: **{_readable(amount)}** ({status}, {main['as_of']}{beside}){change}")
        lines.append(f"{year} оны {label}: {_format_million(amount)} ({status}, {main['as_of']}){share}"
                     + (f". Анх баталсан хууль: {_format_million(other['items'][item])}" if beside else "") + ".")
        sources.append(_law_citation(year, main, status))
        previous = amount
    if not short:
        return None
    without_original = [str(year) for year, versions in sorted(laws.items()) if ORIGINAL not in versions]
    caveats = ["Хуулийн дүн нь сайдын багц (яам болон харьяа байгууллагууд), нэрлэсэн үнээр — үнийн өсөлтийг "
               "(инфляц) тооцоогүй."]
    if without_original:
        caveats.append(f"{', '.join(without_original)} оны анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй "
                       "тул хүчин төгөлдөр (тодотгосон) хуулийн дүнг харууллаа.")
    heading = f"Яамны {label} оноор, төсвийн тухай хуулиар:"
    return SqlResult("\n".join([heading, *lines]), tuple(sources), tuple(caveats),
                     summary="\n".join([heading, *short]))


def _budget_from_law(connection: sqlite3.Connection, year: int, status: str, item: str, label: str) -> SqlResult | None:
    """A year that budget_facts lacks (2024, 2025): the minister's row of that year's budget law."""
    from .budget_law import AMENDED, ORIGINAL

    versions = ministry_law_by_year(connection).get(year)
    if not versions:
        return None
    caveats = ["Энэ дүн Төсвийн ерөнхийлөн захирагчийн нэгтгэсэн багц бөгөөд зөвхөн яамны төв аппаратаар хязгаарлагдахгүй."]
    asked = status
    if status not in versions:
        status = AMENDED if AMENDED in versions else ORIGINAL
    note = _version_note(year, asked, status)
    main = versions[status]
    if item not in main["items"]:
        return None
    amount = main["items"][item]
    other_status = ORIGINAL if status == AMENDED else AMENDED
    other = versions.get(other_status)
    text = list(note)
    text.append(f"{MINISTER} — {status} / {label}: {_format_million(amount)} (эх сурвалжийн огноо: {main['as_of']})"
                + (f", улсын төсвийн зарлагын {_percent(amount, main['state'])}" if item == "" else "") + ".")
    short = list(note)
    short.append(f"{year} оны {label}: **{_readable(amount)}** ({status}, {main['as_of']}).")
    if other and item in other["items"]:
        text.append(f"Харьцуулбал {other_status} ({other['as_of']}): {_format_million(other['items'][item])}.")
    short.append("Яам болон харьяа байгууллагуудын төсөв нийлээд (сайдын багц).")
    return SqlResult("\n".join(text), (_law_citation(year, main, status),), tuple(caveats), summary="\n".join(short))


def _budget_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    year_match = _YEAR.search(question)
    year = int(year_match.group(1)) if year_match else 2026
    status_filter = "тодотгосон хууль"
    if _ASKS_ORIGINAL.search(question):
        status_filter = "анх баталсан хууль"
    elif re.search(r"өргөн\s+мэдүүл|тодотголын\s+төсөл", question, re.I):
        status_filter = "тодотголын төсөл"  # the amendment bill as submitted, not the enacted law
    elif re.search(r"хязгаар", question, re.I):
        status_filter = "төсвийн хязгаар"
    elif re.search(r"хавсралт|хэлэлцүүлэг", question, re.I):
        status_filter = "тодотголын хөрөнгө оруулалтын хавсралт"

    if re.search(r"урсгал", question, re.I):
        measures = ["урсгал зардал"]
    elif re.search(r"хөрөнгө\s+оруулалт", question, re.I):
        measures = ["хөрөнгө оруулалтын зардал"]
        if status_filter == "тодотголын хөрөнгө оруулалтын хавсралт":
            measures = ["2026 оны санхүүжилт", "төслүүдийн олон жилийн нийт өртөг"]
    else:
        measures = ["нийт зардал", "нийт"]

    from .budget_law import AMENDED, ORIGINAL

    label, item = measures[0], _LAW_ITEM.get(measures[0])
    years_named = {int(found) for found in _YEAR.findall(question)}
    many_years = len(years_named) >= 2 or (not years_named and _MANY_YEARS.search(question)
                                           and not re.search(r"тодотг|анх\s+батал", question, re.I))
    if item is not None and status_filter in (AMENDED, ORIGINAL) and many_years:
        by_year = _budget_by_year(connection, item, label, years_named)
        if by_year:
            return by_year

    placeholders = ",".join("?" for _ in measures)
    rows = connection.execute(
        f"SELECT source_row, status, agency, fiscal_year, measure, amount_100th_mnt, source_url, as_of, note "
        f"FROM budget_facts WHERE fiscal_year = ? AND status = ? AND measure IN ({placeholders}) ORDER BY source_row",
        [year, status_filter, *measures],
    ).fetchall()
    if not rows:
        from_law = (_budget_from_law(connection, year, status_filter, item, label)
                    if item is not None and status_filter in (AMENDED, ORIGINAL) else None)
        if from_law:
            return from_law
        before = (_predecessor_budget(connection, year, item, label, status_filter)
                  if item is not None and status_filter in (AMENDED, ORIGINAL) else None)
        if before:
            return before
        law_years = [row[0] for row in connection.execute("SELECT DISTINCT fiscal_year FROM national_budget ORDER BY 1")]
        known = f" Санд {', '.join(map(str, law_years))} оны төсвийн хууль бий." if law_years else ""
        return SqlResult(f"{year} оны тохирох төсвийн мөр одоогийн санд алга.{known}",
                         (str(BUDGET_FILE.relative_to(DATA_ROOT.parent)),))
    lines, short = [], []
    for row in rows:
        lines.append(
            f"{row['agency']} — {row['status']} / {row['measure']}: {_format_million(row['amount_100th_mnt'])} "
            f"(эх сурвалжийн огноо: {row['as_of']})."
        )
        short.append(f"{year} оны {row['measure']}: **{_readable(row['amount_100th_mnt'])}** "
                     f"({row['status']}, {row['as_of']}).")
    if status_filter != "тодотголын хөрөнгө оруулалтын хавсралт":
        short.append("Яам болон харьяа байгууллагуудын төсөв нийлээд (сайдын багц).")
    caveats: list[str] = []
    if status_filter == "тодотголын хөрөнгө оруулалтын хавсралт":
        caveats.append("Энэ хавсралт 2026-10-06-ны хэлэлцүүлгийн хувилбар. Яамны багцын 2026 оны санхүүжилт нь "
                       "2026-10-16-нд баталсан тодотгосон хуулийн хөрөнгийн зардалтай таарна.")
    else:
        caveats.append("Энэ дүн Төсвийн ерөнхийлөн захирагчийн нэгтгэсэн багц бөгөөд зөвхөн яамны төв аппаратаар хязгаарлагдахгүй.")
    if status_filter == "тодотгосон хууль":  # until 2026-12-10 our data called the bill's figures the law's
        bill = connection.execute(
            f"SELECT measure, amount_100th_mnt, as_of FROM budget_facts WHERE fiscal_year = ? AND status = ? "
            f"AND measure IN ({placeholders}) ORDER BY source_row", [year, "тодотголын төсөл", *measures],
        ).fetchall()
        if bill:
            caveats.append(
                f"Харьцуулбал: {bill[0]['as_of']}-нд УИХ-д өргөн мэдүүлсэн тодотголын төсөлд "
                + ", ".join(f"{row['measure']} {_format_million(row['amount_100th_mnt'])}" for row in bill)
                + " байсан. Энэ нь батлагдсан хууль биш. Дээрх дүн хүчин төгөлдөр хуулийнх.")
    if status_filter == "төсвийн хязгаар":
        caveats.append("Төсвийн хязгаар нь батлагдсан төсвийн гүйцэтгэл эсвэл батлагдсан төсвийн дүн биш.")
    sources = _citations(rows, BUDGET_FILE, row_label="source_row", title="Төсвийн баримт — {status}, {as_of}")
    return SqlResult("\n".join(lines), sources, tuple(caveats),
                     summary="\n".join(short))


def _investment_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    project_id = re.search(r"УТ\s*\d{10}", question, re.I)
    params: list[object] = []
    where = "record_type = 'project'"
    if project_id:
        where += " AND project_id = ?"
        params.append(re.sub(r"\s+", "", project_id.group(0)).upper())
    elif re.search(r"Сүхбаатар|Онгон|Баруун.?Урт", question, re.I):
        where += " AND (province_or_city LIKE ? OR soum_or_district LIKE ? OR project_name LIKE ?)"
        term = next(
            term
            for term, pattern in (("Сүхбаатар", "Сүхбаатар"), ("Онгон", "Онгон"), ("Баруун-Урт", r"Баруун.?Урт"))
            if re.search(pattern, question, re.I)
        )
        params.extend([f"%{term}%"] * 3)
    elif re.search(r"жагсаалт|ямар\s+төсл|аль\s+төсл", question, re.I):
        pass
    else:
        # A request for an authorized capital appropriation belongs to the enacted budget table.
        return _budget_answer(connection, question)

    rows = connection.execute(
        f"SELECT csv_row, record_type, sector, project_id, project_name, province_or_city, soum_or_district, "
        f"total_cost_100th_mnt, funding_2026_100th_mnt, source_url, source_status FROM investments WHERE {where} ORDER BY csv_row",
        params,
    ).fetchall()
    if not rows:
        return SqlResult("Тохирох төслийн мөр одоогийн санд алга.", (str(INVESTMENT_FILE.relative_to(DATA_ROOT.parent)),))
    lines = [
        f"{row['project_id']} — {row['project_name']} ({row['province_or_city']} {row['soum_or_district']}): "
        f"2026 оны санхүүжилт {_format_million(row['funding_2026_100th_mnt'] or 0)}, "
        f"олон жилийн нийт өртөг {_format_million(row['total_cost_100th_mnt'] or 0)}."
        for row in rows
    ]
    if re.search(r"нийт|нийлбэр|хэдэн төгрөг|sum|total", question, re.I):
        total_funding = sum(int(row["funding_2026_100th_mnt"] or 0) for row in rows)
        total_cost = sum(int(row["total_cost_100th_mnt"] or 0) for row in rows)
        lines = [
            f"Одоогийн жишээ төслийн CSV-д таарсан {len(rows)} төслийн мөрийн санхүүжилтийн нийлбэр "
            f"{_format_million(total_funding)}, олон жилийн нийт өртгийн нийлбэр {_format_million(total_cost)}."
        ]
    return SqlResult(
        "\n".join(lines),
        _citations(rows, INVESTMENT_FILE, row_label="csv_row"),
        ("Энэ CSV нь хавсралтаас уншсан жишээ төслүүдийг агуулдаг. Бүрэн төслийн жагсаалт биш.",),
    )


MINISTER = "Соёл, спорт, аялал жуулчлал, залуучуудын сайд"  # the ministry's budget governor in the law
# "НӨАТ-аас хэд орсон" names a tax without the word "татвар"
_REVENUE_QUESTION = re.compile(r"орлог|бүрдүүл|татвар|төвлөрүүл|НӨАТ|ААНОАТ|ХХОАТ|роялти|нөөц\s+ашигласны",
                               re.IGNORECASE)
_SPENDING_QUESTION = re.compile(r"хувь|эзл|хуваари|хувиар|салбар|юунд|хаашаа|яам|сайд|хамгийн|эрэмб|\bаль\b|зарцуул|соёл|спорт|аялал|залуучу",
                                re.IGNORECASE)


def _percent(part: int, whole: int) -> str:
    return f"{Decimal(part) * 100 / Decimal(whole):.2f}%"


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


_LIST_QUESTION = re.compile(r"хамгийн|эрэмб|бүх|жагсаа|бусад|харьцуул", re.IGNORECASE)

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
    year = int(year_match.group(1)) if year_match else (years[-1] if years else 0)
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
        _, before_rows, _ = _predecessors(connection, year)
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
    year = int(year_match.group(1)) if year_match else (years or revenue_years or [0])[-1]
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
            "SELECT row_no, governor, item, level, amount_100th_mnt, source_url FROM national_budget "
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
        _, before_rows, _ = _predecessors(connection, year)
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
        sources.append(f"[{law} — {other} ({versions[other]}), {articles(cited_other)}-р зүйл]({url})")
    if revenue_source:
        sources.append(revenue_source)
    sources += [source for source in state_sources if source not in sources]
    return SqlResult("\n".join(lines).strip(), tuple(sources), tuple(caveats), summary="\n".join(summary).strip())


# The budget roles are defined in the Budget Law (the owner's glossary rows cite these articles).
BUDGET_LAW_ROLES = "[Төсвийн тухай хууль, 4.1.36–4.1.38 (төсвийн захирагчид)](https://legalinfo.mn/mn/detail/12254)"


def _format_billion(value_100th_mnt: int) -> str:
    amount = Decimal(value_100th_mnt) / 100_000_000_000
    return f"{amount:,.1f} тэрбум төгрөг"


def _governor_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Who manages the ministry's budget by law: the minister as budget governor (ТЕЗ) with the amount
    the state budget law gives the minister (article 6.1), and the heads of the organizations as direct
    managers (ТШЗ). The law in force first, the first-enacted law beside it (CLAUDE.md rule 5)."""
    from .budget_law import AMENDED, ORIGINAL

    rows = connection.execute(
        "SELECT fiscal_year, status, as_of, amount_100th_mnt, source_url FROM national_budget "
        "WHERE article = '6.1' AND governor = ? AND item = '' AND level = 0", (MINISTER,)).fetchall()
    years = sorted({int(row["fiscal_year"]) for row in rows})
    asked = _YEAR.search(question)
    year = int(asked.group(1)) if asked else (years[-1] if years else None)
    text = [f"Хуулиар яамны төсвийг **{MINISTER}** захиран зарцуулна. Сайд нь салбарынхаа **төсвийн ерөнхийлөн "
            "захирагч** (ТЕЗ): төсвийг төлөвлөж, харьяа байгууллагуудад хуваарилж, зарцуулалтад хяналт тавьж, "
            "гүйцэтгэлийг тайлагнана."]
    sources = [BUDGET_LAW_ROLES]
    by_status = {row["status"]: row for row in rows if int(row["fiscal_year"]) == year}
    main = by_status.get(AMENDED) or by_status.get(ORIGINAL)
    if main:
        line = f"{year} онд сайдад {_format_billion(main['amount_100th_mnt'])} батлагдсан ({main['status']}, {main['as_of']}"
        if main["status"] == AMENDED and ORIGINAL in by_status:
            line += f", анх баталсан хуулиар {_format_billion(by_status[ORIGINAL]['amount_100th_mnt'])}"
        text.append(line + ").")
        sources.append(f"[Монгол Улсын {year} оны төсвийн тухай хууль, 6.1-р зүйл]({main['source_url']})")
    elif year is not None:
        text.append(f"{year} оны төсвийн хуулийн мэдээлэл одоогийн санд алга.")
    text.append("Харьяа байгууллага бүрийн дарга (жишээ нь музей, театр, спортын газрын дарга) сайдаас хуваарилсан "
                "өөрийн байгууллагын төсвийг **төсвийн шууд захирагч** (ТШЗ) болж захиран зарцуулж, тайлагнана. "
                "Сайд болон шууд захирагчийн хооронд **төсвийн төвлөрүүлэн захирагч** (ТТЗ) байж болно — жишээ нь "
                "зарим агентлагийн дарга.")
    return SqlResult("\n\n".join(text), tuple(sources))


SHILENDANS_URL = "https://shilendans.gov.mn"
NSO_REVENUE_URL = "https://www2.1212.mn/tables.aspx?TBL_ID=DT_NSO_0800_002V1"


def _span(first: str, last: str) -> str:
    return first if first == last else f"{first} – {last}"


def _coverage_answer(connection: sqlite3.Connection) -> SqlResult:
    """What the database holds: which years of each kind of data, counted from the tables themselves."""
    import json

    from .budget_law import AMENDED, ORIGINAL

    short, lines, sources, older_laws = ["Санд дараах мэдээлэл бий:"], [], [], []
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
    first, last, count, orgs = connection.execute(
        "SELECT MIN(report_month), MAX(report_month), COUNT(*), COUNT(DISTINCT org_id) FROM transactions").fetchone()
    if count:
        line = (f"- **Шилэн дансны төлбөр** (маягт 1116): {_span(first, last)}, {orgs} байгууллагын {count:,} гүйлгээ "
                "(5 саяас дээш, цалингүй)")
        short.append(line + ".")
        lines.append(line + ".")
        sources.append(f"[Шилэн данс, маягт 1116]({SHILENDANS_URL})")
    first, last, orgs = connection.execute(
        "SELECT MIN(year), MAX(year), COUNT(DISTINCT org_id) FROM budget_execution").fetchone()
    if first:
        lines.append(f"- **Төсвийн гүйцэтгэл** (Шилэн данс, маягт 1590): {_span(str(first), str(last))}, {orgs} байгууллага.")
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
        return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга.", ())
    note = "Эдгээрээс өөр он, өөр төрлийн мэдээлэл (жишээ нь 2022 оны төлбөр) одоогийн санд алга."
    short.append(note)
    return SqlResult("\n".join(["Санд байгаа мэдээлэл:", *lines]), tuple(sources + older_laws),
                     ("Он бүрийн хамрах хүрээг хүснэгтүүдээс шууд тоолов.",), summary="\n".join(short))


# --- Approved budget vs execution (form 1590) -------------------------------------------------------------
# Owner, 2026-12-11: a citizen asked "Төсөв хэмнэсэн үү, хэтрүүлсэн үү?" and got the budget alone.
EXECUTION_SOURCE = f"[Шилэн данс, маягт 1590 — төсвийн гүйцэтгэл]({SHILENDANS_URL})"
_LOWEST = re.compile(r"хамгийн\s+бага", re.IGNORECASE)
_HIGHEST = re.compile(r"хамгийн\s+их", re.IGNORECASE)
# "хамгийн бага төсөв авсан", "хамгийн их төсөвтэй": the size of the budget, not how much of it was spent
_BY_SIZE = re.compile(r"хамгийн\s+(?:бага|их)\s+(?:\w+\s+)?төс(?:ө|в)", re.IGNORECASE)
_CENTRAL = re.compile(r"төв\s+аппарат", re.IGNORECASE)
_LISTED = 5


@dataclass
class OrgExecution:
    """One organization's year in form 1590: the approved yearly budget and what was spent of it."""
    org_id: int
    name: str
    report_month: str  # the newest report of the year; amounts are cumulative to this month
    source_url: str
    approved: int = 0
    executed: int = 0
    summed_accounts: int = 0  # accounts without a "НИЙТ ЗАРЛАГА" line: their spending lines were added
    skipped_accounts: int = 0  # no total line, and the lines do not add up (or are negative): left out

    @property
    def share(self) -> Decimal | None:
        return Decimal(self.executed) * 100 / Decimal(self.approved) if self.approved > 0 else None


def execution_by_org(connection: sqlite3.Connection, year: int) -> list[OrgExecution]:
    """Each organization's approved budget and execution in `year` (form 1590, the newest report of the
    year, all its treasury accounts): per account its own "НИЙТ ЗАРЛАГА" line (expenditure, salaries
    included, loans not), or, when the account has none, the sum of its spending lines (codes 21.., 22..).
    An account without a total whose lines do not add up (`account_check` "mismatch") or sum below zero is
    left out and counted in `skipped_accounts` (e.g. a 2025 report whose funding lines are negative).
    Organizations with a report but nothing usable are returned too, with zero amounts."""
    from .completeness import SPENDING_PREFIXES

    orgs: dict[int, OrgExecution] = {}
    accounts: dict[tuple[int, str], dict] = {}
    for row in connection.execute(
        "SELECT e.org_id, o.org_name, e.report_month, e.account, e.account_check, e.econ_code, e.econ_name, e.is_detail, "
        "e.approved_year_100th_mnt AS approved, e.executed_100th_mnt AS executed, e.source_url "
        "FROM budget_execution e LEFT JOIN organizations o ON o.org_id = e.org_id "
        "WHERE e.year = ? ORDER BY e.org_id, e.account, e.line_no", (year,)):
        org = int(row["org_id"])
        orgs.setdefault(org, OrgExecution(org, row["org_name"] or str(org), row["report_month"], row["source_url"]))
        account = accounts.setdefault((org, row["account"]), {"total": None, "lines": [0, 0], "check": row["account_check"]})
        if (row["econ_name"] or "").strip().upper() == "НИЙТ ЗАРЛАГА":
            if account["total"] is None:  # some reports list every line twice
                account["total"] = (int(row["approved"]), int(row["executed"]))
        elif row["is_detail"] and (row["econ_code"] or "").startswith(SPENDING_PREFIXES):
            account["lines"][0] += int(row["approved"])
            account["lines"][1] += int(row["executed"])
    for (org, _), account in accounts.items():
        approved, executed = account["total"] or account["lines"]
        if account["total"] is None:
            if not (approved or executed):
                continue
            if account["check"] == "mismatch" or approved < 0 or executed < 0:
                orgs[org].skipped_accounts += 1
                continue
            orgs[org].summed_accounts += 1
        orgs[org].approved += approved
        orgs[org].executed += executed
    return list(orgs.values())


def _percent_of(item: OrgExecution) -> str:
    return f"{item.share:.1f}%" if item.share is not None else "батлагдсан төсөвгүй"


def _execution_source(item: OrgExecution) -> str:
    return f"[{item.name} — Шилэн дансны {item.report_month} төсвийн гүйцэтгэлийн тайлан (маягт 1590)]({item.source_url})"


def _execution_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """Approved budget vs execution from form 1590: the whole portfolio (or one named organization), how
    much was not spent or spent over, the organizations with the lowest (or highest) execution; the budget
    law's figure beside it, never merged (rule 5): form 1590 covers only the organizations' own accounts."""
    from .budget_law import AMENDED, ORIGINAL

    newest = dict(connection.execute("SELECT year, MAX(report_month) FROM budget_execution GROUP BY year").fetchall())
    asked = _YEAR.search(question)
    full_years = [int(year) for year, month in newest.items() if str(month).endswith("-12")]
    year = int(asked.group(1)) if asked else (max(full_years) if full_years else max(newest, default=0))
    if year not in newest:
        held = ", ".join(str(y) for y in sorted(newest))
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга: {year} оны төсвийн гүйцэтгэлийн тайлан "
                         f"(маягт 1590) санд байхгүй." + (f" Санд {held} оных бий." if held else ""), (EXECUTION_SOURCE,))
    last = str(newest[year])
    full_year = last.endswith("-12")
    period = f"{year} онд" if full_year else f"{year} оны 1–{int(last[5:])} сард"
    every = execution_by_org(connection, year)
    items = [item for item in every if item.approved or item.executed]
    current = [item for item in items if item.report_month == last]  # an older newest report covers fewer months
    # A report whose execution column is all zero (e.g. 2026: two organizations) would lead every "lowest"
    # list; it stays in the totals as published and is named instead.
    zero = [item for item in items if item.approved > 0 and item.executed == 0]
    ranked = sorted((item for item in current if item.share is not None and item not in zero),
                    key=lambda item: item.share)

    _, payer = _match_parties(connection, question)
    if payer and payer[0] == MINISTRY_ID and not _CENTRAL.search(question):
        payer = None  # "яамны төсвийн гүйцэтгэл" is the whole portfolio, as the budget law's "яамны төсөв"
    caveats = ["Шилэн дансны маягт 1590-ийн «Батлагдсан төсөв жилээр» ба «Батлагдсан төсвийн гүйцэтгэл (өссөн "
               "дүнгээр)» баганаас, байгууллагын бүх дансны «НИЙТ ЗАРЛАГА» мөрөөр тооцов. Цалин орсон, зээл ороогүй."]
    if not full_year:
        caveats.append(f"{year} оны {int(last[5:])}-р сар хүртэлх гүйцэтгэлийг жилийн төсөвтэй харьцуулсан тул жилийн "
                       "эцсийн дүн биш.")
    skipped = [item for item in every if item.skipped_accounts]
    if payer:
        return _org_execution(payer, every, ranked, year, period, caveats)

    approved = sum(item.approved for item in items)
    executed = sum(item.executed for item in items)
    share = Decimal(executed) * 100 / Decimal(approved) if approved else Decimal(0)
    short = [f"{period} яамны багцын {len(items)} байгууллагын төсвийн гүйцэтгэл (Шилэн данс, маягт 1590):",
             f"- Батлагдсан төсөв: **{_readable(approved)}**",
             f"- Зарцуулсан (гүйцэтгэл): **{_readable(executed)}**, {share:.1f}%"]
    if executed <= approved:
        short.append(f"- Зарцуулагдаагүй: **{_readable(approved - executed)}**. Нийтдээ төсвөө хэтрүүлээгүй.")
    else:
        short.append(f"- Батлагдсан төсвөөс **{_readable(executed - approved)}** илүү зарцуулсан.")
    short.append("")  # a blank line ends a list: Markdown would pull the next line into its last item
    over = [item for item in items if item.executed > item.approved]
    if over:
        names = ", ".join(item.name for item in over[:3]) + (" …" if len(over) > 3 else "")
        short.append(f"ℹ {len(over)} байгууллага батлагдсан төсвөөсөө их зарцуулсан ({names}). Шалтгааныг тайлан "
                     "заадаггүй.")
    if executed < approved:
        short.append("Зарцуулагдаагүй мөнгө нь хэмнэлт ч, хийгдээгүй ажил ч байж болно. Тайлан шалтгааныг заадаггүй.")

    highest = bool(_HIGHEST.search(question)) and not _LOWEST.search(question)
    by_share = list(reversed(ranked)) if highest else ranked
    listed = by_share[:_LISTED]
    short += ["", f"Гүйцэтгэл хамгийн {'их' if highest else 'бага'} хувьтай:"]
    short += [f"{i}. {item.name}: {_percent_of(item)}" for i, item in enumerate(listed, 1)]
    if _BY_SIZE.search(question):
        largest = bool(re.search(r"хамгийн\s+их\s+(?:\w+\s+)?төс(?:ө|в)", question, re.IGNORECASE))
        by_size = sorted(current, key=lambda item: item.approved, reverse=largest)[:_LISTED]
        short += ["", f"Хамгийн {'их' if largest else 'бага'} төсөвтэй:"]
        short += [f"{i}. {item.name}: {_readable(item.approved)}, гүйцэтгэл {_percent_of(item)}"
                  for i, item in enumerate(by_size, 1)]
        listed += [item for item in by_size if item not in listed]

    sources = [EXECUTION_SOURCE]
    laws = ministry_law_by_year(connection).get(year, {})
    status = AMENDED if AMENDED in laws else ORIGINAL if ORIGINAL in laws else ""
    if status and "" in laws[status]["items"]:
        short += ["", f"ℹ Харьцуулахад хуулиар яамны багцын {year} оны төсөв {_readable(laws[status]['items'][''])} "
                     f"({status}, {laws[status]['as_of']}). Маягт 1590 нь зөвхөн эдгээр байгууллагын өөрийн дансны "
                     "гүйцэтгэл тул хоёрыг нэгтгэхгүй."]
        sources.append(_law_citation(year, laws[status], status))
    sources += [_execution_source(item) for item in listed]

    lines = [f"{period}: батлагдсан төсөв {_format_million(approved)}, гүйцэтгэл {_format_million(executed)} "
             f"({share:.1f}%), зөрүү {_format_million(approved - executed)}.",
             f"Байгууллага бүрээр, гүйцэтгэлийн хувиар өсөхөөр ({len(items)}):"]
    ordered = ranked + [item for item in items if item not in ranked]
    for i, item in enumerate(ordered, 1):
        line = (f"{i}. {item.name}: батлагдсан {_format_million(item.approved)}, гүйцэтгэл "
                f"{_format_million(item.executed)} ({_percent_of(item)})")
        if item.report_month != last:
            line += f", ℹ хамгийн сүүлийн тайлан нь {item.report_month}"
        if item in zero:
            line += ", ℹ гүйцэтгэлийг 0 гэж тайлагнасан"
        lines.append(line)
    summed = sum(item.summed_accounts for item in items)
    if summed:
        caveats.append(f"{summed} дансанд «НИЙТ ЗАРЛАГА» мөр байхгүй тул зардлын мөрүүдийг нь нэмж тооцов.")
    if zero:
        caveats.append(f"{len(zero)} байгууллага гүйцэтгэлийг 0 гэж тайлагнасан тул эрэмбэд оруулаагүй (тайлангийн "
                       "алдаа байж болно): " + ", ".join(item.name for item in zero) + ".")
    if skipped:
        caveats.append(f"{sum(item.skipped_accounts for item in skipped)} дансны мөрүүд нийлбэртэйгээ таарахгүй (эсвэл "
                       "сөрөг дүнтэй) тул тооцоонд оруулаагүй: " + ", ".join(item.name for item in skipped) + ".")
    behind = [item for item in items if item.report_month != last]
    if behind:
        caveats.append(f"{len(behind)} байгууллагын {year} оны хамгийн сүүлийн тайлан {last}-аас өмнөх сарынх тул "
                       "эрэмбэд оруулаагүй: " + ", ".join(f"{item.name} ({item.report_month})" for item in behind) + ".")
    reported = {item.org_id for item in every}
    absent = [name for org, name in connection.execute("SELECT org_id, org_name FROM organizations ORDER BY org_name")
              if int(org) not in reported]
    if absent:
        caveats.append(f"{len(absent)} байгууллагын {year} оны маягт 1590 санд алга: " + ", ".join(absent[:5])
                       + (" …" if len(absent) > 5 else "") + ".")
    return SqlResult("\n".join(lines), tuple(sources), tuple(caveats), summary="\n".join(short))


def _org_execution(payer: tuple[int, str], every: list[OrgExecution], ranked: list[OrgExecution], year: int,
                   period: str, caveats: list[str]) -> SqlResult:
    """One named organization's approved budget and execution, and its place among the portfolio."""
    item = next((entry for entry in every if entry.org_id == payer[0]), None)
    if item is None:
        return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга: {payer[1]}, {year} оны төсвийн гүйцэтгэлийн "
                         "тайлан (маягт 1590).", (EXECUTION_SOURCE,), tuple(caveats))
    if not (item.approved or item.executed):
        return SqlResult(f"{item.name}: {year} оны төсвийн гүйцэтгэлийн тайлан (маягт 1590) санд бий, гэхдээ мөрүүд нь "
                         "өөрийн нийлбэртэйгээ таарахгүй (эсвэл сөрөг дүнтэй) тул тооцоолоогүй. Эх тайланг шалгана уу.",
                         (_execution_source(item), EXECUTION_SOURCE), tuple(caveats))
    if item.skipped_accounts:
        caveats.append(f"{item.skipped_accounts} дансны мөрүүд нийлбэртэйгээ таарахгүй (эсвэл сөрөг дүнтэй) тул "
                       "тооцоонд оруулаагүй.")
    short = [f"{period} {item.name} (Шилэн данс, маягт 1590):",
             f"- Батлагдсан төсөв: **{_readable(item.approved)}**",
             f"- Зарцуулсан (гүйцэтгэл): **{_readable(item.executed)}**, {_percent_of(item)}"]
    if item.approved > 0 and item.executed == 0:
        short += ["", "ℹ Гүйцэтгэлийг 0 гэж тайлагнасан, тайлангийн алдаа байж болно. Эх тайланг шалгана уу."]
    elif item.executed <= item.approved:
        short.append(f"- Зарцуулагдаагүй: **{_readable(item.approved - item.executed)}**. Төсвөө хэтрүүлээгүй.")
    else:
        short.append(f"- Батлагдсан төсвөөс **{_readable(item.executed - item.approved)}** илүү зарцуулсан. "
                     "Шалтгааныг тайлан заадаггүй.")
    if item in ranked:
        short += ["", f"Яамны багцын {len(ranked)} байгууллагаас гүйцэтгэлийн хувиар доороосоо {ranked.index(item) + 1}-т."]
    elif item.executed:
        caveats.append(f"Хамгийн сүүлийн тайлан нь {item.report_month} тул бусадтай эрэмбэлээгүй.")
    if item.summed_accounts:
        caveats.append(f"{item.summed_accounts} дансанд «НИЙТ ЗАРЛАГА» мөр байхгүй тул зардлын мөрүүдийг нь нэмж тооцов.")
    text = (f"{period} {item.name}: батлагдсан төсөв {_format_million(item.approved)}, гүйцэтгэл "
            f"{_format_million(item.executed)} ({_percent_of(item)}), тайлан {item.report_month}.")
    return SqlResult(text, (_execution_source(item), EXECUTION_SOURCE), tuple(caveats), summary="\n".join(short))


def template_of(connection: sqlite3.Connection, dataset: str, question: str) -> str:
    """Which template `answer_sql` uses for the question, by the names of question_types.TOPICS (for the
    anonymous counts in usage.py; the same tests as the templates themselves)."""
    if dataset in {"coverage", "governor", "revenue_sources", "salary"}:
        return dataset
    if dataset == "execution":
        return "budget_execution"
    if dataset in {"budget", "investment"}:
        years_named = set(_YEAR.findall(question))
        many = len(years_named) >= 2 or (not years_named and _MANY_YEARS.search(question)
                                         and not re.search(r"тодотг|анх\s+батал", question, re.I))
        return "ministry_budget_by_year" if many else "ministry_budget"
    if dataset == "national":
        from .routing import mentions_ministry

        if mentions_ministry(question) and re.search(r"хувь|эзэл|эзл", question, re.I):
            return "ministry_share"
        return "national_revenue" if _REVENUE_QUESTION.search(question) else "national_budget"
    if dataset == "transactions":
        if re.search(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", question, re.I):
            return "top_recipients"
        if any(pattern.search(question) for pattern in _NON_SPENDING_QUESTIONS.values()):
            return "balance_returns"
        recipient, _ = _match_parties(connection, question)
        return "payments_to" if recipient else "payments_total"
    return "none"


def answer_sql(connection: sqlite3.Connection, dataset: str, question: str) -> SqlResult:
    if dataset == "coverage":
        return _coverage_answer(connection)
    if dataset == "governor":
        return _governor_answer(connection, question)
    if dataset == "execution":
        return _execution_answer(connection, question)
    if dataset == "salary":
        from .salary import salary_answer  # salary.py uses this module's helpers

        return salary_answer(connection, question)
    if dataset == "transactions":
        return _transaction_answer(connection, question)
    if dataset == "national":
        return _national_answer(connection, question)
    if dataset == "revenue_sources":
        return _revenue_sources_answer(connection, question)
    if dataset == "budget":
        return _budget_answer(connection, question)
    if dataset == "investment":
        return _investment_answer(connection, question)
    return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга.", ())
