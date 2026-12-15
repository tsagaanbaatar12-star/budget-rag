-- Optional persistent counts for the same Supabase project as question_counts.
-- Run here first, then set SUPABASE_ANSWER_LIKES = "1" in the app's Secrets.

create table if not exists public.answer_likes (
    day date not null,
    route text not null check (route in ('sql', 'rag', 'mixed', 'glossary', 'unsupported_sql', 'none')),
    topic text not null check (topic in ('', 'ministry_budget', 'ministry_budget_by_year', 'ministry_share', 'national_budget', 'national_revenue', 'payments_total', 'payments_to', 'top_recipients', 'balance_returns', 'governor', 'budget_execution', 'revenue_sources', 'salary', 'calculation', 'project_metrics', 'coverage', 'definition', 'documents', 'none')),
    count bigint not null default 1,
    primary key (day, route, topic)
);

alter table public.answer_likes enable row level security;
revoke all on table public.answer_likes from anon, authenticated;

create or replace function public.record_answer_like(p_day date, p_route text, p_topic text)
returns void
language sql
security definer
set search_path = ''
as $$
    insert into public.answer_likes as c (day, route, topic, count)
    select p_day, p_route, p_topic, 1
    where p_day between (now() at time zone 'Asia/Ulaanbaatar')::date - 1
                    and (now() at time zone 'Asia/Ulaanbaatar')::date + 1
    on conflict (day, route, topic) do update set count = c.count + 1;
$$;

revoke execute on function public.record_answer_like(date, text, text) from public, anon, authenticated;
grant execute on function public.record_answer_like(date, text, text) to anon;

-- In the SQL Editor:
-- select day, sum(count) as likes from public.answer_likes group by day order by day desc;
-- select topic, sum(count) as likes from public.answer_likes group by topic order by likes desc;
