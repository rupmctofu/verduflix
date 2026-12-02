#!/usr/bin/env python3
"""Configuración de verduflix (S11): fichero TOML, precedencia y comandos.

La precedencia se prueba de una sola vez, sobre `vf_config.resolve`: flag >
entorno > fichero > default. Las pruebas de integración comprueban que el CLI
existente consume exactamente esa misma resolución, y que sin fichero de
configuración el comportamiento es el de siempre.

Todo el estado vive en directorios temporales fuera del árbol de trabajo.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))

import framextv_dl as dl  # noqa: E402
import framextv_registry as reg  # noqa: E402
import vf_config as vfc  # noqa: E402

MOVIE = dl.Item("603", "The Matrix", "movie", "1999", sources=("pelisflix",))
PAGE_AUDIOS = [{
    "source": "pelisflix", "audio": "castellano",
    "label": "CASTELLANO · Principal", "url": "https://nupload.my/watch/C1",
}]


# ------------------------------------------------------------------- helpers


@contextlib.contextmanager
def sandbox():
    """Entorno limpio: ningún VERDUFLIX_* heredado y HOME/XDG temporales."""
    with tempfile.TemporaryDirectory(prefix="verduflix_cfg_") as tmp:
        root = Path(tmp)
        (root / "home").mkdir()
        (root / "media").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("VERDUFLIX_")}
        env["HOME"] = str(root / "home")
        env["XDG_CONFIG_HOME"] = str(root / "xdg")
        env["VERDUFLIX_CONFIG"] = str(root / "config.toml")
        with mock.patch.dict(os.environ, env, clear=True):
            yield root


def run_config(argv):
    """Ejecuta el grupo `config` y devuelve `(código, stdout, stderr)`."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = vfc.main(argv)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def run_cli(argv):
    """Ejecuta `framextv_dl.main()` como lo haría la shell."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["framextv_dl.py", *argv]), \
         contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = dl.main()
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def write_config(root, text, name="config.toml"):
    path = root / name
    path.write_text(text, encoding="utf-8")
    return path


def status_json(root):
    code, out, err = run_config(["status", "--json"])
    return code, json.loads(out), out, err


# -------------------------------------------------------- resolución de rutas


class ConfigPathTest(unittest.TestCase):
    """La ruta efectiva y su criterio, nunca dentro del repositorio."""

    def test_verduflix_config_wins_over_everything(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_CONFIG"] = str(root / "elegido.toml")
            path, source = vfc.config_path()
            self.assertEqual(path, root / "elegido.toml")
            self.assertEqual(source, "VERDUFLIX_CONFIG")

    def test_xdg_config_home_is_used_when_no_explicit_file(self):
        with sandbox() as root:
            os.environ.pop("VERDUFLIX_CONFIG")
            path, source = vfc.config_path()
            self.assertEqual(path, root / "xdg" / "verduflix" / "config.toml")
            self.assertEqual(source, "XDG_CONFIG_HOME")

    def test_home_is_used_when_xdg_is_not_set(self):
        with sandbox() as root:
            os.environ.pop("VERDUFLIX_CONFIG")
            os.environ.pop("XDG_CONFIG_HOME")
            path, source = vfc.config_path()
            self.assertEqual(path, root / "home" / ".config" / "verduflix" / "config.toml")
            self.assertEqual(source, "HOME")

    def test_fallback_source_when_no_home_variables_exist(self):
        with sandbox() as root:
            os.environ.pop("VERDUFLIX_CONFIG")
            os.environ.pop("XDG_CONFIG_HOME")
            os.environ.pop("HOME")
            with mock.patch("pathlib.Path.home", return_value=root / "pwhome"):
                path, source = vfc.config_path()
            self.assertEqual(source, "default")
            self.assertEqual(path, root / "pwhome" / ".config" / "verduflix" / "config.toml")

    def test_default_path_is_never_inside_the_repository(self):
        with sandbox():
            os.environ.pop("VERDUFLIX_CONFIG")
            for xdg in (False, True):
                if not xdg:
                    os.environ.pop("XDG_CONFIG_HOME")
                path, _source = vfc.config_path()
                self.assertNotIn(vfc.BASE, path.parents)
                self.assertNotEqual(path.parents[0], vfc.BASE)


# ------------------------------------------------------------- precedencia


MATRIX = {
    "media_root": ("/srv/media", "/file/media", "/env/media", "/flag/media"),
    "audio": ("vo", "castellano", "latino", "any"),
    "sources": (["framextv", "seriesflix", "pelisflix"], ["pelisflix"],
                ["framextv"], ["seriesflix"]),
    "workers": (2, 3, 4, 5),
    "subs": (None, "es", "pt", "en"),
    "work_dir": (None, "/file/work", "/env/work", "/flag/work"),
    "db": (vfc.DEFAULTS["db"], "/file/x.db", "/env/x.db", "/flag/x.db"),
}


class PrecedenceMatrixTest(unittest.TestCase):
    """`resolve` es el único sitio donde vive la precedencia: matriz completa."""

    def test_default_layer(self):
        with sandbox():
            for key, (default, _file, _env, _flag) in MATRIX.items():
                value, origin = vfc.resolve(key, config={})
                self.assertEqual(value, default, key)
                self.assertEqual(origin, "default", key)

    def test_file_layer(self):
        with sandbox():
            for key, (_default, file_value, _env, _flag) in MATRIX.items():
                value, origin = vfc.resolve(key, config={key: file_value})
                self.assertEqual(value, file_value, key)
                self.assertEqual(origin, "file", key)

    def test_env_wins_over_file(self):
        with sandbox():
            for key, (_default, file_value, env_value, _flag) in MATRIX.items():
                os.environ[vfc.ENV_VARS[key]] = (
                    ",".join(env_value) if key == "sources" else str(env_value)
                )
                value, origin = vfc.resolve(key, config={key: file_value})
                self.assertEqual(value, env_value, key)
                self.assertEqual(origin, "env", key)

    def test_flag_wins_over_env_and_file(self):
        with sandbox():
            for key, (_default, file_value, env_value, flag_value) in MATRIX.items():
                os.environ[vfc.ENV_VARS[key]] = (
                    ",".join(env_value) if key == "sources" else str(env_value)
                )
                value, origin = vfc.resolve(
                    key, flag=flag_value, config={key: file_value}
                )
                self.assertEqual(value, flag_value, key)
                self.assertEqual(origin, "flag", key)

    def test_env_wins_without_a_file(self):
        with sandbox():
            for key, (_default, _file, env_value, _flag) in MATRIX.items():
                os.environ[vfc.ENV_VARS[key]] = (
                    ",".join(env_value) if key == "sources" else str(env_value)
                )
                value, origin = vfc.resolve(key, config={})
                self.assertEqual(value, env_value, key)
                self.assertEqual(origin, "env", key)

    def test_flag_wins_without_env_or_file(self):
        with sandbox():
            for key, (_default, _file, _env, flag_value) in MATRIX.items():
                value, origin = vfc.resolve(key, flag=flag_value, config={})
                self.assertEqual(value, flag_value, key)
                self.assertEqual(origin, "flag", key)

    def test_empty_environment_value_is_treated_as_unset(self):
        with sandbox():
            os.environ["VERDUFLIX_MEDIA_ROOT"] = ""
            value, origin = vfc.resolve("media_root", config={})
            self.assertEqual(value, "/srv/media")
            self.assertEqual(origin, "default")


# ------------------------------------------------------------- lectura/escritura


class ConfigFileTest(unittest.TestCase):
    def test_missing_file_is_an_empty_config(self):
        with sandbox() as root:
            self.assertEqual(vfc.load(root / "no-existe.toml"), {})

    def test_render_round_trips_through_tomllib(self):
        values = {
            "media_root": '/tmp/raro "con" \\ y ñandú',
            "audio": "castellano",
            "sources": ["framextv", "pelisflix"],
            "workers": 3,
            "subs": "es",
            "work_dir": "/tmp/w",
            "db": "/tmp/db.sqlite",
        }
        text = vfc.render(values)
        import tomllib

        self.assertEqual(tomllib.loads(text), values)
        self.assertIn("[", text)  # la lista sigue siendo TOML válido

    def test_write_creates_parents_and_mode_0600(self):
        with sandbox() as root:
            path = root / "a" / "b" / "config.toml"
            values = {"media_root": "/srv/media", "audio": "castellano",
                      "sources": ["framextv", "seriesflix", "pelisflix"],
                      "workers": 2}
            vfc.write(path, values)
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(vfc.load(path), values)

    def test_load_rejects_an_unknown_key(self):
        with sandbox() as root:
            path = write_config(root, 'media_rot = "/srv/media"\n')
            with self.assertRaises(vfc.ConfigError) as ctx:
                vfc.load(path)
            self.assertIn("media_rot", str(ctx.exception))
            self.assertIn(str(path), str(ctx.exception))

    def test_load_rejects_invalid_types(self):
        cases = {
            "workers = 0\n": "workers",
            'workers = "dos"\n': "workers",
            'sources = "framextv"\n': "sources",
            "sources = []\n": "sources",
            'sources = ["otra"]\n': "sources",
            'audio = "klingon"\n': "audio",
            'subs = 3\n': "subs",
            "media_root = 4\n": "media_root",
        }
        with sandbox() as root:
            for text, needle in cases.items():
                path = write_config(root, text)
                with self.assertRaises(vfc.ConfigError, msg=text) as ctx:
                    vfc.load(path)
                self.assertIn(needle, str(ctx.exception))

    def test_load_rejects_invalid_toml_naming_the_path(self):
        with sandbox() as root:
            path = write_config(root, "media_root = \n")
            with self.assertRaises(vfc.ConfigError) as ctx:
                vfc.load(path)
            self.assertIn(str(path), str(ctx.exception))


# ------------------------------------------------- preservar el comportamiento


class PreserveWithoutConfigTest(unittest.TestCase):
    """Sin fichero de configuración, todo sigue exactamente como antes."""

    def test_media_root_default(self):
        with sandbox():
            self.assertEqual(dl.media_root(), Path("/srv/media"))

    def test_parser_defaults(self):
        with sandbox():
            args = dl.build_parser().parse_args(["consulta"])
            self.assertEqual(args.workers, 2)
            self.assertEqual(args.audio, "vo")
            self.assertIsNone(args.subs)
            self.assertEqual(args.fuente, "auto")

    def test_work_root_default(self):
        with sandbox() as root:
            media = root / "media"
            self.assertEqual(dl.work_root(media), media / ".framextv-tmp")
            self.assertTrue((media / ".framextv-tmp").is_dir())

    def test_registry_db_default(self):
        with sandbox():
            expected = Path(dl.__file__).resolve().parent.parent / "data" / "framextv.db"
            self.assertEqual(reg.db_path(), expected)

    def test_all_sources_enabled(self):
        with sandbox():
            self.assertEqual(
                dl.enabled_sources(), ("framextv", "seriesflix", "pelisflix")
            )

    def test_targets_under_srv_media(self):
        with sandbox():
            self.assertEqual(
                dl.movie_target(MOVIE),
                Path("/srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4"),
            )


# ------------------------------------------------------- integración con el CLI


class WiringTest(unittest.TestCase):
    """Cada valor del CLI sale de `resolve`, con la misma precedencia."""

    def test_media_root_from_file_then_env_then_flag(self):
        with sandbox() as root:
            write_config(root, f'media_root = "{root / "filemedia"}"\n')
            self.assertEqual(dl.media_root(), root / "filemedia")
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "envmedia")
            self.assertEqual(dl.media_root(), root / "envmedia")
            with mock.patch.object(dl, "resolve_item",
                                   return_value=(MOVIE, [MOVIE], None, None)), \
                 mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS):
                code, out, _err = run_cli(
                    ["the matrix", "--dry-run", "--json", "--root", str(root / "flagmedia"),
                     "--audio", "castellano"]
                )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["root"], str(root / "flagmedia"))

    def test_audio_from_file_then_env_then_flag(self):
        with sandbox() as root:
            write_config(root, 'audio = "latino"\n')
            self.assertEqual(dl.build_parser().parse_args(["x"]).audio, "latino")
            os.environ["VERDUFLIX_AUDIO"] = "vose"
            self.assertEqual(dl.build_parser().parse_args(["x"]).audio, "vose")
            self.assertEqual(
                dl.build_parser().parse_args(["x", "--audio", "any"]).audio, "any"
            )

    def test_workers_from_file_then_env_then_flag(self):
        with sandbox() as root:
            write_config(root, "workers = 3\n")
            self.assertEqual(dl.build_parser().parse_args(["x"]).workers, 3)
            os.environ["VERDUFLIX_WORKERS"] = "4"
            self.assertEqual(dl.build_parser().parse_args(["x"]).workers, 4)
            self.assertEqual(
                dl.build_parser().parse_args(["x", "--workers", "6"]).workers, 6
            )

    def test_subs_from_file_then_env_then_flag(self):
        with sandbox() as root:
            write_config(root, 'subs = "pt"\n')
            self.assertEqual(dl.build_parser().parse_args(["x"]).subs, "pt")
            os.environ["VERDUFLIX_SUBS"] = "en"
            self.assertEqual(dl.build_parser().parse_args(["x"]).subs, "en")
            self.assertEqual(dl.build_parser().parse_args(["x", "--subs"]).subs, "es")

    def test_work_dir_from_file_then_env(self):
        with sandbox() as root:
            write_config(root, f'work_dir = "{root / "filework"}"\n')
            self.assertEqual(dl.work_root(root / "media"), root / "filework")
            os.environ["VERDUFLIX_WORK_DIR"] = str(root / "envwork")
            self.assertEqual(dl.work_root(root / "media"), root / "envwork")

    def test_db_from_file_then_env(self):
        with sandbox() as root:
            write_config(root, f'db = "{root / "file.db"}"\n')
            self.assertEqual(reg.db_path(), root / "file.db")
            os.environ["VERDUFLIX_DB"] = str(root / "env.db")
            self.assertEqual(reg.db_path(), root / "env.db")

    def test_enabled_sources_restrict_auto_search(self):
        with sandbox() as root:
            write_config(root, 'sources = ["pelisflix"]\n')
            self.assertEqual(dl.enabled_sources(), ("pelisflix",))
            seen = []

            def fake(provider, term, per_source):
                seen.append(provider)
                return []

            with mock.patch.object(dl, "_search_source", side_effect=fake):
                dl.search_all("dune")
            self.assertEqual(seen, ["pelisflix"])

    def test_invalid_config_fails_loudly(self):
        with sandbox() as root:
            write_config(root, 'workers = "dos"\n')
            with self.assertRaises(vfc.ConfigError) as ctx:
                dl.build_parser()
            self.assertIn("workers", str(ctx.exception))
            code, out, err = run_cli(["the matrix", "--dry-run"])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("workers", err)


# ------------------------------------------------------------------- config init


class ConfigInitTest(unittest.TestCase):
    def test_yes_writes_detected_defaults_and_reports_path_and_content(self):
        with sandbox() as root:
            media = root / "media"
            with mock.patch.object(vfc, "detect_media_root", return_value=str(media)):
                code, out, err = run_config(["init", "--yes"])
            path = root / "config.toml"
            self.assertEqual(code, 0, err)
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            data = vfc.load(path)
            self.assertEqual(data["media_root"], str(media))
            self.assertEqual(data["audio"], "vo")
            self.assertEqual(data["workers"], 2)
            self.assertEqual(data["sources"], ["framextv", "seriesflix", "pelisflix"])
            # ruta efectiva y contenido exacto, siempre visibles
            self.assertIn(str(path), out)
            self.assertIn(f'media_root = "{media}"', out)
            self.assertIn("0600", out)

    def test_environment_media_root_is_proposed(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "envmedia")
            code, _out, err = run_config(["init", "--yes"])
            self.assertEqual(code, 0, err)
            self.assertEqual(vfc.load()["media_root"], str(root / "envmedia"))

    def test_interactive_answers_are_validated_and_written(self):
        with sandbox() as root:
            media = root / "media"
            answers = [str(media), "latino", "pelisflix"]
            with mock.patch.object(vfc, "detect_media_root", return_value=str(media)), \
                 mock.patch("builtins.input", side_effect=answers):
                code, out, err = run_config(["init"])
            self.assertEqual(code, 0, err)
            data = vfc.load()
            self.assertEqual(data["media_root"], str(media))
            self.assertEqual(data["audio"], "latino")
            self.assertEqual(data["sources"], ["pelisflix"])
            self.assertIn(str(root / "config.toml"), out)

    def test_invalid_audio_answer_is_asked_again(self):
        with sandbox() as root:
            answers = [str(root / "media"), "klingon", "latino", "framextv"]
            with mock.patch.object(vfc, "detect_media_root", return_value=str(root / "media")), \
                 mock.patch("builtins.input", side_effect=answers):
                code, _out, err = run_config(["init"])
            self.assertEqual(code, 0, err)
            self.assertEqual(vfc.load()["audio"], "latino")

    def test_path_option_writes_there_and_explains_how_to_use_it(self):
        with sandbox() as root:
            target = root / "otro" / "vf.toml"
            code, out, err = run_config(["init", "--yes", "--path", str(target)])
            self.assertEqual(code, 0, err)
            self.assertTrue(target.is_file())
            self.assertIn(str(target), out)
            self.assertIn("VERDUFLIX_CONFIG", out)

    def test_existing_file_needs_confirmation_when_interactive(self):
        with sandbox() as root:
            path = write_config(root, 'media_root = "/otra"\n')
            before = path.read_text(encoding="utf-8")
            with mock.patch("builtins.input", side_effect=["n"]):
                code, out, _err = run_config(["init"])
            self.assertEqual(code, 1)
            self.assertEqual(path.read_text(encoding="utf-8"), before)
            self.assertIn("No se escribió nada", out)

    def test_never_touches_the_network(self):
        with sandbox() as root:
            with mock.patch("socket.socket", side_effect=AssertionError("red")), \
                 mock.patch.object(vfc, "detect_media_root", return_value=str(root / "media")):
                code, _out, err = run_config(["init", "--yes"])
            self.assertEqual(code, 0, err)

    def test_module_has_no_network_client(self):
        source = Path(vfc.__file__).read_text(encoding="utf-8")
        for needle in ("requests", "urllib.request", "http.client", "socket"):
            self.assertNotIn(needle, source)

    def test_last_line_hint_mentions_path_source(self):
        with sandbox() as root:
            code, out, err = run_config(["init", "--yes"])
            self.assertEqual(code, 0, err)
            self.assertIn("VERDUFLIX_CONFIG", out)
            self.assertIn(str(root / "config.toml"), out)


# ------------------------------------------------------------------- config show


class ConfigShowTest(unittest.TestCase):
    def test_prints_value_and_origin_per_key_and_the_effective_path(self):
        with sandbox() as root:
            path = write_config(
                root,
                'media_root = "/srv/media"\naudio = "latino"\nworkers = 4\n',
            )
            os.environ["VERDUFLIX_SUBS"] = "pt"
            code, out, err = run_config(["show"])
            self.assertEqual(code, 0, err)
            self.assertIn(str(path), out)
            self.assertIn("/srv/media", out)
            self.assertIn("[file]", out)
            self.assertIn("[env]", out)
            self.assertIn("[default]", out)
            self.assertIn("latino", out)
            self.assertIn("VERDUFLIX_CONFIG", out)  # criterio de la ruta
            for key in vfc.KEYS:
                self.assertIn(key, out)

    def test_work_dir_default_is_derived_and_labelled_default(self):
        with sandbox():
            code, out, err = run_config(["show"])
            self.assertEqual(code, 0, err)
            self.assertIn(".framextv-tmp", out)
            self.assertIn("[default]", out)


# ----------------------------------------------------------------- config status


class ConfigStatusTest(unittest.TestCase):
    def test_before_init_is_not_configured_and_exits_nonzero(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            code, payload, out, err = status_json(root)
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertEqual(out.strip().count("\n"), 0)  # un único objeto, nada más
            self.assertFalse(payload["configured"])
            self.assertEqual(payload["path"], str(root / "config.toml"))
            self.assertEqual(payload["path_source"], "VERDUFLIX_CONFIG")
            self.assertFalse(payload["exists"])
            self.assertEqual(payload["missing_paths"], [])
            self.assertEqual(
                payload["sources_enabled"], ["framextv", "seriesflix", "pelisflix"]
            )

    def test_after_init_is_configured_and_exits_zero(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            code, _out, err = run_config(["init", "--yes"])
            self.assertEqual(code, 0, err)
            code, payload, out, _err = status_json(root)
            self.assertEqual(code, 0)
            self.assertTrue(payload["configured"])
            self.assertTrue(payload["exists"])
            self.assertEqual(payload["path"], str(root / "config.toml"))
            self.assertEqual(payload["path_source"], "VERDUFLIX_CONFIG")
            self.assertEqual(payload["missing_paths"], [])
            self.assertEqual(payload["media_root"], str(root / "media"))

    def test_existing_file_with_missing_media_root_is_not_configured(self):
        with sandbox() as root:
            missing = root / "no-existe"
            write_config(root, f'media_root = "{missing}"\n')
            code, payload, _out, _err = status_json(root)
            self.assertEqual(code, 1)
            self.assertFalse(payload["configured"])
            self.assertTrue(payload["exists"])
            self.assertEqual(payload["missing_paths"], [str(missing)])

    def test_path_source_is_xdg_when_no_explicit_file(self):
        with sandbox() as root:
            os.environ.pop("VERDUFLIX_CONFIG")
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            (root / "xdg" / "verduflix").mkdir(parents=True)
            (root / "xdg" / "verduflix" / "config.toml").write_text(
                f'media_root = "{root / "media"}"\n', encoding="utf-8"
            )
            code, payload, _out, _err = status_json(root)
            self.assertEqual(code, 0)
            self.assertEqual(
                payload["path"], str(root / "xdg" / "verduflix" / "config.toml")
            )
            self.assertEqual(payload["path_source"], "XDG_CONFIG_HOME")

    def test_verduflix_config_wins_over_xdg_for_the_path(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_CONFIG"] = str(root / "explicito.toml")
            code, payload, _out, _err = status_json(root)
            self.assertEqual(code, 1)
            self.assertEqual(payload["path"], str(root / "explicito.toml"))
            self.assertEqual(payload["path_source"], "VERDUFLIX_CONFIG")

    def test_human_output_names_the_state_and_the_path(self):
        with sandbox() as root:
            code, out, err = run_config(["status"])
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn(str(root / "config.toml"), out)
            self.assertIn("no configurado", out)


# ----------------------------------------------------------------- config doctor


class ConfigDoctorTest(unittest.TestCase):
    def doctor_json(self):
        code, out, err = run_config(["doctor", "--json"])
        self.assertEqual(err, "")
        return code, json.loads(out), out

    def test_healthy_tree_warns_about_setgid_but_exits_zero(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            with mock.patch.object(vfc, "_plex_probe", return_value=(None, "sin sudo")), \
                 mock.patch.object(vfc, "_read_umask", return_value=0o022), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, payload, out = self.doctor_json()
            self.assertEqual(code, 0)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["blockers"], [])
            self.assertTrue(any("setgid" in w for w in payload["warnings"]))
            names = {c["name"] for c in payload["checks"]}
            self.assertIn("ffmpeg", names)
            self.assertIn("ffprobe", names)
            self.assertIn("media_root", names)
            self.assertIn(str(root / "media"), out)

    def test_missing_media_root_is_a_blocker(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "no-existe")
            with mock.patch.object(vfc, "_plex_probe", return_value=(None, "sin sudo")), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, payload, _out = self.doctor_json()
            self.assertEqual(code, 1)
            self.assertFalse(payload["ok"])
            self.assertTrue(any("no-existe" in b for b in payload["blockers"]))

    def test_unwritable_media_root_is_a_blocker(self):
        with sandbox() as root:
            media = root / "media"
            media.chmod(0o555)
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(media)
            with mock.patch.object(vfc, "_plex_probe", return_value=(None, "sin sudo")), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, payload, _out = self.doctor_json()
            self.assertEqual(code, 1)
            self.assertTrue(any("escrib" in b for b in payload["blockers"]))

    def test_missing_ffmpeg_is_a_blocker(self):
        with sandbox() as root:
            with mock.patch.object(vfc, "_plex_probe", return_value=(None, "sin sudo")), \
                 mock.patch.object(vfc.shutil, "which", return_value=None):
                code, payload, _out = self.doctor_json()
            self.assertEqual(code, 1)
            self.assertTrue(any("ffmpeg" in b for b in payload["blockers"]))

    def test_restrictive_umask_is_a_warning_not_a_blocker(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            with mock.patch.object(vfc, "_plex_probe", return_value=(None, "sin sudo")), \
                 mock.patch.object(vfc, "_read_umask", return_value=0o077), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, payload, _out = self.doctor_json()
            self.assertEqual(code, 0)
            self.assertTrue(any("umask" in w for w in payload["warnings"]))

    def test_sudo_unavailable_is_a_warning(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            with mock.patch.object(vfc, "_plex_probe",
                                   return_value=(None, "sudo no está disponible")), \
                 mock.patch.object(vfc, "_read_umask", return_value=0o022), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, payload, _out = self.doctor_json()
            self.assertEqual(code, 0)
            self.assertTrue(any("sudo" in w for w in payload["warnings"]))

    def test_plex_cannot_read_is_a_blocker(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            with mock.patch.object(vfc, "_plex_probe", return_value=("plex", "")), \
                 mock.patch.object(vfc, "_plex_can_read", return_value=False), \
                 mock.patch.object(vfc, "_read_umask", return_value=0o022), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, payload, _out = self.doctor_json()
            self.assertEqual(code, 1)
            self.assertTrue(any("plex" in b for b in payload["blockers"]))

    def test_human_output_marks_every_check(self):
        with sandbox() as root:
            os.environ["VERDUFLIX_MEDIA_ROOT"] = str(root / "media")
            with mock.patch.object(vfc, "_plex_probe", return_value=(None, "sin sudo")), \
                 mock.patch.object(vfc, "_read_umask", return_value=0o022), \
                 mock.patch.object(vfc.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"):
                code, out, err = run_config(["doctor"])
            self.assertEqual(code, 0, err)
            self.assertIn("media_root", out)
            self.assertIn("ffmpeg", out)


# ------------------------------------------------------------- docs y artefactos


REPO = Path(__file__).resolve().parent.parent


class RepositoryAssetsTest(unittest.TestCase):
    def test_example_toml_is_valid_and_fully_commented(self):
        import tomllib

        text = (REPO / "verduflix.example.toml").read_text(encoding="utf-8")
        self.assertEqual(tomllib.loads(text), {})  # todo comentado, TOML válido
        for key in vfc.KEYS:
            self.assertIn(key, text)
        self.assertNotIn("/home/", text)
        self.assertIn("config init", text)

    def test_gitignore_covers_artifacts_and_keeps_the_template(self):
        import fnmatch

        patterns = [
            line.strip() for line in
            (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for expected in ("__pycache__/", "*.pyc", "data/*.db", "data/*.db-*",
                         "_e2e/", ".framextv-tmp/", "output/", "*.log"):
            self.assertIn(expected, patterns)
        self.assertFalse(
            any(fnmatch.fnmatch("verduflix.example.toml", p) for p in patterns),
            "el template no debe quedar ignorado",
        )

    def test_agents_md_onboards_and_states_the_security_rules(self):
        text = (REPO / "AGENTS.md").read_text(encoding="utf-8")
        for needle in ("make test", "config init", "config show", "config status",
                       "config doctor", "untrusted", "VERDUFLIX_CONFIG",
                       "XDG_CONFIG_HOME", "never"):
            self.assertIn(needle, text)

    def test_config_doc_has_the_precedence_table_and_points_at_the_template(self):
        text = (REPO / "docs/CONFIG.md").read_text(encoding="utf-8")
        self.assertIn("verduflix.example.toml", text)
        self.assertIn("config init", text)
        for layer in ("flag", "env", "file", "default"):
            self.assertIn(layer, text)
        self.assertIn("XDG_CONFIG_HOME", text)
        self.assertIn("VERDUFLIX_CONFIG", text)

    def test_skill_teaches_onboarding_without_hand_written_config(self):
        text = (REPO / ".agents/skills/verduflix/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("config status --json", text)
        self.assertIn("config init", text)
        self.assertIn("config doctor", text)
        self.assertIn("Never write", text)

    def test_readme_quick_start_mentions_the_first_run_flow(self):
        text = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("config init", text)
        self.assertIn("config status", text)


# ------------------------------------------------------------------------ help


class ConfigHelpTest(unittest.TestCase):
    def test_main_help_mentions_the_config_group(self):
        code, out, err = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("config", out + err)

    def test_config_group_help_lists_every_subcommand(self):
        code, out, err = run_config(["--help"])
        self.assertEqual(code, 0, err)
        for sub in ("init", "show", "status", "doctor"):
            self.assertIn(sub, out)

    def test_status_help_documents_json_and_exit_codes(self):
        code, out, err = run_config(["status", "--help"])
        self.assertEqual(code, 0, err)
        self.assertIn("--json", out)

    def test_dispatch_keeps_the_query_form_working(self):
        with sandbox(), \
             mock.patch.object(dl, "resolve_item", return_value=(MOVIE, [MOVIE], None, None)), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "download_query") as download:
            code, out, _err = run_cli(
                ["the matrix", "--dry-run", "--json", "--audio", "castellano"]
            )
        self.assertEqual(code, 0)
        download.assert_not_called()
        self.assertEqual(json.loads(out)["query"], "the matrix")

    def test_config_dispatch_through_the_entry_point(self):
        with sandbox() as root:
            code, out, err = run_cli(["config", "status", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertEqual(json.loads(out)["path"], str(root / "config.toml"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
