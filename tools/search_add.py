#!/usr/bin/env python3
"""
Búsqueda on-demand en Seriesflix (invocada por la API, nunca por la UI directa).

LISTA coincidencias (no caza): busca ?s=<query> y devuelve TODAS las tarjetas
de series (/serie/) con carátula + título + estado en BD. NO valida idioma ni
descubre episodios: eso ocurre al seleccionar (prepare_serie.py).

Estados del job (tabla `jobs`, columna `resultados` JSON):
  buscando       -> "Estamos preparando todo..."
  ok             -> resultados: [{slug,title,image,language|null}]
  sin_resultados -> "No hemos encontrado esa serie en Seriesflix"

Uso: python3 tools/search_add.py "<query>" [--job <uuid>]
"""
import argparse
import datetime
import json
import os
import sqlite3
import sys
import uuid as uuid_mod

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DB = "data/verduflix.db"
MAX_RESULTADOS = 30

from crawl_catalog import extract_cards, get  # noqa: E402


def log(msg: str):
    line = f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    with open("data/search_add.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def job_update(job_id, estado, mensaje=None, resultados=None):
    conn = sqlite3.connect(DB)
    conn.execute(
        "UPDATE jobs SET estado=?, mensaje=COALESCE(?, mensaje), resultados=?, updated_at=? "
        "WHERE id=?",
        (estado, mensaje,
         json.dumps(resultados, ensure_ascii=False) if resultados is not None else None,
         datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), job_id))
    conn.commit()
    conn.close()
    log(f"  job {job_id}: {estado} — {mensaje or ''} ({len(resultados) if resultados else 0} resultados)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("query", help="texto a buscar")
    ap.add_argument("--job", default=None)
    args = ap.parse_args()

    job_id = args.job or str(uuid_mod.uuid4())
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, query TEXT, estado TEXT NOT NULL DEFAULT 'buscando',
        mensaje TEXT, serie_id INTEGER, resultados TEXT, creado_at TEXT, updated_at TEXT)""")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT OR IGNORE INTO jobs (id, query, estado, mensaje, creado_at, updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (job_id, args.query, "buscando", "Estamos preparando todo...", now, now))
    conn.commit()
    conn.close()
    log(f"Job {job_id} para query '{args.query}'")

    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                                     "Chrome/126.0.0.0 Safari/537.36"),
                      "Accept-Language": "es-ES,es;q=0.9"})
    try:
        r = get(s, f"https://seriesflixhd.win/?s={args.query.replace(' ', '+')}")
        cards = extract_cards(r.text)
    except Exception as e:
        log(f"  error búsqueda: {e}")
        job_update(job_id, "error", f"Error buscando en Seriesflix: {e}")
        return 1

    if not cards:
        job_update(job_id, "sin_resultados", "No hemos encontrado esa serie en Seriesflix")
        return 0

    # enriquecer con estado en BD (language si existe)
    conn = sqlite3.connect(DB)
    resultados = []
    for c in cards[:MAX_RESULTADOS]:
        row = conn.execute("SELECT language FROM series WHERE slug=?", (c["slug"],)).fetchone()
        resultados.append({
            "slug": c["slug"],
            "title": c["title"],
            "image": c["image"],
            "language": row[0] if row else None,
        })
    conn.close()
    log(f"  {len(resultados)} coincidencias: {[r['slug'] for r in resultados[:6]]}")
    job_update(job_id, "ok", f"Hemos encontrado {len(resultados)} coincidencias", resultados)
    return 0


if __name__ == "__main__":
    sys.exit(main())