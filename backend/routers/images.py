"""Bild-Download-Endpunkt."""
from __future__ import annotations

from fastapi import APIRouter, Query

from services.image_service import download_missing

router = APIRouter(prefix="/api/master-items", tags=["images"])


@router.post("/download-images")
def download_images(limit: int = Query(50, ge=1, le=200)) -> dict:
    return download_missing(limit)