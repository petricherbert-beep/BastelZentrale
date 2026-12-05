#!/usr/bin/env python3

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup


# ============================================================
# PROJEKT-IMPORT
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

BASE_URL = "https://ikv-shop.de"

SEARCH_URL = f"{BASE_URL}/search"

TIMEOUT = 30

# True  = Debug-Ausgaben anzeigen
# False = Keine Debug-Ausgaben
DEBUG = False


def debug(message: str) -> None:
    """
    Gibt eine Debug-Meldung aus, wenn DEBUG aktiviert ist.
    """

    if DEBUG:
        print(
            f"[IKV] {message}"
        )


# ============================================================
# HILFSFUNKTIONEN
# ============================================================

def clean(text: str | None) -> str:
    """
    Entfernt überflüssige Leerzeichen.
    """

    if text is None:
        return ""

    return re.sub(
        r"\s+",
        " ",
        str(text),
    ).strip()


def parse_price(value) -> float | None:
    """
    Wandelt verschiedene Preisformate in float um.

    Beispiele:

        5.69
        5,69
        5,69 €
        5,69 €*
    """

    if value is None:
        return None

    if isinstance(
        value,
        (int, float),
    ):
        return float(value)

    text = clean(
        str(value)
    )

    if not text:
        return None

    match = re.search(
        r"(\d{1,4}(?:[.,]\d{1,2})?)\s*€?",
        text,
    )

    if not match:
        return None

    value = match.group(1)

    value = value.replace(
        ",",
        ".",
    )

    try:
        return float(value)

    except ValueError:
        return None


def normalize_url(url: str) -> str:
    """
    Macht aus relativen IKV-URLs absolute URLs.
    """

    if not url:
        return ""

    return urljoin(
        BASE_URL,
        url,
    )


def extract_quantities(
    title: str,
) -> list[str]:
    """
    Extrahiert Mengenangaben aus dem Produkttitel.

    Beispiele:

        500g
        1.000g
        25g
        100 ml
        1 l
    """

    if not title:
        return []

    matches = re.findall(
        r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l)\b",
        title,
        re.IGNORECASE,
    )

    quantities = []

    for value in matches:

        value = clean(
            value
        )

        if (
            value
            and value not in quantities
        ):
            quantities.append(
                value
            )

    return quantities


def quantity_key(
    value: str,
) -> tuple[float, str] | None:

    match = re.search(
        r"\b(\d+(?:[.,]\d+)?)\s*(kg|g|ml|l)\b",
        clean(value),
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


# ============================================================
# IKV SCRAPER
# ============================================================

class IKVScraper:
    """
    Scraper für den Irseer Kreis Versand.

    IKV liefert die Suchergebnisse bereits als normales
    serverseitig gerendertes HTML.

    Deshalb benötigen wir hier KEIN Playwright.

    Die Produktkarten enthalten zusätzlich strukturierte
    Informationen in:

        data-product-information
    """

    shop_name = "IKV"

    def __init__(self):

        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 "
                "(KHTML, like Gecko) "
                "Chrome/153.0.0.0 Safari/537.36"
            ),
            "Accept": (
                "text/html,"
                "application/xhtml+xml,"
                "application/xml;q=0.9,"
                "image/avif,"
                "image/webp,"
                "*/*;q=0.8"
            ),
            "Accept-Language": (
                "de-DE,de;q=0.9"
            ),
            "Connection": "keep-alive",
        })
        self._thread_local = threading.local()
        self._thread_local.session = self.session

    def _get_session(self) -> requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(self.session.headers)
            session.mount(
                "https://",
                requests.adapters.HTTPAdapter(
                    pool_connections=6,
                    pool_maxsize=6,
                    max_retries=0,
                ),
            )
            self._thread_local.session = session
        return session

    def _fetch_product_by_sku(self, sku: str) -> Product | None:
        """Versucht, ein Produkt direkt über die Artikelnummer (SKU) zu laden."""
        url = f"{BASE_URL}/search?search={sku}"
        try:
            response = self._get_session().get(
                url,
                timeout=TIMEOUT,
                allow_redirects=True,
            )
            response.raise_for_status()
        except requests.RequestException:
            return None

        final_url = response.url

        soup = BeautifulSoup(response.text, "html.parser")

        # Prüfen ob es eine Produktdetailseite ist (entweder direkt via /p/ oder Suchergebnis mit Produktdetail)
        hat_detail = bool(soup.select_one(".product-detail, .product-detail-ordernumber, [itemprop='sku']"))
        canonical = soup.find("link", rel="canonical")
        og_url = soup.find("meta", property="og:url")
        ziel = (canonical.get("href") if canonical else "") or (og_url.get("content") if og_url else "")

        if "/p/" not in final_url and "/p/" not in ziel and not hat_detail:
            return None

        # Falls canonical/og:url auf Produktseite zeigt, diese URL verwenden
        if "/p/" in ziel:
            final_url = urljoin(BASE_URL, ziel)

        # Titel
        h1_el = soup.find("h1")
        title = h1_el.get_text(" ", strip=True) if h1_el else ""
        if not title:
            meta_title = soup.find("meta", property="og:title")
            if meta_title:
                title = meta_title.get("content", "").strip()

        # Artikelnummer prüfen
        sku_quellen = []
        for sel in (".product-detail-ordernumber", ".product-ordernumber", "[itemprop='sku']"):
            el = soup.select_one(sel)
            if el:
                sku_quellen.append(el.get("content") or el.get_text(" ", strip=True))
        meta_sku = soup.find("meta", itemprop="sku")
        if meta_sku and meta_sku.get("content"):
            sku_quellen.append(meta_sku.get("content"))

        import re
        def _sku_normalisieren(wert):
            return re.sub(r"[^a-zA-Z0-9]", "", str(wert or "")).casefold()

        erwartete_sku = _sku_normalisieren(sku)
        if not any(_sku_normalisieren(q) == erwartete_sku for q in sku_quellen):
            return None

        # Preis
        price = None
        meta_price = soup.find("meta", property="product:price:amount") or soup.find("meta", itemprop="price")
        if meta_price:
            price_text = meta_price.get("content")
            if price_text:
                try:
                    price = float(price_text.replace(",", "."))
                except ValueError:
                    pass

        if price is None:
            for sel in (".product-detail-price", "[itemprop='price']", ".price--default", ".product-price"):
                price_elem = soup.select_one(sel)
                if price_elem:
                    txt = price_elem.get_text(" ", strip=True)
                    match = re.search(r"(\d{1,5}(?:[.,]\d{1,2})?)\s*€", txt)
                    if match:
                        price = float(match.group(1).replace(",", "."))
                        break

        # Bild
        image_url = ""
        meta_img = soup.find("meta", property="og:image")
        if meta_img:
            image_url = urljoin(BASE_URL, meta_img.get("content", ""))
        if not image_url:
            img_elem = soup.select_one(".gallery-slider-item img, .product-image img")
            if img_elem:
                src = img_elem.get("src") or img_elem.get("data-src") or ""
                image_url = urljoin(BASE_URL, src)

        if title and price is not None:
            return Product(
                shop="IKV",
                title=title,
                url=final_url,
                image_url=image_url,
                article_number=sku,
                price=price,
            )

        return None

    # ========================================================
    # SUCHE
    # ========================================================

    def search(
        self,
        query: str,
    ) -> list[Product]:
        """
        Führt eine IKV-Suche durch und liefert Product-Objekte.
        """
        query = clean(query)
        if not query:
            return []

        # Wenn Query nur aus Ziffern besteht (Artikelnummer), direkten Produktzugriff versuchen
        if query.isdigit():
            direct_product = self._fetch_product_by_sku(query)
            if direct_product:
                return [direct_product]

        products = self._do_search(query)
        if not products:
            raw_words = [w for w in query.split() if len(w.strip()) >= 2]
            color_terms = {
                "weiss", "weiß", "schwarz", "rot", "blau", "gruen", "grün",
                "gelb", "orange", "rosa", "pink", "violett", "lila", "braun",
                "grau", "beige", "gold", "silber"
            }
            reduced_words = [w for w in raw_words if w.lower().replace("ß", "ss") not in color_terms]
            if reduced_words and len(reduced_words) < len(raw_words):
                fallback_query = " ".join(reduced_words)
                products = self._do_search(fallback_query)

        return products

    def _do_search(
        self,
        query: str,
    ) -> list[Product]:
        debug(f"Suche: {query}")
        products = []
        page = 1
        last_page = 1

        while page <= last_page:
            try:
                response = self._get_session().get(
                    SEARCH_URL,
                    params={
                        "search": query,
                        "p": page,
                    },
                    timeout=TIMEOUT,
                )

                response.raise_for_status()

            except requests.RequestException as exc:
                if page == 1:
                    debug(
                        f"HTTP-Fehler: {exc}"
                    )
                    return []

                logger.warning(
                    "IKV-Suchergebnisseite %s konnte nicht geladen werden "
                    "(Suchbegriff: %r)",
                    page,
                    query,
                    exc_info=True,
                )
                break

            debug(
                f"HTTP {response.status_code} "
                f"({len(response.text):,} Bytes), Seite {page}"
            )

            soup = BeautifulSoup(
                response.text,
                "html.parser",
            )

            cards = soup.select(
                ".product-box"
            )

            debug(
                f"Produktkarten auf Seite {page}: {len(cards)}"
            )

            for card in cards:
                try:
                    product = self._parse_card(
                        card
                    )

                    if product:
                        products.append(
                            product
                        )

                except Exception as exc:
                    debug(
                        f"Warnung beim Parsen: {exc}"
                    )

            page_numbers = [
                int(value)
                for element in soup.select(".pagination [data-page]")
                if (value := element.get("data-page", "")).isdigit()
            ]
            last_page = max(
                last_page,
                max(page_numbers, default=page),
            )
            page += 1

        return self._remove_duplicates(products)

    def expand_color_variants(
        self,
        product: Product,
        query: str,
    ) -> list[Product]:

        requested_amount = quantity_key(query)
        if not product.url or not requested_amount:
            return []

        parsed_url = urlsplit(product.url)
        variant_path = re.search(
            r"-(\d+(?:[.,]\d+)?)(ml|l|g|kg)-[^/]+$",
            parsed_url.path,
            re.I,
        )
        if (
            not variant_path
            or quantity_key(variant_path.group(0).lstrip("-"))
            != requested_amount
        ):
            return []

        family_url = urlunsplit(
            (
                parsed_url.scheme,
                parsed_url.netloc,
                parsed_url.path[:variant_path.start()],
                "",
                "",
            )
        )
        response = self._get_session().get(
            family_url,
            timeout=TIMEOUT,
        )
        response.raise_for_status()

        soup = BeautifulSoup(
            response.text,
            "html.parser",
        )
        variant_records = {}

        for fields in soup.select(".custom_fields"):
            article = fields.select_one(".productnumber")
            product_id = fields.select_one(".productid")
            size = fields.select_one(".Größe")
            if not article or not product_id or not size:
                continue

            article_number = clean(
                article.get_text(" ", strip=True)
            )
            variant_id = clean(
                product_id.get_text(" ", strip=True)
            )
            if (
                not article_number.isdigit()
                or quantity_key(size.get_text(" ", strip=True))
                != requested_amount
            ):
                continue

            variant_records.setdefault(
                article_number,
                variant_id,
            )

        if len(variant_records) < 2:
            return []

        products_by_article = {}

        for card in soup.select(".product-box"):
            variant = self._parse_card(card)
            if (
                variant
                and variant.article_number in variant_records
            ):
                variant.color = self._color_from_title(
                    variant.title
                )
                products_by_article[
                    variant.article_number
                ] = variant

        missing_by_id = {}
        for article_number, variant_id in variant_records.items():
            if (
                article_number not in products_by_article
                and variant_id not in missing_by_id
            ):
                missing_by_id[variant_id] = article_number
        missing = [
            (article_number, variant_id)
            for variant_id, article_number in missing_by_id.items()
        ]

        if missing:
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = {
                    executor.submit(
                        self._fetch_variant_detail,
                        article_number,
                        variant_id,
                    ): article_number
                    for article_number, variant_id in missing
                }

                for future in as_completed(futures):
                    article_number = futures[future]
                    try:
                        variant = future.result()
                    except requests.RequestException:
                        logger.warning(
                            "IKV-Variante konnte nicht geladen werden "
                            "(Artikelnummer: %s)",
                            article_number,
                            exc_info=True,
                        )
                        continue

                    if variant:
                        products_by_article[
                            article_number
                        ] = variant

        return [
            products_by_article[article_number]
            for article_number in variant_records
            if article_number in products_by_article
        ]

    def _fetch_variant_detail(
        self,
        article_number: str,
        product_id: str,
    ) -> Product | None:

        response = self._get_session().get(
            f"{BASE_URL}/detail/{product_id}",
            timeout=TIMEOUT,
        )
        response.raise_for_status()

        soup = BeautifulSoup(
            response.text,
            "html.parser",
        )
        title_element = soup.select_one(
            "h1.product-detail-name"
        )
        sku_element = soup.select_one(
            "[itemprop='sku']"
        )
        price_element = soup.select_one(
            "[itemprop='price']"
        )
        image_element = soup.select_one(
            "meta[property='og:image']"
        )

        title = clean(
            title_element.get_text(" ", strip=True)
            if title_element
            else ""
        )
        raw_article = clean(
            sku_element.get_text(" ", strip=True)
            if sku_element
            else article_number
        )
        art_match = re.search(r"\d+", raw_article)
        article = art_match.group(0) if art_match else raw_article

        if not title or article != article_number:
            return None

        price = parse_price(
            price_element.get("content")
            if price_element
            else None
        )
        image_url = (
            image_element.get("content")
            if image_element
            else None
        )

        return Product(
            shop=self.shop_name,
            title=title,
            url=response.url,
            image_url=image_url,
            article_number=article,
            price=price,
            color=self._color_from_title(title),
            quantities=extract_quantities(title),
        )

    @staticmethod
    def _color_from_title(
        title: str,
    ) -> str | None:

        match = re.search(
            r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|ml|l)\s*(.+)$",
            title,
            re.I,
        )
        return clean(match.group(1)) or None if match else None

    # ========================================================
    # PRODUKTKARTE
    # ========================================================

    def _parse_card(
        self,
        card,
    ) -> Product | None:
        """
        Liest eine einzelne IKV-Produktkarte aus.
        """

        # ----------------------------------------------------
        # Strukturierte Daten
        # ----------------------------------------------------

        information = {}

        raw_information = card.get(
            "data-product-information"
        )

        if raw_information:

            try:

                information = json.loads(
                    raw_information
                )

            except (
                json.JSONDecodeError,
                TypeError,
            ):

                information = {}

                debug(
                    "data-product-information "
                    "konnte nicht gelesen werden"
                )

        # ----------------------------------------------------
        # PRODUKTNAME
        # ----------------------------------------------------

        title = clean(
            information.get("name")
        )

        if not title:

            element = card.select_one(
                ".product-name"
            )

            if element:

                title = clean(
                    element.get_text(
                        " ",
                        strip=True,
                    )
                )

        if not title:
            return None

        # ----------------------------------------------------
        # URL
        # ----------------------------------------------------

        url = ""

        name_element = card.select_one(
            ".product-name[href]"
        )

        if name_element:

            href = name_element.get(
                "href"
            )

            if href:

                url = normalize_url(
                    href
                )

        # ----------------------------------------------------
        # ARTIKELNUMMER
        # ----------------------------------------------------

        article_number = clean(
            information.get("sku")
        ) or None

        if not article_number:

            element = card.select_one(
                ".product-ordernumber-text"
            )

            if element:

                article_number = clean(
                    element.get_text(
                        " ",
                        strip=True,
                    )
                )

        # ----------------------------------------------------
        # PREIS
        # ----------------------------------------------------

        price = parse_price(
            information.get("price")
        )

        if price is None:

            element = card.select_one(
                ".product-price"
            )

            if element:

                price = parse_price(
                    element.get_text(
                        " ",
                        strip=True,
                    )
                )

        # ----------------------------------------------------
        # MARKE
        # ----------------------------------------------------

        brand = clean(
            information.get("brand")
        ) or None

        # ----------------------------------------------------
        # BILD
        # ----------------------------------------------------

        image_url = ""

        image = card.select_one(
            "img"
        )

        if image:

            srcset = clean(
                image.get("srcset")
            )

            if srcset:
                candidates = []

                for candidate in srcset.split(","):
                    candidate_url = clean(
                        candidate.split()[0]
                        if candidate.split()
                        else ""
                    )

                    if not candidate_url:
                        continue

                    if "_600x600" in candidate_url:
                        candidates.insert(0, candidate_url)
                    elif "_200x200" in candidate_url:
                        candidates.append(candidate_url)

                if candidates:
                    image_url = normalize_url(
                        candidates[0]
                    )

            if not image_url:
                image_url = (
                    image.get("src")
                    or image.get("data-src")
                    or image.get("data-lazy-src")
                    or ""
                )

                image_url = normalize_url(
                    image_url
                )

        # ----------------------------------------------------
        # MENGE
        # ----------------------------------------------------

        quantities = extract_quantities(
            title
        )

        # ----------------------------------------------------
        # FARBE
        # ----------------------------------------------------

        color = None

        for key in (
            "color",
            "colour",
            "farbe",
        ):

            value = clean(
                information.get(key)
            )

            if value:

                color = value
                break

        # ----------------------------------------------------
        # KATEGORIE
        # ----------------------------------------------------

        category = None

        for key in (
            "category",
            "categoryName",
        ):

            value = clean(
                information.get(key)
            )

            if value:

                category = value
                break

        # ----------------------------------------------------
        # DEBUG
        # ----------------------------------------------------

        debug(
            f"Produkt: {title}"
        )

        debug(
            f"Artikel: {article_number or '-'}"
        )

        debug(
            f"Preis: {price if price is not None else '-'}"
        )

        # ----------------------------------------------------
        # PRODUCT
        # ----------------------------------------------------

        return Product(
            shop=self.shop_name,
            title=title,
            url=url,
            image_url=(
                image_url or None
            ),
            article_number=article_number,
            price=price,
            brand=brand,
            color=color,
            quantities=quantities,
            category=category,
        )

    # ========================================================
    # DUPLIKATE
    # ========================================================

    @staticmethod
    def _remove_duplicates(
        products: list[Product],
    ) -> list[Product]:
        """
        Entfernt doppelte Produkte.

        Priorität:

        1. URL
        2. Artikelnummer
        3. Titel
        """

        unique = {}

        for product in products:

            key = (
                product.url
                or product.article_number
                or product.title
                or ""
            )

            key = clean(
                key
            ).lower()

            if not key:
                continue

            if key not in unique:

                unique[key] = product

        return list(
            unique.values()
        )


# ============================================================
# ÖFFENTLICHE SCRAPER-FUNKTION
# ============================================================

def filter_variants_by_query(
    products: list[Product],
    query: str,
) -> list[Product]:
    if not products or not query:
        return products

    raw_words = [w.strip().lower() for w in query.split() if len(w.strip()) >= 3]
    specs = []
    for w in raw_words:
        wn = w.replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
        if wn in {
            "weiss", "white", "schwarz", "black", "rot", "red", "blau", "blue",
            "gruen", "green", "gelb", "yellow", "orange", "violett", "lila",
            "braun", "rosa", "pink", "gold", "silber"
        }:
            specs.append((w, wn))

    if not specs:
        return products

    matched = [
        p for p in products
        if any(
            w in p.title.lower()
            or wn in p.title.lower().replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
            or (p.color and (w in p.color.lower() or wn in p.color.lower().replace("ß", "ss")))
            for w, wn in specs
        )
    ]
    return matched if matched else products


def scrape(
    query: str,
) -> list[Product]:
    """
    Öffentliche Funktion für die Suchmaschine.

    Beispiel:

        products = scrape("fimo weiß")
    """

    scraper = IKVScraper()
    raw_products = scraper.search(query)
    results = []

    for product in raw_products:
        try:
            variants = scraper.expand_color_variants(product, query)
        except Exception:
            variants = []

        if variants:
            results.extend(variants)
        else:
            results.append(product)

    return filter_variants_by_query(results, query)


# ============================================================
# DIREKTER AUFRUF
# ============================================================

def main():

    if len(sys.argv) < 2:

        print(
            'Verwendung: '
            'python3 scrapers/ikv.py "fimo weiß"'
        )

        sys.exit(1)

    query = " ".join(
        sys.argv[1:]
    ).strip()

    if not query:

        print(
            "Kein Suchbegriff angegeben."
        )

        sys.exit(1)

    print(f"Suche auf ikv-shop.de nach '{query}'...\n")
    products = scrape(
        query
    )

    print(f"{len(products)} Produkt(e) gefunden:\n")
    for i, p in enumerate(products, 1):
        price_str = f"{p.price:.2f} €" if p.price is not None else "k.A."
        art = p.article_number or "-"
        q_str = ", ".join(p.quantities) if p.quantities else "-"
        print(f"{i}. {p.title}")
        print(f"   Artikel-Nr. : {art}")
        print(f"   Preis       : {price_str}")
        print(f"   Menge       : {q_str}")
        print(f"   URL         : {p.url}\n")


# ============================================================
# START
# ============================================================

if __name__ == "__main__":
    main()
