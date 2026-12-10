"""Hintergrund-Worker – verarbeitet Queue (Bild-Download, Preis-Prüfung, Suche).

Thread-basiert, da FastAPI sync-Endpunkte nutzt. Jobs werden in eine
Queue gelegt und sequentiell abgearbeitet (kein Blocking der API).

Die Suche läuft in einem EIGENEN Thread mit Prioritäts-Queue:
  - eine neue Suche (prio 0) verdrängt die laufende (prio 1)
  - pro Suche ein Modus:
      active      -> 6 Shops parallel, volle Geschwindigkeit (Suche-Tab aktiv)
      background   -> 2 Shops + kurze Pause, gedrosselt (anderer Tab aktiv)
      suspended    -> pausiert, wird nach der verdrängenden Suche fortgesetzt
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import queue
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from services.image_service import download_missing
from services.price_check_service import PriceCheckService

logger = logging.getLogger(__name__)

# --- Allgemeine Queue (Bilder, Preis-Prüfung) ---
_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_worker: threading.Thread | None = None
_lock = threading.Lock()
_stats = {"processed": 0, "images": 0, "price_checks": 0, "deleted": 0, "running": False,
          "pc_current": 0, "pc_total": 0, "img_current": 0, "img_total": 0}

# --- Suche: eigener Thread + Prioritäts-Queue ---
_search_queue: queue.PriorityQueue = queue.PriorityQueue()
_search_seq = itertools.count()
_search_worker: threading.Thread | None = None
_search_results: dict[str, dict[str, Any]] = {}
_search_pending: set[str] = set()
_search_lock = threading.Lock()  # schützt _search_results/_search_pending/_search_mode/_suspended/_current_query
_search_mode: dict[str, str] = {}   # query -> active | background | suspended
_suspended: list[str] = []          # Stack verdrängter Suchen (Fortsetzung, letzte zuerst)
_current_query: str | None = None   # gerade laufende Suche (für Verdrängung)
_search_enqueued_at: dict[str, float] = {}  # query -> Zeitpunkt des Enqueue (für Stuck-Detektion)
_SEARCH_STUCK_SECONDS = 120  # Job gilt als hängend, wenn länger als 2 Min ohne Ergebnis pending
_SHOP_TIMEOUT_SECONDS = 120  # Hartes Timeout pro Shop – ein hängender Shop darf nicht die ganze Suche blockieren


def set_search_mode(query: str, mode: str) -> None:
    """Modus einer Suche setzen: active | background | suspended."""
    if mode not in ("active", "background", "suspended"):
        mode = "active"
    with _search_lock:
        _search_mode[query] = mode
        if mode == "suspended" and query not in _suspended:
            _suspended.append(query)


def _mode_workers(query: str) -> int:
    return 2 if _search_mode.get(query, "active") == "background" else 6


def _throttle(query: str) -> None:
    if _search_mode.get(query, "active") == "background":
        time.sleep(0.8)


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
_CACHE_FRESH_SECONDS = 300  # Cache jünger -> kein Hintergrund-Refresh
_cache_lock = threading.RLock()


def _sb_table():
    try:
        from db import table
        return table("search_cache")
    except Exception as exc:  # noqa: BLE001
        logger.exception("search_cache Tabelle nicht verfügbar: %s", exc)
        return None


def _file_load() -> dict[str, dict[str, Any]]:
    try:
        with _cache_lock:
            if not _CACHE_PATH.exists():
                return {}
            data = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Such-Cache-Datei lesen fehlgeschlagen: %s", exc)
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
    except Exception as exc:  # noqa: BLE001
        logger.exception("Such-Cache-Datei schreiben fehlgeschlagen: %s", exc)
        pass


def _save_cache(query: str, entry: dict[str, Any]) -> None:
    t = _sb_table()
    if t is not None:
        try:
            t.upsert({"query": query, "payload": entry,
                      "done": bool(entry.get("done"))}, on_conflict="query").execute()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Such-Cache Supabase upsert fehlgeschlagen: %s", exc)
            pass
    _file_save(query, entry)  # lokaler Fallback
    _prune_old_cache()


_prune_lock = threading.Lock()
_last_prune = 0.0


def _prune_search_images(max_age_days: int = 14) -> None:
    """Löscht alte, gecachte Such-Bilder aus dem Storage (begrenzt pro Lauf)."""
    try:
        import datetime
        from services.image_service import _get_storage, BUCKET
        client = _get_storage()
        if client is None:
            return
        b = client.storage.from_(BUCKET)
        cutoff = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=max_age_days)).isoformat()
        removed = 0
        for _ in range(10):  # max. 10 Seiten à 200
            objs = b.list("", {"search": "search-", "limit": 200})
            if not objs:
                break
            old = [o.get("name") for o in objs
                   if str(o.get("created_at") or o.get("updated_at") or "") < cutoff]
            if old:
                b.remove(old)
                removed += len(old)
            if len(objs) < 200:
                break
        if removed:
            logger.info("Such-Bilder aufgeräumt: %d", removed)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Such-Bilder-Pruning fehlgeschlagen: %s", exc)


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
    except Exception as exc:  # noqa: BLE001
        logger.exception("Such-Cache-Prunung fehlgeschlagen: %s", exc)
        pass
    _prune_search_images()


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
        except Exception as exc:  # noqa: BLE001
            logger.exception("Such-Cache-Lesung (Supabase) fehlgeschlagen: %s", exc)
            pass
    entry = _file_load().get(query)
    if entry and entry.get("done"):
        return entry
    return None


# ============================ Bild-/Preis-Worker ============================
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

                def _imgprog(cur, tot):
                    with _lock:
                        _stats["img_current"] = cur
                        _stats["img_total"] = tot

                with _lock:
                    _stats["img_current"] = 0
                    _stats["img_total"] = 0
                res = download_all(int(job.get("max_batches", 30)),
                                   int(job.get("batch", 50)), progress=_imgprog)
                with _lock:
                    _stats["images"] += res.get("downloaded", 0)
            elif kind == "price_check":
                svc = PriceCheckService()

                def _prog(cur, tot):
                    with _lock:
                        _stats["pc_current"] = cur
                        _stats["pc_total"] = tot

                with _lock:
                    _stats["pc_current"] = 0
                    _stats["pc_total"] = 0
                res = svc.run(limit=int(job.get("limit", 100)),
                              all_items=bool(job.get("all", False)), progress=_prog,
                              workers=int(job.get("workers", 4)))
                with _lock:
                    _stats["price_checks"] += res.get("checked", 0)
                    _stats["deleted"] += res.get("deleted", 0)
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


def _start_search_run(run_id: str, mode: str, terms: list[str]) -> None:
    try:
        from db import table
        t = table("search_runs")
        if t is None:
            return
        # Verwaiste "running"-Zeilen (z. B. nach Neustart) als abgebrochen markieren
        try:
            t.update({"error": "aborted"}).eq("error", "running").execute()
        except Exception:  # noqa: BLE001
            pass
        t.insert({
            "user_id": "00000000-0000-0000-0000-000000000001",
            "run_id": run_id, "mode": mode,
            "terms": [{"query": q, "products": 0, "shops": {}} for q in terms],
            "shops": {}, "total_products": 0, "duration_ms": 0, "error": "running",
        }).execute()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Such-Run-Start-Log fehlgeschlagen: %s", exc)


def _finish_search_run(run_id: str, terms: list[dict[str, Any]], shops: dict[str, int],
                       total: int, duration_ms: int, error: str | None) -> None:
    try:
        from db import table
        t = table("search_runs")
        if t is None:
            return
        t.update({"terms": terms, "shops": shops, "total_products": total,
                  "duration_ms": duration_ms, "error": error}).eq("run_id", run_id).execute()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Such-Run-Ende-Log fehlgeschlagen: %s", exc)


def _log_search_run(run_id: str, mode: str, terms: list[dict[str, Any]],
                    shops: dict[str, int], total: int, duration_ms: int,
                    error: str | None = None) -> None:
    try:
        from db import table
        t = table("search_runs")
        if t is None:
            return
        t.insert({
            "user_id": "00000000-0000-0000-0000-000000000001",
            "run_id": run_id, "mode": mode, "terms": terms, "shops": shops,
            "total_products": total, "duration_ms": duration_ms, "error": error,
        }).execute()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Such-Run-Log fehlgeschlagen: %s", exc)


_auto_lock = threading.Lock()
_auto_running = False


def run_automation_search(terms: list[str], mode: str = "automation") -> dict[str, Any]:
    """Führt Such-Update-Läufe aus; verhindert gleichzeitige Doppel-Läufe."""
    global _auto_running
    with _auto_lock:
        if _auto_running:
            return {"success": False, "error": "Läuft bereits.", "done": [], "failed": []}
        _auto_running = True
    try:
        return _run_automation_search_impl(terms, mode)
    finally:
        with _auto_lock:
            _auto_running = False


def _run_automation_search_impl(terms: list[str], mode: str = "automation") -> dict[str, Any]:
    """Führt mehrere Suchen nacheinander aus (alle Shops) und füllt den Cache.

    Läuft sequenziell, damit ein Begriff nach dem anderen durchsucht wird.
    """
    from services.search_service import SearchService
    terms = [t for t in (terms or []) if (t or "").strip()]
    if not terms:
        return {"success": True, "done": [], "failed": []}
    svc = SearchService()
    try:
        shop_names = svc.shop_names
    except Exception as exc:  # noqa: BLE001
        logger.exception("Shop-Namen laden fehlgeschlagen: %s", exc)
        shop_names = []
    run_id = str(uuid.uuid4())
    t0 = time.time()
    _start_search_run(run_id, mode, terms)
    done: list[str] = []
    failed: list[str] = []
    term_stats: list[dict[str, Any]] = []
    shops_agg: dict[str, int] = {}
    total_products = 0
    for term in terms:
        try:
            products = svc.search(term)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Automation-Suche fehlgeschlagen für Begriff %r: %s", term, exc)
            failed.append(term)
            continue
        shops: dict[str, int] = {}
        for p in products:
            s = str(p.get("shop") or "")
            if not s:
                continue
            shops[s] = shops.get(s, 0) + 1
            shops_agg[s] = shops_agg.get(s, 0) + 1
        term_stats.append({"query": term, "products": len(products), "shops": shops})
        total_products += len(products)
        entry = {
            "products": products, "done": True, "refreshing": False,
            "shops_done": list(shop_names), "shops_total": len(shop_names),
            "ts": time.time(),
        }
        with _search_lock:
            _search_results[term] = entry
        _save_cache(term, entry)
        threading.Thread(target=_cache_search_images, args=(term, products), daemon=True).start()
        done.append(term)
    _finish_search_run(run_id, term_stats, shops_agg, total_products,
                       int((time.time() - t0) * 1000), None if not failed else "; ".join(failed))
    return {"success": True, "done": done, "failed": failed}


# ================================ Such-Worker ================================
def _publish(query: str, products: list, shops_done: list, shop_total: int, is_refresh: bool) -> None:
    """Zwischenstand sichtbar machen (inkrementell)."""
    with _search_lock:
        if is_refresh:
            # Produkte (Cache) stehen lassen, nur Fortschritt aktualisieren
            prev = _search_results.get(query, {})
            _search_results[query] = {
                **prev, "done": True, "refreshing": True,
                "shops_done": list(shops_done), "shops_total": shop_total,
            }
        else:
            _search_results[query] = {
                "products": list(products), "done": False, "refreshing": True,
                "shops_done": list(shops_done), "shops_total": shop_total,
            }


_img_inflight: set[str] = set()
_img_lock = threading.Lock()


def _cache_search_images(query: str, products: list[dict[str, Any]], limit: int = 40) -> None:
    """Cacht externe Produktbilder dauerhaft (begrenzt), damit Treffer schnell laden."""
    try:
        from services.image_service import cache_image_url
    except Exception:  # noqa: BLE001
        return
    todo = [p for p in products
            if p.get("image_url") and "/storage/v1/object/public/" not in str(p["image_url"])]
    changed = False
    for p in todo[:limit]:
        url = str(p["image_url"])
        with _img_lock:
            if url in _img_inflight:
                continue
            _img_inflight.add(url)
        try:
            new = cache_image_url(url)
            if new and new != url:
                p["image_url"] = new
                changed = True
        except Exception:  # noqa: BLE001
            pass
        finally:
            with _img_lock:
                _img_inflight.discard(url)
    if changed:
        with _search_lock:
            entry = _search_results.get(query)
            snap = None
            if entry is not None:
                entry["products"] = list(products)
                entry["ts"] = time.time()
                snap = dict(entry)
        if snap is not None:
            _save_cache(query, snap)


def _search_shop_with_timeout(svc, query: str, name: str,
                              timeout: float = _SHOP_TIMEOUT_SECONDS):
    """Einzelne Shop-Suche mit hartem Timeout (für sequentielle Retry-Läufe).
    Läuft der Shop länger, wird TimeoutError geworfen; der hängende Thread
    läuft detached weiter, blockiert aber den Worker nicht mehr."""
    from concurrent.futures import ThreadPoolExecutor

    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(svc.search_shop, query, name)
    try:
        return fut.result(timeout=timeout)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _run_search(query: str, is_refresh: bool) -> bool:
    """Eine Suche ausführen – mit Resume (bereits fertige Shops überspringen).

    Rückgabe: True = verdrängt (Suche bleibt pending, Fortsetzung folgt),
              False = fertig (oder Fehler)."""
    global _current_query
    from services.search_service import SearchService
    svc = SearchService()
    shop_names = svc.shop_names
    shop_total = len(shop_names)

    with _search_lock:
        _current_query = query
        prev = _search_results.get(query, {})
    cached_products: list[dict[str, Any]] = list(prev.get("products", [])) if prev else []
    if is_refresh:
        # Refresh: alle Shops neu suchen. Alte Einträge werden NICHT pauschal
        # behalten – nur Shops, die fehlschlagen, behalten ihre alten Einträge
        # (dort ist "nicht auffindbar" nicht geprüft).
        all_products: list[dict[str, Any]] = []
        shops_done: list[str] = []
    else:
        all_products = list(cached_products)
        shops_done = list(prev.get("shops_done", []))
    done_set = set(shops_done)
    todo = [s for s in shop_names if s not in done_set]
    suspended = False

    errored: list[str] = []
    if todo:
        from concurrent.futures import ThreadPoolExecutor, wait

        workers = max(1, min(_mode_workers(query), len(todo)))
        ex = ThreadPoolExecutor(max_workers=workers)
        # Pro Future eine Deadline: Ein Shop, der länger als _SHOP_TIMEOUT_SECONDS
        # braucht, gilt als Fehler und blockiert die Suche nicht mehr für immer.
        # shutdown(wait=False) am Ende, damit auch der Executor-Exit nicht wartet.
        deadlines: dict = {}
        futs: dict = {}
        timed_out_shops: set[str] = set()
        try:
            start = time.monotonic()
            for name in todo:
                fut = ex.submit(svc.search_shop, query, name)
                futs[fut] = name
                deadlines[fut] = start + _SHOP_TIMEOUT_SECONDS
            pending = set(futs)
            while pending:
                # Verdrängt? -> abbrechen und Teilstand sichern (Fortsetzung später)
                if _search_mode.get(query, "active") == "suspended":
                    suspended = True
                    for f in futs:
                        f.cancel()
                    break
                now = time.monotonic()
                wait_timeout = max(0.0, min(deadlines[f] - now for f in pending))
                done_futs, pending = wait(pending, timeout=wait_timeout)
                if not done_futs:
                    # Nächste Deadline erreicht: abgelaufene Shops als Fehler werten
                    now = time.monotonic()
                    for f in list(pending):
                        if deadlines[f] <= now:
                            name = futs[f]
                            logger.warning("Shop %r Suche Timeout nach %ds (query=%r)",
                                           name, _SHOP_TIMEOUT_SECONDS, query)
                            errored.append(name)
                            timed_out_shops.add(name)
                            shops_done.append(name)
                            pending.discard(f)
                            _publish(query, all_products, shops_done, shop_total, is_refresh)
                    continue
                for fut in done_futs:
                    name = futs[fut]
                    try:
                        all_products.extend(fut.result())
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("Shop %r Suche fehlgeschlagen: %s", name, exc)
                        errored.append(name)
                    shops_done.append(name)
                    _publish(query, all_products, shops_done, shop_total, is_refresh)
                    _throttle(query)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        # Retry: fehlgeschlagene Shops einmalig erneut versuchen (sequentiell, gedrosselt, mit Timeout)
        if errored and not suspended and _search_mode.get(query, "active") != "suspended":
            for name in list(errored):
                if _search_mode.get(query, "active") == "suspended":
                    suspended = True
                    break
                if name in timed_out_shops:
                    # Shop hat schon das harte Timeout gerissen – kein sofortiger Retry nötig
                    continue
                try:
                    all_products.extend(_search_shop_with_timeout(svc, query, name))
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Shop %r Retry fehlgeschlagen: %s", name, exc)
                _publish(query, all_products, shops_done, shop_total, is_refresh)
                _throttle(query)

    # Refresh: alte Einträge fehlgeschlagener Shops behalten (nicht auffindbar
    # ist dort nicht geprüft) + Duplikate entfernen (letzter Treffer gewinnt).
    if is_refresh and not suspended and errored:
        errored_l = {str(e).strip().lower() for e in errored}
        have = {(str(p.get("shop") or "").strip().lower(),
                 str(p.get("article_number") or "").strip().lower()) for p in all_products}
        for p in cached_products:
            shop_l = str(p.get("shop") or "").strip().lower()
            if shop_l not in errored_l:
                continue
            k = (shop_l, str(p.get("article_number") or "").strip().lower())
            if k not in have:
                all_products.append(p)
                have.add(k)
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for p in all_products:
        k = (str(p.get("shop") or "").strip().lower(),
             str(p.get("article_number") or "").strip().lower() or str(p.get("title") or "").strip().lower())
        dedup[k] = p
    all_products = list(dedup.values())

    with _search_lock:
        _current_query = None
        if suspended:
            # Teilstand sichern; Suche bleibt pending. Requeue übernimmt die
            # verdrängende Suche beim Abschluss (verhindert Doppel-Ausführung).
            _search_results[query] = {
                "products": list(all_products), "done": False, "refreshing": True,
                "shops_done": list(shops_done), "shops_total": shop_total,
            }
            return True
        _search_results[query] = {
            "products": all_products, "done": True, "refreshing": False,
            "shops_done": shops_done, "shops_total": shop_total,
        }
        cached_entry = {**_search_results[query], "ts": time.time()}

    _save_cache(query, cached_entry)
    # Externe Produktbilder dauerhaft cachen (begrenzt), damit Treffer schnell laden
    threading.Thread(target=_cache_search_images, args=(query, all_products), daemon=True).start()
    # Verdrängte Suche fortsetzen (gedrosselt), zuletzt begonnene zuerst
    with _search_lock:
        while _suspended:
            nxt = _suspended.pop()
            if nxt != query and nxt in _search_pending:
                _search_mode[nxt] = "background"
                _search_queue.put((1, next(_search_seq), nxt, False))
                break
    return False


def _search_worker_loop() -> None:
    while True:
        item = _search_queue.get()
        if item is None:
            _search_queue.task_done()
            break
        try:
            _prio, _seq, query, is_refresh = item
            # Noch verdrängt (neue Suche hat Vorrang) -> kurz warten, hinten erneut einreihen
            if _search_mode.get(query, "active") == "suspended":
                time.sleep(0.5)
                _search_queue.put((1, next(_search_seq), query, is_refresh))
                continue
            try:
                suspended = _run_search(query, is_refresh)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Search worker failed for query %r: %s", query, exc)
                suspended = False
                with _search_lock:
                    _search_results[query] = {
                        "products": [], "done": True, "refreshing": False, "error": str(exc),
                    }
            finally:
                # Nur bei Abschluss verwerfen; verdrängte Suche bleibt pending (Fortsetzung)
                if not suspended:
                    with _search_lock:
                        _search_pending.discard(query)
        finally:
            _search_queue.task_done()


def ensure_search_worker() -> None:
    global _search_worker
    with _search_lock:
        if _search_worker is None or not _search_worker.is_alive():
            _search_worker = threading.Thread(target=_search_worker_loop, daemon=True)
            _search_worker.start()


def enqueue_search(query: str) -> dict[str, Any]:
    ensure_search_worker()
    now = time.time()
    with _search_lock:
        if query in _search_pending:
            # Hängender Job? Wenn länger als _SEARCH_STUCK_SECONDS pending ohne Ergebnis,
            # verwerfe den alten Zustand und enqueue neu (Auto-Repair nach Worker-Ausfall/Cold-Start).
            enqueued_at = _search_enqueued_at.get(query, now)
            if now - enqueued_at > _SEARCH_STUCK_SECONDS:
                _search_pending.discard(query)
                _search_results.pop(query, None)
                _search_enqueued_at.pop(query, None)
                # Fall-through -> neuer Job wird unten erstellt
            else:
                return {"success": True, "query": query, "pending": _search_queue.qsize(),
                        "already": True}
        # Laufende Suche verdrängen (neue Suche hat Vorrang)
        if _current_query and _current_query != query:
            _search_mode[_current_query] = "suspended"
            if _current_query not in _suspended:
                _suspended.append(_current_query)
        # Aus persistentem Cache bedienen (sofort sichtbar) + im Hintergrund aktualisieren
        cached = _cache_get(query)
        _search_mode[query] = "active"
        # Frischer Cache (<5 Min) -> kein Refresh nötig (spart Shop-Läufe)
        if cached is not None and cached.get("done") and time.time() - float(cached.get("ts") or 0) < _CACHE_FRESH_SECONDS:
            _search_results[query] = {**{k: v for k, v in cached.items() if k != "ts"}, "refreshing": False}
            return {"success": True, "query": query, "pending": _search_queue.qsize(),
                    "cached": True, "fresh": True}
        _search_pending.add(query)
        _search_enqueued_at[query] = now
        if cached is not None:
            _search_results[query] = {
                **{k: v for k, v in cached.items() if k != "ts"},
                "refreshing": True,
            }
            _search_queue.put((0, next(_search_seq), query, True))
            return {"success": True, "query": query, "pending": _search_queue.qsize(),
                    "cached": True, "refreshing": True}
        _search_results.pop(query, None)
        _search_queue.put((0, next(_search_seq), query, False))
        return {"success": True, "query": query, "pending": _search_queue.qsize()}


def get_search_result(query: str) -> dict[str, Any]:
    with _search_lock:
        if query in _search_results:
            return _search_results[query]
        if query in _search_pending:
            return {"done": False, "products": []}
    return {"done": False, "products": [], "not_started": True}


def reset_pc_progress() -> None:
    with _lock:
        _stats["pc_current"] = 0
        _stats["pc_total"] = 0


def reset_img_progress() -> None:
    with _lock:
        _stats["img_current"] = 0
        _stats["img_total"] = 0


def status() -> dict[str, Any]:
    with _lock:
        stats = dict(_stats)
    return {**stats, "pending": _queue.qsize() + _search_queue.qsize()}