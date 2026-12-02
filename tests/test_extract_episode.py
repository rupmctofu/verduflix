#!/usr/bin/env python3
"""Tests del fallback VOE de extract_episode (sin red ni navegador)."""

import base64
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import extract_episode as ex  # noqa: E402


def _b64(url: str) -> str:
    return base64.b64encode(url.encode()).decode()


def _block(idioma: str, opciones: list[tuple[str, str]]) -> str:
    items = "".join(
        f'<li><a data-url="{_b64(url)}">{texto}</a></li>' for url, texto in opciones
    )
    return f'<button class="bstd Button">{idioma}<ul>{items}</ul></button>'


class PickCandidatesTest(unittest.TestCase):
    def test_orders_by_language_and_prefers_principal(self):
        html = (
            _block("LATINO", [("https://nupload.my/watch/L1", "Principal")])
            + _block("SUBTITULADO", [("https://nupload.my/watch/V1", "Principal")])
            + _block("CASTELLANO", [
                ("https://nupload.my/iframe/?url=x", "Waaw"),
                ("https://nupload.my/watch/C1", "Principal"),
            ])
        )
        candidates = ex.pick_nupload_urls(html)
        self.assertEqual(candidates[0], ("https://nupload.my/watch/C1", "castellano"))
        self.assertEqual(candidates[1], ("https://nupload.my/watch/V1", "vose"))
        self.assertEqual(candidates[2], ("https://nupload.my/watch/L1", "latino"))
        # el iframe no es /watch/ y se descarta
        self.assertNotIn("https://nupload.my/iframe/?url=x", [u for u, _ in candidates])

    def test_empty_without_data_url(self):
        self.assertEqual(ex.pick_nupload_urls("<html>nada</html>"), [])


class ExtractFallbackTest(unittest.TestCase):
    def test_tries_next_source_when_one_source_is_dead(self):
        html = "<html>" + "x" * 3000 + '<a data-url="x">'
        resp = mock.Mock(text=html, status_code=200)
        calls = []

        def fake_source(url, audio, on_step=None, deadline=None):
            calls.append(audio)
            if audio == "castellano":
                raise RuntimeError("VOE 404")
            return "https://cdn/x/master.m3u8", 10, audio

        with mock.patch.object(ex.requests, "get", return_value=resp), \
             mock.patch.object(ex, "pick_nupload_urls", return_value=[
                 ("https://nupload.my/watch/C1", "castellano"),
                 ("https://nupload.my/watch/V1", "vose"),
             ]), \
             mock.patch.object(ex, "extract_source", side_effect=fake_source):
            loc, nseg, audio = ex.extract("https://seriesflixhd.pw/episodio/x-1x2/")

        self.assertEqual(audio, "vose")
        self.assertEqual(calls, ["castellano", "vose"])
        self.assertEqual(loc, "https://cdn/x/master.m3u8")

    def test_all_sources_failing_raises(self):
        html = "<html>" + "x" * 3000 + '<a data-url="x">'
        resp = mock.Mock(text=html, status_code=200)
        with mock.patch.object(ex.requests, "get", return_value=resp), \
             mock.patch.object(ex, "pick_nupload_urls", return_value=[
                 ("https://nupload.my/watch/C1", "castellano"),
             ]), \
             mock.patch.object(ex, "extract_source", side_effect=RuntimeError("404")):
            with self.assertRaises(RuntimeError) as ctx:
                ex.extract("https://seriesflixhd.pw/episodio/x-1x2/")
        self.assertIn("ninguna fuente", str(ctx.exception))


class StepEventsTest(unittest.TestCase):
    def test_extract_emits_steps_including_source_failure(self):
        html = "<html>" + "x" * 3000 + '<a data-url="x">'
        resp = mock.Mock(text=html, status_code=200)
        events = []

        def fake_source(url, audio, on_step=None, deadline=None):
            if audio == "castellano":
                raise RuntimeError("VOE 404")
            return "https://cdn/x/master.m3u8", 10, audio

        with mock.patch.object(ex.requests, "get", return_value=resp), \
             mock.patch.object(ex, "pick_nupload_urls", return_value=[
                 ("https://nupload.my/watch/C1", "castellano"),
                 ("https://nupload.my/watch/V1", "vose"),
             ]), \
             mock.patch.object(ex, "extract_source", side_effect=fake_source):
            ex.extract("https://seriesflixhd.pw/episodio/x-1x2/", on_step=events.append)

        steps = [e["step"] for e in events]
        self.assertEqual(steps[0], "episode")
        self.assertIn("trying", steps)
        self.assertIn("source_failed", steps)
        self.assertEqual(steps[-1], "done")
        fallo = next(e for e in events if e["step"] == "source_failed")
        self.assertEqual(fallo["audio"], "castellano")
        self.assertIn("404", fallo["error"])

    def test_on_step_errors_do_not_break_extraction(self):
        html = "<html>" + "x" * 3000 + '<a data-url="x">'
        resp = mock.Mock(text=html, status_code=200)

        def boom(_evt):
            raise ValueError("el listener explotó")

        with mock.patch.object(ex.requests, "get", return_value=resp), \
             mock.patch.object(ex, "pick_nupload_urls", return_value=[
                 ("https://nupload.my/watch/V1", "vose"),
             ]), \
             mock.patch.object(ex, "extract_source", return_value=("https://cdn/x.m3u8", 10, "vose")):
            loc, nseg, audio = ex.extract("https://seriesflixhd.pw/episodio/x-1x2/", on_step=boom)
        self.assertEqual(loc, "https://cdn/x.m3u8")


class VoeFallbackRetiredTest(unittest.TestCase):
    """El fallback VOE (login + Chromium headless) ya no existe en la cadena."""

    def test_voe_machinery_is_gone(self):
        for name in ("VOE_RESOLVER", "_VOE_RE", "find_voe_url", "node_bin", "resolve_voe"):
            self.assertFalse(hasattr(ex, name), name)

    def test_nupload_without_sesz_fails_with_retirement_reason(self):
        resp = mock.Mock(text="<html>" + "x" * 500 + "</html>", status_code=200)
        with mock.patch.object(ex.requests, "get", return_value=resp):
            with self.assertRaises(RuntimeError) as ctx:
                ex.extract_source("https://nupload.my/watch/V1", "vose")
        message = str(ctx.exception)
        self.assertIn("sesz", message)
        self.assertIn("VOE", message)
        self.assertIn("Chromium", message)
        self.assertIn("retir", message)

    def test_nupload_without_sesz_emits_source_failed_step(self):
        resp = mock.Mock(text="<html>" + "x" * 500 + "</html>", status_code=200)
        events = []
        with mock.patch.object(ex.requests, "get", return_value=resp):
            with self.assertRaises(RuntimeError):
                ex.extract_source("https://nupload.my/watch/V1", "vose", on_step=events.append)
        self.assertEqual(events[-1]["step"], "source_failed")
        self.assertEqual(events[-1]["audio"], "vose")


class SeszPathTest(unittest.TestCase):
    """El camino `sesz` sigue intacto tras retirar VOE (PRESERVE)."""

    def test_sesz_redirect_is_followed_and_verified(self):
        resp = mock.Mock(text='<script>var sesz = "tok";</script>', status_code=200)
        redirect = mock.Mock(status_code=301, headers={"Location": "https://cdn/x/master.m3u8"})
        with mock.patch.object(ex.requests, "get", return_value=resp), \
             mock.patch.object(ex, "decode_cdn_root",
                               return_value=("https://sv1.ibra.lat", "tok")) as decode, \
             mock.patch.object(ex, "http", return_value=redirect) as http, \
             mock.patch.object(ex, "verify_playlist", return_value=7) as verify:
            loc, nseg, audio = ex.extract_source("https://nupload.my/watch/C1", "castellano")
        self.assertEqual((loc, nseg, audio),
                         ("https://cdn/x/master.m3u8", 7, "castellano"))
        decode.assert_called_once()
        http.assert_called_once()
        verify.assert_called_once_with("https://cdn/x/master.m3u8", deadline=None)

    def test_sesz_without_redirect_fails_loudly(self):
        resp = mock.Mock(text='<script>var sesz = "tok";</script>', status_code=200)
        redirect = mock.Mock(status_code=200, headers={})
        with mock.patch.object(ex.requests, "get", return_value=resp), \
             mock.patch.object(ex, "decode_cdn_root",
                               return_value=("https://sv1.ibra.lat", "tok")), \
             mock.patch.object(ex, "http", return_value=redirect):
            with self.assertRaises(RuntimeError) as ctx:
                ex.extract_source("https://nupload.my/watch/C1", "castellano")
        self.assertIn("301", str(ctx.exception))

    def test_dead_page_reports_the_status_not_a_missing_token(self):
        """Un 404 de nupload se reporta como tal, no como un token ausente."""
        dead = mock.Mock(text="<html>not found</html>", status_code=404)
        with mock.patch.object(ex.requests, "get", return_value=dead):
            with self.assertRaises(RuntimeError) as ctx:
                ex.extract_source("https://nupload.my/watch/C1", "castellano")
        message = str(ctx.exception)
        self.assertIn("404", message)
        self.assertNotIn("sesz", message)





class ResolveBudgetTest(unittest.TestCase):
    """Un solo presupuesto de tiempo para toda la resolución, no 3 x 6 intentos."""

    def test_http_does_not_start_a_request_past_the_deadline(self):
        expired = time.monotonic() - 1
        with mock.patch.object(ex.requests, "get") as get, \
             mock.patch.object(ex.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError) as ctx:
                ex.http("https://cdn/x", deadline=expired)
        self.assertIn("presupuesto", str(ctx.exception))
        get.assert_not_called()
        sleep.assert_not_called()

    def test_extract_does_not_touch_the_network_with_an_expired_budget(self):
        html = "<html>" + "x" * 3000 + '<a data-url="x">'
        resp = mock.Mock(text=html, status_code=200)
        expired = time.monotonic() - 1
        with mock.patch.object(ex.requests, "get", return_value=resp) as get, \
             mock.patch.object(ex, "pick_nupload_urls", return_value=[
                 ("https://nupload.my/watch/C1", "castellano"),
                 ("https://nupload.my/watch/V1", "vose"),
             ]), \
             mock.patch.object(ex, "extract_source", side_effect=RuntimeError("404")) as source:
            with self.assertRaises(RuntimeError) as ctx:
                ex.extract("https://seriesflixhd.boats/episodio/x-1x2/", deadline=expired)
        self.assertIn("presupuesto", str(ctx.exception))
        # Ni la primera fuente: el presupuesto ya estaba gastado al entrar.
        self.assertEqual(source.call_count, 0)

    def test_an_expired_budget_does_not_start_any_attempt(self):
        import framextv_dl as dl
        import scrape_common as sc

        site = sc.Site(name="demo", env_var="DEMO_BASE",
                       default_base="https://demo.tld", card_types=())
        expired = time.monotonic() - 1
        with mock.patch.object(sc, "extract",
                               side_effect=RuntimeError("sin data-url")) as extract, \
             mock.patch.object(sc.time, "sleep") as sleep:
            with self.assertRaises(dl.FrameXError) as ctx:
                sc.resolve_stream(site, "https://demo.tld/episodio/x-1x1/", deadline=expired)
        message = str(ctx.exception)
        self.assertIn("presupuesto", message)
        self.assertIn("antes de intentar", message)  # sin "0 intento(s): None"
        self.assertEqual(extract.call_count, 0)
        sleep.assert_not_called()

    def test_a_normal_source_failure_keeps_the_source_message(self):
        """Sin agotar el presupuesto, el error dice 'sin fuente', no 'presupuesto'."""
        import framextv_dl as dl
        import scrape_common as sc

        site = sc.Site(name="demo", env_var="DEMO_BASE",
                       default_base="https://demo.tld", card_types=())
        with mock.patch.object(sc, "extract",
                               side_effect=RuntimeError("404 permanente")), \
             mock.patch.object(sc.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                sc.resolve_stream(site, "https://demo.tld/episodio/x-1x1/")
        message = str(ctx.exception)
        self.assertIn("sin fuente", message)
        self.assertIn("404 permanente", message)
        self.assertNotIn("presupuesto", message)

    def test_no_attempt_starts_after_the_deadline(self):
        """Dormir hasta el límite no autoriza una llamada más al extractor."""
        import framextv_dl as dl
        import scrape_common as sc

        site = sc.Site(name="demo", env_var="DEMO_BASE",
                       default_base="https://demo.tld", card_types=())
        clock = iter([100.0, 100.0, 220.0, 220.0, 220.0, 220.0])
        with mock.patch.object(sc, "extract", side_effect=RuntimeError("boom")) as extract, \
             mock.patch.object(sc.time, "monotonic", side_effect=lambda: next(clock)), \
             mock.patch.object(sc.time, "sleep"):
            with self.assertRaises(dl.FrameXError):
                sc.resolve_stream(site, "https://demo.tld/episodio/x-1x1/", deadline=220.0)
        self.assertEqual(extract.call_count, 1)

    def test_a_request_near_the_deadline_shrinks_its_timeout(self):
        """Con poco presupuesto, el timeout sigue al tiempo que queda."""
        resp = mock.Mock(status_code=200, content=b"x" * 2048)
        with mock.patch.object(ex.requests, "get", return_value=resp) as get, \
             mock.patch.object(ex.time, "monotonic", return_value=100.0):
            ex.http("https://cdn/x", timeout=30, deadline=101.9)
        self.assertAlmostEqual(get.call_args.kwargs["timeout"], 1.9, places=3)

    def test_an_expired_budget_does_not_hide_a_working_source(self):
        """El presupuesto no rompe la resolución normal: sin deadline, resuelve."""
        import scrape_common as sc

        site = sc.Site(name="demo", env_var="DEMO_BASE",
                       default_base="https://demo.tld", card_types=())
        with mock.patch.object(sc, "extract",
                               return_value=("https://cdn/x.m3u8", 10, "vo")):
            source, subs = sc.resolve_stream(site, "https://demo.tld/episodio/x-1x1/")
        self.assertEqual(source.url, "https://cdn/x.m3u8")
        self.assertEqual(subs, [])


if __name__ == "__main__":


    unittest.main(verbosity=2)
