"""Protokoll der Suchbegriffe (Supabase-Tabelle search_log + Datei-Fallback).

Zweck: Alle vom Nutzer gestarteten Suchanfragen werden mit Zeitstempel
gespeichert, um die Liste später zu bereinigen und häufige Begriffe
automatisch suchen zu lassen.

Logging-Fehler werden protokolliert, beeinträchtigen die Suche aber nie.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_lock = threading.RLock()
_logger = logging.getLogger(__name__)


def _pick_log_path() -> Path:
    env = os.environ.get("SEARCH_LOG_PATH")
    if env:
        return Path(env)
    p = Path(__file__).resolve().parent.parent / ".search_log.jsonl"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8"):
            pass
        return p
    except Exception:  # noqa: BLE001 – z. B. read-only FS (Render) -> /tmp
        _logger.debug("Such-Log-Pfad nicht beschreibbar, Fallback /tmp")
        return Path(tempfile.gettempdir()) / "bastelzentrale_search_log.jsonl"


_LOG_PATH = _pick_log_path()


def _sb_table():
    try:
        from db import table
        return table("search_log")
    except Exception as exc:  # noqa: BLE001
        _logger.exception("search_log Tabelle nicht verfügbar: %s", exc)
        return None


def log_query(query: str, source: str = "web") -> None:
    """Protokolliert einen Suchbegriff (Supabase + Datei-Fallback)."""
    query = (query or "").strip()
    if not query:
        return
    try:
        t = _sb_table()
        if t is not None:
            try:
                t.insert({"query": query, "source": source}).execute()
            except Exception as exc:  # noqa: BLE001
                _logger.exception("search_log Insert (Supabase) fehlgeschlagen: %s", exc)
                pass
    except Exception as exc:  # noqa: BLE001
        _logger.exception("search_log log_query äußerer Fehler: %s", exc)
        pass
    try:
        with _lock:
            import datetime
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
            with open(_LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"query": query, "source": source, "ts": ts}, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Such-Log-Datei schreiben fehlgeschlagen: %s", exc)
        pass


def _aggregate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    agg: dict[str, dict[str, Any]] = {}
    for r in rows:
        q = (r.get("query") or "").strip()
        if not q:
            continue
        ts = r.get("ts")
        e = agg.get(q)
        if e is None:
            agg[q] = {"query": q, "count": 1, "first_ts": ts, "last_ts": ts}
        else:
            e["count"] += 1
            if ts and (e["last_ts"] is None or str(ts) > str(e["last_ts"])):
                e["last_ts"] = ts
            if ts and (e["first_ts"] is None or str(ts) < str(e["first_ts"])):
                e["first_ts"] = ts
    out = list(agg.values())
    out.sort(key=lambda e: (e["count"], str(e["last_ts"] or "")), reverse=True)
    return out


def _file_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with _lock:
            if not _LOG_PATH.exists():
                return rows
            for line in _LOG_PATH.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("Such-Log-Zeile parsen fehlgeschlagen: %s", exc)
                    continue
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Such-Log-Datei lesen fehlgeschlagen: %s", exc)
        pass
    return rows


def list_queries(limit: int = 2000) -> list[dict[str, Any]]:
    """Gibt aggregierte Suchbegriffe (häufigste zuerst) zurück."""
    rows: list[dict[str, Any]] = []
    t = _sb_table()
    if t is not None:
        try:
            res = t.select("query,ts").order("ts", desc=True).limit(limit).execute()
            rows = res.data or []
        except Exception as exc:  # noqa: BLE001
            _logger.exception("search_log Abfrage fehlgeschlagen: %s", exc)
            rows = []
    if not rows:
        rows = _file_rows()[-limit:]
    return _aggregate(rows)


def dedupe_queries() -> int:
    """Entfernt doppelte Einträge; pro Suchbegriff bleibt der neueste.

    Gibt die Anzahl der gelöschten Zeilen zurück.
    """
    removed = 0
    t = _sb_table()
    if t is not None:
        try:
            rows = t.select("id,query,ts").order("ts", desc=True).limit(100000).execute().data or []
            seen: set[str] = set()
            dup_ids: list[Any] = []
            for r in rows:
                q = (r.get("query") or "").strip()
                if not q:
                    continue
                if q in seen:
                    dup_ids.append(r.get("id"))
                else:
                    seen.add(q)
            for did in dup_ids:
                try:
                    t.delete().eq("id", did).execute()
                    removed += 1
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("Such-Log-Dedupe (Supabase) fehlgeschlagen: %s", exc)
        except Exception as exc:  # noqa: BLE001
            _logger.exception("search_log Dedupe Abfrage fehlgeschlagen: %s", exc)
    try:
        with _lock:
            rows = _file_rows()
            seen_f: set[str] = set()
            out: list[dict[str, Any]] = []
            for r in rows:
                q = (r.get("query") or "").strip()
                if not q:
                    continue
                if q in seen_f:
                    removed += 1
                    continue
                seen_f.add(q)
                out.append(r)
            _LOG_PATH.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out),
                encoding="utf-8",
            )
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Such-Log-Dedupe (Datei) fehlgeschlagen: %s", exc)
    return removed


def clear_queries() -> int:
    """Löscht alle protokollierten Suchbegriffe. Gibt Anzahl (Datei) zurück."""
    removed = 0
    t = _sb_table()
    if t is not None:
        try:
            t.delete().neq("query", "").execute()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("search_log Löschen (Supabase) fehlgeschlagen: %s", exc)
            pass
    try:
        with _lock:
            if _LOG_PATH.exists():
                removed = len(_file_rows())
                _LOG_PATH.write_text("", encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Such-Log-Datei leeren fehlgeschlagen: %s", exc)
        pass
    return removed


def delete_query(query: str) -> bool:
    """Löscht alle Einträge eines Suchbegriffs."""
    query = (query or "").strip()
    if not query:
        return False
    t = _sb_table()
    if t is not None:
        try:
            t.delete().eq("query", query).execute()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Such-Log-Eintrag löschen (Supabase) fehlgeschlagen: %s", exc)
            pass
    try:
        with _lock:
            rows = [r for r in _file_rows() if (r.get("query") or "").strip() != query]
            _LOG_PATH.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                encoding="utf-8",
            )
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Such-Log-Eintrag löschen (Datei) fehlgeschlagen: %s", exc)
        pass
    return True


def rename_query(old: str, new: str) -> bool:
    """Benennt einen Suchbegriff um (alle Einträge)."""
    old = (old or "").strip()
    new = (new or "").strip()
    if not old or not new or old == new:
        return False
    t = _sb_table()
    if t is not None:
        try:
            t.update({"query": new}).eq("query", old).execute()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Such-Log-Eintrag umbenennen (Supabase) fehlgeschlagen: %s", exc)
            pass
    try:
        with _lock:
            rows = _file_rows()
            for r in rows:
                if (r.get("query") or "").strip() == old:
                    r["query"] = new
            _LOG_PATH.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                encoding="utf-8",
            )
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Such-Log-Eintrag umbenennen (Datei) fehlgeschlagen: %s", exc)
        pass
    return True