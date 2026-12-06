-- 011: Warenkorb-Snapshots für Optimierungs-Historie / Rollback
create table if not exists cart_snapshots (
  id             uuid primary key,
  user_id        uuid not null default '00000000-0000-0000-0000-000000000001',
  created_at     timestamptz not null default now(),
  cart_data      jsonb not null,
  note           text
);
create index if not exists idx_cart_snapshots_user_created on cart_snapshots (user_id, created_at desc);