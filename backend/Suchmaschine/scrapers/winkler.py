# ============================================================================
# winkler.py - Optimierter Scraper mit Detailseiten & Logging
# ============================================================================

import re
import sys
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional, Dict, List, Any
from urllib.parse import quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright


PACK_SIZE_RE = re.compile(r"(\d{1,5})\s*(?:Stk|St\.?)\s*\.?/\s*(?:Pkg|Packung)", re.I)
UNIT_PRICE_RE = re.compile(r"(\d{1,6}(?:[.,]\d{1,2})?)\s*(?:€|EUR)?\s*/\s*(?:St(?:ü|ue)ck|Stk\.?|St\.)", re.I)

def _price_is_unit_price(text) -> bool:
    return bool(UNIT_PRICE_RE.search(str(text or "")))


# ---------------------------------------------------------------------------
# Konfiguration & Globale Variablen
# ---------------------------------------------------------------------------

BASE = "https://www.winklerschulbedarf.com"
SEARCH_URL = BASE + "/at/Items/Search?Keyword={}"
SEARCH_RESULT_URL = BASE + "/at/Items/SearchResult"
SEARCH_ID = "00000000-0000-0000-0000-000000000000"

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "de-AT,de;q=0.9",
    "X-Requested-With": "XMLHttpRequest",
}

REQUEST_TIMEOUT = 20
DETAIL_TIMEOUT = 10
PRICE_WORKERS = 8
DETAIL_WORKERS = 6

MAX_PRODUCTS = 8
MAX_SEARCH_TERMS = 2

PAGE_TIMEOUT = 15000
PRICE_WAIT_MS = 3000
PRICE_SETTLE_MS = 300

MIN_GOOD_CANDIDATES = 3
_http_local = threading.local()


def get_http_session() -> requests.Session:
    session = getattr(_http_local, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update(HTTP_HEADERS)
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=max(PRICE_WORKERS, DETAIL_WORKERS),
            pool_maxsize=max(PRICE_WORKERS, DETAIL_WORKERS),
            max_retries=0,
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _http_local.session = session
    return session

PRODUCT_URL_PATTERNS = [
    r"/at/i/",
    r"/at/p/",
    r"/at/product/",
    r"/at/produkt/",
]

CATEGORY_URL_PATTERNS = [
    r"/at/c/",
    r"/at/category/",
    r"/at/kategorie/",
]


# ---------------------------------------------------------------------------
# Logging-Einrichtung (Statt print!)
# ---------------------------------------------------------------------------

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    level=logging.INFO,
)

logger = logging.getLogger("winkler_scraper")


# ---------------------------------------------------------------------------
# Datenkonstanten & Mapping
# ---------------------------------------------------------------------------

COLOR_ALIASES = {
    "weiss": {"weiss", "weiß", "mischweiss", "mischweiß", "misch weiss"},
    "schwarz": {"schwarz"},
    "rot": {"rot"},
    "blau": {"blau"},
    "gruen": {"gruen", "grün"},
    "gelb": {"gelb"},
    "orange": {"orange"},
    "rosa": {"rosa"},
    "pink": {"pink"},
    "violett": {"violett", "lila"},
    "braun": {"braun"},
    "grau": {"grau"},
    "beige": {"beige"},
    "gold": {"gold"},
    "silber": {"silber"},
}

IRRELEVANT_PRODUCT_WORDS = {
    "ersatzteil",
    "zubehör",
    "zubehoer",
}


# ---------------------------------------------------------------------------
# Allgemeine Hilfsfunktionen
# ---------------------------------------------------------------------------

def clean(value: Optional[str]) -> str:
    """Reinigt und normalisiert Textwerte."""
    if value is None:
        return ""
    try:
        text = re.sub(r"\s+", " ", str(value)).strip()
        return text
    except Exception as e:
        logger.warning(f"Fehler beim Reinigen von Wert: {e}")
        return ""


def normalize(value: str) -> str:
    """Normalisiert Text für Suche (Umlaute, Groß-/Kleinschreibung)."""
    try:
        value = clean(value).lower()
        replacements = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}
        for old, new in replacements.items():
            value = value.replace(old, new)
        return value
    except Exception as e:
        logger.warning(f"Fehler beim Normalisieren: {e}")
        return ""


def unique_preserve(values: List[str]) -> List[str]:
    """Behält Reihenfolge bei Duplicate-Eliminierung."""
    result = []
    for value in values:
        value = clean(value)
        if value and value not in result:
            result.append(value)
    return result


def parse_de_number(
    value: Optional[str],
) -> Optional[float]:
    """Parsiert deutsche Geldwerte (z.B. 25,90 oder 1.234,90)."""
    if value is None:
        return None

    text = clean(value)
    if not text:
        return None

    try:
        match = re.search(r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:€|EUR)", text, re.IGNORECASE)
        if not match:
            match = re.search(r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)", text)

        if not match:
            return None

        raw = match.group(1)
        if "," in raw:
            raw = raw.replace(".", "").replace(",", ".")

        return round(float(raw), 2)
    except Exception as e:
        logger.debug(f"Fehler beim Parsen von '{text}': {e}")

    return None


# ---------------------------------------------------------------------------
# Preis- & Artikelnummer-Extraktion
# ---------------------------------------------------------------------------

def get_price(element) -> Optional[float]:
    """Extrahiert den Preis aus einem DOM-Element."""
    try:
        # Sucht nach textlichem Preis
        text = clean(element.inner_text())
        
        if _price_is_unit_price(text):
            text = ""

        match = re.findall(
            r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?)\s*€",
            text,
        )

        if match:
            return parse_de_number(match[0])

        # Fallback zu data-Attributes
        for attr in ["data-price", "data-product-price"]:
            try:
                value = element.get_attribute(attr)
                if value and (price := parse_de_number(value)) is not None:
                    return price
            except Exception:
                pass
        
    except Exception as e:
        logger.debug(f"Fehler beim Preis-Extrahieren: {e}")

    return None


def price_from_html(html: str) -> Optional[float]:
    """Liest einen Preis aus einem HTML-Fragment."""
    if not html:
        return None

    try:
        soup = BeautifulSoup(html, "html.parser")
        node = soup.select_one(".net-price, .price-value, .product-price")
        text = (
            clean(node.get_text(" ", strip=True))
            if node is not None
            else soup.get_text(" ", strip=True)
        )

        if _price_is_unit_price(text):
            return None

        match = re.findall(
            r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?)\s*€",
            text,
        )
        if match:
            return parse_de_number(match[0])
    except Exception as exc:
        logger.debug(f"Fehler beim Preis-Extrahieren aus HTML: {exc}")

    return None


def get_price_from_card(card) -> Optional[float]:
    """Liest den Preis aus einer BeautifulSoup-Produktkarte."""
    try:
        node = card.select_one(".net-price, .price-value, .product-price")
        if node is not None:
            node_text = clean(node.get_text(" ", strip=True))
            if not _price_is_unit_price(node_text):
                return parse_de_number(node_text)
            return None

        text = card.get_text(" ", strip=True)
        if _price_is_unit_price(text):
            return None
        match = re.findall(
            r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?)\s*€",
            text,
        )
        if match:
            return parse_de_number(match[0])
    except Exception as exc:
        logger.debug(f"Fehler beim Preis-Extrahieren aus Karte: {exc}")

    return None


def wait_for_prices(page) -> None:
    """Wartet, bis die Preisbereiche per AJAX gefüllt sind."""
    try:
        page.wait_for_function(
            """() => {
                const nodes = Array.from(
                    document.querySelectorAll('.item-box-prices')
                );
                if (!nodes.length) return true;

                const filled = nodes.filter(
                    (node) => (node.textContent || '').trim().length > 0
                ).length;
                const hasEuro = nodes.some(
                    (node) => /€/.test(node.textContent || '')
                );

                return hasEuro && filled >= Math.ceil(nodes.length * 0.8);
            }""",
            timeout=PRICE_WAIT_MS,
        )
    except Exception:
        pass

    try:
        page.wait_for_timeout(PRICE_SETTLE_MS)
    except Exception:
        pass


def article_from_text(text: str) -> str:
    """Liest eine Artikelnummer aus Text wie 'Art. Nr. V500837'."""
    match = re.search(
        r"(?:Art\.?\s*-?\s*Nr\.?|Artikelnummer)\s*:?\s*"
        r"([A-Za-z0-9._/-]+)",
        text,
        re.IGNORECASE,
    )
    return clean(match.group(1)) if match else ""


def get_article(element) -> str:
    """Extrahiert Artikelnummer aus DOM-Element."""
    selectors = [
        ".item-number",
        ".article-number",
        ".product-number",
        "[class*='item-number']",
        "[class*='article-number']",
    ]

    try:
        for selector in selectors:
            node = element.locator(selector).first
            if node.count() == 0:
                continue

            text = clean(node.inner_text())
            if not text:
                continue

            article = article_from_text(text)
            if article:
                return article

            if "nr" not in text.lower() and len(text) <= 40:
                return text
    except Exception:
        pass

    try:
        text = clean(element.inner_text())
        article = article_from_text(text)
        if article:
            return article
    except Exception:
        pass

    return ""


def get_article_from_card(card) -> str:
    """Liest die Artikelnummer aus einer BeautifulSoup-Produktkarte."""
    for selector in (
        ".item-number",
        ".article-number",
        ".product-number",
        "[class*='item-number']",
        "[class*='article-number']",
    ):
        node = card.select_one(selector)
        if node is None:
            continue

        text = clean(node.get_text(" ", strip=True))
        if not text:
            continue

        article = article_from_text(text)
        if article:
            return article

        if "nr" not in text.lower() and len(text) <= 40:
            return text

    return article_from_text(card.get_text(" ", strip=True))


# ---------------------------------------------------------------------------
# URL-Hilfsfunktionen
# ---------------------------------------------------------------------------

def normalize_url(url) -> str:
    """Normalisiert und bereinigt URLs."""
    if not url:
        return ""

    if isinstance(url, (list, tuple)):
        for item in url:
            res = normalize_url(item)
            if res and "placeholder" not in res and not res.startswith("data:"):
                return res
        return ""

    url = str(url).strip()
    if url.startswith("data:"):
        return ""

    if " " in url or "," in url:
        parts = [p.strip().split()[0] for p in url.split(",") if p.strip()]
        for p in parts:
            if p and not p.startswith("data:") and "placeholder" not in p:
                url = p
                break

    try:
        url = urljoin(BASE, url)
        parsed = urlparse(url)
        return parsed._replace(query="", fragment="").geturl()
    except Exception as e:
        logger.warning(f"Fehler bei normalize_url({url}): {e}")
        return ""


normalize_image_url = normalize_url
base_product_url = normalize_url


def is_category_url(url: Optional[str]) -> bool:
    """Prüft, ob es sich um eine Kategorie-URL handelt."""
    normalized = normalize_url(url).lower()
    return any(
        re.search(pattern, normalized)
        for pattern in CATEGORY_URL_PATTERNS
    )


def is_product_url(url: Optional[str]) -> bool:
    """Prüft, ob es sich um eine Produkt-URL handelt."""
    normalized = normalize_url(url).lower()
    return any(
        re.search(pattern, normalized)
        for pattern in PRODUCT_URL_PATTERNS
    )


def looks_like_product_link(url: Optional[str]) -> bool:
    """Prüft, ob URL wie ein Produktlink aussieht."""
    if not url or is_category_url(url):
        return False
    return is_product_url(url)


# ---------------------------------------------------------------------------
# Query-Parsing & Suchbegriffe
# ---------------------------------------------------------------------------

def parse_query(query: str) -> Dict[str, Any]:
    """Parsiert den Suchquery in Struktur."""
    original = clean(query)
    normalized = normalize(original)
    
    words = [word for word in re.findall(r"[a-z0-9]+", normalized)]
    requested_colors = []
    
    color_aliases_cache: Dict[str, set] = {}
    search_words = []

    # Farben extrahieren (einmalig verarbeiten)
    seen_colors = set()
    for word in words:
        if word in COLOR_ALIASES:
            for c_name in COLOR_ALIASES:
                if c_name.lower() == word or any(
                    normalize(a).lower() == word
                    for a in COLOR_ALIASES[c_name]
                ):
                    requested_colors.append(c_name)
                    seen_colors.add(c_name.lower())
                    break
    
    search_words = [
        w for w in words if w not in {n.lower() for n in COLOR_ALIASES}
    ]

    return {
        "original": original,
        "normalized": normalized,
        "words": words,
        "search_words": unique_preserve(search_words)[:MAX_SEARCH_TERMS],
        "colors": list(seen_colors),
    }


def build_search_terms(parsed: Dict) -> List[str]:
    """Baut Suchbegriff-Varianten für Fallbacks auf."""
    terms = []
    # Original (mit Umlauten) verwenden – Winkler findet "sprühflasche" besser
    # als die transliterierte Form "spruehflasche".
    original = parsed.get("original") or parsed.get("normalized", "")

    if original:
        terms.append(original)
    
    search_words = parsed.get("search_words", [])
    if search_words:
        terms.append(" ".join(search_words))
        
        if len(search_words) >= 3:
            terms.append(" ".join(search_words[:3]))
        if len(search_words) >= 2:
            terms.append(" ".join(search_words[:2]))
    
    return unique_preserve(terms)


# ---------------------------------------------------------------------------
# Scoring-Funktionen
# ---------------------------------------------------------------------------

def matches_color(text: str, requested_colors: List[str]) -> bool:
    """Prüft, ob Text eine der angeforderten Farben enthält."""
    normalized = normalize(text)
    
    if not requested_colors:
        return True
    
    for color in requested_colors:
        aliases = set(
            normalize(alias) for alias in COLOR_ALIASES.get(color, ())
        )
        
        if any(alias in normalized for alias in aliases):
            return True
    
    return False


def extract_weight_grams(text: str) -> Optional[float]:
    """Extrahiert Gewicht aus Text (g oder kg)."""
    normalized = normalize(text)
    
    patterns = [
        r"(\d+(?:[.,]\d+)?)\s*kg\b",
        r"(\d+(?:[.,]\d+)?)\s*g\b",
    ]
    
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if not match:
            continue
        
        try:
            value = float(match.group(1).replace(",", "."))
            
            # kg -> g umwandeln
            if "kg" in normalized.lower():
                return value * 1000
            
            return value
        except ValueError:
            continue
    
    return None


def extract_volume_ml(text: str) -> Optional[float]:
    """Extrahiert Volumen aus Text (l oder ml)."""
    normalized = normalize(text)
    
    patterns = [
        r"(\d+(?:[.,]\d+)?)\s*l\b",
        r"(\d+(?:[.,]\d+)?)\s*ml\b",
    ]
    
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if not match:
            continue
        
        try:
            value = float(match.group(1).replace(",", "."))
            
            # l -> ml umwandeln
            if "l" in normalized.lower() and "ml" not in normalized.lower():
                return value * 1000
            
            return value
        except ValueError:
            continue
    
    return None


def candidate_relevance(candidate, parsed) -> tuple[int, int]:
    """Berechnet Relevanz-Score eines Kandidaten."""
    title = normalize(candidate.get("title", ""))
    article = normalize(candidate.get("article", ""))
    combined = f"{title} {article}".strip()
    
    score = 0
    matched_words = 0
    
    for word in parsed["search_words"]:
        if word in title:
            score += 20
            matched_words += 1
        elif word in combined:
            score += 8
            matched_words += 1
    
    for color in parsed["colors"]:
        aliases = set(
            normalize(alias) for alias in COLOR_ALIASES.get(color, ())
        )
        
        exact_color = any(
            re.search(rf"\b{re.escape(alias)}\b", title)
            for alias in aliases
        )
        
        if exact_color:
            score += 35
        elif matches_color(title, [color]):
            score += 15
        else:
            score -= 10
    
    if any(word in title for word in IRRELEVANT_PRODUCT_WORDS):
        score -= 30

    return score, matched_words


def strong_match(candidate, parsed) -> bool:
    """Prüft, ob Kandidat stark genug ist für die Liste."""
    title = normalize(candidate.get("title", ""))
    
    matched_words = sum(
        1 for word in parsed["search_words"] if word in title
    )
    
    # Wenn viele Suchwörter vorhanden sind, mindestens 2 Treffer fordern
    if len(parsed["search_words"]) >= 3 and matched_words < 2:
        return False
    
    # Farbmatch prüfen wenn Farbanforderung existiert
    if parsed["colors"] and not matches_color(title, parsed["colors"]):
        return matched_words >= 3
    
    return True


def product_score(product, parsed) -> int:
    """Berechnet Finale Produkt-Score für Ranking."""
    title = normalize(product.get("title", ""))
    article = normalize(product.get("article", ""))
    combined = f"{title} {article}".strip()
    
    score = 0
    
    # Suchwörter zählen im Title
    for word in parsed["search_words"]:
        if word in title:
            score += 15
        elif word in combined:
            score += 7
    
    # Farbe bewerten
    for color in parsed["colors"]:
        aliases = set(COLOR_ALIASES.get(color, ()))
        exact_word = any(
            re.search(rf"\b{re.escape(alias)}\b", title)
            for alias in aliases
        )
        
        if exact_word:
            score += 45
        elif matches_color(title, [color]):
            score += 25
        else:
            score -= 15
        
        # Weiße Sonderbehandlung für Mischfarbvermeidung
        if color == "weiss":
            if any(m in title for m in ["mischweiss", "misch weiss"]):
                score -= 15
            if re.search(r"\bweiss\b", title):
                score += 20
    
    # Gewicht/Volume-Matching wenn angefordert
    requested_weight = extract_weight_grams(parsed["original"])
    product_weight = extract_weight_grams(title)
    
    if requested_weight and product_weight:
        diff = abs(requested_weight - product_weight)
        if diff < 1:
            score += 30
        else:
            score -= 10
    
    # Ähnlichkeits-Boost wenn Wortanzahl hoch ist
    matched = sum(1 for word in parsed["search_words"] if word in title)
    if matched >= len(parsed["search_words"]):
        score += 20
    elif matched >= 2:
        score += 10
    
    # Irrelevante Wörter strafend
    if any(word in title for word in IRRELEVANT_PRODUCT_WORDS):
        score -= 25

    return max(0, score)  # Score nicht negativ


# ---------------------------------------------------------------------------
# Produktdaten-Extraktion aus Suchergebnisseiten
# ---------------------------------------------------------------------------

def collect_product_links(page, search_term: Optional[str] = None) -> List[Dict]:
    """Extrahiert Kandidaten aus Suchergebnissen (Produktkarten)."""
    candidates = []
    
    try:
        headings = page.locator("h2[data-content-piece]")
        count = headings.count()
    except Exception as e:
        logger.debug(f"Fehler beim Header-Scan: {e}")
        return candidates
    
    for index in range(count):
        try:
            heading = headings.nth(index)
            title = clean(heading.inner_text())
            
            if not title:
                continue
            
            # Karte lokalisieren
            card = heading.locator(
                "xpath=ancestor::div[contains(@class,'item-box-inner')]"
            ).first
            
            if card.count() == 0:
                continue
            
            link = card.locator("a[href]").first
            if link.count() == 0:
                continue
            
            href = link.get_attribute("href")
            if not href or not looks_like_product_link(href):
                continue
            
            url = normalize_url(href)
            article = get_article(card)
            price = get_price(card)

            candidates.append({
                "url": url,
                "base_url": base_product_url(url),
                "title": title,
                "article": article or "",
                "price": price,
                "score": 0,
                "search_term": search_term,
            })
        except Exception as e:
            logger.debug(f"Fehler bei Kandidat #{index}: {e}")
            continue
    
    return candidates


# ---------------------------------------------------------------------------
# Produktdetail-Seiten Scraping (NEU!)
# ---------------------------------------------------------------------------

def extract_winkler_image(soup, candidate_image=""):
    for img in soup.select("img[src]"):
        src = img.get("src", "")
        if "/images/items/" in src:
            return normalize_url(src)
    if candidate_image and not any(k in candidate_image.lower() for k in ["loading", "logo", "placeholder", "svg"]):
        return normalize_url(candidate_image)
    for img in soup.select("img[src]"):
        src = img.get("src", "")
        if src and not any(k in src.lower() for k in ["loading", "logo", "placeholder", "svg", "payment", "pikto"]):
            return normalize_url(src)
    return candidate_image or ""


def parse_detail_html(html: str, url: str) -> Optional[Dict]:
    """Parst eine Produkt-Detailseite aus HTML."""
    try:
        soup = BeautifulSoup(html, "html.parser")

        # Base Title
        base_title_el = soup.select_one("h1.item-title, h1.product-title, h1")
        base_title = clean(base_title_el.get_text(" ", strip=True)) if base_title_el else ""
        if not base_title or "kategorie" in base_title.lower():
            return None

        # Base Image
        base_img = extract_winkler_image(soup)

        # Check for variant rows (.item-base-variant-item)
        variant_items = soup.select(".item-base-variant-item")
        if variant_items:
            variants = []
            clean_base = re.sub(r"\s*,?\s*per\s+Stk\.?.*$", "", base_title, flags=re.I).strip()
            for item in variant_items:
                art_node = item.select_one(".variant-detail-artnr")
                title_node = item.select_one(".variant-detail-title")
                price_node = item.select_one(".variant-detail-price")
                img_node = item.select_one("img.variant-img, img")

                art_raw = art_node.get_text(" ", strip=True) if art_node else ""
                art_match = re.search(r"\d+", art_raw)
                art = art_match.group(0) if art_match else art_raw

                t = title_node.get_text(" ", strip=True) if title_node else ""
                pr_text = price_node.get_text(" ", strip=True) if price_node else ""
                pr = parse_de_number(pr_text) if pr_text and not _price_is_unit_price(pr_text) else None
                v_img = normalize_url(img_node.get("src")) if img_node else base_img

                full_title = f"{clean_base} - {t}" if t and t.lower() not in clean_base.lower() else base_title

                variants.append({
                    "title": full_title,
                    "article": art,
                    "price": pr,
                    "image_url": v_img,
                })

            return {
                "url": url,
                "title": base_title,
                "image_url": base_img,
                "variants": variants,
            }

        # Fallback for single product
        price_node = soup.select_one(".price-value, .product-price, .item-price")
        price_text = price_node.get_text(" ", strip=True) if price_node else ""
        price = parse_de_number(price_text) if price_text and not _price_is_unit_price(price_text) else None

        return {
            "url": url,
            "title": base_title,
            "price": price,
            "image_url": base_img,
            "images": [base_img] if base_img else [],
        }

    except Exception as e:
        logger.error(f"Fehler beim Parsen der Detailseite {url}: {e}")
        return None


def scrape_detail_page(page, url: str) -> Optional[Dict]:
    """Scrapet die Produkt-Detailseite für ausführliche Daten & Varianten."""
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
        if response is None:
            return None

        return parse_detail_html(page.content(), url)

    except Exception as e:
        logger.error(f"Fehler beim Scraping von Detailseite {url}: {e}")
        return None


def scrape_detail_page_requests(url: str) -> Optional[Dict]:
    """Lädt eine Produkt-Detailseite ohne Browser."""
    try:
        response = get_http_session().get(
            url,
            timeout=DETAIL_TIMEOUT,
        )
        response.raise_for_status()
        return parse_detail_html(response.text, url)
    except Exception as e:
        logger.error(f"Fehler beim Laden der Detailseite {url}: {e}")
        return None


def collect_product_variants(page, candidate, parsed) -> List[Dict]:
    """Extrahiert Produktvarianten aus Formular oder Seitentext."""
    try:
        body_node = page.locator("body")
        body_text = clean(body_node.inner_text() if hasattr(body_node, "inner_text") else str(body_node))
    except Exception:
        body_text = ""

    article = ""
    match = re.search(r"(?:Art\.?\s*(?:Nr\.?)?|Artikelnummer)?:?\s*([A-Za-z0-9._/-]+)", body_text, re.IGNORECASE)
    if match:
        article = match.group(1).strip()

    if not article and candidate.get("article"):
        article = candidate.get("article", "")

    price = parse_de_number(body_text) or candidate.get("price")
    title = candidate.get("title") or body_text

    variants = []
    if article or price:
        variants.append({
            "url": candidate.get("url", ""),
            "title": title,
            "article": article,
            "price": price,
        })

    return variants


# ---------------------------------------------------------------------------
# Deduplizierung & Merging
# ---------------------------------------------------------------------------

def merge_candidate(existing: Dict, candidate: Dict) -> Dict:
    """
    Bei identischem Produkt fehlende Informationen ergänzen.
    
    Beispiel: Preis fehlt im ersten Suchbegriff, aber kommt im zweiten vor.
    """
    if existing.get("price") and not existing["price"]:
        existing["price"] = candidate.get("price")
    elif not existing.get("price") and candidate.get("price"):
        existing["price"] = candidate["price"]
    
    if not existing.get("article") and candidate.get("article"):
        existing["article"] = candidate["article"]
    
    if not existing.get("title") and candidate.get("title"):
        existing["title"] = candidate["title"]
    
    return existing


def deduplicate_products(products: List[Dict]) -> List[Dict]:
    """Entfernt doppelte Produkte basierend auf URL."""
    result = []
    by_url: Dict[str, Dict] = {}
    
    for product in products:
        url = base_product_url(product.get("url", ""))
        
        if not url:
            continue
        
        if url in by_url:
            merge_candidate(by_url[url], product)
            continue
        
        product["base_url"] = url
        by_url[url] = product
        result.append(product)
    
    return result


# ---------------------------------------------------------------------------
# Schneller HTTP-Scraper (ohne Browser)
# ---------------------------------------------------------------------------

def requests_search_html(term: str) -> Optional[str]:
    """Lädt die Suchergebnisseite über das SearchResult-Endpoint."""
    session = get_http_session()

    try:
        response = session.post(
            SEARCH_RESULT_URL,
            files={
                "page": (None, "0"),
                "id": (None, SEARCH_ID),
                "keyword": (None, term),
            },
            headers={"Referer": SEARCH_URL.format(quote_plus(term))},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()

        data = response.json()
        if not data.get("success"):
            logger.warning(
                "[Winkler] Suche '%s' nicht erfolgreich: %s",
                term,
                data,
            )
            return None

        result = session.get(
            SEARCH_RESULT_URL,
            timeout=REQUEST_TIMEOUT,
        )
        result.raise_for_status()
        return result.text

    except Exception as exc:
        logger.warning(
            "[Winkler] HTTP-Suche '%s' fehlgeschlagen: %s",
            term,
            exc,
        )
        return None

def extract_price_url(card) -> str:
    """Ermittelt die Preis-URL aus einer Produktkarte."""
    node = card.select_one(".item-box-prices")
    if node is None:
        return ""

    match = re.search(
        r"/at/Items/ItemPrices/[A-Za-z0-9?=&/_-]+",
        str(node),
    )
    return match.group(0) if match else ""


def parse_cards_html(html: str, search_term: str) -> List[Dict]:
    """Parst Produktkarten aus dem Suchergebnis-HTML."""
    soup = BeautifulSoup(html, "html.parser")
    candidates: List[Dict] = []

    for heading in soup.select("h2[data-content-piece]"):
        card = heading.find_parent("div", class_="item-box-inner")
        if card is None:
            continue

        link = card.select_one("a[href]")
        if link is None:
            continue

        href = link.get("href")
        if not href or not looks_like_product_link(href):
            continue

        title = clean(heading.get_text(" ", strip=True))
        if not title:
            continue

        url = normalize_url(href)
        image_node = card.select_one("img[src]")
        image_url = (
            normalize_url(image_node.get("src"))
            if image_node is not None
            else ""
        )

        candidates.append(
            {
                "url": url,
                "base_url": base_product_url(url),
                "title": title,
                "article": get_article_from_card(card) or "",
                "price": get_price_from_card(card),
                "price_url": extract_price_url(card),
                "image_url": image_url,
                "images": [image_url] if image_url else [],
                "score": 0,
                "search_term": search_term,
            }
        )

    return candidates


def fetch_price(price_url: str) -> Optional[float]:
    """Lädt einen Preis über das ItemPrices-Endpoint."""
    try:
        response = get_http_session().get(
            urljoin(BASE, price_url),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        return price_from_html(response.text)
    except Exception as exc:
        logger.debug(
            "[Winkler] Preis '%s' konnte nicht geladen werden: %s",
            price_url,
            exc,
        )
        return None


def fetch_prices_parallel(candidates: List[Dict]) -> None:
    """Lädt fehlende Preise parallel."""
    targets: Dict[str, List[int]] = {}
    for index, candidate in enumerate(candidates):
        price_url = candidate.get("price_url")
        if price_url and candidate.get("price") is None:
            targets.setdefault(price_url, []).append(index)

    if not targets:
        return

    workers = min(PRICE_WORKERS, len(targets))

    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(fetch_price, price_url): price_url
            for price_url in targets
        }

        for future in as_completed(future_map):
            price_url = future_map[future]
            try:
                price = future.result()
            except Exception:
                price = None

            if price is not None:
                for index in targets[price_url]:
                    candidates[index]["price"] = price


def fetch_details_parallel(urls: List[str]) -> Dict[str, Optional[Dict]]:
    """Lädt mehrere Produkt-Detailseiten parallel."""
    details: Dict[str, Optional[Dict]] = {}
    unique_urls = list(dict.fromkeys(url for url in urls if url))

    if not unique_urls:
        return details

    workers = min(DETAIL_WORKERS, len(unique_urls))

    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(scrape_detail_page_requests, url): url
            for url in unique_urls
        }

        for future in as_completed(future_map):
            url = future_map[future]
            try:
                details[url] = future.result()
            except Exception as exc:
                logger.warning(
                    "[Winkler] Detailseite '%s' fehlgeschlagen: %s",
                    url,
                    exc,
                )
                details[url] = None

    return details


def build_products_from_candidates(
    candidates: List[Dict],
    details_by_url: Dict[str, Optional[Dict]],
    scrape_details: bool,
) -> List[Dict]:
    """Erstellt Produkte aus Kandidaten und Detaildaten."""
    selected = candidates[:MAX_PRODUCTS]
    products: List[Dict] = []

    for candidate in selected:
        detail_data = None

        if scrape_details and candidate.get("base_url"):
            detail_data = details_by_url.get(candidate["base_url"])

        if detail_data and detail_data.get("variants"):
            for variant in detail_data["variants"]:
                products.append(
                    {
                        "url": candidate.get("url", ""),
                        "base_url": candidate.get("base_url", ""),
                        "title": (
                            variant.get("title")
                            or candidate.get("title", "")
                        ),
                        "article": (
                            variant.get("article")
                            or candidate.get("article", "")
                        ),
                        "price": (
                            variant.get("price")
                            if variant.get("price") is not None
                            else candidate.get("price")
                        ),
                        "score": candidate.get("score", 0),
                        "image_url": (
                            variant.get("image_url")
                            or detail_data.get("image_url")
                            or candidate.get("image_url", "")
                        ),
                        "images": (
                            [variant.get("image_url")]
                            if variant.get("image_url")
                            else candidate.get("images", [])
                        ),
                    }
                )

        elif detail_data:
            products.append(
                {
                    "url": candidate.get("url", ""),
                    "base_url": candidate.get("base_url", ""),
                    "title": (
                        detail_data.get("title")
                        or candidate.get("title", "")
                    ),
                    "article": candidate.get("article", ""),
                    "price": (
                        candidate.get("price")
                        or detail_data.get("price")
                    ),
                    "score": candidate.get("score", 0),
                    "description": detail_data.get("description", ""),
                    "image_url": (
                        detail_data.get("image_url")
                        or candidate.get("image_url", "")
                    ),
                    "images": (
                        detail_data.get("images")
                        or candidate.get("images", [])
                    ),
                    "weight": detail_data.get("weight"),
                    "volume": detail_data.get("volume"),
                    "color": detail_data.get("color"),
                }
            )

        else:
            products.append(
                {
                    "url": candidate.get("url", ""),
                    "base_url": candidate.get("base_url", ""),
                    "title": candidate.get("title", ""),
                    "article": candidate.get("article", ""),
                    "price": candidate.get("price"),
                    "score": candidate.get("score", 0),
                    "image_url": candidate.get("image_url", ""),
                    "images": candidate.get("images", []),
                }
            )

    return products


def search_winkler_requests(
    query: str,
    scrape_details: bool = True,
) -> Optional[List[Dict]]:
    """Schnelle Winkler-Suche über HTTP statt Browser."""
    parsed = parse_query(query)
    search_terms = build_search_terms(parsed)

    if not search_terms:
        logger.warning(
            "Warnung: Kein Suchbegriff für '%s' generiert.",
            query,
        )
        return []

    all_candidates: List[Dict] = []
    failed_requests = 0

    for term in search_terms:
        html = requests_search_html(term)

        if html is None:
            failed_requests += 1
            continue

        candidates = parse_cards_html(html, term)
        filtered_candidates = [
            candidate
            for candidate in candidates
            if strong_match(candidate, parsed)
        ]

        for candidate in filtered_candidates:
            score, matched_words = candidate_relevance(
                candidate,
                parsed,
            )

            if len(parsed["search_words"]) >= 3 and matched_words == 0:
                continue

            candidate["score"] = score
            all_candidates.append(candidate)

        all_candidates = deduplicate_products(all_candidates)
        logger.info(
            "[Winkler] HTTP-Suchbegriff '%s' -> %d Kandidaten",
            term,
            len(all_candidates),
        )

        if len(all_candidates) >= MIN_GOOD_CANDIDATES:
            break

    if not all_candidates:
        return None if failed_requests == len(search_terms) else []

    fetch_prices_parallel(all_candidates)

    for candidate in all_candidates:
        candidate["score"] = product_score(candidate, parsed)

    all_candidates.sort(
        key=lambda item: (
            item.get("score", 0),
            item.get("price") is not None,
        ),
        reverse=True,
    )

    selected = all_candidates[:MAX_PRODUCTS]
    details_by_url: Dict[str, Optional[Dict]] = {}

    if scrape_details:
        detail_urls = []

        for candidate in selected:
            price_url = candidate.get("price_url") or ""
            needs_variants = "viewSuffix=Variant" in price_url
            needs_fallback = candidate.get("price") is None

            if (
                candidate.get("base_url")
                and (needs_variants or needs_fallback)
            ):
                detail_urls.append(candidate["base_url"])

        details_by_url = fetch_details_parallel(detail_urls)

    return build_products_from_candidates(
        all_candidates,
        details_by_url,
        scrape_details,
    )


# ---------------------------------------------------------------------------
# Suchfunktion (Main Entry)
# ---------------------------------------------------------------------------

def perform_search(page, term: str) -> List[Dict]:
    """Führt eine Suche für einen einzelnen Begriff aus."""
    search_url = SEARCH_URL.format(quote_plus(term))
    
    logger.info(f"[Winkler] Suche: {term}")
    
    try:
        page.goto(search_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
        
        # Warten bis Inhalt geladen (Performance-Optimierung)
        try:
            page.wait_for_selector(
                "h2[data-content-piece]",
                timeout=PAGE_TIMEOUT,
            )
        except Exception:
            pass

        # Auf per AJAX nachgeladene Preise warten
        wait_for_prices(page)
        
    except Exception as e:
        logger.error(f"[Winkler] Fehler bei Suche '{term}': {e}")
        return []
    
    candidates = collect_product_links(page, search_term=term)
    
    logger.info(f"[Winkler] Suchbegriff '{term}' -> {len(candidates)} Kandidaten")
    
    for candidate in candidates:
        title = candidate.get("title", "[]")[:50] + "..." if len(candidate.get("title", "")) > 50 else candidate.get("title")
        price_text = f"{candidate['price']:.2f}" if candidate.get("price") else "None"
        logger.debug(f"[Winkler]   {title} | {candidate['article']} | {price_text} €")
    
    return candidates


def search_winkler_playwright(
    query: str,
    scrape_details: bool = True,
) -> List[Dict]:
    """
    Haupt-Funktion für die Produktsuche.
    
    Args:
        query: Suchbegriff (z.B. "Rot Ledergürtel")
        scrape_details: ob Detailseiten abgerufen werden sollen
    
    Returns:
        Liste von Produkten mit allen extrahierten Daten.
    """
    parsed = parse_query(query)
    search_terms = build_search_terms(parsed)
    
    if not search_terms:
        logger.warning(f"Warnung: Kein Suchbegriff für '{query}' generiert.")
        return []
    
    all_candidates: List[Dict] = []
    products: List[Dict] = []
    browser = None
    
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            
            # Performance-Optimierung: Bilder & Medien blocken
            def route_handler(route):
                try:
                    resource_type = route.request.resource_type
                    
                    if resource_type in {"image", "font", "media"}:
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
            except Exception as e:
                logger.warning(f"Route-Handler-Erinnerung: {e}")
            
            # Fallback-Suchen mit Score-Berechnung
            for term in search_terms:
                candidates = perform_search(page, term)
                
                # Nur Kandidaten durchfilteren, die stark genug sind
                filtered_candidates = [
                    c for c in candidates if strong_match(c, parsed)
                ]
                
                for candidate in filtered_candidates:
                    score, matched_words = candidate_relevance(candidate, parsed)
                    
                    # Irrelevante Treffer filtern (mindestens 1 Wort muss passen)
                    if len(parsed["search_words"]) >= 3 and matched_words == 0:
                        continue
                    
                    candidate["score"] = score
                    all_candidates.append(candidate)
                
                all_candidates = deduplicate_products(all_candidates)
                logger.info(f"[Winkler] Bisherige Kandidaten: {len(all_candidates)}")
                
                # SPEEDUP: Sobald genug brauchbare Treffer vorhanden, Stop!
                if len(all_candidates) >= MIN_GOOD_CANDIDATES:
                    break

            if not all_candidates:
                return []

            # Finale Bewertung aller Kandidaten
            for candidate in all_candidates:
                candidate["score"] = product_score(candidate, parsed)

            all_candidates.sort(
                key=lambda item: (
                    item.get("score", 0),
                    item.get("price") is not None,
                ),
                reverse=True,
            )

            selected = all_candidates[:MAX_PRODUCTS]
            products: List[Dict] = []

            # Detailseiten scrapen während Browser noch geöffnet ist
            for candidate in selected:
                if scrape_details and "base_url" in candidate:
                    logger.info(f"[Winkler] Scraping detail: {candidate['base_url']}")
                    detail_data = scrape_detail_page(page, candidate["base_url"])

                    if detail_data and detail_data.get("variants"):
                        for v in detail_data["variants"]:
                            product = {
                                "url": candidate.get("url", ""),
                                "base_url": candidate.get("base_url", ""),
                                "title": v.get("title") or candidate.get("title", ""),
                                "article": v.get("article") or candidate.get("article", ""),
                                "price": v.get("price") if v.get("price") is not None else candidate.get("price"),
                                "score": candidate.get("score", 0),
                                "image_url": v.get("image_url") or detail_data.get("image_url") or "",
                                "images": [v.get("image_url")] if v.get("image_url") else [],
                            }
                            products.append(product)
                    elif detail_data:
                        product = {
                            "url": candidate.get("url", ""),
                            "base_url": candidate.get("base_url", ""),
                            "title": detail_data.get("title") or candidate.get("title", ""),
                            "article": candidate.get("article", ""),
                            "price": candidate.get("price") or detail_data.get("price"),
                            "score": candidate.get("score", 0),
                            "description": detail_data.get("description", ""),
                            "image_url": detail_data.get("image_url") or "",
                            "images": detail_data.get("images", []),
                            "weight": detail_data.get("weight"),
                            "volume": detail_data.get("volume"),
                            "color": detail_data.get("color"),
                        }
                        products.append(product)
                    else:
                        product = {
                            "url": candidate.get("url", ""),
                            "base_url": candidate.get("base_url", ""),
                            "title": candidate.get("title", ""),
                            "article": candidate.get("article", ""),
                            "price": candidate.get("price"),
                            "score": candidate.get("score", 0),
                        }
                        products.append(product)
                else:
                    product = {
                        "url": candidate.get("url", ""),
                        "base_url": candidate.get("base_url", ""),
                        "title": candidate.get("title", ""),
                        "article": candidate.get("article", ""),
                        "price": candidate.get("price"),
                        "score": candidate.get("score", 0),
                    }
                    products.append(product)

    except Exception as e:
        logger.error(f"Fehler in Such-Funktion: {e}")

    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass

    return products


def search_winkler(
    query: str,
    scrape_details: bool = True,
) -> List[Dict]:
    """Sucht zuerst per HTTP und fällt bei Fehlern auf Playwright zurück."""
    try:
        products = search_winkler_requests(
            query,
            scrape_details=scrape_details,
        )
        if products is not None:
            return products
    except Exception as exc:
        logger.warning(
            "[Winkler] Schneller Suchweg fehlgeschlagen: %s",
            exc,
        )

    return search_winkler_playwright(
        query,
        scrape_details=scrape_details,
    )


def format_results(products: List[Dict]) -> None:
    """Formatiert und druckt Ergebnisse zur Ausgabe."""
    if not products:
        logger.info("[Winkler] Keine passenden Produkte gefunden.")
        return
    
    logger.info("\n[Winkler] ERGEBNISSE:")
    
    for index, product in enumerate(products, start=1):
        title = product.get("title", "")[:60] + "..." if len(product.get("title", "")) > 60 else product.get("title", "")
        price_text = f"{product.get('price', 0):.2f}" if product.get("price") is not None else "Kein Preis"
        
        logger.info(
            f"{index}. {title} | "
            f"{product.get('article', '[]')} | "
            f"{price_text} € | "
            f"Score {product.get('score', 0)}"
        )


def main():
    """Haupt-Eingabefunktion für CLI-Verwendung."""
    if len(sys.argv) < 2:
        logger.warning(
            'Verwendung: python scrapers/winkler.py "Suchbegriff"'
        )
        sys.exit(1)

    query = " ".join(sys.argv[1:])
    
    logger.info(f"[Winkler] Suche: {query}")
    
    products = search_winkler(query, scrape_details=True)
    
    format_results(products)


if __name__ == "__main__":
    main()
