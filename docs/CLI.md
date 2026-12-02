# verduflix CLI reference

Entry point: `tools/framextv_dl.py`. It runs directly with `python3`; there is no
install step, no package manifest and no service. Each invocation is a foreground
process that exits when its work is done.

```bash
python3 tools/framextv_dl.py [QUERY] [OPTIONS]
```

`python3 tools/framextv_dl.py --help` prints the same reference plus the exit-code
summary.

## The query

`QUERY` is free text: a title, optionally with a season and/or episode marker.

| Query | Resolution |
| --- | --- |
| `"the matrix"` | movie (or a series, if that is what the sources return) |
| `"breaking bad"` | series, season 1, every episode |
| `"breaking bad s3"` | series, season 3, every episode |
| `"breaking bad 3x2"` | series, season 3, episode 2 |
| `"breaking bad s2e5"` | series, season 2, episode 5 |
| `"breaking bad temporada 2"` | series, season 2 (`season`/`temporada` both work) |

The markers are stripped before searching, so `"breaking bad s3"` searches for
`breaking bad`. Titles that merely contain a digit (`se7en`, `s3cret`) are not
misparsed.

With `--fuente auto` (the default) the title is searched on all sources at once
and the results are merged: one candidate per title+type+year, remembering which
sources have it. Downloading tries those sources in a fixed order until one
resolves a stream, so a dead source costs a retry, not the download.

## Language policy

VO — the original version — is the only audio the CLI accepts by default.
Before anything is downloaded it reads the language selectors of the title page
and decides:

| Situation | Result |
| --- | --- |
| The title has a VO track | That track is used, preferring the one marked as the default/`Principal` server. |
| The title has no VO track | **Nothing is downloaded.** The audios that do exist are listed, with their real labels, and the exact flags that would authorise one are printed. Exit `3`. |
| Only `framextv` resolves the title (`auto`) | framextv carries the original English track, labelled `vo`, so the run proceeds with no consent step. |
| Another candidate of the same search has the language | The block still applies to the chosen candidate, but the message and `alternatives` list every candidate that does have it, with the `--pick N` that takes one. |
| `--audio castellano\|latino\|vose\|vo\|any` | Explicit consent for that language. The track is still reported before downloading. |
| `--audio castellano` while only `framextv` resolves the title | An explicit dub request the source cannot serve: exit `3`, reason `english_only_source_requires_confirmation`. `--fuente framextv` records the consent. |

A page label the parser does not recognise is `unknown`: it is never treated as
VO, so it falls into the blocking path.

The selectors are not a single track: `seriesflix` and `pelisflix` publish one
block per language (`CASTELLANO Idioma`, `LATINO Idioma`, `SUBTITULADO Idioma`)
and, inside each block, several servers whose first entry is the default one
(`01 CASTELLANO HD • Principal`, `01 LATINO HD • Nuuuppp`). The policy works on
those real labels, never on an assumed track.

The language check also runs a second time on the track that actually resolved:
if the selected embed died and the extractor fell back to another label, the run
stops before a single segment is fetched.

In human mode the chosen track is printed as `audio: …` before the download
starts. With `--json` the object is only written when the run is over, so the
agent workflow is `--dry-run --json` first (it names `chosen_audio`), then the
same command without `--dry-run`; the blocking path (exit `3`) never downloads.

## Options

### Choosing what to download

| Flag | Meaning |
| --- | --- |
| `--pick N` | Take candidate `N` from the numbered list (1-based). Without it, an exact unique match is used; several non-exact matches make the query ambiguous and the CLI lists them and exits `2`. |
| `--fuente {auto,framextv,seriesflix,pelisflix}` | Restrict the search to one source. `auto` (default) uses all of them, merged, with per-source fallback. `--fuente framextv` is also explicit consent for framextv's English audio. |
| `--audio {castellano,latino,vose,vo,any}` | Accepted audio language. Default `vo` (the original version), the only value that authorises a download by itself. `any` takes whatever track the title has, still reporting which one. See [Language policy](#language-policy). |
| `--force` | Download even if the target file already exists. Without it, an existing file is verified with ffprobe and reported as skipped. |

### Where the files go

| Flag | Meaning |
| --- | --- |
| `--root PATH` | Library root. Default: `$VERDUFLIX_MEDIA_ROOT`, else `/srv/media`. `movies/` and `tv/` are created below it. |

### Permissions of what it writes

The Plex user (`plex`) is not the user that runs the CLI, so the CLI never leaves
permissions to the invoking umask (which may be `0077`):

- the finished `.mp4` and every sidecar it writes (`.srt`, `.vtt`) end at `0644`;
- every directory the run creates ends at `02775` (setgid + `rwxrwxr-x`), because
  a `0700` directory stops `plex` from reaching the file inside it;
- directories that already exist (`/srv/media`, `movies/`, `tv/`, an existing
  show folder) keep their mode: only what the run creates is adjusted.

### Download shape

| Flag | Meaning |
| --- | --- |
| `--subs [LANG]` | Also fetch subtitles in `LANG` (default `es`). Only `framextv` provides subtitle tracks; the scraped sources are video-only and ignore this. |
| `--limit SECONDS` | Download only the first `SECONDS` of the stream. For smoke tests, never for the library. |
| `--workers N` | Parallel segment downloads (default `2`). This host has 2 cores and 2.9 GiB of RAM: raising it risks OOM, it does not download faster. |

### Agent-facing output

| Flag | Meaning |
| --- | --- |
| `--json` | Print exactly one JSON object on stdout. Everything else — progress, warnings, the human error line — goes to stderr. |
| `--dry-run` | Resolve the query, the language decision and the target paths, then stop. Nothing is downloaded and nothing is written. It names the track that would be used, or the blocking condition. |

`--json` and `--dry-run` apply to search/download only; combining either with the
maintenance flags below is a usage error (exit `2`), so stdout stays parseable.

### Library maintenance

| Flag | Meaning |
| --- | --- |
| `--historial [N]` | Show the last `N` downloads (default 10) with status and size. |
| `--borrar TEXT` | Find registered downloads matching `TEXT` and move them to the trash. Prints what would be moved and does nothing without `--si`. |
| `--si` | Confirm `--borrar`. |
| `--purgar` | Delete the trash permanently. |
| `--importar` | Register `.mp4` files already present under the library root. |

## Configuration

Configuration lives in a TOML file **outside** the repository. The code writes,
explains and validates it; do not hand-write it. Full guide:
[docs/CONFIG.md](CONFIG.md).

| Command | What it does |
| --- | --- |
| `config init [--yes] [--path P]` | Detects defaults, asks only what it cannot deduce, writes the file (`0600`) and prints its path and contents. Never uses the network. |
| `config show` | Effective value of every key plus its origin (`flag`, `env`, `file`, `default`) and the effective path. |
| `config status --json` | One JSON object: `configured`, `path`, `path_source`, `exists`, `missing_paths`, `sources_enabled`, ... Exit `0` when configured, `1` when not. |
| `config doctor [--json]` | Library root, library directories, readability as `plex`, umask, setgid, `ffmpeg`/`ffprobe`. Exit `0` unless there is a real blocker. |

Effective config path: `$VERDUFLIX_CONFIG`, else
`$XDG_CONFIG_HOME/verduflix/config.toml`, else
`$HOME/.config/verduflix/config.toml`. Harnesses may redirect `HOME` and
`XDG_CONFIG_HOME`; `path_source` in `config status --json` says which rule won.
Per-key precedence is **flag > environment > config file > default**, implemented
once in `tools/vf_config.py`.

## Environment variables

Every `VERDUFLIX_*` value is the `env` layer: a CLI flag wins over it, and it
wins over the config file.

| Variable | Default | Meaning |
| --- | --- | --- |
| `VERDUFLIX_CONFIG` | `$XDG_CONFIG_HOME/verduflix/config.toml`, else `$HOME/.config/verduflix/config.toml` | Explicit path of the TOML configuration file. |
| `VERDUFLIX_MEDIA_ROOT` | `/srv/media` | Library root; equivalent to `--root`. `--root` wins. |
| `VERDUFLIX_AUDIO` | `vo` | Default audio language; equivalent to `--audio`. |
| `VERDUFLIX_SOURCES` | `framextv,seriesflix,pelisflix` | Enabled sources for `--fuente auto`, comma-separated. |
| `VERDUFLIX_WORKERS` | `2` | Default parallel segment downloads; equivalent to `--workers`. |
| `VERDUFLIX_SUBS` | unset | Default subtitle language; equivalent to `--subs LANG`. |
| `VERDUFLIX_WORK_DIR` | `<root>/.framextv-tmp` | Segment scratch directory. Keeping it on the library filesystem avoids cross-device copying. |
| `VERDUFLIX_DB` | `data/framextv.db` in the repository | SQLite download registry. |
| `VERDUFLIX_SERIESFLIX_BASE` | `https://seriesflixhd.boats` | Base URL of the `seriesflix` mirror. |
| `VERDUFLIX_PELISFLIX_BASE` | `https://pelisflix1.guru` | Base URL of the `pelisflix` mirror. |
| `FFMPEG` | `/usr/bin/ffmpeg`, then `PATH` | ffmpeg binary. |
| `FFPROBE` | `/usr/bin/ffprobe`, then `PATH` | ffprobe binary. |

Both mirror hosts rotate their domain. When one stops answering, the CLI fails
with an error naming the URL and the host — set the matching variable to a live
mirror and retry. There is deliberately no hardcoded list of fallback domains.

## Exit codes

| Code | Meaning | Typical cause |
| --- | --- | --- |
| `0` | Success | Every requested file is in the library: downloaded now, or already present (skipped). |
| `1` | Nothing done | No results for the title (`sin resultados`), or every requested file failed and none is in the library. Also `--borrar` when nothing matches. |
| `2` | Error | Invalid usage (`argparse`), ambiguous query (needs `--pick`), unusable library path, or a source that cannot be reached. |
| `3` | Language decision required | No track in the requested audio language (`--audio`), or framextv is the only source under `auto`. Nothing was downloaded; the message lists the audios that exist, the flags that would authorise one, and any `--pick` of the same search that does have the language. |

`130` is returned when the run is interrupted with `Ctrl-C`.

## JSON schema

`--json` emits a single object. The keys are always present, so a consumer never
has to branch on the shape — only on the values.

| Key | Type | Meaning |
| --- | --- | --- |
| `ok` | bool | `true` when the run achieved what it was asked to do. |
| `query` | string | The query as given (empty string on a usage error before the query is known). |
| `root` | string | Library root in effect (`--root` > `VERDUFLIX_MEDIA_ROOT` > config file > `/srv/media`). |
| `dry_run` | bool | `true` when `--dry-run` was used, so nothing was downloaded. |
| `item` | object \| null | The resolved candidate: `{title, year, type, sources}`. |
| `candidates` | array | Every ranked candidate, same shape as `item`. Present on ambiguity errors so the caller can pick. |
| `targets` | array | Planned files: `{path, season, episode, name}`. Populated by `--dry-run`; empty on a normal download. |
| `requested_audio` | string | The `--audio` value in effect (`vo` unless overridden). |
| `chosen_audio` | object \| null | Track used (or that would be used): `{source, audio, label, url}`. `null` when the run was blocked. |
| `audios` | array | Every audio the title actually offers, same shape as `chosen_audio`. Populated on the blocking path so the caller can present the alternatives. |
| `needs_decision` | bool | `true` when the run stopped because the language had to be chosen by a human. |
| `reason` | string \| null | Why it stopped: `audio_language_unavailable` or `english_only_source_requires_confirmation`. `null` on success. |
| `alternatives` | array | Candidates of the same search that **do** offer `requested_audio`, as `{pick, title, year, audio, source}`. Filled on the blocking path (at most the first 10 candidates are probed); `[]` when there is none or on success. |
| `consent` | string \| null | The explicit authorisation that let an explicit dub request through on the English-only framextv source (`--fuente framextv`), else `null`. |
| `outputs` | array | Files written by this run: `{path, bytes, duration}`. `duration` is seconds as reported by ffprobe. |
| `skipped` | array | Paths that already existed and were verified, therefore not re-downloaded. |
| `failures` | array | Human-readable failure lines (`"<file>: <reason>"`), one per file that failed. |
| `error` | string \| null | The error message when `ok` is `false`. Also printed to stderr. |

`type` is `movie` or `tv` (the upstream vocabulary). `sources` lists the sources
that have the title, in fallback order.

## Examples

### Download a movie

```bash
$ python3 tools/framextv_dl.py "the matrix"
[1/4] episodio...
OK  /srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4  (1832.4 MB, 2h16m)
```

Exit `0`. The file is verified with ffprobe before it is reported.

### Download a whole season

```bash
$ python3 tools/framextv_dl.py "breaking bad s3"
[1/13] S03E01 No Más
...
```

One episode at a time, in order; a failure in one episode does not abort the
season, and the exit code is `1` if any episode is missing at the end.

### Download a single episode

```bash
$ python3 tools/framextv_dl.py "breaking bad s2e5"
$ python3 tools/framextv_dl.py "breaking bad 2x5"
```

Both write
`/srv/media/tv/Breaking Bad (2008)/Season 02/Breaking Bad (2008) - S02E05 - Breakage.mp4`.

### Dry-run

```bash
$ python3 tools/framextv_dl.py "breaking bad s1e1" --dry-run --audio castellano
Plan (serie): Breaking Bad (2008) — temporada 1
  audio: castellano: CASTELLANO Idioma · 01 CASTELLANO HD • Principal (seriesflix)
  raíz: /srv/media
  /srv/media/tv/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mp4

1 archivo(s). Nada descargado (--dry-run).
```

`--dry-run` still performs the search (it must, to know the real title and year)
and reads the language selectors of the title page, but never resolves a stream
and never writes.

### No VO: stop and ask

```bash
$ python3 tools/framextv_dl.py "relatos salvajes"
AUDIO: pediste vo y este título no ofrece esa pista.
Nada se descargó.

Audios disponibles para este título:
  · latino — LATINO Idioma · 01 LATINO HD • Nuuuppp (pelisflix)

Para autorizar otro idioma, repetí el mismo comando con:
  --audio latino
  --audio any          (cualquier pista que exista)
```

Exit `3`, nothing downloaded. The same run with `--audio latino` proceeds.
If another candidate of the same search does have the requested language, the
block is about the chosen candidate only, and the message names the way out:

```bash
$ python3 tools/framextv_dl.py "obsesion" --audio castellano
AUDIO: pediste castellano y este título no ofrece esa pista.
Nada se descargó.
La única fuente que resuelve este candidato es framextv, que solo tiene inglés: hace falta pedirlo explícitamente.

Audios disponibles para este título:
  · vo — English (original) (framextv)

Otros candidatos de esta búsqueda que sí tienen castellano:
  5. Obsesión (2016) — castellano en pelisflix
Para tomar uno, repetí el mismo comando con su --pick:
  --pick 5
```

Nothing is auto-picked: `--pick 5` is the user's decision. The same data is in
the JSON block (`alternatives`), and when no candidate qualifies the message is
the old one.

framextv carries only the original English track, labelled `vo`, so a title that
only framextv resolves is the default path and needs no consent step. The
confirmation still exists for an explicit dub request: asking for `castellano`
while framextv is the only source exits `3` with
`reason: english_only_source_requires_confirmation`, and `--fuente framextv`
records the consent:

```bash
$ python3 tools/framextv_dl.py "the matrix" --audio castellano --fuente framextv --dry-run
Plan (película): The Matrix (1999)
  audio: castellano: English (original) (framextv) [autorizado por --fuente framextv]
  ...
```

### JSON mode

The command below asks for `castellano` on purpose, to show a dub. **Omit
`--audio` and the default is `vo`** (the original version); a title with no VO
track then blocks with exit `3` instead.

```bash
$ python3 tools/framextv_dl.py "the matrix" --dry-run --json --audio castellano | python3 -m json.tool
{
    "ok": true,
    "query": "the matrix",
    "root": "/srv/media",
    "dry_run": true,
    "item": {"title": "The Matrix", "year": "1999", "type": "movie", "sources": ["pelisflix"]},
    "candidates": [
        {"title": "The Matrix", "year": "1999", "type": "movie", "sources": ["pelisflix"]}
    ],
    "targets": [
        {"path": "/srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4",
         "season": null, "episode": 0, "name": ""}
    ],
    "requested_audio": "castellano",
    "chosen_audio": {"source": "pelisflix", "audio": "castellano",
                     "label": "CASTELLANO Idioma · 01 CASTELLANO HD • Principal",
                     "url": "https://nupload.my/watch/..."},
    "audios": [
        {"source": "pelisflix", "audio": "latino",
         "label": "LATINO Idioma · 01 LATINO HD • Nuuuppp", "url": "https://nupload.my/watch/..."},
        {"source": "pelisflix", "audio": "castellano",
         "label": "CASTELLANO Idioma · 01 CASTELLANO HD • Principal", "url": "https://nupload.my/watch/..."},
        {"source": "pelisflix", "audio": "vose",
         "label": "SUBTITULADO Idioma · 01 SUBTITULADO HD • Principal", "url": "https://nupload.my/watch/..."}
    ],
    "needs_decision": false,
    "reason": null,
    "consent": null,
    "outputs": [],
    "skipped": [],
    "failures": [],
    "error": null
}
```

A blocked title returns exit `3` and a single object with `ok: false`:

```bash
$ python3 tools/framextv_dl.py "relatos salvajes" --dry-run --json --audio castellano
{"ok": false, ..., "requested_audio": "castellano", "chosen_audio": null,
 "audios": [{"source": "pelisflix", "audio": "latino",
             "label": "LATINO Idioma · 01 LATINO HD • Nuuuppp", "url": "https://nupload.my/watch/..."}],
 "needs_decision": true, "reason": "audio_language_unavailable", "consent": null,
 "alternatives": [],
 "outputs": [], "skipped": [], "failures": [],
 "error": "no hay pista en castellano: nada se descargó; audios disponibles: latino (...)"}
```

When a lower-ranked candidate does have the requested language, the same blocking
object carries it (and `error` names the `--pick`):

```bash
$ python3 tools/framextv_dl.py "obsesion" --json --audio castellano
{"ok": false, ..., "reason": "english_only_source_requires_confirmation",
 "alternatives": [{"pick": 5, "title": "Obsesión", "year": "2016",
                  "audio": "castellano", "source": "pelisflix"}],
 "needs_decision": true, "chosen_audio": null, ...}
```

A real download in JSON mode reports what landed:

```bash
$ python3 tools/framextv_dl.py "breaking bad s1e1" --json --audio castellano
{"ok": true, "query": "breaking bad s1e1", "root": "/srv/media", "dry_run": false, ...,
 "requested_audio": "castellano", "chosen_audio": {"source": "seriesflix", "audio": "castellano", ...},
 "outputs": [{"path": "/srv/media/tv/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mp4",
              "bytes": 734003200, "duration": 3480.5}],
 "skipped": [], "failures": [], "error": null}
```

An ambiguous title returns candidates and exit `2`, so an agent can retry with
`--pick`:

```bash
$ python3 tools/framextv_dl.py "harry potter" --json
{"ok": false, "query": "harry potter", ..., "candidates": [{"title": "Harry Potter y la piedra filosofal", "year": "2001", "type": "movie", "sources": ["pelisflix"]}, {"title": "Harry Potter: Magos Pasteleros", "year": null, "type": "tv", "sources": ["framextv"]}], "error": "consulta ambigua: 'harry potter' (N candidatos)"}
$ python3 tools/framextv_dl.py "harry potter" --pick 1
```

### Point at another mirror

```bash
$ VERDUFLIX_SERIESFLIX_BASE=https://mirror.example python3 tools/framextv_dl.py "dark s1"
```

Without an override, a dead mirror fails with:

```
ERROR: seriesflix: el host seriesflixhd.boats falló (no resuelve o responde raro):
https://seriesflixhd.boats/?s=dark tras 3 intentos -> ConnectionError: ... .
Si el dominio rotó, apunta VERDUFLIX_SERIESFLIX_BASE a un mirror vivo.
```

### Maintenance

```bash
$ python3 tools/framextv_dl.py --historial 5
$ python3 tools/framextv_dl.py --importar
$ python3 tools/framextv_dl.py --borrar "the matrix"
$ python3 tools/framextv_dl.py --borrar "the matrix" --si
$ python3 tools/framextv_dl.py --purgar
```

`--borrar` moves files (plus their `.srt`/`.vtt`/cover sidecars) into
`<root>/.verduflix-trash/<timestamp>/` with a rename, so it is instant and
reversible; `--purgar` is what actually deletes them.
