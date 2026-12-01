#!/usr/bin/env python3
"""Suite E2E local sin puertos TCP ni Docker: ejecuta los 3 microservicios Flask reales vía WSGI.

Verifica:
  1. Health checks (/health) y OpenAPI (/openapi.json) de los 3 servicios.
  2. Catálogo: listado, filtros categoría/precio, atributos polimórficos, rechazo $jsonSchema (422),
     reseñas y cache-aside (MISS -> HIT -> invalidación en PUT -> MISS).
  3. Carrito: sesiones con TTL, CRUD de carrito con TTL.
  4. Órdenes e Inventario: checkout leyendo y vaciando carrito vía HTTP (bridged a cart-service WSGI),
     descuento de inventario, historial y recomendaciones.
  5. Prueba de rendimiento: 100 peticiones con vs sin caché + generación de gráfica SVG.
  6. Prueba de fallos: Redis caché caído (BYPASS + degraded -> recovery) y Redis carrito caído (503 -> recovery).
  7. Prueba de concurrencia: 2 hilos simultáneos con threading.Barrier(2) sobre stock=1 -> 1 éxito (201) + 1 rechazo (409), stock=0.
"""

from __future__ import annotations

import importlib.util
import os
import statistics
import sys
import threading
import time
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent


def load_service(service_dir: Path, module_prefix: str):
    """Carga storage.py y app.py de un microservicio de forma aislada."""
    os.environ["STORAGE_MODE"] = "memory"
    sys.path.insert(0, str(service_dir))
    try:
        # Limpiar módulo `storage` previo para que cada servicio cargue el suyo
        sys.modules.pop("storage", None)
        spec_st = importlib.util.spec_from_file_location("storage", service_dir / "storage.py")
        mod_st = importlib.util.module_from_spec(spec_st)
        sys.modules["storage"] = mod_st
        spec_st.loader.exec_module(mod_st)

        spec_app = importlib.util.spec_from_file_location(f"{module_prefix}_app", service_dir / "app.py")
        mod_app = importlib.util.module_from_spec(spec_app)
        spec_app.loader.exec_module(mod_app)
        return mod_app
    finally:
        if str(service_dir) in sys.path:
            sys.path.remove(str(service_dir))


def main():
    os.environ["MEMORY_DB_SIM_DELAY_MS"] = "5"
    cat_mod = load_service(ROOT / "services/catalog-service", "catalog")
    cart_mod = load_service(ROOT / "services/cart-service", "cart")
    ord_mod = load_service(ROOT / "services/orders-inventory-service", "orders")

    # Conectar llamadas httpx de orders-inventory-service al WSGI real de cart-service
    cart_wsgi = cart_mod.app.test_client()

    class _RespBridge:
        def __init__(self, flask_resp):
            self.status_code = flask_resp.status_code
            self._json = flask_resp.get_json()

        def json(self):
            return self._json

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPError(f"HTTP {self.status_code}")

    def _bridge_get(url, timeout=3.0):
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        return _RespBridge(cart_wsgi.get(path))

    def _bridge_delete(url, timeout=3.0):
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        return _RespBridge(cart_wsgi.delete(path))

    ord_mod.httpx.get = _bridge_get
    ord_mod.httpx.delete = _bridge_delete

    cat = cat_mod.app.test_client()
    cart = cart_mod.app.test_client()
    orders = ord_mod.app.test_client()

    # 1. Health checks & OpenAPI
    for name, cli in [("catalog", cat), ("cart", cart), ("orders", orders)]:
        rh = cli.get("/health")
        assert rh.status_code == 200 and rh.get_json()["status"] == "ok", f"{name} health failed"
        assert cli.get("/openapi.json").status_code == 200
    print("[PASS] 1. Health checks y OpenAPI (3/3 servicios OK)")

    # 2. Catálogo: filtros, atributos variables, $jsonSchema 422, reseñas, cache-aside + invalidación
    r = cat.get("/products?categoria=linea_blanca&precioMin=10000&precioMax=25000")
    assert r.status_code == 200 and r.get_json()["count"] == 1
    assert r.get_json()["items"][0]["sku"] == "REF-LG-001"
    assert "capacidadPiesCubicos" in r.get_json()["items"][0]["atributos"]

    r_cam1 = cat.get("/products/prod-cam-zara-001")
    assert r_cam1.status_code == 200 and r_cam1.headers["X-Cache"] == "MISS"
    assert "talla" in r_cam1.get_json()["atributos"]
    assert "capacidadPiesCubicos" not in r_cam1.get_json()["atributos"]

    r_cam2 = cat.get("/products/prod-cam-zara-001")
    assert r_cam2.status_code == 200 and r_cam2.headers["X-Cache"] == "HIT"

    r_upd = cat.put("/products/prod-cam-zara-001", json={"precio": 925.0})
    assert r_upd.status_code == 200 and r_upd.get_json()["precio"] == 925.0
    r_cam3 = cat.get("/products/prod-cam-zara-001")
    assert r_cam3.headers["X-Cache"] == "MISS" and r_cam3.get_json()["precio"] == 925.0

    r_bad = cat.post("/products", json={
        "productoId": "prod-bad-001", "sku": "BAD-001", "nombre": "Malo",
        "categoria": "ropa", "marca": "X", "precio": -5, "atributos": {"talla": "M"},
    })
    assert r_bad.status_code == 422

    r_rev = cat.post("/products/prod-cam-zara-001/reviews", json={
        "clienteId": "22222222-2222-4222-8222-222222222222",
        "autorNombre": "Carlos Ramírez",
        "calificacion": 5,
        "titulo": "Muy buena calidad",
        "comentario": "La tela es cómoda y fresca.",
        "compraVerificada": True,
    })
    assert r_rev.status_code == 201
    assert cat.get("/products/prod-cam-zara-001/reviews").get_json()["count"] >= 1
    print("[PASS] 2. Catálogo (filtros, polimorfismo, $jsonSchema 422, reseñas, cache MISS->HIT->invalidación)")

    # 3. Carrito y Sesiones con TTL
    cid = "11111111-1111-4111-8111-111111111111"
    r_s = cart.post("/sessions", json={"userId": cid, "email": "ana@ejemplo.com", "nombre": "Ana"})
    assert r_s.status_code == 201 and r_s.get_json()["ttlSeconds"] > 0
    sid = r_s.get_json()["sessionId"]
    assert cart.get(f"/sessions/{sid}").status_code == 200

    r_a1 = cart.post(f"/carts/{cid}/items", json={
        "sku": "CAM-ZARA-001", "productoId": "prod-cam-zara-001", "nombre": "Camisa", "precio": 925.0, "cantidad": 2
    })
    assert r_a1.status_code == 201 and r_a1.get_json()["itemCount"] == 2 and r_a1.get_json()["ttlSeconds"] > 0
    cart.post(f"/carts/{cid}/items", json={
        "sku": "TEN-NIKE-001", "productoId": "prod-ten-nike-001", "nombre": "Tenis", "precio": 2799.0, "cantidad": 1
    })
    r_p = cart.patch(f"/carts/{cid}/items/CAM-ZARA-001", json={"cantidad": 1})
    assert r_p.status_code == 200 and r_p.get_json()["itemCount"] == 2
    print("[PASS] 3. Carrito y Sesiones (TTL activo, agregar, modificar)")

    # 4. Checkout integrado + descuento stock + vaciado carrito + historial + recomendaciones
    inv_before = orders.get("/inventory/CAM-ZARA-001").get_json()["stockDisponible"]
    r_co = orders.post("/orders/confirm", json={"clienteId": cid})
    assert r_co.status_code == 201 and r_co.get_json()["cartCleared"] is True
    assert orders.get("/inventory/CAM-ZARA-001").get_json()["stockDisponible"] == inv_before - 1
    assert cart.get(f"/carts/{cid}").get_json()["itemCount"] == 0
    assert orders.get(f"/orders/customer/{cid}").get_json()["count"] == 1
    recs = orders.get("/orders/recommendations/CAM-ZARA-001").get_json()["recommendations"]
    assert len(recs) == 1 and recs[0]["sku"] == "TEN-NIKE-001"
    print("[PASS] 4. Órdenes e Inventario (checkout vía cart-service, stock descontado, carrito vacío, historial y recomendaciones)")

    # 5. Prueba de rendimiento (100 peticiones con vs sin caché + gráfica SVG)
    sys.path.insert(0, str(ROOT / "tests"))
    from perf_cache_test import write_svg_chart

    def bench(no_cache: bool, n: int = 100):
        path = "/products/prod-ref-lg-001?noCache=true" if no_cache else "/products/prod-ref-lg-001"
        if not no_cache:
            cat.get(path)
        ts = []
        hdrs = {}
        for _ in range(n):
            t0 = time.perf_counter()
            rr = cat.get(path)
            ts.append((time.perf_counter() - t0) * 1000.0)
            assert rr.status_code == 200
            h = rr.headers.get("X-Cache", "-")
            hdrs[h] = hdrs.get(h, 0) + 1
        ts.sort()
        return {
            "n": n,
            "avg_ms": round(statistics.mean(ts), 2),
            "p50_ms": round(statistics.median(ts), 2),
            "p95_ms": round(ts[int(round(0.95 * (n - 1)))], 2),
            "min_ms": round(min(ts), 2),
            "max_ms": round(max(ts), 2),
            "headers": hdrs,
        }

    b_no = bench(no_cache=True)
    b_yes = bench(no_cache=False)
    chart_out = ROOT / "tests/results/rendimiento_cache.svg"
    write_svg_chart(b_no, b_yes, chart_out)
    assert chart_out.exists()
    speedup = round(b_no["avg_ms"] / max(b_yes["avg_ms"], 0.01), 2)
    print(f"[PASS] 5. Rendimiento (100 reqs): Sin caché={b_no['avg_ms']}ms vs Con caché={b_yes['avg_ms']}ms ({speedup}x más rápido) -> {chart_out.name}")

    # 6. Prueba de fallos y recuperación
    cat.post("/_admin/simulate-redis-down", json={"down": True})
    r_deg = cat.get("/products/prod-ref-lg-001")
    assert r_deg.status_code == 200 and r_deg.headers["X-Cache"] == "BYPASS"
    assert cat.get("/health").get_json()["status"] == "degraded"
    cat.post("/_admin/simulate-redis-down", json={"down": False})
    assert cat.get("/health").get_json()["status"] == "ok"

    cart.post("/_admin/simulate-redis-down", json={"down": True})
    assert cart.get(f"/carts/{cid}").status_code == 503
    assert orders.post("/orders/confirm", json={"clienteId": cid}).status_code == 503
    cart.post("/_admin/simulate-redis-down", json={"down": False})
    assert cart.get("/health").get_json()["status"] == "ok"
    print("[PASS] 6. Fallos y recuperación (Redis caché BYPASS/degraded y Redis carrito 503 controlado)")

    # 7. Prueba de concurrencia (2 compras simultáneas sobre stock=1)
    assert orders.patch("/inventory/REF-LG-001", json={"stockDisponible": 1}).status_code == 200
    barrier = threading.Barrier(2)
    results = [None, None]
    clientes = ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"]

    def worker(idx: int, c_id: str):
        local_client = ord_mod.app.test_client()
        barrier.wait()
        resp = local_client.post("/orders/confirm", json={"clienteId": c_id, "items": [{"sku": "REF-LG-001", "cantidad": 1}]})
        results[idx] = (resp.status_code, resp.get_json())

    threads = [threading.Thread(target=worker, args=(i, c)) for i, c in enumerate(clientes)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    codes = sorted(r[0] for r in results)
    final_stock = orders.get("/inventory/REF-LG-001").get_json()["stockDisponible"]
    assert codes == [201, 409], f"Esperado [201, 409], obtenido {codes}"
    assert final_stock == 0, f"Stock final esperado 0, obtenido {final_stock}"
    print(f"[PASS] 7. Concurrencia (2 hilos simultáneos sobre stock=1): códigos={codes}, stock final={final_stock}")

    print("\n=== TODAS LAS PRUEBAS E2E LOCALES APROBARON (7/7) ===")


if __name__ == "__main__":
    main()
