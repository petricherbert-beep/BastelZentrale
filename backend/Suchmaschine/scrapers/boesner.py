#!/usr/bin/env python3
"""Neu aufgebauter Boesner-Scraper.

Die Implementierung ist bewusst unabhängig vom bisherigen Scraper.
Varianten werden produkttypspezifisch ausgewertet.
"""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.boesner.at"
logger = logging.getLogger(__name__)

COLOR_ALIASES = {
    "weiss": {"weiss", "white"},
    "schwarz": {"schwarz", "black"},
    "rot": {"rot", "red"},
    "blau": {"blau", "blue"},
    "gruen": {"gruen", "grün", "green"},
    "gelb": {"gelb", "yellow"},
    "orange": {"orange"},
    "violett": {"violett", "lila", "purple"},
    "braun": {"braun", "brown"},
    "rosa": {"rosa", "pink"},
    "pink": {"pink"},
    "gold": {"gold"},
    "silber": {"silber", "silver"},
    "bronze": {"bronze"},
    "kupfer": {"kupfer", "copper"},
}


@dataclass(frozen=True)
class Variant:
    sku: str | None
    name: str
    price: float | None
    amount: str | None
    url: str
    available: bool = True
    order_number: str | None = None
    image_url: str | None = None


@dataclass(frozen=True)
class Product:
    name: str
    url: str
    variants: tuple[Variant, ...]
    image_url: str | None = None


class BoesnerScraper:
    """Neue, eigenständige Implementierung."""

    def __init__(self, timeout: int = 20):
        self.timeout = timeout
        self._local = threading.local()
        self.session = self._build_session()
        self._local.session = self.session

    @staticmethod
    def _build_session() -> requests.Session:
        session = requests.Session()
        session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 Chrome/131 Safari/537.36"
            ),
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        })
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=16,
            pool_maxsize=16,
            max_retries=0,
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _get_session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._build_session()
            self._local.session = session
        return session

    @staticmethod
    def normalize(value: str) -> str:
        value = value.casefold().replace("ß", "ss")
        value = value.replace("ä", "ae").replace("ö", "oe")
        value = value.replace("ü", "ue")
        return re.sub(r"\s+", " ", value).strip()

    @staticmethod
    def parse_price(value: str | None) -> float | None:
        if not value:
            return None

        match = re.search(r"\d[\d.]*[,.]?\d{0,2}", str(value))
        if not match:
            return None

        raw = match.group().replace(" ", "")
        if "," in raw:
            raw = raw.replace(".", "").replace(",", ".")
        elif raw.count(".") > 1:
            raw = raw.replace(".", "")

        try:
            return float(raw)
        except ValueError:
            return None

    @staticmethod
    def extract_amounts(text: str) -> list[str]:
        if not text:
            return []
        matches = re.findall(
            r"\b\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l)\b",
            text,
            re.IGNORECASE,
        )
        return [m.strip() for m in matches]

    @staticmethod
    def parse_pack_amount(sku: str | None, label: str) -> str | None:
        if sku:
            m = re.search(r"_PACK(\d+)", sku, re.I)
            if m:
                return f"{m.group(1)} Stück"
            m2 = re.search(r"PACK(\d+)", sku, re.I)
            if m2:
                return f"{m2.group(1)} Stück"

        m_label = re.search(r"\b(\d+)\s*(?:er-pack|er-set|pack|stück|stk\.?)\b", label, re.I)
        if m_label:
            return m_label.group(0).strip()

        m_size = re.search(r"\b\d+(?:[.,]\d+)?\s*(?:ml|g|kg|l)\b", label, re.I)
        if m_size:
            return m_size.group(0).strip()

        return None

    @classmethod
    def parse_product_page(cls, html: str, url: str = "") -> dict:
        soup = BeautifulSoup(html, "html.parser")
        desc = soup.select_one(".product--description")
        text = desc.get_text(" ", strip=True) if desc else html
        amounts = cls.extract_amounts(text)
        return {"amounts": amounts}

    @classmethod
    def extract_size_variant_options(cls, soup: BeautifulSoup) -> list:
        opts = []
        for select in soup.select("select[name^='group[']"):
            field = select.get("name", "")
            for option in select.select("option"):
                if option.has_attr("disabled"):
                    continue
                val = str(option.get("value", "")).strip()
                label = " ".join(option.get_text(" ", strip=True).split())
                if not val or not label or label.lower() in {"stk", "stk.", "stück"} or "nicht verfügbar" in label.lower() or "bitte wählen" in label.lower():
                    continue
                opts.append({"field": field, "value": val, "label": label})
        return opts

    @classmethod
    def extract_image_url(cls, soup_or_html: BeautifulSoup | str, url: str = "") -> str | None:
        if isinstance(soup_or_html, str):
            soup = BeautifulSoup(soup_or_html, "html.parser")
        else:
            soup = soup_or_html

        og = soup.select_one('meta[property="og:image"], meta[name="og:image"]')
        if og and og.get("content"):
            img = urljoin(url or BASE_URL, og["content"])
            if "no-picture" not in img.lower() and "placeholder" not in img.lower():
                return img

        for selector in (
            ".product--image-container img",
            ".image-slider--item img",
            ".image--element img",
            ".product--image img",
        ):
            for el in soup.select(selector):
                src = el.get("data-img-large") or el.get("data-src") or el.get("src")
                if src:
                    img = urljoin(url or BASE_URL, src)
                    if "no-picture" not in img.lower() and "placeholder" not in img.lower():
                        return img

        return None

    @classmethod
    def expand_size_variants(cls, product, query="", session=None):
        return cls.expand_all_variants(product, query, session=session)

    @classmethod
    def expand_all_variants(cls, product, query="", session=None):
        scraper = cls()
        if session:
            scraper.session = session
            if hasattr(scraper, "_local"):
                scraper._local.session = session
        if not product.url:
            return []
        try:
            soup = scraper.fetch(product.url)
        except Exception:
            return [product]

        p_name = soup.select_one("h1")
        name = p_name.get_text(" ", strip=True) if p_name else product.title
        desc = soup.select_one(".product--description")
        desc_text = desc.get_text(" ", strip=True) if desc else ""
        desc_amounts = cls.extract_amounts(desc_text) or cls.extract_amounts(name)

        variants = scraper.parse_variants(soup, product.url)
        if not variants:
            return [product]

        from models import Product as ModelProduct
        results = []
        for v in variants:
            v_amounts = cls.extract_amounts(v.amount or "")
            quantities = v_amounts or desc_amounts or ([v.amount] if v.amount else [])
            art_no = v.order_number if v.order_number else (v.sku if v.sku and not v.sku.isdigit() else None)
            # Größe aus Artikelnummer ableiten (z.B. ECOPXL6080 -> 60 x 80 cm),
            # da das Select-Label (v.name) von Boesner nicht immer zur echten
            # Artikelnummer passt. Die Artikelnummer kommt von der Detailseite
            # und ist die zuverlässigere Quelle.
            order_size = cls._size_from_article_number(art_no) if art_no else None
            v_title_part = order_size or (v.name if "cm" in v.name.lower() or not re.search(r"\d+\s*[x×]\s*\d+", v.name) else f"{v.name} cm")
            title = f"{name} ({v_title_part})" if v_title_part and f"({v_title_part})" not in name else name
            results.append(ModelProduct(
                shop="Boesner",
                title=title,
                url=v.url,
                article_number=art_no,
                price=v.price,
                color=v.name,
                quantities=quantities,
            ))
        return results

    @staticmethod
    def _size_from_article_number(art_no: str | None) -> str | None:
        """Extrahiert LxB-Größe aus Boesner-Artikelnummer (z.B. ECOPXL6080 -> '60 x 80 cm')."""
        if not art_no:
            return None
        m = re.search(r"(\d{2,3})(\d{2,3})$", art_no)
        if not m:
            return None
        w, h = m.group(1), m.group(2)
        return f"{w} x {h} cm"

    def fetch(self, url: str) -> BeautifulSoup:
        response = self._get_session().get(
            url,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return BeautifulSoup(response.text, "html.parser")

    def search_products(self, query: str) -> list[tuple[str, str]]:
        """Sucht Produktseiten; Variantenfilter kommen danach."""
        response = self._get_session().get(
            f"{BASE_URL}/search",
            params={"sSearch": query},
            timeout=self.timeout,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")

        results: list[tuple[str, str]] = []
        seen: set[str] = set()

        for link in soup.select("a[href]"):
            href = link.get("href", "")
            title = " ".join(link.get_text(" ", strip=True).split())

            if not title or not href:
                continue

            url = urljoin(BASE_URL, href).split("#", 1)[0]
            if (
                "boesner.at/" not in url
                or "/search" in url
                or url in seen
            ):
                continue

            if not re.search(r"-\d{4,}(?:\?|$)", url):
                continue

            seen.add(url)
            results.append((title, url))

        return results

    def parse_color_variants(
        self,
        soup: BeautifulSoup,
        product_url: str,
    ) -> tuple[Variant, ...]:
        """Liest Farbvarianten aus .variant--color-picker Elementen."""
        variants: list[Variant] = []
        seen: set[str] = set()

        candidates = soup.select(".variant--color-picker")
        excluded_classes = {
            "also-bought", "also-bought--content",
            "product-slider", "product--box",
            "recommendation", "recommendations",
        }

        for item in candidates:
            ancestors = [item, *item.parents]
            if any(
                node.get("data-list-id") == "also-bought"
                or excluded_classes.intersection(node.get("class", []))
                for node in ancestors
                if getattr(node, "attrs", None) is not None
            ):
                continue

            meta = item.select_one(".picker--meta") or item

            sku = (
                meta.get("meta-data-article-number")
                or meta.get("data-article-number")
                or meta.get("data-ordernumber")
                or meta.get("data-variant-sku")
                or item.get("data-article-number")
                or item.get("data-ordernumber")
                or item.get("data-variant-sku")
            )

            if not sku:
                text = meta.get_text(" ", strip=True)
                match = re.search(r"\b[A-Z]\d{5,}_[A-Z]{2,}\b", text)
                if match:
                    sku = match.group(0)

            if not sku:
                continue

            sku = str(sku).strip()
            if sku in seen:
                continue

            color_node = item.select_one(".picker--color-name")
            name_node = color_node or item.select_one(
                "[data-variant-name], .picker--title, "
                "[itemprop='name'], .product--title, "
                ".product--name, h2, h3"
            )

            if not name_node:
                continue

            name = name_node.get_text(" ", strip=True)
            if not name:
                continue

            raw_price = (
                meta.get("meta-data-article-price")
                or meta.get("data-price")
                or item.get("data-price")
            )
            price = self.parse_price(
                str(raw_price) if raw_price is not None else None
            )

            amount = (
                item.get("data-variant-amount")
                or item.get("data-amount")
            )
            if amount is not None:
                amount = str(amount).strip() or None

            img_node = item.select_one("img[src], img[data-src]")
            img_src = (
                item.get("data-img-large")
                or item.get("data-img")
                or (img_node.get("data-src") or img_node.get("src") if img_node else None)
            )
            v_img = urljoin(product_url, img_src) if img_src else None

            variants.append(Variant(
                sku=sku,
                name=name,
                price=price,
                amount=amount,
                url=product_url,
                image_url=v_img,
            ))
            seen.add(sku)

        return tuple(variants)

    def parse_keilrahmen_variants(
        self,
        soup: BeautifulSoup,
        product_url: str,
    ) -> tuple[Variant, ...]:
        """Erkennt Größenvarianten / Konfigurationsgruppen (z.B. Keilrahmen)."""
        variants: list[Variant] = []
        seen: set[str] = set()

        selectors = (
            ".variant--select select",
            ".variant--size-picker select",
            "select[name*='variant']",
            "select[name*='number']",
        )

        for selector in selectors:
            for select in soup.select(selector):
                ancestors = [select, *select.parents]
                if any(
                    node.get("data-list-id") == "also-bought"
                    or {"also-bought", "product--box", "recommendation",
                        "recommendations"}.intersection(node.get("class", []))
                    for node in ancestors
                    if getattr(node, "attrs", None) is not None
                ):
                    continue

                for option in select.select("option"):
                    if option.has_attr("disabled"):
                        continue

                    label = " ".join(option.get_text(" ", strip=True).split())
                    value = str(option.get("value", "")).strip()
                    if not label or not value:
                        continue

                    if re.search(r"bitte wählen|bitte waehlen|auswählen|auswaehlen", label, re.I):
                        continue

                    sku = (
                        option.get("data-article-number")
                        or option.get("data-ordernumber")
                        or option.get("data-variant-sku")
                        or option.get("data-variant")
                        or select.get("data-article-number")
                        or select.get("data-ordernumber")
                        or select.get("data-variant-sku")
                    )

                    if not sku:
                        match = re.search(
                            r"(?:[A-Z]\d{5,}_[A-Z]{2,}|\d{4,})",
                            value,
                        )
                        if match:
                            sku = match.group(0)

                    if not sku:
                        continue

                    sku = str(sku).strip()
                    if sku in seen:
                        continue

                    raw_price = (
                        option.get("data-price")
                        or option.get("data-article-price")
                        or select.get("data-price")
                    )
                    price = self.parse_price(
                        str(raw_price) if raw_price is not None else None
                    )

                    amount_match = re.search(
                        r"\b\d+(?:[.,]\d+)?\s*[x×]\s*"
                        r"\d+(?:[.,]\d+)?(?:\s*[x×]\s*"
                        r"\d+(?:[.,]\d+)?)?\s*(?:cm|mm)?\b",
                        label,
                        re.I,
                    )
                    amount = amount_match.group(0).strip() if amount_match else label

                    variants.append(Variant(
                        sku=sku,
                        name=label,
                        price=price,
                        amount=amount,
                        url=product_url,
                    ))
                    seen.add(sku)

        # Shopware Configurator select[name^="group["]
        configurators = soup.select("select[name^='group[']")
        fields = []

        for select in configurators:
            ancestors = [select, *select.parents]
            if any(
                node.get("data-list-id") == "also-bought"
                or {"also-bought", "product--box", "recommendation",
                    "recommendations"}.intersection(node.get("class", []))
                for node in ancestors
                if getattr(node, "attrs", None) is not None
            ):
                continue

            field_name = select.get("name", "").strip()
            options = []
            for option in select.select("option"):
                value = str(option.get("value", "")).strip()
                label = " ".join(option.get_text(" ", strip=True).split())
                if (
                    value
                    and label
                    and re.fullmatch(r"\d+", value)
                    and not option.has_attr("disabled")
                    and not re.search(
                        r"bitte wählen|bitte waehlen|auswählen|auswaehlen",
                        label,
                        re.I,
                    )
                ):
                    options.append((value, label, option))

            if options:
                fields.append((field_name, options))

        multi_option_fields = [f for f in fields if len(f[1]) > 1]
        target_fields = multi_option_fields if multi_option_fields else fields

        for field_name, options in target_fields:
            for value, label, option in options:
                query = dict(parse_qsl(urlsplit(product_url).query))

                for fname, foptions in fields:
                    if fname == field_name:
                        query[fname] = value
                    else:
                        selected_val = foptions[0][0]
                        query[fname] = selected_val

                parts = urlsplit(product_url)
                variant_url = urlunsplit((
                    parts.scheme, parts.netloc, parts.path,
                    urlencode(query), parts.fragment
                ))

                if value in seen:
                    continue

                amount_match = re.search(
                    r"\b\d+(?:[.,]\d+)?\s*(?:[x×]\s*\d+(?:[.,]\d+)?(?:\s*[x×]\s*\d+(?:[.,]\d+)?)?\s*(?:cm|mm)?|ml|g|kg|l)\b",
                    label,
                    re.I,
                )
                amount = amount_match.group(0).strip() if amount_match else label

                variants.append(Variant(
                    sku=value,
                    name=label,
                    price=self.parse_price(
                        str(option.get("data-price"))
                        if option.get("data-price") is not None else None
                    ),
                    amount=amount,
                    url=variant_url,
                ))
                seen.add(value)

        return tuple(variants)

    def parse_variants(
        self,
        soup: BeautifulSoup,
        product_url: str,
    ) -> tuple[Variant, ...]:
        """Liest alle verfügbaren Varianten (Farben und Keilrahmen/Größen)."""
        color_variants = self.parse_color_variants(soup, product_url)
        if color_variants:
            return color_variants

        return self.parse_keilrahmen_variants(soup, product_url)

    def fetch_variant_details(
        self,
        variant: Variant,
        query: str = "",
    ) -> Variant | list[Variant]:
        """Liest echte Artikelnummer, Bestellnummer und Preis aus der konkreten Varianten-URL."""
        if not variant.sku and not variant.url:
            return variant

        parts = urlsplit(variant.url)
        params = dict(parse_qsl(parts.query))
        is_configurator = any(key.startswith("group[") for key in params)
        is_real_sku = bool(variant.sku and re.match(r"^[A-Z0-9]+_[A-Z0-9]+$", variant.sku))

        if is_real_sku and not is_configurator:
            params["number"] = variant.sku

        url = urlunsplit((
            parts.scheme, parts.netloc, parts.path,
            urlencode(params), parts.fragment
        ))

        soup = self.fetch(url)

        # Bei Konfigurator-Seiten: Prüfen ob die Detailseite die korrekte Variante anzeigt
        # (die über die group[]-URL angeforderte). Shopware zeigt auf der Detailseite
        # oft eine Standard-Variante, nicht die über group[] angeforderte. In dem Fall
        # darf die Artikelnummer der Detailseite NICHT übernommen werden, da sie dann
        # zu einer anderen Variante gehört (z.B. Titel "40x50" + Artikelnummer ECOPXL6080=60x80).
        variant_matches = True
        if is_configurator:
            requested_groups = {k: v for k, v in parse_qsl(parts.query) if k.startswith("group[")}
            for select in soup.select("select[name^='group[']"):
                field_name = select.get("name", "")
                if field_name not in requested_groups:
                    continue
                selected_option = select.select_one("option[selected]")
                if selected_option:
                    selected_val = selected_option.get("value", "").strip()
                    if selected_val and selected_val != requested_groups[field_name]:
                        variant_matches = False
                        break

        # Wenn eine Konfigurator-Seite nachgelagerte Farbpicker enthält (z.B. bei Stiften/Farben):
        if is_configurator and not is_real_sku:
            color_pickers = self.parse_color_variants(soup, url)
            if color_pickers:
                color_pickers = self.filter_variants_by_query(
                    color_pickers,
                    query,
                )
                if color_pickers:
                    expanded = []
                    for cv in color_pickers:
                        combined_name = f"{variant.name} - {cv.name}" if cv.name and cv.name.lower() not in variant.name.lower() else variant.name
                        cv_variant = replace(
                            cv,
                            name=combined_name,
                            amount=variant.amount or cv.amount,
                        )
                        detailed = self.fetch_variant_details(
                            cv_variant,
                            query=query,
                        )
                        if isinstance(detailed, list):
                            expanded.extend(detailed)
                        else:
                            expanded.append(detailed)
                    return expanded

        # Wenn die Detailseite die korrekte Variante anzeigt: Titel von der Detailseite
        # übernehmen (konsistent mit der Artikelnummer von der Detailseite).
        detail_title = None
        if is_configurator and variant_matches:
            h1_node = soup.select_one("h1")
            if h1_node:
                detail_title = h1_node.get_text(" ", strip=True)

        # Artikelnummer aus Shopware Hidden Input, URL oder JS Variables
        article_number = None
        node = soup.select_one('input[name="sAdd"][value]')
        if node:
            article_number = node.get("value", "").strip() or None

        if not article_number:
            html = str(soup)
            for pattern in (
                r"/note/add/ordernumber/([^\"'\s>]+)",
                r"pickupOrdernumber\s*=\s*['\"]([^'\"]+)",
                r'"ecomm_prodid"\s*:\s*"([^"]+)',
            ):
                match = re.search(pattern, html)
                if match:
                    article_number = match.group(1).strip()
                    break

        # Artikelnummer nur übernehmen, wenn die Detailseite die korrekte Variante anzeigt.
        # Sonst variant.sku (interne Option-ID von der Listenseite) behalten.
        resolved_sku = (
            article_number
            if is_configurator and article_number and variant_matches
            else (variant.sku or article_number)
        )

        # Bestellnummer in .entry--sku .is--order-number
        order_number = None
        node = soup.select_one(".entry--sku .is--order-number")
        if node:
            text = node.get_text(" ", strip=True)
            match = re.search(
                r"Bestellnummer:\s*(.+)",
                text,
                re.IGNORECASE,
            )
            if match:
                order_number = match.group(1).strip() or None
            elif text and not text.lower().startswith("bestellnummer"):
                order_number = text.strip() or None

        # Falls order_number noch fehlt, aber resolved_sku eine echte Artikelnummer ist:
        if not order_number and resolved_sku and re.match(r"^[A-Z0-9]+_[A-Z0-9]+$", resolved_sku):
            sku_url = urlunsplit((
                parts.scheme, parts.netloc, parts.path,
                urlencode({"number": resolved_sku}), parts.fragment
            ))
            try:
                sku_soup = self.fetch(sku_url)
                sku_node = sku_soup.select_one(".entry--sku .is--order-number")
                if sku_node:
                    text = sku_node.get_text(" ", strip=True)
                    match = re.search(r"Bestellnummer:\s*(.+)", text, re.IGNORECASE)
                    if match:
                        order_number = match.group(1).strip() or None
                    elif text and not text.lower().startswith("bestellnummer"):
                        order_number = text.strip() or None
            except Exception:
                pass

        # Price
        price_node = soup.select_one('[itemprop="price"]')
        price = (
            self.parse_price(price_node.get("content"))
            if price_node and price_node.get("content") is not None
            else variant.price
        )

        pack_cnt = self.parse_pack_amount(resolved_sku, variant.name)
        final_amount = pack_cnt if pack_cnt else variant.amount

        v_img = variant.image_url or self.extract_image_url(soup, url)

        replace_kwargs = {
            "sku": resolved_sku,
            "url": url,
            "order_number": order_number,
            "price": price,
            "amount": final_amount,
            "image_url": v_img,
        }
        if detail_title:
            replace_kwargs["name"] = detail_title
        return replace(variant, **replace_kwargs)

    def parse_product(self, url: str, query: str = "") -> Product:
        """Liest Produkt und ermittelt Details für jede konkrete Variante."""
        soup = self.fetch(url)
        heading = soup.select_one("h1")
        name = heading.get_text(" ", strip=True) if heading else ""

        base_img = self.extract_image_url(soup, url)
        variants = self.parse_variants(soup, url)

        # Vorab-Filterung der Varianten nach Suchbegriffen (z.B. Farben/Mengen)
        if query and variants:
            filtered = self.filter_variants_by_query(variants, query)
            if filtered:
                variants = filtered

        detailed_variants = []
        if len(variants) > 1:
            with ThreadPoolExecutor(max_workers=8) as executor:
                futures = [
                    executor.submit(
                        self.fetch_variant_details,
                        variant,
                        query,
                    )
                    for variant in variants
                ]
                for future in futures:
                    res = future.result()
                    if isinstance(res, (list, tuple)):
                        detailed_variants.extend(res)
                    else:
                        detailed_variants.append(res)
        else:
            for variant in variants:
                res = self.fetch_variant_details(
                    variant,
                    query=query,
                )
                if isinstance(res, (list, tuple)):
                    detailed_variants.extend(res)
                else:
                    detailed_variants.append(res)

        detailed_variants = [
            replace(v, image_url=v.image_url or base_img) for v in detailed_variants
        ]

        return Product(
            name=name,
            url=url,
            variants=tuple(detailed_variants),
            image_url=base_img,
        )

    @staticmethod
    def _dimension_specs(
        query: str,
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Erkennt Größen wie '30 x 30' oder '750 ml' in der Suche."""
        text = query.casefold().replace("×", "x")
        pairs: list[tuple[str, str]] = []
        units: list[tuple[str, str]] = []

        for match in re.finditer(
            r"(\d+(?:[.,]\d+)?)\s*x\s*(\d+(?:[.,]\d+)?)",
            text,
        ):
            pairs.append((
                match.group(1).replace(",", "."),
                match.group(2).replace(",", "."),
            ))

        for match in re.finditer(
            r"(\d+(?:[.,]\d+)?)\s*(ml|g|kg|l)\b",
            text,
        ):
            units.append((
                match.group(1).replace(",", "."),
                match.group(2),
            ))

        return pairs, units

    @staticmethod
    def _variant_matches_dimensions(
        name: str,
        pairs: list[tuple[str, str]],
        units: list[tuple[str, str]],
    ) -> bool:
        normalized = re.sub(
            r"\s+",
            "",
            name.casefold().replace("×", "x").replace(",", "."),
        )

        for first, second in pairs:
            if first == second:
                if normalized.count(first) < 2:
                    return False
            elif first not in normalized or second not in normalized:
                return False

        for value, unit in units:
            if value not in normalized or unit not in normalized:
                return False

        return bool(pairs or units)

    def filter_variants_by_query(
        self,
        variants: tuple[Variant, ...],
        query: str,
    ) -> tuple[Variant, ...]:
        """Filtert Varianten nach Maßen, Farben und Mengen aus der Suche."""
        if not variants or not query:
            return variants

        candidates = variants
        dimension_pairs, dimension_units = self._dimension_specs(query)

        if dimension_pairs or dimension_units:
            dimension_matches = [
                variant
                for variant in candidates
                if self._variant_matches_dimensions(
                    variant.name,
                    dimension_pairs,
                    dimension_units,
                )
            ]
            if dimension_matches:
                candidates = tuple(dimension_matches)

        raw_words = [
            word.strip().lower()
            for word in query.split()
            if len(word.strip()) >= 3
        ]
        specs: set[str] = set()

        for word in raw_words:
            normalized = self.normalize(word)

            for aliases in COLOR_ALIASES.values():
                normalized_aliases = {
                    self.normalize(alias)
                    for alias in aliases
                }
                if normalized in normalized_aliases:
                    specs.update(normalized_aliases)
                    break

        if not specs:
            return tuple(candidates)

        matched = [
            variant
            for variant in candidates
            if any(
                spec in self.normalize(variant.name)
                for spec in specs
            )
        ]

        return tuple(matched) if matched else tuple(candidates)

    def search(
        self,
        query: str,
        limit: int | None = None,
    ) -> list[Product]:
        """Sucht Produkte und begrenzt optional die Ergebnisanzahl."""
        results = self.search_products(query)
        if not results:
            return []

        products_by_index: dict[int, Product] = {}
        workers = min(4, len(results))

        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(self.parse_product, url, query): index
                for index, (_, url) in enumerate(results)
            }

            for future in as_completed(future_map):
                index = future_map[future]

                try:
                    product = future.result()
                except Exception as exc:
                    logger.warning(
                        "Boesner-Produkt %d konnte nicht geladen werden: %s",
                        index + 1,
                        exc,
                    )
                    continue

                filtered_vars = self.filter_variants_by_query(
                    product.variants,
                    query,
                )
                products_by_index[index] = replace(
                    product,
                    variants=filtered_vars,
                )

        products = [
            products_by_index[index]
            for index in sorted(products_by_index)
        ]

        return products[:limit] if limit is not None else products


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        query = " ".join(sys.argv[1:]).strip()
    else:
        query = input("Suchbegriff: ").strip()

    if not query:
        print("Fehler: Kein Suchbegriff angegeben.")
        sys.exit(1)

    print(f"Suche auf boesner.at nach '{query}'...")
    scraper = BoesnerScraper()
    products = scraper.search(query)

    print(f"\n{len(products)} Produkt(e) gefunden:\n")
    for i, product in enumerate(products, 1):
        print("=" * 70)
        print(f"Produkt {i}: {product.name}")
        print(f"URL: {product.url}")
        print(f"Varianten ({len(product.variants)}):")
        for v in product.variants:
            order_info = f"Bestellnr.: {v.order_number}" if v.order_number else "Bestellnr.: -"
            price_info = f"{v.price:.2f} €" if v.price is not None else "Preis k.A."
            print(f"  • SKU: {v.sku or '-':<14} | {order_info:<20} | Name: {v.name:<25} | Preis: {price_info}")
        print()

