-- ============================================================
-- BastelZentrale – Migration 004: price_old
-- Speichert den vorherigen Preis, um Preisänderung zu zeigen.
-- ============================================================

alter table if exists public.master_items
    add column if not exists price_old numeric;

-- Trigger-Funktion erweitern: bei Preisänderung alten Preis sichern
create or replace function public.touch_price_updated_at()
returns trigger as $$
begin
    if new.price is distinct from old.price then
        new.price_old = old.price;
        new.price_updated_at = now();
    end if;
    return new;
end;
$$ language plpgsql;