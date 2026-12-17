"""What each index holds, as Markdown tables: the figures of docs/data_coverage_2026-12.md can be made again.

    PYTHONPATH=src python -m budget_rag.coverage_report --index data/index/budget_rag.sqlite3 [--before OLD.sqlite3]

Read-only, and the older index may have an older schema: a table it lacks counts as 0.
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from .config import INDEX_PATH

COUNTS = (
    ("Улсын төсвийн хууль (мөр)", ("Он", "Төлөв"),
     "SELECT fiscal_year, status, COUNT(*) FROM national_budget GROUP BY 1, 2"),
    ("Хөрөнгө оруулалтын хавсралт (төсөл)", ("Он", "Хувилбар"),
     "SELECT fiscal_year, budget_status, COUNT(*) FROM investments WHERE record_type = 'project' "
     "AND source_page IS NOT NULL GROUP BY 1, 2"),
    ("Маягт 1116, гүйлгээ", ("Он",), "SELECT substr(report_month, 1, 4), COUNT(*) FROM transactions GROUP BY 1"),
    ("Маягт 1116, гүйлгээтэй байгууллага", ("Он",),
     "SELECT substr(report_month, 1, 4), COUNT(DISTINCT org_id) FROM transactions GROUP BY 1"),
    ("Маягт 1116, байгууллага-сарын төлөв", ("Он", "Төлөв"),
     "SELECT substr(report_month, 1, 4), status, COUNT(*) FROM report_months GROUP BY 1, 2"),
    ("Маягт 1590, жилийн хамгийн сүүлийн тайлантай байгууллага", ("Он",),
     "SELECT substr(report_month, 1, 4), COUNT(DISTINCT org_id) FROM budget_execution GROUP BY 1"),
    ("Маягт 1590, сарын тайлан", ("Сар", "Төлөв"),
     "SELECT report_month, status, COUNT(*) FROM execution_reports GROUP BY 1, 2"),
    ("Маягт 1590, дансны шалгалт", ("Он", "Дүнгийн үндэс"),
     "SELECT substr(report_month, 1, 4), basis, COUNT(*) FROM execution_accounts GROUP BY 1, 2"),
    ("Маягт 1590, дахин ирүүлсэн (засвартай) тайлан", ("Он",),
     "SELECT substr(report_month, 1, 4), COUNT(*) FROM execution_reports WHERE submissions > 1 GROUP BY 1"),
    ("Аудитлагдсан дүн", ("Он", "Хэсэг"), "SELECT fiscal_year, section, COUNT(*) FROM audited_facts GROUP BY 1, 2"),
    ("ҮСХ, нэгдсэн төсвийн орлого (мөр, сүүлийн сар)", ("Он", "Сүүлийн сар"),
     "SELECT substr(period, 1, 4), MAX(period), COUNT(*) FROM national_revenue GROUP BY 1"),
    ("Хайлтын баримт (хэсэг)", ("Төрөл",),
     "SELECT json_extract(metadata_json, '$.content_type'), COUNT(*) FROM evidence_chunks GROUP BY 1"),
)
LISTS = (
    ("Маягт 1590: дүнг нь ашиглаагүй данс, шалтгаан", ("Сар", "Байгууллага", "Данс", "Шалтгаан"),
     "SELECT a.report_month, o.org_name || ' (' || a.org_id || ')', CASE a.account WHEN '' THEN '(хоосон)' ELSE a.account END, "
     "a.reason FROM execution_accounts a JOIN organizations o USING (org_id) WHERE a.basis = 'rejected' ORDER BY 1, 2, 3"),
    ("Маягт 1590: тайлангүй байгууллага", ("Байгууллага", "Төлөв", "Сарын тоо", "Эхний", "Сүүлийн"),
     "SELECT o.org_name || ' (' || r.org_id || ')', r.status, COUNT(*), MIN(r.report_month), MAX(r.report_month) "
     "FROM execution_reports r JOIN organizations o USING (org_id) WHERE r.status <> 'submitted' GROUP BY r.org_id, r.status ORDER BY 1"),
    ("Маягт 1116: тайлангүй байгууллага", ("Байгууллага", "Төлөв", "Сарын тоо", "Эхний", "Сүүлийн"),
     "SELECT o.org_name || ' (' || r.org_id || ')', r.status, COUNT(*), MIN(r.report_month), MAX(r.report_month) "
     "FROM report_months r JOIN organizations o USING (org_id) WHERE r.status IN ('missing', 'no_form') GROUP BY r.org_id, r.status ORDER BY 1"),
    ("Маягт 1116: «ирүүлсэн» боловч ашиглах мөргүй", ("Байгууллага", "Сар"),
     "SELECT o.org_name || ' (' || r.org_id || ')', r.report_month FROM report_months r JOIN organizations o USING (org_id) "
     "WHERE r.status = 'submitted' AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.org_id = r.org_id "
     "AND t.report_month = r.report_month) ORDER BY 1, 2"),
)


def _rows(connection: sqlite3.Connection, sql: str) -> list[tuple]:
    try:
        return [tuple(row) for row in connection.execute(sql)]
    except sqlite3.OperationalError:  # an older index without this table
        return []


def _open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def report(index: Path, before: Path | None = None) -> str:
    new, old = _open(index), _open(before) if before else None
    lines = []
    try:
        for title, names, sql in COUNTS:
            counts = {row[:-1]: row[-1] for row in _rows(new, sql)}
            earlier = {row[:-1]: row[-1] for row in _rows(old, sql)} if old else {}
            lines += [f"### {title}", "", "| " + " | ".join((*names, *(("Өмнө",) if old else ()), "Одоо")) + " |",
                      "|" + "---|" * (len(names) + 1 + bool(old))]
            for key in sorted(counts.keys() | earlier.keys(), key=lambda k: tuple(map(str, k))):
                cells = [*key, *((earlier.get(key, 0),) if old else ()), counts.get(key, 0)]
                lines.append("| " + " | ".join(map(str, cells)) + " |")
            lines.append("")
        for title, names, sql in LISTS:
            rows = _rows(new, sql)
            lines += [f"### {title} ({len(rows)})", "", "| " + " | ".join(names) + " |", "|" + "---|" * len(names)]
            lines += ["| " + " | ".join(map(str, row)) + " |" for row in rows] + [""]
    finally:
        new.close()
        if old:
            old.close()
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=INDEX_PATH)
    parser.add_argument("--before", type=Path)
    options = parser.parse_args()
    print(report(options.index, options.before))
