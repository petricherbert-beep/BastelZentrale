"""Inventur-Service – Soll/Ist → Fehlmenge → (frühe) Optimierung → Warenkorb.

Ablauf:
  1. start_session(area): Liest Lagerbestand-Blatt der Bereichs-Datei,
     legt Session + Items an (target=Soll, actual=Lagerbestand).
  2. update_actual(item_id, qty): Ist-Menge korrigieren.
  3. compute_shortages(session_id): shortage = max(0, target - actual).
  4. to_cart(session_id): Fehlmengen → master_items-Varianten →
     günstigster (Winkler-Bevorzugung) → cart_items.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

import config
from db import table

SYS_USER = "00000000-0000-0000-0000-000000000001"


def _winkler_toleranz() -> float:
    path = config.LIEFERANTEN_JSON
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return float(data.get("winkler_bevorzugung", {}).get("toleranz_prozent", 10)) / 100.0
        except Exception:
            pass
    return 0.10

# Bereich-Definitionen: Name → Konfiguration
AREAS: dict[str, dict[str, Any]] = {
    "Acrylfarben": {"file": "Acrylfarben.xlsm", "category": "Acrylfarbe",
                    "actual_col": 1, "target_cols": (4, 3), "unit": "Stück"},
    "Holzbausätze": {"file": "Holzbausätze_aktuell_repariert_final_1.xlsm", "category": "Holz",
                     "actual_col": 1, "target_cols": (4, 3), "unit": "Stück"},
    "Tonglasuren": {"file": "Tonglasuren.xlsm", "category": "Glasur",
                    "actual_col": 2, "target_cols": (3, 4), "unit": "ml",
                    "bestellungen": True},
    "Keilrahmen": {"file": "Keilrahmen.xlsm", "category": "Keilrahmen",
                   "actual_col": 1, "target_cols": (4,), "unit": "Stück"},
}




def _norm(s: str) -> str:
    s = (s or "").lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _read_lagerbestand(path: Path, actual_col: int = 1, target_cols: tuple[int, ...] = (4, 3)) -> list[dict[str, Any]]:
    """Liest 'Lagerbestand'-Blatt: Bezeichnung (A), Ist (actual_col), Soll (target_cols)."""
    wb = load_workbook(path, read_only=True, data_only=True, keep_vba=False)
    if "Lagerbestand" not in wb.sheetnames:
        wb.close()
        return []
    ws = wb["Lagerbestand"]
    rows = list(ws.iter_rows(min_row=2, max_col=8, values_only=True))
    wb.close()
    items = []
    for r in rows:
        if not r or not r[0]:
            continue
        name = str(r[0]).strip()
        try:
            actual = float(r[actual_col]) if len(r) > actual_col and r[actual_col] is not None else 0.0
        except (TypeError, ValueError):
            actual = 0.0
        # Soll in der ersten gefundenen target_cols-Spalte
        target = 0.0
        for idx in target_cols:
            if len(r) > idx and r[idx] is not None:
                try:
                    target = float(r[idx])
                    break
                except (TypeError, ValueError):
                    continue
        items.append({"name": name, "actual": actual, "target": target})
    return items


class InventoryService:
    def list_areas(self) -> list[str]:
        return list(AREAS.keys())

    def _build_image_index(self, category: str) -> dict[str, str]:
        """own_name (normiert) → image_url aus master_items. Auch Prefix-Match (ohne Code)."""
        t = table("master_items")
        if t is None:
            return {}
        cat = _norm(category)
        from db import fetch_all

        def _build(o, ps):
            q = t.select("own_name,image_url,category").eq("user_id", SYS_USER).not_.is_("image_url", "null")
            if cat:
                q = q.ilike("category", f"%{category}%")
            return q.range(o, o + ps - 1).execute().data

        rows = fetch_all(_build)
        idx: dict[str, str] = {}
        for r in rows:
            if r.get("image_url"):
                norm = _norm(r.get("own_name", ""))
                idx[norm] = r["image_url"]
                # Prefix (erstes Wort) als Fallback, z.B. "Achatgrau" für "Achatgrau 9302"
                first = norm.split()[0] if norm else ""
                if first and first not in idx:
                    idx[first] = r["image_url"]
        return idx

    def start_session(self, area: str) -> dict[str, Any]:
        cfg = AREAS.get(area)
        if not cfg:
            return {"success": False, "error": f"Bereich '{area}' unbekannt."}
        path = config.PROJECT_DIR / cfg["file"]
        if not path.exists():
            return {"success": False, "error": f"Datei {cfg['file']} nicht gefunden."}

        lager = _read_lagerbestand(path, cfg.get("actual_col", 1), cfg.get("target_cols", (4, 3)))
        if not lager:
            return {"success": False, "error": "Lagerbestand leer/nicht lesbar."}

        # Bild-Index aus master_items (own_name+category → image_url)
        img_idx = self._build_image_index(cfg.get("category", ""))

        t = table("inventory_sessions")
        if t is None:
            return {"success": False, "error": "Supabase nicht konfiguriert."}

        # Bereits offene Session für diesen Bereich wiederverwenden (keine Duplikate)
        existing = (t.select("*").eq("user_id", SYS_USER).eq("area", area)
                    .eq("status", "open").order("started_at", desc=True).limit(1).execute().data or [])
        if existing:
            sess = existing[0]
            cnt = len(table("inventory_items").select("id").eq("session_id", sess["id"]).execute().data or [])
            return {"success": True, "session": sess, "count": cnt, "reused": True}

        res = t.insert({"user_id": SYS_USER, "area": area, "status": "open"}).execute()
        session = res.data[0] if res.data else None
        if not session:
            return {"success": False, "error": "Session konnte nicht angelegt werden."}
        sid = session["id"]

        ti = table("inventory_items")
        rows = []
        unit = cfg.get("unit", "Stück")
        for it in lager:
            norm = _norm(it["name"])
            first = norm.split()[0] if norm else ""
            img = img_idx.get(norm) or (img_idx.get(first) if first else None)
            rows.append({
                "session_id": sid,
                "title": it["name"],
                "article_number": "",
                "target_qty": it["target"],
                "actual_qty": it["actual"],
                "shortage_qty": max(0.0, it["target"] - it["actual"]),
                "unit": unit,
                "auto_add": True,
                "image_url": img,
            })
        if rows:
            ti.insert(rows).execute()
        return {"success": True, "session": session, "count": len(rows)}

    def get_items(self, session_id: str) -> list[dict[str, Any]]:
        t = table("inventory_items")
        if t is None:
            return []
        return t.select("*").eq("session_id", session_id).execute().data or []

    def area_status(self) -> dict[str, dict[str, str]]:
        """Liefert je Bereich Status + Session-ID der neuesten Session."""
        t = table("inventory_sessions")
        if t is None:
            return {}
        rows = (t.select("area,status,id").eq("user_id", SYS_USER)
                .order("started_at", desc=True).limit(1000).execute().data or [])
        latest: dict[str, dict[str, str]] = {}
        for r in rows:
            a = r.get("area")
            if a and a not in latest:
                latest[a] = {"status": r.get("status", ""), "session_id": r.get("id")}
        return latest

    def reopen(self, session_id: str) -> dict[str, Any]:
        """Setzt eine abgeschlossene Session wieder auf 'open'."""
        t = table("inventory_sessions")
        if t is None:
            return {"success": False}
        t.update({"status": "open"}).eq("id", session_id).execute()
        return {"success": True}

    def update_actual(self, item_id: str, actual_qty: float | None = None, target_qty: float | None = None) -> dict[str, Any]:
        t = table("inventory_items")
        if t is None:
            return {"success": False}
        cur = t.select("*").eq("id", item_id).execute().data or []
        if not cur:
            return {"success": False}
        target = float(cur[0].get("target_qty", 0)) if target_qty is None else float(target_qty)
        actual = float(cur[0].get("actual_qty", 0)) if actual_qty is None else float(actual_qty)
        shortage = max(0.0, target - actual)
        patch: dict[str, Any] = {"shortage_qty": shortage}
        if actual_qty is not None:
            patch["actual_qty"] = actual
        if target_qty is not None:
            patch["target_qty"] = target
        t.update(patch).eq("id", item_id).execute()
        return {"success": True, "shortage_qty": shortage}

    def compute_shortages(self, session_id: str) -> list[dict[str, Any]]:
        items = self.get_items(session_id)
        out = []
        for r in items:
            s = max(0.0, float(r.get("target_qty") or 0) - float(r.get("actual_qty") or 0))
            r["shortage_qty"] = s
            out.append(r)
        return out

    def _find_variants(self, own_name: str, category: str) -> list[dict[str, Any]]:
        """Findet alle master_items-Varianten zu own_name + category."""
        t = table("master_items")
        if t is None:
            return []
        from db import fetch_all
        rows = fetch_all(lambda o, ps: t.select("*").eq("user_id", SYS_USER).range(o, o + ps - 1).execute().data)
        target = _norm(own_name)
        cat = _norm(category)
        variants = []
        for r in rows:
            if cat and cat not in _norm(r.get("category", "")):
                continue
            if _norm(r.get("own_name", "")) == target or target in _norm(r.get("title", "")):
                if r.get("price") is not None and float(r["price"]) > 0:
                    variants.append(r)
        return variants

    def _pick_cheapest(self, variants: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Günstigster, mit Winkler-Bevorzugung (10 % Toleranz)."""
        if not variants:
            return None
        winkler = [v for v in variants if "winkler" in _norm(v.get("supplier", ""))]
        cheapest = min(variants, key=lambda v: float(v["price"]))
        if winkler:
            w = min(winkler, key=lambda v: float(v["price"]))
            if float(w["price"]) <= float(cheapest["price"]) * (1 + _winkler_toleranz()):
                return w
        return cheapest

    @staticmethod
    def _parse_ml(pack_size: str) -> float:
        """'800 ml' → 800.0, '200ml' → 200.0, '1,5 l' → 1500.0"""
        if not pack_size:
            return 0.0
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(ml|l)\b", str(pack_size), re.IGNORECASE)
        if not m:
            return 0.0
        val = float(m.group(1).replace(",", "."))
        return val * 1000 if m.group(2).lower() == "l" else val

    def _optimize_gebinde(self, variants: list[dict[str, Any]], target_ml: float) -> list[tuple[dict, int]]:
        """DP (Knapsack): günstigste Gebinde-Kombination, die target_ml deckt.
        Analog zum VBA-Makro BestellungOptimieren."""
        items: list[tuple[dict, int, float]] = []
        for v in variants:
            ml = self._parse_ml(v.get("pack_size", ""))
            price = float(v.get("price", 0))
            if ml > 0 and price >= 0:
                items.append((v, int(ml), price))
        if not items:
            return []
        target = int(math.ceil(target_ml))
        max_gebinde = max(ml for _, ml, _ in items)
        max_vol = target + max_gebinde - 1
        INF = float("inf")
        dp = [INF] * (max_vol + 1)
        prev_vol = [-1] * (max_vol + 1)
        prev_idx = [-1] * (max_vol + 1)
        dp[0] = 0.0
        for v_idx, (_, ml, price) in enumerate(items):
            for vol in range(max_vol + 1):
                if dp[vol] < INF and vol + ml <= max_vol:
                    nc = dp[vol] + price
                    if nc < dp[vol + ml] - 1e-6:
                        dp[vol + ml] = nc
                        prev_vol[vol + ml] = vol
                        prev_idx[vol + ml] = v_idx
        best_cost = INF
        best_vol = -1
        for vol in range(target, max_vol + 1):
            if dp[vol] < best_cost - 1e-6:
                best_cost = dp[vol]
                best_vol = vol
            elif abs(dp[vol] - best_cost) < 1e-6 and (best_vol == -1 or vol < best_vol):
                best_vol = vol
        if best_vol == -1 or best_cost >= INF:
            return []
        counts = [0] * len(items)
        cur = best_vol
        while cur > 0:
            idx = prev_idx[cur]
            if idx < 0:
                break
            counts[idx] += 1
            cur = prev_vol[cur]
        return [(items[i][0], counts[i]) for i in range(len(items)) if counts[i] > 0]

    def to_cart(self, session_id: str) -> dict[str, Any]:
        """Fehlmengen → optimierte Bestellung → Warenkorb."""
        items = self.compute_shortages(session_id)
        st = table("inventory_sessions")
        sess = (st.select("*").eq("id", session_id).execute().data or [{}])[0] if st else {}
        area = sess.get("area", "")
        cfg = AREAS.get(area, {})
        category = cfg.get("category", "")
        unit = cfg.get("unit", "Stück")
        use_dp = unit == "ml"

        added, skipped, total = 0, 0, 0.0
        for it in items:
            shortage = float(it.get("shortage_qty") or 0)
            if shortage <= 0 or not it.get("auto_add", True):
                skipped += 1
                continue
            variants = self._find_variants(it["title"], category)
            if use_dp:
                combos = self._optimize_gebinde(variants, shortage)
                if not combos:
                    skipped += 1
                    continue
                for pick, count in combos:
                    product = {
                        "shop": pick.get("supplier") or "",
                        "title": pick.get("title") or it["title"],
                        "article_number": pick.get("article_number") or "",
                        "price": float(pick["price"]),
                        "image_url": pick.get("image_url") or "",
                        "product_url": pick.get("product_url") or "",
                        "category": category,
                        "quantity_text": pick.get("pack_size") or "",
                        "color": it["title"],
                    }
                    self._add_to_cart(product, count)
                    added += 1
                    total += float(pick["price"]) * count
            else:
                pick = self._pick_cheapest(variants)
                if not pick:
                    skipped += 1
                    continue
                qty = max(1, math.ceil(shortage))
                product = {
                    "shop": pick.get("supplier") or "",
                    "title": pick.get("title") or it["title"],
                    "article_number": pick.get("article_number") or "",
                    "price": float(pick["price"]),
                    "image_url": pick.get("image_url") or "",
                    "product_url": pick.get("product_url") or "",
                    "category": category,
                    "quantity_text": pick.get("pack_size") or "",
                    "color": it["title"],
                }
                self._add_to_cart(product, qty)
                added += 1
                total += float(pick["price"]) * qty
        if st:
            st.update({"status": "completed"}).eq("id", session_id).execute()
        return {"success": True, "added": added, "skipped": skipped, "total": round(total, 2)}

    def _add_to_cart(self, product: dict[str, Any], qty: int) -> None:
        import hashlib
        raw = "|".join((product.get("shop", ""), product.get("product_url", ""),
                        product.get("article_number", ""), product.get("title", ""))).lower().encode()
        key = hashlib.sha1(raw).hexdigest()[:16]
        t = table("cart_items")
        if t is None:
            return
        existing = t.select("*").eq("user_id", SYS_USER).eq("cart_key", key).execute().data or []
        if existing:
            t.update({"quantity": min(999, int(existing[0].get("quantity", 1)) + qty)}) \
                .eq("cart_key", key).eq("user_id", SYS_USER).execute()
        else:
            t.insert({"user_id": SYS_USER, "cart_key": key, "product": product, "quantity": qty}).execute()