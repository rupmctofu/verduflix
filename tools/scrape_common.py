#!/usr/bin/env python3
"""Piezas compartidas de los adaptadores de scraping (seriesflix y pelisflix).

Los dos sitios son el mismo theme: tarjetas `li.TPostMv` con el año y la
carátula, tablas `td.MvTbTtl` con los episodios y fichas cuyo `data-url` lleva a
nupload. Lo único que cambia es la base, la variable de entorno del mirror y qué
tipos de tarjeta existen (pelisflix tiene además `/pelicula/`).

Este módulo no conoce a los adaptadores: cada uno le pasa su `Site`. Los
adaptadores conservan sus funciones públicas (`search`, `seasons`, `episodes`,
`stream`, `audios`, `_get`, `parse_*`) como envoltorios finos, para que el
contrato que consume `framextv_dl` y los tests no cambie.

Un mirror muerto se reporta con la URL, el host y la variable de entorno que
permite apuntar a otro; nunca se cae a un dominio alternativo.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from urllib.parse import quote_plus, urlparse

import extract_episode
import framextv_dl as dl

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
TIMEOUT = 30
ATTEMPTS = 3
RETRY_DELAY = 1.5
# Presupuesto de tiempo para resolver UNA ficha, reintentos incluidos. Sin él,
# los 3 intentos de aquí se multiplicaban por los 6 del extractor, fuente tras
# fuente: minutos de reloj y decenas de peticiones antes de rendirse.
RESOLVE_DEADLINE = 120.0


@dataclass(frozen=True)
class Site:
    """Lo que distingue a un mirror del otro; todo lo demás es común."""

    name: str
    env_var: str
    default_base: str
    # Tipo de tarjeta -> patrón del enlace. La película y la serie comparten
    # título y slug, así que el tipo forma parte de la identidad de la tarjeta.
    card_types: tuple[tuple[str, re.Pattern], ...]


# ------------------------------------------------------------------- transporte


def base_url(site: Site) -> str:
    """Base efectiva (permite cambiar de mirror sin tocar el código)."""
    return (os.environ.get(site.env_var) or site.default_base).rstrip("/")


def headers(site: Site) -> dict:
    return {
        "User-Agent": UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Referer": base_url(site) + "/",
    }


def host(url: str) -> str:
    """Host de una URL, para que un mirror muerto se nombre en el error."""
    return urlparse(url).netloc or url


def http_get(url: str, **kwargs):
    """Puerta HTTP del scraper: la sesión compartida del pipeline."""
    return dl._http_get(url, **kwargs)


def get(site: Site, url: str) -> str:
    """GET del HTML con reintentos; si la base está muerta, el error la nombra.

    Un mirror retirado (DNS muerto, 403/404/5xx o página vacía) agota los
    reintentos y se reporta con la URL, el host y la variable de entorno que
    permite apuntar a otro mirror.
    """
    last: Exception | None = None
    status: int | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = http_get(url, headers=headers(site), timeout=TIMEOUT)
            status = r.status_code
            r.raise_for_status()
            html = r.text
            if len(html) < 2000:
                raise RuntimeError(f"HTML sospechosamente corto ({len(html)} B)")
            return html
        except Exception as exc:
            last = exc
            if attempt < ATTEMPTS:
                time.sleep(RETRY_DELAY * attempt)
    detail = f"HTTP {status}" if status and status != 200 else type(last).__name__
    raise dl.FrameXError(
        f"{site.name}: el host {host(url)} falló (no resuelve o responde raro): "
        f"{url} tras {ATTEMPTS} intentos -> {detail}: {last}. "
        f"Si el dominio rotó, apunta {site.env_var} a un mirror vivo."
    )


# ------------------------------------------------------------------------ parseo


_CARD_RE = re.compile(r'<li class="TPostMv', re.I)
_TITLE_RE = re.compile(r'<h2 class="Title">([^<]+)</h2>', re.I)
_YEAR_RES = [
    re.compile(r'class="Qlty Yr">\s*(\d{4})', re.I),
    re.compile(r'class="Yr">\s*(\d{4})', re.I),
    re.compile(r'class="Date">\s*(\d{4})', re.I),
]
_TITLE_YEAR_RE = re.compile(r"^(.*?)\s*\((\d{4})\)\s*$")
_IMG_DATA_SRC_RE = re.compile(r'<img[^>]+?\bdata-src="([^"]+)"', re.I)
_IMG_SRC_RE = re.compile(r'<img[^>]+?\bsrc="([^"]+)"', re.I)
_TEMPORADA_RE = re.compile(r'href="([^"]*?/temporada/([\w-]+)-(\d+)/?)"', re.I)
_EPISODE_ROW_RE = re.compile(
    r'<td class="MvTbTtl">\s*<a href="([^"]*?/episodio/[^"]+?)"[^>]*>(.*?)</a>',
    re.S | re.I,
)
_EPISODE_URL_RE = re.compile(r"/([\w-]+?)-(\d+)x(\d+)/?$", re.I)


def clean_title(text: str) -> str:
    return re.sub(r"[,\s]+$", "", re.sub(r"<[^>]+>", " ", text or "")).strip()


def year_of(block: str, title: str) -> str | None:
    for year_re in _YEAR_RES:
        m = year_re.search(block)
        if m:
            return m.group(1)
    m = _TITLE_YEAR_RE.match(title)
    return m.group(2) if m else None


def poster_of(site: Site, block: str) -> str | None:
    """Carátula de la tarjeta; las URLs de la web vienen como `//host/...`."""
    m = _IMG_DATA_SRC_RE.search(block) or _IMG_SRC_RE.search(block)
    if not m:
        return None
    src = (m.group(1) or "").strip()
    if not src:
        return None
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return base_url(site) + src
    return src


def parse_cards(site: Site, html: str) -> list[dl.Item]:
    """Tarjetas de búsqueda/listado (`li.TPostMv`) -> Items del `Site`."""
    items: list[dl.Item] = []
    seen: set[tuple[str, str]] = set()
    for block in _CARD_RE.split(html)[1:]:
        kind = slug = None
        for card_kind, href_re in site.card_types:
            m = href_re.search(block)
            if m:
                kind, slug = card_kind, m.group(1).lower()
                break
        if kind is None:
            continue
        if (kind, slug) in seen:
            continue
        seen.add((kind, slug))
        tm = _TITLE_RE.search(block)
        raw_title = tm.group(1) if tm else ""
        title = clean_title(raw_title) if tm else slug.replace("-", " ").title()
        title_year = _TITLE_YEAR_RE.match(title)
        if title_year:
            title = title_year.group(1).strip()
        items.append(
            dl.Item(
                id=slug,
                title=title,
                type=kind,
                year=year_of(block, raw_title or title),
                poster=poster_of(site, block),
            )
        )
    return items


def parse_seasons(html: str, slug: str | None = None) -> list[int]:
    """Números de temporada desde la página de la serie.

    Se prefiere el slug pedido (la página trae enlaces de series relacionadas);
    si ninguno coincide se aceptan todos, porque los mirrors a veces cambian el
    slug de la temporada sin avisar.
    """
    found: list[tuple[str, int]] = []
    for _url, temp_slug, num in _TEMPORADA_RE.findall(html):
        if int(num) <= 0:
            continue
        found.append((temp_slug.lower(), int(num)))
    if slug:
        own = [n for s, n in found if s == slug.lower()]
        if own:
            found = [(slug.lower(), n) for n in own]
    return sorted({n for _s, n in found})


def parse_episodes(html: str, season: int) -> list[dl.Episode]:
    """Filas `td.MvTbTtl` de la tabla de temporada -> episodios con nombre."""
    rows: list[dl.Episode] = []
    seen: set[int] = set()
    for url, raw_name in _EPISODE_ROW_RE.findall(html):
        m = _EPISODE_URL_RE.search(url.rstrip("/") + "/")
        if not m:
            continue
        _slug, url_season, number = m.group(1), int(m.group(2)), int(m.group(3))
        if season and url_season != season:
            continue
        if number in seen:
            continue
        seen.add(number)
        rows.append(dl.Episode(number=number, name=clean_title(raw_name)))
    return sorted(rows, key=lambda e: e.number)


# --------------------------------------------------------------------- interfaz


def fetch_html(site: Site, url: str, fetch=None) -> str:
    """HTML de `url` con la política de reintentos del módulo.

    `fetch` permite que el adaptador preste su propio `_get` (es la costura que
    los tests parchean); sin él se usa el `get` de aquí.
    """
    if fetch is None:
        return get(site, url)
    return fetch(url)


def movie_url(site: Site, slug: str, base: str | None = None) -> str:
    return f"{(base or base_url(site)).rstrip('/')}/pelicula/{slug}/"


def serie_url(site: Site, slug: str, base: str | None = None) -> str:
    return f"{(base or base_url(site)).rstrip('/')}/serie/{slug}/"


def episode_url(site: Site, slug: str, season: int, episode: int, base: str | None = None) -> str:
    return f"{(base or base_url(site)).rstrip('/')}/episodio/{slug}-{season}x{episode}/"


def search(site: Site, term: str, fetch=None) -> list[dl.Item]:
    return parse_cards(site, fetch_html(site, f"{base_url(site)}/?s={quote_plus(term.strip())}", fetch))


def seasons(site: Site, slug: str, fetch=None) -> list[int]:
    nums = parse_seasons(fetch_html(site, serie_url(site, slug), fetch), slug)
    if not nums:
        raise dl.FrameXError(f"{site.name}: sin temporadas para {slug!r} (¿slug inválido?)")
    return nums


def episodes(site: Site, slug: str, season: int, fetch=None) -> list[dl.Episode]:
    html = fetch_html(site, f"{base_url(site)}/temporada/{slug}-{season}/", fetch)
    eps = parse_episodes(html, season)
    if not eps:
        raise dl.FrameXError(
            f"{site.name}: la temporada {season} de {slug!r} no tiene episodios"
        )
    return eps


def audios_of(site: Site, url: str, fetch=None) -> list[dict]:
    """Etiquetas de audio de una ficha, sin resolver ni descargar nada."""
    return extract_episode.scan_audios(fetch_html(site, url, fetch))


def extract(url: str, on_step=None, deadline: float | None = None):
    """Costura del extractor: los tests la parchean aquí."""
    return extract_episode.extract(url, on_step=on_step, deadline=deadline)


def resolve_stream(site: Site, url: str, on_step=None,
                   deadline: float | None = None) -> tuple[dl.Source, list]:
    """Resuelve el m3u8 de una ficha, con el reintento propio del CDN.

    `deadline` es el instante (monotónico) en que se acaba el presupuesto de la
    resolución completa; por defecto `RESOLVE_DEADLINE` segundos desde ahora.
    """
    if deadline is None:
        deadline = time.monotonic() + RESOLVE_DEADLINE
    last: Exception | None = None
    attempt = 0
    started = 0  # intentos que de verdad llegaron a pedir algo
    budget_hit = False
    for attempt in range(1, ATTEMPTS + 1):
        # No se entra en un intento nuevo con el presupuesto ya gastado: el
        # extractor tiene su propia primera petición sin comprobar y se pasaría
        # del límite anunciado.
        if deadline - time.monotonic() <= 0:
            budget_hit = True
            break
        attempt = started = started + 1
        try:
            m3u8, _nseg, audio = extract(url, on_step=on_step, deadline=deadline)
            # El CDN corta la playlist y los segmentos con "File deleted by DMCA
            # request" si la petición no lleva el Referer de nupload.
            return dl.Source(
                url=m3u8, quality="", server=audio or "", headers=dict(extract_episode.HEADERS)
            ), []
        except Exception as exc:
            # El CDN devuelve de vez en cuando la página "File deleted by DMCA
            # request": es transitoria y el siguiente intento suele resolver.
            last = exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                budget_hit = True
                break
            if attempt >= ATTEMPTS:
                break
            time.sleep(min(RETRY_DELAY * attempt, remaining))
    if budget_hit:
        if not started:
            raise dl.FrameXError(
                f"{site.name}: presupuesto de resolución agotado antes de intentar {url}"
            )
        raise dl.FrameXError(
            f"{site.name}: presupuesto de resolución agotado para {url} "
            f"tras {started} intento(s): {last}"
        )
    # Fallo normal de la fuente: el mensaje de siempre, que dice qué pasó.
    raise dl.FrameXError(f"{site.name}: sin fuente para {url}: {last}")
