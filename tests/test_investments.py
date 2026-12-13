"""Submitted investment annex and the v14 sample must never be added together."""
from contextlib import closing
import sqlite3

import pytest

from budget_rag import db, investment_annex
from budget_rag.answer import NO_INFO, answer_layers
from budget_rag.config import Settings
from budget_rag.sql_answers import answer_sql

SETTINGS = Settings("gemini", "unused", "gemini", "unused", None, None, 5, 5, reread="always")


@pytest.fixture
def index(tmp_path):
    with closing(db.connect(tmp_path / "index.sqlite3")) as connection:
        projects = [
            ("Соёл", "УТ2003400774", "Байгалийн түүхийн музейн барилга", "Барилга байгууламж", "Музей", 3, 32),
            ("Соёл", "УТ2603400590", "Байгалийн түүхийн музейн үзмэр", "Тоног төхөөрөмж", "Музей", 1, 34),
            ("Соёл", "УТ2703401073", "Театр", "Барилга байгууламж", "", 6, 33),
            ("Спорт", "УТ2703401258", "Спорт цогцолбор", "Барилга байгууламж", "", 70, 35),
        ]
        for i, (sector, code, name, kind, category, amount, page) in enumerate(projects):
            connection.execute(
                "INSERT INTO investments(csv_row,record_type,sector,project_id,project_name,kind,category,"
                "province_or_city,soum_or_district,annual_funding_100th_mnt,total_cost_100th_mnt,"
                "source_url,source_status,fiscal_year,budget_status,source_page) "
                "VALUES (?, 'project', ?, ?, ?, ?, ?, '', '', ?, ?, ?, ?, 2027, ?, ?)",
                (i + 2, sector, code, name, kind, category, amount * 10**11, 99 * 10**11,
                 investment_annex.URL, investment_annex.SUBMITTED, investment_annex.STATUS, page))
        yield connection


@pytest.mark.parametrize(("question", "expected"), [
    ("2027 оны төсвийн төсөлд соёлын салбарын хөрөнгө оруулалтын нийт санхүүжилт хэд вэ?", "10.0 тэрбум"),
    ("2027 оны төсвийн төсөлд соёлын салбарын хэдэн хөрөнгө оруулалтын төсөл тусгагдсан бэ?", "3 төсөл"),
    ("Байгалийн түүхийн музейн барилгын ажилд 2027 онд хэдэн тэрбум төгрөгийн санхүүжилт төлөвлөсөн бэ?", "3.0 тэрбум"),
    ("Соёлын салбарын нийт хөрөнгө оруулалтын хэдэн хувийг музейн хоёр төсөл эзлэх вэ?", "40.0%"),
    ("Соёлын салбарын 2027 оны хөрөнгө оруулалт хэд вэ?", "10.0 тэрбум"),
    ("Соёлын салбарын нийт хөрөнгө оруулалтын хэдэн хувийг музейн төслүүд эзлэх вэ?", "40.0%"),
])
def test_bill_answers_use_annual_funding_and_cite_pages(index, question, expected):
    answer, route = answer_layers(index, SETTINGS, question)
    assert route.dataset == "project_metrics" and not answer.reread_by
    assert "2027" in answer.short and "өргөн мэдүүлсэн" in answer.short and expected in answer.short
    assert investment_annex.URL in answer.sources[0] and "#page=32" in answer.sources[0]
    assert "УТ2003400774" in answer.details
    assert "Спорт цогцолбор" not in answer.details


@pytest.mark.parametrize("question", [
    "2028 онд соёлын салбарын хөрөнгө оруулалтын нийт дүн хэд вэ?",
    "2027 оны батлагдсан төсөвт соёлын салбарын хөрөнгө оруулалтын нийт дүн хэд вэ?",
])
def test_bill_does_not_answer_another_year_or_status(index, question):
    assert answer_layers(index, SETTINGS, question)[0].short == NO_INFO


def test_existing_sample_is_migrated_in_place(tmp_path):
    path = tmp_path / "v14.sqlite3"
    with closing(sqlite3.connect(path)) as old:
        old.executescript("""
            CREATE TABLE investments(id INTEGER PRIMARY KEY, csv_row INTEGER, record_type TEXT, sector TEXT,
                project_id TEXT, project_name TEXT, province_or_city TEXT, soum_or_district TEXT,
                total_cost_100th_mnt INTEGER, funding_2026_100th_mnt INTEGER, source_url TEXT, source_status TEXT);
            INSERT INTO investments VALUES (1,2,'project','Соёл','УТ2403400088','Соёлын төв','Сүхбаатар',
                'Онгон',900000000,500000000,'https://example.org','sample');
            PRAGMA user_version = 14;
        """)
    with closing(db.connect(path, rebuild_if_outdated=True)) as upgraded:
        row = upgraded.execute("SELECT fiscal_year, annual_funding_100th_mnt FROM investments").fetchone()
        assert tuple(row) == (2026, 500000000)
        assert "2026 оны санхүүжилт" in answer_sql(upgraded, "investment", "УТ2403400088").text
        assert "2026 оны санхүүжилт" in answer_layers(upgraded, SETTINGS, "УТ2403400088")[0].text
        assert answer_sql(upgraded, "investment", "2027 оны төслийн жагсаалт").text == NO_INFO


def test_amendment_and_draft_are_independent(index, monkeypatch, tmp_path):
    from budget_rag.ingestion import _load_investment_bill

    csv_path = tmp_path / "amendment.csv"
    csv_path.write_text(
        ",".join(investment_annex.FIELDS) + "\n"
        "22,Соёл,Барилга байгууламж,УТ2003400774,Байгалийн түүхийн музейн барилга,"
        "Улаанбаатар,Хан-Уул,2020,2028,94460.1,130618.4,225309.6,15982.6\n",
        encoding="utf8",
    )
    monkeypatch.setattr(investment_annex, "AMENDMENT_CSV", csv_path)
    monkeypatch.setattr(investment_annex, "AMENDMENT_COUNT", 1)
    with index:
        assert _load_investment_bill(index, amendment=True) == (1, True)
        assert _load_investment_bill(index, amendment=True) == (1, False)
    assert index.execute("SELECT COUNT(*) FROM investments").fetchone()[0] == 5
    for year, amount, url, page in (
        (2026, "16.0 тэрбум", investment_annex.AMENDMENT_URL, 22),
        (2027, "3.0 тэрбум", investment_annex.URL, 32),
    ):
        answer, route = answer_layers(
            index, SETTINGS, f"УТ2003400774 төсөлд {year} онд хэдэн төгрөгийн санхүүжилт тусгасан бэ?"
        )
        assert route.dataset == "project_metrics"
        assert amount in answer.short and str(year) in answer.short
        assert f"{url}#page={page}" in answer.sources[0]
    question = "Соёлын салбарын 2026 оны төсвийн төсөлд хэдэн хөрөнгө оруулалтын төсөл байсан бэ?"
    assert answer_layers(index, SETTINGS, question)[0].short == NO_INFO
