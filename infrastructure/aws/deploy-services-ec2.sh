#!/usr/bin/env bash
# ==============================================================================
# Despliegue de los 3 Microservicios + UI en las 4 EC2 de AWS vía Bastión SSH
# Uso (tras correr cloudshell-all-in-one.sh):
#   ./infrastructure/aws/deploy-services-ec2.sh <IP_PUBLICA_BASTION> <RUTA_PEM> <RUTA_TIENDA_CREDS>
# ==============================================================================
set -euo pipefail

BASTION_IP="${1:?Indica IP pública del Bastión}"
PEM_PATH="${2:?Indica ruta a la llave .pem}"
CREDS_FILE="${3:?Indica ruta a tienda-creds.txt}"

# shellcheck disable=SC1090
source "$CREDS_FILE"

SSH_OPTS=(-o StrictHostKeyChecking=accept-new -i "$PEM_PATH")
JUMP_OPTS=(-o StrictHostKeyChecking=accept-new -i "$PEM_PATH" -J "ubuntu@${BASTION_IP}")

echo "[1/4] Copiando interfaz mínima al Gateway (${BASTION_IP})..."
scp "${SSH_OPTS[@]}" gateway/index.html "ubuntu@${BASTION_IP}:/tmp/index.html"
ssh "${SSH_OPTS[@]}" "ubuntu@${BASTION_IP}" "sudo mv /tmp/index.html /var/www/html/index.html && sudo nginx -t && sudo systemctl reload nginx"

echo "[2/4] Desplegando catalog-service en ec2-catalog (10.0.1.20)..."
scp "${JUMP_OPTS[@]}" -r services/catalog-service "ubuntu@10.0.1.20:/tmp/catalog-service"
ssh "${JUMP_OPTS[@]}" ubuntu@10.0.1.20 "
  cd /tmp/catalog-service &&
  docker build -t tienda-catalog-service . &&
  (docker rm -f tienda-catalog-service 2>/dev/null || true) &&
  docker run -d --name tienda-catalog-service --restart unless-stopped --network host \
    -e STORAGE_MODE=db -e CATALOG_SERVICE_PORT=8001 \
    -e MONGO_URI='mongodb://catalog_admin:${MONGO_PASS}@127.0.0.1:27017/tienda_catalogo?authSource=admin' \
    -e REDIS_CACHE_HOST=127.0.0.1 -e REDIS_CACHE_PORT=6379 -e REDIS_CACHE_PASSWORD='${REDIS_CACHE_PASS}' \
    tienda-catalog-service
"

echo "[3/4] Desplegando cart-service en ec2-cart (10.0.1.30)..."
scp "${JUMP_OPTS[@]}" -r services/cart-service "ubuntu@10.0.1.30:/tmp/cart-service"
ssh "${JUMP_OPTS[@]}" ubuntu@10.0.1.30 "
  cd /tmp/cart-service &&
  docker build -t tienda-cart-service . &&
  (docker rm -f tienda-cart-service 2>/dev/null || true) &&
  docker run -d --name tienda-cart-service --restart unless-stopped --network host \
    -e STORAGE_MODE=db -e CART_SERVICE_PORT=8002 \
    -e REDIS_CART_HOST=127.0.0.1 -e REDIS_CART_PORT=6379 -e REDIS_CART_PASSWORD='${REDIS_CART_PASS}' \
    tienda-cart-service
"

echo "[4/4] Desplegando orders-inventory-service en ec2-orders (10.0.1.40)..."
scp "${JUMP_OPTS[@]}" -r services/orders-inventory-service "ubuntu@10.0.1.40:/tmp/orders-inventory-service"
ssh "${JUMP_OPTS[@]}" ubuntu@10.0.1.40 "
  cd /tmp/orders-inventory-service &&
  docker build -t tienda-orders-service . &&
  (docker rm -f tienda-orders-service 2>/dev/null || true) &&
  docker run -d --name tienda-orders-service --restart unless-stopped --network host \
    -e STORAGE_MODE=db -e ORDERS_SERVICE_PORT=8003 \
    -e DATABASE_URL='postgresql://orders_admin:${PG_PASS}@127.0.0.1:5432/tienda_ordenes' \
    -e CART_API_URL='http://10.0.1.30:8002' -e CATALOG_API_URL='http://10.0.1.20:8001' \
    tienda-orders-service
"

echo "[OK] Despliegue completo. Verifica con:"
echo "  curl -s http://${BASTION_IP}/api/catalog/health"
echo "  curl -s http://${BASTION_IP}/api/cart/health"
echo "  curl -s http://${BASTION_IP}/api/orders/health"
