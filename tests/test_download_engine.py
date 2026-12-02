#!/usr/bin/env python3
"""Tests del motor de descarga de tools/framextv_dl.py (sin red, sin ffmpeg).

Cubren lo que hasta ahora no tenía suite propia: bajar y concatenar segmentos,
reintentos y cancelación, el guardia de espacio en disco, el mapeo de errores de
ffmpeg (los casos que no viven en `test_framextv_dl.py`) y la bajada de una pista
de subtítulos nativa del manifiesto.
"""

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import framextv_dl as dl  # noqa: E402

# Un paquete TS mínimo: `_is_media_chunk` exige 188 B empezando por 0x47.
TS_PACKET = b"\x47" + b"\x00" * 187


def response(payload: bytes = TS_PACKET, text: str | None = None, status: int = 200):
    resp = mock.Mock(content=payload, status_code=status, ok=status == 200)
    resp.text = text if text is not None else payload.decode("latin-1")
    resp.headers = {"content-type": "video/mp2t"}
    resp.raise_for_status = lambda: None
    return resp


class DownloadSegmentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_downloads_every_segment_and_concatenates_in_order(self):
        payloads = {f"https://cdn/{i}.ts": b"\x47" + bytes([65 + i]) * 187 for i in range(3)}

        def fake_get(url, **_kwargs):
            return response(payloads[url])

        with mock.patch.object(dl, "_http_get", side_effect=fake_get):
            concat = dl.download_segments(
                [(url, 1.0) for url in payloads], self.work, workers=2
            )
        self.assertEqual(
            sorted(p.name for p in self.work.glob("*.ts") if p.name != "concat.ts"),
            ["00000.ts", "00001.ts", "00002.ts"],
        )
        self.assertEqual(
            concat.read_bytes(),
            b"".join(payloads[f"https://cdn/{i}.ts"] for i in range(3)),
        )
        # El directorio de trabajo no deja restos parciales.
        self.assertEqual(list(self.work.glob("*.part")), [])

    def test_retries_a_segment_before_giving_up(self):
        calls = {"n": 0}

        def flaky(url, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("corte transitorio")
            return response()

        with mock.patch.object(dl, "_http_get", side_effect=flaky), \
             mock.patch.object(dl.time, "sleep"):
            concat = dl.download_segments([("https://cdn/0.ts", 1.0)], self.work, workers=1)
        self.assertEqual(calls["n"], 2)
        self.assertTrue(concat.exists())

    def test_a_dead_segment_fails_loudly_and_writes_no_concat(self):
        with mock.patch.object(dl, "_http_get", side_effect=RuntimeError("muerto")), \
             mock.patch.object(dl.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.download_segments(
                    [("https://cdn/0.ts", 1.0), ("https://cdn/1.ts", 1.0)], self.work, workers=2
                )
        # Con workers=2 el índice que falla primero depende del orden de
        # finalización: se afirma que nombra un segmento, no cuál.
        message = str(ctx.exception)
        self.assertRegex(message, r"segmento [0-9]+")
        self.assertIn("intentos", message)
        self.assertFalse((self.work / "concat.ts").exists())

    def test_html_instead_of_a_segment_is_rejected(self):
        html = response(payload=b"<html>File deleted by DMCA request</html>" * 6)
        with mock.patch.object(dl, "_http_get", return_value=html), \
             mock.patch.object(dl.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.download_segments([("https://cdn/0.ts", 1.0)], self.work, workers=1)
        self.assertIn("contenido inesperado", str(ctx.exception))

    def test_cancel_before_start_downloads_nothing(self):
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(dl, "_http_get") as get:
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.download_segments([("https://cdn/0.ts", 1.0)], self.work, cancel=cancel)
        self.assertIn("cancelada", str(ctx.exception))
        get.assert_not_called()
        self.assertEqual(list(self.work.glob("*.ts")), [])


class DiskGuardTest(unittest.TestCase):
    """El guardia de espacio corta antes de bajar un solo segmento."""

    def test_refuses_when_the_estimate_exceeds_free_space(self):
        item = dl.Item("x", "Obsesión", "movie", "2016")
        source = dl.Source("https://cdn/x.m3u8", server="vo")
        free = mock.Mock(free=1024)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "movies" / "Obsesión (2016)" / "Obsesión (2016).mp4"
            with mock.patch.object(dl, "stream_with_fallback",
                                   return_value=(source, [], "seriesflix")), \
                 mock.patch.object(dl, "fetch_playlist",
                                   return_value=[("https://cdn/0.ts", 1.0)]), \
                 mock.patch.object(dl, "estimate_bytes", return_value=10 ** 12), \
                 mock.patch.object(dl.shutil, "disk_usage", return_value=free), \
                 mock.patch.object(dl, "download_segments") as download_segments:
                with self.assertRaises(dl.FrameXError) as ctx:
                    dl._download_one(item, target, None, 0, "", None, None, 2, None, None)
        self.assertIn("espacio insuficiente", str(ctx.exception))
        download_segments.assert_not_called()
        self.assertFalse(target.exists())


class NativeSubtitleTest(unittest.TestCase):
    def test_media_playlist_segments_are_joined_into_one_vtt(self):
        manifest = "#EXTM3U\n#EXTINF:1.0,\nfile000.vtt\n#EXTINF:1.0,\nfile001.vtt\n"
        blocks = {
            "https://cdn/file000.vtt": "WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000\n\n00:00:00.000 --> 00:00:01.000\nhola\n",
            "https://cdn/file001.vtt": "WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:01.000\n\n00:00:01.000 --> 00:00:02.000\nadiós\n",
        }

        def fake_get(url, **_kwargs):
            return manifest_response if url == "https://cdn/sub.m3u8" else response(text=blocks[url])

        manifest_response = response(text=manifest)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "Movie (1999).es"
            with mock.patch.object(dl, "_http_get", side_effect=fake_get):
                saved = dl.download_native_subtitle(
                    dl.SubtitleTrack("https://cdn/sub.m3u8", "es"), target
                )
            self.assertEqual(saved, Path(str(target) + ".vtt"))
            text = saved.read_text()
        self.assertEqual(text.count("WEBVTT"), 1)
        self.assertIn("hola", text)
        self.assertIn("adiós", text)
        self.assertNotIn("X-TIMESTAMP-MAP", text)

    def test_manifest_without_media_tracks_yields_nothing(self):
        resp = response(text="#EXTM3U\n#EXTINF:1.0,\nseg.ts\n")
        with mock.patch.object(dl, "_http_get", return_value=resp):
            self.assertEqual(dl.fetch_subtitle_tracks("https://cdn/x.m3u8"), [])

    def test_manifest_media_tracks_are_parsed(self):
        manifest = (
            "#EXTM3U\n"
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",LANGUAGE="es",'
            'NAME="Español",URI="subs/es.m3u8"\n'
        )
        resp = response(text=manifest)
        with mock.patch.object(dl, "_http_get", return_value=resp):
            tracks = dl.fetch_subtitle_tracks("https://cdn/x.m3u8")
        self.assertEqual([t.lang for t in tracks], ["es"])
        self.assertEqual(tracks[0].url, "https://cdn/subs/es.m3u8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
