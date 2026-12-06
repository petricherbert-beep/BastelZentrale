"""Warenkorb-Endpunkte (Supabase cart_items)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db import table, cart_key

router = APIRouter(prefix="/api/cart", tags=["cart"])

SYS_USER = "00000000-0000-0000-0000-000000000001"


def _snapshot() -> dict[str, Any]:
    t = table("cart_items")
    if t is None:
        return {"items": [], "count": 0, "total": 0.0, "currency": "EUR"}
    rows = (t.select("*").eq("user_id", SYS_USER)
            .order("added_at").order("id").execute().data or [])
    # Master-Kategorien nachladen (für Items ohne category)
    mt = table("master_items")
    cat_map: dict[str, str] = {}
    if mt is not None:
        try:
            import re as _re
            for m in (mt.select("article_number,category").eq("user_id", SYS_USER).execute().data or []):
                art = _re.sub(r"[^a-zA-Z0-9]", "", str(m.get("article_number") or "")).lower()
                if art:
                    cat_map[art] = m.get("category") or ""
        except Exception:
            pass
    items, total, count = [], 0.0, 0
    for r in rows:
        p = r.get("product") or {}
        qty = int(r.get("quantity", 1))
        price = p.get("price")
        line = round((price or 0.0) * qty, 2) if price is not None else None
        if line is not None:
            total += line
        count += qty
        item = dict(p)
        if not item.get("category"):
            import re as _re
            art = _re.sub(r"[^a-zA-Z0-9]", "", str(item.get("article_number") or "")).lower()
            item["category"] = cat_map.get(art, "")
        item["key"] = r.get("cart_key")
        item["quantity"] = qty
        item["line_total"] = line
        items.append(item)
    return {"items": items, "count": count, "total": round(total, 2), "currency": "EUR"}


class AddItem(BaseModel):
    product: dict[str, Any]
    quantity: int = 1


class UpdateItem(BaseModel):
    quantity: int = 1


@router.get("")
def get_cart() -> dict[str, Any]:
    return _snapshot()


@router.post("/items")
def add_item(body: AddItem) -> dict[str, Any]:
    t = table("cart_items")
    if t is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    key = cart_key(body.product)
    qty = max(1, min(999, body.quantity))
    existing = (
        t.select("*").eq("user_id", SYS_USER).eq("cart_key", key).execute().data or []
    )
    if existing:
        new_qty = min(999, int(existing[0].get("quantity", 1)) + qty)
        t.update({"quantity": new_qty}).eq("cart_key", key).eq("user_id", SYS_USER).execute()
    else:
        t.insert(
            {
                "user_id": SYS_USER,
                "cart_key": key,
                "product": body.product,
                "quantity": qty,
            }
        ).execute()
    return _snapshot()


@router.patch("/items/{key}")
def update_item(key: str, body: UpdateItem) -> dict[str, Any]:
    t = table("cart_items")
    if t is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    qty = body.quantity
    if qty <= 0:
        t.delete().eq("cart_key", key).eq("user_id", SYS_USER).execute()
    else:
        t.update({"quantity": min(999, qty)}).eq("cart_key", key).eq("user_id", SYS_USER).execute()
    return _snapshot()


@router.delete("/items/{key}")
def remove_item(key: str) -> dict[str, Any]:
    t = table("cart_items")
    if t is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    t.delete().eq("cart_key", key).eq("user_id", SYS_USER).execute()
    return _snapshot()


@router.delete("")
def clear_cart() -> dict[str, Any]:
    t = table("cart_items")
    if t is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    t.delete().eq("user_id", SYS_USER).execute()
    return _snapshot()


@router.post("/refresh-prices")
def refresh_prices() -> dict[str, Any]:
    """Aktualisiert die Preise aller Warenkorb-Artikel.

    Rückgabe enthält pro Artikel den (neuen) Preis und ob er gefunden wurde.
    Artikel ohne Preis werden für den Export gesperrt.
    """
    t = table("cart_items")
    if t is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    rows = t.select("*").eq("user_id", SYS_USER).execute().data or []
    results: list[dict[str, Any]] = []
    for r in rows:
        p = r.get("product") or {}
        supplier = str(p.get("shop") or "")
        art = str(p.get("article_number") or "")
        title = p.get("title") or ""
        price, found_title, method = None, title, "none"
        try:
            from services.price_check_service import _find_price
            price, found_title, method = _find_price({
                "supplier": supplier, "article_number": art,
                "product_url": p.get("product_url") or "", "title": title,
            })
        except Exception:  # noqa: BLE001
            price, method = None, "none"
        if price is not None:
            np = dict(p)
            np["price"] = price
            if found_title:
                np["title"] = found_title
            t.update({"product": np}).eq("cart_key", r.get("cart_key")).eq("user_id", SYS_USER).execute()
        results.append({
            "key": r.get("cart_key"), "article_number": art, "title": title,
            "supplier": supplier, "price": price, "method": method, "ok": price is not None,
        })
    missing = [x for x in results if not x["ok"]]
    return {"items": results, "missing": missing, "missing_count": len(missing)}


@router.get("/alternatives")
def alternatives(key: str = "", query: str = "") -> dict[str, Any]:
    """Sucht Ersatzartikel zu einem Warenkorb-Artikel (per Titel/Artikelnummer)."""
    t = table("cart_items")
    if t is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    q = (query or "").strip()
    orig_art, orig_shop = "", ""
    if key:
        rows = t.select("*").eq("cart_key", key).eq("user_id", SYS_USER).execute().data or []
        if rows:
            p = rows[0].get("product") or {}
            orig_art = str(p.get("article_number") or "").strip().lower()
            orig_shop = str(p.get("shop") or "").strip().lower()
            if not q:
                q = str(p.get("title") or p.get("article_number") or "").strip()
    if not q:
        return {"items": []}
    # Schnell: lokale Gesamtliste + bereits gecachte Suchergebnisse
    out: list[dict[str, Any]] = []
    try:
        from routers.search import _search_master
        out = _search_master(q, limit=5)
    except Exception:  # noqa: BLE001
        out = []
    if not out:
        try:
            import worker
            r = worker.get_search_result(q)
            out = [p for p in (r.get("products") or []) if p.get("price")][:5]
        except Exception:  # noqa: BLE001
            out = []
    # Original-Artikel nicht erneut anbieten
    out = [p for p in out
           if not (orig_art and str(p.get("article_number") or "").strip().lower() == orig_art
                   and str(p.get("shop") or "").strip().lower() == orig_shop)]
    return {"items": out[:5], "query": q}


@router.post("/sync-master")
def sync_master() -> dict[str, Any]:
    """Übersetzt alle Warenkorb-Artikel in die Gesamtliste (Duplikate werden aktualisiert)."""
    res = sync_to_master()
    return {
        "success": True,
        "added": res.get("added", 0),
        "updated": res.get("updated", 0),
    }


def sync_to_master() -> dict[str, int]:
    """Übersetzt Warenkorb-Artikel in die Gesamtliste (master_items).
    Duplikate (Artikelnummer + Lieferant) werden aktualisiert, neue angelegt."""
    t = table("cart_items")
    mt = table("master_items")
    if t is None or mt is None:
        return {"added": 0, "updated": 0}
    rows = t.select("*").eq("user_id", SYS_USER).execute().data or []
    # Bestehende master_items nach (article_number, supplier) indizieren (paginiert)
    existing: list[dict[str, Any]] = []
    off = 0
    while True:
        page = mt.select("id,article_number,supplier,price,image_url").eq("user_id", SYS_USER) \
            .order("id").range(off, off + 999).execute().data or []
        existing.extend(page)
        if len(page) < 1000:
            break
        off += 1000
    idx: dict[tuple[str, str], dict] = {}
    for r in existing:
        key = (str(r.get("article_number", "")).strip().lower(), str(r.get("supplier", "")).strip().lower())
        idx[key] = r
    added, updated = 0, 0
    for r in rows:
        p = r.get("product") or {}
        art_nr = str(p.get("article_number", "")).strip()
        supplier = str(p.get("shop", "")).strip()
        if not art_nr:
            continue
        key = (art_nr.lower(), supplier.lower())
        price = p.get("price")
        image_url = p.get("image_url") or None
        if key in idx:
            ex = idx[key]
            patch: dict[str, Any] = {}
            if price is not None and float(price) != float(ex.get("price") or 0):
                patch["price"] = float(price)
            if image_url and image_url != ex.get("image_url"):
                patch["image_url"] = image_url
            if patch:
                mt.update(patch).eq("id", ex["id"]).execute()
                updated += 1
        else:
            mt.insert({
                "user_id": SYS_USER,
                "category": p.get("category") or "",
                "own_name": p.get("color") or p.get("title") or "",
                "title": p.get("title") or p.get("color") or "",
                "article_number": art_nr,
                "supplier": supplier,
                "price": float(price) if price is not None else None,
                "pack_size": p.get("quantity_text") or "",
                "product_url": p.get("product_url") or None,
                "image_url": image_url,
                "target_qty": 0,
                "unit": "Stück",
            }).execute()
            idx[key] = {"id": None}
            added += 1
    return {"added": added, "updated": updated}


@router.post("/restore/{snapshot_id}")
def restore_cart(snapshot_id: str) -> dict[str, Any]:
    """Stellt den Warenkorb aus einem Snapshot wieder her."""
    t = table("cart_items")
    s = table("cart_snapshots")
    if t is None or s is None:
        raise HTTPException(501, "Supabase nicht konfiguriert")
    
    snap = s.select("cart_data").eq("id", snapshot_id).eq("user_id", SYS_USER).execute().data
    if not snap:
        raise HTTPException(404, "Snapshot nicht gefunden")
    
    cart_data = snap[0].get("cart_data") or []
    
    # Aktuellen Warenkorb löschen
    t.delete().eq("user_id", SYS_USER).execute()
    
    # Snapshot-Daten einspielen
    if cart_data:
        rows = []
        for item in cart_data:
            p = item.get("product") or {}
            key = item.get("cart_key") or cart_key(p)
            qty = int(item.get("quantity", 1))
            rows.append({"user_id": SYS_USER, "cart_key": key, "product": p, "quantity": qty})
        if rows:
            t.insert(rows).execute()
    
    return _snapshot()