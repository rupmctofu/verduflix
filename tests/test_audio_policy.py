#!/usr/bin/env python3
"""Política de idioma (S9/S10): VO por defecto y bloqueo explícito.

Nada de red: las etiquetas se prueban sobre el HTML real de los bloques de
seriesflix/pelisflix y la decisión sobre listas de audios construidas a mano.
"""

import base64
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import audio_policy as apol  # noqa: E402
import extract_episode as ex  # noqa: E402
import framextv_dl as dl  # noqa: E402

MOVIE = dl.Item("the-matrix", "The Matrix", "movie", "1999", sources=("pelisflix",))
ENGLISH_ONLY = dl.Item("603", "The Matrix", "movie", "1999", sources=("framextv",))

CASTELLANO_TRACK = {
    "source": "pelisflix", "audio": "castellano",
    "label": "CASTELLANO · Principal", "url": "https://nupload.my/watch/C1",
}
VOSE_TRACK = {
    "source": "pelisflix", "audio": "vose",
    "label": "SUBTITULADO · Principal", "url": "https://nupload.my/watch/V1",
}
LATINO_TRACK = {
    "source": "pelisflix", "audio": "latino",
    "label": "LATINO · Waaw", "url": "https://nupload.my/watch/L1",
}
FRAMEXTV_TRACK = {
    "source": "framextv", "audio": "vo", "label": "English (original)", "url": None,
}


def _b64(url: str) -> str:
    return base64.b64encode(url.encode()).decode()


def _block(idioma: str, opciones: list[tuple[str, str]]) -> str:
    items = "".join(
        f'<li><a data-url="{_b64(url)}">{texto}</a></li>' for url, texto in opciones
    )
    return f'<button class="bstd Button">{idioma}<ul>{items}</ul></button>'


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
    return mock.patch.object(
        dl, "resolve_item",
        return_value=(item, [item] if candidates is None else candidates, None, None),
    )


def audios_are(tracks):
    return mock.patch.object(dl, "item_audios", return_value=list(tracks))


def settled(_item, _text, _season, _episode, **kwargs):
    """`download_item` simulado: devuelve un Result con la decisión ya tomada."""
    return dl.Result(True, "simulado", "película", audio=kwargs.get("decision"))


@contextlib.contextmanager
def tempfile_root():
    import tempfile

    with tempfile.TemporaryDirectory(prefix="verduflix_audio_") as tmp:
        yield Path(tmp)


# ------------------------------------------------------- A: etiquetas reales


class LabelDiscoveryTest(unittest.TestCase):
    """Las etiquetas de la página, tal como aparecen, sin inventar idiomas."""

    def test_scan_preserves_the_real_block_and_option_labels(self):
        html = (
            _block("LATINO", [("https://nupload.my/watch/L1", "Principal")])
            + _block("CASTELLANO", [
                ("https://nupload.my/iframe/?url=x", "Waaw"),
                ("https://nupload.my/watch/C1", "Principal"),
            ])
        )
        audios = ex.scan_audios(html)
        by_url = {a["url"]: a for a in audios}
        castellano = by_url["https://nupload.my/watch/C1"]
        self.assertEqual(castellano["audio"], "castellano")
        self.assertIn("CASTELLANO", castellano["label"])
        self.assertIn("Principal", castellano["label"])
        self.assertEqual(by_url["https://nupload.my/watch/L1"]["audio"], "latino")
        # el iframe no es /watch/: no es una pista reproducible
        self.assertNotIn("https://nupload.my/iframe/?url=x", by_url)

    def test_unrecognised_block_label_is_unknown_and_keeps_its_label(self):
        html = _block("INGLÉS", [("https://nupload.my/watch/E1", "Principal")])
        audios = ex.scan_audios(html)
        self.assertEqual(audios[0]["audio"], "unknown")
        self.assertIn("INGLÉS", audios[0]["label"])

    def test_page_without_labels_is_unknown_never_castellano(self):
        html = (
            "<div>" + "x" * 2500
            + f'<a data-url="{_b64("https://nupload.my/watch/U1")}">Ver</a></div>'
        )
        audios = ex.scan_audios(html)
        self.assertEqual(audios[0]["audio"], "unknown")
        self.assertNotEqual(audios[0]["audio"], "castellano")

    def test_pick_candidates_contract_is_unchanged(self):
        html = (
            _block("LATINO", [("https://nupload.my/watch/L1", "Principal")])
            + _block("SUBTITULADO", [("https://nupload.my/watch/V1", "Principal")])
            + _block("CASTELLANO", [
                ("https://nupload.my/iframe/?url=x", "Waaw"),
                ("https://nupload.my/watch/C1", "Principal"),
            ])
        )
        self.assertEqual(
            ex.pick_nupload_urls(html),
            [
                ("https://nupload.my/watch/C1", "castellano"),
                ("https://nupload.my/watch/V1", "vose"),
                ("https://nupload.my/watch/L1", "latino"),
            ],
        )


# --------------------------------------------------------- B: la decisión pura


class DecideTest(unittest.TestCase):
    def test_default_is_vo(self):
        self.assertEqual(apol.DEFAULT_AUDIO, "vo")
        self.assertEqual(apol.AUDIO_CHOICES,
                         ("castellano", "latino", "vose", "vo", "any"))

    def test_castellano_is_chosen_and_prefers_principal(self):
        decision = apol.decide("castellano", [
            {"source": "pelisflix", "audio": "castellano", "label": "CASTELLANO · Waaw"},
            CASTELLANO_TRACK, LATINO_TRACK,
        ])
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["chosen"]["label"], "CASTELLANO · Principal")
        self.assertFalse(decision["needs_decision"])
        self.assertIsNone(decision["reason"])

    def test_without_castellano_the_decision_blocks(self):
        decision = apol.decide("castellano", [VOSE_TRACK, LATINO_TRACK],
                               sources=["pelisflix"])
        self.assertFalse(decision["ok"])
        self.assertTrue(decision["needs_decision"])
        self.assertEqual(decision["reason"], "audio_language_unavailable")
        self.assertEqual(decision["requested_audio"], "castellano")
        self.assertIsNone(decision["chosen"])
        self.assertEqual([a["audio"] for a in decision["audios"]], ["vose", "latino"])

    def test_framextv_only_has_its_own_reason(self):
        decision = apol.decide("castellano", [FRAMEXTV_TRACK], sources=["framextv"])
        self.assertFalse(decision["ok"])
        self.assertEqual(decision["reason"],
                         "english_only_source_requires_confirmation")

    def test_unknown_never_counts_as_castellano(self):
        unknown = {"source": "pelisflix", "audio": "unknown", "label": "sin etiqueta"}
        self.assertFalse(apol.decide("castellano", [unknown])["ok"])
        self.assertTrue(apol.decide("any", [unknown])["ok"])

    def test_explicit_languages_accept_only_their_track(self):
        self.assertEqual(apol.decide("latino", [LATINO_TRACK])["chosen"]["audio"], "latino")
        self.assertFalse(apol.decide("latino", [VOSE_TRACK])["ok"])
        self.assertEqual(apol.decide("vose", [VOSE_TRACK])["chosen"]["audio"], "vose")
        self.assertEqual(apol.decide("vo", [FRAMEXTV_TRACK])["chosen"]["audio"], "vo")

    def test_the_default_never_falls_back_to_a_dub(self):
        """Sin idioma pedido manda VO: ni con --fuente explícita entra un doblaje."""
        decision = apol.decide(None, [CASTELLANO_TRACK], sources=["pelisflix"],
                               explicit_fuente=True)
        self.assertFalse(decision["ok"])
        self.assertIsNone(decision["chosen"])
        self.assertIsNone(decision["consent"])
        self.assertEqual(decision["requested_audio"], "vo")
        self.assertEqual(decision["reason"], "audio_language_unavailable")

    def test_a_resolved_dub_is_rejected_when_vo_was_requested(self):
        """Segunda puerta: la pista que resuelve el extractor también se filtra.

        `extract_episode` recorre las etiquetas de la página en su propio orden
        (castellano primero), así que el stream puede acabar siendo un doblaje
        aunque la decisión previa fuera correcta. Esto se comprueba antes de
        bajar el primer segmento.
        """
        self.assertEqual(apol.resolved_reason("vo", "pelisflix", "castellano"),
                         "audio_language_unavailable")
        self.assertEqual(apol.resolved_reason("vo", "pelisflix", "latino"),
                         "audio_language_unavailable")
        self.assertIsNone(apol.resolved_reason("vo", "pelisflix", "vo"))
        self.assertIsNone(apol.resolved_reason("vo", "framextv", ""))
        self.assertIsNone(
            apol.resolved_reason("castellano", "framextv", "", consent=True)
        )
        self.assertEqual(
            apol.resolved_reason("castellano", "framextv", "", consent=False),
            "english_only_source_requires_confirmation",
        )

    def test_any_takes_whatever_exists_preferring_castellano(self):
        decision = apol.decide("any", [VOSE_TRACK, CASTELLANO_TRACK])
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["chosen"]["audio"], "castellano")
        self.assertEqual(apol.decide("any", [LATINO_TRACK])["chosen"]["audio"], "latino")

    def test_fuente_framextv_is_explicit_consent(self):
        decision = apol.decide("castellano", [FRAMEXTV_TRACK], sources=["framextv"],
                               explicit_fuente=True)
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["chosen"]["audio"], "vo")
        self.assertEqual(decision["consent"], "--fuente framextv")


# --------------------------------------------- B: bloqueo desde el CLI (S10)


class CliBlockTest(unittest.TestCase):
    """El CLI no descarga nada cuando el idioma pedido no está (S9/S10)."""

    def test_default_without_vo_exits_three_and_downloads_nothing(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             audios_are([VOSE_TRACK, LATINO_TRACK]), \
             mock.patch.object(dl, "download_item") as download:
            code, out, err = run_cli(["the matrix", "--root", str(root)])
            self.assertEqual(list(Path(root).iterdir()), [])
        self.assertEqual(code, dl.EXIT_AUDIO)
        download.assert_not_called()
        # idioma pedido, audios reales y el flag que autoriza
        self.assertIn("AUDIO: pediste vo", out)
        self.assertIn("SUBTITULADO · Principal", out)
        self.assertIn("LATINO · Waaw", out)
        self.assertIn("--audio latino", out)
        self.assertIn("--audio any", out)
        self.assertIn("Nada se descargó", out)

    def test_block_payload_is_one_json_object(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             audios_are([VOSE_TRACK, LATINO_TRACK]), \
             mock.patch.object(dl, "download_item") as download:
            code, out, err = run_cli(["the matrix", "--root", str(root), "--json"])
            self.assertEqual(list(Path(root).iterdir()), [])
        payload = json.loads(out)  # falla si hay algo más que un objeto
        self.assertEqual(code, 3)
        download.assert_not_called()
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["needs_decision"])
        self.assertEqual(payload["reason"], "audio_language_unavailable")
        self.assertEqual(payload["requested_audio"], "vo")
        self.assertEqual([a["label"] for a in payload["audios"]],
                         ["SUBTITULADO · Principal", "LATINO · Waaw"])
        self.assertEqual([a["source"] for a in payload["audios"]],
                         ["pelisflix", "pelisflix"])
        self.assertEqual([c["title"] for c in payload["candidates"]], ["The Matrix"])
        self.assertIsNotNone(payload["error"])
        self.assertIn("AUDIO: pediste vo", err)

    def test_framextv_only_under_auto_requires_confirmation_for_an_explicit_dub(self):
        with tempfile_root() as root, resolves_to(ENGLISH_ONLY), \
             audios_are([FRAMEXTV_TRACK]), \
             mock.patch.object(dl, "download_item") as download:
            code, out, err = run_cli(
                ["the matrix", "--root", str(root), "--audio", "castellano", "--json"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 3)
        download.assert_not_called()
        self.assertEqual(payload["reason"],
                         "english_only_source_requires_confirmation")
        self.assertEqual(payload["audios"][0]["audio"], "vo")
        self.assertIn("framextv", err)

    def test_framextv_only_downloads_under_the_default_vo(self):
        """framextv es el original: con VO por defecto no hay nada que confirmar."""
        with tempfile_root() as root, resolves_to(ENGLISH_ONLY), \
             audios_are([FRAMEXTV_TRACK]), \
             mock.patch.object(dl, "download_item", side_effect=settled) as download:
            code, _out, _err = run_cli(["the matrix", "--root", str(root)])
        self.assertEqual(code, 0)
        decision = download.call_args.kwargs["decision"]
        self.assertEqual(decision["requested_audio"], "vo")
        self.assertEqual(decision["chosen"]["audio"], "vo")
        self.assertIsNone(decision["consent"])

    def test_fuente_framextv_is_consent_and_reports_the_track(self):
        with tempfile_root() as root, resolves_to(ENGLISH_ONLY), \
             audios_are([FRAMEXTV_TRACK]), \
             mock.patch.object(dl, "download_item", side_effect=settled) as download:
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--fuente", "framextv",
                 "--audio", "castellano"]
            )
        self.assertEqual(code, 0)
        decision = download.call_args.kwargs["decision"]
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["consent"], "--fuente framextv")
        self.assertEqual(decision["chosen"]["audio"], "vo")
        self.assertIn("audio: castellano: English (original) (framextv)", out)
        self.assertIn("autorizado por --fuente framextv", out)

    def test_audio_any_proceeds_and_reports_the_chosen_track(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             audios_are([VOSE_TRACK]), \
             mock.patch.object(dl, "download_item", side_effect=settled) as download:
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--audio", "any", "--json"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(download.call_args.kwargs["decision"]["requested_audio"], "any")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["chosen_audio"]["audio"], "vose")
        self.assertIsNone(payload["reason"])

    def test_dry_run_reports_the_selected_audio_without_downloading(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             audios_are([CASTELLANO_TRACK, VOSE_TRACK]), \
             mock.patch.object(dl, "download_item") as download:
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--dry-run", "--audio", "castellano"]
            )
            self.assertEqual(list(Path(root).iterdir()), [])
        self.assertEqual(code, 0)
        download.assert_not_called()
        self.assertIn("audio: castellano: CASTELLANO · Principal (pelisflix)", out)
        self.assertIn("Nada descargado (--dry-run)", out)

    def test_dry_run_blocks_when_the_language_is_missing(self):
        with tempfile_root() as root, resolves_to(MOVIE), audios_are([LATINO_TRACK]):
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--dry-run", "--json"]
            )
            self.assertEqual(list(Path(root).iterdir()), [])
        payload = json.loads(out)
        self.assertEqual(code, 3)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["reason"], "audio_language_unavailable")

    def test_explicit_request_for_missing_language_also_blocks(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             audios_are([VOSE_TRACK]), \
             mock.patch.object(dl, "download_item") as download:
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--audio", "latino", "--json"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 3)
        download.assert_not_called()
        self.assertEqual(payload["requested_audio"], "latino")
        self.assertEqual(payload["reason"], "audio_language_unavailable")

    def test_invalid_audio_value_is_a_usage_error(self):
        code, out, err = run_cli(["the matrix", "--audio", "klingon"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("--audio", err)


class CliAlternativesTest(unittest.TestCase):
    """B (S10): al bloquear por idioma se ofrecen los candidatos que sí lo tienen.

    El aviso no puede decir que framextv es la única vía cuando un candidato de
    rango inferior de la misma búsqueda sí trae castellano: debe listar el
    `--pick` concreto y no elegirlo por su cuenta.
    """

    BLOCKED = dl.Item("603", "Obsesión", "movie", "2004", sources=("framextv",))
    ALTERNATIVE = dl.Item(
        "77", "Obsesión", "movie", "2016", sources=("pelisflix", "framextv")
    )

    def _audios_by_title(self, mapping):
        """`item_audios` simulado: cada `(título, año)` tiene sus pistas."""

        def fake(item, _season=None, _episode=None, _provider="auto"):
            return [dict(t) for t in mapping.get((item.title, item.year), [])]

        return mock.patch.object(dl, "item_audios", side_effect=fake)

    def _tracks(self):
        return {
            (self.BLOCKED.title, self.BLOCKED.year): [FRAMEXTV_TRACK],
            (self.ALTERNATIVE.title, self.ALTERNATIVE.year): [
                FRAMEXTV_TRACK, CASTELLANO_TRACK,
            ],
        }

    def test_json_reports_the_alternative_with_its_pick(self):
        candidates = [self.BLOCKED, self.ALTERNATIVE]
        with tempfile_root() as root, \
             resolves_to(self.BLOCKED, candidates), \
             self._audios_by_title(self._tracks()), \
             mock.patch.object(dl, "download_item") as download:
            code, out, _err = run_cli(
                ["obsesion", "--root", str(root), "--json", "--audio", "castellano"]
            )
        payload = json.loads(out)  # stdout sigue siendo un único objeto JSON
        self.assertEqual(code, 3)
        self.assertFalse(payload["ok"])
        download.assert_not_called()
        self.assertEqual(payload["reason"],
                         "english_only_source_requires_confirmation")
        self.assertIsNone(payload["chosen_audio"])  # no se elige por su cuenta
        self.assertEqual(payload["alternatives"], [{
            "pick": 2,
            "title": "Obsesión",
            "year": "2016",
            "audio": "castellano",
            "source": "pelisflix",
        }])

    def test_human_message_lists_number_title_year_source_and_pick(self):
        candidates = [self.BLOCKED, self.ALTERNATIVE]
        with tempfile_root() as root, \
             resolves_to(self.BLOCKED, candidates), \
             self._audios_by_title(self._tracks()), \
             mock.patch.object(dl, "download_item") as download:
            code, out, _err = run_cli(
                ["obsesion", "--root", str(root), "--audio", "castellano"]
            )
        self.assertEqual(code, 3)
        download.assert_not_called()
        self.assertIn("2. Obsesión (2016)", out)
        self.assertIn("pelisflix", out)
        self.assertIn("--pick 2", out)

    def test_without_alternatives_the_message_is_the_current_one(self):
        with tempfile_root() as root, resolves_to(ENGLISH_ONLY), \
             audios_are([FRAMEXTV_TRACK]), \
             mock.patch.object(dl, "download_item") as download:
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--audio", "castellano"]
            )
        self.assertEqual(code, 3)
        download.assert_not_called()
        self.assertIn(
            "La única fuente que resuelve este título es framextv", out
        )
        self.assertNotIn("--pick", out)

    def test_json_without_alternatives_has_an_empty_list(self):
        with tempfile_root() as root, resolves_to(ENGLISH_ONLY), \
             audios_are([FRAMEXTV_TRACK]), \
             mock.patch.object(dl, "download_item"):
            code, out, _err = run_cli(
                ["the matrix", "--root", str(root), "--json", "--audio", "castellano"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 3)
        self.assertEqual(payload["alternatives"], [])

    def test_probe_is_bounded_and_fails_soft(self):
        candidates = [self.BLOCKED] + [
            dl.Item(str(n), f"Relleno {n}", "movie", "2020", sources=("pelisflix",))
            for n in range(1, 20)
        ]
        probed = []

        def fake(item, _season=None, _episode=None, _provider="auto"):
            probed.append(item.title)
            if item.title == "Relleno 1":
                raise dl.FrameXError("página caída")
            return [dict(FRAMEXTV_TRACK)]

        with tempfile_root() as root, \
             resolves_to(self.BLOCKED, candidates), \
             mock.patch.object(dl, "item_audios", side_effect=fake), \
             mock.patch.object(dl, "download_item"):
            code, out, _err = run_cli(
                ["obsesion", "--root", str(root), "--json", "--audio", "castellano"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 3)  # una fuente caída no cambia el bloqueo
        self.assertEqual(payload["alternatives"], [])
        self.assertLessEqual(len(probed), dl.MAX_AUDIO_ALTERNATIVES)


class PreserveExistingContractTest(unittest.TestCase):
    """PRESERVE: lo que ya había sigue igual (S9 solo añade, no reemplaza)."""

    def test_legacy_json_keys_are_still_there(self):
        with tempfile_root() as root, resolves_to(MOVIE), \
             audios_are([CASTELLANO_TRACK]):
            code, out, _err = run_cli(
                ["the matrix", "--dry-run", "--json",
                 "--root", str(root), "--audio", "castellano"]
            )
        payload = json.loads(out)
        self.assertEqual(code, 0)
        for key in ("ok", "query", "root", "dry_run", "item", "candidates",
                    "targets", "outputs", "skipped", "failures", "error"):
            self.assertIn(key, payload)
        self.assertEqual(payload["candidates"][0]["sources"], ["pelisflix"])
        self.assertTrue(payload["targets"])

    def test_fuente_still_reaches_the_download_with_that_provider(self):
        with tempfile_root() as root, resolves_to(MOVIE, candidates=[MOVIE]), \
             audios_are([CASTELLANO_TRACK]), \
             mock.patch.object(dl, "download_item", side_effect=settled) as download:
            code, _out, _err = run_cli(
                ["the matrix", "--root", str(root), "--fuente", "pelisflix",
                 "--audio", "castellano"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(download.call_args.kwargs["provider"], "pelisflix")
        self.assertTrue(download.call_args.kwargs["decision"]["ok"])

    def test_download_without_a_decision_is_unchanged(self):
        # Quien llama a `download_item` directamente (sin decisión) no se ve
        # afectado: `Result.audio` queda vacío y no hay gate de idioma.
        item = dl.Item("x", "X", "movie")
        with mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")), \
             mock.patch.object(dl, "provider_seasons", return_value=[1]), \
             mock.patch.object(dl, "provider_episodes", return_value=[]), \
             mock.patch.object(dl, "plan_item", return_value=("película", "X", [])), \
             mock.patch.object(dl, "reg"):
            result = dl.download_item(item, "x", None, None, track=False)
        self.assertIsNone(result.audio)


class HelpAudioTest(unittest.TestCase):
    def test_help_documents_the_flag_the_policy_and_exit_three(self):
        code, out, err = run_cli(["--help"])
        text = out + err
        self.assertEqual(code, 0)
        self.assertIn("--audio", text)
        self.assertIn("castellano", text)
        self.assertIn("3  ", text)
        self.assertIn("idioma", text.lower())


# ------------------------------- B: la pista resuelta no puede cambiar de idioma


class ResolvedTrackGuardTest(unittest.TestCase):
    def test_downloading_a_non_castellano_track_is_blocked_before_segments(self):
        item = dl.Item("the-matrix", "The Matrix", "movie", "1999")
        source = dl.Source("https://cdn/x.m3u8", server="vose")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(dl, "provider_stream", return_value=(source, [])), \
             mock.patch.object(dl, "fetch_playlist") as playlist:
            with self.assertRaises(dl.AudioDecisionRequired) as ctx:
                dl._download_one(
                    item, Path(tmp) / "x.mp4", None, 0, "", None, None, 1, None, None,
                    root=Path(tmp), provider="pelisflix", audio="castellano",
                )
        playlist.assert_not_called()
        self.assertEqual(ctx.exception.decision["reason"], "audio_language_unavailable")

    def test_framextv_fallback_without_consent_is_blocked(self):
        item = dl.Item("the-matrix", "The Matrix", "movie", "1999")
        source = dl.Source("https://cdn/x.m3u8", server="nupload")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(dl, "provider_stream", return_value=(source, [])), \
             mock.patch.object(dl, "fetch_playlist") as playlist:
            with self.assertRaises(dl.AudioDecisionRequired) as ctx:
                dl._download_one(
                    item, Path(tmp) / "x.mp4", None, 0, "", None, None, 1, None, None,
                    root=Path(tmp), provider="framextv", audio="castellano",
                )
        playlist.assert_not_called()
        self.assertEqual(ctx.exception.decision["reason"],
                         "english_only_source_requires_confirmation")

    def test_a_blocked_track_aborts_the_whole_season(self):
        show = dl.Item("the-last-of-us", "The Last of Us", "tv", "2023")
        source = dl.Source("https://cdn/x.m3u8", server="vose")
        decision = apol.decide("castellano", [CASTELLANO_TRACK])
        calls = []

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            calls.append(episode)
            return source, []

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(dl, "provider_seasons", return_value=[1]), \
             mock.patch.object(dl, "provider_episodes",
                               return_value=[dl.Episode(1, "Uno"), dl.Episode(2, "Dos")]), \
             mock.patch.object(dl, "provider_stream", side_effect=fake_stream), \
             mock.patch.object(dl, "fetch_playlist") as playlist:
            with self.assertRaises(dl.AudioDecisionRequired):
                dl.download_item(
                    show, "the last of us s1", 1, None, root=Path(tmp), track=False,
                    provider="seriesflix", decision=decision,
                )
        playlist.assert_not_called()
        self.assertEqual(calls, [1])  # aborta, no sigue con el episodio 2
        self.assertEqual(list(Path(tmp).rglob("*.mp4")), [])

    def test_the_chosen_track_is_announced_before_any_download(self):
        events = []
        item = dl.Item("x", "X", "movie")
        decision = apol.decide("castellano", [CASTELLANO_TRACK])
        with mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            dl.download_item(item, "x", None, None, progress=events.append, track=False,
                             decision=decision)
        self.assertEqual([e["phase"] for e in events][:2], ["audio", "item"])
        self.assertEqual(events[0]["audio"]["chosen"]["audio"], "castellano")

    def test_download_item_refuses_a_blocked_decision(self):
        item = dl.Item("x", "X", "movie")
        blocked = apol.decide("castellano", [VOSE_TRACK])
        with mock.patch.object(dl, "_download_one") as download:
            with self.assertRaises(dl.AudioDecisionRequired):
                dl.download_item(item, "x", None, None, track=False, decision=blocked)
        download.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
