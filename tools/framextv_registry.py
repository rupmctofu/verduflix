#!/usr/bin/env python3
"""Registro persistente de descargas (SQLite, WAL) y papelera reversible.

Tablas:
  downloads          una fila por archivo (película o episodio)
  pending_deletions  acciones de borrado esperando confirmación por botones
  pending_selections candidatos ofrecidos por el bot esperando que se elija uno
  settings           clave/valor (offset, chat, subtítulos, cola del bot)

Estados: queued -> downloading -> ready | cancelled | failed; ready -> deleted.

La papelera vive en <media_root>/.verduflix-trash/<timestamp>/ y usa rename
(mismo filesystem): borrar es instantáneo y reversible.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import vf_config

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(vf_config.DEFAULTS["db"])
TRASH_DIR = ".verduflix-trash"
PENDING_TTL = 600  # segundos
SIDECAR_SUFFIXES = {".srt", ".vtt", ".nfo", ".jpg", ".jpeg", ".png"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
  id          TEXT PRIMARY KEY,
  batch_id    TEXT NOT NULL,
  query       TEXT NOT NULL,
  title       TEXT NOT NULL,
  tmdb_id     TEXT,
  media_type  TEXT NOT NULL,
  season      INTEGER,
  episode     INTEGER,
  target_path TEXT NOT NULL UNIQUE,
  status      TEXT NOT NULL,
  source      TEXT NOT NULL,
  bytes       INTEGER DEFAULT 0,
  duration    REAL,
  progress    REAL DEFAULT 0,
  error       TEXT,
  trash_path  TEXT,
  created_at  TEXT DEFAULT (datetime('now')),
  started_at  TEXT,
  finished_at TEXT,
  deleted_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_dl_status  ON downloads(status);
CREATE INDEX IF NOT EXISTS idx_dl_title   ON downloads(title COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_dl_created ON downloads(created_at DESC);
CREATE TABLE IF NOT EXISTS pending_deletions (
  token        TEXT PRIMARY KEY,
  chat_id      INTEGER NOT NULL,
  message_id   INTEGER,
  download_ids TEXT NOT NULL,
  total_bytes  INTEGER DEFAULT 0,
  status       TEXT NOT NULL DEFAULT 'pending',
  created_at   TEXT DEFAULT (datetime('now')),
  expires_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_selections (
  token       TEXT PRIMARY KEY,
  chat_id     INTEGER NOT NULL,
  query       TEXT NOT NULL,
  provider    TEXT NOT NULL,
  season      INTEGER,
  episode     INTEGER,
  candidates  TEXT NOT NULL,
  message_ids TEXT NOT NULL DEFAULT '[]',
  status      TEXT NOT NULL DEFAULT 'pending',
  created_at  TEXT DEFAULT (datetime('now')),
  expires_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT
);
"""


def db_path() -> Path:
    return Path(vf_config.value("db")).expanduser()


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(SCHEMA)
    return conn


# ------------------------------------------------------------------ settings


def get_settings(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}


def set_setting(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


# ------------------------------------------------------------------ descargas


def register(
    conn: sqlite3.Connection,
    *,
    query: str,
    source: str,
    item,
    targets: list[dict],
    batch_id: str | None = None,
) -> list[sqlite3.Row]:
    """Inserta (o reutiliza) una fila por archivo y devuelve las filas resultantes."""
    batch_id = batch_id or uuid.uuid4().hex[:12]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for t in targets:
        conn.execute(
            "INSERT INTO downloads(id, batch_id, query, title, tmdb_id, media_type, season, episode,"
            " target_path, status, source, created_at) VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?)"
            " ON CONFLICT(target_path) DO UPDATE SET query=excluded.query, status='queued',"
            " error=NULL, deleted_at=NULL, trash_path=NULL",
            (
                uuid.uuid4().hex[:16], batch_id, query, item.title, item.id, item.type,
                t.get("season"), t.get("episode"), str(t["target_path"]), source, now,
            ),
        )
    conn.commit()
    paths = [str(t["target_path"]) for t in targets]
    if not paths:
        return []
    marks = ",".join("?" * len(paths))
    return list(conn.execute(f"SELECT * FROM downloads WHERE target_path IN ({marks})", paths))


def set_status(conn: sqlite3.Connection, path: str | Path, status: str, **fields) -> None:
    allowed = {"bytes", "duration", "progress", "error", "trash_path", "started_at", "finished_at", "deleted_at"}
    cols = ["status=?"]
    values: list = [status]
    for key, value in fields.items():
        if key in allowed:
            cols.append(f"{key}=?")
            values.append(value)
    if status == "downloading" and "started_at" not in fields:
        cols.append("started_at=COALESCE(started_at, datetime('now'))")
    if status in ("ready", "cancelled", "failed") and "finished_at" not in fields:
        cols.append("finished_at=datetime('now')")
    if status == "ready":
        cols.append("progress=1.0")
    values.append(str(path))
    conn.execute(f"UPDATE downloads SET {', '.join(cols)} WHERE target_path=?", values)
    conn.commit()


def set_progress(conn: sqlite3.Connection, path: str | Path, progress: float, nbytes: int = 0) -> None:
    conn.execute(
        "UPDATE downloads SET progress=?, bytes=? WHERE target_path=?",
        (max(0.0, min(1.0, progress)), nbytes, str(path)),
    )
    conn.commit()


def cancel_pending_rows(conn: sqlite3.Connection, batch_id: str) -> int:
    cur = conn.execute(
        "UPDATE downloads SET status='cancelled', finished_at=datetime('now')"
        " WHERE batch_id=? AND status IN ('queued','downloading')",
        (batch_id,),
    )
    conn.commit()
    return cur.rowcount


def history(conn: sqlite3.Connection, limit: int = 10, include_deleted: bool = True) -> list[sqlite3.Row]:
    where = "" if include_deleted else "WHERE status != 'deleted'"
    return list(
        conn.execute(f"SELECT * FROM downloads {where} ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
    )


# ------------------------------------------------------------------ búsqueda


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().casefold()


def find(
    conn: sqlite3.Connection,
    term: str,
    season: int | None = None,
    episode: int | None = None,
    include_deleted: bool = False,
) -> list[sqlite3.Row]:
    wanted = normalize(term)
    rows = list(
        conn.execute(
            "SELECT * FROM downloads WHERE status != 'deleted'" if not include_deleted else "SELECT * FROM downloads"
        )
    )
    candidates = [r for r in rows if wanted and wanted in normalize(r["title"])]
    exact = [r for r in candidates if normalize(r["title"]) == wanted]
    pool = exact or candidates
    if season is not None:
        pool = [r for r in pool if r["season"] == season]
    if episode is not None:
        pool = [r for r in pool if r["episode"] == episode]
    return sorted(pool, key=lambda r: (normalize(r["title"]), r["season"] or 0, r["episode"] or 0))


# ------------------------------------------------------------------- papelera


def _move_with_sidecars(path: Path, media_root: Path, base: Path) -> tuple[Path, int, int]:
    rel = path.relative_to(media_root) if path.is_relative_to(media_root) else Path(path.name)
    dest = base / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = path.stat().st_size
    shutil.move(str(path), str(dest))
    sidecars = 0
    for sidecar in list(path.parent.glob(path.stem + ".*")):
        if sidecar.is_file() and sidecar.suffix.lower() in SIDECAR_SUFFIXES:
            target = dest.with_name(dest.stem + sidecar.name[len(path.stem):])
            shutil.move(str(sidecar), str(target))
            sidecars += 1
    return dest, size, sidecars


def _prune_empty_dirs(start: Path, stop: Path) -> None:
    current = start
    while current != stop and current.is_relative_to(stop):
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


def _move_orphan_sidecars(path: Path, media_root: Path, base: Path) -> int:
    """Mueve subtítulos/carátulas aunque el video ya no exista."""
    moved = 0
    for sidecar in list(path.parent.glob(path.stem + ".*")):
        if not sidecar.is_file() or sidecar.suffix.lower() not in SIDECAR_SUFFIXES:
            continue
        rel = sidecar.relative_to(media_root) if sidecar.is_relative_to(media_root) else Path(sidecar.name)
        dest = base / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(sidecar), str(dest))
        moved += 1
    return moved


def to_trash(media_root: Path, paths: list[str | Path]) -> dict:
    """Mueve archivos (y sidecars) a la papelera. Devuelve moved/missing/bytes/trash."""
    media_root = Path(media_root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = media_root / TRASH_DIR / stamp
    moved: list[tuple[Path, Path]] = []
    missing: list[str] = []
    sidecars = 0
    total = 0
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            # el video ya no está: igual limpiamos subtítulos huérfanos
            orphans = _move_orphan_sidecars(path, media_root, base)
            sidecars += orphans
            if orphans:
                _prune_empty_dirs(path.parent, media_root)
            missing.append(str(path))
            continue
        dest, size, extra = _move_with_sidecars(path, media_root, base)
        moved.append((path, dest))
        total += size
        sidecars += extra
        _prune_empty_dirs(path.parent, media_root)
    return {"moved": moved, "missing": missing, "bytes": total, "sidecars": sidecars,
            "trash": base if moved else None}


def purge_trash(media_root: Path) -> tuple[int, int]:
    """Borra definitivamente la papelera. Devuelve (archivos, bytes)."""
    trash = Path(media_root) / TRASH_DIR
    if not trash.exists():
        return 0, 0
    files = total = 0
    for p in trash.rglob("*"):
        if p.is_file():
            files += 1
            try:
                total += p.stat().st_size
            except OSError:
                pass
    shutil.rmtree(trash, ignore_errors=True)
    return files, total


def trash_usage(media_root: Path) -> tuple[int, int]:
    trash = Path(media_root) / TRASH_DIR
    files = total = 0
    for p in trash.rglob("*") if trash.exists() else []:
        if p.is_file():
            files += 1
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return files, total


# ------------------------------------------------------- borrados pendientes


def create_pending(conn: sqlite3.Connection, chat_id: int, rows: list[sqlite3.Row]) -> str:
    """Invalida pendientes previos del chat y crea uno nuevo con token corto."""
    _expire(conn)
    previous = list(
        conn.execute(
            "SELECT token, message_id FROM pending_deletions WHERE chat_id=? AND status='pending'", (chat_id,)
        )
    )
    conn.execute(
        "UPDATE pending_deletions SET status='cancelled' WHERE chat_id=? AND status='pending'", (chat_id,)
    )
    token = uuid.uuid4().hex[:12]
    total = sum(int(r["bytes"] or 0) for r in rows)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=PENDING_TTL)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO pending_deletions(token, chat_id, download_ids, total_bytes, expires_at)"
        " VALUES(?,?,?,?,?)",
        (token, chat_id, json.dumps([r["id"] for r in rows]), total, expires),
    )
    conn.commit()
    for row in previous:
        conn.execute("UPDATE pending_deletions SET status='replaced' WHERE token=?", (row["token"],))
    conn.commit()
    return token


def set_pending_message(conn: sqlite3.Connection, token: str, message_id: int) -> None:
    conn.execute("UPDATE pending_deletions SET message_id=? WHERE token=?", (message_id, token))
    conn.commit()


def _expire(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE pending_deletions SET status='expired' WHERE status='pending' AND expires_at < ?",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
    )
    conn.commit()


def claim_pending(conn: sqlite3.Connection, token: str, chat_id: int) -> tuple[dict, list[sqlite3.Row], str | None]:
    """Reclama el token de forma atómica. (pending_dict|None, rows, error)."""
    _expire(conn)
    cur = conn.execute(
        "UPDATE pending_deletions SET status='processing'"
        " WHERE token=? AND chat_id=? AND status='pending'",
        (token, chat_id),
    )
    conn.commit()
    if cur.rowcount == 0:
        existing = conn.execute("SELECT * FROM pending_deletions WHERE token=?", (token,)).fetchone()
        if not existing or existing["chat_id"] != chat_id:
            return None, [], "desconocido"
        return None, [], "ya_procesado" if existing["status"] != "pending" else "expirado"
    pending = dict(conn.execute("SELECT * FROM pending_deletions WHERE token=?", (token,)).fetchone())
    ids = json.loads(pending["download_ids"])
    marks = ",".join("?" * len(ids))
    rows = list(conn.execute(f"SELECT * FROM downloads WHERE id IN ({marks})", ids)) if ids else []
    return pending, rows, None


def finish_pending(conn: sqlite3.Connection, token: str, status: str = "done") -> None:
    conn.execute("UPDATE pending_deletions SET status=? WHERE token=?", (status, token))
    conn.commit()


# ---------------------------------------------------- selecciones pendientes


def item_to_dict(item) -> dict:
    """Serializa un `Item` (o un dict ya serializado) sin importar el descargador.

    El registro no puede importar `framextv_dl` (sería circular), así que lee los
    atributos por nombre; un dict pasa tal cual.
    """
    if isinstance(item, dict):
        return dict(item)
    return {
        "id": str(getattr(item, "id", "")),
        "title": getattr(item, "title", "") or "",
        "type": getattr(item, "type", "movie") or "movie",
        "year": getattr(item, "year", None),
        "poster": getattr(item, "poster", None),
    }


def create_selection(
    conn: sqlite3.Connection,
    chat_id: int,
    query: str,
    provider: str,
    season: int | None,
    episode: int | None,
    candidates: list,
) -> str:
    """Invalida las selecciones previas del chat y guarda los candidatos ofrecidos."""
    expire_selections(conn)
    conn.execute(
        "UPDATE pending_selections SET status='replaced' WHERE chat_id=? AND status='pending'",
        (chat_id,),
    )
    token = uuid.uuid4().hex[:12]
    expires = (datetime.now(timezone.utc) + timedelta(seconds=PENDING_TTL)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO pending_selections(token, chat_id, query, provider, season, episode, candidates,"
        " expires_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            token, chat_id, query, provider, season, episode,
            json.dumps([item_to_dict(c) for c in candidates], ensure_ascii=False), expires,
        ),
    )
    conn.commit()
    return token


def set_selection_messages(conn: sqlite3.Connection, token: str, ids: list[int]) -> None:
    conn.execute(
        "UPDATE pending_selections SET message_ids=? WHERE token=?",
        (json.dumps([int(i) for i in ids]), token),
    )
    conn.commit()


def expire_selections(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        "UPDATE pending_selections SET status='expired' WHERE status='pending' AND expires_at < ?",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
    )
    conn.commit()
    return cur.rowcount


def claim_selection(
    conn: sqlite3.Connection, token: str, chat_id: int
) -> tuple[dict | None, list[dict] | None, str | None]:
    """Reclama el token de forma atómica. (row|None, candidatos|None, error)."""
    expire_selections(conn)
    cur = conn.execute(
        "UPDATE pending_selections SET status='processing'"
        " WHERE token=? AND chat_id=? AND status='pending'",
        (token, chat_id),
    )
    conn.commit()
    if cur.rowcount == 0:
        existing = conn.execute("SELECT * FROM pending_selections WHERE token=?", (token,)).fetchone()
        if not existing or existing["chat_id"] != chat_id:
            return None, None, "desconocido"
        if existing["status"] == "expired":
            return None, None, "expirado"
        return None, None, "ya_procesado"
    row = dict(conn.execute("SELECT * FROM pending_selections WHERE token=?", (token,)).fetchone())
    row["message_ids"] = json.loads(row["message_ids"] or "[]")
    return row, json.loads(row["candidates"] or "[]"), None


def get_selection(
    conn: sqlite3.Connection, token: str, chat_id: int
) -> tuple[dict | None, list[dict] | None, str | None]:
    """Lee la selección sin consumirla (paginado y carátulas).

    Vence igual que `claim_selection` pero deja el token `pending`, porque
    cambiar de página o pedir las carátulas no elige ningún candidato.
    """
    expire_selections(conn)
    row = conn.execute("SELECT * FROM pending_selections WHERE token=?", (token,)).fetchone()
    if not row or row["chat_id"] != chat_id:
        return None, None, "desconocido"
    if row["status"] == "expired":
        return None, None, "expirado"
    if row["status"] != "pending":
        return None, None, "ya_procesado"
    data = dict(row)
    data["message_ids"] = json.loads(data["message_ids"] or "[]")
    return data, json.loads(data["candidates"] or "[]"), None


def cancel_selection(conn: sqlite3.Connection, token: str, chat_id: int) -> bool:
    """Marca la selección como cancelada. False si ya no estaba pendiente."""
    expire_selections(conn)
    cur = conn.execute(
        "UPDATE pending_selections SET status='cancelled'"
        " WHERE token=? AND chat_id=? AND status='pending'",
        (token, chat_id),
    )
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------- importación


# Carpetas de primer nivel de la biblioteca. `tv`/`movies` son el layout actual
# (Plex bajo /srv/media); los nombres viejos se aceptan para bibliotecas antiguas.
TV_DIRS = ("tv", "Series")
MOVIE_DIRS = ("movies", "Peliculas")


def import_media(conn: sqlite3.Connection, media_root: Path, source: str = "fs") -> int:
    """Registra archivos ya presentes en la biblioteca (sin red)."""
    media_root = Path(media_root)
    inserted = 0
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for path in media_root.rglob("*.mp4"):
        if TRASH_DIR in path.parts:
            continue
        rel = path.relative_to(media_root)
        parts = rel.parts
        if len(parts) < 3:
            continue
        kind = parts[0]
        title = re.sub(r"\s*\(\d{4}\)$", "", parts[1])
        season = episode = None
        if kind in TV_DIRS:
            m = re.search(r"S(\d{2})E(\d{2})", path.name)
            season = int(m.group(1)) if m else None
            episode = int(m.group(2)) if m else None
            media_type = "tv"
        else:
            media_type = "movie"
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        cur = conn.execute(
            "INSERT INTO downloads(id, batch_id, query, title, media_type, season, episode, target_path,"
            " status, source, bytes, progress, duration, started_at, finished_at, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,'ready',?,?,1.0,NULL,datetime('now'),datetime('now'),?)"
            " ON CONFLICT(target_path) DO NOTHING",
            (uuid.uuid4().hex[:16], "import", title, title, media_type, season, episode,
             str(path), source, size, now),
        )
        inserted += cur.rowcount
    conn.commit()
    return inserted
