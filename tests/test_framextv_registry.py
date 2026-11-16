#!/usr/bin/env python3
"""Tests del registro SQLite y de la papelera (sin red)."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import framextv_dl as dl  # noqa: E402
import framextv_registry as reg  # noqa: E402


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.media = self.base / "Media"
        self.media.mkdir()
        self.conn = reg.connect(self.base / "test.db")
        self.movie = dl.Item("603", "The Matrix", "movie", "1999")
        self.show = dl.Item("1396", "Breaking Bad", "tv", "2008")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _register_movie(self):
        target = dl.movie_target(self.movie, self.media)
        rows = reg.register(
            self.conn, query="the matrix", source="cli", item=self.movie,
            targets=[{"target_path": str(target), "season": None, "episode": None}],
        )
        return target, rows

    def _register_season(self, episodes=(1, 2)):
        targets = [
            {"target_path": str(dl.episode_target(self.show, 2, e, f"Ep {e}", self.media)),
             "season": 2, "episode": e}
            for e in episodes
        ]
        return reg.register(self.conn, query="breaking bad s2", source="telegram",
                            item=self.show, targets=targets)

    def test_register_creates_queued_rows(self):
        _target, rows = self._register_movie()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "queued")
        self.assertEqual(rows[0]["title"], "The Matrix")

    def test_status_transitions_persist(self):
        target, _ = self._register_movie()
        reg.set_status(self.conn, target, "downloading")
        reg.set_progress(self.conn, target, 0.5, 1234)
        row = self.conn.execute("SELECT * FROM downloads WHERE target_path=?", (str(target),)).fetchone()
        self.assertEqual(row["status"], "downloading")
        self.assertAlmostEqual(row["progress"], 0.5)
        reg.set_status(self.conn, target, "ready", bytes=999, duration=60)
        row = self.conn.execute("SELECT * FROM downloads WHERE target_path=?", (str(target),)).fetchone()
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["bytes"], 999)
        self.assertAlmostEqual(row["progress"], 1.0)
        self.assertIsNotNone(row["finished_at"])

    def test_reregister_resets_to_queued(self):
        target, _ = self._register_movie()
        reg.set_status(self.conn, target, "ready", bytes=1)
        _target, rows = self._register_movie()
        self.assertEqual(rows[0]["status"], "queued")

    def test_find_exact_and_season(self):
        self._register_movie()
        self._register_season((1, 2, 3))
        self.assertEqual(len(reg.find(self.conn, "the matrix")), 1)
        self.assertEqual(len(reg.find(self.conn, "breaking bad")), 3)
        self.assertEqual(len(reg.find(self.conn, "breaking bad", season=2, episode=2)), 1)
        self.assertEqual(reg.find(self.conn, "no existe"), [])

    def test_find_ignores_accents_and_case(self):
        item = dl.Item("1", "Amélie", "movie", "2001")
        reg.register(self.conn, query="amelie", source="cli", item=item,
                     targets=[{"target_path": "/x/Amelie.mp4"}])
        self.assertEqual(len(reg.find(self.conn, "AMELIE")), 1)

    def test_history_newest_first(self):
        self._register_movie()
        self._register_season((1,))
        rows = reg.history(self.conn, 5)
        self.assertEqual(len(rows), 2)

    def test_cancel_pending_rows_marks_queued(self):
        _target, rows = self._register_movie()
        batch = rows[0]["batch_id"]
        self.assertEqual(reg.cancel_pending_rows(self.conn, batch), 1)
        status = self.conn.execute("SELECT status FROM downloads WHERE id=?", (rows[0]["id"],)).fetchone()[0]
        self.assertEqual(status, "cancelled")


class PendingTest(RegistryTest):
    def test_claim_once(self):
        self._register_movie()
        rows = reg.history(self.conn, 1)
        token = reg.create_pending(self.conn, 42, rows)
        pending, claimed, error = reg.claim_pending(self.conn, token, 42)
        self.assertIsNone(error)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(pending["status"], "processing")
        _p, _r, second = reg.claim_pending(self.conn, token, 42)
        self.assertEqual(second, "ya_procesado")

    def test_wrong_chat_cannot_claim(self):
        self._register_movie()
        token = reg.create_pending(self.conn, 42, reg.history(self.conn, 1))
        _p, _r, error = reg.claim_pending(self.conn, token, 999)
        self.assertEqual(error, "desconocido")

    def test_new_pending_replaces_previous(self):
        self._register_movie()
        rows = reg.history(self.conn, 1)
        first = reg.create_pending(self.conn, 42, rows)
        second = reg.create_pending(self.conn, 42, rows)
        self.assertNotEqual(first, second)
        status = self.conn.execute("SELECT status FROM pending_deletions WHERE token=?", (first,)).fetchone()[0]
        self.assertEqual(status, "replaced")


class SelectionTest(RegistryTest):
    CANDIDATES = [
        {"id": "1", "title": "Harry Potter y la piedra filosofal", "type": "movie",
         "year": "2001", "poster": "https://image.tmdb.org/t/p/w500/a.jpg"},
        {"id": "2", "title": "Harry Potter: Magos Pasteleros", "type": "tv",
         "year": None, "poster": None},
    ]

    def _create(self, chat_id=42, candidates=None):
        return reg.create_selection(
            self.conn, chat_id, "harry potter", "pelisflix", None, None,
            self.CANDIDATES if candidates is None else candidates,
        )

    def test_claim_once_returns_candidates(self):
        token = self._create()
        row, candidates, error = reg.claim_selection(self.conn, token, 42)
        self.assertIsNone(error)
        self.assertEqual(row["status"], "processing")
        self.assertEqual(row["query"], "harry potter")
        self.assertEqual(row["provider"], "pelisflix")
        self.assertEqual([c["id"] for c in candidates], ["1", "2"])
        self.assertEqual(candidates[0]["poster"], "https://image.tmdb.org/t/p/w500/a.jpg")

    def test_second_tap_is_rejected(self):
        token = self._create()
        reg.claim_selection(self.conn, token, 42)
        row, candidates, error = reg.claim_selection(self.conn, token, 42)
        self.assertIsNone(row)
        self.assertIsNone(candidates)
        self.assertEqual(error, "ya_procesado")

    def test_expired_token_cannot_be_claimed(self):
        token = self._create()
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
        self.conn.execute("UPDATE pending_selections SET expires_at=? WHERE token=?", (past, token))
        self.conn.commit()
        row, candidates, error = reg.claim_selection(self.conn, token, 42)
        self.assertIsNone(row)
        self.assertIsNone(candidates)
        self.assertEqual(error, "expirado")
        status = self.conn.execute(
            "SELECT status FROM pending_selections WHERE token=?", (token,)
        ).fetchone()[0]
        self.assertEqual(status, "expired")

    def test_expire_selections_marks_only_old_pending(self):
        token = self._create()
        self.assertEqual(reg.expire_selections(self.conn), 0)
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
        self.conn.execute("UPDATE pending_selections SET expires_at=? WHERE token=?", (past, token))
        self.conn.commit()
        self.assertEqual(reg.expire_selections(self.conn), 1)
        self.assertEqual(reg.expire_selections(self.conn), 0)

    def test_new_request_replaces_previous(self):
        first = self._create()
        second = self._create()
        self.assertNotEqual(first, second)
        status = self.conn.execute(
            "SELECT status FROM pending_selections WHERE token=?", (first,)
        ).fetchone()[0]
        self.assertEqual(status, "replaced")
        self.assertEqual(reg.claim_selection(self.conn, first, 42)[2], "ya_procesado")
        self.assertIsNone(reg.claim_selection(self.conn, second, 42)[2])

    def test_wrong_chat_cannot_claim(self):
        token = self._create()
        row, candidates, error = reg.claim_selection(self.conn, token, 999)
        self.assertIsNone(row)
        self.assertEqual(error, "desconocido")

    def test_set_selection_messages(self):
        token = self._create()
        reg.set_selection_messages(self.conn, token, [11, 12, 13])
        row, _candidates, error = reg.claim_selection(self.conn, token, 42)
        self.assertIsNone(error)
        self.assertEqual(row["message_ids"], [11, 12, 13])

    def test_get_selection_does_not_consume_the_token(self):
        token = self._create()
        reg.set_selection_messages(self.conn, token, [11])
        row, candidates, error = reg.get_selection(self.conn, token, 42)
        self.assertIsNone(error)
        self.assertEqual(row["query"], "harry potter")
        self.assertEqual(row["message_ids"], [11])
        self.assertEqual([c["id"] for c in candidates], ["1", "2"])
        self.assertEqual(self.conn.execute(
            "SELECT status FROM pending_selections WHERE token=?", (token,)
        ).fetchone()[0], "pending")
        self.assertIsNone(reg.claim_selection(self.conn, token, 42)[2])

    def test_get_selection_reports_unknown_expired_and_used(self):
        self.assertEqual(reg.get_selection(self.conn, "noexiste", 42)[2], "desconocido")
        token = self._create()
        self.assertEqual(reg.get_selection(self.conn, token, 999)[2], "desconocido")
        reg.claim_selection(self.conn, token, 42)
        self.assertEqual(reg.get_selection(self.conn, token, 42)[2], "ya_procesado")
        expired = self._create()
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
        self.conn.execute("UPDATE pending_selections SET expires_at=? WHERE token=?", (past, expired))
        self.conn.commit()
        self.assertEqual(reg.get_selection(self.conn, expired, 42)[2], "expirado")

    def test_cancel_selection_marks_cancelled_once(self):
        token = self._create()
        self.assertTrue(reg.cancel_selection(self.conn, token, 42))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM pending_selections WHERE token=?", (token,)
        ).fetchone()[0], "cancelled")
        self.assertFalse(reg.cancel_selection(self.conn, token, 42))
        self.assertEqual(reg.claim_selection(self.conn, token, 42)[2], "ya_procesado")

    def test_cancel_selection_rejects_other_chat_and_used_tokens(self):
        token = self._create()
        self.assertFalse(reg.cancel_selection(self.conn, token, 999))
        self.assertFalse(reg.cancel_selection(self.conn, "noexiste", 42))
        reg.claim_selection(self.conn, token, 42)
        self.assertFalse(reg.cancel_selection(self.conn, token, 42))

    def test_season_and_episode_are_kept(self):
        token = reg.create_selection(
            self.conn, 42, "breaking bad s3e2", "framextv", 3, 2, self.CANDIDATES
        )
        row, _candidates, error = reg.claim_selection(self.conn, token, 42)
        self.assertIsNone(error)
        self.assertEqual((row["season"], row["episode"]), (3, 2))

    def test_item_to_dict_serializes_item_and_passes_dicts(self):
        self.assertEqual(
            reg.item_to_dict(self.movie),
            {"id": "603", "title": "The Matrix", "type": "movie", "year": "1999", "poster": None},
        )
        self.assertEqual(reg.item_to_dict({"id": "9"}), {"id": "9"})

    def test_selection_accepts_item_objects(self):
        token = reg.create_selection(
            self.conn, 42, "the matrix", "framextv", None, None, [self.movie]
        )
        _row, candidates, error = reg.claim_selection(self.conn, token, 42)
        self.assertIsNone(error)
        self.assertEqual(candidates[0]["title"], "The Matrix")


class TrashTest(RegistryTest):
    def _fake_file(self, path: Path, size: int = 2048) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def test_moves_file_sidecar_and_prunes_dirs(self):
        target = self._fake_file(dl.movie_target(self.movie, self.media))
        sidecar = target.with_name(target.stem + ".es.srt")
        sidecar.write_text("1\n00:00:01,000 --> 00:00:02,000\nhola\n")

        result = reg.to_trash(self.media, [target])

        self.assertEqual(len(result["moved"]), 1)
        self.assertEqual(result["bytes"], 2048)
        self.assertEqual(result["sidecars"], 1)
        self.assertFalse(target.exists())
        self.assertFalse(sidecar.exists())
        self.assertFalse(target.parent.exists())  # carpeta vacía podada
        self.assertTrue(any(p.suffix == ".mp4" for p in result["trash"].rglob("*")))
        self.assertTrue(any(p.name.endswith(".es.srt") for p in result["trash"].rglob("*")))

    def test_moves_vtt_sidecar(self):
        target = self._fake_file(dl.movie_target(self.movie, self.media))
        sidecar = target.with_name(target.stem + ".es.vtt")
        sidecar.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhola\n")

        result = reg.to_trash(self.media, [target])

        self.assertFalse(sidecar.exists())
        self.assertEqual(result["sidecars"], 1)
        self.assertTrue(any(p.suffix == ".vtt" for p in result["trash"].rglob("*")))

    def test_orphan_subtitle_moved_when_video_missing(self):
        target = dl.movie_target(self.movie, self.media)
        sidecar = target.with_name(target.stem + ".es.srt")
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text("1\n00:00:01,000 --> 00:00:02,000\nhola\n")

        result = reg.to_trash(self.media, [target])

        self.assertIn(str(target), result["missing"])
        self.assertEqual(result["sidecars"], 1)
        self.assertFalse(sidecar.exists())
        self.assertTrue(any(p.name.endswith(".es.srt") for p in (self.media / reg.TRASH_DIR).rglob("*")))

    def test_missing_file_reported(self):
        result = reg.to_trash(self.media, [self.media / "no-existe.mp4"])
        self.assertEqual(result["missing"], [str(self.media / "no-existe.mp4")])
        self.assertEqual(result["bytes"], 0)

    def test_purge_removes_trash(self):
        target = self._fake_file(dl.movie_target(self.movie, self.media))
        reg.to_trash(self.media, [target])
        files, size = reg.purge_trash(self.media)
        self.assertEqual(files, 1)
        self.assertEqual(size, 2048)
        self.assertFalse((self.media / reg.TRASH_DIR).exists())

    def test_trash_usage(self):
        target = self._fake_file(dl.movie_target(self.movie, self.media))
        reg.to_trash(self.media, [target])
        files, size = reg.trash_usage(self.media)
        self.assertEqual((files, size), (1, 2048))


class ImportTest(RegistryTest):
    def test_imports_existing_library(self):
        movie = dl.movie_target(self.movie, self.media)
        episode = dl.episode_target(self.show, 2, 5, "Bag", self.media)
        for path in (movie, episode):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * 1024)

        count = reg.import_media(self.conn, self.media)
        self.assertEqual(count, 2)
        rows = {r["title"]: r for r in reg.history(self.conn, 10)}
        self.assertEqual(rows["Breaking Bad"]["season"], 2)
        self.assertEqual(rows["Breaking Bad"]["episode"], 5)
        self.assertEqual(rows["Breaking Bad"]["status"], "ready")
        self.assertEqual(rows["The Matrix"]["media_type"], "movie")

    def test_import_is_idempotent(self):
        movie = dl.movie_target(self.movie, self.media)
        movie.parent.mkdir(parents=True, exist_ok=True)
        movie.write_bytes(b"x" * 1024)
        reg.import_media(self.conn, self.media)
        self.assertEqual(reg.import_media(self.conn, self.media), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
