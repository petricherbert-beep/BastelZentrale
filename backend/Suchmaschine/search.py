from concurrent.futures import ThreadPoolExecutor, as_completed

from models import Product


class SearchEngine:

    def __init__(self, scrapers):
        self.scrapers = scrapers

    def search(self, query: str):
        products = []

        with ThreadPoolExecutor(
            max_workers=len(self.scrapers)
        ) as executor:

            futures = {
                executor.submit(
                    scraper.search,
                    query,
                ): scraper
                for scraper in self.scrapers
            }

            for future in as_completed(futures):

                scraper = futures[future]

                try:
                    results = future.result()

                    if results:
                        products.extend(results)

                except Exception as exc:
                    print(
                        f"[ERROR] "
                        f"{scraper.name}: {exc}"
                    )

        return products

