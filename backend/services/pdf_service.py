"""PDF-Service – Export als ZIP: Gesamtbestellung + je Lieferant ein PDF.

1:1-Nachbau von Bestellung.xlsm:
  - Lieferanten-PDF: gelber Titelbalken (A1:E1 verbunden), Kopfzeile
    Artikelnummer | Bezeichnung | Anzahl | Preis/Stück | Gesamtpreis,
    Positionen, Gesamtsumme (Label in Spalte D, Wert in E).
  - Gesamtbestellung: Übersicht (Label A, Wert C) + Gesamtpreis (Brutto),
    Minus 6 % Rabatt Winkler, Brutto, Netto (Werte in C, Einheit in D).
"""
from __future__ import annotations

import io
import zipfile
import datetime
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
_TITLE = ParagraphStyle("T", parent=_STYLES["Normal"], fontName="Helvetica-Bold",
                        fontSize=11, leading=14, alignment=1, textColor=colors.black)
_H = ParagraphStyle("H", parent=_STYLES["Normal"], fontName="Helvetica-Bold",
                    fontSize=10, leading=12, textColor=colors.black)
_N = ParagraphStyle("N", parent=_STYLES["Normal"], fontName="Helvetica",
                    fontSize=10, leading=12, textColor=colors.HexColor("#0D0D0D"))
_NR = ParagraphStyle("NR", parent=_N, alignment=2)
_HC = ParagraphStyle("HC", parent=_H, alignment=1, fontSize=8, leading=10)
_HR = ParagraphStyle("HR", parent=_H, alignment=2)

SUPPLIER_ORDER = ["Winkler", "Opitec", "Boesner", "VBS", "Irseer", "Buttinette"]
SUPPLIER_GES = {"Irseer": "IrseerKreis"}
SUPPLIER_TITLE = {"Irseer": "Irseer Kreisversand", "Boesner": "Bösner"}

_EUR = '#,##0.00 " €"'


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
            "own_name": p.get("color") or p.get("own_name") or "",
            "pack": p.get("quantity_text") or p.get("pack_size") or "",
            "article_number": p.get("article_number") or "",
            "quantity": qty,
            "unit_price": float(price) if price is not None else 0.0,
            "line_total": round((price or 0.0) * qty, 2),
        })
    return items


def _title_bar(text: str) -> Table:
    t = Table([[Paragraph(text, _TITLE)]], colWidths=[180*mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FFFF00")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.black),
    ]))
    return t


_MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni",
           "Juli", "August", "September", "Oktober", "November", "Dezember"]


def _supplier_title(sup: str) -> str:
    import datetime
    now = datetime.datetime.now()
    return f"{SUPPLIER_TITLE.get(sup, sup)} {_MONTHS[now.month - 1]} {now.year}"


def _build_supplier(sup: str, items: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=12*mm, bottomMargin=12*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    story = [_title_bar(_supplier_title(sup)), Spacer(1, 6*mm)]

    # Header + Zellen als Plain-Strings (kein Umbruch); Bezeichnung als Paragraph
    data = [[Paragraph("Artikelnummer", _HC), Paragraph("Bezeichnung", _HC),
             Paragraph("Anzahl", _HC), Paragraph("Preis/Stück", _HC),
             Paragraph("Gesamtpreis", _HC)]]
    for it in items:
        desc = it["title"]
        own = (it.get("own_name") or "").strip()
        pack = (it.get("pack") or "").strip()
        # Duplikate vermeiden: nur anhängen, wenn nicht bereits im Titel enthalten
        if own and own.lower() not in desc.lower():
            desc += f" - {own}"
        if pack and pack.lower() not in desc.lower():
            desc += f" - {pack}"
        data.append([
            it["article_number"],
            Paragraph(desc[:110], _N),
            str(it["quantity"]),
            _eur(it["unit_price"]),
            _eur(it["line_total"]),
        ])
    subtotal = round(sum(it["line_total"] for it in items), 2)
    data.append(["", "", "", "Gesamtsumme", _eur(subtotal)])

    tbl = Table(data, colWidths=[32*mm, 50*mm, 18*mm, 32*mm, 32*mm], repeatRows=1)
    tbl.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#BFBFBF")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
        ("ALIGN", (2, 0), (2, -1), "CENTER"),
        ("ALIGN", (3, 0), (4, -1), "RIGHT"),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (3, -1), (4, -1), "Helvetica-Bold"),
    ]))
    story.append(tbl)
    doc.build(story)
    return buf.getvalue()


def _build_gesamt(items: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=12*mm, bottomMargin=12*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    story = [Paragraph(f"Gesamtbestellung {_MONTHS[datetime.datetime.now().month - 1]} "
                       f"{datetime.datetime.now().year}", _H), Spacer(1, 6*mm)]

    by_sup: dict[str, float] = {}
    for it in items:
        by_sup[it["supplier"]] = round(by_sup.get(it["supplier"], 0.0) + it["line_total"], 2)

    # Übersicht: Label in A, Wert in C (B leer)
    rows = []
    for sup in SUPPLIER_ORDER:
        rows.append([Paragraph(SUPPLIER_GES.get(sup, sup), _N), "",
                     Paragraph(_eur(by_sup.get(sup, 0.0)), _NR)])
    ov = Table(rows, colWidths=[70*mm, 8*mm, 30*mm])
    ov.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(ov)
    story.append(Spacer(1, 6*mm))

    total = round(sum(by_sup.values()), 2)
    winkler = round(by_sup.get("Winkler", 0.0), 2)
    rabatt = round(winkler * 0.06, 2)
    after = round(total - rabatt, 2)
    net = round(after / 1.2, 2)

    summary = [
        [Paragraph("Gesamtpreis:", _H), "", Paragraph(_eur(total), _NR), Paragraph("Brutto", _N)],
        [Paragraph("Minus 6% Rabatt Winkler", _N), "", Paragraph(_eur(rabatt), _NR), ""],
        ["", "", Paragraph(_eur(after), _NR), Paragraph("Brutto", _N)],
        ["", "", Paragraph(_eur(net), _NR), Paragraph("Netto", _N)],
    ]
    st = Table(summary, colWidths=[70*mm, 8*mm, 30*mm, 20*mm])
    st.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEABOVE", (0, 0), (-1, 0), 0.8, colors.black),
        ("LINEBELOW", (0, 3), (-1, 3), 0.8, colors.black),
    ]))
    story.append(st)
    doc.build(story)
    return buf.getvalue()


def export_zip() -> bytes:
    items = _load_cart()
    if not items:
        raise ValueError("Warenkorb leer.")
    by_sup: dict[str, list] = {}
    for it in items:
        by_sup.setdefault(it["supplier"], []).append(it)

    now = datetime.datetime.now()
    ym = f"{_MONTHS[now.month - 1]}_{now.year}"
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"Gesamtbestellung_{ym}.pdf", _build_gesamt(items))
        ordered = [s for s in SUPPLIER_ORDER if s in by_sup]
        ordered += [s for s in sorted(by_sup) if s not in SUPPLIER_ORDER]
        for sup in ordered:
            z.writestr(f"Bestellung_{sup.replace(' ', '_')}_{ym}.pdf",
                       _build_supplier(sup, by_sup[sup]))
    return zbuf.getvalue()