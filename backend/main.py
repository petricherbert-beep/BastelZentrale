"""BastelZentrale – FastAPI Backend (geteilt für Web + Android)."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import config
from db import get_client
from routers import cart, search, suppliers, inventory, master, images, jobs, optimize, settings

app = FastAPI(title="BastelZentrale API", version="0.1.0")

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


@app.on_event("startup")
def _start_worker() -> None:
    import worker
    worker.ensure_worker()
    worker.ensure_search_worker()
    _start_keepalive()
    _start_scheduler()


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
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_loop, daemon=True).start()


def _start_scheduler() -> None:
    """Preis-Update alle 3 Tage nachts (02:00) – nur sinnvoll auf Always-on-Hosts."""
    import datetime
    import threading
    import time

    def _loop() -> None:
        while True:
            now = datetime.datetime.now()
            run = now.replace(hour=2, minute=0, second=0, microsecond=0)
            if run <= now:
                run += datetime.timedelta(days=1)
            time.sleep(max(1.0, (run - now).total_seconds()))
            try:
                import worker
                worker.enqueue({"kind": "price_check", "limit": 100000, "all": True})
            except Exception:  # noqa: BLE001
                pass
            time.sleep(3 * 24 * 3600)  # alle 3 Tage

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
def export_pdf() -> FileResponse:
    """Exportiert Warenkorb als ZIP (Gesamtbestellung + je Lieferant ein PDF).
    Neue Artikel werden in die Gesamtliste übernommen, Bestellung in Historie gespeichert."""
    import io
    import json
    import tempfile
    from services.pdf_service import export_zip
    from routers.cart import sync_to_master, _snapshot
    from db import table

    try:
        sync_to_master()
    except Exception:  # noqa: BLE001
        pass

    # Bestellung in Historie speichern
    try:
        snap = _snapshot()
        if snap.get("items"):
            t = table("orders")
            if t is not None:
                # Items als JSON im pdf_path ablegen (Snapshot)
                t.insert({
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "status": "finalized",
                    "total_gross": snap.get("total", 0.0),
                    "total_net": round(snap.get("total", 0.0) / 1.2, 2),
                    "budget_ok": True,
                    "pdf_path": json.dumps(snap, ensure_ascii=False),
                }).execute()
    except Exception:  # noqa: BLE001
        pass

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