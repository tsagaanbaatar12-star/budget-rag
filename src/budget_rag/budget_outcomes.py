"""Describe annual culture budgets and service volumes at their respective scopes."""

from __future__ import annotations

import re
import sqlite3
from decimal import Decimal

from .culture_statistics import METRICS, MISSING, NATIONAL, _series, statistics_answer
from .sql_common import SqlResult, _YEAR, _format_mnt, _readable, organizations_asked
from .sql_execution import _execution_source, execution_by_org
from .sql_transactions import MONTH

_CULTURE = re.compile(r"соёл(?:ын|,?\s+урлагийн)\s+салбар", re.I)
_FINANCE = re.compile(r"төсөв|төсвийн|зарцуулалт|зарцуулсан|зардал|санхүүжилт", re.I)
_SERVICES = re.compile(r"үйлчлүүлэгч|үйлчлүүлэлт|үйлчлүүлсэн|үзэгч|үйлчилгээний\s+(?:тоо|өөрчлөлт|хүртээмж)", re.I)
_OUTCOMES = re.compile(r"үр\s+дүн|үр\s+нөлөө|үр\s+ашиг|нөлөөл", re.I)
_METRIC_PATTERNS = (
    ("museum", re.compile(r"музей", re.I)),
    ("center", re.compile(r"соёлын\s+төв|соёлын\s+ордон", re.I)),
    ("arts", re.compile(r"урлагийн\s+байгууллаг|театр", re.I)),
)
_PERIOD = re.compile(r"өмнөх\s+(?:он|жил)|өнгөрсөн\s+онтой", re.I)
_UNSUPPORTED = re.compile(
    r"\b(?:айм(?:аг|г)|сум|дүүр(?:эг|г)|нийслэл|улирал|хагас\s+жил|сараар|сард|өдөр|гадаад|дотоод)\w*\b"
    r"|анх\s+батал|тодотг|төсвийн\s+төсөл|хөрөнгө\s+оруулалт|урсгал\s+зард"
    r"|хөтөлбөр|нээгдсэн|ашиглалтад|давхардалгүй|1[ ,]?000\s+хүн|хүн\s+амд"
    r"|спортын\s+салбар|аялал\s+жуулчлалын\s+салбар|залуучуудын\s+салбар",
    re.I,
)
_UNIT_COST = re.compile(r"(?:нэг|1)\s+(?:үйлчлүүлэгч|үзэгч|иргэн|үйлчлүүлэлт)\w*\s*(?:тутам|ногдох|д)?"
                        r"|үйлчлүүлэгч\w*\s+тутамд|үйлчлүүлэлт\w*\s+тутамд|нэгж\s+өртөг", re.I)
_CAUSAL = re.compile(r"нөлөөл|нөлөө|шалтгаан|нэмэгдүүл|үр\s+ашиг", re.I)
_NEEDS_MEASUREMENT = (
    "Үйлчилгээний өөрчлөлтийг төсөвтэй холбож дүгнэхэд ижил байгууллагын ижил хугацааны "
    "зарцуулалт, үйлчилгээний бүртгэл шаардлагатай. Нөлөөллийг хэмжихэд үйл ажиллагаа, "
    "хөтөлбөрийн өөрчлөлт болон тохирох харьцуулах бүлгийн мэдээлэл хэрэгтэй."
)


def is_budget_outcomes_question(question: str) -> bool:
    if not (_CULTURE.search(question) and _FINANCE.search(question)):
        return False
    if _SERVICES.search(question):
        return True
    # Keep questions about evaluation methods on the existing legal and policy path.
    return bool(_OUTCOMES.search(question)
                and re.search(r"\b20\d{2}\b|харьцуул|оноор|хэрхэн\s+өөрчлөгд|шинжил", question, re.I)
                and not re.search(r"аргачлал|шалгуур|хэрхэн\s+үнэл|яагаад.+хангалтгүй", question, re.I))


def budget_outcomes_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    if (_UNSUPPORTED.search(question) or MONTH.search(question) or organizations_asked(connection, question)):
        return SqlResult(MISSING.text + ". "
                         "Салбарын жилийн дүн болон тухайн байгууллага, байршил, төсвийн төрөл эсвэл "
                         "хугацааны дүн өөр өөр хамрах хүрээтэй.", ())
    metrics = [metric for metric, pattern in _METRIC_PATTERNS if pattern.search(question)]
    metrics = metrics or ["museum", "center", "arts"]
    service = {metric: {row["year"] for row in _series(connection, NATIONAL, metric, set())} for metric in metrics}
    years = sorted({int(year) for year in _YEAR.findall(question)})
    if not years:
        years = sorted(set.union(*service.values()))[-2:]
    if len(years) == 1 and _PERIOD.search(question):
        years.insert(0, years[0] - 1)
    if not years:
        return MISSING

    culture_orgs = {org_id: name for org_id, name in connection.execute(
        "SELECT org_id, org_name FROM organizations WHERE sector = 'Соёл' AND org_group = 'Соёлын харьяа'"
    )}
    available = {}
    for year in years:
        usable = {item.org_id: item for item in execution_by_org(connection, year)
                  if item.org_id in culture_orgs and item.report_month == f"{year}-12"
                  and item.used_accounts and not item.skipped_accounts and item.approved >= 0
                  and item.executed >= 0 and item.source_url}
        if usable:
            available[year] = usable
    cohort = set.intersection(*(set(items) for items in available.values())) if available else set()
    panels, sources, detail = [], [], []
    if cohort:
        match_label = "ижил " if len(available) > 1 else ""
        summary = [f"**Төсөв ба зарцуулалт · Соёлын харьяа {match_label}{len(cohort)} байгууллага · маягт 1590**"]
        amounts = []
        for year, items in available.items():
            selected = [items[org] for org in sorted(cohort)]
            approved = sum(item.approved for item in selected)
            spent = sum(item.executed for item in selected)
            amounts.append((year, approved, spent))
            share = f" ({Decimal(spent) * 100 / approved:.1f}%)" if approved else ""
            summary.append(f"- {year} онд батлагдсан төсөв **{_readable(approved)}**, "
                           f"зарцуулалт **{_readable(spent)}**{share}.")
            detail.append(f"- {year} онд батлагдсан {_format_mnt(approved)}, зарцуулсан {_format_mnt(spent)}.")
            sources.extend(_execution_source(item) for item in selected)
        if len(amounts) > 1:
            first, old_budget, old_spending = amounts[0]
            last, new_budget, new_spending = amounts[-1]
            changes = []
            for label, before, after in (("батлагдсан төсөв", old_budget, new_budget),
                                         ("зарцуулалт", old_spending, new_spending)):
                if before:
                    changes.append(f"{label} **{Decimal(after - before) * 100 / before:+.1f}%**")
            if changes:
                summary.append(f"- {first}–{last} онд " + ", ".join(changes) + " өөрчлөгдсөн.")
        panels.append("\n".join(summary))
        omitted = [name for org, name in culture_orgs.items() if org not in cohort]
        detail.insert(0, "12-р сараар тасалсан, ашиглах боломжтой тайлан нь харуулсан он бүрд байгаа "
                      "байгууллагуудын өөрийн дансыг нэгтгэв. Дүнг тухайн оны үнээр харуулав.")
        if omitted:
            detail.append(f"Ижил хамралтын тооцоонд ороогүй {len(omitted)} байгууллага. " + ", ".join(sorted(omitted)) + ".")
    missing_budget = set(years) - (set(available) if cohort else set())
    if missing_budget:
        missing = ", ".join(map(str, sorted(missing_budget)))
        panels.append(f"**{missing} оны харьцуулах боломжтой бүтэн жилийн төсөв, зарцуулалт.** {MISSING.text}")

    service_panels, service_sources = [], []
    labels = {"museum": "музей", "center": "соёлын төв", "arts": "урлагийн байгууллага"}
    requested_years = set(years)
    by_years = {}
    for metric in metrics:
        matched = tuple(sorted(service[metric] & requested_years))
        if matched:
            by_years.setdefault(matched, []).append(metric)
    for matched, group in by_years.items():
        subjects = ", ".join(labels[metric] for metric in group)
        listed = ", ".join(map(str, matched))
        stats = statistics_answer(connection, f"Улсын хэмжээнд {listed} онд {subjects} үйлчлүүлэгчдийн тоо")
        if stats.source_lines:
            service_panels.append(stats.summary)
            service_sources.extend(stats.source_lines)
    for metric in metrics:
        missing = requested_years - service[metric]
        if missing:
            listed = ", ".join(map(str, sorted(missing)))
            service_panels.append(f"**{listed} он · {METRICS[metric][0]}**. {MISSING.text}")
    if not (sources or service_sources):
        return SqlResult(f"{MISSING.text}. " + _NEEDS_MEASUREMENT, ())

    panels.extend(service_panels)
    panels.append("Төсвийн дүн нь яамны харьяа байгууллагуудын тайлангаас, үйлчилгээний тоо нь улсын жилийн "
                  "статистикаас ирсэн. Үйлчилгээний тоонд нэг хүний давтан үйлчлүүлэлт багтаж болно.")
    if _UNIT_COST.search(question) or _CAUSAL.search(question):
        panels.insert(0, MISSING.text + ". " + _NEEDS_MEASUREMENT)
    else:
        panels.append(_NEEDS_MEASUREMENT)
    ordered_sources = [*sources[:1], *service_sources[:2], *sources[1:], *service_sources[2:]]
    return SqlResult("\n".join(detail) or "Тайлангийн хамрах хугацаа болон үзүүлэлт бүрийг эх сурвалжаас харна уу.",
                     tuple(dict.fromkeys(ordered_sources)), summary="\n\n".join(panels))
