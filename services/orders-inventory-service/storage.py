"""Capa relacional ACID para orders-inventory-service (PostgreSQL 16 + modo memoria)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class InsufficientStockError(Exception):
    """Error 409 cuando el stock es menor a la cantidad solicitada."""


class DomainError(Exception):
    """Error 400/404 de negocio (cliente o SKU inexistente, carrito vacío)."""


class AuthError(Exception):
    """Error 401 de autenticación (cuenta inexistente o contraseña incorrecta)."""


class DuplicateAccountError(Exception):
    """Error 409 cuando ya existe una cuenta con ese correo."""


class DatabaseUnavailableError(Exception):
    """Error 503 cuando PostgreSQL no responde."""


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), 100_000).hex()
    return f"pbkdf2_sha256${salt}${dk}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    if not stored or not stored.startswith("pbkdf2_sha256$"):
        return False
    parts = stored.split("$")
    if len(parts) != 3:
        return False
    _, salt, expected = parts
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), 100_000).hex()
    return hmac.compare_digest(dk, expected)


class PostgresOrdersStore:
    def __init__(self) -> None:
        self.dsn = os.getenv(
            "DATABASE_URL",
            "postgresql://orders_admin:orders_pass@postgres-orders:5432/tienda_ordenes",
        )
        self._auth_ready = False

    def _ensure_auth_column(self, conn) -> None:
        if self._auth_ready:
            return
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS password_hash TEXT;")
        conn.commit()
        self._auth_ready = True

    def register_customer(self, nombre: str, email: str, password: str) -> Dict[str, Any]:
        import psycopg2

        nombre = (nombre or "").strip()
        email_norm = (email or "").strip().lower()
        if len(nombre) < 2 or len(nombre) > 120:
            raise DomainError("El nombre debe tener entre 2 y 120 caracteres.")
        if "@" not in email_norm or "." not in email_norm.split("@")[-1]:
            raise DomainError("Ingresa un correo electrónico válido.")
        if len(password or "") < 4:
            raise DomainError("La contraseña debe tener al menos 4 caracteres.")

        pw_hash = hash_password(password)
        conn = self._connect()
        try:
            self._ensure_auth_column(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT cliente_id FROM clientes WHERE LOWER(email) = %s;", (email_norm,))
                if cur.fetchone():
                    raise DuplicateAccountError("Ya existe una cuenta registrada con ese correo.")
                cur.execute(
                    """
                    INSERT INTO clientes (nombre, email, password_hash)
                    VALUES (%s, %s, %s)
                    RETURNING cliente_id, nombre, email;
                    """,
                    (nombre, email_norm, pw_hash),
                )
                row = cur.fetchone()
            conn.commit()
            return {"clienteId": str(row[0]), "nombre": row[1], "email": row[2]}
        except (DuplicateAccountError, DomainError):
            conn.rollback()
            raise
        except psycopg2.IntegrityError as exc:
            conn.rollback()
            raise DuplicateAccountError("Ya existe una cuenta registrada con ese correo.") from exc
        except psycopg2.Error as exc:
            conn.rollback()
            raise DatabaseUnavailableError(str(exc).split("\n")[0]) from exc
        finally:
            conn.close()

    def login_customer(self, identifier: str, password: str) -> Dict[str, Any]:
        ident = (identifier or "").strip().lower()
        if not ident or not password:
            raise DomainError("Ingresa tu correo o usuario y contraseña.")
        conn = self._connect()
        try:
            self._ensure_auth_column(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT cliente_id, nombre, email, password_hash
                      FROM clientes
                     WHERE (LOWER(email) = %s OR LOWER(nombre) = %s)
                       AND password_hash IS NOT NULL
                     ORDER BY (LOWER(email) = %s) DESC, creado_en DESC;
                    """,
                    (ident, ident, ident),
                )
                rows = cur.fetchall()
            if not rows:
                raise AuthError("Cuenta no encontrada. Regístrate primero.")
            for row in rows:
                if verify_password(password, row[3]):
                    return {"clienteId": str(row[0]), "nombre": row[1], "email": row[2]}
            raise AuthError("Contraseña incorrecta.")
        finally:
            conn.close()

    def _connect(self):
        import psycopg2

        try:
            return psycopg2.connect(self.dsn, connect_timeout=3)
        except Exception as exc:
            raise DatabaseUnavailableError(f"PostgreSQL no disponible: {exc}") from exc

    def health(self) -> Dict[str, Any]:
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1;")
            return {
                "service": "orders-inventory-service",
                "status": "ok",
                "dependencies": {"postgresql": "up"},
            }
        except Exception:
            return {
                "service": "orders-inventory-service",
                "status": "unhealthy",
                "dependencies": {"postgresql": "down"},
            }

    def list_inventory(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT sku, producto_id, nombre_snapshot, precio_unitario,
                           stock_disponible, stock_minimo, version, actualizado_en
                      FROM inventario
                     ORDER BY sku ASC;
                    """
                )
                rows = cur.fetchall()
        return [
            {
                "sku": r[0],
                "productoId": r[1],
                "nombre": r[2],
                "precioUnitario": float(r[3]),
                "stockDisponible": int(r[4]),
                "stockMinimo": int(r[5]),
                "version": int(r[6]),
                "actualizadoEn": r[7].isoformat(),
            }
            for r in rows
        ]

    def get_inventory(self, sku: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT sku, producto_id, nombre_snapshot, precio_unitario,
                           stock_disponible, stock_minimo, version, actualizado_en
                      FROM inventario
                     WHERE sku = %s;
                    """,
                    (sku,),
                )
                r = cur.fetchone()
        if not r:
            return None
        return {
            "sku": r[0],
            "productoId": r[1],
            "nombre": r[2],
            "precioUnitario": float(r[3]),
            "stockDisponible": int(r[4]),
            "stockMinimo": int(r[5]),
            "version": int(r[6]),
            "actualizadoEn": r[7].isoformat(),
        }

    def set_stock(self, sku: str, stock: int) -> Optional[Dict[str, Any]]:
        if stock < 0:
            raise DomainError("El stock no puede ser negativo")
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE inventario
                       SET stock_disponible = %s, version = version + 1, actualizado_en = NOW()
                     WHERE sku = %s
                    RETURNING sku;
                    """,
                    (stock, sku),
                )
                found = cur.fetchone()
            conn.commit()
        return self.get_inventory(sku) if found else None

    def confirm_order(
        self,
        cliente_id: str,
        items: List[Dict[str, Any]],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        import psycopg2

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT orden_id, subtotal, impuestos, total, estado FROM confirmar_compra(%s::uuid, %s::jsonb, %s);",
                    (cliente_id, json.dumps(items), idempotency_key),
                )
                row = cur.fetchone()
            conn.commit()
            return {
                "ordenId": str(row[0]),
                "clienteId": cliente_id,
                "subtotal": float(row[1]),
                "impuestos": float(row[2]),
                "total": float(row[3]),
                "estado": row[4],
                "items": items,
            }
        except psycopg2.Error as exc:
            conn.rollback()
            msg = str(exc)
            if "INSUFFICIENT_STOCK" in msg:
                raise InsufficientStockError(msg.split("\n")[0]) from exc
            if any(k in msg for k in ("EMPTY_CART", "CLIENT_NOT_FOUND", "SKU_NOT_FOUND", "INVALID_QUANTITY")):
                raise DomainError(msg.split("\n")[0]) from exc
            raise DatabaseUnavailableError(msg.split("\n")[0]) from exc
        finally:
            conn.close()

    def customer_orders(self, cliente_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT o.orden_id, o.estado, o.subtotal, o.impuestos, o.total, o.moneda, o.creado_en,
                           COALESCE(
                               json_agg(
                                   json_build_object(
                                       'sku', oi.sku,
                                       'productoId', oi.producto_id,
                                       'nombre', oi.nombre_producto,
                                       'cantidad', oi.cantidad,
                                       'precioUnitario', oi.precio_unitario,
                                       'subtotalLinea', oi.subtotal_linea
                                   )
                               ) FILTER (WHERE oi.orden_item_id IS NOT NULL),
                               '[]'::json
                           ) AS items
                      FROM ordenes o
                      LEFT JOIN orden_items oi ON oi.orden_id = o.orden_id
                     WHERE o.cliente_id = %s::uuid
                     GROUP BY o.orden_id
                     ORDER BY o.creado_en DESC;
                    """,
                    (cliente_id,),
                )
                rows = cur.fetchall()
        return [
            {
                "ordenId": str(r[0]),
                "clienteId": cliente_id,
                "estado": r[1],
                "subtotal": float(r[2]),
                "impuestos": float(r[3]),
                "total": float(r[4]),
                "moneda": r[5],
                "creadoEn": r[6].isoformat(),
                "items": r[7],
            }
            for r in rows
        ]

    def recommendations(self, sku: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Extra opcional: 'quienes compraron esto también compraron'."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT oi2.sku, oi2.producto_id, oi2.nombre_producto, COUNT(*) AS veces_juntos
                      FROM orden_items oi1
                      JOIN orden_items oi2
                        ON oi1.orden_id = oi2.orden_id
                       AND oi1.sku <> oi2.sku
                     WHERE oi1.sku = %s
                     GROUP BY oi2.sku, oi2.producto_id, oi2.nombre_producto
                     ORDER BY veces_juntos DESC
                     LIMIT %s;
                    """,
                    (sku, limit),
                )
                rows = cur.fetchall()
        return [
            {"sku": r[0], "productoId": r[1], "nombre": r[2], "coCompras": int(r[3])}
            for r in rows
        ]


class InMemoryOrdersStore:
    """Adaptador ACID en memoria con Lock (simula SELECT ... FOR UPDATE y ROLLBACK)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.db_down = False
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.clientes = {
            "11111111-1111-4111-8111-111111111111": {"nombre": "Ana Martínez López", "email": "ana.martinez@ejemplo.com"},
            "22222222-2222-4222-8222-222222222222": {"nombre": "Carlos Ramírez Ruiz", "email": "carlos.ramirez@ejemplo.com"},
        }
        self.inventario: Dict[str, Dict[str, Any]] = {
            "REF-LG-001": {
                "sku": "REF-LG-001", "productoId": "prod-ref-lg-001",
                "nombre": "Refrigerador LG Inverter 18 pies Acero Inoxidable",
                "precioUnitario": 18499.0, "stockDisponible": 1, "stockMinimo": 2, "version": 1, "actualizadoEn": now,
            },
            "CAM-ZARA-001": {
                "sku": "CAM-ZARA-001", "productoId": "prod-cam-zara-001",
                "nombre": "Camisa Casual Manga Larga Algodón Oxford Azul",
                "precioUnitario": 899.0, "stockDisponible": 25, "stockMinimo": 5, "version": 1, "actualizadoEn": now,
            },
            "LAP-ASUS-001": {
                "sku": "LAP-ASUS-001", "productoId": "prod-lap-asus-001",
                "nombre": "Laptop ASUS Zenbook 14 OLED 16GB RAM 512GB SSD",
                "precioUnitario": 21999.0, "stockDisponible": 6, "stockMinimo": 2, "version": 1, "actualizadoEn": now,
            },
            "TEN-NIKE-001": {
                "sku": "TEN-NIKE-001", "productoId": "prod-ten-nike-001",
                "nombre": "Tenis Deportivos Running Air Zoom Negro",
                "precioUnitario": 2799.0, "stockDisponible": 12, "stockMinimo": 3, "version": 1, "actualizadoEn": now,
            },
        }
        self.ordenes: List[Dict[str, Any]] = []
        self.idempotency: Dict[str, Dict[str, Any]] = {}

    def _check_up(self) -> None:
        if self.db_down:
            raise DatabaseUnavailableError("PostgreSQL apagado (simulación)")

    def register_customer(self, nombre: str, email: str, password: str) -> Dict[str, Any]:
        self._check_up()
        nombre = (nombre or "").strip()
        email_norm = (email or "").strip().lower()
        if len(nombre) < 2 or len(nombre) > 120:
            raise DomainError("El nombre debe tener entre 2 y 120 caracteres.")
        if "@" not in email_norm or "." not in email_norm.split("@")[-1]:
            raise DomainError("Ingresa un correo electrónico válido.")
        if len(password or "") < 4:
            raise DomainError("La contraseña debe tener al menos 4 caracteres.")
        with self._lock:
            for c in self.clientes.values():
                if (c.get("email") or "").lower() == email_norm:
                    raise DuplicateAccountError("Ya existe una cuenta registrada con ese correo.")
            cid = str(uuid.uuid4())
            self.clientes[cid] = {
                "nombre": nombre,
                "email": email_norm,
                "password_hash": hash_password(password),
            }
            return {"clienteId": cid, "nombre": nombre, "email": email_norm}

    def login_customer(self, identifier: str, password: str) -> Dict[str, Any]:
        self._check_up()
        ident = (identifier or "").strip().lower()
        if not ident or not password:
            raise DomainError("Ingresa tu correo o usuario y contraseña.")
        with self._lock:
            matches = [
                (cid, c) for cid, c in self.clientes.items()
                if c.get("password_hash")
                and ((c.get("email") or "").lower() == ident or (c.get("nombre") or "").lower() == ident)
            ]
            if not matches:
                raise AuthError("Cuenta no encontrada. Regístrate primero.")
            matches.sort(key=lambda pair: (pair[1].get("email") or "").lower() != ident)
            for cid, c in matches:
                if verify_password(password, c.get("password_hash")):
                    return {"clienteId": cid, "nombre": c["nombre"], "email": c["email"]}
            raise AuthError("Contraseña incorrecta.")

    def health(self) -> Dict[str, Any]:
        return {
            "service": "orders-inventory-service",
            "status": "unhealthy" if self.db_down else "ok",
            "dependencies": {"postgresql": "down" if self.db_down else "up (memory)"},
        }

    def list_inventory(self) -> List[Dict[str, Any]]:
        self._check_up()
        return sorted(self.inventario.values(), key=lambda x: x["sku"])

    def get_inventory(self, sku: str) -> Optional[Dict[str, Any]]:
        self._check_up()
        item = self.inventario.get(sku)
        return dict(item) if item else None

    def set_stock(self, sku: str, stock: int) -> Optional[Dict[str, Any]]:
        self._check_up()
        if stock < 0:
            raise DomainError("CHECK violation: stock_disponible >= 0")
        with self._lock:
            if sku not in self.inventario:
                return None
            self.inventario[sku]["stockDisponible"] = int(stock)
            self.inventario[sku]["version"] += 1
            self.inventario[sku]["actualizadoEn"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            return dict(self.inventario[sku])

    def confirm_order(
        self,
        cliente_id: str,
        items: List[Dict[str, Any]],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._check_up()
        if not items:
            raise DomainError("EMPTY_CART: La orden debe contener al menos un producto.")
        if cliente_id not in self.clientes:
            raise DomainError(f"CLIENT_NOT_FOUND: El cliente {cliente_id} no existe.")

        # Bloqueo equivalente a SELECT ... FOR UPDATE ordenado por SKU
        with self._lock:
            if idempotency_key and idempotency_key in self.idempotency:
                return self.idempotency[idempotency_key]

            aggregated: Dict[str, int] = {}
            for it in items:
                sku = it.get("sku")
                qty = int(it.get("cantidad", 0))
                if not sku or qty <= 0:
                    raise DomainError(f"INVALID_QUANTITY para SKU {sku}")
                aggregated[sku] = aggregated.get(sku, 0) + qty

            # Fase 1: validar TODO antes de mutar (atomicidad / ROLLBACK implícito si falla)
            subtotal = 0.0
            for sku in sorted(aggregated.keys()):
                qty = aggregated[sku]
                inv = self.inventario.get(sku)
                if not inv:
                    raise DomainError(f"SKU_NOT_FOUND: El SKU {sku} no existe.")
                if inv["stockDisponible"] < qty:
                    raise InsufficientStockError(
                        f"INSUFFICIENT_STOCK: Stock insuficiente para {sku} "
                        f"(disponible: {inv['stockDisponible']}, solicitado: {qty})."
                    )
                subtotal += round(inv["precioUnitario"] * qty, 2)

            # Pequeña pausa dentro del lock para evidenciar serialización real en concurrencia
            time.sleep(0.02)

            # Fase 2: descontar inventario y registrar orden
            impuestos = round(subtotal * 0.16, 2)
            total = round(subtotal + impuestos, 2)
            orden_id = str(uuid.uuid4())
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            order_items = []
            for sku in sorted(aggregated.keys()):
                qty = aggregated[sku]
                inv = self.inventario[sku]
                inv["stockDisponible"] -= qty
                assert inv["stockDisponible"] >= 0
                inv["version"] += 1
                inv["actualizadoEn"] = now
                order_items.append({
                    "sku": sku,
                    "productoId": inv["productoId"],
                    "nombre": inv["nombre"],
                    "cantidad": qty,
                    "precioUnitario": inv["precioUnitario"],
                    "subtotalLinea": round(inv["precioUnitario"] * qty, 2),
                })

            order = {
                "ordenId": orden_id,
                "clienteId": cliente_id,
                "estado": "CONFIRMADA",
                "subtotal": round(subtotal, 2),
                "impuestos": impuestos,
                "total": total,
                "moneda": "MXN",
                "creadoEn": now,
                "items": order_items,
            }
            self.ordenes.append(order)
            if idempotency_key:
                self.idempotency[idempotency_key] = order
            return order

    def customer_orders(self, cliente_id: str) -> List[Dict[str, Any]]:
        self._check_up()
        res = [o for o in self.ordenes if o["clienteId"] == cliente_id]
        res.sort(key=lambda x: x["creadoEn"], reverse=True)
        return res

    def recommendations(self, sku: str, limit: int = 5) -> List[Dict[str, Any]]:
        self._check_up()
        counts: Dict[str, Dict[str, Any]] = {}
        for order in self.ordenes:
            skus = {i["sku"] for i in order["items"]}
            if sku in skus:
                for it in order["items"]:
                    if it["sku"] == sku:
                        continue
                    entry = counts.setdefault(
                        it["sku"],
                        {"sku": it["sku"], "productoId": it["productoId"], "nombre": it["nombre"], "coCompras": 0},
                    )
                    entry["coCompras"] += 1
        return sorted(counts.values(), key=lambda x: x["coCompras"], reverse=True)[:limit]


def create_store():
    if os.getenv("STORAGE_MODE", "db").lower() == "memory":
        return InMemoryOrdersStore()
    return PostgresOrdersStore()
