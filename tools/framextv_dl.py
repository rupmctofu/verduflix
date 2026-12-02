#!/usr/bin/env python3
"""Descarga películas y series desde frameXTV a una biblioteca Plex/Jellyfin.

Fuentes (--fuente):
  auto        todas a la vez, fusionadas (default); descarga con fallback por fuente
  framextv    API JSON (la de siempre)
  seriesflix  HTML scrapeado de seriesflixhd.boats (variante con player ofuscado)
  pelisflix   HTML scrapeado de pelisflix1.guru (cine y series, misma cadena nupload)

Con `auto` el listado sale de `search_all`: consulta las tres fuentes en paralelo,
fusiona el mismo título (tipo + nombre normalizado + año) en un solo candidato que
recuerda sus `sources` **y el id de cada fuente** (`source_ids`) y descarga probándolas
en orden (SOURCE_ORDER) hasta que una resuelva el stream.

Cadena (framextv):
  1. /api/search?q=<termino>          -> primera entrada (id + type, datos TMDB)
  2. /api/stream?type=&id=[&season=]  -> fuente HLS (m3u8 proxeada)
  3. GET del .m3u8                    -> segmentos TS
  4. Descarga de segmentos -> concat -> remux mp4 -> verificación ffprobe

Por qué no usa el demuxer HLS de ffmpeg: con este proveedor (URLs largas a
través de un worker) el build static 7.0.2 entra en SIGSEGV. Descargar los
segmentos por HTTP y concatenarlos es determinista y permite reintentos.

Destino (compatible Plex y Jellyfin, bajo /srv/media):
    /srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4
    /srv/media/tv/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mp4

Uso:
    python3 tools/framextv_dl.py "the matrix"
    python3 tools/framextv_dl.py "breaking bad"            # temporada 1 completa
    python3 tools/framextv_dl.py "breaking bad s3"         # temporada 3 completa
    python3 tools/framextv_dl.py "breaking bad s2e5"       # un episodio
    python3 tools/framextv_dl.py "the matrix" --subs es    # baja subtítulo VTT
    python3 tools/framextv_dl.py "the matrix" --limit 90   # prueba: 90 segundos
    python3 tools/framextv_dl.py "breaking bad s2e5" --fuente seriesflix
    python3 tools/framextv_dl.py "spider-man un nuevo dia" --fuente pelisflix
    python3 tools/framextv_dl.py "harry potter" --fuente pelisflix          # lista candidatos
    python3 tools/framextv_dl.py "harry potter" --fuente pelisflix --pick 2 # elige del listado
    python3 tools/framextv_dl.py "the matrix" --dry-run                    # solo el plan
    python3 tools/framextv_dl.py "the matrix" --dry-run --json             # plan para agentes
    python3 tools/framextv_dl.py "the matrix" --audio any                  # acepta otra pista

Configuración (S11):
    python3 tools/framextv_dl.py config init --yes     # escribe el TOML fuera del repo
    python3 tools/framextv_dl.py config show           # valores efectivos y su origen
    python3 tools/framextv_dl.py config status --json  # estado para agentes
    python3 tools/framextv_dl.py config doctor         # rutas, permisos, ffmpeg
    Precedencia: flag > entorno > fichero > default. Ver docs/CONFIG.md.

Idioma (--audio): VO (versión original) por defecto. Si el título no tiene pista
VO no se descarga nada: se listan los audios disponibles y se sale con 3.
Cualquier otro idioma hay que pedirlo explícitamente, con
--audio castellano|latino|vose|any.

Variables de entorno:
    VERDUFLIX_CONFIG       ruta explícita del fichero de configuración TOML
    VERDUFLIX_MEDIA_ROOT   raíz de biblioteca (default: /srv/media)
    VERDUFLIX_AUDIO        idioma de audio por defecto (default: vo)
    VERDUFLIX_SOURCES      fuentes habilitadas, separadas por coma (default: las tres)
    VERDUFLIX_WORKERS      descargas de segmento en paralelo (default: 2)
    VERDUFLIX_SUBS         idioma de subtítulos por defecto (default: desactivado)
    VERDUFLIX_WORK_DIR     directorio de segmentos (default: <root>/.framextv-tmp)
    VERDUFLIX_DB           registro SQLite (default: data/framextv.db del repo)
    VERDUFLIX_SERIESFLIX_BASE  mirror de la fuente seriesflix (default: seriesflixhd.boats)
    VERDUFLIX_PELISFLIX_BASE   mirror de la fuente pelisflix (default: pelisflix1.guru)
    FFMPEG / FFPROBE       binarios alternativos

Códigos de salida:
    0   lo pedido está en la biblioteca (descargado ahora o ya existía)
    1   nada se hizo: sin resultados, o ningún archivo quedó en la biblioteca
    2   error: uso inválido, consulta ambigua (usá --pick) o fuente caída
    3   decisión de idioma requerida: no hay pista en --audio y nada se descargó
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urljoin

import requests

import audio_policy as apol
import framextv_registry as reg
import vf_config as vfc

API_BASES = ["https://api.framextv.tech", "https://api.framextv.xyz", "https://api.framextv.cc"]
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
ORIGIN = {"Origin": "https://framextv.cc", "Referer": "https://framextv.cc/"}
TIMEOUT = 30
STREAM_TIMEOUT = 60
SEGMENT_ATTEMPTS = 5
# Un remux con -c copy de una película larga tarda minutos en este CPU; el tope
# existe para que un ffmpeg colgado no bloquee la ejecución para siempre.
REMUX_TIMEOUT = 900

# Descargas de segmento en paralelo. Este host tiene 2 núcleos y 2.9 GiB de RAM:
# el valor 8 heredado del bot no acelera nada aquí, solo acerca el OOM.
DEFAULT_WORKERS = vfc.DEFAULTS["workers"]


# Una petición y un handshake TCP+TLS por segmento es puro coste en este CPU: la
# sesión reusa la conexión. Es por hilo porque `requests.Session` no es segura
# entre hilos y las descargas van en un ThreadPoolExecutor.
_thread_local = threading.local()


def _new_session() -> requests.Session:
    sess = requests.Session()
    adapter = requests.adapters.HTTPAdapter(
        pool_connections=1, pool_maxsize=max(1, DEFAULT_WORKERS)
    )
    sess.mount("http://", adapter)
    sess.mount("https://", adapter)
    return sess


def session() -> requests.Session:
    """Sesión HTTP del hilo actual, creada la primera vez que se usa."""
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = _thread_local.session = _new_session()
    return sess


def _http_get(url: str, **kwargs) -> requests.Response:
    """Única puerta HTTP del módulo: siempre por la sesión, nunca `requests.get`."""
    return session().get(url, **kwargs)

# El modo "auto" del agregador devuelve vacío de forma intermitente; probar
# proveedores explícitos en orden hasta que uno responda. El que funciona se
# recuerda para el resto del proceso (clave al bajar una temporada completa).
# Proveedores que el API acepta hoy (/api/providers, verificado el 2026-12-01).
# Retiró `valkyrie`, `cinejoy` y `auto`: pedirlos devuelve 404 "unknown_provider"
# y solo gasta peticiones antes de fallar. Los que anuncian multi-idioma van
# primero, que es lo que sostiene la política de audio. La lista es corta a
# propósito: cada nombre muerto cuesta una petición por archivo.
PROVIDER_ORDER = [
    "bowler",
    "headhunter",
    "super_barbarian",
    "royal_champion",
    "giant",
    "monk",
    # Añadidos tras probarlos contra un episodio real (2026-12-01): devuelven
    # fuente con CDN accesible, mientras los demás disponibles contestaban
    # "no working streams". Los que fallan cuestan una petición y se descartan.
    "balloon",
    "dragon_rider",
    "little_prince",
    "executioner",
]
_preferred_provider: str | None = None

# Fuentes soportadas por el pipeline. "framextv" vive en este módulo; el resto
# son adaptadores que exponen search/seasons/episodes/stream con la misma firma.
# `auto` solo consulta las habilitadas por `sources` en la configuración.
PROVIDERS = vfc.ALL_SOURCES

# Orden de preferencia al fusionar un mismo título encontrado en varias fuentes.
# Es también el orden en que se prueban al descargar, así que la primera fuente
# del item es la que aporta su `id`.
SOURCE_ORDER = ("pelisflix", "seriesflix", "framextv")


def _provider_module(provider: str):
    """Módulo adaptador de la fuente, o None para la implementación local."""
    name = (provider or "framextv").strip().lower()
    if name == "framextv":
        return None
    if name == "seriesflix":
        import framextv_seriesflix  # import perezoso: evita el ciclo de imports

        return framextv_seriesflix
    if name == "pelisflix":
        import framextv_pelisflix  # import perezoso: evita el ciclo de imports

        return framextv_pelisflix
    raise FrameXError(
        f"fuente desconocida: {provider!r} (disponibles: {', '.join(PROVIDERS)})"
    )


# Memo del resolutor: `search_all` y el resolver canónico piden lo mismo a la API
# frameXTV (TMDB) con el mismo término. Vive lo que dura un `resolve_item`.
_FRAMEXTV_MEMO: dict[str, list[Item]] = {}


# Solo se memoriza dentro de una resolución: sin el contexto, `provider_search`
# pregunta siempre a la API y nunca deja resultados colgados en el proceso.
_MEMO_ACTIVE = False


@contextlib.contextmanager
def _framextv_memo():
    """Vida explícita del memo: solo existe mientras dura una resolución."""
    global _MEMO_ACTIVE
    _FRAMEXTV_MEMO.clear()
    _MEMO_ACTIVE = True
    try:
        yield
    finally:
        _MEMO_ACTIVE = False
        _FRAMEXTV_MEMO.clear()


def _framextv_search(term: str) -> list[Item]:
    """Una sola petición a frameXTV por término, dentro de una resolución."""
    if not _MEMO_ACTIVE:
        return search(term)
    if term not in _FRAMEXTV_MEMO:
        _FRAMEXTV_MEMO[term] = search(term)
    return list(_FRAMEXTV_MEMO[term])


def provider_search(term: str, provider: str = "framextv") -> list[Item]:
    module = _provider_module(provider)
    return _framextv_search(term) if module is None else module.search(term)


def provider_seasons(item: Item, provider: str = "framextv") -> list[int]:
    module = _provider_module(provider)
    return tv_season_numbers(item.id) if module is None else module.seasons(item.id)


def provider_episodes(item: Item, season: int, provider: str = "framextv") -> list[Episode]:
    module = _provider_module(provider)
    return tv_season_episodes(item.id, season) if module is None else module.episodes(item.id, season)


def provider_stream(
    item: Item, season: int, episode: int, provider: str = "framextv",
    on_step: callable | None = None, deadline: float | None = None,
) -> tuple[Source, list[Subtitle]]:
    module = _provider_module(provider)
    if module is None:
        return stream_sources(item, season, episode, deadline=deadline)
    return module.stream(item, season, episode, on_step=on_step, deadline=deadline)


def scrape_deadline() -> float | None:
    """Un solo presupuesto para toda la cadena de fuentes de una resolución.

    Sin esto cada fuente arrancaría su propio `RESOLVE_DEADLINE`, así que un
    fallback entre tres fuentes podría tardar tres veces el presupuesto.
    """
    try:
        import scrape_common  # import perezoso: scrape_common importa este módulo
    except ImportError:  # solo el ciclo de imports justifica no tener presupuesto
        return None
    return time.monotonic() + scrape_common.RESOLVE_DEADLINE


def item_providers(item: Item, provider: str = "auto") -> list[str]:
    """Fuentes a probar para un item, en orden.

    Manda lo que trae el item (`source_ids` primero, luego `sources`); si está
    vacío se usa el provider explícito, que mantiene el comportamiento anterior
    (`auto` sin fuentes es un error claro).
    """
    pairs = _ordered_source_ids(getattr(item, "source_ids", ()) or ())
    if pairs:
        return [name for name, _ident in pairs]
    sources = [s for s in (getattr(item, "sources", ()) or ()) if s]
    if sources:
        return sources
    name = (provider or "auto").strip().lower()
    if name == "auto":
        raise FrameXError(f"fuente 'auto' sin fuentes conocidas para {item.title!r}")
    _provider_module(name)  # falla claro antes de tocar la red
    return [name]


class FrameXError(RuntimeError):
    """Error esperable del flujo (no encontrado, sin fuente, sin temporada)."""


class NotFound(FrameXError):
    """La búsqueda no devolvió ningún candidato para el título (salida 1)."""


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    type: str
    year: str | None = None
    # Carátula opcional: TMDB en framextv, tarjeta del sitio en los adaptadores.
    poster: str | None = None
    # Fuentes donde aparece el título (vacío = la del pedido). El `id` pertenece
    # a la primera de la tupla, por eso el orden es parte del contrato.
    sources: tuple[str, ...] = ()
    # Id de **cada** fuente, `((provider, id), ...)` en orden de SOURCE_ORDER.
    # `id`/`sources` son la vista de la primera fuente; esto permite que el
    # fallback pida el stream a cada fuente con *su* id (no con el de la primera).
    source_ids: tuple[tuple[str, str], ...] = ()
    # Nota de la fuente (TMDB 0-10 como texto en framextv; los adaptadores de
    # scraping aún no la exponen). `None` o `"N/A"` = sin nota: no compite.
    rating: str | float | int | None = None

    @property
    def is_series(self) -> bool:
        return self.type == "tv"


def item_to_dict(item) -> dict:
    """Serializa un `Item` (con `sources` y `source_ids`) para la cola y las selecciones."""
    if isinstance(item, dict):
        return dict(item)
    return {
        "id": str(item.id),
        "title": item.title or "",
        "type": item.type or "movie",
        "year": item.year or None,
        "poster": item.poster or None,
        "sources": list(item.sources or ()),
        "source_ids": [
            [str(provider), str(ident)]
            for provider, ident in (getattr(item, "source_ids", ()) or ())
        ],
    }


def _pairs_from_data(raw) -> tuple[tuple[str, str], ...]:
    """Pares `(provider, id)` de un dict serializado, tolerando basura y claves viejas."""
    pairs: list[tuple[str, str]] = []
    for pair in raw or ():
        try:
            provider, ident = pair
        except (TypeError, ValueError):  # entrada corrupta: se ignora
            continue
        provider = str(provider or "")
        ident = "" if ident is None else str(ident)
        if provider and ident:
            pairs.append((provider, ident))
    return tuple(pairs)


def item_from_dict(data: dict) -> Item:
    """Reconstruye un Item serializado (cola del bot, selección pendiente).

    Un dict viejo sin `source_ids` deja la tupla vacía: el fallback usa entonces
    `sources`, como antes.
    """
    sources = tuple(str(s) for s in (data.get("sources") or ()) if s)
    source_ids = _pairs_from_data(data.get("source_ids"))
    if not sources and source_ids:  # mantener `sources` coherente con los pares
        sources = _ordered_sources(provider for provider, _ident in source_ids)
    return Item(
        id=str(data.get("id") or ""),
        title=data.get("title") or "",
        type=data.get("type") or "movie",
        year=data.get("year") or None,
        poster=data.get("poster") or None,
        sources=sources,
        source_ids=source_ids,
    )


def sources_label(item: Item, provider: str = "") -> str:
    """Fuentes legibles de un candidato (`pelisflix, seriesflix`)."""
    sources = tuple(getattr(item, "sources", ()) or ())
    return ", ".join(sources) if sources else provider


# ------------------------------------------------------- política de idioma (S9)

# Al bloquear por idioma se sondean como mucho estos candidatos del listado: el
# aviso tiene que ser útil sin convertir un bloqueo en 24 peticiones de página.
MAX_AUDIO_ALTERNATIVES = 10


def audio_reason_text(decision: dict) -> str:
    """Frase corta del bloqueo, para `error` del JSON y para la línea de stderr."""
    requested = decision.get("requested_audio") or apol.DEFAULT_AUDIO
    alternatives = decision.get("alternatives") or []
    hint = ""
    if alternatives:  # el bloqueo es de este candidato, no de la búsqueda
        picks = ", ".join(f"--pick {a['pick']}" for a in alternatives)
        hint = (
            f"; otros {len(alternatives)} candidato(s) de la búsqueda sí tienen "
            f"{requested} ({picks})"
        )
    if decision.get("reason") == "english_only_source_requires_confirmation":
        target = "este candidato" if alternatives else "este título"
        return (
            f"la única fuente que resuelve {target} es framextv (solo inglés): "
            f"se requiere confirmación antes de descargar; no hay pista en {requested}{hint}"
        )
    available = ", ".join(
        f"{a.get('audio')} ({a.get('label')})" for a in (decision.get("audios") or [])
    )
    return (
        f"no hay pista en {requested}: nada se descargó"
        + (f"; audios disponibles: {available}" if available else "")
        + hint
    )


class AudioDecisionRequired(FrameXError):
    """Falta una decisión de idioma: no se descargó nada (salida 3).

    Lleva la decisión completa (`decision`) y, cuando se conocen, el item y los
    candidatos, para que el CLI pueda emitir el mensaje humano o el JSON sin
    volver a tocar la red.
    """

    def __init__(
        self,
        decision: dict,
        item: Item | None = None,
        candidates: list[Item] | None = None,
    ):
        self.decision = decision
        self.item = item
        self.candidates = list(candidates or [])
        super().__init__(audio_reason_text(decision))


def item_audios(
    item: Item,
    season: int | None = None,
    episode: int | None = None,
    provider: str = "auto",
) -> list[dict]:
    """Audios que ofrecen las fuentes del título, con la etiqueta real de cada una.

    Solo lee páginas HTML: no resuelve el stream ni descarga segmentos. framextv
    no expone selectores y su audio es el original (inglés); una página que no
    se puede leer o que no trae etiquetas cuenta como `unknown`, nunca como
    castellano.
    """
    audios: list[dict] = []
    for name in item_providers(item, provider):
        module = _provider_module(name)
        if module is None:  # framextv: API sin selectores de idioma
            audios.append({
                "source": name,
                "audio": apol.VO,
                "label": "English (original)",
                "url": None,
            })
            continue
        try:
            tracks = module.audios(item, season, episode)
        except Exception as exc:  # fuente caída o página sin data-url
            audios.append({
                "source": name,
                "audio": apol.UNKNOWN,
                "label": "sin etiqueta reconocible",
                "url": None,
                "note": str(exc)[:200],
            })
            continue
        if not tracks:
            audios.append({
                "source": name,
                "audio": apol.UNKNOWN,
                "label": "sin etiqueta reconocible",
                "url": None,
            })
            continue
        for track in tracks:
            audios.append({
                "source": name,
                "audio": track.get("audio") or apol.UNKNOWN,
                "label": track.get("label") or "sin etiqueta reconocible",
                "url": track.get("url"),
            })
    return audios


def audio_decision(
    item: Item,
    season: int | None = None,
    episode: int | None = None,
    requested: str | None = None,
    provider: str = "auto",
    fuente: str = "auto",
) -> dict:
    """Decisión de idioma para un item ya resuelto (S9), sin descargar nada."""
    try:
        apol.normalize_request(requested)
    except ValueError as exc:
        raise FrameXError(str(exc)) from exc
    sources = item_providers(item, provider)
    audios = item_audios(item, season, episode, provider)
    return apol.decide(
        requested,
        audios,
        sources=sources,
        explicit_fuente=(fuente or "auto").strip().lower() == "framextv",
    )


def audio_alternatives(
    requested: str,
    candidates: list[Item],
    *,
    item: Item | None = None,
    season: int | None = None,
    episode: int | None = None,
    limit: int = MAX_AUDIO_ALTERNATIVES,
) -> list[dict]:
    """Candidatos de la misma búsqueda que **sí** ofrecen el idioma pedido (S10).

    Se calcula solo cuando el gate bloquea y está acotado: los primeros `limit`
    candidatos, un sondeo de etiquetas por candidato (el mismo `item_audios` del
    gate) y cualquier fallo cuenta como «sin alternativa», nunca como error ni
    como cambio del bloqueo. El candidato bloqueado se omite por identidad
    (tipo + título normalizado + año), así que un remake con otro año sigue
    contando como alternativa. No elige nada: solo informa del `--pick` posible.
    """
    blocked = _dedupe_key(item) if item is not None else None
    out: list[dict] = []
    for index, candidate in enumerate(list(candidates or ())[:limit], start=1):
        if (
            blocked is not None
            and _dedupe_key(candidate) == blocked
            and _same_year(candidate.year, item.year)
        ):
            continue  # es el mismo título que ya se está bloqueando
        try:
            chosen = apol.select(requested, item_audios(candidate, season, episode))
        except Exception:  # fuente caída o página sin etiquetas: se ignora
            continue
        if chosen is None:
            continue
        out.append({
            "pick": index,
            "title": candidate.title,
            "year": candidate.year,
            "audio": chosen.get("audio"),
            "source": chosen.get("source"),
        })
    return out


def with_audio_alternatives(
    decision: dict,
    candidates: list[Item],
    *,
    item: Item | None = None,
    season: int | None = None,
    episode: int | None = None,
) -> dict:
    """Decisión bloqueada + `alternatives`; `ok`, `reason` y `chosen` no cambian."""
    enriched = dict(decision)
    enriched["alternatives"] = audio_alternatives(
        decision.get("requested_audio") or apol.DEFAULT_AUDIO,
        candidates,
        item=item,
        season=season,
        episode=episode,
    )
    return enriched


def format_audio(decision: dict) -> str:
    """Línea con la pista elegida y, si la hubo, la autorización que la permite."""
    chosen = decision.get("chosen") or {}
    label = chosen.get("label") or "sin etiqueta reconocible"
    line = f"{decision.get('requested_audio')}: {label} ({chosen.get('source') or '?'})"
    if decision.get("consent"):
        line += f" [autorizado por {decision['consent']}]"
    return line


def format_audio_block(decision: dict) -> str:
    """Mensaje bloqueante: idioma pedido, audios reales, alternativas y flags."""
    requested = decision.get("requested_audio") or apol.DEFAULT_AUDIO
    alternatives = decision.get("alternatives") or []
    lines = [
        f"AUDIO: pediste {requested} y este título no ofrece esa pista.",
        "Nada se descargó.",
    ]
    if decision.get("reason") == "english_only_source_requires_confirmation":
        # Con alternativas el bloqueo es de **este** candidato, no de la búsqueda.
        target = "este candidato" if alternatives else "este título"
        lines.append(
            f"La única fuente que resuelve {target} es framextv, que solo tiene "
            "inglés: hace falta pedirlo explícitamente."
        )
    lines.append("")
    lines.append("Audios disponibles para este título:")
    for track in decision.get("audios") or []:
        lines.append(
            f"  · {track.get('audio')} — {track.get('label')} ({track.get('source')})"
        )
    if not decision.get("audios"):
        lines.append("  · ninguna pista reconocible (no se asume ningún idioma)")
    if alternatives:
        lines.append("")
        lines.append(f"Otros candidatos de esta búsqueda que sí tienen {requested}:")
        for alternative in alternatives:
            title = f"{alternative.get('title')}"
            if alternative.get("year"):
                title += f" ({alternative['year']})"
            lines.append(
                f"  {alternative.get('pick')}. {title} — "
                f"{alternative.get('audio')} en {alternative.get('source')}"
            )
        lines.append("Para tomar uno, repetí el mismo comando con su --pick:")
        for alternative in alternatives:
            lines.append(f"  --pick {alternative.get('pick')}")
    lines.append("")
    suggestions = []
    for track in decision.get("audios") or []:
        audio = track.get("audio")
        if audio in (apol.VO, apol.UNKNOWN) or audio == requested:
            continue
        if audio not in suggestions:
            suggestions.append(audio)
    lines.append("Para autorizar otro idioma, repetí el mismo comando con:")
    for audio in suggestions:
        lines.append(f"  --audio {audio}")
    if decision.get("reason") == "english_only_source_requires_confirmation" or any(
        track.get("source") == "framextv" for track in (decision.get("audios") or [])
    ):
        lines.append(
            "  --fuente framextv    (consentimiento explícito para el inglés de framextv)"
        )
    lines.append("  --audio any          (cualquier pista que exista)")
    return "\n".join(lines)


@dataclass(frozen=True)
class Source:
    url: str
    quality: str = ""
    server: str = ""
    # Cabeceras extra que exige el CDN de la fuente (algunos rechazan peticiones
    # sin Referer/Origin). Vacío = solo las de siempre.
    headers: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Subtitle:
    url: str
    lang: str


@dataclass(frozen=True)
class Episode:
    number: int
    name: str = ""


@dataclass
class Result:
    ok: bool
    title: str
    detail: str
    outputs: list[Path] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)
    # Decisión de idioma aplicada (S9): qué pista se usó y con qué autorización.
    audio: dict | None = None
    # Duración ya medida durante la descarga: `ffprobe` es caro en este CPU y no
    # se repite lo que ya se sabe.
    durations: dict[Path, float] = field(default_factory=dict)

    def duration_of(self, path: Path) -> float:
        """Duración del archivo; sondea una sola vez y recuerda el resultado.

        Un 0.0 es un fallo de sondeo, no un dato: no se memoriza.
        """
        if path not in self.durations:
            duration = verify(path)[0]
            if duration > 0:
                self.durations[path] = duration
            return duration
        return self.durations[path]


# --------------------------------------------------------------------- binarios


def _prefer_system(name: str) -> str:
    override = os.environ.get(name.upper())
    if override:
        return override
    system = f"/usr/bin/{name}"
    if os.path.exists(system):
        return system
    return shutil.which(name) or name


def ffmpeg_bin() -> str:
    return _prefer_system("ffmpeg")


def ffprobe_bin() -> str:
    return _prefer_system("ffprobe")


# ------------------------------------------------------------------------- API


def _api_call(
    path: str, params: dict | None = None, timeout: int = TIMEOUT,
    deadline: float | None = None,
) -> dict:
    last: Exception | None = None
    for base in API_BASES:
        attempt_timeout = timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last = FrameXError(f"presupuesto de resolución agotado antes de pedir {path}")
                break
            # Sin truncar: con 1.4 s restantes se piden 1.4 s, no 1.
            attempt_timeout = max(0.5, min(timeout, remaining))
        try:
            r = _http_get(
                f"{base}{path}", params=params, headers={**HEADERS, **ORIGIN},
                timeout=attempt_timeout,
            )
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # failover entre espejos de la API
            last = exc
    raise FrameXError(f"API no disponible: {last}")


def search(term: str) -> list[Item]:
    data = _api_call("/api/search", {"q": term})
    out: list[Item] = []
    for r in data.get("results") or []:
        out.append(
            Item(
                id=str(r.get("id")),
                title=(r.get("title") or "").strip(),
                type=(r.get("type") or "movie").strip(),
                year=(str(r.get("year")) if r.get("year") else None),
                poster=(str(r.get("poster")).strip() if r.get("poster") else None),
                rating=(str(r.get("rating")).strip() if r.get("rating") else None),
            )
        )
    return out


def choose_item(items: list[Item], term: str, pick: int = 0) -> Item:
    if not items:
        raise NotFound(f"Sin resultados para {term!r}")
    if pick:
        if pick > len(items):
            raise FrameXError(f"--pick {pick} fuera de rango ({len(items)} resultados)")
        return items[pick - 1]
    folded = term.strip().casefold()
    for item in items:
        if item.title.casefold() == folded:
            return item
    return items[0]


# ------------------------------------------------------- resolución de títulos

# Variantes de búsqueda: el orden es parte del contrato (original primero).
_STOPWORDS = frozenset({"el", "la", "los", "las", "de", "del", "the", "a", "of"})
MAX_CANDIDATES = 24  # tope del listado (3 fuentes x 8 resultados)


def _fold(text: str) -> str:
    """Minúsculas, sin acentos y con espacios colapsados."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())


def _match_norm(text: str) -> str:
    """Normalización para comparar títulos: además ignora la puntuación."""
    cleaned = "".join(c if c.isalnum() else " " for c in _fold(text))
    return " ".join(cleaned.split())


def normalize_terms(term: str) -> list[str]:
    """Variantes deterministas y sin duplicados para buscar un título.

    Orden: original, sin acentos/minúsculas, `y` -> `and`, sin stopwords.
    Si quitar stopwords dejaría la consulta vacía se conserva la variante previa.
    """
    raw = term or ""
    variants: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        if value and value not in seen:
            seen.add(value)
            variants.append(value)

    if raw.strip():
        add(raw)
    folded = _fold(raw)
    add(folded)
    anded = re.sub(r"\by\b", "and", folded)
    add(anded)
    words = [w for w in anded.split() if w not in _STOPWORDS]
    if words:  # "conservando al menos una palabra"
        add(" ".join(words))
    return variants


def _match_variants(term: str) -> list[str]:
    out: list[str] = []
    for variant in normalize_terms(term):
        norm = _match_norm(variant)
        if norm and norm not in out:
            out.append(norm)
    return out


def _title_score(variants: list[str], title: str) -> tuple[int, float]:
    """(tier, similitud): 3 exacto, 2 prefijo, 1 contenido, 0 similitud."""
    norm = _match_norm(title)
    best_tier, best_sim = -1, 0.0
    for wanted in variants:
        if norm == wanted:
            tier = 3
        elif norm.startswith(wanted):
            tier = 2
        elif wanted in norm:
            tier = 1
        else:
            tier = 0
        similarity = max(
            SequenceMatcher(None, wanted, norm).ratio(),
            SequenceMatcher(None, wanted.split(), norm.split()).ratio(),
        )
        if tier > best_tier or (tier == best_tier and similarity > best_sim):
            best_tier, best_sim = tier, similarity
    return best_tier, best_sim


def _year_value(item: Item) -> int:
    try:
        return int(str(item.year)[:4])
    except (TypeError, ValueError):
        return 0


def _year_rank(item: Item) -> int:
    """Año para ordenar: ascendente y, sobre todo, sin año **al final**.

    `_year_value` devuelve 0 cuando la fuente no trae año; como se ordena de
    menor a mayor ese 0 adelantaría al título sin año por delante del que sí lo
    trae y, al fusionar fuentes, el `id` del candidato acabaría siendo el de la
    tarjeta sin metadatos.
    """
    value = _year_value(item)
    return value if value > 0 else 9999


def _rating_value(item: Item) -> float:
    """Nota numérica del candidato; 0.0 cuando falta o no es comparable."""
    raw = getattr(item, "rating", None)
    try:
        return float(str(raw).strip().replace(",", "."))
    except (TypeError, ValueError):  # None, "N/A", "" …
        return 0.0


def rank_candidates(term: str, items: list[Item]) -> list[Item]:
    """Ordena por coincidencia de título, nota y año (el más antiguo gana).

    Orden del desempate: (1) título normalizado idéntico antes que cualquier
    coincidencia parcial, (2) nota más alta, (3) año más antiguo (y sin año al
    final): un duplicado moderno con nota vacía (p. ej. `The Matrix (2004)`) no
    puede desplazar a la entrada canónica (`The Matrix (1999)`), (4) título
    normalizado para que el resultado sea determinista.

    Deduplica por (tipo, título normalizado, año) conservando la primera
    aparición, para que el listado no repita la misma tarjeta de la fuente.
    """
    variants = _match_variants(term)
    seen: set[tuple[str, str, str | None]] = set()
    unique: list[Item] = []
    for item in items:
        key = (item.type, _match_norm(item.title), item.year)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    def sort_key(item: Item):
        tier, similarity = _title_score(variants, item.title)
        return (
            -tier,
            -_rating_value(item),
            -similarity,
            _year_rank(item),
            _match_norm(item.title),
        )

    return sorted(unique, key=sort_key)


def _is_ambiguous(term: str, candidates: list[Item]) -> bool:
    """Más de un candidato y ninguno exacto: hay que preguntar cuál."""
    if len(candidates) <= 1:
        return False
    tier, _similarity = _title_score(_match_variants(term), candidates[0].title)
    return tier != 3


# ------------------------------------------------- búsqueda en todas las fuentes


def _source_rank(provider: str) -> int:
    return SOURCE_ORDER.index(provider) if provider in SOURCE_ORDER else len(SOURCE_ORDER)


def _ordered_sources(names) -> tuple[str, ...]:
    """Une fuentes sin duplicados y en el orden de `SOURCE_ORDER`."""
    unique: list[str] = []
    for name in names:
        if name and name not in unique:
            unique.append(name)
    return tuple(sorted(unique, key=lambda n: (_source_rank(n), n)))


def _ordered_source_ids(pairs) -> tuple[tuple[str, str], ...]:
    """Une pares `(provider, id)` sin duplicar fuente y en el orden de `SOURCE_ORDER`.

    Cada fuente aporta un solo id: si llegan dos pares de la misma fuente se
    conserva el primero (el que la propia fuente rankeó mejor).
    """
    unique: list[tuple[str, str]] = []
    seen: set[str] = set()
    for pair in pairs or ():
        try:
            name, ident = pair
        except (TypeError, ValueError):  # entrada corrupta: se ignora
            continue
        name = str(name or "")
        ident = "" if ident is None else str(ident)
        if not name or not ident or name in seen:
            continue
        seen.add(name)
        unique.append((name, ident))
    return tuple(sorted(unique, key=lambda pair: (_source_rank(pair[0]), pair[0])))


def _dedupe_key(item: Item) -> tuple[str, str]:
    """Identidad de un título entre fuentes: tipo + título normalizado.

    El año se compara aparte (`_same_year`) porque falta en varias fuentes: un
    candidato sin año puede fusionarse con el mismo título que sí lo trae.
    """
    return (item.type, _match_norm(item.title))


def _same_year(a: str | None, b: str | None) -> bool:
    return (a or "") == (b or "") or not a or not b


def _merge_groups(groups: dict[str, list[Item]]) -> list[Item]:
    """Fusiona los resultados por fuente conservando el primero en `SOURCE_ORDER`.

    El `id` del item fusionado es el de la primera fuente (que también es la
    primera de `sources`), pero `source_ids` guarda el par `(fuente, id)` de
    **cada** fuente: el fallback pide el stream a cada una con su propio id.
    """
    merged: dict[tuple[str, str], list[Item]] = {}
    order: list[tuple[tuple[str, str], int]] = []
    for name in sorted(groups, key=lambda n: (_source_rank(n), n)):
        for item in groups.get(name) or []:
            key = _dedupe_key(item)
            bucket = merged.setdefault(key, [])
            target = next(
                (i for i, current in enumerate(bucket) if _same_year(current.year, item.year)),
                None,
            )
            pairs = _ordered_source_ids(((name, item.id), *item.source_ids))
            if target is None:
                bucket.append(replace(
                    item,
                    source_ids=pairs,
                    sources=_ordered_sources(p for p, _ident in pairs),
                ))
                order.append((key, len(bucket) - 1))
                continue
            current = bucket[target]
            pairs = _ordered_source_ids((*current.source_ids, (name, item.id), *item.source_ids))
            bucket[target] = replace(
                current,
                source_ids=pairs,
                sources=_ordered_sources(p for p, _ident in pairs),
                poster=current.poster or item.poster or None,
                year=current.year or item.year,
            )
    return [merged[key][index] for key, index in order]


def _search_source(provider: str, term: str, per_source: int) -> list[Item]:
    items = rank_candidates(term, provider_search(term, provider))
    return items[:per_source] if per_source and per_source > 0 else items


def search_all(term: str, per_source: int = 8) -> list[Item]:
    """Busca el término en **todas** las fuentes y devuelve un listado fusionado.

    Las fuentes se consultan en paralelo; si una falla se ignora y se sigue con
    las demás. Los títulos repetidos se fusionan (tipo + título normalizado +
    año) uniendo sus `sources` y guardando en `source_ids` el id de cada fuente,
    conservando el primer póster no vacío y completando el año si falta.
    """
    groups: dict[str, list[Item]] = {}
    sources = enabled_sources()
    with futures.ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:
        jobs = {
            pool.submit(_search_source, name, term, per_source): name for name in sources
        }
        for job in futures.as_completed(jobs):
            name = jobs[job]
            try:
                groups[name] = job.result()
            except Exception:  # una fuente caída no aborta la búsqueda
                groups[name] = []
    return rank_candidates(term, _merge_groups(groups))[:MAX_CANDIDATES]


class AmbiguousQuery(FrameXError):
    """La consulta devuelve varios títulos y ninguno es una coincidencia exacta."""

    def __init__(self, text: str, candidates: list[Item]):
        self.text = text
        self.candidates = list(candidates)
        super().__init__(
            f"consulta ambigua: {text!r} ({len(self.candidates)} candidatos)"
        )


def resolve_item(
    text: str, provider: str = "auto", pick: int = 0
) -> tuple[Item, list[Item], int | None, int | None]:
    """Resuelve el texto a un Item, sus candidatos rankeados y S/E del parseo.

    Con `provider="auto"` se busca en todas las fuentes a la vez (`search_all`);
    con un provider concreto se consulta solo esa fuente, como siempre. Busca con
    cada variante de `normalize_terms` hasta obtener resultados. Si no hay nada,
    usa la API TMDB como resolutor canónico y reintenta con el título oficial.
    `pick` (1-based) elige un candidato; `pick == 0` deja que el llamador decida
    si es ambiguo.
    """
    with _framextv_memo():
        return _resolve_item(text, provider=provider, pick=pick)


def _resolve_item(
    text: str, provider: str = "auto", pick: int = 0
) -> tuple[Item, list[Item], int | None, int | None]:
    """Cuerpo de `resolve_item`, con el memo ya acotado por el llamador."""

    term, season, episode = parse_query(text)
    if not term:
        raise FrameXError("consulta vacía")
    provider = (provider or "auto").strip().lower()
    if provider != "auto":
        _provider_module(provider)  # falla claro antes de tocar la red

    def find(variant: str) -> list[Item]:
        if provider == "auto":
            return search_all(variant)
        return provider_search(variant, provider)

    searched = term
    items: list[Item] = []
    for variant in normalize_terms(term):
        items = find(variant)
        if items:
            searched = variant
            break

    if not items and provider != "framextv":
        try:
            canonical = _framextv_search(term)  # API frameXTV = TMDB
        except FrameXError:
            canonical = []
        if canonical:
            best = rank_candidates(term, canonical)[0]
            items = find(best.title)

    if not items:
        if provider == "auto":
            raise NotFound(
                f"sin resultados para {term!r} en ninguna fuente (tampoco vía TMDB)"
            )
        detail = f"sin resultados para {term!r} en {provider}"
        if provider != "framextv":
            detail += " (tampoco vía TMDB)"
        raise NotFound(detail)

    if provider != "auto":  # una fuente concreta se recuerda en el item
        stamped: list[Item] = []
        for it in items:
            pairs = it.source_ids or ((provider, it.id),)
            stamped.append(replace(
                it,
                sources=it.sources or (provider,),
                source_ids=pairs,
            ))
        items = stamped

    # Una consulta con temporada o episodio solo puede ser una serie: si no se
    # filtra, una película con el mismo título gana el ranking y el plan sale con
    # un único destino `.mp4` en `movies/` en vez de la temporada pedida.
    if season or episode:
        series_only = [it for it in items if it.is_series]
        if not series_only:
            raise NotFound(
                f"{term!r} con temporada/episodio: ningún candidato es una serie"
            )
        items = series_only

    ranked = rank_candidates(searched, items)[:MAX_CANDIDATES]
    if pick:
        if pick > len(ranked):
            raise FrameXError(f"--pick {pick} fuera de rango ({len(ranked)} resultados)")
        return ranked[pick - 1], ranked, season, episode
    return ranked[0], ranked, season, episode


def tv_season_episodes(show_id: str, season: int) -> list[Episode]:
    data = _api_call("/api/season", {"type": "tv", "id": show_id, "season": season})
    if data.get("success") is False:
        raise FrameXError(f"Temporada {season} no encontrada")
    eps = data.get("episodes") or []
    return [Episode(number=int(e.get("episode_number") or 0), name=(e.get("name") or "").strip()) for e in eps]


def tv_season_numbers(show_id: str) -> list[int]:
    data = _api_call(f"/api/tv/{show_id}")
    nums = []
    for s in data.get("seasons") or []:
        n = s.get("season_number")
        if isinstance(n, int) and n > 0:
            nums.append(n)
    return sorted(set(nums))


def _playlist_serves(url: str, deadline: float | None = None) -> bool | None:
    """¿La URL entrega una playlist HLS de verdad?

    El API puede devolver la URL de un CDN que ya no sirve ese título (400, 503,
    "Bad request"): sin comprobarlo, la primera fuente del orden gana y la
    descarga muere aunque otra fuente del mismo título funcione.

    Devuelve `None` cuando la comprobación no pudo concluir (red, timeout): eso no
    prueba que la fuente esté muerta, así que el llamador la guarda como último
    recurso en vez de descartarla.
    """
    timeout = TIMEOUT
    if deadline is not None:
        timeout = max(0.05, min(TIMEOUT, deadline - time.monotonic()))
    try:
        r = _http_get(url, headers={**HEADERS, **ORIGIN}, timeout=timeout)
    except Exception:
        return None  # no hubo respuesta: ni probado ni descartado
    if r.status_code >= 500 or r.status_code == 429:
        return None  # el servicio está caído o limitando: puede volver
    if r.status_code >= 400:
        return False  # respondió que no: este CDN no sirve este título
    return (r.text or "").lstrip().startswith("#EXTM3U")


def stream_sources(
    item: Item, season: int | None = None, episode: int | None = None,
    deadline: float | None = None,
) -> tuple[Source, list[Subtitle]]:
    global _preferred_provider
    params = {"type": item.type, "id": item.id}
    if item.is_series:
        params.update({"season": season or 1, "episode": episode or 1})

    order = list(PROVIDER_ORDER)
    if _preferred_provider in order:
        order.remove(_preferred_provider)
        order.insert(0, _preferred_provider)

    errors: list[str] = []
    unproven: tuple[dict, dict, str] | None = None
    for provider in order:
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            errors.append("presupuesto de resolución agotado")
            break
        try:
            data = _api_call(
                "/api/stream", {**params, "provider": provider},
                timeout=STREAM_TIMEOUT, deadline=deadline,
            )
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
            continue
        sources = data.get("sources") or []
        for src in sources:
            if (src.get("type") or "").lower() == "hls" and src.get("url"):
                served = _playlist_serves(src["url"], deadline)
                if served is False:
                    errors.append(f"{provider}: la playlist no se sirve")
                    continue
                if served is None:
                    # La sonda no concluyó: no se descarta la fuente, se guarda
                    # por si ninguna otra responde.
                    errors.append(f"{provider}: la playlist no se pudo comprobar")
                    if unproven is None:
                        unproven = (src, data, provider)
                    continue
                subs = [
                    Subtitle(url=s["url"], lang=(s.get("lang") or s.get("language") or "").lower())
                    for s in (data.get("subtitles") or [])
                    if s.get("url")
                ]
                _preferred_provider = provider
                return Source(
                    url=src["url"],
                    quality=src.get("quality") or "",
                    server=src.get("server") or "",
                ), subs
        errors.append(f"{provider}: {data.get('error') or 'sin fuentes'}")

    if unproven is not None:
        src, data, provider = unproven
        subs = [
            Subtitle(url=s["url"], lang=(s.get("lang") or s.get("language") or "").lower())
            for s in (data.get("subtitles") or [])
            if s.get("url")
        ]
        # No se recuerda como proveedor preferido: su playlist no llegó a
        # comprobarse, así que no hay evidencia de que sirva para el siguiente.
        return Source(
            url=src["url"], quality=src.get("quality") or "", server=src.get("server") or ""
        ), subs

    detail = "; ".join(errors[-3:])
    raise FrameXError(f"Sin fuentes HLS para {item.title}: {detail}")


def _stream_attempts(
    item: Item, provider: str = "auto"
) -> list[tuple[str, Item]]:
    """`(fuente, item con el id de esa fuente)` a probar, en orden.

    Con `source_ids` cada intento lleva el id de **su** fuente: pasar el mismo
    item a todas construía la URL de la segunda con el slug de la primera. Sin
    `source_ids` se conserva el comportamiento anterior (`item.sources`).
    """
    pairs = _ordered_source_ids(getattr(item, "source_ids", ()) or ())
    if pairs:
        return [(name, replace(item, id=ident)) for name, ident in pairs]
    return [(name, item) for name in item_providers(item, provider)]


def stream_with_fallback(
    item: Item,
    season: int | None,
    episode: int | None,
    provider: str = "auto",
    on_step: callable | None = None,
    audio: str | None = None,
    consent: bool = False,
) -> tuple[Source, list[Subtitle], str]:
    """Pide el stream probando las fuentes del item en orden hasta que una sirva.

    Cada fuente se prueba con el `id` que le corresponde (`source_ids`); sin
    `source_ids` se usa el item tal cual, como antes. Devuelve
    `(source, subtítulos, fuente_usada)`. Si todas fallan, el error agrega los
    motivos (los últimos 3) para que el usuario vea por qué.
    """
    attempts = _stream_attempts(item, provider)
    deadline = scrape_deadline()  # uno para todas las fuentes, no uno por fuente
    errors: list[str] = []
    # Una fuente puede resolver un doblaje cuando se pidió la versión original:
    # se recuerda la primera que resolvió pero no servía, y se sigue probando.
    mismatched: tuple[Source, list[Subtitle], str] | None = None
    for name, candidate in attempts:
        if deadline is not None and deadline - time.monotonic() <= 0:
            errors.append("presupuesto de resolución agotado")
            break
        try:
            source, subtitles = provider_stream(
                candidate, season, episode, name, on_step=on_step, deadline=deadline
            )
            reason = (
                apol.resolved_reason(audio, name, source.server, consent) if audio else None
            )
            if reason:
                errors.append(f"{name}: {reason}")
                if mismatched is None:
                    mismatched = (source, subtitles, name)
                if on_step:
                    on_step({
                        "step": "source_failed",
                        "provider": name,
                        "error": reason,
                        "message": f"{name} no tiene la pista pedida, probando otra fuente",
                    })
                continue
            return source, subtitles, name
        except FrameXError as exc:
            errors.append(f"{name}: {exc}")
            if on_step:
                on_step({
                    "step": "source_failed",
                    "provider": name,
                    "error": str(exc),
                    "message": f"{name} no sirvió, probando otra fuente",
                })

    if mismatched is not None:
        # Ninguna fuente tiene la pista pedida: se devuelve la que resolvió para
        # que el llamador explique la decisión de idioma con sus audios reales.
        return mismatched

    detail = "; ".join(errors[-3:]) or "sin fuentes configuradas"
    raise FrameXError(f"ninguna fuente resolvió {display_title(item)}: {detail}")


# --------------------------------------------------------------------- playlist


def fetch_playlist(url: str, _depth: int = 0, headers: dict | None = None) -> list[tuple[str, float]]:
    r = _http_get(url, headers={**HEADERS, **(headers or {})}, timeout=TIMEOUT)
    r.raise_for_status()
    text = r.text

    # Playlist maestra: elegir la variante de mayor bitrate y bajar su media playlist.
    if "#EXT-X-STREAM-INF" in text:
        if _depth >= 2:
            raise FrameXError("playlist maestra anidada demasiado profunda")
        lines = text.splitlines()
        variants: list[tuple[int, str]] = []
        for i, line in enumerate(lines):
            if not line.startswith("#EXT-X-STREAM-INF"):
                continue
            bw = re.search(r"BANDWIDTH=(\d+)", line)
            uri = next(
                (x.strip() for x in lines[i + 1:] if x.strip() and not x.startswith("#")), None
            )
            if uri:
                variants.append((int(bw.group(1)) if bw else 0, urljoin(url, uri)))
        if not variants:
            raise FrameXError("playlist maestra sin variantes")
        return fetch_playlist(max(variants)[1], _depth + 1, headers)

    segs: list[tuple[str, float]] = []
    dur = 0.0
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            try:
                dur = float(line[8:].split(",")[0])
            except ValueError:
                dur = 0.0
        elif line and not line.startswith("#"):
            # VOE sirve segmentos relativos: resolverlos contra la playlist.
            segs.append((urljoin(url, line), dur))
            dur = 0.0
    if not segs:
        raise FrameXError("Playlist HLS vacía o inválida")
    return segs


def estimate_bytes(segments: list[tuple[str, float]], headers: dict | None = None) -> int:
    """Estimación por muestreo del primer segmento (para chequear disco)."""
    total_dur = sum(d for _, d in segments) or 1.0
    first_url, first_dur = segments[0]
    try:
        with _http_get(first_url, headers={**HEADERS, **(headers or {})}, timeout=TIMEOUT, stream=True) as r:
            r.raise_for_status()
            size = int(r.headers.get("Content-Length") or 0)
        if size and first_dur:
            return int(size / first_dur * total_dur)
    except Exception:
        pass
    return 0


def _is_media_chunk(data: bytes) -> bool:
    """Un segmento debe ser TS, MP4/fMP4, WebM o audio; nunca HTML ni un .m3u8.

    Ojo con el tamaño: el último segmento de una playlist puede ser de apenas
    2 paquetes TS (376 B). Se exige el tamaño mínimo real de cada formato, no
    1 KiB a ciegas.
    """
    if not data:
        return False
    if data[:1] == b"\x47":          # MPEG-TS: paquete de 188 B
        return len(data) >= 188
    if data[:4] == b"\x1a\x45\xdf\xa3":  # WebM / Matroska
        return len(data) >= 4
    if len(data) < 1024:             # el resto necesita cabecera reconocible
        return False
    if data[4:8] == b"ftyp":         # MP4 / fMP4
        return True
    if data[:3] == b"ID3" or data[:1] == b"\xff":  # audio
        return True
    return False


def _download_segment(
    idx: int,
    url: str,
    dest: Path,
    total: int,
    state: dict,
    cancel: threading.Event | None = None,
    headers: dict | None = None,
) -> None:
    if cancel and cancel.is_set():
        raise FrameXError("descarga cancelada")
    target = dest / f"{idx:05d}.ts"
    if target.exists() and target.stat().st_size > 1024:
        state["done"] += 1
        return
    last: Exception | None = None
    for attempt in range(1, SEGMENT_ATTEMPTS + 1):
        try:
            r = _http_get(url, headers={**HEADERS, **(headers or {})}, timeout=TIMEOUT)
            r.raise_for_status()
            if not _is_media_chunk(r.content):
                raise FrameXError(
                    f"segmento {idx} con contenido inesperado ({r.headers.get('content-type')}, "
                    f"{len(r.content)} B, inicia {r.content[:12]!r})"
                )
            tmp = target.with_suffix(".part")
            tmp.write_bytes(r.content)
            tmp.replace(target)
            state["done"] += 1
            state["bytes"] += len(r.content)
            return
        except Exception as exc:
            last = exc
            if attempt < SEGMENT_ATTEMPTS:
                time.sleep(min(2 * attempt, 8))
    raise FrameXError(f"segmento {idx} falló tras {SEGMENT_ATTEMPTS} intentos: {last}")


def download_segments(
    segments: list[tuple[str, float]],
    workdir: Path,
    workers: int = DEFAULT_WORKERS,
    progress: callable | None = None,
    cancel: threading.Event | None = None,
    headers: dict | None = None,
) -> Path:
    total = len(segments)
    state = {"done": 0, "bytes": 0}
    # Ventana acotada: permite cancelar sin esperar a que se vacíe toda la cola.
    window = max(workers * 2, 4)
    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, total, window):
            if cancel and cancel.is_set():
                raise FrameXError("descarga cancelada")
            batch = [(i, segments[i][0]) for i in range(start, min(start + window, total))]
            jobs = [
                pool.submit(_download_segment, i, url, workdir, total, state, cancel, headers)
                for i, url in batch
            ]
            for job in futures.as_completed(jobs):
                job.result()
                if progress:  # se reporta desde el hilo principal (seguro para SQLite)
                    progress({"phase": "segments", "done": state["done"], "total": total, "bytes": state["bytes"]})
    concat = workdir / "concat.ts"
    with concat.open("wb") as out:
        for i in range(total):
            part = workdir / f"{i:05d}.ts"
            if not part.exists():
                raise FrameXError(f"falta el segmento {i}")
            with part.open("rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)
    return concat


def remux(concat: Path, target: Path) -> None:
    library_dir(target.parent)
    tmp = target.with_suffix(".part.mp4")
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(concat), "-c", "copy", "-bsf:a", "aac_adtstoasc", str(tmp),
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=REMUX_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        tmp.unlink(missing_ok=True)
        raise FrameXError(f"ffmpeg no terminó en {REMUX_TIMEOUT} s: remux abortado")
    if result.returncode != 0:
        tmp.unlink(missing_ok=True)
        detail = (result.stderr or "").strip().splitlines()[-3:]
        raise FrameXError(f"ffmpeg falló ({result.returncode}): {' | '.join(detail)}")
    if not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise FrameXError("ffmpeg no generó salida")
    tmp.replace(target)
    library_file(target)


def verify(path: Path) -> tuple[float, str | None]:
    """Devuelve (duración_seg, error). Duración 0 o error => archivo inválido."""
    if not path.exists() or path.stat().st_size == 0:
        return 0.0, "archivo inexistente o vacío"
    try:
        r = subprocess.run(
            [ffprobe_bin(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        duration = float((r.stdout or "0").strip() or 0)
        if duration <= 0:
            return 0.0, "duración 0"
        return duration, None
    except Exception as exc:
        return 0.0, str(exc)


def download_subtitle(url: str, target: Path) -> Path | None:
    """Descarga el subtítulo y lo guarda como <target>.srt o <target>.vtt.

    `target` ya incluye el idioma (ej. "Movie (1999).es"); no se le quita sufijo.
    """
    try:
        r = _http_get(url, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        text = r.text.strip()
        if not text or "-->" not in text[:2000]:
            return None
        if text.startswith("WEBVTT"):
            path = Path(str(target) + ".vtt")
            path.write_text(text, encoding="utf-8")
        else:
            path = Path(str(target) + ".srt")
            path.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
        return library_file(path)
    except Exception:
        return None


# ------------------------------------------------------------------------- rutas


def enabled_sources() -> tuple[str, ...]:
    """Fuentes que `auto` puede consultar, en el orden estable de PROVIDERS."""
    enabled = set(vfc.value("sources"))
    return tuple(provider for provider in PROVIDERS if provider in enabled)


def work_root(root: Path | None = None) -> Path:
    """Directorio de trabajo para segmentos (nunca /tmp: suele ser tmpfs pequeño)."""
    root = root or media_root()
    override, origin = vfc.resolve("work_dir")
    path = Path(override).expanduser() if origin != "default" else root / ".framextv-tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def media_root() -> Path:
    return Path(vfc.value("media_root")).expanduser()


# Plex lee la biblioteca con su propio usuario (grupo `plex`): el umask de quien
# invoca el CLI no puede decidir si un archivo se puede ver.
LIBRARY_DIR_MODE = 0o2775   # setgid + grupo: hace falta para **atravesar** la carpeta
LIBRARY_FILE_MODE = 0o644   # legible por el grupo aunque el umask sea 0077


def _chmod(path: Path, mode: int) -> None:
    """Ajusta el modo sin tumbar una descarga ya terminada si el FS no lo permite."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def library_dir(path: Path) -> Path:
    """Crea `path` (y sus padres) y deja 0o2775 en cada directorio **nuevo**.

    `mkdir` respeta el umask: con 0077 la carpeta de la película queda en 0700 y
    el usuario `plex` no puede ni entrar, aunque el `.mp4` sea 0644. Los
    directorios que ya existen no se tocan (solo se ajusta lo que crea esta
    llamada), así que la raíz de la biblioteca conserva sus permisos.
    """
    path = Path(path)
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:  # raíz inalcanzable: nada que crear
            break
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:  # otra descarga lo creó a la vez
            continue
        _chmod(directory, LIBRARY_DIR_MODE)
    return path


def library_file(path: Path) -> Path:
    """Deja el artefacto en 0o644 de forma explícita, sin depender del umask."""
    _chmod(path, LIBRARY_FILE_MODE)
    return path


def sanitize(name: str, max_len: int = 150) -> str:
    name = unicodedata.normalize("NFC", name or "")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:max_len].strip(" .") or "sin-titulo"


def display_title(item: Item) -> str:
    return f"{item.title} ({item.year})" if item.year else item.title


def movie_target(item: Item, root: Path | None = None) -> Path:
    root = root or media_root()
    label = sanitize(display_title(item))
    return root / "movies" / label / f"{label}.mp4"


def episode_target(show: Item, season: int, episode: int, name: str = "", root: Path | None = None) -> Path:
    root = root or media_root()
    show_dir = sanitize(display_title(show))
    title = sanitize(name) if name else f"Episode {episode}"
    filename = f"{show_dir} - S{season:02d}E{episode:02d} - {title}.mp4"
    return root / "tv" / show_dir / f"Season {season:02d}" / filename


# ------------------------------------------------------------------- consultas


_EPISODE_PATTERNS = [
    re.compile(r"\bs(\d{1,2})e(\d{1,3})\b", re.I),
    re.compile(r"\b(\d{1,2})x(\d{1,3})\b", re.I),
]
_SEASON_PATTERNS = [
    re.compile(r"\bs(\d{1,2})\b", re.I),
    re.compile(r"\btemporada\s+(\d{1,2})\b", re.I),
    re.compile(r"\bseason\s+(\d{1,2})\b", re.I),
]


def parse_query(text: str) -> tuple[str, int | None, int | None]:
    """'breaking bad s3' -> ('breaking bad', 3, None); 'bb s2e5' -> ('bb', 2, 5)."""
    query = " ".join(text.split()).strip()
    for pat in _EPISODE_PATTERNS:
        m = pat.search(query)
        if m:
            season, episode = int(m.group(1)), int(m.group(2))
            rest = (query[: m.start()] + query[m.end():]).strip(" -,")
            return rest or query, season, episode
    for pat in _SEASON_PATTERNS:
        m = pat.search(query)
        if m:
            season = int(m.group(1))
            rest = (query[: m.start()] + query[m.end():]).strip(" -,")
            return rest or query, season, None
    return query, None, None


def pick_subtitle(subs: list[Subtitle], lang: str | None) -> Subtitle | None:
    if not lang:
        return None
    wanted = normalize_lang(lang)
    for s in subs:
        if normalize_lang(s.lang) == wanted:
            return s
    return None


_LANG_NAMES = {
    "english": "en", "spanish": "es", "espanol": "es", "español": "es",
    "french": "fr", "german": "de", "italian": "it", "portuguese": "pt",
    "russian": "ru", "japanese": "ja", "korean": "ko", "chinese": "zh",
    "latino": "es", "castellano": "es",
}


def normalize_lang(code: str) -> str:
    code = (code or "").strip().lower()
    return _LANG_NAMES.get(code, code.split("-")[0])


@dataclass(frozen=True)
class SubtitleTrack:
    url: str
    lang: str = ""
    name: str = ""


def parse_subtitle_tracks(text: str, base_url: str) -> list[SubtitleTrack]:
    """Extrae las pistas nativas `#EXT-X-MEDIA:TYPE=SUBTITLES` de un master playlist."""
    tracks: list[SubtitleTrack] = []
    for line in text.splitlines():
        if not line.startswith("#EXT-X-MEDIA") or "TYPE=SUBTITLES" not in line:
            continue
        attrs = dict(re.findall(r'([A-Z-]+)="([^"]*)"', line))
        uri = attrs.get("URI")
        if not uri:
            continue
        tracks.append(
            SubtitleTrack(
                url=urljoin(base_url, uri),
                lang=attrs.get("LANGUAGE") or attrs.get("NAME") or "",
                name=attrs.get("NAME") or "",
            )
        )
    return tracks


def fetch_subtitle_tracks(url: str) -> list[SubtitleTrack]:
    try:
        r = _http_get(url, headers=HEADERS, timeout=TIMEOUT)
        if r.ok and "#EXT-X-MEDIA" in r.text:
            return parse_subtitle_tracks(r.text, url)
    except Exception:
        pass
    return []


def _clean_vtt(text: str) -> str:
    keep = []
    for line in text.replace("\r\n", "\n").split("\n"):
        head = line.strip().upper()
        if head.startswith("WEBVTT") or head.startswith("X-TIMESTAMP-MAP"):
            continue
        keep.append(line)
    return "\n".join(keep).strip()


def join_vtt(parts: list[str]) -> str:
    """Une segmentos WebVTT en un único archivo descartando cabeceras repetidas."""
    cleaned = [_clean_vtt(p) for p in parts if p and p.strip()]
    return "WEBVTT\n\n" + "\n\n".join(cleaned) + "\n"


def download_native_subtitle(track: SubtitleTrack, target: Path) -> Path | None:
    """Baja una pista de subtítulos del manifiesto (perfectamente sincronizada)."""
    try:
        r = _http_get(track.url, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        text = r.text
        if "#EXTM3U" in text:  # media playlist de segmentos WebVTT
            urls = [
                urljoin(track.url, line.strip())
                for line in text.splitlines()
                if line.strip() and not line.startswith("#")
            ]
            parts = []
            for seg_url in urls:
                seg = _http_get(seg_url, headers=HEADERS, timeout=TIMEOUT)
                seg.raise_for_status()
                parts.append(seg.text)
            if not parts:
                return None
            content = join_vtt(parts)
        elif "-->" in text[:4000]:
            content = text if text.lstrip().startswith("WEBVTT") else join_vtt([text])
        else:
            return None
        path = Path(str(target) + ".vtt")
        path.write_text(content, encoding="utf-8")
        return library_file(path)
    except Exception:
        return None


# ------------------------------------------------------------------- descargas


def _download_one(
    item: Item,
    target: Path,
    season: int | None,
    episode: int,
    episode_name: str,
    subs_lang: str | None,
    limit: float | None,
    workers: int,
    progress: callable | None,
    cancel: threading.Event | None,
    force: bool = False,
    root: Path | None = None,
    provider: str = "framextv",
    audio: str | None = None,
    consent: bool = False,
) -> tuple[Path, float]:
    if target.exists() and not force:
        duration, err = verify(target)
        if duration > 0:
            raise _AlreadyHave(target, duration)

    def _step(evt: dict) -> None:
        if progress:
            progress({"phase": "step", **evt})

    # Se prueban las fuentes del item en orden hasta que una resuelva el stream.
    source, subtitles, used = stream_with_fallback(
        item, season, episode, provider, on_step=_step, audio=audio, consent=consent
    )

    # `extract_episode.extract` prueba las etiquetas de la página en orden: si el
    # embed pedido se cayó, puede resolver otra pista (o el inglés de framextv).
    # Eso se corta aquí, antes de bajar un solo segmento.
    if audio:
        reason = apol.resolved_reason(audio, used, source.server, consent)
        if reason:
            raise AudioDecisionRequired({
                "ok": False,
                "reason": reason,
                "needs_decision": True,
                "requested_audio": audio,
                "audios": [{
                    "source": used,
                    "audio": source.server or apol.UNKNOWN,
                    "label": f"pista resuelta por {used}",
                    "url": None,
                }],
                "chosen": None,
                "consent": "--fuente framextv" if consent else None,
                "sources": [used],
            })

    # Las fuentes scrapeadas no traen pistas de subtítulos: pedirlos solo genera
    # fallbacks inútiles, así que la política de subtítulos es exclusiva de framextv.
    if used != "framextv":
        subs_lang = None

    segments = fetch_playlist(source.url, headers=source.headers)
    if limit:
        cut, acc = [], 0.0
        for seg in segments:
            if acc >= limit:
                break
            cut.append(seg)
            acc += seg[1]
        segments = cut

    estimated = estimate_bytes(segments, source.headers)
    work = work_root(root)
    if estimated:
        free_target = shutil.disk_usage(target.parent if target.parent.exists() else (root or media_root())).free
        free_work = shutil.disk_usage(work).free
        free = min(free_target, free_work)
        if estimated > free:
            raise FrameXError(
                f"espacio insuficiente: estimado {estimated / 1e9:.1f} GB, libre {free / 1e9:.1f} GB"
            )

    with tempfile.TemporaryDirectory(prefix="framextv_", dir=str(work)) as tmp:
        concat = download_segments(segments, Path(tmp), workers=workers, progress=progress, cancel=cancel,
                                   headers=source.headers)
        if progress:
            progress({"phase": "remux", "target": target})
        remux(concat, target)

    duration, err = verify(target)
    if duration <= 0:
        target.unlink(missing_ok=True)
        raise FrameXError(f"archivo inválido tras remux: {err}")
    if subs_lang:
        wanted = normalize_lang(subs_lang)
        # 1) pista nativa del manifiesto: misma fuente, sin desfase
        native = [t for t in fetch_subtitle_tracks(source.url) if normalize_lang(t.lang) == wanted]
        saved = None
        if native:
            saved = download_native_subtitle(
                native[0], target.with_name(f"{target.stem}.{wanted}")
            )
        # 2) fallback: OpenSubtitles que expone la API
        if not saved:
            sub = pick_subtitle(subtitles, subs_lang)
            if sub:
                download_subtitle(sub.url, target.with_name(f"{target.stem}.{normalize_lang(sub.lang)}"))
    return target, duration


class _AlreadyHave(Exception):
    def __init__(self, path: Path, duration: float):
        self.path = path
        self.duration = duration


def existing_series_dir(conn, item: "Item") -> Path | None:
    """Reusa la carpeta de una serie ya presente, aunque venga de otra fuente.

    frameXTV la nombra "SHOW (Año)" y seriesflix "Show": sin esto, Jellyfin vería
    dos series distintas para el mismo título.
    """
    if conn is None:
        return None
    wanted = reg.normalize(item.title)
    rows = conn.execute(
        "SELECT target_path FROM downloads WHERE media_type='tv' AND status='ready'"
    ).fetchall()
    for row in rows:
        path = Path(row["target_path"])
        if len(path.parents) < 3:
            continue
        show_dir = path.parents[1]
        name = re.sub(r"\s*\(\d{4}\)$", "", show_dir.name)
        if reg.normalize(name) == wanted and show_dir.is_dir():
            return show_dir
    return None


def plan_item(
    item: Item,
    season: int | None,
    episode: int | None,
    *,
    root: Path | None = None,
    provider: str = "framextv",
    conn=None,
) -> tuple[str, str, list[tuple[Path, int | None, int, str]]]:
    """Destinos de lo pedido sin descargar: `(kind, detail, plan)`.

    `plan` es una lista de `(destino, temporada, episodio, nombre)`. Es la única
    fuente de verdad de las rutas: la usan `download_item` y `--dry-run`, así el
    plan que se imprime es exactamente el que se escribiría.
    """
    if not item.is_series:
        return "película", display_title(item), [(movie_target(item, root), None, 0, "")]

    available = provider_seasons(item, provider)
    s = season or 1
    if s not in available:
        raise FrameXError(f"temporada {s} inexistente; disponibles: {available}")
    if episode:
        name = ""
        try:  # nombre real del episodio para el nombre de archivo
            for candidate in provider_episodes(item, s, provider):
                if candidate.number == episode:
                    name = candidate.name
                    break
        except FrameXError:
            pass
        eps = [Episode(number=episode, name=name)]
    else:
        eps = provider_episodes(item, s, provider)
        if not eps:
            raise FrameXError(f"la temporada {s} no tiene episodios")
    show_dir = existing_series_dir(conn, item)
    plan: list[tuple[Path, int | None, int, str]] = []
    for ep in eps:
        if show_dir:  # adoptar la carpeta existente (misma serie, otra fuente)
            name = sanitize(ep.name) if ep.name else f"Episode {ep.number}"
            target = (
                show_dir / f"Season {s:02d}"
                / f"{show_dir.name} - S{s:02d}E{ep.number:02d} - {name}.mp4"
            )
        else:
            target = episode_target(item, s, ep.number, ep.name, root)
        plan.append((target, s, ep.number, ep.name))
    return "serie", f"{display_title(item)} — temporada {s}", plan


def download_item(
    item: Item,
    text: str,
    season: int | None,
    episode: int | None,
    *,
    root: Path | None = None,
    subs_lang: str | None = None,
    limit: float | None = None,
    workers: int = DEFAULT_WORKERS,
    progress: callable | None = None,
    cancel: threading.Event | None = None,
    force: bool = False,
    source: str = "cli",
    track: bool = True,
    provider: str = "framextv",
    decision: dict | None = None,
) -> Result:
    """Descarga un Item ya resuelto (no busca ni desambigua).

    Es el cuerpo de `download_query` sin la resolución: quien ya eligió un
    candidato (por ejemplo con `--pick`) lo pasa aquí y no se vuelve a resolver.
    La primera fuente de `item.sources` manda; el resto se prueban como fallback
    al resolver el stream. `decision` es la decisión de idioma ya tomada: se
    anuncia por `progress` antes de bajar nada y fija la pista aceptada.
    """
    providers = item_providers(item, provider)
    provider = providers[0]  # temporadas/episodios se piden a la fuente del id
    if decision and not decision.get("ok"):
        raise AudioDecisionRequired(decision, item=item)
    if decision and progress:
        progress({"phase": "audio", "audio": decision})
    if progress:
        progress({"phase": "item", "item": item, "season": season, "episode": episode})

    conn = reg.connect() if track else None

    # Plan de archivos antes de descargar: permite registrar todo como 'queued'.
    kind, detail, plan = plan_item(
        item, season, episode, root=root, provider=provider, conn=conn
    )

    batch_id = None
    if conn is not None:
        batch_id = uuid.uuid4().hex[:12]
        reg.register(
            conn,
            query=text,
            source=source,
            item=item,
            targets=[
                {"target_path": str(target), "season": s_, "episode": e_}
                for target, s_, e_, _ in plan
            ],
            batch_id=batch_id,
        )

    outputs: list[Path] = []
    failures: list[str] = []
    skipped: list[Path] = []
    durations: dict[Path, float] = {}
    last_flush = {"t": 0.0}

    def mark(target: Path, status: str, **fields) -> None:
        if conn is not None:
            try:
                reg.set_status(conn, target, status, **fields)
            except Exception:
                pass

    def one(target: Path, s: int | None, e: int, ename: str) -> bool:
        mark(target, "downloading")

        def tracked(evt: dict) -> None:
            if progress:
                progress(evt)
            if conn is not None and evt.get("phase") == "segments":
                now = time.monotonic()
                if now - last_flush["t"] >= 8:  # no escribir 878 veces por película
                    last_flush["t"] = now
                    try:
                        reg.set_progress(
                            conn, target, evt["done"] / max(evt["total"], 1), evt.get("bytes", 0)
                        )
                    except Exception:
                        pass

        try:
            path, duration = _download_one(
                item, target, s, e, ename, subs_lang, limit, workers, tracked, cancel, force, root,
                provider,
                audio=(decision or {}).get("requested_audio"),
                consent=bool((decision or {}).get("consent")),
            )
            outputs.append(path)
            durations[path] = duration
            mark(target, "ready", bytes=path.stat().st_size, duration=duration)
            return True
        except AudioDecisionRequired:
            raise  # falta una decisión de idioma: aborta todo, no es un fallo local
        except _AlreadyHave as have:
            skipped.append(have.path)
            mark(target, "ready", bytes=have.path.stat().st_size, duration=have.duration)
            if progress:
                progress({"phase": "skipped", "target": have.path, "duration": have.duration})
            return True
        except FrameXError as exc:
            failures.append(f"{target.name}: {exc}")
            mark(target, "failed", error=str(exc))
            if progress:
                progress({"phase": "failure", "target": target, "message": str(exc)})
            return False
        except Exception as exc:  # un fallo inesperado no debe abortar la temporada
            detail_err = f"{type(exc).__name__}: {exc}"
            failures.append(f"{target.name}: {detail_err}")
            mark(target, "failed", error=detail_err)
            if progress:
                progress({"phase": "failure", "target": target, "message": detail_err})
            return False

    aborted = False
    try:
        for i, (target, s_, e_, ename) in enumerate(plan, start=1):
            if cancel and cancel.is_set():
                failures.append("cancelado por el usuario")
                break
            if item.is_series and progress:
                progress({
                    "phase": "episode", "index": i, "count": len(plan),
                    "season": s_, "episode": e_, "name": ename,
                })
            one(target, s_, e_, ename)
    except AudioDecisionRequired:
        aborted = True
        raise
    finally:
        if conn is not None:
            if batch_id and (aborted or (cancel and cancel.is_set())):
                reg.cancel_pending_rows(conn, batch_id)
            conn.close()

    ok = not failures and bool(outputs or skipped)
    return Result(ok, detail, kind, outputs, failures, skipped, audio=decision,
                  durations=durations)


def _resolve_query(
    text: str, pick: int, provider: str
) -> tuple[str, str, Item, list[Item], int | None, int | None]:
    """`(término, fuente, item, candidatos, temporada, episodio)` desambiguado."""
    term = parse_query(text)[0]
    if not term:
        raise FrameXError("consulta vacía")
    provider = (provider or "auto").strip().lower()
    item, candidates, season, episode = resolve_item(text, provider, pick)
    if pick == 0 and _is_ambiguous(term, candidates):
        # Coincidencia única se resuelve sola; varias opciones se preguntan.
        raise AmbiguousQuery(term, candidates)
    return term, provider, item, candidates, season, episode


def plan_query(
    text: str,
    *,
    root: Path | None = None,
    pick: int = 0,
    provider: str = "auto",
    audio: str | None = None,
) -> tuple[Item, list[Item], str, str, list[tuple[Path, int | None, int, str]], dict]:
    """Resuelve el texto y devuelve el plan de archivos, **sin descargar nada**.

    Incluye la decisión de idioma (S9) para que `--dry-run` pueda anunciar la
    pista elegida, o el bloqueo, antes de resolver un solo stream.
    """
    _term, fuente, item, candidates, season, episode = _resolve_query(text, pick, provider)
    # Igual que `download_item`: temporadas/episodios se piden a la fuente del id,
    # porque `auto` no es un módulo adaptador.
    provider = item_providers(item, provider)[0]
    kind, detail, plan = plan_item(item, season, episode, root=root, provider=provider)
    decision = audio_decision(
        item, season, episode, requested=audio, provider=fuente, fuente=fuente
    )
    if not decision["ok"]:  # el aviso lista los candidatos que sí tienen la pista
        decision = with_audio_alternatives(
            decision, candidates, item=item, season=season, episode=episode
        )
    return item, candidates, kind, detail, plan, decision


def download_query(
    text: str,
    *,
    root: Path | None = None,
    pick: int = 0,
    subs_lang: str | None = None,
    limit: float | None = None,
    workers: int = DEFAULT_WORKERS,
    progress: callable | None = None,
    cancel: threading.Event | None = None,
    force: bool = False,
    source: str = "cli",
    track: bool = True,
    provider: str = "auto",
    audio: str | None = None,
) -> Result:
    """Resuelve el texto a un Item y delega la descarga en `download_item`.

    Antes de descargar se comprueba el idioma (S9): si no hay pista VO y no se
    pidió otro idioma, lanza `AudioDecisionRequired` sin tocar segmentos.
    """
    _term, provider, item, candidates, season, episode = _resolve_query(
        text, pick, provider
    )
    decision = audio_decision(
        item, season, episode, requested=audio, provider=provider, fuente=provider
    )
    if not decision["ok"]:
        raise AudioDecisionRequired(
            with_audio_alternatives(
                decision, candidates, item=item, season=season, episode=episode
            ),
            item=item,
            candidates=candidates,
        )
    return download_item(
        item, text, season, episode, root=root, subs_lang=subs_lang, limit=limit,
        workers=workers, progress=progress, cancel=cancel, force=force, source=source,
        track=track, provider=provider, decision=decision,
    )


# ------------------------------------------------------------------------- CLI


def _fmt_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def _cli_progress(evt: dict) -> None:
    phase = evt.get("phase")
    if phase == "audio":
        print(f"  audio: {format_audio(evt['audio'])}")
    elif phase == "segments":
        pct = 100 * evt["done"] / max(evt["total"], 1)
        print(f"\r  segmentos {evt['done']}/{evt['total']} ({pct:5.1f}%)", end="", flush=True)
    elif phase == "remux":
        print("\r  remuxeando...                              ", end="", flush=True)
    elif phase == "episode":
        print(f"\n[{evt['index']}/{evt['count']}] S{evt['season']:02d}E{evt['episode']:02d} {evt['name']}")
    elif phase == "skipped":
        print(f"  ya existe: {evt['target']}")
    elif phase == "failure":
        print(f"  ERROR {evt['target'].name}: {evt['message']}")


HISTORY_ICONS = {
    "ready": "✅", "downloading": "⬇️", "queued": "⏳",
    "cancelled": "🛑", "failed": "❌", "deleted": "🗑️",
}


def format_size(n: int | float | None) -> str:
    n = float(n or 0)
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.0f} MB"
    return f"{n / 1024:.0f} KB"


def format_history(rows: list) -> str:
    lines = []
    for r in rows:
        label = r["title"]
        if r["media_type"] == "tv" and r["season"]:
            label += f" S{int(r['season']):02d}E{int(r['episode'] or 0):02d}"
        size = (r["bytes"] or 0) / 1024 / 1024
        size_txt = format_size(r["bytes"])
        pct = f" {r['progress'] * 100:.0f}%" if r["status"] == "downloading" else ""
        created = (r["created_at"] or "")[:16].replace("T", " ")
        lines.append(
            f"{HISTORY_ICONS.get(r['status'], '?')} {label} · {size_txt} · "
            f"{r['status']}{pct} · {created}"
        )
    return "\n".join(lines) if lines else "Sin registros."


def _describe_delete(rows: list) -> str:
    total = sum(r["bytes"] or 0 for r in rows)
    titles = sorted({r["title"] for r in rows})
    head = f"Se moverán a la papelera {len(rows)} archivo(s) ({format_size(total)}):"
    body = [head, *[f"  · {t}" for t in titles[:10]]]
    if len(titles) > 10:
        body.append(f"  · y {len(titles) - 10} más")
    return "\n".join(body)


def format_candidates(text: str, candidates: list[Item], provider: str) -> str:
    """Listado numerado para desambiguar una consulta en el CLI."""
    lines = [f"Consulta ambigua: {text!r}. Elegí una opción:"]
    for index, item in enumerate(candidates, start=1):
        kind = "serie" if item.is_series else "película"
        lines.append(
            f"  {index}. {display_title(item)} · {kind} · {sources_label(item, provider)}"
        )
    lines.append(f"Repetí con --pick N (1-{len(candidates)})")
    return "\n".join(lines)


EXIT_OK = 0        # todo lo pedido está en la biblioteca
EXIT_NOTHING = 1   # nada se hizo: sin resultados o ningún archivo quedó
EXIT_ERROR = 2     # error de uso, consulta ambigua o fuente caída
EXIT_AUDIO = 3     # decisión de idioma requerida: nada se descargó


def _quiet_stdout(enabled: bool):
    """Con `--json`, cualquier print() de las librerías va a stderr, no a stdout."""
    return contextlib.redirect_stdout(sys.stderr) if enabled else contextlib.nullcontext()


def item_payload(item: Item) -> dict:
    """Un candidato en JSON: título, año, tipo y fuentes que lo tienen."""
    return {
        "title": item.title,
        "year": item.year,
        "type": item.type,
        "sources": list(item.sources),
    }


def json_payload(
    query: str,
    root: Path,
    *,
    ok: bool,
    dry_run: bool = False,
    item: Item | None = None,
    candidates: list[Item] | None = None,
    plan: list | None = None,
    result: Result | None = None,
    error: str | None = None,
    decision: dict | None = None,
) -> dict:
    """Envoltorio JSON estable del CLI (`--json`): un objeto con claves fijas.

    Siempre lleva las mismas claves (vacías si no aplican) para que un agente no
    tenga que adivinar la forma según el resultado. Las claves de audio (S9)
    describen qué pista se usó, o por qué hubo que parar.
    """
    decision = decision or {}
    payload = {
        "ok": ok,
        "query": query,
        "root": str(root),
        "dry_run": dry_run,
        "item": item_payload(item) if item is not None else None,
        "candidates": [item_payload(c) for c in (candidates or [])],
        "targets": [
            {"path": str(target), "season": season, "episode": episode, "name": name}
            for target, season, episode, name in (plan or [])
        ],
        "requested_audio": decision.get("requested_audio"),
        "chosen_audio": decision.get("chosen"),
        "audios": list(decision.get("audios") or []),
        "alternatives": list(decision.get("alternatives") or []),
        "needs_decision": bool(decision.get("needs_decision")),
        "reason": decision.get("reason"),
        "consent": decision.get("consent"),
        "outputs": [],
        "skipped": [],
        "failures": [],
        "error": error,
    }
    if result is not None:
        outputs = []
        for path in result.outputs:
            duration = result.duration_of(path)
            outputs.append({
                "path": str(path),
                "bytes": path.stat().st_size if path.exists() else 0,
                "duration": round(duration, 3),
            })
        payload["outputs"] = outputs
        payload["skipped"] = [str(p) for p in result.skipped]
        payload["failures"] = list(result.failures)
    return payload


def format_plan(kind: str, detail: str, root: Path, plan: list, decision: dict | None = None) -> str:
    """Plan legible de `--dry-run`: título resuelto, pista y destinos, sin descargar."""
    lines = [f"Plan ({kind}): {detail}"]
    if decision:
        lines.append(f"  audio: {format_audio(decision)}")
    lines.append(f"  raíz: {root}")
    for index, (target, _s, _e, _name) in enumerate(plan, start=1):
        prefix = f"  {index}. " if len(plan) > 1 else "  "
        lines.append(f"{prefix}{target}")
    lines.append(f"\n{len(plan)} archivo(s). Nada descargado (--dry-run).")
    return "\n".join(lines)


def _cli_audio_decision(args, root: Path, exc: AudioDecisionRequired) -> int:
    """Bloqueo por idioma (salida 3): JSON en stdout si se pidió, texto en stderr."""
    decision = exc.decision
    if args.json:
        print(json.dumps(
            json_payload(args.query or "", root, ok=False, dry_run=args.dry_run,
                         item=exc.item, candidates=exc.candidates,
                         decision=decision, error=audio_reason_text(decision)),
            ensure_ascii=False,
        ))
        print(f"\n{format_audio_block(decision)}", file=sys.stderr)
    else:
        print(format_audio_block(decision))
    return EXIT_AUDIO


def _cli_error(args, root: Path, exc: Exception, code: int) -> int:
    """Reporta un error esperable: JSON en stdout (si se pidió) y texto en stderr."""
    if args.json:
        print(json.dumps(
            json_payload(args.query or "", root, ok=False, dry_run=args.dry_run,
                         error=str(exc)),
            ensure_ascii=False,
        ))
    print(f"\nERROR: {exc}", file=sys.stderr)
    return code


def build_parser() -> argparse.ArgumentParser:
    """Parser del CLI, separado de `main()` para poder probar sus defaults sin red."""
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Configuración:\n"
            "  framextv_dl.py config init|show|status|doctor  (ver docs/CONFIG.md)\n"
            "  Precedencia: flag > VERDUFLIX_* > fichero TOML > default\n"
            "\n"
            "Códigos de salida:\n"
            "  0  éxito: todo lo pedido está en la biblioteca\n"
            "  1  nada hecho: sin resultados o ningún archivo quedó en la biblioteca\n"
            "  2  error: uso inválido, consulta ambigua (--pick) o fuente caída\n"
            "  3  decisión de idioma requerida: no hay pista en el idioma pedido y\n"
            "     no se descargó nada; si otro candidato de esta búsqueda sí la tiene,\n"
            "     se lista con su --pick (ver --audio)\n"
        ),
    )
    ap.add_argument("query", nargs="?", help='título, con "sN" para temporada y "sN eM" para episodio')
    ap.add_argument("--pick", type=int, default=0,
                    help="elegir el resultado N del listado de candidatos (default: coincidencia única)")
    ap.add_argument("--root", help="raíz de biblioteca (default: $VERDUFLIX_MEDIA_ROOT o /srv/media)")
    ap.add_argument("--subs", nargs="?", const="es", default=vfc.value("subs"),
                    help="bajar subtítulos en ese idioma (ej. es)")
    ap.add_argument("--limit", type=float, help="segundos a capturar (prueba, no para biblioteca)")
    ap.add_argument("--workers", type=int, default=vfc.value("workers"),
                    help=f"descargas de segmento en paralelo (default: {vfc.value('workers')}). "
                         "Este host tiene 2 núcleos y 2.9 GiB de RAM: más workers "
                         "no descarga antes, arriesga quedarse sin memoria (OOM)")
    ap.add_argument("--force", action="store_true", help="re-descargar aunque exista")
    ap.add_argument("--fuente", choices=["auto", *PROVIDERS], default="auto",
                    help="fuente de los datos (default: auto = todas, con fallback). "
                         "--fuente framextv es consentimiento explícito para su inglés")
    ap.add_argument("--audio", choices=list(apol.AUDIO_CHOICES), default=vfc.value("audio"),
                    help="idioma de audio aceptado (default: vo = versión original). "
                         "Solo 'vo' autoriza una descarga por sí solo; si no existe y no se "
                         "pide otro idioma, no se descarga nada y se sale con 3. 'any' acepta "
                         "cualquier pista disponible")
    ap.add_argument("--json", action="store_true",
                    help="emitir UN objeto JSON por stdout (nada más; errores a stderr)")
    ap.add_argument("--dry-run", action="store_true",
                    help="resolver consulta y destinos sin descargar ni escribir")
    ap.add_argument("--historial", nargs="?", const=10, type=int, metavar="N",
                    help="mostrar las últimas N descargas")
    ap.add_argument("--borrar", metavar="TEXTO", help="mover a la papelera (requiere --si)")
    ap.add_argument("--si", action="store_true", help="confirmar --borrar")
    ap.add_argument("--purgar", action="store_true", help="borrar definitivamente la papelera")
    ap.add_argument("--importar", action="store_true", help="registrar lo que ya existe en la biblioteca")
    return ap


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "config":  # grupo de configuración (S11)
        return vfc.main(argv[1:])
    try:
        ap = build_parser()
    except vfc.ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    args = ap.parse_args()

    root = Path(args.root).expanduser() if args.root else media_root()

    maintenance = bool(args.historial is not None or args.borrar or args.purgar or args.importar)
    if args.json and maintenance:
        ap.error("--json no aplica a --historial/--borrar/--purgar/--importar")
    if args.dry_run and maintenance:
        ap.error("--dry-run no aplica a --historial/--borrar/--purgar/--importar")

    if maintenance:
        conn = reg.connect()
        try:
            if args.historial is not None:
                print(format_history(reg.history(conn, args.historial)))
            if args.importar:
                count = reg.import_media(conn, root)
                print(f"Importados {count} archivos desde {root}")
            if args.purgar:
                files, size = reg.purge_trash(root)
                print(f"Papelera borrada: {files} archivos, {size / 1024 / 1024 / 1024:.2f} GB")
            if args.borrar:
                term, season, episode = parse_query(args.borrar)
                rows = reg.find(conn, term, season, episode)
                if not rows:
                    print("No hay descargas registradas que coincidan.")
                    return 1
                print(_describe_delete(rows))
                if not args.si:
                    print("\nNo se borró nada. Repetí con --si para confirmar.")
                    return 1
                result = reg.to_trash(root, [r["target_path"] for r in rows])
                trash_map = {str(orig): str(dest) for orig, dest in result["moved"]}
                for row in rows:
                    if row["target_path"] in trash_map:
                        reg.set_status(
                            conn, row["target_path"], "deleted",
                            deleted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            trash_path=trash_map[row["target_path"]],
                        )
                extra = f" + {result['sidecars']} subtítulos/carátulas" if result["sidecars"] else ""
                print(f"\nBorrados {len(trash_map)} archivos ({format_size(result['bytes'])}){extra} -> {result['trash']}")
                for missing in result["missing"]:
                    print(f"  ya no existía: {missing}")
        finally:
            conn.close()
        return 0

    if not args.query:
        ap.error("falta el título (o usá --historial / --borrar / --purgar / --importar)")

    announced = {"audio": False}

    def _progress(evt: dict) -> None:
        if evt.get("phase") == "audio":
            announced["audio"] = True
        _cli_progress(evt)

    progress = None if args.json else _progress
    try:
        with _quiet_stdout(args.json):
            if args.dry_run:
                item, candidates, kind, detail, plan, decision = plan_query(
                    args.query, root=root, pick=args.pick, provider=args.fuente,
                    audio=args.audio,
                )
                result = None
                if not decision["ok"]:
                    raise AudioDecisionRequired(decision, item=item, candidates=candidates)
            else:
                result = download_query(
                    args.query, root=root, pick=args.pick, subs_lang=args.subs,
                    limit=args.limit, workers=args.workers, progress=progress,
                    force=args.force, provider=args.fuente, audio=args.audio,
                )
    except NotFound as exc:
        return _cli_error(args, root, exc, EXIT_NOTHING)
    except AmbiguousQuery as exc:
        if args.json:
            print(json.dumps(
                json_payload(args.query, root, ok=False, dry_run=args.dry_run,
                             candidates=exc.candidates, error=str(exc)),
                ensure_ascii=False,
            ))
            print(f"\nERROR: {exc}", file=sys.stderr)
        else:
            print(format_candidates(exc.text, exc.candidates, args.fuente))
        return EXIT_ERROR
    except AudioDecisionRequired as exc:
        return _cli_audio_decision(args, root, exc)
    except FrameXError as exc:
        return _cli_error(args, root, exc, EXIT_ERROR)

    if args.dry_run:
        if args.json:
            print(json.dumps(
                json_payload(args.query, root, ok=True, dry_run=True, item=item,
                             candidates=candidates, plan=plan, decision=decision),
                ensure_ascii=False,
            ))
        else:
            print(format_plan(kind, detail, root, plan, decision))
        return EXIT_OK

    if args.json:
        print(json.dumps(
            json_payload(args.query, root, ok=result.ok, result=result,
                         decision=result.audio),
            ensure_ascii=False,
        ))
        for failure in result.failures:
            print(f"!!  {failure}", file=sys.stderr)
        return EXIT_OK if result.ok else EXIT_NOTHING

    print()
    if result.audio and not announced["audio"]:  # p. ej. quedó en 'ya existía'
        print(f"  audio: {format_audio(result.audio)}")
    for path in result.outputs:
        duration = result.duration_of(path)
        size = path.stat().st_size / 1024 / 1024
        print(f"OK  {path}  ({size:.1f} MB, {_fmt_duration(duration)})")
    for path in result.skipped:
        print(f"--  ya existía: {path}")
    for failure in result.failures:
        print(f"!!  {failure}", file=sys.stderr)
    return EXIT_OK if result.ok else EXIT_NOTHING


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrumpido", file=sys.stderr)
        sys.exit(130)
