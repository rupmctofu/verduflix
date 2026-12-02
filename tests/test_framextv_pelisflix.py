#!/usr/bin/env python3
"""Tests del adaptador pelisflix y del despacho de fuentes (sin red).

Los fixtures replican el HTML real de los mirrors de pelisflix: tarjetas `li.TPostMv`
con enlaces `/pelicula/<slug>/` y `/serie/<slug>/` (relativos o absolutos) y sin
datos de año rellenos en la búsqueda, así que el año se toma del título entre
paréntesis o de un `span.Qlty Yr` cuando viene. Las páginas de serie/temporada
son idénticas a las de seriesflix (`/temporada/<slug>-N/`, filas `td.MvTbTtl`
con `/episodio/<slug>-NxM/`).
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
import framextv_pelisflix as pfx  # noqa: E402

# El gate de idioma (S9) lee las etiquetas de la ficha antes de descargar: estos
# tests no tocan la red, así que se simula una pista castellano.
PAGE_AUDIOS = [{
    "source": "pelisflix", "audio": "castellano",
    "label": "CASTELLANO · Principal", "url": "https://nupload.my/watch/C1",
}]

SEARCH_HTML = """
<ul class="MovieList Rows AX A04 B03 C20 D03 E20 Alt">
 <li class="TPostMv post-18479 movies type-movies">
  <article class="TPost B">
   <a href="/pelicula/spider-man-un-nuevo-dia/">
    <div class="Image">
     <figure class="Objf TpMvPlay AAIco-play_arrow"><img class="imglazy" data-src="https://cnddim.xyz/p.jpg"></figure>
     <span class="MvIC"><span class="Qlty Yr"></span></span>
    </div>
    <h2 class="Title">Spider-Man: Un nuevo día</h2>
   </a>
   <div class="TPMvCn">
    <a href="/pelicula/spider-man-un-nuevo-dia/"><div class="Title">Spider-Man: Un nuevo día</div></a>
    <div class="Info"><span class="Date"></span><span class="Time"></span></div>
   </div>
  </article>
 </li>
 <li class="TPostMv post-2 movies type-movies">
  <article class="TPost B">
   <a href="https://pelisflix1.cool/pelicula/dune-parte-dos/">
    <h2 class="Title">Dune: Parte Dos</h2>
    <span class="Qlty Yr">2024</span>
   </a>
  </article>
 </li>
 <li class="TPostMv post-18479 movies type-movies">
  <article class="TPost B">
   <a href="/pelicula/spider-man-un-nuevo-dia/"><h2 class="Title">Spider-Man (duplicado)</h2></a>
  </article>
 </li>
 <li class="TPostMv post-9 tvshows type-tvshows">
  <article class="TPost B">
   <a href="/serie/breaking-bad-zpya/"><h2 class="Title">Breaking Bad</h2></a>
  </article>
 </li>
 <li class="TPostMv post-9 tvshows type-tvshows">
  <article class="TPost B">
   <a href="https://pelisflix1.cool/serie/breaking-bad-zpya/"><h2 class="Title">Breaking Bad (dup)</h2></a>
  </article>
 </li>
</ul>
"""

SERIES_HTML = """
<div class="TpRwCont">
 <section>
  <ul class="MovieList Rows AX A04">
   <li><a href="https://pelisflix1.cool/temporada/breaking-bad-hd-aaq-kerr-1/">Temporada 1</a></li>
   <li><a href="/temporada/breaking-bad-hd-aaq-kerr-3/">Temporada 3</a></li>
   <li><a href="https://pelisflix1.cool/temporada/breaking-bad-hd-aaq-kerr-1/">Temporada 1</a></li>
   <li><a href="https://pelisflix1.cool/temporada/otra-serie-x-2/">Otra serie (relacionada)</a></li>
  </ul>
 </section>
</div>
"""

SEASON_HTML = """
<table class="TblTemporada">
 <tr><td><span class="Num">1</span></td>
  <td class="MvTbTtl"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-1x1/">Piloto</a> <span></span></td>
  <td class="MvTbPly"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-1x1/" class="AAIco-play_circle_outline ClA"></a></td></tr>
 <tr class="Viewed"><td><span class="Num">2</span></td>
  <td class="MvTbTtl"><a href="/episodio/breaking-bad-hd-aaq-kerr-1x2/">El gato está en la bolsa...</a> <span></span></td>
  <td class="MvTbPly"><a href="/episodio/breaking-bad-hd-aaq-kerr-1x2/" class="AAIco-play_circle_outline ClA"></a></td></tr>
 <tr><td><span class="Num">3</span></td>
  <td class="MvTbTtl"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-1x1/">Piloto (duplicado)</a> <span></span></td>
  <td class="MvTbPly"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-1x1/" class="AAIco-play_circle_outline ClA"></a></td></tr>
 <tr><td><span class="Num">1</span></td>
  <td class="MvTbTtl"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-2x1/">S02E01</a> <span></span></td>
  <td class="MvTbPly"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-2x1/" class="AAIco-play_circle_outline ClA"></a></td></tr>
 <tr><td><span class="Num">3</span></td>
  <td class="MvTbTtl"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-1x3/">...Y la bolsa en el río</a> <span></span></td>
  <td class="MvTbPly"><a href="https://pelisflix1.cool/episodio/breaking-bad-hd-aaq-kerr-1x3/" class="AAIco-play_circle_outline ClA"></a></td></tr>
</table>
"""


class ParseCardsTest(unittest.TestCase):
    def test_parses_movie_card_with_relative_link(self):
        item = pfx.parse_cards(SEARCH_HTML)[0]
        self.assertEqual(item.id, "spider-man-un-nuevo-dia")
        self.assertEqual(item.title, "Spider-Man: Un nuevo día")
        self.assertEqual(item.type, "movie")
        self.assertFalse(item.is_series)

    def test_parses_absolute_link_and_year(self):
        item = pfx.parse_cards(SEARCH_HTML)[1]
        self.assertEqual(item.id, "dune-parte-dos")
        self.assertEqual(item.year, "2024")

    def test_dedupes_same_slug(self):
        self.assertEqual(
            [i.id for i in pfx.parse_cards(SEARCH_HTML)],
            ["spider-man-un-nuevo-dia", "dune-parte-dos", "breaking-bad-zpya"],
        )

    def test_keeps_series_and_movies_with_their_types(self):
        items = {i.id: i.type for i in pfx.parse_cards(SEARCH_HTML)}
        self.assertEqual(items["breaking-bad-zpya"], "tv")
        self.assertEqual(items["spider-man-un-nuevo-dia"], "movie")
        self.assertTrue(pfx.parse_cards(SEARCH_HTML)[2].is_series)

    def test_dedupes_by_slug_and_type(self):
        # El mismo slug puede existir como película y como serie: son dos Items.
        html = (
            '<ul><li class="TPostMv post-1"><a href="/serie/foo/">'
            '<h2 class="Title">Foo</h2></a></li>'
            '<li class="TPostMv post-2"><a href="/pelicula/foo/">'
            '<h2 class="Title">Foo</h2></a></li>'
            '<li class="TPostMv post-3"><a href="/serie/foo/">'
            '<h2 class="Title">Foo</h2></a></li></ul>'
        )
        self.assertEqual(
            [(i.id, i.type) for i in pfx.parse_cards(html)], [("foo", "tv"), ("foo", "movie")]
        )

    def test_series_card_keeps_title_and_year(self):
        html = (
            '<ul><li class="TPostMv post-7"><a href="/serie/better-call-saul/">'
            '<h2 class="Title">Better Call Saul</h2><span class="Qlty Yr">2015</span>'
            '</a></li></ul>'
        )
        item = pfx.parse_cards(html)[0]
        self.assertEqual((item.id, item.title, item.type, item.year), (
            "better-call-saul", "Better Call Saul", "tv", "2015"))

    def test_title_without_year_has_no_year(self):
        self.assertIsNone(pfx.parse_cards(SEARCH_HTML)[0].year)

    def test_year_from_title_parentheses(self):
        html = ('<li class="TPostMv post-1"><a href="/pelicula/foo/">'
                '<h2 class="Title">Foo (2008)</h2></a></li>')
        item = pfx.parse_cards(html)[0]
        self.assertEqual((item.title, item.year), ("Foo", "2008"))

    def test_empty_html_returns_empty_list(self):
        self.assertEqual(pfx.parse_cards("<html></html>"), [])


class SearchTest(unittest.TestCase):
    def test_builds_search_url_and_parses_cards(self):
        with mock.patch.object(pfx, "_get", return_value=SEARCH_HTML) as get:
            items = pfx.search("dune parte dos")
        self.assertEqual(items[0].id, "spider-man-un-nuevo-dia")
        self.assertEqual(get.call_args.args[0], f"{pfx.DEFAULT_BASE}/?s=dune+parte+dos")

    def test_base_from_environment(self):
        with mock.patch.dict("os.environ", {"VERDUFLIX_PELISFLIX_BASE": "https://mirror.tld/"}):
            self.assertEqual(pfx.base_url(), "https://mirror.tld")
            self.assertEqual(
                pfx.movie_url("spider-man-un-nuevo-dia"), "https://mirror.tld/pelicula/spider-man-un-nuevo-dia/"
            )
            with mock.patch.object(pfx, "_get", return_value=SEARCH_HTML) as get:
                pfx.search("dune")
        self.assertEqual(get.call_args.args[0], "https://mirror.tld/?s=dune")

    def test_movie_url_accepts_explicit_base(self):
        self.assertEqual(
            pfx.movie_url("dune-parte-dos", base="https://otro.tld/"),
            "https://otro.tld/pelicula/dune-parte-dos/",
        )


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.item = dl.Item("spider-man-un-nuevo-dia", "Spider-Man: Un nuevo día", "movie")

    def test_returns_source_without_subtitles(self):
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 2420, "castellano")
        ):
            source, subs = pfx.stream(self.item)
        self.assertEqual(source.url, "https://cdn/x.m3u8")
        self.assertEqual(source.server, "castellano")
        self.assertEqual(subs, [])

    def test_extracts_movie_page_url(self):
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ) as extract:
            pfx.stream(self.item)
        self.assertEqual(
            extract.call_args.args[0],
            f"{pfx.DEFAULT_BASE}/pelicula/spider-man-un-nuevo-dia/",
        )

    def test_source_carries_cdn_headers(self):
        # El CDN responde la página DMCA si falta el Referer de nupload.
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ):
            source, _ = pfx.stream(self.item)
        self.assertEqual(source.headers.get("Referer"), "https://nupload.top/")
        self.assertIn("Origin", source.headers)

    def test_forwards_on_step(self):
        seen = []
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ) as extract:
            pfx.stream(self.item, on_step=seen.append)
        self.assertIn("on_step", extract.call_args.kwargs)
        self.assertEqual(extract.call_args.kwargs["on_step"], seen.append)

    def test_retries_transient_failure(self):
        calls = [RuntimeError("File deleted by DMCA request"), ("https://cdn/y.m3u8", 7, "latino")]
        with mock.patch.object(pfx.extract_episode, "extract", side_effect=calls), \
             mock.patch.object(pfx.time, "sleep"):
            source, _ = pfx.stream(self.item)
        self.assertEqual(source.url, "https://cdn/y.m3u8")

    def test_raises_framex_error_after_attempts(self):
        with mock.patch.object(
            pfx.extract_episode, "extract", side_effect=RuntimeError("sin data-url")
        ), mock.patch.object(pfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                pfx.stream(self.item)
        self.assertIn("spider-man-un-nuevo-dia", str(ctx.exception))


class SeriesParseTest(unittest.TestCase):
    def test_seasons_sorted_and_deduped(self):
        self.assertEqual(pfx.parse_seasons(SERIES_HTML, "breaking-bad-hd-aaq-kerr"), [1, 3])

    def test_seasons_prefers_own_slug_over_related_shows(self):
        # La página trae temporadas de series relacionadas: solo valen las propias.
        self.assertNotIn(2, pfx.parse_seasons(SERIES_HTML, "breaking-bad-hd-aaq-kerr"))

    def test_seasons_without_slug_accepts_all_links(self):
        self.assertEqual(pfx.parse_seasons(SERIES_HTML), [1, 2, 3])

    def test_seasons_empty_html(self):
        self.assertEqual(pfx.parse_seasons("<html></html>", "x"), [])

    def test_episodes_filtered_by_season_with_names(self):
        eps = pfx.parse_episodes(SEASON_HTML, 1)
        self.assertEqual([(e.number, e.name) for e in eps], [
            (1, "Piloto"),
            (2, "El gato está en la bolsa..."),
            (3, "...Y la bolsa en el río"),
        ])

    def test_episodes_sorted_and_deduped_by_number(self):
        self.assertEqual([e.number for e in pfx.parse_episodes(SEASON_HTML, 1)], [1, 2, 3])

    def test_episodes_other_season(self):
        self.assertEqual([(e.number, e.name) for e in pfx.parse_episodes(SEASON_HTML, 2)],
                         [(1, "S02E01")])

    def test_episodes_empty_html(self):
        self.assertEqual(pfx.parse_episodes("<html></html>", 1), [])

    def test_episodes_without_season_keeps_rows(self):
        # season falsy = sin filtro (mismo contrato que seriesflix).
        self.assertEqual([e.number for e in pfx.parse_episodes(SEASON_HTML, 0)], [1, 2, 3])


class SeriesApiTest(unittest.TestCase):
    slug = "breaking-bad-hd-aaq-kerr"

    def test_seasons_reads_series_page(self):
        with mock.patch.object(pfx, "_get", return_value=SERIES_HTML) as get:
            self.assertEqual(pfx.seasons(self.slug), [1, 3])
        self.assertEqual(get.call_args.args[0], f"{pfx.DEFAULT_BASE}/serie/{self.slug}/")

    def test_seasons_raises_when_page_has_none(self):
        with mock.patch.object(pfx, "_get", return_value="<html>sin temporadas</html>"):
            with self.assertRaises(dl.FrameXError) as ctx:
                pfx.seasons(self.slug)
        self.assertIn(self.slug, str(ctx.exception))

    def test_episodes_reads_season_page(self):
        with mock.patch.object(pfx, "_get", return_value=SEASON_HTML) as get:
            eps = pfx.episodes(self.slug, 2)
        self.assertEqual([e.number for e in eps], [1])
        self.assertEqual(get.call_args.args[0], f"{pfx.DEFAULT_BASE}/temporada/{self.slug}-2/")

    def test_episodes_raises_when_season_is_empty(self):
        with mock.patch.object(pfx, "_get", return_value="<html>sin episodios</html>"):
            with self.assertRaises(dl.FrameXError) as ctx:
                pfx.episodes(self.slug, 9)
        self.assertIn("9", str(ctx.exception))

    def test_episode_url(self):
        self.assertEqual(
            pfx.episode_url(self.slug, 1, 2),
            f"{pfx.DEFAULT_BASE}/episodio/{self.slug}-1x2/",
        )

    def test_episode_url_accepts_explicit_base(self):
        self.assertEqual(
            pfx.episode_url("x", 3, 4, base="https://otro.tld/"),
            "https://otro.tld/episodio/x-3x4/",
        )

    def test_serie_url_from_environment(self):
        with mock.patch.dict("os.environ", {"VERDUFLIX_PELISFLIX_BASE": "https://mirror.tld/"}):
            self.assertEqual(pfx.serie_url("x"), "https://mirror.tld/serie/x/")


class SeriesStreamTest(unittest.TestCase):
    item = dl.Item("breaking-bad-hd-aaq-kerr", "Breaking Bad", "tv")

    def test_series_item_extracts_episode_url(self):
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 893, "castellano")
        ) as extract:
            source, subs = pfx.stream(self.item, 1, 1)
        self.assertEqual(
            extract.call_args.args[0],
            f"{pfx.DEFAULT_BASE}/episodio/breaking-bad-hd-aaq-kerr-1x1/",
        )
        self.assertEqual(source.url, "https://cdn/x.m3u8")
        self.assertEqual(source.server, "castellano")
        self.assertEqual(subs, [])

    def test_series_source_carries_cdn_headers(self):
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ):
            source, _ = pfx.stream(self.item, 1, 1)
        self.assertEqual(source.headers.get("Referer"), "https://nupload.top/")

    def test_series_forwards_on_step(self):
        seen = []
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ) as extract:
            pfx.stream(self.item, 1, 1, on_step=seen.append)
        self.assertEqual(extract.call_args.kwargs["on_step"], seen.append)

    def test_series_requires_season_and_episode(self):
        with mock.patch.object(pfx.extract_episode, "extract") as extract:
            with self.assertRaises(dl.FrameXError):
                pfx.stream(self.item)
        extract.assert_not_called()

    def test_series_raises_framex_error_after_attempts(self):
        with mock.patch.object(
            pfx.extract_episode, "extract", side_effect=RuntimeError("sin data-url")
        ), mock.patch.object(pfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                pfx.stream(self.item, 1, 1)
        self.assertIn("1x1", str(ctx.exception))


class MovieRegressionTest(unittest.TestCase):
    """PRESERVE: soportar series no puede cambiar el camino de las películas."""

    def test_movie_stream_ignores_season_and_episode(self):
        item = dl.Item("spider-man-un-nuevo-dia", "Spider-Man", "movie")
        with mock.patch.object(
            pfx.extract_episode, "extract", return_value=("https://cdn/x.m3u8", 10, "castellano")
        ) as extract:
            pfx.stream(item, 2, 5)
        self.assertEqual(
            extract.call_args.args[0],
            f"{pfx.DEFAULT_BASE}/pelicula/spider-man-un-nuevo-dia/",
        )

    def test_movie_card_still_parsed_as_movie(self):
        items = pfx.parse_cards(SEARCH_HTML)
        self.assertEqual([i.id for i in items if i.type == "movie"],
                         ["spider-man-un-nuevo-dia", "dune-parte-dos"])


class DispatchTest(unittest.TestCase):
    def test_pelisflix_is_a_known_provider(self):
        self.assertIn("pelisflix", dl.PROVIDERS)
        self.assertTrue(all(p in dl.PROVIDERS for p in ("framextv", "seriesflix")))

    def test_unknown_provider_lists_pelisflix(self):
        with self.assertRaises(dl.FrameXError) as ctx:
            dl._provider_module("netflix")
        self.assertIn("pelisflix", str(ctx.exception))

    def test_provider_search_dispatch_uses_module(self):
        with mock.patch.object(
            pfx, "search", return_value=[dl.Item("d", "D", "movie")]
        ) as search:
            items = dl.provider_search("d", "pelisflix")
        self.assertEqual(items[0].id, "d")
        search.assert_called_once_with("d")

    def test_page_url_still_builds_movie_and_episode_urls(self):
        # PRESERVE: `stream` y `audios` comparten `page_url`; las URLs no cambian.
        movie = dl.Item("spider-man-un-nuevo-dia", "Spider-Man", "movie")
        show = dl.Item("breaking-bad-hd-aaq-kerr", "Breaking Bad", "tv")
        self.assertEqual(pfx.page_url(movie), pfx.movie_url(movie.id))
        self.assertEqual(pfx.page_url(movie, 2, 3), pfx.movie_url(movie.id))
        self.assertEqual(pfx.page_url(show, 1, 2), pfx.episode_url(show.id, 1, 2))
        with self.assertRaises(dl.FrameXError):
            pfx.page_url(show, 1, None)

    def test_provider_stream_dispatch_uses_module(self):
        item = dl.Item("d", "D", "movie")
        seen = []
        fake = (dl.Source("https://cdn/x.m3u8"), [])
        with mock.patch.object(pfx, "stream", return_value=fake) as stream:
            source, subs = dl.provider_stream(item, None, 0, "pelisflix", on_step=seen.append)
        self.assertEqual((source.url, subs), ("https://cdn/x.m3u8", []))
        self.assertEqual(stream.call_args.args, (item, None, 0))
        self.assertEqual(stream.call_args.kwargs["on_step"], seen.append)

    def test_default_provider_keeps_framextv_behaviour(self):
        self.assertIsNone(dl._provider_module("framextv"))
        with mock.patch.object(dl, "search", return_value=[]) as search:
            with self.assertRaises(dl.FrameXError):
                dl.download_query("nada", track=False)
        search.assert_called_once_with("nada")

    def test_seriesflix_dispatch_still_resolves_module(self):
        # PRESERVE: agregar pelisflix no debe romper el despacho ya existente.
        import framextv_seriesflix as sfx

        self.assertIs(dl._provider_module("seriesflix"), sfx)
        self.assertIs(dl._provider_module("SeriesFlix"), sfx)

    def test_provider_seasons_and_episodes_dispatch_to_module(self):
        item = dl.Item("breaking-bad-hd-aaq-kerr", "Breaking Bad", "tv")
        eps = [dl.Episode(number=1, name="Piloto")]
        with mock.patch.object(pfx, "seasons", return_value=[1, 2]) as seasons, \
             mock.patch.object(pfx, "episodes", return_value=eps) as episodes:
            self.assertEqual(dl.provider_seasons(item, "pelisflix"), [1, 2])
            self.assertEqual(dl.provider_episodes(item, 2, "pelisflix"), eps)
        seasons.assert_called_once_with("breaking-bad-hd-aaq-kerr")
        episodes.assert_called_once_with("breaking-bad-hd-aaq-kerr", 2)

    def test_series_download_through_pelisflix_writes_series_target(self):
        item = dl.Item("breaking-bad-hd-aaq-kerr", "Breaking Bad", "tv")
        source = dl.Source("https://cdn/x.m3u8", server="castellano")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            target = root / "tv" / "Breaking Bad" / "Season 01" / "Breaking Bad - S01E01 - Piloto.mp4"

            def fake_remux(_concat, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"\x00" * 2048)

            with mock.patch.object(pfx, "search", return_value=[item]), \
                 mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
                 mock.patch.object(pfx, "seasons", return_value=[1]), \
                 mock.patch.object(pfx, "episodes", return_value=[dl.Episode(1, "Piloto")]), \
                 mock.patch.object(pfx, "stream", return_value=(source, [])) as stream, \
                 mock.patch.object(dl, "fetch_playlist", return_value=[("http://x/0.ts", 2.0)]), \
                 mock.patch.object(dl, "estimate_bytes", return_value=0), \
                 mock.patch.object(dl, "download_segments", return_value=Path(tmp) / "concat.ts"), \
                 mock.patch.object(dl, "remux", side_effect=fake_remux), \
                 mock.patch.object(dl, "verify", return_value=(10.0, None)) as verify, \
                 mock.patch.object(dl, "fetch_subtitle_tracks") as tracks:
                result = dl.download_query(
                    "breaking bad s1e1", root=root, subs_lang="es",
                    track=False, provider="pelisflix", audio="castellano",
                )
            self.assertEqual(result.outputs, [target])
            self.assertTrue(target.exists())
        # Un archivo terminado se sondea una vez, no dos.
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(result.duration_of(result.outputs[0]), 10.0)
        self.assertEqual(result.failures, [])
        self.assertEqual(stream.call_args.args[0].id, item.id)
        self.assertEqual(stream.call_args.args[0].sources, ("pelisflix",))
        self.assertEqual(stream.call_args.args[1:3], (1, 1))
        tracks.assert_not_called()

    def test_movie_download_through_pelisflix_writes_movie_target(self):
        item = dl.Item("spider-man-un-nuevo-dia", "Spider-Man: Un nuevo día", "movie")
        source = dl.Source("https://cdn/x.m3u8", server="castellano")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            # `sanitize` quita los dos puntos: el destino es un nombre válido en disco.
            target = root / "movies" / "Spider-Man Un nuevo día" / "Spider-Man Un nuevo día.mp4"

            def fake_remux(_concat, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"\x00" * 2048)

            with mock.patch.object(pfx, "search", return_value=[item]), \
                 mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
                 mock.patch.object(pfx, "stream", return_value=(source, [])) as stream, \
                 mock.patch.object(dl, "fetch_playlist", return_value=[("http://x/0.ts", 2.0)]), \
                 mock.patch.object(dl, "estimate_bytes", return_value=0), \
                 mock.patch.object(dl, "download_segments", return_value=Path(tmp) / "concat.ts"), \
                 mock.patch.object(dl, "remux", side_effect=fake_remux), \
                 mock.patch.object(dl, "verify", return_value=(10.0, None)), \
                 mock.patch.object(dl, "fetch_subtitle_tracks") as tracks, \
                 mock.patch.object(dl, "download_subtitle") as subs:
                result = dl.download_query(
                    "spider-man un nuevo dia", root=root, subs_lang="es",
                    track=False, provider="pelisflix", audio="castellano",
                )
            self.assertEqual(result.outputs, [target])
            self.assertTrue(target.exists())
        self.assertEqual(result.failures, [])
        stream.assert_called_once()
        tracks.assert_not_called()
        subs.assert_not_called()


class CliFuenteTest(unittest.TestCase):
    def test_pelisflix_is_accepted_by_cli(self):
        argv = ["framextv_dl.py", "dune", "--fuente", "pelisflix"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(dl, "download_query", side_effect=dl.FrameXError("corte")) as dq, \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = dl.main()
        self.assertEqual(code, 2)
        self.assertEqual(dq.call_args.kwargs["provider"], "pelisflix")

    def test_invalid_fuente_fails_clearly(self):
        argv = ["framextv_dl.py", "dune", "--fuente", "netflix"]
        stderr = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as ctx:
                dl.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("--fuente", stderr.getvalue())
        self.assertIn("pelisflix", stderr.getvalue())


class DeadSourceTest(unittest.TestCase):
    """Un mirror muerto falla fuerte: nombra URL, host y el override (T5)."""

    def test_unresolvable_host_names_url_host_and_override(self):
        with mock.patch.object(pfx.requests, "get",
                               side_effect=requests.exceptions.ConnectionError("dns")), \
             mock.patch.object(pfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                pfx.search("the matrix")
        message = str(ctx.exception)
        self.assertIn("pelisflix1.guru", message)
        self.assertIn("https://pelisflix1.guru/?s=the+matrix", message)
        self.assertIn("VERDUFLIX_PELISFLIX_BASE", message)

    def test_unexpected_status_names_status_and_host(self):
        def boom(*_args, **_kwargs):
            response = mock.Mock(status_code=503, text="caído")
            response.raise_for_status.side_effect = requests.exceptions.HTTPError("503")
            return response

        with mock.patch.object(pfx.requests, "get", side_effect=boom), \
             mock.patch.object(pfx.time, "sleep"):
            with self.assertRaises(dl.FrameXError) as ctx:
                pfx.seasons("dark-abc")
        message = str(ctx.exception)
        self.assertIn("503", message)
        self.assertIn("pelisflix1.guru", message)
        self.assertIn("https://pelisflix1.guru/serie/dark-abc/", message)

    def test_override_points_to_another_mirror(self):
        with mock.patch.dict("os.environ", {"VERDUFLIX_PELISFLIX_BASE": "https://mirror.tld"}):
            with mock.patch.object(pfx.requests, "get",
                                   side_effect=requests.exceptions.ConnectionError("dns")), \
                 mock.patch.object(pfx.time, "sleep"):
                with self.assertRaises(dl.FrameXError) as ctx:
                    pfx.search("dark")
        message = str(ctx.exception)
        self.assertIn("mirror.tld", message)
        self.assertNotIn("pelisflix1.guru", message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
