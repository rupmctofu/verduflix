# What was dropped from verduflix

Nothing here was deleted. The discarded material still lives in the archive
directory of the machine this project was migrated from; that directory is the
backup for this cleanup. Set `ARCHIVE` to it if you have it:

    ARCHIVE=/path/to/traspaso-balneario/servicios/verduflix

Kept in this project: the acquisition engine only (`tools/`), its tests, and the
download registry (`data/framextv.db`).

Left behind, on purpose:

| Path in the archive | Why |
| --- | --- |
| `ui/` | React + Vite rewrite. Built `dist/` existed but nothing ever served it. |
| `tools/web/` | The vanilla frontend that `verduflix_ui.py` actually served. |
| `tools/verduflix_ui.py` | Catalog API and player. Not needed without a UI. |
| `tools/hls_proxy.py` | HLS proxy that only existed to feed that UI. |
| `tools/voe-resolver/` | Chromium headless resolver for VOE, which requires a login. ~150 MB of dependency for a dead path. |
| `tools/framextv_bot.py`, `tools/framextv-bot.service` | Telegram bot. The CLI replaces it. |
| `data/verduflix.db`, `data/verduflix.db.bak-20260902-120752` | Catalog database; only the UI used it. |
| `data/framextv_bot_token.txt`, `data/framextv_bot_state.json` | Telegram credentials and state. Deliberately never copied here. |
| `output/` | 38 MB of one-off download artifacts. |
| `data/*.log` | Historical run logs. |

## Scripts moved here from `tools/`

These three had zero importers and were leftovers from older sessions. They were
moved out of `tools/` so nobody mistakes them for supported commands:

| Script | What it was |
| --- | --- |
| `scripts/migrate_schema.py` | One-off schema migration for the old catalog database. |
| `scripts/spike_discover.py` | Exploratory spike; its findings live in `docs/SPIKE-DISCOVER-REPORTE.md`. |
| `scripts/deep_discover_all.py` | Bulk discovery experiment, superseded by `discover_series.py`. |

If one is ever needed again, check it against the current schema and imports
before moving it back into `tools/`.

If any of this has to come back, copy the specific piece from the archive; do not
restore the whole tree, because the UI and bot would bring back the unsupervised
processes and the open CORS surface that this rebuild removed.
