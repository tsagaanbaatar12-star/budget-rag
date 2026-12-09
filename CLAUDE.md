# CLAUDE.md — Budget assistant for the Ministry of Culture, Sports, Tourism and Youth

Guidance for Claude (and humans) working in this repo. Keep it short and current; update it when an
architectural decision changes.

## Purpose

Help Mongolian citizens understand the budget of **"Соёл, спорт, аялал жуулчлал, залуучуудын яам"**
in plain Mongolian: answer questions with sources, explain budget terms, show where money went, and
surface unusual transactions for human review.

The owner is an AI student. Prefer simple, readable code; explain decisions; work one task at a time;
get approval before architectural changes.

## Non-negotiable rules

1. **Numbers come from code, never from the LLM.** Totals, averages, rankings are computed by fixed
   SQL/Python in `sql_answers.py`. The LLM never writes SQL; it only phrases results.
2. **Every answer cites its source** (document + page/section, or CSV row + Shilendans URL).
3. If evidence is missing, say exactly: **"Энэ талаарх мэдээлэл одоогийн санд алга"**.
4. ML output is **"unusual — needs review" (нягтлах)**, never "suspicious", "corrupt" or an accusation.
   Never ask the LLM to judge a person or organization. Many recipients are private individuals
   (prizes, compensation) — treat their names with care in any anomaly view.
5. Do not merge conflicting figures into one number; show both with their status
   (анх баталсан / тодотгосон / төсвийн хязгаар / явцын мэдээ).

## Decisions (2026-12-08)

| Topic | Decision | Why |
|---|---|---|
| Scope | Whole ministry portfolio (culture + sport + tourism + youth), incl. subordinate national orgs; label it | Budget law publishes figures at this level; splitting would invent numbers |
| Out of scope | Dornod/Sukhbaatar local audits (aimag-governed orgs) | Not part of the ministry's budget; keep but tag |
| Numeric answers | Fixed SQL templates over SQLite | Exact, testable, no hallucinated numbers |
| Embeddings | Local `intfloat/multilingual-e5-small` now; compare with `gemini-embedding-001` once the 20-question eval exists | Free, offline; switch only if eval shows it is better |
| LLM | Gemini free tier (`gemini-3.5-flash-lite`); tell the owner before anything costs money | Free for dev; free-tier inputs may be used by Google — fine for public data, mention for citizen questions |
| Database | Local SQLite file (`data/index/budget_rag.sqlite3`); Supabase only if shared writes are needed | Read-only public data; no server to maintain |
| UI (later) | Streamlit only, 3 tabs: Chat, Overview, Review | Pure Python, student-friendly |
| Git | `data/` not versioned, except `data/glossary/`; `eval/` CSVs are versioned | Raw data is large; hand-reviewed files must not be lost |
| Portfolio orgs (2026-12-09) | Shilendans budget type 31 (the ministry + 53 culture bodies, the list on the ministry's own Shilendans page) and 16391 (34 sport bodies). Not: soum/district culture centers (local budgets), Tourism Development Center (Shilendans files it under the environment ministry) | Type 31 is Shilendans' own definition; the ministry's 2025 internal audit covers "Спортын салбарын 32 байгууллага" |
| Payer vs recipient (2026-12-09) | Totals cover the whole portfolio and always show "Төлсөн байгууллагаар" (who paid). A named portfolio org filters by payer; the Mongolian case ending decides the role ("музейд" received, "музей зарцуулсан" / "яамнаас" paid). Transfers between portfolio orgs are flagged (`internal_transfer`) and warned about (double counting) | Label every number; never add the ministry's transfer and the subordinate's spending of it silently |
| Names in answers (2026-12-09) | SQL answers (totals, rankings) show recipient names exactly as Shilendans publishes them, individuals included; names are masked only in the anomaly / Review view | Shilendans already publishes them; an "unusual" label next to a person's name could read as an accusation |

## Layout

```
src/budget_rag/
  config.py       settings from .env (providers, models, TOP_K); TRANSACTIONS_PATH picks the data file
  db.py           SQLite schema + SCHEMA_VERSION (bump when tables change)
  ingestion.py    load corpus.jsonl (embed) + CSVs (budget, transactions, investments)
  months.py       "YYYY-MM" helpers: shift, missing report months
  recipients.py   recipient-name normalization (verified aliases only, each with evidence)
  shilendans.py   polite cached collector for Shilendans form 1116 (`collect`): portfolio org list,
                  month status (submitted / empty / missing), cleaning + privacy
  glossary.py     term matching (stems for inflected forms) + formatting of glossary rows
  anomaly.py      unusual-transaction ML: features, Isolation Forest + LOF, injection recall, reasons
  routing.py      regex router: sql / rag / mixed / unsupported_sql
  sql_answers.py  fixed SQL answers with caveats and row-level citations
  retrieval.py    dense + lexical hybrid search over evidence_chunks
  generation.py   optional OpenAI/Gemini phrasing, evidence-only prompt
  answer.py       glue: route → SQL and/or RAG → formatted answer
  cli.py          `collect`, `ingest`, `ask`, `chat`, `anomalies`
tests/            pytest; tests must not depend on data/ (not in git)
docs/ml_anomaly.md  ML method, results, manual top-10 review (Mongolian)
docs/data_collection.md  how Shilendans data is fetched, cleaned, validated; register conflicts
eval/             hand-reviewed evaluation questions
data/glossary/glossary.csv     owner's plain-language glossary (versioned); exact lookup + embedded for RAG
data/Soyolyn_yam_2026_tosov/   raw + processed data (gitignored); see its README and
                               research_dataset_v2/metadata/coverage_gaps.md
```

Money is stored as **integer hundredths of a tögrög** (`amount_100th_mnt`) to avoid float errors.
Budget CSVs are in **million MNT**; transactions are in **MNT**.

## Commands

```bash
source .venv/bin/activate
pip install -r requirements-dev.txt
PYTHONPATH=src python -m budget_rag collect             # Shilendans 2023-2026 (cached, 1 req/s)
PYTHONPATH=src python -m budget_rag ingest --limit 10   # small smoke test
PYTHONPATH=src python -m budget_rag ingest              # full index
PYTHONPATH=src python -m budget_rag ask "..."
PYTHONPATH=src python -m budget_rag anomalies [--top 10] [--evaluate]
python -m pytest
```

## Roadmap

- [x] Phase 0 — baseline commit, CLAUDE.md, recipient-name fix, tests, smoke test
- [x] Phase 1 — glossary: "X гэж юу вэ?" answered exactly from the glossary; other questions get a
      "Холбогдох нэр томьёо" block; rows also embedded for RAG. Examples are always labelled хийсвэр.
- [ ] Phase 2 — 20-question eval (8 numeric, 8 explanation, 4 not-in-database) + eval script
- [ ] Phase 3 — Streamlit Chat + Overview tabs
- [~] Phase 4 — done: ministry's own Shilendans form 1116, 2022-12..2026-11, 447 rows (2025 matches
      the pilot CSV exactly); aliases extended with register evidence. Still to do: subordinate
      organizations, 2024/2025 budget laws, citizens' budget
- [~] Phase 5 — done: Isolation Forest (main) + LOF, 20 injected anomalies; on 447 rows Recall@20
      70.0% vs 35% sorting by amount (chance 4.3%); manual top-10 review in docs/ml_anomaly.md.
      Still to do: econ_code feature; Review tab in Streamlit
- [ ] Phase 6 — enable Gemini LLM, compare on eval set

## Known data limits

- Transactions: 447 rows from `collect` (falls back to the 82-row 2025 pilot CSV if absent); only the
  ministry's own account (org 4076), all ≥ 5,000,000 MNT, salaries excluded (Shilendans' own 5M limit, so
  nothing below 5M is visible). Missing reports: 2022-01..11, 2024-08 (answers say so).
- Shilendans backend is undocumented (owner approved 2026-12-09): honest User-Agent, 1 req/s, cache;
  bank accounts and addresses are dropped; citizen registers hashed; "***" → `person:hidden`.
- Register numbers have typing errors at the source → never merge recipients by register alone
  (see docs/data_collection.md). Payments to the ministry's own accounts and "Багцын гүйлгээ"
  (batch payouts to many people) hide the final recipient.
- Repeated payments (rows flagged `duplicate_candidate` with the same date, amount, recipient and
  description) are **counted once** and the answer warns how much higher the total would be if they
  were separate payments — **unless** the report(s) right before that month are missing: then one
  copy per missing month is counted as a late payment (`late_payment_for`) and the answer warns how
  much lower the total would be if it was a duplicate (owner decisions 2026-12-09; logic in
  `ingestion.mark_duplicates`). Real case: 2024-09 rent + building service, 2024-08 report missing.
- 2026 monthly schedule units are unverified; investment CSV is a sample, not a full list.
- Procurement ceilings (verified 2026-12-09, Government resolution No. 02 of 2024-01-03, under
  procurement law art. 10.12; unit million MNT): direct purchase ≤ 20 for goods/works/services;
  comparison ≤ 100 goods, 150 works, 100 services. They apply to a purchase's budgeted cost, not to
  one payment. Before 2024-01-03 resolution No. 124 (2021) applied — its numbers are unverified, so
  don't use a ceiling for 2023 rows. Ministry rows since 2024-01-03: 40 at 18–20M vs 3 at 20–22M,
  but 23 of the 40 are one monthly rent — a "just below ceiling" feature must skip regular series.
- ML: "just below ceiling" feature not implemented yet (owner/accountant to decide). Repeats require same
  recipient + amount + description within 7 days; ratio counts only "larger than usual".
  Shilendans descriptions can be copy-pasted (e.g. "6-р сар" used for Jun–Oct) — don't trust them blindly.
