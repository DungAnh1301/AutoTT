import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from config import settings
from core import pipeline_runner
from data.db_manager import DatabaseManager
from ui import main_window, tab_render, tab_upload


class TestPipelineSessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = DatabaseManager(self.root / "demo.db")
        self.addCleanup(self.database.release_owner_lock)
        for module in (pipeline_runner, tab_render):
            self.enterContext(patch.object(module, "db_manager", self.database))
            self.enterContext(patch.object(module, "OUTPUTS_DIR", self.root))
        for module in (settings, tab_render):
            self.enterContext(patch.object(module, "UPLOAD_CFG_FILE", self.root / "upload.json"))
        self.enterContext(patch.object(settings, "RENDER_CFG_FILE", self.root / "render.json"))
        self.enterContext(patch.object(settings, "SETTINGS_FILE", self.root / "settings.json"))
        self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.Yes))
        self.enterContext(patch.object(QMessageBox, "warning", side_effect=AssertionError("Unexpected warning")))
        self.enterContext(patch.object(QMessageBox, "information", side_effect=AssertionError("Unexpected dialog")))
        self.enterContext(patch.object(self.database, "is_account_uploaded_today", side_effect=AssertionError("Calendar gate")))
        self.accounts = []
        for index in range(1, 4):
            note = f"US-10-{index}"
            channel = self.database.upsert_youtube_channel(f"https://www.youtube.com/@sample{index}")
            account = self.database.add_tiktok_account(note, f"demo{index}", channel, gpm_note=note)
            self.accounts.append(account)
        self.database.create_render_group("T2")
        self.database.assign_render_group(self.accounts[2:], "T2")

    def tab(self):
        widget = tab_render.TabRender()
        self.addCleanup(widget.deleteLater)
        return widget

    @staticmethod
    def checked(widget):
        table = widget.tbl_accs
        return {table.item(row, 0).data(Qt.UserRole)["id"] for row in range(table.rowCount())
                if table.item(row, 0).checkState() == Qt.Checked}

    def test_group_selection_midnight_restart_retry_and_explicit_reset(self):
        first, second, third = self.accounts
        self.database.mark_account_uploaded_today("US-10-2")
        widget = self.tab()
        self.assertEqual(self.checked(widget), {first, second})
        combo = widget.cbo_group_filter
        combo.setCurrentIndex(combo.findData("T2"))
        self.assertEqual(self.checked(widget), {third})
        combo.setCurrentIndex(combo.findData(""))
        self.assertEqual(self.checked(widget), set(self.accounts))
        combo.setCurrentIndex(combo.findData("T1"))
        with patch.object(tab_render, "AutoTTPipelineWorker") as worker, patch.object(tab_render, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 12, 23, 30)
            worker.return_value.isRunning.return_value = False
            widget.start_pipeline()
            session_id = self.database.get_render_session("T1")["id"]
            planned = worker.call_args.kwargs["accounts"]
            self.assertEqual({entry["id"] for entry in planned}, {first, second})
            self.assertEqual({entry["render_session_id"] for entry in planned}, {session_id})
            self.database.set_render_session_status(session_id, first, "done")
            clock.now.return_value = datetime(2026, 12, 13, 0, 1)
            widget.reload_accounts()
            self.assertEqual(self.checked(widget), {second})
            widget._on_finished(1, 0, 0)
            widget.close()
            reopened = self.tab()
            self.assertTrue(reopened.btn_resume.isEnabled())
            self.assertFalse(reopened.btn_stream_run.isEnabled())
            reopened.resume_session()
            self.assertEqual([entry["id"] for entry in worker.call_args.kwargs["accounts"]], [second])
            self.database.set_render_session_status(session_id, second, "failed")
            reopened._on_finished(0, 1, 0)
            self.assertFalse(reopened.btn_resume.isEnabled())
            self.assertTrue(reopened.btn_retry.isEnabled())
            reopened.resume_session(retry=True)
            self.assertEqual([entry["id"] for entry in worker.call_args.kwargs["accounts"]], [second])
            self.database.set_render_session_status(session_id, second, "done")
            reopened._on_finished(1, 0, 0)
            reopened.start_pipeline()
            self.assertEqual(worker.call_count, 3)
            reopened.prepare_new_session()
            self.assertEqual(self.checked(reopened), {first, second})
            self.assertEqual(self.database.get_render_session("T1")["id"], session_id)
            reopened.start_pipeline(auto_upload=False)
            current = self.database.get_render_session("T1")
            self.assertNotEqual(current["id"], session_id)
            self.assertFalse(current["auto_upload"])

    def worker(self, auto_upload, session_id, *ids):
        accounts = [dict(self.database.get_tiktok_account(aid), render_session_id=session_id) for aid in ids]
        return pipeline_runner.AutoTTPipelineWorker(accounts, {"auto_upload_after_render": auto_upload, "prefetch_workers": 1})

    def test_filter_preserves_exclusions_and_moved_accounts_cannot_resume(self):
        first, second, third = self.accounts
        widget = self.tab()
        widget.txt_lot_filter.setText("US-10-1")
        widget._unselect_all()
        widget.txt_lot_filter.setText("US-10-2")
        widget.txt_lot_filter.clear()
        self.assertEqual(self.checked(widget), {second})
        session = self.database.create_render_session("T1", [first, second], True)
        self.database.set_render_session_status(session, second, "done")
        self.database.assign_render_group([first], "T2")
        self.database.assign_render_group([third], "T1")
        widget.reload_accounts()
        self.assertFalse(widget.btn_resume.isEnabled())
        self.assertIn("1 nick đã chuyển nhóm", widget.lbl_session.text())
        self.assertEqual(self.checked(widget), set())

    def test_existing_video_with_mismatched_manifest_never_reaches_upload(self):
        first, second, third = self.accounts
        folder = self.root / "US-10-1" / "original"
        folder.mkdir(parents=True)
        (folder / "part.mp4").write_bytes(b"video")
        for manifest in ({"account_id": second}, {"account_id": first, "account_note": "US-10-3"}, []):
            (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            session = self.database.create_render_session("T1", [first], True)
            worker = self.worker(True, session, first)
            ready = []
            worker.channel_ready_signal.connect(lambda note, path: ready.append(note))
            with patch.object(pipeline_runner.yt_harvester, "pick_and_reserve_video_for_account") as pick:
                worker.run()
                pick.assert_not_called()
            self.assertEqual(ready, [])
            self.assertEqual(self.database.get_render_session("T1")["items"], {first: "failed"})

    def test_terminal_accounts_do_not_block_backlog_when_files_remain(self):
        first, second, third = self.accounts
        session = self.database.create_render_session("T1", [first, second], True)
        worker = self.worker(True, session, first, second)
        worker.render_config["max_ready_backlog"] = 2
        for aid, status in ((first, "done"), (second, "failed")):
            note = self.database.get_tiktok_account(aid)["gpm_note"]
            folder = self.root / note / "ready"
            folder.mkdir(parents=True)
            (folder / "video.mp4").write_bytes(b"media")
            worker._announce_ready(aid, note, folder)
            self.assertTrue(self.database.mark_render_folder_status(session, aid, folder, status))
        with patch.object(pipeline_runner.shutil, "disk_usage") as disk, patch.object(pipeline_runner.time, "sleep", side_effect=AssertionError):
            disk.return_value.free = 100 * 1024 ** 3
            worker._wait_for_backpressure()
        self.assertFalse(worker._ready_folders)

    def test_ready_resume_only_uses_bound_folder_and_never_repeats_completed_nick(self):
        first, second, third = self.accounts
        session = self.database.create_render_session("T1", [first, second], True)
        self.database.set_render_session_status(session, first, "done")
        folder = self.root / "US-10-2" / "original"
        folder.mkdir(parents=True)
        (folder / "part.mp4").write_bytes(b"video")
        self.database.mark_render_folder_status(session, second, folder, "ready")
        self.database.mark_render_folder_status(session, second, folder, "uploading")
        worker = self.worker(True, session, first, second, second)
        for account in worker.accounts:
            if account["id"] == second:
                account["render_session_folder"] = str(folder)
        ready = []
        worker.channel_ready_signal.connect(lambda note, path: ready.append((note, path)))
        with patch.object(pipeline_runner.yt_harvester, "pick_and_reserve_video_for_account") as pick:
            worker.run()
            self.assertEqual(ready, [("US-10-2", str(folder))])
            self.database.mark_render_folder_status(session, second, folder, "done")
            self.assertEqual(self.database.get_render_session_done_ids(session), {first, second})
            worker.run()
            self.assertEqual(len(ready), 1)
            pick.assert_not_called()

    def test_real_window_pipeline_scanner_and_sqlite_complete_one_selected_nick(self):
        class EmptyAccounts(QWidget):
            accounts_updated_signal = Signal()

            def reload_all_data(self):
                pass

        def wait_until(condition):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.app.processEvents()
                if condition():
                    return
                time.sleep(0.01)
            self.fail(f"Quá thời gian chờ hàng đợi đăng: {self.database.get_render_session('T1')} "
                      f"{upload._producer_scan_pending=} {upload.session_busy=} {upload._session_folders=} "
                      f"{upload.all_folders=} {render.txt_log.toPlainText()}")

        first = self.accounts[0]
        note = "US-10-1"
        folder = self.root / note / "previous"
        folder.mkdir(parents=True)
        (folder / "sample.mp4").write_bytes(b"example")
        channel = self.database.get_tiktok_account(first)["youtube_channel_id"]
        self.database.mark_account_uploaded_today(note)
        job = self.database.reserve_video_job(first, note, channel, {"id": "previous"})
        self.database.update_video_job_state(job, "READY", output_folder=str(folder))
        self.assertEqual(self.database.get_recent_video_jobs(1)[0]["state"], "READY")
        self.enterContext(patch.object(main_window, "TabAccounts", EmptyAccounts))
        self.enterContext(patch.object(main_window, "load_country_map", return_value={}))
        self.enterContext(patch.object(main_window.MainWindow, "refresh_footer_badges"))
        self.enterContext(patch.object(tab_upload, "db_manager", self.database))
        self.enterContext(patch.object(tab_upload, "OUTPUTS_DIR", self.root))
        self.enterContext(patch.object(tab_upload, "UPLOAD_CFG_FILE", self.root / "upload.json"))
        self.enterContext(patch.object(tab_upload.TabUpload, "_refresh_status_badges"))
        self.enterContext(patch.object(tab_upload.TabUpload, "_get_gpm_api_url", return_value=""))
        self.enterContext(patch.object(tab_upload, "v32_gpm"))
        self.enterContext(patch.object(tab_upload, "v32_vpn")).load_country_map.return_value = {}
        self.enterContext(patch.object(tab_upload, "_send_tele"))
        self.enterContext(patch("core.crash_logger.trace_log"))
        pick = self.enterContext(patch.object(pipeline_runner.yt_harvester, "pick_and_reserve_video_for_account"))
        uploader = self.enterContext(patch.object(tab_upload, "MercedesUploadWorker"))
        uploader.return_value.isRunning.return_value = False
        window = main_window.MainWindow()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        window.switch_tab(2)
        render = window._tab_instances[2]
        render.txt_lot_filter.setText(note)
        render.spin_up_days.setValue(2)
        render.btn_stream_run.click()
        upload = window._tab_instances[3]
        wait_until(lambda: uploader.called and not render.worker.isRunning() and not upload._producer_scan_pending)
        pick.assert_not_called()
        uploader.assert_called_once()
        target = uploader.call_args.kwargs["target_item"]
        self.assertEqual(target["account_id"], first)
        self.assertEqual(uploader.call_args.kwargs["schedule_days"], 2)
        self.assertEqual(Path(target["path"]), folder)
        self.assertEqual(self.database.get_render_session("T1")["items"], {first: "uploading"})
        self.assertTrue(window._has_active_jobs())
        upload.on_worker_finished(True, "OK", 1, target)
        upload._dispatch_workers()
        wait_until(lambda: not window._has_active_jobs() and upload._scan_worker is None)
        self.assertEqual(self.database.get_recent_video_jobs(1)[0]["state"], "COMPLETED")
        window.close()
        reopened = self.tab()
        self.assertEqual(self.checked(reopened), set())
        self.assertEqual(self.database.get_render_session("T1")["items"], {first: "done"})
        self.assertFalse(reopened.btn_resume.isEnabled())
        self.assertTrue(reopened.btn_new.isEnabled())
        uploader.assert_called_once()

    def test_pipeline_binds_before_streaming_and_does_not_overwrite_fast_success(self):
        account_id = self.accounts[0]
        account = self.database.get_tiktok_account(account_id)
        note = account["gpm_note"]
        channel = account["youtube_channel_id"]
        for auto_upload in (True, False):
            session = self.database.create_render_session("T1", [account_id], auto_upload)
            video = f"video{session}"
            job = self.database.reserve_video_job(account_id, note, channel, {"id": video})
            pick = dict(success=True, job_id=job, account_id=account_id, account_note=note,
                        video_id=video, video_url="offline", title_original="sample")
            folder = self.root / note / video
            folder.mkdir(parents=True)
            events = []
            worker = self.worker(auto_upload, session, account_id, account_id)

            def render(**kwargs):
                kwargs["on_render_started"](str(folder))
                events.append(self.database.get_recent_video_jobs(1)[0]["output_folder"])
                if auto_upload:
                    events.append(self.database.mark_render_folder_status(session, account_id, folder, "uploading"))
                    events.append(self.database.mark_render_folder_status(session, account_id, folder, "done"))
                    self.database.update_video_job_state(job, "COMPLETED")
                return dict(success=True, output_folder=str(folder), parts=[], total_parts=1)

            with (
                patch.object(pipeline_runner.yt_harvester, "pick_and_reserve_video_for_account", return_value=pick) as harvest,
                patch.object(pipeline_runner, "prefetch_caption_async"),
                patch.object(pipeline_runner, "download_youtube_video", return_value={"success": True, "file_path": "fake"}),
                patch.object(pipeline_runner, "render_youtube_job", side_effect=render),
                patch.object(worker, "_wait_for_backpressure"),
            ):
                worker.run()
                harvest.assert_called_once()
                self.assertEqual(events, [str(folder), True, True] if auto_upload else [str(folder)])
                self.assertEqual(self.database.get_render_session_done_ids(session), {account_id})
                self.assertEqual(self.database.get_recent_video_jobs(1)[0]["state"], "COMPLETED" if auto_upload else "READY")
