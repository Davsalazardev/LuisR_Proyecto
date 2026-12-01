# Tienda Departamental AWS — Respaldo Local Completo (Entregas 1, 2 y Final)

> **Carpeta de respaldo local** (separada del repositorio GitHub `tienda-departamental-aws` para no subir nada sin tu autorización). Contiene los **3 microservicios completos**, el **API Gateway Nginx**, una **interfaz web mínima**, la **colección Postman**, los **3 scripts de pruebas y mediciones** y los **scripts de despliegue en AWS EC2**.

---

## Levantar TODO en local (con Docker)

```bash
docker compose up -d --build
```
- **Interfaz web demo:** http://localhost:8080
- **Health checks:** `/health`, `/api/catalog/health`, `/api/cart/health`, `/api/orders/health`
- **Swagger UI:** `/api/catalog/docs`, `/api/cart/docs`, `/api/orders/docs`
- **Postman:** importar `tests/postman_collection.json`

## Ejecutar las 3 Pruebas Requeridas (contra Docker o contra AWS EC2)

```bash
# 1. Prueba de rendimiento (100 peticiones con/sin caché + gráfica SVG)
python3 tests/perf_cache_test.py --url http://localhost:8080/api/catalog/products/prod-ref-lg-001 --n 100

# 2. Prueba de fallos (apaga contenedores Redis, verifica error controlado y recuperación)
BASE_URL=http://localhost:8080 ./tests/fault_tolerance_test.sh

# 3. Prueba de concurrencia (2 compras simultáneas del último artículo -> 201 + 409, stock = 0)
python3 tests/concurrency_test.py --orders-url http://localhost:8080/api/orders --sku REF-LG-001
```

## Probar todo SIN Docker (verificación automatizada local)

```bash
python3 tests/verify_e2e_local.py
```

## Desplegar todo en AWS EC2 (si tu equipo no termina a tiempo)

1. En **AWS CloudShell**, subir y ejecutar `infrastructure/aws/cloudshell-all-in-one.sh` (crea VPC, Security Groups, 4 EC2 `t3.micro`, las 3 BDs y Nginx).
2. Desplegar los 3 servicios y la interfaz web vía Bastión SSH:
   ```bash
   ./infrastructure/aws/deploy-services-ec2.sh <IP_PUBLICA_BASTION> ~/tienda-departamental-key.pem ~/tienda-creds.txt
   ```
3. Correr las 3 pruebas apuntando a `http://<IP_PUBLICA_BASTION>` y llenar `docs/REPORTE_PRUEBAS_PLANTILLA.md`.
4. **Al terminar**, detener las 4 instancias EC2 (`aws ec2 stop-instances ...`).
