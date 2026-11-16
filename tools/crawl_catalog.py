#!/usr/bin/env python3
"""
Crawl periódico del catálogo Verduflix (Seriesflix-only, sin IA).

Hace pocas peticiones amables:
  - GET /                          -> Top 10, "Ver Series Online" (recientes), widgets
                                       (Series más vistas / Recién agregado)
  - GET /genero/<slug>/            -> 1 página por género (default: los 10 temáticos)

Por cada tarjeta TPostMv extrae: slug, título, cover (póster data-src), año,
duración y géneros, y la registra en BD (INSERT OR IGNORE) o actualiza su
cover/año si mejora. Registra los géneros de cada tarjeta en serie_generos.

NO valida idiomas ni descubre temporadas aquí: las series nuevas quedan con
language=NULL y completo=0; revalidate_catalog.py valida idioma+metadata
completa, y discover_series.py / la API bajo demanda descubren temporadas.

Secciones (Top 10 / más vistas / recién agregado) se guardan en la tabla
`secciones` como JSON de slugs ordenados.

Disciplina anti-ban: serial, delay jitter, UA navegador, --limit, idempotente,
log en data/crawl.log. Uso:
  python3 tools/crawl_catalog.py                      # home + 10 temáticos × 1 pág
  python3 tools/crawl_catalog.py --generos accion terror
  python3 tools/crawl_catalog.py --paginas 2          # 2 páginas por género
"""
import argparse
import datetime
import json
import random
import re
import sqlite3
import sys
import time

import requests

BASE = "https://seriesflixhd.win"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept-Language": "es-ES,es;q=0.9"}
DB = "data/verduflix.db"
LOG = "data/crawl.log"
JITTER_A, JITTER_B = 1.4, 2.6
SPAM_GENEROS = {"series", "peliculas", "pelicula", "estrenos"}

GENEROS_TEMATICOS = ["accion", "aventura", "animacion", "comedia",
                     "ciencia-ficcion", "crimen", "drama", "romance",
                     "suspense", "terror", "fantasia"]


def log(msg: str):
    line = f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def get(s, url):
    time.sleep(JITTER_A + random.random() * (JITTER_B - JITTER_A))
    r = s.get(url, timeout=25)
    r.raise_for_status()
    return r


def norm_img(src):
    if not src:
        return None
    src = src.strip().strip('"')
    if src.startswith("//"):
        src = "https:" + src
    return src or None


def parse_tarjeta_titulo(t):
    """Título legible (strip, quita comas finales)."""
    return re.sub(r"[,\s]+$", "", t).strip()


def extract_cards(html):
    """Tarjetas TPostMv (listados/home/recientes). Devuelve lista de dicts
    {slug, title, image, year, duration, generos:[(slug,texto)]}."""
    items = []
    seen = set()
    for block in re.split(r'<li class="TPostMv', html)[1:]:
        m = re.search(r'href="(?:https://seriesflixhd\.win)?(/serie/([\w-]+)/)"', block)
        if not m:
            continue
        slug = m.group(2)
        if slug in seen:
            continue
        seen.add(slug)
        tm = re.search(r'<h2 class="Title">([^<]+)</h2>', block)
        title = parse_tarjeta_titulo(tm.group(1)) if tm else slug.replace("-", " ").title()
        im = re.search(r'<img[^>]*class="[^"]*imglazy[^"]*"[^>]*(?:data-src|src)="([^"]+)"', block)
        image = norm_img(im.group(1)) if im else None
        y = re.search(r'class="Qlty Yr">(\d{4})<', block)
        year = y.group(1) if y else None
        d = re.search(r'class="Time">([^<]+)<', block)
        duration = d.group(1).strip() if d else None
        generos = []
        gm = re.search(r'<p class="Genre">(.*?)</p>', block, re.DOTALL)
        if gm:
            for sm in re.finditer(r'href="https://seriesflixhd\.win/genero/([\w-]+)/"[^>]*>\s*([^<]+?)\s*<', gm.group(1)):
                if sm.group(1) not in SPAM_GENEROS:
                    generos.append((sm.group(1), parse_tarjeta_titulo(sm.group(2))))
        items.append({"slug": slug, "title": title, "image": image, "year": year,
                      "duration": duration, "generos": generos})
    return items


def extract_top10(html):
    """Slider hometop10: [(posicion, slug)] orden real."""
    out = []
    for m in re.finditer(
            r'<li class="mvnew">\s*<div class="topza">(\d+)</div>\s*'
            r'<a href="https://seriesflixhd\.win/serie/([\w-]+)/"',
            html):
        out.append((int(m.group(1)), m.group(2)))
    return out


def extract_widgets(html):
    """Widgets sidebar: {titulo_widget: [slug,...]} (Series más vistas, Recién agregado...)."""
    out = {}
    for wm in re.finditer(r'<div class="Wdgt widget_postlist"><div class="Title">([^<]+)</div>(.*?)</div>\s*</div>', html, re.DOTALL):
        nombre = wm.group(1).strip()
        slugs = re.findall(r'href="https://seriesflixhd\.win/serie/([\w-]+)/"', wm.group(2))
        if slugs and nombre not in out:
            out[nombre] = slugs
    return out


def duration_min(dur):
    if not dur:
        return None
    dur = dur.strip()
    if dur == "0min":
        return None
    mm = re.match(r"(?:(\d+)h\s*)?(\d+)min", dur)
    if mm:
        return int(mm.group(1) or 0) * 60 + int(mm.group(2))
    return None


def registrar_generos(conn, sid, pares):
    """pares: [(slug,texto)] -> serie_generos + devuelve nombres para genres JSON."""
    nombres, ids = [], []
    for slug, txt in pares:
        row = conn.execute("SELECT id, nombre FROM generos WHERE slug=?", (slug,)).fetchone()
        if row:
            gid, nombre = row[0], row[1]
        else:
            nombre = txt or slug.replace("-", " ").title()
            cur = conn.execute("INSERT OR IGNORE INTO generos (slug, nombre) VALUES (?,?)", (slug, nombre))
            conn.commit()
            row = conn.execute("SELECT id, nombre FROM generos WHERE slug=?", (slug,)).fetchone()
            gid, nombre = row[0], row[1]
        if gid not in ids:
            ids.append(gid)
        if nombre not in nombres:
            nombres.append(nombre)
    if ids:
        conn.executemany("INSERT OR IGNORE INTO serie_generos (serie_id, genero_id) VALUES (?,?)",
                         [(sid, g) for g in ids])
    return nombres


def guardar_serie(conn, card):
    """INSERT OR IGNORE; si existe, actualiza image/year si mejoran. Devuelve (nuevo: bool, sid)."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    row = conn.execute("SELECT id, image, year FROM series WHERE slug=?", (card["slug"],)).fetchone()
    if row:
        sid, cur_img, cur_year = row
        updates = []
        if card["image"] and not (cur_img and cur_img.startswith("https://s.seriesflixhd.win/p/v2/w0")):
            updates.append(("image", card["image"]))
        if card["year"] and not cur_year:
            updates.append(("year", card["year"]))
        for col, val in updates:
            conn.execute(f"UPDATE series SET {col}=? WHERE id=?", (val, sid))
        return False, sid
    cur = conn.execute(
        "INSERT INTO series (slug, title, url, year, image, metadata_fuente, detected_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (card["slug"], card["title"], f"{BASE}/serie/{card['slug']}/",
         card["year"], card["image"], "seriesflix", now))
    conn.commit()
    return True, cur.lastrowid


def guardar_seccion(conn, slug, nombre, items):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO secciones (slug, nombre, items, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(slug) DO UPDATE SET items=excluded.items, updated_at=excluded.updated_at, "
        "nombre=excluded.nombre",
        (slug, nombre, json.dumps(items, ensure_ascii=False), now))
    conn.commit()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=DB)
    ap.add_argument("--generos", nargs="*", default=None,
                    help="géneros a crawlear (default: temáticos, 1 página)")
    ap.add_argument("--paginas", type=int, default=1)
    ap.add_argument("--sin-home", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db)
    conn.execute("""CREATE TABLE IF NOT EXISTS secciones (
        id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL,
        nombre TEXT, items TEXT NOT NULL DEFAULT '[]', updated_at TEXT)""")
    conn.commit()
    conn.close()

    generos = args.generos or GENEROS_TEMATICOS
    s = requests.Session()
    s.headers.update(HEADERS)
    nuevas = 0
    vistas = 0

    # --- home -------------------------------------------------------------
    if not args.sin_home:
        try:
            r = get(s, BASE + "/")
            html = r.text
            vistas += 1
            top10 = extract_top10(html)
            if top10:
                slugs_top = [slug for _, slug in sorted(top10)]
                guardar_seccion(conn := sqlite3.connect(args.db), "top10", "Top 10 hoy",
                                slugs_top)
                conn.close()
                log(f"  Top 10: {len(slugs_top)} series -> seccion top10")
            for nombre_w, slugs_w in extract_widgets(html).items():
                slug_key = "mas-vistas" if "vistas" in nombre_w.lower() else "recien-agregado"
                guardar_seccion(conn := sqlite3.connect(args.db), slug_key, nombre_w, slugs_w)
                conn.close()
                log(f"  widget '{nombre_w}': {len(slugs_w)} series -> seccion {slug_key}")
            conn = sqlite3.connect(args.db)
            for card in extract_cards(html):
                nuevo, sid = guardar_serie(conn, card)
                if card["generos"]:
                    nombres = registrar_generos(conn, sid, card["generos"])
                    if nombres:
                        conn.execute("UPDATE series SET genres=? WHERE id=?",
                                     (json.dumps(nombres, ensure_ascii=False), sid))
                conn.commit()
                if nuevo:
                    nuevas += 1
                    log(f"  [nueva] {card['slug']} — {card['title']}")
            conn.close()
            log(f"  home: {len(extract_cards(html))} tarjetas en 'Ver Series Online'")
        except Exception as e:
            log(f"  ERROR home: {e}")

    # --- géneros ----------------------------------------------------------
    for g in generos:
        por_pagina = []
        try:
            for p in range(1, args.paginas + 1):
                url = f"{BASE}/genero/{g}/"
                if p > 1:
                    url = f"{BASE}/genero/{g}/page/{p}"
                r = get(s, url)
                vistas += 1
                html = r.text
                cards = extract_cards(html)
                por_pagina += cards
            conn = sqlite3.connect(args.db)
            for card in por_pagina:
                nuevo, sid = guardar_serie(conn, card)
                # además del p.Genre de la tarjeta, registrar el género en que aparece
                row = conn.execute("SELECT id FROM generos WHERE slug=?", (g,)).fetchone()
                if row:
                    conn.execute("INSERT OR IGNORE INTO serie_generos VALUES (?,?)", (sid, row[0]))
                if card["generos"]:
                    nombres = registrar_generos(conn, sid, card["generos"])
                    if nombres:
                        conn.execute("UPDATE series SET genres=? WHERE id=?",
                                     (json.dumps(nombres, ensure_ascii=False), sid))
                conn.commit()
                if nuevo:
                    nuevas += 1
                    log(f"  [nueva/{g}] {card['slug']} — {card['title']}")
            conn.close()
            log(f"  /genero/{g}: {len(por_pagina)} tarjetas")
        except Exception as e:
            log(f"  ERROR genero {g}: {e}")

    total = conn = sqlite3.connect(args.db)
    n_total = conn.execute("SELECT COUNT(*) FROM series").fetchone()[0]
    pend = conn.execute("SELECT COUNT(*) FROM series WHERE language IS NULL").fetchone()[0]
    conn.close()
    log(f"FIN crawl: {vistas} vistas web · {nuevas} series nuevas insertadas · "
        f"total BD {n_total} · pendientes de idioma {pend}")
    return 0


if __name__ == "__main__":
    sys.exit(main())