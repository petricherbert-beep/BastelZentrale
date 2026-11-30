-- ============================================================
-- BastelZentrale – Migration 005: search_log (Suchbegriffe protokollieren)
-- ============================================================

create table if not exists public.search_log (
    id      bigint generated always as identity primary key,
    query   text not null,
    source  text not null default 'web',
    ts      timestamptz not null default now()
);

create index if not exists search_log_ts_idx on public.search_log (ts desc);
create index if not exists search_log_query_idx on public.search_log (query);

alter table public.search_log enable row level security;