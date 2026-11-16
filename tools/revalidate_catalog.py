#!/usr/bin/env python3
"""
Revalida y categoriza el catálogo Verduflix con el formato Seriesflix-only.

Para cada serie con `language IS NULL` (o sin géneros/cast/director) hace 2
peticiones web amables:
  1. /episodio/<slug>-1x1/  -> selector optns-bx -> idioma
     (castellano > vose[SUBTITULADO] > latino > unknown)
  2. /serie/<slug>/         -> hero TPost A -> géneros, director, cast, año

Actualiza: language, language_checked_at, genres (JSON de nombres, compat UI),
director, actors, year, serie_generos. NO toca image (el cover se actualiza en
el crawl de listados). Las series 'latino'/'unknown' quedan MARCADAS (no se
borran) para no re-validarlas en futuras corridas.

Disciplina anti-ban: serial, delay con jitter, UA navegador, tope --limit,
idempotente (salta las ya validadas), log en data/revalidate.log.

Uso:
  python3 tools/revalidate_catalog.py            # todas las pendientes
  python3 tools/revalidate_catalog.py --limit 3  # solo 3 (prueba)
  python3 tools/revalidate_catalog.py --slugs a b c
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
LOG = "data/revalidate.log"
JITTER_A, JITTER_B = 1.4, 2.6
SPAM_GENEROS = {"series", "peliculas", "pelicula", "estrenos"}

# Prioridad de idioma: castellano gana, luego subtitulado(vose), luego latino.
IDIOMA_PRIORIDAD = {"CASTELLANO": "castellano", "SUBTITULADO": "vose", "LATINO": "latino"}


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


def idiomas_de_episodio(html: str) -> list[str]:
    """Idiomas del selector optns-bx (texto del span dentro del button.bstd)."""
    out = []
    for m in re.finditer(r'<button class="bstd Button">\s*<span>([^<]+)<span>Idioma</span></span>', html):
        t = m.group(1).strip().upper()
        if t not in out:
            out.append(t)
    return out


def hero_tpost(html: str) -> str:
    m = re.search(r'<article class="TPost[ \t]A[^"]*">(.*?)</article>', html, re.DOTALL)
    return m.group(1) if m else ""


def generos_de_serie(html: str) -> list[tuple]:
    """[(slug, texto_limpio)] desde el p.Genre del hero TPost A. Filtra spam."""
    hero = hero_tpost(html)
    m = re.search(r'<p class="Genre">(.*?)</p>', hero, re.DOTALL)
    if not m:
        return []
    out = []
    for sm in re.finditer(r'href="https://seriesflixhd\.win/genero/([\w-]+)/"[^>]*>\s*([^<]+?)\s*<', m.group(1)):
        slug, txt = sm.group(1), sm.group(2)
        if slug in SPAM_GENEROS:
            continue
        txt = re.sub(r"[,\s]+$", "", txt).strip()
        out.append((slug, txt))
    return out


def texto_hero(html: str, clase: str) -> str:
    """Texto del primer <a> dentro de <p class="Director|Cast"> del hero."""
    hero = hero_tpost(html)
    m = re.search(rf'<p class="{clase}">(.*?)</p>', hero, re.DOTALL)
    if not m:
        return ""
    am = re.search(r'<a[^>]*>([^<]+)</a>', m.group(1), re.DOTALL)
    return am.group(1).strip() if am else ""


def cast_de_serie(html: str) -> list[str]:
    hero = hero_tpost(html)
    m = re.search(r'<p class="Cast">(.*?)</p>', hero, re.DOTALL)
    if not m:
        return []
    out = []
    for am in re.finditer(r'<a[^>]*>([^<]+)</a>', m.group(1)):
        t = re.sub(r"[,\s]+$", "", am.group(1)).strip()
        if t:
            out.append(t)
    return out


def year_de_serie(hero: str):
    m = re.search(r'class="Date">\s*(\d{4})\s*<', hero)
    if m:
        return m.group(1)
    for mm in re.finditer(r'(\d{4})<', hero):
        y = int(mm.group(1))
        if 1900 <= y <= 2035:
            return mm.group(1)
    return None


def resolver_generos(conn, pares):
    """pares: [(slug, texto)]. Devuelve (nombres_ui, lista_de_ids_genero)."""
    nombres, ids = [], []
    for slug, txt in pares:
        row = conn.execute("SELECT id, nombre FROM generos WHERE slug=?", (slug,)).fetchone()
        if row:
            gid, nombre = row[0], row[1]
        else:
            # género nuevo no catalogado: lo registramos con el texto de la web
            nombre = txt or slug.replace("-", " ").title()
            cur = conn.execute("INSERT OR IGNORE INTO generos (slug, nombre) VALUES (?,?)", (slug, nombre))
            row = conn.execute("SELECT id, nombre FROM generos WHERE slug=?", (slug,)).fetchone()
            gid, nombre = row[0], row[1]
        if gid not in ids:
            ids.append(gid)
        if nombre not in nombres:
            nombres.append(nombre)
    return nombres, ids


def primer_episodio_url(html: str, slug: str):
    """Primer href /episodio/ cuyo slug base coincida con la serie (evita asumir <slug>-1x1)."""
    for m in re.finditer(r'href="(https://seriesflixhd\.win/episodio/([^"]+))"', html):
        ep_slug = m.group(2)
        if ep_slug.startswith(slug):
            return m.group(1), ep_slug
    return None, None


def temporadas_de_ficha(html: str) -> list:
    """[(numero, url)] desde los enlaces /temporada/<slug>-<N>/ (orden por número)."""
    out = set()
    for m in re.finditer(r'href="(https://seriesflixhd\.win/temporada/([\w-]+)-(\d+)/)"', html):
        out.add((int(m.group(3)), m.group(1)))
    return sorted(out)


def revalidar(slug: str, s, conn) -> str:
    """Procesa una serie. Devuelve 'ok' | 'latino' | 'unknown' | 'error'."""
    # (1) metadata desde la ficha (también da temporadas y, si hay, episodios)
    try:
        r = get(s, f"{BASE}/serie/{slug}/")
        html = r.text
        pares = generos_de_serie(html)
        director = texto_hero(html, "Director")
        cast = cast_de_serie(html)
        hero = hero_tpost(html)
        year = year_de_serie(hero)
        ep_url, ep_slug = primer_episodio_url(html, slug)
        temps = temporadas_de_ficha(html)
    except Exception as e:
        log(f"  [{slug}] error ficha: {e}")
        pares, director, cast, hero, year, ep_url, ep_slug, temps = [], "", [], "", None, None, None, []

    # (2) idioma desde un episodio real:
    #     a) enlace de episodio en la ficha (si existe)
    #     b) primera temporada disponible -> primer episodio
    #     c) fallback <slug>-1x1
    idiomas = []
    if not ep_url and temps:
        try:
            r = get(s, temps[0][1])
            ep_url, ep_slug = primer_episodio_url(r.text, slug)
        except Exception as e:
            log(f"  [{slug}] error temporada {temps[0][0]}: {e}")
    if ep_url:
        try:
            r = get(s, ep_url)
            idiomas = idiomas_de_episodio(r.text)
        except Exception as e:
            log(f"  [{slug}] error episodio {ep_slug}: {e}")
    else:
        try:
            r = get(s, f"{BASE}/episodio/{slug}-1x1/")
            idiomas = idiomas_de_episodio(r.text)
        except Exception as e:
            log(f"  [{slug}] error 1x1 fallback: {e}")

    # Prioridad: castellano > vose(SUBTITULADO) > latino > unknown
    cands = [IDIOMA_PRIORIDAD.get(x, "") for x in idiomas]
    language = ("castellano" if "castellano" in cands
                else ("vose" if "vose" in cands
                      else ("latino" if "latino" in cands else "unknown")))

    nombres, ids = resolver_generos(conn, pares)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    conn.execute("""
        UPDATE series SET
            language=?, language_checked_at=?,
            genres=?, director=?, actors=?, year=COALESCE(?, year)
        WHERE slug=?
    """, (language, now,
          json.dumps(nombres, ensure_ascii=False) if nombres else None,
          director or None,
          json.dumps(cast, ensure_ascii=False) if cast else None,
          year, slug))
    # serie_generos (reemplaza)
    sid = conn.execute("SELECT id FROM series WHERE slug=?", (slug,)).fetchone()[0]
    conn.execute("DELETE FROM serie_generos WHERE serie_id=?", (sid,))
    for gid in ids:
        conn.execute("INSERT OR IGNORE INTO serie_generos (serie_id, genero_id) VALUES (?,?)", (sid, gid))
    conn.commit()
    log(f"  [{slug}] language={language} generos={nombres} director={director or '-'} "
        f"cast={len(cast)} year={year} idiomas={idiomas}")
    return language


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=DB)
    ap.add_argument("--limit", type=int, default=0, help="máx series a procesar (0=todas)")
    ap.add_argument("--slugs", nargs="*", default=[], help="solo estos slugs")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db)
    if args.slugs:
        rows = conn.execute(
            "SELECT slug FROM series WHERE slug IN (%s) ORDER BY id"
            % ",".join("?" * len(args.slugs)), args.slugs).fetchall()
    else:
        rows = conn.execute(
            "SELECT slug FROM series WHERE language IS NULL ORDER BY id").fetchall()
    conn.close()
    slugs = [r[0] for r in rows]
    if args.limit:
        slugs = slugs[:args.limit]
    log(f"Inicio revalidación: {len(slugs)} series pendientes")

    s = requests.Session()
    s.headers.update(HEADERS)
    resumen = {}
    for slug in slugs:
        conn = sqlite3.connect(args.db)
        try:
            lang = revalidar(slug, s, conn)
        finally:
            conn.close()
        resumen[lang] = resumen.get(lang, 0) + 1
        # ritmo: sin tope extra (el get ya hace jitter)

    log(f"FIN revalidación. Resumen: {resumen}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
