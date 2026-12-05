#!/usr/bin/env python3

from __future__ import annotations

import os
import logging
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright


# ============================================================
# PROJEKT-IMPORT
# ============================================================
#
# Die Datei liegt in:
#
# Suchmaschine/
# ├── models.py
# └── scrapers/
#     └── opitec.py
#
# Dadurch funktioniert auch:
#
# python3 scrapers/opitec.py "fimo weiß"
#
# ============================================================

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(
        os.path.abspath(__file__)
    )
)

if PROJECT_ROOT not in sys.path:
    sys.path.insert(
        0,
        PROJECT_ROOT,
    )

from models import Product


logger = logging.getLogger(__name__)


# ============================================================
# KONFIGURATION
# ============================================================

BASE_URL = "https://www.opitec.com"
SEARCH_URL = BASE_URL + "/de-de/search?search={}"

FAST_TIMEOUT = 15
FAST_MAX_PAGES = 2
FAST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0 Safari/537.36"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}


# ============================================================
# HILFSFUNKTIONEN
# ============================================================

def clean(value):
    """Whitespace vereinheitlichen."""

    if value is None:
        return ""

    return re.sub(
        r"\s+",
        " ",
        str(value),
    ).strip()


def price_to_float(value):
    """Preis wie '2,59 €' -> 2.59."""

    if not value:
        return None

    value = clean(value)

    match = re.search(
        r"(\d+(?:[.,]\d{1,2})?)\s*€?",
        value,
    )

    if not match:
        return None

    try:
        return float(
            match.group(1).replace(",", ".")
        )

    except ValueError:
        return None


def absolute_url(url):
    """Relative URL in absolute URL umwandeln."""

    if not url:
        return ""

    return urljoin(
        BASE_URL,
        url,
    )


def is_product_url(url):
    """
    Prüft, ob eine URL wahrscheinlich eine OPITEC-Produktseite ist.
    """

    if not url:
        return False

    url = absolute_url(url)

    if not url.startswith(BASE_URL + "/de-de/"):
        return False

    excluded_parts = [
        "/account/",
        "/checkout/",
        "/search",
        "/suggest",
        "/navigation/",
        "/werken-technik/",
        "/lernen-erforschen/",
        "/basteln-gestalten/",
        "/themenwelten/",
        "/service/",
        "/kontakt",
        "/impressum",
        "/datenschutz",
        "/agb",
        "/wishlist/",
        "/newsletter/",
    ]

    for part in excluded_parts:

        if part in url:
            return False

    return True


# ============================================================
# ARTIKELNUMMER
# ============================================================

def extract_article_number(text):
    """
    Erkennt z.B.:

        N°: 495700
        N°:495700
        Art.-Nr.: 495700
        Artikelnummer: 495700
    """

    if not text:
        return ""

    patterns = [
        r"N°\s*:?\s*([A-Za-z0-9._/-]+)",
        r"Art\.?\s*-?\s*Nr\.?\s*:?\s*([A-Za-z0-9._/-]+)",
        r"Artikelnummer\s*:?\s*([A-Za-z0-9._/-]+)",
        r"Artikel-Nr\.?\s*:?\s*([A-Za-z0-9._/-]+)",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            text,
            re.I,
        )

        if match:
            return match.group(1).strip()

    return ""


# ============================================================
# PREIS
# ============================================================

def extract_price(text):
    """
    Verkaufspreis aus einem Text extrahieren.

    Bevorzugt wird:
        Regulärer Preis: 2,59 €

    Dadurch wird nicht versehentlich der Kilopreis
    genommen.
    """

    if not text:
        return None

    patterns = [
        r"Regulärer\s+Preis\s*:?\s*(\d+(?:[.,]\d{1,2})?)\s*€",
        r"Preis\s*:?\s*(\d+(?:[.,]\d{1,2})?)\s*€",
        r"(\d+(?:[.,]\d{1,2})?)\s*€",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            text,
            re.I,
        )

        if match:

            try:

                return float(
                    match.group(1).replace(",", ".")
                )

            except ValueError:
                pass

    return None


# ============================================================
# KILOPREIS
# ============================================================

def extract_unit_price(text):
    """
    Erkennt z.B.:

        (45,44 € / 1 Kilogramm)

    Ergebnis:
        45.44
    """

    if not text:
        return None

    patterns = [
        r"\(\s*(\d+(?:[.,]\d{1,2})?)\s*€\s*/\s*1\s*Kilogramm",
        r"(\d+(?:[.,]\d{1,2})?)\s*€\s*/\s*1\s*Kilogramm",
        r"(\d+(?:[.,]\d{1,2})?)\s*€\s*/\s*kg",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            text,
            re.I,
        )

        if match:

            try:

                return float(
                    match.group(1).replace(",", ".")
                )

            except ValueError:
                pass

    return None


# ============================================================
# VARIANTEN
# ============================================================

def extract_variants(text):
    """
    Erkennt Informationen wie:

        Varianten verfügbar

    Gibt True zurück, wenn Varianten vorhanden sind.
    """

    if not text:
        return False

    return bool(
        re.search(
            r"\bVarianten\s+verfügbar\b",
            text,
            re.I,
        )
    )


# ============================================================
# VERFÜGBARKEIT
# ============================================================

def extract_availability(text):
    """
    Versucht die Verfügbarkeit sinnvoll zu bestimmen.

    Wichtig:
    'Varianten verfügbar' ist NICHT dasselbe wie
    Lagerbestand.

    Deshalb wird nur dann ein konkreter Status ausgegeben,
    wenn dieser im Text tatsächlich vorkommt.
    """

    if not text:
        return ""

    # --------------------------------------------------------
    # Bekannte positive OPITEC-Angaben
    # --------------------------------------------------------

    positive_patterns = [
        r"\bsofort\s+lieferbar\b",
        r"\blieferbar\b",
        r"\bauf\s+Lager\b",
        r"\bvorrätig\b",
        r"\bverfügbar\b",
    ]

    for pattern in positive_patterns:

        match = re.search(
            pattern,
            text,
            re.I,
        )

        if match:

            value = clean(
                match.group(0)
            )

            # "Varianten verfügbar" nicht als
            # Lagerverfügbarkeit interpretieren.
            if value.lower() == "verfügbar":
                continue

            return value

    # --------------------------------------------------------
    # Bekannte negative Angaben
    # --------------------------------------------------------

    negative_patterns = [
        r"\bnicht\s+lieferbar\b",
        r"\bausverkauft\b",
        r"\bnicht\s+verfügbar\b",
    ]

    for pattern in negative_patterns:

        match = re.search(
            pattern,
            text,
            re.I,
        )

        if match:
            return clean(
                match.group(0)
            )

    # --------------------------------------------------------
    # Keine sichere Information
    # --------------------------------------------------------

    return ""


# ============================================================
# PRODUKTNAME
# ============================================================

def extract_product_name(container, text):
    """Produktname möglichst zuverlässig bestimmen."""

    selectors = [
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        '[class*="title"]',
        '[class*="name"]',
        '[class*="product-name"]',
        '[data-testid*="title"]',
        '[data-testid*="name"]',
    ]

    # --------------------------------------------------------
    # Überschriften / Namensfelder
    # --------------------------------------------------------

    for selector in selectors:

        try:

            locator = container.locator(
                selector
            )

            for i in range(
                min(locator.count(), 10)
            ):

                candidate = clean(
                    locator.nth(i).inner_text()
                )

                if not candidate:
                    continue

                if candidate in {
                    "Varianten verfügbar",
                    "Zur Auswahl",
                    "In den Warenkorb",
                }:
                    continue

                if "N°:" in candidate:
                    continue

                if "€" in candidate:
                    continue

                return candidate

        except Exception:
            continue

    # --------------------------------------------------------
    # Produktlink
    # --------------------------------------------------------

    try:

        links = container.locator("a")

        for i in range(
            min(links.count(), 30)
        ):

            link = links.nth(i)

            try:
                href = link.get_attribute("href")

            except Exception:
                continue

            if not is_product_url(href):
                continue

            candidate = clean(
                link.inner_text()
            )

            if not candidate:
                continue

            if candidate in {
                "Zur Auswahl",
                "Varianten verfügbar",
                "In den Warenkorb",
            }:
                continue

            if "N°:" in candidate:
                continue

            if "€" in candidate:
                continue

            return candidate

    except Exception:
        pass

    # --------------------------------------------------------
    # Text-Fallback
    # --------------------------------------------------------

    lines = [
        clean(line)
        for line in text.splitlines()
        if clean(line)
    ]

    ignored = {
        "Varianten verfügbar",
        "Zur Auswahl",
        "In den Warenkorb",
        "Regulärer Preis:",
        "Preise inkl. MwSt. zzgl. Versandkosten",
    }

    for line in lines:

        if line in ignored:
            continue

        if "N°:" in line:
            continue

        if "€" in line:
            continue

        if re.match(
            r"^\d+(?:[.,]\d+)?\s*€",
            line,
        ):
            continue

        if len(line) < 3:
            continue

        return line

    return ""


# ============================================================
# BILD
# ============================================================

def find_image_url_by_article(image_urls, article_number):
    if not article_number:
        return ""

    article_number = str(article_number).strip().lower()

    for image_url in image_urls:
        if article_number in str(image_url).lower():
            return absolute_url(str(image_url).split()[0])

    return ""


def extract_image(container, article_number=None, page=None):
    """Produktbild aus dem Container auslesen."""

    try:

        images = container.locator("img")

        for i in range(
            min(images.count(), 10)
        ):

            img = images.nth(i)

            src = (
                img.get_attribute("src")
                or img.get_attribute("data-src")
                or img.get_attribute("data-lazy-src")
                or img.get_attribute("data-original")
                or img.get_attribute("srcset")
                or img.get_attribute("data-srcset")
            )

            if not src:
                continue

            # data-srcset kann mehrere Einträge enthalten.
            if "," in src:
                src = src.split(",")[0].strip()

            # srcset:
            # https://.../image.jpg 300w
            src = src.split(" ")[0]

            image = absolute_url(src)

            if image:
                return image

    except Exception:
        pass

    if page is not None and article_number:
        try:
            page_images = page.locator("img")
            image_urls = []

            for index in range(page_images.count()):
                img = page_images.nth(index)
                image_url = (
                    img.get_attribute("src")
                    or img.get_attribute("data-src")
                    or img.get_attribute("data-lazy-src")
                    or img.get_attribute("data-original")
                    or img.get_attribute("srcset")
                    or img.get_attribute("data-srcset")
                )
                if image_url:
                    image_urls.append(image_url)

            return find_image_url_by_article(
                image_urls,
                article_number,
            )
        except Exception:
            pass

    return ""


# ============================================================
# PRODUKT-CONTAINER FINDEN
# ============================================================

def find_product_containers(page):
    """
    OPITEC verwendet nicht zuverlässig eine feste
    Produktkarten-Klasse.

    Wir suchen deshalb nach Elementen mit N°:
    und gehen im DOM nach oben, bis ein sinnvoller
    Produktcontainer gefunden wird.
    """

    print()
    print("[INFO] Suche OPITEC-Produktbereiche...")

    try:

        article_nodes = page.locator(
            "text=/N°\\s*:/i"
        )

        count = article_nodes.count()

        print(
            f"[DEBUG] Elemente mit 'N°:' gefunden: {count}"
        )

        if count == 0:
            return []

        containers = []

        for i in range(count):

            node = article_nodes.nth(i)

            try:

                current = node

                for level in range(1, 9):

                    current = current.locator("..")

                    try:
                        text = clean(
                            current.inner_text()
                        )

                    except Exception:
                        continue

                    if not text:
                        continue

                    article_number = extract_article_number(
                        text
                    )

                    if not article_number:
                        continue

                    price = extract_price(
                        text
                    )

                    links = current.locator("a")

                    product_link_found = False

                    for link_index in range(
                        min(links.count(), 30)
                    ):

                        try:

                            href = links.nth(
                                link_index
                            ).get_attribute("href")

                        except Exception:
                            continue

                        if is_product_url(href):
                            product_link_found = True
                            break

                    if (
                        product_link_found
                        and price is not None
                    ):

                        containers.append(
                            current
                        )

                        break

            except Exception:
                continue

        # ----------------------------------------------------
        # Duplikate entfernen
        # ----------------------------------------------------

        unique = []
        seen = set()

        for container in containers:

            try:
                text = clean(
                    container.inner_text()
                )

            except Exception:
                continue

            article_number = extract_article_number(
                text
            )

            if not article_number:
                continue

            if article_number in seen:
                continue

            seen.add(article_number)
            unique.append(container)

        print(
            f"[INFO] {len(unique)} Produktbereiche erkannt."
        )

        return unique

    except Exception as exc:

        print(
            f"[ERROR] Produktbereiche: {exc}"
        )

        return []


# ============================================================
# PRODUKT AUS CONTAINER LESEN
# ============================================================

def parse_product_container(container, page=None):
    """Einen OPITEC-Produktbereich auslesen."""

    try:

        text = clean(
            container.inner_text()
        )

    except Exception:
        return None

    if not text:
        return None

    # --------------------------------------------------------
    # Artikelnummer
    # --------------------------------------------------------

    article_number = extract_article_number(
        text
    )

    if not article_number:
        return None

    # --------------------------------------------------------
    # Produktlink
    # --------------------------------------------------------

    url = ""

    try:

        links = container.locator("a")

        for i in range(
            min(links.count(), 30)
        ):

            link = links.nth(i)

            try:

                href = link.get_attribute(
                    "href"
                )

            except Exception:
                continue

            if is_product_url(href):

                url = absolute_url(href)
                break

    except Exception:
        pass

    if not url:
        return None

    # --------------------------------------------------------
    # Produktname
    # --------------------------------------------------------

    name = extract_product_name(
        container,
        text
    )

    if not name:
        return None

    # --------------------------------------------------------
    # Preis
    # --------------------------------------------------------

    price = extract_price(
        text
    )

    # --------------------------------------------------------
    # Kilopreis
    # --------------------------------------------------------

    unit_price = extract_unit_price(
        text
    )

    # --------------------------------------------------------
    # Varianten
    # --------------------------------------------------------

    variants_available = extract_variants(
        text
    )

    # --------------------------------------------------------
    # Verfügbarkeit
    # --------------------------------------------------------

    availability = extract_availability(
        text
    )

    # --------------------------------------------------------
    # Bild
    # --------------------------------------------------------

    image = extract_image(
        container,
        article_number=article_number,
        page=page,
    )

    # --------------------------------------------------------
    # Menge
    # --------------------------------------------------------

    quantities = []

    quantity_matches = re.findall(
        r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l)\b",
        name,
        re.IGNORECASE,
    )

    for quantity in quantity_matches:

        quantity = clean(quantity)

        if (
            quantity
            and quantity not in quantities
        ):
            quantities.append(quantity)

    # --------------------------------------------------------
    # PRODUCT
    # --------------------------------------------------------

    return Product(
        shop="OPITEC",
        title=name,
        url=url,
        image_url=(
            image or None
        ),
        article_number=article_number,
        price=price,
        quantities=quantities,
    )


def expand_color_variants(
    product: Product,
    query: str,
) -> list[Product]:

    query_amount = re.search(
        r"\b(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l)\b",
        query,
        re.I,
    )
    title_normalized = clean(product.title).lower()

    if (
        not product.url
        or not query_amount
        or not any(
            word in title_normalized
            for word in ("acrylfarbe", "acrylic", "acryl")
        )
        or re.search(
            r"\b(set|powerpack|powerset|pack)\b",
            title_normalized,
        )
    ):
        return []

    requested_amount = (
        float(query_amount.group(1).replace(",", ".")),
        query_amount.group(2).lower(),
    )
    if requested_amount[1] in {"kg", "l"}:
        requested_amount = (
            requested_amount[0] * 1000,
            "g" if requested_amount[1] == "kg" else "ml",
        )

    product_url = product.url
    path = urlsplit(product_url).path
    amount_in_path = re.search(
        r"-(\d+(?:[.,]\d+)?)-(kg|g|ml|l)-",
        path,
        re.I,
    )
    if not amount_in_path:
        return []

    path_amount = (
        float(amount_in_path.group(1).replace(",", ".")),
        amount_in_path.group(2).lower(),
    )
    if path_amount[1] in {"kg", "l"}:
        path_amount = (
            path_amount[0] * 1000,
            "g" if path_amount[1] == "kg" else "ml",
        )
    if path_amount != requested_amount:
        return []

    family_prefix = (
        path[:amount_in_path.start()]
        + f"-{amount_in_path.group(1)}-{amount_in_path.group(2)}-"
    )

    with requests.Session() as session:
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/140.0 Safari/537.36"
                )
            }
        )
        response = session.get(
            product_url,
            timeout=30,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")

        variant_urls = {}
        for script in soup.find_all(
            "script",
            attrs={"type": re.compile(r"application/ld\+json", re.I)},
        ):
            raw = script.string or script.get_text()
            if not raw:
                continue
            try:
                structured_data = json.loads(raw)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue

            for obj in _iter_jsonld_objects(structured_data):
                if not isinstance(obj, dict):
                    continue
                product_type = obj.get("@type")
                if (
                    product_type != "ProductGroup"
                    and not (
                        isinstance(product_type, list)
                        and "ProductGroup" in product_type
                    )
                ):
                    continue
                for variant_data in obj.get("hasVariant", []):
                    if not isinstance(variant_data, dict):
                        continue
                    offers = variant_data.get("offers")
                    if isinstance(offers, list):
                        offers = next(
                            (
                                offer
                                for offer in offers
                                if isinstance(offer, dict)
                            ),
                            {},
                        )
                    if not isinstance(offers, dict):
                        offers = {}
                    variant_url = urljoin(
                        product_url,
                        offers.get("url") or variant_data.get("url") or "",
                    )
                    variant_path = urlsplit(variant_url).path
                    if not variant_path.startswith(family_prefix):
                        continue

                    article_match = re.search(
                        r"/(\d+)/?$",
                        variant_path,
                    )
                    if article_match:
                        variant_urls.setdefault(
                            article_match.group(1),
                            variant_url,
                        )

        for anchor in soup.select("a[href]"):
            href = urljoin(product_url, anchor.get("href", ""))
            variant_path = urlsplit(href).path
            if not variant_path.startswith(family_prefix):
                continue

            article_match = re.search(
                r"/(\d+)/?$",
                variant_path,
            )
            if article_match:
                variant_urls.setdefault(
                    article_match.group(1),
                    href,
                )

        if product.article_number:
            variant_urls.setdefault(
                product.article_number,
                product_url,
            )

        variants = []
        for article_number, variant_url in variant_urls.items():
            if article_number == product.article_number:
                variant = product
                variant.color = color_from_title(variant.title)
                if not variant.quantities:
                    variant.quantities = [
                        f"{query_amount.group(1)} {query_amount.group(2)}"
                    ]
                variants.append(variant)
                continue

            try:
                variant_response = session.get(
                    variant_url,
                    timeout=30,
                )
                variant_response.raise_for_status()
            except requests.RequestException:
                logger.warning(
                    "OPITEC-Farbvariante konnte nicht geladen werden "
                    "(Artikelnummer: %s, URL: %s)",
                    article_number,
                    variant_url,
                    exc_info=True,
                )
                continue

            variant_soup = BeautifulSoup(
                variant_response.text,
                "html.parser",
            )
            title_element = variant_soup.select_one(
                "h1.product-detail-name"
            )
            title = clean(
                title_element.get_text(" ", strip=True)
                if title_element
                else ""
            )
            if not title:
                continue

            price_element = variant_soup.select_one(
                ".product-detail-price"
            )
            image_element = variant_soup.select_one(
                'meta[property="og:image"]'
            )
            variants.append(
                Product(
                    shop="OPITEC",
                    title=title,
                    url=variant_response.url,
                    image_url=(
                        image_element.get("content")
                        if image_element
                        else None
                    ),
                    article_number=article_number,
                    price=price_to_float(
                        price_element.get_text(" ", strip=True)
                        if price_element
                        else None
                    ),
                    color=color_from_title(title),
                    quantities=[
                        f"{query_amount.group(1)} {query_amount.group(2)}"
                    ],
                )
            )

    return variants


def extract_product_group_variants(html: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    variants = []

    for script in soup.find_all(
        "script",
        attrs={"type": re.compile(r"application/ld\+json", re.I)},
    ):
        raw = script.string or script.get_text()
        if not raw:
            continue

        try:
            structured_data = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue

        for group in _iter_jsonld_objects(structured_data):
            group_type = group.get("@type") if isinstance(group, dict) else None
            if (
                group_type != "ProductGroup"
                and not (
                    isinstance(group_type, list)
                    and "ProductGroup" in group_type
                )
            ):
                continue

            for variant in group.get("hasVariant", []):
                if not isinstance(variant, dict):
                    continue

                offers = variant.get("offers")
                if isinstance(offers, list):
                    offers = next(
                        (offer for offer in offers if isinstance(offer, dict)),
                        {},
                    )
                if not isinstance(offers, dict):
                    offers = {}

                variant_url = urljoin(
                    BASE_URL,
                    offers.get("url") or variant.get("url") or "",
                )
                article_number = clean(
                    variant.get("sku")
                    or extract_article_number(variant_url)
                )
                title = clean(variant.get("name"))
                if not variant_url or not article_number or not title:
                    continue

                variants.append(
                    {
                        "title": title,
                        "url": variant_url,
                        "article_number": article_number,
                        "image_url": clean(
                            variant.get("image")
                            if isinstance(variant.get("image"), str)
                            else ""
                        ),
                    }
                )

    unique = {}
    for variant in variants:
        unique.setdefault(variant["article_number"], variant)
    return list(unique.values())


def expand_product_group_variants(
    product: Product,
    query: str,
) -> list[Product]:
    if not product.url:
        return []

    with requests.Session() as session:
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) "
                    "AppleWebKit/537.36 "
                    "(KHTML, like Gecko) "
                    "Chrome/140.0 Safari/537.36"
                )
            }
        )
        try:
            response = session.get(
                product.url,
                timeout=30,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning(
                "OPITEC-Produktvarianten konnten nicht geladen werden "
                "(Suchbegriff: %r, URL: %r)",
                query,
                product.url,
                exc_info=True,
            )
            return []

        variant_data = extract_product_group_variants(response.text)
        if not variant_data:
            return []

        products_by_article = {}
        for variant in variant_data:
            if query.casefold() not in variant["title"].casefold():
                continue

            if variant["article_number"] == product.article_number:
                products_by_article[variant["article_number"]] = product
                continue

            try:
                detail_response = session.get(
                    variant["url"],
                    timeout=30,
                )
                detail_response.raise_for_status()
            except requests.RequestException:
                logger.warning(
                    "OPITEC-Produktvariante konnte nicht geladen werden "
                    "(Artikelnummer: %s, URL: %s)",
                    variant["article_number"],
                    variant["url"],
                    exc_info=True,
                )
                continue

            variant_soup = BeautifulSoup(
                detail_response.text,
                "html.parser",
            )
            title_element = variant_soup.select_one(
                "h1.product-detail-name"
            )
            title = clean(
                title_element.get_text(" ", strip=True)
                if title_element
                else variant["title"]
            )
            price_element = variant_soup.select_one(
                ".product-detail-price"
            )
            image_element = variant_soup.select_one(
                'meta[property="og:image"]'
            )
            products_by_article[variant["article_number"]] = Product(
                shop=product.shop,
                title=title,
                url=detail_response.url,
                image_url=(
                    image_element.get("content")
                    if image_element
                    else variant["image_url"] or None
                ),
                article_number=variant["article_number"],
                price=price_to_float(
                    price_element.get_text(" ", strip=True)
                    if price_element
                    else None
                ),
                brand=product.brand,
                quantities=product.quantities.copy(),
            )

    return list(products_by_article.values())


def _iter_jsonld_objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_jsonld_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_jsonld_objects(child)


def color_from_title(
    title: str,
) -> str | None:

    match = re.search(
        r"\b\d+(?:[.,]\d+)?\s*ml\s+(.+)$",
        title,
        re.I,
    )
    return clean(match.group(1)) or None if match else None


# ============================================================
# FALLBACK: DIREKTE LINK-SUCHE
# ============================================================

def find_products_by_links(page):
    """
    Fallback, falls die DOM-Container nicht zuverlässig
    gefunden werden.
    """

    print()
    print("[INFO] Starte Link-Fallback...")

    results = []

    try:

        try:
            body_text = clean(page.locator("body").inner_text())
        except Exception:
            body_text = ""

        if not extract_article_number(body_text):
            print(
                "[INFO] Link-Fallback: keine Artikelnummern gefunden."
            )
            return []

        links = page.locator("a")

        link_count = links.count()

        for i in range(link_count):

            link = links.nth(i)

            try:

                href = link.get_attribute(
                    "href"
                )

            except Exception:
                continue

            if not is_product_url(href):
                continue

            try:

                link_text = clean(
                    link.inner_text()
                )

            except Exception:
                link_text = ""

            if not link_text:
                continue

            current = link

            for level in range(1, 9):

                try:

                    current = current.locator("..")

                    text = clean(
                        current.inner_text()
                    )

                except Exception:
                    continue

                article_number = extract_article_number(
                    text
                )

                if not article_number:
                    continue

                price = extract_price(
                    text
                )

                if price is None:
                    continue

                # ------------------------------------------------
                # Name
                # ------------------------------------------------

                name = link_text

                if name in {
                    "Zur Auswahl",
                    "Varianten verfügbar",
                    "In den Warenkorb",
                }:

                    name = ""

                if not name:

                    try:

                        headings = current.locator(
                            "h2, h3, h4, h5"
                        )

                        if headings.count():

                            name = clean(
                                headings.first.inner_text()
                            )

                    except Exception:
                        pass

                if not name:
                    continue

                # ------------------------------------------------
                # Bild
                # ------------------------------------------------

                image = extract_image(
                    current,
                    article_number=article_number,
                    page=page,
                )

                # ------------------------------------------------
                # Weitere Informationen
                # ------------------------------------------------

                unit_price = extract_unit_price(
                    text
                )

                variants_available = extract_variants(
                    text
                )

                availability = extract_availability(
                    text
                )

                # ------------------------------------------------
                # Mengen
                # ------------------------------------------------

                quantities = []

                quantity_matches = re.findall(
                    r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l)\b",
                    name,
                    re.IGNORECASE,
                )

                for quantity in quantity_matches:

                    quantity = clean(quantity)

                    if (
                        quantity
                        and quantity not in quantities
                    ):
                        quantities.append(quantity)

                # ------------------------------------------------
                # PRODUCT
                # ------------------------------------------------

                results.append(
                    Product(
                        shop="OPITEC",
                        title=name,
                        url=absolute_url(href),
                        image_url=(image or None),
                        article_number=article_number,
                        price=price,
                        quantities=quantities,
                    )
                )

                break

    except Exception as exc:

        print(
            f"[WARN] Link-Fallback: {exc}"
        )

    # --------------------------------------------------------
    # Duplikate
    # --------------------------------------------------------

    unique = []
    seen = set()

    for product in results:

        key = (
            product.article_number
            or product.url
            or product.title
        )

        if key in seen:
            continue

        seen.add(key)
        unique.append(product)

    print(
        f"[INFO] Link-Fallback: {len(unique)} Produkte."
    )

    return unique


# ============================================================
# DUPLIKATE
# ============================================================

def remove_duplicates(products):
    """
    Entfernt doppelte OPITEC-Produkte.

    Priorität:

    1. Artikelnummer
    2. URL
    3. Titel
    """

    unique = []
    seen = set()

    for product in products:

        key = (
            product.article_number
            or product.url
            or product.title
            or ""
        )

        key = clean(
            key
        ).lower()

        if not key:
            continue

        if key in seen:
            continue

        seen.add(key)
        unique.append(product)

    return unique


# ============================================================
# SUCHEN
# ============================================================

def parse_product_box(box):
    """Liest eine OPITEC-Produktkarte aus HTML."""
    number_node = box.select_one(".product-number")
    article_number = (
        extract_article_number(number_node.get_text(" ", strip=True))
        if number_node is not None
        else ""
    )

    if not article_number:
        article_number = extract_article_number(
            box.get_text(" ", strip=True)
        )

    if not article_number:
        return None

    name_node = box.select_one(
        ".product-name, h2, h3, [itemprop='name']"
    )
    title = (
        clean(name_node.get_text(" ", strip=True))
        if name_node is not None
        else ""
    )

    if not title:
        return None

    url = ""
    for link in box.select("a[href]"):
        href = link.get("href", "")
        if is_product_url(href):
            url = absolute_url(href)
            break

    if not url:
        return None

    price_node = box.select_one(".product-price")
    price_text = (
        price_node.get_text(" ", strip=True)
        if price_node is not None
        else box.get_text(" ", strip=True)
    )
    price = extract_price(price_text)

    image_node = box.select_one("img[src]")
    image_url = (
        absolute_url(image_node.get("src"))
        if image_node is not None and image_node.get("src")
        else None
    )

    quantities = []
    for match in re.findall(
        r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l)\b",
        title,
        re.IGNORECASE,
    ):
        quantity = clean(match)
        if quantity and quantity not in quantities:
            quantities.append(quantity)

    return Product(
        shop="OPITEC",
        title=title,
        url=url,
        image_url=image_url,
        article_number=article_number,
        price=price,
        quantities=quantities,
    )


def parse_product_detail(soup, url):
    """Liest eine OPITEC-Detailseite aus."""
    title_elem = soup.select_one("h1.product-detail-name")
    title = clean(title_elem.get_text(" ", strip=True)) if title_elem else ""

    if not title:
        for script in soup.select('script[type="application/ld+json"]'):
            import json
            try:
                data = json.loads(script.string or script.get_text(strip=True))
                if isinstance(data, list):
                    for item in data:
                        if item.get("@type") == "Product" and item.get("name"):
                            title = item["name"]
                            break
                elif data.get("@type") == "Product" and data.get("name"):
                    title = data["name"]
                if title:
                    break
            except (json.JSONDecodeError, TypeError):
                continue

    article_number = ""
    number_elem = soup.select_one(".product-detail-ordernumber.copy, .product-detail-ordernumber")
    if number_elem:
        article_number = clean(number_elem.get_text(" ", strip=True))

    if not article_number:
        for script in soup.select('script[type="application/ld+json"]'):
            import json
            try:
                data = json.loads(script.string or script.get_text(strip=True))
                if isinstance(data, list):
                    for item in data:
                        if item.get("@type") == "Product" and item.get("sku"):
                            article_number = item["sku"]
                            break
                elif data.get("@type") == "Product" and data.get("sku"):
                    article_number = data["sku"]
                if article_number:
                    break
            except (json.JSONDecodeError, TypeError):
                continue

    if not article_number:
        match = re.search(r"/(\d{5,})$", url)
        if match:
            article_number = match.group(1)

    if not title or not article_number:
        return None

    price = None
    price_elem = soup.select_one(".product-price, [itemprop='price']")
    if price_elem:
        price_text = price_elem.get("content") or price_elem.get_text(" ", strip=True)
        price = extract_price(price_text)

    if price is None:
        for script in soup.select('script[type="application/ld+json"]'):
            import json
            try:
                data = json.loads(script.string or script.get_text(strip=True))
                if isinstance(data, list):
                    for item in data:
                        if item.get("@type") == "Offer" and item.get("price"):
                            price = float(item["price"])
                            break
                elif data.get("@type") == "Offer" and data.get("price"):
                    price = float(data["price"])
                if price:
                    break
            except (json.JSONDecodeError, TypeError, ValueError):
                continue

    image_url = ""
    img_elem = soup.select_one("img[itemprop='image'], .product-detail-image img, .gallery-main img")
    if img_elem:
        image_url = absolute_url(img_elem.get("src") or img_elem.get("data-src") or "")
    if not image_url:
        og_image = soup.find("meta", property="og:image")
        if og_image and og_image.get("content"):
            image_url = og_image.get("content")

    quantities = []
    for match in re.findall(
        r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l|stk|stck|stück|st)\b",
        title,
        re.IGNORECASE,
    ):
        qty = clean(match)
        if qty and qty not in quantities:
            quantities.append(qty)

    return Product(
        shop="OPITEC",
        title=title,
        url=url,
        image_url=image_url,
        article_number=article_number,
        price=price,
        quantities=quantities,
    )


def is_product_detail_url(url: str) -> bool:
    return "/de-de/" in url and re.search(r"/\d{5,}$", url) is not None


def fetch_product_price(url):
    """Lädt den Preis von einer OPITEC-Detailseite."""
    try:
        response = requests.get(
            url,
            headers=FAST_HEADERS,
            timeout=FAST_TIMEOUT,
        )
        response.raise_for_status()

        soup = BeautifulSoup(
            response.text,
            "html.parser",
        )
        price_node = soup.select_one(".product-price")

        if price_node is not None:
            price = extract_price(
                price_node.get_text(" ", strip=True)
            )
            if price is not None:
                return price

        return extract_price(
            soup.get_text(" ", strip=True)
        )

    except Exception as exc:
        logger.debug(
            "OPITEC-Detailpreis für %s fehlgeschlagen: %s",
            url,
            exc,
        )
        return None


def search_fast(suchbegriff):
    """Sucht OPITEC per HTTP, ohne Browser."""
    session = requests.Session()
    session.headers.update(FAST_HEADERS)

    products = []
    seen = set()

    try:
        for page in range(1, FAST_MAX_PAGES + 1):
            url = SEARCH_URL.format(quote(suchbegriff))

            if page > 1:
                url += f"&p={page}"

            response = session.get(
                url,
                timeout=FAST_TIMEOUT,
            )
            response.raise_for_status()

            final_url = response.url

            # Wenn die Suche auf eine Produktdetailseite weiterleitet, diese direkt parsen
            if page == 1 and is_product_detail_url(final_url):
                product = parse_product_detail(
                    BeautifulSoup(response.text, "html.parser"),
                    final_url,
                )
                if product:
                    return [product]
                break

            soup = BeautifulSoup(
                response.text,
                "html.parser",
            )
            boxes = soup.select("div.product-box")

            if not boxes:
                break

            page_count = 0

            for box in boxes:
                product = parse_product_box(box)

                if product is None:
                    continue

                key = product.article_number or product.url

                if key in seen:
                    continue

                seen.add(key)
                products.append(product)
                page_count += 1

            if page_count == 0:
                break

    except Exception as exc:
        logger.warning(
            "OPITEC-HTTP-Suche fehlgeschlagen: %s",
            exc,
        )
        return None

    finally:
        session.close()

    missing_price = [
        product
        for product in products
        if product.price is None and product.url
    ]

    if missing_price:
        urls = list(
            dict.fromkeys(
                product.url for product in missing_price
            )
        )

        with ThreadPoolExecutor(max_workers=4) as executor:
            price_by_url = dict(
                zip(
                    urls,
                    executor.map(
                        fetch_product_price,
                        urls,
                    ),
                )
            )

        for product in missing_price:
            product.price = price_by_url.get(product.url)

    return products


def search(suchbegriff):

    try:
        products = search_fast(suchbegriff)

        if products is not None:
            return products

    except Exception as exc:
        logger.warning(
            "OPITEC-Schnellsuche fehlgeschlagen: %s",
            exc,
        )

    return search_playwright(suchbegriff)


def search_playwright(suchbegriff):

    print()
    print("=" * 80)
    print("OPITEC PRODUKTSUCHE")
    print("=" * 80)

    print(
        f"Suchbegriff : {suchbegriff}"
    )

    search_url = SEARCH_URL.format(
        quote(suchbegriff)
    )

    print(
        f"Such-URL    : {search_url}"
    )

    results = []

    with sync_playwright() as p:

        browser = p.chromium.launch(
            headless=True
        )

        page = browser.new_page(
            viewport={
                "width": 1440,
                "height": 1000,
            },
            locale="de-DE",
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 "
                "(KHTML, like Gecko) "
                "Chrome/140.0 Safari/537.36"
            ),
        )

        def route_handler(route):
            try:
                if route.request.resource_type in {"image", "font", "media"}:
                    route.abort()
                else:
                    route.continue_()
            except Exception:
                try:
                    route.continue_()
                except Exception:
                    pass

        try:
            page.route("**/*", route_handler)
        except Exception:
            pass

        # ----------------------------------------------------
        # Seite öffnen
        # ----------------------------------------------------

        print()
        print("[INFO] Öffne OPITEC-Suche...")

        try:

            response = page.goto(
                search_url,
                wait_until="domcontentloaded",
                timeout=60000,
            )

            if response:

                print(
                    f"HTTP-Status: {response.status}"
                )

        except Exception as exc:

            print(
                f"[ERROR] Seitenaufruf: {exc}"
            )

            browser.close()
            return []

        # ----------------------------------------------------
        # JS / Rendering
        # ----------------------------------------------------

        page.wait_for_timeout(
            1000
        )

        # ----------------------------------------------------
        # Debug
        # ----------------------------------------------------

        try:

            body_text = clean(
                page.locator("body").inner_text()
            )

            print()
            print(
                "[DEBUG] Suchergebnis vorhanden:",
                "Suchergebnisse für" in body_text
            )

            print(
                "[DEBUG] Artikelnummern:",
                len(
                    re.findall(
                        r"N°\s*:\s*[A-Za-z0-9._/-]+",
                        body_text,
                    )
                )
            )

        except Exception:
            pass

        def collect_current_page():
            page_products = []

            for container in find_product_containers(page):
                try:
                    product = parse_product_container(
                        container,
                        page=page,
                    )
                except Exception as exc:
                    print(
                        f"[WARN] Produktparser: {exc}"
                    )
                    continue

                if product:
                    page_products.append(product)

            if not page_products:
                page_products = find_products_by_links(page)

            return remove_duplicates(page_products)

        results.extend(collect_current_page())
        visited_pages = {page.url}
        page_count = 1

        while page_count < 3:
            next_link = page.locator(
                'a[aria-label="Nächste Seite"]'
            ).first
            try:
                if (
                    next_link.count() == 0
                    or next_link.get_attribute("aria-disabled") == "true"
                ):
                    break

                href = next_link.get_attribute("href")
            except Exception:
                break

            if not href:
                break

            next_url = urljoin(page.url, href)
            if next_url in visited_pages:
                break

            try:
                page.goto(
                    next_url,
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                page.wait_for_timeout(500)
            except Exception as exc:
                logger.warning(
                    "OPITEC-Ergebnisseite konnte nicht geladen werden "
                    "(Suchbegriff: %r, URL: %r): %s",
                    suchbegriff,
                    next_url,
                    exc,
                )
                break

            visited_pages.add(page.url)
            page_count += 1
            results.extend(collect_current_page())

        print(
            f"[INFO] Durchsuchte Ergebnisseiten: {page_count}"
        )
        results = remove_duplicates(results)

        # ----------------------------------------------------
        # Letzter Debug-Versuch
        # ----------------------------------------------------

        if not results:

            print()
            print(
                "[WARN] Keine Produkte erkannt."
            )

            try:

                print(
                    "[DEBUG] Seitentitel:",
                    page.title()
                )

                print(
                    "[DEBUG] URL:",
                    page.url
                )

                body = clean(
                    page.locator("body").inner_text()
                )

                article_numbers = re.findall(
                    r"N°\s*:\s*([A-Za-z0-9._/-]+)",
                    body,
                )

                if article_numbers:

                    print(
                        "[DEBUG] Gefundene Artikelnummern:",
                        ", ".join(article_numbers)
                    )

            except Exception as exc:

                print(
                    f"[DEBUG] Zusatzdiagnose: {exc}"
                )

        browser.close()

    # ========================================================
    # ERGEBNISSE
    # ========================================================

    print()
    print("=" * 80)
    print("OPITEC TREFFER")
    print("=" * 80)

    if not results:

        print()
        print(
            "Keine Produkte gefunden."
        )

        return []

    for number, product in enumerate(
        results,
        1,
    ):

        print()
        print(
            f"{number}. {product.title}"
        )

        # ----------------------------------------------------
        # Preis
        # ----------------------------------------------------

        if product.price is not None:

            print(
                "   Preis       : "
                f"{product.price:.2f} €"
            )

        else:

            print(
                "   Preis       : -"
            )

        # ----------------------------------------------------
        # Artikelnummer
        # ----------------------------------------------------

        if product.article_number:

            print(
                "   Art.Nr.     : "
                f"{product.article_number}"
            )

        # ----------------------------------------------------
        # Mengen
        # ----------------------------------------------------

        if product.quantities:

            print(
                "   Mengen      : "
                f"{', '.join(product.quantities)}"
            )

        # ----------------------------------------------------
        # URL
        # ----------------------------------------------------

        print(
            "   URL         : "
            f"{product.url}"
        )

    print()
    print(
        f"[INFO] Insgesamt: {len(results)} Produkte"
    )

    return results


# ============================================================
# ÖFFENTLICHE SCRAPER-FUNKTION
# ============================================================

def scrape(query: str) -> list[Product]:
    """
    Öffentliche Funktion für die Suchmaschine.

    Beispiel:

        products = scrape("fimo weiß")
    """

    query = clean(query)

    if not query:
        return []

    return search(
        query
    )


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":

    if len(sys.argv) < 2:

        print(
            "Verwendung:"
        )

        print(
            '  python3 scrapers/opitec.py "fimo weiß"'
        )

        sys.exit(1)

    suchbegriff = " ".join(
        sys.argv[1:]
    ).strip()

    try:

        scrape(
            suchbegriff
        )

    except KeyboardInterrupt:

        print()
        print(
            "[INFO] Abgebrochen."
        )

        sys.exit(130)

    except Exception as exc:

        print()
        print(
            "[FATAL]",
            exc
        )

        sys.exit(1)
