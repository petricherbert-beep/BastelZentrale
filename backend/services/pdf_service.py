"""PDF-Service – Export als ZIP: Gesamtbestellung + je Lieferant ein PDF.

Erzeugt:
  - Gesamtbestellung.pdf  (alle Lieferanten, Blöcke, Zwischensummen, Gesamt, Budget)
  - Bestellung_<Lieferant>.pdf  (nur für Lieferanten mit Positionen)
  - alle in einem ZIP
"""
from __future__ import annotations

import io
import zipfile
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak,
)

import config
from db import table

SYS_USER = "00000000-0000-0000-0000-000000000001"

_STYLES = getSampleStyleSheet()
_H1 = ParagraphStyle("H1", parent=_STYLES["Heading1"], fontSize=18, spaceAfter=10, textColor=colors.HexColor("#0f766e"))
_H2 = ParagraphStyle("H2", parent=_STYLES["Heading2"], fontSize=13, spaceAfter=6, textColor=colors.HexColor("#115e59"))
_NORM = ParagraphStyle("N", parent=_STYLES["Normal"], fontSize=9, leading=12)
_SMALL = ParagraphStyle("S", parent=_STYLES["Normal"], fontSize=8, textColor=colors.grey)


def _eur(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v:.2f} €".replace(".", ",")


def _load_cart() -> list[dict[str, Any]]:
    t = table("cart_items")
    if t is None:
        return []
    rows = t.select("*").eq("user_id", SYS_USER).execute().data or []
    items = []
    for r in rows:
        p = r.get("product") or {}
        qty = int(r.get("quantity", 1))
        price = p.get("price")
        items.append({
            "supplier": p.get("shop") or "Unbekannt",
            "title": p.get("title") or "",
            "article_number": p.get("article_number") or "",
            "quantity": qty,
            "unit_price": float(price) if price is not None else 0.0,
            "line_total": round((price or 0.0) * qty, 2),
            "pack_size": p.get("quantity_text") or "",
        })
    return items


def _supplier_table(items: list[dict[str, Any]]) -> list:
    data = [["Artikel", "Art.-Nr.", "Menge", "Packung", "Einzelpreis", "Gesamt"]]
    for it in items:
        data.append([
            Paragraph(it["title"][:60], _NORM),
            it["article_number"],
            str(it["quantity"]),
            it["pack_size"],
            _eur(it["unit_price"]),
            _eur(it["line_total"]),
        ])
    subtotal = round(sum(it["line_total"] for it in items), 2)
    data.append(["", "", "", "", "Zwischensumme", _eur(subtotal)])
    tbl = Table(data, colWidths=[70*mm, 22*mm, 14*mm, 22*mm, 24*mm, 24*mm])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f766e")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dce3ec")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f8fafc")]),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#d9f2ee")),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return tbl, subtotal


def _build_gesamt(items: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=15*mm, bottomMargin=15*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    story = [Paragraph("Gesamtbestellung", _H1), Spacer(1, 4*mm)]

    by_sup: dict[str, list] = {}
    for it in items:
        by_sup.setdefault(it["supplier"], []).append(it)

    total = 0.0
    for sup in sorted(by_sup):
        sup_items = by_sup[sup]
        story.append(Paragraph(f"Lieferant: {sup}", _H2))
        tbl, sub = _supplier_table(sup_items)
        story.append(tbl)
        total += sub
        story.append(Spacer(1, 5*mm))

    net = round((total) / 1.2, 2)
    budget = config.BUDGET_NETTO
    story.append(Spacer(1, 3*mm))
    story.append(Paragraph(f"<b>Gesamt (brutto): {_eur(total)}</b>", _NORM))
    story.append(Paragraph(f"Netto (÷1,2): {_eur(net)} · Budget: {_eur(budget)}", _NORM))
    ok = net <= budget
    style = colors.HexColor("#0f766e") if ok else colors.HexColor("#b42318")
    story.append(Paragraph(
        f'<font color="{style.hexval()}"><b>Budget: {"OK" if ok else "ÜBERSCHRITTEN"}</b></font>', _NORM))
    doc.build(story)
    return buf.getvalue()


def _build_supplier(sup: str, items: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=15*mm, bottomMargin=15*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    story = [Paragraph(f"Bestellung – {sup}", _H1), Spacer(1, 4*mm)]
    tbl, sub = _supplier_table(items)
    story.append(tbl)
    story.append(Spacer(1, 4*mm))
    story.append(Paragraph(f"<b>Summe {sup}: {_eur(sub)}</b>", _NORM))
    doc.build(story)
    return buf.getvalue()


def export_zip() -> bytes:
    """Erzeugt ZIP mit Gesamtbestellung + je Lieferant ein PDF."""
    items = _load_cart()
    if not items:
        raise ValueError("Warenkorb leer.")

    by_sup: dict[str, list] = {}
    for it in items:
        by_sup.setdefault(it["supplier"], []).append(it)

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gesamtbestellung.pdf", _build_gesamt(items))
        for sup in sorted(by_sup):
            fname = f"Bestellung_{sup.replace(' ', '_')}.pdf"
            z.writestr(fname, _build_supplier(sup, by_sup[sup]))
    return zbuf.getvalue()