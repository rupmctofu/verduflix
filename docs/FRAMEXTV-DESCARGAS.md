# How the download pipeline works

This document describes the internals of `tools/framextv_dl.py`: how a title
becomes a verified file under `/srv/media`. The user-facing reference (flags,
environment, JSON, exit codes) is [CLI.md](CLI.md); the quick start is
[../README.md](../README.md).

There is no UI, no messaging bot, no proxy server and no database server in this
path. One CLI process does the search, the download and the recording, then
exits.

## Files

| File | Role |
| --- | --- |
| `tools/framextv_dl.py` | Library + CLI: query parsing, multi-source search, season/episode resolution, HLS download, remux, ffprobe verification, JSON/dry-run output |
| `tools/framextv_seriesflix.py` | Adapter for the `seriesflix` source (HTML scraping) |
| `tools/framextv_pelisflix.py` | Adapter for the `pelisflix` source (HTML scraping, movies and series) |
| `tools/extract_episode.py` | Deterministic m3u8 extractor for the scraped sources (`sesz` token chain) |
| `tools/framextv_registry.py` | SQLite registry of downloads and the reversible trash |
| `tests/` | `unittest` suite; no network, no ffmpeg required |

## Pipeline

```
query ──► parse ──► resolve title ──► plan targets ──► resolve stream
                                                        │
                        ┌───────────────────────────────┘
                        ▼
              fetch playlist ──► download segments ──► concat ──► remux mp4
                                                                    │
                                                          ffprobe verify
                                                                    │
                                              registry: queued → ready
```

### 1. Parse the query

`parse_query` splits an optional season/episode marker off the text:
`s3`, `season 3`, `temporada 3`, `s2e5`, `2x5`. The remaining text is the search
term.

### 2. Resolve the title

`resolve_item` tries search variants in a fixed order: the original text, the
accent-folded lowercase form, `y`→`and`, and the same without stopwords. If not
one variant returns anything, the frameXTV API (which mirrors TMDB) is asked for
the canonical title and the search is retried with it.

Results are ranked by match tier (exact, prefix, contains, fuzzy), then
similarity, then year. Two or more candidates without an exact match make the
query *ambiguous*: the CLI lists them numbered and exits `2` until `--pick N` is
given.

With `--fuente auto`, the term is searched on every source at once and results
are merged by `(type, normalized title)` with a tolerant year comparison. Each
merged candidate keeps `sources` (fallback order) and `source_ids` (the id of
the title *per* source), because the same title has a different id on each site.

### 3. Plan the targets

`plan_item` computes the destination paths before any download starts, so the
run can register the whole batch as `queued` and so `--dry-run` prints exactly
what a real run would write:

```
<root>/movies/<Title (Year)>/<Title (Year)>.mp4
<root>/tv/<Title (Year)>/Season NN/<Title (Year)> - SxxEyy - <name>.mp4
```

`<root>` is `/srv/media` by default. `sanitize` removes characters that are
invalid in a path (notably `:`), so `Spider-Man: Un nuevo día` becomes
`Spider-Man Un nuevo día`.

If a series directory already exists in the registry from another source, its
exact casing is adopted so Plex does not see two different series.

### 4. Resolve the stream

`stream_with_fallback` walks the candidate's sources in order and asks each one
for a source URL:

- `framextv` → `/api/stream?type=&id=[&season=&episode=]`, trying provider names
  in `PROVIDER_ORDER` (the aggregator's `auto` mode is flaky) and remembering the
  first one that answers for the rest of the process.
- `seriesflix` / `pelisflix` → `extract_episode.extract()` (see below).

The first source that returns a playlist wins; the rest stay as documented
fallback rather than being contacted again.

### 5. Download and remux

`fetch_playlist` reads the media playlist and resolves relative segment URIs.
Segments are downloaded with a bounded thread pool (`--workers`, default 2),
retried individually, then concatenated in order and remuxed into an MP4 with
ffmpeg.

The HLS demuxer of ffmpeg is deliberately not used: against this provider
(long worker URLs) the static build of ffmpeg 7.0.2 segfaults. Fetching segments
over HTTP is deterministic and lets each segment be retried.

Scratch space comes from `VERDUFLIX_WORK_DIR`, defaulting to
`<root>/.framextv-tmp` — never `/tmp`, which is a small tmpfs on this host. The
estimated size is compared with free space in both the scratch and target
filesystems before starting.

### 6. Verify

`verify` runs ffprobe on the finished file. A file that cannot be probed is
deleted and reported as a failure, so an interrupted or truncated download never
stays in the library disguised as a valid one.

### 7. Record

Every target is registered in `data/framextv.db` (SQLite, WAL) with its status:

```
queued → downloading → ready | failed      ready → deleted
```

Progress is flushed at most every 8 seconds per file. `--historial`, `--borrar`,
`--purgar` and `--importar` work off this table. Deleting moves files (and their
`.srt`/`.vtt`/`.nfo`/image sidecars) to `<root>/.verduflix-trash/<timestamp>/`
with a rename, so it is instant and reversible; purging is the destructive step.

## The scraped sources

`seriesflix` and `pelisflix` run the same theme, so they share the extraction
chain in `tools/extract_episode.py`:

1. GET the title page (`/pelicula/<slug>/`, `/serie/<slug>/`,
   `/temporada/<slug>-N/` or `/episodio/<slug>-NxM/`) and parse the cards, season
   links or episode rows with regexes.
2. From the episode page, collect **all** `data-url` embeds, grouped by audio
   language, preferring *Principal* and ordering castellano → subtitulado →
   latino.
3. GET the nupload page and read the `var sesz = "…"` token plus the base64
   obfuscated array with its subtraction constant; that decodes to a
   `https://svN.ibra.lat` CDN root.
4. `GET <cdn_root>/?s=<sesz>` returns a `301` whose `Location` is the canonical
   m3u8. Anything other than `301/302`, or a `Location` without `.m3u8`, is an
   error for that source.
5. Verify the playlist: a master playlist is reduced to its highest-bandwidth
   variant, then the media playlist must contain segments. A short HTML body
   with "File deleted by DMCA request" is treated as a transient occlusion and
   retried.

The CDN serves playlists and segments only with the nupload `Referer`/`Origin`
headers, so those travel with the `Source` object and are sent on every segment
request.

If a page has no `sesz` token, the source has no resolvable stream for that audio
and the extractor says so. The old VOE fallback (a headless Chromium player
driven through node, requiring a login) was removed: it is not part of the
supported path. There is no subtitle support here — the scraped sites carry
video only, so `--subs` applies to `framextv` alone.

Both sites rotate their top-level domain without notice. The default hosts are
`seriesflixhd.boats` and `pelisflix1.guru`; when one dies, every request fails
with an error that names the URL and the host and points at
`VERDUFLIX_SERIESFLIX_BASE` / `VERDUFLIX_PELISFLIX_BASE`. There is deliberately
no hardcoded fallback list: a stale domain must be replaced explicitly, not
silently guessed.

## Subtitles

`framextv` exposes subtitle tracks in its stream response and in the master
playlist (`#EXT-X-MEDIA:TYPE=SUBTITLES`). With `--subs es` the pipeline prefers
the native playlist track (perfectly in sync, downloaded segment by segment and
joined into one WebVTT file) and falls back to the API's subtitle list. Files are
written next to the video as `<name>.es.vtt` or `<name>.es.srt`.

## Limits worth knowing

- Segment download concurrency is the only real memory knob, and the default is
  2: this host has 2 cores and 2.9 GiB of RAM, so raising it does not download
  faster, it risks OOM inside the runtime's memory cap.
- A season is downloaded episode by episode; a failing episode is recorded as
  `failed` and the batch continues, and the exit code becomes `1`.
- `--limit SECONDS` truncates the segment list before downloading: useful to
  smoke-test a source, never for the library.
- Existing files are verified with ffprobe and skipped unless `--force` is
  given.
