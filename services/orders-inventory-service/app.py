"""Servicio de Órdenes e Inventario (PostgreSQL ACID + comunicación HTTP) — Puerto 8003."""

from __future__ import annotations

import os
import httpx
from flask import Flask, Response, jsonify, request
from storage import (
    AuthError,
    DatabaseUnavailableError,
    DomainError,
    DuplicateAccountError,
    InsufficientStockError,
    create_store,
)

app = Flask(__name__)
store = create_store()

CART_API_URL = os.getenv("CART_API_URL", "http://cart-service:8002").rstrip("/")
CATALOG_API_URL = os.getenv("CATALOG_API_URL", "http://catalog-service:8001").rstrip("/")
HTTP_TIMEOUT = float(os.getenv("SERVICE_HTTP_TIMEOUT_MS", "3000")) / 1000.0


@app.errorhandler(DatabaseUnavailableError)
def handle_db_down(exc: DatabaseUnavailableError):
    return jsonify({"error": "DATABASE_UNAVAILABLE", "message": str(exc)}), 503


@app.get("/health")
def health():
    info = store.health()
    return jsonify(info), (200 if info["status"] == "ok" else 503)


@app.post("/auth/register")
def register_customer():
    body = request.get_json(silent=True) or {}
    try:
        user = store.register_customer(
            nombre=body.get("nombre", ""),
            email=body.get("email", ""),
            password=body.get("password", ""),
        )
        return jsonify(user), 201
    except DuplicateAccountError as exc:
        return jsonify({"error": "EMAIL_EXISTS", "message": str(exc)}), 409
    except DomainError as exc:
        return jsonify({"error": "VALIDATION_ERROR", "message": str(exc)}), 400


@app.post("/auth/login")
def login_customer():
    body = request.get_json(silent=True) or {}
    try:
        user = store.login_customer(
            identifier=body.get("identifier") or body.get("email") or "",
            password=body.get("password", ""),
        )
        return jsonify(user), 200
    except AuthError as exc:
        return jsonify({"error": "AUTH_FAILED", "message": str(exc)}), 401
    except DomainError as exc:
        return jsonify({"error": "VALIDATION_ERROR", "message": str(exc)}), 400


@app.get("/inventory")
def list_inventory():
    return jsonify({"items": store.list_inventory()}), 200


@app.get("/inventory/<sku>")
def get_inventory(sku: str):
    item = store.get_inventory(sku)
    if not item:
        return jsonify({"error": "SKU_NOT_FOUND", "message": f"SKU {sku} no existe"}), 404
    return jsonify(item), 200


@app.patch("/inventory/<sku>")
def update_inventory(sku: str):
    body = request.get_json(silent=True) or {}
    if "stockDisponible" not in body:
        return jsonify({"error": "INVALID_PAYLOAD", "message": "stockDisponible es obligatorio"}), 400
    try:
        stock = int(body["stockDisponible"])
        updated = store.set_stock(sku, stock)
    except (TypeError, ValueError):
        return jsonify({"error": "INVALID_PAYLOAD", "message": "stockDisponible debe ser entero"}), 400
    except DomainError as exc:
        return jsonify({"error": "DOMAIN_ERROR", "message": str(exc)}), 422
    if not updated:
        return jsonify({"error": "SKU_NOT_FOUND", "message": f"SKU {sku} no existe"}), 404
    return jsonify(updated), 200


@app.post("/confirm")
@app.post("/orders/confirm")
def confirm_order():
    body = request.get_json(silent=True) or {}
    cliente_id = body.get("clienteId")
    if not cliente_id:
        return jsonify({"error": "INVALID_PAYLOAD", "message": "clienteId es obligatorio"}), 400

    items = body.get("items")
    use_cart = items is None
    idempotency_key = body.get("idempotencyKey") or request.headers.get("Idempotency-Key")

    # 1. Si no se pasan ítems explícitos, leer carrito vía API HTTP de cart-service (NUNCA directo a Redis)
    if use_cart:
        try:
            r = httpx.get(f"{CART_API_URL}/carts/{cliente_id}", timeout=HTTP_TIMEOUT)
            if r.status_code >= 500:
                return jsonify({
                    "error": "CART_SERVICE_UNAVAILABLE",
                    "message": "El servicio de carrito no está disponible temporalmente.",
                }), 503
            r.raise_for_status()
            cart_data = r.json()
            items = [{"sku": i["sku"], "cantidad": int(i["cantidad"])} for i in cart_data.get("items", [])]
        except httpx.HTTPError as exc:
            return jsonify({
                "error": "CART_SERVICE_UNAVAILABLE",
                "message": f"No se pudo consultar el carrito vía API: {exc}",
            }), 503

    if not items:
        return jsonify({"error": "EMPTY_CART", "message": "El carrito está vacío."}), 400

    # 2. Ejecutar transacción ACID en PostgreSQL (crea orden + descuenta stock o ROLLBACK completo)
    try:
        order = store.confirm_order(cliente_id=cliente_id, items=items, idempotency_key=idempotency_key)
    except InsufficientStockError as exc:
        return jsonify({"error": "INSUFFICIENT_STOCK", "message": str(exc)}), 409
    except DomainError as exc:
        return jsonify({"error": "DOMAIN_ERROR", "message": str(exc)}), 400

    # 3. Vaciar carrito vía API HTTP tras COMMIT (si cart-service fallara aquí, se reporta advertencia sin romper la orden confirmada)
    cart_cleared = False
    if use_cart:
        try:
            dr = httpx.delete(f"{CART_API_URL}/carts/{cliente_id}", timeout=HTTP_TIMEOUT)
            cart_cleared = dr.status_code < 300
        except httpx.HTTPError:
            cart_cleared = False

    order["cartCleared"] = cart_cleared
    return jsonify(order), 201


@app.get("/customer/<cliente_id>")
@app.get("/orders/customer/<cliente_id>")
def customer_history(cliente_id: str):
    orders = store.customer_orders(cliente_id)
    return jsonify({"clienteId": cliente_id, "count": len(orders), "orders": orders}), 200


@app.get("/recommendations/<sku>")
@app.get("/orders/recommendations/<sku>")
def recommendations(sku: str):
    recs = store.recommendations(sku)
    return jsonify({"sku": sku, "recommendations": recs}), 200


@app.get("/openapi.json")
def openapi_spec():
    return jsonify({
        "openapi": "3.0.3",
        "info": {"title": "Orders & Inventory Service API", "version": "1.0.0"},
        "paths": {
            "/health": {"get": {"summary": "Estado de orders-inventory-service y PostgreSQL"}},
            "/inventory": {"get": {"summary": "Listar existencias de inventario"}},
            "/inventory/{sku}": {
                "get": {"summary": "Consultar stock de un SKU"},
                "patch": {"summary": "Ajustar existencias de un SKU"},
            },
            "/orders/confirm": {"post": {"summary": "Confirmar compra (ACID FOR UPDATE) y vaciar carrito vía API"}},
            "/orders/customer/{clienteId}": {"get": {"summary": "Consultar historial de compras de un cliente"}},
            "/orders/recommendations/{sku}": {"get": {"summary": "Recomendaciones 'quienes compraron esto también compraron'"}},
        },
    })


@app.get("/docs")
def swagger_ui():
    html = """<!doctype html><html><head><title>Orders Service - Swagger</title>
    <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css"></head>
    <body><div id="swagger-ui"></div>
    <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
    <script>SwaggerUIBundle({url:'./openapi.json',dom_id:'#swagger-ui'});</script></body></html>"""
    return Response(html, mimetype="text/html")


if __name__ == "__main__":
    port = int(os.getenv("ORDERS_SERVICE_PORT", "8003"))
    app.run(host="0.0.0.0", port=port, threaded=True)
