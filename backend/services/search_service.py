"""Such-Service – kapselt die Multi-Shop-Suche.

Quelle der Logik: /home/oliver/Schreibtisch/Suchmaschine/main.py
  - search_all_shops(query)  -> list[Product]
  - deduplicate_products(products)
  - rank_products(products, query)

Integration: Die bestehenden Module werden importiert und als Service
zusammengefasst, damit API + Android denselben Code nutzen.

Der Pfad zur Suchmaschine ist über die Umgebungsvariable SUCHMASCHINE_PATH
konfigurierbar (Fallback: der bisherige Entwicklerpfad). Das Modul wird
einmal pro Prozess geladen und gecacht (kein exec_module pro Instanz).
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "Suchmaschine"

_module_lock = threading.Lock()
_module: Any = None  # das geladene Suchmaschine-Modul

# Shop-Namen Normalisierung: Irseer (DB) == IKV (Online-Scraper)
_SHOP_NAME_MAP = {
    "irseer": "IKV",
    "ikv": "IKV",
}


def _suchmaschine_path() -> Path:
    return Path(os.environ.get("SUCHMASCHINE_PATH", _DEFAULT_PATH))


def _load_module() -> Any:
    global _module
    if _module is not None:
        return _module
    with _module_lock:
        if _module is not None:
            return _module
        suchmaschine = _suchmaschine_path()
        main_py = suchmaschine / "main.py"
        if not main_py.exists():
            raise RuntimeError(
                f"Suchmaschine nicht gefunden: {main_py} "
                f"(Pfad über SUCHMASCHINE_PATH setzen)."
            )
        if str(suchmaschine) not in sys.path:
            sys.path.insert(0, str(suchmaschine))
        # Suchmaschine als eigenes Modul laden (nicht main.py überschreiben)
        spec = importlib.util.spec_from_file_location("suchmaschine_main", main_py)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Suchmaschine konnte nicht geladen werden: {main_py}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _module = mod
        return _module


def _normalize_shop_name(shop: str) -> str:
    """Normalisiert Shop-Namen (z. B. Irseer -> IKV)."""
    return _SHOP_NAME_MAP.get((shop or "").strip().lower(), shop)


class SearchService:
    def search(self, query: str) -> list[dict[str, Any]]:
        mod = _load_module()
        products = mod.search_all_shops(query)
        products = mod.deduplicate_products(products)
        products = mod.rank_products(products, query)
        return [d for p in products if (d := _product_to_dict(p)) and _has_price(d)]

    def search_shop(self, query: str, shop_name: str) -> list[dict[str, Any]]:
        """Sucht nur in einem einzelnen Shop (Groß-/Kleinschreibung egal)."""
        mod = _load_module()
        wanted = str(shop_name or "").strip().lower()
        for name, func in mod.SHOP_SEARCHES:
            if str(name).strip().lower() == wanted:
                products = func(query)
                return [d for p in products if (d := _product_to_dict(p)) and _has_price(d)]
        return []

    @property
    def shop_names(self) -> list[str]:
        mod = _load_module()
        return [name for name, _ in mod.SHOP_SEARCHES]


def _has_price(d: dict[str, Any]) -> bool:
    p = d.get("price")
    if p is None:
        return False
    try:
        return float(p) > 0
    except (TypeError, ValueError):
        return False


def _product_to_dict(p: Any) -> dict[str, Any]:
    return {
        "shop": _normalize_shop_name(getattr(p, "shop", "")),
        "title": getattr(p, "title", ""),
        "article_number": getattr(p, "article_number", "") or "",
        "price": getattr(p, "price", None),
        "image_url": getattr(p, "image_url", "") or "",
        "product_url": getattr(p, "url", "") or "",
        "score": round(float(getattr(p, "score", 0.0) or 0.0), 1),
        "quantity_text": ", ".join(getattr(p, "quantities", []) or []),
    }