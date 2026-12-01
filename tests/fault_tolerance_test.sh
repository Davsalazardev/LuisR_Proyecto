#!/usr/bin/env bash
# ==============================================================================
# Prueba 2 — Tolerancia a Fallos y Recuperación
# Apaga contenedores Redis (caché y carrito), comprueba respuesta controlada
# sin colgarse y demuestra recuperación automática al encenderlos.
# ==============================================================================
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8080}"

echo "=== Paso 1: Estado normal antes del fallo ==="
curl -sS "${BASE_URL}/api/catalog/health"; echo ""
curl -sS "${BASE_URL}/api/cart/health"; echo ""

echo ""
echo "=== Paso 2: Apagar Redis de caché (tienda-redis-cache) ==="
docker stop tienda-redis-cache >/dev/null
echo "Probando catálogo con Redis caché apagado (esperado: HTTP 200 con X-Cache: BYPASS):"
curl -sS -D - -o /tmp/cat_out.json --max-time 4 "${BASE_URL}/api/catalog/products/prod-ref-lg-001" | grep -iE "HTTP/|X-Cache"
echo "Health catálogo (esperado: degraded):"
curl -sS "${BASE_URL}/api/catalog/health"; echo ""

echo ""
echo "=== Paso 3: Recuperar Redis de caché ==="
docker start tienda-redis-cache >/dev/null
sleep 2
curl -sS "${BASE_URL}/api/catalog/health"; echo ""
curl -sS -D - -o /dev/null "${BASE_URL}/api/catalog/products/prod-ref-lg-001" | grep -iE "HTTP/|X-Cache"
curl -sS -D - -o /dev/null "${BASE_URL}/api/catalog/products/prod-ref-lg-001" | grep -iE "HTTP/|X-Cache"

echo ""
echo "=== Paso 4: Apagar Redis de carrito (tienda-redis-cart) ==="
docker stop tienda-redis-cart >/dev/null
echo "Probando carrito con Redis apagado (esperado: HTTP 503 controlado en < 3s):"
curl -sS -w "\nHTTP_CODE=%{http_code} TIME=%{time_total}s\n" --max-time 4 "${BASE_URL}/api/cart/carts/11111111-1111-4111-8111-111111111111"

echo ""
echo "=== Paso 5: Recuperar Redis de carrito ==="
docker start tienda-redis-cart >/dev/null
sleep 2
curl -sS "${BASE_URL}/api/cart/health"; echo ""
echo "[OK] Prueba de fallos y recuperación completada."
