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

## Layout

```
src/budget_rag/
  config.py       settings from .env (providers, models, TOP_K)
  db.py           SQLite schema + SCHEMA_VERSION (bump when tables change)
  ingestion.py    load corpus.jsonl (embed) + CSVs (budget, transactions, investments)
  recipients.py   recipient-name normalization (verified aliases only)
  glossary.py     term matching (stems for inflected forms) + formatting of glossary rows
  anomaly.py      unusual-transaction ML: features, Isolation Forest + LOF, injection recall, reasons
  routing.py      regex router: sql / rag / mixed / unsupported_sql
  sql_answers.py  fixed SQL answers with caveats and row-level citations
  retrieval.py    dense + lexical hybrid search over evidence_chunks
  generation.py   optional OpenAI/Gemini phrasing, evidence-only prompt
  answer.py       glue: route → SQL and/or RAG → formatted answer
  cli.py          `ingest`, `ask`, `chat`
tests/            pytest; tests must not depend on data/ (not in git)
docs/ml_anomaly.md  ML method, results, manual top-10 review (Mongolian)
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
- [ ] Phase 4 — collect more data: Shilendans transactions 2023–2026 (backend at
      `back.shilendans.gov.mn/proxy/`, undocumented — be polite, cache), 2024/2025 budget laws,
      citizens' budget; recipient alias table; units/dates normalized
- [~] Phase 5 — done on the 82 rows: Isolation Forest (main) + LOF, 20 injected anomalies, Recall@20
      75.5% vs 51% for sorting by amount; manual top-10 review in docs/ml_anomaly.md.
      Still to do: retrain on Phase 4 data; Review tab in Streamlit
- [ ] Phase 6 — enable Gemini LLM, compare on eval set

## Known data limits

- Transactions CSV: 82 rows, 2025, one Shilendans org page (4076); all ≥ 5,000,000 MNT (disclosure
  threshold), so "just-below-threshold" features are impossible with this data.
- Repeated payments (rows flagged `duplicate_candidate` with the same date, amount, recipient and
  description) are **counted once** and the answer warns how much higher the total would be if they
  were separate payments (owner decision 2026-12-09; logic in `ingestion.mark_duplicates`).
- 2026 monthly schedule units are unverified; investment CSV is a sample, not a full list.
- ML: "just below threshold" feature not implemented (no sub-5M data). Repeats require same
  recipient + amount + description within 7 days; ratio counts only "larger than usual".
  Shilendans descriptions can be copy-pasted (e.g. "6-р сар" used for Jun–Oct) — don't trust them blindly.
