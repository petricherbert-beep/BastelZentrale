-- ============================================================
-- BastelZentrale – Migration 006: categories (Kategorien-Verwaltung)
-- ============================================================

create table if not exists public.categories (
    user_id text not null,
    name    text not null,
    ts      timestamptz not null default now(),
    primary key (user_id, name)
);

alter table public.categories enable row level security;