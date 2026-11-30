-- ============================================================
-- BastelZentrale – Migration 007: app_settings (persistente App-Config)
-- ============================================================

create table if not exists public.app_settings (
    key   text primary key,
    value jsonb not null,
    ts    timestamptz not null default now()
);

alter table public.app_settings enable row level security;