"""Warenkorb-Lieferantenoptimierung (Variante B, praktisch).

Nimmt den aktuellen Warenkorb und optimiert die Lieferantenwahl:
  - Für jeden Artikel alle Varianten (master_items) als Kandidaten
  - Ziel: günstigster Gesamtwarenkorb inkl. Versand/Rabatt, wenigste Lieferanten
  - Winkler-Bevorzugung (global 5 €, aus lieferanten.json)
  - Budget-Prüfung (Netto ≤ 1.999 €)
  - Packungslogik bleibt erhalten (Menge = Anzahl Packungen)

Ergebnis: aktualisierter Warenkorb + Vorher/Nachher-Vergleich.
"""
from __future__ import annotations

import json
import math
from typing import Any

import config
from db import table, cart_key

SYS_USER = "00000000-0000-0000-0000-000000000001"


def _load_config() -> dict[str, Any]:
    path = config.LIEFERANTEN_JSON
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _norm(s: str) -> str:
    import re
    s = (s or "").lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _pack_key(s: str) -> str:
    """Normiert Mengenangaben: '750 ml' / '750ml' / '750,0 ml' -> '750ml'."""
    import re
    s = (s or "").lower().replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([a-z]*)", s)
    if not m:
        return _norm(s)
    num = float(m.group(1))
    num = int(num) if num.is_integer() else num
    return f"{num}{m.group(2)}"


def _pack_ml(s: str) -> float:
    """Menge in Millilitern: '200 ml'->200, '800 ml'->800, '1 l'->1000, '0,75 l'->750.
    Gibt 0 zurück, wenn keine Volumeneinheit erkannt wird (diskrete Mengen)."""
    import re
    s = (s or "").lower().replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ml|l|liter|kg|g)\b", s)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2)
    if unit in ("l", "liter"):
        return val * 1000.0
    if unit == "kg":
        return val * 1000.0
    if unit == "g":
        return val
    return val


def _is_discrete(s: str) -> bool:
    """Prüft ob Mengenangabe diskret ist (Stück, Stück, Packung, etc. statt Volumen)."""
    import re
    s = (s or "").lower()
    # Wenn keine Volumeneinheit gefunden wird, ist es diskret
    return not re.search(r"\d+(?:[.,]\d+)?\s*(ml|l|liter|kg|g)\b", s)


def _pack_count(s: str) -> int:
    """Extrahiert Anzahl aus Packungsangabe: '2 Stk'->2, '1 Stk'->1, 'Stk'->1, '1 Packung'->1."""
    import re
    s = (s or "").lower()
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(stk|stück|packung|pack|pck|pcs?|piece?s?)", s)
    if m:
        val = float(m.group(1).replace(",", "."))
        return max(1, int(round(val)))
    # Fallback: wenn nur "Stk" o.ä. ohne Zahl
    if re.search(r"\b(stk|stück|packung|pack|pcs?|piece?s?)\b", s):
        return 1
    return 1


def _load_terms() -> dict[str, dict[str, Any]]:
    rows = table("supplier_terms").select("*").execute().data or []
    # Normalisierte Namen als Key (Boesner = Bösner = boesner)
    return {_norm(r["name"]): r for r in rows}


def _shipping_for(terms: dict[str, dict[str, Any]], supplier: str, goods: float) -> float:
    t = terms.get(_norm(supplier)) or {}
    tiers = t.get("shipping_tiers") or []
    if tiers:
        for step in sorted(tiers, key=lambda x: float(x.get("bis", 0))):
            if goods <= float(step.get("bis", 0)) + 1e-9:
                return float(step.get("porto", 0) or 0)
        return float(tiers[-1].get("porto", 0) or 0)
    ship = t.get("shipping")
    free = t.get("free_from")
    if ship is None:
        return 0.0
    if free is not None and goods >= float(free):
        return 0.0
    return float(ship)


def _discount_for(terms: dict[str, dict[str, Any]], supplier: str, goods: float) -> float:
    t = terms.get(_norm(supplier)) or {}
    tiers = t.get("discount_tiers") or []
    rate = float(t.get("discount", 0) or 0)
    if tiers:
        for step in sorted(tiers, key=lambda x: float(x.get("ab", 0))):
            if goods >= float(step.get("ab", 0)) - 1e-9:
                rate = float(step.get("rabatt", rate))
    return round(goods * rate, 2)


def _evaluate(assignments: list[dict[str, Any]], terms: dict[str, dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    """Bewertet eine Lieferanten-Zuordnung: (total, net, suppliers, goods_by_supplier)."""
    goods_by: dict[str, float] = {}
    for a in assignments:
        goods_by[a["supplier"]] = goods_by.get(a["supplier"], 0.0) + a["line_total"]
    total_goods = total_disc = total_ship = 0.0
    winkler_goods = 0.0
    for sup, g in goods_by.items():
        disc = _discount_for(terms, sup, g)
        ship = _shipping_for(terms, sup, g)
        total_goods += g
        total_disc += disc
        total_ship += ship
        if "winkler" in _norm(sup):
            winkler_goods += g
    total = round(total_goods - total_disc + total_ship, 2)
    # Netto für Budget: konservativ OHNE Promo-Rabatte (Winkler 6% abgezogen)
    # Basis: Warenwert + Versand, dann -6% Winkler, dann / 1.2 MwSt
    mwst = float(cfg.get("mwst_satz", 0.2))
    net = round((total_goods + total_ship - 0.06 * winkler_goods) / (1 + mwst), 2)
    return {"total": total, "net": net, "suppliers": sorted(goods_by.keys()),
            "goods_by_supplier": {k: round(v, 2) for k, v in goods_by.items()}}


class CartOptimizationService:
    def optimize(self) -> dict[str, Any]:
        t = table("cart_items")
        if t is None:
            return {"success": False, "error": "Supabase nicht konfiguriert."}
        cart = t.select("*").eq("user_id", SYS_USER).execute().data or []
        if not cart:
            return {"success": False, "error": "Warenkorb leer."}
        terms = _load_terms()
        cfg = _load_config()

        # master_items für Varianten
        mt = table("master_items")
        from db import fetch_all
        master = fetch_all(lambda o, ps: mt.select("*").eq("user_id", SYS_USER).range(o, o + ps - 1).execute().data)

        # --- Warenkorb-Snapshot VOR Optimierung speichern ---
        snapshot_id = self._save_cart_snapshot(cart)

        # Vorher-Zuordnung (Ist)
        before = []
        for c in cart:
            p = c.get("product") or {}
            before.append({
                "supplier": p.get("shop") or "",
                "line_total": round((p.get("price") or 0.0) * int(c.get("quantity", 1)), 2),
                "quantity": int(c.get("quantity", 1)),
                "product": p,
                "cart_key": c.get("cart_key"),
            })
        before_eval = _evaluate(before, terms, cfg)

        # --- Separate diskrete Artikel (Stück) von volumenbasierten ---
        discrete_lines = []  # Items mit diskreter Menge (Bücher, etc.)
        volume_groups: dict[Any, dict[str, Any]] = {}
        volume_order: list[Any] = []

        for c in cart:
            p = c.get("product") or {}
            qty = int(c.get("quantity", 1))
            art = (p.get("article_number") or "").strip()
            anchor = next((m for m in master if (m.get("article_number") or "").strip() == art), None)
            pack_src = (anchor or {}).get("pack_size") or p.get("quantity_text", "")
            ml = qty * _pack_ml(pack_src)
            is_discrete = _is_discrete(pack_src) and ml == 0
            own_raw = (anchor or {}).get("own_name", "") or ""
            cat = _norm(p.get("category") or "")
            key = (cat, _norm(own_raw)) if own_raw else ("art:" + art, "")

            if is_discrete:
                # Diskreter Artikel: genau diese Menge behalten, nur Lieferant optimieren
                discrete_lines.append({
                    "product": p, "quantity": qty, "cart_key": c.get("cart_key"),
                    "article_number": art, "pack_src": pack_src,
                })
            else:
                # Volumenbasiert: bestehende Logik
                if key not in volume_groups:
                    volume_groups[key] = {"own_name": own_raw, "cat": cat, "required_ml": 0.0,
                                           "lines": [], "variants": []}
                    volume_order.append(key)
                g = volume_groups[key]
                g["required_ml"] += ml
                g["lines"].append({"product": p, "quantity": qty, "cart_key": c.get("cart_key")})

        # --- Volumenbasierte Optimierung (bestehende Logik) ---
        for key in volume_order:
            g = volume_groups[key]
            seen = set()
            for m in master:
                if m.get("price") is None or float(m["price"]) <= 0:
                    continue
                if g["own_name"]:
                    if _norm(m.get("category", "")) != g["cat"] \
                            or _norm(m.get("own_name", "")) != _norm(g["own_name"]):
                        continue
                else:
                    arts = {(ln["product"].get("article_number") or "").strip() for ln in g["lines"]}
                    if (m.get("article_number") or "").strip() not in arts:
                        continue
                ml = _pack_ml(m.get("pack_size", ""))
                if ml <= 0:
                    continue
                k = (_norm(m.get("supplier", "")), _pack_key(m.get("pack_size", "")),
                     round(float(m["price"]), 2))
                if k in seen:
                    continue
                seen.add(k)
                g["variants"].append({
                    "supplier": m.get("supplier") or "", "price": float(m["price"]),
                    "pack_size": m.get("pack_size", ""), "ml": ml,
                    "article_number": m.get("article_number") or "",
                    "product_url": m.get("product_url"),
                })
            for ln in g["lines"]:
                p = ln["product"]
                ml = _pack_ml(p.get("quantity_text", ""))
                price = p.get("price")
                if ml > 0 and price is not None:
                    k = (_norm(p.get("shop", "")), _pack_key(p.get("quantity_text", "")),
                         round(float(price), 2))
                    if k not in seen:
                        seen.add(k)
                        g["variants"].append({
                            "supplier": p.get("shop") or "", "price": float(price),
                            "pack_size": p.get("quantity_text", ""), "ml": ml,
                            "article_number": p.get("article_number") or "",
                            "product_url": p.get("product_url"),
                        })

        for key in volume_order:
            g = volume_groups[key]
            g["solution"] = self._solve_cover(g["required_ml"], g["variants"])
            by_sup: dict[str, list[dict[str, Any]]] = {}
            for v in g["variants"]:
                by_sup.setdefault(v["supplier"], []).append(v)
            g["supplier_solutions"] = {sup: self._solve_cover(g["required_ml"], vs)
                                       for sup, vs in by_sup.items()}

        # --- Diskrete Artikel: DP-Optimierung über Stückzahl (wie Volumen, aber in Stk.) ---
        discrete_after = []
        for d in discrete_lines:
            p = d["product"]
            art = d["article_number"]
            qty_packs = d["quantity"]
            pack_src = d["pack_src"]
            # Stückzahl pro Packung im Warenkorb ermitteln
            pieces_per_pack = _pack_count(pack_src)
            if pieces_per_pack <= 0:
                pieces_per_pack = 1
            required_pieces = qty_packs * pieces_per_pack

            # Varianten sammeln (alle Lieferanten, alle Packungsgrößen für diese Artikelnummer)
            variants = []
            seen = set()
            for m in master:
                if m.get("price") is None or float(m["price"]) <= 0:
                    continue
                if (m.get("article_number") or "").strip() != art:
                    continue
                pieces = _pack_count(m.get("pack_size", ""))
                if pieces <= 0:
                    pieces = 1
                price = float(m["price"])
                k = (_norm(m.get("supplier", "")), _pack_key(m.get("pack_size", "")), round(price, 2))
                if k in seen:
                    continue
                seen.add(k)
                variants.append({
                    "supplier": m.get("supplier") or "",
                    "price": price,
                    "pack_size": m.get("pack_size", ""),
                    "pieces": pieces,
                    "article_number": art,
                    "product_url": m.get("product_url"),
                })
            # Eigene Position als Variante
            price = p.get("price")
            if price is not None:
                pieces = _pack_count(p.get("quantity_text", ""))
                if pieces <= 0:
                    pieces = 1
                k = (_norm(p.get("shop", "")), _pack_key(p.get("quantity_text", "")), round(float(price), 2))
                if k not in seen:
                    seen.add(k)
                    variants.append({
                        "supplier": p.get("shop") or "",
                        "price": float(price),
                        "pack_size": p.get("quantity_text", ""),
                        "pieces": pieces,
                        "article_number": art,
                        "product_url": p.get("product_url"),
                    })

            if variants:
                # DP für Stückzahl (wie _solve_cover aber mit pieces statt ml)
                sol = self._solve_cover_pieces(required_pieces, variants)
                # Beste Lieferanten-Lösung auch pro Supplier
                by_sup = {}
                for v in variants:
                    by_sup.setdefault(v["supplier"], []).append(v)
                supplier_solutions = {sup: self._solve_cover_pieces(required_pieces, vs)
                                      for sup, vs in by_sup.items()}

                # Für diese Gruppe: beste gemischte Lösung als Start
                choice = sol
                # Lokale Verbesserung: zu Einzellieferant wechseln wenn günstiger
                for sup, s in supplier_solutions.items():
                    if s and s["cost"] < choice["cost"] - 1e-9:
                        choice = s
                        break

                # Packs in Warenkorb-Format umwandeln
                for v, cnt in choice["packs"]:
                    discrete_after.append({
                        "supplier": v["supplier"],
                        "line_total": round(v["price"] * cnt, 2),
                        "quantity": cnt,
                        "product": {**p, "shop": v["supplier"], "price": v["price"],
                                    "pack_size": v["pack_size"], "quantity_text": v["pack_size"],
                                    "article_number": art,
                                    "product_url": v.get("product_url") or p.get("product_url", "")},
                        "cart_key": d["cart_key"],
                    })
            else:
                discrete_after.append({
                    "supplier": p.get("shop") or "",
                    "line_total": round((p.get("price") or 0) * qty_packs, 2),
                    "quantity": qty_packs,
                    "product": p,
                    "cart_key": d["cart_key"],
                })

        def build_after(choice_map: dict[Any, dict[str, Any]]) -> list[dict[str, Any]]:
            rows = []
            for key in volume_order:
                g = volume_groups[key]
                sol = choice_map[key]
                p0 = g["lines"][0]["product"]
                cart_key_orig = g["lines"][0].get("cart_key")
                for v, cnt in sol["packs"]:
                    rows.append({
                        "supplier": v["supplier"],
                        "line_total": round(v["price"] * cnt, 2),
                        "quantity": cnt,
                        "product": {**p0, "shop": v["supplier"], "price": v["price"],
                                    "pack_size": v["pack_size"], "quantity_text": v["pack_size"],
                                    "article_number": v.get("article_number") or p0.get("article_number", ""),
                                    "product_url": v.get("product_url") or p0.get("product_url", "")},
                        "cart_key": cart_key_orig,
                    })
            return rows

        # Start: pro Gruppe günstigste Lösung (Lieferanten gemischt, ohne Versand)
        choice: dict[Any, dict[str, Any]] = {key: volume_groups[key]["solution"] for key in volume_order}

        # Lokale Verbesserung: pro Gruppe zu einer Lieferanten-Lösung wechseln,
        # wenn der Gesamtpreis inkl. Versand/Rabatt sinkt.
        improved = True
        rounds = 0
        while improved and rounds < 12:
            improved = False
            rounds += 1
            cur = _evaluate(build_after(choice) + discrete_after, terms, cfg)
            for key in volume_order:
                g = volume_groups[key]
                for sup, sol in g["supplier_solutions"].items():
                    if not sol:
                        continue
                    trial = dict(choice)
                    trial[key] = sol
                    ev = _evaluate(build_after(trial) + discrete_after, terms, cfg)
                    if ev["total"] < cur["total"] - 1e-9:
                        choice = trial
                        cur = ev
                        improved = True
                        break
                if improved:
                    break

        # Winkler-Bevorzugung (pro Gruppe, pro ml)
        choice = self._apply_winkler_group(choice, volume_groups, cfg)

        after = build_after(choice) + discrete_after
        after_eval = _evaluate(after, terms, cfg)
        budget = float(cfg.get("budget_netto", 1999))

        # Detail-Vergleich je Gruppe (vorher vs nachher)
        changes = []
        # Volumenbasierte Gruppen
        for key in volume_order:
            g = volume_groups[key]
            b_lines = g["lines"]
            b_total = round(sum((ln["product"].get("price") or 0.0) * ln["quantity"] for ln in b_lines), 2)
            b_sup = sorted({(ln["product"].get("shop") or "") for ln in b_lines})
            sol = choice[key]
            a_total = round(sum(v["price"] * cnt for v, cnt in sol["packs"]), 2)
            a_sup = sorted({v["supplier"] for v, cnt in sol["packs"]})
            title = g["own_name"] or (b_lines[0]["product"].get("title") if b_lines else "(Artikel)")
            changed = (b_sup != a_sup) or (b_total != a_total)
            if changed:
                changes.append({
                    "title": title,
                    "changed": True,
                    "before": {"supplier": ", ".join(b_sup), "price": None, "line_total": b_total},
                    "after": {"supplier": ", ".join(a_sup), "price": None, "line_total": a_total},
                    "delta": round(a_total - b_total, 2),
                })
        # Diskrete Artikel
        for d in discrete_lines:
            p = d["product"]
            qty = d["quantity"]
            b_total = round((p.get("price") or 0.0) * qty, 2)
            b_sup = p.get("shop") or ""
            # Nachher für diesen diskreten Artikel finden
            a_item = next((x for x in discrete_after if x["cart_key"] == d["cart_key"]), None)
            if a_item:
                a_total = a_item["line_total"]
                a_sup = a_item["supplier"]
            else:
                a_total = b_total
                a_sup = b_sup
            title = p.get("title") or p.get("article_number") or "(Artikel)"
            changed = (b_sup != a_sup) or (b_total != a_total)
            if changed:
                changes.append({
                    "title": title,
                    "changed": True,
                    "before": {"supplier": b_sup, "price": None, "line_total": b_total},
                    "after": {"supplier": a_sup, "price": None, "line_total": a_total},
                    "delta": round(a_total - b_total, 2),
                })

        # Warenkorb aktualisieren
        self._write_cart(after, before)

        return {
            "success": True,
            "snapshot_id": snapshot_id,
            "before": before_eval,
            "after": after_eval,
            "savings": round(before_eval["total"] - after_eval["total"], 2),
            "budget_ok": after_eval["net"] <= budget,
            "suppliers_before": before_eval["suppliers"],
            "suppliers_after": after_eval["suppliers"],
            "changes": changes,
        }

    def _solve_cover(self, required_ml: float, variants: list[dict[str, Any]]) -> dict[str, Any]:
        """Günstigste Kombination von Packungen, die required_ml deckt (Übermaß erlaubt)."""
        import math
        from collections import Counter
        if not variants or required_ml <= 0:
            return {"cost": 0.0, "packs": []}
        max_ml = max(v["ml"] for v in variants)
        cap = int(required_ml + max_ml + 0.5)
        INF = float("inf")
        dp = [INF] * (cap + 1)
        pick = [None] * (cap + 1)
        dp[0] = 0.0
        pick[0] = ()
        for i in range(1, cap + 1):
            best = INF
            bestp = None
            for vi, v in enumerate(variants):
                ml = int(round(v["ml"]))
                if ml <= 0 or i - ml < 0 or dp[i - ml] == INF:
                    continue
                c = dp[i - ml] + v["price"]
                if c < best - 1e-9:
                    best = c
                    bestp = pick[i - ml] + (vi,)
            dp[i] = best
            pick[i] = bestp
        start = int(required_ml + 0.5)
        best_i, best_cost = None, INF
        for i in range(start, cap + 1):
            if dp[i] < best_cost - 1e-9:
                best_cost, best_i = dp[i], i
        if best_i is None or pick[best_i] is None:
            v = min(variants, key=lambda x: x["price"] / x["ml"])
            cnt = max(1, math.ceil(required_ml / v["ml"] - 1e-9))
            return {"cost": round(v["price"] * cnt, 2), "packs": [(v, cnt)]}
        cnt = Counter(pick[best_i])
        packs = [(variants[vi], c) for vi, c in cnt.items()]
        return {"cost": round(best_cost, 2), "packs": packs}

    def _solve_cover_pieces(self, required_pieces: int, variants: list[dict[str, Any]]) -> dict[str, Any]:
        """Günstigste Kombination von Packungen, die required_pieces deckt (Übermaß erlaubt)."""
        import math
        from collections import Counter
        if not variants or required_pieces <= 0:
            return {"cost": 0.0, "packs": []}
        max_pieces = max(v["pieces"] for v in variants)
        cap = required_pieces + max_pieces
        INF = float("inf")
        dp = [INF] * (cap + 1)
        pick = [None] * (cap + 1)
        dp[0] = 0.0
        pick[0] = ()
        for i in range(1, cap + 1):
            best = INF
            bestp = None
            for vi, v in enumerate(variants):
                pieces = int(v["pieces"])
                if pieces <= 0 or i - pieces < 0 or dp[i - pieces] == INF:
                    continue
                c = dp[i - pieces] + v["price"]
                if c < best - 1e-9:
                    best = c
                    bestp = pick[i - pieces] + (vi,)
            dp[i] = best
            pick[i] = bestp
        start = required_pieces
        best_i, best_cost = None, INF
        for i in range(start, cap + 1):
            if dp[i] < best_cost - 1e-9:
                best_cost, best_i = dp[i], i
        if best_i is None or pick[best_i] is None:
            v = min(variants, key=lambda x: x["price"] / x["pieces"])
            cnt = max(1, math.ceil(required_pieces / v["pieces"] - 1e-9))
            return {"cost": round(v["price"] * cnt, 2), "packs": [(v, cnt)]}
        cnt = Counter(pick[best_i])
        packs = [(variants[vi], c) for vi, c in cnt.items()]
        return {"cost": round(best_cost, 2), "packs": packs}

    def _apply_winkler_group(self, choice, groups, cfg):
        toleranz = float(cfg.get("winkler_bevorzugung", {}).get("toleranz_prozent", 10)) / 100.0
        result = dict(choice)
        for key, g in groups.items():
            req = g["required_ml"] or 1.0
            w_sols = {sup: sol for sup, sol in g["supplier_solutions"].items()
                      if "winkler" in _norm(sup) and sol}
            if not w_sols:
                continue
            w_sup, w_sol = min(w_sols.items(), key=lambda kv: kv[1]["cost"])
            all_sols = [sol for sol in g["supplier_solutions"].values() if sol] + [g["solution"]]
            best_per_ml = min(sol["cost"] / req for sol in all_sols)
            if (w_sol["cost"] / req) <= best_per_ml * (1 + toleranz):
                result[key] = w_sol
        return result

    def _find_variants(self, product: dict[str, Any], master: list[dict[str, Any]],
                       required_ml: float = 0.0) -> list[dict[str, Any]]:
        import math
        art = (product.get("article_number") or "").strip()
        cat = _norm(product.get("category") or "")
        out = []

        # Anker: eigene Position über Artikelnummer im Master finden.
        # Sie liefert die "eigene Bezeichnung" (own_name) und die Kategorie,
        # die die Identität des Artikels bilden (Packungsgröße darf abweichen).
        anchor = None
        if art:
            for m in master:
                if (m.get("article_number") or "").strip() == art:
                    anchor = m
                    break
        own_name = _norm(anchor.get("own_name", "")) if anchor else ""

        def add_variant(m: dict[str, Any]) -> None:
            price = m.get("price")
            if price is None or float(price) <= 0:
                return
            ml = _pack_ml(m.get("pack_size", ""))
            if required_ml > 0 and ml > 0:
                packs = max(1, math.ceil(required_ml / ml - 1e-9))
            else:
                packs = None
            out.append({
                "supplier": m.get("supplier") or "",
                "price": float(price),
                "pack_size": m.get("pack_size", ""),
                "article_number": m.get("article_number") or art,
                "product_url": m.get("product_url") or product.get("product_url"),
                "ml": ml,
                "packs": packs,
                "line_total": round(packs * float(price), 2) if packs else round(float(price), 2),
            })

        for m in master:
            if m.get("price") is None or float(m["price"]) <= 0:
                continue
            same_art = art and (m.get("article_number") or "").strip() == art
            same_identity = (own_name and cat
                             and _norm(m.get("category", "")) == cat
                             and _norm(m.get("own_name", "")) == own_name)
            if same_art or same_identity:
                add_variant(m)

        # eigene Position immer als Kandidat (mit aktueller Menge)
        if not any(x.get("supplier") == product.get("shop") and x.get("article_number") == art for x in out):
            price = product.get("price")
            if price is not None:
                ml0 = _pack_ml(product.get("quantity_text", ""))
                qty0 = int(product.get("quantity", 1) or 1)
                out.append({
                    "supplier": product.get("shop") or "", "price": float(price),
                    "pack_size": product.get("quantity_text", ""),
                    "article_number": art, "product_url": product.get("product_url"),
                    "ml": ml0, "packs": qty0 if required_ml > 0 else None,
                    "line_total": round(float(price) * (qty0 if required_ml > 0 else 1), 2),
                })

        # deduplizieren (supplier, pack_size, price)
        seen, uniq = set(), []
        for v in out:
            k = (_norm(v.get("supplier", "")), _pack_key(v.get("pack_size", "")),
                 round(float(v.get("price") or 0), 2))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(v)
        return uniq

    def _apply_winkler(self, after, demands, terms, cfg):
        # Pro Artikel: Winkler-Variante nehmen, wenn ≤ Toleranz % teurer als günstigste.
        # Vergleich pro ml, damit Packungsgrößen (200 vs 800 ml) fair sind.
        toleranz = float(cfg.get("winkler_bevorzugung", {}).get("toleranz_prozent", 10)) / 100.0

        def per_ml(v):
            ml = v.get("ml") or 0
            return float(v["price"]) / ml if ml > 0 else float(v["price"])

        result = [dict(a) for a in after]
        for i, d in enumerate(demands):
            priced = [v for v in d["variants"] if v.get("price") is not None and (v.get("ml") or 0) > 0]
            if not priced:
                continue
            w = [v for v in priced if "winkler" in _norm(v.get("supplier", ""))]
            if not w:
                continue
            winkler = min(w, key=per_ml)
            cheapest = min(priced, key=per_ml)
            if per_ml(winkler) <= per_ml(cheapest) * (1 + toleranz):
                qty = winkler["packs"] if winkler.get("packs") else d["quantity"]
                pack = winkler.get("pack_size") or d["product"].get("quantity_text", "")
                result[i] = {"supplier": winkler["supplier"],
                             "line_total": round(float(winkler["line_total"]), 2),
                             "quantity": qty,
                             "product": {**d["product"], "shop": winkler["supplier"],
                                         "price": float(winkler["price"]),
                                         "pack_size": pack, "quantity_text": pack,
                                         "article_number": winkler.get("article_number") or d["product"].get("article_number", ""),
                                         "product_url": winkler.get("product_url") or d["product"].get("product_url", "")},
                             "cart_key": d["cart_key"]}
        return result

    def _write_cart(self, after: list[dict[str, Any]], before: list[dict[str, Any]] = None) -> None:
        t = table("cart_items")
        if t is None:
            return
        rows = []
        new_keys = set()
        for a in after:
            p = a["product"]
            # Use explicit cart_key from optimization result, fallback to computed
            key = a.get("cart_key") or cart_key(p)
            rows.append({"user_id": SYS_USER, "cart_key": key, "product": p,
                         "quantity": int(a["quantity"])})
            new_keys.add(key)

        if before:
            for b in before:
                key = b.get("cart_key")
                if key and key not in new_keys:
                    rows.append({"user_id": SYS_USER, "cart_key": key, "product": b["product"],
                                 "quantity": int(b["quantity"])})
                    new_keys.add(key)

        if not rows:
            t.delete().eq("user_id", SYS_USER).execute()
            return

        t.delete().eq("user_id", SYS_USER).in_("cart_key", list(new_keys)).execute()
        t.insert(rows).execute()
        t.delete().eq("user_id", SYS_USER).not_.in_("cart_key", list(new_keys)).execute()

    def _save_cart_snapshot(self, cart: list[dict[str, Any]]) -> str | None:
        """Speichert den aktuellen Warenkorb als Snapshot vor der Optimierung."""
        import uuid
        from datetime import datetime
        t = table("cart_snapshots")
        if t is None:
            return None
        snapshot_id = str(uuid.uuid4())
        rows = [{
            "id": snapshot_id,
            "user_id": SYS_USER,
            "cart_data": cart,
            "created_at": datetime.utcnow().isoformat(),
        }]
        try:
            t.insert(rows).execute()
        except Exception:
            return None
        return snapshot_id