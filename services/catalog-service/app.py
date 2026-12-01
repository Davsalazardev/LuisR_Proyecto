"""Servicio de Catálogo (MongoDB + Redis cache-aside) — Puerto 8001."""

from __future__ import annotations

import os
from flask import Flask, Response, jsonify, request
from storage import DuplicateError, ValidationError, create_store

app = Flask(__name__)
store = create_store()


def _parse_float(val):
    if val is None or val == "":
        return None
    try:
        return float(val)
    except ValueError:
        raise ValidationError(f"Parámetro numérico inválido: {val}")


@app.get("/health")
def health():
    info = store.health()
    code = 200 if info["status"] in {"ok", "degraded"} else 503
    return jsonify(info), code


@app.get("/products")
def list_products():
    try:
        categoria = request.args.get("categoria") or None
        precio_min = _parse_float(request.args.get("precioMin"))
        precio_max = _parse_float(request.args.get("precioMax"))
        q = request.args.get("q") or None
        no_cache = request.args.get("noCache", "").lower() in {"1", "true", "yes"}
        items, cache_state = store.list_products(
            categoria=categoria,
            precio_min=precio_min,
            precio_max=precio_max,
            q=q,
            no_cache=no_cache,
        )
        resp = jsonify({"count": len(items), "cache": cache_state, "items": items})
        resp.headers["X-Cache"] = cache_state
        return resp, 200
    except ValidationError as exc:
        return jsonify({"error": "VALIDATION_ERROR", "message": str(exc)}), 422
    except Exception as exc:
        return jsonify({"error": "CATALOG_UNAVAILABLE", "message": str(exc)}), 503


@app.get("/products/<producto_id>")
def get_product(producto_id: str):
    try:
        no_cache = request.args.get("noCache", "").lower() in {"1", "true", "yes"}
        item, cache_state = store.get_product(producto_id, no_cache=no_cache)
        if not item:
            return jsonify({"error": "NOT_FOUND", "message": f"Producto {producto_id} no encontrado"}), 404
        resp = jsonify(item)
        resp.headers["X-Cache"] = cache_state
        return resp, 200
    except Exception as exc:
        return jsonify({"error": "CATALOG_UNAVAILABLE", "message": str(exc)}), 503


@app.post("/products")
def create_product():
    payload = request.get_json(silent=True) or {}
    try:
        created = store.create_product(payload)
        return jsonify(created), 201
    except ValidationError as exc:
        return jsonify({"error": "SCHEMA_VALIDATION_FAILED", "message": str(exc)}), 422
    except DuplicateError as exc:
        return jsonify({"error": "DUPLICATE_PRODUCT", "message": str(exc)}), 409
    except Exception as exc:
        return jsonify({"error": "CATALOG_UNAVAILABLE", "message": str(exc)}), 503


@app.put("/products/<producto_id>")
def update_product(producto_id: str):
    payload = request.get_json(silent=True) or {}
    try:
        updated = store.update_product(producto_id, payload)
        if not updated:
            return jsonify({"error": "NOT_FOUND", "message": f"Producto {producto_id} no encontrado"}), 404
        resp = jsonify(updated)
        resp.headers["X-Cache-Invalidated"] = "true"
        return resp, 200
    except ValidationError as exc:
        return jsonify({"error": "SCHEMA_VALIDATION_FAILED", "message": str(exc)}), 422
    except Exception as exc:
        return jsonify({"error": "CATALOG_UNAVAILABLE", "message": str(exc)}), 503


@app.get("/products/<producto_id>/reviews")
def list_reviews(producto_id: str):
    try:
        reviews = store.list_reviews(producto_id)
        return jsonify({"productoId": producto_id, "count": len(reviews), "items": reviews}), 200
    except Exception as exc:
        return jsonify({"error": "CATALOG_UNAVAILABLE", "message": str(exc)}), 503


@app.post("/products/<producto_id>/reviews")
def create_review(producto_id: str):
    payload = request.get_json(silent=True) or {}
    try:
        created = store.create_review(producto_id, payload)
        return jsonify(created), 201
    except KeyError as exc:
        return jsonify({"error": "NOT_FOUND", "message": str(exc)}), 404
    except ValidationError as exc:
        return jsonify({"error": "SCHEMA_VALIDATION_FAILED", "message": str(exc)}), 422
    except DuplicateError as exc:
        return jsonify({"error": "DUPLICATE_REVIEW", "message": str(exc)}), 409
    except Exception as exc:
        return jsonify({"error": "CATALOG_UNAVAILABLE", "message": str(exc)}), 503


@app.post("/_admin/simulate-redis-down")
def simulate_redis_down():
    """Endpoint de apoyo solo en STORAGE_MODE=memory para probar degradación sin Docker."""
    if os.getenv("STORAGE_MODE", "db").lower() != "memory":
        return jsonify({"error": "FORBIDDEN"}), 403
    body = request.get_json(silent=True) or {}
    store.redis_down = bool(body.get("down", True))
    return jsonify({"redis_down": store.redis_down}), 200


@app.get("/openapi.json")
def openapi_spec():
    return jsonify({
        "openapi": "3.0.3",
        "info": {"title": "Catalog Service API", "version": "1.0.0"},
        "paths": {
            "/health": {"get": {"summary": "Estado de catalog-service, MongoDB y Redis caché"}},
            "/products": {
                "get": {"summary": "Listar y filtrar productos por categoría, precio y texto"},
                "post": {"summary": "Crear producto validado con $jsonSchema"},
            },
            "/products/{productoId}": {
                "get": {"summary": "Detalle de producto (cache-aside con header X-Cache)"},
                "put": {"summary": "Actualizar producto e invalidar caché en Redis"},
            },
            "/products/{productoId}/reviews": {
                "get": {"summary": "Consultar reseñas de un producto"},
                "post": {"summary": "Registrar reseña validada con $jsonSchema"},
            },
        },
    })


@app.get("/docs")
def swagger_ui():
    html = """<!doctype html><html><head><title>Catalog Service - Swagger</title>
    <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css"></head>
    <body><div id="swagger-ui"></div>
    <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
    <script>SwaggerUIBundle({url:'./openapi.json',dom_id:'#swagger-ui'});</script></body></html>"""
    return Response(html, mimetype="text/html")


if __name__ == "__main__":
    port = int(os.getenv("CATALOG_SERVICE_PORT", "8001"))
    app.run(host="0.0.0.0", port=port, threaded=True)
