#!/usr/bin/env python3
"""
Extractor determinista de URL canónica m3u8 desde Seriesflix (sin IA).

Flujo (validado en 1x1, 1x2 y solo-leveling-1x1):
  1. HTML del episodio  -> data-url (audio CASTELLANO / servidor Principal) -> nupload
  2. Página de nupload  -> token `sesz` + array base64 ofuscado + resta -> CDN svN.ibra.lat
  3. GET svN.ibra.lat/?s=<sesz> -> 301 Location -> m3u8 canónico
  4. Verificación por contenido (oclusión DMCA y 404/503 transitorios = reintentar)

Uso:
    python3 tools/extract_episode.py https://seriesflixhd.boats/episodio/solo-leveling-1x2/
"""

import argparse
import base64
import re
import sys
import time
import urllib.parse

import requests

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Referer": "https://nupload.top/",
    "Origin": "https://nupload.top",
}

MAX_ATTEMPTS = 6
RETRY_DELAY = 0.6


def _budget_exhausted(deadline: float | None) -> bool:
    """¿Se agotó el presupuesto de tiempo de toda la resolución?

    Un mismo embed se pedía hasta 3 (adaptador) x 6 (aquí) veces; con un único
    `deadline` compartido el peor caso queda acotado en tiempo, no en productos.
    """
    return deadline is not None and time.monotonic() >= deadline


def looks_like_occlusion(data: bytes) -> bool:
    """Oclusión anti-hotlinking: HTML corto 'File deleted by DMCA request'."""
    if len(data) > 2000:
        return False
    low = data.lower()
    return b"file deleted" in low or b"dmca" in low or b"<html" in low


def _budget_timeout(timeout: float, deadline: float | None) -> float:
    """Timeout real de una petición: nunca más de lo que queda de presupuesto.

    Sin truncar: con 1.9 s restantes se piden 1.9 s, no 1. El suelo es mínimo
    (evita un timeout de cero) para no pasarse del presupuesto por redondeo.
    """
    if deadline is None:
        return timeout
    return max(0.05, min(timeout, deadline - time.monotonic()))


def http(url: str, timeout: int = 30, allow_redirects: bool = True, stream: bool = False,
         deadline: float | None = None):
    """GET con la receta completa de headers y reintentos (oclusión + transitorio)."""
    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if _budget_exhausted(deadline):
            raise RuntimeError(f"presupuesto de resolución agotado antes de pedir {url}: {last}")
        # El timeout también se recorta: una petición que arranca con poco
        # presupuesto no puede comerse los 20/30 s completos y pasarse del límite.
        attempt_timeout = _budget_timeout(timeout, deadline)
        try:
            r = requests.get(url, headers=HEADERS, timeout=attempt_timeout,
                             allow_redirects=allow_redirects, stream=stream)
            if r.status_code == 404:
                # Transitorio por conmutación de réplica: reintentar antes de rendirse.
                time.sleep(RETRY_DELAY)
                last = r
                continue
            r.raise_for_status()
            return r
        except requests.exceptions.RequestException as e:
            last = e
            time.sleep(RETRY_DELAY)
    raise RuntimeError(f"fallo tras {MAX_ATTEMPTS} intentos en {url}: {last}")


# Etiquetas de idioma que entiende el parser (bloques del HTML), en orden de
# preferencia. `Principal` es un modificador de la opción dentro del bloque, no
# un idioma más.
AUDIO_PREF = ["castellano", "subtitulado", "espanol", "latino"]
AUDIO_IDIOMA_MAP = {"castellano": "castellano", "espanol": "castellano",
                    "subtitulado": "vose", "latino": "latino"}
UNKNOWN_AUDIO = "unknown"


def _block_text(interior: str) -> str:
    """Texto visible de un bloque, sin etiquetas HTML y con espacios colapsados.

    La lista de opciones (`<ul>`) se descarta: es el selector de servidor, no la
    etiqueta del idioma.
    """
    text = re.sub(r"<ul\b.*?</ul>", " ", interior, flags=re.S | re.I)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def _blocks(html: str) -> list[str]:
    return re.findall(
        r'<button[^>]*class="bstd Button"[^>]*>(.*?)</button>',
        html, re.S | re.I)


def _block_options(interior: str) -> list[tuple[str, str]]:
    """`(data-url crudo, texto visible de la opción)` de un bloque."""
    out = []
    for m in re.finditer(
            r'data-url="([^"]+)"[^>]*>(.*?)(?=</li>|<li|data-url=|$)',
            interior, re.S):
        out.append((m.group(1), _block_text(m.group(2))))
    if not out:
        for m in re.finditer(r'data-url="([^"]+)"', interior):
            out.append((m.group(1), ""))
    return out


def _idioma_de_bloque(interior: str):
    label = _block_text(interior).lower()
    for kw in AUDIO_PREF:
        if kw in label:
            return kw
    return None


def _watch_url(raw: str) -> str | None:
    """URL decodificada de un `data-url`, solo si es una pista /watch/."""
    try:
        decoded = base64.b64decode(raw).decode(errors="ignore")
    except Exception:
        return None
    return decoded if "/watch/" in decoded else None


def pick_nupload_urls(html: str) -> list[tuple[str, str]]:
    """Lista TODOS los candidatos (url decodificada, idioma) en orden de preferencia.

    Seriesflix agrupa por idioma y dentro de cada uno ofrece varias opciones
    (Principal, Waaw, etc.). Si un embed está caído hay que poder probar el
    siguiente, así que aquí se devuelven todos y no solo el primero.
    """
    blocks = _blocks(html)
    bloques = [(_idioma_de_bloque(b), _block_options(b)) for b in blocks]
    bloques = [x for x in bloques if x[0]]

    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(raw: str, audio: str) -> None:
        try:
            decoded = base64.b64decode(raw).decode(errors="ignore")
        except Exception:
            return
        if "/watch/" not in decoded or decoded in seen:
            return
        seen.add(decoded)
        ordered.append((decoded, audio))

    for pref in AUDIO_PREF:
        for bid, ops in bloques:
            if bid != pref:
                continue
            principales = [u for u, t in ops if "principal" in t.lower()]
            resto = [u for u, t in ops if "principal" not in t.lower()]
            for raw in principales + resto:
                add(raw, AUDIO_IDIOMA_MAP.get(pref, pref))

    if not ordered:  # sin bloques de idioma: cualquier data-url /watch/
        for m in re.finditer(r'data-url="([^"]+)"', html):
            add(m.group(1), UNKNOWN_AUDIO)

    return ordered


def scan_audios(html: str) -> list[dict]:
    """Audios que ofrece la página, con la etiqueta real de cada uno.

    Devuelve `{"url", "audio", "label"}` por cada `data-url` /watch/, en el
    orden en que aparecen en la página. `audio` es el id canónico que entiende
    la política (`castellano`, `vose`, `latino`) o `unknown` cuando la etiqueta
    no se reconoce: eso permite avisar al usuario sin inventar un idioma.
    """
    audios: list[dict] = []
    seen: set[str] = set()

    def add(raw: str, audio: str, label: str) -> None:
        url = _watch_url(raw)
        if not url or url in seen:
            return
        seen.add(url)
        audios.append({"url": url, "audio": audio, "label": label})

    for block in _blocks(html):
        label = _block_text(block)
        pref = _idioma_de_bloque(block)
        audio = AUDIO_IDIOMA_MAP.get(pref, UNKNOWN_AUDIO) if pref else UNKNOWN_AUDIO
        for raw, texto in _block_options(block):
            add(raw, audio, f"{label} · {texto}" if texto else label)

    if not audios:  # data-url sueltos, sin bloque de idioma que los agrupe
        for m in re.finditer(r'data-url="([^"]+)"', html):
            add(m.group(1), UNKNOWN_AUDIO, "sin etiqueta reconocible")

    return audios


def pick_nupload_url(html: str) -> tuple[str, str]:
    """Compatibilidad: el primer candidato según la preferencia de idioma."""
    candidates = pick_nupload_urls(html)
    if not candidates:
        raise RuntimeError("no se encontró ningún data-url en el HTML del episodio")
    return candidates[0]


def decode_cdn_root(nupload_html: str) -> str:
    """Devuelve el root del CDN tipo https://svN.ibra.lat/ ."""
    m_sesz = re.search(r'var\s+sesz\s*=\s*"([^"]+)"', nupload_html)
    if not m_sesz:
        raise RuntimeError("no se encontró el token `sesz` en nupload")
    sesz = m_sesz.group(1)

    m_arr = re.search(r'var\s+([A-Za-z_$][\w$]*)\s*=\s*\[([^\]]+)\];', nupload_html)
    m_rest = re.search(r'-\s*(\d{4,})', nupload_html)
    if not m_arr or not m_rest:
        raise RuntimeError("no se encontró array ofuscado/resta en nupload")
    rest = int(m_rest.group(1))

    base = ""
    for v in re.findall(r'"([^"]+)"', m_arr.group(2)):
        try:
            dec = base64.b64decode(v).decode(errors="ignore")
        except Exception:
            continue
        num = int(re.sub(r"\D", "", dec) or 0) - rest
        base += chr(num)
    if not re.search(r"https://sv\d+\.ibra\.lat/?$", base):
        raise RuntimeError(f"root de CDN inesperado: {base!r}")
    return base.rstrip("/"), sesz


def verify_playlist(m3u8_url: str, _depth: int = 0, deadline: float | None = None) -> int:
    """Descarga la playlist y devuelve el nº de segmentos; resuelve masters.

    Algunos CDN entregan un master playlist (#EXT-X-STREAM-INF) con variantes de
    calidad: se elige la de mayor BANDWIDTH y se verifica esa media playlist.
    """
    data = http(m3u8_url, deadline=deadline).content
    if looks_like_occlusion(data):
        raise RuntimeError("playlist con oclusión DMCA tras reintentos")
    text = data.decode("utf-8", errors="ignore")
    if not text.startswith("#EXTM3U"):
        raise RuntimeError(f"respuesta no es m3u8: {text[:80]!r}")

    if "#EXT-X-STREAM-INF" in text:
        if _depth >= 2:
            raise RuntimeError("master playlist anidada demasiado profunda")
        lines = text.splitlines()
        best: tuple[int, str] | None = None
        for i, line in enumerate(lines):
            if not line.startswith("#EXT-X-STREAM-INF"):
                continue
            bw = re.search(r"BANDWIDTH=(\d+)", line)
            uri = next((x.strip() for x in lines[i + 1:] if x.strip() and not x.startswith("#")), None)
            if not uri:
                continue
            cand = (int(bw.group(1)) if bw else 0, urllib.parse.urljoin(m3u8_url, uri))
            if best is None or cand[0] > best[0]:
                best = cand
        if not best:
            raise RuntimeError("master playlist sin variantes")
        return verify_playlist(best[1], _depth + 1, deadline=deadline)

    nseg = len(re.findall(r"\.ts", text))
    if nseg == 0:
        raise RuntimeError("playlist sin segmentos .ts registrados")
    return nseg


def _emit(on_step, **data) -> None:
    """Notifica un paso a quien escucha (CLI); nunca rompe la extracción."""
    if on_step:
        try:
            on_step(data)
        except Exception:
            pass


def extract_source(nupload_url: str, audio: str, on_step=None,
                   deadline: float | None = None) -> tuple[str, int, str]:
    """Resuelve el m3u8 canónico de UNA fuente (token `sesz` de nupload)."""
    _emit(on_step, step="source", audio=audio, message=f"consultando fuente {audio}")
    remaining = None if deadline is None else deadline - time.monotonic()
    if remaining is not None and remaining <= 0:
        raise RuntimeError(f"presupuesto de resolución agotado antes de pedir {nupload_url}")
    timeout = _budget_timeout(30, deadline)
    page = requests.get(nupload_url, headers=HEADERS, timeout=timeout)
    if page.status_code != 200:
        raise RuntimeError(
            f"nupload {audio} devolvió {page.status_code}: {nupload_url}"
        )
    nupload_html = page.text

    if "sesz" in nupload_html:
        _emit(on_step, step="sesz", audio=audio, message="resolviendo CDN (sesz)")
        cdn_root, sesz = decode_cdn_root(nupload_html)
        print(f"[3/4] CDN root   -> {cdn_root}  (sesz={sesz[:8]}…)")
        r = http(cdn_root + "/?s=" + sesz, allow_redirects=False, timeout=20,
                 deadline=deadline)
        if r.status_code not in (301, 302):
            raise RuntimeError(f"sesz->m3u8 devolvió {r.status_code}, no 301")
        loc = r.headers.get("Location", "")
        if ".m3u8" not in loc:
            raise RuntimeError(f"Location sin m3u8: {loc!r}")
    else:
        # El fallback VOE (navegador headless por node) se retiró: exigía login y
        # Chromium, y ya no forma parte de la cadena soportada.
        _emit(on_step, step="source_failed", audio=audio,
              message="nupload sin token sesz (el fallback VOE se retiró)")
        raise RuntimeError(
            f"nupload sin token sesz en {nupload_url}: no hay fuente resoluble "
            "para este audio (el fallback VOE se retiró porque requería login y "
            "Chromium headless)"
        )

    nseg = verify_playlist(loc, deadline=deadline)
    _emit(on_step, step="verified", audio=audio, segments=nseg, message=f"playlist verificada ({nseg} segmentos)")
    return loc, nseg, audio


def extract(episode_url: str, on_step=None, deadline: float | None = None):
    """Prueba las fuentes del episodio en orden hasta que una entregue m3u8."""
    _emit(on_step, step="episode", message="consultando el episodio…")
    print(f"[1/4] episodio   -> {episode_url}")
    remaining = None if deadline is None else deadline - time.monotonic()
    if remaining is not None and remaining <= 0:
        raise RuntimeError(f"presupuesto de resolución agotado antes de pedir {episode_url}")
    timeout = _budget_timeout(30, deadline)
    r = requests.get(episode_url, headers=HEADERS, timeout=timeout)
    html = r.text
    if r.status_code >= 500:
        raise RuntimeError(f"Seriesflix respondió HTTP {r.status_code} (sitio caído o temporal)")
    if len(html) < 2000 or "data-url" not in html:
        raise RuntimeError("HTML del episodio sin data-url (¿Cloudflare o bloqueo?)")

    candidates = pick_nupload_urls(html)
    if not candidates:
        raise RuntimeError("no se encontró ningún data-url en el HTML del episodio")

    errors: list[str] = []
    for index, (nupload_url, audio) in enumerate(candidates, start=1):
        # Siempre se prueba al menos una fuente; el presupuesto corta la cadena
        # de reintentos, nunca la primera oportunidad.
        if index > 1 and _budget_exhausted(deadline):
            raise RuntimeError(
                f"presupuesto de resolución agotado tras {index - 1} fuente(s): "
                + " | ".join(errors[-3:])
            )
        print(f"[2/4] nupload    -> {nupload_url}  (audio {audio})")
        _emit(on_step, step="trying", audio=audio, index=index,
              total=len(candidates), message=f"probando fuente {audio} ({index}/{len(candidates)})")
        try:
            loc, nseg, audio = extract_source(
                nupload_url, audio, on_step=on_step, deadline=deadline
            )
        except Exception as exc:
            errors.append(f"{audio}: {exc}")
            print(f"      fuente {audio} falló: {exc}")
            _emit(on_step, step="source_failed", audio=audio, error=str(exc),
                  message=f"fuente {audio} caída, probando la siguiente…")
            continue
        print(f"[4/4] verificado -> {nseg} segmentos (audio {audio})")
        _emit(on_step, step="done", audio=audio, segments=nseg,
              message=f"{audio}: {nseg} segmentos")
        return loc, nseg, audio

    raise RuntimeError("ninguna fuente sirvió -> " + " | ".join(errors[-3:]))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url", help="URL del episodio, p. ej. .../episodio/solo-leveling-1x2/")
    args = ap.parse_args()

    m3u8_url, nseg, audio = extract(args.url)
    print(f"\nCANONICAL ({nseg} segmentos):")
    print(m3u8_url)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)