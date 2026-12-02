# Optimize verduflix performance and green the tree

Branch `feat/optimize-perf` off `main` (`22794db`). Audit-driven: fix the red
suite, then remove the measurable costs found in the read-only audit
(python-level HTTP, repeated probes, unbounded subprocesses, stale docs).

## Specs

- **S1** — user: "quiero que lo auditemos para optimizarlo".
- **S2** — user's chosen route "Fase 0 + 1: árbol verde y luego rendimiento",
  described as: "Arreglo los 2 tests rojos, commiteo el audio VO y aplico Session
  + ffprobe único + timeouts. Lo más rentable."
- **S3** — commits are authored as `Albert Verdú Llinares
  <18669273+verdulife@users.noreply.github.com>`, configured repo-local.
- **S4** — the suite is the only documented check: `make test` from the repo root
  must end `OK`. `Ran N tests` is reported, never summarized.
- **S5** — audit constraint inherited from the repo: no network in tests, all
  scratch state under system temp, library permissions `0644`/`02775` unchanged.

## Tasks

| ID | Spec | Route | Evidence |
| --- | --- | --- | --- |
| T1 | S2 | inline | commit `6dac92f` — commit the finished audio-VO work |
| T2 | S2, S4 | inline | commit `acd2b61` — one frameXTV request per term and resolution (was: 2) |
| T3 | S2, S4 | inline | commit `0f880c8` — ffmpeg timeout + no leftover `*.part.mp4` |
| T4 | S2, S4 | inline | commit `020b8bd` — one `ffprobe` per finished file (`verify` count 2→1) |
| T5 | S2, S4 | inline | commit `68eef47` — one `requests.Session` per thread via `_http_get` |
| T6 | S2 | inline | commit `ebbd052` — RAM 3.7 GiB → 2.9 GiB (9 lines, 6 files) + the test asserting it |
| T7 | S2, S4 | inline | commit `86e2c50` — `extract_source` reports the HTTP status of a dead page |
| T8 | S2 | inline | commit the audit follow-up list for Fase 2/3 in this doc |

Delivery is now three local branches merged into `main` on the fork
`rupmctofu/verduflix`: `feat/optimize-perf` (slice 1) → `refactor/scrape-common`
(slice 2, which is where `scrape_common` lives) → `fix/provider-order` (slice 3,
resolution fixes). Each slice was reviewed and approved natively before it was
pushed. Fase 3 (bot-era registry surface, 7 orphaned scripts) is still not done.

## Fase 2 — refactor estructural (rama `refactor/scrape-common`)

| ID | Spec | Route | Evidence |
| --- | --- | --- | --- |
| T9 | S2 | inline | `tests/test_download_engine.py` — 9 tests: segments, retries, cancel, disk guard, native subtitles |
| T10 | S2 | inline | `scrape_common.py` — one shared scraper module; adapters are thin wrappers |
| T11 | S2 | worker | pending — split `framextv_dl.py` along its existing seams (needs T9 first) |
| T12 | S2 | inline | one `deadline` per resolution, propagated into the extractor (`RESOLVE_DEADLINE = 120 s`) |

## Fase 3 — follow-up (not started)

1. `framextv_registry.py:76-88` still carries bot-era surface (`pending_deletions`,
   `pending_selections`, `settings`) in a repo whose `AGENTS.md` says there is no bot.
2. Seven maintenance scripts are a second, untested product with a stale host
   (`seriesflixhd.win` vs `.boats` in the adapters) and their own SQLite file.
   Decide: subcommands over a shared module, or delete.
6. Precedence is wired twice: `resolve(flag=…)` exists in `vf_config.py` but only
   tests call it, so `config show` never reports a real `flag` origin.
7. Smaller debts: `choose_item`/`pick_nupload_url`/`BASE` have no production
   caller; `_preferred_provider` mutates module state; `extract_episode` prints
   progress from library code (only `--json` survives, via global stdout redirect);
   the free-space guard compares only the estimate although the transient footprint
   is ~2.2×; both `downloads` queries load the whole table and filter in Python.

## Log

- **L1** — user: "el proyecto de verduflix está por aqui?" → confirmed
  `/home/rup/projects/verduflix`, 11 files uncommitted.
- **L2** — user: "quiero que lo auditemos para optimizarlo".
- **L3** — audit (read-only, one `gentle-ai-explore` + parent spot checks):
  `make test` → `Ran 422 tests`, `FAILED (failures=2)`
  (`test_default_provider_keeps_framextv_behaviour` in both adapters). The two
  failures reproduce on a pristine `git archive HEAD` copy, so `main` shipped red.
- **L4** — user chose route "phase0-1". Commits authored as S3, repo-local config.
- **L5** — T2 diagnosis: with `provider="auto"`, `search_all` queries frameXTV
  with the literal term and the canonical TMDB resolver then queried the same API
  with the same text. Fixed with a per-resolution memo; `test_auto_retries_with_the_tmdb_title`
  still passes because a mocked `search_all` leaves the memo cold.
- **L6** — T3 RED observed on the pre-fix copy: `TimeoutExpired` escaped `remux`
  and `*.part.mp4` survived. GREEN after the fix: `Ran 426 tests`, `OK`.
- **L7** — audit false positive recorded: `estimate_bytes` already uses
  `stream=True` and reads headers only; it does not download the first segment.
  No change made.
- **L8** — T4 RED by inspection: `_download_one` (old line 1598) and
  `download_item` (old line 1862) both called `verify`; the new assertion
  `verify.call_count == 1` pins the fix. GREEN: `Ran 428 tests`, `OK`.
- **L9** — T5: the tests patched `dl.requests.get`, a seam that no longer exists
  after the session change; they now patch `_http_get`. The session is thread-local
  because `requests.Session` is not thread-safe and segments run in a pool. GREEN:
  `Ran 430 tests`, `OK`.
- **L10** — T6 checked against the box: `free -h` → `Mem: 2.9Gi`. T7 RED observed
  first (`'404' not found in 'nupload sin token sesz…'`), then GREEN.
- **L11** — final suite for this branch: `Ran 431 tests`, `OK` (`make test` from the
  repo root reports the same run).
- **L12** — independent `gentle-ai-verify` pass: T2-T7 all **pass**, risk item 4
  (thread-local session in the segment pool) probed on the real pool — 2 worker
  threads, 1 session each, main session never used by workers. It found one real
  gap in T3: the `ffmpeg no generó salida` path left a 0-byte `*.part.mp4`; fixed,
  and `duration_of` no longer memorises a `0.0` probe. Four probe tests added
  (`FramextvMemoTest`, session-reuse in `download_segments`, empty-output remux,
  zero-duration). GREEN: `Ran 437 tests`, `OK`. Recorded advisories, accepted as
  design: the memo also collapses a same-term retry inside one resolution, and it
  is process-global but cleared by `resolve_item` (no standalone `provider_search`
  caller exists). Not covered by a test: the real 900 s ceiling.
- **L13** — functional check after the changes: `--help` and `config status --json`
  work, and `--dry-run --json "the matrix"` resolved over the network through the
  new session (`ok: true`, `chosen_audio.audio: "vo"`, exit 0). In a harness shell
  `config status` reports `configured: false` with `XDG_CONFIG_HOME` pointing into
  the install prefix — the harness path redirect documented in the repo's AGENTS.md,
  not a code change.
- **L14** — Fase 2 started on `refactor/scrape-common`. T10: the ~150 duplicated
  lines of both adapters now live in `tools/scrape_common.py` as a `Site`-driven
  module; `framextv_seriesflix.py` went 276→111 lines and `framextv_pelisflix.py`
  304→134. The adapters keep every public name (`search`, `seasons`, `episodes`,
  `stream`, `audios`, `_get`, `parse_*`, `*_url`, `base_url`) as a thin wrapper, and
  pass their own `_get` into the shared module as `fetch=` so the existing test
  seam keeps working. Test patches for the moved internals now target
  `scrape_common` (`http_get`, `time.sleep`, `extract`); the adapters no longer
  import `requests`, `time` or `extract_episode`. GREEN: `Ran 437 tests`, `OK`,
  still offline (13 s).
- **L15** — T9 (inline; the writer subagent refused to bootstrap from this session
  root: "Writer bootstrap requires the original safe project root"):
  `tests/test_download_engine.py` adds 9 characterization tests for
  `download_segments` (order, retry, dead segment, HTML instead of a segment,
  cancel), the free-space guard and native subtitle download/parse. One trap worth
  recording: `_is_media_chunk` rejects anything under 1 KiB that does not start like
  TS/MP4/audio, so a fake segment must be a real 0x47-prefixed packet, or the test
  spends 20 s in retry sleeps. Still offline: `Ran 446 tests`, `OK` (13 s).
- **L16** — T12: un solo presupuesto de tiempo por resolución. `extract_episode`
  acepta `deadline` en `http`, `verify_playlist`, `extract_source` y `extract`, y
  corta la cadena de reintentos (nunca la primera fuente); `scrape_common` fija
  `RESOLVE_DEADLINE = 120 s` y lo propaga, así que el peor caso deja de ser
  "3 intentos x 6 x cada fuente" y pasa a ser tiempo acotado. Cuatro tests nuevos
  en `test_extract_episode.py::ResolveBudgetTest`, deterministas con un `deadline`
  vencido (sin relojes falsos ni sleeps). Tres fixtures se adaptaron para aceptar
  el keyword nuevo. GREEN: `Ran 450 tests`, `OK`.
- **L17** — Polish round closed: `scrape_deadline` only swallows the import cycle,
  `_api_call` takes an absolute deadline so no mirror can re-spend a fresh timeout
  slice, `stream_sources` delegates the bound instead of recomputing it, and the
  budget message no longer reads "tras 0 intento(s): None". Suite: `Ran 460 tests`,
  `OK`. Remaining advisories are cosmetic and tracked here, not fixed:
  none affects a download.
- **L18** — Final polish: the source fallback applies the audio policy per source
  (a dub can no longer win over a source with the requested track), the resolution
  deadline is absolute everywhere and never floored to whole seconds, and the tests
  that pin those two behaviours are deterministic. Suite: `Ran 464 tests`, `OK`.
