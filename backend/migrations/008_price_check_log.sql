-- 008: Logging für Preis-Prüfung (Artikel + Lauf-Zusammenfassung)
create table if not exists price_check_log (
  id            bigint generated always as identity primary key,
  user_id       uuid not null default '00000000-0000-0000-0000-000000000001',
  created_at    timestamptz not null default now(),
  run_id        uuid,
  supplier      text,
  article_number text,
  product_url   text,
  method        text,          -- direct_lookup | product_page | search | none
  status        text,          -- ok | not_found | error | deleted
  price_found   numeric,
  price_old     numeric,
  price_new     numeric,
  article_on_page text,
  article_match boolean,
  http_status   integer,
  error         text,
  duration_ms   integer
);
create index if not exists idx_pcl_created  on price_check_log (created_at desc);
create index if not exists idx_pcl_supplier on price_check_log (supplier);
create index if not exists idx_pcl_status   on price_check_log (status);

create table if not exists price_check_runs (
  id          bigint generated always as identity primary key,
  user_id     uuid not null default '00000000-0000-0000-0000-000000000001',
  created_at  timestamptz not null default now(),
  run_id      uuid,
  mode        text,            -- all | open
  total       integer,
  ok          integer,
  not_found   integer,
  error       integer,
  deleted     integer,
  retried     integer,
  workers     integer,
  duration_ms integer
);
create index if not exists idx_pcr_created on price_check_runs (created_at desc);