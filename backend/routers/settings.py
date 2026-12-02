"""Einstellungen-Endpunkte (Lieferanten, Konfiguration, Master-Import)."""
from __future__ import annotations

import io
import json
import logging
import sys
import hashlib
import secrets
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

import config
from db import table, upsert

_logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])
SYS_USER = "00000000-0000-0000-0000-000000000001"


class SupplierUpdate(BaseModel):
    name: str
    shipping: float | None = None
    free_from: float | None = None
    discount: float | None = None
    discount_tiers: list[dict[str, Any]] | None = None
    shipping_tiers: list[dict[str, Any]] | None = None


class ConfigUpdate(BaseModel):
    mwst_satz: float | None = None
    budget_netto: float | None = None
    winkler_toleranz_prozent: float | None = None


def _map_supplier(name: str, raw: dict) -> dict:
    return {
        "name": name,
        "discount": float(raw.get("rabatt", 0) or 0),
        "shipping": raw.get("versandkosten"),
        "free_from": raw.get("versandfrei_ab"),
        "minimum": raw.get("mindestbestellwert"),
        "basis": raw.get("freigrenze_basis", "warenwert_vor_rabatt"),
        "shipping_tiers": raw.get("porto_stufen", []),
        "discount_tiers": raw.get("rabatt_stufen", []),
        "note": raw.get("hinweis"),
    }


def _load_config() -> dict[str, Any]:
    path = config.LIEFERANTEN_JSON
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_config(data: dict[str, Any]) -> None:
    path = config.LIEFERANTEN_JSON
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _get_app_setting(key: str, default: Any) -> Any:
    """Liest einen persistenten App-Setting-Wert aus Supabase (app_settings)."""
    t = table("app_settings")
    if t is None:
        return default
    try:
        rows = t.select("value").eq("key", key).limit(1).execute().data or []
        if rows:
            v = rows[0].get("value")
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("App-Setting %r JSON-Parse fehlgeschlagen: %s", key, exc)
                    pass
            return v if v is not None else default
    except Exception:  # noqa: BLE001
        _logger.exception("_get_app_setting(%r) fehlgeschlagen", key)
    return default


def _set_app_setting(key: str, value: Any) -> bool:
    t = table("app_settings")
    if t is None:
        return False
    try:
        t.upsert({"key": key, "value": value}, on_conflict="key").execute()
        return True
    except Exception as exc:  # noqa: BLE001
        _logger.exception("_set_app_setting(%r) fehlgeschlagen: %s", key, exc)
        return False


def _pin_record() -> dict[str, Any] | None:
    v = _get_app_setting("settings_pin", None)
    return v if isinstance(v, dict) and v.get("hash") else None


def _hash_pin(pin: str, salt: str) -> str:
    return hashlib.sha256((salt + pin).encode("utf-8")).hexdigest()


def _pin_ok(pin: str, rec: dict[str, Any]) -> bool:
    try:
        return secrets.compare_digest(_hash_pin(pin or "", str(rec.get("salt") or "")), str(rec.get("hash")))
    except Exception as exc:  # noqa: BLE001
        _logger.exception("PIN-Vergleich fehlgeschlagen: %s", exc)
        return False


class PinBody(BaseModel):
    pin: str = ""
    current: str | None = None


@router.get("/pin/status")
def pin_status() -> dict[str, Any]:
    return {"set": _pin_record() is not None}


@router.post("/pin/verify")
def pin_verify(body: PinBody) -> dict[str, Any]:
    rec = _pin_record()
    if rec is None:
        return {"ok": True, "set": False}
    return {"ok": _pin_ok(body.pin, rec), "set": True}


@router.post("/pin")
def pin_set(body: PinBody) -> dict[str, Any]:
    """Setzt/ändert den PIN. Bei bestehendem PIN muss `current` stimmen."""
    pin = (body.pin or "").strip()
    if len(pin) < 4:
        return {"success": False, "error": "PIN muss mindestens 4 Zeichen haben."}
    rec = _pin_record()
    if rec is not None and not _pin_ok(body.current or "", rec):
        return {"success": False, "error": "Aktueller PIN falsch."}
    salt = secrets.token_hex(8)
    ok = _set_app_setting("settings_pin", {"salt": salt, "hash": _hash_pin(pin, salt)})
    return {"success": ok}


@router.delete("/pin")
def pin_delete(body: PinBody) -> dict[str, Any]:
    """Entfernt den PIN (nur mit korrektem aktuellem PIN)."""
    rec = _pin_record()
    if rec is not None and not _pin_ok(body.current or "", rec):
        return {"success": False, "error": "Aktueller PIN falsch."}
    t = table("app_settings")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    try:
        t.delete().eq("key", "settings_pin").execute()
        return {"success": True}
    except Exception as exc:  # noqa: BLE001
        _logger.exception("PIN löschen fehlgeschlagen: %s", exc)
        return {"success": False, "error": str(exc)}


def load_schedule() -> dict[str, Any]:
    """Liest den Zeitplan (Update + Such-Automatik) aus Supabase."""
    return {
        "schedule": _get_app_setting("schedule", {}) or {},
        "search_automation": _get_app_setting("search_automation", {}) or {},
    }


def _update_json_supplier(name: str, key: str, value: Any) -> None:
    """Persistiert ein Feld (z.B. rabatt_stufen) in lieferanten.json."""
    try:
        data = _load_config()
        suppliers = data.get("lieferanten", {})
        target = None
        for k in suppliers:
            if k == name or k.lower() == name.lower():
                target = k
                break
        if target is None:
            return
        suppliers[target][key] = value
        _save_config(data)
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Lieferanten-Update (%s, %s) fehlgeschlagen: %s", name, key, exc)
        pass


@router.get("/suppliers")
def list_suppliers() -> dict[str, Any]:
    t = table("supplier_terms")
    if t is None:
        return {"suppliers": []}
    rows = t.select("*").execute().data or []
    return {"suppliers": rows}


@router.post("/sync-suppliers")
def sync_suppliers() -> dict[str, Any]:
    """Synchronisiert lieferanten.json → supplier_terms Tabelle."""
    path = config.LIEFERANTEN_JSON
    if not path.exists():
        return {"success": False, "error": f"{path.name} nicht gefunden."}
    data = json.loads(path.read_text(encoding="utf-8"))
    suppliers = data.get("lieferanten", {})
    rows = [_map_supplier(name, raw) for name, raw in suppliers.items()]
    result = upsert("supplier_terms", rows, on_conflict="name")
    if result.get("success"):
        return {"success": True, "count": result.get("count", len(rows)),
                "suppliers": [r["name"] for r in rows]}
    return {"success": False, "error": result.get("error")}


@router.patch("/suppliers")
def update_supplier(body: SupplierUpdate) -> dict[str, Any]:
    """Aktualisiert einen Lieferanten (Versand, Freigrenze, Rabatt)."""
    t = table("supplier_terms")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    patch: dict[str, Any] = {}
    if body.shipping is not None:
        patch["shipping"] = body.shipping
    if body.free_from is not None:
        patch["free_from"] = body.free_from
    if body.discount is not None:
        patch["discount"] = body.discount
    if body.discount_tiers is not None:
        patch["discount_tiers"] = body.discount_tiers
        _update_json_supplier(body.name, "rabatt_stufen", body.discount_tiers)
    if body.shipping_tiers is not None:
        patch["shipping_tiers"] = body.shipping_tiers
        _update_json_supplier(body.name, "porto_stufen", body.shipping_tiers)
    if not patch:
        return {"success": False, "error": "Keine Änderungen."}
    t.update(patch).eq("name", body.name).execute()
    return {"success": True}


@router.get("/config")
def get_config() -> dict[str, Any]:
    """Liest Konfiguration (MwSt, Budget, Winkler-Toleranz)."""
    data = _load_config()
    winkler = data.get("winkler_bevorzugung", {})
    return {
        "mwst_satz": data.get("mwst_satz", 0.2),
        "budget_netto": data.get("budget_netto", 1999),
        "winkler_toleranz_prozent": winkler.get("toleranz_prozent", 10),
    }


@router.patch("/config")
def update_config(body: ConfigUpdate) -> dict[str, Any]:
    """Aktualisiert Konfiguration in lieferanten.json."""
    data = _load_config()
    if body.mwst_satz is not None:
        data["mwst_satz"] = body.mwst_satz
    if body.budget_netto is not None:
        data["budget_netto"] = body.budget_netto
    if body.winkler_toleranz_prozent is not None:
        winkler = data.get("winkler_bevorzugung", {})
        winkler["toleranz_prozent"] = body.winkler_toleranz_prozent
        winkler["aktiv"] = True
        winkler["hinweis"] = f"Winkler bevorzugt, wenn Preis höchstens {body.winkler_toleranz_prozent:g} % über dem günstigsten liegt (pro Artikel)."
        data["winkler_bevorzugung"] = winkler
    _save_config(data)
    return {"success": True}


class ScheduleUpdate(BaseModel):
    schedule: dict[str, Any] | None = None
    search_automation: dict[str, Any] | None = None


@router.get("/schedule")
def get_schedule() -> dict[str, Any]:
    """Liest Zeitplan (Update + Such-Automatik) aus Supabase."""
    cur = load_schedule()
    return {
        "schedule": cur.get("schedule") or {
            "enabled": False, "time": "02:00",
            "days": {str(i): ["price", "images"] for i in range(7)},
        },
        "search_automation": cur.get("search_automation") or {
            "enabled": False, "weekdays": [0, 1, 2, 3, 4, 5, 6], "time": "03:00",
        },
    }


@router.patch("/schedule")
def update_schedule(body: ScheduleUpdate) -> dict[str, Any]:
    """Speichert Zeitplan persistent in Supabase (app_settings)."""
    if body.schedule is not None:
        _set_app_setting("schedule", body.schedule)
    if body.search_automation is not None:
        _set_app_setting("search_automation", body.search_automation)
    return {"success": True}


@router.post("/import-master")
def import_master() -> dict[str, Any]:
    """Importiert Bestellung.xlsm → master_items (Gesamtliste aktualisieren)."""
    path = config.PROJECT_DIR / "Bestellung.xlsm"
    if not path.exists():
        return {"success": False, "error": f"{path.name} nicht gefunden."}
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from import_master import main as _import
    old_argv = sys.argv
    sys.argv = ["import_master.py", str(path)]
    try:
        rc = _import()
    finally:
        sys.argv = old_argv
    if rc == 0:
        t = table("master_items")
        count = 0
        if t is not None:
            r = t.select("id", count="exact").eq("user_id", "00000000-0000-0000-0000-000000000001").limit(1).execute()
            count = r.count if hasattr(r, "count") else 0
        return {"success": True, "count": count}
    return {"success": False, "error": "Import fehlgeschlagen."}


@router.get("/orders")
def list_orders() -> dict[str, Any]:
    """Listet Bestellhistorie."""
    return {"orders": _load_orders(50)}


def _load_orders(limit: int = 50) -> list[dict[str, Any]]:
    t = table("orders")
    if t is None:
        return []
    rows = t.select("*").eq("user_id", SYS_USER).order("created_at", desc=True).limit(limit).execute().data or []
    out = []
    for r in rows:
        items = []
        try:
            snap = json.loads(r.get("pdf_path") or "{}")
            items = snap.get("items", [])
        except Exception:
            pass
        suppliers = sorted({it.get("shop", "") for it in items if it.get("shop")})
        out.append({
            "id": r.get("id"),
            "date": r.get("created_at"),
            "total": r.get("total_gross", 0),
            "net": r.get("total_net", 0),
            "status": r.get("status", ""),
            "item_count": len(items),
            "suppliers": suppliers,
            "items": [{"title": it.get("title", ""), "shop": it.get("shop", ""),
                       "article_number": it.get("article_number", ""),
                       "quantity": it.get("quantity", 1),
                       "price": it.get("price", 0),
                       "line_total": it.get("line_total", 0),
                       "quantity_text": it.get("quantity_text", ""),
                       "image_url": it.get("image_url", ""),
                       "color": it.get("color", "")} for it in items],
        })
    return out


@router.delete("/orders/{order_id}")
def delete_order(order_id: str) -> dict[str, Any]:
    """Löscht eine Bestellung aus der Historie."""
    t = table("orders")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    t.delete().eq("id", order_id).eq("user_id", SYS_USER).execute()
    return {"success": True}


_XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_EUR_FMT = '#,##0.00 " €"'
_ORDER_HEADER = ["Datum", "Bestellung", "Lieferant", "Artikelnummer",
                 "Bezeichnung", "Menge", "Preis/Stück", "Gesamt"]


def _xlsx_response(wb, filename: str):
    from fastapi import Response
    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type=_XLSX_MEDIA,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _order_rows(o: dict[str, Any]):
    for it in o.get("items", []):
        yield [o.get("date"), o.get("id"), it.get("shop", ""), it.get("article_number", ""),
               it.get("title", ""), it.get("quantity", 1), it.get("price", 0), it.get("line_total", 0)]


@router.get("/orders/export.xlsx")
def export_all_orders_xlsx():
    """Alle Bestellungen als XLSX (Rohtabelle + Statistik-Blatt)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    orders = _load_orders(limit=100000)
    wb = Workbook()
    ws = wb.active
    ws.title = "Bestellungen"
    ws.append(_ORDER_HEADER)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")
    for o in orders:
        for row in _order_rows(o):
            ws.append(row)
    for col in ("G", "H"):
        for cell in ws[col][1:]:
            cell.number_format = _EUR_FMT

    # Statistik: je Artikel (Lieferant + Artikelnummer + Bezeichnung)
    agg: dict[tuple, dict[str, Any]] = {}
    for o in orders:
        for it in o.get("items", []):
            key = (it.get("shop", ""), it.get("article_number", ""), it.get("title", ""))
            e = agg.get(key)
            if e is None:
                e = {"qty": 0.0, "spend": 0.0, "orders": set()}
                agg[key] = e
            e["qty"] += float(it.get("quantity", 1) or 0)
            e["spend"] += float(it.get("line_total", 0) or 0)
            e["orders"].add(o.get("id"))

    ws2 = wb.create_sheet("Statistik")
    ws2.append(["Lieferant", "Artikelnummer", "Bezeichnung",
                "Gesamtmenge", "Gesamtausgaben", "Bestellungen"])
    for c in ws2[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")
    for (shop, art, title), e in sorted(agg.items(), key=lambda kv: -kv[1]["spend"]):
        ws2.append([shop, art, title, round(e["qty"], 3), round(e["spend"], 2), len(e["orders"])])
    for cell in ws2["E"][1:]:
        cell.number_format = _EUR_FMT
    ws2.column_dimensions["C"].width = 50

    return _xlsx_response(wb, "Bestellungen.xlsx")


@router.get("/orders/{order_id}.xlsx")
def export_order_xlsx(order_id: str):
    """Eine einzelne Bestellung als XLSX."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    order = next((o for o in _load_orders(limit=100000) if str(o.get("id")) == str(order_id)), None)
    if order is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Bestellung nicht gefunden.")

    wb = Workbook()
    ws = wb.active
    ws.title = "Bestellung"
    ws.append(_ORDER_HEADER)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")
    for row in _order_rows(order):
        ws.append(row)
    for col in ("G", "H"):
        for cell in ws[col][1:]:
            cell.number_format = _EUR_FMT
    ws.column_dimensions["E"].width = 50
    return _xlsx_response(wb, f"Bestellung_{order_id}.xlsx")


@router.post("/dedup-master")
def dedup_master() -> dict[str, Any]:
    """Entfernt echte Duplikate (gleiche Artikelnummer + Lieferant), behält je eins."""
    t = table("master_items")
    if t is None:
        return {"success": False, "error": "Supabase nicht konfiguriert."}
    # Paginiert laden (Supabase max-rows ~1000 pro Query)
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = t.select("id,article_number,supplier").eq("user_id", SYS_USER) \
            .order("id").range(offset, offset + 999).execute().data or []
        rows.extend(page)
        if len(page) < 1000:
            break
        offset += 1000
    seen: set[tuple[str, str]] = set()
    dup_ids: list[str] = []
    for r in rows:
        art = str(r.get("article_number") or "").strip().lower()
        if not art:
            continue
        key = (art, str(r.get("supplier") or "").strip().lower())
        if key in seen:
            dup_ids.append(r["id"])
        else:
            seen.add(key)
    for did in dup_ids:
        t.delete().eq("id", did).eq("user_id", SYS_USER).execute()
    return {"success": True, "removed": len(dup_ids)}


@router.post("/cache-clear")
def cache_clear() -> dict[str, Any]:
    """Leert den persistenten Such-Cache (Tabelle search_cache + Datei-Fallback)."""
    removed = 0
    t = table("search_cache")
    if t is not None:
        try:
            res = t.delete().neq("query", "").execute()
            removed = len(res.data or [])
        except Exception as exc:  # noqa: BLE001
            _logger.exception("search_cache Löschen fehlgeschlagen: %s", exc)
            pass
    try:
        import worker
        worker._CACHE_PATH.write_text("{}", encoding="utf-8")
        with worker._search_lock:
            worker._search_results.clear()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("Lokaler Such-Cache leeren fehlgeschlagen: %s", exc)
        pass
    return {"success": True, "removed": removed}