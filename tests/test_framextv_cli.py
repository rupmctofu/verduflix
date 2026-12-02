#!/usr/bin/env python3
"""Contrato del CLI: `--json`, `--dry-run`, códigos de salida y raíz de biblioteca.

Todo se prueba con la red y la descarga simuladas: el CLI debe resolver el plan
y emitir un único objeto JSON sin escribir nada en disco.
"""

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import framextv_dl as dl  # noqa: E402

MOVIE = dl.Item("603", "The Matrix", "movie", "1999", sources=("pelisflix",))
SHOW = dl.Item("1396", "Breaking Bad", "tv", "2008", sources=("pelisflix",))

# El gate de idioma (S9) lee las etiquetas de la página antes de descargar: estos
# tests no tocan la red, así que se simula una ficha con castellano.
PAGE_AUDIOS = [{
    "source": "pelisflix", "audio": "castellano",
    "label": "CASTELLANO · Principal", "url": "https://nupload.my/watch/C1",
}]


def run_cli(argv):
    """Ejecuta `main()` como lo haría la shell: `(código, stdout, stderr)`."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["framextv_dl.py", *argv]), \
         contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = dl.main()
        except SystemExit as exc:  # argparse (--help, uso inválido)
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def resolves_to(item, candidates=None):
    """Parchea la resolución de títulos para no tocar la red."""
    return mock.patch.object(
        dl, "resolve_item",
        return_value=(item, [item] if candidates is None else candidates, None, None),
    )


class MediaRootTest(unittest.TestCase):
    def test_default_root_is_srv_media(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VERDUFLIX_MEDIA_ROOT", None)
            self.assertEqual(dl.media_root(), Path("/srv/media"))

    def test_env_override_wins(self):
        with mock.patch.dict(os.environ, {"VERDUFLIX_MEDIA_ROOT": "/tmp/otra"}):
            self.assertEqual(dl.media_root(), Path("/tmp/otra"))

    def test_plex_layout_under_srv_media(self):
        self.assertEqual(
            dl.movie_target(MOVIE),
            Path("/srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4"),
        )
        self.assertEqual(
            dl.episode_target(SHOW, 1, 1, "Pilot"),
            Path("/srv/media/tv/Breaking Bad (2008)/Season 01/"
                 "Breaking Bad (2008) - S01E01 - Pilot.mp4"),
        )


class DryRunJsonTest(unittest.TestCase):
    def test_emits_one_json_object_with_targets_under_srv_media(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS):
            code, out, err = run_cli(
                ["the matrix", "--dry-run", "--json", "--root", str(root),
                 "--audio", "castellano"]
            )
        payload = json.loads(out)  # falla si hay algo más que un objeto
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["query"], "the matrix")
        self.assertEqual(payload["root"], str(root))
        self.assertEqual(payload["item"]["title"], "The Matrix")
        self.assertEqual(payload["item"]["year"], "1999")
        self.assertEqual(payload["item"]["sources"], ["pelisflix"])
        self.assertEqual(
            payload["targets"][0]["path"],
            str(Path(root) / "movies" / "The Matrix (1999)" / "The Matrix (1999).mp4"),
        )
        self.assertEqual(payload["outputs"], [])

    def test_dry_run_resolves_series_targets_without_downloading(self):
        episodes = [dl.Episode(1, "Pilot"), dl.Episode(2, "Cat's in the Bag...")]
        with tempfile_root() as root, resolves_to(SHOW), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "provider_seasons", return_value=[1]) as seasons, \
             mock.patch.object(dl, "provider_episodes", return_value=episodes), \
             mock.patch.object(dl, "download_query") as download:
            code, out, _err = run_cli(
                ["breaking bad", "--dry-run", "--json", "--root", str(root),
                 "--audio", "castellano"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 0)
        download.assert_not_called()
        # `auto` se resuelve a la fuente concreta del item, como en download_item.
        self.assertEqual(seasons.call_args.args[1], "pelisflix")
        self.assertEqual(
            [Path(t["path"]).name for t in payload["targets"]],
            ["Breaking Bad (2008) - S01E01 - Pilot.mp4",
             "Breaking Bad (2008) - S01E02 - Cat's in the Bag.mp4"],
        )
        self.assertEqual([t["season"] for t in payload["targets"]], [1, 1])
        self.assertEqual([t["episode"] for t in payload["targets"]], [1, 2])

    def test_dry_run_writes_nothing_to_disk(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS):
            code, _out, _err = run_cli(
                ["the matrix", "--dry-run", "--json", "--root", str(root),
                 "--audio", "castellano"]
            )
            self.assertEqual(code, 0)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_dry_run_human_output_lists_target_and_does_not_download(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "download_query") as download:
            code, out, _err = run_cli(
                ["the matrix", "--dry-run", "--root", str(root),
                 "--audio", "castellano"]
            )
        self.assertEqual(code, 0)
        download.assert_not_called()
        self.assertIn("Nada descargado (--dry-run)", out)
        self.assertIn(str(Path(root) / "movies" / "The Matrix (1999)"), out)


class JsonErrorTest(unittest.TestCase):
    def test_not_found_is_exit_one_with_json_error(self):
        with tempfile_root() as root, \
             mock.patch.object(dl, "resolve_item",
                               side_effect=dl.NotFound("sin resultados para 'nada'")):
            code, out, err = run_cli(["nada", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertIn("sin resultados", payload["error"])
        self.assertIn("sin resultados", err)
        self.assertEqual(payload["outputs"], [])

    def test_source_error_is_exit_two_with_json_error(self):
        with tempfile_root() as root, \
             mock.patch.object(dl, "download_query",
                               side_effect=dl.FrameXError("seriesflix: el host x falló")):
            code, out, err = run_cli(["the matrix", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertIn("el host x falló", payload["error"])
        self.assertIn("el host x falló", err)

    def test_ambiguous_query_lists_candidates_as_json(self):
        candidates = [
            dl.Item("1", "Harry Potter y la piedra filosofal", "movie", "2001",
                    sources=("pelisflix",)),
            dl.Item("2", "Harry Potter: Magos Pasteleros", "tv", sources=("framextv",)),
        ]
        error = dl.AmbiguousQuery("harry potter", candidates)
        with tempfile_root() as root, resolves_to(candidates[0], candidates):
            code, out, err = run_cli(["harry potter", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertEqual([c["title"] for c in payload["candidates"]],
                         ["Harry Potter y la piedra filosofal", "Harry Potter: Magos Pasteleros"])
        self.assertEqual(payload["candidates"][0]["sources"], ["pelisflix"])
        self.assertIn("ambigua", err)


class JsonDownloadTest(unittest.TestCase):
    def test_json_mode_passes_no_progress_callback(self):
        result = dl.Result(True, "The Matrix (1999)", "película")
        with tempfile_root() as root, \
             mock.patch.object(dl, "download_query", return_value=result) as download:
            code, out, _err = run_cli(["the matrix", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertIsNone(download.call_args.kwargs["progress"])
        self.assertEqual(payload["outputs"], [])

    def test_library_chatter_never_reaches_stdout(self):
        result = dl.Result(True, "The Matrix (1999)", "película")

        def noisy(*_args, **_kwargs):
            print("[1/4] episodio   -> https://seriesflixhd.boats/episodio/x-1x1/")
            return result

        with tempfile_root() as root, mock.patch.object(dl, "download_query", side_effect=noisy):
            code, out, err = run_cli(["the matrix", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertIn("[1/4] episodio", err)

    def test_outputs_report_path_bytes_and_duration(self):
        result = dl.Result(True, "The Matrix (1999)", "película")
        with tempfile_root() as root:
            target = Path(root) / "movies" / "The Matrix (1999)" / "The Matrix (1999).mp4"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"x" * 512)
            result.outputs.append(target)
            with mock.patch.object(dl, "download_query", return_value=result), \
                 mock.patch.object(dl, "verify", return_value=(123.4, None)):
                code, out, _err = run_cli(["the matrix", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload["outputs"][0]["path"], str(target))
        self.assertEqual(payload["outputs"][0]["bytes"], 512)
        self.assertEqual(payload["outputs"][0]["duration"], 123.4)

    def test_failures_keep_exit_one_and_land_in_json(self):
        result = dl.Result(False, "The Matrix (1999)", "película",
                           failures=["The Matrix (1999).mp4: sin fuente"])
        with tempfile_root() as root, \
             mock.patch.object(dl, "download_query", return_value=result):
            code, out, err = run_cli(["the matrix", "--json", "--root", str(root)])
        payload = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["failures"], ["The Matrix (1999).mp4: sin fuente"])
        self.assertIn("sin fuente", err)

    def test_json_rejects_maintenance_flags(self):
        code, out, err = run_cli(["--historial", "--json"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("--json", err)


class HelpTest(unittest.TestCase):
    def test_help_documents_new_flags_and_exit_codes(self):
        code, out, err = run_cli(["--help"])
        text = out + err
        self.assertEqual(code, 0)
        for flag in ("--json", "--dry-run", "--root", "--fuente"):
            self.assertIn(flag, text)
        self.assertIn("/srv/media", text)
        self.assertIn("Códigos de salida", text)
        self.assertIn("0  éxito", text)
        self.assertIn("1  nada hecho", text)
        self.assertIn("2  error", text)

    def test_help_explains_that_exit_three_lists_alternatives(self):
        code, out, err = run_cli(["--help"])
        text = out + err
        self.assertEqual(code, 0)
        self.assertIn("--pick", text)
        self.assertIn("no se descargó nada", text)

    def test_parser_keeps_the_other_option_defaults(self):
        """El parser extraído conserva los defaults que ya tenían sus vecinos."""
        args = dl.build_parser().parse_args(["consulta"])
        self.assertEqual(args.query, "consulta")
        self.assertEqual(args.pick, 0)
        self.assertEqual(args.fuente, "auto")
        self.assertEqual(args.audio, "vo")
        self.assertFalse(args.json)
        self.assertFalse(args.dry_run)
        self.assertIsNone(args.limit)


class WorkerDefaultTest(unittest.TestCase):
    """`--workers` debe ser conservador por defecto (2 núcleos, 2.9 GiB de RAM)."""

    def test_default_is_two_workers(self):
        self.assertEqual(dl.build_parser().parse_args(["consulta"]).workers, 2)

    def test_explicit_value_still_wins(self):
        self.assertEqual(
            dl.build_parser().parse_args(["consulta", "--workers", "6"]).workers, 6
        )

    def test_help_states_the_default_and_why(self):
        code, out, err = run_cli(["--help"])
        text = out + err
        self.assertEqual(code, 0)
        self.assertIn("default: 2", text)
        self.assertIn("2 núcleos", text)
        self.assertIn("2.9 GiB", text)


class HumanOutputTest(unittest.TestCase):
    def test_success_prints_ok_and_exits_zero(self):
        result = dl.Result(True, "The Matrix (1999)", "película")
        with tempfile_root() as root:
            target = Path(root) / "movies" / "The Matrix (1999)" / "The Matrix (1999).mp4"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"x" * 2048)
            result.outputs.append(target)
            with mock.patch.object(dl, "download_query", return_value=result), \
                 mock.patch.object(dl, "verify", return_value=(42.0, None)):
                code, out, err = run_cli(["the matrix", "--root", str(root)])
        self.assertEqual(code, 0)
        self.assertIn(f"OK  {target}", out)
        self.assertIn("42s", out)
        self.assertEqual(err, "")


# --------------------------------------------------------------------- helpers


@contextlib.contextmanager
def tempfile_root():
    """Raíz de biblioteca en un directorio temporal fuera del árbol de trabajo."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="verduflix_cli_") as tmp:
        yield Path(tmp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
