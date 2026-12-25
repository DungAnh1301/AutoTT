import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from config import settings
from ui import main_window, tab_render, tab_upload


class EmptyAccounts(QWidget):
    accounts_updated_signal = Signal()


class TestConfigPersistence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.upload_file = self.root / "upload_config.json"
        self.render_file = self.root / "render_config.json"
        for module in (settings, tab_render, tab_upload):
            self.enterContext(patch.object(module, "UPLOAD_CFG_FILE", self.upload_file))
            self.enterContext(patch.object(module, "OUTPUTS_DIR", self.root))
        self.enterContext(patch.object(settings, "RENDER_CFG_FILE", self.render_file))
        self.enterContext(patch.object(settings, "SETTINGS_FILE", self.root / "app_settings.json"))
        self.enterContext(patch.object(main_window, "TabAccounts", EmptyAccounts))
        self.enterContext(patch.object(main_window, "load_country_map", return_value={}))
        self.enterContext(patch.object(main_window.MainWindow, "refresh_footer_badges"))
        self.enterContext(patch.object(tab_render.db_manager, "get_active_accounts", return_value=[]))
        self.enterContext(patch.object(tab_upload.TabUpload, "scan_outputs"))
        self.enterContext(patch.object(tab_upload.TabUpload, "_refresh_status_badges"))
        self.enterContext(patch.object(tab_upload.v32_gpm, "set_hide_desktop2"))
        self.enterContext(patch.object(tab_upload.v32_vpn, "stop_all_proxies"))
        self.enterContext(patch("core.crash_logger.trace_log"))

    def window(self):
        window = main_window.MainWindow()
        self.addCleanup(window.deleteLater)
        return window

    def read_upload(self):
        return json.loads(self.upload_file.read_text(encoding="utf-8"))

    def test_save_button_writes_both_files_and_checks_contents(self):
        settings.save_upload_config({"schedule_days": 2, "turbo": False, "extra": 7})
        window = self.window()
        render = window._ensure_tab_mounted(2)
        self.assertFalse(self.render_file.exists())
        render.btn_save_config.click()
        self.assertRegex(render.lbl_save_status.text(), r"Đã lưu lúc \d{2}:\d{2}:\d{2}")
        self.assertTrue(self.render_file.is_file())
        self.assertFalse(self.read_upload()["turbo"])
        self.assertEqual(self.read_upload()["extra"], 7)
        settings.save_upload_config({"schedule_days": 1})
        with patch.object(settings, "safe_atomic_write_json", return_value="replace"):
            render.btn_save_config.click()
            self.assertIn("Lỗi lưu: Đăng", render.lbl_save_status.text())
            self.assertFalse(render.flush_settings())
        render.chk_mirror.setChecked(True)
        self.assertIn("Lỗi lưu: Đăng", render.lbl_save_status.text())
        render.btn_save_config.click()
        self.assertIn("Đã lưu", render.lbl_save_status.text())
        self.assertEqual(self.read_upload()["schedule_days"], 2)
        self.assertTrue(settings.load_render_config()["mirror"])
        window.close()

    def test_update_requires_verified_settings_even_when_ui_has_not_changed(self):
        window = self.window()
        render = window._ensure_tab_mounted(2)
        render.spin_up_days.setValue(0)
        self.assertIn("Đã lưu", render.lbl_save_status.text())
        with (
            patch.object(main_window, "apply_update_and_restart", return_value={"success": True}) as launch,
            patch.object(main_window, "QTimer"), patch.object(QMessageBox, "warning"),
        ):
            with patch.object(settings, "safe_atomic_write_json", side_effect=PermissionError("blocked")):
                window._begin_update_restart(None, {})
                launch.assert_not_called()
                self.assertIn("Lỗi lưu", render.lbl_save_status.text())
            window._begin_update_restart(None, {})
            launch.assert_called_once_with(None)
            self.assertTrue(self.render_file.is_file())
            self.assertEqual(self.read_upload()["schedule_days"], 0)
            self.assertIn("Đã lưu", render.lbl_save_status.text())
        window.close()

    def test_last_selected_days_survive_reopen_and_reach_worker(self):
        settings.save_upload_config({"schedule_days": 1, "turbo": False, "extra": "keep"})
        for days in (2, 0, 1, 10, 2):
            with self.subTest(days=days):
                window = self.window()
                window.switch_tab(2)
                render = window._tab_instances[2]
                render.spin_up_days.setValue(days)
                self.assertEqual(self.read_upload()["schedule_days"], days)
                self.assertTrue(window.close())
                reopened = self.window()
                reopened.switch_tab(3)
                reopened.switch_tab(2)
                upload = reopened._tab_instances[3]
                self.assertEqual(reopened._tab_instances[2].spin_up_days.value(), days)
                self.assertEqual(upload.get_upload_config_summary()["schedule_days"], days)
                self.assertFalse(upload.chk_turbo.isChecked())
                self.assertEqual(self.read_upload()["extra"], "keep")
                upload.all_folders = [{"name": "TEST-1", "path": str(self.root), "so_part": 6}]
                upload.is_running_batch = True
                with (
                    patch.object(tab_upload, "MercedesUploadWorker") as worker,
                    patch.object(tab_upload.v32_vpn, "load_country_map", return_value={}),
                    patch.object(upload, "render_page"),
                ):
                    upload._dispatch_workers()
                    self.assertEqual(worker.call_args.kwargs["schedule_days"], days)
                    worker.return_value.start.assert_called_once()
                upload.is_running_batch = False
                upload.workers.clear()
                reopened.close()

    def test_upload_changes_sync_both_ways_without_writes_on_load(self):
        settings.save_upload_config({"schedule_days": 1, "parallel": 4, "follow_gui": False})
        window = self.window()
        with patch.object(settings, "safe_atomic_write_json", wraps=settings.safe_atomic_write_json) as write:
            render = window._ensure_tab_mounted(2)
            upload = window._ensure_tab_mounted(3)
            upload.load_settings()
            write.assert_not_called()
            render.spin_up_days.setValue(2)
            self.assertEqual(write.call_count, 1)
            self.assertEqual(upload.spin_days.value(), 2)
            render.cbo_up_vpn.setCurrentIndex(1)
            self.assertEqual(upload.spin_parallel.value(), 4)
            upload.spin_days.setValue(0)
            self.assertEqual(render.spin_up_days.value(), 0)
            upload.chk_turbo.setChecked(False)
            folder = self.root / "Kho thử"
            folder.mkdir()
            with patch.object(tab_render.QFileDialog, "getExistingDirectory", return_value=str(folder)):
                render._browse_upload_outdir()
            self.assertEqual(upload.custom_outdir, str(folder))
            render.chk_up_hide_d2.setChecked(True)
            self.assertTrue(upload.chk_hide_desktop2.isChecked())
            self.assertFalse(upload.chk_follow_gui.isChecked())
            self.assertFalse(upload.chk_turbo.isChecked())
            saved = self.read_upload()
            self.assertEqual(saved["schedule_days"], 0)
            self.assertEqual(saved["custom_outdir"], str(folder))
            self.assertEqual(saved["parallel"], 4)
            write.reset_mock()
            window.close()
            write.assert_not_called()

    def test_render_controls_persist_without_starting_job(self):
        settings.save_render_config({"max_ready_backlog": 8, "custom_key": 37})
        window = self.window()
        render = window._ensure_tab_mounted(2)
        render.cbo_split_mode.setCurrentIndex(1)
        render.txt_split_count.setText("5~6")
        render.cbo_bg_style.setCurrentIndex(1)
        render.cbo_color.setCurrentIndex((render.cbo_color.currentIndex() + 1) % render.cbo_color.count())
        render.cbo_speed.setCurrentIndex(2)
        render.spin_zoom.setValue(1.25)
        render.chk_mirror.setChecked(True)
        render.chk_limiter.setChecked(False)
        render.chk_force_cpu.setChecked(True)
        render.chk_header.setChecked(False)
        render.chk_part_badge.setChecked(False)
        expected = render.collect_ui_cfg()
        self.assertEqual(settings.load_render_config()["split_count"], "5~6")
        window.close()
        reopened = self.window()
        restored = reopened._ensure_tab_mounted(2).collect_ui_cfg()
        self.assertEqual(restored, expected)
        self.assertEqual(restored["max_ready_backlog"], 8)
        self.assertEqual(restored["custom_key"], 37)
        self.assertEqual(restored["video_scale_x"], 125)
        self.assertEqual(restored["video_scale_y"], 125)
        reopened.close()

    def test_studio_accept_preserves_independent_scales_and_cancel_does_not_write(self):
        window = self.window()
        render = window._ensure_tab_mounted(2)
        with patch("ui.dialog_overlay_studio.OverlayPositionStudioDialog") as studio:
            studio.return_value.exec.return_value = QDialog.Rejected
            render._show_916_preview()
            self.assertFalse(self.render_file.exists())
            studio.return_value.exec.return_value = QDialog.Accepted
            overlay = {"video_scale_x": 135, "video_scale_y": 245, "video_x_pct": -0.2,
                       "header_bg_color": "#CC3300", "part_y_pct": 0.8, "part_fmt": "Tập "}
            studio.return_value.get_result_cfg.return_value = overlay
            render._show_916_preview()
        window.close()
        reopened = self.window()
        restored = reopened._ensure_tab_mounted(2).collect_ui_cfg()
        self.assertEqual(restored["blur_zoom_val"], 2.45)
        for key, value in overlay.items():
            self.assertEqual(restored[key], value)
        reopened.close()

    def test_restart_commits_unfinished_input_before_new_process(self):
        settings.save_upload_config({"schedule_days": 1})
        window = self.window()
        render = window._ensure_tab_mounted(2)
        render.spin_up_days.setKeyboardTracking(False)
        render.spin_up_days.lineEdit().setText("2")
        self.assertEqual(self.read_upload()["schedule_days"], 1)
        observed = []
        with (
            patch.dict(os.environ), patch.object(main_window, "QApplication"),
            patch.object(main_window, "QProcess") as process,
        ):
            process.startDetached.side_effect = lambda *args: observed.append(self.read_upload()["schedule_days"])
            window.restart_app()
        self.assertEqual(observed, [2])

    def test_failed_writes_do_not_propagate_or_close_silently_and_can_retry(self):
        settings.save_upload_config({"schedule_days": 1})
        window = self.window()
        render = window._ensure_tab_mounted(2)
        upload = window._ensure_tab_mounted(3)
        with (
            patch.object(settings, "safe_atomic_write_json", side_effect=PermissionError("denied")),
            patch.object(QMessageBox, "question", return_value=QMessageBox.No) as question,
            patch.object(QMessageBox, "warning"), patch.object(main_window, "QProcess") as process,
        ):
            render.spin_up_days.setValue(2)
            render.txt_split_count.setText("6~7")
            self.assertEqual(self.read_upload()["schedule_days"], 1)
            self.assertEqual(upload.spin_days.value(), 1)
            window.switch_tab(3)
            self.assertEqual(window.content_stack.currentWidget(), upload)
            with patch.object(tab_upload.v32_gpm, "set_tool_main_window") as prepare:
                upload.start_stage_1()
                prepare.assert_not_called()
            with (
                patch.object(tab_render.db_manager, "get_active_accounts", return_value=[{"id": 1, "gpm_note": "TEST-1"}]),
                patch.object(tab_render, "AutoTTPipelineWorker") as worker,
            ):
                render.reload_accounts()
                render.start_pipeline()
                worker.assert_not_called()
            window.restart_app()
            process.startDetached.assert_not_called()
            self.assertFalse(window.close())
            question.assert_called_once()
        self.assertTrue(window.close())
        self.assertEqual(self.read_upload()["schedule_days"], 2)
        self.assertEqual(settings.load_render_config()["split_count"], "6~7")
