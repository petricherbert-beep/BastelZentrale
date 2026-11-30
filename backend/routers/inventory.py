"""Inventur-Endpunkte."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.inventory_service import InventoryService

router = APIRouter(prefix="/api/inventory", tags=["inventory"])
_svc = InventoryService()


class StartSession(BaseModel):
    area: str


class UpdateActual(BaseModel):
    actual_qty: float | None = None
    target_qty: float | None = None


@router.get("/areas")
def list_areas() -> dict:
    return {"areas": _svc.list_areas()}


@router.get("/areas/status")
def areas_status() -> dict:
    return {"status": _svc.area_status()}


@router.post("/sessions/{session_id}/reopen")
def reopen(session_id: str) -> dict:
    return _svc.reopen(session_id)


@router.post("/sessions")
def start(body: StartSession) -> dict:
    res = _svc.start_session(body.area)
    if not res.get("success"):
        raise HTTPException(400, res.get("error", "Fehler"))
    return res


@router.get("/sessions/{session_id}/items")
def get_items(session_id: str) -> dict:
    return {"items": _svc.get_items(session_id)}


@router.patch("/items/{item_id}")
def update_actual(item_id: str, body: UpdateActual) -> dict:
    return _svc.update_actual(item_id, body.actual_qty, body.target_qty)


@router.post("/sessions/{session_id}/shortages")
def shortages(session_id: str) -> dict:
    return {"items": _svc.compute_shortages(session_id)}


@router.post("/sessions/{session_id}/to-cart")
def to_cart(session_id: str) -> dict:
    return _svc.to_cart(session_id)