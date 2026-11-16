# Configuración

verduflix reads one TOML file that lives **outside** the repository. The
repository ships a fully commented template, [`verduflix.example.toml`](../verduflix.example.toml);
do not copy it by hand. The program writes, explains and validates the real file:

| Command | What it does |
| --- | --- |
| `config init [--yes] [--path P]` | Detects sensible defaults, asks only what it cannot deduce, writes the file with mode `0600` and prints its path and contents. Never uses the network. |
| `config show` | Effective value of every key plus its origin (`flag`, `env`, `file`, `default`), and the effective path. |
| `config status --json` | One JSON object (`configured`, `path`, `path_source`, `exists`, `missing_paths`, `sources_enabled`, ...). Exit `0` when configured, `1` when not. |
| `config doctor [--json]` | Validates the library root, library directories, readability as the `plex` user, umask, setgid and `ffmpeg`/`ffprobe`. Exit `0` unless there is a real blocker. |

All of them are also reachable as `verduflix config ...`.

## Effective path

The file is looked up in this order; `config init` and `config show` always print
the path they are using, and `config status --json` adds `path_source` with the
criterion:

1. `$VERDUFLIX_CONFIG` → `path_source: "VERDUFLIX_CONFIG"`
2. `$XDG_CONFIG_HOME/verduflix/config.toml` → `path_source: "XDG_CONFIG_HOME"`
3. `$HOME/.config/verduflix/config.toml` → `path_source: "HOME"`
4. platform home fallback → `path_source: "default"`

The path depends on `XDG_CONFIG_HOME`/`HOME`. Agent harnesses may redirect both,
so `~/.config/verduflix/config.toml` is not necessarily the real user's home.
Set `VERDUFLIX_CONFIG` when you need a specific file.

## Precedence

| Layer | Origin label | Notes |
| --- | --- | --- |
| CLI flag | `flag` | `--root`, `--audio`, `--workers`, `--subs` |
| Environment variable | `env` | `VERDUFLIX_*`, see `docs/CLI.md` |
| Config file | `file` | the TOML above |
| Built-in default | `default` | what the CLI does with no configuration |

The rule is implemented once, in `tools/vf_config.py` (`resolve`), and every
consumer reuses it. The template documents every key; this page does not repeat
it.
