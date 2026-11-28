"""
Shop-Scraper
============

Hier werden die verfügbaren Scraper exportiert.

Jeder Scraper stellt eine Klasse bereit, die mindestens
eine search(query)-Methode besitzt.
"""

from .boesner import BoesnerScraper

__all__ = [
    "BoesnerScraper",
]
