"""Bild-Service – nutzt die funktionierenden Shop-Scraper aus Preisaktualisierung.

Lädt Produktbilder über die shop-spezifischen Scraper (vbs.py, boesner.py, ...),
die die Variante per Artikelnummer (SKU) korrekt matchen.
"""
from __future__ import annotations

import io
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import requests
import urllib3
from PIL import Image as PILImage

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

import config
from db import table

SYS_USER = "00000000-0000-0000-0000-000000000001"
BUCKET = "product-images"
MAX_SIZE = (400, 400)
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140.0 Safari/537.36"}
TIMEOUT = 10

_running = False
_lock = threading.Lock()

# Lieferant -> Shop-Name in der vendored Suchmaschine
_SUPPLIER_SHOP = {
    "irseer": "IKV", "ikv": "IKV",
    "winkler": "Winkler", "boesner": "Boesner",
    "vbs": "VBS", "opitec": "Opitec", "buttinette": "Buttinette",
}


def _resolve_image_url(item: dict[str, Any]) -> str | None:
    """Ermittelt eine Bild-URL über die vendored Suchmaschine (Artikelnummer) oder og:image der Produktseite."""
    art = str(item.get("article_number") or "").strip()
    shop = _SUPPLIER_SHOP.get(str(item.get("supplier") or "").strip().lower())
    if shop and art:
        try:
            from services.search_service import SearchService
            products = SearchService().search_shop(art, shop)
            for p in products:
                if (p.get("article_number") or "").strip() == art and p.get("image_url"):
                    return p["image_url"]
        except Exception:
            pass
    url = item.get("product_url")
    if url and "/search" not in url:
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            if r.status_code == 200:
                m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', r.text)
                if m and "404" not in m.group(1):
                    return m.group(1)
                m = re.search(r'<img[^>]+src=["\']([^"\']+)', r.text)
                if m and "404" not in m.group(1):
                    return m.group(1)
        except Exception:
            pass
    return None


def _resize(data: bytes) -> bytes | None:
    try:
        img = PILImage.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None
    img.thumbnail(MAX_SIZE, PILImage.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=80)
    return out.getvalue()


def _public_url(filename: str) -> str:
    return f"{config.SUPABASE_URL}/storage/v1/object/public/{BUCKET}/{filename}"


def _get_storage():
    from db import get_client
    return get_client()


def cache_image_url(url: str) -> str | None:
    """Lädt ein externes Bild, cacht es dauerhaft im Storage und gibt die öffentliche URL zurück.

    Bereits gecachte (Storage-)URLs werden unverändert zurückgegeben.
    """
    if not url or "/storage/v1/object/public/" in url:
        return url or None
    try:
        ir = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        if ir.status_code != 200:
            return None
        resized = _resize(ir.content)
        if not resized:
            return None
        import uuid
        filename = f"search-{uuid.uuid4().hex}.jpg"
        client = _get_storage()
        if client is None:
            return None
        client.storage.from_(BUCKET).upload(
            filename, resized, {"content-type": "image/jpeg", "upsert": "true"}
        )
        return _public_url(filename)
    except Exception:
        return None


def process_item(item: dict[str, Any]) -> bool:
    img_url = _resolve_image_url(item)
    if not img_url:
        # Kein Bild auffindbar → Artikel vermutlich nicht mehr vorhanden
        try:
            t = table("master_items")
            t.update({"check_status": "not_found", "last_checked": "now()",
                      "price_updated_at": "now()"}).eq("id", item["id"]).execute()
        except Exception:
            pass
        return False
    try:
        ir = requests.get(img_url, headers=HEADERS, timeout=TIMEOUT)
        if ir.status_code != 200:
            return False
        resized = _resize(ir.content)
        if not resized:
            return False
        filename = f"{item['id']}.jpg"
        client = _get_storage()
        if client is None:
            return False
        client.storage.from_(BUCKET).upload(
            filename, resized, {"content-type": "image/jpeg", "upsert": "true"}
        )
        t = table("master_items")
        t.update({"image_url": _public_url(filename)}).eq("id", item["id"]).execute()
        return True
    except Exception:
        return False


def download_missing(limit: int = 50, progress=None, base: int = 0, total: int = 0) -> dict[str, Any]:
    global _running
    from concurrent.futures import ThreadPoolExecutor, as_completed

    with _lock:
        if _running:
            return {"success": False, "error": "Läuft bereits."}
        _running = True
    try:
        t = table("master_items")
        if t is None:
            return {"success": False, "error": "Supabase nicht konfiguriert."}
        rows = (
            t.select("id,product_url,image_url,article_number,supplier")
            .eq("user_id", SYS_USER)
            .is_("image_url", "null")
            .limit(limit)
            .execute()
            .data
            or []
        )
        ok = 0
        done = 0
        workers = min(5, len(rows)) if rows else 1
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(process_item, it): it for it in rows}
            for fut in as_completed(futures):
                done += 1
                try:
                    if fut.result():
                        ok += 1
                except Exception:
                    pass
                if progress:
                    progress(base + done, total)
        return {"success": True, "processed": len(rows), "downloaded": ok}
    finally:
        with _lock:
            _running = False


def download_all(max_batches: int = 30, batch: int = 50, progress=None) -> dict[str, Any]:
    t0 = table("master_items")
    total = 0
    if t0 is not None:
        total = (t0.select("id", count="exact").eq("user_id", SYS_USER)
                 .is_("image_url", "null").execute().count or 0)
    if progress:
        progress(0, total)
    total_ok = 0
    total_proc = 0
    for i in range(max_batches):
        res = download_missing(batch, progress=progress, base=total_proc, total=total)
        if not res.get("success"):
            time.sleep(2)
            continue
        total_proc += res.get("processed", 0)
        total_ok += res.get("downloaded", 0)
        if res.get("processed", 0) == 0:
            break
    t = table("master_items")
    remaining = 0
    if t is not None:
        rows = t.select("id").eq("user_id", SYS_USER).is_("image_url", "null").limit(1).execute().data or []
        remaining = len(rows)
    if progress:
        progress(total_proc, total)
    return {"success": True, "processed": total_proc, "downloaded": total_ok, "remaining": remaining}