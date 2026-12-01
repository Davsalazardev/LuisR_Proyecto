"""Capa de persistencia y caché cache-aside para catalog-service.

Soporta dos modos:
- STORAGE_MODE=db (producción/Docker): MongoDB 7 + Redis 7 reales.
- STORAGE_MODE=memory (pruebas locales sin Docker): adaptadores fieles en memoria
  con validación $jsonSchema, TTL real e inyección de fallos de caché.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


VALID_CATEGORIES = {"linea_blanca", "ropa", "electronica", "calzado", "hogar"}
VALID_CURRENCIES = {"MXN", "USD"}
SKU_RE = re.compile(r"^[A-Z0-9-]{4,40}$")


class ValidationError(Exception):
    """Error de validación equivalente a code 121 ($jsonSchema) en MongoDB."""


class DuplicateError(Exception):
    """Error de clave única duplicada (productoId, sku o reseña duplicada)."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _serialize_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in doc.items():
        if k == "_id":
            continue
        if isinstance(v, datetime):
            out[k] = v.isoformat().replace("+00:00", "Z")
        else:
            out[k] = v
    return out


def validate_product_schema(doc: Dict[str, Any]) -> None:
    allowed = {
        "productoId", "sku", "nombre", "descripcion", "categoria", "subcategoria",
        "marca", "precio", "moneda", "activo", "imagenes", "etiquetas",
        "atributos", "resumenResenas", "creadoEn", "actualizadoEn",
    }
    required = {
        "productoId", "sku", "nombre", "categoria", "marca", "precio",
        "moneda", "activo", "atributos", "resumenResenas", "creadoEn", "actualizadoEn",
    }
    extra = set(doc.keys()) - allowed
    if extra:
        raise ValidationError(f"Campos no permitidos por $jsonSchema: {sorted(extra)}")
    missing = required - set(doc.keys())
    if missing:
        raise ValidationError(f"Faltan campos obligatorios por $jsonSchema: {sorted(missing)}")
    if not isinstance(doc["productoId"], str) or not (4 <= len(doc["productoId"]) <= 64):
        raise ValidationError("productoId debe ser string de 4 a 64 caracteres")
    if not isinstance(doc["sku"], str) or not SKU_RE.match(doc["sku"]):
        raise ValidationError("sku inválido (esperado ^[A-Z0-9-]{4,40}$)")
    if not isinstance(doc["nombre"], str) or not (3 <= len(doc["nombre"]) <= 180):
        raise ValidationError("nombre debe tener entre 3 y 180 caracteres")
    if doc["categoria"] not in VALID_CATEGORIES:
        raise ValidationError(f"categoria inválida; permitidas: {sorted(VALID_CATEGORIES)}")
    if not isinstance(doc["precio"], (int, float)) or isinstance(doc["precio"], bool) or doc["precio"] < 0.01:
        raise ValidationError("precio debe ser numérico >= 0.01")
    if doc["moneda"] not in VALID_CURRENCIES:
        raise ValidationError("moneda debe ser MXN o USD")
    if not isinstance(doc["activo"], bool):
        raise ValidationError("activo debe ser booleano")
    if not isinstance(doc["atributos"], dict) or len(doc["atributos"]) < 1:
        raise ValidationError("atributos debe ser un objeto con al menos 1 propiedad")


def validate_review_schema(doc: Dict[str, Any]) -> None:
    allowed = {
        "productoId", "clienteId", "autorNombre", "calificacion",
        "titulo", "comentario", "compraVerificada", "votosUtiles", "creadoEn",
    }
    required = {
        "productoId", "clienteId", "autorNombre", "calificacion",
        "titulo", "comentario", "compraVerificada", "creadoEn",
    }
    extra = set(doc.keys()) - allowed
    if extra:
        raise ValidationError(f"Campos no permitidos en resenas: {sorted(extra)}")
    missing = required - set(doc.keys())
    if missing:
        raise ValidationError(f"Faltan campos obligatorios en resenas: {sorted(missing)}")
    cal = doc["calificacion"]
    if not isinstance(cal, int) or isinstance(cal, bool) or not (1 <= cal <= 5):
        raise ValidationError("calificacion debe ser un entero entre 1 y 5")
    if not isinstance(doc["titulo"], str) or not (3 <= len(doc["titulo"]) <= 120):
        raise ValidationError("titulo debe tener entre 3 y 120 caracteres")
    if not isinstance(doc["comentario"], str) or not (5 <= len(doc["comentario"]) <= 1500):
        raise ValidationError("comentario debe tener entre 5 y 1500 caracteres")


class BaseCatalogStore:
    def __init__(self) -> None:
        self.ttl_product = int(os.getenv("CATALOG_CACHE_TTL_PRODUCT_SECONDS", "300"))
        self.ttl_list = int(os.getenv("CATALOG_CACHE_TTL_LIST_SECONDS", "120"))

    def _list_cache_key(self, version: str, filters: Dict[str, Any]) -> str:
        canonical = json.dumps(filters, sort_keys=True)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        return f"catalog:list:v{version}:{digest}"


class MongoRedisCatalogStore(BaseCatalogStore):
    """Implementación real con MongoDB 7 y Redis 7 (cache-aside con fallback)."""

    def __init__(self) -> None:
        super().__init__()
        from pymongo import MongoClient
        import redis

        mongo_uri = os.getenv(
            "MONGO_URI",
            "mongodb://catalog_admin:catalog_pass@mongodb-catalog:27017/tienda_catalogo?authSource=admin",
        )
        db_name = os.getenv("MONGO_DB_NAME", "tienda_catalogo")
        self.mongo_client = MongoClient(mongo_uri, serverSelectionTimeoutMS=2500, socketTimeoutMS=3000)
        self.db = self.mongo_client[db_name]

        redis_host = os.getenv("REDIS_CACHE_HOST", "redis-catalog-cache")
        redis_port = int(os.getenv("REDIS_CACHE_PORT", "6379"))
        redis_pass = os.getenv("REDIS_CACHE_PASSWORD") or None
        self.redis = redis.Redis(
            host=redis_host,
            port=redis_port,
            password=redis_pass,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )

    def _cache_get(self, key: str) -> Tuple[Optional[str], bool]:
        try:
            return self.redis.get(key), True
        except Exception:
            return None, False

    def _cache_setex(self, key: str, ttl: int, value: str) -> None:
        try:
            self.redis.setex(key, ttl, value)
        except Exception:
            pass

    def _cache_version(self) -> Tuple[Optional[str], bool]:
        try:
            ver = self.redis.get("catalog:version")
            if ver is None:
                self.redis.setnx("catalog:version", "1")
                ver = "1"
            return str(ver), True
        except Exception:
            return None, False

    def _invalidate_product(self, producto_id: str) -> None:
        try:
            pipe = self.redis.pipeline()
            pipe.delete(f"catalog:product:{producto_id}")
            pipe.incr("catalog:version")
            pipe.execute()
        except Exception:
            pass

    def health(self) -> Dict[str, Any]:
        mongo_ok = False
        redis_ok = False
        try:
            self.mongo_client.admin.command("ping")
            mongo_ok = True
        except Exception:
            mongo_ok = False
        try:
            redis_ok = bool(self.redis.ping())
        except Exception:
            redis_ok = False

        if not mongo_ok:
            status = "unhealthy"
        elif not redis_ok:
            status = "degraded"
        else:
            status = "ok"
        return {
            "service": "catalog-service",
            "status": status,
            "dependencies": {
                "mongodb": "up" if mongo_ok else "down",
                "redis_cache": "up" if redis_ok else "down (bypass active)",
            },
        }

    def list_products(
        self,
        categoria: Optional[str] = None,
        precio_min: Optional[float] = None,
        precio_max: Optional[float] = None,
        q: Optional[str] = None,
        no_cache: bool = False,
    ) -> Tuple[List[Dict[str, Any]], str]:
        filters = {
            "categoria": categoria,
            "precioMin": precio_min,
            "precioMax": precio_max,
            "q": q,
        }
        cache_state = "BYPASS"
        cache_key = None

        if not no_cache:
            ver, redis_up = self._cache_version()
            if redis_up and ver is not None:
                cache_key = self._list_cache_key(ver, filters)
                cached, ok = self._cache_get(cache_key)
                if ok and cached is not None:
                    return json.loads(cached), "HIT"
                cache_state = "MISS" if ok else "BYPASS"

        query: Dict[str, Any] = {"activo": True}
        if categoria:
            query["categoria"] = categoria
        if precio_min is not None or precio_max is not None:
            price_q: Dict[str, Any] = {}
            if precio_min is not None:
                price_q["$gte"] = precio_min
            if precio_max is not None:
                price_q["$lte"] = precio_max
            query["precio"] = price_q
        if q:
            query["$text"] = {"$search": q}

        docs = [_serialize_doc(d) for d in self.db.productos.find(query).sort("precio", 1).limit(100)]
        if not no_cache and cache_key and cache_state == "MISS":
            self._cache_setex(cache_key, self.ttl_list, json.dumps(docs))
        return docs, cache_state

    def get_product(self, producto_id: str, no_cache: bool = False) -> Tuple[Optional[Dict[str, Any]], str]:
        cache_key = f"catalog:product:{producto_id}"
        cache_state = "BYPASS"
        if not no_cache:
            cached, ok = self._cache_get(cache_key)
            if ok and cached is not None:
                return json.loads(cached), "HIT"
            cache_state = "MISS" if ok else "BYPASS"

        doc = self.db.productos.find_one({"productoId": producto_id, "activo": True})
        if not doc:
            return None, cache_state
        serialized = _serialize_doc(doc)
        if not no_cache and cache_state == "MISS":
            self._cache_setex(cache_key, self.ttl_product, json.dumps(serialized))
        return serialized, cache_state

    def create_product(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from pymongo.errors import DuplicateKeyError, WriteError

        now = _utc_now()
        doc = dict(payload)
        doc.setdefault("moneda", "MXN")
        doc.setdefault("activo", True)
        doc.setdefault("resumenResenas", {"promedio": 0.0, "total": 0})
        doc["creadoEn"] = now
        doc["actualizadoEn"] = now
        validate_product_schema(doc)
        try:
            self.db.productos.insert_one(doc)
        except DuplicateKeyError as exc:
            raise DuplicateError("Ya existe un producto con ese productoId o sku") from exc
        except WriteError as exc:
            raise ValidationError(str(exc)) from exc
        self._invalidate_product(doc["productoId"])
        return _serialize_doc(doc)

    def update_product(self, producto_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from pymongo.errors import WriteError

        existing = self.db.productos.find_one({"productoId": producto_id})
        if not existing:
            return None
        merged = {k: v for k, v in existing.items() if k != "_id"}
        for k, v in updates.items():
            if k not in {"_id", "productoId", "creadoEn"}:
                merged[k] = v
        merged["actualizadoEn"] = _utc_now()
        validate_product_schema(merged)
        try:
            self.db.productos.replace_one({"productoId": producto_id}, merged)
        except WriteError as exc:
            raise ValidationError(str(exc)) from exc
        self._invalidate_product(producto_id)
        return _serialize_doc(merged)

    def list_reviews(self, producto_id: str) -> List[Dict[str, Any]]:
        cursor = self.db.resenas.find({"productoId": producto_id}).sort("creadoEn", -1).limit(100)
        return [_serialize_doc(r) for r in cursor]

    def create_review(self, producto_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        from pymongo.errors import DuplicateKeyError, WriteError

        if not self.db.productos.find_one({"productoId": producto_id, "activo": True}):
            raise KeyError("Producto no encontrado")
        doc = dict(payload)
        doc["productoId"] = producto_id
        doc.setdefault("compraVerificada", False)
        doc.setdefault("votosUtiles", 0)
        doc["creadoEn"] = _utc_now()
        validate_review_schema(doc)
        try:
            self.db.resenas.insert_one(doc)
        except DuplicateKeyError as exc:
            raise DuplicateError("Este cliente ya registró una reseña para este producto") from exc
        except WriteError as exc:
            raise ValidationError(str(exc)) from exc

        agg = list(
            self.db.resenas.aggregate([
                {"$match": {"productoId": producto_id}},
                {"$group": {"_id": "$productoId", "avg": {"$avg": "$calificacion"}, "count": {"$sum": 1}}},
            ])
        )
        if agg:
            self.db.productos.update_one(
                {"productoId": producto_id},
                {
                    "$set": {
                        "resumenResenas": {
                            "promedio": round(float(agg[0]["avg"]), 2),
                            "total": int(agg[0]["count"]),
                        },
                        "actualizadoEn": _utc_now(),
                    }
                },
            )
        self._invalidate_product(producto_id)
        return _serialize_doc(doc)


class InMemoryCatalogStore(BaseCatalogStore):
    """Adaptador en memoria para pruebas locales automatizadas sin Docker."""

    def __init__(self) -> None:
        super().__init__()
        self.redis_down = False
        self.db_delay_ms = float(os.getenv("MEMORY_DB_SIM_DELAY_MS", "8"))
        self.cache: Dict[str, Tuple[str, float]] = {}
        self.cache_version = 1
        now = _utc_now()
        self.productos: Dict[str, Dict[str, Any]] = {
            "prod-ref-lg-001": {
                "productoId": "prod-ref-lg-001",
                "sku": "REF-LG-001",
                "nombre": "Refrigerador LG Inverter 18 pies Acero Inoxidable",
                "descripcion": "Refrigerador Top Mount con compresor Smart Inverter.",
                "categoria": "linea_blanca",
                "marca": "LG",
                "precio": 18499.0,
                "moneda": "MXN",
                "activo": True,
                "atributos": {"capacidadPiesCubicos": 18, "eficienciaEnergetica": "A++", "voltaje": "127V/60Hz"},
                "resumenResenas": {"promedio": 4.5, "total": 2},
                "creadoEn": now,
                "actualizadoEn": now,
            },
            "prod-cam-zara-001": {
                "productoId": "prod-cam-zara-001",
                "sku": "CAM-ZARA-001",
                "nombre": "Camisa Casual Manga Larga Algodón Oxford Azul",
                "descripcion": "Camisa corte regular en algodón Oxford.",
                "categoria": "ropa",
                "marca": "Zara",
                "precio": 899.0,
                "moneda": "MXN",
                "activo": True,
                "atributos": {"talla": "M", "color": "Azul Marino", "material": "100% Algodón Oxford"},
                "resumenResenas": {"promedio": 5.0, "total": 1},
                "creadoEn": now,
                "actualizadoEn": now,
            },
            "prod-lap-asus-001": {
                "productoId": "prod-lap-asus-001",
                "sku": "LAP-ASUS-001",
                "nombre": "Laptop ASUS Zenbook 14 OLED 16GB RAM 512GB SSD",
                "descripcion": "Ultrabook con pantalla OLED 2.8K.",
                "categoria": "electronica",
                "marca": "ASUS",
                "precio": 21999.0,
                "moneda": "MXN",
                "activo": True,
                "atributos": {"procesador": "Intel Core Ultra 7", "ramGb": 16, "almacenamientoGb": 512},
                "resumenResenas": {"promedio": 0.0, "total": 0},
                "creadoEn": now,
                "actualizadoEn": now,
            },
        }
        self.resenas: List[Dict[str, Any]] = [
            {
                "productoId": "prod-ref-lg-001",
                "clienteId": "11111111-1111-4111-8111-111111111111",
                "autorNombre": "Ana Martínez",
                "calificacion": 5,
                "titulo": "Muy silencioso y enfría rápido",
                "comentario": "Lleva dos meses instalado y bajó el consumo eléctrico.",
                "compraVerificada": True,
                "votosUtiles": 4,
                "creadoEn": now,
            }
        ]

    def _sim_db_io(self) -> None:
        if self.db_delay_ms > 0:
            time.sleep(self.db_delay_ms / 1000.0)

    def _cget(self, key: str) -> Optional[str]:
        entry = self.cache.get(key)
        if not entry:
            return None
        val, exp = entry
        if time.time() > exp:
            self.cache.pop(key, None)
            return None
        return val

    def _cset(self, key: str, ttl: int, val: str) -> None:
        self.cache[key] = (val, time.time() + ttl)

    def _invalidate(self, producto_id: str) -> None:
        if self.redis_down:
            return
        self.cache.pop(f"catalog:product:{producto_id}", None)
        self.cache_version += 1

    def health(self) -> Dict[str, Any]:
        return {
            "service": "catalog-service",
            "status": "degraded" if self.redis_down else "ok",
            "dependencies": {
                "mongodb": "up (memory)",
                "redis_cache": "down (bypass active)" if self.redis_down else "up (memory)",
            },
        }

    def list_products(
        self,
        categoria: Optional[str] = None,
        precio_min: Optional[float] = None,
        precio_max: Optional[float] = None,
        q: Optional[str] = None,
        no_cache: bool = False,
    ) -> Tuple[List[Dict[str, Any]], str]:
        filters = {"categoria": categoria, "precioMin": precio_min, "precioMax": precio_max, "q": q}
        cache_state = "BYPASS"
        cache_key = None
        if not no_cache and not self.redis_down:
            cache_key = self._list_cache_key(str(self.cache_version), filters)
            cached = self._cget(cache_key)
            if cached is not None:
                return json.loads(cached), "HIT"
            cache_state = "MISS"

        self._sim_db_io()
        out = []
        for p in self.productos.values():
            if not p["activo"]:
                continue
            if categoria and p["categoria"] != categoria:
                continue
            if precio_min is not None and p["precio"] < precio_min:
                continue
            if precio_max is not None and p["precio"] > precio_max:
                continue
            if q and q.lower() not in (p["nombre"] + " " + p.get("descripcion", "") + " " + p["marca"]).lower():
                continue
            out.append(_serialize_doc(copy.deepcopy(p)))
        out.sort(key=lambda x: x["precio"])
        if not no_cache and not self.redis_down and cache_key:
            self._cset(cache_key, self.ttl_list, json.dumps(out))
        return out, cache_state

    def get_product(self, producto_id: str, no_cache: bool = False) -> Tuple[Optional[Dict[str, Any]], str]:
        cache_key = f"catalog:product:{producto_id}"
        cache_state = "BYPASS"
        if not no_cache and not self.redis_down:
            cached = self._cget(cache_key)
            if cached is not None:
                return json.loads(cached), "HIT"
            cache_state = "MISS"

        self._sim_db_io()
        p = self.productos.get(producto_id)
        if not p or not p["activo"]:
            return None, cache_state
        ser = _serialize_doc(copy.deepcopy(p))
        if not no_cache and not self.redis_down:
            self._cset(cache_key, self.ttl_product, json.dumps(ser))
        return ser, cache_state

    def create_product(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = _utc_now()
        doc = copy.deepcopy(payload)
        doc.setdefault("moneda", "MXN")
        doc.setdefault("activo", True)
        doc.setdefault("resumenResenas", {"promedio": 0.0, "total": 0})
        doc["creadoEn"] = now
        doc["actualizadoEn"] = now
        validate_product_schema(doc)
        if doc["productoId"] in self.productos or any(x["sku"] == doc["sku"] for x in self.productos.values()):
            raise DuplicateError("Ya existe un producto con ese productoId o sku")
        self.productos[doc["productoId"]] = doc
        self._invalidate(doc["productoId"])
        return _serialize_doc(doc)

    def update_product(self, producto_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if producto_id not in self.productos:
            return None
        merged = copy.deepcopy(self.productos[producto_id])
        for k, v in updates.items():
            if k not in {"productoId", "creadoEn"}:
                merged[k] = v
        merged["actualizadoEn"] = _utc_now()
        validate_product_schema(merged)
        self.productos[producto_id] = merged
        self._invalidate(producto_id)
        return _serialize_doc(merged)

    def list_reviews(self, producto_id: str) -> List[Dict[str, Any]]:
        items = [_serialize_doc(r) for r in self.resenas if r["productoId"] == producto_id]
        items.sort(key=lambda x: x["creadoEn"], reverse=True)
        return items

    def create_review(self, producto_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if producto_id not in self.productos:
            raise KeyError("Producto no encontrado")
        doc = copy.deepcopy(payload)
        doc["productoId"] = producto_id
        doc.setdefault("compraVerificada", False)
        doc.setdefault("votosUtiles", 0)
        doc["creadoEn"] = _utc_now()
        validate_review_schema(doc)
        if any(r["productoId"] == producto_id and r["clienteId"] == doc["clienteId"] for r in self.resenas):
            raise DuplicateError("Este cliente ya registró una reseña para este producto")
        self.resenas.append(doc)
        prod_reviews = [r["calificacion"] for r in self.resenas if r["productoId"] == producto_id]
        self.productos[producto_id]["resumenResenas"] = {
            "promedio": round(sum(prod_reviews) / len(prod_reviews), 2),
            "total": len(prod_reviews),
        }
        self.productos[producto_id]["actualizadoEn"] = _utc_now()
        self._invalidate(producto_id)
        return _serialize_doc(doc)


def create_store() -> BaseCatalogStore:
    mode = os.getenv("STORAGE_MODE", "db").lower()
    if mode == "memory":
        return InMemoryCatalogStore()
    return MongoRedisCatalogStore()
