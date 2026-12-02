#!/usr/bin/env python3
"""Adaptador pelisflix (pelisflix1.guru) para el pipeline de descargas.

Contrato (el mismo que consume `framextv_dl`):

    search(term)                            -> list[framextv_dl.Item]
    seasons(slug)                           -> list[int]
    episodes(slug, season)                  -> list[framextv_dl.Episode]
    stream(item, season=None, episode=None) -> (framextv_dl.Source, [])

pelisflix no expone API JSON: todo es HTML scrapeado con regex, y todo lo que
comparte con seriesflix (transporte, reintentos, tarjetas, tablas y resolución de
la ficha) vive en `tools/scrape_common.py`. Aquí solo queda lo propio del sitio:

  cine:      1. GET /?s=<termino>          -> tarjetas `li.TPostMv`
             2. GET /pelicula/<slug>/      -> data-url -> nupload -> sesz -> m3u8
  series:    1. GET /?s=<termino>          -> tarjetas `li.TPostMv`
             2. GET /serie/<slug>/          -> /temporada/<slug>-N/
             3. GET /temporada/<slug>-N/    -> /episodio/<slug>-NxM/
             4. GET /episodio/<slug>-NxM/   -> data-url -> nupload -> sesz -> m3u8

Es el único de los dos que además tiene catálogo de cine (`/pelicula/`).

Variables de entorno:
    VERDUFLIX_PELISFLIX_BASE   base del sitio (default: https://pelisflix1.guru)
"""

from __future__ import annotations

import re

import framextv_dl as dl
import scrape_common

DEFAULT_BASE = "https://pelisflix1.guru"

SITE = scrape_common.Site(
    name="pelisflix",
    env_var="VERDUFLIX_PELISFLIX_BASE",
    default_base=DEFAULT_BASE,
    # El mismo título puede existir como película y como serie: el tipo forma
    # parte de la identidad de la tarjeta.
    card_types=(
        ("tv", re.compile(r'href="(?:https?://[^/]+)?/serie/([\w-]+)/"', re.I)),
        ("movie", re.compile(r'href="(?:https?://[^/]+)?/pelicula/([\w-]+)/"', re.I)),
    ),
)


def base_url() -> str:
    """Base efectiva (permite cambiar de mirror sin tocar el código)."""
    return scrape_common.base_url(SITE)


def _headers() -> dict:
    return scrape_common.headers(SITE)


def _get(url: str) -> str:
    """GET del HTML con reintentos; un mirror muerto se nombra en el error."""
    return scrape_common.get(SITE, url)


# ---------------------------------------------------------------------- parseo


def parse_cards(html: str) -> list[dl.Item]:
    """Tarjetas de búsqueda/listado (`li.TPostMv`) -> Items de cine y series."""
    return scrape_common.parse_cards(SITE, html)


def parse_seasons(html: str, slug: str | None = None) -> list[int]:
    return scrape_common.parse_seasons(html, slug)


def parse_episodes(html: str, season: int) -> list[dl.Episode]:
    return scrape_common.parse_episodes(html, season)


# ------------------------------------------------------------------ interfaz


def movie_url(slug: str, base: str | None = None) -> str:
    return scrape_common.movie_url(SITE, slug, base)


def serie_url(slug: str, base: str | None = None) -> str:
    return scrape_common.serie_url(SITE, slug, base)


def episode_url(slug: str, season: int, episode: int, base: str | None = None) -> str:
    return scrape_common.episode_url(SITE, slug, season, episode, base)


def search(term: str) -> list[dl.Item]:
    return scrape_common.search(SITE, term, fetch=_get)


def seasons(slug: str) -> list[int]:
    return scrape_common.seasons(SITE, slug, fetch=_get)


def episodes(slug: str, season: int) -> list[dl.Episode]:
    return scrape_common.episodes(SITE, slug, season, fetch=_get)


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
    return scrape_common.audios_of(SITE, page_url(item, season, episode), fetch=_get)


def stream(
    item: dl.Item, season: int | None = None, episode: int | None = None, on_step=None,
    deadline: float | None = None,
) -> tuple[dl.Source, list]:
    """Resuelve el m3u8 de la película o del episodio. Sin subtítulos.

    `season`/`episode` solo se usan cuando `item.is_series`; en cine se ignoran
    para mantener la firma común de los adaptadores.
    """
    url = page_url(item, season, episode)
    return scrape_common.resolve_stream(SITE, url, on_step=on_step, deadline=deadline)
