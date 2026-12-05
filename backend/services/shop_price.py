"""Direkte Preis-/Artikel-Lookup je Shop (Article-Number -> Preis).

Portiert aus dem bewährten Projekt "Preisaktualisierung" (boesner.py, irseer.py,
winkler.py, vbs.py, opitec.py, buttinette.py). Diese Funktionen suchen einen
Artikel direkt über die Artikelnummer im jeweiligen Shop und liefern den Preis
sowie Bezeichnung, Bild und Produkt-URL. Sie sind robuster als die reine
Produktseiten-Parserung, weil sie die Shop-eigenen Direktbestell-/AJAX-Endpunkte
nutzen (z. B. Boesner directorder, Winkler ItemPrices).

Rückgabe-Konvention je Funktion:
    (price: float | None, name: str, status: str, image_url: str, product_url: str)

`lookup(supplier, article_number, title)` ist der zentrale Einstieg und liefert
ein dict (price/title/image_url/product_url/status) oder None.
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
from typing import Any
from urllib.parse import quote, urljoin

import requests
import requests.adapters
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Thread-lokale Session (requests.Session ist nicht thread-safe)
# ---------------------------------------------------------------------------

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-AT,de;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}

_local = threading.local()


def _session() -> requests.Session:
    sess = getattr(_local, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update(_HEADERS)
        adapter = requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=50, max_retries=1)
        sess.mount("http://", adapter)
        sess.mount("https://", adapter)
        _local.session = sess
    return sess


def _preis_zu_float(wert) -> float | None:
    if wert is None:
        return None
    if isinstance(wert, (int, float)):
        return float(wert) if float(wert) > 0 else None
    text = str(wert).replace("\xa0", " ").replace("EUR", "").replace("€", "").strip()
    match = re.search(r"(\d{1,6}(?:[.,]\d{1,2})?)", text)
    if not match:
        return None
    zahl = match.group(1)
    try:
        if "," in zahl:
            zahl = zahl.replace(".", "").replace(",", ".")
        val = float(zahl)
        return val if val > 0 else None
    except Exception:
        return None


# ===========================================================================
# BOESNER – Directorder-API + Shopware-Ajax
# ===========================================================================

BOESNER_BASIS = "https://www.boesner.at"
BOESNER_SEARCH_AJAX = f"{BOESNER_BASIS}/ajaxSearch?sSearch={{}}"
BOESNER_DIRECTORDER = f"{BOESNER_BASIS}/directorder/ajaxSearch?searchterm={{}}"
TIMEOUT = (5, 10)


def _boesner_bild(p: dict) -> str:
    img = p.get("images") or p.get("image") or p.get("mainImage") or p.get("media") or p.get("cover")
    if isinstance(img, dict):
        url = img.get("file") or img.get("path") or img.get("source") or img.get("url")
        if not url and isinstance(img.get("thumbnails"), list) and img["thumbnails"]:
            url = img["thumbnails"][0].get("source") or img["thumbnails"][0].get("file")
        return urljoin(BOESNER_BASIS, str(url or "").strip()) if url else ""
    if isinstance(img, list) and img:
        first = img[0]
        if isinstance(first, dict):
            url = first.get("file") or first.get("source") or first.get("path") or first.get("url")
            return urljoin(BOESNER_BASIS, str(url or "").strip()) if url else ""
        if isinstance(first, str) and first.strip():
            return urljoin(BOESNER_BASIS, first.strip())
    elif isinstance(img, str) and img.strip():
        return urljoin(BOESNER_BASIS, img.strip())
    return ""


def _boesner_produkt_aus_html(html_text: str, base_url: str):
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("@type") == "Product":
                    name = item.get("name") or ""
                    offers = item.get("offers") or {}
                    price = None
                    if isinstance(offers, dict):
                        price = _preis_zu_float(offers.get("price"))
                    elif isinstance(offers, list) and offers:
                        price = _preis_zu_float(offers[0].get("price"))
                    img = item.get("image")
                    img_url = ""
                    if isinstance(img, str):
                        img_url = urljoin(base_url, img)
                    elif isinstance(img, list) and img:
                        img_url = urljoin(base_url, str(img[0]))
                    if name and price is not None:
                        return price, name, img_url
        except Exception:
            continue
    name = ""
    h1 = soup.find("h1")
    if h1:
        name = h1.get_text(" ", strip=True)
    price = None
    meta_price = soup.find("meta", property="product:price:amount") or soup.find("meta", itemprop="price")
    if meta_price:
        price = _preis_zu_float(meta_price.get("content"))
    if not price:
        price_elem = soup.select_one(".product-price, .price, [class*='price']")
        if price_elem:
            price = _preis_zu_float(price_elem.get_text(" ", strip=True))
    img_url = ""
    meta_img = soup.find("meta", property="og:image") or soup.find("meta", name="twitter:image")
    if meta_img:
        img_url = urljoin(base_url, meta_img.get("content", ""))
    if name and price is not None:
        return price, name, img_url
    return None


def boesner_produktdaten(artikelnummer: str):
    sku = str(artikelnummer or "").strip()
    if not sku:
        return None, "", "Artikelnummer fehlt", "", ""
    # 1. Directorder-API (JSON)
    for versuch in range(3):
        try:
            resp = _session().get(BOESNER_DIRECTORDER.format(quote(sku)), timeout=TIMEOUT)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("success") and data.get("data", {}).get("products"):
                    for p in data["data"]["products"]:
                        searchterm = str(p.get("searchterm", "")).strip().lower()
                        if searchterm == sku.lower() or sku.lower() in searchterm:
                            name = p.get("name") or p.get("mainName") or ""
                            price_obj = p.get("prices") or {}
                            price = _preis_zu_float(
                                price_obj.get("calculatedPrice")
                                or price_obj.get("price")
                                or price_obj.get("netPrice")
                            )
                            raw_url = p.get("url") or p.get("detailUrl") or p.get("link") or ""
                            prod_url = (
                                urljoin(BOESNER_BASIS, str(raw_url).strip())
                                if raw_url
                                else f"{BOESNER_BASIS}/search?sSearch={quote(sku)}"
                            )
                            if name and price is not None:
                                return price, name, "OK", _boesner_bild(p), prod_url
            break
        except Exception:
            if versuch < 2:
                time.sleep(0.5 * (versuch + 1))
            continue
    # 2. Shopware-Ajax-Suche
    for versuch in range(3):
        try:
            resp = _session().get(BOESNER_SEARCH_AJAX.format(quote(sku)), timeout=TIMEOUT)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "html.parser")
                for a in soup.select("a.search-result--link, a[title]"):
                    prod_href = urljoin(BOESNER_BASIS, a.get("href", ""))
                    if prod_href and "/search" not in prod_href:
                        resp_prod = _session().get(prod_href, timeout=TIMEOUT, allow_redirects=True)
                        if resp_prod.status_code == 200:
                            extracted = _boesner_produkt_aus_html(resp_prod.text, resp_prod.url)
                            if extracted:
                                preis, name, bild = extracted
                                return preis, name, "OK", bild, resp_prod.url
            return None, "", "Nicht gefunden", "", ""
        except Exception:
            if versuch < 2:
                time.sleep(0.5 * (versuch + 1))
            continue
    return None, "", "Fehler", "", ""


# ===========================================================================
# IRSEER / IKV
# ===========================================================================

IRSEER_BASIS = "https://ikv-shop.de"
IRSEER_SEARCH = f"{IRSEER_BASIS}/search?search={{}}"


def _sku_normalisieren(wert) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", str(wert or "")).casefold()


def _irseer_produkt_aus_html(html_text: str, base_url: str, *, sku: str | None = None):
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    base = base_url or ""
    h1_el = soup.find("h1")
    h1_txt = h1_el.get_text(" ", strip=True) if h1_el else ""
    ist_suchergebnis = "/search" in base and re.search(r"Suchergebnisse?\s+f[uü]r", h1_txt, re.IGNORECASE)
    hat_detail = bool(soup.select_one(".product-detail, .product-detail-ordernumber, [itemprop='sku']"))
    if ist_suchergebnis and not hat_detail:
        return None
    if "/search" in base and not hat_detail:
        can = soup.find("link", rel="canonical")
        ogu = soup.find("meta", property="og:url")
        ziel = (can.get("href") if can else "") or (ogu.get("content") if ogu else "")
        if "/p/" not in (ziel or ""):
            return None
    name = h1_txt
    if not name:
        meta_title = soup.find("meta", property="og:title")
        if meta_title:
            name = meta_title.get("content", "").strip()
    if sku:
        sku_quellen = []
        for sel in (".product-detail-ordernumber", ".product-ordernumber", "[itemprop='sku']"):
            el = soup.select_one(sel)
            if el:
                sku_quellen.append(el.get("content") or el.get_text(" ", strip=True))
        meta_sku = soup.find("meta", itemprop="sku")
        if meta_sku and meta_sku.get("content"):
            sku_quellen.append(meta_sku.get("content"))
        erwartete_sku = _sku_normalisieren(sku)
        if not erwartete_sku or not any(_sku_normalisieren(q) == erwartete_sku for q in sku_quellen):
            return None
    price = None
    meta_price = soup.find("meta", property="product:price:amount") or soup.find("meta", itemprop="price")
    if meta_price:
        price = _preis_zu_float(meta_price.get("content"))
    if not price:
        for sel in (".product-detail-price", "[itemprop='price']", ".price--default", ".product-price"):
            price_elem = soup.select_one(sel)
            if not price_elem:
                continue
            txt = price_elem.get_text(" ", strip=True)
            m = re.search(r"(\d{1,5}(?:[.,]\d{1,2})?)\s*€", txt)
            price = _preis_zu_float(m.group(1)) if m else _preis_zu_float(txt)
            if price:
                break
    img_url = ""
    meta_img = soup.find("meta", property="og:image")
    if meta_img:
        img_url = urljoin(base, meta_img.get("content", ""))
    if not img_url:
        img_elem = soup.select_one(".gallery-slider-item img, .product-image img")
        if img_elem:
            src = img_elem.get("src") or img_elem.get("data-src") or ""
            img_url = urljoin(base, src)
    if name and price is not None:
        if "/search" in base:
            can = soup.find("link", rel="canonical")
            ogu = soup.find("meta", property="og:url")
            ziel = (can.get("href") if can else "") or (ogu.get("content") if ogu else "")
            if "/p/" in (ziel or ""):
                base = urljoin(base, ziel)
        return price, name, img_url
    return None


def irseer_produktdaten(artikelnummer: str):
    sku = str(artikelnummer or "").lstrip("'").strip()
    if not sku:
        return None, "", "Artikelnummer fehlt", "", ""
    url = IRSEER_SEARCH.format(quote(sku))
    letzter_fehler = None
    for versuch in range(3):
        try:
            resp = _session().get(url, timeout=(3, 5), allow_redirects=True)
            if resp.status_code == 200:
                final_url = resp.url
                html_text = resp.text
                extracted = _irseer_produkt_aus_html(html_text, final_url, sku=sku)
                if extracted:
                    preis, name, bild = extracted
                    ziel = final_url
                    can = BeautifulSoup(html_text, "html.parser").find("link", rel="canonical")
                    if can and can.get("href") and "/p/" in can.get("href"):
                        ziel = urljoin(final_url, can.get("href"))
                    return preis, name, "OK", bild, ziel
                # Suchergebnisliste: SKU-Text suchen, Link zu /p/ folgen
                soup = BeautifulSoup(html_text, "html.parser")
                sku_pat = re.compile(r"\b" + re.escape(sku) + r"\b", re.IGNORECASE)
                kandidaten = []
                gesehen = set()
                for t in soup.find_all(string=sku_pat):
                    p = t.parent
                    for _ in range(12):
                        if not p:
                            break
                        a = p.select_one('a[href*="/p/"]') if hasattr(p, "select_one") else None
                        if a and a.get("href"):
                            href = urljoin(final_url, a["href"]).split("#", 1)[0]
                            if "/p/" in href and href not in gesehen:
                                gesehen.add(href)
                                kandidaten.append(href)
                            break
                        p = getattr(p, "parent", None)
                for href in kandidaten:
                    try:
                        resp_prod = _session().get(href, timeout=(3, 5), allow_redirects=True)
                    except Exception:
                        continue
                    if resp_prod.status_code != 200:
                        continue
                    prod_extracted = _irseer_produkt_aus_html(resp_prod.text, resp_prod.url, sku=sku)
                    if not prod_extracted:
                        continue
                    preis, name, bild = prod_extracted
                    return preis, name, "OK", bild, resp_prod.url
            return None, "", "Nicht gefunden", "", ""
        except Exception as e:
            letzter_fehler = e
            if versuch < 2:
                time.sleep(2.0 * (versuch + 1))
            continue
    return None, "", "Webseite nicht erreichbar", "", ""


# ===========================================================================
# WINKLER – Suche + AJAX + Direktlink + ItemPrices
# ===========================================================================

WINKLER_BASE = "https://www.winklerschulbedarf.com"
WINKLER_AT = f"{WINKLER_BASE}/at"
WINKLER_DE = f"{WINKLER_BASE}/de"
WINKLER_SEARCH = f"{WINKLER_AT}/Items/Search?Keyword={{}}"
WINKLER_SEARCH_RESULT = f"{WINKLER_AT}/Items/SearchResult"


def _winkler_artikelnummer_im_text(text, artikelnummer) -> bool:
    if not text:
        return False
    artikelnummer = str(artikelnummer).strip()
    return bool(re.search(rf"(?<!\d){re.escape(artikelnummer)}(?!\d)", str(text)))


def _winkler_artikelnummer_pruefen(soup, artikelnummer) -> bool:
    artikelnummer = str(artikelnummer).strip()
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
        except Exception:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if not isinstance(item, dict):
                continue
            if str(item.get("sku") or "").strip() == artikelnummer:
                return True
            if str(item.get("mpn") or "").strip() == artikelnummer:
                return True
    text = soup.get_text(" ", strip=True)
    if re.search(
        rf"(Art\.\s*Nr\.?|Artikelnummer|Artikelnr\.?|Cikkszám)\s*[:.]?\s*{re.escape(artikelnummer)}\b",
        text,
        re.IGNORECASE,
    ):
        return True
    return _winkler_artikelnummer_im_text(text, artikelnummer)


PACK_SIZE_RE = re.compile(r"(\d{1,5})\s*(?:Stk|St\.?)\s*\.?/\s*(?:Pkg|Packung)", re.I)
UNIT_PRICE_RE = re.compile(r"(\d{1,6}(?:[.,]\d{1,2})?)\s*(?:€|EUR)?\s*/\s*(?:St(?:ü|ue)ck|Stk\.?|St\.)", re.I)

def pack_size_from_text(text) -> int | None:
    m = PACK_SIZE_RE.search(str(text or ""))
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None

def unit_price_from_text(text) -> float | None:
    m = UNIT_PRICE_RE.search(str(text or ""))
    return _preis_zu_float(m.group(1)) if m else None

def _price_is_unit_price(text) -> bool:
    return bool(UNIT_PRICE_RE.search(str(text or "")))


def _winkler_preis_finden(soup) -> float | None:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
        except Exception:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "Product":
                offers = item.get("offers")
                if isinstance(offers, dict):
                    p = _preis_zu_float(offers.get("price"))
                    if p is not None:
                        return p
                elif isinstance(offers, list):
                    for offer in offers:
                        if isinstance(offer, dict):
                            p = _preis_zu_float(offer.get("price"))
                            if p is not None:
                                return p
            if item.get("@type") == "Offer":
                p = _preis_zu_float(item.get("price"))
                if p is not None:
                    return p
    for selector in ('[itemprop="price"]', 'meta[itemprop="price"]',
                     'meta[property="product:price:amount"]', 'meta[name="price"]'):
        for element in soup.select(selector):
            wert = element.get("content") or element.get("value") or element.get_text(" ", strip=True)
            p = _preis_zu_float(wert)
            if p is not None:
                return p
    for selector in (".product-price", ".price", ".product-price-info",
                     ".product-price-wrapper", '[class*="price"]', ".net-price"):
        for element in soup.select(selector):
            text = re.sub(r"\s+", " ", element.get_text(" ", strip=True))
            if _price_is_unit_price(text):
                continue
            m = re.search(r"(\d{1,6}(?:[.,]\d{1,2})?)\s*€", text) or re.search(r"€\s*(\d{1,6}(?:[.,]\d{1,2})?)", text)
            if m:
                p = _preis_zu_float(m.group(1))
                if p is not None:
                    return p
    m = re.search(r"(\d{1,6}(?:[.,]\d{1,2})?)\s*€", soup.get_text(" ", strip=True))
    if m and not _price_is_unit_price(soup.get_text(" ", strip=True)):
        return _preis_zu_float(m.group(1))
    return None


def _winkler_bezeichnung(soup) -> str:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
        except Exception:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if isinstance(item, dict) and item.get("@type") == "Product" and item.get("name"):
                return re.sub(r"\s+", " ", str(item["name"])).strip()
    h1 = soup.find("h1")
    if h1:
        t = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip()
        if t:
            return t
    if soup.title:
        t = re.sub(r"\s+", " ", soup.title.get_text(" ", strip=True)).strip()
        return re.sub(r"\s*\|\s*Winkler.*$", "", t, flags=re.IGNORECASE).strip()
    return ""


def _winkler_bild(soup, base_url) -> str:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
        except Exception:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if not isinstance(item, dict) or item.get("@type") != "Product":
                continue
            images = item.get("image")
            if isinstance(images, str):
                return urljoin(base_url, images)
            if isinstance(images, list):
                for image in images:
                    if isinstance(image, str):
                        return urljoin(base_url, image)
                    if isinstance(image, dict):
                        u = image.get("url") or image.get("contentUrl")
                        if u:
                            return urljoin(base_url, u)
    for selector in ('meta[property="og:image"]', 'meta[name="twitter:image"]'):
        el = soup.select_one(selector)
        if el:
            u = el.get("content") or el.get("value")
            if u:
                return urljoin(base_url, u)
    return ""


def _winkler_parse(url, html_text, requested_article):
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    if not _winkler_artikelnummer_pruefen(soup, requested_article):
        return None
    preis = _winkler_preis_finden(soup)
    if preis is None:
        return None
    name = _winkler_bezeichnung(soup)
    bild = _winkler_bild(soup, url)
    return preis, name, bild, url


def _winkler_product_links(html_text, requested_article):
    soup = BeautifulSoup(html_text, "html.parser")
    artikelnummer = str(requested_article).strip()
    kandidaten = []
    for link in soup.find_all("a", href=True):
        href = link.get("href", "").strip()
        if not href:
            continue
        url = urljoin(WINKLER_BASE, href)
        if not re.search(r"/(?:at|de)/i/", url, re.IGNORECASE):
            continue
        text = re.sub(r"\s+", " ", link.get_text(" ", strip=True))
        if artikelnummer not in url and not _winkler_artikelnummer_im_text(text, artikelnummer):
            continue
        if url not in kandidaten:
            kandidaten.append(url)
    return kandidaten


def _winkler_search_params(html_text) -> dict:
    match = re.search(r"var\s+searchParams\s*=\s*(\{.*?\})\s*;", html_text, re.DOTALL)
    if not match:
        return {}
    block = match.group(1)
    try:
        return json.loads(block)
    except Exception:
        pass
    params = {}
    for key, value in re.findall(r"""['"]?([^'"\s:]+)['"]?\s*:\s*['"]([^'"]*)['"]""", block):
        params[key] = value
    return params


def _winkler_ajax_suche(artikelnummer, search_html):
    data = dict(_winkler_search_params(search_html))
    data["keyword"] = str(artikelnummer)
    data.setdefault("id", "00000000-0000-0000-0000-000000000000")
    try:
        response = _session().post(WINKLER_SEARCH_RESULT, data=data, timeout=(10, 30), allow_redirects=True)
    except Exception:
        return []
    if response.status_code != 200 or not response.text:
        return []
    try:
        data_json = response.json()
        if isinstance(data_json, dict):
            redirect = data_json.get("redirectToUrl")
            if redirect:
                if redirect.startswith("/"):
                    redirect = urljoin(WINKLER_BASE, redirect)
                if re.search(r"/(?:at|de)/i/", redirect, re.IGNORECASE):
                    return [redirect]
    except Exception:
        pass
    return _winkler_product_links(response.text, artikelnummer)


def _winkler_try_product(url, requested_article):
    try:
        response = _session().get(url, timeout=(10, 30), allow_redirects=True)
    except Exception:
        return None
    if response.status_code != 200:
        return None
    final_url = response.url or url
    produkt = _winkler_parse(final_url, response.text, requested_article)
    if produkt is None:
        return None
    preis, name, bild, product_url = produkt
    return preis, name, bild, product_url


def winkler_produktdaten(artikelnummer: str):
    artikelnummer = str(artikelnummer or "").strip()
    if not artikelnummer:
        return None, "", "Artikelnummer fehlt", "", ""
    try:
        resp = _session().get(WINKLER_SEARCH.format(quote(artikelnummer)), timeout=(10, 30), allow_redirects=True)
        search_html = resp.text if resp.status_code == 200 else ""
    except Exception:
        search_html = ""
    if search_html:
        for url in _winkler_product_links(search_html, artikelnummer):
            p = _winkler_try_product(url, artikelnummer)
            if p is not None:
                preis, name, bild, prod_url = p
                return preis, name, "OK", bild, prod_url
        for url in _winkler_ajax_suche(artikelnummer, search_html):
            p = _winkler_try_product(url, artikelnummer)
            if p is not None:
                preis, name, bild, prod_url = p
                return preis, name, "OK", bild, prod_url
    for url in (f"{WINKLER_AT}/i/{artikelnummer}", f"{WINKLER_DE}/i/{artikelnummer}"):
        p = _winkler_try_product(url, artikelnummer)
        if p is not None:
            preis, name, bild, prod_url = p
            return preis, name, "OK", bild, prod_url
    return None, "", "Nicht gefunden", "", ""


# ===========================================================================
# VBS
# ===========================================================================

VBS_BASE = "https://www.vbs-hobby.at"
VBS_SEARCH = f"{VBS_BASE}/suche/?q={{}}"


def _vbs_produkt_aus_html(html_text: str, base_url: str, target_sku: str = ""):
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    all_products = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
            items = data if isinstance(data, list) else [data]

            def add_item(it, parent_group=None):
                if not isinstance(it, dict):
                    return
                t = it.get("@type")
                if t == "ProductGroup":
                    variants = it.get("hasVariant", [])
                    if isinstance(variants, list):
                        for v in variants:
                            add_item(v, parent_group=it)
                    all_products.append((it, parent_group))
                elif t == "Product":
                    all_products.append((it, parent_group))

            for item in items:
                add_item(item)
        except Exception:
            continue
    matched_product = None
    jsonld_img_url = ""
    if target_sku:
        sku_clean = str(target_sku).strip()
        for p, group in all_products:
            p_sku = str(p.get("sku") or "").strip()
            if p_sku and p_sku == sku_clean:
                matched_product = (p, group)
                break
            images = p.get("image") or []
            if isinstance(images, str):
                images = [images]
            for img in images:
                if isinstance(img, dict):
                    img = img.get("url") or img.get("contentUrl") or ""
                if not isinstance(img, str):
                    continue
                filename = img.rsplit("/", 1)[-1]
                if re.search(rf"(?:^|_){re.escape(sku_clean)}(?:_|\.)", filename, re.IGNORECASE):
                    matched_product = (p, group)
                    break
            if matched_product:
                break
    if not matched_product and not target_sku and all_products:
        matched_product = all_products[0]
    if matched_product:
        p, group = matched_product
        name = p.get("name") or (group.get("name") if group else "") or ""
        offers = p.get("offers") or (group.get("offers") if group else {})
        price = None
        if isinstance(offers, dict):
            price = _preis_zu_float(offers.get("price"))
        elif isinstance(offers, list) and offers:
            price = _preis_zu_float(offers[0].get("price"))
        img = p.get("image")
        if isinstance(img, dict):
            img = img.get("url") or img.get("contentUrl")
        if not img and not target_sku and group:
            img = group.get("image")
            if isinstance(img, dict):
                img = img.get("url") or img.get("contentUrl")
        img_url = ""
        if isinstance(img, str):
            img_url = urljoin(base_url, img)
        elif isinstance(img, list) and img:
            first_img = img[0]
            if isinstance(first_img, dict):
                first_img = first_img.get("url") or first_img.get("contentUrl")
            if isinstance(first_img, str):
                img_url = urljoin(base_url, first_img)
        jsonld_img_url = img_url
        prod_url = p.get("url") or (group.get("url") if group else base_url)
        if prod_url:
            prod_url = urljoin(base_url, str(prod_url))
        if name and price is not None:
            return price, name, img_url, prod_url or base_url
    is_direct_hit = "/suche/" not in base_url.lower()
    if target_sku and not is_direct_hit:
        clean_sku = re.sub(r"[^\d]", "", str(target_sku)).lstrip("0")
        if clean_sku and clean_sku not in base_url and clean_sku not in html_text:
            return None
    name = ""
    h1 = soup.find("h1")
    if h1:
        name = h1.get_text(" ", strip=True)
    price = None
    price_elem = soup.select_one('[itemprop="price"], .price, .product-price')
    if price_elem:
        price = _preis_zu_float(price_elem.get_text(" ", strip=True))
    if not price:
        m = re.search(r"(\d{1,5}[.,]\d{2})\s*€", html_text)
        if m:
            price = _preis_zu_float(m.group(1))
    img_url = jsonld_img_url
    meta_img = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"})
    if not img_url and meta_img:
        candidate = meta_img.get("content", "")
        if candidate and "{" not in candidate and "}" not in candidate:
            img_url = urljoin(base_url, candidate)
    if not img_url:
        for img_tag in soup.find_all("img"):
            src = (img_tag.get("src") or img_tag.get("data-src") or "").strip()
            if "/media/prodimg/" in src and "{" not in src:
                img_url = urljoin(base_url, src)
                break
    if name and price is not None:
        return price, name, img_url, base_url
    return None


def vbs_produktdaten(artikelnummer: str):
    sku = str(artikelnummer or "").strip()
    if not sku:
        return None, "", "Artikelnummer fehlt", "", ""
    url = VBS_SEARCH.format(quote(sku))
    for versuch in range(3):
        try:
            resp = _session().get(url, timeout=(15, 30), allow_redirects=True)
            if resp.status_code == 200:
                final_url = resp.url
                html_text = resp.text
                if "/suche/" not in final_url.lower():
                    extracted = _vbs_produkt_aus_html(html_text, final_url, target_sku=sku)
                    if extracted:
                        preis, name, bild, prod_url = extracted
                        return preis, name, "OK", bild, prod_url or final_url
                soup = BeautifulSoup(html_text, "html.parser")
                clean_sku = re.sub(r"[^\d]", "", sku).lstrip("0")
                for a in soup.find_all("a", href=True):
                    href = urljoin(final_url, a["href"])
                    hl = href.lower()
                    if f"-a{clean_sku}" in hl or f"-a0{clean_sku}" in hl or (clean_sku and clean_sku in hl and "-a" in hl):
                        resp_prod = _session().get(href, timeout=(15, 30), allow_redirects=True)
                        if resp_prod.status_code == 200:
                            extracted = _vbs_produkt_aus_html(resp_prod.text, resp_prod.url, target_sku=sku)
                            if extracted:
                                preis, name, bild, prod_url = extracted
                                return preis, name, "OK", bild, prod_url or resp_prod.url
            return None, "", "Nicht gefunden", "", ""
        except Exception:
            if versuch < 2:
                time.sleep(0.5 * (versuch + 1))
            continue
    return None, "", "Webseite nicht erreichbar", "", ""


# ===========================================================================
# OPITEC
# ===========================================================================

OPITEC_BASIS = "https://www.opitec.com"
OPITEC_SEARCH = f"{OPITEC_BASIS}/de-at/search?search={{}}"


def _opitec_produkt_aus_html(html_text: str, base_url: str):
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    name = ""
    h1 = soup.find("h1")
    if h1:
        name = h1.get_text(" ", strip=True)
    price = None
    meta_price = soup.find("meta", property="product:price:amount") or soup.find("meta", itemprop="price")
    if meta_price:
        price = _preis_zu_float(meta_price.get("content"))
    if not price:
        price_elem = soup.select_one(".product-detail-price, .price, [class*='price']")
        if price_elem:
            price = _preis_zu_float(price_elem.get_text(" ", strip=True))
    img_url = ""
    meta_img = soup.find("meta", property="og:image")
    if meta_img:
        img_url = urljoin(base_url, meta_img.get("content", ""))
    if not img_url:
        img_elem = soup.select_one(".gallery-slider-item img, .product-image img")
        if img_elem:
            src = img_elem.get("src") or img_elem.get("data-src") or ""
            img_url = urljoin(base_url, src)
    if name and price is not None:
        return price, name, img_url
    return None


def opitec_produktdaten(artikelnummer: str, bezeichnung: str = ""):
    sku = str(artikelnummer or "").strip() or str(bezeichnung or "").strip()
    if not sku:
        return None, "", "Nicht gefunden", "", ""
    url = OPITEC_SEARCH.format(quote(sku))
    for versuch in range(3):
        try:
            resp = _session().get(url, timeout=(5, 10), allow_redirects=True)
            if resp.status_code == 200:
                final_url = resp.url
                html_text = resp.text
                if re.search(r"/\d{4,8}/?$", final_url):
                    extracted = _opitec_produkt_aus_html(html_text, final_url)
                    if extracted:
                        preis, name, bild = extracted
                        return preis, name, "OK", bild, final_url
                soup = BeautifulSoup(html_text, "html.parser")
                sku_norm = re.sub(r"[^\d]", "", sku)
                for card in soup.select(".product-box, [class*='product-box']"):
                    link_elem = card.select_one("a.product-name, a.product-image-link, a[title]")
                    prod_href = urljoin(final_url, link_elem.get("href", "")) if link_elem else ""
                    card_text = card.get_text(" ", strip=True)
                    if sku_norm and (sku_norm in prod_href or sku_norm in card_text):
                        name_elem = card.select_one(".product-name, .product-title, [class*='product-name']")
                        price_elem = card.select_one(".product-price, .price, [class*='price']")
                        img_elem = card.find("img")
                        name = name_elem.get_text(" ", strip=True) if name_elem else ""
                        preis = _preis_zu_float(price_elem.get_text()) if price_elem else None
                        bild = urljoin(final_url, img_elem.get("src") or img_elem.get("data-src") or "") if img_elem else ""
                        if name and preis is not None:
                            return preis, name, "OK", bild, prod_href
                first_link = soup.select_one("a.product-name, a.product-image-link")
                if first_link:
                    prod_url = urljoin(final_url, first_link.get("href", ""))
                    resp_prod = _session().get(prod_url, timeout=(5, 10))
                    if resp_prod.status_code == 200:
                        extracted = _opitec_produkt_aus_html(resp_prod.text, resp_prod.url)
                        if extracted:
                            preis, name, bild = extracted
                            return preis, name, "OK", bild, prod_url
            return None, "", "Nicht gefunden", "", ""
        except Exception:
            if versuch < 2:
                time.sleep(0.5 * (versuch + 1))
            continue
    return None, "", "Fehler", "", ""


# ===========================================================================
# BUTTINETTE
# ===========================================================================

BUTTINETTE_BASE = "https://basteln-at.buttinette.com"
BUTTINETTE_SEARCH = f"{BUTTINETTE_BASE}/shop/suchen?query={{}}"
_buttinette_init = False


def _buttinette_init():
    global _buttinette_init
    if not _buttinette_init:
        try:
            _session().get(f"{BUTTINETTE_BASE}/shop/k", timeout=(5, 10))
            _buttinette_init = True
        except Exception:
            pass


def _buttinette_normalisiere(artikelnummer: str) -> str:
    cleaned = re.sub(r"[^\d]", "", str(artikelnummer or "")).strip()
    return cleaned.lstrip("0") or "0"


def _buttinette_produkt_aus_html(html_content: str, base_url: str):
    if not html_content:
        return None
    soup = BeautifulSoup(html_content, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw = script.string or script.get_text()
            if not raw:
                continue
            data = json.loads(raw)
            for item in (data if isinstance(data, list) else [data]):
                if not isinstance(item, dict):
                    continue
                if item.get("@type") == "Product":
                    name = item.get("name") or ""
                    offers = item.get("offers") or {}
                    price = None
                    if isinstance(offers, dict):
                        price = _preis_zu_float(offers.get("price"))
                    elif isinstance(offers, list) and offers:
                        price = _preis_zu_float(offers[0].get("price"))
                    img = item.get("image")
                    img_url = ""
                    if isinstance(img, str):
                        img_url = urljoin(base_url, img)
                    elif isinstance(img, list) and img:
                        img_url = urljoin(base_url, str(img[0]))
                    if name and price is not None:
                        return price, html.unescape(name), img_url
        except Exception:
            continue
    name = ""
    meta_title = soup.find("meta", property="og:title")
    if meta_title:
        name = meta_title.get("content", "").strip()
    price = None
    meta_price = soup.find("meta", property="product:price:amount") or soup.find("meta", itemprop="price")
    if meta_price:
        price = _preis_zu_float(meta_price.get("content"))
    if not price:
        price_elem = soup.select_one('[itemprop="price"], .price, [class*="price"]')
        if price_elem:
            price = _preis_zu_float(price_elem.get_text())
    img_url = ""
    meta_img = soup.find("meta", property="og:image")
    if meta_img:
        img_url = urljoin(base_url, meta_img.get("content", ""))
    if name and price is not None:
        return price, html.unescape(name), img_url
    return None


def buttinette_produktdaten(artikelnummer: str):
    raw_sku = str(artikelnummer or "").strip()
    full_sku = _buttinette_normalisiere(raw_sku)
    if not full_sku or full_sku == "0":
        return None, "", "Artikelnummer fehlt", "", ""
    sku_varianten = [full_sku]
    if full_sku.startswith("99") and len(full_sku) > 2:
        short_sku = full_sku[2:]
        if short_sku and short_sku != full_sku and short_sku != "0":
            sku_varianten.append(short_sku)
    _buttinette_init()
    for sku in sku_varianten:
        url = BUTTINETTE_SEARCH.format(quote(sku))
        for versuch in range(3):
            try:
                resp = _session().get(url, timeout=(5, 10), allow_redirects=True)
                if resp.status_code == 200:
                    final_url = resp.url
                    html_text = resp.text
                    if "/shop/a/" in final_url.lower():
                        extracted = _buttinette_produkt_aus_html(html_text, final_url)
                        if extracted:
                            preis, name, bild = extracted
                            return preis, name, "OK", bild, final_url
                    soup = BeautifulSoup(html_text, "html.parser")
                    for a in soup.find_all("a", href=True):
                        href = urljoin(final_url, a["href"])
                        if "/shop/a/" in href.lower() and sku in href:
                            resp_prod = _session().get(href, timeout=(5, 10), allow_redirects=True)
                            if resp_prod.status_code == 200:
                                prod_html = resp_prod.text
                                if sku in prod_html:
                                    extracted = _buttinette_produkt_aus_html(prod_html, resp_prod.url)
                                    if extracted:
                                        preis, name, bild = extracted
                                        return preis, name, "OK", bild, resp_prod.url
            except Exception:
                if versuch < 2:
                    time.sleep(0.5 * (versuch + 1))
                continue
    return None, "", "Nicht gefunden", "", ""


# ===========================================================================
# Dispatcher
# ===========================================================================

_SHOP_FUNCS = {
    "boesner": boesner_produktdaten,
    "irseer": irseer_produktdaten,
    "ikv": irseer_produktdaten,
    "winkler": winkler_produktdaten,
    "vbs": vbs_produktdaten,
    "opitec": opitec_produktdaten,
    "buttinette": buttinette_produktdaten,
}


def _norm_supplier(supplier: str) -> str:
    return re.sub(r"[^a-z]", "", str(supplier or "").lower())


def lookup(supplier: str, article_number: str, title: str = "") -> dict[str, Any] | None:
    """Ermittelt Preis/Bezeichnung/Bild/URL zu einer Artikelnummer im Shop.

    Rückgabe: dict(price, title, image_url, product_url, status) oder None,
    wenn der Lieferant nicht unterstützt wird.
    """
    key = _norm_supplier(supplier)
    func = _SHOP_FUNCS.get(key)
    if func is None:
        return None
    art = str(article_number or "").strip()
    if not art:
        return {"price": None, "title": title, "image_url": "", "product_url": "", "status": "Artikelnummer fehlt"}
    try:
        if func is opitec_produktdaten:
            price, name, status, image_url, product_url = func(art, title)
        else:
            price, name, status, image_url, product_url = func(art)
    except Exception:
        return {"price": None, "title": title, "image_url": "", "product_url": "", "status": "Fehler"}
    return {
        "price": price,
        "title": name or title,
        "image_url": image_url or "",
        "product_url": product_url or "",
        "status": status,
    }