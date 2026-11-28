-- ============================================================
-- BastelZentrale – Migration 003: search_cache (persistenter Such-Cache)
-- ============================================================

create table if not exists public.search_cache (
    query   text primary key,
    payload jsonb not null,
    done    boolean not null default true,
    ts      timestamptz not null default now()
);