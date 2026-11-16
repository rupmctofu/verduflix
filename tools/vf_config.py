#!/usr/bin/env python3
"""Configuración de verduflix (S11): fichero TOML y precedencia en un solo sitio.

Precedencia, implementada **solo** en `resolve` y reutilizada por todo el CLI:

    flag > variable de entorno > fichero de configuración > default

La configuración real vive fuera del repositorio (`$VERDUFLIX_CONFIG`, o
`$XDG_CONFIG_HOME/verduflix/config.toml`, o `~/.config/verduflix/config.toml`).
El repositorio solo trae la plantilla `verduflix.example.toml`.

Comandos (también accesibles como `framextv_dl.py config ...`):

    config init [--yes] [--path P]   detecta valores, pregunta lo mínimo y escribe
    config show                      valores efectivos y de dónde sale cada uno
    config status --json             estado para agentes (0 configurado, 1 no)
    config doctor [--json]           valida rutas, permisos y dependencias

Ningún comando usa la red: `config init` jamás descarga ni consulta un dominio,
y este módulo no importa ningún cliente HTTP.
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import audio_policy as apol

BASE = Path(__file__).resolve().parent.parent
CONFIG_ENV = "VERDUFLIX_CONFIG"
CONFIG_NAME = "config.toml"

ALL_SOURCES = ("framextv", "seriesflix", "pelisflix")

# Defaults de fábrica. `work_dir = None` se deriva de `media_root`; `db` apunta
# al registro que el proyecto ya usaba dentro del repositorio.
DEFAULTS = {
    "media_root": "/srv/media",
    "audio": apol.DEFAULT_AUDIO,
    "sources": list(ALL_SOURCES),
    "workers": 2,
    "subs": None,
    "work_dir": None,
    "db": str(BASE / "data" / "framextv.db"),
}
KEYS = tuple(DEFAULTS)

ENV_VARS = {
    "media_root": "VERDUFLIX_MEDIA_ROOT",
    "audio": "VERDUFLIX_AUDIO",
    "sources": "VERDUFLIX_SOURCES",
    "workers": "VERDUFLIX_WORKERS",
    "subs": "VERDUFLIX_SUBS",
    "work_dir": "VERDUFLIX_WORK_DIR",
    "db": "VERDUFLIX_DB",
}

# Sentinel para distinguir "no se pasó el flag" de un valor falsy explícito.
UNSET = object()

MEDIA_CANDIDATES = (Path("/srv/media"),)


class ConfigError(ValueError):
    """Configuración inválida: siempre nombra la clave o el fichero culpable."""


# ------------------------------------------------------------------- resolución


def config_path() -> tuple[Path, str]:
    """Ruta efectiva del fichero y el criterio que la eligió.

    Nunca devuelve una ruta dentro del repositorio por defecto: un repo clonado
    es contenido no confiable y su configuración no se lee de ahí.
    """
    explicit = os.environ.get(CONFIG_ENV)
    if explicit:
        return Path(explicit).expanduser(), CONFIG_ENV
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / "verduflix" / CONFIG_NAME, "XDG_CONFIG_HOME"
    home = os.environ.get("HOME")
    if home:
        return Path(home).expanduser() / ".config" / "verduflix" / CONFIG_NAME, "HOME"
    return Path.home() / ".config" / "verduflix" / CONFIG_NAME, "default"


def _sources(value) -> list[str]:
    if isinstance(value, str):
        value = [chunk.strip() for chunk in value.split(",")]
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) for item in value
    ):
        raise ConfigError(
            '"sources" debe ser una lista de fuentes, por ejemplo '
            '["framextv", "seriesflix", "pelisflix"]'
        )
    cleaned = [item.strip() for item in value if item.strip()]
    unknown = [item for item in cleaned if item not in ALL_SOURCES]
    if unknown:
        raise ConfigError(
            f'"sources" contiene fuente(s) desconocida(s): {", ".join(unknown)} '
            f"(válidas: {', '.join(ALL_SOURCES)})"
        )
    if not cleaned:
        raise ConfigError('"sources" no puede estar vacío')
    return list(dict.fromkeys(cleaned))


def _coerce(key: str, value, sources_as_string: bool = False):
    """Normaliza un valor de cualquier capa; falla con un mensaje accionable.

    `sources_as_string` solo lo usa la capa de entorno (`VERDUFLIX_SOURCES` es
    una lista separada por comas); el fichero TOML debe declarar una lista.
    """
    if key not in DEFAULTS:
        raise ConfigError(f"clave desconocida: {key!r} (válidas: {', '.join(KEYS)})")
    if key in ("media_root", "work_dir", "db"):
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f'"{key}" debe ser una ruta no vacía')
        return value.strip()
    if key == "audio":
        try:
            return apol.normalize_request(value)
        except ValueError as exc:
            raise ConfigError(f'"audio": {exc}') from exc
    if key == "sources":
        if isinstance(value, str) and not sources_as_string:
            raise ConfigError(
                '"sources" debe ser una lista en el fichero TOML, por ejemplo '
                '["framextv", "seriesflix", "pelisflix"]'
            )
        return _sources(value)
    if key == "workers":
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ConfigError(f'"workers" debe ser un entero >= 1 (recibido: {value!r})')
        return value
    if key == "subs":
        if value is None:
            return None
        if not isinstance(value, str):
            raise ConfigError(f'"subs" debe ser un idioma en texto (recibido: {value!r})')
        return value.strip() or None
    raise ConfigError(f"clave sin normalizar: {key!r}")  # pragma: no cover


def _validate(data: dict, path: Path) -> dict:
    if not isinstance(data, dict):  # tomllib siempre devuelve dict
        raise ConfigError(f"{path}: la configuración debe ser una tabla TOML")
    unknown = sorted(set(data) - set(KEYS))
    if unknown:
        raise ConfigError(
            f"{path}: clave(s) desconocida(s): {', '.join(unknown)} "
            f"(válidas: {', '.join(KEYS)})"
        )
    clean = {}
    for key in KEYS:
        if key in data:
            try:
                clean[key] = _coerce(key, data[key])
            except ConfigError as exc:
                raise ConfigError(f"{path}: {exc}") from exc
    return clean


def load(path: Path | None = None) -> dict:
    """Lee y valida el fichero TOML; un fichero ausente es una config vacía."""
    path = Path(path) if path is not None else config_path()[0]
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: TOML inválido: {exc}") from exc
    return _validate(data, path)


def _from_env(key: str, raw: str):
    if key == "workers":
        try:
            numeric = int(raw)
        except ValueError as exc:
            raise ConfigError(
                f"{ENV_VARS[key]}={raw!r}: se esperaba un entero >= 1"
            ) from exc
        return _coerce(key, numeric)
    return _coerce(key, raw, sources_as_string=(key == "sources"))


def resolve(key: str, flag=UNSET, config: dict | None = None) -> tuple[object, str]:
    """Valor efectivo de `key` y su origen: `flag|env|file|default`.

    Es el único lugar donde vive la precedencia. `config` permite reutilizar una
    lectura ya hecha (y validada) en vez de releer el fichero por cada clave.
    """
    if key not in DEFAULTS:
        raise ConfigError(f"clave desconocida: {key!r} (válidas: {', '.join(KEYS)})")
    if flag is not UNSET:
        return _coerce(key, flag), "flag"
    raw = os.environ.get(ENV_VARS[key])
    if raw:  # una variable vacía equivale a no definirla (comportamiento previo)
        return _from_env(key, raw), "env"
    data = load() if config is None else config
    if key in data:
        return data[key], "file"
    default = DEFAULTS[key]
    return (list(default) if isinstance(default, list) else default), "default"


def value(key: str):
    """Valor efectivo sin el origen; `work_dir` se deriva si no está definido."""
    result, _origin = resolve(key)
    if key == "work_dir" and result is None:
        media, _ = resolve("media_root")
        return str(Path(media).expanduser() / ".framextv-tmp")
    return result


def effective(config: dict | None = None) -> dict[str, tuple[object, str]]:
    """Todas las claves con su valor efectivo y su origen (para `config show`)."""
    data = load() if config is None else config
    result: dict[str, tuple[object, str]] = {}
    for key in KEYS:
        current, origin = resolve(key, config=data)
        if key == "work_dir" and current is None:
            media, _ = resolve("media_root", config=data)
            current = str(Path(media).expanduser() / ".framextv-tmp")
        result[key] = (current, origin)
    return result


# ------------------------------------------------------------------- escritura


def _toml_value(value) -> str:
    if isinstance(value, bool):
        raise ConfigError(f"valor booleano no soportado: {value!r}")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise ConfigError(f"valor no representable en TOML: {value!r}")


def render(values: dict) -> str:
    """Genera TOML en texto plano y verifica que `tomllib` lo lee igual."""
    lines = [
        "# verduflix — configuración local",
        "# Generado por `verduflix config init`. No editar a mano: volver a",
        "# ejecutar `config init` (o consultar `config show`).",
        "# Plantilla comentada de referencia: verduflix.example.toml",
        "",
    ]
    for key in KEYS:
        current = values.get(key)
        if current is None:
            continue
        lines.append(f"{key} = {_toml_value(current)}")
    text = "\n".join(lines).rstrip("\n") + "\n"
    expected = {key: val for key, val in values.items() if val is not None}
    parsed = tomllib.loads(text)
    if parsed != expected:  # nunca escribir algo que no vuelve a leerse igual
        raise ConfigError(f"el TOML generado no round-trips: {parsed!r} != {expected!r}")
    return text


def write(path: Path, values: dict) -> Path:
    """Escribe el fichero en 0600, creando los directorios que falten."""
    path = Path(path).expanduser()
    text = render(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)
    return path


# --------------------------------------------------------------------- comandos


def detect_media_root(candidates=None, is_dir=None) -> str:
    """Propone la primera raíz de biblioteca que exista (default: /srv/media)."""
    candidates = tuple(candidates) if candidates is not None else MEDIA_CANDIDATES
    is_dir = is_dir or Path.is_dir
    for candidate in candidates:
        if is_dir(candidate):
            return str(candidate)
    return str(candidates[0])


def detected_defaults() -> dict:
    """Valores que `config init` propone sin preguntar (entorno incluido)."""
    media = os.environ.get(ENV_VARS["media_root"]) or detect_media_root()
    env_audio = os.environ.get(ENV_VARS["audio"])
    env_sources = os.environ.get(ENV_VARS["sources"])
    env_workers = os.environ.get(ENV_VARS["workers"])
    return {
        "media_root": _coerce("media_root", media),
        "audio": _coerce("audio", env_audio) if env_audio else DEFAULTS["audio"],
        "sources": _coerce("sources", env_sources) if env_sources else list(ALL_SOURCES),
        "workers": _from_env("workers", env_workers) if env_workers else DEFAULTS["workers"],
        "subs": os.environ.get(ENV_VARS["subs"]) or None,
        "work_dir": os.environ.get(ENV_VARS["work_dir"]) or None,
        "db": None,  # se deja al default del proyecto: no se fija la ruta del repo
    }


def _ask(label: str, default) -> str:
    answer = input(f"{label} [{default}]: ").strip()
    return answer or str(default)


def _ask_audio(default: str) -> str:
    while True:
        answer = _ask(f"Idioma de audio ({'|'.join(apol.AUDIO_CHOICES)})", default)
        try:
            return _coerce("audio", answer)
        except ConfigError as exc:
            print(f"  {exc}")


def _ask_sources(default: list[str]) -> list[str]:
    while True:
        answer = _ask("Fuentes habilitadas (separadas por coma)", ",".join(default))
        try:
            return _coerce("sources", answer, sources_as_string=True)
        except ConfigError as exc:
            print(f"  {exc}")


def ask_defaults(values: dict) -> dict:
    """Sesión corta: solo lo que no se puede deducir."""
    result = dict(values)
    result["media_root"] = _coerce("media_root", _ask("Raíz de biblioteca", values["media_root"]))
    result["audio"] = _ask_audio(values["audio"])
    result["sources"] = _ask_sources(values["sources"])
    return result


def cmd_init(args) -> int:
    effective_path, source = config_path()
    path = Path(args.path).expanduser() if args.path else effective_path
    if not args.yes and path.exists():
        answer = input(f"{path} ya existe. ¿Sobrescribir? [s/N]: ").strip().lower()
        if answer not in ("s", "si", "sí", "y", "yes"):
            print("No se escribió nada.")
            return 1
    try:
        detected = detected_defaults()
        values = detected if args.yes else ask_defaults(detected)
    except EOFError:
        print(
            "ERROR: no hay entrada interactiva; usá --yes para aceptar los "
            "valores detectados.",
            file=sys.stderr,
        )
        return 2
    written = write(path, values)
    print(f"Ruta efectiva: {effective_path} (criterio: {source})")
    print(f"Escrito: {written} (modo 0600)")
    print("--- contenido ---")
    print(render(values), end="")
    print("--- fin ---")
    if written != effective_path:
        print(f"Para que el CLI use este fichero: export {CONFIG_ENV}={written}")
    return 0


def cmd_show(args) -> int:
    path, source = config_path()
    data = load(path)
    state = "existe" if path.exists() else "no existe"
    print(f"config: {path} ({state}; criterio: {source})")
    for key, (current, origin) in effective(data).items():
        if isinstance(current, list):
            current = ", ".join(current)
        elif current is None:
            current = "(desactivado)"
        print(f"{key:<10} = {current}  [{origin}]")
    return 0


def cmd_status(args) -> int:
    path, source = config_path()
    data = load(path)
    media, _ = resolve("media_root", config=data)
    media_path = Path(media).expanduser()
    missing = [] if media_path.is_dir() else [str(media_path)]
    exists = path.exists()
    configured = exists and not missing
    payload = {
        "configured": configured,
        "path": str(path),
        "path_source": source,
        "exists": exists,
        "missing_paths": missing,
        "sources_enabled": list(resolve("sources", config=data)[0]),
        "media_root": str(media_path),
        "audio": resolve("audio", config=data)[0],
        "workers": resolve("workers", config=data)[0],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"config: {path} ({'existe' if exists else 'no existe'}; criterio: {source})")
        print(f"estado: {'configurado' if configured else 'no configurado'}")
        print(f"media_root: {media_path} ({'ok' if not missing else 'falta'})")
        print(f"sources: {', '.join(payload['sources_enabled'])}")
    return 0 if configured else 1


# ---------------------------------------------------------------------- doctor


def _read_umask() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("Umask:"):
                return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    try:
        current = os.umask(0)
        os.umask(current)
        return current
    except OSError:  # pragma: no cover
        return None


def _plex_probe() -> tuple[str | None, str]:
    """(usuario, motivo) cuando se puede comprobar `plex` con sudo no interactivo."""
    try:
        pwd.getpwnam("plex")
    except KeyError:
        return None, "el usuario 'plex' no existe en este sistema"
    if not shutil.which("sudo"):
        return None, "sudo no está disponible: comprobación como plex omitida"
    try:
        probe = subprocess.run(
            ["sudo", "-n", "-u", "plex", "--", "id", "-un"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"no se pudo ejecutar sudo: {exc}"
    if probe.returncode != 0:
        return None, "sudo no permite -u plex sin contraseña: comprobación omitida"
    return "plex", ""


def _plex_can_read(path: Path, user: str) -> bool | None:
    """True/False, o None si la comprobación no se puede hacer."""
    for flag in ("-r", "-x"):
        try:
            probe = subprocess.run(
                ["sudo", "-n", "-u", user, "--", "test", flag, str(path)],
                capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if probe.returncode != 0:
            return False
    return True


def cmd_doctor(args) -> int:
    path, source = config_path()
    data = load(path)
    checks: list[dict] = []
    blockers: list[str] = []
    warnings: list[str] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})
        if status == "error":
            blockers.append(f"{name}: {detail}")
        elif status == "warning":
            warnings.append(f"{name}: {detail}")

    add(
        "config",
        "ok" if path.exists() else "warning",
        f"{path} ({'existe' if path.exists() else 'no existe'}; criterio: {source})",
    )

    media, _ = resolve("media_root", config=data)
    root = Path(media).expanduser()
    if not root.is_dir():
        add("media_root", "error", f"{root} no existe")
    elif not os.access(root, os.W_OK):
        add("media_root", "error", f"{root} no es escribible por el usuario actual")
    else:
        add("media_root", "ok", f"{root} existe y es escribible")

    existing_library = [root] if root.is_dir() else []
    for name in ("movies", "tv"):
        directory = root / name
        if not directory.exists():
            add(name, "ok", f"{directory} todavía no existe (se crea en la primera descarga)")
            continue
        mode = oct(stat.S_IMODE(directory.stat().st_mode))
        if os.access(directory, os.R_OK | os.X_OK):
            add(name, "ok", f"{directory} es legible y atravesable ({mode})")
            existing_library.append(directory)
        else:
            add(name, "error", f"{directory} no es legible/atravesable ({mode})")

    user, why = _plex_probe()
    if user is None:
        add("plex_read", "warning", why)
    else:
        for directory in existing_library:
            can = _plex_can_read(directory, user)
            if can is True:
                add("plex_read", "ok", f"{user} puede leer y atravesar {directory}")
            elif can is False:
                add("plex_read", "error", f"{user} no puede leer {directory}")
            else:
                add("plex_read", "warning", f"no se pudo comprobar {directory} como {user}")

    umask = _read_umask()
    if umask is None:
        add("umask", "warning", "no se pudo leer el umask del proceso")
    elif umask & 0o011:
        add(
            "umask",
            "warning",
            f"umask {oct(umask)} quita travesía a grupo/otros; usá 0022 "
            "(el CLI fuerza 0644/2775 en lo que crea)",
        )
    else:
        add("umask", "ok", f"{oct(umask)}")

    missing_setgid = [
        str(directory) for directory in existing_library
        if directory.exists() and not directory.stat().st_mode & stat.S_ISGID
    ]
    if missing_setgid:
        add("setgid", "warning", "sin setgid: " + ", ".join(missing_setgid))
    else:
        add("setgid", "ok", "todos los directorios de biblioteca tienen setgid")

    for tool in ("ffmpeg", "ffprobe"):
        found = shutil.which(tool)
        add(tool, "ok" if found else "error", found or f"{tool} no está en PATH")

    payload = {
        "ok": not blockers,
        "config": {"path": str(path), "path_source": source, "exists": path.exists()},
        "checks": checks,
        "blockers": blockers,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        labels = {"ok": "ok", "warning": "aviso", "error": "ERROR"}
        print(f"config: {path} (criterio: {source})")
        for check in checks:
            print(f"[{labels[check['status']]:<5}] {check['name']}: {check['detail']}")
        print(f"\nbloqueos: {len(blockers)}  avisos: {len(warnings)}")
    return 0 if not blockers else 1


# ----------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verduflix config",
        description=(
            "Configuración de verduflix. La configuración real vive fuera del\n"
            "repositorio; este grupo la escribe, la explica y la valida. Ningún\n"
            "comando usa la red."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser(
        "init",
        help="detectar valores, preguntar lo mínimo y escribir el TOML (0600)",
        description=(
            "Detecta raíz de biblioteca, idioma y fuentes, pregunta solo lo que no\n"
            "se puede deducir y escribe el fichero en 0600. Nunca toca la red."
        ),
    )
    init.add_argument("--yes", action="store_true",
                      help="aceptar los valores detectados sin preguntar")
    init.add_argument("--path", help="escribir en esta ruta (default: la ruta efectiva)")
    init.set_defaults(func=cmd_init)

    show = sub.add_parser(
        "show",
        help="valores efectivos y de dónde sale cada uno (flag|env|file|default)",
    )
    show.set_defaults(func=cmd_show)

    status = sub.add_parser(
        "status",
        help="estado como JSON para agentes; 0 configurado, 1 no configurado",
        description=(
            "Un único objeto JSON por stdout cuando se usa --json. Sale con 0 si\n"
            "hay fichero de configuración y la raíz de biblioteca existe; con 1\n"
            "en cualquier otro caso, para que un agente pueda ramificar."
        ),
    )
    status.add_argument("--json", action="store_true",
                        help="un único objeto JSON por stdout")
    status.set_defaults(func=cmd_status)

    doctor = sub.add_parser(
        "doctor",
        help="validar rutas, permisos (plex/umask/setgid) y ffmpeg/ffprobe",
        description=(
            "Comprueba la raíz de biblioteca, los directorios de la biblioteca,\n"
            "la lectura como usuario plex (sudo no interactivo; si no está\n"
            "disponible es un aviso), el umask, el setgid y ffmpeg/ffprobe.\n"
            "Solo sale distinto de 0 ante bloqueos reales."
        ),
    )
    doctor.add_argument("--json", action="store_true",
                        help="un único objeto JSON por stdout")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
