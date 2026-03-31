"""MCP Carrefour — Serveur MCP pour les courses Carrefour."""

import json
import logging
import uuid

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from src.api.client import CarrefourClient
from src.api.models import Cart

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

server = Server("mcp-carrefour")
client = CarrefourClient()
cart = Cart(id=str(uuid.uuid4()))


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="search_products",
            description="Rechercher des produits dans le catalogue Carrefour Drive. Retourne les noms, prix, marques et liens vers les produits.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Terme de recherche (ex: 'lait d'avoine bio', 'pâtes', 'savon de marseille')",
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 10,
                        "description": "Nombre max de résultats (1-30)",
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["relevance", "price_asc", "price_desc"],
                        "default": "relevance",
                        "description": "Tri des résultats",
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="get_product_details",
            description="Obtenir les détails d'un produit Carrefour (nutrition, ingrédients, prix exact). Utiliser l'URL du produit obtenue via search_products.",
            inputSchema={
                "type": "object",
                "properties": {
                    "product_url": {
                        "type": "string",
                        "description": "URL du produit (ex: '/p/lait-avoine-bio-3245413451804')",
                    },
                },
                "required": ["product_url"],
            },
        ),
        Tool(
            name="find_stores",
            description="Trouver les magasins et drives Carrefour proches d'un code postal.",
            inputSchema={
                "type": "object",
                "properties": {
                    "postal_code": {
                        "type": "string",
                        "description": "Code postal (ex: '75001', '77100')",
                    },
                    "store_type": {
                        "type": "string",
                        "enum": ["drive", "delivery", "all"],
                        "default": "all",
                        "description": "Type de magasin",
                    },
                },
                "required": ["postal_code"],
            },
        ),
        Tool(
            name="add_to_cart",
            description="Ajouter un ou plusieurs produits au panier de courses.",
            inputSchema={
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "product_id": {
                                    "type": "string",
                                    "description": "ID (EAN) du produit",
                                },
                                "name": {
                                    "type": "string",
                                    "description": "Nom du produit",
                                },
                                "price": {
                                    "type": "number",
                                    "description": "Prix unitaire",
                                },
                                "quantity": {
                                    "type": "integer",
                                    "default": 1,
                                    "description": "Quantité",
                                },
                            },
                            "required": ["product_id", "name", "price"],
                        },
                        "description": "Produits à ajouter",
                    },
                },
                "required": ["items"],
            },
        ),
        Tool(
            name="view_cart",
            description="Voir le contenu actuel du panier de courses avec le total.",
            inputSchema={
                "type": "object",
                "properties": {},
            },
        ),
        Tool(
            name="remove_from_cart",
            description="Retirer un produit du panier.",
            inputSchema={
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": "string",
                        "description": "ID (EAN) du produit à retirer",
                    },
                },
                "required": ["product_id"],
            },
        ),
        Tool(
            name="get_promotions",
            description="Obtenir les promotions Carrefour en cours pour une catégorie de produits.",
            inputSchema={
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "description": "Catégorie (ex: 'fruits', 'boissons', 'hygiene', 'bio')",
                    },
                },
                "required": ["category"],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    global cart

    try:
        if name == "search_products":
            results = client.search_products(
                query=arguments["query"],
                max_results=arguments.get("max_results", 10),
                sort_by=arguments.get("sort_by", "relevance"),
            )
            if not results:
                return [TextContent(type="text", text="Aucun produit trouvé pour cette recherche.")]

            lines = [f"**{len(results)} produit(s) trouvé(s) pour \"{arguments['query']}\"**\n"]
            for i, p in enumerate(results, 1):
                price_str = f"{p['price']:.2f}€" if p['price'] > 0 else "Prix non dispo"
                bio = " [BIO]" if p.get('is_bio') else ""
                promo = f" PROMO: {p['promo_detail']}" if p.get('is_promo') else ""
                lines.append(
                    f"{i}. **{p['name']}**{bio}\n"
                    f"   Prix: {price_str} | EAN: {p['ean']}\n"
                    f"   URL: {p['url']}{promo}\n"
                )
            return [TextContent(type="text", text="\n".join(lines))]

        elif name == "get_product_details":
            product = client.get_product_details(arguments["product_url"])
            if not product:
                return [TextContent(type="text", text="Produit introuvable.")]
            return [TextContent(type="text", text=json.dumps(product, indent=2, ensure_ascii=False))]

        elif name == "find_stores":
            stores = client.find_stores(
                postal_code=arguments["postal_code"],
                store_type=arguments.get("store_type", "all"),
            )
            if not stores:
                return [TextContent(type="text", text="Aucun magasin trouvé.")]

            lines = [f"**{len(stores)} magasin(s) trouvé(s) près de {arguments['postal_code']}**\n"]
            for s in stores:
                lines.append(f"- **{s['name']}** ({s['store_type']})\n  ID: {s['id']}")
            return [TextContent(type="text", text="\n".join(lines))]

        elif name == "add_to_cart":
            from src.api.models import Product

            added = []
            for item in arguments["items"]:
                product = Product(
                    id=item["product_id"],
                    name=item["name"],
                    brand="",
                    price=item["price"],
                    price_per_unit="",
                    image_url="",
                    available=True,
                    url="",
                    ean=item["product_id"],
                )
                qty = item.get("quantity", 1)
                cart.add_item(product, qty)
                added.append(f"  - {qty}x {item['name']} ({item['price']:.2f}€)")

            lines = ["**Produit(s) ajouté(s) au panier :**\n"]
            lines.extend(added)
            lines.append(f"\n**Total panier : {cart.total:.2f}€** ({cart.item_count} article(s))")
            return [TextContent(type="text", text="\n".join(lines))]

        elif name == "view_cart":
            if not cart.items:
                return [TextContent(type="text", text="Le panier est vide.")]

            lines = ["**Panier de courses :**\n"]
            for item in cart.items:
                lines.append(
                    f"  - {item.quantity}x {item.product.name} "
                    f"— {item.subtotal:.2f}€ ({item.product.price:.2f}€/u)"
                )
            lines.append(f"\n**Total : {cart.total:.2f}€** ({cart.item_count} article(s))")
            return [TextContent(type="text", text="\n".join(lines))]

        elif name == "remove_from_cart":
            product_id = arguments["product_id"]
            before = cart.item_count
            cart.remove_item(product_id)
            if cart.item_count < before:
                return [TextContent(type="text", text=f"Produit {product_id} retiré. Total: {cart.total:.2f}€")]
            return [TextContent(type="text", text=f"Produit {product_id} non trouvé dans le panier.")]

        elif name == "get_promotions":
            category = arguments["category"]
            results = client.search_products(
                query=f"promotion {category}",
                max_results=10,
                sort_by="relevance",
            )
            promos = [p for p in results if p.get("is_promo")]
            if not promos:
                # Retourner tous les résultats même sans flag promo
                promos = results

            lines = [f"**Produits/promotions pour \"{category}\" :**\n"]
            for p in promos[:10]:
                price_str = f"{p['price']:.2f}€" if p['price'] > 0 else "Prix non dispo"
                lines.append(f"  - {p['name']} — {price_str}")
            return [TextContent(type="text", text="\n".join(lines))]

        else:
            return [TextContent(type="text", text=f"Outil inconnu : {name}")]

    except Exception as e:
        logger.error(f"Error in {name}: {e}", exc_info=True)
        return [TextContent(type="text", text=f"Erreur : {str(e)}")]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
