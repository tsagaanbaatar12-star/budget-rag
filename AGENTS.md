# AGENTS.md — Budget assistant for the Ministry of Culture, Sports, Tourism and Youth

Guidance for Codex (and humans) working in this repo. Keep it short and current; update it when an
architectural decision changes.

## Purpose

Help Mongolian citizens understand the budget of **"Соёл, спорт, аялал жуулчлал, залуучуудын яам"**
in plain Mongolian: answer questions with sources, explain budget terms, show where money went, and
surface unusual transactions for human review.

The owner is an AI student. Prefer simple, readable code; explain decisions; work one task at a time;
get approval before architectural changes.

## Non-negotiable rules

1. **Numbers come from code, never from the LLM.** Totals, averages, rankings are computed by fixed
   SQL/Python dispatched by `sql_answers.py`. The LLM never writes SQL; it only phrases results.
2. **Every answer cites its source** (document + page/section, or CSV row + Shilendans URL).
3. If evidence is missing, say exactly: **"Энэ талаарх мэдээлэл одоогийн санд алга"**.
4. ML output is **"unusual — needs review" (нягтлах)**, never "suspicious", "corrupt" or an accusation.
   Never ask the LLM to judge a person or organization. Many recipients are private individuals
   (prizes, compensation) — treat their names with care in any anomaly view.
5. Do not merge conflicting figures into one number; show both with their status
   (анх баталсан / тодотгосон / төсвийн хязгаар / явцын мэдээ).

## Structured Query Planner (2026-12-14)

`planner.plan_question` resolves supported requests before the existing Gemini re-read.
Its supported plans cover enacted ministry budgets, named organizations' execution reports, individual
investment-annex entries and group salary rankings. It also compares one organization across two years, or two
organizations in one year, using the same form 1590 measure. Spending and execution rates require equivalent
reporting months. `sql_answers.execute_plan` calls fixed calculations
with the validated fields. The existing router remains available for other questions. Gemini may propose
named-organization execution in the existing re-read, with the year and full organization name checked against
the original question and the index. Model output never contains the data values used for a result.
For one message with multiple requests, the answer engine preserves shared report queries and resolves
each independent request through the normal planner. Only unambiguous references within that message
inherit the subject or period. Sources and missing information are kept with the relevant part.
Use the 350 development questions to measure changes. Reserve the other 150 for a separate evaluation.

## Conversation context

The Streamlit session keeps typed values only (years, organizations, measure, law version, project) for short
follow-ups such as «2025 оных нь?», «урсгал зардал нь?» or «гүйцэтгэл нь?» (`conversation.py`), and every
follow-up is calculated again. A message is a follow-up only when all of its words are understood; a value it
names replaces the old one; any other question inherits nothing and replaces or clears the context. When two
organizations or two compared years are in the context, or a name or measure is not clear, the answer asks.
Payment rankings keep the typed form 1116 filters for a recipient’s transaction breakdown. Each row shows
its description with sensitive values masked and its source. A total paid to one named recipient keeps the same filters. Other
payment, salary and spending-kind questions start no context. "What work was done" is answered only from a
document linked to that payment (`payment_evidence.py`). The same recipient, title or amount is not a link.
To add a document, read it and add a record with its URL, issuer, date, page, status and identifiers to
`payment_documents.json`.
Clearing the chat clears it. No question or
answer text is kept in the context, nothing new is stored, and follow-ups are not sent to an external model.
The development benchmark uses the same turn function for its follow-up cases.

## Data coverage

`sql_coverage.check_coverage` describes what the current index holds by dataset, period and scope.
`coverage_requests` handles explicit coverage questions in chat. For monthly form 1590 totals, the
planner sums only usable records of organizations at the requested cut-off. Other months and unavailable
reports are shown separately. Form 1116 filing states do not imply zero spending. Cite the organization
page when an exact monthly report URL cannot be constructed.

## Row verification

The answer renderer re-reads claims attached to ministry budget rows, headline state budget figures and
structured single-project annex fields. It checks the stored amount, fiscal year, version and citation,
including the CSV source row or PDF page where applicable. It also checks the displayed rounded value.
A mismatch withholds the affected SQL result. This verifies consistency with the active index.
Reported-payment totals also re-select the scoped, deduplicated rows and verify their total and monthly
citations before display. Generated document explanations require a citation on every claim. A local
check compares the cited passage's terms, numbers, units, and explicit negation. A failed check displays
source excerpts. This screen catches mismatches in the indexed text. Semantic equivalence and external
link availability require separate checks.

## Decisions (2026-12-08)

| Topic | Decision | Why |
|---|---|---|
| Scope | Whole ministry portfolio (culture + sport + tourism + youth), incl. subordinate national orgs; label it | Budget law publishes figures at this level; splitting would invent numbers |
| Out of scope | Dornod/Sukhbaatar local audits (aimag-governed orgs) | Not part of the ministry's budget; keep but tag |
| Numeric answers | Fixed SQL templates over SQLite | Exact, testable, no hallucinated numbers |
| Embeddings | Local `intfloat/multilingual-e5-small` now. Compared 2026-12-10/11 with `eval --retrieval` (search alone; `eval/retrieval_questions.csv` 29 + the 8 evaluation questions with a gold document = 37, drafted by Claude, owner to review; gold chunk's rank in the first 10, by the app's mixed score and by meaning alone). Full index, e5-small: mixed Hit@1 59%, Hit@5 81%, MRR 0.679; meaning 41% / 62% / 0.483. **multilingual-e5-base: not better** (mixed 59% / 76% / 0.657; main 20 18/20 vs 19/20; 32 vs 17 ms per query, 1.33 vs 1.03 GB). **gemini-embedding-001 on a 900-chunk subset** (the free tier embeds 1,000 texts a day per project, each text of a batch counts; every narrow gold chunk kept, the rest a seed-0 sample; the same subset for both): Gemini mixed 76% / 97% / 0.825, meaning 68% / 89% / 0.755; e5-small on it mixed 70% / 84% / 0.763, meaning 46% / 65% / 0.524. Measured with a key of a separate Google project (`GEMINI_API_EVAL` in `.env`), so the app's quota is untouched. **Switched 2026-12-11 (owner)**: the index is embedded with gemini-embedding-001 (3072 dims); full index (1,363 chunks): mixed 73% / 89% / 0.802, meaning 65% / 86% / 0.719 (e5-small 59% / 81% / 0.679), main 20 19/20 (gold document 7/7), hard 16 without Gemini re-reading 8/16 (as with e5: routing failures); the e5 index is kept as `data/index/budget_rag_e5-small.sqlite3`; the web app follows the index's model (`webapp.follow_index_embedding`; a model named in the Secrets wins); a question's vector is one try with a 15 s timeout (`embeddings.QUERY_TIMEOUT`), and when it fails or there is no key the search ranks by words alone and the answer says so (`retrieval.embed_question`, `WORDS_ONLY_NOTE`); an index made with another model raises instead of answering "санд алга" (`retrieval.rank`); `ingest` embeds only new or changed chunks | Free, offline; switch only if eval shows it is better. A switch costs a Gemini request per document-search question (the app's free tier: 1,000 a day), sends those questions to Google, and two days of free quota per full re-embed; chunks are ≤ 359 tokens (median 196), so Gemini's longer input limit does not matter |
| LLM | Gemini free tier (`gemini-3.5-flash-lite`); tell the owner before anything costs money | Free for dev; free-tier inputs may be used by Google — fine for public data, mention for citizen questions |
| Database | Local SQLite file (`data/index/budget_rag.sqlite3`); Supabase only if shared writes are needed | Read-only public data; no server to maintain |
| UI (later) | Streamlit only, 3 tabs: Chat, Overview, Review | Pure Python, student-friendly |
| Git | `data/` not versioned, except `data/glossary/`; `eval/` CSVs are versioned; `deploy/budget_rag.sqlite3` (the web app's public index copy) is versioned since 2026-12-10 | Raw data is large; hand-reviewed files must not be lost; the server needs the index |
| Portfolio orgs (2026-12-09) | Shilendans budget type 31 (the ministry + 53 culture bodies, the list on the ministry's own Shilendans page) and 16391 (34 sport bodies), **and 6 aimag departments since 2026-12-16** (`shilendans.AUDITED_ORGS`: culture in Өвөрхангай, Дархан-Уул, Дорноговь, Сэлэнгэ, Завхан, sport in Орхон): 94 in all. Not: soum/district culture centers (local budgets), Tourism Development Center (Shilendans files it under the environment ministry) | Type 31 is Shilendans' own definition; the ministry's 2025 internal audit covers "Спортын салбарын 32 байгууллага". The 6: Shilendans files them under their aimag, the consolidated audit of the 2025 budget lists them (pages 49–50), the owner added them. They count in every year although only 2025 is proven, as for most of the others (`roster.py`) |
| Payer vs recipient (2026-12-09) | Totals cover the whole portfolio and always show "Төлсөн байгууллагаар" (who paid). A named portfolio org filters by payer; the Mongolian case ending decides the role ("музейд" received, "музей зарцуулсан" / "яамнаас" paid). Transfers between portfolio orgs are flagged (`internal_transfer`) and warned about (double counting) | Label every number; never add the ministry's transfer and the subordinate's spending of it silently |
| Reporting completeness (2026-12-09) | Collect Shilendans form 1590 (budget execution by treasury account + econ code; the newest report of each year) and compare its non-salary spending with the payments reported in form 1116, per account and code. Org-years with no form, missing months, a spending line ≥ months × 5M with no payment, a regular > 5M payment absent in an "empty"/missing month, or reported ≥ 20M and ≥ 10% more than spent go to a "тайлагналт дутуу — нягтлах" list (`completeness`). A 1590 account whose detail lines do not add up to its own "НИЙТ ЗАРЛАГА" is not compared | The owner wants under-reporting surfaced prominently; Rule 4 still applies — the list states facts and legitimate causes (salaries and < 5M are not required), never "suspicious" |
| Non-spending payments (2026-12-09) | Balance returns ("үлдэгдэл төвлөрүүлэв", "төвлөрүүлэх шилжүүлэг", "санхүүжилт буцаан татав"), own-account transfers ("Данс хооронд шилжүүлэв", "шинэ дансанд шилжүүлэв") and revenue transfers ("Орлого төвлөрүүлэв", "орлого хаав") are tagged in `transactions.non_spending` (`ingestion.non_spending_kind`), left out of spending totals, the completeness comparison and the ML, and every answer lists each kind per organization and year; a question about one kind is answered from it | Not spending: form 1590 books returns under 261090, apart from expenses; transfers never leave the org. "Гэрээний үлдэгдэл төлбөр", "дэлгүүрийн буцаалт", "Ахмадын сан", "орлогоос урамшуулал" and mistaken receipts ("нэр данс зөрүү", "НДЗ", "буцсан орлого": the same words mean a refund to the sender or a move to the right own account) stay as spending |
| Payment accounts (2026-12-09) | A payment from an account ending "34410" counts as a payment from the budget account with the same leading digits and "34010" (`completeness.budget_account`); answers show that part separately. Other look-alike pairs (34430/34030, 34401/34001 …) are not merged | Owner's statement; the other pairs are unverified. In 21 org-years the 34410 account pays more than the 34010 budget spent (money from outside the org's budget, e.g. event funding) — stated as a possible cause |
| Late payment after an "empty" month (2026-12-09) | A repeated payment also counts as late when the month before was reported "empty" but the payment is regular (same org, recipient, amount > 5M in ≥ 3 months) | The ministry's 2024-08 report is "empty" yet its monthly rents were paid twice on 2024-09-11 |
| Possibly wrong data (2026-12-09) | **Answers report data as published and say when it may be wrong**: every published amount is summed, incl. impossible ones (`amount_error`) and spending larger than the payer's whole yearly budget (form 1590, all accounts); `completeness.doubtful_amounts` names them, and the line under the headline gives the total without them. **The ML learns only from unbiased rows** (`anomaly.excluded_rows`, printed by `anomalies --evaluate`): doubtful amounts, non-spending, code 122005 (financing received), bounced/mistaken payments ("нэр данс зөрүү", "НДЗ", "андуурсан"), blank dates, blank recipients | Owner's rule: the assistant stays true to the source; biased rows would teach the model wrong "normal". Real cases: Bayankhongor sport dept 2023 "paid" 96.2bn (budget 2.2bn; code 122005, no description), Zavkhan sport dept heating 5.5bn (budget 1.2bn), Arkhangai 14.7 and 5.8 quadrillion ₮ |
| Maybe not spending (2026-12-10) | Code 122005 rows (`ingestion.is_financing_received`) and repayable loans (`ingestion.is_repayable_loan`: "эргэн/эргэж төлөгдөх … зээл", not "нөхцөлгүй") stay in totals as published; a line under the headline says what they may be and gives the total without them ("Дээрх бүгдийг хасвал …" when there are several kinds), a caveat lists them, rankings mark them. Loans stay in the ML (a real, unusual payment); 122005 rows do not | Owner: keep them counted. Evidence: form 1590 lists 122005 among revenue and grants, and 23 of the 37 rows name Сангийн яам / Төрийн сан as recipient ("8-р сарын санхүүжилт"). The film fund's 1bn to ХААН банк says "эргэн төлөгдөх хөнгөлөлттэй зээл" — a loan through a bank, not a grant to people (the owner first read it as a grant; told) |
| National budget (2026-12-10) | Mongolia's state budget (улсын төсөв) is parsed from the saved legalinfo page of the budget law (`budget_law.py` → `national_budget`): articles 3 (revenue by ТЕЗ and collecting agency), 4, 5, 6.1 (spending by ТЕЗ), 6.2, 7, 8, both versions (анх баталсан / тодотгосон). Questions with "улсын төсөв" get totals, the ministry's share of article 7 and, when asked, every ТЕЗ sorted or who collects revenue; the law in force by default, "анх" → first enacted, the other version shown beside each total | Owner asked for national context (total, the ministry's share, main revenue sources). The portfolio scope stays: the national figures are context, not analysed further. Article 7 is the law's own total; each row and 7 = 6.1 + 6.2 − 5 are checked when parsing |
| Budget laws 2024, 2025 (2026-12-10) | Saved from legalinfo (lawId 16960457247471, 17333359498301) into `data/.../laws/`, parsed by the same `budget_law.py`. legalinfo serves no "Анхны эх" tab for them, so only the final amended version is read (2024-08-30, 2025-07-09); the first-enacted figures are said to be missing, never guessed. The ministry's budget for a year without `budget_facts` comes from the law's article 6.1 (`sql_answers.ministry_law_by_year`); "жил бүр", "оноор", two years named … → one line per year with the change from the year before; the Overview has "Яамны төсөв оноор" (table + current/capital bars) | Owner approved the download for year-to-year comparison. All 6.1 + 6.2 − 5 = 7 checks hold to 0.3M. The ministry: 575.3bn (2.54%) in 2024, 440.9bn (1.95%) in 2025, 457.5bn (1.91%) in 2026; nominal, no inflation adjustment |
| Question counts (2026-12-10) | `usage.py`: the web app counts questions per day (Mongolian time) by route, "санд алга", Latin letters, Gemini, errors — **never the text**, no time of day, session or IP; a SQLite file of its own (`data/usage/`, `BUDGET_RAG_USAGE`, "off" disables); `usage` CLI and `?usage=1` in the app show it; a counting failure never breaks an answer. **Kinds too** (owner, 2026-12-10): `topic` = the template that answered (`question_types.TOPICS`, from `sql_answers.template_of`), `need` = a calculation no template makes (`NEEDS`: average, by month, group of orgs, compare, plan vs actual, category, project, salary, other body, missing year; Gemini's `need` when it re-read the question anyway, else keywords; "other" when unanswered), the first year named. **Supabase** (free) when `SUPABASE_URL` + `SUPABASE_KEY` (publishable key) are set: a background call of `record_question` (`deploy/supabase_question_counts.sql`: RLS on, no policy, a security-definer function that only adds 1, execute granted to anon only); the local file stays | Owner chose "зөвхөн тоо": citizens may type names or register numbers. Then: "the 12 SQL templates should grow from what citizens ask" → kinds, never text or names. On Streamlit Community Cloud the local file is lost on each restart; Supabase keeps it (a free project pauses after 7 idle days). The owner creates the Supabase project; untested against a live Supabase until then |
| Bill vs enacted law (2026-12-10) | The ministry's 456,810.9M (current 308,869.8, capital 147,941.1) is the amendment **bill** submitted 2026-08-20 (d.parliament.mn "Өргөн мэдүүлэгдсэн төслүүд"), labelled `тодотголын төсөл`; the enacted amended law (legalinfo, 2026-10-16) says 457,548.4 (308,756.8 / 148,791.6) = `тодотгосон хууль`. Answers name the bill next to the law | Found by comparing with the law text; the old "850.5M gap" to the investment annex was the bill's gap — the enacted capital equals the annex |
| Revenue by tax type (2026-12-10) | The law has no tax-type breakdown, so revenue by type comes from the NSO table DT_NSO_0800_002V1 (data.1212.mn API, Ministry of Finance data; `national_revenue.py`, `collect-revenue` → `national_revenue`): year-to-date actual revenue per month since 2023. A national revenue question shows the law's collectors (state budget, plan) and, apart, the latest month of that year by type (consolidated budget, гүйцэтгэл) — never added together; parts that do not add up are named | MoF's own monthly reports stop at 2025-10 and are PDFs; the NSO API is official, machine-readable and current (2026-10). No 2026 plan by tax type was found (only rounded bill figures in the fiscal council's opinion) — answers say so |
| Ministry first (2026-12-10) | A question that names the ministry, its sectors or organizations (`routing.mentions_ministry`; "Сангийн яам" excluded) is answered about the ministry: its payments stay with the payment table even when they name a tax ("Яам НӨАТ хэд төлсөн бэ?"); in a national answer the ministry's lines come first (spending share and rank; for revenue its own row of article 3) and the national totals follow as "харьцуулахад"; the list of all ТЕЗ only when ranking/listing words ask for it | Owner: the assistant is specialized for the ministry |
| LLM wiring (2026-12-10) | Gemini over REST (no SDK), `gemini-3.5-flash-lite` (listed in Google's model docs); the LLM only phrases RAG evidence — SQL answers are never sent through it; its text ends with "Та доорх эх сурвалжаас нягтална уу." and the grey line under the answer says AI wrote it (`Answer.written_by`; owner 2026-12-10: the note inside the answer was out of place; 2026-12-11: no model names anywhere citizens see them — notes, grey line, sidebar); any failure (`generation.LlmError`: bad key, missing model, free-tier 429, blocked) shows the evidence instead; `llm-check` tests key, model and [E1] citing with one short request | Owner tests the connection before the web app; free tier first |
| Gemini re-reads unclear questions (2026-12-10) | With Gemini on, a question the regex router may have misread (`interpretation.unclear_reason`: a figure asked but document search chosen, money/budget words sent to document search, no template (`unsupported_sql`), a word no document uses, an unsure Latin reading; also a table answer that says "санд алга") goes to Gemini (`generation.classify`, JSON, temperature 0), which picks one of 17 intents (`budget_execution`, `revenue_sources` added 2026-12-11, `salary` 2026-12-12) and fills slots (year, version, measure, name, glossary term). Code checks every slot and builds a canonical Cyrillic question ("Яамны 2025 оны нийт төсөв хэд вэ?") for the same router and fixed templates — Gemini never writes SQL or a number. A table answer is replaced only by another template, a reading that also finds nothing is not used, any `LlmError` keeps the fixed reading; the answer starts "Таны асуултыг ингэж ойлголоо: «…»" (no model name, owner 2026-12-11). `LLM_REREAD` = unclear (default) / always / off; `usage` counts re-reads | Owner's screenshot ("чиний санд … хэдэн жилийн") and question whether the LLM should read questions. `eval/hard_questions.csv` (16 colloquial / Latin / misleading phrasings, draft): fixed router 8/16, unclear 16/16, always 16/16; main 20: 19/20 in all three (no Gemini: X01 salary; with Gemini: E03, whose Gemini-written text dropped "93.8" — phrasing, not re-reading). always costs one more free-tier request per question and swapped a clear question once ("2019 онд яам … зарцуулсан" → the budget template), so unclear stays the default. Evals with Gemini need `--pause 8`: without it 15 of 16 re-reads hit 429 |
| Latin-letter questions (2026-12-10) | A question typed mostly in Latin letters ("Yamnii 2026 onii tusuv hed ve?") is converted to Cyrillic before routing (`transliteration.py`): offline first — each Latin word is matched by a rough spelling key (ө/о/ү/у → u, ы/й/и/ь → i, h = kh = x, v = w, double letters once; ≤ 1–2 letters off) to the most frequent word of the index's vocabulary; when < 75% of the words are found and Gemini is enabled, Gemini converts it, used only if Cyrillic and every number is kept. A word that only nears a known word's stem keeps its typed ending (`transliteration._keep_ending`: stem up to a consonant + the ending spelled letter by letter, vowels by harmony: "zartsuulagch" → "зарцуулагч", not "зарцуулах"; "teatruudiin" → "театруудын"). The answer starts with "Таны асуултыг ингэж ойлголоо …" and names unknown words | Owner chose the hybrid: offline is free, unlimited and testable; Gemini covers free-form text. Before, on 6 test questions: the 3 that need SQL went to document search, no glossary hit, 0/30 of the Cyrillic twin's top-5 documents; after: same route 6/6, same glossary 6/6, documents 30/30. Endings: the owner's "…zahiran zartsuulagch hen be" lost its meaning; on 50 sample words 13 changed, none worse |
| What the database holds (2026-12-10) | "Хэдэн жилийн төсөв санд байгаа вэ?", "Таны санд ямар мэдээлэл байна?" (`routing.is_coverage_question`, checked before every other route) → `sql_answers._coverage_answer`: years and sources counted from the tables (budget laws, form 1116, form 1590, NSO revenue, documents) and "other years … одоогийн санд алга". The Latin converter also knows words said to the assistant (чиний, таны, санд, мэдээлэл …, `QUESTION_WORDS`) and chat shorthand (`transliteration.CHAT_SHORT`: bga = байгаа, bn = байна) | Owner's screenshot: "chinii" became "цайны" (a word in the documents), "bga" became "бага", and the question got the 2026 budget because no template said what the database holds |
| Web app (2026-12-10) | `streamlit run streamlit_app.py` → `webapp.py`: tab "Асуух" (chat over `answer_layers`: short answer, sources, folded details; Latin questions included, ≤ 500 characters; under a document-search or glossary answer a line says so, answers from the tables get none — the word "SQL" is never shown to citizens) and "Тойм" (`overview.py`: the ministry's budget by status, form 1116 payments by year / payer / economic code, report statuses, non-spending). It opens the index read-only (`db.connect_readonly`; `BUDGET_RAG_INDEX` overrides the path) and loads the embedding model once per process. Amounts in the Overview: see "Overview for citizens". The sidebar's warning is two lines (owner, 2026-12-11): check figures and names against the sources, Shilendans reports only payments over 5M and no salaries; «Хувийн мэдээллээ бүү бичнэ үү.» — the notes that questions go to Google and that only counts are kept were cut. Tab "Нягтлах" (2026-12-10, `review.py`): reporting gaps (`completeness.review_list`, org-years whose excess is only doubtful amounts last), doubtful amounts, Isolation Forest's top 20, procurement-ceiling list — each item folded with its reasons and a Shilendans link, rule 4 said first, individuals hidden; cached per index file (model fit ~2.5 s) | First version; hosting: see the next row |
| Who manages the budget (2026-12-10) | "Яамны төсвийг хэн захиран зарцуулдаг вэ?" (`routing.is_governor_question`: a manage word + a who-word, not "гэж юу", "хамгийн", "хэд", not another ministry) → `sql_answers._governor_answer`: the minister is ТЕЗ by the Budget Law (4.1.36), the amount of article 6.1 of the year's budget law (in force first, the other version beside it), heads of organizations are ТШЗ (4.1.38), ТТЗ (4.1.37) may sit between. No counts of organizations | Owner: the app did not say who manages the budget by law; it gave the amount only. The internal audit's "484 байгууллагын төсвийн шууд захирагч" disagrees with our 88 orgs, so no count is stated |
| Payer and category ratios (2026-12-10) | `anomaly.FEATURES`: `log_ratio_to_payer` (how many times larger than the paying organization's median payment; groups < 10 rows → 0) **replaced** `log_amount` in the model; `log_ratio_to_category` (same inside a 6-digit economic code, `overview.econ_key`) is a reason only; both ≥ 10× appear in the reasons | 20 runs, 5 kinds x 4: Isolation Forest 27.7% ± 7.0 → 32.2% ± 5.6 (amount_x100 65% → 86%); adding either next to log_amount: 27.5%, both: 22.0%, category instead of amount: 29.0%. A gain inside the run-to-run spread — "slightly better"; small organizations' large payments now reach the top 10 (docs/ml_anomaly.md 6.9) |
| Procurement-ceiling signals (2026-12-10) | `anomaly.CEILING_FEATURES`: `near_ceiling` (90–100% of 20 / 100 / 150M) and `split_over_ceiling` (one payer → one recipient within ±7 days, each under a ceiling, together over it); since 2024-01-03 only, regular series (same amount in ≥ 3 months) skipped, the 5M Shilendans threshold left out. Shown as reasons and as `ceiling_list` (`anomalies`, second part), **not given to Isolation Forest**. The evaluation has a 5th planted kind, `split_below_ceiling` (5 kinds x 4 = 20) | Data: 766 payments at 18–20M vs 149 at 20–22M. In the model they mark ~1,600 rows and fill the top ranks: Recall@20 27.5% → 5.5% (both), 21.5% at best (rows with both); planted splits caught ≤ 10% (`anomalies --evaluate --with-ceiling`). Under 5M nothing must be reported, so splitting below it cannot be seen. Owner chose to build the feature; whether it enters the model is the owner's call |
| Evaluation (2026-12-10) | `eval/questions.csv` (20: 8 numeric, 8 explanation, 4 not-in-db; gold figures checked with separate SQL, gold documents by reading them; `review_status` draft until the owner approves) → `evaluation.py` / `eval [--llm]` → `eval/results/<date>_<label>.csv`. Checks: route, key facts (short answer; without the LLM also the shown excerpts), gold chunk in the top 5 (`Answer.evidence`), a source; not-in-db must say "одоогийн санд алга". Gemini off by default (free, repeatable) | Baseline 16/20; after the RAG fixes below 19/20 without Gemini, 20/20 with it; gold document in the top 5: 6/7 → 7/7. The one left (X01, the minister's salary) needs the model to see that the excerpts do not answer it |
| RAG fixes from the evaluation (2026-12-10) | (1) `ingestion.CHUNK_FORMAT` 2: each chunk is embedded and searched with "title \| period \| section" in front; (2) `retrieval`: aimag audits (AUD-05..12, found by "Хамрагдсан байгууллага: … аймгийн") get −0.05 unless the question names an aimag / local body, and their source line says "аймгийн байгууллагын аудит — яамны төсөвт хамаарахгүй"; (3) `retrieval.EXPANSIONS`: "яамны … төсөв" adds "Төсвийн ерөнхийлөн захирагчийн төсөв", "зарцуулагдаагүй" adds "төсвийн гүйцэтгэл дутуу зарцуулсан" (dense query only); (4) the best chunk's other part of the same section comes second; (5) a question word no document uses (`answer.unknown_words`, 5-letter prefix, verb forms skipped) → "Энэ талаарх мэдээлэл одоогийн санд алга. … «метроны» гэсэн үг огт гардаггүй"; (6) a mixed answer whose table has no row leads with the documents; (7) "яамны салбарын / харьяа / багцын", "салбарын байгууллагууд" = every payer (`sql_answers._PORTFOLIO`); (8) the model never sees a glossary entry's "Жишээ (хийсвэр)" and an "алга" reply shows no sources | Each fixes a failure the evaluation found: 8 of 13 audits are aimag ones and filled the top 5 for ministry questions (out of scope since 2026-12-08); the National Audit Office's answer to "яагаад бүрэн зарцуулагдаагүй" ranked 73rd; N06 answered 6.4bn (the ministry alone) instead of 79.2bn; Gemini wrote the made-up glossary example as a real project. Checked on 9 questions outside the set; 20 questions are few, so watch for over-fitting |
| Layered chat answers (2026-12-10) | `answer.answer_layers` → `Answer(short, details, sources, note)`; the CLI prints `Answer.text` (all layers). Short: fixed answers give `SqlResult.summary` in rounded amounts (`sql_answers._readable`: 72.3 тэрбум, 721.5 сая); payments: the published total first and **one** line for the rows that may not belong with the total without them (rule of 2026-12-09 kept), how many orgs paid, "not all spending" in one line; rankings: the 10 names with ⚠/ℹ marks; national: totals, the ministry's share, top 3 collectors / tax types. Up to 3 sources stay visible (rule 2), without row numbers. Details (folded "Дэлгэрэнгүй" in the web app): the whole answer in exact amounts, caveats as a list, every source with row numbers, document excerpts, glossary examples. A definition plus a figure keeps the found documents in the details. Texts citizens see use no semicolons (owner 2026-12-11: they read as an error): a sentence ends with a full stop, list items take commas, names that have commas of their own (сайд, байгууллага) go one per line (`sql_answers._as_list`); payment descriptions and document excerpts stay as published | Owner: answers were walls of text with kopeck amounts; citizens read the first lines. Nothing is dropped, only folded |
| Overview for citizens (2026-12-10) | The Overview starts with headline figures (`overview.key_figures`: the budget in the law in force with the other law beside it, its share of the state budget, the newest full year of form 1116 payments). Budget and yearly tables are in billion ₮ (0.1); the yearly table and the bar charts leave out the doubtful amounts and say so under the table with their size; the published total and the doubtful / 122005 / loan parts are in a folded "Дэлгэрэнгүй" table (`Table.details`); its columns and notes use plain words, no form or code numbers up front (`overview.PUBLISHED`, `DOUBTFUL` …; owner 2026-12-11). 122005 rows and loans stay counted. Economic categories group by the 6-digit code (`overview.econ_key`: Shilendans sometimes has it in the name column, e.g. code 70702 / name 210801, or at the end of an account path) and take the name from form 1590's detail lines, else the most frequent published name; rows without a code are "(код бичээгүй)", 5-digit non-economic codes (71701) "Эдийн засгийн ангилал бичээгүй (71701 гэж бичсэн)"; names cut at 30 letters ("…бусад зарда") are completed from a longer spelling of the same code and short forms written out (`overview.readable_name`: "АҮТХураамж", "тэт, урам", "буц-т"). Non-spending: one row per kind, organizations folded | Owner found the live app hard to read and chose to start with the Overview's numbers. The 2023 / 2026 headline read 20.5 and 5.0 quadrillion; "210801" was split into two bars (22.7 + 7.0bn of 29.7bn in 2025) |
| Hosting (2026-12-10) | Streamlit Community Cloud (free): a public app (https://tusuv01.streamlit.app/) from the public GitHub repo's `main`, Python 3.12 (the default; works), Gemini settings in the app's Secrets (`webapp.load_secrets`). The index ships as `deploy/budget_rag.sqlite3`, made by `publish-index` (`db.publish_index`): a compacted copy that masks transaction identifiers and private recipient names. A numbered label preserves each existing recipient group. torch's CPU wheel comes from PyTorch's page (`--find-links` in requirements.txt). The model loads from the local cache first | Owner chose public app, index in the repo, merge to main and push, Gemini on. Hugging Face Spaces now needs PRO for Docker/Streamlit; Community Cloud's private apps are invite-only (one per account). An unsalted hash of a register (two letters + birth date) is reversible. Peak RAM 1.13 GB, limit ~2.7 GB |
| Budget vs execution (2026-12-11) | "Төсөв хэмнэсэн үү, хэтрүүлсэн үү?", "гүйцэтгэл хамгийн бага байгууллага" (`routing.is_execution_question`: an execution word + a budget word; not "яагаад" / "шалтгаан" / "гэж юу" / "аудит", the state budget or projects) → `sql_answers._execution_answer` over form 1590 (`execution_by_org`): per account its own "НИЙТ ЗАРЛАГА" line (salaries in, loans out), else its spending lines; an account with no total whose lines do not add up (or sum below zero) is left out and named; a report with zero execution stays in the totals, out of the rankings; the newest full year by default, a partial year said. Shows the portfolio's approved, spent, unspent or overspent, the 5 lowest (or highest) execution %, the smallest / largest budgets when asked, or one named org with its place; "яам" = the portfolio unless "төв аппарат"; the law's article 6.1 beside it, never merged. Gemini intent `budget_execution` (slot `rank`), count topic `budget_execution` (added to the Supabase check) | A citizen's phone question got the budget alone: no template, and Gemini had no such intent. 2025: 81 orgs, approved 166.8bn, spent 148.4bn (88.9%), vs the law's 440.9bn: form 1590 covers the orgs' own accounts only, the gap is not explained. 7 org-years do not add up (the ministry's own 2024 report among them) and are named, not computed. "Unspent" may be savings or unfinished work: the answer says so, no judgement |
| Where the money comes from (2026-12-11) | "Яамны төсөв хэний халааснаас / хаанаас бүрддэг вэ?", "юунаас бүрддэг", "эх үүсвэр", "санхүүждэг" + a budget/revenue word, no payment word (`routing.is_revenue_sources_question`) → `sql_answers._revenue_sources_answer`, no LLM: the ministry's budget (6.1) and its own revenue (3), the rest from the common pool; form 1590's share of "Төсвөөс санхүүжих" (actual); the state budget's spending vs balanced revenue and the gap (7, 4); who collects (3, agencies summed across governors); the state budget's taxes by type (**computed, approximate**: NSO consolidated tax − social insurance − local budgets' taxes from NSO DT_NSO_0800_004V1, latest whole year; `_state_tax_estimate`, None when a local part exceeds the whole beyond 1M rounding) with a fixed "who pays" phrase (`WHO_PAYS`, for the owner to review); the top 3 spenders. Ministry questions lead with the ministry. Plan and actual side by side, never multiplied ("100₮ тутмаас" not built); a caveat says no tax funds one ministry. The national revenue answer's short line now shows this state-budget estimate instead of the consolidated shares (social insurance 21.8% is not state revenue). "Улсын төсөв яамдад хэрхэн хуваарилагддаг" → national 6.1 list; "яамд" (plural) is not our ministry | Owner: citizens should learn briefly, without an LLM, from whose pocket the ministry's budget comes. Before: the first question went to document search and said "санд алга" («хэний»), the second returned unrelated investment chunks. The NSO publishes no state-budget revenue by type; income tax is 52–56% local, property tax and land fees 100% |
| Budget law 2023 and predecessors (2026-12-11) | The 2023 law (legalinfo lawId 16532001935011, amended 2023-06-16, no "Анхны эх" tab) is parsed like the others. The ministry did not exist then: `sql_answers.PREDECESSORS[2023]` = "Соёлын сайд" (316,989.9M) and the Olympic/sport committee's minister (111,870.6M), shown **apart, never added**; tourism (with the environment minister, 155.8bn) and youth are mixed into other portfolios and left out. "анх" now needs a word start (`\bанх`): "санхүүжилт" used to pick the first-enacted law | Owner: answers within the years we study (2023–2026) |
| Salaries (2026-12-12) | "Яам ажилчдынхаа цалинд хэдэн төгрөг зарцуулдаг вэ?" (`routing.is_salary_question`, before the execution and payment routes) → `salary.py` over form 1590, no LLM: the ministry's central office by year with the portfolio's total beside it, one named organization, or all of them with the 5 largest. Per treasury account the organization's own line "Цалин хөлс болон нэмэгдэл урамшил" (identical repeated lines once, different programme blocks added); without it, its 2101xx parts. A line that differs from its parts is used and named; a negative one is left out and named; "spent 0" of an approved budget is said as it is. Employer social insurance (2102xx) is not included. A person's, position's or average salary → "санд алга" (`is_individual_salary_question`): the form has organizations' totals only. Gemini intent and count topic `salary` (added to the Supabase check). **Guard**: a Gemini reading that lost a subject word (`interpretation._SUBJECTS`: цалин, томилолт, түрээс …, "анх" = the first-enacted law) or turned one person's salary into a total is not used (`keeps_subject`, in both places of `answer._read_and_answer`) | Owner's screenshot: "Yam maani ajilchidiinhaa tsalind heden tugrug zartsuuldag we" got the ministry's whole budget (457.5bn), re-read by Gemini as "Яамны нийт төсөв", and the Cyrillic "цалинд … зарцуулсан" got 19.0bn of form 1116 payments, which have no salaries by law. Central office: 2,517.3 / 3,247.5 / 4,466.8M in 2023–2025, 4,757.2M to 2026-11; portfolio 52.2 / 68.1 / 84.9bn (79 / 81 / 81 orgs), 65.7bn (68 orgs) to 2026-11. Eval 2026-12-12 without Gemini: main 20/20 (X01 fixed), hard 9/16 |
| Which sectors get the money (2026-12-12) | "Монгол улс ямар салбарт хамгийн их мөнгө хуваарилж байна вэ?", "Аль яам хамгийн их төсөвтэй вэ?" (`routing.is_spending_by_sector_question`: which sector / ministry, or the state + "юунд / хуваарил", with a money word; not our ministry's own sectors, taxes or salaries) → the state budget (article 6.1) although "улсын төсөв" is never said; also "ямар салбар … мөнгө авсан" (was the payment ranking). The short answer starts with the 5 largest (or smallest) governors and their share, then says that the law gives money to governors, not sectors, that it is a plan, and the Finance Minister's interest payments; totals and our ministry follow. "аль яам", "ямар яам" are not our ministry (`_MINISTRY`). "хувиарл…" (a common misspelling) = "хуваарил…". Gemini's `national_budget` intent takes `rank` | Owner's screenshot: "Mongol uls ymar ymar salbart hamgiin ih mungu huwiarlaj baina we?" got "санд алга" although the law's table was there: the router needed the words "улсын төсөв". Evals unchanged: main 20/20 without Gemini, hard 16/16 with it |
| UI redesign, phase 1 (2026-12-15) | Start screen: short title, question box first, 3 examples (the rest folded), closed sidebar, one centered 960 px column; colors and fonts only in `.streamlit/config.toml` (light + dark), no CSS. Chat: one or two budget-law figures are drawn large from `Answer.claims` (the verified `RowClaim`s, never read from the text; payments are left out because a published total can be wrong); lines that start with ⚠ / ℹ and rule 3's sentence stand apart (`answer_blocks`); a message with several requests draws `Answer.parts`, each with its own sources. `claims` and `parts` are for layout only and never in `Answer.text`. Raw errors go to the server log. Overview: the law's budget, then Shilendans payments, whose year and view selectors change only the part under them. «Нягтлах»: 5 categories, one open at a time, reporting gaps 10 at a time, and "nothing found" / "no data" / "failed to load" are three messages | Owner's tasks 1, 3, 4, 5 of 7. Question box on a 360 px phone: 882 → 309 px from the top. 53 answers and 29 tables/lists identical to the version before. |
| UI phase 2 (2026-12-15) | Only the active tab runs. Keep year and category controls across tabs. Cache index metadata and available years by file and modification time. Show names above bars, 5 of the Overview's 15 bars first. A selected table row reads vertically, missing cells show a dash. | Keep chat independent of Overview and Review work and preserve labels on phones |
| Budget data gaps (2026-12-16) | Seven gaps closed from official records; what, how much and what is missing: `docs/data_coverage_2026-12.md` (`python -m budget_rag.coverage_report` makes its tables again). (1) The enacted 2027 law and its annex (94 projects = the law's 319,733.1M; `investment_versions.py`); every dated annex is kept, `annex_choice.py` picks the one in force unless the question names the bill, the original or the amendment. (2) Original laws of 2023, 2024, 2025 (`law_originals.py`); 2025's original is the law of 2024-12-12 — November's was vetoed and annulled, and is not held. (3) The National Audit Office's consolidated audits of 2024 and 2025 (`audited_facts`, `sql_audit.py`): totals, capital, additional financing, Table 10's programmes; a printed % and a computed % are named apart. (4) Form 1590 for every month (`collect-execution-months`, `execution_months.py`, `sql_execution_months.py`): blank, 0 and unreadable cells stay apart; one month = the difference of two successive reports with the same accounts; **two years are compared only between the same kinds of account** (last 5 digits). (5) Form 1116 of state enterprises: report group 5, not 117 (`find_other_group`). (6) 42 state-commission conclusions (`project_acceptance.json`, read by a person, no people's names): "дууссан уу?" is answered from them, else rule 3 and the annex's planned years. (7) The ministry's foreign-funded projects report as documents; NSO revenue to 2026-11. Whole audit and monitoring pages get −0.05 in the search unless the question is about an audit or foreign aid | Owner's brief of 2026-12-16. Without the account rule the portfolio's 1–11 month spending "fell 9.0%"; with it, +1.6% (39 orgs). The same rule in `sql_execution.sector_budget_change`: sport 2025 → 2026 −17.5% → −6.4%. Without the penalty the new pages took Hit@1 73% → 68% and one policy answer; with it 73% / 89% / 0.798. Scope: the owner added the 6 departments the same day (94 orgs); ~400 local bodies stay out, the Tourism Development Center (5061) waits for the ministry's answer (section 5 of the report). Amounts in older rows are for 88 orgs. A department's short or inflected name ("Дархан-Уул аймгийн соёлын газрын") finds that department, never the national "Соёл урлагийн газар" (`recipients.name_pattern`); "эхний 9 сард … зарцуулсан" is form 1590 to that month, not the whole year's payments |
| White and blue, the Overview is home (2026-12-17) | One light theme (`[theme] base = "light"`, white + blue, no `[theme.dark]`): a computer set to dark showed a navy page. Tabs: «Тойм» (opens first), «AI-с асуух», «Нягтлах»; the blue button «AI-с асуух» in the header opens the chat and is hidden there (`webapp.header`, tab names `HOME`, `ASK`, `REVIEW`). Overview order: three figures (the budget in force, its share of the state budget, next year's enacted budget with the change), the yearly chart with each year's total, its law links, then Shilendans payments; every table is folded under them, none dropped. `assets/mascot.svg` is the app's only decoration: the owner's picture redrawn simply (no portrait, no shoe brand, no chain) | Owner: budget information must feel trustworthy, the general figures come first, questions are one click away. Replaces the chat-first start screen and the light + dark colors of "UI redesign, phase 1" |
| Names in answers (2026-12-09) | SQL answers (totals, rankings) show recipient names exactly as Shilendans publishes them, individuals included; names are masked only in the anomaly / Review view | Shilendans already publishes them; an "unusual" label next to a person's name could read as an accusation |
| Investment annex (2026-12-13) | Schema v15 upgrades v13/v14 in place. Keep the 2026 sample separate. Use the 2027 bill submitted 2026-08-31 (annex 2, pp. 31–35) for the portfolio's 78 projects. Group by annex sector, year and version. For the museum share use culture projects with музей in the name. Show the year, status and page. | The annual funding and total cost are different measures. An unspecified year for sector totals uses the latest complete bill. |

| Full 2026 investment annex | The 2026 amendment annex from readings 4–5 adds the portfolio's 79 projects (pp. 21–24). The annual funding totals 148,791.6M and matches the amended law's capital appropriation. Answers show the annex version. | The five-row sample remains available for older lookups. Sector totals use full annexes. |

| Legal and policy evidence | `legal_corpus.py` prepares selected Legalinfo provisions and policy clauses. The full corpus ingest includes them with exact section labels. | Laws provide requirements. Policy sections provide goals. Use reports and measures to support claims about performance. |

## Layout

```
src/budget_rag/
  config.py       settings from .env (providers, models, TOP_K); TRANSACTIONS_PATH picks the data file
  db.py           SQLite schema + SCHEMA_VERSION (bump when tables change; `ADDITIVE_SINCE`: older versions that only lack new tables are upgraded, not rebuilt)
  ingestion.py    load corpus.jsonl (embed) + CSVs (budget, transactions, investments)
  months.py       "YYYY-MM" helpers: shift, missing report months
  recipients.py   recipient-name normalization (verified aliases only, each with evidence)
  shilendans.py   polite cached collector for Shilendans form 1116 (`collect`): portfolio org list,
                  month status (submitted / empty / missing / no_form), cleaning + privacy;
                  form 1590 budget execution (`collect-execution`)
  completeness.py reporting completeness: form 1590 execution vs. form 1116 payments, review list
  budget_law.py   state budget law page (legalinfo) → national figures per version, with checks
  law_originals.py  first-enacted laws 2023–2025 (Word / PDF → text that budget_law reads)
  investment_versions.py  dated investment annexes 2023–2027 (PDF → CSV, sums checked against the law); annex_choice.py
                  picks the version a question is about
  audit_tables.py the two consolidated audits (PDF → audited_facts.csv + search pages); audited_facts.py loads, sql_audit.py answers
  execution_months.py  form 1590 month by month → accounts with their state; sql_execution_months.py answers
  project_acceptance.py  state-commission conclusions (project_acceptance.json): is a building finished?
  roster.py       which organizations are in the portfolio each year, with evidence (a table, not used in answers)
  coverage_report.py  what an index holds, before / after, as Markdown
  national_revenue.py  NSO tables DT_NSO_0800_002V1 (consolidated budget revenue by type, monthly) and 004V1
                  (local budgets' revenue by type, yearly → `local_revenue`) (`collect-revenue`)
  glossary.py     term matching (stems for inflected forms) + formatting of glossary rows
  anomaly.py      unusual-transaction ML: excluded_rows (biased rows), features, Isolation Forest + LOF,
                  injection recall, reasons
  transliteration.py  Latin-letter Mongolian → Cyrillic (vocabulary keys, Gemini fallback)
  interpretation.py   Gemini re-reads an unclear question into a fixed intent + slots (never SQL, never a number)
  routing.py      regex router: sql / rag / mixed / unsupported_sql
  sql_answers.py  dispatch to sql_budget, sql_execution, sql_national, sql_revenue, sql_transactions,
                  sql_coverage and sql_investments. Shared helpers live in sql_common.
  calculator.py   arithmetic on figures supplied by the user
  investment_annex.py  prepare the submitted 2027 annex CSV from the verified PDF (optional pdfplumber)
  sql_investments.py   annual funding, counts and museum share for the submitted bill
  salary.py       salary spending per organization and year (form 1590), and what is not in it
  retrieval.py    dense + lexical hybrid search over evidence_chunks
  generation.py   optional Gemini/OpenAI phrasing of RAG evidence; ministry-first, evidence-only prompt
  answer.py       glue: route → SQL and/or RAG → layered answer (short, sources, details, evidence)
  payment_requests.py  which recipient's payments a chat message asks for (pasted name, «энэ төлбөр», «задаргаа нь?»)
  payment_evidence.py  documents linked to one payment → what work was done; reviewed records in payment_documents.json
  evaluation.py   the 20-question evaluation (eval/questions.csv → eval/results/)
  overview.py     fixed figures for the web app's Overview tab (tables + notes + sources)
  review.py       the web app's «Нягтлах» tab: reporting gaps, doubtful amounts, unusual payments, ceilings
  usage.py        anonymous question counts for the web app (per day and kind; never the question's text);
                  local SQLite + optional Supabase (`deploy/supabase_question_counts.sql`)
  question_types.py  the kind of a question for the counts: template (topic), missing calculation (need), year
  webapp.py       Streamlit UI (Chat, Overview, Review); entry point streamlit_app.py at the repo root
  cli.py          `collect`, `collect-execution`, `collect-revenue`, `llm-check`, `ingest`, `ask`, `chat`, `anomalies`,
                  `completeness`, `eval`, `publish-index`, `usage`
tests/            pytest; tests must not depend on data/ (not in git)
deploy/budget_rag.sqlite3  public index copy for the web app (`publish-index`; in git)
deploy/supabase_question_counts.sql  run once in Supabase's SQL Editor: the question-count table + record_question
docs/ml_anomaly.md  ML method, results, manual top-10 review (Mongolian)
docs/data_collection.md  how Shilendans data is fetched, cleaned, validated; register conflicts
eval/             questions.csv (20 evaluation questions, owner to review), hard_questions.csv (16 colloquial /
                  Latin / misleading phrasings for the Gemini re-reading), retrieval_questions.csv (29 search-only
                  questions with a gold chunk, for the embedding comparison) + results/ (one CSV per run)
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
PYTHONPATH=src python -m budget_rag anomalies [--top 10] [--evaluate [--with-ceiling]]
PYTHONPATH=src python -m budget_rag eval [--llm] [--label baseline]   # 20-question evaluation
PYTHONPATH=src python -m budget_rag eval --questions eval/hard_questions.csv [--llm --pause 8]   # 16 hard phrasings
PYTHONPATH=src python -m budget_rag eval --retrieval [--index …]   # search alone: Hit@1, Hit@5, MRR (37 questions)
EMBEDDING_PROVIDER=gemini EMBEDDING_MODEL=gemini-embedding-001 PYTHONPATH=src python -m budget_rag reembed --index data/index/budget_rag_gemini-embedding-001.sqlite3   # resumable, on a copy of the index
PYTHONPATH=src python -m budget_rag collect-execution   # form 1590, newest report per org-year
PYTHONPATH=src python -m budget_rag collect-execution-months --years 2026 --refresh missing   # form 1590, every month
PYTHONPATH=src python -m budget_rag.coverage_report --index deploy/budget_rag.sqlite3 [--before OLD]   # coverage tables
PYTHONPATH=src python -m budget_rag completeness [--year 2025] [--top 15]
PYTHONPATH=src python -m budget_rag llm-check           # needs .env: LLM_PROVIDER=gemini, GEMINI_API_KEY
PYTHONPATH=src python -m budget_rag collect-revenue     # NSO revenue by type: consolidated + local (4 requests), then ingest
PYTHONPATH=src python -m budget_rag publish-index       # after ingest: refresh deploy/ for the web app, then commit + push
streamlit run streamlit_app.py --server.address localhost   # web app on http://localhost:8501
PYTHONPATH=src python -m budget_rag usage               # question counts per day (also ?usage=1 in the app)
python -m pytest
```

## Roadmap

- [x] Phase 0 — baseline commit, CLAUDE.md, recipient-name fix, tests, smoke test
- [x] Phase 1 — glossary: "X гэж юу вэ?" answered exactly from the glossary; other questions get a
      "Холбогдох нэр томьёо" block; rows also embedded for RAG. Examples are always labelled хийсвэр.
- [x] Phase 2 — 20-question eval (8 numeric, 8 explanation, 4 not-in-database) + eval script (2026-12-10):
      16/20 → 19/20 without Gemini, 20/20 with it; still to do: the owner reviews the gold answers
- [~] Phase 3 — Streamlit Chat + Overview + Review tabs (2026-12-10), deploy files ready for Streamlit Community Cloud;
      still to do: the owner deploys (README "Интернэтэд байршуулах") and reviews the live pages
- [~] Phase 4 — done: form 1116 for the whole portfolio (88 orgs, 2023-01..2026-11, 18,456 rows; the
      ministry's rows match its own earlier file exactly); month statuses; form 1590 execution and the
      reporting-completeness list; the 2026 state budget law (national totals, ТЕЗ shares, revenue
      collectors); consolidated revenue by tax type (NSO, actual, 2023-01..2026-10); the 2024 and 2025
      budget laws (final amended versions, 2026-12-10); the 2023 law and local budget revenue (NSO 004V1) for
      "where the money comes from" (2026-12-11). Still to do: a planned (approved) revenue by tax type
- [~] Phase 5 — done: Isolation Forest (main) + LOF, 20 injected anomalies; ministry only (447 rows)
      Recall@20 70.0%; whole portfolio on unbiased rows only (17,873 rows, 583 left out) 36.0% vs 18.0%
      sorting by amount (4 kinds x 5; chance 0.1%; runs vary ±10 points); with the 5th kind (split below a
      ceiling, 5 x 4) 27.5% vs 14.5%; procurement-ceiling signals done as a list of their own (2026-12-10);
      payer ratio instead of the raw amount 32.2% (20 runs), category ratio as a reason (2026-12-10);
      manual top-10 reviews in docs/ml_anomaly.md. Still to do: non-spending transfers, a better
      duplicate signal (0% recall; "128 тоот" vs "А/128 тоот"); Review tab in Streamlit done (2026-12-10)
- [~] Phase 6 — Gemini wired (`llm-check`, 2026-12-10); eval with Gemini: main 20 19–20/20 (phrasing varies);
      Gemini re-reads unclear questions: hard set 8/16 → 16/16 (2026-12-10). Still to do: a lasting store for
      question counts / unanswered question types (Supabase, the owner's account)

## Known data limits

- Transactions: 19,016 rows from `collect` (94 portfolio orgs, 2023-01..2026-11; falls back to the
  82-row 2025 pilot CSV if absent). Salaries excluded by law; only payments > 5M must be reported, but
  some orgs also report smaller ones (3,029 rows < 5M) — never call a total "all spending".
  Month statuses (4,418 org-months): submitted 2,866, empty ("nothing over 5M") 1,424, missing 81
  (5 orgs; 47 of them Буянт-Ухаа спортын ордон), no_form 47 (one org). 28 "submitted" months have no usable row:
  19 reports without a line, 9 with a blank amount. Answers name missing/no_form months.
- Source errors: 3 amounts are impossible (> the portfolio's whole 2026 budget) → `amount_error`; 2 more
  are larger than the payer's whole yearly budget (96.2bn, 5.5bn). All 5 are summed as published and
  warned about: the 2023 published total is 20.5 quadrillion ₮, 72.3bn without them. 33 payments without
  a recipient kept as "(хүлээн авагч бичээгүй)"; 112 lines without an amount dropped; 212 blank dates
  kept as the report month's 1st day with `date_blank` (collect_problems.txt). All of these are out of
  the ML.
- 47 form-1116 rows carry code 122005 "Төсвөөс санхүүжих" (financing *received*, e.g. "8-р сарын
  санхүүжилт" from the Ministry of Finance): probably not payments. 37 are counted as spending (1,595.8M;
  721.5M in 2023) and warned about; 9 are balance returns; 1 is the doubtful 96.2bn.
- Film fund loans: 1 row, 1bn to ХААН банк on 2024-12-27 ("КУЗ Тушаал А/92 Эргэн төлөгдөх хөнгөлөлттэй
  зээл санхүүжилт"), under Government resolution No. 132 of 2022 (the fund lends to film makers through a
  selected bank and is repaid). Form 1590 books loans apart from expenses ("ЗАРЛАГА ба ЦЭВЭР ЗЭЭЛ",
  230001 "Эргэж төлөгдөх зээл"). Counted as published and labelled "эргэн төлөгдөх зээл" (2026-12-10).
  The film fund's 2023 1,256.8M "эргэн төлөгдөх нөхцөлгүй санхүүжилт" is a grant, not a loan.
- Shilendans backend is undocumented (owner approved 2026-12-09): honest User-Agent, 1 req/s, cache;
  recipients' bank accounts and addresses are dropped (the paying org's own treasury account is kept to
  match form 1590); citizen registers hashed; "***" → `person:hidden`.
- Register numbers have typing errors at the source → never merge recipients by register alone
  (see docs/data_collection.md). Payments to the ministry's own accounts and "Багцын гүйлгээ"
  (batch payouts to many people) hide the final recipient.
- Repeated payments (rows flagged `duplicate_candidate` with the same date, amount, recipient and
  description) are **counted once** and the answer warns how much higher the total would be if they
  were separate payments — **unless** the report(s) right before that month are missing: then one
  copy per missing month is counted as a late payment (`late_payment_for`) and the answer warns how
  much lower the total would be if it was a duplicate (owner decisions 2026-12-09; logic in
  `ingestion.mark_duplicates`). For a regular payment an "empty" previous month counts like a missing
  one (owner decision 2026-12-09). Real case: 2024-09 rent + building service; the 2024-08 report is
  "empty" (nothing over 5M) although both are paid every month.
- Not counted as spending, listed per organization and year: balance returns (230 rows: 4.3bn in 2023,
  6.0bn in 2024, 5.2bn in 2025; typing variants "төвөлрүүл", "төврөрүүл" and "төвлөрүүлэлт" to Төрийн
  сан included), own-account transfers (6 rows, 15.9bn, 14.8bn of it the film fund's 2023 "Данс хооронд
  шилжүүлэв"), revenue transfers (11 rows, 0.2bn). Mistaken receipts (~83 rows, 1.8bn)
  are still counted without a label — not decided.
- Form 1590 (19,876 lines, 2023..2026-11): its layout varies (tree ids or not, flat lists, doubled
  lines, blank/IBAN/named accounts — `completeness.detail_lines`). 380 of 570 org-year-accounts add up
  to their own "НИЙТ ЗАРЛАГА", 107 do not (all in id-less older layouts) → 43 org-years not compared.
  "…34410" payments (22.6bn) count for the "…34010" budget account; other look-alike payment accounts
  (43.2bn) are not merged. Completeness list: 94 of 376 org-years (docs/data_collection.md).
- Salaries (form 1590): 2026 is not comparable with 2025 yet: 12 organizations' newest report has no salary
  line (e.g. the Arkhangai and Bulgan sport departments publish only a heating/electricity account), Chinggis
  Khaan museum and the Drama theatre report 0 spent, 4 have an older report. Oirad theatre's 2025 report has
  shifted columns (negative salaries). The Film fund has no staff line in any year, the sport committee none in 2025.
- A question about another kind of cost ("томилолтод / шатахуунд хэд зарцуулсан бэ?") still gets the total of all
  form 1116 payments: no template by category yet (form 1590 has the lines).
- 2026 monthly schedule units are unverified; investment CSV is a sample, not a full list.
- State budget law 2023 (amended 2023-06-16; the original of 2022-11-11 is held since 2026-12-16): expenditure 16,949,914.6M, balanced
  revenue 15,184,583.6M, 38 governors, 7 = 6.1 + 6.2 − 5 exact. No row for our ministry: culture 1.87%, sport
  committee 0.66% (shown apart). No article 3 row for culture.
- State budget's taxes by type are computed (consolidated − social insurance − local, NSO 002V1 + 004V1,
  whole years 2023–2025; 004V1 updated 2026-08-21): 2025 base 15,612.1bn: VAT 39.8%, income tax 24.2%,
  royalties 16.0%, import duty 11.8%, excise 6.1%, other 2.0%; 2023 royalties 26.7%. The two tables round
  differently (2024 land fee: local 0.1M above the whole, treated as wholly local). For 2026 the newest whole
  year (2025) is used and the answer says so.
- State budget laws 2024 and 2025: legalinfo shows only the final amended text (2024-08-30: expenditure
  22,677,835.3M, the ministry 575,318.0M = 2.54%; 2025-07-09: 22,564,282.9M, 440,866.4M = 1.95%), so the
  first-enacted figures come from parliament's own files (2026-12-16: 2023-11-10, 2024-12-12). The ministry's budget_facts rows (other
  statuses: limit, bill, investment annex) exist for 2026 only.
- State budget law 2026 (`data/.../laws/2026_tosviin_tuhai_huuli_legalinfo.html`): amended
  expenditure 23,950,824.8M (first enacted 22,885,159.5M), the ministry 1.91% (2.23%). Article 7 =
  6.1 + 6.2 − 5 holds to 0.2M in the amended law but is 5,799.2M off in the first-enacted text although
  every row adds up (answers name it). Article 3's sum is 378.0bn above article 4's balanced revenue —
  unexplained. The law has no revenue by tax type (see the NSO table below); not the consolidated
  budget (local budgets, social and health insurance funds have their own laws). The RAG chunk
  LAW-05-T006 ("2026 оны төсвийн тодотголын хүснэгт", dated 2026-10-16) is really the 2026-08-20 bill —
  not fixed in the corpus.
- Revenue by tax type (NSO DT_NSO_0800_002V1, saved as `data/.../national_revenue/nso_DT_NSO_0800_002V1.json`):
  consolidated budget, actual, year-to-date, million MNT, 2023-01..2026-10. 2026-10: total 29.7 trillion
  (3.8 of it to the Future Heritage, Stabilization and Savings funds, outside balanced revenue), tax 23.9
  trillion: income taxes 31.7%, VAT 23.7%, social insurance 21.8%, royalties 6.7%, import duty 6.7%. The
  named tax types add up to less than "Татварын орлого" by 325.2bn (2025-12) and 380.1bn (2026-10) — not
  broken down in the table; in 2024-12 "Татварын бус орлого" is 474.9bn above its only part and that
  amount is not in balanced revenue. Answers name these gaps. Social insurance contributions count as tax
  revenue in this table but go to the social insurance fund. Other downloads in that folder (MoF bill
  note 2026-08, fiscal council opinions, a 2025-05 MoF report) are reference only, not parsed.
- Procurement ceilings (verified 2026-12-09, Government resolution No. 02 of 2024-01-03, under
  procurement law art. 10.12; unit million MNT): direct purchase ≤ 20 for goods/works/services;
  comparison ≤ 100 goods, 150 works, 100 services. They apply to a purchase's budgeted cost, not to
  one payment. Before 2024-01-03 resolution No. 124 (2021) applied — its numbers are unverified, so
  don't use a ceiling for 2023 rows. Ministry rows since 2024-01-03: 40 at 18–20M vs 3 at 20–22M,
  but 23 of the 40 are one monthly rent — a "just below ceiling" feature must skip regular series.
- gemini-embedding-001 free tier: 1,000 embedded texts per day per project and model (each text of a batch
  counts; resets at midnight Pacific time, ~16:00 in Ulaanbaatar). A full `ingest` with it (1,363 chunks)
  fails after ~25 minutes of retries and keeps nothing — use `reembed` on a copy (saves each batch), with a key of a
  separate Google project (`GEMINI_API_EVAL`) so the app's quota is untouched. Since the switch every document-search
  question uses one of the app key's 1,000 daily texts; evals with Gemini embeddings use quota too.
- Latin-letter questions: a word the index never uses (e.g. a rare inflection) snaps to the nearest known
  form, so a suffix can be lost ("tusuvt" → "төсөв" if "төсөвт" were unknown); the note shows the reading.
  The "q = ө, v = ү" chat convention is only half supported (q yes; v stays в). English questions are
  not translated unless Gemini is enabled.
- ML: procurement-ceiling signals are shown, not modelled (see the decision row). Repeats require same
  recipient + amount + description within 7 days (missed: 142.8M twice on consecutive days, "128 тоот" vs
  "А/128 тоот"); ratio counts only "larger than usual".
  Shilendans descriptions can be copy-pasted (e.g. "6-р сар" used for Jun–Oct) — don't trust them blindly.
