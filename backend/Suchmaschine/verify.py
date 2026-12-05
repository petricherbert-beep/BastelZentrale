#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Verifikation: Prüft ob eine Artikelnummer auf der Lieferanten-Homepage existiert,
auch wenn unser Scraper sie nicht findet.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from models import Product

logger = logging.getLogger(__name__)

# ============================================================
# KONFIGURATION
# ============================================================

TIMEOUT = 20

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) "
        "Gecko/20100101 Firefox/128.0"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# ============================================================
# HILFSFUNKTIONEN
# ============================================================

def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def _is_pure_article_number(query: str) -> bool:
    """Prüft ob Query nur aus Ziffern/Punkten besteht (Artikelnummer)."""
    cleaned = re.sub(r"[^0-9.]", "", query or "")
    return bool(cleaned) and all(c.isdigit() or c == "." for c in cleaned)


def _log_verification_failure(shop: str, article_number: str, supplier_url: str, found_title: str):
    """Loggt wenn Artikel auf Lieferanten-Seite existiert aber nicht gefunden wurde."""
    logger.warning(
        "VERIFICATION: Artikel auf Lieferanten-Homepage gefunden, aber Scraper lieferte kein Ergebnis | "
        "Shop=%s | Artikelnummer=%s | Gefunden unter=%s | Titel=%s",
        shop, article_number, supplier_url, found_title[:100]
    )


def _buttinette_session() -> requests.Session:
    """Erstellt Buttinette-Session mit Cookie-Akzeptanz."""
    session = _session()
    try:
        start_resp = session.get("https://basteln-at.buttinette.com/shop/k", timeout=TIMEOUT)
        if "cookie_wall" in start_resp.text.lower() and "accept_essenziell_cookies" in start_resp.text.lower():
            session.post(
                "https://basteln-at.buttinette.com/shop/k",
                data={"aktion": "cookie_wall", "accept_essenziell_cookies": "1"},
                timeout=TIMEOUT,
            )
    except requests.RequestException:
        pass
    return session


# ============================================================
# BUTTINETTE
# ============================================================

BUTTINETTE_BASE = "https://basteln-at.buttinette.com"

def verify_buttinette(article_number: str) -> tuple[bool, str, str] | None:
    """
    Prüft ob Buttinette-Artikelnummer auf der Homepage existiert.
    Returns: (exists, product_url, product_title) or None
    """
    # Normalisiere Artikelnummer (entferne 99. Prefix und Punkte)
    digits = re.sub(r"\D", "", article_number)
    if not digits:
        return None

    # Buttinette benötigt Cookie-Akzeptanz vor Suche
    session = _buttinette_session()
    search_url = f"{BUTTINETTE_BASE}/shop/suchen?query={digits}"

    try:
        resp = session.get(search_url, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as exc:
        logger.debug("Buttinette-Verifikation fehlgeschlagen: %s", exc)
        return None

    final_url = resp.url

    # Wenn Suche auf Produktseite weiterleitet -> existiert
    if "/shop/a/" in final_url and re.search(r"-(\d{4,8})(\?|$)", final_url):
        soup = BeautifulSoup(resp.text, "html.parser")
        title = ""
        # Bevorzuge og:title oder JSON-LD, dann erstes sinnvolles h1
        og_title = soup.select_one('meta[property="og:title"]')
        if og_title and og_title.get("content"):
            title = og_title.get("content", "").strip()
        else:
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
        if not title:
            for h1 in soup.select("h1"):
                text = h1.get_text(" ", strip=True)
                if text and text.lower() not in ("startseite", "home", "wie funktionieren bewertungen?"):
                    title = text
                    break
        return True, final_url, title

    # Prüfe Suchergebnisse
    soup = BeautifulSoup(resp.text, "html.parser")
    for link in soup.select("a[href*='/shop/a/']"):
        href = link.get("href", "")
        match = re.search(r"-(\d{4,8})(\?|$)", href)
        if match and match.group(1) == digits:
            product_url = urljoin(BUTTINETTE_BASE, href)
            title = link.get_text(" ", strip=True) or "Unbekannt"
            return True, product_url, title

    return None


# ============================================================
# OPITEC
# ============================================================

OPITEC_BASE = "https://www.opitec.com"

def verify_opitec(article_number: str) -> tuple[bool, str, str] | None:
    """
    Prüft ob Opitec-Artikelnummer auf der Homepage existiert.
    Returns: (exists, product_url, product_title) or None
    """
    digits = re.sub(r"\D", "", article_number)
    if not digits:
        return None

    # Opitec leitet Suche bei exakter Artikelnummer oft direkt auf Produktseite weiter
    search_url = f"{OPITEC_BASE}/de-de/search?search={digits}"

    try:
        resp = _session().get(search_url, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as exc:
        logger.debug("Opitec-Verifikation fehlgeschlagen: %s", exc)
        return None

    final_url = resp.url

    # Produktdetailseite?
    if re.search(r"/\d{5,}$", final_url):
        soup = BeautifulSoup(resp.text, "html.parser")
        title = ""
        h1 = soup.select_one("h1.product-detail-name, [itemprop='name']")
        if h1:
            title = h1.get_text(" ", strip=True)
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
                except (json.JSONDecodeError, TypeError):
                    continue
        return True, final_url, title

    # Suchergebnisse prüfen
    soup = BeautifulSoup(resp.text, "html.parser")
    for box in soup.select("div.product-box"):
        number_node = box.select_one(".product-number")
        if number_node:
            text = number_node.get_text(" ", strip=True)
            if digits in re.sub(r"\D", "", text):
                name_node = box.select_one(".product-name, h2, h3, [itemprop='name']")
                title = name_node.get_text(" ", strip=True) if name_node else "Unbekannt"
                link = box.select_one("a[href]")
                if link:
                    product_url = urljoin(OPITEC_BASE, link.get("href"))
                    return True, product_url, title

    return None


# ============================================================
# IRSEER / IKV
# ============================================================

IKV_BASE = "https://ikv-shop.de"

def verify_ikv(article_number: str) -> tuple[bool, str, str] | None:
    """
    Prüft ob IKV/Irseer-Artikelnummer auf der Homepage existiert.
    Returns: (exists, product_url, product_title) or None
    """
    digits = re.sub(r"\D", "", article_number)
    if not digits:
        return None

    search_url = f"{IKV_BASE}/search?search={digits}"

    try:
        resp = _session().get(search_url, timeout=TIMEOUT, allow_redirects=True)
    except requests.RequestException as exc:
        logger.debug("IKV-Verifikation fehlgeschlagen: %s", exc)
        return None

    final_url = resp.url

    soup = BeautifulSoup(resp.text, "html.parser")

    # Prüfe ob Produktdetail (canonical/og:url zeigt auf /p/)
    canonical = soup.find("link", rel="canonical")
    og_url = soup.find("meta", property="og:url")
    ziel = (canonical.get("href") if canonical else "") or (og_url.get("content") if og_url else "")

    hat_detail = bool(soup.select_one(".product-detail, .product-detail-ordernumber, [itemprop='sku']"))

    if ("/p/" in final_url or "/p/" in ziel) and hat_detail:
        # Titel
        h1_el = soup.find("h1")
        title = h1_el.get_text(" ", strip=True) if h1_el else ""
        if not title:
            meta_title = soup.find("meta", property="og:title")
            if meta_title:
                title = meta_title.get("content", "").strip()

        # SKU prüfen
        sku_quellen = []
        for sel in (".product-detail-ordernumber", ".product-ordernumber", "[itemprop='sku']"):
            el = soup.select_one(sel)
            if el:
                sku_quellen.append(el.get("content") or el.get_text(" ", strip=True))
        meta_sku = soup.find("meta", itemprop="sku")
        if meta_sku and meta_sku.get("content"):
            sku_quellen.append(meta_sku.get("content"))

        def _sku_norm(wert):
            return re.sub(r"[^a-zA-Z0-9]", "", str(wert or "")).casefold()

        if any(_sku_norm(q) == _sku_norm(digits) for q in sku_quellen):
            return True, urljoin(IKV_BASE, ziel) if ziel else final_url, title

    # Suchergebnisse prüfen
    for card in soup.select(".product-box"):
        info = card.get("data-product-information")
        if info:
            import json
            try:
                data = json.loads(info)
                if _sku_norm(data.get("sku", "")) == _sku_norm(digits):
                    name = data.get("name", "Unbekannt")
                    link = card.select_one(".product-name[href]")
                    if link:
                        product_url = urljoin(IKV_BASE, link.get("href"))
                        return True, product_url, name
            except (json.JSONDecodeError, TypeError):
                continue

    return None


# ============================================================
# HAUPTFUNKTION
# ============================================================

def verify_article_on_supplier(shop: str, article_number: str) -> tuple[bool, str, str] | None:
    """
    Einheitliche Verifikation für alle Shops.
    Returns: (exists, product_url, product_title) or None
    """
    shop_lower = shop.lower()

    if shop_lower == "buttinette":
        return verify_buttinette(article_number)
    elif shop_lower == "opitec":
        return verify_opitec(article_number)
    elif shop_lower in ("ikv", "irseer"):
        return verify_ikv(article_number)

    return None


def check_and_log_missing_article(shop: str, query: str, results: list[Product]) -> list[Product]:
    """
    Wenn Suche nach reiner Artikelnummer keine Ergebnisse liefert,
    prüft ob Artikel auf Lieferanten-Homepage existiert und loggt Warnung.
    """
    if not _is_pure_article_number(query):
        return results

    if results:
        return results

    # Keine Ergebnisse -> Verifikation
    verification = verify_article_on_supplier(shop, query)
    if verification:
        exists, product_url, product_title = verification
        if exists:
            _log_verification_failure(shop, query, product_url, product_title)

    return results