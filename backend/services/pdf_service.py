"""PDF-Service – Export als ZIP: Gesamtbestellung + je Lieferant ein PDF.

Layout analog Bestellung.xlsm:
  - Bestellung_<Lieferant>.pdf: Titel = Lieferant, Tabelle
    (Artikelnummer | Bezeichnung | Anzahl | Preis/Stück | Gesamtpreis), Gesamtsumme.
  - Gesamtbestellung.pdf: Übersicht je Lieferant, Gesamtpreis (Brutto),
    Minus 6 % Rabatt Winkler, Brutto, Netto.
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
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
)

from db import table

SYS_USER = "00000000-0000-0000-0000-000000000001"

_STYLES = getSampleStyleSheet()
_H1 = ParagraphStyle("H1", parent=_STYLES["Heading1"], fontSize=20, spaceAfter=12,
                     textColor=colors.HexColor("#0f766e"))
_NORM = ParagraphStyle("N", parent=_STYLES["Normal"], fontSize=9, leading=12)
_BOLD = ParagraphStyle("B", parent=_STYLES["Normal"], fontSize=10, leading=13)

# Lieferanten-Reihenfolge + Anzeigenamen (wie in Bestellung.xlsm)
SUPPLIER_ORDER = ["Winkler", "Opitec", "Boesner", "VBS", "Irseer", "Buttinette"]
SUPPLIER_GES = {"Irseer": "IrseerKreis"}            # Name in der Gesamt-Übersicht
SUPPLIER_TITLE = {"Irseer": "Irseer Kreisversand",  # Titel im Lieferanten-PDF
                  "Boesner": "Bösner"}


def _eur(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v:.2f} €".replace(".", ",")


def _sup_key(name: str) -> str:
    n = (name or "").lower()
    if "irseer" in n or "ikv" in n:
        return "Irseer"
    if "boesner" in n or "bösner" in n:
        return "Boesner"
    if "opitec" in n:
        return "Opitec"
    if "winkler" in n:
        return "Winkler"
    if "vbs" in n:
        return "VBS"
    if "buttinette" in n:
        return "Buttinette"
    return name or "Unbekannt"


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
            "supplier": _sup_key(p.get("shop") or ""),
            "title": p.get("title") or "",
            "article_number": p.get("article_number") or "",
            "quantity": qty,
            "unit_price": float(price) if price is not None else 0.0,
            "line_total": round((price or 0.0) * qty, 2),
        })
    return items


def _supplier_table(items: list[dict[str, Any]]) -> Table:
    data = [["Artikelnummer", "Bezeichnung", "Anzahl", "Preis/Stück", "Gesamtpreis"]]
    for it in items:
        data.append([
            it["article_number"],
            Paragraph(it["title"][:70], _NORM),
            str(it["quantity"]),
            _eur(it["unit_price"]),
            _eur(it["line_total"]),
        ])
    tbl = Table(data, colWidths=[24*mm, 72*mm, 16*mm, 26*mm, 26*mm], repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f766e")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dce3ec")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return tbl


def _build_supplier(sup: str, items: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=15*mm, bottomMargin=15*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    title = SUPPLIER_TITLE.get(sup, sup)
    story = [Paragraph(title, _H1), Spacer(1, 4*mm)]
    story.append(_supplier_table(items))
    subtotal = round(sum(it["line_total"] for it in items), 2)
    story.append(Spacer(1, 6*mm))
    summary = Table([["Gesamtsumme", _eur(subtotal)]],
                    colWidths=[120*mm, 40*mm])
    summary.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#d9f2ee")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#0f766e")),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(summary)
    doc.build(story)
    return buf.getvalue()


def _build_gesamt(items: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=15*mm, bottomMargin=15*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    story = [Paragraph("Gesamtbestellung", _H1), Spacer(1, 4*mm)]

    by_sup: dict[str, float] = {}
    for it in items:
        by_sup[it["supplier"]] = round(by_sup.get(it["supplier"], 0.0) + it["line_total"], 2)

    # Übersicht je Lieferant (in fester Reihenfolge, fehlende = 0)
    rows = []
    for sup in SUPPLIER_ORDER:
        label = SUPPLIER_GES.get(sup, sup)
        rows.append([label, _eur(by_sup.get(sup, 0.0))])
    overview = Table(rows, colWidths=[120*mm, 40*mm])
    overview.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dce3ec")),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(overview)
    story.append(Spacer(1, 6*mm))

    total = round(sum(by_sup.values()), 2)
    winkler = round(by_sup.get("Winkler", 0.0), 2)
    rabatt = round(winkler * 0.06, 2)
    after = round(total - rabatt, 2)
    net = round(after / 1.2, 2)

    summary = [
        ["Gesamtpreis:", _eur(total), "Brutto"],
        ["Minus 6% Rabatt Winkler", _eur(rabatt), ""],
        ["", _eur(after), "Brutto"],
        ["", _eur(net), "Netto"],
    ]
    st = Table(summary, colWidths=[70*mm, 30*mm, 20*mm])
    st.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, 2), (-1, 3), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("ALIGN", (2, 0), (2, -1), "LEFT"),
        ("LINEABOVE", (0, 0), (-1, 0), 0.5, colors.HexColor("#0f766e")),
        ("LINEBELOW", (0, 3), (-1, 3), 0.5, colors.HexColor("#0f766e")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(st)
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
        # Lieferanten in fester Reihenfolge, dann unbekannte
        ordered = [s for s in SUPPLIER_ORDER if s in by_sup]
        ordered += [s for s in sorted(by_sup) if s not in SUPPLIER_ORDER]
        for sup in ordered:
            fname = f"Bestellung_{sup.replace(' ', '_')}.pdf"
            z.writestr(fname, _build_supplier(sup, by_sup[sup]))
    return zbuf.getvalue()