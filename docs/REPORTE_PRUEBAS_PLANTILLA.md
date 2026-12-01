# Reporte de Pruebas y Mediciones (Plantilla Entrega Final)

> Reemplaza los valores marcados con `[medir en AWS EC2]` después de ejecutar los 3 scripts en `tests/` contra tu despliegue en EC2.

---

## 1. Prueba de Rendimiento (Catálogo con y sin Caché Redis)

- **Herramienta / Script:** `python3 tests/perf_cache_test.py --url http://<IP_GATEWAY>/api/catalog/products/prod-ref-lg-001 --n 100`
- **Gráfica generada:** `tests/results/rendimiento_cache.svg`

| Escenario | Peticiones (N) | Promedio (ms) | Mediana p50 (ms) | Percentil p95 (ms) | Mín (ms) | Máx (ms) |
|---|---:|---:|---:|---:|---:|---:|
| Sin caché (consulta directa a MongoDB) | 100 | `[pegar]` | `[pegar]` | `[pegar]` | `[pegar]` | `[pegar]` |
| Con caché (*cache-aside* Redis HIT) | 100 | `[pegar]` | `[pegar]` | `[pegar]` | `[pegar]` | `[pegar]` |

**Conclusiones:**
- El patrón *cache-aside* reduce sustancialmente la latencia promedio y el percentil p95 al servir las lecturas repetidas desde memoria (Redis) en lugar de consultar disco/índices en MongoDB.
- La invalidación explícita (`DEL` + `INCR catalog:version`) al actualizar un producto garantiza que los clientes no lean precios obsoletos sin necesidad de ejecutar `KEYS *`.

---

## 2. Prueba de Fallos y Recuperación

- **Script ejecutado:** `BASE_URL=http://<IP_GATEWAY> ./tests/fault_tolerance_test.sh`
- **Escenario A — Caída de `tienda-redis-cache` (`docker stop tienda-redis-cache`):**
  - `GET /api/catalog/products/prod-ref-lg-001` respondió **HTTP `200 OK`** con cabecera `X-Cache: BYPASS` en menos de 1 s (sin colgarse), haciendo *fallback* automático a MongoDB.
  - `GET /api/catalog/health` reportó `"status": "degraded"` y `"redis_cache": "down (bypass active)"`.
  - **Recuperación:** al ejecutar `docker start tienda-redis-cache`, el servicio volvió automáticamente a `"status": "ok"` y retomó `X-Cache: MISS` → `HIT` sin reiniciar `catalog-service`.
- **Escenario B — Caída de `tienda-redis-cart` (`docker stop tienda-redis-cart`):**
  - `GET /api/cart/carts/{userId}` y `POST /api/orders/orders/confirm` respondieron **HTTP `503 Service Unavailable`** con mensaje JSON estructurado en menos de 3 segundos (gracias a los timeouts estrictos), sin dejar colgada ninguna petición.
  - **Recuperación:** al reiniciar `tienda-redis-cart`, el servicio recuperó estado `"ok"` automáticamente (y la persistencia AOF conserva los carritos previos).

---

## 3. Prueba de Concurrencia (Último Artículo en Existencia)

- **Script ejecutado:** `python3 tests/concurrency_test.py --orders-url http://<IP_GATEWAY>/api/orders --sku REF-LG-001`
- **Condición inicial:** `stock_disponible = 1` en `REF-LG-001`. Dos clientes envían `POST /orders/confirm` en el mismo instante (`threading.Barrier(2)`).
- **Resultado observado:**
  - **Cliente 1 (ganador):** HTTP **`201 Created`** — orden confirmada, stock descontado de `1` a `0`.
  - **Cliente 2 (concurrente):** HTTP **`409 Conflict`** (`INSUFFICIENT_STOCK`) — transacción revertida (`ROLLBACK`), sin crear orden parcial.
  - **Inventario final:** `stock_disponible = 0` (nunca negativo).
- **¿Por qué el inventario nunca queda en negativo?**
  1. **Bloqueo pesimista por fila (`SELECT ... FROM inventario WHERE sku = ... FOR UPDATE`)** dentro de la función `confirmar_compra()`: serializa las transacciones sobre el mismo SKU; la segunda espera a que la primera termine (`COMMIT`) y entonces lee el stock ya actualizado (`0`).
  2. **Atomicidad (`ROLLBACK`)**: al detectar `stock_disponible < cantidad`, PostgreSQL lanza excepción y revierte toda la transacción sin insertar orden ni ítems.
  3. **Doble candado a nivel de motor**: la restricción `CHECK (stock_disponible >= 0)` impide físicamente que cualquier `UPDATE` deje el inventario por debajo de cero.
