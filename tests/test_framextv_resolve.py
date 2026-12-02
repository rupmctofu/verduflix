#!/usr/bin/env python3
"""Tests de la capa de resolución de títulos (sin red).

Cubre las piezas puras (`normalize_terms`, `rank_candidates`, `resolve_item`),
la ambigüedad explícita (`AmbiguousQuery`) y el relleno del campo `poster` en
los adaptadores. Todas las búsquedas están mockeadas: nunca se toca la red.
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import framextv_dl as dl  # noqa: E402
import framextv_pelisflix as pfx  # noqa: E402
import framextv_seriesflix as sfx  # noqa: E402

# El gate de idioma (S9) lee las etiquetas reales de la página antes de
# descargar: estos tests no tocan la red, así que se simula una pista castellano.
PAGE_AUDIOS = [{
    "source": "pelisflix", "audio": "castellano",
    "label": "CASTELLANO · Principal", "url": "https://nupload.my/watch/C1",
}]


class NormalizeTermsTest(unittest.TestCase):
    def test_original_variant_goes_first(self):
        self.assertEqual(dl.normalize_terms("The Matrix")[0], "The Matrix")

    def test_strips_accents_and_lowercases(self):
        self.assertEqual(dl.normalize_terms("Amélie"), ["Amélie", "amelie"])

    def test_translates_y_to_and(self):
        self.assertEqual(
            dl.normalize_terms("Rick y Morty"),
            ["Rick y Morty", "rick y morty", "rick and morty"],
        )

    def test_removes_stopwords_keeping_meaningful_words(self):
        self.assertEqual(dl.normalize_terms("The Matrix"), ["The Matrix", "the matrix", "matrix"])

    def test_keeps_at_least_one_word_when_all_are_stopwords(self):
        self.assertEqual(dl.normalize_terms("the"), ["the"])
        self.assertEqual(dl.normalize_terms("de la"), ["de la"])

    def test_no_duplicates_and_deterministic(self):
        variants = dl.normalize_terms("  EL   señor  de los anillos ")
        self.assertEqual(len(variants), len(set(variants)))
        self.assertEqual(variants, dl.normalize_terms("  EL   señor  de los anillos "))

    def test_empty_query_has_no_variants(self):
        self.assertEqual(dl.normalize_terms(""), [])
        self.assertEqual(dl.normalize_terms("   "), [])


class RankCandidatesTest(unittest.TestCase):
    def test_exact_match_beats_prefix_and_newer_year(self):
        items = [
            dl.Item("1", "The Matrix Reloaded", "movie", "2003"),
            dl.Item("2", "The Matrix", "movie", "1999"),
        ]
        self.assertEqual(dl.rank_candidates("the matrix", items)[0].id, "2")

    def test_prefix_beats_contained(self):
        items = [
            dl.Item("1", "A Rick Story", "movie", "2020"),
            dl.Item("2", "Rick and Morty", "tv", "2013"),
        ]
        self.assertEqual(dl.rank_candidates("rick", items)[0].id, "2")

    def test_contained_beats_unrelated(self):
        items = [
            dl.Item("1", "Dune: Parte Dos", "movie", "2024"),
            dl.Item("2", "The Matrix", "movie", "1999"),
        ]
        self.assertEqual(dl.rank_candidates("matrix", items)[0].id, "2")

    def test_typo_ranks_closest_title_first(self):
        items = [
            dl.Item("1", "Hot Streets", "tv", "2018"),
            dl.Item("2", "Rick and Morty: The Anime", "tv", "2024"),
            dl.Item("3", "Rick and Morty", "tv", "2013"),
        ]
        self.assertEqual(dl.rank_candidates("rick and morti", items)[0].id, "3")

    def test_accents_are_ignored(self):
        items = [
            dl.Item("1", "Otra Cosa", "movie", "2020"),
            dl.Item("2", "Amélie", "movie", "2001"),
        ]
        self.assertEqual(dl.rank_candidates("amelie", items)[0].id, "2")
        self.assertEqual(dl.rank_candidates("Amélie", items)[0].id, "2")

    def test_y_and_are_equivalent_for_exact_match(self):
        items = [
            dl.Item("1", "Rick and Morty: The Anime", "tv", "2024"),
            dl.Item("2", "Rick and Morty", "tv", "2013"),
        ]
        self.assertEqual(dl.rank_candidates("rick y morty", items)[0].id, "2")

    def test_year_breaks_ties_ascending(self):
        # Regla invertida a propósito: el año ascendente desempata (la entrada
        # más antigua es la canónica). Antes se ordenaba por año descendente y
        # eso hacía ganar remakes/duplicados con nota vacía.
        items = [
            dl.Item("1", "Show", "tv", "2008"),
            dl.Item("2", "Show", "tv", "2020"),
        ]
        self.assertEqual(dl.rank_candidates("show", items)[0].id, "1")

    def test_unknown_year_sorts_after_known_years(self):
        # Un título sin año no puede adelantar al que sí lo trae: al fusionar
        # fuentes, el primero aporta el `id` que luego se descarga.
        items = [
            dl.Item("1", "Show", "tv", None),
            dl.Item("2", "Show", "tv", "2020"),
        ]
        self.assertEqual(dl.rank_candidates("show", items)[0].id, "2")

    def test_same_title_prefers_the_higher_rated_entry(self):
        # El duplicado sin nota ("N/A") no desplaza a la película canónica.
        items = [
            dl.Item("1", "The Matrix", "movie", "1999", rating="8.3"),
            dl.Item("2", "The Matrix", "movie", "2004", rating="N/A"),
        ]
        self.assertEqual(dl.rank_candidates("the matrix", items)[0].id, "1")

    def test_same_title_without_ratings_prefers_earlier_year(self):
        items = [
            dl.Item("1", "The Matrix", "movie", "2004"),
            dl.Item("2", "The Matrix", "movie", "1999"),
        ]
        self.assertEqual(dl.rank_candidates("the matrix", items)[0].id, "2")

    def test_unknown_year_does_not_beat_a_rated_canonical_entry(self):
        items = [
            dl.Item("1", "The Matrix", "movie", None),
            dl.Item("2", "The Matrix", "movie", "1999", rating="8.3"),
        ]
        self.assertEqual(dl.rank_candidates("the matrix", items)[0].id, "2")

    def test_rating_accepts_text_and_numbers(self):
        items = [
            dl.Item("1", "Show", "tv", "2020", rating=7),
            dl.Item("2", "Show", "tv", "2001", rating="8.5"),
        ]
        self.assertEqual(dl.rank_candidates("show", items)[0].id, "2")

    def test_exact_title_beats_newer_partial_match_with_higher_rating(self):
        items = [
            dl.Item("1", "The Matrix Reloaded", "movie", "2003", rating="9.9"),
            dl.Item("2", "The Matrix", "movie", "1999", rating="1.0"),
        ]
        self.assertEqual(dl.rank_candidates("the matrix", items)[0].id, "2")

    def test_dedupes_by_type_title_and_year(self):
        items = [
            dl.Item("1", "Foo", "movie", "2020"),
            dl.Item("2", "Foo", "movie", "2020"),
            dl.Item("3", "Foo", "tv", "2020"),
        ]
        ranked = dl.rank_candidates("foo", items)
        self.assertEqual([i.id for i in ranked], ["1", "3"])

    def test_punctuation_does_not_block_exact_match(self):
        items = [dl.Item("1", "Spider-Man: Un nuevo día", "movie")]
        self.assertEqual(
            dl.rank_candidates("spider-man un nuevo dia", items)[0].id, "1"
        )

    def test_empty_items(self):
        self.assertEqual(dl.rank_candidates("x", []), [])


class ResolveItemTest(unittest.TestCase):
    def test_single_result_is_unique(self):
        item = dl.Item("1", "Rick and Morty", "tv", "2013")
        with mock.patch.object(dl, "provider_search", return_value=[item]) as search:
            got, candidates, season, episode = dl.resolve_item(
                "rick and morty", provider="pelisflix"
            )
        self.assertEqual((got.id, got.title), (item.id, item.title))
        self.assertEqual(got.sources, ("pelisflix",))  # fuente concreta estampada
        self.assertEqual(candidates, [got])
        self.assertEqual((season, episode), (None, None))
        search.assert_called_once_with("rick and morty", "pelisflix")

    def test_exact_match_is_unique_among_several(self):
        items = [
            dl.Item("1", "The Matrix Reloaded", "movie", "2003"),
            dl.Item("2", "The Matrix", "movie", "1999"),
        ]
        with mock.patch.object(dl, "provider_search", return_value=items):
            got, candidates, _s, _e = dl.resolve_item("the matrix", provider="pelisflix")
        self.assertEqual(got.id, "2")
        self.assertEqual([i.id for i in candidates], ["2", "1"])

    def test_ambiguous_returns_ranked_candidates(self):
        items = [
            dl.Item("1", "Harry Potter y la piedra filosofal", "movie"),
            dl.Item("2", "Harry Potter: Magos Pasteleros", "tv"),
            dl.Item("3", "Harry Potter y el cáliz de fuego", "movie"),
        ]
        with mock.patch.object(dl, "provider_search", return_value=items) as search:
            got, candidates, _s, _e = dl.resolve_item("harry potter", provider="pelisflix")
        self.assertIn(got, candidates)
        self.assertEqual(len(candidates), 3)
        # Sin igualdad exacta no se elige en silencio: download_query avisa.
        self.assertEqual(search.call_count, 1)

    def test_searches_variants_until_results(self):
        item = dl.Item("1", "Rick and Morty", "tv", "2013")

        def fake(term, provider="framextv"):
            return [item] if term == "rick and morty" else []

        with mock.patch.object(dl, "provider_search", side_effect=fake) as search:
            got, candidates, _s, _e = dl.resolve_item("rick y morty", provider="pelisflix")
        self.assertEqual((got.id, got.sources), (item.id, ("pelisflix",)))
        self.assertEqual(len(candidates), 1)
        self.assertEqual(
            [c.args[0] for c in search.call_args_list], ["rick y morty", "rick and morty"]
        )

    def test_falls_back_to_tmdb_when_provider_has_no_results(self):
        item = dl.Item("672", "Rick and Morty", "tv", "2013")

        def fake(term, provider="framextv"):
            return [item] if term == "Rick and Morty" else []

        tmdb = [dl.Item("672", "Rick and Morty", "tv", "2013")]
        with mock.patch.object(dl, "provider_search", side_effect=fake), \
             mock.patch.object(dl, "search", return_value=tmdb) as tmdb_search:
            got, candidates, _s, _e = dl.resolve_item("rick y morty", provider="pelisflix")
        self.assertEqual((got.id, got.sources), (item.id, ("pelisflix",)))
        self.assertEqual(len(candidates), 1)
        tmdb_search.assert_called_once_with("rick y morty")

    def test_fallback_fails_with_clear_error(self):
        with mock.patch.object(dl, "provider_search", return_value=[]), \
             mock.patch.object(dl, "search", return_value=[]):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.resolve_item("rick y morty", provider="pelisflix")
        message = str(ctx.exception)
        self.assertIn("rick y morty", message)
        self.assertIn("pelisflix", message)

    def test_framextv_does_not_use_tmdb_fallback(self):
        with mock.patch.object(dl, "provider_search", return_value=[]), \
             mock.patch.object(dl, "search", return_value=[]) as tmdb_search:
            with self.assertRaises(dl.FrameXError):
                dl.resolve_item("nada", provider="framextv")
        tmdb_search.assert_not_called()

    def test_pick_selects_one_based_candidate(self):
        items = [
            dl.Item("1", "Harry Potter y la piedra filosofal", "movie"),
            dl.Item("2", "Harry Potter: Magos Pasteleros", "tv"),
        ]
        with mock.patch.object(dl, "provider_search", return_value=items):
            got, candidates, _s, _e = dl.resolve_item(
                "harry potter", provider="pelisflix", pick=2
            )
        self.assertEqual(got, candidates[1])
        self.assertEqual(len(candidates), 2)

    def test_pick_out_of_range(self):
        item = dl.Item("1", "The Matrix", "movie", "1999")
        with mock.patch.object(dl, "provider_search", return_value=[item]):
            with self.assertRaises(dl.FrameXError):
                dl.resolve_item("the matrix", provider="pelisflix", pick=2)


class AmbiguousQueryDownloadTest(unittest.TestCase):
    def setUp(self):
        self.items = [
            dl.Item("1", "Harry Potter y la piedra filosofal", "movie"),
            dl.Item("2", "Harry Potter: Magos Pasteleros", "tv"),
            dl.Item("3", "Harry Potter y el cáliz de fuego", "movie"),
        ]

    def test_raises_ambiguous_query_with_text_and_candidates(self):
        with mock.patch.object(dl, "provider_search", return_value=self.items):
            with self.assertRaises(dl.AmbiguousQuery) as ctx:
                dl.download_query("harry potter", provider="pelisflix", track=False)
        exc = ctx.exception
        self.assertIsInstance(exc, dl.FrameXError)
        self.assertEqual(exc.text, "harry potter")
        self.assertEqual(len(exc.candidates), 3)
        self.assertTrue(all(isinstance(c, dl.Item) for c in exc.candidates))
        self.assertIn("harry potter", str(exc))

    def test_unique_match_does_not_raise(self):
        items = [
            dl.Item("1", "The Matrix Reloaded", "movie", "2003"),
            dl.Item("2", "The Matrix", "movie", "1999"),
        ]
        with mock.patch.object(dl, "provider_search", return_value=items), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            result = dl.download_query("the matrix", provider="pelisflix", track=False,
                                       audio="castellano")
        self.assertIsInstance(result, dl.Result)
        self.assertFalse(result.ok)
        self.assertIn("corte", result.failures[0])

    def test_punctuation_difference_still_counts_as_unique(self):
        items = [dl.Item("1", "Spider-Man: Un nuevo día", "movie")]
        with mock.patch.object(dl, "provider_search", return_value=items), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            result = dl.download_query(
                "spider-man un nuevo dia", provider="pelisflix", track=False,
                audio="castellano",
            )
        self.assertIsInstance(result, dl.Result)
        self.assertFalse(result.ok)

    def test_pick_resolves_ambiguity(self):
        with mock.patch.object(dl, "provider_search", return_value=self.items), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            result = dl.download_query(
                "harry potter", provider="pelisflix", track=False, pick=2,
                audio="castellano",
            )
        self.assertIsInstance(result, dl.Result)
        self.assertFalse(result.ok)


class DownloadItemTest(unittest.TestCase):
    """`download_item` baja un Item ya elegido: nunca vuelve a buscar ni a resolver."""

    def test_does_not_resolve_or_search(self):
        item = dl.Item("2", "Harry Potter: Magos Pasteleros", "tv", None,
                       "https://image.tmdb.org/t/p/w500/b.jpg")
        with mock.patch.object(dl, "resolve_item", side_effect=AssertionError("no debe resolver")), \
             mock.patch.object(dl, "provider_search", side_effect=AssertionError("no debe buscar")), \
             mock.patch.object(dl, "provider_seasons", return_value=[1]), \
             mock.patch.object(dl, "provider_episodes", return_value=[dl.Episode(1, "Pilot"), dl.Episode(2, "Cat")]), \
             mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            result = dl.download_item(item, "harry potter", 1, 2, track=False)
        self.assertIsInstance(result, dl.Result)
        self.assertFalse(result.ok)
        self.assertIn("corte", result.failures[0])
        self.assertEqual(result.title, "Harry Potter: Magos Pasteleros — temporada 1")
        self.assertEqual(result.detail, "serie")
        self.assertEqual(len(result.failures), 1)  # solo el episodio pedido

    def test_emits_item_progress_event(self):
        item = dl.Item("603", "The Matrix", "movie", "1999")
        events = []
        with mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            dl.download_item(item, "the matrix", None, None, progress=events.append, track=False)
        self.assertEqual(events[0], {"phase": "item", "item": item, "season": None, "episode": None})

    def test_download_query_delegates_in_download_item(self):
        item = dl.Item("1", "The Matrix", "movie", "1999")
        sentinel = dl.Result(True, "The Matrix (1999)", "película")
        with mock.patch.object(dl, "provider_search", return_value=[item]), \
             mock.patch.object(dl, "item_audios", return_value=PAGE_AUDIOS), \
             mock.patch.object(dl, "download_item", return_value=sentinel) as download_item:
            result = dl.download_query("the matrix", provider="pelisflix", track=False,
                                       audio="castellano")
        self.assertIs(result, sentinel)
        self.assertEqual(download_item.call_args.args[1:], ("the matrix", None, None))
        self.assertEqual(download_item.call_args.args[0].id, item.id)
        self.assertEqual(download_item.call_args.kwargs["provider"], "pelisflix")

    def test_item_from_dict_round_trips(self):
        item = dl.Item("7", "Dune", "movie", "2021", "https://x/y.jpg")
        self.assertEqual(
            dl.item_from_dict(
                {"id": "7", "title": "Dune", "type": "movie", "year": "2021",
                 "poster": "https://x/y.jpg"}
            ),
            item,
        )
        self.assertIsNone(dl.item_from_dict({"id": "7", "title": "Dune", "type": "movie"}).poster)

    def test_item_to_dict_round_trips_sources(self):
        item = dl.Item("7", "Dune", "movie", "2021", "https://x/y.jpg",
                       ("pelisflix", "seriesflix"))
        data = dl.item_to_dict(item)
        self.assertEqual(data["sources"], ["pelisflix", "seriesflix"])
        self.assertEqual(dl.item_from_dict(data), item)

    def test_item_without_sources_serializes_an_empty_list(self):
        data = dl.item_to_dict(dl.Item("7", "Dune", "movie"))
        self.assertEqual(data["sources"], [])
        self.assertEqual(dl.item_from_dict(data).sources, ())

    def test_dict_without_sources_restores_an_empty_tuple(self):
        self.assertEqual(dl.item_from_dict({"id": "1", "title": "X", "type": "tv"}).sources, ())
        self.assertEqual(dl.item_to_dict({"id": "1", "sources": ["pelisflix"]})["sources"],
                         ["pelisflix"])

    def test_item_to_dict_round_trips_source_ids(self):
        item = dl.Item("rick-and-morty-b-kggq", "Rick and Morty", "tv", "2013", None,
                       ("pelisflix", "framextv"),
                       (("pelisflix", "rick-and-morty-b-kggq"), ("framextv", "1396")))
        data = dl.item_to_dict(item)
        self.assertEqual(data["source_ids"],
                         [["pelisflix", "rick-and-morty-b-kggq"], ["framextv", "1396"]])
        self.assertEqual(dl.item_from_dict(data), item)
        self.assertEqual(dl.item_from_dict(data).source_ids,
                         (("pelisflix", "rick-and-morty-b-kggq"), ("framextv", "1396")))

    def test_item_without_source_ids_serializes_an_empty_list(self):
        data = dl.item_to_dict(dl.Item("7", "Dune", "movie"))
        self.assertEqual(data["source_ids"], [])
        self.assertEqual(dl.item_from_dict(data).source_ids, ())

    def test_dict_without_source_ids_restores_an_empty_tuple(self):
        old = dl.item_from_dict({"id": "1", "title": "X", "type": "tv",
                                 "sources": ["pelisflix"]})
        self.assertEqual(old.source_ids, ())
        self.assertEqual(old.sources, ("pelisflix",))


def fake_provider(results: dict):
    """`provider_search` falso: dict provider -> lista de Items o excepción."""

    def _fake(term, provider="framextv"):
        value = results.get(provider, [])
        calls.append((term, provider))
        if isinstance(value, Exception):
            raise value
        return list(value)

    calls: list[tuple[str, str]] = []
    _fake.calls = calls
    return _fake


class SearchAllTest(unittest.TestCase):
    """Búsqueda en las tres fuentes con dedupe y fusión de `sources`."""

    def test_merges_the_same_title_from_two_sources(self):
        fake = fake_provider({
            "pelisflix": [dl.Item("p1", "The Matrix", "movie", "1999")],
            "framextv": [dl.Item("603", "The Matrix", "movie", "1999")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("the matrix")
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0].id, merged[0].title, merged[0].year), ("p1", "The Matrix", "1999"))

    def test_queries_every_provider_and_unions_sources_in_source_order(self):
        fake = fake_provider({
            "framextv": [dl.Item("603", "The Matrix", "movie", "1999")],
            "pelisflix": [dl.Item("p1", "The Matrix", "movie", "1999")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("the matrix")
        self.assertEqual(sorted(p for _t, p in fake.calls), sorted(dl.PROVIDERS))
        self.assertEqual(merged[0].sources, ("pelisflix", "framextv"))
        self.assertEqual(dl.SOURCE_ORDER, ("pelisflix", "seriesflix", "framextv"))

    def test_three_sources_are_merged_in_source_order(self):
        fake = fake_provider({
            "framextv": [dl.Item("603", "Rick and Morty", "tv", "2013")],
            "seriesflix": [dl.Item("s1", "Rick and Morty", "tv", "2013")],
            "pelisflix": [dl.Item("p1", "Rick and Morty", "tv", "2013")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("rick and morty")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].sources, ("pelisflix", "seriesflix", "framextv"))

    def test_dedupe_key_includes_type_and_year(self):
        fake = fake_provider({
            "pelisflix": [dl.Item("p1", "Foo", "movie", "2020"), dl.Item("p2", "Foo", "movie", "1999")],
            "seriesflix": [dl.Item("s1", "Foo", "tv", "2020")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("foo")
        self.assertEqual(len(merged), 3)
        # El orden del listado lo decide `rank_candidates` (año ascendente desde
        # el arreglo del desempate); aquí solo importa qué se agrupó y qué no.
        self.assertEqual(sorted(i.sources for i in merged),
                         sorted([("pelisflix",), ("seriesflix",), ("pelisflix",)]))

    def test_punctuation_and_accents_do_not_block_the_merge(self):
        fake = fake_provider({
            "pelisflix": [dl.Item("p1", "Spider-Man: Un nuevo día", "movie", "2026")],
            "framextv": [dl.Item("99", "Spider Man: Un Nuevo Dia", "movie", "2026")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("spider-man un nuevo dia")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].sources, ("pelisflix", "framextv"))

    def test_first_poster_wins_and_missing_year_is_filled(self):
        fake = fake_provider({
            "pelisflix": [dl.Item("p1", "Rick and Morty", "tv", None, None)],
            "seriesflix": [dl.Item("s1", "Rick and Morty", "tv", None, "https://s/x.webp")],
            "framextv": [dl.Item("603", "Rick and Morty", "tv", "2013", "https://t/y.jpg")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("rick and morty")
        self.assertEqual(merged[0].year, "2013")
        self.assertEqual(merged[0].poster, "https://s/x.webp")

    def test_failing_provider_does_not_abort_the_search(self):
        fake = fake_provider({
            "pelisflix": dl.FrameXError("pelisflix caído"),
            "framextv": [dl.Item("603", "The Matrix", "movie", "1999")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("the matrix")
        self.assertEqual([i.id for i in merged], ["603"])
        self.assertEqual(merged[0].sources, ("framextv",))

    def test_unexpected_failure_is_also_tolerated(self):
        fake = fake_provider({"seriesflix": RuntimeError("boom")})
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            self.assertEqual(dl.search_all("nada"), [])

    def test_caps_the_merged_list_at_max_candidates(self):
        many = [dl.Item(f"p{i}", f"Peli {i}", "movie", "2020") for i in range(30)]
        fake = fake_provider({"pelisflix": many})
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("peli", per_source=30)
        self.assertEqual(len(merged), dl.MAX_CANDIDATES)
        self.assertEqual(dl.MAX_CANDIDATES, 24)

    def test_per_source_limits_each_provider_contribution(self):
        many = [dl.Item(f"p{i}", f"Peli {i}", "movie", "2020") for i in range(30)]
        fake = fake_provider({"pelisflix": many})
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("peli", per_source=8)
        self.assertEqual(len(merged), 8)

    def test_returns_ranked_candidates(self):
        fake = fake_provider({
            "pelisflix": [dl.Item("p1", "The Matrix Reloaded", "movie", "2003")],
            "framextv": [dl.Item("603", "The Matrix", "movie", "1999")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("the matrix")
        self.assertEqual([i.title for i in merged], ["The Matrix", "The Matrix Reloaded"])

    def test_no_results_anywhere(self):
        fake = fake_provider({})
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            self.assertEqual(dl.search_all("nada"), [])


class SourceIdsMergeTest(unittest.TestCase):
    """Cada candidato fusionado recuerda el id de **cada** fuente, no solo el primero."""

    def test_two_sources_keep_both_ids_in_source_order(self):
        fake = fake_provider({
            "framextv": [dl.Item("603", "The Matrix", "movie", "1999")],
            "pelisflix": [dl.Item("the-matrix-b-x1", "The Matrix", "movie", "1999")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("the matrix")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source_ids,
                         (("pelisflix", "the-matrix-b-x1"), ("framextv", "603")))
        self.assertEqual(merged[0].sources, ("pelisflix", "framextv"))
        self.assertEqual(merged[0].id, "the-matrix-b-x1")  # el id sigue siendo el de la primera

    def test_three_sources_keep_three_ids_in_source_order(self):
        fake = fake_provider({
            "framextv": [dl.Item("1396", "Rick and Morty", "tv", "2013")],
            "seriesflix": [dl.Item("rick-and-morty", "Rick and Morty", "tv", "2013")],
            "pelisflix": [dl.Item("rick-and-morty-b-kggq", "Rick and Morty", "tv", "2013")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("rick y morty")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source_ids, (
            ("pelisflix", "rick-and-morty-b-kggq"),
            ("seriesflix", "rick-and-morty"),
            ("framextv", "1396"),
        ))
        self.assertEqual(merged[0].sources, ("pelisflix", "seriesflix", "framextv"))

    def test_a_single_source_keeps_its_own_id(self):
        fake = fake_provider({"framextv": [dl.Item("603", "The Matrix", "movie", "1999")]})
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("the matrix")
        self.assertEqual(merged[0].source_ids, (("framextv", "603"),))
        self.assertEqual(merged[0].sources, ("framextv",))

    def test_the_same_source_twice_does_not_duplicate_the_pair(self):
        fake = fake_provider({
            "pelisflix": [
                dl.Item("p1", "Foo", "movie", "2020"),
                dl.Item("p2", "Foo", "movie", None),
            ],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("foo")
        self.assertEqual(len(merged), 1)  # sin año se fusiona con el que sí lo trae
        self.assertEqual(merged[0].source_ids, (("pelisflix", "p1"),))
        self.assertEqual(merged[0].sources, ("pelisflix",))

    def test_unmerged_candidates_keep_a_single_pair(self):
        fake = fake_provider({
            "pelisflix": [dl.Item("p1", "Foo", "movie", "2020"),
                          dl.Item("p2", "Foo", "movie", "1999")],
            "framextv": [dl.Item("603", "Foo", "tv", "2020")],
        })
        with mock.patch.object(dl, "provider_search", side_effect=fake):
            merged = dl.search_all("foo")
        self.assertEqual(sorted(i.source_ids for i in merged), sorted([
            (("pelisflix", "p1"),),
            (("framextv", "603"),),
            (("pelisflix", "p2"),),
        ]))


class ResolveItemAutoTest(unittest.TestCase):
    """`provider="auto"` busca en todas las fuentes; uno explícito no cambia."""

    def test_auto_uses_search_all(self):
        item = dl.Item("p1", "Rick and Morty", "tv", "2013", None, ("pelisflix", "framextv"))
        with mock.patch.object(dl, "search_all", return_value=[item]) as search_all, \
             mock.patch.object(dl, "provider_search", side_effect=AssertionError("no debe buscar por fuente")):
            got, candidates, season, episode = dl.resolve_item("rick and morty")
        self.assertEqual(got, item)
        self.assertEqual(candidates, [item])
        self.assertEqual((season, episode), (None, None))
        search_all.assert_called_with("rick and morty")

    def test_auto_keeps_exact_match_unique(self):
        items = [
            dl.Item("p1", "The Matrix Reloaded", "movie", "2003", None, ("pelisflix",)),
            dl.Item("603", "The Matrix", "movie", "1999", None, ("framextv",)),
        ]
        with mock.patch.object(dl, "search_all", return_value=items):
            got, candidates, _s, _e = dl.resolve_item("the matrix")
        self.assertEqual(got.id, "603")
        self.assertEqual([i.id for i in candidates], ["603", "p1"])

    def test_auto_is_ambiguous_without_exact_match(self):
        items = [
            dl.Item("p1", "Harry Potter y la piedra filosofal", "movie", "2001"),
            dl.Item("s1", "Harry Potter: Magos Pasteleros", "tv", None),
        ]
        with mock.patch.object(dl, "search_all", return_value=items):
            _got, candidates, _s, _e = dl.resolve_item("harry potter")
        self.assertTrue(dl._is_ambiguous("harry potter", candidates))

    def test_auto_retries_with_the_tmdb_title(self):
        hit = dl.Item("p1", "Rick and Morty", "tv", "2013", None, ("pelisflix",))

        def fake_all(term, per_source=8):
            return [hit] if term == "Rick and Morty" else []

        tmdb = [dl.Item("672", "Rick and Morty", "tv", "2013")]
        with mock.patch.object(dl, "search_all", side_effect=fake_all) as search_all, \
             mock.patch.object(dl, "search", return_value=tmdb) as tmdb_search:
            got, _candidates, _s, _e = dl.resolve_item("rick y morty")
        self.assertEqual(got, hit)
        tmdb_search.assert_called_once_with("rick y morty")
        self.assertEqual(search_all.call_args_list[-1].args[0], "Rick and Morty")

    def test_auto_without_results_says_so(self):
        with mock.patch.object(dl, "search_all", return_value=[]), \
             mock.patch.object(dl, "search", return_value=[]):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.resolve_item("nada de nada")
        message = str(ctx.exception)
        self.assertIn("nada de nada", message)
        self.assertIn("ninguna fuente", message)

    def test_auto_asks_framextv_once_per_term(self):
        """`search_all` y el resolver canónico comparten petición, no la repiten."""
        with mock.patch.object(dl, "search_all", return_value=[]), \
             mock.patch.object(dl, "search", return_value=[]) as tmdb_search:
            with self.assertRaises(dl.FrameXError):
                dl.resolve_item("rick y morty")
        self.assertEqual(tmdb_search.call_args_list, [mock.call("rick y morty")])

    def test_memo_does_not_leak_between_resolutions(self):
        """Cada resolución vuelve a preguntar: el memo dura una sola llamada."""
        with mock.patch.object(dl, "search_all", return_value=[]), \
             mock.patch.object(dl, "search", return_value=[]) as tmdb_search:
            for _ in range(2):
                with self.assertRaises(dl.FrameXError):
                    dl.resolve_item("rick y morty")
        self.assertEqual(tmdb_search.call_count, 2)

    def test_explicit_provider_stamps_the_source(self):
        item = dl.Item("p1", "The Matrix", "movie", "1999")
        with mock.patch.object(dl, "provider_search", return_value=[item]) as search:
            got, _candidates, _s, _e = dl.resolve_item("the matrix", provider="pelisflix")
        self.assertEqual(got.sources, ("pelisflix",))
        search.assert_called_once_with("the matrix", "pelisflix")

    def test_explicit_provider_keeps_existing_sources(self):
        item = dl.Item("p1", "The Matrix", "movie", "1999", None, ("pelisflix", "framextv"))
        with mock.patch.object(dl, "provider_search", return_value=[item]):
            got, _candidates, _s, _e = dl.resolve_item("the matrix", provider="pelisflix")
        self.assertEqual(got.sources, ("pelisflix", "framextv"))

    def test_explicit_provider_stamps_source_ids(self):
        item = dl.Item("p1", "The Matrix", "movie", "1999")
        with mock.patch.object(dl, "provider_search", return_value=[item]):
            got, _candidates, _s, _e = dl.resolve_item("the matrix", provider="pelisflix")
        self.assertEqual(got.source_ids, (("pelisflix", "p1"),))
        self.assertEqual(got.sources, ("pelisflix",))


class FramextvMemoTest(unittest.TestCase):
    """Una sola petición a frameXTV por término y resolución."""

    ITEM = dl.Item("603", "The Matrix", "movie", "1999")

    def test_search_all_and_the_variant_loop_share_one_request(self):
        calls = []

        def fake(term):
            calls.append(term)
            return [self.ITEM]

        with mock.patch.object(dl, "search", side_effect=fake), \
             mock.patch.object(dl, "enabled_sources", return_value=("framextv",)):
            dl.resolve_item("the matrix", provider="auto")
        self.assertEqual(calls, ["the matrix"])

    def test_the_canonical_resolver_replays_the_cached_empty(self):
        calls = []

        def fake(term):
            calls.append(term)
            return []

        with mock.patch.object(dl, "search", side_effect=fake), \
             mock.patch.object(dl, "enabled_sources", return_value=("framextv",)):
            with self.assertRaises(dl.FrameXError):
                dl.resolve_item("matrix", provider="auto")
        self.assertEqual(calls, ["matrix"])

    def test_each_resolution_asks_framextv_again(self):
        calls = []

        def fake(term):
            calls.append(term)
            return [self.ITEM]

        for _ in range(2):
            with mock.patch.object(dl, "search", side_effect=fake), \
                 mock.patch.object(dl, "enabled_sources", return_value=("framextv",)):
                dl.resolve_item("the matrix", provider="auto")
            self.assertEqual(calls, ["the matrix"])
            calls.clear()


class StreamFallbackTest(unittest.TestCase):
    """Descarga: se prueban las fuentes del item en orden hasta que una resuelva."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.item = dl.Item("p1", "The Matrix", "movie", "1999", None,
                            ("pelisflix", "seriesflix"))

    def test_second_source_resolves_when_the_first_fails(self):
        seen: list[str] = []

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            seen.append(provider)
            if provider == "pelisflix":
                raise dl.FrameXError("pelisflix sin fuente")
            return dl.Source("https://cdn/x.m3u8", "1080", "nupload", {"Referer": "r"}), []

        steps: list[dict] = []
        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            source, subs, used = dl.stream_with_fallback(
                self.item, None, None, "pelisflix", on_step=steps.append
            )
        self.assertEqual(seen, ["pelisflix", "seriesflix"])
        self.assertEqual(used, "seriesflix")
        self.assertEqual((source.server, source.headers, subs), ("nupload", {"Referer": "r"}, []))
        self.assertEqual([s.get("step") for s in steps], ["source_failed"])

    def test_all_sources_failing_gives_an_aggregated_error(self):
        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            raise dl.FrameXError(f"{provider} roto")

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.stream_with_fallback(self.item, None, None)
        message = str(ctx.exception)
        self.assertIn("pelisflix: pelisflix roto", message)
        self.assertIn("seriesflix: seriesflix roto", message)

    def test_item_without_sources_uses_the_provider(self):
        plain = dl.Item("603", "The Matrix", "movie", "1999")

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            return dl.Source(f"u-{provider}"), []

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            source, _subs, used = dl.stream_with_fallback(plain, None, None, "pelisflix")
        self.assertEqual((source.url, used), ("u-pelisflix", "pelisflix"))

    def test_download_item_surfaces_every_failed_source(self):
        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            raise dl.FrameXError(f"{provider} roto")

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            result = dl.download_item(
                self.item, "the matrix", None, None, root=self.root, track=False,
                provider="pelisflix",
            )
        self.assertFalse(result.ok)
        self.assertEqual(len(result.failures), 1)
        self.assertIn("pelisflix: pelisflix roto", result.failures[0])
        self.assertIn("seriesflix: seriesflix roto", result.failures[0])

    def test_download_item_uses_the_first_source_of_the_item(self):
        item = dl.Item("x", "Breaking Bad", "tv", "2008", None, ("seriesflix", "framextv"))
        with mock.patch.object(dl, "provider_seasons", return_value=[1]) as seasons, \
             mock.patch.object(dl, "provider_episodes", return_value=[dl.Episode(1, "Pilot")]), \
             mock.patch.object(dl, "_download_one", side_effect=dl.FrameXError("corte")):
            dl.download_item(item, "breaking bad", None, None, root=self.root, track=False)
        self.assertEqual(seasons.call_args.args[1], "seriesflix")


class StreamFallbackSourceIdsTest(unittest.TestCase):
    """El fallback pide cada fuente con **su** id, no con el de la primera."""

    def setUp(self):
        self.item = dl.Item(
            "rick-and-morty-b-kggq", "Rick and Morty", "tv", "2013",
            "https://img/x.jpg", ("pelisflix", "framextv"),
            (("pelisflix", "rick-and-morty-b-kggq"), ("framextv", "1396")),
        )

    def test_second_source_receives_its_own_id(self):
        seen: list[tuple] = []

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            seen.append((provider, item.id, item.title, item.type, item.year,
                         item.poster, item.sources))
            if provider == "pelisflix":
                raise dl.FrameXError("pelisflix sin fuente")
            return dl.Source("https://cdn/x.m3u8", "1080", "nupload"), []

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            source, subs, used = dl.stream_with_fallback(self.item, 1, 2)

        self.assertEqual(
            [(row[0], row[1]) for row in seen],
            [("pelisflix", "rick-and-morty-b-kggq"), ("framextv", "1396")],
        )
        # El resto de los campos viaja igual en el Item reconstruido.
        self.assertEqual(seen[1][2:], (
            "Rick and Morty", "tv", "2013", "https://img/x.jpg",
            ("pelisflix", "framextv"),
        ))
        self.assertEqual(used, "framextv")
        self.assertEqual((source.url, subs), ("https://cdn/x.m3u8", []))

    def test_season_and_episode_reach_every_source(self):
        seen: list[tuple] = []

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            seen.append((provider, item.id, season, episode))
            raise dl.FrameXError("sin fuente")

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            with self.assertRaises(dl.FrameXError):
                dl.stream_with_fallback(self.item, 3, 7)
        self.assertEqual(seen, [
            ("pelisflix", "rick-and-morty-b-kggq", 3, 7),
            ("framextv", "1396", 3, 7),
        ])

    def test_unordered_source_ids_are_tried_in_source_order(self):
        item = dl.Item(
            "603", "The Matrix", "movie", "1999", None, ("pelisflix", "framextv"),
            (("framextv", "603"), ("pelisflix", "the-matrix-b-x1")),
        )
        seen: list[tuple[str, str]] = []

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            seen.append((provider, item.id))
            raise dl.FrameXError("sin fuente")

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            with self.assertRaises(dl.FrameXError):
                dl.stream_with_fallback(item, None, None)
        self.assertEqual(seen, [("pelisflix", "the-matrix-b-x1"), ("framextv", "603")])

    def test_all_sources_failing_aggregates_each_reason(self):
        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            raise dl.FrameXError(f"{provider} roto ({item.id})")

        steps: list[dict] = []
        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.stream_with_fallback(self.item, 1, 2, on_step=steps.append)
        message = str(ctx.exception)
        self.assertIn("pelisflix: pelisflix roto (rick-and-morty-b-kggq)", message)
        self.assertIn("framextv: framextv roto (1396)", message)
        self.assertEqual([s.get("provider") for s in steps], ["pelisflix", "framextv"])

    def test_item_without_source_ids_keeps_previous_behaviour(self):
        plain = dl.Item("603", "The Matrix", "movie", "1999", None,
                        ("pelisflix", "framextv"))
        seen: list[tuple[str, str]] = []

        def fake_stream(item, season, episode, provider="framextv", on_step=None, deadline=None):
            seen.append((provider, item.id))
            return dl.Source(f"u-{provider}"), []

        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            source, _subs, used = dl.stream_with_fallback(plain, None, None)
        self.assertEqual(seen, [("pelisflix", "603")])
        self.assertEqual((source.url, used), ("u-pelisflix", "pelisflix"))


class CliAmbiguousTest(unittest.TestCase):
    def test_lists_numbered_options_and_exit_code_two(self):
        candidates = [
            dl.Item("1", "Harry Potter y la piedra filosofal", "movie", "2001"),
            dl.Item("2", "Harry Potter: Magos Pasteleros", "tv"),
        ]
        error = dl.AmbiguousQuery("harry potter", candidates)
        argv = ["framextv_dl.py", "harry potter", "--fuente", "pelisflix"]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(dl, "download_query", side_effect=error), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = dl.main()
        self.assertEqual(code, 2)
        text = out.getvalue()
        self.assertIn("1. Harry Potter y la piedra filosofal (2001) · película · pelisflix", text)
        self.assertIn("2. Harry Potter: Magos Pasteleros · serie · pelisflix", text)
        self.assertIn("Repetí con --pick N", text)

    def test_auto_labels_each_candidate_with_its_sources(self):
        candidates = [
            dl.Item("1", "Harry Potter y la piedra filosofal", "movie", "2001", None,
                    ("pelisflix", "seriesflix")),
            dl.Item("2", "Harry Potter: Magos Pasteleros", "tv", None, None, ("framextv",)),
        ]
        error = dl.AmbiguousQuery("harry potter", candidates)
        argv = ["framextv_dl.py", "harry potter"]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(dl, "download_query", side_effect=error), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = dl.main()
        self.assertEqual(code, 2)
        text = out.getvalue()
        self.assertIn("1. Harry Potter y la piedra filosofal (2001) · película · pelisflix, seriesflix", text)
        self.assertIn("2. Harry Potter: Magos Pasteleros · serie · framextv", text)


class PosterTest(unittest.TestCase):
    def test_item_poster_defaults_to_none(self):
        self.assertIsNone(dl.Item("1", "Foo", "movie").poster)

    def test_api_search_reads_poster(self):
        payload = {
            "results": [
                {
                    "id": "672",
                    "title": "Harry Potter and the Chamber of Secrets",
                    "type": "movie",
                    "year": "2002",
                    "poster": "https://image.tmdb.org/t/p/w500/x.jpg",
                }
            ]
        }
        with mock.patch.object(dl, "_api_call", return_value=payload):
            item = dl.search("harry potter")[0]
        self.assertEqual(item.poster, "https://image.tmdb.org/t/p/w500/x.jpg")

    def test_pelisflix_normalizes_protocol_relative_image(self):
        html = (
            '<li class="TPostMv"><a href="/pelicula/foo/">'
            '<div class="Image"><img class="imglazy" data-src="//cnddim.xyz/p.jpg"></div>'
            '<h2 class="Title">Foo</h2></a></li>'
        )
        self.assertEqual(pfx.parse_cards(html)[0].poster, "https://cnddim.xyz/p.jpg")

    def test_pelisflix_absolute_image_is_kept(self):
        html = (
            '<li class="TPostMv"><a href="/pelicula/foo/">'
            '<img data-src="https://cdn.example/p.jpg"><h2 class="Title">Foo</h2></a></li>'
        )
        self.assertEqual(pfx.parse_cards(html)[0].poster, "https://cdn.example/p.jpg")

    def test_card_without_image_has_no_poster(self):
        html = (
            '<li class="TPostMv"><a href="/pelicula/foo/">'
            '<h2 class="Title">Foo</h2></a></li>'
        )
        self.assertIsNone(pfx.parse_cards(html)[0].poster)
        self.assertIsNone(sfx.parse_cards(html.replace("/pelicula/", "/serie/"))[0].poster)

    def test_seriesflix_normalizes_protocol_relative_image(self):
        html = (
            '<li class="TPostMv"><a href="/serie/foo/">'
            '<div class="Image"><img class="imglazy" data-src="//s.seriesflixhd.pw/x.webp"></div>'
            '<h2 class="Title">Foo</h2></a></li>'
        )
        self.assertEqual(sfx.parse_cards(html)[0].poster, "https://s.seriesflixhd.pw/x.webp")




class SeasonQueryTest(unittest.TestCase):
    """Una consulta con temporada/episodio es de serie, nunca de película."""

    MOVIE = dl.Item("459468", "This Is Us", "movie", "2017")
    SERIES = dl.Item("67136", "This Is Us", "tv", "2016")

    def test_a_season_query_picks_the_series_over_an_exact_movie(self):
        with mock.patch.object(dl, "search_all", return_value=[self.MOVIE, self.SERIES]):
            item, candidates, season, episode = dl.resolve_item("this is us s3e3")
        self.assertEqual((item.type, item.year), ("tv", "2016"))
        self.assertEqual((season, episode), (3, 3))
        self.assertEqual([c.type for c in candidates], ["tv"])

    def test_a_season_query_ignores_a_movie_candidate_with_the_same_title(self):
        with mock.patch.object(dl, "search_all", return_value=[self.MOVIE, self.SERIES]):
            _item, candidates, _s, _e = dl.resolve_item("this is us s3e3")
        self.assertNotIn(self.MOVIE, candidates)

    def test_a_season_query_with_only_movies_says_what_is_wrong(self):
        with mock.patch.object(dl, "search_all", return_value=[self.MOVIE]):
            with self.assertRaises(dl.FrameXError) as ctx:
                dl.resolve_item("this is us s3e3")
        message = str(ctx.exception)
        self.assertIn("serie", message)
        self.assertIn("this is us", message.lower())

    def test_a_movie_query_without_season_is_untouched(self):
        with mock.patch.object(dl, "search_all", return_value=[self.MOVIE]):
            item, _c, season, episode = dl.resolve_item("this is us")
        self.assertEqual(item.type, "movie")
        self.assertEqual((season, episode), (None, None))




class AudioFallbackTest(unittest.TestCase):
    """Una fuente con doblaje no debe impedir que otra entregue la pista pedida."""

    ITEM = dl.Item("67136", "This Is Us", "tv", "2016")

    def test_a_dub_source_does_not_win_over_a_vo_source(self):
        dub = dl.Source("https://cdn/dub.m3u8", server="castellano")
        vo = dl.Source("https://cdn/vo.m3u8", server="vo")
        by_provider = {"pelisflix": dub, "framextv": vo}

        def fake_stream(item, season, episode, provider="framextv", on_step=None,
                        deadline=None):
            return by_provider[provider], []

        item = dl.Item("67136", "This Is Us", "tv", "2016",
                       sources=("pelisflix", "framextv"),
                       source_ids=(("pelisflix", "this-is-us-x"), ("framextv", "67136")))
        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            source, subs, used = dl.stream_with_fallback(
                item, 3, 3, audio="vo", consent=False
            )
        self.assertEqual((source.url, used, subs), ("https://cdn/vo.m3u8", "framextv", []))

    def test_when_no_source_has_the_track_the_first_is_returned_to_explain(self):
        dub = dl.Source("https://cdn/dub.m3u8", server="castellano")

        def fake_stream(item, season, episode, provider="framextv", on_step=None,
                        deadline=None):
            return dub, []

        item = dl.Item("67136", "This Is Us", "tv", "2016", sources=("pelisflix",))
        with mock.patch.object(dl, "provider_stream", side_effect=fake_stream):
            source, _subs, used = dl.stream_with_fallback(item, 3, 3, audio="vo")
        self.assertEqual((source.url, used), ("https://cdn/dub.m3u8", "pelisflix"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
