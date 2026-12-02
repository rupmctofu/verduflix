# verduflix

`verduflix` is the acquisition half of what used to be the verduflix service: a
single-file, headless Python CLI that takes a title, finds it on one of three
sources, downloads the HLS stream, and leaves a finished `.mp4` in the Plex
library. There is no UI, no database server and no messaging bot — just a
command you (or an agent) can run.

```
$ python3 tools/framextv_dl.py "the matrix"
$ python3 tools/framextv_dl.py "breaking bad s2e5"
$ python3 tools/framextv_dl.py "breaking bad s3" --fuente seriesflix
```

## What it does

1. Resolves the text (`"breaking bad s3"`) into a title, a season and an episode.
2. Searches every configured source in parallel and merges the results into a
   single candidate list.
3. Resolves the HLS playlist of the best source, with the other sources as
   fallback.
4. Downloads the segments over plain HTTP, concatenates them, remuxes to MP4
   with ffmpeg and verifies the result with ffprobe.
5. Records the download in a local SQLite registry so nothing is downloaded
   twice, and so it can be listed or deleted later.

## Quick start

Requirements: `python3` (3.11+), `ffmpeg` and `ffprobe` on `PATH`, and the
`requests` library. Nothing to install and no package manifest: the tool is a
script that runs from wherever the repository is checked out.

First run, configure once (the file lives outside the repository; never write it
by hand):

```bash
cd verduflix

python3 tools/framextv_dl.py config status --json  # configured? exit 0 yes / 1 no
python3 tools/framextv_dl.py config init           # short question session
python3 tools/framextv_dl.py config show           # values + where each came from
python3 tools/framextv_dl.py config doctor         # paths, permissions, ffmpeg
```

`config init` detects the library root, proposes `vo` (the original version) and
all three sources, asks only what it cannot deduce, writes the file with mode
`0600` and prints its exact path and contents. An agent should run `config init` and relay
its questions; `verduflix.example.toml` is a commented reference, not a file to
copy.

Then download:

```bash
cd verduflix

python3 tools/framextv_dl.py "the matrix"                 # movie
python3 tools/framextv_dl.py "breaking bad"               # season 1, complete
python3 tools/framextv_dl.py "breaking bad s3"            # season 3, complete
python3 tools/framextv_dl.py "breaking bad s2e5"          # one episode
python3 tools/framextv_dl.py "harry potter" --pick 2      # choose from the list
python3 tools/framextv_dl.py "the matrix" --dry-run       # plan only, no download
python3 tools/framextv_dl.py "the matrix" --dry-run --json # plan as JSON
python3 tools/framextv_dl.py "relatos salvajes" --audio any # accept whatever track exists
```

Segment downloads use two workers by default. This host has 2 cores and 2.9 GiB
of RAM, so `--workers N` above that risks running out of memory (the runtime is
itself capped at 3 GiB); it does not make a download faster.

There is no daemon and no web UI: every run is a foreground process that exits
when the download finishes. Configuration is the TOML file described above;
flags, then `VERDUFLIX_*` variables, then that file, then built-in defaults — in
that order. Exit codes are documented in `--help` and in [docs/CLI.md](docs/CLI.md).

## Output layout

Everything lands under `/srv/media`, the root Plex already scans:

```
/srv/media/
├── movies/
│   └── The Matrix (1999)/
│       └── The Matrix (1999).mp4
└── tv/
    └── Breaking Bad (2008)/
        └── Season 01/
            ├── Breaking Bad (2008) - S01E01 - Pilot.mp4
            └── Breaking Bad (2008) - S01E01 - Pilot.es.srt   # with --subs es
```

Two other directories live there too:

- `/srv/media/.framextv-tmp/` — segment scratch space used while downloading
  (removed files as it goes; override with `VERDUFLIX_WORK_DIR`).
- `/srv/media/.verduflix-trash/` — the reversible trash used by `--borrar`.

Use `--root <path>` or `VERDUFLIX_MEDIA_ROOT` to point the whole layout somewhere
else; the `movies`/`tv` subdirectory names stay the same.

### Permissions

Everything the CLI writes is left readable by the group Plex uses, regardless of
the invoking user's umask: the finished `.mp4` and its `.srt`/`.vtt` sidecars are
chmodded to `0644`, and every directory the run creates (`movies/<Title (Year)>/`,
`tv/<Show>/Season NN/`) is chmodded to `02775`. The setgid bit plus the `plex`
group is what lets the Plex user walk into the folder; a `0700` directory makes
the file unreadable even when it is `0644`. Directories that already exist are
never touched — only what the run creates.

## Language policy

VO — the original version — is the CLI's default and the only audio it accepts
on its own. Before downloading anything it reads the language selectors of the
title page:

- **VO available** → that track is used (the default/`Principal` server when a
  language has several).
- **No VO** → nothing is downloaded. The CLI lists the audios the title really
  has, with their labels, prints the exact flags that would authorise one and
  exits with code `3` (language decision required).
- **Another candidate in the same search has the language** → the blocking
  message says so: it lists those candidates with their number, title, year and
  the source that offers the audio, plus the `--pick N` that takes one. It never
  picks them for you.
- **Spanish production** → its own original track is published as `castellano`,
  not as `vo`, so it does not match the default and the run stops for a
  decision. Nothing is assumed in either direction.
- **Only framextv resolves the title** → framextv carries the original English
  track, labelled `vo`, so this is the normal path: it downloads with no consent
  step.

A language other than VO must be asked for explicitly:

```bash
python3 tools/framextv_dl.py "relatos salvajes" --audio castellano  # also latino | vose
python3 tools/framextv_dl.py "relatos salvajes" --audio any         # whatever exists
```

`--dry-run` names the track that would be used (or the blocking condition)
without downloading anything, and a page label the parser cannot recognise is
treated as `unknown`, never as VO.

## Sources

| Source | How it works | Notes |
| --- | --- | --- |
| `framextv` | JSON API (`api.framextv.tech/.xyz/.cc`, mirrors tried in order) | movies and series, subtitles available |
| `seriesflix` | HTML scraping of `seriesflixhd.boats` + `tools/extract_episode.py` | series only, no subtitles |
| `pelisflix` | HTML scraping of `pelisflix1.guru` + `tools/extract_episode.py` | movies and series, no subtitles |
| `auto` (default) | all three at once, merged by title+type+year | one candidate per title, with per-source fallback |

Both scrape-based sites rotate their top-level domain without notice. When a
mirror dies the tool fails loudly (naming the URL and the host) instead of
guessing another domain; point the matching environment variable at a live
mirror:

```bash
VERDUFLIX_SERIESFLIX_BASE=https://seriesflixhd.example python3 tools/framextv_dl.py "dark s1"
VERDUFLIX_PELISFLIX_BASE=https://pelisflix1.example python3 tools/framextv_dl.py "dune parte dos"
```

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Everything requested is in the library (downloaded now, or already there) |
| `1` | Nothing was done: no results for the title, or no file ended up in the library |
| `2` | Error: invalid usage, ambiguous query (needs `--pick`), or an unavailable source |
| `3` | Language decision required: no track in the requested audio language, or framextv is the only source. Nothing was downloaded; the message lists the available audios and the flags that authorise one |

## Machine-readable output

`--json` prints exactly one JSON object on stdout and nothing else; progress
chatter and errors go to stderr. Combine it with `--dry-run` to get the resolved
title and target paths without downloading:

```bash
python3 tools/framextv_dl.py "the matrix" --dry-run --json --audio castellano | python3 -m json.tool
```

(That example asks for `castellano` explicitly to show a dub; without `--audio`
the default is `vo`.)

```json
{
  "ok": true,
  "query": "the matrix",
  "root": "/srv/media",
  "dry_run": true,
  "item": {"title": "The Matrix", "year": "1999", "type": "movie", "sources": ["pelisflix"]},
  "candidates": [{"title": "The Matrix", "year": "1999", "type": "movie", "sources": ["pelisflix"]}],
  "targets": [{"path": "/srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4", "season": null, "episode": 0, "name": ""}],
  "requested_audio": "castellano",
  "chosen_audio": {"source": "pelisflix", "audio": "castellano", "label": "CASTELLANO Idioma · 01 CASTELLANO HD • Principal", "url": "https://nupload.my/watch/..."},
  "audios": [{"source": "pelisflix", "audio": "castellano", "label": "CASTELLANO Idioma · 01 CASTELLANO HD • Principal", "url": "https://nupload.my/watch/..."}],
  "needs_decision": false,
  "reason": null,
  "consent": null,
  "outputs": [],
  "skipped": [],
  "failures": [],
  "error": null
}
```

The full schema is in [docs/CLI.md](docs/CLI.md).

## Troubleshooting

- **Configuration.** `config show` prints every effective value and its origin;
  `config status --json` is the machine-readable answer to "is this machine
  configured?"; `config doctor` explains permission, umask, setgid, path and
  `ffmpeg` problems. Never hand-write the TOML: run `config init`.
- **A source is down / the domain rotated.** `seriesflix` and `pelisflix` are
  scraped front-ends that change host. The error names the host that failed;
  set `VERDUFLIX_SERIESFLIX_BASE` or `VERDUFLIX_PELISFLIX_BASE` to a mirror that
  responds and retry. Do not retry in a loop: every failure burns minutes and
  rate-limits the site.
- **`--pick` needed.** Several distinct titles matched and none was exact; the
  CLI lists them numbered. Re-run with `--pick N`. Use `--json` to get the same
  list as structured data.
- **Already downloaded.** Existing files are verified with ffprobe and skipped;
  use `--force` to replace one.
- **Out of space / stalled.** Segments are written under
  `VERDUFLIX_WORK_DIR` (default `<root>/.framextv-tmp`), never `/tmp`.
- **Exit code `3`.** The title has no track in the requested language (default
  `vo`, the original version). Nothing was downloaded: show the user the listed
  `audios` and ask which language they want, then re-run with
  `--audio castellano|latino|vose|any`. Do not pick a language for them.
- **Subtitles missing.** Only `framextv` carries subtitle tracks; the scraped
  sources are video-only, so `--subs` is ignored for them.
- **Corrupt result.** A finished file is verified with ffprobe and deleted if it
  cannot be probed; re-run the same command.

## Skill

`.agents/skills/verduflix/SKILL.md` teaches an agent when and how to call this
CLI. It is discovered automatically when a session works inside this project
(the agent walks up from the working directory and stops at the repository root),
and it is deliberately **not** installed globally: nothing about this project is
loaded in unrelated sessions, so it costs no context there. To use it from
elsewhere, read `.agents/skills/verduflix/SKILL.md` explicitly or symlink it
yourself.

## Documentation map

| Path | Contents |
| --- | --- |
| `README.md` | This page: what it is, quick start, layout |
| `AGENTS.md` | Installation and contribution guide, with the non-negotiable security rules |
| `verduflix.example.toml` | Fully commented configuration template (reference only) |
| `docs/CONFIG.md` | Configuration commands, effective path and precedence |
| `docs/CLI.md` | Full CLI reference: flags, environment, JSON schema, examples |
| `docs/FRAMEXTV-DESCARGAS.md` | How the pipeline works internally |
| `.agents/skills/verduflix/SKILL.md` | Agent skill: when and how an agent should call the CLI |
| `tools/framextv_dl.py` | The CLI itself (search, download, registry CLI) |
| `tools/framextv_seriesflix.py`, `tools/framextv_pelisflix.py` | Source adapters |
| `tools/extract_episode.py` | Deterministic m3u8 extractor for the scraped sources |
| `tools/framextv_registry.py` | SQLite registry and trash |
| `tests/` | `unittest` suite (no network) |
