#!/usr/bin/env python3

from __future__ import annotations

import logging
import os
import re
import sys
import time
from copy import deepcopy
from pathlib import Path
from typing import Any
from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
)
from urllib.parse import unquote

# ============================================================
# VIRTUELLE UMGEBUNG
# ============================================================

PROJECT_DIR = Path(__file__).resolve().parent
VENV_DIR = PROJECT_DIR / ".venv"
VENV_PYTHON = VENV_DIR / "bin" / "python"


def ensure_venv():
    """
    Startet das Programm automatisch mit .venv/bin/python.
    """

    expected_prefix = str(
        VENV_DIR.resolve()
    )

    current_prefix = str(
        Path(
            sys.prefix
        ).resolve()
    )

    if current_prefix == expected_prefix:
        return

    if not VENV_PYTHON.exists():

        print()
        print(
            "[FEHLER] Virtuelle Umgebung nicht gefunden:"
        )
        print(
            f"         {VENV_DIR}"
        )
        print()
        print(
            "Bitte einmal erstellen mit:"
        )
        print()
        print(
            f"  python3 -m venv {VENV_DIR}"
        )
        print(
            f"  {VENV_PYTHON} -m pip install -r requirements.txt"
        )
        print()

        sys.exit(1)

    os.execv(
        str(
            VENV_PYTHON
        ),
        [
            str(
                VENV_PYTHON
            ),
            str(
                Path(__file__).resolve()
            ),
            *sys.argv[1:],
        ],
    )


if __name__ == "__main__":
    ensure_venv()


from presentation import (
    export_to_excel,
    print_results,
    print_shop_statistics,
    print_timing_summary,
)
from text_utils import clean_text


# ============================================================
# IMPORTS
# ============================================================

from models import Product

from scrapers.boesner import (
    BoesnerScraper,
)

from scrapers.ikv import (
    IKVScraper,
)

from scrapers import buttinette
from scrapers import opitec
from scrapers import vbs
from scrapers import winkler


logger = logging.getLogger(__name__)


# ============================================================
# TEXT-HILFEN
# ============================================================

def normalize_text(
    value: Any,
) -> str:

    text = clean_text(
        value
    ).lower()

    replacements = {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    }

    for old, new in replacements.items():

        text = text.replace(
            old,
            new,
        )

    text = re.sub(
        r"[^a-z0-9]+",
        " ",
        text,
    )

    return re.sub(
        r"\s+",
        " ",
        text,
    ).strip()


def query_words(
    query: str,
) -> list[str]:

    normalized = normalize_text(
        query
    )

    words = []

    for word in normalized.split():

        if len(word) < 3:
            continue

        if word not in words:
            words.append(word)

    return words


def extract_dimensions(
    value: str,
) -> list[tuple[float, float]]:
    text = unquote(clean_text(value)).lower().replace("×", "x")
    pattern = re.compile(
        r"(?<!\d)"
        r"(\d+(?:[.,]\d+)?)\s*(mm|cm)?\s*x\s*"
        r"(\d+(?:[.,]\d+)?)\s*(mm|cm)?"
        r"(?![a-z])"
    )
    dimensions = []

    for match in pattern.finditer(text):
        first = float(match.group(1).replace(",", "."))
        second = float(match.group(3).replace(",", "."))
        first_unit = match.group(2) or match.group(4) or "cm"
        second_unit = match.group(4) or match.group(2) or "cm"

        if first_unit == "cm":
            first *= 10
        if second_unit == "cm":
            second *= 10

        dimensions.append((first, second))

    return dimensions


def quantity_key(
    value: str,
) -> tuple[float, str] | None:

    match = re.search(
        r"\b(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l)\b",
        clean_text(value),
        re.I,
    )

    if not match:
        return None

    amount = float(
        match.group(1).replace(",", ".")
    )
    unit = match.group(2).lower()

    if unit in {"kg", "l"}:
        amount *= 1000
        unit = "g" if unit == "kg" else "ml"

    return round(amount, 6), unit


def matches_acrylic_quantity_query(
    product: Product,
    query: str,
    *,
    normalized_query: str | None = None,
    normalized_title: str | None = None,
) -> bool:

    if normalized_query is None:
        normalized_query = normalize_text(query)
    requested_quantity = quantity_key(query)

    if (
        requested_quantity is None
        or not (
            "acryl" in normalized_query
            or "acrylic" in normalized_query
        )
    ):
        # Kein Acryl-Mengen-Query -> Produkt NICHT filtern
        return False

    title = (
        normalized_title
        if normalized_title is not None
        else normalize_text(product.title)
    )
    is_acrylic_paint = (
        "acrylfarbe" in title
        or "acrylfarben" in title
        or "acrylic liquid" in title
        or "triton acrylic" in title
        or "acrylic paint" in title
        or (
            "acrylic" in title
            and any(
                word in title
                for word in ("artist", "paint", "liquid")
            )
            and not any(
                word in title
                for word in (
                    "marker",
                    "medium",
                    "spray",
                    "pouring",
                    "binder",
                    "tinte",
                    "glazing",
                    "refill",
                    "tip",
                )
            )
        )
    )

    if not is_acrylic_paint:
        return False

    requested_bundle = bool(
        re.search(
            r"\b(set|powerpack|powerset|pack)\b",
            normalized_query,
        )
    )
    is_bundle = bool(
        re.search(
            r"\b(set|powerpack|powerset|pack)\b",
            title,
        )
    )

    if is_bundle and not requested_bundle:
        return False

    product_text = " ".join(
        [
            product.title,
            *(str(quantity) for quantity in product.quantities),
        ]
    )

    return any(
        quantity_key(match.group(0)) == requested_quantity
        for match in re.finditer(
            r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|ml|l)\b",
            product_text,
            re.I,
        )
    )


# ============================================================
# PRODUKT-HILFSFUNKTIONEN
# ============================================================

def get_value(
    product: Any,
    *names,
    default=None,
):

    if isinstance(
        product,
        dict,
    ):

        for name in names:

            if name in product:

                value = product.get(
                    name
                )

                if value is not None:
                    return value

        return default

    for name in names:

        if hasattr(
            product,
            name,
        ):

            value = getattr(
                product,
                name,
            )

            if value is not None:
                return value

    return default


def get_title(
    product: Any,
) -> str:

    return clean_text(
        get_value(
            product,
            "title",
            "name",
            "product_name",
            default="",
        )
    )


def get_url(
    product: Any,
) -> str:

    return clean_text(
        get_value(
            product,
            "url",
            "link",
            "product_url",
            default="",
        )
    )


def get_article(
    product: Any,
) -> str:

    return clean_text(
        get_value(
            product,
            "article_number",
            "article",
            "article_no",
            "article_nr",
            "artikelnummer",
            "artikel_nr",
            "sku",
            "product_id",
            "id",
            "article_id",
            default="",
        )
    )


def get_price(
    product: Any,
):

    value = get_value(
        product,
        "price",
        "preis",
        default=None,
    )

    if value is None:
        return None

    if isinstance(
        value,
        (int, float),
    ):

        return float(
            value
        )

    text = clean_text(
        value
    )

    match = re.search(
        r"(\d+(?:[.,]\d{1,2})?)",
        text,
    )

    if not match:
        return None

    try:

        return float(
            match.group(1).replace(
                ",",
                ".",
            )
        )

    except ValueError:

        return None


def get_shop(
    product: Any,
    fallback: str,
) -> str:

    return clean_text(
        get_value(
            product,
            "shop",
            "store",
            default=fallback,
        )
    ) or fallback


def get_color(
    product: Any,
) -> str:

    return clean_text(
        get_value(
            product,
            "color",
            "farbe",
            "selected_variant",
            "variant",
            default="",
        )
    )


def get_quantities(
    product: Any,
) -> list[str]:

    value = get_value(
        product,
        "quantities",
        "quantity",
        "menge",
        "unit",
        default=[],
    )

    if value is None:
        return []

    if isinstance(
        value,
        (list, tuple, set),
    ):

        return [
            clean_text(item)
            for item in value
            if clean_text(item)
        ]

    text = clean_text(
        value
    )

    return (
        [text]
        if text
        else []
    )


def get_extra_text(
    product: Any,
) -> str:

    values = []

    for name in (
        "text",
        "body",
        "full_text",
        "description",
        "category",
        "brand",
        "color",
        "variant",
        "selected_variant",
    ):

        value = get_value(
            product,
            name,
            default="",
        )

        if value:
            values.append(
                clean_text(
                    value
                )
            )

    quantities = get_quantities(
        product
    )

    values.extend(
        quantities
    )

    return " ".join(
        values
    )


# ============================================================
# NORMALISIERUNG
# ============================================================

def normalize_product(
    product: Any,
    fallback_shop: str,
) -> Product | None:

    if isinstance(
        product,
        Product,
    ):

        if not product.shop:
            product.shop = fallback_shop

        return product

    if isinstance(
        product,
        dict,
    ):

        title = get_title(
            product
        )

        url = get_url(
            product
        )

        if not title and not url:
            return None

        return Product(
            shop=get_shop(
                product,
                fallback_shop,
            ),
            title=(
                title
                or "Unbekanntes Produkt"
            ),
            url=url,
            image_url=(
                clean_text(
                    get_value(
                        product,
                        "image_url",
                        "image",
                        "product_image_url",
                        "imageUrl",
                        default="",
                    )
                )
                or None
            ),
            article_number=(
                get_article(product)
                or None
            ),
            price=get_price(
                product
            ),
            brand=(
                clean_text(
                    get_value(
                        product,
                        "brand",
                        "marke",
                        default="",
                    )
                )
                or None
            ),
            color=(
                get_color(product)
                or None
            ),
            quantities=get_quantities(
                product
            ),
            category=(
                clean_text(
                    get_value(
                        product,
                        "category",
                    )
                )
                or None
            ),
        )

    # --------------------------------------------------------
    # BUTTINETTE ALTES TUPLE-FORMAT
    #
    # (price, name, quantity, status, image, url)
    # --------------------------------------------------------

    if isinstance(
        product,
        tuple,
    ):

        if len(product) >= 6:

            price = product[0]
            title = product[1]
            quantity = product[2]
            image_url = product[4]
            url = product[5]

            return Product(
                shop=fallback_shop,
                title=(
                    clean_text(title)
                    or "Unbekanntes Produkt"
                ),
                url=clean_text(
                    url
                ),
                image_url=(
                    clean_text(image_url)
                    or None
                ),
                price=get_price(
                    {
                        "price": price
                    }
                ),
                quantities=(
                    [
                        clean_text(
                            quantity
                        )
                    ]
                    if clean_text(
                        quantity
                    )
                    else []
                ),
            )

    return None


# ============================================================
# RANKING
# ============================================================

IRRELEVANT_WORDS = {
    "keilrahmen",
    "pinsel",
    "pinseldose",
    "schere",
    "papier",
    "karton",
    "perlen",
    "stempel",
    "modellierwerkzeug",
    "marker",
}


def score_product(
    product: Product,
    query: str,
    *,
    words: list[str] | None = None,
    normalized_query: str | None = None,
    normalized_title: str | None = None,
    normalized_color: str | None = None,
    normalized_extra: str | None = None,
) -> tuple[float, list[str]]:

    if words is None:
        words = query_words(query)

    title = (
        normalized_title
        if normalized_title is not None
        else normalize_text(product.title)
    )

    color = (
        normalized_color
        if normalized_color is not None
        else normalize_text(product.color or "")
    )

    extra = (
        normalized_extra
        if normalized_extra is not None
        else normalize_text(get_extra_text(product))
    )

    full_text = (
        title
        + " "
        + extra
    )

    score = 0.0
    details = []

    matched_words = 0

    # --------------------------------------------------------
    # GRUNDLEGENDE SUCHWORT-TREFFER
    # --------------------------------------------------------

    for word in words:

        if word in title:

            score += 140
            matched_words += 1

            details.append(
                f"+140 {word}"
            )

        elif word in extra:

            score += 70
            matched_words += 1

            details.append(
                f"+70 {word}"
            )

    # --------------------------------------------------------
    # ALLE SUCHWÖRTER VORHANDEN
    # --------------------------------------------------------

    if (
        words
        and matched_words == len(words)
    ):

        score += 300

        details.append(
            "+300 vollständige Suchanfrage"
        )

    # --------------------------------------------------------
    # FARBE
    # --------------------------------------------------------

    color_words = {
        "weiss",
        "white",
        "schwarz",
        "black",
        "rot",
        "blau",
        "gruen",
        "green",
        "gelb",
        "yellow",
        "orange",
        "violett",
        "lila",
        "braun",
        "rosa",
        "pink",
    }

    requested_colors = [
        word
        for word in words
        if word in color_words
    ]

    for requested_color in requested_colors:

        if requested_color in color:

            score += 1000

            details.append(
                f"+1000 exakte Farbe {requested_color}"
            )

        elif requested_color in title:

            score += 1200

            details.append(
                f"+1200 Farbe {requested_color} im Titel"
            )

        elif requested_color in extra:

            score += 250

            details.append(
                f"+250 Farbe {requested_color}"
            )

        else:

            score -= 350

            details.append(
                f"-350 Farbe {requested_color} fehlt"
            )

    # ========================================================
    # PRODUKTTYP: ACRYLFARBE
    # ========================================================

    query_lower = (
        normalized_query
        if normalized_query is not None
        else normalize_text(query)
    )

    acrylic_query = (
        "acryl" in query_lower
        or "acrylfarbe" in query_lower
        or "acrylic" in query_lower
    )

    if acrylic_query:

        if (
            "acrylfarbe" in title
            or "acrylfarben" in title
        ):

            score += 500

            details.append(
                "+500 Acrylfarbe im Titel"
            )

        elif (
            "acrylic liquid" in title
        ):

            score += 700

            details.append(
                "+700 Acrylic Liquid"
            )

        elif (
            "acrylic" in title
            and "marker" not in title
            and "maker" not in title
        ):

            score += 250

            details.append(
                "+250 Acrylic"
            )

        if (
            "acrylfarbe" in title
            or "acrylic liquid" in title
        ):

            score += 250

            details.append(
                "+250 bevorzugte Acrylfarbe"
            )

        is_marker_product = (
            "marker" in title
            or "maker edge" in title
            or (
                "maker" in title
                and "edge" in title
            )
        )

        if is_marker_product:

            score -= 2200

            details.append(
                "-2200 Marker/Maker-Produkt"
            )

        if "powerpack" in title:

            score -= 400

            details.append(
                "-400 Powerpack"
            )

        if re.search(
            r"\bset\b",
            title,
        ):

            score -= 150

            details.append(
                "-150 Set"
            )

    # ========================================================
    # FIMO
    # ========================================================

    if "fimo" in query_lower:

        if re.search(
            r"\bfimo\b",
            title,
        ):

            score += 500

            details.append(
                "+500 FIMO"
            )

        else:

            score -= 600

            details.append(
                "-600 kein FIMO"
            )

    # ========================================================
    # IRRELEVANTE PRODUKTTYPEN
    # ========================================================

    for word in IRRELEVANT_WORDS:

        if word == "marker":
            continue

        if word in title and word not in words:

            score -= 800

            details.append(
                f"-800 {word}"
            )

    # ========================================================
    # KREUL
    # ========================================================

    if "kreul" in query_lower:

        if "kreul" in title:

            score += 350

            details.append(
                "+350 KREUL im Titel"
            )

        elif "kreul" in extra:

            score += 150

            details.append(
                "+150 KREUL Zusatzdaten"
            )

    # ========================================================
    # TRITON
    # ========================================================

    if "triton" in query_lower:

        if re.search(
            r"\btriton\b",
            title,
        ):

            score += 180

            details.append(
                "+180 Triton im Titel"
            )

        elif "triton" in extra:

            score += 80

            details.append(
                "+80 Triton Zusatzdaten"
            )

    # ========================================================
    # MENGEN
    # ========================================================

    requested_quantities = re.findall(
        r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l)\b",
        query_lower,
    )

    for quantity in requested_quantities:

        quantity = normalize_text(
            quantity
        )

        if quantity in full_text:

            score += 250

            details.append(
                f"+250 Menge {quantity}"
            )

    # ========================================================
    # QUALITÄTSBONUS
    # ========================================================

    important_title_words = [
        word
        for word in (
            "acryl",
            "acrylfarbe",
            "acrylic",
            "triton",
            "kreul",
        )
        if word in query_lower
    ]

    important_matches = 0

    for word in important_title_words:

        if word in title:

            important_matches += 1

    if important_matches >= 2:

        bonus = (
            important_matches
            * 90
        )

        score += bonus

        details.append(
            f"+{bonus} wichtige Begriffe im Titel"
        )

    # ========================================================
    # EINZELPRODUKT-BONUS
    # ========================================================

    if acrylic_query:

        is_real_acrylic = (
            "acrylfarbe" in title
            or "acrylic liquid" in title
        )

        is_marker = (
            "marker" in title
            or "maker edge" in title
            or (
                "maker" in title
                and "edge" in title
            )
        )

        is_set = bool(
            re.search(
                r"\bset\b",
                title,
            )
        )

        is_powerpack = (
            "powerpack" in title
        )

        if is_real_acrylic and not is_marker:

            score += 250

            details.append(
                "+250 echtes Acrylfarben-Produkt"
            )

        if (
            is_real_acrylic
            and not is_set
            and not is_powerpack
        ):

            score += 200

            details.append(
                "+200 Einzelprodukt"
            )

    # ========================================================
    # EXAKTE PRODUKTFORM
    # ========================================================

    if acrylic_query:

        is_liquid = (
            "acrylic liquid" in title
        )

        is_acrylfarbe = (
            "acrylfarbe" in title
        )

        is_marker = (
            "marker" in title
            or "maker edge" in title
            or (
                "maker" in title
                and "edge" in title
            )
        )

        is_set = bool(
            re.search(
                r"\bset\b",
                title,
            )
        )

        is_powerpack = (
            "powerpack" in title
        )

        requested_color_in_title = any(
            color_word in title
            for color_word in requested_colors
        )

        if (
            (is_liquid or is_acrylfarbe)
            and not is_marker
            and not is_set
            and not is_powerpack
        ):

            score += 500

            details.append(
                "+500 ideales Einzel-Farbprodukt"
            )

        if (
            requested_color_in_title
            and (is_liquid or is_acrylfarbe)
            and not is_marker
        ):

            score += 1000

            details.append(
                "+1000 exakte Farbe + echtes Acrylfarben-Produkt"
            )

    # ========================================================
    # ENDGÜLTIGER NEGATIVBONUS
    # ========================================================

    if acrylic_query:

        is_marker = (
            "marker" in title
            or "maker edge" in title
            or (
                "maker" in title
                and "edge" in title
            )
        )

        if is_marker:

            score -= 1000

            details.append(
                "-1000 falscher Produkttyp"
            )

        if "powerpack" in title:

            score -= 300

            details.append(
                "-300 Powerpack-Endabwertung"
            )

    return (
        score,
        details,
    )


# ============================================================
# DOPPELTE PRODUKTE
# ============================================================

def _price_value(product: Product) -> float:
    try:
        return float(product.price)
    except (TypeError, ValueError):
        return float("inf")


def deduplicate_products(
    products: list[Product],
) -> list[Product]:

    # Pro Schlüssel (Shop + Artikel bzw. URL) die GÜNSTIGSTE Variante behalten.
    # Verhindert, dass bei Produkten mit vielen Varianten (z. B. VBS
    # "Keilrahmen Leinen" mit 20 Größen) eine zufällige Variante übrig bleibt.
    best: dict[tuple, Product] = {}
    order: list[tuple] = []

    for product in products:
        shop = normalize_text(product.shop)
        article = normalize_text(product.article_number or "")
        title = normalize_text(product.title)
        full_url = clean_text(product.url or "").lower().rstrip("/")

        if article:
            key = (shop, article)
        elif full_url:
            key = (shop, title, full_url)
        else:
            key = (shop, title)

        if key not in best:
            best[key] = product
            order.append(key)
        elif _price_value(product) < _price_value(best[key]):
            best[key] = product

    return [best[key] for key in order]


# ============================================================
# SHOP-SUCHE
# ============================================================

def search_boesner(
    query: str,
) -> list[Product]:

    try:

        raw = BoesnerScraper().search(
            query
        )

    except Exception:
        logger.exception("Boesner-Suche fehlgeschlagen (Suchbegriff: %r)", query)
        return []

    results = []

    for item in raw or []:

        if hasattr(item, "variants") and item.variants:

            for variant in item.variants:

                title = item.name

                if (
                    variant.name
                    and variant.name.strip().casefold() not in title.casefold()
                ):
                    title = f"{title} - {variant.name}"

                quantities = [variant.amount] if variant.amount else []

                product = Product(
                    shop="Boesner",
                    title=title,
                    url=variant.url,
                    image_url=variant.image_url or getattr(item, "image_url", None),
                    article_number=variant.order_number or variant.sku,
                    price=variant.price,
                    color=variant.name,
                    quantities=quantities,
                )

                results.append(product)

        else:

            product = normalize_product(
                item,
                "Boesner",
            )

            if product:
                results.append(product)

    return results


def search_ikv(
    query: str,
) -> list[Product]:

    try:

        scraper = IKVScraper()

        raw = scraper.search(
            query
        )

    except Exception:
        logger.exception("IKV-Suche fehlgeschlagen (Suchbegriff: %r)", query)
        return []

    results = []

    def expand_item(item):
        product = normalize_product(
            item,
            "IKV",
        )

        if not product:
            return []

        try:
            variants = scraper.expand_color_variants(product, query)
        except Exception:
            logger.exception(
                "IKV-Farbvarianten konnten nicht ausgewertet werden "
                "(Suchbegriff: %r, URL: %r)",
                query,
                product.url,
            )
            variants = []
        return variants or [product]

    raw_products = raw or []
    workers = min(6, len(raw_products))
    with ThreadPoolExecutor(max_workers=workers or 1) as executor:
        for product_list in executor.map(expand_item, raw_products):
            results.extend(product_list)

    return results


def search_buttinette(
    query: str,
) -> list[Product]:

    # Buttinette-Artikelnummern mit "99."-Prefix: Prefix entfernen für Suche
    search_query = (query or "").strip()
    if search_query.startswith("99.") and len(search_query) >= 6:
        search_query = search_query[3:].lstrip(".")
    elif search_query.startswith("99") and len(search_query) >= 8 and "." not in search_query:
        search_query = search_query[2:]

    try:

        raw = (
            buttinette
            .buttinette_produktdaten(
                search_query,
                alle_ergebnisse=True,
            )
        )

    except Exception:
        logger.exception("Buttinette-Suche fehlgeschlagen (Suchbegriff: %r)", query)
        return []

    results = []

    if isinstance(raw, tuple):
        raw_products = [raw] if len(raw) >= 4 and raw[3] == "OK" else []
    elif isinstance(raw, list):
        raw_products = [
            item
            for item in raw
            if not isinstance(item, tuple)
            or (len(item) >= 4 and item[3] == "OK")
        ]
    else:
        raw_products = []

    def process_item(item):
        product = normalize_product(
            item,
            "Buttinette",
        )

        if not product:
            return []

        if product.article_number:
            product.article_number = buttinette.artikelnummer_formatieren(
                product.article_number
            )

        if not product.article_number and product.url:
            product.article_number = buttinette.artikelnummer_formatieren(
                buttinette.produkt_id_from_url(
                    product.url
                )
            )

        try:
            variants = buttinette.buttinette_farbvarianten(
                product.url or "",
                query,
                product.title,
            ) if product.url else []
        except (RuntimeError, ValueError) as exc:
            logger.error(
                "Buttinette-Farbvarianten konnten nicht ausgewertet werden "
                "(Suchbegriff: %r): %s",
                query,
                exc,
            )
            variants = []

        if variants:
            result_list = []
            for variant in variants:
                normalized = normalize_product(variant, "Buttinette")
                if normalized and normalized.article_number:
                    normalized.article_number = buttinette.artikelnummer_formatieren(
                        normalized.article_number
                    )
                if normalized:
                    result_list.append(normalized)
            return result_list

        return [product]

    workers = min(4, len(raw_products)) if raw_products else 1
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for product_list in executor.map(process_item, raw_products):
            results.extend(product_list)

    return results


def search_opitec(
    query: str,
) -> list[Product]:

    try:

        raw = opitec.search(
            query
        )

    except Exception:
        logger.exception("Opitec-Suche fehlgeschlagen (Suchbegriff: %r)", query)
        return []

    results = []
    words = query_words(query)

    def process_item(item):
        product = normalize_product(
            item,
            "Opitec",
        )

        if not product:
            return []

        if (
            len(words) == 1
            and quantity_key(query) is None
            and words[0] in normalize_text(product.title)
        ):
            try:
                variants = opitec.expand_product_group_variants(
                    product,
                    query,
                )
            except Exception:
                logger.exception(
                    "OPITEC-Produktvarianten konnten nicht ausgewertet werden "
                    "(Suchbegriff: %r, URL: %r)",
                    query,
                    product.url,
                )
                variants = []

            if variants:
                return variants

        try:
            variants = opitec.expand_color_variants(
                product,
                query,
            )
        except Exception:
            logger.exception(
                "OPITEC-Farbvarianten konnten nicht ausgewertet werden "
                "(Suchbegriff: %r, URL: %r)",
                query,
                product.url,
            )
            variants = []

        return variants or [product]

    raw_products = raw or []
    workers = min(6, len(raw_products)) if raw_products else 1

    with ThreadPoolExecutor(max_workers=workers) as executor:
        for product_list in executor.map(process_item, raw_products):
            results.extend(product_list)

    return results


def search_vbs(
    query: str,
) -> list[Product]:

    search_function = getattr(
        vbs,
        "search",
        None,
    )

    if not callable(
        search_function
    ):
        return []

    try:

        raw = search_function(
            query
        )

    except Exception:
        logger.exception("VBS-Suche fehlgeschlagen (Suchbegriff: %r)", query)
        return []

    results = []

    for item in raw or []:

        product = normalize_product(
            item,
            "VBS",
        )

        if product:
            results.append(
                product
            )

    return results


def search_winkler(
    query: str,
) -> list[Product]:

    search_function = None

    for name in (
        "search",
        "winkler_suchen",
        "search_winkler",
    ):

        candidate = getattr(
            winkler,
            name,
            None,
        )

        if callable(
            candidate
        ):

            search_function = candidate
            break

    if search_function is None:
        return []

    try:

        raw = search_function(
            query
        )

    except Exception:
        logger.exception("Winkler-Suche fehlgeschlagen (Suchbegriff: %r)", query)
        return []

    results = []

    if isinstance(
        raw,
        list,
    ):

        for item in raw:

            candidate = item

            if (
                isinstance(
                    item,
                    tuple,
                )
                and len(item) == 2
                and isinstance(
                    item[0],
                    (int, float),
                )
            ):

                candidate = item[1]

            product = normalize_product(
                candidate,
                "Winkler",
            )

            if product:
                results.append(
                    product
                )

    return results


# ============================================================
# SHOP-ÜBERSICHT
# ============================================================

SHOP_SEARCHES = [
    ("BOESNER", search_boesner),
    ("BUTTINETTE", search_buttinette),
    ("IKV", search_ikv),
    ("OPITEC", search_opitec),
    ("VBS", search_vbs),
    ("WINKLER", search_winkler),
]


SEARCH_CACHE_TTL_SECONDS = 300
SEARCH_CACHE_MAX_ENTRIES = 20
_SEARCH_CACHE: dict[str, tuple[float, list[Product]]] = {}
SHOP_SEARCH_TIMINGS: dict[str, float] = {}
SEARCH_PHASE_TIMINGS: dict[str, float] = {}


def clear_search_cache() -> None:
    _SEARCH_CACHE.clear()


# ============================================================
# PARALLELE SHOP-SUCHE
#
# WICHTIG:
# Hier erfolgt KEINE Konsolenausgabe.
# Der Benutzer bekommt erst am Ende das Ergebnis.
# ============================================================

def search_all_shops(
    query: str,
) -> list[Product]:

    cache_key = normalize_text(query)
    now = time.monotonic()
    SHOP_SEARCH_TIMINGS.clear()

    cached = _SEARCH_CACHE.get(cache_key)
    if cached:
        cached_at, cached_products = cached
        if now - cached_at < SEARCH_CACHE_TTL_SECONDS:
            SHOP_SEARCH_TIMINGS["Cache"] = 0.0
            return deepcopy(cached_products)
        _SEARCH_CACHE.pop(cache_key, None)

    results_by_shop = {}

    max_workers = min(
        6,
        len(SHOP_SEARCHES),
    )

    with ThreadPoolExecutor(
        max_workers=max_workers
    ) as executor:

        futures = {}

        for shop_name, function in SHOP_SEARCHES:

            submitted_at = time.perf_counter()
            future = executor.submit(
                function,
                query,
            )

            futures[future] = (shop_name, submitted_at)

        for future in as_completed(
            futures
        ):

            shop_name, submitted_at = futures[future]

            try:

                products = future.result()

            except Exception:

                logger.exception(
                    "Fehler beim Verarbeiten der Suchergebnisse von %s",
                    shop_name,
                )
                products = []

            SHOP_SEARCH_TIMINGS[shop_name] = (
                time.perf_counter() - submitted_at
            )
            results_by_shop[
                shop_name
            ] = products

    all_products = []

    for shop_name, _ in SHOP_SEARCHES:

        products = results_by_shop.get(
            shop_name,
            [],
        )

        all_products.extend(
            products
        )

    if cache_key:
        if len(_SEARCH_CACHE) >= SEARCH_CACHE_MAX_ENTRIES:
            oldest_key = min(
                _SEARCH_CACHE,
                key=lambda key: _SEARCH_CACHE[key][0],
            )
            _SEARCH_CACHE.pop(oldest_key, None)
        _SEARCH_CACHE[cache_key] = (time.monotonic(), deepcopy(all_products))

    return all_products


# ============================================================
# RANKING
# ============================================================

def rank_products(
    products: list[Product],
    query: str,
) -> list[Product]:
    words = query_words(query)
    normalized_query = normalize_text(query)
    is_article_query = bool(
        re.fullmatch(r"(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9\-]{3,}", (query or "").strip())
    )
    requested_dimensions = extract_dimensions(query)
    prepared_text: dict[int, tuple[str, str, str]] = {}

    for product in products:
        normalized_title = normalize_text(product.title)
        normalized_color = normalize_text(product.color or "")
        normalized_extra = normalize_text(get_extra_text(product))
        prepared_text[id(product)] = (
            normalized_title,
            normalized_color,
            normalized_extra,
        )

        score, details = score_product(
            product,
            query,
            words=words,
            normalized_query=normalized_query,
            normalized_title=normalized_title,
            normalized_color=normalized_color,
            normalized_extra=normalized_extra,
        )

        product.score = score

        if is_article_query:
            art = (getattr(product, "article_number", "") or "").strip()
            q = (query or "").strip()
            if art == q:
                product.score = 1000
            elif q and q in art:
                product.score = 500

        product.score_details = details

    products.sort(
        key=lambda product: (
            -product.score,
            product.price
            if product.price is not None
            else 999999,
            product.title.lower(),
        )
    )

    filtered = []

    for product in products:
        if not product.title.strip():
            continue

        normalized_title, _, normalized_extra = prepared_text[id(product)]
        product_text = f"{normalized_title} {normalized_extra}"
        if words and not is_article_query and not all(
            word in product_text
            for word in words
        ):
            continue

        if requested_dimensions:
            found_dimensions = extract_dimensions(product_text)
            if not all(
                any(
                    abs(requested[0] - found[0]) < 0.001
                    and abs(requested[1] - found[1]) < 0.001
                    for found in found_dimensions
                )
                for requested in requested_dimensions
            ):
                continue

        if (
            len(words) == 1
            and words[0] not in normalized_title
            and not is_article_query
        ):
            continue

        if (
            not is_article_query
            and matches_acrylic_quantity_query(
                product,
                query,
                normalized_query=normalized_query,
                normalized_title=normalized_title,
            )
        ):
            continue

        if (
            product.score <= 0
            and not product.url
            and not product.image_url
        ):
            continue

        filtered.append(product)

    return filtered


# ============================================================
# MAIN
# ============================================================

def main():

    total_start = time.perf_counter()

    # --------------------------------------------------------
    # Suchbegriff aus Kommandozeile oder Eingabe
    # --------------------------------------------------------

    if len(sys.argv) > 1:

        query = " ".join(
            sys.argv[1:]
        ).strip()

    else:

        query = input(
            "Suchbegriff: "
        ).strip()

    if not query:

        print(
            "[FEHLER] Kein Suchbegriff."
        )

        sys.exit(1)

    SEARCH_PHASE_TIMINGS.clear()

    # --------------------------------------------------------
    # ALLE SHOPS PARALLEL SUCHEN
    #
    # Währenddessen keine Statusmeldungen ausgeben.
    # --------------------------------------------------------

    phase_start = time.perf_counter()
    all_products = search_all_shops(
        query
    )
    SEARCH_PHASE_TIMINGS["Shop-Suche"] = (
        time.perf_counter() - phase_start
    )

    # --------------------------------------------------------
    # DOPPELTE PRODUKTE ENTFERNEN
    # --------------------------------------------------------

    phase_start = time.perf_counter()
    all_products = deduplicate_products(
        all_products
    )
    SEARCH_PHASE_TIMINGS["Duplikate entfernen"] = (
        time.perf_counter() - phase_start
    )

    # --------------------------------------------------------
    # PRODUKTE RANKEN
    # --------------------------------------------------------

    phase_start = time.perf_counter()
    all_products = rank_products(
        all_products,
        query,
    )
    SEARCH_PHASE_TIMINGS["Ranking und Filter"] = (
        time.perf_counter() - phase_start
    )

    # --------------------------------------------------------
    # ENDGÜLTIGE AUSGABE
    # --------------------------------------------------------

    print_results(
        all_products,
        query,
    )

    # --------------------------------------------------------
    # SHOP-STATISTIK
    # --------------------------------------------------------

    print_shop_statistics(
        all_products
    )

    # --------------------------------------------------------
    # EXCEL-DATEI ERSTELLEN
    # --------------------------------------------------------

    phase_start = time.perf_counter()
    excel_path = export_to_excel(
        all_products,
        query,
    )
    SEARCH_PHASE_TIMINGS["Excel-Export"] = (
        time.perf_counter() - phase_start
    )

    if excel_path:

        print()
        print(
            "=" * 70
        )

        print(
            "EXCEL-DATEI"
        )

        print(
            "=" * 70
        )

        print(
            f"Gespeichert: {excel_path}"
        )

    else:

        print()
        print(
            "[HINWEIS] Excel-Datei konnte nicht erstellt werden."
        )

        print(
            "Bitte ggf. openpyxl in der .venv installieren:"
        )

        print(
            f"{VENV_PYTHON} -m pip install openpyxl"
        )

    # --------------------------------------------------------
    # GESAMTZEIT
    # --------------------------------------------------------

    total_time = (
        time.perf_counter()
        - total_start
    )

    print_timing_summary(
        total_time,
        SHOP_SEARCH_TIMINGS,
        SEARCH_PHASE_TIMINGS,
    )


# ============================================================
# START
# ============================================================

if __name__ == "__main__":
    main()
