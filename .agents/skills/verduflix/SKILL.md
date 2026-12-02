---
name: verduflix
description: Search and download a movie, a whole series season, or a single episode into the Plex library at /srv/media (movies/ and tv/) using the local verduflix CLI. Use when the user asks to download, add, grab or fill in a film, show, season or episode for the library — for example "bájame The Matrix", "descarga Breaking Bad en español", "add season 2 of Dark". Defaults to VO (the original version) audio and never downloads a dub unless the user asks for one explicitly.
---

# verduflix

Download media into the Plex library with one command. The CLI is
`tools/framextv_dl.py`; it resolves the title on
its own sources, downloads the HLS stream, remuxes an MP4, verifies it with
ffprobe and records it in a local registry.

## Onboarding (first run)

Before the first download, check whether the machine is configured. Do not
assume it is, and do not read or write the config file yourself.

```bash
python3 tools/framextv_dl.py config status --json
```

- `"configured": true` (exit `0`) → go ahead with the user's request.
- `"configured": false` (exit non-zero) → welcome the user and run
  `python3 tools/framextv_dl.py config init`. The command asks only what it
  cannot deduce (library root, preferred audio, enabled sources). **Relay every
  question to the user verbatim and use their answer.** `config init --yes`
  accepts the detected defaults and is fine only when the user has agreed to
  them. `config init` never touches the network; it writes one local file and
  prints its exact path and contents — show both to the user.
- `path` / `path_source` tell you which file is in use. `HOME` and
  `XDG_CONFIG_HOME` may be redirected by an agent harness, so never hand-write
  `~/.config/verduflix/config.toml`: `VERDUFLIX_CONFIG` is what pins a specific
  path, and `config init --path` can write one.

**Never write configuration files yourself.** The program asks, validates and
writes; you converse and invoke. The template `verduflix.example.toml` is
reference only.

When a download fails on permissions or a missing path, run
`python3 tools/framextv_dl.py config doctor` (add `--json` to parse it) and
report its checks. It exists because onboarding and the costliest real failure
(library permissions/umask versus the `plex` user) are the same question.

## When to invoke

Use this skill when the user wants media **acquired** into the library:

- "download / grab / add / fill in" + a movie, show, season or episode
- a bare title in the context of the library ("I want The Matrix on Plex")

Do not use it to browse, rename, transcode or reorganise an existing library, and
do not use it for anything that is not a media acquisition request.

## Exact commands

Run from the repository root (the directory containing `tools/`).

```bash
# movie
python3 tools/framextv_dl.py "the matrix"

# whole season (default season is 1)
python3 tools/framextv_dl.py "breaking bad s3"

# one episode
python3 tools/framextv_dl.py "breaking bad s2e5"

# choose from a numbered candidate list
python3 tools/framextv_dl.py "harry potter" --pick 2

# plan only, no download
python3 tools/framextv_dl.py "the matrix" --dry-run --json

# restrict to one source
python3 tools/framextv_dl.py "dark s1" --fuente seriesflix

# a language other than VO needs the user's explicit choice
python3 tools/framextv_dl.py "relatos salvajes" --audio latino
python3 tools/framextv_dl.py "the matrix" --audio any
```

Season/episode markers: `s3`, `season 3`, `temporada 3`, `s2e5`, `2x5`.

## Language rule (read this before downloading)

The user watches **VO, the original version**; that is the default and the only
language the CLI downloads on its own. It checks the audio selectors of the
title page (seriesflix/pelisflix publish `CASTELLANO`, `LATINO`, `SUBTITULADO`
blocks; framextv carries only the original English, labelled `vo`) and stops when
that cannot be met.

- **Never pass `--audio` on your own initiative.** The default is already VO and
  an explicit flag overrides it: `--audio castellano` downloads a Spanish dub.
  Pass `--audio <lang>` only when the user explicitly asked for that language in
  this conversation, and pass exactly that language — never `any`, never a guess.
- Exit code `3` means **nothing was downloaded** because a language decision is
  required. The output lists the audios the title really has, with their labels.
- When that happens: **stop and ask the user** whether they accept a different
  language. Never choose one yourself, never assume `latino` == `castellano`,
  and never retry silently with a different `--audio` value.
- Read the **alternatives** list first. When another candidate of the same search
  does have the requested language, both the message and `alternatives` in JSON
  name it (`{pick, title, year, audio, source}`) with the `--pick N` that takes
  it. Show it to the user and let them choose; never add `--pick` on your own.
- After the user answers, re-run the same command with exactly one of
  `--audio castellano`, `--audio latino`, `--audio vose` or `--audio any`.
- A Spanish production is labelled `castellano`, not `vo`, so its own VO track
  does not match the default: treat it as a language question to ask, and never
  decide on your own that "Spanish film" means the dub is fine.
- `unknown` labels block too: a label the parser cannot recognise is never
  accepted.

## Preferred workflow

1. `--dry-run --json` first. It resolves the title, the audio track and the
   exact destination paths without downloading. Confirm the title and year match
   what the user asked for, and that `chosen_audio` is `vo` (the original
   version) unless the user asked for another language.
2. If the JSON came back `ok: true`, run the same command **without**
   `--dry-run`, in the foreground. Long downloads take minutes; do not start
   several at once on this host.
3. Report the `outputs[].path` values and their sizes.

## Expected output layout

```
/srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4
/srv/media/tv/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mp4
```

Scratch space is `/srv/media/.framextv-tmp` while downloading; the trash for
deletions is `/srv/media/.verduflix-trash`. Neither holds final media.

The CLI leaves its output readable by Plex regardless of umask: the `.mp4` and
its `.srt`/`.vtt` sidecars at `0644`, and every directory it creates at `02775`.
Do not chmod or re-chown library paths by hand.

## Resource limits

Segment downloads run with a bounded thread pool of **2 workers**
(`--workers N`, default `2`). This host has 2 cores and 2.9 GiB of RAM, so a
higher count does not download faster; it risks running out of memory. Never
raise it on your own initiative.

## JSON mode for agents

`--json` prints exactly one JSON object on stdout; all progress and error text
goes to stderr, so stdout can be piped straight into a JSON parser.

Keys: `ok`, `query`, `root`, `dry_run`, `item`,
`candidates[{title,year,type,sources}]`, `targets[{path,season,episode,name}]`,
`requested_audio`, `chosen_audio{source,audio,label,url}`, `audios[...]`,
`alternatives[{pick,title,year,audio,source}]`, `needs_decision`, `reason`,
`consent`, `outputs[{path,bytes,duration}]`, `skipped[]`, `failures[]`, `error`.

`reason` is `audio_language_unavailable` or
`english_only_source_requires_confirmation` when the run was blocked; both come
with `needs_decision: true`, the `audios` list you must show the user, and
`alternatives`: the candidates of the same search that *do* have the requested
language, each with the `--pick` that takes it (empty when none qualifies).

Example:

```bash
python3 tools/framextv_dl.py "the matrix" --dry-run --json | python3 -m json.tool
```

## Exit codes and failures

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | Everything requested is in the library (downloaded or already present) | Report the paths |
| `1` | Nothing was done: no results, or no file landed | Show the `failures`/`error`, do not loop |
| `2` | Error: invalid usage, ambiguous query, or a source is down | Ambiguous → show the numbered candidates and ask which one (then `--pick N`); source down → report the host from the error |
| `3` | Language decision required: no track in the requested language (default `vo`, the original version) | **Stop.** Show the available `audios` with their labels and the `alternatives` (if any) and ask the user which language or which `--pick` they want; re-run only with the flag they chose (`--audio castellano|latino|vose|any`, `--pick N`). Nothing was downloaded |

`failures[]` holds one line per file that failed. A season can exit `1` with some
episodes already downloaded: report exactly which ones are missing.

## What NOT to do

- **Do not invent a language.** Exit `3` is a question for the user, not a
  problem to work around: never add `--audio`, `--pick` or `--fuente framextv` on
  your own initiative, and never describe a latino/vose copy as castellano.
- **Do not guess titles.** Never invent a year, slug, episode name or source URL,
  and never retry with a slightly different spelling hoping it resolves. If the
  result is not the title the user asked for, say so and ask.
- **Do not loop on a dead source.** A dead mirror fails with the URL and host it
  could not reach. Retry at most once; if it still fails, report it and stop.
  Ephemeral mirrors are the user's decision to change
  (`VERDUFLIX_SERIESFLIX_BASE` / `VERDUFLIX_PELISFLIX_BASE`).
- **Do not run parallel downloads or raise `--workers`.** The CLI already uses
  two segment workers by default, because this host has 2 cores and 2.9 GiB of
  RAM: raising the count risks OOM without downloading faster. Start one
  download, wait, then start the next.
- **Do not download "to test".** Use `--dry-run` for that. `--limit SECONDS`
  truncates the stream and must never be used for library content.
- **Do not move, rename or delete files in `/srv/media`** on your own. Library
  maintenance is the user's call (`--borrar` needs `--si` from them).
- **Do not pass `--json` together with `--historial`, `--borrar`, `--purgar` or
  `--importar`**; that combination is rejected with exit `2`.

Full flag reference: `docs/CLI.md` in the repository.
