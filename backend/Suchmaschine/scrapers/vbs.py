#!/usr/bin/env python3

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup


# ============================================================
# KONFIGURATION
# ============================================================

BASE_URL = "https://www.vbs-hobby.at"
SEARCH_URL = BASE_URL + "/suche/?q={}"

MAX_WORKERS = 16

TIMEOUT = (3, 10)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}


# ============================================================
# FARBEN
# ============================================================

COLOR_MAP = {
    "weiß": {"white", "weiss"},
    "weiss": {"white", "weiss"},

    "schwarz": {"black", "schwarz"},
    "rot": {"red", "rot"},
    "blau": {"blue", "blau"},
    "grün": {"green", "grun", "gruen"},
    "gruen": {"green", "grun", "gruen"},
    "gelb": {"yellow", "gelb"},
    "orange": {"orange"},
    "pink": {"pink"},
    "rosa": {"pink", "rosa"},
    "lila": {"purple", "lila", "violett"},
    "violett": {"purple", "lila", "violett"},
    "braun": {"brown", "braun"},
    "grau": {"grey", "gray", "grau"},
}


# ============================================================
# THREAD-LOKALE SESSION
# ============================================================

_thread_local = threading.local()


def create_session():
    session = requests.Session()

    session.headers.update(HEADERS)

    adapter = requests.adapters.HTTPAdapter(
        pool_connections=MAX_WORKERS,
        pool_maxsize=MAX_WORKERS,
        max_retries=0,
    )

    session.mount("https://", adapter)
    session.mount("http://", adapter)

    return session


def get_session():
    session = getattr(
        _thread_local,
        "session",
        None,
    )

    if session is None:
        session = create_session()
        _thread_local.session = session

    return session


# ============================================================
# HTTP
# ============================================================

def get(url: str) -> str:
    session = get_session()

    response = session.get(
        url,
        timeout=TIMEOUT,
    )

    response.raise_for_status()

    return response.text


# ============================================================
# TEXT
# ============================================================

def normalize(value) -> str:
    if value is None:
        return ""

    value = str(value).strip().lower()

    replacements = {
        "ä": "a",
        "ö": "o",
        "ü": "u",
        "ß": "ss",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    value = re.sub(
        r"\s+",
        " ",
        value,
    )

    return value


def get_parser():
    try:
        import lxml  # noqa: F401

        return "lxml"

    except ImportError:

        return "html.parser"


PARSER = get_parser()


# ============================================================
# SUCHWÖRTER
# ============================================================

def get_search_words(search: str) -> list[str]:

    normalized = normalize(search)

    words = []

    for word in normalized.split():

        if len(word) < 2:
            continue

        if word not in words:
            words.append(word)

    return words


def get_requested_colors(search: str) -> set[str]:

    colors = set()

    for word in get_search_words(search):

        if word in COLOR_MAP:

            colors.update(
                COLOR_MAP[word]
            )

    return colors


# ============================================================
# PRODUKTLINKS
# ============================================================

def extract_product_links(
    html: str,
) -> list[str]:

    soup = BeautifulSoup(
        html,
        PARSER,
    )

    result = []
    seen = set()

    for a in soup.find_all(
        "a",
        href=True,
    ):

        href = a.get("href")

        if not href:
            continue

        url = urljoin(
            BASE_URL,
            href,
        )

        parsed = urlparse(url)

        if parsed.netloc not in {
            "www.vbs-hobby.at",
            "vbs-hobby.at",
        }:
            continue

        path = parsed.path.rstrip("/")

        if not path:
            continue

        # ----------------------------------------------------
        # Variante 1:
        # klassische VBS-Produkt-URL
        #
        # /produktname-a12345
        # ----------------------------------------------------

        is_classic_product = bool(
            re.search(
                r"-a\d+$",
                path,
                re.I,
            )
        )

        # ----------------------------------------------------
        # Variante 2:
        # VBS kann URLs mit /p/ oder ähnlicher Struktur
        # verwenden. Diese werden nur akzeptiert, wenn
        # der Link eindeutig wie ein Produkt aussieht.
        # ----------------------------------------------------

        lower_path = path.lower()

        is_product_path = (
            "/artikel/" in lower_path
            or "/produkt/" in lower_path
            or "/product/" in lower_path
            or "/p/" in lower_path
        )

        if not (
            is_classic_product
            or is_product_path
        ):
            continue

        if path in seen:
            continue

        seen.add(path)

        clean_url = (
            f"{parsed.scheme}://"
            f"{parsed.netloc}"
            f"{parsed.path}"
        )

        result.append(
            clean_url
        )

    return result


# ============================================================
# JSON-LD
# ============================================================

def iter_jsonld_objects(value):

    if isinstance(value, dict):

        yield value

        for child in value.values():

            yield from iter_jsonld_objects(
                child
            )

    elif isinstance(value, list):

        for child in value:

            yield from iter_jsonld_objects(
                child
            )


def extract_jsonld_products(
    html: str,
) -> list[dict]:

    soup = BeautifulSoup(
        html,
        PARSER,
    )

    products = []

    scripts = soup.find_all(
        "script",
        attrs={
            "type": re.compile(
                r"application/ld\+json",
                re.I,
            )
        },
    )

    for script in scripts:

        raw = script.string

        if raw is None:
            raw = script.get_text()

        if not raw:
            continue

        raw = raw.strip()

        if not raw:
            continue

        try:

            data = json.loads(
                raw
            )

        except (
            json.JSONDecodeError,
            TypeError,
            ValueError,
        ):

            continue

        for obj in iter_jsonld_objects(
            data
        ):

            if not isinstance(
                obj,
                dict,
            ):
                continue

            product_type = obj.get(
                "@type"
            )

            if isinstance(
                product_type,
                list,
            ):

                is_product = (
                    "Product"
                    in product_type
                )

            else:

                is_product = (
                    product_type
                    == "Product"
                )

            if not is_product:
                continue

            if (
                obj.get("name")
                or obj.get("offers")
            ):

                products.append(
                    obj
                )

    return products


# ============================================================
# ANGEBOT
# ============================================================

def get_offer(product: dict) -> dict:

    offers = product.get(
        "offers"
    )

    if isinstance(
        offers,
        dict,
    ):

        return offers

    if isinstance(
        offers,
        list,
    ):

        for offer in offers:

            if isinstance(
                offer,
                dict,
            ):

                return offer

    return {}


# ============================================================
# BILD
# ============================================================

def get_image_url(product: dict) -> str:
    candidates = [
        product.get("image"),
        product.get("image_url"),
        product.get("imageUrl"),
        product.get("thumbnailUrl"),
        product.get("thumbnail"),
    ]

    for candidate in candidates:
        value = _flatten_image_candidate(candidate)
        if value:
            return value

    return ""


def _flatten_image_candidate(candidate):
    if candidate is None:
        return ""

    if isinstance(candidate, str):
        return candidate.strip()

    if isinstance(candidate, dict):
        for key in ("url", "src", "contentUrl", "image_url", "imageUrl"):
            value = candidate.get(key)
            if value:
                result = _flatten_image_candidate(value)
                if result:
                    return result
        return ""

    if isinstance(candidate, list):
        for item in candidate:
            value = _flatten_image_candidate(item)
            if value:
                return value

    return ""


def extract_thumbnail_url(html: str) -> str:
    soup = BeautifulSoup(html, PARSER)

    link = soup.select_one(
        'link[rel="preload"][as="image"][href*="thumbs/"]'
    )
    if link and link.get("href"):
        return urljoin(BASE_URL, link.get("href"))

    image = soup.select_one('img[src*="thumbs/"]')
    if image and image.get("src"):
        return urljoin(BASE_URL, image.get("src"))

    match = re.search(
        r'["\'](/media/prodimg/[^"\']*thumbs/[^"\']+)',
        html,
    )
    if match:
        return urljoin(BASE_URL, match.group(1))

    return ""


# ============================================================
# ARTIKEL / VARIANTE
# ============================================================

def get_variant_id(
    url: str,
) -> str:

    if not url:
        return ""

    parsed = urlparse(
        url
    )

    query = parse_qs(
        parsed.query
    )

    for name in (
        "varid",
        "vcode",
        "variant",
        "variantid",
    ):

        values = query.get(
            name
        )

        if values:

            return values[0]

    return ""


def get_product_id(
    url: str,
) -> str:

    path = urlparse(
        url
    ).path

    match = re.search(
        r"-a(\d+)/?$",
        path,
        re.I,
    )

    if match:

        return match.group(1)

    # Falls VBS eine andere URL verwendet,
    # versuchen wir eine numerische ID.
    match = re.search(
        r"(?:/|[-_])(\d{4,})(?:/)?$",
        path,
    )

    if match:

        return match.group(1)

    return ""


# ============================================================
# FARBE
# ============================================================

def product_color_text(
    product: dict,
) -> str:

    values = []

    for key in (
        "color",
        "colour",
        "farbe",
    ):

        value = product.get(
            key
        )

        if value:

            values.append(
                str(value)
            )

    return " ".join(
        values
    )


# ============================================================
# PRODUKT MATCHING
# ============================================================

def product_matches(
    product: dict,
    search: str,
) -> bool:

    name = normalize(
        product.get("name")
    )

    description = normalize(
        product.get("description")
    )

    brand = normalize(
        product.get("brand")
    )

    category = normalize(
        product.get("category")
    )

    color = normalize(
        product_color_text(
            product
        )
    )

    sku = normalize(
        product.get("sku")
    )

    product_id = normalize(
        product.get("product_id")
    )

    varid = normalize(
        product.get("varid")
    )

    text = " ".join(
        (
            name,
            description,
            brand,
            category,
            color,
            sku,
            product_id,
            varid,
        )
    )

    words = get_search_words(
        search
    )

    requested_colors = (
        get_requested_colors(
            search
        )
    )

    # --------------------------------------------------------
    # Normale Suchbegriffe
    # --------------------------------------------------------

    for word in words:

        # Farben separat behandeln
        if word in COLOR_MAP:
            continue

        if word not in text:

            return False

    # --------------------------------------------------------
    # Farbe
    # --------------------------------------------------------

    if requested_colors:

        color_found = False

        for color_word in requested_colors:

            aliases = COLOR_MAP.get(
                color_word,
                {color_word},
            )

            for alias in aliases:

                if re.search(
                    rf"\b{re.escape(alias)}\b",
                    color,
                ):

                    color_found = True
                    break

            if color_found:
                break

        # Farbe steht manchmal nicht im
        # JSON-LD-Feld "color", sondern nur
        # im Produktnamen.
        if not color_found:

            for color_word in requested_colors:

                aliases = COLOR_MAP.get(
                    color_word,
                    {color_word},
                )

                for alias in aliases:

                    if re.search(
                        rf"\b{re.escape(alias)}\b",
                        name,
                    ):

                        color_found = True
                        break

                if color_found:
                    break

        if not color_found:

            return False

    return True


# ============================================================
# RESULT
# ============================================================

def make_result(
    product: dict,
    page_url: str,
) -> dict:

    offer = get_offer(
        product
    )

    variant_url = (
        offer.get("url")
        or product.get("url")
        or page_url
    )

    variant_url = urljoin(
        BASE_URL,
        variant_url,
    )

    return {
        "name": str(
            product.get(
                "name",
                "",
            )
        ).strip(),

        "product_id": get_product_id(
            page_url
        ),

        "varid": get_variant_id(
            variant_url
        ),

        "color": (
            product.get("_variant_name")
            or product.get("color")
            or product.get("colour")
            or product.get("farbe")
        ),

        "price": offer.get(
            "price"
        ),

        "currency": offer.get(
            "priceCurrency",
            "EUR",
        ),

        "sku": product.get(
            "sku"
        ),

        "gtin13": product.get(
            "gtin13"
        ),

        "availability": offer.get(
            "availability"
        ),

        "url": variant_url,

        "page_url": page_url,

        "description": product.get(
            "description"
        ),

        "image_url": (
            get_image_url(
                product
            )
            or product.get("_thumbnail_url")
        ),

        "brand": product.get(
            "brand"
        ),

        "category": product.get(
            "category"
        ),
    }


# ============================================================
# EINZELNE PRODUKTSEITE
# ============================================================

def extract_variant_names(html: str) -> dict[str, str]:
    """varid → Variantenname (z. B. '228658' → 'Neutralgrau')."""
    out: dict[str, str] = {}
    for m in re.finditer(
        r'data-vproduct="(\d+)"[^>]*>.*?element_artikel_varianten_text[^>]*>\s*([^<]+?)\s*<',
        html, re.S,
    ):
        vid, name = m.group(1), m.group(2).strip()
        if name:
            out[vid] = name
    return out


def fetch_product(
    url: str,
):

    try:

        html = get(
            url
        )

        products = (
            extract_jsonld_products(
                html
            )
        )

        thumbnail_url = extract_thumbnail_url(html)
        var_map = extract_variant_names(html)
        for product in products:
            if thumbnail_url:
                product["_thumbnail_url"] = thumbnail_url
            offer = get_offer(product)
            vurl = offer.get("url") or product.get("url") or url
            vid = get_variant_id(vurl)
            if vid and vid in var_map:
                product["_variant_name"] = var_map[vid]

        return (
            url,
            products,
        )

    except (
        requests.RequestException,
        ValueError,
        TypeError,
    ):

        return (
            url,
            [],
        )

    except Exception:

        return (
            url,
            [],
        )


# ============================================================
# DUPLIKATE
# ============================================================

def deduplicate(
    results: list[dict],
) -> list[dict]:

    seen = set()
    output = []

    for item in results:

        url = (
            item.get("url")
            or ""
        )

        sku = (
            item.get("sku")
            or ""
        )

        gtin = (
            item.get("gtin13")
            or ""
        )

        product_id = (
            item.get("product_id")
            or ""
        )

        varid = (
            item.get("varid")
            or ""
        )

        if url:

            parsed = urlparse(
                url
            )

            clean_url = (
                f"{parsed.netloc}"
                f"{parsed.path}"
            ).rstrip("/")

        else:

            clean_url = ""

        key = (
            clean_url.lower(),
            str(sku).lower(),
            str(gtin).lower(),
            str(product_id).lower(),
            str(varid).lower(),
        )

        # Falls gar keine brauchbare ID vorhanden ist,
        # nicht alles auf einen leeren Key zusammenwerfen.
        if not any(key):

            key = (
                item.get("name", ""),
                item.get("price", ""),
            )

        if key in seen:
            continue

        seen.add(key)

        output.append(
            item
        )

    return output


# ============================================================
# HAUPT-SUCHFUNKTION
#
# Diese Funktion wird von main.py aufgerufen:
#
#     vbs.search(query)
#
# ============================================================

def search(
    query: str,
) -> list[dict]:

    query = str(
        query or ""
    ).strip()

    if not query:

        print(
            "[VBS] Leere Suchanfrage."
        )

        return []

    print(
        f"[VBS] Suche: {query}"
    )

    # --------------------------------------------------------
    # Suchseite
    # --------------------------------------------------------

    search_url = SEARCH_URL.format(
        quote(
            query,
            safe="",
        )
    )

    print(
        f"[VBS] Such-URL: {search_url}"
    )

    # Prüfe ob VBS die Suche auf eine Produktdetailseite umleitet
    try:
        import requests as _req
        _session = get_session()
        _resp = _session.get(search_url, timeout=TIMEOUT, allow_redirects=True)
        _final_url = _resp.url
        if _final_url != search_url and "/suche/" not in _final_url:
            print(f"[VBS] Redirect zu Produktdetailseite: {_final_url}")
            search_html = _resp.text
            product_links = [_final_url]
        else:
            search_html = _resp.text
            product_links = extract_product_links(search_html)
    except Exception as exc:
        print(
            f"[VBS] Suchseite Fehler: "
            f"{type(exc).__name__}: {exc}"
        )
        return []

    print(
        f"[VBS] Produktlinks: "
        f"{len(product_links)}"
    )

    if not product_links:

        print(
            "[VBS] Keine Produktlinks gefunden."
        )

        return []

    # Überspringe die normale extract_product_links-Logik
    _skip_extract = True

    # --------------------------------------------------------
    # Produktlinks
    # --------------------------------------------------------

    # (product_links already set above)

    # --------------------------------------------------------
    # Produktseiten parallel laden
    # --------------------------------------------------------

    results = []

    workers = min(
        MAX_WORKERS,
        len(product_links),
    )

    with ThreadPoolExecutor(
        max_workers=workers
    ) as executor:

        futures = {
            executor.submit(
                fetch_product,
                url,
            ): url
            for url in product_links
        }

        for future in as_completed(
            futures
        ):

            try:

                page_url, products = (
                    future.result()
                )

            except Exception as exc:

                print(
                    f"[VBS] Produktfehler: "
                    f"{type(exc).__name__}: {exc}"
                )

                continue

            for product in products:

                product["product_id"] = get_product_id(page_url)
                product["varid"] = get_variant_id(page_url)

                if not product_matches(
                    product,
                    query,
                ):

                    continue

                result = make_result(
                    product,
                    page_url,
                )

                if not result.get(
                    "name"
                ):

                    continue

                results.append(
                    result
                )

    # --------------------------------------------------------
    # Duplikate
    # --------------------------------------------------------

    results = deduplicate(
        results
    )

    print(
        f"[VBS] Treffer: "
        f"{len(results)}"
    )

    return results


# ============================================================
# DIREKTER TEST
# ============================================================

def main():

    import sys

    if len(sys.argv) > 1:

        query = " ".join(
            sys.argv[1:]
        )

    else:

        query = input(
            "VBS Suchbegriff: "
        ).strip()

    results = search(
        query
    )

    print()

    print(
        "=" * 80
    )

    print(
        f"VBS: {len(results)} Treffer"
    )

    print(
        "=" * 80
    )

    for index, item in enumerate(
        results,
        1,
    ):

        print()
        print(
            f"{index}. "
            f"{item.get('name', '-')}"
        )

        print(
            f"   Preis: "
            f"{item.get('price') or '-'}"
        )

        print(
            f"   Farbe: "
            f"{item.get('color') or '-'}"
        )

        print(
            f"   Artikel: "
            f"{item.get('sku') or item.get('product_id') or '-'}"
        )

        print(
            f"   URL: "
            f"{item.get('url') or '-'}"
        )


if __name__ == "__main__":
    main()

