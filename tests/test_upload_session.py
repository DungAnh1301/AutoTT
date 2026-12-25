import json
import os
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ui import tab_upload


class TestUploadCancellation(unittest.TestCase):
    def test_stop_during_wait_or_profile_open_never_starts_upload(self):
        from core.uploader import tiktok_studio

        for stage in ("wait", "open"):
            with (
                self.subTest(stage=stage),
                patch.object(tab_upload, "db_manager"),
                patch.object(tab_upload, "v32_vpn") as vpn,
                patch.object(tab_upload, "v32_gpm") as gpm,
                patch.object(tiktok_studio, "preflight_upload_progress", return_value=(True, "")),
                patch.object(tiktok_studio, "start_upload_process") as upload,
                patch.object(tab_upload.time, "sleep") as pause,
            ):
                worker = tab_upload.MercedesUploadWorker("DEMO", "offline", "demo", "offline")
                vpn.start_vpn_stage.return_value = (True, "")

                def open_profile(*args, **kwargs):
                    worker.stop()
                    return True, {"id": "demo", "port": 0}

                gpm.open_gpm_profile.side_effect = open_profile
                if stage == "wait":
                    pause.side_effect = lambda delay: worker.stop()
                worker.run()
                upload.assert_not_called()
                vpn.disconnect_vpn.assert_called_once()
                if stage == "wait":
                    gpm.open_gpm_profile.assert_not_called()
                else:
                    gpm.close_gpm_profile.assert_called_once()


class TestUploadSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.outputs = root / "outputs"
        self.outputs.mkdir()
        self.note = "US-1-1"
        self.account = {"id": 15, "gpm_note": self.note, "last_uploaded_date": date.today().isoformat()}
        self.db = self.enterContext(patch.object(tab_upload, "db_manager"))
        self.db.get_all_source_groups.return_value = []
        self.db.get_all_tiktok_accounts.return_value = [self.account]
        self.db.find_account_by_note.return_value = self.account
        self.db.get_render_session_done_ids.return_value = set()
        self.db.mark_render_folder_status.return_value = True
        self.db.mark_job_completed_by_folder.return_value = True
        self.db.auto_swap_low_views_account.return_value = {}
        self.worker = self.enterContext(patch.object(tab_upload, "MercedesUploadWorker"))
        self.worker.return_value.isRunning.return_value = False
        self.enterContext(patch.object(tab_upload, "OUTPUTS_DIR", self.outputs))
        self.enterContext(patch.object(tab_upload, "UPLOAD_CFG_FILE", root / "upload.json"))
        self.cleanup_thread = self.enterContext(patch.object(tab_upload, "threading")).Thread.return_value
        self.cleanup_thread.is_alive.return_value = False
        self.enterContext(patch.object(tab_upload, "_send_tele"))
        self.enterContext(patch.object(tab_upload, "v32_gpm"))
        self.enterContext(patch.object(tab_upload, "v32_vpn", load_country_map=Mock(return_value={})))
        self.enterContext(patch.object(tab_upload.TabUpload, "_refresh_status_badges"))
        self.enterContext(patch.object(tab_upload.TabUpload, "_get_gpm_api_url", return_value=""))
        self.enterContext(patch("core.crash_logger.trace_log"))
        self.tab = tab_upload.TabUpload()
        self.addCleanup(self.tab.deleteLater)
        self.addCleanup(self.drain)

    def drain(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if self.tab._scan_worker is None and not self.tab._producer_scan_pending:
                self.app.processEvents()
                if self.tab._scan_worker is None:
                    return
            time.sleep(0.005)
        self.fail("Quét kho không kết thúc")

    def folder(self, name, note=None):
        directory = self.outputs / (note or self.note) / name
        directory.mkdir(parents=True)
        (directory / "video.mp4").touch()
        return directory.resolve()

    def begin(self, session_id=9, retry=False):
        planned = dict(self.account, render_session_id=session_id, render_session_retry=retry)
        self.tab.set_producer_active(True, allowed_notes={self.note}, planned_accounts=[planned])

    def finish_worker(self, success, message):
        target = self.worker.call_args.kwargs["target_item"]
        with patch.object(tab_upload, "QTimer"):
            self.tab.on_worker_finished(success, message, 1, target)
        self.tab._dispatch_workers()

    def test_scope_waits_for_exact_folder_and_drains_after_render(self):
        chosen = self.folder("chosen")
        other = self.folder("newer")
        outside = self.folder("outside", "US-2-1")
        (chosen.parent / "NHAT_KY_DANG_VIDEO.txt").write_text(f"[{date.today()}] [OK]", encoding="utf-8")
        self.begin()
        self.tab.ensure_producer_upload()
        self.tab.notify_producer_channel_ready("US-2-1", str(outside))
        self.tab.notify_producer_channel_ready(self.note, str(outside))
        self.drain()
        self.worker.assert_not_called()
        self.assertEqual(len(self.tab.all_folders), 1)
        self.assertFalse(self.tab.all_folders[0]["done"])
        self.tab.notify_producer_channel_ready(self.note, str(chosen))
        self.tab.notify_producer_channel_ready(self.note, str(other))
        self.tab.set_producer_active(False)
        self.assertTrue(self.tab.session_busy)
        self.drain()
        self.assertEqual(self.worker.call_args.kwargs["folder_path"], str(chosen))
        self.db.mark_render_folder_status.assert_called_once_with(9, 15, str(chosen), "uploading")
        self.assertTrue(self.tab.session_busy)
        changed = []
        self.tab.session_changed_signal.connect(lambda: changed.append(self.tab.session_busy))
        uploaded = []
        self.tab.account_uploaded_signal.connect(uploaded.append)
        self.finish_worker(True, "OK")
        self.assertEqual(uploaded, [self.note])
        self.assertEqual(changed, [True, False])
        self.assertFalse(self.tab.session_busy)
        self.tab._check_cleanup()
        self.assertFalse(chosen.exists())
        self.assertTrue(other.exists())
        self.db.assert_has_calls([
            call.mark_render_folder_status(9, 15, str(chosen), "done"),
            call.mark_job_completed_by_folder(str(chosen), self.note),
        ])
        self.begin(10)
        self.tab.notify_producer_channel_ready(self.note, str(other))
        self.drain()
        self.assertEqual(self.worker.call_count, 2)
        self.db.mark_render_folder_status.assert_called_with(10, 15, str(other), "uploading")

    def test_done_in_session_overrides_ready_media_even_on_another_day(self):
        self.account["last_uploaded_date"] = "2001-01-01"
        self.db.get_render_session_done_ids.return_value = {15}
        folder = self.folder("already-posted")
        self.begin()
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        self.worker.assert_not_called()
        self.assertTrue(self.tab.all_folders[0]["done"])
        self.assertFalse(self.tab.session_busy)

    def test_rejected_claim_never_uploads_or_hangs(self):
        folder = self.folder("bad-claim")
        self.db.mark_render_folder_status.return_value = False
        self.begin()
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        self.worker.assert_not_called()
        self.db.mark_render_folder_status.assert_called_once_with(9, 15, str(folder), "uploading")
        self.assertFalse(self.tab.session_busy)

    def test_retry_uses_only_confirmed_folder_and_stops_at_new_error(self):
        folder = self.folder("retry")
        other = self.folder("unrelated")
        self.account["render_session_folder"] = str(folder)
        for marker in ("LOG_LOI_DANG.txt", "CAN_DANG_NHAP_LAI.txt", "MAT_GPM.txt"):
            (folder / marker).touch()
        self.begin()
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        self.worker.assert_not_called()
        self.begin(retry=True)
        self.tab.notify_producer_channel_ready(self.note, str(other))
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.drain()
        self.assertEqual(self.worker.call_args.kwargs["folder_path"], str(folder))
        self.finish_worker(False, "NEED_LOGIN")
        self.db.mark_render_folder_status.assert_called_with(9, 15, str(folder), "failed")
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        self.assertEqual(self.worker.call_count, 1)
        self.assertFalse(self.tab.session_busy)

    def test_retry_does_not_ignore_new_error_marker(self):
        folder = self.folder("marker")
        self.begin(retry=True)
        marker = folder / "LOG_LOI_DANG.txt"
        marker.touch()
        timestamp = time.time_ns() + 1_000_000_000
        os.utime(marker, ns=(timestamp, timestamp))
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        self.worker.assert_not_called()
        self.db.mark_render_folder_status.assert_called_once_with(9, 15, str(folder), "failed")

    def test_stop_cancels_pending_scan_and_late_notifications(self):
        folder = self.folder("stop")
        stopped = Mock()
        self.tab.session_stopped_signal.connect(stopped)
        self.begin()
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.stop_upload()
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        stopped.assert_called_once()
        self.worker.assert_not_called()
        self.assertFalse(self.tab.session_busy)

    def test_stop_blocks_rapid_restart_until_worker_and_cleanup_exit(self):
        folder = self.folder("stop-running")
        self.begin()
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.drain()
        self.worker.assert_called_once()
        self.worker.return_value.isRunning.return_value = True
        self.cleanup_thread.is_alive.return_value = True
        self.tab.stop_upload()
        self.assertTrue(self.tab.cleanup_busy)
        self.assertFalse(self.tab.btn_start.isEnabled())
        self.cleanup_thread.is_alive.return_value = False
        self.tab._check_cleanup()
        self.assertTrue(self.tab.cleanup_busy)
        self.tab.start_stage_1()
        self.worker.assert_called_once()
        self.worker.return_value.isRunning.return_value = False
        self.tab._check_cleanup()
        self.assertFalse(self.tab.cleanup_busy)
        self.assertTrue(self.tab.btn_start.isEnabled())

    def test_streaming_and_final_ready_share_one_worker(self):
        folder = self.folder("streaming")
        (folder / "video.mp4").unlink()
        (folder / "render_state.json").write_text(json.dumps({
            "status": "rendering", "expected_files": ["video.mp4"], "target_count": 1, "completed_count": 0,
        }), encoding="utf-8")
        self.begin()
        self.tab.notify_producer_channel_started(self.note, str(folder))
        self.drain()
        self.worker.assert_called_once()
        (folder / "video.mp4").touch()
        (folder / "render_state.json").write_text('{"status":"finished"}', encoding="utf-8")
        self.tab.notify_producer_channel_ready(self.note, str(folder))
        self.tab.set_producer_active(False)
        self.drain()
        self.worker.assert_called_once()
        self.finish_worker(True, "OK")
        self.assertFalse(self.tab.session_busy)
