from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
import re
from pathlib import Path

import requests

from models import Product
from text_utils import clean_text

PROJECT_DIR = Path(__file__).resolve().parent


# ============================================================
# EXCEL-HILFSFUNKTION
# ============================================================

def safe_filename(
    value: str,
) -> str:

    # --------------------------------------------------------
    # Zeichen entfernen, die in Dateinamen problematisch sind.
    # --------------------------------------------------------

    value = clean_text(
        value
    )

    value = re.sub(
        r'[<>:"/\\|?*]',
        "_",
        value,
    )

    value = value.rstrip(
        ". "
    )

    return (
        value
        or "suche"
    )


def extract_piece_or_pack_count(quantities: list[str], title: str) -> str:
    combined_text = " ".join([title, *(quantities or [])])

    # 1. Explizite Verpackungs-/Stückzahl-Angaben suchen
    pack_matches = re.findall(
        r"\b\d+\s*(?:er-pack(?:ung)?|er-set|er-box|pack(?:ung)?|set|stück|stk\.?|st\.|teilig|teile|blatt|tuben|flaschen|dosen|rollen)\b",
        combined_text,
        re.IGNORECASE,
    )
    if pack_matches:
        return pack_matches[0].strip()

    # 2. Volumen/Gewicht prüfen (z. B. 750 ml, 250 g)
    volume_weight_matches = [
        q for q in (quantities or [])
        if re.search(r"\b\d+(?:[.,]\d+)?\s*(?:ml|l|g|kg)\b", q, re.IGNORECASE)
    ]
    if volume_weight_matches:
        return volume_weight_matches[0].strip()

    title_vol_match = re.search(r"\b\d+(?:[.,]\d+)?\s*(?:ml|l|g|kg)\b", title, re.IGNORECASE)
    if title_vol_match:
        return title_vol_match.group(0).strip()

    # 3. Standard für Einzelartikel
    return "1 Stk."


# ============================================================
# EXCEL-EXPORT
# ============================================================

def export_to_excel(
    products: list[Product],
    query: str,
) -> Path | None:

    try:

        from openpyxl import Workbook
        from openpyxl.drawing.image import Image as ExcelImage
        from openpyxl.styles import (
            Font,
            PatternFill,
            Alignment,
            Border,
            Side,
        )
        from PIL import Image as PILImage

    except ImportError:

        return None

    date_text = datetime.now().strftime("%Y-%m-%d")
    filename = f"{safe_filename(query)}_{date_text}.xlsx"
    output_path = PROJECT_DIR / filename

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Suchergebnisse"

    headers = [
        "Score",
        "Shop",
        "Produkt",
        "Artikelnummer",
        "Stk / Verpackung",
        "Preis",
        "Bild",
    ]

    worksheet.append(headers)

    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)

    for cell in worksheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center")

    def fetch_image_bytes(product: Product) -> bytes | None:
        if not product.image_url:
            return None

        candidates = [product.image_url]

        if product.shop == "IKV" and "/sw6/media/" in product.image_url:
            path, separator, query = product.image_url.partition("?")
            thumbnail_url = path.replace(
                "/sw6/media/",
                "/sw6/thumbnail/",
            )
            thumbnail_url = re.sub(
                r"(\.[A-Za-z0-9]+)$",
                r"_600x600\1",
                thumbnail_url,
            )
            if separator:
                thumbnail_url += separator + query
            if thumbnail_url != product.image_url:
                candidates.insert(0, thumbnail_url)

        try:
            response = None

            for candidate in candidates:
                response = requests.get(
                    candidate,
                    timeout=(3, 8),
                )

                if (
                    candidate != product.image_url
                    and (
                        response.status_code == 404
                        or not response.headers.get(
                            "content-type",
                            "",
                        ).startswith("image/")
                    )
                ):
                    continue

                response.raise_for_status()
                break

            if response is None:
                return None

            with PILImage.open(
                BytesIO(response.content)
            ) as source_image:
                thumbnail = source_image.convert("RGBA")
                thumbnail.thumbnail(
                    (60, 60),
                    PILImage.Resampling.LANCZOS,
                )

                canvas = PILImage.new(
                    "RGBA",
                    (60, 60),
                    (255, 255, 255, 0),
                )
                canvas.alpha_composite(
                    thumbnail,
                    (
                        (60 - thumbnail.width) // 2,
                        (60 - thumbnail.height) // 2,
                    ),
                )

            image_buffer = BytesIO()
            canvas.save(
                image_buffer,
                format="PNG",
            )
            return image_buffer.getvalue()
        except Exception:
            return None

    image_bytes_by_index: dict[int, bytes] = {}

    if products:
        workers = min(32, len(products))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for index, image_bytes in enumerate(
                executor.map(fetch_image_bytes, products)
            ):
                if image_bytes:
                    image_bytes_by_index[index] = image_bytes

    for index, product in enumerate(products):
        quantity_str = extract_piece_or_pack_count(product.quantities, product.title)

        worksheet.append(
            [
                product.score,
                product.shop,
                product.title,
                product.article_number or "",
                quantity_str,
                (
                    product.price
                    if product.price is not None
                    else None
                ),
            ]
        )

        row = worksheet.max_row
        worksheet.row_dimensions[row].height = 45

        if product.url:
            product_cell = worksheet.cell(
                row=row,
                column=3,
            )
            product_cell.hyperlink = product.url
            product_cell.style = "Hyperlink"

        image_bytes = image_bytes_by_index.get(index)
        if image_bytes:
            worksheet.add_image(
                ExcelImage(BytesIO(image_bytes)),
                f"G{row}",
            )

    # --------------------------------------------------------
    # Preis-Spalte als Euro formatieren
    # --------------------------------------------------------

    for row in range(
        2,
        worksheet.max_row + 1,
    ):

        worksheet.cell(
            row=row,
            column=6,
        ).number_format = (
            '#,##0.00 "€"'
        )

    # --------------------------------------------------------
    # Autofilter aktivieren
    # --------------------------------------------------------

    worksheet.auto_filter.ref = (
        worksheet.dimensions
    )

    # --------------------------------------------------------
    # Erste Zeile fixieren
    # --------------------------------------------------------

    worksheet.freeze_panes = "A2"

    # --------------------------------------------------------
    # Spaltenbreiten
    # --------------------------------------------------------

    widths = {
        "A": 8,
        "B": 15,
        "C": 55,
        "D": 20,
        "E": 20,
        "F": 14,
        "G": 12,
    }

    for column, width in widths.items():

        worksheet.column_dimensions[
            column
        ].width = width

    # --------------------------------------------------------
    # Rahmen für die Tabelle
    # --------------------------------------------------------

    thin = Side(
        style="thin",
        color="D9E1F2",
    )

    border = Border(
        bottom=thin
    )

    for row in worksheet.iter_rows():

        for cell in row:

            cell.border = border
            cell.alignment = Alignment(
                vertical="top"
            )

    # --------------------------------------------------------
    # Datei speichern
    # --------------------------------------------------------

    workbook.save(
        output_path
    )

    return output_path


# ============================================================
# AUSGABE
#
# Erst hier bekommt der Benutzer das Ergebnis.
# ============================================================

def print_results(
    products: list[Product],
    query: str,
):

    print()
    print(
        "=" * 110
    )

    print(
        f"GESAMTERGEBNIS: {query}"
    )

    print(
        "=" * 110
    )

    if not products:

        print()
        print(
            "Keine Produkte gefunden."
        )

        return

    print()

    print(
        f"{'#':>3}  "
        f"{'SHOP':<12} "
        f"{'PRODUKT':<48} "
        f"{'ARTIKELNUMMER':<16} "
        f"{'STK / VERPACKUNG':<20} "
        f"{'PREIS':>10} "
        f"{'SCORE':>7}"
    )

    print(
        "-" * 130
    )

    for index, product in enumerate(
        products,
        start=1,
    ):

        title = product.title

        if len(title) > 48:

            title = (
                title[:45]
                + "..."
            )

        article = (
            product.article_number
            or "-"
        )

        if len(article) > 16:

            article = article[:16]

        quantity = extract_piece_or_pack_count(
            product.quantities,
            product.title,
        )

        if len(quantity) > 20:

            quantity = quantity[:20]

        price = (
            f"{product.price:.2f} €"
            if product.price is not None
            else "-"
        )

        print(
            f"{index:>3}  "
            f"{product.shop[:12]:<12} "
            f"{title:<48} "
            f"{article:<16} "
            f"{quantity:<20} "
            f"{price:>10} "
            f"{product.score:>7.0f}"
        )

        # ----------------------------------------------------
        # URL direkt unter dem Artikel
        # ----------------------------------------------------

        if product.url:

            print(
                f"     URL: {product.url}"
            )

        if product.image_url:

            print(
                f"     Bild: {product.image_url}"
            )

        # ----------------------------------------------------
        # Trennlinie nach JEDEM Artikel
        # ----------------------------------------------------

        print(
            "_" * 110
        )

    print()

    print(
        f"{len(products)} "
        f"eindeutige Produkte"
    )


# ============================================================
# SHOP-STATISTIK
# ============================================================

def print_shop_statistics(
    products: list[Product],
):

    counts = {}

    for product in products:

        counts[product.shop] = (
            counts.get(
                product.shop,
                0,
            )
            + 1
        )

    print()
    print(
        "=" * 70
    )

    print(
        "TREFFER NACH SHOP"
    )

    print(
        "=" * 70
    )

    for shop, count in sorted(
        counts.items()
    ):

        print(
            f"{shop:<20} "
            f"{count:>4}"
        )


# ============================================================
# LAUFZEITSTATISTIK
# ============================================================

def print_timing_summary(
    total_time: float,
    shop_timings: dict[str, float] | None = None,
    phase_timings: dict[str, float] | None = None,
):

    print()
    print(
        "=" * 70
    )

    print(
        "LAUFZEIT"
    )

    print(
        "=" * 70
    )

    print(
        f"Gesamtzeit: "
        f"{total_time:.2f} Sekunden"
    )

    if phase_timings:
        print()
        print("Phasen:")
        for phase, duration in phase_timings.items():
            print(f"  {phase}: {duration:.2f} Sekunden")

    if shop_timings:
        print()
        print("Shops:")
        for shop, duration in sorted(
            shop_timings.items(),
            key=lambda item: (-item[1], item[0]),
        ):
            print(f"  {shop}: {duration:.2f} Sekunden")
