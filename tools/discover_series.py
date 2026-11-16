#!/usr/bin/env python3
"""
Autodescubrimiento de catálogo en Seriesflix (sin IA).

Dada la URL de una serie (p. ej. https://seriesflixhd.win/serie/solo-leveling/),
detecta:
  - las temporadas existentes (enlaces /temporada/<slug>-<N>/),
  - los episodios de cada temporada (/episodio/<slug>-<N>x<M>/),
y registra todo en SQLite (por defecto data/verduflix.db).

Uso:
    python3 tools/discover_series.py https://seriesflixhd.win/serie/solo-leveling/
    python3 tools/discover_series.py solo-leveling          # equivale a /serie/solo-leveling/
    python3 tools/discover_series.py <URL> --db data/otra.db
"""

import argparse
import datetime
import re
import sqlite3
import sys

import requests

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Referer": "https://nupload.top/",
    "Origin": "https://nupload.top",
}
BASE = "https://seriesflixhd.win"
DB_DEFAULT = "data/verduflix.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slug        TEXT UNIQUE NOT NULL,
    title       TEXT,
    url         TEXT,
    detected_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS temporadas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    serie_id    INTEGER NOT NULL REFERENCES series(id),
    numero      INTEGER NOT NULL,
    url         TEXT,
    n_episodios INTEGER NOT NULL DEFAULT 0,
    checked_at  TEXT DEFAULT (datetime('now')),
    UNIQUE(serie_id, numero)
);
CREATE TABLE IF NOT EXISTS episodios (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    temporada_id INTEGER NOT NULL REFERENCES temporadas(id),
    numero       INTEGER NOT NULL,
    slug         TEXT NOT NULL,
    url          TEXT NOT NULL,
    m3u8_url     TEXT,
    nseg         INTEGER,
    estado       TEXT NOT NULL DEFAULT 'descubierto',
    extraido_at  TEXT,
    checked_at   TEXT DEFAULT (datetime('now')),
    UNIQUE(temporada_id, numero)
);
CREATE INDEX IF NOT EXISTS idx_episodios_estado ON episodios(estado);
"""


def get(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    if len(r.text) < 2000:
        raise RuntimeError(f"respuesta sospechosamente corta desde {url} (¿Cloudflare?)")
    return r.text


def normalize_slug(arg: str) -> str:
    m = re.search(r"/serie/([^/]+)/?$", arg)
    if m:
        return m.group(1).strip().lower()
    arg = arg.rstrip("/")
    if arg.startswith("http"):
        raise ValueError(f"no parece URL de serie: {arg}")
    return arg.lower()


EP_RE = re.compile(r"/episodio/([a-z0-9-]+)-(\d+)x(\d+)/?$")


def discover_temporadas(serie_slug: str) -> list[dict]:
    """Devuelve [{numero, url, episodios: [(slug, num_ep, url)]}] desde la página de la serie."""
    html = get(f"{BASE}/serie/{serie_slug}/")
    links = sorted(set(re.findall(r'href="([^"]*/temporada/[^"]+)"', html)))
    temps = []
    seen = set()
    for url in links:
        m = re.search(r"/temporada/([a-z0-9-]+)-(\d+)/?$", url)
        if not m or not url.startswith(BASE):
            url = url if url.startswith("http") else BASE + url
            m = re.search(r"/([a-z0-9-]+)-(\d+)/?$", url.rsplit("/temporada/", 1)[-1] if "/temporada/" in url else url)
            continue
        if m.group(1).lower() != serie_slug:
            continue
        num = int(m.group(2))
        if num in seen:
            continue
        seen.add(num)
        temps.append({"numero": num, "url": url, "episodios": None})
    if not temps:
        raise RuntimeError(f"sin enlaces /temporada/<serie>-<N>/ en la página de {serie_slug}")
    return sorted(temps, key=lambda t: t["numero"])


def discover_episodios(temporada_url: str, serie_slug: str, temporada_num: int) -> list[tuple]:
    """[(slug, num_ep, url)] de la página de temporada; valida coherencia 1..max."""
    html = get(temporada_url)
    hrefs = sorted(set(re.findall(r'href="([^"]*/episodio/[^"]+)"', html)))
    eps = []
    for url in hrefs:
        m = EP_RE.search(url)
        if not m:
            continue
        slug, tn, en = m.group(1), int(m.group(2)), int(m.group(3))
        if slug.lower() != serie_slug or tn != temporada_num:
            continue
        eps.append((f"{serie_slug}-{tn}x{en}", en, url))
    eps.sort(key=lambda e: e[1])
    if not eps:
        raise RuntimeError(f"sin episodios en {temporada_url}")
    nums = [e[1] for e in eps]
    max_n = max(nums)
    faltan = [n for n in range(1, max_n + 1) if n not in nums]
    if faltan:
        print(f"  [aviso] temporada {temporada_num}: huecos en episodios {faltan}")
    return eps


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def run(serie_slug: str, db_path: str) -> None:
    print(f"== Descubriendo: {serie_slug} ==")
    conn = init_db(db_path)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    # serie
    cur = conn.execute("SELECT id FROM series WHERE slug=?", (serie_slug,))
    row = cur.fetchone()
    if row:
        serie_id = row[0]
    else:
        cur = conn.execute(
            "INSERT INTO series (slug, url, detected_at) VALUES (?,?,?)",
            (serie_slug, f"{BASE}/serie/{serie_slug}/", now),
        )
        serie_id = cur.lastrowid

    total = 0
    for t in discover_temporadas(serie_slug):
        print(f"  temporada {t['numero']}: {t['url']}")
        eps = discover_episodios(t["url"], serie_slug, t["numero"])
        print(f"    -> {len(eps)} episodios")
        cur = conn.execute(
            "INSERT INTO temporadas (serie_id, numero, url, n_episodios, checked_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(serie_id, numero) DO UPDATE SET "
            "url=excluded.url, n_episodios=excluded.n_episodios, checked_at=excluded.checked_at",
            (serie_id, t["numero"], t["url"], len(eps), now),
        )
        temp_id = cur.lastrowid
        for slug, num_ep, url in eps:
            conn.execute(
                "INSERT INTO episodios (temporada_id, numero, slug, url, estado, checked_at) "
                "VALUES (?,?,?,?, 'desconocido', ?) "
                "ON CONFLICT(temporada_id, numero) DO UPDATE SET slug=excluded.slug, "
                "url=excluded.url, checked_at=excluded.checked_at",
                (temp_id, num_ep, slug, url, now),
            )
        total += len(eps)
    conn.commit()

    print(f"== Resumen: {serie_slug} -> {len(discover_temporadas(serie_slug))} temporadas, "
          f"{total} episodios registrados en {db_path} ==")
    conn.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("serie", help="URL de serie o slug (p. ej. solo-leveling)")
    ap.add_argument("--db", default=DB_DEFAULT, help=f"ruta SQLite (default: {DB_DEFAULT})")
    args = ap.parse_args()
    try:
        run(normalize_slug(args.serie), args.db)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()