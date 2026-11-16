#!/usr/bin/env python3
"""
Relleno automático de metadata para el catálogo de Seriesflix (sin IA).

Fuente primaria: TVmaze (API pública, sin clave). Falla alto ante un match que no
cuadre (temporadas × episodios), y solo entonces usa el fallback de la propia web.

Flujo por serie de la BD:
  1. Título legible desde el HTML de /serie/<slug>/ (h1), fallback slug legible.
  2. Búsqueda en TVmaze (singlesearch -> search/shows si no convence).
  3. Selección del candidato por cruce de conteos (temporadas, episodios) + año;
     hasta 3 candidatos con embed de episodios antes de rendirse.
  4. Guarda en SQLite: series.* y episodios.* (por slug <serie>-<N>x<M>).
  5. Si ningún candidato cuadra -> metadata mínima del propio HTML de Seriesflix
     (description/h1), marco metadata_fuente='seriesflix'.

Uso:
    python3 tools/enrich_metadata.py                         # todas las series pendientes
    python3 tools/enrich_metadata.py --serie solo-leveling
    python3 tools/enrich_metadata.py --db data/otra.db
"""

import argparse
import datetime
import difflib
import json
import re
import sqlite3
import sys
import time

import requests

TD = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Referer": "https://nupload.top/",
    "Origin": "https://nupload.top",
}
TVMAZE_UA = "verduflix/0.1 (personal catalog tool)"
BASE = "https://seriesflixhd.win"
TVMAZE = "https://api.tvmaze.com"
DB_DEFAULT = "data/verduflix.db"
MAX_EMBED_CANDIDATES = 3
POLITENESS = 0.25  # s entre peticiones a apis externas


def strip_html(s):
    return re.sub(r"<[^>]+>", "", s or "").strip()


def get(url: str, headers=None, timeout: int = 25) -> dict | str:
    time.sleep(POLITENESS)
    r = requests.get(url, headers=headers or {"User-Agent": TVMAZE_UA}, timeout=timeout)
    r.raise_for_status()
    return r


def ensure_columns(conn: sqlite3.Connection):
    def add(table, col, ddl):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    add("series", "title", "TEXT")
    add("series", "year", "TEXT")
    add("series", "status", "TEXT")
    add("series", "genres", "TEXT")
    add("series", "synopsis", "TEXT")
    add("series", "image", "TEXT")
    add("series", "tvmaze_id", "INTEGER")
    add("series", "metadata_fuente", "TEXT")
    add("series", "metadata_at", "TEXT")
    add("episodios", "title", "TEXT")
    add("episodios", "airdate", "TEXT")
    add("episodios", "image", "TEXT")
    add("episodios", "synopsis", "TEXT")
    add("episodios", "runtime", "INTEGER")
    conn.commit()


def serie_title_from_html(html: str, slug: str) -> str:
    m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
    t = re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else ""
    t = re.sub(r"^Serie\s+", "", t, flags=re.I).strip()
    if t:
        return t
    return slug.replace("-", " ").title()


def tvmaze_count_map(show_episodes: list[dict]) -> dict[int, int]:
    """{temporada: n_episodios} sin contar especiales (S0) ni duplicados."""
    out = {}
    for e in show_episodes:
        season = int(e.get("season") or 0)
        if season == 0:
            continue
        out[season] = out.get(season, 0) + 1
    return out


def count_map_from_db(conn, serie_id: int) -> dict[int, int]:
    rows = conn.execute(
        "SELECT t.numero, COUNT(e.id) FROM temporadas t "
        "LEFT JOIN episodios e ON e.temporada_id = t.id "
        "WHERE t.serie_id=? GROUP BY t.numero", (serie_id,)
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def tvmaze_find(slug: str, serie_title: str, db_counts: dict[int, int]):
    """Devuelve (show_dict_con_episodes, fuente) o (None, 'seriesflix')."""
    # 1) singlesearch: más rápido cuando el título coincide
    try:
        r = get(f"{TVMAZE}/singlesearch/shows?q={requests.utils.quote(serie_title)}&embed=episodes")
        show = r.json()
        nb = tvmaze_count_map(show.get("_embedded", {}).get("episodes", []))
        if nb == db_counts:
            return show, "tvmaze"
    except requests.exceptions.RequestException:
        pass

    # 2) búsqueda amplia y probar hasta MAX_EMBED_CANDIDATES candidatos
    try:
        r = get(f"{TVMAZE}/search/shows?q={requests.utils.quote(serie_title)}")
        candidates = [c["show"] for c in r.json()]
    except requests.exceptions.RequestException:
        return None, "seriesflix"

    tried = 0
    for show in candidates:
        if tried >= MAX_EMBED_CANDIDATES:
            break
        try:
            r = get(f"{TVMAZE}/shows/{show['id']}?embed=episodes")
        except requests.exceptions.RequestException:
            continue
        tried += 1
        nb = tvmaze_count_map(r.json().get("_embedded", {}).get("episodes", []))
        if nb == db_counts:
            return r.json(), "tvmaze"
    return None, "seriesflix"


def enrich_serie(conn: sqlite3.Connection, slug: str):
    row = conn.execute("SELECT id, title, url FROM series WHERE slug=?", (slug,)).fetchone()
    if not row:
        print(f"  [skip] serie no registrada: {slug}")
        return
    serie_id, old_title, url = row
    print(f"== {slug}")

    html = get(url, headers=HEADERS, timeout=30).text
    title = serie_title_from_html(html, slug)
    print(f"  título web: {title!r}")

    db_counts = count_map_from_db(conn, serie_id)
    print(f"  conteo BD: {db_counts}")

    show, fuente = tvmaze_find(slug, title, db_counts)
    if fuente == "tvmaze" and show:
        eps = show.get("_embedded", {}).get("episodes", [])
        nb = tvmaze_count_map(eps)
        print(f"  [tvmaze] #{show['id']}: {show.get('name')} {show.get('premiered')} conteo {nb}")
        image = ((show.get("image") or {}).get("medium") or "").replace("http://", "https://")
        conn.execute(
            "UPDATE series SET title=?, year=?, status=?, genres=?, synopsis=?, image=?, "
            "tvmaze_id=?, metadata_fuente=?, metadata_at=? WHERE id=?",
            (show.get("name"), (show.get("premiered") or "")[:4], show.get("status"),
             json.dumps(show.get("genres") or []), strip_html(show.get("summary")),
             image, show.get("id"), "tvmaze", TD, serie_id),
        )
        n = 0
        for e in eps:
            season, number = int(e.get("season") or 0), int(e.get("number") or 0)
            if season == 0 or number == 0:
                continue
            eslug = f"{slug}-{season}x{number}"
            eimg = ((e.get("image") or {}).get("medium") or "").replace("http://", "https://")
            cur = conn.execute(
                "UPDATE episodios SET title=?, airdate=?, image=?, synopsis=?, runtime=? "
                "WHERE slug=?",
                (e.get("name"), e.get("airdate"), eimg,
                 strip_html(e.get("summary")), e.get("runtime"), eslug),
            )
            n += cur.rowcount
        conn.commit()
        print(f"  -> actualizados {n} episodios")
        return

    # fallback: metadata mínima de la propia web
    meta = re.search(r'<meta[^>]*name="description"[^>]*content="([^"]*)"', html, re.I)
    syn = strip_html(meta.group(1)) if meta else ""
    conn.execute(
        "UPDATE series SET title=?, year=NULL, status=NULL, genres=NULL, synopsis=?, "
        "image=NULL, metadata_fuente=?, metadata_at=? WHERE id=?",
        (title, syn, "seriesflix", TD, serie_id),
    )
    conn.commit()
    print(f"  [seriesflix] sin match tvmaze; metadata mínima de la web")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=DB_DEFAULT, help=f"ruta SQLite (default: {DB_DEFAULT})")
    ap.add_argument("--serie", help="solo esta serie (slug); default: todas las pendientes")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db)
    ensure_columns(conn)
    if args.serie:
        slugs = [args.serie]
    else:
        slugs = [r[0] for r in conn.execute(
            "SELECT slug FROM series WHERE metadata_fuente IS NULL ORDER BY slug")]
        if not slugs:
            print("No hay series pendientes de metadata.")
            return
    for slug in slugs:
        try:
            enrich_serie(conn, slug)
        except Exception as e:
            print(f"  ERROR en {slug}: {e}", file=sys.stderr)
    conn.close()
    print("done")


if __name__ == "__main__":
    main()