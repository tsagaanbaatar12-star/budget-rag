"""Which organizations did not report to Shilendans (owner's test question 8, 2026-12-14: "Шилэн дансанд тайлангаа
цаг тухайд нь оруулаагүй байгууллага байна уу?" got the internal audit's findings only).

Our own data: each organization's month status of form 1116 (`report_months`: submitted / empty / missing /
no_form, as found when the data was collected) and the reporting-completeness list (`completeness.review_list`:
form 1590 spending with no payment reported, and the like). The date a report was filed is not in the database, so
"late" cannot be told from it: the audits found in the documents say that, and the route adds them (mixed).
Rule 4: the list says "нягтлах", never an accusation; legitimate causes are named.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict

from .completeness import review_list
from .months import shift_month
from .sql_common import (
    SqlResult, _YEAR, _match_parties, join_organizations, monthly_report_url, organizations_asked, payment_source,
)
from .sql_transactions import MONTH

NO_INFO = "Энэ талаарх мэдээлэл одоогийн санд алга"
SOURCE = "[Шилэн данс, маягт 1116 — сар бүрийн төлбөрийн тайлан, байгууллага бүрээр](https://shilendans.gov.mn)"
REVIEW_SOURCE = ("[Шилэн данс, маягт 1590 — төсвийн гүйцэтгэл, маягт 1116-тай харьцуулсан тайлагналтын бүрэн байдал]"
                 "(https://shilendans.gov.mn)")

_GAP = re.compile(r"оруулаагүй|ирүүлээгүй|тайлагнаагүй|мэдээлээгүй|хоцро|хоцорс|цаг\s+тухайд|дутуу|тасалдс|тасарс"
                  r"|байршуулаагүй|нийтлээгүй|ил\s+тод\s+бус", re.IGNORECASE)
_REPORT = re.compile(r"тайлан|тайлаг|мэдээ|шилэн\s+данс", re.IGNORECASE)
_NOT_GAP = re.compile(r"гэж\s+юу|яагаад|ямар\s+хууль|ямар\s+хариуцлага|торгууль|зарцуулаагүй|гүйцэтгэл", re.IGNORECASE)

_PLAIN_MONTH = re.compile(r"\bоны?\s+(\d{1,2})\s+сар", re.IGNORECASE)  # "2026 оны 12 сарын тайлан"


def is_reporting_gap_question(question: str) -> bool:
    """"Шилэн дансанд тайлангаа оруулаагүй байгууллага байна уу?", "тайлагналт дутуу байгууллага"."""
    return bool(_GAP.search(question) and _REPORT.search(question) and not _NOT_GAP.search(question)
                and re.search(r"байгууллаг|аль|хэн|ямар|байна\s+уу|бий\s+юу|хэд", question, re.IGNORECASE))


def is_monthly_report_status_question(question: str) -> bool:
    return bool(_YEAR.search(question) and (MONTH.search(question) or _PLAIN_MONTH.search(question))
                and re.search(r"шилэн\s+данс", question, re.I) and re.search(r"тайлан|тайлаг", question, re.I)
                and re.search(r"нийтэлсэн|мэдэгдсэн|илгээсэн|оруулсан|ирүүлсэн|тайлагнасан|гүйлгээгүй|тайлан\w*\s+өгсөн|"
                          r"тайлан\w*\s+(?:санд\s+)?(?:байгаа|бий|байна|алга)", question, re.I)
                and not re.search(r"\bхэд(?:эн)?\s+(?:төгрөг|сая|тэрбум|гүйлгээ)|гүйлгээний\s+тоо", question, re.I))


def _monthly_report_status(connection: sqlite3.Connection, question: str) -> SqlResult:
    years = {int(year) for year in _YEAR.findall(question)}
    months = {int(month) for month in MONTH.findall(question) or _PLAIN_MONTH.findall(question)}
    _, payer = _match_parties(connection, question)
    named = organizations_asked(connection, question)
    asked = named if len(named) > 1 else [payer] if payer else []
    if len(years) != 1 or len(months) != 1 or not asked:
        return SqlResult("Аль байгууллагын, хэдэн оны хэддүгээр сарын тайланг шалгах вэ?", ())
    year, month = years.pop(), months.pop()
    if not 1 <= month <= 12:
        return SqlResult("Тайлангийн сарыг 1–12 хүртэлх тоогоор бичнэ үү.", ())
    if len(asked) == 1:
        return _one_month_status(connection, asked[0], year, month)
    return join_organizations([(org[1], _one_month_status(connection, org, year, month)) for org in asked])


def _one_month_status(connection: sqlite3.Connection, payer: tuple[int, str], year: int, month: int) -> SqlResult:
    org_id, org_name = payer
    period = f"{year}-{month:02d}"
    report = connection.execute("SELECT status FROM report_months WHERE org_id = ? AND report_month = ?",
                                (org_id, period)).fetchone()
    if not report:
        return SqlResult(f"{NO_INFO}: {org_name}, {year} оны {month}-р сар.", (SOURCE,))
    url = monthly_report_url(connection, org_id, year, month)
    states = {
        "empty": "Тайлангаа ирүүлж, 5 сая төгрөгөөс дээш тайлагнах гүйлгээгүй гэж мэдэгдсэн.",
        "submitted": "Тайлангаа ирүүлсэн. Тайлагнасан гүйлгээний мөр бий.",
        "missing": "Мэдээ цуглуулах үед тухайн сарын тайлан нийтлэгдээгүй байсан.",
        "no_form": "Мэдээ цуглуулах үед энэ байгууллагын төлбөрийн тайлангийн маягт олдоогүй.",
    }
    text = f"**{org_name} · {year} оны {month}-р сар**\n\n{states.get(report[0], NO_INFO)}"
    note = "Энэ нь мэдээлэл цуглуулсан үеийн төлөв. Ирүүлсэн огноо санд байхгүй."
    return SqlResult(text, (payment_source(url),), (note,))


def _ranges(months: list[str]) -> str:
    """"2026-06 – 2026-11 (6 сар)", consecutive months joined."""
    parts, start, previous = [], None, None
    for month in sorted(months) + [None]:
        if start is not None and (month is None or month != shift_month(previous, 1)):
            parts.append(start if start == previous else f"{start} – {previous}")
            start = None
        if month is not None and start is None:
            start = month
        previous = month
    return ", ".join(parts) + f" ({len(months)} сар)"


def reporting_gaps_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    if is_monthly_report_status_question(question):
        return _monthly_report_status(connection, question)
    span = connection.execute("SELECT MIN(report_month), MAX(report_month) FROM report_months").fetchone()
    if not span or not span[0]:
        return SqlResult(f"{NO_INFO}. Шилэн дансны тайлангийн байдал санд алга.", (SOURCE,))
    years = {int(found) for found in _YEAR.findall(question)}
    year = years.pop() if len(years) == 1 else None
    first, last = (f"{year}-01", f"{year}-12") if year else (span[0], span[1])
    if year and not (span[0][:4] <= str(year) <= span[1][:4]):
        return SqlResult(f"{NO_INFO}. Санд {span[0]} – {span[1]} хугацааны тайлангийн байдал бий.", (SOURCE,))
    statuses: dict[str, dict[str, list[str]]] = {"missing": defaultdict(list), "no_form": defaultdict(list)}
    counts: dict[str, int] = defaultdict(int)
    orgs = set()
    for name, org_id, month, status in connection.execute(
            "SELECT COALESCE(o.org_name, r.org_id), r.org_id, r.report_month, r.status FROM report_months r "
            "LEFT JOIN organizations o ON o.org_id = r.org_id WHERE r.report_month BETWEEN ? AND ? "
            "ORDER BY r.report_month", (first, last)):
        counts[status] += 1
        orgs.add(org_id)
        if status in statuses:
            statuses[status][str(name)].append(month)
    last = min(last, span[1])
    period = f"{year} онд" if year else f"{first} – {last} хугацаанд"
    missing, no_form = statuses["missing"], statuses["no_form"]
    short = [f"Шилэн дансны сар бүрийн төлбөрийн тайлан (маягт 1116), {period}, яамны багцын {len(orgs)} байгууллага "
             f"(мэдээ цуглуулах үеийн байдлаар):"]
    if missing:
        short.append(f"- Зарим сарын тайлан **ирүүлээгүй**: {len(missing)} байгууллага")
        short += [f"  - {name}: {_ranges(months)}" for name, months in sorted(missing.items(), key=lambda i: -len(i[1]))]
    else:
        short.append("- Тайлангаа ирүүлээгүй сар алга.")
    if no_form:
        short.append(f"- Шилэн дансанд энэ тайлангийн маягт **огт байхгүй**: {len(no_form)} байгууллага")
        short += [f"  - {name}" for name in sorted(no_form)]  # names have commas of their own: one per line
    short.append(f"- «5 саяас дээш төлбөр байхгүй» гэж хоосон тайлагнасан сар {counts['empty']}. Энэ нь хуулиар "
                 "зөвшөөрөгдсөн, зөрчил биш.")
    review = [item for item in review_list(connection, year)]
    caveats = ["Тайланг хэзээ оруулсан огноо санд алга, зөвхөн мэдээ цуглуулах үед тайлан байсан эсэх нь бий. Хожуу "
               "оруулсан тайланг эндээс ялгахгүй, хугацаа хоцроосныг аудитын тайлангууд (доор) харуулна.",
               "Тайлан байхгүй байх нь байгууллага татан буугдсан, нэгдсэн, шинээр байгуулагдсан, өөр нэрээр "
               "тайлагнадаг зэрэг шалтгаантай байж болно.",
               f"Хамгийн сүүлийн сарын ({span[1]}) тайлангийн хугацаа мэдээ цуглуулах үед дуусаагүй байж болно."]
    details = []
    if review:
        code = sum(1 for item in review if item.code_gaps)
        series = sum(1 for item in review if item.series_gaps)
        excess = sum(1 for item in review if item.excess_100th_mnt)
        short += ["", f"Төсвийн гүйцэтгэлийн тайлантай (маягт 1590) харьцуулахад тайлагналт дутуу байж болзошгүй "
                  f"**{len(review)}** байгууллага-жил бий (**нягтлах** шаардлагатай, зөрчил гэсэн үг биш): том зардлын "
                  f"мөр байгаа ч төлбөр мэдээлээгүй {code}, сар бүрийн төлбөр зарим сард алга {series}, зарцуулснаасаа "
                  f"их мэдээлсэн {excess}. Дэлгэрэнгүйг вэб аппын «Нягтлах» хэсгээс харна уу."]
        details = ["Тайлагналт дутуу байж болзошгүй байгууллага-жил (нягтлах):"]
        details += [f"- {item.org_name} ({item.year})" for item in review]
        caveats.append("Цалин болон 5 саяас бага төлбөрийг заавал тайлагнадаггүй тул гүйцэтгэл ба төлбөр 100% таарах "
                       "албагүй.")
    text = "\n".join(short + ([""] + details if details else []))
    sources = (SOURCE, REVIEW_SOURCE) if review else (SOURCE,)
    return SqlResult(text, sources, tuple(caveats), summary="\n".join(short))
