#!/usr/bin/env python3
"""Tests del adaptador seriesflix y del despacho de fuentes (sin red).

Los fixtures replican el HTML real de los mirrors de seriesflix: tarjetas `li.TPostMv`,
filas `td.MvTbTtl` de la tabla de temporada y enlaces relativos (`/serie/...`).
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import framextv_dl as dl  # noqa: E402
import framextv_seriesflix as sfx  # noqa: E402

SEARCH_HTML = """
<ul class="MovieList Rows">
 <li class="TPostMv post-18479 movies type-movies">
  <article class="TPost B">
   <a href="/serie/breaking-bad-zpya/">
    <div class="Image"><img class="imglazy" data-src="//s.seriesflixhd.pw/p/v2/w0/x.webp"></div>
    <h2 class="Title">Breaking Bad</h2>
   </a>
   <div class="TPMvCn"><a href="/serie/breaking-bad-zpya/"><div class="Title">Breaking Bad</div></a></div>
  </article>
 </li>
 <li class="TPostMv post-2 movies type-movies">
  <article class="TPost B">
   <a href="https://seriesflixhd.pw/serie/dark-abc/">
    <h2 class="Title">Dark</h2>
    <span class="Qlty Yr">2017</span>
   </a>
  </article>
 </li>
 <li class="TPostMv post-3 movies type-movies">
  <article class="TPost B">
   <a href="/serie/breaking-bad-zpya/"><h2 class="Title">Breaking Bad (duplicado)</h2></a>
  </article>
 </li>
</ul>
"""

SEASONS_HTML = """
<article class="TPost A"><header><h1>Breaking Bad</h1></header></article>
<div class="Wdgt">
 <a href="https://seriesflixhd.pw/temporada/breaking-bad-zpya-1/">Temporada 1</a>
 <a href="https://seriesflixhd.pw/temporada/breaking-bad-zpya-2/">Temporada 2</a>
 <a href="/temporada/breaking-bad-zpya-2/">Temporada 2 (repetida)</a>
 <a href="/temporada/otra-serie-9/">Otra serie</a>
</div>
"""

EPISODES_HTML = """
<section class="SeasonBx">
 <table><tbody>
  <tr class="Viewed">
   <td><span class="Num">1</span></td>
   <td class="MvTbImg B"><a href="https://seriesflixhd.pw/episodio/breaking-bad-zpya-1x1/" class="MvTbImg"><img data-src="//s/x.webp"></a></td>
   <td class="MvTbTtl"><a href="https://seriesflixhd.pw/episodio/breaking-bad-zpya-1x1/">Piloto</a> <span></span></td>
  </tr>
  <tr class="Viewed">
   <td><span class="Num">2</span></td>
   <td class="MvTbImg B"><a href="/episodio/breaking-bad-zpya-1x2/" class="MvTbImg"><img data-src="//s/y.webp"></a></td>
   <td class="MvTbTtl"><a href="/episodio/breaking-bad-zpya-1x2/">Cat's in the Bag...</a> <span></span></td>
  </tr>
  <tr class="Viewed">
   <td><span class="Num">3</span></td>
   <td class="MvTbTtl"><a href="/episodio/breaking-bad-zpya-1x3/">...And the Bag's in the River</a></td>
  </tr>
 </tbody></table>
</section>
"""


class ParseCardsTest(unittest.TestCase):
    def test_parses_title_and_relative_link(self):
        items = sfx.parse_cards(SEARCH_HTML)
        self.assertEqual(items[0].id, "breaking-bad-zpya")
        self.assertEqual(items[0].title, "Breaking Bad")
        self.assertEqual(items[0].type, "tv")
        self.assertTrue(items[0].is_series)

    def test_parses_absolute_link_and_year(self):
        items = sfx.parse_cards(SEARCH_HTML)
        self.assertEqual(items[1].id, "dark-abc")
        self.assertEqual(items[1].year, "2017")

    def test_dedupes_same_slug(self):
        self.assertEqual([i.id for i in sfx.parse_cards(SEARCH_HTML)], ["breaking-bad-zpya", "dark-abc"])

    def test_year_from_title_parentheses(self):
        html = '<li class="TPostMv post-1"><a href="/serie/foo/"><h2 class="Title">Foo (2008)</h2></a></li>'
        item = sfx.parse_cards(html)[0]
        self.assertEqual((item.title, item.year), ("Foo", "2008"))

    def test_empty_html_returns_empty_list(self):
        self.assertEqual(sfx.parse_cards("<html></html>"), [])


class ParseSeasonsTest(unittest.TestCase):
    def test_numbers_sorted_and_deduped(self):
        self.assertEqual(sfx.parse_seasons(SEASONS_HTML, "breaking-bad-zpya"), [1, 2])

    def test_keeps_only_requested_series_when_present(self):
        self.assertNotIn(9, sfx.parse_seasons(SEASONS_HTML, "breaking-bad-zpya"))

    def test_accepts_absolute_and_relative(self):
        html = ('<a href="https://seriesflixhd.pw/temporada/x-4/">4</a>'
                '<a href="/temporada/x-1/">1</a>')
        self.assertEqual(sfx.parse_seasons(html, "x"), [1, 4])

    def test_no_links_returns_empty(self):
        self.assertEqual(sfx.parse_seasons("<html></html>", "x"), [])


class ParseEpisodesTest(unittest.TestCase):
    def test_numbers_and_names(self):
        eps = sfx.parse_episodes(EPISODES_HTML, 1)
        self.assertEqual([e.number for e in eps], [1, 2, 3])
        self.assertEqual(eps[0].name, "Piloto")
        self.assertEqual(eps[1].name, "Cat's in the Bag...")

    def test_relative_link_accepted(self):
        eps = sfx.parse_episodes(EPISODES_HTML, 1)
        self.assertEqual(eps[2].name, "...And the Bag's in the River")

    def test_ignores_other_season(self):
        html = ('<td class="MvTbTtl"><a href="/episodio/s-1x1/">Uno</a></td>'
                '<td class="MvTbTtl"><a href="/episodio/s-2x1/">Otro</a></td>')
        self.assertEqual([e.number for e in sfx.parse_episodes(html, 1)], [1])

    def test_episode_url(self):
        self.assertEqual(
            sfx.episode_url("breaking-bad-zpya", 1, 2, base="https://seriesflixhd.pw"),
            "https://seriesflixhd.pw/episodio/breaking-bad-zpya-1x2/",
        )

    def test_base_from_environment(self):
        with mock.patch.dict("os.environ", {"VERDUFLIX_SERIESFLIX_BASE": "https://mirror.tld/"}):
            self.assertEqual(sfx.base_url(), "https://mirror.tld")
            self.assertEqual(
                sfx.episode_url("s", 3, 4), "https://mirror.tld/episodio/s-3x4/"
            )


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.item = dl.Item("breaking-bad-zpya", "Breaking Bad", "tv")

    def test_returns_source_without_subtitles(self):
        with mock.patch.object(sfx.extract_episode, "extract",
                               return_value=("https://cdn/x.m3u8", 42, "castellano")):
            source, subs = sfx.stream(self.item, 1, 1)
        self.assertEqual(source.url, "https://cdn/x.m3u8")
        self.assertEqual(source.server, "castellano")
        self.assertEqual(subs, [])

    def test_source_carries_cdn_headers(self):
        # El CDN responde la página DMCA si falta el Referer de nupload.
        with mock.patch.object(sfx.extract_episode, "extract",
                               return_value=("https://cdn/x.m3u8", 42, "castellano")):
            source, _ = sfx.stream(self.item, 1, 1)
        self.assertEqual(source.headers.get("Referer"), "https://nupload.top/")
        self.assertIn("Origin", source.headers)

    def test_retries_transient_failure(self):
        calls = [RuntimeError("File deleted by DMCA request"),
                 ("https://cdn/y.m3u8", 7, "latino")]
        with mock.patch.object(sfx.extract_episode, "extract", side_effect=calls), \
             mock.patch.object(sfx.time, "sleep"):
            source, _ = sfx.stream(self.item, 1, 1)
        self.assertEqual(source.url, "https://cdn/y.m3u8")

    def test_raises_framex_error_after_attempts(self):
        with mock.patch.object(sfx.extract_episode, "extract",
                               side_effect=RuntimeError("sin data-url")), \
             mock.patch.object(sfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError):
                sfx.stream(self.item, 1, 1)


class PlaylistHeadersTest(unittest.TestCase):
    """La playlist y los segmentos del CDN exigen el Referer de nupload."""

    def _response(self, text):
        resp = mock.Mock(text=text, content=text.encode(), headers={})
        resp.raise_for_status = lambda: None
        return resp

    def test_fetch_playlist_sends_source_headers(self):
        source = dl.Source("https://cdn/x.m3u8", headers={"Referer": "https://nupload.top/"})
        with mock.patch.object(
            dl.requests, "get", return_value=self._response("#EXTM3U\n#EXTINF:2,\nseg.ts\n")
        ) as get:
            segs = dl.fetch_playlist(source.url, headers=source.headers)
        self.assertEqual(segs, [("https://cdn/seg.ts", 2.0)])
        self.assertEqual(get.call_args.kwargs["headers"]["Referer"], "https://nupload.top/")

    def test_fetch_playlist_without_headers_keeps_defaults(self):
        with mock.patch.object(
            dl.requests, "get", return_value=self._response("#EXTM3U\n#EXTINF:2,\nseg.ts\n")
        ) as get:
            dl.fetch_playlist("https://cdn/x.m3u8")
        self.assertNotIn("Referer", get.call_args.kwargs["headers"])
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"], dl.UA)

    def test_segment_download_sends_source_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            chunk = self._response("")
            chunk.content = b"\x47" + b"\x00" * 2048
            with mock.patch.object(dl.requests, "get", return_value=chunk) as get:
                dl._download_segment(
                    0, "https://cdn/seg.ts", Path(tmp), 1, {"done": 0, "bytes": 0},
                    headers={"Referer": "https://nupload.top/"},
                )
            self.assertEqual(get.call_args.kwargs["headers"]["Referer"], "https://nupload.top/")
            self.assertTrue((Path(tmp) / "00000.ts").exists())


class DispatchTest(unittest.TestCase):
    def test_unknown_provider_rejected_before_any_network(self):
        with self.assertRaises(dl.FrameXError) as ctx:
            dl.download_query("the matrix", provider="netflix", track=False)
        self.assertIn("netflix", str(ctx.exception))

    def test_seriesflix_dispatch_uses_module(self):
        with mock.patch.object(sfx, "search", return_value=[dl.Item("s", "S", "tv")]) as s:
            items = dl.provider_search("s", "seriesflix")
        self.assertEqual(items[0].id, "s")
        s.assert_called_once_with("s")

    def test_seriesflix_episodes_and_seasons_dispatch(self):
        item = dl.Item("s", "S", "tv")
        with mock.patch.object(sfx, "seasons", return_value=[1]), \
             mock.patch.object(sfx, "episodes", return_value=[dl.Episode(1, "Piloto")]):
            self.assertEqual(dl.provider_seasons(item, "seriesflix"), [1])
            self.assertEqual(dl.provider_episodes(item, 1, "seriesflix")[0].name, "Piloto")

    def test_default_provider_keeps_framextv_behaviour(self):
        with mock.patch.object(dl, "search", return_value=[]) as s:
            with self.assertRaises(dl.FrameXError):
                dl.download_query("nada", track=False)
        s.assert_called_once_with("nada")

    def test_seriesflix_download_skips_subtitles(self):
        item = dl.Item("breaking-bad-zpya", "Breaking Bad", "tv")
        source_subs = (
            dl.Source("https://cdn/x.m3u8", server="castellano"),
            [dl.Subtitle("http://subs/es", "es")],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            target = root / "Series" / "Breaking Bad" / "Season 01" / "Breaking Bad - S01E01 - Piloto.mp4"

            def fake_remux(_concat, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"\x00" * 2048)

            with mock.patch.object(dl, "provider_stream", return_value=source_subs), \
                 mock.patch.object(dl, "fetch_playlist", return_value=[("http://x/0.ts", 2.0)]), \
                 mock.patch.object(dl, "estimate_bytes", return_value=0), \
                 mock.patch.object(dl, "download_segments", return_value=Path(tmp) / "concat.ts"), \
                 mock.patch.object(dl, "remux", side_effect=fake_remux), \
                 mock.patch.object(dl, "verify", return_value=(10.0, None)), \
                 mock.patch.object(dl, "fetch_subtitle_tracks") as tracks, \
                 mock.patch.object(dl, "download_subtitle") as subs:
                out, duration = dl._download_one(
                    item, target, 1, 1, "Piloto", "es", None, 2, None, None,
                    root=root, provider="seriesflix",
                )
        self.assertEqual(out, target)
        self.assertEqual(duration, 10.0)
        tracks.assert_not_called()
        subs.assert_not_called()


class CliFuenteTest(unittest.TestCase):
    def test_invalid_fuente_fails_clearly(self):
        argv = ["framextv_dl.py", "the matrix", "--fuente", "netflix"]
        stderr = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as ctx:
                dl.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("--fuente", stderr.getvalue())
        self.assertIn("netflix", stderr.getvalue())

    def test_valid_fuente_is_accepted(self):
        argv = ["framextv_dl.py", "the matrix", "--fuente", "seriesflix"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(dl, "download_query", side_effect=dl.FrameXError("corte")) as dq, \
             contextlib.redirect_stderr(io.StringIO()):
            code = dl.main()
        self.assertEqual(code, 2)
        self.assertEqual(dq.call_args.kwargs["provider"], "seriesflix")


class StreamStepPassthroughTest(unittest.TestCase):
    def test_stream_forwards_on_step(self):
        import framextv_seriesflix as sf

        seen = []
        with mock.patch.object(
            sf.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ) as extract:
            item = dl.Item("rick-y-morty-zeek", "Rick y Morty", "tv")
            source, subtitles = sf.stream(item, 1, 1, on_step=seen.append)

        self.assertEqual(source.url, "https://cdn/x.m3u8")
        self.assertEqual(subtitles, [])
        self.assertIn("on_step", extract.call_args.kwargs)


class DeadSourceTest(unittest.TestCase):
    """Un mirror muerto falla fuerte: nombra URL, host y el override (T5)."""

    def test_unresolvable_host_names_url_host_and_override(self):
        with mock.patch.object(sfx.requests, "get",
                               side_effect=requests.exceptions.ConnectionError("dns")), \
             mock.patch.object(sfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                sfx.search("the matrix")
        message = str(ctx.exception)
        self.assertIn("seriesflixhd.boats", message)
        self.assertIn("https://seriesflixhd.boats/?s=the+matrix", message)
        self.assertIn("VERDUFLIX_SERIESFLIX_BASE", message)

    def test_unexpected_status_names_status_and_host(self):
        def boom(*_args, **_kwargs):
            response = mock.Mock(status_code=503, text="caído")
            response.raise_for_status.side_effect = requests.exceptions.HTTPError("503")
            return response

        with mock.patch.object(sfx.requests, "get", side_effect=boom), \
             mock.patch.object(sfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                sfx.seasons("dark-abc")
        message = str(ctx.exception)
        self.assertIn("503", message)
        self.assertIn("seriesflixhd.boats", message)
        self.assertIn("https://seriesflixhd.boats/serie/dark-abc/", message)

    def test_override_points_to_another_mirror(self):
        with mock.patch.dict("os.environ", {"VERDUFLIX_SERIESFLIX_BASE": "https://mirror.tld"}):
            with mock.patch.object(sfx.requests, "get",
                                   side_effect=requests.exceptions.ConnectionError("dns")), \
                 mock.patch.object(sfx.time, "sleep"):
                with self.assertRaises(dl.FrameXError) as ctx:
                    sfx.search("dark")
        message = str(ctx.exception)
        self.assertIn("mirror.tld", message)
        self.assertNotIn("seriesflixhd.boats", message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
