# Tienda Departamental en AWS

Tienda con tres microservicios Flask, Nginx como gateway y una interfaz web de demostración.

| Servicio | Puerto interno | Almacenamiento |
|---|---|---|
| Catálogo | 8001 | MongoDB y Redis para caché |
| Carrito y sesiones | 8002 | Redis con expiración |
| Órdenes e inventario | 8003 | PostgreSQL |

[Arquitectura](docs/arquitectura.svg) · [Modelo relacional](docs/modelo-relacional.svg) · [Decisiones de diseño](docs/decisiones-diseno.md) · [Reparto del equipo](docs/reparto-equipo.md) · [Resultados de referencia](docs/resultados-referencia.md)

La integración final incorpora la implementación Flask de la versión de referencia. Las implementaciones anteriores del equipo y sus aportaciones se pueden consultar en el historial Git y en las ramas de cada módulo.

## Levantar TODO en local (con Docker)

```bash
docker compose up -d --build
```
- **Interfaz web demo:** http://localhost:8080
- **Health checks:** `/health`, `/api/catalog/health`, `/api/cart/health`, `/api/orders/health`
- **Swagger UI:** `/api/catalog/docs`, `/api/cart/docs`, `/api/orders/docs`
- **Postman:** importar `tests/postman_collection.json`

## Ejecutar las tres pruebas en el entorno local de demostración

Las pruebas de fallos y concurrencia detienen contenedores y modifican datos de demostración. Ejecutarlas contra el stack local con datos de prueba. Para medir AWS, ejecutar la prueba de rendimiento contra el gateway y realizar la prueba de fallos desde las instancias correspondientes.

```bash
python3 -m pip install httpx

# 1. Prueba de rendimiento (100 peticiones con/sin caché + gráfica SVG)
python3 tests/perf_cache_test.py --url http://localhost:8080/api/catalog/products/prod-ref-lg-001 --n 100

# 2. Prueba de fallos (apaga contenedores Redis, verifica error controlado y recuperación)
BASE_URL=http://localhost:8080 ./tests/fault_tolerance_test.sh

# 3. Prueba de concurrencia (2 compras simultáneas del último artículo -> 201 + 409, stock = 0)
python3 tests/concurrency_test.py --orders-url http://localhost:8080/api/orders --sku REF-LG-001
```

## Probar todo SIN Docker (verificación automatizada local)

```bash
python3 -m pip install -r services/catalog-service/requirements.txt -r services/orders-inventory-service/requirements.txt
python3 tests/verify_e2e_local.py
```

## Desplegar todo en AWS EC2

1. En **AWS CloudShell**, subir y ejecutar `infrastructure/aws/cloudshell-all-in-one.sh` (crea VPC, Security Groups, 4 EC2 `t3.micro`, las 3 BDs y Nginx).
2. Desplegar los 3 servicios y la interfaz web vía Bastión SSH:
   ```bash
   ./infrastructure/aws/deploy-services-ec2.sh <IP_PUBLICA_BASTION> ~/tienda-departamental-key.pem ~/tienda-creds.txt
   ```
3. Validar los tres servicios por el gateway y registrar los resultados del entorno desplegado en [el reporte](docs/REPORTE_PRUEBAS_PLANTILLA.md).
4. **Al terminar**, detener las 4 instancias EC2 (`aws ec2 stop-instances ...`).
