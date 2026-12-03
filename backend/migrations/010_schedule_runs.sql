-- 010: Log der Zeitplan-Auslöser (Preis-Update / Such-Automatik)
create table if not exists schedule_runs (
  id             bigint generated always as identity primary key,
  user_id        uuid not null default '00000000-0000-0000-0000-000000000001',
  created_at     timestamptz not null default now(),
  run_id         uuid,
  kind           text,          -- update | search
  scheduled_time text,
  detail         jsonb,
  status         text,          -- started | done | error
  error          text
);
create index if not exists idx_sch_created on schedule_runs (created_at desc);