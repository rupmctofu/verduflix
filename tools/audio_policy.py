#!/usr/bin/env python3
"""Política de idioma de audio (S9): VO (versión original) por defecto.

VO es el único idioma que autoriza una descarga por sí solo: cualquier otra
pista hay que pedirla explícitamente con `--audio`. La política trabaja
sobre las etiquetas reales que publican las páginas (`CASTELLANO`, `SUBTITULADO`,
`LATINO`, y el modificador `Principal`), nunca sobre una pista asumida.

Una etiqueta que no se reconoce queda como `unknown` y jamás cuenta como VO:
cae en el camino de bloqueo.
"""

DEFAULT_AUDIO = "vo"
AUDIO_CHOICES = ("castellano", "latino", "vose", "vo", "any")

CASTELLANO = "castellano"
LATINO = "latino"
VOSE = "vose"
VO = "vo"
UNKNOWN = "unknown"

# Una pista es aceptable solo si su id está en la tupla pedida. `None` = todas
# (es lo que hace `--audio any`).
ACCEPTED = {
    CASTELLANO: (CASTELLANO,),
    LATINO: (LATINO,),
    VOSE: (VOSE,),
    VO: (VO,),
    "any": None,
}

# Etiquetas de las páginas y del propio CLI: se comparan sin acentos ni mayúsculas.
_ACCENTS = str.maketrans("áéíóúüñ", "aeiouun")


def _normalize(text) -> str:
    return str(text or "").lower().translate(_ACCENTS)


def normalize_request(requested) -> str:
    """Idioma pedido, validado contra `AUDIO_CHOICES` (default VO)."""
    value = _normalize(requested or DEFAULT_AUDIO).strip()
    if value not in AUDIO_CHOICES:
        raise ValueError(
            f"idioma desconocido: {requested!r} (disponibles: {', '.join(AUDIO_CHOICES)})"
        )
    return value


def accepts(audio, requested) -> bool:
    """¿La pista `audio` satisface el idioma `requested`?"""
    try:
        wanted = normalize_request(requested)
    except ValueError:
        return False
    allowed = ACCEPTED[wanted]
    return allowed is None or str(audio or UNKNOWN) in allowed


def select(requested: str, audios: list[dict]) -> dict | None:
    """Primera pista aceptable; entre varias del mismo idioma manda `Principal`."""
    allowed = ACCEPTED[normalize_request(requested)]
    pool = [
        dict(a) for a in (audios or [])
        if allowed is None or str(a.get("audio") or UNKNOWN) in allowed
    ]
    if not pool:
        return None
    if requested == "any":
        for track in pool:  # cualquier pista, pero castellano primero
            if track.get("audio") == CASTELLANO:
                return track
        return pool[0]
    for track in pool:
        if "principal" in _normalize(track.get("label")):
            return track
    return pool[0]


def decide(
    requested,
    audios: list[dict],
    *,
    sources=(),
    explicit_fuente: bool = False,
) -> dict:
    """Decisión completa: `ok`, motivo, idioma pedido, pistas y pista elegida.

    `explicit_fuente` es el consentimiento de `--fuente framextv`: autoriza el
    inglés de framextv cuando es la única fuente y el idioma pedido es
    `castellano`, y queda anotado en `consent`. Nunca autoriza un doblaje por
    defecto: con VO, framextv ya es la pista original y no hace falta consentir
    nada.
    """
    requested = normalize_request(requested)
    audios = [dict(a) for a in (audios or [])]
    sources = [str(s) for s in (sources or []) if s]
    chosen = select(requested, audios)
    reason = None
    consent = None
    if chosen is None and requested == CASTELLANO and explicit_fuente:
        consent = "--fuente framextv"
        chosen = audios[0] if audios else None
    if chosen is None:
        english_only = bool(sources) and all(s == "framextv" for s in sources)
        reason = (
            "english_only_source_requires_confirmation"
            if requested == CASTELLANO and english_only
            else "audio_language_unavailable"
        )
    return {
        "ok": chosen is not None,
        "reason": reason,
        "needs_decision": chosen is None,
        "requested_audio": requested,
        "audios": audios,
        "chosen": chosen,
        "consent": consent,
        "sources": sources,
    }


def resolved_reason(requested, used: str, server: str, consent: bool = False) -> str | None:
    """Motivo por el que la pista ya resuelta no vale; `None` = vale.

    `extract_episode.extract` prueba las etiquetas de la página en orden, así que
    el stream puede acabar viniendo de una pista distinta de la pedida (o de
    framextv, que solo tiene inglés). Esto se comprueba antes de bajar segmentos.
    """
    if used == "framextv":
        if consent or accepts(VO, requested):
            return None
        return "english_only_source_requires_confirmation"
    if accepts(server, requested):
        return None
    return "audio_language_unavailable"
