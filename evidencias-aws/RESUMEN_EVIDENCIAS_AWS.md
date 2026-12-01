# Evidencias Completas en Vivo — Tienda Departamental AWS

- **Región:** `us-east-1` (Norte de Virginia)
- **Cuenta AWS:** David Eduardo Salazar Mireles (`258161363618`)
- **URL Pública del API Gateway + UI:** `http://3.239.14.81`
- **Estado de GitHub:** NO se subió ningún cambio ni credencial (`main` sigue intacto en `92872f0`).

---

## 1. Infraestructura desplegada en AWS

| Recurso | Nombre | ID | Detalle |
|---|---|---|---|
| **VPC** | `vpc-tienda-departamental` | `vpc-07a7ea2e11f5a4db1` | `10.0.0.0/16` (Available) |
| **Subred pública** | `subnet-tienda-departamental-publica` | `subnet-07de4c7c12290fd7a` | `10.0.1.0/24` (`us-east-1a`) |
| **Subred privada** | `subnet-tienda-departamental-privada` | `subnet-05e3d998d9ac56a9c` | `10.0.2.0/24` (`us-east-1a`) |
| **SG Gateway/Bastion** | `sg-gateway-bastion` | `sg-0f1da4f15f36c6038` | HTTP `:80` (`0.0.0.0/0`), SSH `:22` restringido a IP de CloudShell |
| **SG Catalog** | `sg-catalog` | `sg-030a7e31b348feb41` | `:8001` desde `sg-gateway-bastion` y `sg-orders`, `:22` desde Bastion (BD `27017`/`6379` cerrados) |
| **SG Cart** | `sg-cart` | `sg-0f907c23f7995cb06` | `:8002` desde `sg-gateway-bastion` y `sg-orders`, `:22` desde Bastion (BD `6379` cerrado) |
| **SG Orders** | `sg-orders` | `sg-065dd937b67d666b2` | `:8003` desde `sg-gateway-bastion`, `:22` desde Bastion (BD `5432` cerrado) |

### 4 Instancias EC2 (`t3.micro` — Free Tier)

| Nombre | Instance ID | IP Privada | IP Pública | Contenedores / Servicios en ejecución |
|---|---|---|---|---|
| `ec2-gateway-bastion` | `i-0de9eba84c543dc8c` | `10.0.1.10` | `3.239.14.81` | Nginx API Gateway (`/`, `/health`, `/api/catalog/`, `/api/cart/`, `/api/orders/`) + UI Web |
| `ec2-catalog` | `i-010d23cf3cbe097c1` | `10.0.1.20` | `3.231.162.101` | `tienda-catalog-service` (`:8001`), `tienda-mongodb-catalog` (`127.0.0.1:27017`), `tienda-redis-cache` (`127.0.0.1:6379`) |
| `ec2-cart` | `i-0a88ec9ea96069ed4` | `10.0.1.30` | `44.222.71.167` | `tienda-cart-service` (`:8002`), `tienda-redis-cart` (`127.0.0.1:6379`, AOF + TTL 7 días) |
| `ec2-orders` | `i-01b87ce9b1f4e878e` | `10.0.1.40` | `100.48.22.87` | `tienda-orders-service` (`:8003`), `tienda-postgres-orders` (`127.0.0.1:5432`) |

> **Credenciales y llave SSH (NO versionadas en Git):**
> Guardadas únicamente dentro de AWS CloudShell (`us-east-1`):
> - `~/tienda-creds.txt` (`chmod 600`)
> - `~/tienda-departamental-key.pem` (`chmod 400`)

---

## 2. Resultados de pruebas en vivo sobre `http://3.239.14.81`

| Prueba | Resultado | Evidencia medida en AWS |
|---|---|---|
| **Health + UI + Swagger** | PASS | `/`, `/health`, `/api/{catalog,cart,orders}/health` y `/api/{catalog,cart,orders}/docs` -> HTTP `200` |
| **Catálogo + `$jsonSchema` + Caché** | PASS | Filtros polimórficos OK; precio negativo rechazado HTTP `422` (y MongoDB `code 121`); secuencia `MISS -> HIT -> PUT (X-Cache-Invalidated: true) -> MISS` |
| **Carrito + Sesiones TTL + Checkout HTTP** | PASS | Sesión TTL `86400s`, Carrito TTL `604800s`, orden `8ae65107-406e-4f7c-be66-04769cd15197` (`CONFIRMADA`), stock `CAM-ZARA-001` `25 -> 24` (restaurado a `25`), carrito vaciado (`cartCleared=True`), historial y recomendaciones OK |
| **Rendimiento Caché (100 req)** | PASS | Sin caché (MongoDB): `avg = 3.49 ms` (`p95 = 3.89 ms`) vs Con caché (Redis HIT): `avg = 2.74 ms` (`p95 = 3.05 ms`) -> **1.27x más rápido** vía red interna VPC |
| **Tolerancia a fallos (Redis Cache caído)** | PASS | Al detener `tienda-redis-cache`, Catálogo siguió respondiendo HTTP `200` con `X-Cache: BYPASS` y `/health` en `degraded`; al levantarlo volvió a `ok` |
| **Tolerancia a fallos (Cart caído)** | PASS | Al detener `tienda-cart-service`, `/api/cart/health` devolvió HTTP `503` controlado mientras Catálogo y Órdenes siguieron respondiendo HTTP `200`; al levantarlo volvió a `200` |
| **Concurrencia (stock = 1)** | PASS | 2 compras simultáneas sobre `REF-LG-001` (`stock=1`) -> exactamente `[201, 409]`, `stock_final = 0` (sin sobreventa, restaurado a `1` para demo) |
| **Seguridad desde Internet** | PASS | Puertos `5432`, `27017` y `6379` bloqueados (`OK_BLOCKED`) en las IPs públicas de las 4 EC2 |

---

## 3. Evidencias guardadas en esta carpeta

1. `01_ec2_instancias_running.png` — 4 instancias EC2 `t3.micro` en ejecución (`3/3 comprobaciones aprobadas`).
2. `02_vpc_tienda_departamental.png` — VPC `vpc-07a7ea2e11f5a4db1`.
3. `03_subredes_publica_privada.png` — Subred pública (`10.0.1.0/24`) y privada (`10.0.2.0/24`).
4. `04_security_groups_vpc.png` — Los 4 Security Groups de la VPC.
5. `05_sg_orders_reglas_entrada.png` — Reglas de entrada de `sg-orders` (BD `5432` cerrada).
6. `06_sg_gateway_reglas_entrada.png` — Reglas de entrada de `sg-gateway-bastion` (solo `80` y `22`).
7. `07_mongodb_jsonschema_indices.png` — MongoDB `$jsonSchema` (`code 121`) + índice `idx_productos_activo_categoria_precio`.
8. `08_nginx_postgres_acid_puertos_bloqueados.png` — Nginx `/health`, PostgreSQL `CHECK` + `confirmar_compra()` y puertos BD bloqueados desde Internet.
9. `09_microservicios_health_aws.png` — Los 3 microservicios Flask + 4 motores de BD respondiendo HTTP `200` en AWS.
10. `10_pruebas_e2e_cache_fallos_concurrencia_aws.png` — Corrida completa `ALL_AWS_TESTS_PASSED` (6/6 suites en vivo).
11. `11_grafica_rendimiento_aws_100req.svg` — Gráfica de latencia promedio y p95 medida en vivo en AWS (100 peticiones).

---

## 4. Control de costos (Free Tier)

Cuando termines de mostrar o probar el proyecto, **detén** las 4 instancias en CloudShell:

```bash
aws ec2 stop-instances --region us-east-1 \
  --instance-ids i-0de9eba84c543dc8c i-010d23cf3cbe097c1 i-0a88ec9ea96069ed4 i-01b87ce9b1f4e878e
```

Para **volver a encenderlas** (los contenedores tienen `--restart unless-stopped`, así que levantan solos):

```bash
aws ec2 start-instances --region us-east-1 \
  --instance-ids i-0de9eba84c543dc8c i-010d23cf3cbe097c1 i-0a88ec9ea96069ed4 i-01b87ce9b1f4e878e
```
