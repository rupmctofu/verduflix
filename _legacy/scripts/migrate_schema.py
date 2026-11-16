#!/usr/bin/env python3
"""
Migración de schema para Verduflix (pipeline Seriesflix-only, sin TVmaze).

Añade a `series` las columnas del nuevo formato y crea las tablas de géneros
normalizadas. NO hace peticiones web: solo prepara la BD para que
revalidate_catalog.py la rellene.

Cambios:
  - series: + language, language_checked_at, director, actors, duration_min, completo
  - tabla generos        (slug, nombre, kind, orden)
  - tabla serie_generos  (serie_id, genero_id)

Idempotente (solo añade lo que falta). Genera un backup si no existe ninguno.
Uso: python3 tools/migrate_schema.py [--db data/verduflix.db]
"""
import argparse
import os
import sqlite3
import sys

DB_DEFAULT = "data/verduflix.db"

# Géneros conocidos de Seriesflix (del menú /genero/*/). kind:
#   tematico    -> secciones horizontales de la home
#   productora  -> secciones por plataforma
#   franquicia  -> DC/Marvel
# (los pseudo-géneros 'series'/'peliculas' NO se incluyen: el parser los filtra)
GENEROS = [
    # (slug, nombre, kind, orden)
    ("accion",          "Acción",         "tematico",   1),
    ("aventura",        "Aventura",       "tematico",   2),
    ("animacion",       "Animación",      "tematico",   3),
    ("comedia",         "Comedia",        "tematico",   4),
    ("ciencia-ficcion", "Ciencia ficción", "tematico",  5),
    ("crimen",          "Crimen",         "tematico",   6),
    ("drama",           "Drama",          "tematico",   7),
    ("romance",         "Romance",        "tematico",   8),
    ("suspense",        "Suspense",       "tematico",   9),
    ("terror",          "Terror",         "tematico",  10),
    ("fantasia",        "Fantasía",       "tematico",  11),
    ("netflix",         "Netflix",        "productora", 1),
    ("amazon",          "Amazon",         "productora", 2),
    ("disney",          "Disney",         "productora", 3),
    ("hulu",            "Hulu",           "productora", 4),
    ("fox",             "Fox",            "productora", 5),
    ("hbo",             "HBO",            "productora", 6),
    ("the-cw",          "The CW",         "productora", 7),
    ("usa-network",     "USA Network",    "productora", 8),
    ("dc",              "DC",             "franquicia", 1),
    ("marvel",          "Marvel",         "franquicia", 2),
]

COLUMNAS_SERIES = {
    "language": "TEXT",
    "language_checked_at": "TEXT",
    "director": "TEXT",
    "actors": "TEXT",
    "duration_min": "INTEGER",
    "completo": "INTEGER DEFAULT 0",
}


def col_existe(conn, tabla, col):
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tabla})")]
    return col in cols


def migrate(db_path: str) -> int:
    conn = sqlite3.connect(db_path)
    for col, tipo in COLUMNAS_SERIES.items():
        if not col_existe(conn, "series", col):
            conn.execute(f"ALTER TABLE series ADD COLUMN {col} {tipo}")
            print(f"  + series.{col} ({tipo})")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS generos (
            id    INTEGER PRIMARY KEY AUTOINCREMENT,
            slug  TEXT UNIQUE NOT NULL,
            nombre TEXT NOT NULL,
            kind  TEXT NOT NULL DEFAULT 'tematico',
            orden INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS serie_generos (
            serie_id  INTEGER NOT NULL REFERENCES series(id),
            genero_id INTEGER NOT NULL REFERENCES generos(id),
            PRIMARY KEY (serie_id, genero_id)
        )
    """)

    # Poblar géneros (idempotente)
    n_gen = 0
    for slug, nombre, kind, orden in GENEROS:
        cur = conn.execute(
            "INSERT OR IGNORE INTO generos (slug, nombre, kind, orden) VALUES (?,?,?,?)",
            (slug, nombre, kind, orden))
        n_gen += cur.rowcount

    # Las series con temporadas ya están 'completas' (tienen episodios descubiertos)
    conn.execute("""
        UPDATE series SET completo=1
        WHERE id IN (SELECT DISTINCT serie_id FROM temporadas)
    """)
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM series").fetchone()[0]
    completas = conn.execute("SELECT COUNT(*) FROM series WHERE completo=1").fetchone()[0]
    pend = conn.execute("SELECT COUNT(*) FROM series WHERE language IS NULL").fetchone()[0]
    conn.close()

    print(f"  géneros nuevos insertados: {n_gen}")
    print(f"  series total: {total} | completas(con temporadas): {completas} | language pendiente: {pend}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=DB_DEFAULT)
    args = ap.parse_args()
    # Backup automático si no hay ninguno
    baks = [f for f in os.listdir(os.path.dirname(args.db) or ".") if f.startswith(os.path.basename(args.db) + ".bak-")]
    if not baks:
        import datetime
        bk = f"{args.db}.bak-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        import shutil
        shutil.copy2(args.db, bk)
        print(f"  backup: {bk}")
    return migrate(args.db)


if __name__ == "__main__":
    sys.exit(main())
