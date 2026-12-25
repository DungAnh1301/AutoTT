import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.tiktok_metrics import TikTokMetricsCollector
from data.db_manager import DatabaseManager


class TestStudioViewWindows(unittest.TestCase):
    def setUp(self):
        self.collector = TikTokMetricsCollector()
        self.today = date(2026, 6, 15)

    def parse(self, history):
        return self.collector.parse_studio_insight_metrics({
            "ok": True,
            "today": self.today.isoformat(),
            "data": {"vv_history": history, "follower_num": {"value": "27"}},
        })

    def dated_history(self, days):
        return [
            {"date": (self.today - timedelta(days=offset)).isoformat(), "value": str(offset)}
            for offset in range(1, days + 1)
        ]

    def test_dated_history_uses_calendar_days_not_array_position(self):
        metrics = self.parse(self.dated_history(40))
        self.assertEqual(metrics["followers"], 27)
        self.assertEqual(metrics["views_30d"], sum(range(1, 31)))
        self.assertEqual(metrics["views_7d"], sum(range(1, 8)))

    def test_seven_complete_days_do_not_invent_a_thirty_day_total(self):
        metrics = self.parse(self.dated_history(7))
        self.assertIsNone(metrics["views_30d"])
        self.assertEqual(metrics["views_7d"], 28)

    def test_undated_windows_end_before_pending_days(self):
        history = [{"status": 0, "value": str(number)} for number in range(1, 58)]
        for pending in (1, 2):
            with self.subTest(pending=pending):
                metrics = self.parse(history + [{"status": 2}] * pending)
                self.assertEqual(metrics["views_30d"], sum(range(28, 58)))
                self.assertEqual(metrics["views_7d"], sum(range(51, 58)))

    def test_invalid_day_is_never_a_verified_zero(self):
        for invalid in ({"status": 2}, {"status": 0}, {"value": "--"}, {"value": -1}):
            with self.subTest(invalid=invalid):
                history = self.dated_history(30)
                history[2] = {"date": history[2]["date"], **invalid}
                metrics = self.parse(history)
                self.assertIsNone(metrics["views_30d"])
                self.assertIsNone(metrics["views_7d"])

    def test_incomplete_days_inside_or_after_the_window(self):
        history = [{"status": 0, "value": 1} for _ in range(40)]
        for invalid in ({"status": 2}, {"status": 1, "value": 0}, {"status": 0}):
            with self.subTest(invalid=invalid):
                metrics = self.parse(history[:-3] + [invalid] + history[-2:])
                self.assertIsNone(metrics["views_7d"])
                self.assertIsNone(metrics["views_30d"])
        metrics = self.parse(history + [{"status": 2}] * 3)
        self.assertIsNone(metrics["views_7d"])
        self.assertIsNone(metrics["views_30d"])
        history[-10] = {"status": 2}
        metrics = self.parse(history)
        self.assertEqual(metrics["views_7d"], 7)
        self.assertIsNone(metrics["views_30d"])


class TestAutoYoutubeSwap(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = DatabaseManager(Path(folder.name) / "auto-swap.db")
        self.addCleanup(self.database.release_owner_lock)
        settings = patch("data.db_manager.load_app_settings", return_value={"max_channel_cycles": 3})
        settings.start()
        self.addCleanup(settings.stop)
        self.original = self.channel("Original")
        self.account = self.add_account(1, self.original)

    def channel(self, name, country="US"):
        return self.database.upsert_youtube_channel(
            f"https://www.youtube.com/@{name}", name=name, country_code=country,
        )

    def add_account(self, number, source):
        note = f"US-{number}-1"
        return self.database.add_tiktok_account(
            note, f"uuid-{number}", gpm_note=note, youtube_channel_id=source, views_7d=321,
        )

    def configure(self, metric="30d", threshold=10000):
        self.assertEqual(self.database.configure_auto_youtube_swap([self.account], metric, threshold), 1)

    def evaluate(self, **metrics):
        if metrics:
            self.assertTrue(self.database.update_account_metrics(self.account, **metrics))
        return self.database.auto_swap_low_views_account(self.account)

    def row(self):
        return self.database.get_tiktok_account(self.account)

    def test_legacy_schema_migrates_without_relabeling_thirty_day_views(self):
        with self.database.get_connection() as connection:
            for column in ("studio_views_7d", "studio_views_7d_checked_at", "auto_swap_metric", "auto_swap_threshold"):
                connection.execute(f"ALTER TABLE tiktok_accounts DROP COLUMN {column}")
        self.database.init_db()
        self.database.init_db()
        row = self.row()
        self.assertEqual(row["views_7d"], 321)
        self.assertFalse(row["studio_views_7d_checked_at"])
        self.assertFalse(row["auto_swap_metric"])
        self.assertFalse(row["auto_swap_threshold"])

    def test_shared_config_only_affects_selected_accounts_and_can_be_disabled(self):
        second = self.add_account(2, self.channel("Second"))
        third = self.add_account(3, self.channel("Third"))
        self.channel("Reserve")
        self.assertEqual(self.database.configure_auto_youtube_swap([self.account, second], "7d", 800), 2)
        self.database.init_db()
        for account_id in (self.account, second):
            account = self.database.get_tiktok_account(account_id)
            self.assertEqual((account["auto_swap_metric"], account["auto_swap_threshold"]), ("7d", 800))
        self.assertFalse(self.database.get_tiktok_account(third)["auto_swap_metric"])
        self.configure("", 0)
        self.assertFalse(self.evaluate(studio_views_7d=0)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], self.original)
        self.assertEqual(self.database.get_tiktok_account(second)["auto_swap_metric"], "7d")

    def test_thirty_days_requires_verified_value_strictly_below_threshold(self):
        reserve = self.channel("Reserve")
        self.configure()
        for metrics in ({}, {"followers": 19}, {"views_7d": 0}, {"views_30d": 10001}, {"views_30d": 10000, "studio_views_7d": 0}):
            with self.subTest(metrics=metrics):
                self.assertFalse(self.evaluate(**metrics)["success"])
                self.assertEqual(self.row()["youtube_channel_id"], self.original)
        self.assertTrue(self.evaluate(views_30d=9999)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)

    def test_seven_days_uses_only_fresh_studio_value_and_never_swaps_twice(self):
        self.channel("ReserveOne")
        self.channel("ReserveTwo")
        self.database.update_account_metrics(self.account, studio_views_7d=12)
        self.configure("7d", 800)
        self.assertFalse(self.evaluate()["success"])
        self.assertFalse(self.evaluate(views_30d=31)["success"])
        self.assertFalse(self.evaluate(views_30d=13000, studio_views_7d=800)["success"])
        self.assertTrue(self.evaluate(studio_views_7d=0)["success"])
        self.assertFalse(self.evaluate()["success"])
        row = self.row()
        self.assertEqual(row["views_7d"], 13000)
        self.assertEqual(row["studio_views_7d"], 0)
        self.assertTrue(row["studio_views_7d_checked_at"])
        self.assertEqual(row["source_change_count"], 1)

    def test_no_foreign_exhausted_assigned_or_previously_used_source(self):
        self.channel("France", "FR")
        self.add_account(2, self.channel("Occupied"))
        self.database.update_youtube_channel(self.channel("Exhausted"), is_exhausted=1)
        self.database.update_youtube_channel(self.channel("Discarded"), pool_status="discarded")
        self.database.update_youtube_channel(self.channel("AtLimit"), cycle_count=3)
        self.database.assign_youtube_channel_to_account(self.account, self.channel("PreviouslyUsed"))
        self.database.assign_youtube_channel_to_account(self.account, self.original)
        self.configure()
        self.assertFalse(self.evaluate(views_30d=12)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], self.original)
        reserve = self.channel("Eligible")
        self.assertTrue(self.evaluate(views_30d=11)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)
        self.assertFalse(self.evaluate(views_30d=10)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)
        self.assertEqual(self.row()["gpm_note"], "US-1-1")

    def test_waits_through_render_and_upload_then_consumes_pending_scan_once(self):
        reserve = self.channel("Reserve")
        self.configure()
        job = self.database.reserve_video_job(self.account, "US-1-1", self.original, {"video_id": "sample"})
        self.database.update_account_metrics(self.account, views_30d=0)
        for state in ("RESERVED", "DOWNLOADING", "RENDERING", "READY", "UPLOADING"):
            with self.subTest(state=state):
                self.database.update_video_job_state(job, state)
                result = self.evaluate()
                self.assertFalse(result["success"])
                self.assertTrue(result["deferred"])
                self.assertEqual(self.row()["youtube_channel_id"], self.original)
        self.database.update_video_job_state(job, "COMPLETED")
        self.assertTrue(self.evaluate()["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)
        self.assertFalse(self.evaluate()["success"])

    def test_reconfiguration_or_manual_swap_cancels_old_scan(self):
        reserve = self.channel("Reserve")
        self.channel("OtherReserve")
        self.configure()
        self.database.update_account_metrics(self.account, views_30d=0)
        self.configure("30d", 5000)
        self.assertFalse(self.evaluate()["success"])
        self.database.update_account_metrics(self.account, views_30d=0)
        self.database.assign_youtube_channel_to_account(self.account, reserve)
        self.assertFalse(self.evaluate()["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)

    def test_late_render_reservation_cannot_claim_a_previous_source(self):
        reserve = self.channel("NewSource")
        self.configure()
        self.assertTrue(self.evaluate(views_30d=1)["success"])
        self.channel("AnotherReserve")
        swap = self.database.swap_account_to_reserve_channel(
            self.account, reason="channel_exhausted", expected_source_id=self.original,
        )
        self.assertFalse(swap["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)
        with self.assertRaisesRegex(ValueError, "nguồn cũ"):
            self.database.reserve_video_job(self.account, "US-1-1", self.original, {"video_id": "stale"})
        self.assertFalse(self.database.get_recent_video_jobs())
        self.assertTrue(self.database.reserve_video_job(self.account, "US-1-1", reserve, {"video_id": "current"}))

    def test_partial_scan_does_not_refresh_or_override_pending_thirty_days(self):
        self.channel("Reserve")
        self.configure()
        self.database.update_account_metrics(self.account, views_30d=9999)
        pending = self.row()["auto_swap_pending_at"]
        self.assertTrue(pending)
        self.database.update_account_metrics(self.account, studio_views_7d=1)
        self.assertEqual(self.row()["auto_swap_pending_at"], pending)
        self.assertFalse(self.evaluate(views_30d=10000)["success"])
        self.assertFalse(self.row()["auto_swap_pending_at"])
        self.database.update_account_metrics(self.account, views_30d=1)
        self.assertFalse(self.evaluate(views_7d=0)["success"])
        self.assertFalse(self.row()["auto_swap_pending_at"])

    def test_guard_configuration_status_and_stale_source(self):
        self.channel("Reserve")
        for metric, threshold in (("3d", 12), ("7d", 0), ("30d", -1), ("30d", 0.5)):
            with self.assertRaises(ValueError):
                self.database.configure_auto_youtube_swap([self.account], metric, threshold)
        self.configure()
        for status in ("paused", "graduated", "soaking", "expired"):
            self.database.update_tiktok_account(self.account, status=status)
            self.assertFalse(self.evaluate(views_30d=1)["success"])
        self.database.update_tiktok_account(self.account, status="running")
        self.assertFalse(self.evaluate(views_30d=2, expected_source_id=self.original + 1)["success"])
        self.assertFalse(self.evaluate(views_30d=2, followers=10000)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], self.original)

    def test_pending_survives_midnight_but_expires_and_daily_limit_prevents_repeat(self):
        self.channel("ReserveOne")
        self.channel("ReserveTwo")
        self.configure()
        with patch("data.db_manager.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 6, 12, 23, 59)
            self.database.update_account_metrics(self.account, views_30d=0)
            clock.now.return_value = datetime(2026, 6, 13, 0, 1)
            self.assertTrue(self.evaluate()["success"])
            self.assertFalse(self.evaluate(views_30d=1)["success"])
            clock.now.return_value = datetime(2026, 6, 14, 0, 1)
            self.database.update_account_metrics(self.account, views_30d=2)
            clock.now.return_value = datetime(2026, 6, 15, 0, 2)
            self.assertFalse(self.evaluate()["success"])
            self.assertTrue(self.evaluate(views_30d=3)["success"])

    def test_scan_then_background_upload_completion_changes_only_next_source(self):
        from core.uploader import cookie_metrics
        from ui import tab_upload

        self.configure("7d", 8)
        reserve = self.channel("Reserve")
        note = self.row()["gpm_note"]
        folder = Path(self.database.db_path).parent / "outputs" / note / "rendered"
        folder.mkdir(parents=True)
        job = self.database.reserve_video_job(self.account, note, self.original, {"video_id": "sample"})
        self.database.update_video_job_state(job, "READY", output_folder=str(folder))
        driver = Mock()
        history = [{"value": 1000}] * 23 + [{"value": 1}] * 7
        driver.execute_script.side_effect = [None, {"ok": True, "data": {"vv_history": history}}]
        with patch.object(cookie_metrics, "db_manager", self.database):
            scan = cookie_metrics.UploadInsights(note, Mock())
            scan.start(driver)
            scan.poll(driver)
        self.assertTrue(scan.saved)
        self.assertEqual(self.row()["views_30d"], 23007)
        self.assertEqual(self.row()["studio_views_7d"], 7)
        self.assertEqual(self.row()["youtube_channel_id"], self.original)
        item = {"name": note, "path": str(folder), "so_part": 1, "in_progress": True}
        tab = Mock(workers={}, active_regions={}, all_folders=[item], _batch_done_count=0,
                   is_running_batch=False, custom_outdir=str(folder.parent.parent))
        tab._get_batch_total_channels.return_value = 1
        with (
            patch.object(tab_upload, "db_manager", self.database),
            patch.object(tab_upload, "_send_tele"),
            patch.object(tab_upload.v32_vpn, "get_current_vpn_tele_status", return_value=""),
        ):
            tab_upload.TabUpload.on_worker_finished(tab, True, "Đăng xong", 1, item)
        self.assertEqual(self.row()["youtube_channel_id"], reserve)
        self.assertEqual(item["studio_views_7d"], 7)
        completed = self.database.get_recent_video_jobs()[0]
        self.assertEqual((completed["state"], completed["youtube_channel_id"]), ("COMPLETED", self.original))
        tab.account_uploaded_signal.emit.assert_called_once_with(note)

    def test_weekly_background_scan_survives_monthly_fallback_across_midnight(self):
        from core.tiktok_metrics import tiktok_metrics_collector
        from core.uploader import cookie_metrics, tiktok_studio

        self.configure("7d", 8)
        reserve = self.channel("Reserve")
        note = self.row()["gpm_note"]
        job = self.database.reserve_video_job(self.account, note, self.original, {"video_id": "sample"})
        self.database.update_video_job_state(job, "UPLOADING")
        driver = Mock()
        driver.execute_script.side_effect = [None, {"ok": True, "data": {"vv_history": [{"value": 1}] * 7}}]
        with (
            patch("data.db_manager.datetime", wraps=datetime) as clock,
            patch.object(cookie_metrics, "db_manager", self.database),
            patch.object(cookie_metrics, "extract_tiktok_url_from_driver", return_value=""),
            patch.object(cookie_metrics.time, "sleep"),
            patch.object(tiktok_metrics_collector, "scrape_metrics_from_driver", return_value={
                "status": "ready", "views_30d": 25000, "views_30d_verified": True,
            }) as fallback,
        ):
            clock.now.return_value = datetime(2026, 6, 12, 23, 59)
            scan = cookie_metrics.UploadInsights(note, Mock())
            scan.start(driver)
            scan.poll(driver)
            pending = self.row()["auto_swap_pending_at"]
            self.assertEqual(pending, "2026-06-12T23:59:00")
            clock.now.return_value = datetime(2026, 6, 13, 0, 1)
            self.assertTrue(tiktok_studio._finish_successful_upload(note, driver, Mock(), scan))
            fallback.assert_called_once_with(driver)
            row = self.row()
            self.assertEqual((row["views_30d"], row["studio_views_7d"]), (25000, 7))
            self.assertEqual(row["studio_views_7d_checked_at"], pending)
            self.assertEqual(row["auto_swap_pending_at"], pending)
            self.assertTrue(self.evaluate()["deferred"])
            self.database.mark_account_uploaded_today(note)
            self.assertTrue(self.evaluate()["success"])
            self.assertEqual(self.row()["youtube_channel_id"], reserve)
            self.assertEqual(self.row()["auto_swap_last_day"], "2026-06-13")

    def test_partial_http_scan_falls_back_for_thirty_days_before_swap(self):
        from core import tiktok_metrics

        self.configure()
        reserve = self.channel("Reserve")
        self.database.update_tiktok_account(self.account, tiktok_url="https://www.tiktok.com/@sample", cookies="test")
        collector = TikTokMetricsCollector()
        with (
            patch.object(tiktok_metrics, "db_manager", self.database),
            patch("core.vpn_manager.detect_account_country", return_value="VN"),
            patch.object(collector, "_cookie_has_session", return_value=True),
            patch.object(collector, "_sync_account_fast_embed", return_value={}),
            patch.object(collector, "fetch_insight_direct_http", return_value={
                "ok": True, "views_30d": None, "studio_views_7d": 7, "followers": 30,
            }),
            patch.object(collector.gpm, "start_profile", return_value={
                "success": True, "remote_debugging_address": "mock",
            }) as launch,
            patch.object(collector.gpm, "connect_selenium_cdp"),
            patch.object(collector, "scrape_metrics_from_driver", side_effect=[
                {"status": "ready", "views_30d_verified": False, "views_30d": 0, "followers": 30},
                {"status": "ready", "views_30d_verified": True, "views_30d": 9999, "followers": 30},
            ]),
        ):
            collector.sync_account(self.account, "uuid-1")
            launch.assert_called_once_with("uuid-1")
            self.assertEqual(self.row()["youtube_channel_id"], self.original)
            self.assertIsNone(self.row()["views_30d"])
            self.assertEqual(self.row()["studio_views_7d"], 7)
            result = collector.sync_account(self.account, "uuid-1")
        self.assertTrue(result["auto_swap"]["success"])
        self.assertEqual(result["studio_views_7d"], 7)
        self.assertEqual(self.row()["views_30d"], 9999)
        self.assertEqual(self.row()["youtube_channel_id"], reserve)

    def test_fallback_cannot_swap_a_source_changed_manually_during_upload(self):
        from core.tiktok_metrics import tiktok_metrics_collector
        from core.uploader import cookie_metrics, tiktok_studio

        self.configure()
        manual = self.channel("Manual")
        self.channel("OtherReserve")
        note = self.row()["gpm_note"]
        driver = Mock()
        with (
            patch.object(cookie_metrics, "db_manager", self.database),
            patch.object(cookie_metrics, "extract_tiktok_url_from_driver", return_value=""),
            patch.object(cookie_metrics.time, "sleep"),
            patch.object(tiktok_metrics_collector, "scrape_metrics_from_driver", return_value={
                "status": "ready", "views_30d": 3, "views_30d_verified": True,
            }),
        ):
            scan = cookie_metrics.UploadInsights(note, Mock())
            scan.start(driver)
            self.database.assign_youtube_channel_to_account(self.account, manual)
            self.assertTrue(tiktok_studio._finish_successful_upload(note, driver, Mock(), scan))
        self.assertEqual(self.row()["views_30d"], 3)
        self.assertFalse(self.evaluate()["success"])
        self.assertEqual(self.row()["youtube_channel_id"], manual)

    def test_scan_checked_accounts_without_including_other_configured_accounts(self):
        from ui import tab_accounts

        other = self.add_account(2, self.channel("Other"))
        self.database.configure_auto_youtube_swap([self.account, other], "30d", 10000)
        for account_id in (self.account, other):
            self.database.update_tiktok_account(account_id, tiktok_url=f"https://www.tiktok.com/@sample{account_id}")
        tab = Mock(sync_worker=None)
        tab._get_checked_accounts.return_value = [self.row()]
        with (
            patch.object(tab_accounts, "db_manager", self.database),
            patch.object(tab_accounts, "SyncMetricsWorker") as worker,
        ):
            tab_accounts.TabAccounts.on_sync_metrics(tab)
            self.assertEqual([row["id"] for row in worker.call_args.args[0]], [self.account])
            tab.sync_worker = None
            tab._get_checked_accounts.return_value = []
            tab_accounts.TabAccounts.on_sync_metrics(tab)
            self.assertEqual({row["id"] for row in worker.call_args.args[0]}, {self.account, other})

    def test_manual_scan_uses_only_verified_period_and_keeps_legacy_total(self):
        from core import tiktok_metrics

        reserve = self.channel("Reserve")
        self.configure("7d", 500)
        self.database.update_tiktok_account(self.account, tiktok_url="https://www.tiktok.com/@sample", cookies="test")
        collector = TikTokMetricsCollector()
        with (
            patch.object(tiktok_metrics, "db_manager", self.database),
            patch("core.vpn_manager.detect_account_country", return_value="VN"),
            patch.object(collector, "_cookie_has_session", return_value=True),
            patch.object(collector, "_sync_account_fast_embed", return_value={}),
            patch.object(collector, "fetch_insight_direct_http", return_value={
                "ok": True, "views_30d": None, "studio_views_7d": 499, "followers": 30,
            }),
            patch.object(collector.gpm, "start_profile") as launch,
        ):
            result = collector.sync_account(self.account, "uuid-1")
        launch.assert_not_called()
        self.assertTrue(result["auto_swap"]["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)
        self.assertEqual(self.row()["views_7d"], 321)
        self.assertIsNone(self.row()["views_30d"])
        self.assertEqual(self.row()["studio_views_7d"], 499)

    def test_both_periods_require_a_user_supplied_threshold_and_restore_it(self):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from ui.dialog_auto_youtube_swap import AutoYouTubeSwapDialog

        app = QApplication.instance() or QApplication([])
        for metric, threshold in (("30d", 23456), ("7d", 765)):
            with self.subTest(metric=metric):
                dialog = AutoYouTubeSwapDialog(2)
                dialog.chk_enabled.setChecked(True)
                dialog.cbo_metric.setCurrentIndex(dialog.cbo_metric.findData(metric))
                self.assertEqual(dialog.txt_threshold.text(), "")
                self.assertFalse(dialog.btn_apply.isEnabled())
                QTest.keyClicks(dialog.txt_threshold, str(threshold))
                self.assertTrue(dialog.btn_apply.isEnabled())
                self.assertEqual(dialog.settings(), (metric, threshold))
                self.configure(*dialog.settings())
                row = self.row()
                reopened = AutoYouTubeSwapDialog(1, metric=row["auto_swap_metric"], threshold=row["auto_swap_threshold"])
                self.assertEqual(reopened.settings(), (metric, threshold))
                reopened.txt_threshold.clear()
                self.assertFalse(reopened.btn_apply.isEnabled())
                reopened.txt_threshold.setText("0")
                self.assertFalse(reopened.btn_apply.isEnabled())
                reopened.chk_enabled.setChecked(False)
                self.assertTrue(reopened.btn_apply.isEnabled())
                self.assertEqual(reopened.settings(), ("", 0))
                dialog.deleteLater()
                reopened.deleteLater()
                app.processEvents()

    def test_user_threshold_controls_thirty_day_swap_above_ten_thousand(self):
        reserve = self.channel("Reserve")
        self.configure("30d", 23456)
        self.assertFalse(self.evaluate(views_30d=23456)["success"])
        self.assertTrue(self.evaluate(views_30d=23455)["success"])
        self.assertEqual(self.row()["youtube_channel_id"], reserve)

    def test_dialog_applies_one_rule_to_checked_rows_only(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QDialog
        from ui import tab_accounts

        app = QApplication.instance() or QApplication([])
        other = self.add_account(2, self.channel("Other"))
        self.database.update_account_metrics(self.account, views_30d=15000, studio_views_7d=9999)
        with patch.object(tab_accounts, "db_manager", self.database):
            tab = tab_accounts.TabAccounts()
            table = tab.tbl_op
            for row in range(table.rowCount()):
                checkbox = table.item(row, 0)
                if checkbox.data(Qt.UserRole)["id"] == self.account:
                    checkbox.setCheckState(Qt.Checked)

            def apply_weekly(dialog):
                self.assertEqual(dialog.settings(), ("", 0))
                self.assertEqual([dialog.cbo_metric.itemData(index) for index in range(dialog.cbo_metric.count())], ["30d", "7d"])
                dialog.chk_enabled.setChecked(True)
                dialog.cbo_metric.setCurrentIndex(1)
                dialog.txt_threshold.setText("10000")
                return QDialog.Accepted

            with patch.object(tab_accounts.AutoYouTubeSwapDialog, "exec", apply_weekly):
                tab.on_configure_auto_youtube_swap()
            self.assertEqual(self.row()["auto_swap_metric"], "7d")
            self.assertEqual(self.row()["auto_swap_threshold"], 10000)
            self.assertFalse(self.row()["auto_swap_pending_at"])
            self.assertFalse(self.database.get_tiktok_account(other)["auto_swap_metric"])
            self.assertEqual([account["id"] for account in tab._get_checked_accounts()], [self.account])
            self.assertEqual(table.horizontalHeaderItem(table.horizontalHeader().logicalIndex(10)).text(), "View 7D")
            selected_row = next(index for index in range(table.rowCount()) if table.item(index, 0).checkState() == Qt.Checked)
            self.assertEqual(table.item(selected_row, 13).text(), "9,999")
            self.assertEqual(table.item(selected_row, 14).text(), "7D < 10,000")
            tab.close()
            tab.deleteLater()
            app.processEvents()
