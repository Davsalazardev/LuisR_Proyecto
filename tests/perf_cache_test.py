#!/usr/bin/env python3
"""Prueba 1 — Rendimiento: 100 peticiones al catálogo CON y SIN caché Redis.

Uso:
  python3 tests/perf_cache_test.py --url http://localhost:8080/api/catalog/products/prod-ref-lg-001 --n 100
"""

from __future__ import annotations

import argparse
import statistics
import time
from pathlib import Path
import httpx


def benchmark(client: httpx.Client, url: str, n: int, no_cache: bool) -> dict:
    target = f"{url}?noCache=true" if no_cache else url
    # Calentamiento (1 petición para poblar caché en modo con caché)
    if not no_cache:
        client.get(target, timeout=5.0)

    times_ms = []
    cache_headers = {}
    for _ in range(n):
        t0 = time.perf_counter()
        r = client.get(target, timeout=5.0)
        elapsed = (time.perf_counter() - t0) * 1000.0
        r.raise_for_status()
        times_ms.append(elapsed)
        hdr = r.headers.get("X-Cache", "NONE")
        cache_headers[hdr] = cache_headers.get(hdr, 0) + 1

    times_ms.sort()
    p95_idx = min(int(round(0.95 * (len(times_ms) - 1))), len(times_ms) - 1)
    return {
        "n": n,
        "avg_ms": round(statistics.mean(times_ms), 2),
        "p50_ms": round(statistics.median(times_ms), 2),
        "p95_ms": round(times_ms[p95_idx], 2),
        "min_ms": round(min(times_ms), 2),
        "max_ms": round(max(times_ms), 2),
        "headers": cache_headers,
    }


def write_svg_chart(no_cache: dict, with_cache: dict, out_svg: Path) -> None:
    max_val = max(no_cache["p95_ms"], with_cache["p95_ms"], 1.0)
    scale = 260.0 / max_val
    bars = [
        ("Promedio (ms)", no_cache["avg_ms"], with_cache["avg_ms"], 70),
        ("Mediana p50 (ms)", no_cache["p50_ms"], with_cache["p50_ms"], 230),
        ("Percentil p95 (ms)", no_cache["p95_ms"], with_cache["p95_ms"], 390),
    ]
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" width="640" height="360" font-family="Arial, sans-serif">',
        '<rect width="640" height="360" fill="#FFFFFF"/>',
        f'<text x="320" y="28" text-anchor="middle" font-size="14" font-weight="700" fill="#111">Rendimiento Catálogo ({no_cache["n"]} peticiones): Sin Caché vs Con Caché Redis</text>',
        '<rect x="190" y="42" width="12" height="12" fill="#DC2626"/><text x="208" y="52" font-size="11" fill="#333">Sin caché (MongoDB)</text>',
        '<rect x="350" y="42" width="12" height="12" fill="#16A34A"/><text x="368" y="52" font-size="11" fill="#333">Con caché (Redis HIT)</text>',
        '<line x1="50" y1="320" x2="590" y2="320" stroke="#333" stroke-width="1.2"/>',
    ]
    for label, v_no, v_yes, x in bars:
        h_no = max(v_no * scale, 2)
        h_yes = max(v_yes * scale, 2)
        parts.append(f'<rect x="{x}" y="{320 - h_no:.1f}" width="52" height="{h_no:.1f}" fill="#DC2626"/>')
        parts.append(f'<text x="{x + 26}" y="{314 - h_no:.1f}" text-anchor="middle" font-size="10.5" fill="#111">{v_no} ms</text>')
        parts.append(f'<rect x="{x + 60}" y="{320 - h_yes:.1f}" width="52" height="{h_yes:.1f}" fill="#16A34A"/>')
        parts.append(f'<text x="{x + 86}" y="{314 - h_yes:.1f}" text-anchor="middle" font-size="10.5" fill="#111">{v_yes} ms</text>')
        parts.append(f'<text x="{x + 56}" y="340" text-anchor="middle" font-size="11" fill="#333">{label}</text>')
    parts.append("</svg>")
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_text("\n".join(parts), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080/api/catalog/products/prod-ref-lg-001")
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("--chart", default="tests/results/rendimiento_cache.svg")
    args = parser.parse_args()

    with httpx.Client() as client:
        res_no = benchmark(client, args.url, args.n, no_cache=True)
        res_yes = benchmark(client, args.url, args.n, no_cache=False)

    speedup = round(res_no["avg_ms"] / max(res_yes["avg_ms"], 0.01), 2)
    print("| Escenario | N | Promedio (ms) | p50 (ms) | p95 (ms) | Mín (ms) | Máx (ms) | X-Cache |")
    print("|---|---:|---:|---:|---:|---:|---:|---|")
    print(f"| Sin caché (MongoDB) | {res_no['n']} | {res_no['avg_ms']} | {res_no['p50_ms']} | {res_no['p95_ms']} | {res_no['min_ms']} | {res_no['max_ms']} | {res_no['headers']} |")
    print(f"| Con caché (Redis)   | {res_yes['n']} | {res_yes['avg_ms']} | {res_yes['p50_ms']} | {res_yes['p95_ms']} | {res_yes['min_ms']} | {res_yes['max_ms']} | {res_yes['headers']} |")
    print(f"\nAceleración promedio con caché Redis: {speedup}x")

    chart_path = Path(args.chart)
    write_svg_chart(res_no, res_yes, chart_path)
    print(f"Gráfica guardada en: {chart_path}")


if __name__ == "__main__":
    main()
