"""Hintergrund-Jobs + Review-Liste (nicht gefundene Artikel)."""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel

import worker
from db import table

router = APIRouter(prefix="/api/jobs", tags=["jobs"])
SYS_USER = "00000000-0000-0000-0000-000000000001"


class SearchJob(BaseModel):
    query: str


class SearchMode(BaseModel):
    query: str
    mode: str  # active | background | suspended


@router.post("/search-mode")
def search_mode(body: SearchMode) -> dict:
    worker.set_search_mode(body.query, body.mode)
    return {"query": body.query, "mode": body.mode}


@router.post("/images")
def enqueue_images(limit: int = Query(50, ge=1, le=200)) -> dict:
    return worker.enqueue({"kind": "images", "limit": limit})


@router.post("/images-all")
def enqueue_images_all(max_batches: int = Query(30, ge=1, le=100)) -> dict:
    worker.reset_img_progress()
    return worker.enqueue({"kind": "images_all", "max_batches": max_batches, "batch": 50})


@router.post("/price-check")
def enqueue_price_check(limit: int = Query(100, ge=1, le=500),
                        all: bool = Query(False),
                        workers: int = Query(4, ge=1, le=16)) -> dict:
    worker.reset_pc_progress()
    return worker.enqueue({"kind": "price_check", "limit": limit, "all": all, "workers": workers})


@router.get("/status")
def job_status() -> dict:
    return worker.status()


@router.post("/search")
def enqueue_search(body: SearchJob) -> dict:
    return worker.enqueue_search(body.query)


@router.get("/search-result")
def search_result(query: str = Query(...)) -> dict:
    return worker.get_search_result(query)


@router.get("/review")
def review() -> dict:
    """Artikel mit not_found_count > 0 (Prüfliste vor Löschung)."""
    t = table("master_items")
    if t is None:
        return {"items": []}
    rows = (
        t.select("id,title,own_name,supplier,article_number,price,product_url,not_found_count,last_checked")
        .eq("user_id", SYS_USER)
        .gt("not_found_count", 0)
        .limit(500)
        .execute()
        .data
        or []
    )
    return {"items": rows}