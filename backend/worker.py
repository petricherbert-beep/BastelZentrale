"""Hintergrund-Worker – verarbeitet Queue (Bild-Download, Preis-Prüfung).

Thread-basiert, da FastAPI sync-Endpunkte nutzt. Jobs werden in eine
Queue gelegt und sequentiell abgearbeitet (kein Blocking der API).
"""
from __future__ import annotations

import json
import os
import queue
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from services.image_service import download_missing
from services.price_check_service import PriceCheckService

_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_worker: threading.Thread | None = None
_lock = threading.Lock()
_stats = {"processed": 0, "images": 0, "price_checks": 0, "deleted": 0, "running": False}
_search_results: dict[str, dict[str, Any]] = {}
_search_pending: set[str] = set()
_search_lock = threading.Lock()  # schützt _search_results/_search_pending
_search_pause = threading.Event()  # gesetzt = pausiert Shop-Scraping zwischen den Shops


def set_search_paused(paused: bool) -> None:
    if paused:
        _search_pause.set()
    else:
        _search_pause.clear()


def _wait_if_paused() -> None:
    while _search_pause.is_set():
        time.sleep(0.2)

# Persistenter Such-Cache (auf Platte, überlebt Server-Neustart)
def _pick_cache_path() -> Path:
    env = os.environ.get("SEARCH_CACHE_PATH")
    if env:
        return Path(env)
    p = Path(__file__).parent / ".search_cache.json"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8"):
            pass
        return p
    except Exception:  # noqa: BLE001 – z. B. read-only FS (Render) -> /tmp
        return Path(tempfile.gettempdir()) / "bastelzentrale_search_cache.json"


_CACHE_PATH = _pick_cache_path()
_CACHE_MAX = 200  # Obergrenze (älteste werden verdrängt); Einträge selbst dauerhaft
_cache_lock = threading.RLock()


def _sb_table():
    try:
        from db import table
        return table("search_cache")
    except Exception:  # noqa: BLE001
        return None


def _file_load() -> dict[str, dict[str, Any]]:
    try:
        with _cache_lock:
            if not _CACHE_PATH.exists():
                return {}
            data = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _file_save(query: str, entry: dict[str, Any]) -> None:
    try:
        with _cache_lock:
            data = _file_load()
            data[query] = entry
            if len(data) > _CACHE_MAX:
                keep = sorted(data.items(), key=lambda kv: kv[1].get("ts", 0))[-_CACHE_MAX:]
                data = dict(keep)
            _CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _save_cache(query: str, entry: dict[str, Any]) -> None:
    t = _sb_table()
    if t is not None:
        try:
            t.upsert({"query": query, "payload": entry,
                      "done": bool(entry.get("done"))}, on_conflict="query").execute()
        except Exception:  # noqa: BLE001
            pass
    _file_save(query, entry)  # lokaler Fallback
    _prune_old_cache()


_prune_lock = threading.Lock()
_last_prune = 0.0


def _prune_old_cache(max_age_days: int = 30) -> None:
    """Löscht Cache-Einträge älter als max_age_days (höchstens 1×/Stunde)."""
    global _last_prune
    now = time.time()
    with _prune_lock:
        if now - _last_prune < 3600:
            return
        _last_prune = now
    t = _sb_table()
    if t is None:
        return
    try:
        import datetime
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=max_age_days)
        t.delete().lt("ts", cutoff.isoformat()).execute()
    except Exception:  # noqa: BLE001
        pass


def _cache_get(query: str) -> dict[str, Any] | None:
    t = _sb_table()
    if t is not None:
        try:
            rows = t.select("payload,done").eq("query", query).limit(1).execute().data or []
            if rows and rows[0].get("done"):
                p = rows[0].get("payload") or {}
                if isinstance(p, str):
                    p = json.loads(p)
                if isinstance(p, dict) and p.get("done"):
                    return p
        except Exception:  # noqa: BLE001
            pass
    entry = _file_load().get(query)
    if entry and entry.get("done"):
        return entry
    return None


def _worker_loop() -> None:
    while True:
        job = _queue.get()
        if job is None:
            _queue.task_done()
            break
        try:
            kind = job.get("kind")
            if kind == "images":
                res = download_missing(int(job.get("limit", 50)))
                with _lock:
                    _stats["images"] += res.get("downloaded", 0)
            elif kind == "images_all":
                from services.image_service import download_all
                res = download_all(int(job.get("max_batches", 30)), int(job.get("batch", 50)))
                with _lock:
                    _stats["images"] += res.get("downloaded", 0)
            elif kind == "price_check":
                svc = PriceCheckService()
                res = svc.run(limit=int(job.get("limit", 100)))
                with _lock:
                    _stats["price_checks"] += res.get("checked", 0)
                    _stats["deleted"] += res.get("deleted", 0)
            elif kind == "search":
                query = job.get("query", "")
                is_refresh = bool(job.get("refresh", False))
                try:
                    from services.search_service import SearchService
                    svc = SearchService()
                    all_products: list[dict[str, Any]] = []
                    shops_done: list[str] = []
                    shop_names = svc.shop_names
                    shop_total = len(shop_names)
                    from concurrent.futures import ThreadPoolExecutor, as_completed
                    with ThreadPoolExecutor(max_workers=min(6, shop_total or 1)) as ex:
                        futs = {ex.submit(svc.search_shop, query, name): name for name in shop_names}
                        for fut in as_completed(futs):
                            name = futs[fut]
                            _wait_if_paused()  # pausieren, wenn Gesamtliste o.ä. aktiv ist
                            try:
                                all_products.extend(fut.result())
                            except Exception:  # noqa: BLE001
                                pass
                            shops_done.append(name)
                            # Bei normaler Suche pro-Shop-Zwischenstand (inkrementell).
                            # Bei Refresh (Cache sichtbar) NICHT schreiben -> kein Flattern.
                            if not is_refresh:
                                with _search_lock:
                                    _search_results[query] = {
                                        "products": list(all_products),
                                        "done": False,
                                        "refreshing": True,
                                        "shops_done": list(shops_done),
                                        "shops_total": shop_total,
                                    }
                            else:
                                # Nur Fortschritt aktualisieren, Produkte (Cache) stehen lassen
                                with _search_lock:
                                    prev = _search_results.get(query, {})
                                    _search_results[query] = {
                                        **prev,
                                        "done": True,
                                        "refreshing": True,
                                        "shops_done": list(shops_done),
                                        "shops_total": shop_total,
                                    }
                    # Fertig: Preise frisch, nicht mehr gefundene Artikel sind raus
                    with _search_lock:
                        _search_results[query] = {
                            "products": all_products,
                            "done": True,
                            "refreshing": False,
                            "shops_done": shops_done,
                            "shops_total": shop_total,
                        }
                        cached_entry = {**_search_results[query], "ts": time.time()}
                    _save_cache(query, cached_entry)
                except Exception as exc:  # noqa: BLE001
                    with _search_lock:
                        _search_results[query] = {
                            "products": [], "done": True, "refreshing": False, "error": str(exc),
                        }
                finally:
                    with _search_lock:
                        _search_pending.discard(query)
            with _lock:
                _stats["processed"] += 1
        except Exception:  # noqa: BLE001
            pass
        finally:
            _queue.task_done()
            time.sleep(0.5)


def ensure_worker() -> None:
    global _worker
    with _lock:
        if _worker is None or not _worker.is_alive():
            _stats["running"] = True
            _worker = threading.Thread(target=_worker_loop, daemon=True)
            _worker.start()


def enqueue(job: dict[str, Any]) -> dict[str, Any]:
    ensure_worker()
    _queue.put(job)
    return {"success": True, "queued": job, "pending": _queue.qsize()}


def status() -> dict[str, Any]:
    with _lock:
        stats = dict(_stats)
    return {**stats, "pending": _queue.qsize()}


def enqueue_search(query: str) -> dict[str, Any]:
    ensure_worker()
    with _search_lock:
        if query in _search_pending:
            return {"success": True, "query": query, "pending": _queue.qsize(), "already": True}
        # Aus persistentem Cache bedienen (sofort sichtbar) + im Hintergrund aktualisieren
        cached = _cache_get(query)
        if cached is not None:
            _search_results[query] = {
                **{k: v for k, v in cached.items() if k != "ts"},
                "refreshing": True,
            }
            _search_pending.add(query)
            _queue.put({"kind": "search", "query": query, "refresh": True})
            return {"success": True, "query": query, "pending": _queue.qsize(),
                    "cached": True, "refreshing": True}
        _search_pending.add(query)
        _search_results.pop(query, None)
        _queue.put({"kind": "search", "query": query})
        return {"success": True, "query": query, "pending": _queue.qsize()}


def get_search_result(query: str) -> dict[str, Any]:
    with _search_lock:
        if query in _search_results:
            return _search_results[query]
        if query in _search_pending:
            return {"done": False, "products": []}
    return {"done": False, "products": [], "not_started": True}