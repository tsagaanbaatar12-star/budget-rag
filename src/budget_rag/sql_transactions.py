"""Shilendans payments (form 1116), rankings, reporting gaps and monthly sources."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from decimal import Decimal

from .ingestion import is_financing_received, is_repayable_loan
from .months import missing_months
from .privacy import display_name, payment_description
from .recipients import company_candidates, company_marker, named_payment, payment_names
from .verification import PaymentClaim
from .sql_common import PaymentRanking, PaymentScope, SqlResult, _PORTFOLIO, _YEAR, _format_mnt, _match_parties, _readable

MAX_SOURCE_MONTHS = 12  # longer periods list the first 12 monthly reports, then a count
# Where "no data" answers point: the public source, never a local path (the web app runs on a server).
TRANSACTION_SOURCE = "[Шилэн данс, маягт 1116](https://shilendans.gov.mn)"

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
    "balance_return": re.compile(
        r"үлдэгд\w*\s+(?:\S+\s+)?(?:буцаа|төвлөрүүл)|буцаасан\s+үлдэгд"
        r"|(?:ашиглаагүй|зарцуулаагүй)\s+мөнг\w*\s+(?:төсөвт\s+|төрийн\s+санд\s+)?буцаа", re.I),
    "own_transfer": re.compile(r"данс\w*\s+хооронд|өөрийн\s+данс", re.IGNORECASE),
    "revenue_transfer": re.compile(r"орлог\w*\s+(?:\S+\s+)?төвлөрүүл", re.IGNORECASE),
}


_CATEGORY_REQUEST = re.compile(
    r"зардлын\s+ангилал|ямар\s+зардл|(?:топ|хамгийн\s+(?:их|өндөр)(?:\s+дүнтэй)?)\s+[\w]+\s+зард",
    re.I,
)
_TOP_CATEGORIES = re.compile(
    r"(?:топ|хамгийн\s+(?:их|өндөр)(?:\s+дүнтэй)?)\s+(?:эхний\s+)?"
    r"(?P<count>[1-9]\d?\b|нэг|хоёр|гур(?:ав|в)|дөр(?:өв|в)|тав|зургаа|долоо|найм|ес|арав)",
    re.I,
)
_COUNT_WORDS = {"нэг": 1, "хоёр": 2, "гурав": 3, "гурв": 3, "дөрөв": 4, "дөрв": 4,
                "тав": 5, "зургаа": 6, "долоо": 7, "найм": 8, "ес": 9, "арав": 10}


_RANK = re.compile(r"хамгийн\s+(?:их|өндөр)|эрэмб|\b(?:топ|top|rank)\b", re.I)
_RECIPIENT_RANK = re.compile(
    r"хүлээн\s+ав|\bхэнд\b|(?:аль|ямар)\s+(?:байгууллагад|компанид|нийлүүлэгчид)|"
    r"(?:аль|ямар)\s+(?:байгууллага|компани|нийлүүлэгч)\s+(?:авсан|мөнгө\s+авсан)",
    re.I,
)
_PURPOSE = re.compile(
    r"\bюунд\b|ямар\s+(?:зардл|зорилго|арга\s+хэмжээ|үйл\s+ажиллагаа)|"
    r"зардлын\s+ангилал|үйл\s+ажиллагаа|арга\s+хэмжээ|төсл",
    re.I,
)
_PROJECT_OR_EVENT = re.compile(r"үйл\s+ажиллагаа|арга\s+хэмжээ|төсл", re.I)
_SPENT = re.compile(r"зарцуул|төлсөн|төлбөр|шилжүүлсэн|шилэн\s+данс", re.I)
_PAYMENT_WORDS = re.compile(r"төлсөн|төлбөр|шилжүүлсэн|шилэн\s+данс", re.I)


def payment_rank_dimension(question: str) -> str:
    if not _RANK.search(question):
        return ""
    if _RECIPIENT_RANK.search(question):
        return "recipient"
    if _PURPOSE.search(question) and (_PAYMENT_WORDS.search(question)
                                     or _PROJECT_OR_EVENT.search(question) and _SPENT.search(question)):
        return "category"
    return ""


def spending_category_limit(question: str) -> int | None:
    """The number of spending categories requested for a Shilendans payer."""
    dimension = payment_rank_dimension(question)
    if dimension == "recipient":
        return None
    match = _TOP_CATEGORIES.search(question)
    if match and (dimension == "category" or
                  re.search(r"шилэн\s+данс", question, re.I) and _CATEGORY_REQUEST.search(question)):
        count = match["count"].casefold()
        return int(count) if count.isdecimal() else _COUNT_WORDS.get(count)
    return 10 if dimension == "category" else None


def is_reported_rent_question(question: str) -> bool:
    return bool(re.search(r"шилэн\s+данс", question, re.I)
                and re.search(r"байр\w*\s+түрээс", question, re.I)
                and re.search(r"хэд|дүн|нийлбэр|аль\s+сар", question, re.I))


# "12-р сард", "12 дугаар сарын", "3-р сар": a month by its number
MONTH = re.compile(r"(?<!\d)(\d{1,2})\s*-?\s*(?:р|дугаар|дүгээр|дахь)\s+сар", re.IGNORECASE)


def is_reported_balance_return_question(question: str) -> bool:
    return bool(_NON_SPENDING_QUESTIONS["balance_return"].search(question)
                and re.search(r"хэд|дүн|буцаасан\s+уу|төвлөрүүлсэн\s+үү", question, re.I))


def _has_named_recipient(question: str) -> bool:
    return bool(re.search(r"компан|байгууллаг|газарт|театр|музей|номын\s+сан|хэнд|хүлээн\s+авагч", question, re.I))


def _transaction_answer(connection: sqlite3.Connection, question: str, *,
                        breakdown: tuple[PaymentScope, str] | None = None) -> SqlResult:
    years = [int(match) for match in _YEAR.findall(question)]
    count_requested = bool(re.search(r"хэдэн\s+гүйлгээ|гүйлгээний\s+тоо|тоо\s+хэд", question, re.I))
    total_requested = bool(re.search(
        r"хэд(?:эн)?\s+(?:төгрөг|сая|тэрбум)\b(?!\s+тутам)|нийлбэр|нийт\s+(?:мөнгөн\s+)?дүн", question, re.I,
    ))
    count_and_total = count_requested and total_requested
    count_only = count_requested and not total_requested
    if count_and_total and len(set(years)) > 1:
        return SqlResult("Тайлагнасан төлбөрийн тоо, нийлбэрийг аль оноор харуулах вэ? Нэг оныг бичнэ үү.",
                         (TRANSACTION_SOURCE,))
    saved_scope, saved_recipient = breakdown if breakdown else (None, None)
    year = saved_scope.year if saved_scope else (years[0] if years else None)
    available = sorted(row[0] for row in connection.execute("SELECT DISTINCT report_month FROM transactions"))
    if not available:
        return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга. Гүйлгээний мэдээлэл байхгүй.", (TRANSACTION_SOURCE,))
    if year is not None and not any(month.startswith(f"{year}-") for month in available):
        return SqlResult(
            f"Энэ талаарх мэдээлэл одоогийн санд алга. {year} оны гүйлгээний мэдээлэл байхгүй. "
            f"Санд {available[0]} – {available[-1]} хугацааны гүйлгээ байна.",
            (TRANSACTION_SOURCE,),
        )
    period = f"{year} оны" if year else f"{available[0]} – {available[-1]} хугацааны"
    # "Яам 2025 оны 12-р сард хэд төлсөн бэ?" (owner's test question, 2026-12-14) got the whole year: one month
    # named -> that month's report (without a year: that month of every year).
    month_asked = MONTH.search(question)
    month = saved_scope.month if saved_scope else (
        int(month_asked[1]) if month_asked and 1 <= int(month_asked[1]) <= 12 else None)
    if month:
        period = f"{year} оны {month}-р сарын" if year else f"жил бүрийн {month}-р сарын"
        wanted = f"{year}-{month:02d}" if year else None
        if wanted and wanted not in available:
            return SqlResult(f"Энэ талаарх мэдээлэл одоогийн санд алга. {wanted} сарын гүйлгээ санд байхгүй. Санд "
                             f"{available[0]} – {available[-1]} хугацааных бий.", (TRANSACTION_SOURCE,))
    recipient, payer = (saved_recipient, saved_scope.payer) if saved_scope else _match_parties(connection, question)
    if not breakdown and named_payment(question) and not payment_rank_dimension(question):
        choices = company_candidates(connection, question)
        if len(choices) > 1 or not choices and (company_marker(question) or not recipient):
            return SqlResult("Хүлээн авагчийн бүтэн нэрийг тодруулна уу. " + ", ".join(choices),
                             (TRANSACTION_SOURCE,))
        if choices:
            recipient = next(iter(choices))
    category_limit = spending_category_limit(question)
    rent = saved_scope.rent if saved_scope else is_reported_rent_question(question)
    if rent and not payer:
        return SqlResult("Аль байгууллагын байрны түрээсийг асууж байна вэ? Байгууллагын нэрийг бичээрэй.", ())
    if category_limit is not None and recipient:
        return SqlResult("Зардлын ангиллаар эрэмбэлэх төлөгч байгууллагаа бичнэ үү.", (TRANSACTION_SOURCE,))
    rank_question = (category_limit is not None or payment_rank_dimension(question) == "recipient"
                     or re.search(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", question, re.I))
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
    params: list[object] = [(f"{year}-" if year else "%-") + (f"{month:02d}" if month else "%")]
    recipient_label = ""
    if recipient:
        identity = connection.execute(
            "SELECT recipient_id FROM transactions WHERE recipient_canonical = ? "
            "ORDER BY (report_month LIKE ?) DESC, (recipient_id LIKE 'person:%') DESC, recipient_id DESC LIMIT 1",
            (recipient, params[0]),
        ).fetchone()
        recipient_label = display_name(recipient, identity[0] if identity else "")
        names = payment_names(connection, recipient, year, month)
        if not names:
            return SqlResult("Ижил нэртэй хэд хэдэн регистр байна. Хүлээн авагчийн регистрийг нягтална уу.",
                             (TRANSACTION_SOURCE,))
        scope_where += " AND recipient_canonical IN (" + ",".join("?" for _ in names) + ")"
        params.extend(names)
    if payer:
        scope_where += " AND org_id = ?"
        params.append(payer[0])
    if rent:
        scope_where += " AND (econ_code = ? OR econ_name = ?)"
        params += ["210304", "210304"]
    # Counted rows: everything except copies judged to be duplicates (see ingestion.mark_duplicates).
    # Amounts that may be wrong at the source are counted as published and named (owner, 2026-12-09).
    # Balance returns and transfers are not spending: counted only when the question asks about them.
    # `asked` is one of our own keys, so it is safe inside the SQL text.
    asked = saved_scope.kind if saved_scope else next(
        (kind for kind, pattern in _NON_SPENDING_QUESTIONS.items() if pattern.search(question)), "")
    ranking = None
    counted_where = scope_where + " AND duplicate_of IS NULL"
    where = counted_where + f" AND non_spending = '{asked}'"
    matched = connection.execute(
        f"SELECT csv_row, report_month, source_row_no, amount_100th_mnt, recipient_name, recipient_id, source_url, "
        f"date_month_mismatch, late_payment_for, org_id, org_name, internal_transfer, econ_code, econ_name, "
        f"transaction_description, transaction_date, date_blank FROM transactions WHERE {where} ORDER BY report_month, org_id, csv_row",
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
            subject += f" {recipient_label} хүлээн авагчийн"
        if rent:
            return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", (TRANSACTION_SOURCE,))
        what = _NON_SPENDING_NOUNS.get(asked, "гүйлгээний")
        note = _missing_reports_note(connection, available, year, payer[0]) if payer else ""
        missing = "Энэ талаарх мэдээлэл одоогийн санд алга" if breakdown else f"{subject} {what} мэдээлэл одоогийн санд алга"
        return SqlResult(f"{missing}." + (f" {note}" if note else ""),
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
    scope = f"{period} Шилэн дансны {len(matched)} гүйлгээний"
    if recipient:
        scope += f" {recipient_label} хүлээн авагчийн"
    if asked:
        text = (f"{period} {NON_SPENDING_LABELS[asked]}: {len(matched)} гүйлгээ, нийт {_format_mnt(total)}.\n"
                + _by_org_year(matched, top=15))
    elif count_only:
        text = f"{scope} бүртгэлд давхардсан байж болзошгүй мөрийг хасаад {len(matched)} гүйлгээ байна."
    elif count_and_total:
        text = f"{period} Шилэн дансанд тайлагнасан **{len(matched)} гүйлгээ**, нийт **{_format_mnt(total)}**."
    elif amount_question:
        avg_100th_mnt = Decimal(total) / len(matched)  # _format_mnt converts hundredths to MNT
        text = f"{scope} нэг гүйлгээний дундаж дүн {_format_mnt(avg_100th_mnt)} байна."
    elif category_limit is not None:
        ranking = PaymentRanking(PaymentScope(year, month, payer, asked, rent))
        text, short, ranked_sources = _rank_spending_categories(
            connection, matched, payer[1] if payer else "Яамны багц", period, category_limit, doubtful, financing, loans,
        )
        if _PROJECT_OR_EVENT.search(question):
            explanation = ("**Төсөл, арга хэмжээ тус бүрийн зарцуулалт** · Энэ талаарх мэдээлэл одоогийн санд алга. "
                           "Доорх дүнг бүртгэсэн зардлын ангиллаар харуулав.")
            short.insert(1, explanation)
            text += "\n\n" + explanation
    elif rank_question and not recipient:
        grouped = connection.execute(
            f"SELECT recipient_canonical, SUM(amount_100th_mnt) AS amount, COUNT(*) AS n, "
            f"MAX(internal_transfer) AS internal, GROUP_CONCAT(csv_row) AS csv_rows, "
            f"CASE WHEN MAX(recipient_id LIKE 'person:%') THEN 'person:hidden' ELSE MAX(recipient_id) END AS recipient_id "
            f"FROM transactions WHERE {where} GROUP BY recipient_canonical ORDER BY amount DESC, recipient_canonical LIMIT 10",
            params,
        ).fetchall()
        ranking = PaymentRanking(PaymentScope(year, month, payer, asked, rent),
                                 tuple(row["recipient_canonical"] for row in grouped))
        # "яамнаас ..." ranks only that payer's payments; outside the brackets, since names contain commas
        paid_by = f" — төлөгч нь {payer[1]}" if payer else ""
        lines = [f"{period} хамгийн их мөнгө хүлээн авсан 10{paid_by} (давхардсан байж болзошгүй мөрийг хассан):"]
        lines.extend(
            f"{i}. {display_name(row['recipient_canonical'], row['recipient_id'])}{' (яамны багцын байгууллага)' if row['internal'] else ''}"
            f" — {_format_mnt(row['amount'])} ({row['n']} мөр)" + _marks(row["csv_rows"], doubtful, financing, loans)
            for i, row in enumerate(grouped, 1)
        )
        text = "\n".join(lines)
        short = [lines[0]]
        for i, row in enumerate(grouped, 1):
            marks = _marks(row["csv_rows"], doubtful, financing, loans)
            sign = " ⚠" if "⚠" in marks else " ℹ" if "ℹ" in marks else ""
            short.append(f"{i}. {display_name(row['recipient_canonical'], row['recipient_id'])}{' (яамны багцын байгууллага)' if row['internal'] else ''}"
                         f" — {_readable(row['amount'])}{sign}")
        if any(line.endswith(("⚠", "ℹ")) for line in short):
            short.append("⚠ / ℹ тэмдгийн учрыг «Дэлгэрэнгүй» хэсгээс харна уу.")
    else:
        text = f"{scope} нийлбэр нь {_format_mnt(total)} байна."
    if not count_only and not (rank_question and not recipient):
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
        amount = _format_mnt(total) if asked == "balance_return" and payer else _readable(total)
        short = [f"{period} {NON_SPENDING_LABELS[asked]}: {len(matched)} гүйлгээ, нийт {amount}."]
    elif count_requested:
        short = [text.split("\n", 1)[0]]
    elif amount_question:
        short = [f"{scope} нэг гүйлгээний дундаж дүн {_readable(Decimal(total) / len(matched))} байна."]
    elif not (rank_question and not recipient):
        short = [f"{scope} нийлбэр нь {_readable(total)} байна."]
    unsure = flagged + financing + loans
    if rent and not (breakdown or asked or count_requested or amount_question or rank_question):
        monthly: dict[str, int] = defaultdict(int)
        for row in matched:
            monthly[row["report_month"]] += int(row["amount_100th_mnt"])
        heading = (f"{period} {payer[1]} · Шилэн дансанд тайлагнасан байрны түрээс "
                   f"**{_format_mnt(total)}** ({len(matched)} гүйлгээ).")
        by_month = "\n".join(f"- {month} — {_format_mnt(amount)}" for month, amount in monthly.items())
        short = [heading, "Тайлангийн сарууд — " + ", ".join(monthly) + "."]
        text = heading + "\n\n**Сарын тайлангаар**\n\n" + by_month + "\n\n" + text
    if unsure and not count_only and not (rank_question and not recipient):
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

    if ranking:
        last_month = max(row["report_month"] for row in matched)
        short.insert(1, f"Хамарсан тайлангийн сүүлийн сар · {last_month}")
    if breakdown:
        short.extend(("", "**Төлбөрийн тайлбар**", ""))
        short.extend(_breakdown_line(row, show_payer=payer is None) for row in matched)

    if recipient and identity and identity[0].isdigit() and any(company_marker(n) for n in names):
        conflicts = connection.execute(
            "SELECT * FROM transactions WHERE recipient_id = ? AND recipient_canonical NOT IN (" +
            ",".join("?" for _ in names) + ") AND report_month LIKE ? AND duplicate_of IS NULL "
            "AND non_spending = ? AND (? IS NULL OR org_id = ?) "
            "AND (? = 0 OR econ_code = '210304' OR econ_name = '210304') ORDER BY report_month, csv_row",
            (identity[0], *names, params[0], asked, payer and payer[0], payer and payer[0], int(rent))).fetchall()
        if conflicts:
            from .payment_evidence import linked_documents, load_documents, payments

            records = {r.csv_row: r for r in payments(connection, tuple(row["csv_row"] for row in conflicts))}
            short.extend(("", "**Нягтлах** · Ижил регистртэй ч нэр зөрсөн тул нийлбэрт оруулаагүй.", ""))
            for row in conflicts:
                record = records[row["csv_row"]]
                short.append(_breakdown_line(row, show_payer=True) + " · " +
                             display_name(row["recipient_name"], row["recipient_id"]))
                for doc in linked_documents(record, load_documents()):
                    if doc.payment_key and doc.status == "review":
                        short.append(f"  - {doc.statement} {doc.citation}")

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
    spellings = sorted({display_name(row["recipient_name"], row["recipient_id"]) for row in matched})
    if recipient and len(spellings) > 1:
        caveats.append(
            f"Эх сурвалжид энэ хүлээн авагчийг {len(spellings)} янзаар бичсэн ({', '.join(spellings)}). "
            "Нэг байгууллага гэж нэгтгэж тооцов."
        )
    sources = (ranked_sources if category_limit is not None and not (asked or count_requested or amount_question)
               else _monthly_sources(matched, named_orgs=len(payers) > 1))
    claim = None
    if asked or count_and_total or not (count_only or amount_question or category_limit is not None
                                        or rank_question and not recipient):
        claim = PaymentClaim(year, month, payer[0] if payer else None, recipient, asked, rent,
                             tuple(row["csv_row"] for row in matched), total, text.splitlines()[0], short[0])
    return SqlResult(text, sources, tuple(caveats), summary="\n".join(short), payment_claim=claim,
                     payment_ranking=ranking)


def _breakdown_line(row: sqlite3.Row, *, show_payer: bool) -> str:
    safe_text = payment_description(row["transaction_description"], row["recipient_name"], row["recipient_id"])
    description = " ".join(safe_text.split()) or "Тайлбар бичээгүй"
    description = re.sub(r"([\\`*_\[\]<>])", r"\\\1", description)
    date = "Огноо бичээгүй" if row["date_blank"] else row["transaction_date"]
    row_no = row["source_row_no"] or "дугааргүй"
    label = f"Шилэн данс {row['report_month']}, тайлангийн мөр {row_no}, CSV мөр {row['csv_row']}"
    payer = f"{row['org_name']} · " if show_payer else ""
    return (f"- {date} · {payer}**{_format_mnt(row['amount_100th_mnt'])}** · {description} · "
            f"[{label}]({row['source_url']})")


def _rank_spending_categories(
    connection: sqlite3.Connection, rows: list[sqlite3.Row], payer: str, period: str, limit: int,
    doubtful: dict[int, str], financing: list[sqlite3.Row], loans: list[sqlite3.Row],
) -> tuple[str, list[str], tuple[str, ...]]:
    from .overview import econ_key, econ_names

    groups: dict[str, list[sqlite3.Row]] = defaultdict(list)
    names = econ_names(connection)
    for row in rows:
        groups[econ_key(row["econ_code"], row["econ_name"])].append(row)
    totals = {code: sum(row["amount_100th_mnt"] for row in group) for code, group in groups.items()}
    top = sorted(groups, key=lambda code: (-totals[code], code))[:limit]
    heading = f"{payer} · {period} Шилэн дансанд тайлагнасан хамгийн их дүнтэй {len(top)} зардлын ангилал"
    details, short, citations = [heading], [heading], []
    for i, code in enumerate(top, 1):
        group = groups[code]
        name = names.get(code) or "Эдийн засгийн ангиллын нэр тодорхойгүй"
        mark = _marks(",".join(str(row["csv_row"]) for row in group), doubtful, financing, loans)
        label = f"{i}. {name}" + (f" ({code})" if code else "")
        details.append(f"{label} — {_format_mnt(totals[code])}, {len(group)} гүйлгээ{mark}.")
        sign = " ⚠" if "⚠" in mark else " ℹ" if "ℹ" in mark else ""
        short.append(f"{label} — **{_readable(totals[code])}**{sign}.")
        citations.append(tuple(
            f"{code or 'Кодгүй'} · {source}" for source in _monthly_sources(group, named_orgs=False)
        ))
    # Give each ranked category a source among the first visible citations.
    sources = tuple(dict.fromkeys([group[0] for group in citations] + [
        source for group in citations for source in group
    ]))
    return "\n".join(details), short, sources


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
        f"{display_name(row['recipient_name'], row['recipient_id'])}, "
        f'"{payment_description(row["transaction_description"], row["recipient_name"], row["recipient_id"])}", '
        f"{row['source_url']})" for row in largest[:top])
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
