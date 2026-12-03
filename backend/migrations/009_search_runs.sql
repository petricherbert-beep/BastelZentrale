-- 009: Log der Such-Update-Läufe (Datum/Zeit, Begriffe, Treffer je Lieferant)
create table if not exists search_runs (
  id             bigint generated always as identity primary key,
  user_id        uuid not null default '00000000-0000-0000-0000-000000000001',
  created_at     timestamptz not null default now(),
  run_id         uuid,
  mode           text,          -- automation | manual
  terms          jsonb,         -- [{query, products, shops:{SHOP:n}}]
  shops          jsonb,         -- aggregiert je Lieferant
  total_products integer,
  duration_ms    integer,
  error          text
);
create index if not exists idx_sr_created on search_runs (created_at desc);