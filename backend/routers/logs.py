"""Logs der Preis-Prüfung (Artikel + Lauf-Zusammenfassung)."""
from __future__ import annotations

from fastapi import APIRouter, Query

from db import table

router = APIRouter(prefix="/api/logs", tags=["logs"])


@router.get("/price-check")
def price_check_logs(limit: int = Query(100, ge=1, le=1000),
                     offset: int = Query(0, ge=0),
                     supplier: str | None = Query(None),
                     status: str | None = Query(None)) -> dict:
    """Letzte Preis-Prüf-Logs (optional nach Lieferant/Status gefiltert)."""
    t = table("price_check_log")
    if t is None:
        return {"items": [], "runs": []}
    q = t.select("*").order("created_at", desc=True)
    if supplier:
        q = q.eq("supplier", supplier)
    if status:
        q = q.eq("status", status)
    items = q.range(offset, offset + limit - 1).execute().data or []

    r = table("price_check_runs")
    runs = (r.select("*").order("created_at", desc=True).limit(20).execute().data
            if r is not None else [])
    return {"items": items, "runs": runs or []}


@router.get("/search")
def search_runs(limit: int = Query(50, ge=1, le=500)) -> dict:
    """Log der Such-Update-Läufe (Datum/Zeit, Begriffe, Treffer je Lieferant)."""
    t = table("search_runs")
    if t is None:
        return {"runs": []}
    rows = t.select("*").order("created_at", desc=True).limit(limit).execute().data or []
    return {"runs": rows}


@router.get("/schedule")
def schedule_runs(limit: int = Query(50, ge=1, le=500)) -> dict:
    """Log der Zeitplan-Auslöser (Preis-Update / Such-Automatik)."""
    t = table("schedule_runs")
    if t is None:
        return {"runs": []}
    rows = t.select("*").order("created_at", desc=True).limit(limit).execute().data or []
    return {"runs": rows}


@router.post("/search-update")
def search_update() -> dict:
    """Aktualisiert alle protokollierten Suchbegriffe (Hintergrund) und loggt den Lauf."""
    import threading
    import worker
    from services.search_log import list_queries
    terms = [q.get("query") for q in list_queries(2000) if q.get("query")]
    if not terms:
        return {"success": False, "error": "Keine Suchbegriffe vorhanden.", "terms": 0}
    threading.Thread(target=worker.run_automation_search, args=(terms, "manual"),
                     daemon=True).start()
    return {"success": True, "terms": len(terms)}