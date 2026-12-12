-- Anonymous question counts for the web app (src/budget_rag/usage.py). Counts only: never a question's
-- text, a name, a time of day, a session or an IP address (owner decisions 2026-12-10).
--
-- Run once: Supabase -> your project -> SQL Editor -> New query -> paste this file -> Run.
-- Then put the project URL and its *publishable* key (Project Settings -> API Keys) into the app's
-- Secrets as SUPABASE_URL and SUPABASE_KEY. Never the secret / service_role key.
--
-- The publishable key can do one thing only: call record_question, which adds 1 to a count. It cannot
-- read, change or delete rows (row level security is on and has no policy). You read the counts in the
-- SQL Editor (queries at the end of this file) or in the Table Editor.

create table if not exists public.question_counts (
    day date not null,                      -- Mongolian time
    route text not null check (route in ('sql', 'rag', 'mixed', 'glossary', 'unsupported_sql', 'none')),
    topic text not null check (topic in ('', 'ministry_budget', 'ministry_budget_by_year', 'ministry_share', 'national_budget', 'national_revenue', 'payments_total', 'payments_to', 'top_recipients', 'balance_returns', 'governor', 'budget_execution', 'revenue_sources', 'salary', 'coverage', 'definition', 'documents', 'none')),
    outcome text not null check (outcome in ('answered', 'no_info', 'error')),
    need text not null check (need in ('', 'other_years', 'salary_staff', 'other_body', 'average', 'by_month', 'compare', 'plan_vs_actual', 'group_total', 'by_category', 'project', 'other')),
    year smallint not null check (year = 0 or year between 2000 and 2100),
    latin boolean not null,
    llm boolean not null,
    reread boolean not null,
    count integer not null default 1,
    primary key (day, route, topic, outcome, need, year, latin, llm, reread)
);

alter table public.question_counts enable row level security;  -- no policy: no key can read or write rows directly
revoke all on table public.question_counts from anon, authenticated;

-- Adds 1 to one count. "security definer": runs as the table's owner, so the key itself needs no table rights.
-- Days other than yesterday, today and tomorrow (Mongolian time) are ignored.
create or replace function public.record_question(
    p_day date, p_route text, p_topic text, p_outcome text, p_need text, p_year integer,
    p_latin boolean, p_llm boolean, p_reread boolean)
returns void
language sql
security definer
set search_path = ''
as $$
    insert into public.question_counts as c (day, route, topic, outcome, need, year, latin, llm, reread, count)
    select p_day, p_route, p_topic, p_outcome, p_need, p_year, p_latin, p_llm, p_reread, 1
    where p_day between (now() at time zone 'Asia/Ulaanbaatar')::date - 1
                    and (now() at time zone 'Asia/Ulaanbaatar')::date + 1
    on conflict (day, route, topic, outcome, need, year, latin, llm, reread) do update set count = c.count + 1;
$$;

revoke execute on function public.record_question(date, text, text, text, text, integer, boolean, boolean, boolean) from public, anon, authenticated;
grant execute on function public.record_question(date, text, text, text, text, integer, boolean, boolean, boolean) to anon;

-- ---------------------------------------------------------------------------------------------------
-- Reading the counts (SQL Editor). The last 30 days:
--
-- Questions per day:
--   select day, sum(count) as questions, sum(count) filter (where outcome = 'no_info') as no_info
--   from public.question_counts where day > current_date - 30 group by day order by day desc;
--
-- Which templates answered (topic) and how often they found nothing:
--   select topic, sum(count) as questions, sum(count) filter (where outcome = 'no_info') as no_info
--   from public.question_counts where day > current_date - 30 group by topic order by questions desc;
--
-- What the unanswered questions wanted: the next templates to build (need):
--   select need, sum(count) as questions from public.question_counts
--   where need <> '' and day > current_date - 30 group by need order by questions desc;
--
-- Which years people ask about:
--   select year, sum(count) as questions, sum(count) filter (where outcome = 'no_info') as no_info
--   from public.question_counts where year <> 0 group by year order by year desc;
--
-- Names of topic / need: src/budget_rag/question_types.py (TOPICS, NEEDS).
--
-- ---------------------------------------------------------------------------------------------------
-- Upgrade: a project that ran this file before 2026-12-12 lacks the topics 'budget_execution' (budget vs
-- execution answers), 'revenue_sources' (where the money comes from) or 'salary', so their counts are refused.
-- Run once in the SQL Editor:
--
--   alter table public.question_counts drop constraint if exists question_counts_topic_check;
--   alter table public.question_counts add constraint question_counts_topic_check check (topic in ('',
--     'ministry_budget', 'ministry_budget_by_year', 'ministry_share', 'national_budget', 'national_revenue',
--     'revenue_sources', 'payments_total', 'payments_to', 'top_recipients', 'balance_returns', 'governor',
--     'budget_execution', 'salary', 'coverage', 'definition', 'documents', 'none'));
