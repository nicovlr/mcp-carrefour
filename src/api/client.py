"""Client HTTP pour l'API Carrefour — scraping SSR + API quand possible."""

import json
import re
import time
import logging
from urllib.parse import quote_plus

from curl_cffi import requests as cffi_requests

from src.api.models import Product, Store
from src.cache.cache import Cache

logger = logging.getLogger(__name__)

BASE_URL = "https://www.carrefour.fr"

# Délai entre requêtes pour éviter le rate limiting
REQUEST_DELAY = 2.0


class CarrefourClient:
    def __init__(self, cache_ttl_minutes: int = 30):
        self.cache = Cache(ttl_minutes=cache_ttl_minutes)
        self._last_request_time = 0.0
        self._session_initialized = False
        self._session = cffi_requests.Session(impersonate="chrome")

    def _init_session(self) -> None:
        """Visite la homepage pour obtenir les cookies Cloudflare."""
        if self._session_initialized:
            return
        logger.info("Initializing session (visiting homepage)...")
        resp = self._session.get(BASE_URL)
        logger.info(f"Session init: {resp.status_code}, cookies: {list(self._session.cookies.keys())}")
        if resp.status_code == 200:
            self._session_initialized = True
            time.sleep(1)

    def _throttle(self) -> None:
        elapsed = time.time() - self._last_request_time
        if elapsed < REQUEST_DELAY:
            time.sleep(REQUEST_DELAY - elapsed)
        self._last_request_time = time.time()

    def _get_page(self, url: str, retries: int = 2) -> str:
        self._init_session()
        self._throttle()
        logger.info(f"Fetching: {url}")
        for attempt in range(retries + 1):
            resp = self._session.get(url)
            if resp.status_code in (403, 429):
                wait = 3 * (attempt + 1)
                logger.warning(f"{resp.status_code} on attempt {attempt + 1}, waiting {wait}s...")
                time.sleep(wait)
                self._session_initialized = False
                self._init_session()
                continue
            if resp.status_code >= 400:
                logger.error(f"HTTP {resp.status_code} for {url}")
                break
            return resp.text
        raise RuntimeError(f"Failed to fetch {url} after {retries + 1} attempts (last status: {resp.status_code})")

    def search_products(
        self, query: str, max_results: int = 10, sort_by: str = "relevance"
    ) -> list[dict]:
        cache_key = f"search:{query}:{max_results}:{sort_by}"
        cached = self.cache.get(cache_key)
        if cached:
            logger.info(f"Cache hit: {cache_key}")
            return cached

        sort_param = {
            "relevance": "",
            "price_asc": "&sort=price-asc",
            "price_desc": "&sort=price-desc",
        }.get(sort_by, "")

        url = f"{BASE_URL}/s?q={quote_plus(query)}{sort_param}"
        html = self._get_page(url)
        products = self._parse_search_results(html, max_results)

        result = [p.to_dict() for p in products]
        self.cache.set(cache_key, result)
        return result

    def get_product_details(self, product_url: str) -> dict | None:
        if not product_url.startswith("http"):
            product_url = f"{BASE_URL}{product_url}"

        cache_key = f"product:{product_url}"
        cached = self.cache.get(cache_key)
        if cached:
            return cached

        html = self._get_page(product_url)
        product = self._parse_product_page(html, product_url)
        if product:
            result = product.to_dict()
            self.cache.set(cache_key, result)
            return result
        return None

    def find_stores(self, postal_code: str, store_type: str = "all") -> list[dict]:
        cache_key = f"stores:{postal_code}:{store_type}"
        cached = self.cache.get(cache_key)
        if cached:
            return cached

        url = f"{BASE_URL}/magasin/liste/{postal_code}"
        html = self._get_page(url)
        stores = self._parse_store_results(html)

        if store_type != "all":
            stores = [s for s in stores if s.store_type == store_type or store_type in s.name.lower()]

        result = [s.to_dict() for s in stores]
        self.cache.set(cache_key, result)
        return result

    def _parse_search_results(self, html: str, max_results: int) -> list[Product]:
        """Parse les résultats de recherche depuis le HTML SSR."""
        products: list[Product] = []

        # Extraire le routeData (format Nuxt payload sérialisé)
        # Essayer plusieurs patterns (ONECF_INITIAL_STATE ou __INITIAL_STATE__)
        for pattern in [
            r'(?:window\.)?(?:ONECF_)?__INITIAL_STATE__\s*=\s*(\{.+?\})\s*;?\s*</script>',
            r'__INITIAL_STATE__\s*=\s*(\{.+?\})\s*;?\s*<',
        ]:
            route_data_match = re.search(pattern, html, re.DOTALL)
            if route_data_match:
                break

        if route_data_match:
            try:
                initial_state = json.loads(route_data_match.group(1))
                route_data = json.loads(initial_state.get("routeData", "[]"))
                products = self._extract_products_from_route_data(route_data, max_results)
                if products:
                    return products
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"Failed to parse routeData: {e}")

        # Fallback: parser le HTML directement
        products = self._extract_products_from_html(html, max_results)
        return products

    def _resolve(self, rd: list, val):
        """Résout une valeur indexée dans le routeData Nuxt."""
        if isinstance(val, int) and 0 <= val < len(rd):
            return rd[val]
        return val

    def _extract_products_from_route_data(
        self, rd: list, max_results: int
    ) -> list[Product]:
        """Extrait les produits du routeData Nuxt (tableau indexé JSON:API)."""
        products: list[Product] = []

        for item in rd:
            if len(products) >= max_results:
                break

            # Les produits sont des dicts avec type, id, attributes
            if not isinstance(item, dict):
                continue
            if not all(k in item for k in ("type", "id", "attributes")):
                continue

            resolved_type = self._resolve(rd, item["type"])
            if resolved_type != "product":
                continue

            attrs = self._resolve(rd, item["attributes"])
            if not isinstance(attrs, dict) or "ean" not in attrs:
                continue

            ean = str(self._resolve(rd, attrs["ean"]))
            title = str(self._resolve(rd, attrs.get("title", "")))
            brand = str(self._resolve(rd, attrs.get("brand", "")))
            slug = str(self._resolve(rd, attrs.get("slug", "")))

            # Prix via offers
            price = 0.0
            price_per_unit = ""
            offers_raw = self._resolve(rd, attrs.get("offers", {}))
            if isinstance(offers_raw, dict):
                for offer_key, offer_idx in offers_raw.items():
                    offer_obj = self._resolve(rd, offer_idx)
                    if isinstance(offer_obj, dict):
                        # offer_obj est {storeId: idx}
                        for store_key, store_offer_idx in offer_obj.items():
                            store_offer = self._resolve(rd, store_offer_idx)
                            if isinstance(store_offer, dict) and "attributes" in store_offer:
                                offer_attrs = self._resolve(rd, store_offer["attributes"])
                                if isinstance(offer_attrs, dict) and "price" in offer_attrs:
                                    price_obj = self._resolve(rd, offer_attrs["price"])
                                    if isinstance(price_obj, dict):
                                        price = float(self._resolve(rd, price_obj.get("price", 0)) or 0)
                                        price_per_unit = str(self._resolve(rd, price_obj.get("perUnitLabel", "")) or "")
                                    break
                            break

            # Nutriscore
            nutriscore = None
            ns_raw = self._resolve(rd, attrs.get("nutriscore"))
            if isinstance(ns_raw, dict) and "value" in ns_raw:
                nutriscore = str(self._resolve(rd, ns_raw["value"]) or "")
                if not nutriscore or nutriscore == "None":
                    nutriscore = None

            # Image
            image_url = ""
            images_raw = self._resolve(rd, attrs.get("images", []))
            if isinstance(images_raw, list) and images_raw:
                first_img = self._resolve(rd, images_raw[0])
                if isinstance(first_img, dict) and "medium" in first_img:
                    image_url = str(self._resolve(rd, first_img["medium"]) or "")

            # Promo
            is_promo = False
            promo_detail = None
            promo_raw = self._resolve(rd, attrs.get("promotion"))
            if isinstance(promo_raw, dict) and "label" in promo_raw:
                label = self._resolve(rd, promo_raw["label"])
                if label:
                    is_promo = True
                    promo_detail = str(label)

            # Rating
            rating = None
            rating_count = 0
            reviews_raw = self._resolve(rd, attrs.get("customerReviews"))
            if isinstance(reviews_raw, dict):
                avg = self._resolve(rd, reviews_raw.get("average"))
                cnt = self._resolve(rd, reviews_raw.get("count"))
                if isinstance(avg, (int, float)):
                    rating = float(avg)
                if isinstance(cnt, int):
                    rating_count = cnt

            url = f"/p/{slug}-{ean}"

            products.append(Product(
                id=ean,
                name=title,
                brand=brand,
                price=price,
                price_per_unit=price_per_unit,
                image_url=image_url,
                available=True,
                url=url,
                ean=ean,
                nutriscore=nutriscore,
                is_bio="bio" in title.lower() or "bio" in brand.lower(),
                is_promo=is_promo,
                promo_detail=promo_detail,
                rating=rating,
                rating_count=rating_count,
            ))

        return products

    def _extract_products_from_html(self, html: str, max_results: int) -> list[Product]:
        """Fallback : extraire les produits directement du HTML."""
        products: list[Product] = []

        # Pattern pour les liens produits
        product_pattern = re.compile(
            r'<a[^>]+href="(/p/([^"]+)-(\d{13}))"[^>]*>.*?</a>',
            re.DOTALL,
        )

        # Pattern pour les noms de produits
        name_pattern = re.compile(
            r'class="[^"]*product[^"]*name[^"]*"[^>]*>([^<]+)<',
            re.IGNORECASE,
        )

        # Trouver les URLs produit
        urls_found = set()
        for match in product_pattern.finditer(html):
            url, slug, ean = match.groups()
            if ean not in urls_found and len(products) < max_results:
                urls_found.add(ean)
                name = slug.replace("-", " ").title()
                products.append(Product(
                    id=ean,
                    name=name,
                    brand="",
                    price=0.0,
                    price_per_unit="",
                    image_url="",
                    available=True,
                    url=url,
                    ean=ean,
                ))

        return products

    def _parse_product_page(self, html: str, url: str) -> Product | None:
        """Parse une page produit individuelle."""
        # Extraire le JSON-LD si disponible
        jsonld_match = re.search(
            r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
            html,
            re.DOTALL,
        )
        if jsonld_match:
            try:
                data = json.loads(jsonld_match.group(1))
                if isinstance(data, list):
                    data = next((d for d in data if d.get("@type") == "Product"), data[0])
                if data.get("@type") == "Product":
                    offers = data.get("offers", {})
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}
                    return Product(
                        id=data.get("sku", data.get("gtin13", "")),
                        name=data.get("name", ""),
                        brand=data.get("brand", {}).get("name", "") if isinstance(data.get("brand"), dict) else str(data.get("brand", "")),
                        price=float(offers.get("price", 0)),
                        price_per_unit="",
                        image_url=data.get("image", ""),
                        available=offers.get("availability", "").endswith("InStock"),
                        url=url,
                        ean=data.get("gtin13"),
                    )
            except (json.JSONDecodeError, KeyError, StopIteration) as e:
                logger.warning(f"Failed to parse JSON-LD: {e}")

        # Extraire l'EAN de l'URL
        ean_match = re.search(r'-(\d{13})$', url.split("?")[0])
        ean = ean_match.group(1) if ean_match else ""

        # Extraire le titre
        title_match = re.search(r'<h1[^>]*>([^<]+)</h1>', html)
        name = title_match.group(1).strip() if title_match else ""

        if name:
            return Product(
                id=ean,
                name=name,
                brand="",
                price=0.0,
                price_per_unit="",
                image_url="",
                available=True,
                url=url,
                ean=ean,
            )
        return None

    def _parse_store_results(self, html: str) -> list[Store]:
        """Parse les résultats de recherche de magasins."""
        stores: list[Store] = []

        # Chercher les données JSON des magasins dans le HTML
        store_pattern = re.compile(
            r'href="/magasin/([^"]+)"[^>]*>.*?([^<]+)</a>',
            re.DOTALL,
        )

        seen = set()
        for match in store_pattern.finditer(html):
            store_slug, store_name = match.groups()
            store_name = store_name.strip()
            if store_slug not in seen and store_name:
                seen.add(store_slug)
                stores.append(Store(
                    id=store_slug,
                    name=store_name,
                    address="",
                    postal_code="",
                    city="",
                    store_type="drive" if "drive" in store_slug.lower() else "hypermarket",
                ))

        return stores

    def close(self) -> None:
        self._session.close()
