"""Logging für die Preis-Prüfung (Artikel + Lauf-Zusammenfassung).

Schreibt in die Tabellen `price_check_log` (je Artikel) und
`price_check_runs` (je Lauf). Fehler beim Loggen werden geloggt,
unterbrechen die Prüfung aber nie.
"""
from __future__ import annotations

import datetime
import logging
import os
from typing import Any

from db import table

SYS_USER = "00000000-0000-0000-0000-000000000001"
_logger = logging.getLogger(__name__)
_RETENTION_DAYS = int(os.getenv("PRICE_LOG_RETENTION_DAYS", "30"))


def log_article(run_id, supplier, article_number, product_url, method, status,
                price_found=None, price_old=None, price_new=None,
                article_on_page=None, article_match=None, http_status=None,
                error=None, duration_ms=None) -> None:
    try:
        t = table("price_check_log")
        if t is None:
            return
        t.insert({
            "user_id": SYS_USER, "run_id": run_id, "supplier": supplier,
            "article_number": article_number, "product_url": product_url,
            "method": method, "status": status, "price_found": price_found,
            "price_old": price_old, "price_new": price_new,
            "article_on_page": article_on_page, "article_match": article_match,
            "http_status": http_status, "error": error, "duration_ms": duration_ms,
        }).execute()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("price_check_log schreiben fehlgeschlagen: %s", exc)


def log_run(run_id, mode, total, ok, not_found, error, deleted, retried,
            workers, duration_ms) -> None:
    try:
        t = table("price_check_runs")
        if t is None:
            return
        t.insert({
            "user_id": SYS_USER, "run_id": run_id, "mode": mode, "total": total,
            "ok": ok, "not_found": not_found, "error": error, "deleted": deleted,
            "retried": retried, "workers": workers, "duration_ms": duration_ms,
        }).execute()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("price_check_runs schreiben fehlgeschlagen: %s", exc)


def prune(max_age_days: int | None = None) -> None:
    """Löscht Log-Einträge älter als max_age_days (Standard aus Env, sonst 30)."""
    days = max_age_days if max_age_days is not None else _RETENTION_DAYS
    try:
        cutoff = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=days)).isoformat()
        for name in ("price_check_log", "price_check_runs"):
            t = table(name)
            if t is not None:
                t.delete().lt("created_at", cutoff).execute()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("price_log Prunung fehlgeschlagen: %s", exc)