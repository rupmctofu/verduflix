#!/usr/bin/env python3
"""Tests de las funciones puras de tools/framextv_dl.py (sin red)."""

import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import requests
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import framextv_dl as dl  # noqa: E402
import framextv_registry as reg  # noqa: E402


class ParseQueryTest(unittest.TestCase):
    def test_plain_title_untouched(self):
        self.assertEqual(dl.parse_query("the matrix"), ("the matrix", None, None))

    def test_series_default_season_absent(self):
        self.assertEqual(dl.parse_query("breaking bad"), ("breaking bad", None, None))

    def test_season_suffix(self):
        self.assertEqual(dl.parse_query("breaking bad s3"), ("breaking bad", 3, None))

    def test_season_word(self):
        self.assertEqual(dl.parse_query("breaking bad temporada 2"), ("breaking bad", 2, None))
        self.assertEqual(dl.parse_query("breaking bad season 4"), ("breaking bad", 4, None))

    def test_episode_sxe(self):
        self.assertEqual(dl.parse_query("breaking bad s2e5"), ("breaking bad", 2, 5))

    def test_episode_nxm(self):
        self.assertEqual(dl.parse_query("breaking bad 2x5"), ("breaking bad", 2, 5))

    def test_title_with_digit_not_confused(self):
        self.assertEqual(dl.parse_query("se7en"), ("se7en", None, None))
        self.assertEqual(dl.parse_query("s3cret"), ("s3cret", None, None))

    def test_whitespace_collapsed(self):
        self.assertEqual(dl.parse_query("  the   matrix  "), ("the matrix", None, None))


class SanitizeTest(unittest.TestCase):
    def test_invalid_path_chars(self):
        self.assertEqual(dl.sanitize('A/B:C*D?"E"'), "A B C D E")

    def test_collapses_and_trims(self):
        self.assertEqual(dl.sanitize("  Foo    Bar  "), "Foo Bar")

    def test_empty_fallback(self):
        self.assertEqual(dl.sanitize(""), "sin-titulo")

    def test_unicode_preserved(self):
        self.assertEqual(dl.sanitize("Amélie"), "Amélie")


class TargetsTest(unittest.TestCase):
    def test_movie_target(self):
        item = dl.Item(id="603", title="The Matrix", type="movie", year="1999")
        root = Path("/srv/media")
        self.assertEqual(
            dl.movie_target(item, root),
            Path("/srv/media/movies/The Matrix (1999)/The Matrix (1999).mp4"),
        )

    def test_movie_without_year(self):
        item = dl.Item(id="1", title="Untitled", type="movie", year=None)
        self.assertEqual(dl.movie_target(item, Path("/m")), Path("/m/movies/Untitled/Untitled.mp4"))

    def test_episode_target(self):
        show = dl.Item(id="1396", title="Breaking Bad", type="tv", year="2008")
        self.assertEqual(
            dl.episode_target(show, 1, 3, "…And the Bag's in the River", Path("/srv/media")),
            Path("/srv/media/tv/Breaking Bad (2008)/Season 01/"
                 "Breaking Bad (2008) - S01E03 - …And the Bag's in the River.mp4"),
        )

    def test_episode_without_name(self):
        show = dl.Item(id="1", title="Show", type="tv")
        self.assertEqual(
            dl.episode_target(show, 2, 10, "", Path("/m")),
            Path("/m/tv/Show/Season 02/Show - S02E10 - Episode 10.mp4"),
        )

    def test_pilot_episode_layout_matches_plex(self):
        show = dl.Item(id="1396", title="Breaking Bad", type="tv", year="2008")
        self.assertEqual(
            dl.episode_target(show, 1, 1, "Pilot"),
            Path("/srv/media/tv/Breaking Bad (2008)/Season 01/"
                 "Breaking Bad (2008) - S01E01 - Pilot.mp4"),
        )


class ChooseItemTest(unittest.TestCase):
    def setUp(self):
        self.items = [
            dl.Item("1", "The Matrix Reloaded", "movie", "2003"),
            dl.Item("2", "The Matrix", "movie", "1999"),
        ]

    def test_exact_match_wins_over_first(self):
        self.assertEqual(dl.choose_item(self.items, "The Matrix").id, "2")

    def test_first_when_no_exact_match(self):
        self.assertEqual(dl.choose_item(self.items, "matrix").id, "1")

    def test_pick_one_based(self):
        self.assertEqual(dl.choose_item(self.items, "matrix", pick=2).id, "2")

    def test_pick_out_of_range(self):
        with self.assertRaises(dl.FrameXError):
            dl.choose_item(self.items, "matrix", pick=5)

    def test_empty_results(self):
        with self.assertRaises(dl.FrameXError):
            dl.choose_item([], "nothing")


class MediaChunkTest(unittest.TestCase):
    def test_accepts_mpeg_ts(self):
        self.assertTrue(dl._is_media_chunk(b"\x47" + b"\x00" * 2000))

    def test_accepts_mp4(self):
        self.assertTrue(dl._is_media_chunk(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 2000))

    def test_accepts_webm(self):
        self.assertTrue(dl._is_media_chunk(b"\x1a\x45\xdf\xa3" + b"\x00" * 2000))

    def test_rejects_playlist(self):
        self.assertFalse(dl._is_media_chunk(b"#EXTM3U\n#EXTINF:10,\nseg.ts\n" * 100))

    def test_rejects_html(self):
        self.assertFalse(dl._is_media_chunk(b"<!DOCTYPE html><html>error</html>" * 100))

    def test_accepts_small_trailing_ts_segment(self):
        # último segmento real: 2 paquetes TS (376 B)
        self.assertTrue(dl._is_media_chunk(b"\x47" + b"\x00" * 375))

    def test_rejects_tiny_payload(self):
        self.assertFalse(dl._is_media_chunk(b"\x47" * 100))


class SubtitleTest(unittest.TestCase):
    def test_download_subtitle_keeps_language_suffix(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "Movie (1999).es"
            srt = "1\n00:00:01,000 --> 00:00:02,000\nhola\n"
            resp = mock.Mock(text=srt, status_code=200)
            resp.raise_for_status = lambda: None
            with mock.patch.object(dl, "_http_get", return_value=resp):
                out = dl.download_subtitle("http://x/sub", target)
            self.assertEqual(out.name, "Movie (1999).es.srt")
            self.assertEqual(out.read_text(encoding="utf-8").strip().splitlines()[0], "1")

    def test_parse_native_subtitle_tracks(self):
        master = (
            '#EXTM3U\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Spanish",LANGUAGE="es",URI="subs/es.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="subs/en.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=900000,SUBTITLES="subs"\n'
            'video.m3u8\n'
        )
        tracks = dl.parse_subtitle_tracks(master, "https://cdn.example/x/master.m3u8")
        self.assertEqual([(t.lang, t.url) for t in tracks], [
            ("es", "https://cdn.example/x/subs/es.m3u8"),
            ("en", "https://cdn.example/x/subs/en.m3u8"),
        ])

    def test_join_vtt_strips_repeated_headers(self):
        part1 = "WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:0\n\n00:00:01.000 --> 00:00:02.000\nhola\n"
        part2 = "WEBVTT\n\n00:00:03.000 --> 00:00:04.000\nchau\n"
        out = dl.join_vtt([part1, part2])
        self.assertTrue(out.startswith("WEBVTT"))
        self.assertEqual(out.count("WEBVTT"), 1)
        self.assertNotIn("X-TIMESTAMP-MAP", out)
        self.assertIn("hola", out)
        self.assertIn("chau", out)

    def test_normalizes_language_names(self):
        self.assertEqual(dl.normalize_lang("english"), "en")
        self.assertEqual(dl.normalize_lang("Spanish"), "es")
        self.assertEqual(dl.normalize_lang("es-ES"), "es")

    def test_picks_requested_language_by_name(self):
        subs = [dl.Subtitle("u1", "english"), dl.Subtitle("u2", "spanish")]
        self.assertEqual(dl.pick_subtitle(subs, "es").url, "u2")

    def test_picks_requested_language(self):
        subs = [dl.Subtitle("u1", "en"), dl.Subtitle("u2", "es")]
        self.assertEqual(dl.pick_subtitle(subs, "es").url, "u2")

    def test_returns_none_when_language_absent(self):
        self.assertIsNone(dl.pick_subtitle([dl.Subtitle("u1", "en")], "es"))

    def test_disabled_without_language(self):
        self.assertIsNone(dl.pick_subtitle([dl.Subtitle("u1", "es")], None))


class LibraryPermissionsTest(unittest.TestCase):
    """A: lo que escribe el CLI tiene que quedar legible para el usuario `plex`.

    El umask de quien invoca puede ser 0077: el MP4 final debe acabar en 0644 y
    cada carpeta creada en 02775 (setgid + grupo), porque con 0700 Plex no puede
    ni atravesar la carpeta aunque el archivo sea legible.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="verduflix_perm_")
        self.root = Path(self.tmp.name)
        self._umask = os.umask(0o077)

    def tearDown(self):
        os.umask(self._umask)
        self.tmp.cleanup()

    @staticmethod
    def _mode(path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def _fake_ffmpeg(self, payload: bytes = b"mp4"):
        """Sustituye solo ffmpeg: escribe el `.part` y devuelve éxito."""

        def run(cmd, **_kwargs):
            Path(cmd[-1]).write_bytes(payload)
            return mock.Mock(returncode=0, stderr="", stdout="")

        return mock.patch.object(dl.subprocess, "run", side_effect=run)

    def test_movie_file_and_directories_are_group_readable(self):
        concat = self.root / "concat.ts"
        concat.write_bytes(b"x")
        target = dl.movie_target(dl.Item("1", "Obsesión", "movie", "2016"), self.root)
        with self._fake_ffmpeg():
            dl.remux(concat, target)
        self.assertEqual(self._mode(target), 0o644)
        self.assertEqual(self._mode(target.parent), 0o2775)
        self.assertEqual(self._mode(self.root / "movies"), 0o2775)

    def test_episode_directories_are_setgid_group_readable(self):
        concat = self.root / "concat.ts"
        concat.write_bytes(b"x")
        show = dl.Item("9", "Breaking Bad", "tv", "2008")
        target = dl.episode_target(show, 1, 1, "Pilot", self.root)
        with self._fake_ffmpeg():
            dl.remux(concat, target)
        self.assertEqual(self._mode(target), 0o644)
        for directory in (
            self.root / "tv",
            self.root / "tv" / "Breaking Bad (2008)",
            target.parent,
        ):
            self.assertEqual(self._mode(directory), 0o2775, directory)

    def test_existing_directories_are_left_alone(self):
        movies = self.root / "movies"
        movies.mkdir()
        os.chmod(movies, 0o2750)  # ya existe con otro modo: no se toca
        concat = self.root / "concat.ts"
        concat.write_bytes(b"x")
        target = dl.movie_target(dl.Item("1", "X", "movie", "2016"), self.root)
        with self._fake_ffmpeg():
            dl.remux(concat, target)
        self.assertEqual(self._mode(movies), 0o2750)
        self.assertEqual(self._mode(target.parent), 0o2775)

    def test_remux_gives_up_when_ffmpeg_hangs(self):
        """Un ffmpeg que no termina es un error claro, no una espera infinita."""
        concat = self.root / "concat.ts"
        concat.write_bytes(b"x")
        target = dl.movie_target(dl.Item("1", "Obsesión", "movie", "2016"), self.root)
        expired = dl.subprocess.TimeoutExpired("ffmpeg", dl.REMUX_TIMEOUT)
        with mock.patch.object(dl.subprocess, "run", side_effect=expired):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.remux(concat, target)
        self.assertIn("ffmpeg", str(ctx.exception))
        self.assertFalse(target.exists())

    def test_failed_remux_leaves_no_partial_file(self):
        concat = self.root / "concat.ts"
        concat.write_bytes(b"x")
        target = dl.movie_target(dl.Item("1", "Obsesión", "movie", "2016"), self.root)
        part = target.with_suffix(".part.mp4")
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"medias")
        failed = mock.Mock(returncode=1, stderr="boom", stdout="")
        with mock.patch.object(dl.subprocess, "run", return_value=failed):
            with self.assertRaises(dl.FrameXError):
                dl.remux(concat, target)
        self.assertFalse(part.exists())
        self.assertFalse(target.exists())

    def test_srt_sidecar_is_group_readable(self):
        target = self.root / "Movie (1999).es"
        srt = "1\n00:00:01,000 --> 00:00:02,000\nhola\n"
        resp = mock.Mock(text=srt, status_code=200)
        resp.raise_for_status = lambda: None
        with mock.patch.object(dl, "_http_get", return_value=resp):
            out = dl.download_subtitle("http://x/sub", target)
        self.assertEqual(out.name, "Movie (1999).es.srt")
        self.assertEqual(self._mode(out), 0o644)

    def test_native_vtt_sidecar_is_group_readable(self):
        track = dl.SubtitleTrack(url="https://cdn/x/es.m3u8", lang="es")
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhola\n"
        resp = mock.Mock(text=vtt, status_code=200)
        resp.raise_for_status = lambda: None
        with mock.patch.object(dl, "_http_get", return_value=resp):
            out = dl.download_native_subtitle(track, self.root / "Movie (1999).es")
        self.assertEqual(out.name, "Movie (1999).es.vtt")
        self.assertEqual(self._mode(out), 0o644)


class PlaylistTest(unittest.TestCase):
    def test_relative_segments_resolved_against_playlist(self):
        from unittest import mock

        playlist = (
            "#EXTM3U\n#EXT-X-TARGETDURATION:10\n"
            "#EXTINF:10.0,\nseg-1-v1-a1.ts?t=abc\n"
            "#EXTINF:9.5,\nseg-2-v1-a1.ts?t=def\n"
        )
        resp = mock.Mock(text=playlist, status_code=200)
        resp.raise_for_status = lambda: None
        with mock.patch.object(dl, "_http_get", return_value=resp):
            segs = dl.fetch_playlist("https://cdn.example/x/master.m3u8?t=1")
        self.assertEqual(segs[0][0], "https://cdn.example/x/seg-1-v1-a1.ts?t=abc")
        self.assertEqual(segs[1][0], "https://cdn.example/x/seg-2-v1-a1.ts?t=def")

    def test_absolute_segments_untouched(self):
        from unittest import mock

        playlist = "#EXTM3U\n#EXTINF:10.0,\nhttps://cdn.example/a.ts\n"
        resp = mock.Mock(text=playlist, status_code=200)
        resp.raise_for_status = lambda: None
        with mock.patch.object(dl, "_http_get", return_value=resp):
            segs = dl.fetch_playlist("https://cdn.example/x/master.m3u8")
        self.assertEqual(segs[0][0], "https://cdn.example/a.ts")


class ExistingSeriesDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.conn = reg.connect(self.root / "t.db")
        self.show = dl.Item("x", "JUJUTSU KAISEN", "tv", "2020")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_adopts_existing_directory_case_insensitive(self):
        show_dir = self.root / "Series" / "JUJUTSU KAISEN (2020)"
        season_dir = show_dir / "Season 01"
        season_dir.mkdir(parents=True)
        target = season_dir / "ep.mp4"
        target.write_bytes(b"x")
        reg.register(self.conn, query="q", source="cli", item=self.show,
                     targets=[{"target_path": str(target), "season": 1, "episode": 1}])
        reg.set_status(self.conn, target, "ready", bytes=1)

        found = dl.existing_series_dir(self.conn, dl.Item("y", "Jujutsu Kaisen", "tv", "2020"))
        self.assertEqual(found, show_dir)

    def test_none_when_no_match(self):
        self.assertIsNone(dl.existing_series_dir(self.conn, self.show))


class ResultDurationTest(unittest.TestCase):
    def test_unknown_duration_is_probed_once_and_reused(self):
        path = Path("/x/Movie (1999).mp4")
        result = dl.Result(True, "t", "d", outputs=[path])
        with mock.patch.object(dl, "verify", return_value=(42.0, None)) as verify:
            self.assertEqual(result.duration_of(path), 42.0)
            self.assertEqual(result.duration_of(path), 42.0)
        verify.assert_called_once_with(path)

    def test_known_duration_skips_ffprobe(self):
        path = Path("/x/Movie (1999).mp4")
        result = dl.Result(True, "t", "d", outputs=[path], durations={path: 7.0})
        with mock.patch.object(dl, "verify") as verify:
            self.assertEqual(result.duration_of(path), 7.0)
        verify.assert_not_called()

    def test_zero_duration_is_not_cached(self):
        """Un 0.0 es un fallo de sondeo, no un dato que se memorice."""
        path = Path("/x/Ghost (1999).mp4")
        result = dl.Result(True, "t", "d", outputs=[path])
        with mock.patch.object(dl, "verify", side_effect=[(0.0, "no existe"), (42.0, None)]):
            self.assertEqual(result.duration_of(path), 0.0)
            self.assertEqual(result.duration_of(path), 42.0)

    def test_remux_drops_an_empty_output_partial(self):
        """ffmpeg con rc=0 y salida vacía tampoco deja `*.part.mp4`."""
        with tempfile.TemporaryDirectory() as tmp:
            node = Path(tmp)
            concat = node / "concat.ts"
            concat.write_bytes(b"x")
            target = dl.movie_target(dl.Item("1", "Obsesión", "movie", "2016"), node)
            part = target.with_suffix(".part.mp4")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"")
            ok_run = mock.Mock(returncode=0, stderr="", stdout="")
            with mock.patch.object(dl.subprocess, "run", return_value=ok_run):
                with self.assertRaises(dl.FrameXError):
                    dl.remux(concat, target)
            self.assertFalse(part.exists())
            self.assertFalse(target.exists())


class PlaylistValidationTest(unittest.TestCase):
    """Una URL de CDN que no sirve playlist no puede ser "la" fuente."""

    ITEM = dl.Item("67136", "This Is Us", "tv", "2016")

    def _api(self, provider, url):
        return {"sources": [{"type": "hls", "url": url, "quality": "Auto", "server": provider}],
                "subtitles": []}

    def test_a_dead_cdn_is_skipped_for_the_next_provider(self):
        def fake_api(path, params=None, timeout=30, deadline=None):
            if params["provider"] == "royal_champion":
                return self._api("royal_champion", "https://cdn/dead.m3u8")
            return self._api("dragon_rider", "https://cdn/live.m3u8")

        def fake_get(url, **kwargs):
            resp = mock.Mock(status_code=200 if "live" in url else 400)
            resp.text = "#EXTM3U\n#EXTINF:2,\nseg.ts\n" if "live" in url else '{"success":"false"}'
            if resp.status_code != 200:
                resp.raise_for_status.side_effect = requests.exceptions.HTTPError("400")
            else:
                resp.raise_for_status = lambda: None
            return resp

        with mock.patch.object(dl, "_api_call", side_effect=fake_api), \
             mock.patch.object(dl, "_http_get", side_effect=fake_get), \
             mock.patch.object(dl, "PROVIDER_ORDER",
                               ["royal_champion", "dragon_rider"]), \
             mock.patch.object(dl, "_preferred_provider", None):
            source, _subs = dl.stream_sources(self.ITEM, 3, 3)
        self.assertEqual(source.url, "https://cdn/live.m3u8")

    def test_an_unproven_cdn_is_kept_as_a_last_resort(self):
        """Un 503 en la sonda no prueba que el CDN esté muerto: se conserva."""
        def fake_api(path, params=None, timeout=30, deadline=None):
            return self._api(params["provider"], "https://cdn/maybe.m3u8")

        resp = mock.Mock(status_code=503, text="")
        with mock.patch.object(dl, "_api_call", side_effect=fake_api), \
             mock.patch.object(dl, "_http_get", return_value=resp), \
             mock.patch.object(dl, "PROVIDER_ORDER", ["balloon"]), \
             mock.patch.object(dl, "_preferred_provider", None):
            source, _subs = dl.stream_sources(self.ITEM, 3, 3)
        self.assertEqual(source.url, "https://cdn/maybe.m3u8")

    def test_when_no_cdn_serves_the_title_it_says_so(self):
        def fake_api(path, params=None, timeout=30, deadline=None):
            return self._api(params["provider"], "https://cdn/dead.m3u8")

        resp = mock.Mock(status_code=404, text='{"success":"false"}')
        with mock.patch.object(dl, "_api_call", side_effect=fake_api), \
             mock.patch.object(dl, "_http_get", return_value=resp), \
             mock.patch.object(dl, "PROVIDER_ORDER", ["royal_champion"]), \
             mock.patch.object(dl, "_preferred_provider", None):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.stream_sources(self.ITEM, 3, 3)
        self.assertIn("playlist no se sirve", str(ctx.exception))


class SessionTest(unittest.TestCase):
    def setUp(self):
        dl._thread_local.session = None

    def tearDown(self):
        dl._thread_local.session = None

    def test_one_session_per_thread(self):
        """La segunda petición del hilo reusa sesión y conexión."""
        sess = mock.Mock()
        with mock.patch.object(dl, "_new_session", side_effect=lambda: sess) as made:
            self.assertIs(dl.session(), sess)
            self.assertIs(dl._http_get("https://x/a"), sess.get.return_value)
            self.assertIs(dl._http_get("https://x/b"), sess.get.return_value)
        made.assert_called_once_with()
        self.assertEqual([c.args[0] for c in sess.get.call_args_list],
                         ["https://x/a", "https://x/b"])

    def test_each_thread_gets_its_own_session(self):
        """`requests.Session` no es segura entre hilos: una por hilo."""
        made = []
        seen = {}

        def factory():
            sess = mock.Mock()
            made.append(sess)
            return sess

        def other():
            seen["other"] = dl.session()

        with mock.patch.object(dl, "_new_session", side_effect=factory):
            seen["main"] = dl.session()
            worker = threading.Thread(target=other)
            worker.start()
            worker.join()
        self.assertIs(seen["main"], made[0])
        self.assertIs(seen["other"], made[1])
        self.assertIsNot(seen["main"], seen["other"])

    def test_download_segments_reuses_one_session_per_worker(self):
        """El pool de segmentos usa una sesión por hilo, nunca una compartida."""
        resp = mock.Mock(content=b"\x47" * 188)
        resp.raise_for_status = lambda: None
        per_thread = {}
        # Las tareas son triviales: sin barrera, el pool puede resolverlo todo en
        # un hilo y el test se vuelve intermitente. La barrera obliga a que dos
        # hilos estén vivos a la vez (y falla ruidosamente si eso no pasa).
        barrier = threading.Barrier(2, timeout=5)
        lock = threading.Lock()
        arrivals = {"n": 0}

        def fake_get(url, **kwargs):
            with lock:
                arrivals["n"] += 1
                first_two = arrivals["n"] <= 2
            if first_two:
                barrier.wait()
            per_thread.setdefault(threading.get_ident(), set()).add(id(dl.session()))
            return resp

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(dl, "_http_get", side_effect=fake_get), \
             mock.patch.object(dl, "_is_media_chunk", return_value=True), \
             mock.patch.object(dl, "_new_session", wraps=dl._new_session) as made:
            dl.download_segments(
                [(f"https://cdn.example/{i}.ts", 1.0) for i in range(6)],
                Path(tmp), workers=2,
            )
        self.assertEqual(len(per_thread), 2)
        self.assertTrue(all(len(v) == 1 for v in per_thread.values()))
        self.assertEqual(made.call_count, 2)




class ApiProviderTest(unittest.TestCase):
    """El API retiró proveedores; la lista solo debe evitar los muertos."""

    # Nombres que el API ya no conoce (404 unknown_provider, 2026-12-01). El
    # roster es dinámico: un proveedor nuevo válido no debe hacer fallar esto.
    RETIRED = {"valkyrie", "cinejoy", "auto"}

    def test_provider_order_lists_no_retired_provider(self):
        self.assertTrue(dl.PROVIDER_ORDER)
        self.assertEqual(set(dl.PROVIDER_ORDER) & self.RETIRED, set())

    def test_provider_order_drops_the_dead_auto_fallback(self):
        self.assertNotIn("auto", dl.PROVIDER_ORDER)
        self.assertNotIn("valkyrie", dl.PROVIDER_ORDER)

    def test_api_call_does_not_ask_a_mirror_with_an_expired_budget(self):
        import time as _time

        with mock.patch.object(dl, "_http_get") as get, \
             mock.patch.object(dl, "API_BASES", ["https://a.test", "https://b.test"]):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl._api_call("/api/stream", {"provider": "bowler"},
                             deadline=_time.monotonic() - 1)
        self.assertIn("presupuesto", str(ctx.exception))
        get.assert_not_called()

    def test_a_second_mirror_gets_only_the_time_that_is_left(self):
        dead = mock.Mock(status_code=503)
        dead.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "503", response=dead
        )
        dead.json.side_effect = ValueError("sin cuerpo JSON")
        timeouts = []

        def fake_get(url, **kwargs):
            timeouts.append(kwargs["timeout"])
            return dead

        with mock.patch.object(dl, "_http_get", side_effect=fake_get), \
             mock.patch.object(dl, "API_BASES", ["https://a.test", "https://b.test"]), \
             mock.patch.object(dl.time, "monotonic", side_effect=[100.0, 102.0]):
            with self.assertRaises(dl.FrameXError):
                dl._api_call("/api/stream", {"provider": "bowler"},
                             timeout=30, deadline=104.0)
        self.assertEqual(timeouts, [4.0, 2.0])

    def test_transport_failure_still_tries_the_next_mirror(self):
        dead = mock.Mock(status_code=503)
        dead.raise_for_status.side_effect = requests.exceptions.HTTPError("503", response=dead)
        dead.json.side_effect = ValueError("sin cuerpo JSON")
        ok = mock.Mock(status_code=200)
        ok.raise_for_status = lambda: None
        ok.json.return_value = {"sources": [{"type": "hls", "url": "https://cdn/x.m3u8"}]}
        with mock.patch.object(dl, "_http_get", side_effect=[dead, ok]), \
             mock.patch.object(dl, "API_BASES", ["https://a.test", "https://b.test"]):
            data = dl._api_call("/api/stream", {"provider": "bowler"})
        self.assertEqual(data["sources"][0]["url"], "https://cdn/x.m3u8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
