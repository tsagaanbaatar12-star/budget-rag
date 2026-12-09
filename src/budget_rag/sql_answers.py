from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .config import DATA_ROOT, TRANSACTIONS_PATH
from .months import missing_months
from .recipients import find_recipient


TRANSACTION_FILE = TRANSACTIONS_PATH
MAX_SOURCE_MONTHS = 12  # longer periods list the first 12 monthly reports, then a count
BUDGET_FILE = DATA_ROOT / "2026_tosviin_tovch.csv"
INVESTMENT_FILE = DATA_ROOT / "investments" / "2026_soyol_horongo_oruulaltiin_tuuv.csv"
_YEAR = re.compile(r"\b(20\d{2})\b")


@dataclass(frozen=True)
class SqlResult:
    text: str
    source_lines: tuple[str, ...]
    caveats: tuple[str, ...] = ()


def _format_mnt(value_100th_mnt: int | Decimal) -> str:
    amount = Decimal(value_100th_mnt) / 100
    return f"{amount:,.2f} төгрөг"


def _format_million(value_100th_mnt: int) -> str:
    amount = Decimal(value_100th_mnt) / 100_000_000
    return f"{amount:,.1f} сая төгрөг"


def _citations(rows: list[sqlite3.Row], csv_path: Path, *, row_label: str) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        url = str(row["source_url"] or "")
        source_row = str(row[row_label]) if row_label in row.keys() else ""
        key = (url, source_row)
        if key in seen:
            continue
        seen.add(key)
        location = f"{csv_path.relative_to(DATA_ROOT.parent)} мөр {source_row}" if source_row else str(csv_path)
        result.append(f"[{location}]({url})" if url else location)
    return tuple(result)


def _has_named_recipient(question: str) -> bool:
    return bool(re.search(r"компан|байгууллаг|газарт|театр|музей|номын\s+сан|хэнд|хүлээн\s+авагч", question, re.I))


def _recipient_match(connection: sqlite3.Connection, question: str) -> str | None:
    names = [row[0] for row in connection.execute("SELECT DISTINCT recipient_canonical FROM transactions")]
    return find_recipient(question, names)


def _transaction_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    years = [int(match) for match in _YEAR.findall(question)]
    year = years[0] if years else None  # no year in the question -> the whole period in the data
    available = sorted(row[0] for row in connection.execute("SELECT DISTINCT report_month FROM transactions"))
    if not available:
        return SqlResult("Гүйлгээний мэдээлэл одоогийн санд алга.", (str(TRANSACTION_FILE),))
    if year is not None and not any(month.startswith(f"{year}-") for month in available):
        return SqlResult(
            f"{year} оны гүйлгээний мөр одоогийн санд алга. Санд {available[0]} – {available[-1]} хугацааны гүйлгээ байна.",
            (str(TRANSACTION_FILE),),
        )
    period = f"{year} оны" if year else f"{available[0]} – {available[-1]} хугацааны"
    missing = _missing_months(available, year)
    recipient = _recipient_match(connection, question)
    rank_question = re.search(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", question, re.I)
    # "Which recipient got the most?" mentions "хүлээн авагч" but names nobody.
    if _has_named_recipient(question) and not recipient and not rank_question:
        return SqlResult(
            "Асуултад дурдсан хүлээн авагчийн нэр одоогийн гүйлгээний хүснэгтэд яг таарсангүй; өөр нэрээр таамаглан нэгтгээгүй.",
            (str(TRANSACTION_FILE),),
        )
    scope_where = "report_month LIKE ?"
    params: list[object] = [f"{year}-%" if year else "%"]
    if recipient:
        scope_where += " AND recipient_canonical = ?"
        params.append(recipient)
    # Counted rows: everything except copies judged to be duplicates (see ingestion.mark_duplicates).
    where = scope_where + " AND duplicate_of IS NULL"
    matched = connection.execute(
        f"SELECT csv_row, report_month, source_row_no, amount_100th_mnt, recipient_name, source_url, "
        f"date_month_mismatch, late_payment_for "
        f"FROM transactions WHERE {where} ORDER BY report_month, csv_row",
        params,
    ).fetchall()
    left_out = connection.execute(
        f"SELECT csv_row, duplicate_of, amount_100th_mnt FROM transactions "
        f"WHERE {scope_where} AND duplicate_of IS NOT NULL ORDER BY csv_row",
        params,
    ).fetchall()
    if not matched:
        subject = f"{period} {recipient} хүлээн авагчийн" if recipient else period
        return SqlResult(f"{subject} гүйлгээний мэдээлэл одоогийн санд алга.", (str(TRANSACTION_FILE),))

    total = sum(int(row["amount_100th_mnt"]) for row in matched)
    month_mismatches = sum(int(row["date_month_mismatch"]) for row in matched)
    amount_question = re.search(r"дундаж|average", question, re.I)
    count_question = re.search(r"хэдэн\s+гүйлгээ|гүйлгээний\s+тоо|тоо\s+хэд", question, re.I)
    scope = f"{period} Шилэн дансны {len(matched)} гүйлгээний"
    if recipient:
        scope += f" {recipient} хүлээн авагчийн"
    if count_question:
        text = f"{scope} бүртгэлд давхардсан байж болзошгүй мөрийг хасаад {len(matched)} гүйлгээ байна."
    elif amount_question:
        avg_100th_mnt = Decimal(total) / len(matched)  # _format_mnt converts hundredths to MNT
        text = f"{scope} нэг гүйлгээний дундаж дүн {_format_mnt(avg_100th_mnt)} байна."
    elif rank_question and not recipient:
        grouped = connection.execute(
            f"SELECT recipient_canonical, SUM(amount_100th_mnt) AS amount, COUNT(*) AS n "
            f"FROM transactions WHERE {where} GROUP BY recipient_canonical ORDER BY amount DESC LIMIT 10",
            params,
        ).fetchall()
        lines = [f"{period} хамгийн их мөнгө хүлээн авсан 10 (давхардсан байж болзошгүй мөрийг хассан):"]
        lines.extend(f"{i}. {row['recipient_canonical']} — {_format_mnt(row['amount'])} ({row['n']} мөр)" for i, row in enumerate(grouped, 1))
        text = "\n".join(lines)
    else:
        text = f"{scope} нийлбэр нь {_format_mnt(total)} байна."

    caveats = [
        "Зөвхөн яамны Шилэн дансанд тайлагнасан 5 сая төгрөгөөс дээш (цалингаас бусад) зарлагын гүйлгээ; "
        "яамны нийт зарлага гэж үзэж болохгүй."
    ]
    if missing:
        caveats.append(f"Дараах сарын тайлан санд алга: {', '.join(missing)}.")
    if left_out:
        left_out_total = sum(int(row["amount_100th_mnt"]) for row in left_out)
        pairs = ", ".join(f"CSV мөр {row['csv_row']} = мөр {row['duplicate_of']}" for row in left_out)
        caveats.append(
            f"⚠ Давхардсан байж болзошгүй: ижил огноо, дүн, хүлээн авагчтай төлбөр давтагдсан ({pairs}). "
            f"Нэгийг нь тооцож, {len(left_out)} мөрийг ({_format_mnt(left_out_total)}) хасав. "
            f"Хэрэв эдгээр нь тусдаа төлбөр бол нийт дүн {_format_mnt(left_out_total)}өөр их байна."
        )
    late = [row for row in matched if row["late_payment_for"]]
    if late:
        late_total = sum(int(row["amount_100th_mnt"]) for row in late)
        rows = ", ".join(f"CSV мөр {row['csv_row']} нь {row['late_payment_for']} сарынх байж болно" for row in late)
        months = ", ".join(sorted({row["late_payment_for"] for row in late}))
        caveats.append(
            f"⚠ Хоцорсон төлбөр байж болзошгүй: ижил огноо, дүн, хүлээн авагчтай төлбөр давтагдсан ({rows}), "
            f"харин өмнөх сарын ({months}) тайлан санд алга. Тусдаа төлбөр гэж тооцов. "
            f"Хэрэв давхардал бол нийт дүн {_format_mnt(late_total)}өөр бага байна."
        )
    if month_mismatches:
        caveats.append(f"report_month ба transaction_date сар зөрсөн {month_mismatches} мөр байна; тайлангийн сарыг хугацааны шүүлтэд ашиглав.")
    spellings = sorted({row["recipient_name"] for row in matched})
    if recipient and len(spellings) > 1:
        caveats.append(
            f"Эх сурвалжид энэ хүлээн авагчийг {len(spellings)} янзаар бичсэн ({', '.join(spellings)}); "
            "нэг байгууллага гэж нэгтгэж тооцов."
        )
    months: dict[str, dict[str, object]] = {}
    for row in matched:
        month = row["report_month"]
        record = months.setdefault(month, {"url": row["source_url"], "source_rows": [], "csv_rows": []})
        record["source_rows"].append(str(row["source_row_no"]))
        record["csv_rows"].append(str(row["csv_row"]))
    source_lines = []
    for month, source in sorted(months.items())[:MAX_SOURCE_MONTHS]:
        source_lines.append(
            f"[Шилэн дансны {month} тайлангийн мөрүүд {', '.join(source['source_rows'])}]({source['url']}) "
            f"(CSV мөрүүд: {', '.join(source['csv_rows'])})"
        )
    if len(months) > MAX_SOURCE_MONTHS:
        source_lines.append(f"… болон өөр {len(months) - MAX_SOURCE_MONTHS} сарын тайлан ({TRANSACTION_FILE.name})")
    return SqlResult(text, tuple(source_lines), tuple(caveats))


def _missing_months(available: list[str], year: int | None) -> list[str]:
    """Months with no report between the first and last month we have (e.g. 2024-08)."""
    first, last = available[0], available[-1]
    if year is not None:
        first, last = max(first, f"{year}-01"), min(last, f"{year}-12")
    return missing_months(set(available), first, last)


def _budget_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    year_match = _YEAR.search(question)
    year = int(year_match.group(1)) if year_match else 2026
    status_filter = "тодотгосон хууль"
    if re.search(r"анх|эхний\s+батал", question, re.I):
        status_filter = "анх баталсан хууль"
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

    placeholders = ",".join("?" for _ in measures)
    rows = connection.execute(
        f"SELECT source_row, status, agency, fiscal_year, measure, amount_100th_mnt, source_url, as_of, note "
        f"FROM budget_facts WHERE fiscal_year = ? AND status = ? AND measure IN ({placeholders}) ORDER BY source_row",
        [year, status_filter, *measures],
    ).fetchall()
    if not rows:
        return SqlResult(f"{year} оны тохирох төсвийн мөр одоогийн санд алга.", (str(BUDGET_FILE),))
    lines = []
    for row in rows:
        lines.append(
            f"{row['agency']} — {row['status']} / {row['measure']}: {_format_million(row['amount_100th_mnt'])} "
            f"(эх сурвалжийн огноо: {row['as_of']})."
        )
    caveats: list[str] = []
    if status_filter == "тодотголын хөрөнгө оруулалтын хавсралт":
        caveats.append("Энэ хавсралт 2026-10-06-ны хэлэлцүүлгийн хувилбар бөгөөд 2026-10-16-нд баталсан тодотгосон хуулийн дүнтэй 850.5 сая төгрөгийн зөрүү тэмдэглэгдсэн.")
    else:
        caveats.append("Энэ дүн Төсвийн ерөнхийлөн захирагчийн нэгтгэсэн багц бөгөөд зөвхөн яамны төв аппаратаар хязгаарлагдахгүй.")
    if status_filter == "төсвийн хязгаар":
        caveats.append("Төсвийн хязгаар нь батлагдсан төсвийн гүйцэтгэл эсвэл батлагдсан төсвийн дүн биш.")
    return SqlResult("\n".join(lines), _citations(rows, BUDGET_FILE, row_label="source_row"), tuple(caveats))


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
        return SqlResult("Тохирох төслийн мөр одоогийн санд алга.", (str(INVESTMENT_FILE),))
    lines = [
        f"{row['project_id']} — {row['project_name']} ({row['province_or_city']} {row['soum_or_district']}): "
        f"2026 оны санхүүжилт {_format_million(row['funding_2026_100th_mnt'] or 0)}; "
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
        ("Энэ CSV нь хавсралтаас уншсан жишээ төслүүдийг агуулдаг; бүрэн төслийн жагсаалт биш.",),
    )


def answer_sql(connection: sqlite3.Connection, dataset: str, question: str) -> SqlResult:
    if dataset == "transactions":
        return _transaction_answer(connection, question)
    if dataset == "budget":
        return _budget_answer(connection, question)
    if dataset == "investment":
        return _investment_answer(connection, question)
    return SqlResult("Энэ тоон хүсэлтэд зориулсан SQL эх сурвалж тохируулагдаагүй байна.", ())
