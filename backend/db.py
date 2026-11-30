"""Supabase-Client (serverseitig, Secret-Key umgeht RLS)."""
from __future__ import annotations

import threading
from typing import Any

from supabase import create_client, Client

import config

_client: Client | None = None
_lock = threading.Lock()


def get_client() -> Client | None:
    """Thread-sicherer Singleton-Client (Secret-Key = Service-Rolle)."""
    global _client
    if _client is not None:
        return _client
    with _lock:
        if _client is not None:
            return _client
        if not config.SUPABASE_URL or not config.SERVICE_KEY:
            return None
        _client = create_client(config.SUPABASE_URL, config.SERVICE_KEY)
        return _client


def table(name: str):
    """Liefert ein Table-Handle oder None."""
    c = get_client()
    return c.table(name) if c else None


def upsert(name: str, rows: list[dict[str, Any]], on_conflict: str = "id"):
    t = table(name)
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert"}
    try:
        t.upsert(rows, on_conflict=on_conflict).execute()
        return {"success": True, "count": len(rows)}
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": str(exc)}


def select_all(name: str, limit: int = 1000) -> list[dict[str, Any]]:
    t = table(name)
    if t is None:
        return []
    try:
        res = t.select("*").limit(limit).execute()
        return res.data or []
    except Exception:  # noqa: BLE001
        return []


def fetch_all(build, page_size: int = 1000, limit: int | None = None) -> list[dict[str, Any]]:
    """Paginierter Fetch (Supabase max-rows ~1000 pro Query).

    build(offset, page_size) -> list[dict]  (baut die Query und führt sie aus).
    limit=None  -> alle Zeilen; limit=N -> höchstens N Zeilen.
    """
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        remaining = None if limit is None else limit - len(rows)
        if remaining is not None and remaining <= 0:
            break
        ps = page_size if remaining is None else min(page_size, remaining)
        try:
            page = build(offset, ps) or []
        except Exception:  # noqa: BLE001
            break
        rows.extend(page)
        if len(page) < ps:
            break
        offset += ps
    return rows