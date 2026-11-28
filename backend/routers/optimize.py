"""Warenkorb-Optimierungs-Endpunkt."""
from __future__ import annotations

from fastapi import APIRouter

from services.optimization_service import CartOptimizationService

router = APIRouter(prefix="/api/cart", tags=["optimize"])
_svc = CartOptimizationService()


@router.post("/optimize")
def optimize() -> dict:
    return _svc.optimize()