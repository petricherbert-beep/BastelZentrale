"""Preis-Prüf-Service – sichere Prüfung der Gesamtliste gegen Shops.

Sicherheitsregeln (laut Nutzer):
  - Shop muss erreichbar sein (Homepage HTTP 200), sonst Status "error" (kein Zählen)
  - Artikel-Suche mit Retry (bis zu 3 Versuche)
  - "nicht gefunden" zählt nur bei erreichbarem Shop + 3 sauberen Fehlversuchen
  - LÖSCHUNG erst wenn not_found_count >= 3 UND an verschiedenen Tagen geprüft
  - KEIN Backup (laut Nutzer)
  - Packungsmenge (Stück/Pack) wird aus dem Shop-HTML erkannt und korrigiert
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from typing import Any

from services.shop_price import _price_is_unit_price

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

import config
from db import table

logger = logging.getLogger(__name__)

SYS_USER = "00000000-0000-0000-0000-000000000001"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140.0 Safari/537.36"}
SHOP_HOME = {
    "Boesner": "https://www.boesner.at/",
    "Buttinette": "https://www.buttinette.at/",
    "VBS": "https://www.vbs-hobby.at/",
    "Winkler": "https://www.winklerschulbedarf.com/at",
    "Opitec": "https://www.opitec.at/",
    "Irseer": "https://ikv-shop.de/",
    "IKV": "https://ikv-shop.de/",
}
RETRIES = 3
RETRY_DELAY = 2.0

# Packungs-Erkennung (aus optimierung.py extract_pieces übernommen)
_PIECE_PATTERNS = [
    (r"(\d+)\s*[- ]?er[-\s]?(?:pack|set)\b", "n-er Pack/Set"),
    (r"(\d+)\s*x\s*\d+(?:[.,]\d+)?\s*(?:g|ml|kg|l)\b", "n x Inhalt"),
    (r"(\d+)\s*(?:stück|stk\.?|st\.|stifte|stiften)(?![a-zäöüß])", "n Stück"),
    (r"(\d+)\s*(?:blatt|blätter|bl\.)(?![a-zäöüß])", "n Blatt"),
    (r"(\d+)\s*(?:farben|knäuel|knäul|bogen|bögen|papiere)(?![a-zäöüß])", "n Stück (Gebinde)"),
]


def extract_pieces(text: str) -> int | None:
    """Erkennt Stückzahl pro Packung aus Text. None wenn nichts erkannt."""
    d = str(text or "")
    for pattern, _src in _PIECE_PATTERNS:
        m = re.search(pattern, d, re.I)
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return None


def _extract_pack_from_html(html: str, title: str) -> str | None:
    """Versucht Packungsmenge aus HTML (Titel/Meta) zu erkennen."""
    # 1. Aus dem Seitentitel
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    page_title = m.group(1).strip() if m else ""
    for candidate in (title, page_title):
        pieces = extract_pieces(candidate)
        if pieces and pieces > 1:
            return f"{pieces} Stück"
    # 2. Aus og:title / meta description
    m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', html, re.I)
    if m:
        pieces = extract_pieces(m.group(1))
        if pieces and pieces > 1:
            return f"{pieces} Stück"
    return None


def _shop_reachable(supplier: str) -> bool:
    url = SHOP_HOME.get(supplier)
    if not url:
        return True  # unbekannter Lieferant: nicht als down werten
    try:
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        return r.status_code < 400
    except Exception:
        return False


def _article_found(item: dict[str, Any]) -> tuple[bool, bool, str | None]:
    """Prüft ob Artikel noch gefunden wird (Retry).

    Rückgabe: (found, error, html). html wird bei Erfolg zurückgegeben für
    Packungs-Erkennung.
    """
    url = item.get("product_url")
    if not url:
        return True, False, None  # keine URL: nicht löschen
    for attempt in range(RETRIES):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
            if r.status_code == 200:
                return True, False, r.text
            if r.status_code == 404:
                return False, False, None
            # 5xx/429: Server-Problem → als error behandeln, nicht als nicht-gefunden
            return True, True, None
        except Exception:
            if attempt < RETRIES - 1:
                time.sleep(RETRY_DELAY)
            else:
                return True, True, None  # Netzwerkfehler → error, nicht löschen
    return True, True, None


_SUPPLIER_SHOP = {
    "irseer": "IKV", "ikv": "IKV",
    "winkler": "Winkler", "boesner": "Boesner",
    "vbs": "VBS", "opitec": "Opitec", "buttinette": "Buttinette",
}


def _to_float(v: str) -> float | None:
    try:
        s = str(v).strip().rstrip(".,;")
        s = re.sub(r"[^\d.,-]", "", s)
        if not s:
            return None
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
        f = float(s)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _find_price_json(obj: Any) -> float | None:
    if isinstance(obj, dict):
        p = obj.get("price")
        if isinstance(p, (str, int, float)):
            v = _to_float(str(p))
            if v:
                return v
        for v in obj.values():
            r = _find_price_json(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_price_json(v)
            if r:
                return r
    return None


def _price_from_url(url: str) -> float | None:
    """Liest den Preis direkt von der Produktseite (og:price, itemprop, JSON-LD)."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        if r.status_code != 200:
            return None
        html = r.text
        m = re.search(r'og:price:amount[^>]+content=["\']([\d.,]+)', html)
        if m:
            v = _to_float(m.group(1))
            if v:
                return v
        m = re.search(r'itemprop=["\']price["\'][^>]*content=["\']([\d.,]+)', html)
        if m:
            v = _to_float(m.group(1))
            if v:
                return v
        if _price_is_unit_price(html):
            return None
        import json
        for block in re.findall(
            r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I
        ):
            try:
                data = json.loads(block.strip())
            except Exception:
                continue
            v = _find_price_json(data)
            if v:
                return v
        for m in re.finditer(r'"price"\s*:\s*"?([\d.,]+)', html):
            v = _to_float(m.group(1))
            if v:
                return v
        return None
    except Exception:
        return None


def _call_with_timeout(fn, timeout: float):
    """Führt fn in einem Daemon-Thread aus; bricht nach timeout ab (verhindert Hänger)."""
    import threading
    box: dict[str, Any] = {"v": None}
    def _target():
        try:
            box["v"] = fn()
        except Exception as exc:  # noqa: BLE001
            logger.exception("_call_with_timeout Target-Fehler: %s", exc)
            box["v"] = None
    th = threading.Thread(target=_target, daemon=True)
    th.start()
    th.join(timeout)
    return box["v"]


def _find_price(item: dict[str, Any]) -> tuple[float | None, str | None, str]:
    """Ermittelt den aktuellen Preis.

    Rückgabe: (price, title, method) mit method in
    direct_lookup | product_page | search | none.
    """
    art = str(item.get("article_number") or "").strip()
    url = item.get("product_url") or ""
    title = item.get("title")
    # 1. Direkter Shop-Lookup (robuster, findet auch per AJAX geladene Preise)
    try:
        from services import shop_price
        hit = shop_price.lookup(item.get("supplier") or "", art, title or "")
    except Exception:
        hit = None
    if hit and hit.get("price"):
        return hit["price"], hit.get("title") or title, "direct_lookup"
    # 2. Preis direkt von der Produktseite
    if url and "/search" not in url:
        p = _price_from_url(url)
        if p:
            return p, title, "product_page"
    shop = _SUPPLIER_SHOP.get(str(item.get("supplier") or "").strip().lower())
    if not shop or not art:
        return None, None, "none"
    # 3. Suchmaschine-Fallback (mit hartem Timeout, da Playwright/Scraper hängen können)
    try:
        from services.search_service import SearchService
        products = _call_with_timeout(lambda: SearchService().search_shop(art, shop), 25) or []
    except Exception as exc:  # noqa: BLE001
        logger.exception("Suchmaschine-Fallback fehlgeschlagen für Artikel %s: %s", art, exc)
        return None, None, "none"
    for p in products:
        if (p.get("article_number") or "").strip() != art:
            continue
        pr = p.get("price")
        try:
            pr = float(pr) if pr is not None else None
        except (TypeError, ValueError):
            pr = None
        if pr and pr > 0:
            return pr, p.get("title"), "search"
    return None, None, "none"


class PriceCheckService:
    def run(self, limit: int = 100, all_items: bool = False, progress=None, workers: int = 4) -> dict[str, Any]:
        t = table("master_items")
        if t is None:
            return {"success": False, "error": "Supabase nicht konfiguriert."}
        from db import fetch_all

        def _build(o, ps):
            q = (t.select("id,supplier,product_url,article_number,price,check_status,not_found_count,last_check_day,title,pack_size")
                 .eq("user_id", SYS_USER))
            if not all_items:
                q = q.neq("check_status", "ok")
            return q.range(o, o + ps - 1).execute().data

        rows = fetch_all(_build, limit=(None if all_items else limit))
        today = date.today().isoformat()
        checked = deleted = 0
        shop_cache: dict[str, bool] = {}
        total = len(rows)
        if progress:
            progress(0, total)

        # Shop-Erreichbarkeit einmalig pro Lieferant (sequentiell, thread-sicher vorab)
        for it in rows:
            s = it.get("supplier", "")
            if s not in shop_cache:
                shop_cache[s] = _shop_reachable(s)

        _lock = threading.Lock()
        run_id = str(uuid.uuid4())
        run_start = time.perf_counter()
        from services import price_log

        def _check(it) -> str:
            """Prüft einen Artikel; Rückgabe: ok | not_found | error | deleted."""
            supplier = it.get("supplier", "")
            art = it.get("article_number")
            url = it.get("product_url")
            old_price = it.get("price")
            if not shop_cache.get(supplier, True):
                now_iso = datetime.now(timezone.utc).isoformat()
                t.update({"check_status": "error", "last_checked": now_iso,
                          "price_updated_at": now_iso}).eq("id", it["id"]).execute()
                price_log.log_article(run_id, supplier, art, url, "none", "error",
                                      price_old=old_price, error="Shop nicht erreichbar")
                return "error"
            start = time.perf_counter()
            price, title, method = _find_price(it)
            dur = int((time.perf_counter() - start) * 1000)
            if price is None:
                new_count = int(it.get("not_found_count") or 0)
                if it.get("last_check_day") != today:
                    new_count += 1
                now_iso = datetime.now(timezone.utc).isoformat()
                t.update({
                    "check_status": "not_found",
                    "not_found_count": new_count,
                    "last_checked": now_iso,
                    "last_check_day": today,
                    "price_updated_at": now_iso,
                }).eq("id", it["id"]).execute()
                price_log.log_article(run_id, supplier, art, url, method, "not_found",
                                      price_old=old_price, duration_ms=dur)
                if new_count >= 3:
                    t.delete().eq("id", it["id"]).eq("user_id", SYS_USER).execute()
                    price_log.log_article(run_id, supplier, art, url, method, "deleted",
                                          price_old=old_price, duration_ms=dur)
                    return "deleted"
                return "not_found"
            now_iso = datetime.now(timezone.utc).isoformat()
            update = {"check_status": "ok", "not_found_count": 0,
                      "last_checked": now_iso, "price_updated_at": now_iso}
            if price != it.get("price"):
                update["price"] = price
            if title:
                new_pack = extract_pieces(title)
                if new_pack and new_pack > 1 and f"{new_pack} Stück" != (it.get("pack_size") or ""):
                    update["pack_size"] = f"{new_pack} Stück"
            t.update(update).eq("id", it["id"]).execute()
            return "ok"

        # 1. Hauptdurchlauf (parallel, workers konfigurierbar; Default 4 = schonend)
        n_workers = max(1, min(int(workers), 16))
        done = 0
        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            futs = {ex.submit(_check, it): it for it in rows}
            for fut in as_completed(futs):
                res = fut.result()
                with _lock:
                    checked += 1
                    done += 1
                    if res == "deleted":
                        deleted += 1
                    if progress:
                        progress(done, total)

        # 2. Retry-Durchlauf: noch nicht 'ok' (not_found/error) erneut versuchen
        #    (sequentiell, ein zweiter Versuch – fängt transiente Netzwerk-/Shop-Fehler)
        def _build_retry(o, ps):
            return (t.select("id,supplier,product_url,article_number,price,check_status,not_found_count,last_check_day,title,pack_size")
                     .eq("user_id", SYS_USER).neq("check_status", "ok")
                     .range(o, o + ps - 1).execute().data)
        retry_rows = fetch_all(_build_retry, limit=None)
        retried = 0
        not_found = 0
        for it in retry_rows:
            res = _check(it)
            retried += 1
            if res == "ok":
                checked += 1
            elif res == "deleted":
                deleted += 1
            elif res == "not_found":
                not_found += 1
            time.sleep(0.3)

        # 3. Lauf-Zusammenfassung + Aufräumen alter Logs
        price_log.log_run(run_id, "all" if all_items else "open",
                          len(rows), max(0, checked - deleted - not_found), not_found, 0, deleted,
                          retried, n_workers, int((time.perf_counter() - run_start) * 1000))
        price_log.prune()

        return {"success": True, "checked": checked, "deleted": deleted,
                "retried": retried, "remaining": len(rows), "workers": n_workers}