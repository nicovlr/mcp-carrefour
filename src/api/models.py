"""Modèles de données Carrefour."""

from dataclasses import dataclass, field


@dataclass
class Product:
    id: str
    name: str
    brand: str
    price: float
    price_per_unit: str
    image_url: str
    available: bool
    url: str
    nutriscore: str | None = None
    is_bio: bool = False
    is_promo: bool = False
    promo_detail: str | None = None
    category: str = ""
    ean: str | None = None
    rating: float | None = None
    rating_count: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "brand": self.brand,
            "price": self.price,
            "price_per_unit": self.price_per_unit,
            "image_url": self.image_url,
            "available": self.available,
            "url": f"https://www.carrefour.fr{self.url}" if self.url.startswith("/") else self.url,
            "nutriscore": self.nutriscore,
            "is_bio": self.is_bio,
            "is_promo": self.is_promo,
            "promo_detail": self.promo_detail,
            "category": self.category,
            "ean": self.ean,
            "rating": self.rating,
            "rating_count": self.rating_count,
        }


@dataclass
class Store:
    id: str
    name: str
    address: str
    postal_code: str
    city: str
    store_type: str
    lat: float = 0.0
    lon: float = 0.0
    drive_available: bool = False
    delivery_available: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "address": self.address,
            "postal_code": self.postal_code,
            "city": self.city,
            "store_type": self.store_type,
            "lat": self.lat,
            "lon": self.lon,
            "drive_available": self.drive_available,
            "delivery_available": self.delivery_available,
        }


@dataclass
class CartItem:
    product: Product
    quantity: int
    subtotal: float

    def to_dict(self) -> dict:
        return {
            "product": self.product.to_dict(),
            "quantity": self.quantity,
            "subtotal": self.subtotal,
        }


@dataclass
class Cart:
    id: str
    items: list[CartItem] = field(default_factory=list)
    total: float = 0.0
    savings: float = 0.0

    @property
    def item_count(self) -> int:
        return sum(item.quantity for item in self.items)

    def add_item(self, product: Product, quantity: int = 1) -> None:
        for item in self.items:
            if item.product.id == product.id:
                item.quantity += quantity
                item.subtotal = item.product.price * item.quantity
                self._recalculate()
                return
        self.items.append(CartItem(product=product, quantity=quantity, subtotal=product.price * quantity))
        self._recalculate()

    def remove_item(self, product_id: str) -> None:
        self.items = [item for item in self.items if item.product.id != product_id]
        self._recalculate()

    def _recalculate(self) -> None:
        self.total = sum(item.subtotal for item in self.items)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "items": [item.to_dict() for item in self.items],
            "total": round(self.total, 2),
            "savings": round(self.savings, 2),
            "item_count": self.item_count,
        }
