const express = require('express');
const { Pool } = require('pg');

const app = express();
app.use(express.json());

const PORT = Number(process.env.ORDERS_SERVICE_PORT || process.env.PORT || 8003);
const CART_SERVICE_URL = process.env.CART_API_URL || process.env.CART_SERVICE_URL || 'http://10.0.2.20:8002';
const HTTP_TIMEOUT_MS = Number(process.env.SERVICE_HTTP_TIMEOUT_MS || 3000);

const pool = process.env.DATABASE_URL
  ? new Pool({ connectionString: process.env.DATABASE_URL })
  : new Pool({
      host: process.env.POSTGRES_HOST || process.env.PGHOST || '127.0.0.1',
      port: Number(process.env.POSTGRES_PORT || process.env.PGPORT || 5432),
      database: process.env.POSTGRES_DB || process.env.PGDATABASE || 'tienda_ordenes',
      user: process.env.POSTGRES_USER || process.env.PGUSER || 'orders_admin',
      password: process.env.POSTGRES_PASSWORD || process.env.PGPASSWORD || 'postgres',
    });

function normalizeCartItems(cartData) {
  const raw = Array.isArray(cartData) ? cartData : (cartData?.items || []);
  return raw
    .map((item) => ({
      sku: item.sku,
      cantidad: Number(item.cantidad ?? item.quantity ?? 0),
    }))
    .filter((item) => item.sku && item.cantidad > 0);
}

// 1. GET /health — Verifica conexión a PostgreSQL
app.get('/health', async (req, res) => {
  try {
    await pool.query('SELECT 1');
    res.status(200).json({ status: 'ok', service: 'orders-inventory-service', db: 'connected' });
  } catch (err) {
    res.status(503).json({ status: 'error', service: 'orders-inventory-service', db: 'disconnected', detail: err.message });
  }
});

// 2. GET /inventory/:sku — Consulta existencias
app.get('/inventory/:sku', async (req, res) => {
  const { sku } = req.params;
  try {
    const result = await pool.query(
      `SELECT sku, producto_id, nombre_snapshot, precio_unitario,
              stock_disponible, stock_minimo, version, actualizado_en
         FROM inventario
        WHERE sku = $1`,
      [sku]
    );
    if (result.rows.length === 0) {
      return res.status(404).json({ error: 'SKU no encontrado en inventario', sku });
    }
    res.json(result.rows[0]);
  } catch (err) {
    res.status(500).json({ error: 'Error consultando inventario', detail: err.message });
  }
});

// 3. POST /orders/confirm — Lee carrito vía HTTP, ejecuta confirmar_compra() y vacía carrito
app.post('/orders/confirm', async (req, res) => {
  const clienteId = req.body.clienteId || req.body.cliente_id || req.body.userId;
  const userIdCarrito = req.body.userId || clienteId;
  const idempotencyKey = req.body.idempotencyKey || req.headers['idempotency-key'] || null;

  if (!clienteId) {
    return res.status(400).json({ error: 'Se requiere clienteId (UUID válido del cliente)' });
  }

  let cartData;
  try {
    const cartResp = await fetch(`${CART_SERVICE_URL}/carts/${encodeURIComponent(userIdCarrito)}`, {
      signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
    });
    if (!cartResp.ok) {
      return res.status(502).json({
        error: 'Error al consultar cart-service',
        status: cartResp.status,
      });
    }
    cartData = await cartResp.json();
  } catch (err) {
    return res.status(504).json({
      error: 'Timeout o error de red conectando con cart-service',
      detail: err.message,
    });
  }

  const items = normalizeCartItems(cartData);
  if (items.length === 0) {
    return res.status(400).json({ error: 'El carrito está vacío' });
  }

  const client = await pool.connect();
  try {
    await client.query('BEGIN');

    const result = await client.query(
      'SELECT orden_id, subtotal, impuestos, total, estado FROM confirmar_compra($1::uuid, $2::jsonb, $3::varchar)',
      [clienteId, JSON.stringify(items), idempotencyKey]
    );

    await client.query('COMMIT');
    const orden = result.rows[0];

    let cartCleared = true;
    try {
      const delResp = await fetch(`${CART_SERVICE_URL}/carts/${encodeURIComponent(userIdCarrito)}`, {
        method: 'DELETE',
        signal: AbortSignal.timeout(HTTP_TIMEOUT_MS),
      });
      if (!delResp.ok) cartCleared = false;
    } catch {
      cartCleared = false;
    }

    return res.status(201).json({
      message: 'Compra confirmada',
      orden,
      items,
      cartCleared,
    });
  } catch (err) {
    await client.query('ROLLBACK');
    const msg = err.message || '';

    if (msg.includes('INSUFFICIENT_STOCK')) {
      return res.status(409).json({ error: 'Stock insuficiente', detail: msg });
    }
    if (msg.includes('CLIENT_NOT_FOUND') || msg.includes('SKU_NOT_FOUND')) {
      return res.status(404).json({ error: 'Recurso no encontrado', detail: msg });
    }
    if (msg.includes('EMPTY_CART') || msg.includes('INVALID_QUANTITY') || err.code === '22P02') {
      return res.status(400).json({ error: 'Datos inválidos', detail: msg });
    }

    return res.status(500).json({ error: 'Error interno al confirmar la compra', detail: msg });
  } finally {
    client.release();
  }
});

// 4. GET /orders/customer/:clienteId — Historial de compras con sus ítems
app.get('/orders/customer/:clienteId', async (req, res) => {
  const { clienteId } = req.params;
  try {
    const ordersRes = await pool.query(
      `SELECT orden_id, cliente_id, estado, subtotal, impuestos, total, moneda, creado_en
         FROM ordenes
        WHERE cliente_id = $1::uuid
        ORDER BY creado_en DESC`,
      [clienteId]
    );

    const historial = [];
    for (const orden of ordersRes.rows) {
      const itemsRes = await pool.query(
        `SELECT orden_item_id, sku, producto_id, nombre_producto,
                cantidad, precio_unitario, subtotal_linea
           FROM orden_items
          WHERE orden_id = $1::uuid
          ORDER BY orden_item_id ASC`,
        [orden.orden_id]
      );
      historial.push({ ...orden, items: itemsRes.rows });
    }

    res.json({
      cliente_id: clienteId,
      total_ordenes: historial.length,
      ordenes: historial,
    });
  } catch (err) {
    if (err.code === '22P02') {
      return res.status(400).json({ error: 'clienteId debe ser un UUID válido' });
    }
    res.status(500).json({ error: 'Error consultando historial', detail: err.message });
  }
});

app.listen(PORT, () => {
  console.log(`orders-inventory-service escuchando en puerto ${PORT}`);
});
