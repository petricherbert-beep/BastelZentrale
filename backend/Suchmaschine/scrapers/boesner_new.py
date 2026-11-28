"""Kompatibilitäts-Wrapper für bisherige Importe von boesner_new."""

from scrapers.boesner import BASE_URL, BoesnerScraper, Product, Variant

__all__ = [
    "BASE_URL",
    "BoesnerScraper",
    "Product",
    "Variant",
]
