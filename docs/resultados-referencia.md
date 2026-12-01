# Resultados de la versión de referencia en AWS

Estos resultados corresponden al despliegue de la versión de referencia. Corresponde repetir las mediciones en la infraestructura que se use para la entrega.

| Prueba | Resultado registrado |
|---|---|
| Rendimiento, 100 peticiones | Sin caché, promedio 3.49 ms y p95 de 3.89 ms. Con acierto de caché, promedio 2.74 ms y p95 de 3.05 ms. La media bajó aproximadamente 21 %. |
| Caída del servicio de carrito | El gateway respondió 503 para carrito. Catálogo y órdenes siguieron respondiendo 200 en sus health checks. Carrito volvió a 200 al reiniciar el servicio. |
| Concurrencia, una unidad en inventario | Una compra devolvió 201, la otra 409 y el stock final fue 0. PostgreSQL protege el descuento con bloqueo por fila y revierte la operación si el stock es insuficiente. |
| Flujo de compra | Se registró una orden confirmada, bajó el stock en una unidad, se vació el carrito y la orden apareció en el historial. |
