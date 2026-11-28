"""Lieferantenkonditionen-Endpunkt."""
from __future__ import annotations

from fastapi import APIRouter

from db import select_all

router = APIRouter(prefix="/api/suppliers", tags=["suppliers"])


@router.get("/terms")
def get_terms() -> list[dict]:
    return select_all("supplier_terms")