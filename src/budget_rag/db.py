from __future__ import annotations

import sqlite3
from tempfile import TemporaryDirectory
from contextlib import closing
from pathlib import Path


# Also used by the v14 migration. Existing rows all come from the 2026 sample.
INVESTMENT_COLUMNS = (
    "fiscal_year INTEGER NOT NULL DEFAULT 2026",
    "budget_status TEXT NOT NULL DEFAULT 'тодотголын хавсралтын түүвэр'",
    "category TEXT NOT NULL DEFAULT ''",
    "kind TEXT NOT NULL DEFAULT ''",
    "start_year INTEGER",
    "end_year INTEGER",
    "initial_cost_100th_mnt INTEGER",
    "latest_cost_100th_mnt INTEGER",
    "source_page INTEGER",
)
# Added by v18 to tables that older indexes already have.
NEW_COLUMNS = {
    "investments": ("governor TEXT NOT NULL DEFAULT ''", "as_of TEXT NOT NULL DEFAULT ''",
                    "law_no TEXT NOT NULL DEFAULT ''"),
    "report_months": ("line_count INTEGER", "note TEXT NOT NULL DEFAULT ''"),
}

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS evidence_chunks (
    chunk_id TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    search_text TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    embedding BLOB NOT NULL,
    embedding_model TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget_facts (
    id INTEGER PRIMARY KEY,
    source_row INTEGER NOT NULL,
    status TEXT NOT NULL,
    agency TEXT NOT NULL,
    fiscal_year INTEGER NOT NULL,
    measure TEXT NOT NULL,
    amount_100th_mnt INTEGER NOT NULL,
    source_url TEXT NOT NULL,
    as_of TEXT NOT NULL,
    note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    csv_row INTEGER NOT NULL,
    report_month TEXT NOT NULL,
    source_row_no TEXT NOT NULL,
    transaction_date TEXT NOT NULL,
    amount_100th_mnt INTEGER NOT NULL,
    recipient_name TEXT NOT NULL,          -- exactly as written in the source
    recipient_canonical TEXT NOT NULL,     -- normalized by recipients.py; use for grouping
    transaction_description TEXT NOT NULL,
    source_url TEXT NOT NULL,
    duplicate_candidate INTEGER NOT NULL,  -- flag copied from the source CSV
    date_month_mismatch INTEGER NOT NULL,
    duplicate_of INTEGER,                  -- csv_row of the counted copy; NULL = counted in totals
    late_payment_for TEXT,                 -- "YYYY-MM": counted copy that probably pays a missing month
    econ_code TEXT NOT NULL DEFAULT '',    -- economic classification code, e.g. 210304
    econ_name TEXT NOT NULL DEFAULT '',    -- e.g. "Байрны түрээс"
    recipient_id TEXT NOT NULL DEFAULT '', -- org register digits; 'person:<hash>' / 'person:hidden'; '' unknown
    org_id INTEGER NOT NULL DEFAULT 4076,  -- the organization that PAID (Shilendans org id)
    org_name TEXT NOT NULL DEFAULT '',
    org_group TEXT NOT NULL DEFAULT 'Яам', -- "Яам" / "Соёлын харьяа" / "Спортын салбар"
    internal_transfer INTEGER NOT NULL DEFAULT 0, -- 1 = the recipient is itself a portfolio organization
    amount_error INTEGER NOT NULL DEFAULT 0,      -- 1 = impossible amount (> the portfolio's 2026 budget): summed as
                                                  -- published, always warned about, never in the ML
    date_blank INTEGER NOT NULL DEFAULT 0,        -- 1 = no date at the source; transaction_date = report month's 1st
    non_spending TEXT NOT NULL DEFAULT '',        -- '' = spending; else balance_return / own_transfer /
                                                  -- revenue_transfer (ingestion.non_spending_kind); never summed as spending
    payer_account TEXT NOT NULL DEFAULT ''        -- the paying org's treasury account (matches budget_execution)
);
CREATE TABLE IF NOT EXISTS organizations (
    org_id INTEGER PRIMARY KEY,
    org_name TEXT NOT NULL,
    org_group TEXT NOT NULL,
    sector TEXT NOT NULL,
    location TEXT NOT NULL,                -- "Улаанбаатар" / "Аймаг"
    budget_governor INTEGER NOT NULL,      -- 1 ТЕЗ, 2 ТТЗ, 3 ТШЗ
    register_no TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_months (
    org_id INTEGER NOT NULL,
    report_month TEXT NOT NULL,
    status TEXT NOT NULL,                  -- "submitted" / "empty" (nothing over 5M) / "missing" / "no_form"
    """ + ",\n    ".join(NEW_COLUMNS["report_months"]) + """,  -- lines in the published form; why none was usable
    PRIMARY KEY (org_id, report_month)
);
CREATE TABLE IF NOT EXISTS budget_execution (  -- Shilendans form 1590, the newest report of each year
    org_id INTEGER NOT NULL,
    year INTEGER NOT NULL,
    report_month TEXT NOT NULL,            -- amounts are cumulative from January to this month
    line_no INTEGER NOT NULL,
    account TEXT NOT NULL,                 -- treasury account; matches transactions.payer_account
    econ_code TEXT NOT NULL,
    econ_name TEXT NOT NULL,
    is_detail INTEGER NOT NULL,            -- 1 = no other line is its part; sum only these (no double counting)
    account_check TEXT NOT NULL,           -- details vs. the report's own total: match / mismatch / unchecked
    approved_year_100th_mnt INTEGER NOT NULL,
    executed_100th_mnt INTEGER NOT NULL,
    source_url TEXT NOT NULL,
    PRIMARY KEY (org_id, year, line_no)
);
-- Every published form 1590 report, month by month. budget_execution above keeps one report per year, so yearly
-- totals never add two cumulative reports; these tables answer "until September" and "planned to date".
CREATE TABLE IF NOT EXISTS execution_reports (
    org_id INTEGER NOT NULL,
    report_month TEXT NOT NULL,
    status TEXT NOT NULL,                  -- "submitted" / "empty" / "missing" / "no_form" / "error"
    data_id INTEGER,                       -- the newest valid submission
    submitted_at TEXT NOT NULL,
    submissions INTEGER NOT NULL,          -- more than 1: the report was revised
    line_count INTEGER NOT NULL,
    source_url TEXT NOT NULL,
    checked_on TEXT NOT NULL,
    PRIMARY KEY (org_id, report_month)
);
CREATE TABLE IF NOT EXISTS execution_accounts (  -- one treasury account of one monthly report
    org_id INTEGER NOT NULL,
    report_month TEXT NOT NULL,
    account TEXT NOT NULL,
    basis TEXT NOT NULL,                   -- "total" (НИЙТ ЗАРЛАГА line) / "lines" (added up) / "rejected"
    reason TEXT NOT NULL,                  -- why rejected, or what differs although the total is usable
    approved_year_100th_mnt INTEGER,       -- NULL: not published as a number, never 0
    approved_to_date_100th_mnt INTEGER,
    executed_100th_mnt INTEGER,
    states TEXT NOT NULL,                  -- those three amounts: v number, 0 reported zero, b blank, x not a number
    PRIMARY KEY (org_id, report_month, account)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS execution_lines (  -- detail and total spending lines of the reports
    org_id INTEGER NOT NULL,
    report_month TEXT NOT NULL,
    line_no INTEGER NOT NULL,
    account TEXT NOT NULL,
    econ_code TEXT NOT NULL,
    name_id INTEGER NOT NULL REFERENCES execution_names(id),
    is_detail INTEGER NOT NULL,
    approved_year_100th_mnt INTEGER,
    approved_to_date_100th_mnt INTEGER,
    executed_100th_mnt INTEGER,
    states TEXT NOT NULL,
    PRIMARY KEY (org_id, report_month, line_no)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS execution_names (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS audited_facts (  -- figures read from audit reports, as printed (audited_facts.csv)
    id INTEGER PRIMARY KEY,
    fiscal_year INTEGER NOT NULL,
    section TEXT NOT NULL,                 -- "execution", "additional_financing", "capital", "programme"
    code TEXT NOT NULL,
    item TEXT NOT NULL,
    measure TEXT NOT NULL,                 -- "approved", "funded", "executed", "unspent", "rate" ...
    unit TEXT NOT NULL,                    -- "mnt" (hundredths in value_100th) or "percent"
    value_100th INTEGER,                   -- NULL: the printed cell is blank
    page INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    source_title TEXT NOT NULL,
    source_url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS national_budget (  -- Монгол Улсын төсвийн тухай хууль (budget_law.py)
    fiscal_year INTEGER NOT NULL,
    status TEXT NOT NULL,                  -- "анх баталсан хууль" / "тодотгосон хууль"
    as_of TEXT NOT NULL,                   -- date of that version of the law
    article TEXT NOT NULL,                 -- "3" revenue, "4" balanced revenue, "5" debt principal,
                                           -- "6.1" spending, "6.2" on-lending, "7" expenditure, "8" investment
    row_no INTEGER NOT NULL,               -- Д/д in the article's table; 0 = the article's single figure
    governor TEXT NOT NULL,                -- төсвийн ерөнхийлөн захирагч (ТЕЗ); '' for a single figure
    item TEXT NOT NULL,                    -- '' = the ТЕЗ total; else a part, e.g. "Татварын ерөнхий газар"
    level INTEGER NOT NULL,                -- 0 total, 1 part of the total, 2 "үүнээс ..." part of the part above
    amount_100th_mnt INTEGER NOT NULL,
    source_url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS national_revenue (  -- нэгдсэн төсвийн орлого төрлөөр, ҮСХ (national_revenue.py)
    period TEXT NOT NULL,                  -- "YYYY-MM": actual revenue from January to that month (гүйцэтгэл)
    code TEXT NOT NULL,                    -- NSO category code
    item TEXT NOT NULL,                    -- e.g. "Нэмэгдсэн өртгийн албан татвар"
    parent_code TEXT NOT NULL,             -- the category it is part of; '' for the grand total
    level INTEGER NOT NULL,                -- 0 total, 1 funds/balanced, 2 tax/non-tax/capital/grants, 3 tax type, 4 part
    amount_100th_mnt INTEGER NOT NULL,
    updated TEXT NOT NULL,                 -- when the NSO last updated the table
    source_url TEXT NOT NULL,
    PRIMARY KEY (period, code)
);
CREATE TABLE IF NOT EXISTS local_revenue (  -- орон нутгийн төсвийн орлого төрлөөр, ҮСХ (national_revenue.py)
    year INTEGER NOT NULL,                 -- a whole year (гүйцэтгэл)
    code TEXT NOT NULL,                    -- NSO category code of DT_NSO_0800_004V1
    item TEXT NOT NULL,                    -- e.g. "Орлогын албан татвар"
    amount_100th_mnt INTEGER NOT NULL,
    updated TEXT NOT NULL,
    source_url TEXT NOT NULL,
    PRIMARY KEY (year, code)
);
CREATE TABLE IF NOT EXISTS population (  -- хүн амын тоо аймаг, нийслэл, хот/хөдөөгөөр, ҮСХ (population.py)
    year INTEGER NOT NULL,
    place TEXT NOT NULL,                   -- "Улсын дүн", "Улаанбаатар" or an aimag
    area TEXT NOT NULL CHECK(area IN ('all', 'urban', 'rural')),
    people INTEGER NOT NULL CHECK(people >= 0),
    updated TEXT NOT NULL,
    source_url TEXT NOT NULL,
    PRIMARY KEY (year, place, area)
);
CREATE TABLE IF NOT EXISTS investments (
    id INTEGER PRIMARY KEY,
    csv_row INTEGER NOT NULL,
    record_type TEXT NOT NULL,
    sector TEXT NOT NULL,
    project_id TEXT NOT NULL,
    project_name TEXT NOT NULL,
    province_or_city TEXT NOT NULL,
    soum_or_district TEXT NOT NULL,
    total_cost_100th_mnt INTEGER,
    annual_funding_100th_mnt INTEGER,
    source_url TEXT NOT NULL,
    source_status TEXT NOT NULL,
    """ + ",\n    ".join(INVESTMENT_COLUMNS + NEW_COLUMNS["investments"]) + """
);
CREATE TABLE IF NOT EXISTS sync_state (
    dataset TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    embedding_model TEXT NOT NULL DEFAULT '',
    loaded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_transactions_recipient ON transactions(recipient_canonical);
CREATE TABLE IF NOT EXISTS culture_statistics (
    year INTEGER NOT NULL,
    scope TEXT NOT NULL,
    metric TEXT NOT NULL,
    visits INTEGER NOT NULL CHECK(visits >= 0),
    page INTEGER NOT NULL CHECK(page > 0),
    source_url TEXT NOT NULL,
    PRIMARY KEY(year, scope, metric)
);
CREATE INDEX IF NOT EXISTS ix_transactions_month ON transactions(report_month);
CREATE INDEX IF NOT EXISTS ix_transactions_org ON transactions(org_id);
CREATE INDEX IF NOT EXISTS ix_budget_year_status ON budget_facts(fiscal_year, status);
CREATE INDEX IF NOT EXISTS ix_investments_project_id ON investments(project_id);
"""

# Bump this number whenever a table in SCHEMA changes. The index file is only a
# cache built from data/, so an outdated one is simply rebuilt by `ingest`.
SCHEMA_VERSION = 18
# v13 lacks local_revenue. v13 and v14 have the 2026 sample. v16 lacks population. v17 lacks the monthly execution
# and audited figures and NEW_COLUMNS. Upgrade without re-embedding.
ADDITIVE_SINCE = {13, 14, 15, 16, 17}


def publish_index(source: Path, target: Path) -> dict[str, int]:
    """Publish a scrubbed SQLite copy and leave the source index untouched."""
    from .privacy import HIDDEN_RECIPIENT_PREFIX, hide_recipient, mask_identifiers, payment_description

    if source.resolve() == target.resolve():
        raise ValueError("The public copy must have a different path from the source index.")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Publish only after redacting and compacting the entire copy.
    with TemporaryDirectory(dir=target.parent) as directory:
        staging = Path(directory) / "index.sqlite3"
        with closing(connect_readonly(source)) as connection:
            connection.execute("VACUUM INTO ?", (str(staging),))
        with closing(sqlite3.connect(staging)) as copy:
            rows = copy.execute(
                "SELECT id, recipient_name, recipient_canonical, recipient_id, transaction_description, econ_name "
                "FROM transactions ORDER BY id"
            ).fetchall()
            hidden = {}
            # Give the whole existing group one label, including spelling variants and rows with a missing ID.
            used_names = {canonical for _, _, canonical, _, _, _ in rows}
            label_number = 0
            for _, name, canonical, register, _, _ in rows:
                if canonical.startswith(HIDDEN_RECIPIENT_PREFIX) or canonical in hidden:
                    continue
                if hide_recipient(name, register) or hide_recipient(canonical, register):
                    label_number += 1
                    label = f"{HIDDEN_RECIPIENT_PREFIX}{label_number}"
                    while label in used_names:
                        label_number += 1
                        label = f"{HIDDEN_RECIPIENT_PREFIX}{label_number}"
                    hidden[canonical] = label

            updates = []
            registers = 0
            private_rows = 0
            for row_id, name, canonical, register, description, econ_name in rows:
                label = hidden.get(canonical)
                public_id = register
                if label:
                    private_rows += 1
                    description = payment_description(description, name, "person:hidden")
                    if canonical != name:
                        description = payment_description(description, canonical, "person:hidden")
                    name = canonical = label
                    public_id = "person:hidden"
                registers += register.startswith("person:") and register != public_id
                updates.append((name, canonical, public_id, mask_identifiers(description),
                                mask_identifiers(econ_name), row_id))
            with copy:
                copy.executemany(
                    "UPDATE transactions SET recipient_name=?, recipient_canonical=?, recipient_id=?, "
                    "transaction_description=?, econ_name=? WHERE id=?", updates
                )
            copy.execute("VACUUM")
        staging.replace(target)
    return {"bytes": target.stat().st_size, "hidden_registers": registers, "private_rows": private_rows}


def connect_readonly(path: Path) -> sqlite3.Connection:
    """For the web app: opens the index read-only, so a page can never change the data."""
    if not path.is_file():
        raise RuntimeError(f"Индекс олдсонгүй ({path}). `python -m budget_rag ingest`-ийг ажиллуулна уу.")
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    if connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        connection.close()
        raise RuntimeError("Индексийн бүтэц хуучирсан байна. `python -m budget_rag ingest`-ийг дахин ажиллуулна уу.")
    return connection


def connect(path: Path, *, rebuild_if_outdated: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    if tables and version != SCHEMA_VERSION and version not in ADDITIVE_SINCE:
        if not rebuild_if_outdated:
            connection.close()
            raise RuntimeError(
                "Индексийн бүтэц хуучирсан байна. `python -m budget_rag ingest`-ийг дахин ажиллуулна уу."
            )
        for table in tables:
            connection.execute(f'DROP TABLE IF EXISTS "{table}"')
    connection.executescript(SCHEMA)
    if version in ADDITIVE_SINCE:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(investments)")}
            if "funding_2026_100th_mnt" in columns:
                connection.execute("ALTER TABLE investments RENAME COLUMN funding_2026_100th_mnt "
                                   "TO annual_funding_100th_mnt")
                for definition in INVESTMENT_COLUMNS:
                    connection.execute(f"ALTER TABLE investments ADD COLUMN {definition}")
            for table, definitions in NEW_COLUMNS.items():
                held = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                for definition in definitions:
                    if definition.split()[0] not in held:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    else:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return connection


def reported_months(connection: sqlite3.Connection) -> dict[int, set[str]]:
    """{org_id: months that have a report (with lines or "nothing to report")}.

    "missing" (no submission) and "no_form" (the org has no such form that year) are
    both months without a report.

    Uses the collector's report_months table. Older single-organization files have
    no such table; then every month with at least one transaction counts as reported.
    """
    rows = connection.execute("SELECT org_id, report_month FROM report_months WHERE status IN ('submitted', 'empty')").fetchall()
    if not rows and not connection.execute("SELECT 1 FROM report_months LIMIT 1").fetchone():
        rows = connection.execute("SELECT DISTINCT org_id, report_month FROM transactions").fetchall()
    result: dict[int, set[str]] = {}
    for org_id, month in rows:
        result.setdefault(int(org_id), set()).add(month)
    return result
