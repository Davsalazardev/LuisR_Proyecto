#!/usr/bin/env python3
"""Prueba 3 — Concurrencia: dos compras simultáneas del último artículo en stock.

Uso:
  python3 tests/concurrency_test.py --orders-url http://localhost:8080/api/orders
"""

from __future__ import annotations

import argparse
import threading
import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--orders-url", default="http://localhost:8080/api/orders")
    parser.add_argument("--sku", default="REF-LG-001")
    args = parser.parse_args()

    base = args.orders_url.rstrip("/")
    sku = args.sku
    clientes = [
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
    ]

    # 1. Fijar stock = 1 para reproducir exactamente "el último artículo en existencia"
    r = httpx.patch(f"{base}/inventory/{sku}", json={"stockDisponible": 1}, timeout=5.0)
    r.raise_for_status()
    print(f"[SETUP] Inventario inicial de {sku}: stockDisponible = {r.json()['stockDisponible']}")

    barrier = threading.Barrier(2)
    results = [None, None]

    def buy(idx: int, cliente_id: str):
        barrier.wait()  # Disparo simultáneo exacto
        resp = httpx.post(
            f"{base}/orders/confirm",
            json={"clienteId": cliente_id, "items": [{"sku": sku, "cantidad": 1}]},
            timeout=10.0,
        )
        results[idx] = (cliente_id, resp.status_code, resp.json())

    threads = [threading.Thread(target=buy, args=(i, c)) for i, c in enumerate(clientes)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for idx, (cid, code, body) in enumerate(results, 1):
        print(f"[Hilo {idx} | cliente {cid[:8]}...] HTTP {code} -> {body}")

    final_inv = httpx.get(f"{base}/inventory/{sku}", timeout=5.0).json()
    print(f"[RESULTADO] Stock final de {sku}: {final_inv['stockDisponible']}")

    codes = sorted(r[1] for r in results)
    assert codes == [201, 409], f"Se esperaba exactamente [201, 409], se obtuvo {codes}"
    assert final_inv["stockDisponible"] == 0, f"Stock final inesperado: {final_inv['stockDisponible']}"
    print("[PASS] Exactamente 1 compra confirmada (201), 1 rechazada (409) y stock final = 0 (nunca negativo).")


if __name__ == "__main__":
    main()
