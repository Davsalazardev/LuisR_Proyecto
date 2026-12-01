"""Servicio de Carrito y Sesiones (Redis con TTL) — Puerto 8002."""

from __future__ import annotations

import os
from flask import Flask, Response, jsonify, request
from storage import RedisUnavailableError, create_store

app = Flask(__name__)
store = create_store()


@app.errorhandler(RedisUnavailableError)
def handle_redis_down(exc: RedisUnavailableError):
    return jsonify({"error": "CART_REDIS_UNAVAILABLE", "message": str(exc)}), 503


@app.get("/health")
def health():
    info = store.health()
    return jsonify(info), (200 if info["status"] == "ok" else 503)


# --- Sesiones ---
@app.post("/sessions")
def create_session():
    body = request.get_json(silent=True) or {}
    user_id = body.get("userId")
    email = body.get("email")
    nombre = body.get("nombre", "Cliente")
    if not user_id or not email:
        return jsonify({"error": "INVALID_PAYLOAD", "message": "userId y email son obligatorios"}), 400
    sess = store.create_session(user_id=user_id, email=email, nombre=nombre, role=body.get("role", "customer"))
    return jsonify(sess), 201


@app.get("/sessions/<session_id>")
def get_session(session_id: str):
    sess = store.get_session(session_id)
    if not sess:
        return jsonify({"error": "SESSION_EXPIRED", "message": "Sesión no encontrada o expirada"}), 404
    return jsonify(sess), 200


@app.delete("/sessions/<session_id>")
def delete_session(session_id: str):
    store.delete_session(session_id)
    return jsonify({"deleted": True, "sessionId": session_id}), 200


# --- Carrito ---
@app.get("/carts/<user_id>")
def get_cart(user_id: str):
    return jsonify(store.get_cart(user_id)), 200


@app.post("/carts/<user_id>/items")
def add_item(user_id: str):
    body = request.get_json(silent=True) or {}
    sku = body.get("sku")
    producto_id = body.get("productoId", sku)
    nombre = body.get("nombre")
    precio = body.get("precio")
    cantidad = body.get("cantidad", 1)
    if not sku or not nombre or precio is None:
        return jsonify({"error": "INVALID_PAYLOAD", "message": "sku, nombre y precio son obligatorios"}), 400
    try:
        cantidad = int(cantidad)
        precio = float(precio)
    except (TypeError, ValueError):
        return jsonify({"error": "INVALID_PAYLOAD", "message": "precio y cantidad deben ser numéricos"}), 400
    if cantidad <= 0 or precio <= 0:
        return jsonify({"error": "INVALID_PAYLOAD", "message": "cantidad y precio deben ser > 0"}), 400
    cart = store.upsert_item(user_id, sku, producto_id, nombre, precio, cantidad)
    return jsonify(cart), 201


@app.patch("/carts/<user_id>/items/<sku>")
def update_item(user_id: str, sku: str):
    body = request.get_json(silent=True) or {}
    if "cantidad" not in body:
        return jsonify({"error": "INVALID_PAYLOAD", "message": "cantidad es obligatoria"}), 400
    try:
        cantidad = int(body["cantidad"])
    except (TypeError, ValueError):
        return jsonify({"error": "INVALID_PAYLOAD", "message": "cantidad debe ser entera"}), 400
    cart = store.update_item_qty(user_id, sku, cantidad)
    if cart is None:
        return jsonify({"error": "ITEM_NOT_FOUND", "message": f"SKU {sku} no está en el carrito"}), 404
    return jsonify(cart), 200


@app.delete("/carts/<user_id>/items/<sku>")
def remove_item(user_id: str, sku: str):
    cart = store.remove_item(user_id, sku)
    return jsonify(cart), 200


@app.delete("/carts/<user_id>")
def clear_cart(user_id: str):
    store.clear_cart(user_id)
    return jsonify({"cleared": True, "userId": user_id}), 200


@app.post("/_admin/simulate-redis-down")
def simulate_redis_down():
    if os.getenv("STORAGE_MODE", "db").lower() != "memory":
        return jsonify({"error": "FORBIDDEN"}), 403
    body = request.get_json(silent=True) or {}
    store.redis_down = bool(body.get("down", True))
    return jsonify({"redis_down": store.redis_down}), 200


@app.get("/openapi.json")
def openapi_spec():
    return jsonify({
        "openapi": "3.0.3",
        "info": {"title": "Cart & Sessions Service API", "version": "1.0.0"},
        "paths": {
            "/health": {"get": {"summary": "Estado de cart-service y Redis"}},
            "/sessions": {"post": {"summary": "Crear sesión con TTL (24h)"}},
            "/sessions/{sessionId}": {
                "get": {"summary": "Validar y renovar sesión"},
                "delete": {"summary": "Cerrar sesión"},
            },
            "/carts/{userId}": {
                "get": {"summary": "Consultar carrito de compras y TTL"},
                "delete": {"summary": "Vaciar carrito (usado al confirmar compra)"},
            },
            "/carts/{userId}/items": {"post": {"summary": "Agregar artículo al carrito"}},
            "/carts/{userId}/items/{sku}": {
                "patch": {"summary": "Modificar cantidad de un artículo"},
                "delete": {"summary": "Eliminar artículo del carrito"},
            },
        },
    })


@app.get("/docs")
def swagger_ui():
    html = """<!doctype html><html><head><title>Cart Service - Swagger</title>
    <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css"></head>
    <body><div id="swagger-ui"></div>
    <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
    <script>SwaggerUIBundle({url:'./openapi.json',dom_id:'#swagger-ui'});</script></body></html>"""
    return Response(html, mimetype="text/html")


if __name__ == "__main__":
    port = int(os.getenv("CART_SERVICE_PORT", "8002"))
    app.run(host="0.0.0.0", port=port, threaded=True)
