#!/usr/bin/env python3
"""Adaptador seriesflix (seriesflixhd.boats) para el pipeline de descargas.

Contrato (el mismo que consume `framextv_dl`):

    search(term)                -> list[framextv_dl.Item]
    seasons(slug)               -> list[int]
    episodes(slug, season)      -> list[framextv_dl.Episode]
    stream(item, season, ep)    -> (framextv_dl.Source, [])

seriesflix no expone API JSON: todo es HTML scrapeado con regex, y todo lo que
comparte con pelisflix (transporte, reintentos, tarjetas, tablas y resolución de
la ficha) vive en `tools/scrape_common.py`. Aquí solo queda lo propio del sitio:

  1. GET /?s=<termino>                     -> tarjetas `li.TPostMv` con /serie/<slug>/
  2. GET /serie/<slug>/                    -> enlaces /temporada/<slug>-N/
  3. GET /temporada/<slug>-N/              -> enlaces /episodio/<slug>-NxM/
  4. GET /episodio/<slug>-NxM/             -> data-url -> nupload -> sesz -> m3u8

seriesflix solo tiene series: no hay `/pelicula/` ni catálogo de cine.

Variables de entorno:
    VERDUFLIX_SERIESFLIX_BASE   base del sitio (default: https://seriesflixhd.boats)
"""

from __future__ import annotations

import re

import framextv_dl as dl
import scrape_common

DEFAULT_BASE = "https://seriesflixhd.boats"

SITE = scrape_common.Site(
    name="seriesflix",
    env_var="VERDUFLIX_SERIESFLIX_BASE",
    default_base=DEFAULT_BASE,
    card_types=(
        ("tv", re.compile(r'href="(?:https?://[^/]+)?/serie/([\w-]+)/"', re.I)),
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
    """Tarjetas de búsqueda/listado (`li.TPostMv`) -> Items de tipo tv."""
    return scrape_common.parse_cards(SITE, html)


def parse_seasons(html: str, slug: str | None = None) -> list[int]:
    return scrape_common.parse_seasons(html, slug)


def parse_episodes(html: str, season: int) -> list[dl.Episode]:
    return scrape_common.parse_episodes(html, season)


# ------------------------------------------------------------------ interfaz


def episode_url(slug: str, season: int, episode: int, base: str | None = None) -> str:
    return scrape_common.episode_url(SITE, slug, season, episode, base)


def search(term: str) -> list[dl.Item]:
    return scrape_common.search(SITE, term, fetch=_get)


def seasons(slug: str) -> list[int]:
    return scrape_common.seasons(SITE, slug, fetch=_get)


def episodes(slug: str, season: int) -> list[dl.Episode]:
    return scrape_common.episodes(SITE, slug, season, fetch=_get)


def audios(
    item: dl.Item, season: int | None = None, episode: int | None = None
) -> list[dict]:
    """Etiquetas de audio que ofrece el episodio, sin resolver ni descargar nada.

    seriesflix solo tiene series: sin temporada y episodio no hay ficha que leer.
    """
    if not season or not episode:
        raise dl.FrameXError(
            f"seriesflix: el episodio {item.id!r} requiere temporada y episodio (SxxEyy)"
        )
    return scrape_common.audios_of(SITE, episode_url(item.id, season, episode), fetch=_get)


def stream(item: dl.Item, season: int, episode: int, on_step=None,
           deadline: float | None = None) -> tuple[dl.Source, list]:
    """Resuelve el m3u8 del episodio. Sin subtítulos: la fuente no los trae."""
    url = episode_url(item.id, season, episode)
    return scrape_common.resolve_stream(SITE, url, on_step=on_step, deadline=deadline)
