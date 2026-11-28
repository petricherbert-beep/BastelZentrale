-- ============================================================
-- BastelZentrale – Migration 002: price_updated_at
-- Zeigt an, wann der Preis zuletzt aktualisiert wurde.
-- ============================================================

alter table if exists public.master_items
    add column if not exists price_updated_at timestamptz;

-- Einmaliger Backfill: vorhandene Zeilen auf updated_at setzen
update public.master_items
   set price_updated_at = updated_at
 where price_updated_at is null;

-- Trigger: price_updated_at nur setzen, wenn sich der Preis ändert
create or replace function public.touch_price_updated_at()
returns trigger as $$
begin
    if new.price is distinct from old.price then
        new.price_updated_at = now();
    end if;
    return new;
end;
$$ language plpgsql;

drop trigger if exists trg_touch_price_updated_at on public.master_items;
create trigger trg_touch_price_updated_at
    before update on public.master_items
    for each row execute function public.touch_price_updated_at();