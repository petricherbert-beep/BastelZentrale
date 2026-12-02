"""Gesamtliste-Endpunkt (master_items, scrollbar, paginiert)."""
from __future__ import annotations

import io
import logging

from fastapi import APIRouter, Query, Response
from openpyxl import Workbook
from pydantic import BaseModel

from db import table, cart_key

_logger = logging.getLogger(__name__)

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


def _norm(s: str) -> str:
    s = (s or "").lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return "".join(ch if ch.isalnum() else " " for ch in s).strip()


def _all_categories() -> set[str]:
    """Alle Kategorien: aus master_items + categories-Tabelle (paginiert)."""
    cats: set[str] = set()
    t = table("master_items")
    if t is not None:
        offset = 0
        while True:
            page = t.select("category").eq("user_id", SYS_USER).range(offset, offset + 999).execute().data or []
            for r in page:
                c = (r.get("category") or "").strip()
                if c:
                    cats.add(c)
            if len(page) < 1000:
                break
            offset += 1000
    ct = table("categories")
    if ct is not None:
        offset = 0
        while True:
            page = ct.select("name").eq("user_id", SYS_USER).range(offset, offset + 999).execute().data or []
            for r in page:
                n = (r.get("name") or "").strip()
                if n:
                    cats.add(n)
            if len(page) < 1000:
                break
            offset += 1000
    return cats


def _guess_category(title: str) -> str:
    """Ermittelt Kategorie aus dem Titel (längster Treffer), sonst 'Unklar'."""
    cats = {c for c in _all_categories() if c != "Unklar"}
    nt = _norm(title)
    best = ""
    for c in cats:
        nc = _norm(c)
        if nc and nc in nt and len(c) > len(best):
            best = c
    return best or "Unklar"


@router.post("")
def add_item(body: NewItem) -> dict:
    t = table("master_items")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    category = body.category.strip() or _guess_category(body.title)
    row = {
        "user_id": SYS_USER,
        "category": category,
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


@router.get("/check-status")
def check_status() -> dict:
    """Zusammenfassung des Preis-Prüf-Status (ok/error/not_found/pending + letzter Prüfzeitpunkt)."""
    t = table("master_items")
    empty = {"total": 0, "ok": 0, "error": 0, "not_found": 0, "pending": 0, "last_checked": None}
    if t is None:
        return empty
    from collections import Counter
    from db import fetch_all

    def _build(o, ps):
        return (t.select("check_status,last_checked")
                 .eq("user_id", SYS_USER).range(o, o + ps - 1).execute().data)

    rows = fetch_all(_build, limit=None) or []
    c = Counter((r.get("check_status") or "pending") for r in rows)
    last = None
    for r in rows:
        lc = r.get("last_checked")
        if lc and (last is None or lc > last):
            last = lc
    return {"total": len(rows), "ok": c.get("ok", 0), "error": c.get("error", 0),
            "not_found": c.get("not_found", 0), "pending": c.get("pending", 0),
            "last_checked": last}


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
    import datetime

    import requests
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Font, Alignment
    from openpyxl.utils import get_column_letter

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

    # Warenkorb-Mengen je Artikel (cart_key) laden
    qty_map: dict[str, int] = {}
    ct = table("cart_items")
    if ct is not None:
        for c in (ct.select("*").eq("user_id", SYS_USER).execute().data or []):
            p = c.get("product") or {}
            key = cart_key(p)
            qty_map[key] = int(c.get("quantity", 1))

    def _fmt_dt(v) -> str:
        if not v:
            return ""
        try:
            return datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00")).strftime("%d.%m.%y %H:%M")
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Datum parsen fehlgeschlagen (%r): %s", v, exc)
            return str(v)[:16]

    header = ["Kategorie", "Eigene Bezeichnung", "Shopbezeichnung", "Artikelnummer",
              "Lieferant", "Preis aktuell", "Anzahl", "Preis gesamt", "Bild",
              "Aktualisiert", "Preis_alt", "Preisänderung", "URL", "Status", "Packungsmenge"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Gesamtliste"
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")

    eur = '#,##0.00 " €"'
    chg = '+#,##0.00;-#,##0.00'
    for i, r in enumerate(rows, start=2):
        price = r.get("price")
        price = float(price) if price is not None else 0.0
        price_old = r.get("price_old")
        price_old = float(price_old) if price_old is not None else None
        key = cart_key({"shop": r.get("supplier", ""), "product_url": r.get("product_url", ""),
                        "article_number": r.get("article_number", ""), "title": r.get("title", "")})
        qty = qty_map.get(key, 0)
        total = round(price * qty, 2)
        change = round(price - price_old, 2) if price_old is not None else None
        nfc = int(r.get("not_found_count") or 0)
        status = "ok" if nfc <= 0 else f"nicht gefunden ({nfc})"
        ws.cell(row=i, column=1, value=r.get("category", ""))
        ws.cell(row=i, column=2, value=r.get("own_name", ""))
        ws.cell(row=i, column=3, value=r.get("title", ""))
        ws.cell(row=i, column=4, value=r.get("article_number", ""))
        ws.cell(row=i, column=5, value=r.get("supplier", ""))
        cprice = ws.cell(row=i, column=6, value=price); cprice.number_format = eur
        ws.cell(row=i, column=7, value=qty)
        ctot = ws.cell(row=i, column=8, value=total); ctot.number_format = eur
        # Bild (Spalte 9) eingebettet – 64x64-Leinwand, zentriert, unverzerrt
        img_url = r.get("image_url")
        if img_url and str(img_url).startswith("http"):
            try:
                from PIL import Image as PILImage
                data = requests.get(img_url, timeout=10, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/120 Safari/537.36",
                }).content
                im = PILImage.open(io.BytesIO(data)).convert("RGB")
                im.thumbnail((64, 64))
                canvas = PILImage.new("RGB", (64, 64), (255, 255, 255))
                canvas.paste(im, ((64 - im.width) // 2, (64 - im.height) // 2))
                cbuf = io.BytesIO()
                canvas.save(cbuf, format="PNG")
                cbuf.seek(0)
                img = XLImage(cbuf)
                img.width = 64
                img.height = 64
                ws.add_image(img, f"I{i}")
                ws.row_dimensions[i].height = 50
            except Exception as exc:  # noqa: BLE001
                _logger.exception("Bild-Download für Artikel %s fehlgeschlagen: %s", r.get("article_number"), exc)
        ws.cell(row=i, column=10, value=_fmt_dt(r.get("price_updated_at")))
        cold = ws.cell(row=i, column=11, value=price_old); cold.number_format = eur
        cchg = ws.cell(row=i, column=12, value=change); cchg.number_format = chg
        ws.cell(row=i, column=13, value=r.get("product_url", ""))
        ws.cell(row=i, column=14, value=status)
        ws.cell(row=i, column=15, value=r.get("pack_size", ""))

    widths = [14, 18, 34, 14, 12, 12, 8, 13, 12, 16, 11, 12, 40, 16, 14]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.freeze_panes = "A2"

    # Schrift: Calibri 10 (Kopfzeile fett)
    calibri = Font(name="Calibri", size=10)
    calibri_b = Font(name="Calibri", size=10, bold=True)
    for row in ws.iter_rows():
        for c in row:
            c.font = calibri_b if c.row == 1 else calibri

    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Gesamtliste.xlsx"'},
    )


@router.get("/categories")
def categories() -> dict:
    return {"categories": sorted(_all_categories())}


class CatName(BaseModel):
    name: str


class CatRename(BaseModel):
    old: str
    new: str


@router.post("/categories")
def add_category(body: CatName) -> dict:
    name = body.name.strip()
    if not name:
        return {"success": False, "error": "Name leer."}
    ct = table("categories")
    if ct is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    try:
        ct.upsert({"user_id": SYS_USER, "name": name}, on_conflict="user_id,name").execute()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Kategorie anlegen fehlgeschlagen: %s", exc)
        return {"success": False, "error": str(exc)}
    return {"success": True, "category": name}


@router.patch("/categories/rename")
def rename_category(body: CatRename) -> dict:
    old = body.old.strip()
    new = body.new.strip()
    if not old or not new or old == new:
        return {"success": False, "error": "Ungültiger Name."}
    ct = table("categories")
    mt = table("master_items")
    try:
        if ct is not None:
            ct.delete().eq("user_id", SYS_USER).eq("name", old).execute()
            ct.upsert({"user_id": SYS_USER, "name": new}, on_conflict="user_id,name").execute()
        if mt is not None:
            mt.update({"category": "Unklar"}).eq("user_id", SYS_USER).eq("category", name).execute()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Kategorie löschen fehlgeschlagen: %s", exc)
        return {"success": False, "error": str(exc)}
    return {"success": True}


@router.delete("/categories/{name}")
def delete_category(name: str) -> dict:
    name = name.strip()
    if not name:
        return {"success": False, "error": "Name leer."}
    ct = table("categories")
    mt = table("master_items")
    try:
        if ct is not None:
            ct.delete().eq("user_id", SYS_USER).eq("name", name).execute()
        if mt is not None:
            # Items dieser Kategorie nach "Unklar" verschieben (sonst bleibt sie sichtbar)
            mt.update({"category": "Unklar"}).eq("user_id", SYS_USER).eq("category", name).execute()
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": str(exc)}
    return {"success": True}