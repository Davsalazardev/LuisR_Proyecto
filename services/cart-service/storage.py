"""Capa de almacenamiento clave-valor para cart-service (Redis 7 + modo memoria)."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class RedisUnavailableError(Exception):
    """Error controlado cuando Redis no responde."""


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RedisCartStore:
    def __init__(self) -> None:
        import redis

        self.cart_ttl = int(os.getenv("CART_TTL_SECONDS", "604800"))
        self.session_ttl = int(os.getenv("SESSION_TTL_SECONDS", "86400"))
        self.redis = redis.Redis(
            host=os.getenv("REDIS_CART_HOST", "redis-cart"),
            port=int(os.getenv("REDIS_CART_PORT", "6379")),
            password=os.getenv("REDIS_CART_PASSWORD") or None,
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )

    def health(self) -> Dict[str, Any]:
        try:
            ok = bool(self.redis.ping())
        except Exception:
            ok = False
        return {
            "service": "cart-service",
            "status": "ok" if ok else "unhealthy",
            "dependencies": {"redis_cart": "up" if ok else "down"},
        }

    # --- Sesiones ---
    def create_session(self, user_id: str, email: str, nombre: str, role: str = "customer") -> Dict[str, Any]:
        session_id = f"sess-{uuid.uuid4().hex}"
        key = f"session:{session_id}"
        now = _iso_now()
        data = {
            "sessionId": session_id,
            "userId": user_id,
            "email": email,
            "nombre": nombre,
            "role": role,
            "createdAt": now,
            "lastSeenAt": now,
        }
        try:
            pipe = self.redis.pipeline()
            pipe.hset(key, mapping=data)
            pipe.expire(key, self.session_ttl)
            pipe.sadd(f"user:sessions:{user_id}", session_id)
            pipe.expire(f"user:sessions:{user_id}", self.session_ttl)
            pipe.execute()
        except Exception as exc:
            raise RedisUnavailableError("Redis de sesiones no disponible") from exc
        data["ttlSeconds"] = self.session_ttl
        return data

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        key = f"session:{session_id}"
        try:
            data = self.redis.hgetall(key)
            if not data:
                return None
            self.redis.hset(key, "lastSeenAt", _iso_now())
            self.redis.expire(key, self.session_ttl)
            ttl = self.redis.ttl(key)
        except Exception as exc:
            raise RedisUnavailableError("Redis de sesiones no disponible") from exc
        data["ttlSeconds"] = ttl
        return data

    def delete_session(self, session_id: str) -> bool:
        key = f"session:{session_id}"
        try:
            data = self.redis.hgetall(key)
            deleted = self.redis.delete(key)
            if data and data.get("userId"):
                self.redis.srem(f"user:sessions:{data['userId']}", session_id)
            return deleted > 0
        except Exception as exc:
            raise RedisUnavailableError("Redis de sesiones no disponible") from exc

    # --- Carrito ---
    def get_cart(self, user_id: str) -> Dict[str, Any]:
        key = f"cart:{user_id}"
        try:
            raw = self.redis.hgetall(key)
            ttl = self.redis.ttl(key) if raw else 0
        except Exception as exc:
            raise RedisUnavailableError("Redis de carrito no disponible") from exc
        items: List[Dict[str, Any]] = []
        subtotal = 0.0
        for sku, payload_str in raw.items():
            item = json.loads(payload_str)
            item["sku"] = sku
            subtotal += float(item["precio"]) * int(item["cantidad"])
            items.append(item)
        items.sort(key=lambda x: x["sku"])
        return {
            "userId": user_id,
            "items": items,
            "itemCount": sum(int(i["cantidad"]) for i in items),
            "subtotal": round(subtotal, 2),
            "ttlSeconds": max(ttl, 0),
        }

    def upsert_item(self, user_id: str, sku: str, producto_id: str, nombre: str, precio: float, cantidad: int) -> Dict[str, Any]:
        key = f"cart:{user_id}"
        try:
            existing_raw = self.redis.hget(key, sku)
            if existing_raw:
                existing = json.loads(existing_raw)
                cantidad = int(existing["cantidad"]) + cantidad
            payload = {
                "sku": sku,
                "productoId": producto_id,
                "nombre": nombre,
                "precio": float(precio),
                "cantidad": int(cantidad),
            }
            pipe = self.redis.pipeline()
            pipe.hset(key, sku, json.dumps(payload))
            pipe.expire(key, self.cart_ttl)
            pipe.execute()
        except Exception as exc:
            raise RedisUnavailableError("Redis de carrito no disponible") from exc
        return self.get_cart(user_id)

    def update_item_qty(self, user_id: str, sku: str, cantidad: int) -> Optional[Dict[str, Any]]:
        key = f"cart:{user_id}"
        try:
            existing_raw = self.redis.hget(key, sku)
            if not existing_raw:
                return None
            if cantidad <= 0:
                self.redis.hdel(key, sku)
            else:
                item = json.loads(existing_raw)
                item["cantidad"] = int(cantidad)
                pipe = self.redis.pipeline()
                pipe.hset(key, sku, json.dumps(item))
                pipe.expire(key, self.cart_ttl)
                pipe.execute()
        except Exception as exc:
            raise RedisUnavailableError("Redis de carrito no disponible") from exc
        return self.get_cart(user_id)

    def remove_item(self, user_id: str, sku: str) -> Dict[str, Any]:
        key = f"cart:{user_id}"
        try:
            self.redis.hdel(key, sku)
        except Exception as exc:
            raise RedisUnavailableError("Redis de carrito no disponible") from exc
        return self.get_cart(user_id)

    def clear_cart(self, user_id: str) -> None:
        try:
            self.redis.delete(f"cart:{user_id}", f"cart:meta:{user_id}")
        except Exception as exc:
            raise RedisUnavailableError("Redis de carrito no disponible") from exc


class InMemoryCartStore:
    """Adaptador en memoria con expiración TTL real para pruebas locales."""

    def __init__(self) -> None:
        self.cart_ttl = int(os.getenv("CART_TTL_SECONDS", "604800"))
        self.session_ttl = int(os.getenv("SESSION_TTL_SECONDS", "86400"))
        self.redis_down = False
        self.sessions: Dict[str, tuple[Dict[str, Any], float]] = {}
        self.carts: Dict[str, tuple[Dict[str, Dict[str, Any]], float]] = {}

    def _check_up(self) -> None:
        if self.redis_down:
            raise RedisUnavailableError("Redis de carrito apagado (simulación de fallo)")

    def health(self) -> Dict[str, Any]:
        return {
            "service": "cart-service",
            "status": "unhealthy" if self.redis_down else "ok",
            "dependencies": {"redis_cart": "down" if self.redis_down else "up (memory)"},
        }

    def create_session(self, user_id: str, email: str, nombre: str, role: str = "customer") -> Dict[str, Any]:
        self._check_up()
        sid = f"sess-{uuid.uuid4().hex}"
        now = _iso_now()
        data = {
            "sessionId": sid,
            "userId": user_id,
            "email": email,
            "nombre": nombre,
            "role": role,
            "createdAt": now,
            "lastSeenAt": now,
        }
        self.sessions[sid] = (data, time.time() + self.session_ttl)
        return {**data, "ttlSeconds": self.session_ttl}

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        self._check_up()
        entry = self.sessions.get(session_id)
        if not entry:
            return None
        data, exp = entry
        if time.time() > exp:
            self.sessions.pop(session_id, None)
            return None
        data["lastSeenAt"] = _iso_now()
        self.sessions[session_id] = (data, time.time() + self.session_ttl)
        return {**data, "ttlSeconds": self.session_ttl}

    def delete_session(self, session_id: str) -> bool:
        self._check_up()
        return self.sessions.pop(session_id, None) is not None

    def get_cart(self, user_id: str) -> Dict[str, Any]:
        self._check_up()
        entry = self.carts.get(user_id)
        if not entry or time.time() > entry[1]:
            self.carts.pop(user_id, None)
            return {"userId": user_id, "items": [], "itemCount": 0, "subtotal": 0.0, "ttlSeconds": 0}
        items_map, exp = entry
        items = sorted(items_map.values(), key=lambda x: x["sku"])
        subtotal = sum(float(i["precio"]) * int(i["cantidad"]) for i in items)
        return {
            "userId": user_id,
            "items": items,
            "itemCount": sum(int(i["cantidad"]) for i in items),
            "subtotal": round(subtotal, 2),
            "ttlSeconds": max(int(exp - time.time()), 0),
        }

    def upsert_item(self, user_id: str, sku: str, producto_id: str, nombre: str, precio: float, cantidad: int) -> Dict[str, Any]:
        self._check_up()
        entry = self.carts.get(user_id)
        items_map = dict(entry[0]) if entry and time.time() <= entry[1] else {}
        if sku in items_map:
            cantidad = int(items_map[sku]["cantidad"]) + cantidad
        items_map[sku] = {
            "sku": sku,
            "productoId": producto_id,
            "nombre": nombre,
            "precio": float(precio),
            "cantidad": int(cantidad),
        }
        self.carts[user_id] = (items_map, time.time() + self.cart_ttl)
        return self.get_cart(user_id)

    def update_item_qty(self, user_id: str, sku: str, cantidad: int) -> Optional[Dict[str, Any]]:
        self._check_up()
        entry = self.carts.get(user_id)
        if not entry or sku not in entry[0]:
            return None
        items_map = dict(entry[0])
        if cantidad <= 0:
            items_map.pop(sku, None)
        else:
            items_map[sku] = {**items_map[sku], "cantidad": int(cantidad)}
        self.carts[user_id] = (items_map, time.time() + self.cart_ttl)
        return self.get_cart(user_id)

    def remove_item(self, user_id: str, sku: str) -> Dict[str, Any]:
        self._check_up()
        entry = self.carts.get(user_id)
        if entry:
            items_map = dict(entry[0])
            items_map.pop(sku, None)
            self.carts[user_id] = (items_map, entry[1])
        return self.get_cart(user_id)

    def clear_cart(self, user_id: str) -> None:
        self._check_up()
        self.carts.pop(user_id, None)


def create_store():
    if os.getenv("STORAGE_MODE", "db").lower() == "memory":
        return InMemoryCartStore()
    return RedisCartStore()
