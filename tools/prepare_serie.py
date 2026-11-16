#!/usr/bin/env python3
"""
Prepara bajo demanda una serie ya catalogada: valida idioma si falta y
descubre temporadas + episodios si no está completa. Actualiza la tabla `jobs`.

Uso: python3 tools/prepare_serie.py <slug> [--job <uuid>]
"""
import argparse
import datetime
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DB = "data/verduflix.db"

import requests  # noqa: E402
from revalidate_catalog import revalidar  # noqa: E402
from discover_series import run as discover_run  # noqa: E402


def job_update(job_id, estado, mensaje=None, serie_id=None):
    conn = sqlite3.connect(DB)
    conn.execute(
        "UPDATE jobs SET estado=?, mensaje=COALESCE(?, mensaje), serie_id=COALESCE(?, serie_id), "
        "updated_at=? WHERE id=?",
        (estado, mensaje, serie_id,
         datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), job_id))
    conn.commit()
    conn.close()
    print(f"  job {job_id}: {estado} — {mensaje or ''}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("slug")
    ap.add_argument("--job", required=True)
    args = ap.parse_args()

    # asegurar job en la tabla
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, query TEXT, estado TEXT NOT NULL DEFAULT 'buscando',
        mensaje TEXT, serie_id INTEGER, creado_at TEXT, updated_at TEXT)""")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT OR IGNORE INTO jobs (id, query, estado, mensaje, creado_at, updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (args.job, args.slug, "descubriendo", "Preparando temporadas y episodios...", now, now))
    conn.commit()

    row = conn.execute("SELECT id, language, completo FROM series WHERE slug=?", (args.slug,)).fetchone()
    conn.close()
    if not row:
        job_update(args.job, "error", f"Serie no encontrada: {args.slug}")
        return 1
    sid, lang, completo = row

    # validar idioma si falta
    if lang not in ("castellano", "vose"):
        s = requests.Session()
        s.headers.update({"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                         "AppleWebKit/537.36 (KHTML, like Gecko) "
                                         "Chrome/126.0.0.0 Safari/537.36"),
                          "Accept-Language": "es-ES,es;q=0.9"})
        conn = sqlite3.connect(DB)
        try:
            lang = revalidar(args.slug, s, conn)
        finally:
            conn.close()
        if lang not in ("castellano", "vose"):
            job_update(args.job, "descartada",
                       "La serie no está disponible en castellano/vose en Seriesflix", sid)
            return 0

    if not completo:
        job_update(args.job, "descubriendo", "Preparando temporadas y episodios...", sid)
        try:
            discover_run(args.slug, DB)
            conn = sqlite3.connect(DB)
            conn.execute("UPDATE series SET completo=1 WHERE slug=?", (args.slug,))
            conn.commit()
            conn.close()
        except Exception as e:
            job_update(args.job, "error", f"Error preparando episodios: {e}", sid)
            return 1

    job_update(args.job, "ok", "Serie lista", sid)
    print(f"  serie {args.slug} lista (serie_id={sid})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
