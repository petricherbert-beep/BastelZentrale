from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class ProductResult:
    supplier: str
    title: str
    article_number: Optional[str] = None
    price: Optional[float] = None
    image_url: str = ""
    product_url: str = ""
    score: int = 0

    def __post_init__(self):
        if self.supplier is not None:
            self.supplier = self.supplier.strip()

        if self.title is not None:
            self.title = self.title.strip()

        if self.article_number is not None:
            self.article_number = self.article_number.strip() or None

        if self.image_url is not None:
            self.image_url = self.image_url.strip()

        if self.product_url is not None:
            self.product_url = self.product_url.strip()


@dataclass
class Product:
    shop: str
    title: str
    url: Optional[str] = None
    image_url: Optional[str] = None

    article_number: Optional[str] = None
    price: Optional[float] = None

    brand: Optional[str] = None
    color: Optional[str] = None

    quantities: List[str] = field(default_factory=list)
    category: Optional[str] = None

    # Vom Matcher / Ranking gesetzt
    score: float = 0.0
    score_details: List[str] = field(default_factory=list)

    def __post_init__(self):
        if self.title:
            self.title = self.title.strip()

        if self.shop:
            self.shop = self.shop.strip()

        if self.url is not None:
            self.url = self.url.strip() or None

        if self.image_url is not None:
            self.image_url = self.image_url.strip() or None

    def __str__(self):
        price = (
            f"{self.price:.2f} €"
            if self.price is not None
            else "-"
        )

        return (
            f"{self.shop}: "
            f"{self.title} "
            f"({price})"
        )
