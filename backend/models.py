"""Pydantic-Models für BastelZentrale (API + intern)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


# ---------- Stammdaten / Gesamtliste ----------
class MasterItem(BaseModel):
    id: Optional[str] = None
    category: str = ""
    own_name: str = ""
    title: str
    article_number: str = ""
    supplier: str = ""
    price: Optional[float] = None
    pack_size: str = ""
    content_value: Optional[float] = None
    content_unit: Optional[str] = None
    target_qty: float = 0.0
    unit: str = "Stück"
    preferred_supplier: Optional[str] = None
    image_url: Optional[str] = None
    product_url: Optional[str] = None
    notes: Optional[str] = None


# ---------- Warenkorb ----------
class CartProduct(BaseModel):
    shop: str = ""
    title: str
    article_number: str = ""
    price: Optional[float] = None
    image_url: str = ""
    product_url: str = ""
    category: str = ""
    quantity_text: str = ""
    color: str = ""
    score: float = 0.0


class CartItem(BaseModel):
    cart_key: str
    product: CartProduct
    quantity: int = Field(default=1, gt=0)


class CartSnapshot(BaseModel):
    items: list[dict[str, Any]] = []
    count: int = 0
    total: float = 0.0
    currency: str = "EUR"


# ---------- Bestellhistorie ----------
class OrderItem(BaseModel):
    supplier: str = ""
    title: str = ""
    article_number: str = ""
    quantity: int = 1
    unit_price: Optional[float] = None
    line_total: Optional[float] = None
    pack_size: Optional[str] = None
    product_url: Optional[str] = None


class OrderCreate(BaseModel):
    items: list[OrderItem]
    pdf_path: Optional[str] = None


class Order(BaseModel):
    id: Optional[str] = None
    status: str = "finalized"
    total_net: float = 0.0
    total_gross: float = 0.0
    budget_ok: bool = True
    pdf_path: Optional[str] = None
    created_at: Optional[datetime] = None


# ---------- Inventur ----------
class InventorySessionCreate(BaseModel):
    area: str = ""
    notes: Optional[str] = None


class InventoryItemUpdate(BaseModel):
    actual_qty: float = 0.0


class InventoryItem(BaseModel):
    id: Optional[str] = None
    session_id: Optional[str] = None
    master_item_id: Optional[str] = None
    title: str = ""
    article_number: str = ""
    target_qty: float = 0.0
    actual_qty: float = 0.0
    shortage_qty: float = 0.0
    unit: str = "Stück"
    auto_add: bool = True


# ---------- Lieferantenkonditionen ----------
class SupplierTerms(BaseModel):
    id: Optional[str] = None
    name: str
    discount: float = 0.0
    shipping: Optional[float] = None
    free_from: Optional[float] = None
    minimum: Optional[float] = None
    basis: str = "warenwert_vor_rabatt"
    shipping_tiers: list[dict[str, Any]] = []
    discount_tiers: list[dict[str, Any]] = []
    note: Optional[str] = None


# ---------- Suche ----------
class SearchRequest(BaseModel):
    query: str


class SearchResponse(BaseModel):
    query: str
    products: list[dict[str, Any]]
    duration: float = 0.0
    shop_counts: dict[str, int] = {}
    cached: bool = False