#!/usr/bin/env python3
"""Adaptador pelisflix (pelisflix1.guru) para el pipeline de descargas.

Contrato (el mismo que consume `framextv_dl`):

    search(term)                            -> list[framextv_dl.Item]
    seasons(slug)                           -> list[int]
    episodes(slug, season)                  -> list[framextv_dl.Episode]
    stream(item, season=None, episode=None) -> (framextv_dl.Source, [])

pelisflix no expone API JSON: todo es HTML scrapeado con regex. Es la misma
familia de theme que seriesflix (`li.TPostMv`, `td.MvTbTtl`, `nupload`), así que
reutiliza la misma cadena de extracción ya validada:

  cine:      1. GET /?s=<termino>          -> tarjetas `li.TPostMv`
             2. GET /pelicula/<slug>/      -> data-url -> nupload -> sesz -> m3u8
  series:    1. GET /?s=<termino>          -> tarjetas `li.TPostMv`
             2. GET /serie/<slug>/          -> /temporada/<slug>-N/
             3. GET /temporada/<slug>-N/    -> /episodio/<slug>-NxM/
             4. GET /episodio/<slug>-NxM/   -> data-url -> nupload -> sesz -> m3u8

Los enlaces mezclan rutas relativas y absolutas: todo se resuelve contra la base
configurada. Si el mirror muere, `search` falla con un error que nombra URL y
host, nunca con un dominio alternativo.

Variables de entorno:
    VERDUFLIX_PELISFLIX_BASE   base del sitio (default: https://pelisflix1.guru)
"""

from __future__ import annotations

import os
import re
import time
from urllib.parse import quote_plus, urlparse

import requests

import extract_episode
import framextv_dl as dl

DEFAULT_BASE = "https://pelisflix1.guru"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
TIMEOUT = 30
ATTEMPTS = 3
RETRY_DELAY = 1.5


def base_url() -> str:
    """Base efectiva (permite cambiar de mirror sin tocar el código)."""
    return (os.environ.get("VERDUFLIX_PELISFLIX_BASE") or DEFAULT_BASE).rstrip("/")


BASE = base_url()


def _headers() -> dict:
    return {
        "User-Agent": UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Referer": base_url() + "/",
    }


def _host(url: str) -> str:
    """Host de una URL, para que un mirror muerto se nombre en el error."""
    return urlparse(url).netloc or url


def _get(url: str) -> str:
    """GET del HTML con reintentos; si la base está muerta, el error la nombra.

    Un mirror retirado (DNS muerto, 403/404/5xx o página vacía) agota los
    reintentos y se reporta con la URL, el host y la variable de entorno que
    permite apuntar a otro mirror; nunca se cae a un dominio alternativo.
    """
    last: Exception | None = None
    status: int | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = requests.get(url, headers=_headers(), timeout=TIMEOUT)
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
        f"pelisflix: el host {_host(url)} falló (no resuelve o responde raro): "
        f"{url} tras {ATTEMPTS} intentos -> {detail}: {last}. "
        f"Si el dominio rotó, apunta VERDUFLIX_PELISFLIX_BASE a un mirror vivo."
    )


# ---------------------------------------------------------------------- parseo


_CARD_RE = re.compile(r'<li class="TPostMv', re.I)
# El mismo título puede existir como película y como serie: el tipo forma parte
# de la identidad de la tarjeta en `parse_cards`.
_CARD_HREF_RES = [
    ("tv", re.compile(r'href="(?:https?://[^/]+)?/serie/([\w-]+)/"', re.I)),
    ("movie", re.compile(r'href="(?:https?://[^/]+)?/pelicula/([\w-]+)/"', re.I)),
]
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


def _clean_title(text: str) -> str:
    return re.sub(r"[,\s]+$", "", re.sub(r"<[^>]+>", " ", text or "")).strip()


def _year_of(block: str, title: str) -> str | None:
    for year_re in _YEAR_RES:
        m = year_re.search(block)
        if m:
            return m.group(1)
    m = _TITLE_YEAR_RE.match(title)
    return m.group(2) if m else None


def _poster_of(block: str) -> str | None:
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
        return base_url() + src
    return src


def parse_cards(html: str) -> list[dl.Item]:
    """Tarjetas de búsqueda/listado (`li.TPostMv`) -> Items de cine y series."""
    items: list[dl.Item] = []
    seen: set[tuple[str, str]] = set()
    for block in _CARD_RE.split(html)[1:]:
        for kind, href_re in _CARD_HREF_RES:
            m = href_re.search(block)
            if m:
                break
        if not m:
            continue
        slug = m.group(1).lower()
        if (kind, slug) in seen:
            continue
        seen.add((kind, slug))
        tm = _TITLE_RE.search(block)
        raw_title = tm.group(1) if tm else ""
        title = _clean_title(raw_title) if tm else slug.replace("-", " ").title()
        title_year = _TITLE_YEAR_RE.match(title)
        if title_year:
            title = title_year.group(1).strip()
        items.append(
            dl.Item(
                id=slug,
                title=title,
                type=kind,
                year=_year_of(block, raw_title or title),
                poster=_poster_of(block),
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
        rows.append(dl.Episode(number=number, name=_clean_title(raw_name)))
    return sorted(rows, key=lambda e: e.number)


# ------------------------------------------------------------------ interfaz


def movie_url(slug: str, base: str | None = None) -> str:
    return f"{(base or base_url()).rstrip('/')}/pelicula/{slug}/"


def serie_url(slug: str, base: str | None = None) -> str:
    return f"{(base or base_url()).rstrip('/')}/serie/{slug}/"


def episode_url(slug: str, season: int, episode: int, base: str | None = None) -> str:
    return f"{(base or base_url()).rstrip('/')}/episodio/{slug}-{season}x{episode}/"


def search(term: str) -> list[dl.Item]:
    url = f"{base_url()}/?s={quote_plus(term.strip())}"
    return parse_cards(_get(url))


def seasons(slug: str) -> list[int]:
    nums = parse_seasons(_get(serie_url(slug)), slug)
    if not nums:
        raise dl.FrameXError(f"pelisflix: sin temporadas para {slug!r} (¿slug inválido?)")
    return nums


def episodes(slug: str, season: int) -> list[dl.Episode]:
    eps = parse_episodes(_get(f"{base_url()}/temporada/{slug}-{season}/"), season)
    if not eps:
        raise dl.FrameXError(f"pelisflix: la temporada {season} de {slug!r} no tiene episodios")
    return eps


def page_url(item: dl.Item, season: int | None = None, episode: int | None = None) -> str:
    """URL de la ficha (película o episodio) que lista los audios."""
    if item.is_series:
        if not season or not episode:
            raise dl.FrameXError(
                f"pelisflix: la serie {item.id!r} requiere temporada y episodio (SxxEyy)"
            )
        return episode_url(item.id, season, episode)
    return movie_url(item.id)


def audios(
    item: dl.Item, season: int | None = None, episode: int | None = None
) -> list[dict]:
    """Etiquetas de audio que ofrece la ficha, sin resolver ni descargar nada."""
    return extract_episode.scan_audios(_get(page_url(item, season, episode)))


def stream(
    item: dl.Item, season: int | None = None, episode: int | None = None, on_step=None
) -> tuple[dl.Source, list]:
    """Resuelve el m3u8 de la película o del episodio. Sin subtítulos.

    `season`/`episode` solo se usan cuando `item.is_series`; en cine se ignoran
    para mantener la firma común de los adaptadores.
    """
    url = page_url(item, season, episode)
    last: Exception | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            m3u8, _nseg, audio = extract_episode.extract(url, on_step=on_step)
            # El CDN corta la playlist y los segmentos con "File deleted by DMCA
            # request" si la petición no lleva el Referer de nupload.
            return dl.Source(
                url=m3u8, quality="", server=audio or "", headers=dict(extract_episode.HEADERS)
            ), []
        except Exception as exc:
            # El CDN devuelve de vez en cuando la página "File deleted by DMCA
            # request": es transitoria y el siguiente intento suele resolver.
            last = exc
            if attempt < ATTEMPTS:
                time.sleep(RETRY_DELAY * attempt)
    raise dl.FrameXError(f"pelisflix: sin fuente para {url}: {last}")
