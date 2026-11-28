#!/usr/bin/env python3
"""Importiert Bestellung.xlsm (Blatt 'Artikel') in master_items.

Aufruf:  python backend/import_master.py [pfad_zur_xlsm]
Standard: ../Bestellung.xlsm
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from openpyxl import load_workbook  # noqa: E402
from db import table  # noqa: E402
import config  # noqa: E402

SYS_USER = "00000000-0000-0000-0000-000000000001"
BATCH = 200


def parse_price(v):
    if v is None or v == "":
        return None
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        s = str(v).replace("€", "").replace(",", ".").strip()
        try:
            return round(float(s), 2)
        except ValueError:
            return None


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else config.PROJECT_DIR / "Bestellung.xlsm"
    if not path.exists():
        print(f"[FEHLER] {path} nicht gefunden.")
        return 1

    print(f"[IMPORT] Lese {path.name} ...")
    wb = load_workbook(path, read_only=True, data_only=True, keep_vba=False)
    if "Artikel" not in wb.sheetnames:
        print("[FEHLER] Blatt 'Artikel' fehlt.")
        return 1
    ws = wb["Artikel"]
    rows = list(ws.iter_rows(min_row=2, max_col=15, values_only=True))
    wb.close()

    t = table("master_items")
    if t is None:
        print("[FEHLER] Supabase nicht konfiguriert.")
        return 1

    # Bestehende Gesamtliste leeren (nur System-User)
    t.delete().eq("user_id", SYS_USER).neq("id", "00000000-0000-0000-0000-000000000000").execute()

    batch = []
    imported = 0
    seen: set[tuple[str, str]] = set()
    for r in rows:
        if not r or len(r) < 5:
            continue
        kategorie = str(r[0] or "").strip()
        own_name = str(r[1] or "").strip()
        shop_name = str(r[2] or "").strip()
        art_nr = str(r[3] or "").strip().lstrip("'")
        supplier = str(r[4] or "").strip()
        price = parse_price(r[5])
        pack = str(r[14] or "").strip() if len(r) > 14 else ""
        url = str(r[12] or "").strip() if len(r) > 12 else ""
        if not art_nr and not shop_name:
            continue
        # Duplikate (Artikelnummer + Lieferant) im Import überspringen
        if art_nr:
            key = (art_nr.lower(), supplier.lower())
            if key in seen:
                continue
            seen.add(key)
        batch.append({
            "user_id": SYS_USER,
            "category": kategorie,
            "own_name": own_name,
            "title": shop_name or own_name,
            "article_number": art_nr,
            "supplier": supplier,
            "price": price,
            "pack_size": pack,
            "product_url": url or None,
            "target_qty": 0,
            "unit": "Stück",
        })
        if len(batch) >= BATCH:
            t.insert(batch).execute()
            imported += len(batch)
            batch.clear()
    if batch:
        t.insert(batch).execute()
        imported += len(batch)

    print(f"[OK] {imported} Artikel in master_items importiert.")
    return 0


if __name__ == "__main__":
    sys.exit(main())