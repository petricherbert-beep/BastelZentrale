"""Such-Endpunkt (Multi-Shop + Gesamtliste)."""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from db import table
from services.search_service import SearchService

_logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["search"])
_service = SearchService()
SYS_USER = "00000000-0000-0000-0000-000000000001"

# Cache für master_items-Rohdaten (verhindert 2000-Zeilen-Load alle 2s pro Poll)
_master_rows_cache: dict[str, Any] = {"ts": 0.0, "rows": None}
_MASTER_CACHE_TTL = 300.0


def _load_master_rows() -> list[dict]:
    now = time.time()
    rows = _master_rows_cache["rows"]
    if rows is not None and now - _master_rows_cache["ts"] < _MASTER_CACHE_TTL:
        return rows
    t = table("master_items")
    if t is None:
        return []
    # Paginiert laden (Supabase max-rows ~1000 pro Query)
    all_rows: list[dict] = []
    offset = 0
    while True:
        page = t.select("*").eq("user_id", SYS_USER).order("id").range(offset, offset + 999).execute().data or []
        all_rows.extend(page)
        if len(page) < 1000:
            break
        offset += 1000
    _master_rows_cache["rows"] = all_rows
    _master_rows_cache["ts"] = now
    return all_rows


class SearchRequest(BaseModel):
    query: str


def _norm(s: str) -> str:
    s = (s or "").lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _normalize_shop_name(shop: str) -> str:
    """Normalisiert Shop-Namen (z. B. Irseer -> IKV)."""
    mapping = {"irseer": "IKV", "ikv": "IKV"}
    return mapping.get((shop or "").strip().lower(), shop)

def _digits(s: str) -> str:
    """Extrahiert nur Ziffern (für Artikelnummern-Vergleich mit/ohne Punkte)."""
    return re.sub(r"\D", "", s or "")


_DERIVED = re.compile(r"\blackier\w*")


def _clean(s: str) -> str:
    """Entfernt abgeleitete Formen (lackiert, lackierung), die nicht auf Lack verweisen."""
    return _DERIVED.sub(" ", s or "")


def _word_re(w: str) -> re.Pattern:
    """Wort-Treffer: ab 4 Zeichen auch innerhalb eines Wortes
    (lack -> Klarlack, kleber -> Sekundenkleber). Kurze Wörter (<=3) nur exakt."""
    if len(w) >= 4:
        return re.compile(r"\b\w*" + re.escape(w) + r"\w*\b")
    return re.compile(r"\b" + re.escape(w) + r"\b")


def _search_master(query: str, limit: int = 50) -> list[dict]:
    """Durchsucht die Gesamtliste (master_items) nach Titel/Artikelnr/Eigener Bezeichnung."""
    # Artikelnummern (z.B. 99.500.48) nicht in Wörter zerlegen
    if re.match(r"^\d[\d.]+$", query.strip()):
        words = []
    else:
        words = [w for w in _norm(query).split() if len(w) >= 3]
    rows = _load_master_rows()
    qn = _norm(query)
    # Wort-Boundary-Muster pro Suchbegriff (verhindert "gel" in "gelb"/"kugel")
    word_res = [_word_re(w) for w in words]
    qn_word = _word_re(qn) if qn else None
    scored = []
    q_digits = _digits(query)
    for r in rows:
        # Titel/Eigene Bezeichnung/Artikelnummer = starke Treffer
        main = _clean(_norm(" ".join(str(r.get(k) or "") for k in ("title", "own_name", "article_number"))))
        cat = _norm(str(r.get("category") or ""))
        # Artikelnummer-Vergleich (Punkte ignorieren): "99.104.759" == "99104759"
        art_digits = _digits(str(r.get("article_number") or ""))
        art_match = bool(q_digits and len(q_digits) >= 4 and art_digits and art_digits == q_digits)
        if art_match:
            scored.append((1000, r))
            continue
        if not words:
            # Nur Artikelnummer-Match, keine Textsuche
            pass
        exact = sum(1 for wr in word_res if wr.search(main))
        if exact and words:
            matched = exact * 100
            # +200 nur bei exaktem Wort-Treffer des Gesamt-Queries (nicht Substring)
            if qn_word and qn_word.search(main):
                matched += 200
            scored.append((matched, r))
            continue
        # Kategorie nur als schwacher Treffer (z. B. Suche nach "Werkzeug"),
        # damit "lack" nicht die ganze Kategorie "Lacke / Kleber" zurückgibt.
        if words and qn_word and qn_word.search(cat):
            scored.append((10, r))
    scored.sort(key=lambda x: -x[0])
    # Wenn es starke Treffer gibt, Kategorie-Fallbacks (Score 10) ausblenden
    if any(s >= 100 for s, _ in scored):
        scored = [(s, r) for s, r in scored if s >= 100]
    out = []
    seen = set()
    for score, r in scored[:limit]:
        price = r.get("price")
        if price is None or float(price) <= 0:
            continue
        key = (str(r.get("supplier") or "").strip().lower(),
               str(r.get("article_number") or "").strip().lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "shop": _normalize_shop_name(r.get("supplier") or "Gesamtliste"),
            "title": r.get("title") or r.get("own_name") or "",
            "article_number": r.get("article_number") or "",
            "price": float(price) if price is not None else None,
            "image_url": r.get("image_url") or "",
            "product_url": r.get("product_url") or "",
            "score": float(score),
            "quantity_text": r.get("pack_size") or "",
            "category": r.get("category") or "",
            "color": r.get("own_name") or "",
            "source": "master",
        })
    return out


@router.post("/search")
def search(body: SearchRequest) -> dict:
    query = body.query.strip()
    if not query:
        return {"query": query, "products": [], "duration": 0.0, "shop_counts": {}}
    started = time.perf_counter()
    master_products = _search_master(query)
    for p in master_products:
        p["in_master"] = True
    duration = round(time.perf_counter() - started, 2)
    counts: dict[str, int] = {}
    for p in master_products:
        counts[p.get("shop", "?")] = counts.get(p.get("shop", "?"), 0) + 1
    # Suchbegriff protokollieren (für spätere Bereinigung / Auto-Suche)
    try:
        from services.search_log import log_query
        log_query(query, "web")
    except Exception as exc:  # noqa: BLE001
        _logger.exception("search_log.write fehlgeschlagen: %s", exc)
    # Online-Suche im Hintergrund starten (frischer Cache -> kein Refresh)
    import worker
    enq = worker.enqueue_search(query)
    fresh = bool(enq.get("fresh"))
    return {
        "query": query,
        "products": master_products,
        "duration": duration,
        "shop_counts": counts,
        "cached": bool(enq.get("cached")),
        "fresh": fresh,
        "online_pending": not fresh,
    }


@router.get("/search-online")
def search_online(query: str) -> dict:
    """Holt Online-Suchergebnisse – auch Zwischenstände (pro Shop)."""
    import worker
    from routers.search import _search_master
    result = worker.get_search_result(query)
    master_products = _search_master(query)
    for p in master_products:
        p["in_master"] = True
    master_arts = {(p.get("article_number") or "").strip().lower() for p in master_products if p.get("article_number")}
    shop_products = [p for p in result.get("products", [])
                     if (p.get("article_number") or "").strip().lower() not in master_arts]
    # Relevanzfilter: Shop-Artikel behalten, wenn ein Suchbegriff im Titel (Wort-Boundary)
    # ODER die Artikelnummer dem Suchbegriff entspricht (Artikelnummer-Abfragen wie 502234)
    # Artikelnummern (z.B. 99.500.48) nicht in Wörter zerlegen
    words = [] if re.match(r"^\d[\d.]+$", query.strip()) else [w for w in _norm(query).split() if len(w) >= 3]
    q_digits = _digits(query)

    def _relevant(p):
        if words:
            word_res = [_word_re(w) for w in words]
            if any(wr.search(_clean(_norm(p.get("title") or ""))) for wr in word_res):
                return True
        art = (p.get("article_number") or "").strip()
        if q_digits and _digits(art) == q_digits:
            return True
        if words:
            qn = _norm(query)
            art_re = _word_re(qn) if qn else None
            if art_re and art_re.search(art):
                return True
        return False

    shop_products = [p for p in shop_products if _relevant(p)]
    for p in shop_products:
        p["in_master"] = False
    combined = master_products + shop_products
    counts: dict[str, int] = {}
    for p in combined:
        counts[p.get("shop", "?")] = counts.get(p.get("shop", "?"), 0) + 1
    return {
        "done": result.get("done", False),
        "refreshing": result.get("refreshing", False),
        "products": combined,
        "shop_counts": counts,
        "shops_done": result.get("shops_done", []),
        "shops_total": result.get("shops_total", 0),
        "error": result.get("error"),
    }


@router.get("/search-log")
def get_search_log(limit: int = 2000) -> dict:
    """Protokollierte Suchbegriffe (aggregiert, häufigste zuerst)."""
    from services.search_log import list_queries
    queries = list_queries(limit)
    return {"queries": queries, "total": len(queries)}


@router.delete("/search-log")
def clear_search_log() -> dict:
    """Löscht alle protokollierten Suchbegriffe."""
    from services.search_log import clear_queries
    removed = clear_queries()
    return {"success": True, "removed": removed}


@router.post("/search-log/dedupe")
def dedupe_search_log() -> dict:
    """Bereinigt doppelte Suchbegriffe (pro Begriff bleibt der neueste Eintrag)."""
    from services.search_log import dedupe_queries
    removed = dedupe_queries()
    return {"success": True, "removed": removed}


class RenameRequest(BaseModel):
    old: str
    new: str


@router.patch("/search-log")
def rename_search_log(body: RenameRequest) -> dict:
    """Benennt einen protokollierten Suchbegriff um."""
    from services.search_log import rename_query
    ok = rename_query(body.old, body.new)
    return {"success": ok}


@router.delete("/search-log/{query}")
def delete_search_log(query: str) -> dict:
    """Löscht einen einzelnen protokollierten Suchbegriff."""
    from services.search_log import delete_query
    ok = delete_query(query)
    return {"success": ok}