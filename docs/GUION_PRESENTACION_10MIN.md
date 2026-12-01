# Guion de Presentación en Vivo (Máximo 10 Minutos)

| Tiempo | Tema | Qué mostrar en vivo |
|---|---|---|
| **0:00 – 1:30** | **Arquitectura y Seguridad en AWS** | Mostrar `docs/arquitectura.svg` + consola AWS (4 EC2 `t3.micro`, Security Groups sin `5432`, `27017` ni `6379` expuestos, Bastión SSH y regla de propiedad exclusiva de cada BD). |
| **1:30 – 3:00** | **Decisiones de Diseño y Modelos** | Explicar por qué MongoDB (atributos variables refrigerador vs. camisa, `$jsonSchema`, reseñas referenciadas), Redis separado (caché `allkeys-lru` vs. carrito/sesiones AOF con TTL) y PostgreSQL (ACID `FOR UPDATE` + `CHECK`). |
| **3:00 – 5:30** | **Demostración en Vivo (Flujo completo)** | En la interfaz web (`http://<IP_GATEWAY>`) o Postman: listar y filtrar catálogo, ver detalle de refrigerador vs. camisa, publicar reseña, agregar al carrito (mostrar TTL), confirmar compra (descuenta stock y vacía carrito), ver historial y recomendaciones. |
| **5:30 – 7:30** | **Resultados de las 3 Pruebas** | Mostrar tabla y gráfica `tests/results/rendimiento_cache.svg` (100 reqs con/sin caché), demo rápida de fallo controlado (apagar Redis caché → `BYPASS` / `degraded`) y prueba de concurrencia (`concurrency_test.py` → `201` + `409`, stock final `0`). |
| **7:30 – 9:00** | **Conclusiones y Control de Costos** | Resumen de aprendizajes, cómo se evitó sobreventa y costos en AWS (`t3.micro`, sin NAT Gateway de pago, detener instancias). |
| **9:00 – 10:00** | **Preguntas del profesor** | Todos los integrantes preparados para responder sobre cualquier módulo. |
