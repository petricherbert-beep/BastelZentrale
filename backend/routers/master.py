"""Gesamtliste-Endpunkt (master_items, scrollbar, paginiert)."""
from __future__ import annotations

import io

from fastapi import APIRouter, Query, Response
from openpyxl import Workbook
from pydantic import BaseModel

from db import table

router = APIRouter(prefix="/api/master-items", tags=["master"])
SYS_USER = "00000000-0000-0000-0000-000000000001"


class NewItem(BaseModel):
    category: str = ""
    own_name: str = ""
    title: str
    article_number: str = ""
    supplier: str = ""
    price: float | None = None
    pack_size: str = ""
    product_url: str | None = None
    image_url: str | None = None


@router.post("")
def add_item(body: NewItem) -> dict:
    t = table("master_items")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    row = {
        "user_id": SYS_USER,
        "category": body.category,
        "own_name": body.own_name or body.title,
        "title": body.title,
        "article_number": body.article_number,
        "supplier": body.supplier,
        "price": body.price,
        "pack_size": body.pack_size,
        "product_url": body.product_url,
        "image_url": body.image_url,
        "target_qty": 0,
        "unit": "Stück",
        "check_status": "pending",
    }
    res = t.insert(row).execute()
    return {"success": True, "item": res.data[0] if res.data else None}


@router.get("")
def list_items(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    q: str = "",
    category: str = "",
) -> dict:
    t = table("master_items")
    if t is None:
        return {"items": [], "total": 0, "limit": limit, "offset": offset}
    query = t.select("*").eq("user_id", SYS_USER)
    if category:
        query = query.eq("category", category)
    if q:
        query = query.ilike("title", f"%{q}%")
    rows = query.order("category").order("own_name").order("id").range(offset, offset + limit - 1).execute().data or []
    # Gesamtanzahl
    cnt = t.select("id", count="exact").eq("user_id", SYS_USER)
    if category:
        cnt = cnt.eq("category", category)
    total = cnt.execute().count or 0
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.patch("/{item_id}")
def update_item(item_id: str, body: dict) -> dict:
    t = table("master_items")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    allowed = {"own_name", "title", "category", "article_number", "supplier",
               "price", "pack_size", "target_qty", "preferred_supplier", "notes"}
    update = {k: v for k, v in body.items() if k in allowed}
    if not update:
        return {"success": False, "error": "Keine gültigen Felder."}
    res = t.update(update).eq("id", item_id).eq("user_id", SYS_USER).execute()
    return {"success": True, "item": res.data[0] if res.data else None}


@router.delete("/{item_id}")
def delete_item(item_id: str) -> dict:
    t = table("master_items")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    t.delete().eq("id", item_id).eq("user_id", SYS_USER).execute()
    return {"success": True}


@router.get("/export.xlsx")
def export_xlsx() -> Response:
    t = table("master_items")
    rows: list[dict] = []
    if t is not None:
        off = 0
        while True:
            batch = (t.select("*").eq("user_id", SYS_USER)
                     .order("category").order("own_name").order("id")
                     .range(off, off + 499).execute().data or [])
            rows += batch
            if len(batch) < 500:
                break
            off += 500
    wb = Workbook()
    ws = wb.active
    ws.title = "Gesamtliste"
    ws.append(["Kategorie", "Eigene Bezeichnung", "Titel", "Artikelnummer",
               "Lieferant", "Preis (€)", "Verpackungsmenge", "Produkt-URL", "Bild-URL"])
    for r in rows:
        ws.append([r.get("category", ""), r.get("own_name", ""), r.get("title", ""),
                   r.get("article_number", ""), r.get("supplier", ""), r.get("price"),
                   r.get("pack_size", ""), r.get("product_url", ""), r.get("image_url", "")])
    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Gesamtliste.xlsx"'},
    )


@router.get("/categories")
def categories() -> dict:
    t = table("master_items")
    if t is None:
        return {"categories": []}
    rows = t.select("category").eq("user_id", SYS_USER).limit(2000).execute().data or []
    cats = sorted({r.get("category", "") for r in rows if r.get("category")})
    return {"categories": cats}