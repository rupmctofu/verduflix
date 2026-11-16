#!/usr/bin/env python3
"""
Spike de validación (Fase 0): índice de series de Seriesflix (sin IA).

Objetivos de esta corrida única:
  1. Validar el método de descubrimiento: qué ruta lista series (/series-online/),
     cómo pagina (/page/N/), y la estructura de las tarjetas (href /serie/<slug>/).
  2. Registrar unas cuantas series NUEVAS en data/verduflix.db (solo slug/title/url,
     sin extraer nada: el m3u8 sigue bajo demanda vía api.play).
  3. Escribir un informe en docs/SPIKE-DISCOVER-REPORTE.md con los hallazgos.

Disciplina anti-ban: pocas peticiones, serial, delay con jitter, UA de navegador,
tope configurable, idempotente (ON CONFLICT DO NOTHING), y PARADA automática al final
(sin loops, sin reejecución automática).

Uso: python3 tools/spike_discover.py [--max-req N]
"""
import argparse
import datetime
import json
import re
import sqlite3
import sys
import time

import requests

BASE = "https://seriesflixhd.win"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
DB = "data/verduflix.db"
REPORT = "docs/SPIKE-DISCOVER-REPORTE.md"
DELAY_BASE = 1.5          # segundos entre peticiones
DELAY_JITTER = 1.0        # +/- aleatorio
MAX_REQ_DEFAULT = 5       # tope duro por corrida

PATHS = [
    "/series-online/",
    "/peliculas-online/series-online/page/2",
    "/peliculas-online/series-online/page/3",
]  # la paginación real es ese path (sin slash final), hasta ~page/94


def get(session, url):
    """GET con timeout y conteo global de peticiones."""
    r = session.get(url, timeout=25)
    return r


def extract_series(html):
    """Extrae (slug, title) de las tarjetas TPostMv. Acepta href absoluto o
    relativo (/serie/<slug>/). Fallbacks si cambia la estructura."""
    items = []
    for block in re.split(r'<li class="TPostMv', html)[1:]:
        m = re.search(r'href="(?:https://seriesflixhd\.win)?(/serie/[\w-]+/)"', block)
        if not m:
            continue
        slug = m.group(1).strip("/").split("/")[-1]
        tm = re.search(r'<h2 class="Title">([^<]+)</h2>', block)
        title = tm.group(1).strip() if tm else slug.replace("-", " ").title()
        items.append((slug, title))
    # Dedup preservando orden
    seen, out = set(), []
    for slug, title in items:
        if slug not in seen:
            seen.add(slug)
            out.append((slug, title))
    return out


def fetch_single(session, url, throttle):
    """1 petición + delay con jitter."""
    try:
        time.sleep(max(0.2, throttle + (time.time() % DELAY_JITTER) - DELAY_JITTER / 2))
        r = get(session, url)
        return r
    except requests.RequestException as e:
        print(f"  [net] {url} -> {e}")
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-req", type=int, default=MAX_REQ_DEFAULT)
    args = ap.parse_args()
    max_req = min(args.max_req, MAX_REQ_DEFAULT)

    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "es-ES,es;q=0.9"})

    conn = sqlite3.connect(DB)
    n_req = 0
    found = {}       # slug -> title (catálogo visto en el índice)
    page_info = []   # (path, status, xs)
    timings = []

    for path in PATHS:
        if n_req >= max_req:
            print(f"[tope] alcanzado ({max_req}); paro la corrida.")
            break
        url = BASE + path
        t0 = time.time()
        r = fetch_single(session, url, DELAY_BASE)
        dt = round(time.time() - t0, 2)
        n_req += 1
        timings.append(dt)
        if r is None:
            page_info.append((path, "NETERR", 0))
            continue
        html = r.text
        items = extract_series(html)
        page_info.append((path, r.status_code, len(items)))
        for slug, title in items:
            found.setdefault(slug, title)
        print(f"  {path} -> HTTP {r.status_code} · {len(html)} bytes · {len(items)} tarjetas "
              f"({dt:.2f}s, {n_req}/{max_req})")
        # Guardar el HTML de la primera página para auditar estructura si falla
        if path == PATHS[0]:
            with open("/tmp/sf_series_index.html", "w", encoding="utf-8") as f:
                f.write(html)
        # Si ya tenemos 5+ nuevas, se puede parar antes de gastar más
        # (el insert se hace al final; aquí solo marcamos volumen)
        if len(found) >= 8:  # margen para que ~5 sean nuevas en la BD
            print("  [ok] volumen suficiente del índice; corto peticiones restantes.")
            break

    # 2) Persistir SOLO lo nuevo (idempotente: no duplica)
    inserted = 0
    for slug, title in found.items():
        cur = conn.execute(
            "INSERT OR IGNORE INTO series (slug, title, url, detected_at) VALUES (?,?,?,?)",
            (slug, title, f"{BASE}/serie/{slug}/", datetime.datetime.now().isoformat(timespec="seconds")),
        )
        inserted += cur.rowcount
    conn.commit()

    total_bd = conn.execute("SELECT COUNT(*) FROM series").fetchone()[0]
    conn.close()

    # 3) Informe para retomar mañana
    now = datetime.datetime.now().isoformat(timespec="seconds")
    lines = [
        "# Spike de descubrimiento — Resultado",
        "",
        f"- **Fecha**: {now}",
        f"- **Peticiones ejecutadas**: {n_req} / {max_req}",
        f"- **Rutas probadas**: {json.dumps(PATHS)}",
        f"- **Páginas** (path, HTTP, nº tarjetas): {page_info}",
        f"- **Series vistas en el índice**: {len(found)}",
        f"- **Series nuevas insertadas en BD**: {inserted}",
        f"- **Total en BD tras la corrida**: {total_bd}",
        f"- **Tiempos por petición (s)**: {timings}",
        "",
        "## Notas",
        "",
        "- Solo se registraron slug/título/url (sin extraer ni tocar el proxy).",
        "- Idempotente: reejecutar no duplica (UNIQUE slug).",
        "- Si la paginación `/page/N/` no dio tarjetas, anotarlo: el índice real",
        "  puede ser otro (géneros `/genero/<slug>/` o A-Z).",
        "",
        "### Series vistas (primeras 25)",
        "",
    ]
    for i, (slug, title) in enumerate(list(found.items())[:25], 1):
        lines.append(f"{i}. `{slug}` — {title}")
    lines.append("")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"[informe] {REPORT}")
    print(f"[resumen] {len(found)} series vistas · {inserted} nuevas en BD · total BD {total_bd}")
    print("[fin] corrida terminada (una sola ejecución, sin reejecución automática).")
    return 0


if __name__ == "__main__":
    sys.exit(main())