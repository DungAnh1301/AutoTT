import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from data.render_sessions import RenderSessionsMixin


class TestRenderSessions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.open_store()

    def open_store(self):
        self.connection = sqlite3.connect(self.root / "sessions.db")
        self.addCleanup(self.connection.close)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS video_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER, state TEXT, output_folder TEXT
            )
        """)
        self.store = RenderSessionsMixin()
        self.store._write_lock = threading.RLock()
        self.store.get_connection = lambda: self.connection
        self.store._init_render_sessions(self.connection.cursor())

    def job(self, account_id, state, folder=""):
        with self.connection:
            return self.connection.execute(
                "INSERT INTO video_jobs (account_id, state, output_folder) VALUES (?, ?, ?)",
                (account_id, state, str(folder)),
            ).lastrowid

    def test_group_order_survives_restart_and_replacement_rejects_old_callbacks(self):
        self.assertIsNone(self.store.get_render_session("T1"))
        first = self.store.create_render_session("T1", [7, 4, 7, 9], True)
        second = self.store.create_render_session("", [7], False)
        self.assertTrue(self.store.set_render_session_status(first, 7, "done"))
        self.connection.close()
        self.open_store()
        session = self.store.get_render_session("T1")
        self.assertEqual(list(session["items"].items()), [(7, "done"), (4, "pending"), (9, "pending")])
        self.assertIs(session["auto_upload"], True)
        self.assertEqual(self.store.get_render_session("")["id"], second)
        self.assertIs(self.store.get_render_session("")["auto_upload"], False)
        current = self.store.create_render_session("T1", [7], True)
        self.assertNotEqual(current, first)
        self.assertFalse(self.store.set_render_session_status(first, 7, "done"))
        self.assertEqual(self.store.get_render_session_done_ids(first), set())
        self.assertEqual(self.store.get_render_session("T1")["items"], {7: "pending"})
        self.assertEqual(self.store.get_render_session("")["items"], {7: "pending"})

    def test_fast_upload_and_late_render_callbacks(self):
        session = self.store.create_render_session("T1", [1, 2], True)
        update = self.store.set_render_session_status
        self.assertFalse(update(session, 3, "done"))
        self.assertFalse(update(session, 1, "bogus"))
        self.assertTrue(update(session, 1, "running"))
        self.assertTrue(update(session, 1, "uploading"))
        self.assertFalse(update(session, 1, "ready"))
        self.assertFalse(update(session, 1, "running"))
        self.assertTrue(update(session, 1, "done"))
        self.assertTrue(update(session, 2, "done"))
        for status in ("running", "pending", "ready", "uploading", "failed"):
            self.assertFalse(update(session, 1, status))
        self.assertEqual(self.store.get_render_session_done_ids(session), {1, 2})

    def test_recovery_only_counts_the_bound_job_and_render_only_stops_at_ready(self):
        auto = self.store.create_render_session("T1", [1, 2], True)
        render = self.store.create_render_session("T2", [3], False)
        self.job(1, "COMPLETED", self.root / "previous")
        parts = self.root / "parts"
        current = self.job(1, "READY", parts)
        other = self.job(3, "READY", self.root / "other")
        self.assertFalse(self.store.bind_render_session_job(auto, 2, current))
        self.assertTrue(self.store.bind_render_session_job(auto, 1, current))
        self.assertTrue(self.store.bind_render_session_job(render, 3, other))
        self.assertEqual(self.store.get_render_session_done_ids(render), {3})
        self.assertEqual(self.store.get_render_session("T1")["items"], {1: "ready", 2: "pending"})
        self.assertEqual(self.store.get_render_session("T1")["folders"], {1: str(parts)})
        with self.connection:
            self.connection.execute("UPDATE video_jobs SET state = 'COMPLETED' WHERE id = ?", (current,))
        self.connection.close()
        self.open_store()
        self.assertEqual(self.store.get_render_session_done_ids(auto), {1})
        self.assertFalse(self.store.set_render_session_status(auto, 1, "failed"))

    def test_retry_after_failed_render_or_orphan_cleanup_can_bind_new_job(self):
        session = self.store.create_render_session("T1", [1], True)
        first = self.job(1, "FAILED", self.root / "partial")
        self.assertTrue(self.store.bind_render_session_job(session, 1, first))
        self.assertTrue(self.store.set_render_session_status(session, 1, "failed"))
        self.assertEqual(self.store.get_render_session("T1")["folders"], {})
        self.assertTrue(self.store.set_render_session_status(session, 1, "pending"))
        second = self.job(1, "RENDERING")
        self.assertTrue(self.store.bind_render_session_job(session, 1, second))
        third = self.job(1, "RESERVED")
        self.assertFalse(self.store.bind_render_session_job(session, 1, third))
        with self.connection:
            self.connection.execute("DELETE FROM video_jobs WHERE id = ?", (second,))
        self.assertTrue(self.store.bind_render_session_job(session, 1, third))

    def test_existing_folder_rejects_wrong_job_and_recovers_missed_upload(self):
        session = self.store.create_render_session("T1", [1], True)
        folder = self.root / "US-1-1" / "video"
        other = folder.parent / "video2"
        self.job(2, "READY", other)
        self.job(1, "COMPLETED", folder.parent / "old")
        current = self.job(1, "READY", folder)
        mark = self.store.mark_render_folder_status
        self.assertFalse(mark(session, 1, other, "ready"))
        self.assertFalse(mark(session, 1, folder.parent / "old", "ready"))
        self.assertTrue(mark(session, 1, folder, "ready"))
        self.assertFalse(mark(session, 1, folder.parent, "uploading"))
        self.assertFalse(mark(session, 1, other, "done"))
        with self.connection:
            self.connection.execute("UPDATE video_jobs SET state = 'COMPLETED' WHERE id = ?", (current,))
        self.assertEqual(self.store.get_render_session_done_ids(session), {1})

    def test_streaming_upload_failure_is_not_undone_by_late_ready(self):
        session = self.store.create_render_session("T1", [1], True)
        folder = self.root / "streaming"
        current = self.job(1, "RENDERING", folder)
        self.assertTrue(self.store.bind_render_session_job(session, 1, current))
        mark = self.store.mark_render_folder_status
        self.assertFalse(mark(session, 1, self.root / "other", "uploading"))
        self.assertTrue(mark(session, 1, folder, "uploading"))
        self.assertTrue(self.store.render_session_upload_matches(session, 1, folder))
        self.assertFalse(self.store.render_session_upload_matches(session, 1, self.root / "other"))
        self.assertFalse(self.store.render_session_upload_matches(session, 2, folder))
        self.assertTrue(mark(session, 1, folder, "failed"))
        self.assertFalse(self.store.render_session_upload_matches(session, 1, folder))
        with self.connection:
            self.connection.execute("UPDATE video_jobs SET state = 'READY' WHERE id = ?", (current,))
        self.assertFalse(mark(session, 1, folder, "ready"))
        self.assertEqual(self.store.get_render_session("T1")["items"], {1: "failed"})
        self.assertTrue(mark(session, 1, folder, "uploading"))
        self.assertTrue(mark(session, 1, folder, "done"))
        self.assertFalse(mark(session, 1, folder, "ready"))
        self.assertEqual(self.store.get_render_session_done_ids(session), {1})

    def test_upload_failure_keeps_exact_legacy_folder_across_retry(self):
        session = self.store.create_render_session("T1", [1], True)
        folder = self.root / "legacy"
        mark = self.store.mark_render_folder_status
        self.assertFalse(mark(session, 1, folder, "done"))
        for status in ("ready", "uploading", "failed"):
            self.assertTrue(mark(session, 1, folder, status))
        self.assertEqual(self.store.get_render_session("T1")["folders"], {1: str(folder)})
        self.assertTrue(self.store.set_render_session_status(session, 1, "pending"))
        self.assertFalse(self.store.bind_render_session_job(session, 1, self.job(1, "RESERVED")))
        self.assertFalse(mark(session, 1, self.root / "unrelated", "uploading"))
        self.assertTrue(mark(session, 1, folder, "uploading"))
        self.assertTrue(mark(session, 1, folder, "done"))
        self.assertFalse(mark(session, 1, folder, "ready"))
        self.assertEqual(self.store.get_render_session_done_ids(session), {1})
