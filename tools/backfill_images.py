#!/usr/bin/env python3
"""
Backfill de portadas (y año si está disponible) para series sin imagen,
extrayendo la portada de la propia ficha de Seriesflix (/serie/<slug>/):
primero og:image, luego el <img> del póster principal. Sin IA; ritmo amable.

Idempotente: solo procesa series con image NULL o vacía. Una corrida.

Uso: python3 tools/backfill_images.py
"""
import datetime
import random
import re
import sqlite3
import sys
import time

import requests

BASE = "https://seriesflixhd.win"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
DB = "data/verduflix.db"
LOG = "data/backfill_images.log"
JITTER_A, JITTER_B = 1.4, 2.6


def log(msg: str):
    line = f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def normalize_image(src: str) -> str:
    src = src.strip().strip('"').strip("'")
    if src.startswith("//"):
        src = "https:" + src
    return src


def main() -> int:
    conn = sqlite3.connect(DB)
    slugs = [r[0] for r in conn.execute(
        "SELECT slug FROM series WHERE image IS NULL OR image='' ORDER BY id")]
    n = len(slugs)
    conn.close()
    log(f"Series sin portada: {n}")

    headers = {"User-Agent": UA, "Accept-Language": "es-ES,es;q=0.9"}
    ok, fail = 0, []
    for i, slug in enumerate(slugs, 1):
        try:
            time.sleep(JITTER_A + random.random() * (JITTER_B - JITTER_A))
            r = requests.get(f"{BASE}/serie/{slug}/", headers=headers, timeout=25)
            r.raise_for_status()
            html = r.text
            img = None
            # 1) póster/backdrop de la ficha (TPostBg, con src o data-src)
            m = re.search(r'<img[^>]*class="[^"]*TPostBg[^"]*"[^>]*(?:src|data-src)="([^"]+)"', html)
            if not m:
                m = re.search(r'<img[^>]*(?:src|data-src)="([^"]+)"[^>]*class="[^"]*TPostBg[^"]*"', html)
            if m:
                img = normalize_image(m.group(1))
            else:
                # 2) og:image como respaldo
                m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html)
                if not m:
                    m = re.search(r'<meta[^>]+content="([^"]+)"[^>]+property="og:image"', html)
                if m:
                    img = normalize_image(m.group(1))

            y = re.search(r'class="Qlty Yr">(\d{4})<', html)
            year = y.group(1) if y else None

            if img:
                conn = sqlite3.connect(DB)
                if year:
                    conn.execute("UPDATE series SET image=?, year=? WHERE slug=?", (img, year, slug))
                else:
                    conn.execute("UPDATE series SET image=? WHERE slug=?", (img, slug))
                conn.commit()
                conn.close()
                ok += 1
                log(f"  [{i}/{n}] {slug}: portada {img[:70]}{' · año ' + year if year else ''}")
            else:
                fail.append((slug, "sin og:image/nothing match"))
                log(f"  [{i}/{n}] {slug}: SIN PORTADA (sin patrón reconocido)")
        except Exception as e:
            fail.append((slug, str(e)))
            log(f"  [{i}/{n}] {slug}: ERROR {e}")

    log(f"RESUMEN: {ok} portadas añadidas, {len(fail)} pendientes")
    for slug, err in fail:
        log(f"  pendiente: {slug} -> {err}")
    log("FIN (una corrida; reejecutar solo mira las que sigan sin imagen).")
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())