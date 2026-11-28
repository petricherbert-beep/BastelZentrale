#!/usr/bin/env python3
"""Importiert backend/lieferanten.json in die Tabelle supplier_terms.

Aufruf:  python backend/import_suppliers.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db import upsert  # noqa: E402
import config  # noqa: E402


def map_supplier(name: str, raw: dict) -> dict:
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


def main() -> int:
    path = config.LIEFERANTEN_JSON
    if not path.exists():
        print(f"[FEHLER] {path} nicht gefunden.")
        return 1

    data = json.loads(path.read_text(encoding="utf-8"))
    suppliers = data.get("lieferanten", {})

    rows = []
    for name, raw in suppliers.items():
        rows.append(map_supplier(name, raw))

    print(f"[IMPORT] {len(rows)} Lieferanten aus {path.name}")
    for r in rows:
        print(f"  - {r['name']}: Versand={r['shipping']} frei_ab={r['free_from']} "
              f"Stufen={len(r['shipping_tiers'])} Rabatt={r['discount']}")

    result = upsert("supplier_terms", rows, on_conflict="name")
    if result.get("success"):
        print(f"[OK] {result['count']} Lieferanten in supplier_terms geschrieben.")
        return 0
    print(f"[FEHLER] {result.get('error')}")
    return 1


if __name__ == "__main__":
    sys.exit(main())