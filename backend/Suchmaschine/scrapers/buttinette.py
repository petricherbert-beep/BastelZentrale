
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BUTTINETTE ÖSTERREICH – Produktsuche

Aufruf:
    python3 buttinette.py "fimo weiß"
    python3 buttinette.py "fimo 57g weiß" --debug
    python3 buttinette.py "fimo" --alle

Rückgabe Einzelprodukt:
    (preis, bezeichnung, menge, status, bild_url, produkt_url)

Rückgabe alle_ergebnisse=True:
    Liste von Rückgabe-Tupeln.

Abhängigkeiten:
    pip install requests beautifulsoup4
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup


# ============================================================
# KONFIGURATION
# ============================================================

BASE = "https://basteln-at.buttinette.com"
START_URL = BASE + "/shop/k"
SEARCH_URL = BASE + "/shop/suchen"

TIMEOUT = 25
MAX_SEARCH_PAGES = 8
MAX_PRODUCTS_TO_CHECK = 35
REQUEST_DELAY = 0.0

DEBUG = False

_PRODUCT_HTML_CACHE: dict[str, str] = {}
_PRODUCT_HTML_CACHE_LOCK = threading.Lock()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) "
        "Gecko/20100101 Firefox/128.0"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "de-AT,de;q=0.9,de-DE;q=0.8,en;q=0.6",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

logger = logging.getLogger("buttinette")


def debug(message, *args):
    if DEBUG:
        logger.debug(message, *args)


# ============================================================
# TEXT UND NORMALISIERUNG
# ============================================================

def clean(value) -> str:
    if value is None:
        return ""

    return re.sub(
        r"\s+",
        " ",
        str(value).replace("\xa0", " "),
    ).strip()


def normalisieren(value) -> str:
    return re.sub(
        r"[^0-9A-Za-zÄÖÜäöüß]",
        "",
        clean(value),
    ).lower()


def suchwoerter_normalisieren(text: str) -> list[str]:
    woerter = re.findall(
        r"[a-zäöüß0-9]+",
        clean(text).lower(),
        flags=re.I,
    )

    ergebnis = []

    for wort in woerter:
        if wort not in ergebnis:
            ergebnis.append(wort)

        alias = {
            "weiß": "weiss",
            "weiss": "weiß",
            "grün": "gruen",
            "gruen": "grün",
        }.get(wort)

        if alias and alias not in ergebnis:
            ergebnis.append(alias)

    return ergebnis


def produkt_id_normalisieren(value) -> str:
    value = re.sub(r"\D", "", clean(value))

    if not value:
        return ""

    return value.lstrip("0") or "0"


def artikelnummer_formatieren(artikelnummer) -> str:
    """Formatiert Buttinette-Artikelnummer mit Punkten: 104759 -> 99.104.759, 50048 -> 99.500.48"""
    digits = re.sub(r"\D", "", str(artikelnummer or ""))
    if len(digits) == 6:
        return f"99.{digits[0:3]}.{digits[3:6]}"
    if len(digits) == 5:
        return f"99.{digits[0:3]}.{digits[3:5]}"
    if len(digits) == 7 and digits.startswith("99"):
        return f"{digits[0:2]}.{digits[2:5]}.{digits[5:7]}"
    if len(digits) == 8 and digits.startswith("99"):
        return f"{digits[0:2]}.{digits[2:5]}.{digits[5:8]}"
    return str(artikelnummer or "").strip()

def artikelnummer_ohne_99(artikelnummer) -> str:
    value = normalisieren(artikelnummer)

    if value.startswith("99") and len(value) > 2:
        value = value[2:]

    return produkt_id_normalisieren(value)


def produkt_id_from_url(url: str):
    if not url:
        return None

    path = urlparse(url).path.rstrip("/")

    match = re.search(r"-(\d{4,8})$", path)

    return match.group(1) if match else None


def kanonische_url(url: str, basis_url: str = BASE) -> str:
    absolute = urljoin(basis_url, clean(url))
    parsed = urlparse(absolute)

    return urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        "",
        parsed.query,
        "",
    ))


def ist_produkt_url(url: str) -> bool:
    parsed = urlparse(url)

    return (
        parsed.netloc.lower().endswith("buttinette.com")
        and "/shop/a/" in parsed.path.lower()
    )


# ============================================================
# PREISE
# ============================================================

def preis_aus_text(value):
    if value is None:
        return None

    text = clean(value)

    if not text:
        return None

    text = (
        text.replace("EUR", "")
        .replace("€", "")
        .strip()
    )

    match = re.search(
        r"(?<!\d)(\d[\d\s.'’]*(?:[,.]\d{1,2})?)(?!\d)",
        text,
    )

    if not match:
        return None

    zahl = (
        match.group(1)
        .replace(" ", "")
        .replace("'", "")
        .replace("’", "")
    )

    if "," in zahl:
        zahl = zahl.replace(".", "").replace(",", ".")
    elif zahl.count(".") > 1:
        zahl = zahl.replace(".", "")

    try:
        preis = Decimal(zahl)
    except InvalidOperation:
        return None

    if not preis.is_finite() or preis <= 0:
        return None

    if preis > Decimal("1000000"):
        return None

    return float(preis.quantize(Decimal("0.01")))


def _werte_feld_rekursiv(daten, schluessel):
    if isinstance(daten, dict):
        for key, value in daten.items():
            if key.lower() in schluessel:
                if not isinstance(value, (dict, list)):
                    yield value
            else:
                yield from _werte_feld_rekursiv(
                    value,
                    schluessel,
                )

    elif isinstance(daten, list):
        for eintrag in daten:
            yield from _werte_feld_rekursiv(
                eintrag,
                schluessel,
            )


def preis_aus_meta(soup: BeautifulSoup):
    for element in soup.find_all(
        attrs={"itemprop": "price"}
    ):
        for attr in ("content", "value"):
            preis = preis_aus_text(element.get(attr))

            if preis is not None:
                return preis

        preis = preis_aus_text(
            element.get_text(" ", strip=True)
        )

        if preis is not None:
            return preis

    selektoren = (
        'meta[property="product:price:amount"]',
        'meta[property="og:price:amount"]',
        'meta[name="price"]',
        'meta[itemprop="price"]',
    )

    for selector in selektoren:
        for element in soup.select(selector):
            preis = preis_aus_text(
                element.get("content")
                or element.get("value")
            )

            if preis is not None:
                return preis

    for script in soup.select(
        'script[type="application/ld+json"]'
    ):
        raw = script.string or script.get_text(strip=True)

        if not raw:
            continue

        try:
            daten = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue

        for wert in _werte_feld_rekursiv(
            daten,
            {"price", "lowprice", "highprice"},
        ):
            preis = preis_aus_text(wert)

            if preis is not None:
                return preis

    return None


def preis_aus_html(html: str):
    patterns = (
        r'"(?:price|sellingPrice|finalPrice|priceValue|currentPrice)"'
        r'\s*:\s*"([^"]+)"',
        r'"(?:price|sellingPrice|finalPrice|priceValue|currentPrice)"'
        r'\s*:\s*(\d+(?:[.,]\d{1,2})?)',
    )

    for pattern in patterns:
        for match in re.finditer(pattern, html or "", re.I):
            preis = preis_aus_text(match.group(1))

            if preis is not None:
                return preis

    return None


def preis_aus_seite(soup: BeautifulSoup, html: str):
    for selector in (
        ".price .endprice",
        ".endprice",
        "[itemprop='price']",
        ".product-price",
        ".productPrice",
        ".price",
    ):
        for element in soup.select(selector):
            wert = (
                element.get("content")
                or element.get("value")
                or element.get_text(" ", strip=True)
            )

            preis = preis_aus_text(wert)

            if preis is not None:
                return preis

    preis = preis_aus_meta(soup)

    if preis is not None:
        return preis

    return preis_aus_html(html)


# ============================================================
# PRODUKTBEZEICHNUNG UND MENGE
# ============================================================

def produktbezeichnung(soup: BeautifulSoup) -> str:
    for selector in (
        "h1",
        "[itemprop='name']",
        'meta[property="og:title"]',
    ):
        element = soup.select_one(selector)

        if not element:
            continue

        if element.name == "meta":
            text = element.get("content")
        else:
            text = element.get_text(" ", strip=True)

        text = clean(text)

        if text:
            return re.sub(
                r"\s*\|\s*buttinette.*$",
                "",
                text,
                flags=re.I,
            )

    if soup.title:
        return re.sub(
            r"\s*\|\s*buttinette.*$",
            "",
            clean(soup.title.get_text()),
            flags=re.I,
        )

    return ""


def menge_aus_text(text: str) -> str:
    matches = re.findall(
        r"(?<!\w)(\d+(?:[.,]\d+)?)\s*"
        r"(kg|g|mg|ml|l|cm|mm|m|stk\.?|stück|st\.)\b",
        clean(text),
        flags=re.I,
    )

    if not matches:
        return ""

    wert, einheit = matches[-1]
    wert = wert.replace(",", ".")

    einheiten = {
        "stk.": "Stk.",
        "st.": "Stk.",
        "stück": "Stück",
    }

    einheit = einheiten.get(
        einheit.lower(),
        einheit.lower(),
    )

    return f"{wert} {einheit}"


def produktmenge(
    soup: BeautifulSoup,
    bezeichnung: str,
    url: str,
) -> str:
    menge = menge_aus_text(bezeichnung)

    if menge:
        return menge

    for selector in (
        '[itemprop="description"]',
        'meta[name="description"]',
        'meta[property="og:description"]',
    ):
        element = soup.select_one(selector)

        if not element:
            continue

        text = (
            element.get("content")
            or element.get_text(" ", strip=True)
        )

        menge = menge_aus_text(text)

        if menge:
            return menge

    # URL nur als letzter Fallback, weil Zahlen dort IDs sein können.
    return menge_aus_text(url.replace("-", " "))


# ============================================================
# BILDER
# ============================================================

def bild_url_normalisieren(value, basis_url) -> str:
    if not isinstance(value, str):
        return ""

    value = (
        value.strip()
        .replace("\\/", "/")
        .replace("&amp;", "&")
        .replace("\\u002F", "/")
    )

    if not value or value.startswith((
        "data:", "javascript:", "mailto:", "tel:", "#"
    )):
        return ""

    if "{" in value or "}" in value:
        return ""

    if value.startswith("//"):
        value = "https:" + value

    value = urljoin(basis_url, value)
    parsed = urlparse(value)

    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""

    return value


def bild_url_brauchbar(value) -> bool:
    if not isinstance(value, str):
        return False

    value = value.strip().lower()

    if not value.startswith(("http://", "https://")):
        return False

    return not any(token in value for token in (
        "placeholder",
        "place-holder",
        "noimage",
        "no-image",
        "no_image",
        "spacer.gif",
        "transparent.gif",
        "favicon",
        "sprite",
    ))


def bild_aus_json(daten, basis_url) -> str:
    bildfelder = {
        "image", "images", "imageurl", "image_url",
        "productimage", "productimageurl", "product_image",
        "product_image_url", "mainimage", "mainimageurl",
        "thumbnail", "thumbnailurl", "picture", "pictureurl",
    }

    if isinstance(daten, dict):
        for feld, wert in daten.items():
            if feld.lower() not in bildfelder:
                continue

            kandidaten = []

            if isinstance(wert, str):
                kandidaten.append(wert)

            elif isinstance(wert, dict):
                kandidaten.extend(
                    v for k, v in wert.items()
                    if k.lower() in {"url", "src", "href", "image"}
                    and isinstance(v, str)
                )

            elif isinstance(wert, list):
                for item in wert:
                    if isinstance(item, str):
                        kandidaten.append(item)
                    elif isinstance(item, dict):
                        kandidaten.extend(
                            v for k, v in item.items()
                            if k.lower() in {"url", "src", "href", "image"}
                            and isinstance(v, str)
                        )

            for candidate in kandidaten:
                url = bild_url_normalisieren(candidate, basis_url)

                if bild_url_brauchbar(url):
                    return url

        for wert in daten.values():
            result = bild_aus_json(wert, basis_url)

            if result:
                return result

    elif isinstance(daten, list):
        for item in daten:
            result = bild_aus_json(item, basis_url)

            if result:
                return result

    return ""


def produktbild_aus_html(html: str, produkt_url: str) -> str:
    if not html:
        return ""

    soup = BeautifulSoup(html, "html.parser")
    kandidaten: dict[str, int] = {}

    def add(raw, score):
        url = bild_url_normalisieren(raw, produkt_url)

        if bild_url_brauchbar(url):
            kandidaten[url] = max(
                score,
                kandidaten.get(url, -1),
            )

    # Strukturierte Produktdaten
    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text(strip=True)

        if not raw:
            continue

        try:
            add(
                bild_aus_json(json.loads(raw), produkt_url),
                1000,
            )
        except (json.JSONDecodeError, TypeError):
            continue

    # Open Graph
    for meta in soup.select(
        'meta[property^="og:image"], meta[name="og:image"]'
    ):
        add(meta.get("content"), 900)

    # Bild-Tags und Lazy Loading
    for img in soup.find_all("img"):
        beschreibung = " ".join(
            str(img.get(attr, ""))
            for attr in (
                "alt", "title", "class", "id", "src",
                "data-src", "data-original",
            )
        ).lower()

        score = 100

        if any(word in beschreibung for word in (
            "product", "produkt", "article", "artikel",
            "gallery", "galerie", "zoom", "detail",
        )):
            score += 250

        if any(word in beschreibung for word in (
            "logo", "icon", "menu", "navigation",
            "payment", "trust",
        )):
            score -= 500

        for attr in (
            "src", "data-src", "data-original",
            "data-lazy-src", "data-image", "data-image-url",
        ):
            add(img.get(attr), score)

        for attr in ("srcset", "data-srcset"):
            for item in img.get(attr, "").split(","):
                parts = item.strip().split()

                if not parts:
                    continue

                size = 0

                if len(parts) > 1:
                    match = re.search(r"(\d+)", parts[1])

                    if match:
                        size = min(int(match.group(1)) // 10, 100)

                add(parts[0], score + size)

    return max(kandidaten, key=kandidaten.get) if kandidaten else ""


# ============================================================
# PRODUKTSEITE ANALYSIEREN
# ============================================================

def produktseite_analysieren(response):
    html = response.text or ""
    url = response.url

    if not html:
        return None, "", "", "", url, "Leere Antwort"

    if not ist_produkt_url(url):
        return None, "", "", "", url, "Keine Produktseite"

    soup = BeautifulSoup(html, "html.parser")
    article_id = produkt_id_from_url(url)

    title = produktbezeichnung(soup)

    if not title:
        title = (
            f"Buttinette Artikel {article_id}"
            if article_id
            else "Buttinette Produkt"
        )

    price = preis_aus_seite(soup, html)
    quantity = produktmenge(soup, title, url)
    image_url = produktbild_aus_html(html, url)

    if price is None:
        return None, title, quantity, image_url, url, "Preis nicht gefunden"

    return price, title, quantity, image_url, url, "OK"


# ============================================================
# SESSION, COOKIE-WALL UND SUCHANFRAGEN
# ============================================================

def session_erstellen() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    adapter = requests.adapters.HTTPAdapter(
        pool_connections=16,
        pool_maxsize=16,
        max_retries=0,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def cookies_akzeptieren(session):
    try:
        response = session.post(
            START_URL,
            data={
                "aktion": "cookie_wall",
                "accept_essenziell_cookies": "1",
            },
            timeout=TIMEOUT,
            allow_redirects=True,
        )
        return response
    except requests.RequestException as exc:
        debug("Cookie-Anfrage fehlgeschlagen: %s", exc)
        return None


def startseite_laden(session):
    try:
        response = session.get(
            START_URL,
            timeout=TIMEOUT,
            allow_redirects=True,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        debug("Startseite nicht erreichbar: %s", exc)
        return None

    html = response.text.lower()

    if (
        "cookie_wall" in html
        and "accept_essenziell_cookies" in html
    ):
        accepted = cookies_akzeptieren(session)

        if accepted is not None and accepted.ok:
            response = accepted

    return response


def get_response(session, url: str, **kwargs):
    if REQUEST_DELAY > 0:
        time.sleep(REQUEST_DELAY)

    return session.get(
        url,
        timeout=TIMEOUT,
        allow_redirects=True,
        **kwargs,
    )


def buttinette_suchen(session, suchbegriff: str):
    try:
        response = get_response(
            session,
            SEARCH_URL,
            params={"query": suchbegriff},
        )
    except requests.Timeout:
        return None, "Timeout"
    except requests.ConnectionError:
        return None, "Verbindung fehlgeschlagen"
    except requests.RequestException as exc:
        debug("Suchanfrage fehlgeschlagen: %s", exc)
        return None, "Webseite nicht erreichbar"

    if response.status_code == 404:
        return response, "404 - Nicht gefunden"

    if response.status_code != 200:
        return response, f"HTTP {response.status_code}"

    return response, "OK"


# ============================================================
# PRODUKTLINKS UND PAGINATION
# ============================================================

def produktlinks_aus_suchseite(response) -> list[str]:
    soup = BeautifulSoup(response.text, "html.parser")
    links = []
    gesehen = set()

    for anchor in soup.select("a[href]"):
        url = kanonische_url(anchor.get("href", ""), response.url)

        if ist_produkt_url(url) and url not in gesehen:
            gesehen.add(url)
            links.append(url)

    return links


def link_text(response, url: str) -> str:
    soup = BeautifulSoup(response.text, "html.parser")
    target = kanonische_url(url, response.url)

    for anchor in soup.select("a[href]"):
        href = kanonische_url(anchor.get("href", ""), response.url)

        if href == target:
            text = clean(anchor.get_text(" ", strip=True))

            if text:
                return text

    return ""


def naechste_suchseite(response) -> str:
    soup = BeautifulSoup(response.text, "html.parser")
    link = soup.select_one(
        ".rwd-pagination-wrapper a.next[href], a[rel='next'][href]"
    )

    if not link:
        return ""

    url = kanonische_url(link.get("href", ""), response.url)
    return url if url != kanonische_url(response.url) else ""


# ============================================================
# GRÖSSENVARIANTEN
# ============================================================

def produktvarianten_mit_groessen_aus_html(
    html: str,
    produkt_url: str,
) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    current = urlparse(produkt_url)

    current_match = re.search(
        r"-(\d{4,8})$",
        current.path.rstrip("/"),
    )

    if not current_match:
        return []

    family_path = current.path[:current_match.start()]
    variants = []
    seen = set()

    for option in soup.select("select option[value]"):
        value = clean(option.get("value"))

        if not value:
            continue

        variant_url = kanonische_url(value, produkt_url)
        parsed = urlparse(variant_url)

        match = re.search(
            r"-(\d{4,8})$",
            parsed.path.rstrip("/"),
        )

        if not match:
            continue

        if parsed.path[:match.start()] != family_path:
            continue

        size = clean(option.get_text(" ", strip=True))

        if not re.search(
            r"\d+(?:[.,]\d+)?\s*[x×]\s*\d+",
            size,
            re.I,
        ):
            continue

        if variant_url not in seen:
            seen.add(variant_url)
            variants.append((variant_url, size))

    return variants


def produktvarianten_aus_html(
    html: str,
    produkt_url: str,
) -> list[str]:
    current_id = produkt_id_from_url(produkt_url)

    return [
        url
        for url, _size in produktvarianten_mit_groessen_aus_html(
            html,
            produkt_url,
        )
        if produkt_id_from_url(url) != current_id
    ]


# ============================================================
# FARBVARIANTEN
# ============================================================

def extrahiere_farbvarianten(
    html: str,
    base_url: str,
) -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    select = soup.select_one(".cartbox-color-option select")

    if not select:
        return []

    variants = []
    seen = set()

    for option in select.select("option[value]"):
        color = clean(option.get_text(" ", strip=True))
        variant_url = kanonische_url(option.get("value", ""), base_url)

        if (
            not color
            or not ist_produkt_url(variant_url)
            or variant_url in seen
        ):
            continue

        seen.add(variant_url)
        image_url = bild_url_normalisieren(
            option.get("data-iconurl", ""),
            base_url,
        )

        variants.append({
            "color": color,
            "url": variant_url,
            "image_url": image_url,
        })

    return variants


def buttinette_farbvarianten(
    produkt_url: str,
    suchbegriff: str,
    produkttitel: str,
) -> list[dict]:
    session = session_erstellen()

    try:
        with _PRODUCT_HTML_CACHE_LOCK:
            product_html = _PRODUCT_HTML_CACHE.get(produkt_url)

        if product_html is None:
            response = get_response(session, produkt_url)
            response.raise_for_status()
            product_html = response.text
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Buttinette-Produktvarianten konnten nicht geladen werden: {exc}"
        ) from exc

    options = extrahiere_farbvarianten(
        product_html,
        produkt_url,
    )

    if not options:
        return []

    color_aliases = {
        "weiß": {"weiß", "weiss"},
        "weiss": {"weiß", "weiss"},
        "schwarz": {"schwarz"},
        "rot": {"rot"},
        "blau": {"blau", "hellblau"},
        "grün": {"grün", "gruen"},
        "gruen": {"grün", "gruen"},
        "gelb": {"gelb"},
        "pink": {"pink"},
        "rosa": {"rosa", "pink"},
    }

    requested_colors = set()

    for word in suchwoerter_normalisieren(suchbegriff):
        requested_colors.update(color_aliases.get(word, set()))

    # Nur filtern, wenn tatsächlich ein passender Treffer existiert.
    # So führt ein nicht erkannter Farbname nicht zu einer leeren Liste.
    if requested_colors:
        filtered = [
            option for option in options
            if option["color"].casefold() in requested_colors
        ]

        if filtered:
            options = filtered
    elif len(options) > 2:
        # Bei allgemeinen Suchen ohne Farbfilter nur die ersten 2 Varianten laden, um Netzwerkstau zu vermeiden.
        options = options[:2]

    base_title = re.sub(
        r"\s*,?\s*(?:blau|gelb|grün|gruen|hellblau|pink|rosa|rot|"
        r"schwarz|weiß|weiss)\s*$",
        "",
        clean(produkttitel),
        flags=re.I,
    )

    products = []

    def fetch_option(option):
        try:
            variant_response = get_response(session, option["url"])
            variant_response.raise_for_status()
        except requests.RequestException as exc:
            logger.warning(
                "Farbvariante nicht ladbar (%s): %s",
                option["url"],
                exc,
            )
            return None

        soup = BeautifulSoup(variant_response.text, "html.parser")
        price = preis_aus_seite(soup, variant_response.text)
        article_number = artikelnummer_formatieren(produkt_id_from_url(variant_response.url))

        if price is None or not article_number:
            debug("Variante ohne Preis oder Artikelnummer: %s", variant_response.url)
            return None

        image_url = (
            option["image_url"]
            or produktbild_aus_html(
                variant_response.text,
                variant_response.url,
            )
        )

        return {
            "title": f"{base_title} - {option['color']}".strip(" -"),
            "url": variant_response.url,
            "article_number": article_number,
            "price": price,
            "image_url": image_url,
            "color": option["color"],
        }

    if len(options) > 1:
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(fetch_option, opt) for opt in options]
            for future in futures:
                res = future.result()
                if res:
                    products.append(res)
    else:
        for option in options:
            res = fetch_option(option)
            if res:
                products.append(res)

    return products


# ============================================================
# KANDIDATENBEWERTUNG
# ============================================================

def produkt_kandidaten_score(
    titel: str,
    url: str,
    suchwoerter: list[str],
) -> int:
    title = clean(titel).lower()
    url_text = clean(url).lower()
    combined = f"{title} {url_text}"
    score = 0

    for word in suchwoerter:
        word_lower = word.lower()

        if word_lower in title:
            score += 100

        if word_lower in url_text:
            score += 40

        if re.search(
            r"\b" + re.escape(word_lower) + r"\b",
            title,
            re.I,
        ):
            score += 50

    if "fimo" in suchwoerter:
        if re.search(r"\bfimo\b", title, re.I):
            score += 120
        elif "fimo" in url_text:
            score += 80
        else:
            score -= 300

    if {"weiß", "weiss"} & set(suchwoerter):
        if re.search(r"\b(?:weiß|weiss)\b", title):
            score += 100
        elif re.search(r"\b(?:weiß|weiss)\b", url_text):
            score += 70
        else:
            score -= 80

    if "fimo" in suchwoerter:
        accessory_terms = (
            "acrylfarbe", "acryl farbe", "pinsel", "papier",
            "leinwand", "keilrahmen", "lack", "kleber",
            "bastelschere", "schere", "stift", "marker",
            "pappe", "karton", "stoff", "garn", "wolle",
            "perlen", "modellierwerkzeug", "werkzeug-set",
        )

        if any(term in combined for term in accessory_terms):
            score -= 250

    return score


# ============================================================
# PRODUKTSUCHE
# ============================================================

def buttinette_produktdaten(
    suchbegriff,
    *,
    alle_ergebnisse=False,
):
    """
    Sucht Produkte bei Buttinette Österreich.

    Einzelmodus:
        (preis, bezeichnung, menge, status, bild_url, produkt_url)

    Alle-Modus:
        Liste solcher Tupel.
    """
    query = clean(suchbegriff)
    display_number = normalisieren(query)
    words = suchwoerter_normalisieren(query)

    def failure(status, url=""):
        if alle_ergebnisse:
            return []
        return (None, "", "", status, "", url)

    if not query:
        debug("Buttinette X")
        return failure("Suchbegriff fehlt")

    session = session_erstellen()

    try:
        start_response = startseite_laden(session)

        if start_response is None:
            return failure("Webseite nicht erreichbar")

        response, search_status = buttinette_suchen(session, query)

        if response is None:
            return failure(search_status)

        # Direkte Produktweiterleitung
        if response.status_code == 200 and ist_produkt_url(response.url):
            result = produktseite_analysieren(response)
            row = (
                result[0],
                result[1],
                result[2],
                result[5],
                result[3],
                result[4],
            )

            debug(
                "Buttinette %s %s",
                display_number,
                "✓" if result[5] == "OK" else "X",
            )

            if alle_ergebnisse:
                return [row] if row[3] == "OK" else []

            return row

        if response.status_code != 200:
            return failure(search_status, response.url)

        # Suchseiten sammeln, mit Seitenlimit und Schleifenschutz.
        pages = [response]
        visited_pages = {kanonische_url(response.url)}

        if alle_ergebnisse:
            while len(pages) < MAX_SEARCH_PAGES:
                next_url = naechste_suchseite(pages[-1])

                if not next_url or next_url in visited_pages:
                    break

                try:
                    next_response = get_response(session, next_url)
                except requests.RequestException as exc:
                    logger.warning(
                        "Suchseite nicht ladbar (%s): %s",
                        next_url,
                        exc,
                    )
                    break

                if next_response.status_code != 200:
                    logger.warning(
                        "Suchseite lieferte HTTP %s: %s",
                        next_response.status_code,
                        next_url,
                    )
                    break

                visited_pages.add(next_url)
                pages.append(next_response)

        # Kandidaten sammeln und nach Suchbegriff bewerten.
        candidates = {}

        for page in pages:
            for product_url in produktlinks_aus_suchseite(page):
                title = link_text(page, product_url)
                score = produkt_kandidaten_score(
                    title,
                    product_url,
                    words,
                )

                previous = candidates.get(product_url)

                if previous is None or score > previous[0]:
                    candidates[product_url] = (score, title)

        if not candidates:
            debug("Buttinette %s X", display_number)
            return failure("Keine Produktseite gefunden", response.url)

        ranked = sorted(
            (
                (score, title, url)
                for url, (score, title) in candidates.items()
            ),
            key=lambda item: (
                -item[0],
                item[1].lower(),
                item[2],
            ),
        )

        debug("[Buttinette] Suchwörter: %s", words)
        debug("[Buttinette] Produktkandidaten: %d", len(ranked))

        for index, (score, title, url) in enumerate(ranked[:15], start=1):
            debug(
                "[Buttinette] Kandidat %d | Score %d | %s | %s",
                index,
                score,
                title or "-",
                url,
            )

        # Einzelmodus: nur die aussichtsreichsten Kandidaten prüfen.
        # Alle-Modus: mehr Kandidaten, aber mit Obergrenze.
        candidate_limit = (
            MAX_PRODUCTS_TO_CHECK
            if alle_ergebnisse
            else min(len(ranked), 15)
        )

        top_candidates = [item for item in ranked[:candidate_limit] if item[0] > 0]

        def process_candidate(c_info):
            candidate_score, candidate_title, product_url = c_info
            try:
                product_response = get_response(session, product_url)
                if product_response.status_code != 200:
                    return None
            except requests.RequestException:
                return None

            with _PRODUCT_HTML_CACHE_LOCK:
                _PRODUCT_HTML_CACHE[product_url] = product_response.text
                _PRODUCT_HTML_CACHE[product_response.url] = product_response.text
                if len(_PRODUCT_HTML_CACHE) > 500:
                    _PRODUCT_HTML_CACHE.clear()

            price, title, quantity, image_url, final_url, status = produktseite_analysieren(product_response)
            if status != "OK":
                return None

            end_score = produkt_kandidaten_score(title, final_url, words)
            if end_score <= 0:
                return None

            size_variants = produktvarianten_mit_groessen_aus_html(product_response.text, final_url) if alle_ergebnisse else []
            current_article = produkt_id_from_url(final_url)
            current_size = next((s for u, s in size_variants if produkt_id_from_url(u) == current_article), "")

            if current_size and not re.search(r"\d+(?:[.,]\d+)?\s*[x×]\s*\d+", title, re.I):
                title = f"{title}, {current_size}"

            row = (price, title, quantity, "OK", image_url, final_url)
            return (candidate_score + end_score, row, current_article, size_variants)

        results = []
        known_articles = set()
        variant_candidates = []

        if top_candidates:
            with ThreadPoolExecutor(max_workers=12) as executor:
                futures = [executor.submit(process_candidate, c) for c in top_candidates]
                for future in futures:
                    res = future.result()
                    if not res:
                        continue
                    tot_score, row, current_article, size_variants = res
                    article_key = current_article or kanonische_url(row[5])
                    if article_key not in known_articles:
                        results.append((tot_score, row))
                        known_articles.add(article_key)
                    variant_candidates.extend(
                        (tot_score, variant_url, variant_size)
                        for variant_url, variant_size in size_variants
                    )

            unique_variants = {}
            for candidate_score, variant_url, variant_size in variant_candidates:
                variant_article = produkt_id_from_url(variant_url)
                variant_key = (
                    variant_article
                    or kanonische_url(variant_url)
                )
                if (
                    not variant_article
                    or variant_article in known_articles
                    or variant_key in unique_variants
                ):
                    continue
                unique_variants[variant_key] = (
                    candidate_score,
                    variant_url,
                    variant_size,
                    variant_article,
                )

            def fetch_size_variant(candidate):
                candidate_score, variant_url, variant_size, variant_article = candidate
                try:
                    variant_response = get_response(session, variant_url)
                except requests.RequestException as exc:
                    logger.warning(
                        "Größenvariante nicht ladbar (%s): %s",
                        variant_url,
                        exc,
                    )
                    return None

                if variant_response.status_code != 200:
                    return None

                (
                    variant_price,
                    variant_title,
                    variant_quantity,
                    variant_image,
                    variant_final_url,
                    variant_status,
                ) = produktseite_analysieren(variant_response)

                if variant_status != "OK":
                    return None

                if not re.search(
                    r"\d+(?:[.,]\d+)?\s*[x×]\s*\d+",
                    variant_title,
                    re.I,
                ):
                    variant_title = f"{variant_title}, {variant_size}"

                variant_score = produkt_kandidaten_score(
                    variant_title,
                    variant_final_url,
                    words,
                )
                if variant_score <= 0:
                    return None

                return (
                    candidate_score + variant_score,
                    (
                        variant_price,
                        variant_title,
                        variant_quantity,
                        "OK",
                        variant_image,
                        variant_final_url,
                    ),
                    variant_article,
                )

            variant_workers = min(12, len(unique_variants))
            with ThreadPoolExecutor(max_workers=variant_workers or 1) as executor:
                futures = [
                    executor.submit(fetch_size_variant, candidate)
                    for candidate in unique_variants.values()
                ]
                for future in as_completed(futures):
                    variant_result = future.result()
                    if not variant_result:
                        continue
                    variant_score, variant_row, variant_article = variant_result
                    if variant_article in known_articles:
                        continue
                    results.append((variant_score, variant_row))
                    known_articles.add(variant_article)

        if not results:
            debug("Buttinette %s X", display_number)
            return failure("Kein verwertbares Produkt gefunden")

        results.sort(
            key=lambda item: (
                -item[0],
                item[1][1].lower(),
                item[1][5],
            )
        )

        rows = [row for _score, row in results]

        debug("[Buttinette] Bestes Produkt: %s", rows[0][1])
        debug("Buttinette %s ✓", display_number)

        return rows if alle_ergebnisse else rows[0]

    finally:
        session.close()


# ============================================================
# TESTAUSGABE
# ============================================================

def test_artikel(suchbegriff):
    (
        preis,
        bezeichnung,
        menge,
        status,
        produktbild_url,
        produkt_url,
    ) = buttinette_produktdaten(suchbegriff)

    print()
    art_nr = produkt_id_from_url(produkt_url) or "-"
    print(
        "Preis       :",
        f"{preis:.2f} €" if isinstance(preis, (int, float)) else preis,
    )
    print("Bezeichnung :", bezeichnung)
    print("Artikel-Nr. :", art_nr)
    print("Menge       :", menge)
    print("Status      :", status)
    print("Produktbild :", produktbild_url)
    print("Produkt-URL :", produkt_url)


# ============================================================
# CLI
# ============================================================

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Produktsuche bei Buttinette Österreich",
    )
    parser.add_argument(
        "--alle",
        action="store_true",
        help="Mehrere passende Produkte ausgeben",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Interne Debug-Ausgaben anzeigen",
    )
    parser.add_argument(
        "suchbegriff",
        nargs="*",
        help='Suchbegriff, z. B. "fimo 57g weiß"',
    )

    args = parser.parse_args(argv)

    global DEBUG
    DEBUG = args.debug

    logging.basicConfig(
        level=logging.DEBUG if DEBUG else logging.WARNING,
        format="%(levelname)s: %(message)s",
        force=True,
    )

    query = " ".join(args.suchbegriff).strip() or "fimo 57g weiß"

    if not args.alle:
        test_artikel(query)
        return 0

    results = buttinette_produktdaten(
        query,
        alle_ergebnisse=True,
    )

    if not results:
        print("Keine passenden Produkte gefunden.")
        return 1

    for index, row in enumerate(results, start=1):
        price, title, quantity, status, image_url, product_url = row
        art_nr = produkt_id_from_url(product_url) or "-"

        print(f"{index}. {title}")
        print("   Artikel-Nr. :", art_nr)
        print(
            "   Preis       :",
            f"{price:.2f} €" if isinstance(price, (int, float)) else price,
        )
        print("   Menge       :", quantity)
        print("   Status      :", status)
        print("   Produktbild :", image_url)
        print("   Produkt-URL :", product_url)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
