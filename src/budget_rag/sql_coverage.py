"""Report the years and sources available in the current index."""

from __future__ import annotations

import sqlite3

from .sql_budget import PREDECESSORS, _law_citation, _predecessors, ministry_law_by_year
from .sql_common import SHILENDANS_URL, SqlResult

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
    for row in connection.execute(
        "SELECT fiscal_year, budget_status, source_url, COUNT(*) AS projects FROM investments "
        "WHERE source_page IS NOT NULL AND record_type = 'project' GROUP BY fiscal_year, budget_status, source_url"):
        line = (f"- **Хөрөнгө оруулалт** — {row['fiscal_year']} оны төсвийн {row['budget_status']}, "
                f"сайдын багцын {row['projects']} төсөл.")
        short.append(line)
        lines.append(line)
        sources.append(f"[{row['fiscal_year']} оны төсвийн {row['budget_status']}, 2-р хавсралт]({row['source_url']})")
    first, last = connection.execute("SELECT MIN(year), MAX(year) FROM culture_statistics").fetchone()
    if first:
        line = (f"- **Соёлын үйлчилгээний статистик** — {_span(str(first), str(last))} оны "
                "үйлчлүүлэгчийн бүртгэл. Сайдын багцаас өргөн хамрах хүрээтэй.")
        short.append(line)
        lines.append(line)
        sources.append("[ССАЖЗЯ, салбарын статистик мэдээлэл](https://mocsty.gov.mn/news/statistic)")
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
