"""BastelZentrale – FastAPI Backend (geteilt für Web + Android)."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import config
from db import get_client
from routers import cart, search, suppliers, inventory, master, images, jobs, optimize, settings, logs, auth
from services.verification_log_handler import install_verification_handler

app = FastAPI(title="BastelZentrale API", version="0.1.0")

logger = logging.getLogger(__name__)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(search.router)
app.include_router(cart.router)
app.include_router(suppliers.router)
app.include_router(inventory.router)
app.include_router(master.router)
app.include_router(images.router)
app.include_router(jobs.router)
app.include_router(optimize.router)
app.include_router(settings.router)
app.include_router(logs.router)
app.include_router(auth.router)


@app.middleware("http")
async def _auth_middleware(request, call_next):
    """Schützt alle /api-Endpunkte, sobald ein App-Passwort gesetzt ist."""
    path = request.url.path
    if path.startswith("/api/auth") or path == "/health" or not path.startswith("/api/"):
        return await call_next(request)
    from routers.auth import is_protected, is_authed
    if is_protected() and not is_authed(request):
        return JSONResponse({"error": "Nicht angemeldet."}, status_code=401)
    return await call_next(request)


def _cleanup_stale_runs() -> None:
    """Markiert beim Start verwaiste 'running'-Suchläufe als abgebrochen."""
    try:
        from db import table
        t = table("search_runs")
        if t is not None:
            t.update({"error": "aborted"}).eq("error", "running").execute()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Stale-Run-Bereinigung fehlgeschlagen: %s", exc)


@app.on_event("startup")
def _start_worker() -> None:
    import worker
    worker.ensure_worker()
    worker.ensure_search_worker()
    _cleanup_stale_runs()
    _start_keepalive()
    _start_scheduler()
    install_verification_handler()


def _start_keepalive() -> None:
    """Hält den Render-Free-Tier wach: alle 8 Min ein Self-Ping auf /health."""
    import os
    import threading
    import time
    import urllib.request

    url = (os.environ.get("RENDER_EXTERNAL_URL") or "https://bastelzentrale.onrender.com").rstrip("/") + "/health"

    def _loop() -> None:
        while True:
            time.sleep(8 * 60)
            try:
                urllib.request.urlopen(url, timeout=10).read()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Keepalive-Ping fehlgeschlagen: %s", exc)

    threading.Thread(target=_loop, daemon=True).start()


def _start_scheduler() -> None:
    """Konfigurierbarer Zeitplaner (Wochentage + Uhrzeit) für Updates und Suche.

    Konfiguration in lieferanten.json:
      schedule:          {enabled, weekdays:[0-6], time:"HH:MM", tasks:[...]}
      search_automation: {enabled, weekdays:[0-6], time:"HH:MM", terms:[...]}
    """
    import datetime
    import threading
    import time

    def _read_cfg() -> dict:
        try:
            from routers.settings import load_schedule
            return load_schedule()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Scheduler-Konfig laden fehlgeschlagen: %s", exc)
            return {}

    def _log_schedule(kind: str, scheduled_time, detail, status: str, error=None):
        """Loggt einen Zeitplan-Auslöser; überspringt Duplikate derselben Minute."""
        try:
            import uuid
            import datetime as _dt
            from db import table
            t = table("schedule_runs")
            if t is None:
                return None
            cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(minutes=10)).isoformat()
            try:
                dup = (t.select("id").eq("kind", kind)
                       .eq("scheduled_time", scheduled_time)
                       .gte("created_at", cutoff).limit(1).execute().data or [])
                if dup:
                    return None
            except Exception:  # noqa: BLE001
                pass
            rid = str(uuid.uuid4())
            t.insert({
                "user_id": "00000000-0000-0000-0000-000000000001",
                "run_id": rid, "kind": kind,
                "scheduled_time": scheduled_time, "detail": detail,
                "status": status, "error": error,
            }).execute()
            return rid
        except Exception as exc:  # noqa: BLE001
            logger.debug("Zeitplan-Log fehlgeschlagen: %s", exc)
            return None

    def _finish_schedule(run_id, status: str = "done", error=None) -> None:
        if not run_id:
            return
        try:
            from db import table
            t = table("schedule_runs")
            if t is not None:
                t.update({"status": status, "error": error}).eq("run_id", run_id).execute()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Zeitplan-Log-Abschluss fehlgeschlagen: %s", exc)

    def _run_update(tasks: list[str]) -> None:
        import worker
        if "price_images" in tasks or "price" in tasks:
            worker.enqueue({"kind": "price_check", "limit": 100000, "all": True})
        if "price_images" in tasks or "images" in tasks:
            worker.enqueue({"kind": "images_all", "max_batches": 30, "batch": 50})

    def _loop() -> None:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Europe/Berlin")  # Zeiten in der App sind Ortszeit
        last_update: datetime.date | None = None
        last_search: datetime.date | None = None
        last_minute: str | None = None
        last_cfg_ts = 0.0
        while True:
            now = datetime.datetime.now(tz)
            hhmm = now.strftime("%H:%M")
            # Konfig nur bei Minutenwechsel lesen (oder alle 5 Min) -> spart Supabase-Reads
            if hhmm != last_minute or time.time() - last_cfg_ts > 300:
                last_minute = hhmm
                last_cfg_ts = time.time()
                cfg = _read_cfg()
                wd = now.weekday()  # 0=Mo … 6=So

                sch = cfg.get("schedule") or {}
                if (sch.get("enabled") and sch.get("time") == hhmm
                        and last_update != now.date()):
                    # Pro Wochentag (0=Mo … 6=So) individuell: ["price","images"]
                    tasks = (sch.get("days") or {}).get(str(wd)) or []
                    if tasks:
                        _rid = _log_schedule("update", sch.get("time"), {"tasks": tasks}, "started")
                        if _rid:
                            _run_update(tasks)
                            _finish_schedule(_rid, "done")
                        last_update = now.date()

                sa = cfg.get("search_automation") or {}
                if (sa.get("enabled") and sa.get("time") == hhmm
                        and wd in (sa.get("weekdays") or []) and last_search != now.date()):
                    # Begriffe aus dem Suchprotokoll (bereinigt, keine Duplikate)
                    terms: list[str] = []
                    try:
                        from services.search_log import list_queries
                        terms = [q.get("query") for q in list_queries(2000) if q.get("query")]
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("Suchlog-Abfrage für Automation fehlgeschlagen: %s", exc)
                        terms = []
                    if terms:
                        import worker
                        _rid = _log_schedule("search", sa.get("time"), {"terms": len(terms)}, "started")
                        if _rid:
                            threading.Thread(
                                target=worker.run_automation_search, args=(terms,), daemon=True
                            ).start()
                            _finish_schedule(_rid, "done")
                    last_search = now.date()

            time.sleep(20)

    threading.Thread(target=_loop, daemon=True).start()

STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.get("/health")
def health() -> dict:
    client = get_client()
    return {
        "status": "ok",
        "supabase": bool(client),
        "budget_netto": config.BUDGET_NETTO,
        "mwst": config.MWST_SATZ,
    }


@app.get("/")
def index() -> FileResponse:
    response = FileResponse(STATIC_DIR / "index.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.head("/")
def index_head() -> JSONResponse:
    # Render-Healthcheck nutzt HEAD / -> 200 statt 405
    return JSONResponse({}, status_code=200)


@app.get("/api/cart/export/pdf")
def export_pdf(confirm_budget: bool = False) -> FileResponse:
    """Exportiert Warenkorb als ZIP (Gesamtbestellung + je Lieferant ein PDF).
    Neue Artikel werden in die Gesamtliste übernommen, Bestellung in Historie gespeichert.
    Bei Budget-Überschreitung ist confirm_budget=true erforderlich."""
    import io
    import json
    import tempfile
    from services.pdf_service import export_zip
    from routers.cart import sync_to_master, _snapshot
    from db import table

    # Budget-Prüfung: Warnung bei Überschreitung, Export nur mit confirm_budget=true
    budget_exceeded = False
    try:
        from routers.settings import _load_config
        _snap_pre = _snapshot()
        _budget = float((_load_config() or {}).get("budget_netto", 1999.0) or 1999.0)
        if _snap_pre.get("items"):
            winkler_goods = sum(
                (it.get("price") or 0) * it.get("quantity", 1)
                for it in _snap_pre.get("items", [])
                if "winkler" in str(it.get("shop") or "").lower()
            )
            total_brutto = float(_snap_pre.get("total", 0.0) or 0.0)
            net = round((total_brutto - 0.06 * winkler_goods) / 1.2, 2)
            if net > _budget:
                budget_exceeded = True
                if not confirm_budget:
                    return JSONResponse(
                        {
                            "error": f"Budget überschritten ({net:.2f} € Netto > {_budget:.2f} €). Export nur mit Bestätigung möglich.",
                            "budget_exceeded": True,
                            "net": net,
                            "budget": _budget,
                        },
                        status_code=400,
                    )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Budget-Prüfung fehlgeschlagen: %s", exc)

    # Preise aktualisieren; Export sperren, wenn ein Preis fehlt
    try:
        from routers.cart import refresh_prices
        _rp = refresh_prices()
        if _rp.get("missing"):
            return JSONResponse(
                {
                    "error": "Preis konnte nicht ermittelt werden – Export gesperrt.",
                    "missing": _rp["missing"],
                },
                status_code=400,
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Preis-Refresh vor Export fehlgeschlagen: %s", exc)

    try:
        sync_to_master()
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_to_master fehlgeschlagen: %s", exc)

    # Bestellung in Historie speichern
    try:
        snap = _snapshot()
        if snap.get("items"):
            t = table("orders")
            if t is not None:
                budget_ok = not budget_exceeded
                # Items als JSON im pdf_path ablegen (Snapshot)
                t.insert({
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "status": "finalized",
                    "total_gross": snap.get("total", 0.0),
                    "total_net": round(snap.get("total", 0.0) / 1.2, 2),
                    "budget_ok": budget_ok,
                    "pdf_path": json.dumps(snap, ensure_ascii=False),
                }).execute()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Bestellung-Historie speichern fehlgeschlagen: %s", exc)

    try:
        data = export_zip()
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"PDF-Fehler: {exc}"}, status_code=500)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp.write(data)
    tmp.close()
    return FileResponse(
        tmp.name,
        media_type="application/zip",
        filename="Bestellung.zip",
    )


# Statische Dateien (CSS/JS) unter /static
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")