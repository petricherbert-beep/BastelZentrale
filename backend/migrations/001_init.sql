-- ============================================================
-- PrezoShop – Supabase Schema Migration v1
-- Ausführen im Supabase SQL Editor (einmalig) ODER per migrate.py
-- ============================================================

-- ---------- 1. Stammdaten / Gesamtliste (Bestellung.xlsm ~1400 Artikel) ----------
create table if not exists public.master_items (
    id              uuid primary key default gen_random_uuid(),
    user_id         uuid not null default auth.uid() references auth.users(id) on delete cascade,
    category        text not null default '',
    title           text not null,
    article_number  text not null default '',
    supplier        text not null default '',
    price           numeric(10,2),
    pack_size       text not null default '',
    content_value   numeric(12,3),
    content_unit    text,
    target_qty      numeric(12,3) not null default 0,
    unit            text not null default 'Stück',
    preferred_supplier text,
    image_url       text,
    product_url     text,
    notes           text,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);
create index if not exists idx_master_user_cat on public.master_items(user_id, category);
create index if not exists idx_master_art on public.master_items(user_id, article_number);

-- ---------- 2. Warenkorb (Sync über Geräte) ----------
create table if not exists public.cart_items (
    id          uuid primary key default gen_random_uuid(),
    user_id     uuid not null default auth.uid() references auth.users(id) on delete cascade,
    cart_key    text not null,
    product     jsonb not null,
    quantity    integer not null default 1 check (quantity > 0),
    added_at    timestamptz not null default now(),
    synced_at   timestamptz not null default now(),
    unique (user_id, cart_key)
);
create index if not exists idx_cart_user on public.cart_items(user_id);

-- ---------- 3. Bestellhistorie ----------
create table if not exists public.orders (
    id          uuid primary key default gen_random_uuid(),
    user_id     uuid not null default auth.uid() references auth.users(id) on delete cascade,
    status      text not null default 'finalized',
    total_net   numeric(12,2) not null default 0,
    total_gross numeric(12,2) not null default 0,
    budget_ok   boolean not null default true,
    pdf_path    text,
    created_at  timestamptz not null default now()
);
create index if not exists idx_orders_user on public.orders(user_id, created_at desc);

create table if not exists public.order_items (
    id          uuid primary key default gen_random_uuid(),
    order_id    uuid not null references public.orders(id) on delete cascade,
    supplier    text not null default '',
    title       text not null default '',
    article_number text not null default '',
    quantity    integer not null default 1,
    unit_price  numeric(10,2),
    line_total  numeric(12,2),
    pack_size   text,
    product_url text,
    created_at  timestamptz not null default now()
);
create index if not exists idx_order_items_order on public.order_items(order_id);

-- ---------- 4. Inventur ----------
create table if not exists public.inventory_sessions (
    id          uuid primary key default gen_random_uuid(),
    user_id     uuid not null default auth.uid() references auth.users(id) on delete cascade,
    area        text not null default '',
    status      text not null default 'open',
    notes       text,
    started_at  timestamptz not null default now(),
    completed_at timestamptz
);
create index if not exists idx_inv_user on public.inventory_sessions(user_id, status);

create table if not exists public.inventory_items (
    id            uuid primary key default gen_random_uuid(),
    session_id    uuid not null references public.inventory_sessions(id) on delete cascade,
    master_item_id uuid references public.master_items(id) on delete set null,
    title         text not null default '',
    article_number text not null default '',
    target_qty    numeric(12,3) not null default 0,
    actual_qty    numeric(12,3) not null default 0,
    shortage_qty  numeric(12,3) not null default 0,
    unit          text not null default 'Stück',
    auto_add      boolean not null default true,
    created_at    timestamptz not null default now()
);
create index if not exists idx_inv_items_session on public.inventory_items(session_id);

-- ---------- 5. Lieferantenkonditionen (für Optimierung) ----------
create table if not exists public.supplier_terms (
    id          uuid primary key default gen_random_uuid(),
    user_id     uuid not null default auth.uid() references auth.users(id) on delete cascade,
    name        text not null,
    discount    numeric(6,4) not null default 0,
    shipping    numeric(10,2),
    free_from   numeric(10,2),
    minimum     numeric(10,2),
    basis       text not null default 'warenwert_vor_rabatt',
    shipping_tiers jsonb not null default '[]'::jsonb,
    discount_tiers jsonb not null default '[]'::jsonb,
    note        text,
    unique (user_id, name)
);

-- ---------- 6. Row Level Security ----------
alter table public.master_items      enable row level security;
alter table public.cart_items        enable row level security;
alter table public.orders            enable row level security;
alter table public.order_items       enable row level security;
alter table public.inventory_sessions enable row level security;
alter table public.inventory_items   enable row level security;
alter table public.supplier_terms    enable row level security;

-- master_items
drop policy if exists master_all on public.master_items;
create policy master_all on public.master_items
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- cart_items
drop policy if exists cart_all on public.cart_items;
create policy cart_all on public.cart_items
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- orders
drop policy if exists orders_all on public.orders;
create policy orders_all on public.orders
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- order_items (über Parent-Order geprüft)
drop policy if exists order_items_all on public.order_items;
create policy order_items_all on public.order_items
    for all using (
        exists (select 1 from public.orders o where o.id = order_items.order_id and o.user_id = auth.uid())
    ) with check (
        exists (select 1 from public.orders o where o.id = order_items.order_id and o.user_id = auth.uid())
    );

-- inventory_sessions
drop policy if exists inv_sessions_all on public.inventory_sessions;
create policy inv_sessions_all on public.inventory_sessions
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- inventory_items (über Parent-Session geprüft)
drop policy if exists inv_items_all on public.inventory_items;
create policy inv_items_all on public.inventory_items
    for all using (
        exists (select 1 from public.inventory_sessions s where s.id = inventory_items.session_id and s.user_id = auth.uid())
    ) with check (
        exists (select 1 from public.inventory_sessions s where s.id = inventory_items.session_id and s.user_id = auth.uid())
    );

-- supplier_terms
drop policy if exists terms_all on public.supplier_terms;
create policy terms_all on public.supplier_terms
    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ---------- 7. updated_at Trigger für master_items ----------
create or replace function public.touch_updated_at()
returns trigger language plpgsql as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists trg_master_touch on public.master_items;
create trigger trg_master_touch
    before update on public.master_items
    for each row execute function public.touch_updated_at();