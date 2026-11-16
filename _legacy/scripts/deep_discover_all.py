#!/usr/bin/env python3
"""
Profundiza en las series de la BD: descubre temporadas y episodios de cada una
desde Seriesflix (sin IA), reutilizando el parseo de discover_series.py pero con
ritmo controlado entre peticiones (anti-ban/rate-limit) y sin la petición
redundante del resumen.

Criterio: series que aún no tienen temporadas en la BD. Idempotente (upsert);
una sola corrida, sin bucles automáticos. Reanudable: lo ya descubierto no se
reprocesa.

Uso: python3 tools/deep_discover_all.py
"""
import datetime
import random
import sqlite3
import sys
import time

sys.path.insert(0, "tools")
import discover_series as ds  # noqa: E402  (parseo y esquema ya validados)

DB = "data/verduflix.db"
BASE = ds.BASE
LOG = "data/deep_discover.log"
JITTER_A, JITTER_B = 1.4, 2.6  # segundos entre peticiones (ritmo amable)


def log(msg: str):
    line = f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main() -> int:
    # Ritmo: envuelve ds.get (lo usan discover_temporadas/discover_episodios).
    _orig_get = ds.get

    def slow_get(url: str) -> str:
        time.sleep(JITTER_A + random.random() * (JITTER_B - JITTER_A))
        return _orig_get(url)

    ds.get = slow_get

    conn = sqlite3.connect(DB)
    slugs = [r[0] for r in conn.execute(
        "SELECT s.slug FROM series s "
        "WHERE NOT EXISTS (SELECT 1 FROM temporadas t WHERE t.serie_id = s.id) "
        "ORDER BY s.id")]
    conn.close()
    log(f"Series pendientes de profundizar: {len(slugs)}")

    ok, fail = 0, []
    total_eps = 0
    for i, slug in enumerate(slugs, 1):
        try:
            conn = sqlite3.connect(DB)
            now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            row = conn.execute("SELECT id FROM series WHERE slug=?", (slug,)).fetchone()
            serie_id = row[0]

            temps = ds.discover_temporadas(slug)
            n_eps = 0
            for t in temps:
                eps = ds.discover_episodios(t["url"], slug, t["numero"])
                conn.execute(
                    "INSERT INTO temporadas (serie_id, numero, url, n_episodios, checked_at) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(serie_id, numero) DO UPDATE SET "
                    "url=excluded.url, n_episodios=excluded.n_episodios, checked_at=excluded.checked_at",
                    (serie_id, t["numero"], t["url"], len(eps), now),
                )
                temp_id = conn.execute(
                    "SELECT id FROM temporadas WHERE serie_id=? AND numero=?", (serie_id, t["numero"])
                ).fetchone()[0]
                for slug_ep, num_ep, url in eps:
                    conn.execute(
                        "INSERT INTO episodios (temporada_id, numero, slug, url, estado, checked_at) "
                        "VALUES (?,?,?,?, 'desconocido', ?) "
                        "ON CONFLICT(temporada_id, numero) DO UPDATE SET slug=excluded.slug, "
                        "url=excluded.url, checked_at=excluded.checked_at",
                        (temp_id, num_ep, slug_ep, url, now),
                    )
                n_eps += len(eps)
            conn.commit()
            conn.close()
            total_eps += n_eps
            log(f"  [{i}/{len(slugs)}] {slug}: {len(temps)} temps, {n_eps} episodios")
            ok += 1
        except Exception as e:
            conn.close()
            fail.append((slug, str(e)))
            log(f"  [FALLO] {slug}: {e}")

    log(f"RESUMEN: {ok} series OK, {len(fail)} con error, {total_eps} episodios totales")
    for slug, err in fail:
        log(f"  fallo: {slug} -> {err}")
    log("FIN (una corrida; reejecutar no reprocesa lo ya descubierto).")
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())