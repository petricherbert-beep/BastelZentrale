"""Logging-Handler für Scraper-Verifikations-Logs in Supabase."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from db import table, get_client


class SupabaseVerificationHandler(logging.Handler):
    """Handler der VERIFICATION-Logs in die Tabelle scraper_verification_log schreibt."""

    def __init__(self, level: int = logging.WARNING):
        super().__init__(level)
        self._lock = threading.Lock()
        self._client = None

    def _get_client(self):
        if self._client is None:
            self._client = get_client()
        return self._client

    def emit(self, record: logging.LogRecord) -> None:
        if not record.getMessage().startswith("VERIFICATION:"):
            return

        # Parse the log message
        # Format: "VERIFICATION: Artikel auf Lieferanten-Homepage gefunden, aber Scraper lieferte kein Ergebnis | Shop=Buttinette | Artikelnummer=99.500.48 | Gefunden unter=https://... | Titel=Verschlüsse, silber, 6 x 4 mm, 5 Stück"
        msg = record.getMessage()
        parts = msg.split(" | ")
        data = {}
        for part in parts:
            if "=" in part:
                key, value = part.split("=", 1)
                data[key.strip().lower().replace(" ", "_")] = value.strip()

        supplier = data.get("shop", "Unknown")
        article_number = data.get("artikelnummer", "")
        found_url = data.get("gefunden_unter", "")
        title = data.get("titel", "")

        row = {
            "supplier": supplier,
            "article_number": article_number,
            "found_url": found_url,
            "title": title,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        client = self._get_client()
        if client is None:
            return

        try:
            with self._lock:
                client.table("scraper_verification_log").insert(row).execute()
        except Exception:
            # Fail silently - logging handler should never crash the app
            pass


def install_verification_handler() -> SupabaseVerificationHandler | None:
    """Installiert den Handler im root-Logger. Returns handler or None if Supabase not configured."""
    if get_client() is None:
        return None
    handler = SupabaseVerificationHandler(logging.WARNING)
    formatter = logging.Formatter("%(message)s")
    handler.setFormatter(formatter)
    logging.getLogger().addHandler(handler)
    return handler