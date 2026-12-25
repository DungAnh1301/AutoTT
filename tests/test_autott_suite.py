# -*- coding: utf-8 -*-
"""
End-to-End Automated Test Suite for AutoTT v1.1 (Post 3-AI Audit).
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AUTOTT_NO_UAC"] = "1"

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.ai_title_writer import discover_local_clis, split_title_and_hashtags
from core.gpu_checker import resolve_ffmpeg_binary
from core.video_renderer import ffprobe_media_info, render_youtube_job
from core.pipeline_runner import count_ready_unuploaded_folders
from core.source_service import normalize_youtube_input
from data.db_manager import DatabaseManager


def daily_video_views(total):
    return [
        {"date": (date.today() - timedelta(days=offset)).isoformat(), "value": total if offset == 1 else 0}
        for offset in range(1, 31)
    ]


class TestAutoTTPostAudit(unittest.TestCase):
    def test_01_local_cli_discovery_and_title_split(self):
        clis = discover_local_clis()
        # Phải phát hiện được các CLI Local thực tế trên máy mà không cần API Key
        self.assertTrue(any(clis.values()), msg=f"Expected at least 1 local CLI, got {clis}")
        disp, tags = split_title_and_hashtags("Niesamowite Odkrycie w Krakowie #polska #dc #viral", "Fallback")
        self.assertEqual(disp, "Niesamowite Odkrycie w Krakowie")
        self.assertEqual(tags, "#polska #dc #viral")

    def test_02_hot_swap_dedupe_and_two_strike_broken_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "test_autott.db")
            yt1 = db.upsert_youtube_channel("https://www.youtube.com/@ChanOne", name="Chan One", country_code="US")
            yt2 = db.upsert_youtube_channel("https://www.youtube.com/@ChanReserve", name="Chan Reserve", country_code="US", pool_status="reserve")

            aid = db.add_tiktok_account(
                phone_note="US-01-1", gpm_note="US-01-1", gpm_id="gpm-001",
                youtube_channel_id=yt1, followers=120, views_7d=500,
            )
            db.cache_youtube_videos(yt1, [
                {"video_id": "broken_vid_99", "title_original": "Corrupt Video", "video_url": "https://youtube.com/watch?v=broken_vid_99"},
                {"video_id": "good_vid_01", "title_original": "Good Video", "video_url": "https://youtube.com/watch?v=good_vid_01"},
            ])

            # Thử hỏng 2 lần -> broken_vid_99 phải tự động bị gắn is_excluded=1!
            j1 = db.reserve_video_job(aid, "US-01-1", yt1, {"video_id": "broken_vid_99"})
            self.assertFalse(db.record_video_job_failure(j1, "broken_vid_99", "Corrupt stream 1"))
            j2 = db.reserve_video_job(aid, "US-01-1", yt1, {"video_id": "broken_vid_99"})
            self.assertTrue(db.record_video_job_failure(j2, "broken_vid_99", "Corrupt stream 2"))

            cached_valid = [v["video_id"] for v in db.get_cached_youtube_videos(yt1)]
            self.assertNotIn("broken_vid_99", cached_valid)
            self.assertIn("good_vid_01", cached_valid)

            # Khóa COMPLETED vĩnh viễn good_vid_01
            jg = db.reserve_video_job(aid, "US-01-1", yt1, {"video_id": "good_vid_01"})
            db.update_video_job_state(jg, "COMPLETED")
            self.assertIsNone(db.reserve_video_job(aid, "US-01-1", yt1, {"video_id": "good_vid_01"}))

            # Đổi nóng sang Kho Dự Bị
            swap = db.swap_account_to_reserve_channel(aid, reason="low_views")
            self.assertTrue(swap["success"])
            self.assertEqual(db.get_tiktok_account(aid)["source_change_count"], 1)

    def test_03_windowed_silence_render_backpressure_and_finally_cleanup(self):
        ffmpeg_bin = resolve_ffmpeg_binary()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            raw_mp4 = tmp_p / "yt_sample99.mp4"
            out_dir = tmp_p / "outputs"

            # Tạo video 8 giây để kiểm tra cắt 2 Part + xóa raw + đếm backpressure
            subprocess.run([
                ffmpeg_bin, "-hide_banner", "-y",
                "-f", "lavfi", "-i", "testsrc=duration=8:size=1280x720:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(raw_mp4),
            ], check=True, capture_output=True)

            res = render_youtube_job(
                job_info={
                    "job_id": 101,
                    "account_id": 1,
                    "account_note": "US-TEST-01",
                    "youtube_channel_id": 1,
                    "video_id": "sample99",
                    "title_original": "Original Test Title #shorts",
                    "country_code": "US",
                },
                raw_video_path=str(raw_mp4),
                render_cfg={
                    "split_mode": "single",
                    "bg_style": "Mờ Zoom (Blur)",
                    "blur_bg": True,
                    "speed_mode": "1.05x",
                    "limiter_20db": True,
                    "show_header": True,
                    "ai_title_mode": "keep_original",
                    "force_cpu": True,
                },
                output_base_dir=out_dir,
                cleanup_raw_after=True,
            )
            self.assertTrue(res["success"])
            self.assertFalse(raw_mp4.exists())
            self.assertEqual(count_ready_unuploaded_folders(out_dir), 1)

            # Kiểm tra raw file cũng phải bị xóa sạch ngay cả khi truyền file hỏng!
            bad_raw = tmp_p / "yt_corrupt.mp4"
            bad_raw.write_bytes(b"not_a_real_mp4")
            res_bad = render_youtube_job(
                job_info={"account_note": "US-TEST-01", "video_id": "corrupt"},
                raw_video_path=str(bad_raw),
                render_cfg={"force_cpu": True},
                output_base_dir=out_dir,
                cleanup_raw_after=True,
            )
            self.assertFalse(res_bad["success"])
            self.assertFalse(bad_raw.exists())

    def test_04_headless_gui_5_tabs_and_vpn_countries_dialog(self):
        from PySide6.QtWidgets import QApplication
        from core.vpn_manager import load_country_map
        from ui.dialog_manage_countries import ManageCountriesDialog
        from ui.main_window import MainWindow

        global _GLOBAL_TEST_QT_APP
        _GLOBAL_TEST_QT_APP = QApplication.instance() or QApplication([])
        cmap = load_country_map()
        self.assertIn("US", cmap)

        win = MainWindow()
        for tab_idx in range(5):
            win.switch_tab(tab_idx)
            self.assertIsNotNone(win._tab_instances.get(tab_idx))

        dlg = ManageCountriesDialog(win, select_code="US")
        self.assertGreater(dlg.codes_list.count(), 0)
        dlg.close()
        dlg.deleteLater()

        win.close()
        win.deleteLater()
        _GLOBAL_TEST_QT_APP.processEvents()

    def test_05_db_ai_analysis_and_empty_id_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "test_ai_cols.db")
            aid = db.add_tiktok_account(phone_note="US-99", gpm_note="US-99", gpm_id="gpm-99")
            ok = db.update_tiktok_account_ai_analysis(aid, "fit: high", "key1, key2")
            self.assertTrue(ok)
            acc = db.get_tiktok_account(aid)
            self.assertEqual(acc["ai_content_fit"], "fit: high")
            self.assertEqual(db.delete_tiktok_accounts([0]), 0)
            self.assertEqual(db.set_accounts_pinned_vpn([0], "usa-new-york"), 0)
            self.assertEqual(db.set_accounts_source_change_count([0], 1), 0)

    def test_06_native_uploader_dates_proxy_catalog_and_geo_isolation(self):
        from core.uploader import tiktok_studio, vpn_engine
        from core.uploader.geo_proximities import build_geo_failover_chain
        from core.uploader.proxy_engine import proxy_farm_manager

        self.assertNotIn("vpn_manager", sys.modules)
        self.assertFalse(tiktok_studio.dates_match("", "2026-12-09"))
        self.assertFalse(tiktok_studio.dates_match("2026-12-09", ""))
        self.assertTrue(tiktok_studio.dates_match("2026-12-09", "2026-12-09"))

        express_map = proxy_farm_manager.get_expressvpn_servers_by_country()
        self.assertIsInstance(express_map, dict)
        self.assertGreater(len(express_map), 0)
        with self.assertRaises(ValueError):
            proxy_farm_manager.pick_server("expressvpn", "ZZ_NO_SUCH_COUNTRY")

        chain = build_geo_failover_chain(
            "TL",
            "thailand",
            {"TL": ["thailand"], "SG": ["singapore-cbd"], "VN": ["vietnam"]},
        )
        slugs = [c["slug"] for c in chain]
        self.assertNotIn("vietnam", slugs)
        self.assertIsNotNone(vpn_engine)

    def test_07_srt_escape_and_tiktok_metrics_imports(self):
        from core import tiktok_metrics
        from core.srt_helper import escape_ffmpeg_sub_path

        self.assertTrue(hasattr(tiktok_metrics, "os"))
        self.assertTrue(hasattr(tiktok_metrics, "requests"))
        esc = escape_ffmpeg_sub_path(r"E:\AutoTT\temp\sub[1],test;a.srt")
        self.assertIn(r"\[1\]", esc)
        self.assertIn(r"\,", esc)
        self.assertIn(r"\;", esc)

    def test_08_ui_swap_signature_and_clean_packaging(self):
        import inspect
        from ui.dialog_swap_youtube import SwapYouTubeChannelDialog

        sig = inspect.signature(SwapYouTubeChannelDialog._on_probe_done)
        self.assertEqual(len(sig.parameters), 7)  # self + 6 signal args

        spec_txt = (ROOT_DIR / "AutoTT.spec").read_text(encoding="utf-8")
        self.assertNotIn('(os.path.join(project_dir, "config"), "config")', spec_txt)
        stage_txt = (ROOT_DIR / "stage_dist.ps1").read_text(encoding="utf-8")
        self.assertIn("$IncludeLocalData", stage_txt)
        self.assertIn("core\\uploader\\proxy_engine", stage_txt)

    def test_09_auto_pick_unused_reserve_button(self):
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from ui.dialog_youtube_editor import YouTubeChannelEditorDialog

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "test_auto_pick.db")
            yt_used = db.upsert_youtube_channel("https://www.youtube.com/@UsedChan", name="Used Chan", country_code="US")
            yt_free_us = db.upsert_youtube_channel("https://www.youtube.com/@FreeUS", name="Free US", country_code="US", pool_status="reserve")
            yt_free_uk = db.upsert_youtube_channel("https://www.youtube.com/@FreeUK", name="Free UK", country_code="UK", pool_status="reserve")
            db.add_tiktok_account(phone_note="US-01", gpm_note="US-01", gpm_id="gpm-us-01", youtube_channel_id=yt_used)

            with mock.patch("ui.dialog_youtube_editor.db_manager", db):
                dlg = YouTubeChannelEditorDialog(reserve=False, default_country="US")
                dlg.note.setText("US-02")
                self.assertTrue(dlg.auto_pick_unused_reserve())
                self.assertEqual(dlg.selected_reserve_id, yt_free_us)
                self.assertEqual(dlg.url.text().strip(), "https://www.youtube.com/@FreeUS")
                self.assertTrue(dlg.auto_pick_unused_reserve())
                self.assertEqual(dlg.selected_reserve_id, yt_free_us)
                dlg.note.setText("FR-02")
                with mock.patch("ui.dialog_youtube_editor.QMessageBox.information") as info:
                    self.assertFalse(dlg.auto_pick_unused_reserve())
                    self.assertIn("[FR]", info.call_args.args[2])
                self.assertIsNone(dlg.selected_reserve_id)
                self.assertEqual(dlg.url.text(), "")
                dlg.note.setText("UK-02")
                self.assertTrue(dlg.auto_pick_unused_reserve())
                self.assertEqual(dlg.selected_reserve_id, yt_free_uk)
                self.assertNotEqual(dlg.selected_reserve_id, yt_used)
                dlg.close()
                dlg.deleteLater()
                _app.processEvents()

    def test_10_skip_render_when_ready_folder_exists(self):
        import json
        from core.pipeline_runner import find_ready_unuploaded_folder_for_note

        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp) / "outputs"
            job_dir = out_root / "US-502-3" / "db2Edys00vI"
            job_dir.mkdir(parents=True)
            (job_dir / "render_state.json").write_text(
                json.dumps({"status": "finished", "completed_count": 6, "target_count": 6}),
                encoding="utf-8",
            )
            (job_dir / "Part 1.mp4").write_bytes(b"mp4-content")
            found = find_ready_unuploaded_folder_for_note(out_root, "US-502-3")
            self.assertEqual(found, job_dir)
            # Once uploaded.txt exists, should return None so new render is allowed
            (job_dir / "uploaded.txt").write_text("ok", encoding="utf-8")
            self.assertIsNone(find_ready_unuploaded_folder_for_note(out_root, "US-502-3"))

    def test_11_tab_render_preserves_single_selection_on_reload(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from ui.tab_render import TabRender

        _app = QApplication.instance() or QApplication([])
        tab = TabRender()
        if tab.tbl_accs.rowCount() >= 2:
            tab._unselect_all()
            tab.tbl_accs.item(0, 0).setCheckState(Qt.Checked)
            checked_before = [
                tab.tbl_accs.item(r, 0).data(Qt.UserRole)["id"]
                for r in range(tab.tbl_accs.rowCount())
                if tab.tbl_accs.item(r, 0).checkState() == Qt.Checked
            ]
            tab.reload_accounts()
            checked_after = [
                tab.tbl_accs.item(r, 0).data(Qt.UserRole)["id"]
                for r in range(tab.tbl_accs.rowCount())
                if tab.tbl_accs.item(r, 0).checkState() == Qt.Checked
            ]
            self.assertEqual(checked_before, checked_after)
        tab.close()
        tab.deleteLater()
        _app.processEvents()

    def test_12_harvester_skips_overlong_videos(self):
        from core.yt_harvester import is_excluded_youtube_entry

        excl_80m, reason = is_excluded_youtube_entry({"duration": 4991, "title": "83 min video"}, max_duration_sec=40 * 60)
        self.assertTrue(excl_80m)
        self.assertIn("quá dài", reason)
        excl_25m, _ = is_excluded_youtube_entry({"duration": 1500, "title": "25 min video"}, max_duration_sec=40 * 60)
        self.assertFalse(excl_25m)

    def test_13_table_header_sorting_numeric_and_natural(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from ui.table_delegates import SortableTableItem, natural_sort_key
        from ui.tab_accounts import TabAccounts
        from ui.tab_youtube_sources import TabYouTubeSources

        self.assertLess(natural_sort_key("US-500-2"), natural_sort_key("US-500-10"))
        self.assertLess(SortableTableItem("950", sort_key=950), SortableTableItem("1.2K", sort_key=1200))

        _app = QApplication.instance() or QApplication([])
        t_acc = TabAccounts()
        self.assertTrue(t_acc.tbl_op.isSortingEnabled())
        self.assertTrue(t_acc.tbl_bk.isSortingEnabled())
        t_acc.tbl_op.sortItems(8, Qt.DescendingOrder)  # Sort by View 7D desc
        t_acc.close()
        t_acc.deleteLater()

        t_yt = TabYouTubeSources()
        self.assertTrue(t_yt.tbl_channels.isSortingEnabled())
        self.assertTrue(t_yt.tbl_history.isSortingEnabled())
        t_yt.tbl_channels.sortItems(2, Qt.AscendingOrder)  # Sort by Tên Kênh YouTube
        t_yt.close()
        t_yt.deleteLater()
        _app.processEvents()

    def test_14_second_instance_lock_protects_rendering_jobs(self):
        from data.db_manager import DatabaseManager

        with tempfile.TemporaryDirectory(prefix="autott_lock_") as tmp:
            db_file = Path(tmp) / "test.db"
            raw_vid = Path(tmp) / "raw.mp4"
            raw_vid.write_bytes(b"fake-video")

            db1 = DatabaseManager(db_file)
            try:
                self.assertTrue(db1._owns_db_lock)
                ch_id = db1.upsert_youtube_channel("Test Lock", "https://youtube.com/@locktest", country_code="US")
                acc_id = db1.add_tiktok_account("US-900-1", "gpm-lock-1", ch_id, gpm_note="US-900-1")
                jid = db1.reserve_video_job(acc_id, "US-900-1", ch_id, {"video_id": "lockVid0001", "title_original": "Lock Test"})
                self.assertIsNotNone(jid)
                db1.update_video_job_state(jid, "RENDERING", raw_path=str(raw_vid))

                # Mở phiên thứ 2 cùng trỏ vào test.db -> KHÔNG được khóa quyền sở hữu và KHÔNG xóa job/file
                db2 = DatabaseManager(db_file)
                self.assertFalse(db2._owns_db_lock)
                self.assertEqual(db2.recover_orphan_jobs(), 0)
                self.assertTrue(raw_vid.is_file())
                jobs = db1.get_recent_video_jobs(limit=10)
                self.assertTrue(any(int(j["id"]) == jid and j["state"] == "RENDERING" for j in jobs))
            finally:
                db1.release_owner_lock()

    def test_15_mark_job_completed_strict_verification(self):
        import json as _json
        from data.db_manager import DatabaseManager

        with tempfile.TemporaryDirectory(prefix="autott_strict_done_") as tmp:
            db_file = Path(tmp) / "test.db"
            db = DatabaseManager(db_file)
            try:
                ch_id = db.upsert_youtube_channel("Test Strict", "https://youtube.com/@stricttest", country_code="US")
                acc1 = db.add_tiktok_account("US-901-1", "gpm-s1", ch_id, gpm_note="US-901-1")
                acc2 = db.add_tiktok_account("US-901-2", "gpm-s2", ch_id, gpm_note="US-901-2")
                f1 = Path(tmp) / "outputs" / "US-901-1" / "vidA"
                f2 = Path(tmp) / "outputs" / "US-901-2" / "vidB"
                f1.mkdir(parents=True)
                f2.mkdir(parents=True)

                j1 = db.reserve_video_job(acc1, "US-901-1", ch_id, {"video_id": "vidA", "title_original": "A"})
                j2 = db.reserve_video_job(acc2, "US-901-2", ch_id, {"video_id": "vidB", "title_original": "B"})
                db.update_video_job_state(j1, "READY", output_folder=str(f1))
                db.update_video_job_state(j2, "READY", output_folder=str(f2))

                # Manifest giả ở f2 trỏ nhầm sang job_id = j1 của acc1 -> phải từ chối & KHÔNG đánh dấu j1 COMPLETED
                (f2 / "manifest.json").write_text(_json.dumps({"job_id": j1, "video_id": "vidA"}), encoding="utf-8")
                res_bad = db.mark_job_completed_by_folder(str(f2), "US-901-2")
                # f2 vẫn khớp được chính j2 qua fallback folder_norm, nhưng j1 tuyệt đối phải còn nguyên READY!
                self.assertTrue(res_bad)
                jobs = {int(j["id"]): j["state"] for j in db.get_recent_video_jobs(limit=10)}
                self.assertEqual(jobs[j1], "READY")
                self.assertEqual(jobs[j2], "COMPLETED")

                # Thư mục lạ không khớp job nào trong DB -> phải trả False
                f_unknown = Path(tmp) / "outputs" / "US-999-9" / "unknownVid"
                f_unknown.mkdir(parents=True)
                self.assertFalse(db.mark_job_completed_by_folder(str(f_unknown), "US-999-9"))
            finally:
                db.release_owner_lock()

    def test_16_backpressure_scoped_and_requires_real_mp4(self):
        import json as _json
        from core.pipeline_runner import (
            count_ready_unuploaded_folders,
            find_ready_unuploaded_folder_for_note,
            list_ready_unuploaded_notes,
        )

        with tempfile.TemporaryDirectory(prefix="autott_bp_") as tmp:
            root = Path(tmp)
            # 1. Thư mục chỉ có render_state=finished nhưng 0 file MP4 -> KHÔNG được tính là READY
            empty_dir = root / "US-800-1" / "vidEmpty"
            empty_dir.mkdir(parents=True)
            (empty_dir / "render_state.json").write_text(_json.dumps({"status": "finished"}), encoding="utf-8")
            self.assertIsNone(find_ready_unuploaded_folder_for_note(root, "US-800-1"))
            self.assertEqual(count_ready_unuploaded_folders(root), 0)

            # 2. Tạo 4 thư mục READY thật thuộc nick khác (US-801..804)
            for i in range(1, 5):
                d = root / f"US-80{i}-1" / f"vid{i}"
                d.mkdir(parents=True)
                (d / "render_state.json").write_text(_json.dumps({"status": "finished"}), encoding="utf-8")
                (d / "Part 1.mp4").write_bytes(b"mp4-bytes")

            self.assertEqual(count_ready_unuploaded_folders(root), 4)
            self.assertEqual(sorted(list_ready_unuploaded_notes(root)), ["US-801-1", "US-802-1", "US-803-1", "US-804-1"])
            # Khi chạy riêng nick US-800-1, hàng đợi theo scope của đợt chạy phải bằng 0 (không deadlock)
            self.assertEqual(count_ready_unuploaded_folders(root, allowed_notes={"US-800-1"}), 0)
            self.assertEqual(count_ready_unuploaded_folders(root, allowed_notes={"US-801-1", "US-802-1"}), 2)

    def test_17_two_strike_exclusion_survives_cache_rescan(self):
        from data.db_manager import DatabaseManager

        with tempfile.TemporaryDirectory(prefix="autott_2strike_") as tmp:
            db_file = Path(tmp) / "test.db"
            db = DatabaseManager(db_file)
            try:
                ch_id = db.upsert_youtube_channel("Test 2Strike", "https://youtube.com/@2strike", country_code="US")
                db.cache_youtube_videos(ch_id, [{
                    "video_id": "badVid00001",
                    "title_original": "Broken Video",
                    "duration": 600,
                    "is_short": 0,
                    "is_excluded": 0,
                    "exclude_reason": "",
                    "position_idx": 0,
                }])
                # Giả lập 2 lần lỗi -> tự động loại
                acc_id = db.add_tiktok_account("US-902-1", "gpm-2s", ch_id, gpm_note="US-902-1")
                for idx_err in range(1, 3):
                    jid = db.reserve_video_job(acc_id, "US-902-1", ch_id, {"video_id": "badVid00001", "title_original": "Broken"})
                    db.record_video_job_failure(jid, "badVid00001", f"ffmpeg error {idx_err}")
                self.assertEqual(len(db.get_cached_youtube_videos(ch_id)), 0)

                # Quét lại cache từ YouTube với is_excluded=0 -> video lỗi vẫn phải giữ nguyên is_excluded=1!
                db.cache_youtube_videos(ch_id, [{
                    "video_id": "badVid00001",
                    "title_original": "Broken Video",
                    "duration": 600,
                    "is_short": 0,
                    "is_excluded": 0,
                    "exclude_reason": "",
                    "position_idx": 0,
                }])
                self.assertEqual(len(db.get_cached_youtube_videos(ch_id)), 0)
            finally:
                db.release_owner_lock()

    def test_18_tab_render_and_upload_share_config_and_allow_zero_days(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from config.settings import UPLOAD_CFG_FILE
        import ui.tab_render as tr_mod
        import ui.tab_upload as tu_mod

        self.assertEqual(tr_mod.UPLOAD_CFG_FILE, UPLOAD_CFG_FILE)
        self.assertEqual(tu_mod.UPLOAD_CFG_FILE, UPLOAD_CFG_FILE)

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            config_path = Path(folder) / "upload_config.json"
            with patch.object(tr_mod, "UPLOAD_CFG_FILE", config_path):
                tab = tr_mod.TabRender()
                self.assertEqual(tab.spin_up_days.minimum(), 0)
                tab.spin_up_days.setValue(0)
                self.assertEqual(tab.spin_up_days.value(), 0)
                self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["schedule_days"], 0)
                tab.close()
                tab.deleteLater()
                _app.processEvents()

    def test_19_timezone_schedule_preserves_yesterday_date(self):
        from datetime import datetime, timedelta
        from core.uploader.tiktok_studio import calculate_luxury_schedule, normalize_tiktok_date

        today = datetime.now().date()
        yesterday = today - timedelta(days=1)
        y_str = yesterday.strftime("%Y-%m-%d")
        t_str = today.strftime("%Y-%m-%d")

        self.assertEqual(normalize_tiktok_date(y_str), y_str)
        sch = calculate_luxury_schedule(
            y_str, "09:20", 6, "US-501-1", "outputs/test",
            log_func=lambda _m: None, schedule_days=2,
        )
        self.assertEqual(sch[3]["date"], t_str)

    def test_20_bulk_add_youtube_channels_skips_duplicates(self):
        from PySide6.QtWidgets import QApplication
        from data.db_manager import DatabaseManager
        from ui.dialog_youtube_editor import (
            YouTubeChannelEditorDialog,
            bulk_import_youtube_channels,
            parse_bulk_youtube_lines,
        )

        raw_text = "\n".join([
            "https://www.youtube.com/@ChannelAlpha",
            "",
            "# comment line",
            "https://www.youtube.com/@ChannelAlpha/",
            "https://www.youtube.com/@ChannelBeta",
            "https://www.youtube.com/channel/UCBetaCanonical0001",
            "https://www.youtube.com/@ChannelGamma",
        ])
        lines = parse_bulk_youtube_lines(raw_text)
        # Raw dedupe removes duplicate @ChannelAlpha/ and comments/blank lines -> 4 lines
        self.assertEqual(len(lines), 4)

        fake_probe_map = {
            "https://www.youtube.com/@ChannelAlpha": {
                "name": "Channel Alpha",
                "channel_id": "UCAlphaCanonical001",
                "channel_url": "https://www.youtube.com/@ChannelAlpha",
                "avatar_url": "",
            },
            "https://www.youtube.com/@ChannelBeta": {
                "name": "Channel Beta",
                "channel_id": "UCBetaCanonical0001",
                "channel_url": "https://www.youtube.com/@ChannelBeta",
                "avatar_url": "",
            },
            "https://www.youtube.com/channel/UCBetaCanonical0001": {
                "name": "Channel Beta",
                "channel_id": "UCBetaCanonical0001",
                "channel_url": "https://www.youtube.com/@ChannelBeta",
                "avatar_url": "",
            },
            "https://www.youtube.com/@ChannelGamma": {
                "name": "Channel Gamma",
                "channel_id": "UCGammaCanonical001",
                "channel_url": "https://www.youtube.com/@ChannelGamma",
                "avatar_url": "",
            },
        }

        with tempfile.TemporaryDirectory(prefix="autott_bulk_yt_") as tmp:
            db = DatabaseManager(Path(tmp) / "test.db")
            try:
                # Pre-insert ChannelGamma so it must be skipped as existing duplicate
                db.upsert_youtube_channel(
                    channel_url="https://www.youtube.com/@ChannelGamma",
                    name="Channel Gamma",
                    channel_id="UCGammaCanonical001",
                    country_code="US",
                    pool_status="reserve",
                )

                res = bulk_import_youtube_channels(
                    raw_lines=lines,
                    country_code="US",
                    default_hashtags="#test",
                    db=db,
                    probe_fn=lambda u: fake_probe_map[u],
                )
                # Alpha + Beta added (2); UCBetaCanonical0001 (same UC as Beta) + Gamma (already in DB) skipped (2)
                self.assertEqual(res["added"], 2)
                self.assertEqual(res["skipped"], 2)
                self.assertEqual(res["failed"], 0)
                self.assertEqual(len(db.list_youtube_channels()), 3)
            finally:
                db.release_owner_lock()

        _app = QApplication.instance() or QApplication([])
        dlg = YouTubeChannelEditorDialog(reserve=True, default_country="US")
        self.assertTrue(hasattr(dlg, "btn_mode_bulk"))
        dlg._set_bulk_mode(True)
        self.assertTrue(dlg._bulk_mode)
        self.assertEqual(dlg.btn_save.text(), "💾 Thêm Hàng Loạt")
        dlg.close()
        dlg.deleteLater()
        _app.processEvents()

    def test_21_view_30d_studio_parser_and_fast_sync_preserves_studio_views(self):
        from core.tiktok_metrics import TikTokMetricsCollector

        collector = TikTokMetricsCollector()
        sample_payload = {"pv_history": daily_video_views(19), "vv_history": daily_video_views(2580)}
        self.assertEqual(collector.parse_studio_insights({"ok": True, "data": sample_payload})[0], 2580)

        from ui.models.upload_model import UploadQueueTableModel
        self.assertEqual(UploadQueueTableModel.HEADERS[5], "View 30D")
        self.assertIn("View 7D", UploadQueueTableModel.HEADERS)


    def test_22_upload_scans_before_quit_and_preserves_missing_views(self):
        from unittest.mock import Mock, patch
        from core.tiktok_metrics import tiktok_metrics_collector
        from core.uploader import cookie_metrics, tiktok_studio

        with tempfile.TemporaryDirectory() as tmp:
            database = DatabaseManager(Path(tmp) / "metrics.db")
            account_id = database.add_tiktok_account("US-01", "test-id", gpm_note="US-01", views_7d=999)
            for value, expected in [(1234, 1234), (None, 1234), (0, 0)]:
                with (
                    self.subTest(value=value),
                    patch.object(cookie_metrics, "db_manager", database),
                    patch.object(cookie_metrics, "extract_tiktok_url_from_driver", return_value=""),
                    patch.object(cookie_metrics.time, "sleep"),
                    patch.object(tiktok_metrics_collector, "extract_cookies", return_value=("", True)),
                    patch.object(tiktok_metrics_collector, "_select_studio_30d_dropdown", return_value=False),
                ):
                    driver = Mock(current_url="https://www.tiktok.com/tiktokstudio", page_source="")
                    driver.find_elements.return_value = []
                    driver.find_element.return_value.text = "Last 7 days\nVideo views\n555"
                    payload = {"follower_num": {"value": 45}}
                    if value is not None:
                        payload["vv_history"] = daily_video_views(value)
                    driver.execute_async_script.return_value = {"ok": True, "data": payload}
                    logs = []
                    self.assertTrue(tiktok_studio._finish_successful_upload("US-01", driver, logs.append))
                    driver.quit.assert_called_once()
                    calls = [call[0] for call in driver.method_calls]
                    self.assertLess(calls.index("execute_async_script"), calls.index("quit"))
                    self.assertEqual(database.get_tiktok_account(account_id)["views_7d"], expected)
                    self.assertIn("giữ nguyên số cũ" if value is None else f"View 30D: {value:,}", logs[-1])

    def test_23_upload_success_survives_scan_failure(self):
        from unittest.mock import Mock, patch
        from core.uploader import cookie_metrics, tiktok_studio

        driver = Mock()
        logs = []
        with patch.object(cookie_metrics, "auto_check_studio_metrics_after_upload", side_effect=RuntimeError("offline")):
            self.assertTrue(tiktok_studio._finish_successful_upload("US-01", driver, logs.append))
        driver.quit.assert_called_once()
        self.assertIn("offline", logs[-1])


    def test_24_studio_requires_period_and_value_for_dom_views(self):
        from unittest.mock import Mock, patch
        from core.tiktok_metrics import TikTokMetricsCollector

        collector = TikTokMetricsCollector()
        driver = Mock(current_url="https://www.tiktok.com/tiktokstudio/analytics", page_source="")
        driver.find_elements.return_value = []
        driver.execute_async_script.return_value = {"ok": False}
        with patch.object(collector, "extract_cookies", return_value=("", True)), patch("time.sleep"):
            for selected, raw, expected in [
                (False, "555", None), (True, "--", None), (True, "1,234", 1234),
                (True, "1.2K", None), (True, "0", 0), (True, "12,3", None),
                (True, "555\nVideo views\n123", None),
            ]:
                with self.subTest(selected=selected, raw=raw):
                    driver.execute_script.return_value = selected
                    driver.find_element.return_value.text = f"Video views\n{raw}"
                    metrics = collector.scrape_metrics_from_driver(driver)
                    self.assertEqual(metrics["views_30d_verified"], expected is not None)
                    self.assertEqual(metrics["views_30d"], expected or 0)


    def test_25_background_views_update_queue_once_without_navigation(self):
        from unittest.mock import Mock, patch
        from core.uploader import cookie_metrics, tiktok_studio
        from ui import tab_upload

        with tempfile.TemporaryDirectory() as tmp:
            database = DatabaseManager(Path(tmp) / "queue.db")
            database.add_tiktok_account("US-01", "test-id", gpm_note="US-01", views_7d=999)
            row = {"name": "US-01", "in_progress": True, "views_7d": 999}
            tab = Mock(all_folders=[row], current_page=0, page_size=10)
            driver = Mock()
            driver.execute_script.side_effect = [None, None, {"ok": True, "data": {
                "vv_history": daily_video_views(0), "follower_num": {"value": 78},
            }}]
            with (
                patch.object(cookie_metrics, "db_manager", database),
                patch.object(tab_upload, "db_manager", database),
                patch.object(cookie_metrics, "auto_check_studio_metrics_after_upload") as fallback,
                patch.object(cookie_metrics.time, "monotonic", side_effect=[1, 1, 2, 2]),
            ):
                scan = cookie_metrics.UploadInsights("US-01", Mock(), lambda note: tab_upload.TabUpload._refresh_upload_metrics(tab, note))
                scan.start(driver)
                scan.poll(driver)
                self.assertEqual(row["views_7d"], 999)
                scan.poll(driver)
                self.assertEqual(row["views_7d"], 0)
                self.assertEqual(row["studio_views_7d"], 0)
                self.assertTrue(row["studio_views_7d_checked_at"])
                self.assertEqual(row["followers"], 78)
                tab.queue_model.notify_row_changed.assert_called_once_with(0)
                driver.quit.assert_not_called()
                scan.start(driver)
                scan.poll(driver)
                self.assertEqual(driver.execute_script.call_count, 3)
                tiktok_studio._finish_successful_upload("US-01", driver, Mock(), scan)
                fallback.assert_not_called()
                driver.get.assert_not_called()
                driver.quit.assert_called_once()

    def test_26_background_failure_defers_fallback_until_upload_finishes(self):
        from unittest.mock import Mock, patch
        from core.uploader import cookie_metrics, tiktok_studio

        driver = Mock()
        driver.execute_script.side_effect = [None, {"ok": False, "status": 503}]
        log = Mock()
        with patch.object(cookie_metrics, "auto_check_studio_metrics_after_upload") as fallback:
            scan = cookie_metrics.UploadInsights("US-01", log)
            scan.start(driver)
            scan.poll(driver)
            fallback.assert_not_called()
            self.assertTrue(tiktok_studio._finish_successful_upload("US-01", driver, log, scan))
            fallback.assert_called_once_with("US-01", driver, log_func=log, upload_account=scan.account)


    def test_27_reject_ambiguous_partial_and_stale_views(self):
        from core.tiktok_metrics import TikTokMetricsCollector

        collector = TikTokMetricsCollector()
        history = daily_video_views(19)
        invalid = [
            {"pv_history": history}, {"pv_history": [{"value": 19}]},
            {"video_views": {"value": 2580}}, {"vv_history": history[:7]},
            {"vv_history": history[:28]}, {"vv_history": history + history[:1]},
            {"vv_history": [history[0]] * 30}, {"vv_history": [19] * 30},
            {"vv_history": history[1:] + [{"date": (date.today() - timedelta(days=31)).isoformat(), "value": 2}]},
            {"vv_history": history, "status_code": 1},
        ]
        for bad in [None, True, -1, 1.5, "--", "1.2K", "", "NaN"]:
            invalid.append({"vv_history": history[:-1] + [dict(history[-1], value=bad)]})
        for index, payload in enumerate(invalid):
            with self.subTest(index=index):
                self.assertIsNone(collector.parse_studio_insights({"ok": True, "data": payload})[0])

    def test_28_unverified_scan_preserves_account_and_uses_fallback(self):
        from unittest.mock import Mock, patch
        from core.uploader import cookie_metrics

        with tempfile.TemporaryDirectory() as tmp:
            database = DatabaseManager(Path(tmp) / "views.db")
            account_id = database.add_tiktok_account("US-01", "test-id", gpm_note="US-01", views_7d=2580)
            driver = Mock()
            driver.execute_script.side_effect = [None, {"ok": True, "data": {"pv_history": [{"value": 19}]}}]
            notify = Mock()
            with patch.object(cookie_metrics, "db_manager", database):
                scan = cookie_metrics.UploadInsights("US-01", Mock(), notify)
                scan.start(driver)
                scan.poll(driver)
                self.assertEqual(database.get_tiktok_account(account_id)["views_7d"], 2580)
                self.assertFalse(scan.saved)
                notify.assert_not_called()


    def test_29_unverified_history_and_fast_sync_in_queue(self):
        from unittest.mock import patch
        from core import tiktok_metrics
        from ui.models.upload_model import UploadQueueTableModel

        with tempfile.TemporaryDirectory() as tmp:
            database = DatabaseManager(Path(tmp) / "legacy.db")
            account_id = database.add_tiktok_account("US-01", "test-id", tiktok_url="https://www.tiktok.com/@sample", views_7d=19)
            model = UploadQueueTableModel()
            model.set_items([database.get_tiktok_account(account_id)])
            self.assertEqual(model.index(0, 5).data(), "?")
            database.update_account_metrics(account_id, views_30d=0)
            account = database.get_tiktok_account(account_id)
            self.assertTrue(account["views_30d_checked_at"])
            self.assertEqual(account["views_7d_delta"], 0)
            with (
                patch.object(tiktok_metrics, "db_manager", database),
                patch.object(tiktok_metrics, "fetch_tiktok_stats", return_value={"follower_count": 30, "views_7d": 999}),
            ):
                result = tiktok_metrics.TikTokMetricsCollector().sync_account(account_id, "test-id")
                self.assertTrue(result["success"], result)
            refreshed = database.get_tiktok_account(account_id)
            self.assertEqual(refreshed["views_30d_checked_at"], account["views_30d_checked_at"])
            model.set_items([refreshed])
            self.assertEqual(model.index(0, 5).data(), "0")

    def test_30_video_history_crosses_month_and_year(self):
        from core.tiktok_metrics import TikTokMetricsCollector

        today = date(2027, 1, 10)
        history = [{"date": (today - timedelta(days=offset)).isoformat(), "count": str(offset)} for offset in range(30, 0, -1)]
        result = {"ok": True, "today": today.isoformat(), "data": {"vv_history": history}}
        collector = TikTokMetricsCollector()
        self.assertEqual(collector.parse_studio_insights(result)[0], 465)
        result["today"] = "2027-01-11"
        self.assertIsNone(collector.parse_studio_insights(result)[0])


    def test_31_reserve_country_dropdown_tracks_vpn_codes(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication, QComboBox, QDialog
        from ui import dialog_youtube_editor as editor

        app = QApplication.instance() or QApplication([])
        countries = {"US": ["us-one"], "FR": ["fr-one", "fr-two"]}
        with (
            patch.object(editor, "load_country_map", return_value=countries),
            patch.object(editor.YouTubeChannelEditorDialog, "_LAST_RESERVE_COUNTRY", "FR"),
            patch.object(editor, "ManageCountriesDialog") as manager,
        ):
            dialog = editor.YouTubeChannelEditorDialog(reserve=True)
            combo = dialog.country
            self.assertIsInstance(combo, QComboBox)
            self.assertFalse(combo.isEditable())
            self.assertEqual([combo.itemData(index) for index in range(combo.count())], ["FR", "US"])
            self.assertEqual(dialog._current_active_country(), "FR")
            countries["JP"] = ["jp-one"]
            manager.return_value.exec.return_value = QDialog.Rejected
            manager.return_value.last_added_code = "JP"
            manager.return_value.get_selected_code.return_value = "JP"
            dialog.open_country_vpn_config()
            self.assertEqual(combo.currentData(), "JP")
            dialog._set_bulk_mode(True)
            with patch.object(dialog, "_start_bulk_save") as save:
                dialog.on_save_clicked()
                save.assert_called_once_with("JP", "")
                del countries["JP"]
                with patch.object(editor.QMessageBox, "warning") as warning:
                    dialog.on_save_clicked()
                    warning.assert_called_once()
                self.assertEqual(combo.currentIndex(), -1)
                save.assert_called_once()
            dialog.close()
            dialog.deleteLater()
            app.processEvents()

    def test_28_upload_scan_pending_rescan_runs_callbacks_after_worker_finishes(self):
        import json
        import time
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from ui import tab_upload

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix="autott_scan_rescan_") as tmp:
            root = Path(tmp) / "outputs"
            for i in range(1, 5):
                d = root / f"US-80{i}-1" / f"vid{i}"
                d.mkdir(parents=True)
                (d / "render_state.json").write_text(json.dumps({"status": "finished"}), encoding="utf-8")
                (d / "Part 1.mp4").write_bytes(b"mp4-bytes")
            cfg = Path(tmp) / "upload_config.json"
            with (
                patch.object(tab_upload, "UPLOAD_CFG_FILE", cfg),
                patch.object(tab_upload, "OUTPUTS_DIR", root),
                patch.object(tab_upload.v32_vpn, "check_hma_status", return_value=(True, "")),
                patch.object(tab_upload.db_manager, "get_all_source_groups", return_value=[]),
                patch.object(tab_upload.db_manager, "get_all_tiktok_accounts", return_value=[]),
            ):
                tab = tab_upload.TabUpload()
                tab.custom_outdir = str(root)
                hits = []
                # Bắn nhiều lần quét liên tiếp giống tín hiệu render/ready trong pipeline thật
                for i in range(4):
                    tab.scan_outputs(on_done_callback=lambda idx=i: hits.append(idx), silent_log=True)
                deadline = time.time() + 5.0
                while time.time() < deadline and len(hits) < 4:
                    app.processEvents()
                    time.sleep(0.01)
                self.assertEqual(sorted(hits), [0, 1, 2, 3])
                self.assertFalse(tab._pending_rescan)
                self.assertEqual(len(tab.all_folders), 4)
                tab.deleteLater()
                app.processEvents()

    @staticmethod
    def _make_ready_outputs(root: Path, prefix: str, count: int) -> set:
        import json
        for i in range(1, count + 1):
            d = root / f"{prefix}{i}-1" / f"vid{i}"
            d.mkdir(parents=True)
            (d / "render_state.json").write_text(json.dumps({"status": "finished"}), encoding="utf-8")
            (d / "Part 1.mp4").write_bytes(b"mp4-bytes")
        return {f"{prefix}{i}-1" for i in range(1, count + 1)}

    def test_32_producer_upload_syncs_stale_outdir_and_starts_upload(self):
        import json
        import time
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from ui import tab_upload

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix="autott_sync_outdir_") as tmp:
            root = Path(tmp) / "outputs"
            root.mkdir(parents=True)
            stale = Path(tmp) / "old_install" / "outputs"
            stale.mkdir(parents=True)
            notes = self._make_ready_outputs(root, "US-81", 2)
            cfg = Path(tmp) / "upload_config.json"
            cfg.write_text(json.dumps({"custom_outdir": str(stale)}), encoding="utf-8")
            started = []

            class FakeWorker:
                def __init__(self, **kw):
                    self.kw = kw
                    self.log_msg = Mock()
                    self.metrics_saved = Mock()
                    self.task_done = Mock()

                def start(self):
                    started.append(self.kw.get("ma_note"))

                def stop(self):
                    pass

            with (
                patch.object(tab_upload, "UPLOAD_CFG_FILE", cfg),
                patch.object(tab_upload, "OUTPUTS_DIR", root),
                patch.object(tab_upload, "MercedesUploadWorker", FakeWorker),
                patch.object(tab_upload.v32_vpn, "check_hma_status", return_value=(True, "")),
                patch.object(tab_upload.v32_vpn, "reset_daily_weights", return_value=None),
                patch.object(tab_upload.v32_vpn, "load_country_map", return_value={}),
                patch.object(tab_upload.v32_gpm, "set_tool_main_window", return_value=None),
                patch.object(tab_upload.v32_gpm, "set_hide_desktop2", return_value=None),
                patch.object(tab_upload.db_manager, "get_all_source_groups", return_value=[]),
                patch.object(tab_upload.db_manager, "get_all_tiktok_accounts", return_value=[]),
            ):
                tab = tab_upload.TabUpload()
                tab.load_settings()
                self.assertEqual(tab.custom_outdir, str(stale))
                tab.set_producer_active(
                    True,
                    allowed_notes=notes,
                    planned_accounts=[{"gpm_note": n} for n in sorted(notes)],
                    lot_label="sync-test",
                )
                deadline = time.time() + 5.0
                while time.time() < deadline and not started:
                    app.processEvents()
                    time.sleep(0.01)
                self.assertEqual(Path(tab.custom_outdir).resolve(), root.resolve())
                self.assertEqual(json.loads(cfg.read_text(encoding="utf-8"))["custom_outdir"], str(root))
                self.assertEqual(started, ["US-811-1"])
                tab.is_running_batch = False
                tab.workers.clear()
                tab.deleteLater()
                app.processEvents()

    def test_33_backlog_ensure_recovers_when_producer_batch_has_no_workers(self):
        import time
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from ui import tab_upload

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix="autott_backlog_recover_") as tmp:
            root = Path(tmp) / "outputs"
            root.mkdir(parents=True)
            notes = self._make_ready_outputs(root, "US-82", 2)
            cfg = Path(tmp) / "upload_config.json"
            started = []

            class FakeWorker:
                def __init__(self, **kw):
                    self.kw = kw
                    self.log_msg = Mock()
                    self.metrics_saved = Mock()
                    self.task_done = Mock()

                def start(self):
                    started.append(self.kw.get("ma_note"))

                def stop(self):
                    pass

            with (
                patch.object(tab_upload, "UPLOAD_CFG_FILE", cfg),
                patch.object(tab_upload, "OUTPUTS_DIR", root),
                patch.object(tab_upload, "MercedesUploadWorker", FakeWorker),
                patch.object(tab_upload.v32_vpn, "check_hma_status", return_value=(True, "")),
                patch.object(tab_upload.v32_vpn, "reset_daily_weights", return_value=None),
                patch.object(tab_upload.v32_vpn, "load_country_map", return_value={}),
                patch.object(tab_upload.v32_gpm, "set_tool_main_window", return_value=None),
                patch.object(tab_upload.v32_gpm, "set_hide_desktop2", return_value=None),
                patch.object(tab_upload.db_manager, "get_all_source_groups", return_value=[]),
                patch.object(tab_upload.db_manager, "get_all_tiktok_accounts", return_value=[]),
            ):
                tab = tab_upload.TabUpload()
                tab.custom_outdir = str(root)
                # Mô phỏng trạng thái kẹt: Render báo hàng đợi đầy nhưng tab Đăng chưa có worker nào.
                tab.producer_active = True
                tab._is_pipeline_upload_batch = True
                tab.producer_allowed_notes = set(notes)
                tab.is_running_batch = True
                tab.all_folders = []
                tab.workers.clear()
                tab.ensure_producer_upload()
                deadline = time.time() + 5.0
                while time.time() < deadline and not started:
                    app.processEvents()
                    time.sleep(0.01)
                self.assertEqual(started, ["US-821-1"])
                self.assertEqual(len(tab.workers), 1)
                tab.is_running_batch = False
                tab.workers.clear()
                tab.deleteLater()
                app.processEvents()

    def test_34_browser_crash_guard_and_fast_local_http(self):
        from types import SimpleNamespace
        from core.uploader import tiktok_studio as ts

        class FakeCfg:
            remote_server_addr = "http://localhost:9222"

        class FakeConn:
            def __init__(self):
                self.connection_pool_kw = {"timeout": 99}
                self.cleared = False

            def clear(self):
                self.cleared = True

        class FakeCE:
            def __init__(self):
                self._client_config = FakeCfg()
                self._url = "http://localhost:9222"
                self._conn = FakeConn()

            def execute(self, command, params=None):
                if command in ("quit", "deleteSession"):
                    return {"value": None}
                raise RuntimeError(
                    "Max retries exceeded with url: /session "
                    "(Caused by NewConnectionError: [WinError 10061] No connection could be made)"
                )

        driver = SimpleNamespace(command_executor=FakeCE())
        ts.tune_driver_fast_local_http(driver)
        ce = driver.command_executor
        self.assertEqual(ce._client_config.remote_server_addr, "http://127.0.0.1:9222")
        self.assertEqual(ce._url, "http://127.0.0.1:9222")
        retries = ce._conn.connection_pool_kw["retries"]
        self.assertEqual(retries.total, 0)
        self.assertTrue(ce._conn.cleared)
        self.assertEqual(ce.execute("quit", {}), {"value": None})

        ts.arm_driver_crash_abort(driver, debug_port=9222)
        with self.assertRaises(ts.TikTokBrowserCrashedError):
            ce.execute("get", {})
        self.assertTrue(getattr(driver, "_disarm_crash_guard", False))
        self.assertTrue(ts.is_dead_driver_exception(Exception("invalid session id")))
        self.assertTrue(ts.is_dead_driver_exception(RuntimeError("chrome not reachable")))
        self.assertFalse(ts.is_dead_driver_exception(RuntimeError("some unrelated timeout")))

    def test_35_chrome_crashed_retries_keep_vpn_and_clear_on_success(self):
        import time
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from ui import tab_upload

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix="autott_chrome_crash_") as tmp:
            root = Path(tmp) / "outputs"
            d1 = root / "US-83-1" / "vid"
            d1.mkdir(parents=True)
            cfg = Path(tmp) / "upload_config.json"
            with (
                patch.object(tab_upload, "UPLOAD_CFG_FILE", cfg),
                patch.object(tab_upload, "OUTPUTS_DIR", root),
                patch.object(tab_upload.TabUpload, "scan_outputs", lambda self, *a, **k: None),
                patch.object(tab_upload.v32_vpn, "check_hma_status", return_value=(True, "")),
                patch.object(tab_upload.v32_vpn, "load_country_map", return_value={}),
                patch.object(tab_upload.db_manager, "get_all_source_groups", return_value=[]),
                patch.object(tab_upload.db_manager, "get_all_tiktok_accounts", return_value=[]),
            ):
                tab = tab_upload.TabUpload()
                tab.custom_outdir = str(root)
                tab.is_running_batch = False
                item = {
                    "name": "US-83-1",
                    "path": str(d1),
                    "in_progress": True,
                    "_upload_started_ts": time.monotonic(),
                    "so_part": 1,
                }
                tab.all_folders = [item]
                tab.log = Mock()
                tab.render_page = Mock()
                tab._sort_folders = Mock()
                tab._mark_error = Mock()
                tele = Mock()
                mark_vpn = Mock()

                with (
                    patch.object(tab_upload, "_send_tele", tele),
                    patch.object(tab_upload.db_manager, "find_account_by_note", return_value={}),
                    patch.object(tab_upload.v32_vpn, "mark_current_vpn_failed", mark_vpn),
                ):
                    tab.on_worker_finished(False, "CHROME_CRASHED:US-83-1", 1, item)
                    self.assertEqual(item.get("chrome_crash_retries"), 1)
                    tab._mark_error.assert_not_called()
                    mark_vpn.assert_not_called()

                    tab.on_worker_finished(False, "CHROME_CRASHED:US-83-1", 1, item)
                    self.assertEqual(item.get("chrome_crash_retries"), 2)
                    tab._mark_error.assert_not_called()
                    mark_vpn.assert_not_called()

                    tab.on_worker_finished(False, "CHROME_CRASHED:US-83-1", 1, item)
                    tab._mark_error.assert_called_once()
                    args = tab._mark_error.call_args[0]
                    self.assertEqual(args[1], "LOG_LOI_DANG.txt")
                    self.assertEqual(args[2], "error_skipped")
                    mark_vpn.assert_not_called()
                    tele.assert_called_once()

                d2 = root / "US-84-1" / "vid2"
                d2.mkdir(parents=True)
                (d2 / "Part 1.mp4").write_bytes(b"mp4")
                item2 = {
                    "name": "US-84-1",
                    "path": str(d2),
                    "in_progress": True,
                    "chrome_crash_retries": 2,
                    "so_part": 1,
                    "_upload_started_ts": time.monotonic(),
                }
                tab.all_folders = [item2]
                tab._mark_error = Mock()
                tab._get_batch_total_channels = Mock(return_value=1)
                tab._resolve_channel_avatar_path = Mock(return_value="")
                with (
                    patch.object(tab_upload, "_send_tele", Mock()),
                    patch.object(tab_upload.db_manager, "find_account_by_note", return_value={}),
                    patch.object(tab_upload.db_manager, "mark_job_completed_by_folder", return_value=False),
                    patch.object(tab_upload.db_manager, "mark_account_uploaded_today", Mock()),
                    patch.object(tab_upload.v32_vpn, "get_current_vpn_tele_status", return_value=""),
                ):
                    tab.on_worker_finished(True, "✅ Đăng xong US-84-1!", 1, item2)
                self.assertTrue(item2.get("done"))
                self.assertNotIn("chrome_crash_retries", item2)
                tab.deleteLater()
                app.processEvents()

    def test_36_studio_window_30_day_sum_matches_frontend(self):
        from core.tiktok_metrics import TikTokMetricsCollector

        collector = TikTokMetricsCollector()
        script = TikTokMetricsCollector._INSIGHT_SCRIPT
        for token in TikTokMetricsCollector._INSIGHT_HISTORY_TYPES_58D:
            self.assertIn(token, script)
        self.assertIn("const targetDays = 30", script)
        self.assertIn("const days = 2 * targetDays + shift + 2", script)
        self.assertIn("const endDays = 1 + shift", script)
        self.assertIn("aid=1988&app_language=en", script)
        self.assertIn("pastDay%22%3A28", script)

        # Công thức cửa sổ ngày giống Studio frontend:
        # UTC+7 (VN) -> n=0 -> days=62, end_days=1; timezone âm (US) khi ngày UTC đi trước local -> 63,2
        self.assertEqual(
            collector.get_insight_window_params(
                30,
                now_utc=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
                now_local=datetime(2026, 1, 1, 19, 0, tzinfo=timezone(timedelta(hours=7))),
            ),
            (62, 1),
        )
        self.assertEqual(
            collector.get_insight_window_params(
                30,
                now_utc=datetime(2026, 1, 2, 4, 0, tzinfo=timezone.utc),
                now_local=datetime(2026, 1, 1, 20, 0, tzinfo=timezone(timedelta(hours=-8))),
            ),
            (63, 2),
        )
        # Với target=28 phải tái tạo đúng request mặc định Studio đã ghi nhận: days=58, end_days=1
        self.assertEqual(collector.get_insight_window_params(28, datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=7)))), (58, 1))

        today = date(2027, 1, 31)
        history_58 = [
            {"date": (today - timedelta(days=offset)).isoformat(), "value": str(offset)}
            for offset in range(58, 0, -1)
        ]
        result = {
            "ok": True,
            "today": today.isoformat(),
            "data": {"vv_history": history_58, "follower_num": {"value": 77}, "status_code": 0},
        }
        views, followers = collector.parse_studio_insights(result)
        self.assertEqual(views, sum(range(1, 31)))
        self.assertEqual(followers, 77)

        # Không có cột ngày, toàn bộ entry OK: cộng đúng 30 entry gần nhất (29..58)
        history_no_date = [{"value": str(i + 1)} for i in range(58)]
        self.assertEqual(
            collector.parse_video_views_30d({"vv_history": history_no_date}, today),
            sum(range(29, 59)),
        )

        # Thiếu ngày hôm qua hoặc trùng ngày -> từ chối, không ghi đè số cũ
        missing_yesterday = list(history_58)
        missing_yesterday[-1] = {"date": (today - timedelta(days=31)).isoformat(), "value": "1"}
        self.assertIsNone(collector.parse_video_views_30d({"vv_history": missing_yesterday}, today))
        duplicate_day = list(history_58)
        duplicate_day[-1] = dict(duplicate_day[-2])
        self.assertIsNone(collector.parse_video_views_30d({"vv_history": duplicate_day}, today))

        # Payload thật API insight: 58 entry, entry cuối {"status": 2}.
        # Studio bỏ 1 dòng non-OK cuối rồi cộng 30 dòng gần nhất -> indices [27:57]
        # (không phải [28:58] như bản cũ đang thiếu 1 ngày).
        live_history_58 = [{"status": 0, "value": str(i + 1)} for i in range(57)] + [{"status": 2}]
        self.assertEqual(
            collector.parse_video_views_30d({"vv_history": live_history_58}, today),
            sum(range(28, 58)),
        )
        # Payload 62 entry (days=62, end_days=1): 4 entry cũ thêm vào đầu không ảnh hưởng 30 ngày cuối
        live_history_62 = [{"status": 0, "value": "999"}] * 4 + live_history_58
        self.assertEqual(
            collector.parse_video_views_30d({"vv_history": live_history_62}, today),
            sum(range(28, 58)),
        )
        # Payload days=30 cũ mà entry cuối status=2 chỉ còn 29 ngày sẵn sàng -> từ chối
        live_history_30 = live_history_58[28:57] + [{"status": 2}]
        self.assertEqual(len(live_history_30), 30)
        self.assertIsNone(collector.parse_video_views_30d({"vv_history": live_history_30}, today))
        # Thiếu value mà không có status -> payload lỗi, từ chối
        broken_history = [{"status": 0, "value": "1"} for _ in range(57)] + [{}]
        self.assertIsNone(collector.parse_video_views_30d({"vv_history": broken_history}, today))

        # Regression với dữ liệu API thật đã lưu của US-511-3 (17,634) và US-511-1 (73,322)
        real_511_3 = [222, 274, 164, 271, 207, 162, 161, 142, 103, 80, 162, 190, 123, 129, 115, 247, 113, 154, 229, 134, 100, 179, 287, 116, 151, 224, 237, 125, 150, 168, 164, 174, 129, 172, 103, 99, 93, 165, 74, 94, 80, 61, 32, 44, 67, 41, 94, 30, 260, 561, 1378, 694, 411, 1433, 1475, 7891, 1372]
        real_511_1 = [2441, 7574, 6600, 3231, 2133, 1948, 2968, 3489, 3534, 138993, 105478, 86016, 130405, 50045, 33938, 41194, 20087, 13829, 13455, 15760, 13041, 31961, 10286, 3141, 3049, 5236, 4812, 5773, 5082, 2235, 1886, 1610, 1599, 2360, 2072, 1908, 1321, 1339, 1429, 1569, 2298, 1722, 1674, 1498, 1346, 1267, 1278, 2594, 4007, 2992, 4210, 4029, 3305, 2786, 4067, 2502, 1564]
        for aid, vals, expected in ((58, real_511_3, 17634), (57, real_511_1, 73322)):
            with self.subTest(account_id=aid):
                hist58 = [{"status": 0, "value": str(v)} for v in vals] + [{"status": 2}]
                hist62 = [{"status": 0, "value": "0"}] * 4 + hist58
                self.assertEqual(collector.parse_video_views_30d({"vv_history": hist58}, today), expected)
                self.assertEqual(collector.parse_video_views_30d({"vv_history": hist62}, today), expected)

    def test_37_gpm_start_profile_uses_extended_timeout(self):
        from unittest.mock import Mock, patch
        from core.gpm_service import GPMService

        svc = GPMService(base_url="http://127.0.0.1:13600", timeout=10.0)
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {
            "success": True,
            "data": {"remote_debugging_address": "127.0.0.1:5555", "driver_path": "gpmdriver.exe"},
        }
        with patch("core.gpm_service.requests.get", return_value=ok_resp) as get_mock, \
                patch.object(svc, "ensure_gpm_running", return_value=(True, "")), \
                patch("core.vpn_manager.ensure_gpm_only_split_tunnel", return_value=None):
            res = svc.start_profile("45251e8f-d182-4cf1-b1f1-dd050b29e54f")

        self.assertTrue(res["success"])
        self.assertEqual(res["remote_debugging_address"], "127.0.0.1:5555")
        self.assertEqual(res["driver_path"], "gpmdriver.exe")
        self.assertGreaterEqual(get_mock.call_args.kwargs["timeout"], 45.0)

    def test_38_hidden_direct_insight_url_headers_and_curl_stdin_security(self):
        import json as _json
        import urllib.parse
        from unittest.mock import Mock, patch
        from core.tiktok_metrics import TikTokMetricsCollector, _run_curl_insight_request

        collector = TikTokMetricsCollector()
        url = collector.build_insight_url()
        self.assertTrue(url.startswith(
            "https://www.tiktok.com/aweme/v2/data/insight/?aid=1988&app_language=en&type_requests="
        ))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)
        self.assertEqual(query["aid"], ["1988"])
        self.assertEqual(query["app_language"], ["en"])
        reqs = _json.loads(query["type_requests"][0])
        self.assertEqual(len(reqs), 8)
        self.assertEqual([r["insigh_type"] for r in reqs[:7]], list(TikTokMetricsCollector._INSIGHT_HISTORY_TYPES_58D))
        expected_window = TikTokMetricsCollector.get_insight_window_params(30)
        for r in reqs[:7]:
            self.assertEqual((r["days"], r["end_days"]), expected_window)
        self.assertEqual(reqs[7], {"insigh_type": "follower_num"})

        cookie = "sessionid=secret123; ttwid=abc; msToken=xyz"
        headers = collector.build_insight_headers(cookie)
        self.assertEqual(
            headers["referer"],
            "https://www.tiktok.com/tiktokstudio/analytics/?dateRange=%7B%22type%22%3A%22fixed%22%2C%22pastDay%22%3A28%7D",
        )
        self.assertIn("Chrome/118.0.0.0", headers["user-agent"])
        self.assertIn('"macOS"', headers["sec-ch-ua-platform"])
        self.assertEqual(headers["cookie"], cookie)

        fake_proc = Mock()
        fake_proc.returncode = 0
        fake_proc.poll.return_value = 0
        fake_proc.communicate.return_value = (
            '{"status_code":0,"vv_history":[]}\n__AUTOTT_DIRECT_HTTP_CODE__:200',
            "",
        )
        fake_proc.kill = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "curl.exe"
            exe.write_bytes(b"")
            with (
                patch("core.tiktok_metrics.subprocess.Popen", return_value=fake_proc) as popen_mock,
                patch.dict(os.environ, {
                    "HTTPS_PROXY": "http://127.0.0.1:18120",
                    "HTTP_PROXY": "http://127.0.0.1:18120",
                    "PATH": os.environ.get("PATH", ""),
                }, clear=True),
            ):
                status, body, err = _run_curl_insight_request(
                    "https://www.tiktok.com/aweme/v2/data/insight/",
                    headers,
                    timeout=5,
                    curl_exe=str(exe),
                )
        self.assertEqual((status, err), (200, ""))
        self.assertIn('"status_code":0', body)
        argv = popen_mock.call_args.args[0]
        joined_argv = " ".join(str(a) for a in argv)
        self.assertNotIn("secret123", joined_argv)
        self.assertNotIn("msToken=xyz", joined_argv)
        self.assertIn("-q", argv)
        self.assertIn("--noproxy", argv)
        self.assertIn("--max-time", argv)
        self.assertIn("--connect-timeout", argv)
        kwargs = popen_mock.call_args.kwargs
        sent_input = fake_proc.communicate.call_args.kwargs.get("input", "")
        self.assertIn('header = "cookie: sessionid=secret123; ttwid=abc; msToken=xyz"', sent_input)
        self.assertIn('url = "https://www.tiktok.com/aweme/v2/data/insight/"', sent_input)
        self.assertNotIn("HTTPS_PROXY", kwargs["env"])
        self.assertNotIn("HTTP_PROXY", kwargs["env"])

        # cancel_check trả True -> hủy ngay, không gọi Popen
        with tempfile.TemporaryDirectory() as tmp_cancel:
            exe_cancel = Path(tmp_cancel) / "curl.exe"
            exe_cancel.write_bytes(b"")
            with patch("core.tiktok_metrics.subprocess.Popen") as popen_cancel:
                status_c, _, err_c = _run_curl_insight_request(
                    "https://www.tiktok.com/aweme/v2/data/insight/",
                    headers,
                    timeout=5,
                    curl_exe=str(exe_cancel),
                    cancel_check=lambda: True,
                )
        self.assertEqual(status_c, 0)
        self.assertIn("hủy", err_c.lower())
        popen_cancel.assert_not_called()

        # status_code=8 (Login expired) -> needs_gpm=True để fallback GPM Chrome
        with (
            patch("core.uploader.vpn_engine.get_direct_http_helper_path", return_value=r"C:\Windows\System32\curl.exe"),
            patch(
                "core.tiktok_metrics._run_curl_insight_request",
                return_value=(200, '{"status_code":8,"status_msg":"Login expired"}', ""),
            ),
        ):
            expired = collector.fetch_insight_direct_http(cookie)
        self.assertFalse(expired["ok"])
        self.assertTrue(expired["needs_gpm"])
        self.assertEqual(expired["status_code"], 8)

        # Live-shaped payload: 58 entries, last {"status":2} -> Studio trims 1 then sums last 30 [27:57]
        live_hist = [{"status": 0, "value": str(i + 1)} for i in range(57)] + [{"status": 2}]
        live_payload = {"status_code": 0, "vv_history": live_hist, "follower_num": {"value": 35}}
        with (
            patch("core.uploader.vpn_engine.get_direct_http_helper_path", return_value=r"C:\Windows\System32\curl.exe"),
            patch("core.tiktok_metrics._run_curl_insight_request", return_value=(200, _json.dumps(live_payload), "")) as curl_m,
        ):
            ok_res = collector.fetch_insight_direct_http(cookie)
        self.assertTrue(ok_res["ok"], ok_res)
        self.assertEqual(ok_res["views_30d"], sum(range(28, 58)))
        self.assertEqual(ok_res["followers"], 35)
        self.assertIn("cancel_check", curl_m.call_args.kwargs)

    def test_39_hidden_direct_scan_updates_views_without_gpm(self):
        import json as _json
        from unittest.mock import patch
        from core import tiktok_metrics

        with tempfile.TemporaryDirectory() as tmp:
            database = DatabaseManager(Path(tmp) / "hidden.db")
            url = "https://www.tiktok.com/@user4061274619060"
            acc_id = database.add_tiktok_account(
                "US-501-2", "gpm-501", gpm_note="US-501-2", tiktok_url=url,
                cookies="sessionid=abc; ttwid=xyz; msToken=123",
                followers=10, views_7d=4000, country_code="US",
            )
            hist = [{"status": 0, "value": str(i + 1)} for i in range(57)] + [{"status": 2}]
            expected_views = sum(range(28, 58))
            payload = {"status_code": 0, "vv_history": hist, "follower_num": {"value": 35}}
            fake_curl = Path(tmp) / "curl.exe"
            fake_curl.write_bytes(b"")
            collector = tiktok_metrics.TikTokMetricsCollector()
            with (
                patch.object(tiktok_metrics, "db_manager", database),
                patch("core.vpn_manager.detect_account_country", return_value="US"),
                patch("core.uploader.vpn_engine.ensure_direct_http_split_helper_ready", return_value=True),
                patch("core.uploader.vpn_engine.get_direct_http_helper_path", return_value=str(fake_curl)),
                patch("core.vpn_manager.ensure_vpn_for_country", return_value={"success": True, "slug": "usa-las-vegas"}) as vpn_guard,
                patch("core.vpn_manager.get_current_vpn_status", return_value={"connected": True}),
                patch.object(
                    tiktok_metrics, "_run_curl_insight_request",
                    return_value=(200, _json.dumps(payload), ""),
                ) as curl_mock,
                patch.object(tiktok_metrics, "fetch_tiktok_stats", return_value={
                    "follower_count": 34,
                    "video_count": 12,
                    "views_7d": 999,
                    "canonical_url": url,
                    "user_uid": "",
                }),
                patch.object(collector.gpm, "start_profile") as gpm_start,
            ):
                res = collector.sync_account(acc_id, "gpm-501", close_browser_after=True, force_gpm=False)

            self.assertTrue(res["success"], res)
            self.assertTrue(res.get("hidden_direct"))
            self.assertEqual(res["views_7d"], expected_views)
            self.assertEqual(res["followers"], 35)
            self.assertEqual(res["message"], f"Quét ẩn HTTP: 35 followers, View 30D: {expected_views:,}")
            saved = database.get_tiktok_account(acc_id)
            self.assertEqual(saved["followers"], 35)
            self.assertEqual(saved["views_7d"], expected_views)
            self.assertEqual(saved["studio_views_7d"], sum(range(51, 58)))
            self.assertEqual(saved["video_count"], 12)
            self.assertTrue(saved["views_30d_checked_at"])
            vpn_guard.assert_called_once()
            self.assertEqual(vpn_guard.call_args.args, ("US",))
            self.assertEqual(vpn_guard.call_args.kwargs["ma_note"], "US-501-2")
            self.assertIn("cancel_check", vpn_guard.call_args.kwargs)
            curl_mock.assert_called_once()
            self.assertEqual(curl_mock.call_args.args[0], collector.build_insight_url())
            self.assertEqual(curl_mock.call_args.args[1]["cookie"], "sessionid=abc; ttwid=xyz; msToken=123")
            gpm_start.assert_not_called()

    def test_40_hidden_scan_expired_cookie_falls_back_to_gpm(self):
        import json as _json
        from unittest.mock import patch
        from core import tiktok_metrics

        with tempfile.TemporaryDirectory() as tmp:
            database = DatabaseManager(Path(tmp) / "fallback.db")
            acc_id = database.add_tiktok_account(
                "US-501-2", "gpm-501", gpm_note="US-501-2",
                tiktok_url="https://www.tiktok.com/@user4061274619060",
                cookies="sessionid=expired; ttwid=xyz",
                country_code="US",
            )
            fake_curl = Path(tmp) / "curl.exe"
            fake_curl.write_bytes(b"")
            collector = tiktok_metrics.TikTokMetricsCollector()
            with (
                patch.object(tiktok_metrics, "db_manager", database),
                patch("core.vpn_manager.detect_account_country", return_value="US"),
                patch("core.uploader.vpn_engine.ensure_direct_http_split_helper_ready", return_value=True),
                patch("core.uploader.vpn_engine.get_direct_http_helper_path", return_value=str(fake_curl)),
                patch("core.vpn_manager.ensure_vpn_for_country", return_value={"success": True}) as vpn_guard,
                patch("core.vpn_manager.get_current_vpn_status", return_value={"connected": True}),
                patch.object(
                    tiktok_metrics, "_run_curl_insight_request",
                    return_value=(200, _json.dumps({"status_code": 8, "status_msg": "Login expired"}), ""),
                ),
                patch.object(tiktok_metrics, "fetch_tiktok_stats") as embed_mock,
                patch.object(
                    collector.gpm, "start_profile",
                    return_value={"success": False, "message": "MOCK_GPM_FALLBACK"},
                ) as gpm_start,
            ):
                res = collector.sync_account(acc_id, "gpm-501", close_browser_after=True, force_gpm=False)

            self.assertFalse(res["success"])
            self.assertIn("MOCK_GPM_FALLBACK", res["message"])
            self.assertGreaterEqual(vpn_guard.call_count, 1)
            gpm_start.assert_called_once_with("gpm-501")
            embed_mock.assert_not_called()
            saved = database.get_tiktok_account(acc_id)
            self.assertEqual(saved["views_7d"], 0)
            self.assertTrue(saved["cookies"].startswith("sessionid=expired"))

    def test_41_split_tunnel_helper_includes_curl_and_blocks_unsafe_preflight(self):
        import json as _json
        from unittest.mock import patch
        from core.uploader import vpn_engine

        fake_curl = r"C:\Windows\System32\curl.exe"
        with (
            patch.object(vpn_engine, "scan_gpm_vpn_only_apps", return_value=[r"C:\GPM\GPMLogin.exe"]),
            patch.object(vpn_engine, "get_direct_http_helper_path", return_value=fake_curl),
        ):
            apps = vpn_engine.scan_vpn_only_apps()
        self.assertEqual(apps, [r"C:\GPM\GPMLogin.exe", fake_curl])

        # Helper phải là bản copy riêng trong temp/autott_curl_helper.exe (không đưa curl.exe hệ thống vào VPN)
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as tmp2:
                fake_sys = Path(tmp2) / "System32" / "curl.exe"
                fake_sys.parent.mkdir(parents=True, exist_ok=True)
                fake_sys.write_bytes(b"MZ" * 60000)
                fake_temp = Path(tmp2) / "temp"
                with (
                    patch.dict(os.environ, {"SystemRoot": tmp2}, clear=False),
                    patch("config.settings.TEMP_DIR", fake_temp),
                ):
                    helper = vpn_engine.get_direct_http_helper_path()
                self.assertTrue(helper.lower().endswith("autott_curl_helper.exe"), helper)
                self.assertTrue(Path(helper).is_file())
                self.assertEqual(Path(helper).read_bytes()[:2], b"MZ")
                self.assertNotEqual(Path(helper).resolve(), fake_sys.resolve())

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            include_rules = [{"linkTarget": "", "mode": "include", "path": r"C:\GPM\GPMLogin.exe"}]
            settings_path.write_text(
                _json.dumps({
                    "splitTunnelEnabled": True,
                    "defaultRoute": False,
                    "splitTunnelRules": include_rules,
                }),
                encoding="utf-8",
            )
            base_set = {os.path.normpath(r"C:\GPM\GPMLogin.exe").lower()}
            with (
                patch.object(vpn_engine, "EXPRESSVPN_SETTINGS_PATH", str(settings_path)),
                patch.object(vpn_engine, "get_direct_http_helper_path", return_value=fake_curl),
                patch.object(vpn_engine, "get_expressvpn_split_app_status", return_value=(True, base_set)),
                patch.object(vpn_engine, "is_running_as_admin", return_value=False),
                patch.object(vpn_engine, "has_expressvpn_split_control_permission", return_value=False),
            ):
                # Include-only mode thiếu curl + không có quyền sửa -> phải từ chối để tránh lộ IP nhà
                self.assertFalse(vpn_engine.ensure_direct_http_split_helper_ready())

            with_curl_set = base_set | {os.path.normpath(fake_curl).lower()}
            with (
                patch.object(vpn_engine, "EXPRESSVPN_SETTINGS_PATH", str(settings_path)),
                patch.object(vpn_engine, "get_direct_http_helper_path", return_value=fake_curl),
                patch.object(vpn_engine, "get_expressvpn_split_app_status", return_value=(True, with_curl_set)),
                patch.object(vpn_engine, "set_expressvpn_split_mode") as set_split,
            ):
                self.assertTrue(vpn_engine.ensure_direct_http_split_helper_ready())
                set_split.assert_not_called()

    def test_42_sync_worker_hidden_scan_sequential_restores_vpn_and_continues_on_error(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from ui.tab_accounts import SyncMetricsWorker

        _app = QApplication.instance() or QApplication([])
        accounts = [
            {"id": 1, "gpm_id": "gpm-1", "gpm_note": "US-1"},
            {"id": 2, "gpm_id": "gpm-2", "gpm_note": "US-2"},
            {"id": 3, "gpm_id": "gpm-3", "gpm_note": "US-3"},
        ]
        calls = []

        def fake_sync(**kwargs):
            calls.append(kwargs)
            if kwargs["account_id"] == 2:
                raise RuntimeError("boom")
            return {"success": True}

        worker = SyncMetricsWorker(accounts, force_gpm=False)
        progress, finished = [], []
        worker.progress_sig.connect(lambda cur, tot, txt: progress.append((cur, tot, txt)))
        worker.finished_sig.connect(lambda ok, fail: finished.append((ok, fail)))
        with (
            patch("ui.tab_accounts.tiktok_metrics_collector.sync_account", side_effect=fake_sync),
            patch("core.vpn_manager.get_current_vpn_status", side_effect=[{"connected": False}, {"connected": True}]) as st_mock,
            patch("core.uploader.vpn_engine.disconnect_vpn", return_value=True) as disc_mock,
        ):
            worker.run()

        self.assertEqual([c["account_id"] for c in calls], [1, 2, 3])
        for c in calls:
            self.assertFalse(c["force_gpm"])
            self.assertTrue(c["close_browser_after"])
        self.assertEqual(finished, [(2, 1)])
        self.assertEqual(st_mock.call_count, 2)
        disc_mock.assert_called_once()
        self.assertEqual(disc_mock.call_args.kwargs["vpn_choice"], "ExpressVPN CLI")
        self.assertFalse(any(p[2].startswith("Đang đồng bộ") for p in progress))
        self.assertTrue(any("Đang quét ẩn US-1 (1/3)" in p[2] for p in progress))
        self.assertTrue(any("Đã quét US-3 (3/3)" in p[2] for p in progress))

    def test_43_sync_worker_keeps_preexisting_vpn_and_force_gpm_never_touches_vpn(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from ui.tab_accounts import SyncMetricsWorker

        _app = QApplication.instance() or QApplication([])
        accounts = [{"id": 1, "gpm_id": "gpm-1", "gpm_note": "US-1"}]

        worker_keep = SyncMetricsWorker(accounts, force_gpm=False)
        keep_done = []
        worker_keep.finished_sig.connect(lambda ok, fail: keep_done.append((ok, fail)))
        with (
            patch("ui.tab_accounts.tiktok_metrics_collector.sync_account", return_value={"success": True}),
            patch("core.vpn_manager.get_current_vpn_status", return_value={"connected": True}) as st_mock,
            patch("core.uploader.vpn_engine.disconnect_vpn") as disc_mock,
        ):
            worker_keep.run()
        self.assertEqual(keep_done, [(1, 0)])
        self.assertEqual(st_mock.call_count, 1)
        disc_mock.assert_not_called()

        worker_gpm = SyncMetricsWorker(accounts, force_gpm=True)
        gpm_done = []
        worker_gpm.finished_sig.connect(lambda ok, fail: gpm_done.append((ok, fail)))
        with (
            patch("ui.tab_accounts.tiktok_metrics_collector.sync_account", return_value={"success": True}) as sync_mock,
            patch("core.vpn_manager.get_current_vpn_status") as st_mock,
            patch("core.uploader.vpn_engine.disconnect_vpn") as disc_mock,
        ):
            worker_gpm.run()
        self.assertEqual(gpm_done, [(1, 0)])
        self.assertTrue(sync_mock.call_args.kwargs["force_gpm"])
        st_mock.assert_not_called()
        disc_mock.assert_not_called()

    def test_44_exit_cleanup_disconnects_vpn_keeps_split_config_and_cancel_stops_worker(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from core.uploader import vpn_engine
        from ui.tab_accounts import SyncMetricsWorker

        # Tắt tool: chỉ ngắt VPN, KHÔNG tắt/xóa cấu hình Split Tunnel
        with (
            patch.object(vpn_engine, "disconnect_vpn") as disc_mock,
            patch.object(vpn_engine, "set_expressvpn_split_mode") as split_mock,
        ):
            vpn_engine.restore_expressvpn_split_on_exit()
        disc_mock.assert_called_once_with("ExpressVPN")
        split_mock.assert_not_called()

        # Bấm Dừng / đóng tool: worker dừng hợp tác, không chạy tiếp nick sau
        _app = QApplication.instance() or QApplication([])
        accounts = [
            {"id": 1, "gpm_id": "gpm-1", "gpm_note": "US-1"},
            {"id": 2, "gpm_id": "gpm-2", "gpm_note": "US-2"},
        ]
        calls = []
        worker = SyncMetricsWorker(accounts, force_gpm=False)

        def fake_sync(**kwargs):
            calls.append(kwargs["account_id"])
            self.assertTrue(callable(kwargs.get("cancel_check")))
            worker.stop()
            return {"success": True}

        done = []
        worker.finished_sig.connect(lambda ok, fail: done.append((ok, fail)))
        with (
            patch("ui.tab_accounts.tiktok_metrics_collector.sync_account", side_effect=fake_sync),
            patch("core.vpn_manager.get_current_vpn_status", return_value={"connected": False}),
            patch("core.uploader.vpn_engine.disconnect_vpn") as worker_disc,
        ):
            worker.run()
        self.assertEqual(calls, [1])
        self.assertEqual(done, [(1, 0)])
        worker_disc.assert_called_once()

    def test_45_local_storage_permission_errors_fallback_without_losing_data(self):
        from unittest.mock import patch
        from core import safe_file_io
        from core.uploader import tiktok_studio, vpn_engine
        import config.settings as settings

        self.assertTrue(safe_file_io.is_local_storage_error(PermissionError(13, "Access is denied")))
        self.assertFalse(safe_file_io.is_local_storage_error(ConnectionResetError("connection reset")))

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            outputs = tp / "outputs"
            outputs.mkdir()
            progress = outputs / "TIEN_DO_DANG_VIDEO.json"
            progress.write_text(
                json.dumps({"US-OLD-1": {"videos": ["old.mp4"], "posted_files": []}}),
                encoding="utf-8",
            )
            saved_entry = {"videos": ["Part 1.mp4"], "posted_files": ["Part 1.mp4"]}
            progress_data = {"US-NEW-1": saved_entry}

            with patch.object(
                safe_file_io.os,
                "replace",
                side_effect=PermissionError(13, "Access is denied", "TIEN_DO_DANG_VIDEO.json"),
            ):
                tiktok_studio._merge_and_write_progress(
                    str(progress), "US-NEW-1", saved_entry, progress_data,
                )
                ok, err = safe_file_io.preflight_writable_file(progress)
            self.assertTrue(ok, err)
            persisted = json.loads(progress.read_text(encoding="utf-8"))
            self.assertIn("US-OLD-1", persisted)
            self.assertEqual(persisted["US-NEW-1"]["posted_files"], ["Part 1.mp4"])
            self.assertFalse(any(p.name.endswith(".tmp") for p in outputs.iterdir()))

            settings_file = tp / "app_settings.json"
            settings_file.write_text(json.dumps({"render_threads": 1}), encoding="utf-8")
            render_file = tp / "render_config.json"
            render_file.write_text(json.dumps({"split_count": "3~5"}), encoding="utf-8")
            with (
                patch.object(settings, "SETTINGS_FILE", settings_file),
                patch.object(settings, "RENDER_CFG_FILE", render_file),
                patch.object(safe_file_io.os, "replace", side_effect=PermissionError(13, "Access is denied")),
            ):
                self.assertTrue(settings.save_app_settings({"render_threads": 4}))
                self.assertTrue(settings.save_render_config({"split_count": "2~3"}))
            self.assertEqual(json.loads(settings_file.read_text(encoding="utf-8"))["render_threads"], 4)
            self.assertEqual(json.loads(render_file.read_text(encoding="utf-8"))["split_count"], "2~3")

            weights_file = tp / "vpn_daily_weights.json"
            weights_file.write_text("{}", encoding="utf-8")
            with (
                patch.object(vpn_engine, "get_daily_weights_file", return_value=weights_file),
                patch.object(safe_file_io.os, "replace", side_effect=PermissionError(13, "Access is denied")),
            ):
                vpn_engine._save_daily_weights({"date": "2026-12-25", "weights": {"US": 1.0}})
            self.assertEqual(
                json.loads(weights_file.read_text(encoding="utf-8")),
                {"date": "2026-12-25", "weights": {"US": 1.0}},
            )
            self.assertFalse(any(p.name.endswith(".tmp") for p in tp.iterdir()))

            # Nếu cả replace lẫn ghi đè trực tiếp đều bị chặn -> báo LocalStorageError rõ ràng
            with (
                patch.object(safe_file_io.os, "replace", side_effect=PermissionError(13, "Access is denied")),
                patch.object(safe_file_io, "_write_in_place", side_effect=PermissionError(13, "Access is denied")),
            ):
                with self.assertRaises(tiktok_studio.LocalStorageError):
                    tiktok_studio._merge_and_write_progress(
                        str(progress), "US-NEW-2", {"videos": [], "posted_files": []}, {},
                    )
                ok2, _err2 = safe_file_io.preflight_writable_file(progress)
            self.assertFalse(ok2)

    def test_46_local_storage_error_skips_vpn_switch_and_duplicate_retry(self):
        import time
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from core import safe_file_io
        from core.uploader import tiktok_studio
        from ui import tab_upload

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "outputs"
            d = root / "US-91-1" / "vid"
            d.mkdir(parents=True)
            (d / "Part 1.mp4").write_bytes(b"mp4")
            progress = root / "TIEN_DO_DANG_VIDEO.json"
            progress.write_text(json.dumps({"US-OLD-1": {"videos": []}}), encoding="utf-8")

            with patch.object(safe_file_io.os, "replace", side_effect=PermissionError(13, "Access is denied")):
                ok, err = tiktok_studio.preflight_upload_progress(str(d))
            self.assertTrue(ok, err)
            self.assertEqual(json.loads(progress.read_text(encoding="utf-8")), {"US-OLD-1": {"videos": []}})

            item = {
                "name": "US-91-1",
                "path": str(d),
                "in_progress": True,
                "so_part": 1,
                "_upload_started_ts": time.monotonic(),
            }
            worker = tab_upload.MercedesUploadWorker(
                "US-91-1",
                "ExpressVPN CLI",
                str(d),
                "http://127.0.0.1:19995",
                schedule_days=2,
                slot_idx=1,
                total_slots=1,
                target_item=item,
            )
            done = []
            worker.task_done.connect(lambda success, msg, slot, target: done.append((success, msg, slot, target)))
            with (
                patch.object(tiktok_studio, "preflight_upload_progress", return_value=(False, "Access is denied")),
                patch.object(tab_upload.v32_vpn, "start_vpn_stage") as vpn_stage,
            ):
                worker.run()
            vpn_stage.assert_not_called()
            self.assertFalse(done[0][0])
            self.assertIn("LOCAL_STORAGE_ERROR", done[0][1])

            fake = SimpleNamespace(
                workers={},
                active_regions={},
                all_folders=[item],
                is_running_batch=False,
                log=Mock(),
                render_page=Mock(),
                _sort_folders=Mock(),
                _mark_error=Mock(),
                _get_batch_total_channels=Mock(return_value=1),
                _is_overlapped_pipeline_mode=Mock(return_value=False),
                _retire_worker=Mock(),
            )
            with (
                patch.object(tab_upload.db_manager, "find_account_by_note", return_value={}),
                patch.object(tab_upload, "_send_tele", Mock()) as tele,
                patch.object(tab_upload.v32_vpn, "mark_current_vpn_failed") as mark_vpn,
            ):
                tab_upload.TabUpload.on_worker_finished(
                    fake,
                    False,
                    "LOCAL_STORAGE_ERROR:US-91-1:Access is denied",
                    1,
                    item,
                )
            mark_vpn.assert_not_called()
            fake._mark_error.assert_called_once()
            mark_args = fake._mark_error.call_args[0]
            self.assertEqual(mark_args[1], "LOG_LOI_DANG.txt")
            self.assertEqual(mark_args[2], "error_skipped")
            self.assertNotIn("upload_retries", item)
            tele.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
