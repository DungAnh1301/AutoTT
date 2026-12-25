# -*- coding: utf-8 -*-
"""
Tab Upload - Đăng TikTok Studio (v32 Pro / v33.8.117).
Tích hợp nguyên bản:
- VPN-only GPM (mode: include, defaultRoute: false) + NLA Registry Clean + IP Guard trong Chrome GPM
- 3 chế độ VPN: ExpressVPN CLI (1 luồng) | HMA Proxy Farm (đa luồng) | ExpressVPN Proxy Farm
- Đa luồng chia lưới ô (1..10), chống trùng vùng IP, tự động retry 3 lần đổi VPN
- 2 kiểu đăng: Từng Part (Sequential) / Đa Tab (Multi-Tab), Turbo Mode, Chrome đi theo màn hình Tool
- Quét kho outputs/<MÃ_NICK>/<HH-dd-mm>/, menu chuột phải Hồi Sinh nick, tự dọn .mp4 & báo Telegram
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSignalBlocker, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from config.settings import (
    BASE_DIR, DEFAULT_GPM_URL, OUTPUTS_DIR, UPLOAD_CFG_FILE, load_app_settings,
    load_upload_config, save_upload_config,
)
from core.safe_file_io import is_local_storage_error, safe_atomic_write_json
from core.telegram_notifier import telegram_notifier
from core.uploader import gpm_runtime as v32_gpm
from core.uploader import vpn_engine as v32_vpn
from data.db_manager import db_manager
from ui.ui_throttler import LogBatchBuffer, VirtualizedTableView
from ui.models.upload_model import UploadQueueTableModel, UploadQueueDelegate


def _queue_metrics(account):
    return {
        "followers": int(account.get("followers") or 0),
        "views_7d": int(account.get("views_7d") or 0),
        "views_30d_checked_at": account.get("views_30d_checked_at"),
        "studio_views_7d": account.get("studio_views_7d"),
        "studio_views_7d_checked_at": account.get("studio_views_7d_checked_at"),
    }


def _send_tele(msg: str, photo_path: str = ""):
    """Gửi Telegram (kèm ảnh avatar nếu có) chạy ngầm, tuyệt đối không làm đơ luồng giao diện."""
    def _bg():
        try:
            if photo_path and os.path.isfile(photo_path):
                telegram_notifier.send_photo(photo_path, caption=msg)
            else:
                telegram_notifier.send_message(msg)
        except Exception:
            pass
    threading.Thread(target=_bg, daemon=True).start()


def _format_upload_duration_vi(seconds: float) -> str:
    """Định dạng thời gian đăng ra 'X phút Y giây' rõ ràng cho thông báo Telegram & Log."""
    total_sec = max(0, int(round(float(seconds or 0))))
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs} giờ {mins:02d} phút {secs:02d} giây"
    return f"{mins} phút {secs:02d} giây"


class MercedesUploadWorker(QThread):
    """Worker 3 giai đoạn (VPN -> GPM -> TikTok Uploader Turbo) chuẩn v32 Pro."""

    task_done = Signal(bool, str, int, dict)
    log_msg = Signal(str)
    metrics_saved = Signal(str)

    def __init__(
        self,
        ma_note: str,
        vpn_choice: str,
        folder_path: str,
        api_url: str,
        schedule_days: int = 2,
        country_code: Optional[str] = None,
        slot_idx: int = 1,
        total_slots: int = 1,
        target_item: Optional[Dict[str, Any]] = None,
        target_region: Optional[str] = None,
        use_turbo: bool = True,
        upload_mode: str = "sequential",
        gpm_name: Optional[str] = None,
        gpm_uuid: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.ma_note = ma_note
        self.vpn_choice = vpn_choice
        self.folder_path = folder_path
        self.api_url = api_url
        self.schedule_days = max(0, int(schedule_days))
        self.country_code = country_code
        self.slot_idx = int(slot_idx)
        self.total_slots = max(1, int(total_slots))
        self.target_item = target_item or {}
        self.target_region = target_region
        self.use_turbo = bool(use_turbo)
        self.upload_mode = str(upload_mode or "sequential")
        self.gpm_name = gpm_name
        self.gpm_uuid = gpm_uuid
        self._is_stopped = False

    def stop(self):
        self._is_stopped = True

    def run(self):
        t_channel_start = time.monotonic()
        self.target_item["_upload_started_ts"] = t_channel_start
        browser_data = None
        prefix = f"[Ô {self.slot_idx}/{self.total_slots} | {self.ma_note}] "

        class _LogAdapter:
            def __init__(self, sig, pfx):
                self.sig = sig
                self.pfx = pfx

            def __call__(self, txt):
                self.sig.emit(f"{self.pfx}{txt}")

            def emit(self, txt):
                self.sig.emit(f"{self.pfx}{txt}")

        smart_logger = _LogAdapter(self.log_msg, prefix)

        try:
            if self._is_stopped:
                self.task_done.emit(False, "🛑 Đã hủy.", self.slot_idx, self.target_item)
                return

            # Kiểm tra quyền ghi sổ tiến độ trước khi bật VPN/mở GPM
            try:
                from core.uploader import tiktok_studio as v32_turbo_preflight
                prog_ok, prog_err = v32_turbo_preflight.preflight_upload_progress(self.folder_path)
            except Exception as exc:
                prog_ok, prog_err = False, str(exc)
            if not prog_ok:
                detail = f"Không ghi được sổ tiến độ: {prog_err}"
                smart_logger.emit(
                    f"❌ [LỖI LƯU FILE CỤC BỘ] {detail}. "
                    "Dừng kênh, giữ nguyên VPN, không tự đăng lại để tránh trùng."
                )
                self.task_done.emit(
                    False,
                    f"LOCAL_STORAGE_ERROR:{self.ma_note}:{detail}",
                    self.slot_idx,
                    self.target_item,
                )
                return

            # --- GIAI ĐOẠN 1: VPN ---
            success, msg = v32_vpn.start_vpn_stage(
                self.ma_note,
                self.vpn_choice,
                smart_logger,
                country_code=self.country_code,
                thread_id=self.slot_idx,
                target_region=self.target_region,
            )
            if not success and not self._is_stopped:
                smart_logger.emit(f"⚠️ [VPN] Lần 1 chưa thông ({msg}). Thử lại lần 2 sau 2s...")
                time.sleep(2.0)
                if self._is_stopped:
                    self.task_done.emit(False, "🛑 Đã hủy.", self.slot_idx, self.target_item)
                    return
                success, msg = v32_vpn.start_vpn_stage(
                    self.ma_note,
                    self.vpn_choice,
                    smart_logger,
                    country_code=self.country_code,
                    thread_id=self.slot_idx,
                    target_region=self.target_region,
                )

            if not success:
                smart_logger.emit(f"🚨 [BẢO VỆ NICK] Chặn upload '{self.ma_note}' vì chưa qua VPN!")
                self.task_done.emit(False, f"❌ Lỗi VPN: {msg}", self.slot_idx, self.target_item)
                return

            proxy_arg = msg if (isinstance(msg, str) and "127.0.0.1:" in msg) else None
            if not self._is_stopped:
                time.sleep(2.0)
            if self._is_stopped:
                try:
                    smart_logger.emit(f"🔌 [VPN] Đang ngắt ExpressVPN & khôi phục IP gốc cho {self.ma_note}...")
                    v32_vpn.disconnect_vpn(self.vpn_choice, smart_logger, thread_id=self.slot_idx)
                except Exception:
                    pass
                self.task_done.emit(False, "🛑 Đã hủy.", self.slot_idx, self.target_item)
                return

            # --- GIAI ĐOẠN 2: MỞ GPM ---
            from core.gpm_service import gpm_service, auto_detect_gpm_url
            if not (self.api_url and v32_gpm.check_gpm_alive(self.api_url)):
                detected = auto_detect_gpm_url()
                if detected:
                    gpm_service.base_url = detected
                    self.api_url = detected
                else:
                    try:
                        gpm_service.ensure_gpm_running()
                        if gpm_service.base_url:
                            self.api_url = gpm_service.base_url
                    except Exception:
                        pass

            if self._is_stopped:
                v32_vpn.disconnect_vpn(self.vpn_choice, smart_logger, thread_id=self.slot_idx)
                self.task_done.emit(False, "🛑 Đã hủy.", self.slot_idx, self.target_item)
                return
            smart_logger.emit(f"🚀 [GPM] Đang mở profile {self.ma_note} (Ô {self.slot_idx}/{self.total_slots})...")
            ok, browser_data = v32_gpm.open_gpm_profile(
                self.ma_note,
                smart_logger,
                self.api_url,
                close_prev=False,
                raw_gpm_name=self.gpm_name,
                proxy=proxy_arg,
                slot_idx=self.slot_idx,
                total_slots=self.total_slots,
                gpm_uuid=self.gpm_uuid,
            )
            if ok and isinstance(browser_data, dict) and browser_data.get("id"):
                try:
                    db_manager.update_account_gpm_uuid(self.ma_note, str(browser_data["id"]))
                except Exception:
                    pass
            if not ok:
                try:
                    smart_logger.emit(f"🔌 [VPN] Đang ngắt ExpressVPN & khôi phục IP gốc cho {self.ma_note}...")
                    v32_vpn.disconnect_vpn(self.vpn_choice, smart_logger, thread_id=self.slot_idx)
                except Exception:
                    pass
                if "GPM_NOT_FOUND" in str(browser_data):
                    self.task_done.emit(False, f"GPM_NOT_FOUND:{self.ma_note}", self.slot_idx, self.target_item)
                else:
                    self.task_done.emit(False, f"❌ Lỗi GPM: {browser_data}", self.slot_idx, self.target_item)
                return

            # --- GIAI ĐOẠN 3: UPLOAD TIKTOK STUDIO TURBO ---
            actual_video_path = self.folder_path
            if not self.target_item.get("render_session_id") and os.path.isdir(self.folder_path):
                has_root_media = any(f.lower().endswith(".mp4") for f in os.listdir(self.folder_path))
                if not has_root_media:
                    for item in sorted(os.listdir(self.folder_path)):
                        sub_p = os.path.join(self.folder_path, item)
                        if os.path.isdir(sub_p) and "del_output" not in item.lower():
                            if any(f.lower().endswith(".mp4") for f in os.listdir(sub_p)):
                                actual_video_path = sub_p
                                break

            result = False
            try:
                if self._is_stopped:
                    self.task_done.emit(False, "🛑 Đã hủy.", self.slot_idx, self.target_item)
                    return
                smart_logger.emit("🏁 [UPLOAD] Bắt đầu TikTok Studio Turbo...")
                from core.uploader import tiktok_studio as v32_turbo
                result = v32_turbo.start_upload_process(
                    browser_data["port"],
                    actual_video_path,
                    smart_logger,
                    browser_data.get("driver"),
                    self.ma_note,
                    False,
                    self.schedule_days,
                    slot_idx=self.slot_idx,
                    total_slots=self.total_slots,
                    upload_mode=self.upload_mode,
                    on_metrics_saved=self.metrics_saved.emit,
                )
                try:
                    self.target_item["_vpn_tele_snapshot"] = v32_vpn.get_current_vpn_tele_status()
                except Exception:
                    pass
            finally:
                smart_logger.emit(f"🧹 [DỌN DẸP] Đóng Chrome & dọn card ảo cho {self.ma_note}...")
                try:
                    if browser_data and browser_data.get("id"):
                        v32_gpm.close_gpm_profile(
                            browser_data["id"],
                            browser_data.get("remote_port", browser_data.get("port")),
                            smart_logger,
                            self.api_url,
                            clean_proxy=bool(proxy_arg),
                        )
                except Exception:
                    pass
                try:
                    smart_logger.emit(f"🔌 [VPN] Đang ngắt ExpressVPN & khôi phục IP gốc cho {self.ma_note}...")
                    v32_vpn.disconnect_vpn(self.vpn_choice, smart_logger, thread_id=self.slot_idx)
                except Exception:
                    pass

            if isinstance(result, str) and result.startswith("LOCAL_STORAGE_ERROR"):
                self.task_done.emit(False, f"LOCAL_STORAGE_ERROR:{self.ma_note}:{result}", self.slot_idx, self.target_item)
            elif result == "NEED_LOGIN":
                self.task_done.emit(False, f"NEED_LOGIN:{self.ma_note}", self.slot_idx, self.target_item)
            elif result == "CHROME_CRASHED":
                self.task_done.emit(False, f"CHROME_CRASHED:{self.ma_note}", self.slot_idx, self.target_item)
            elif result is True or result == "SUCCESS":
                self.task_done.emit(True, f"✅ Đăng xong {self.ma_note}!", self.slot_idx, self.target_item)
            else:
                self.task_done.emit(False, f"❌ Upload chưa hoàn tất ({result})", self.slot_idx, self.target_item)
        except Exception as exc:
            if is_local_storage_error(exc):
                smart_logger.emit(f"❌ [LỖI LƯU FILE CỤC BỘ] {exc}")
                self.task_done.emit(
                    False,
                    f"LOCAL_STORAGE_ERROR:{self.ma_note}:{exc}",
                    self.slot_idx,
                    self.target_item,
                )
            else:
                self.task_done.emit(False, f"❌ Lỗi worker: {exc}", self.slot_idx, self.target_item)


class TabUpload(QWidget):
    """Tab Đăng TikTok Studio — Thiết kế gọn, chữ ngắn, không che chữ."""
    account_uploaded_signal = Signal(str)
    upload_config_changed_signal = Signal()
    session_changed_signal = Signal()
    session_stopped_signal = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.all_folders: List[Dict[str, Any]] = []
        self.workers: Dict[int, MercedesUploadWorker] = {}
        self._retired_workers = set()
        self._cleanup_thread = None
        self._cleanup_timer = QTimer(self)
        self._cleanup_timer.setInterval(150)
        self._cleanup_timer.timeout.connect(self._check_cleanup)
        self.active_regions: Dict[int, str] = {}
        self.is_running_batch = False
        self._is_pipeline_upload_batch = False
        self.session_busy = False
        self._session_id = 0
        self._session_started_ns = 0
        self._session_accounts = {}
        self._session_folders = {}
        self._producer_scan_pending = False
        self._producer_generation = 0
        self._batch_started_tele = False
        self._batch_started_ts: Optional[float] = None
        self._batch_done_count: int = 0
        self._batch_initial_total: int = 0
        self.current_page = 0
        self.page_size = 10
        self._last_log_ts: Optional[float] = None
        self._batch_paused_midway = False
        self._batch_accumulated_sec = 0.0
        self.custom_outdir = str(OUTPUTS_DIR)
        self._scan_worker = None
        self._pending_rescan = False
        self._scan_done_processed = False
        self._scan_done_cbs = []

        self.init_ui()
        self.load_settings()
        self.scan_outputs()

    def _retire_worker(self, worker: MercedesUploadWorker):
        if not worker or not worker.isRunning():
            return
        self._retired_workers.add(worker)
        worker.finished.connect(lambda: self._retired_workers.discard(worker))
        if not worker.isRunning():
            self._retired_workers.discard(worker)

    @property
    def cleanup_busy(self):
        return self._cleanup_thread is not None

    def _start_cleanup(self, cleanup):
        self._cleanup_thread = threading.Thread(target=cleanup, daemon=True)
        self._cleanup_thread.start()
        self.btn_start.setEnabled(False)
        self._cleanup_timer.start()

    def _check_cleanup(self):
        if not self.cleanup_busy or self._cleanup_thread.is_alive():
            return
        if any(worker.isRunning() for worker in tuple(self._retired_workers)):
            return
        self._cleanup_timer.stop()
        self._cleanup_thread = None
        self.btn_start.setEnabled(not self.is_running_batch and not self.session_busy)
        self.session_changed_signal.emit()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # 1. Thanh thao tác siêu gọn (Toàn bộ cấu hình VPN/Ngày/Kho/Turbo đã chuyển sang Tab Quét & Render)
        hdr = QHBoxLayout()
        hdr.setSpacing(6)

        self.btn_start = QPushButton("▶️ Đăng")
        self.btn_start.setProperty("class", "btn-success")
        self.btn_start.setMinimumWidth(86)
        self.btn_start.clicked.connect(self.start_stage_1)
        hdr.addWidget(self.btn_start)

        self.btn_stop = QPushButton("⏹️ Dừng")
        self.btn_stop.setProperty("class", "btn-danger")
        self.btn_stop.setMinimumWidth(70)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_upload)
        hdr.addWidget(self.btn_stop)

        self.btn_vpn_opt = QPushButton("🛡️ VPN-Only")
        self.btn_vpn_opt.setToolTip("Kiểm tra / kích hoạt chế độ chỉ trình duyệt GPM đi qua VPN & dọn card mạng ảo")
        self.btn_vpn_opt.clicked.connect(self.action_optimize_vpn)
        self.btn_vpn_opt.setVisible(False)

        self.btn_fix_vpn = QPushButton("🔄 Fix Xoay VPN")
        self.btn_fix_vpn.setToolTip("Dọn sạch card mạng ảo ExpressVPNWintun bị kẹt trong Windows & khởi động lại ExpressVPN")
        self.btn_fix_vpn.clicked.connect(self.action_fix_stuck_vpn)
        self.btn_fix_vpn.setVisible(False)

        hdr.addStretch()

        btn_scan = QPushButton("🔄 Quét")
        btn_scan.clicked.connect(lambda: self.scan_outputs(silent_log=False))
        hdr.addWidget(btn_scan)

        btn_trace = QPushButton("📋 Trace Log")
        btn_trace.clicked.connect(self.open_trace_log)
        hdr.addWidget(btn_trace)

        btn_open = QPushButton("📂 Outputs")
        btn_open.clicked.connect(self.open_outputs_dir)
        hdr.addWidget(btn_open)

        btn_exp1 = QPushButton("📄 1N")
        btn_exp1.setToolTip("Xuất danh sách các lô <= 4 Part")
        btn_exp1.clicked.connect(self.export_channels_1day)
        hdr.addWidget(btn_exp1)
        root.addLayout(hdr)

        # 2. Card Cấu Hình ẩn (giữ đồng bộ ngầm từ Tab Quét & Render để Tab Đăng chỉ hiện Bảng + Log cực thoáng!)
        cfg_card = QFrame()
        cfg_card.setVisible(False)
        cfg_card.setStyleSheet(
            "QFrame { background-color: #101720; border: 1px solid #1e2c3a; border-radius: 6px; }"
            "QLabel { border: none; color: #cbd5e1; font-size: 11px; font-weight: 600; }"
        )
        cfg_v = QVBoxLayout(cfg_card)
        cfg_v.setContentsMargins(8, 6, 8, 6)
        cfg_v.setSpacing(5)

        row1 = QHBoxLayout()
        row1.setSpacing(6)

        row1.addWidget(QLabel("VPN:"))
        self.vpn_choice = QComboBox()
        self.vpn_choice.setMinimumWidth(155)
        self.vpn_choice.addItems([
            "ExpressVPN CLI",
            "HMA Proxy Farm",
            "ExpressVPN Proxy Farm",
        ])
        self.vpn_choice.currentTextChanged.connect(self._on_vpn_choice_changed)
        row1.addWidget(self.vpn_choice)

        self.lbl_parallel = QLabel("Luồng:")
        row1.addWidget(self.lbl_parallel)
        self.spin_parallel = QSpinBox()
        self.spin_parallel.setRange(1, 10)
        self.spin_parallel.setValue(1)
        self.spin_parallel.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.spin_parallel.setAlignment(Qt.AlignCenter)
        self.spin_parallel.setFixedWidth(44)
        self.spin_parallel.valueChanged.connect(lambda _: self.save_settings())
        row1.addWidget(self.spin_parallel)

        row1.addWidget(QLabel("Kiểu:"))
        self.cbo_upload_mode = QComboBox()
        self.cbo_upload_mode.setMinimumWidth(105)
        self.cbo_upload_mode.addItems(["⏩ Từng Part"])
        self.cbo_upload_mode.currentIndexChanged.connect(lambda _: self.save_settings())
        row1.addWidget(self.cbo_upload_mode)

        row1.addWidget(QLabel("Lịch:"))
        self.spin_days = QSpinBox()
        self.spin_days.setRange(0, 10)
        self.spin_days.setSpecialValueText("Ngay")
        self.spin_days.setToolTip("Ngay (0) = Đăng ngay lập tức từng Part (không hẹn giờ, không chia ngày); 1..10 = Chia lịch N ngày")
        self.spin_days.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.spin_days.setAlignment(Qt.AlignCenter)
        self.spin_days.setFixedWidth(50)
        self.spin_days.valueChanged.connect(lambda _: self.save_settings())
        row1.addWidget(self.spin_days)

        self.btn_hma = QPushButton("⚡ HMA")
        self.btn_hma.clicked.connect(self.action_activate_hma)
        row1.addWidget(self.btn_hma)

        self.btn_browse = QPushButton("📁 Kho")
        self.btn_browse.clicked.connect(self.browse_custom_folder)
        row1.addWidget(self.btn_browse)

        self.chk_turbo = QCheckBox("⚡ Turbo")
        self.chk_turbo.setChecked(True)
        self.chk_turbo.stateChanged.connect(lambda _: self.save_settings())
        row1.addWidget(self.chk_turbo)

        self.chk_hide_desktop2 = QCheckBox("🙈 Desktop 2")
        self.chk_hide_desktop2.setChecked(False)
        self.chk_hide_desktop2.setToolTip("Bật để ẩn Chrome sang Desktop 2; bỏ tích để hiện Chrome trực tiếp trên màn hình chính")
        self.chk_hide_desktop2.stateChanged.connect(lambda _: self._on_hide_desktop2_changed(live_move=True))
        row1.addWidget(self.chk_hide_desktop2)

        self.chk_follow_gui = QCheckBox("🪟 Theo Tool")
        self.chk_follow_gui.setChecked(True)
        self.chk_follow_gui.setEnabled(False)
        self.chk_follow_gui.stateChanged.connect(lambda _: self._on_follow_gui_changed())
        row1.addWidget(self.chk_follow_gui)

        row1.addStretch()

        self.lbl_kho = QLabel("")
        self.lbl_kho.setVisible(False)
        cfg_v.addLayout(row1)

        root.addWidget(cfg_card)

        # 3. Bảng Lô Video + Log chia ngang gọn gàng (Không kéo dài dọc!)
        from PySide6.QtWidgets import QSplitter
        up_split = QSplitter(Qt.Horizontal)

        left_q = QWidget()
        lqv = QVBoxLayout(left_q)
        lqv.setContentsMargins(0, 0, 4, 0)
        lqv.setSpacing(5)

        self._avatar_cache: Dict[str, QPixmap] = {}
        self.queue_model = UploadQueueTableModel(self)
        self.table = VirtualizedTableView(default_row_height=36, parent=self)
        self.table.setModel(self.queue_model)
        self.queue_delegate = UploadQueueDelegate(self.table, avatar_cache=self._avatar_cache)
        self.table.setItemDelegate(self.queue_delegate)
        self.queue_delegate.link_clicked.connect(lambda u: QDesktopServices.openUrl(QUrl(u)))
        self.queue_delegate.open_folder_clicked.connect(self._on_open_folder_row)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_context_menu)
        self.table.doubleClicked.connect(lambda idx: self._on_table_double_clicked(idx.row(), idx.column()))

        h = self.table.horizontalHeader()
        h.setMinimumSectionSize(30)
        h.setSectionResizeMode(0, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 72)
        h.setSectionResizeMode(1, QHeaderView.Interactive)
        self.table.setColumnWidth(1, 96)
        h.setSectionResizeMode(2, QHeaderView.Stretch)
        h.setSectionResizeMode(3, QHeaderView.Stretch)
        h.setSectionResizeMode(4, QHeaderView.Interactive)
        self.table.setColumnWidth(4, 58)
        h.setSectionResizeMode(5, QHeaderView.Interactive)
        self.table.setColumnWidth(5, 64)
        h.setSectionResizeMode(6, QHeaderView.Fixed)
        self.table.setColumnWidth(6, 48)
        h.setSectionResizeMode(7, QHeaderView.Fixed)
        self.table.setColumnWidth(7, 128)
        h.setSectionResizeMode(8, QHeaderView.Fixed)
        self.table.setColumnWidth(8, 38)
        h.setSectionResizeMode(9, QHeaderView.Interactive)
        self.table.setColumnWidth(9, 64)
        h.moveSection(9, 6)
        lqv.addWidget(self.table, 1)

        pg_row = QHBoxLayout()
        pg_row.setSpacing(6)
        self.btn_prev = QPushButton("⬅️")
        self.btn_prev.setFixedWidth(32)
        self.btn_prev.clicked.connect(lambda: self.change_page(-1))
        self.lbl_summary = QLabel("")
        self.lbl_summary.setTextFormat(Qt.RichText)
        self.lbl_summary.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.lbl_summary.setStyleSheet("font-size: 11px;")
        self.lbl_page = QLabel("1/1")
        self.lbl_page.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        self.lbl_page.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 600;")
        self.btn_next = QPushButton("➡️")
        self.btn_next.setFixedWidth(32)
        self.btn_next.clicked.connect(lambda: self.change_page(1))
        pg_row.addWidget(self.btn_prev)
        pg_row.addWidget(self.lbl_summary, 1)
        pg_row.addWidget(self.lbl_page)
        pg_row.addWidget(self.btn_next)
        lqv.addLayout(pg_row)
        up_split.addWidget(left_q)

        # 4. Log Console đặt bên phải (Không kéo dài chiều cao cửa sổ!)
        right_log = QWidget()
        rlv = QVBoxLayout(right_log)
        rlv.setContentsMargins(4, 0, 0, 0)
        rlv.setSpacing(5)

        log_hdr = QHBoxLayout()
        lbl_log = QLabel("📜 Nhật Ký Upload")
        lbl_log.setStyleSheet("font-weight: 700; color: #34d399; font-size: 11px;")
        log_hdr.addWidget(lbl_log)
        log_hdr.addStretch()
        btn_clr = QPushButton("🧹 Xóa")
        btn_clr.clicked.connect(self.clear_log)
        log_hdr.addWidget(btn_clr)
        rlv.addLayout(log_hdr)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(500)
        self.txt_log.setStyleSheet(
            "background-color: #080c10; color: #cbd5e1; font-family: Consolas, monospace; font-size: 11px; border: 1px solid #1e2c3a;"
        )
        self._log_buffer = LogBatchBuffer(self.txt_log, interval_ms=90, parent=self)
        rlv.addWidget(self.txt_log, 1)
        up_split.addWidget(right_log)

        up_split.setStretchFactor(0, 7)
        up_split.setStretchFactor(1, 3)
        root.addWidget(up_split, 1)

        self._refresh_status_badges()

    def _open_country_manager(self):
        from ui.dialog_manage_countries import ManageCountriesDialog
        dlg = ManageCountriesDialog(self)
        dlg.exec()
        win = self.window()
        if hasattr(win, "_notify_countries_updated"):
            win._notify_countries_updated()

    def _refresh_status_badges(self):
        try:
            opt_ok = v32_vpn.has_full_vpn_optimization()
            if opt_ok:
                self.btn_vpn_opt.setText("✅ VPN-Only")
                self.btn_vpn_opt.setStyleSheet("color: #10b981; font-weight: 600;")
            else:
                self.btn_vpn_opt.setText("⚠️ VPN-Only")
                self.btn_vpn_opt.setStyleSheet("color: #fbbf24; font-weight: 600;")
        except Exception:
            pass

        try:
            hma_ok, _ = v32_vpn.check_hma_status()
            is_hma = "hma" in self.vpn_choice.currentText().lower()
            self.btn_hma.setVisible(is_hma and not hma_ok)
        except Exception:
            self.btn_hma.setVisible(False)

        self.lbl_kho.setText(f"Kho: {self.custom_outdir}")

    def action_optimize_vpn(self):
        ok, detail = v32_vpn.grant_expressvpn_networklist_permission_uac()
        if ok:
            threading.Thread(target=v32_vpn.ensure_gpm_vpn_only_on_startup, daemon=True).start()
            QMessageBox.information(self, "Thành công", detail)
        else:
            QMessageBox.warning(self, "Chú ý", detail)
        self._refresh_status_badges()

    def action_fix_stuck_vpn(self):
        ghost_cnt = v32_vpn.count_ghost_expressvpn_wintun_devices()
        reply = QMessageBox.question(
            self,
            "🔄 Fix Xoay ExpressVPN (Dọn Card Ảo Wintun)",
            f"Hiện phát hiện <b>{ghost_cnt}</b> card mạng ảo <code>ExpressVPNWintun</code> đang tồn đọng trong Windows.<br><br>"
            "Hệ thống sẽ dọn sạch toàn bộ card ảo bị kẹt, dọn NetworkList và khởi động lại ExpressVpnService "
            "(chọn <b>Yes</b> trên bảng UAC Windows nếu được hỏi — không cần khởi động lại máy tính).<br><br>"
            "Bạn có muốn chạy ngay không?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return
        self.log(f"🧹 [FIX VPN] Bắt đầu dọn {ghost_cnt} card ảo ExpressVPNWintun & khởi động lại ExpressVpnService...")
        ok, detail = v32_vpn.cleanup_ghost_expressvpn_wintun_devices(allow_uac=True, log_func=self.log)
        if ok:
            QMessageBox.information(self, "Đã thông lại ExpressVPN", detail)
        else:
            QMessageBox.warning(self, "Chưa hoàn tất", detail)

    def action_activate_hma(self):
        ok, msg = v32_vpn.activate_hma(self.log)
        if ok:
            QMessageBox.information(self, "HMA", msg)
        else:
            QMessageBox.warning(self, "HMA", msg)
        self._refresh_status_badges()

    def _on_hide_desktop2_changed(self, live_move: bool = False):
        is_hide = bool(self.chk_hide_desktop2.isChecked())
        self.chk_follow_gui.setEnabled(not is_hide)
        try:
            v32_gpm.set_hide_desktop2(is_hide)
        except Exception:
            pass
        if live_move:
            self.save_settings()
        if live_move and os.name == "nt":
            target_d = 2 if is_hide else 1
            def _move_now():
                try:
                    from core.uploader.virtual_desktop import move_all_gpm_windows_to_desktop
                    move_all_gpm_windows_to_desktop(desktop_number_1based=target_d)
                except Exception:
                    pass
            threading.Thread(target=_move_now, daemon=True).start()

    def _on_follow_gui_changed(self):
        try:
            v32_gpm.set_tool_main_window(self.window(), enable_follow=self.chk_follow_gui.isChecked())
        except Exception:
            pass
        self.save_settings()

    def _on_vpn_choice_changed(self, text: str, *, persist: bool = True):
        t_low = (text or "").lower()
        if "cli" in t_low:
            self.spin_parallel.blockSignals(True)
            self.spin_parallel.setValue(1)
            self.spin_parallel.setEnabled(False)
            self.spin_parallel.blockSignals(False)
            self.lbl_parallel.setVisible(False)
            self.spin_parallel.setVisible(False)
            if persist or getattr(self, "_saved_upload", {}).get("vpn_choice", text) != text:
                threading.Thread(target=v32_vpn.stop_all_proxies, daemon=True).start()
        else:
            self.spin_parallel.setEnabled(True)
            self.lbl_parallel.setVisible(True)
            self.spin_parallel.setVisible(True)
        self._refresh_status_badges()
        if persist:
            self.save_settings()

    def browse_custom_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục Kho Outputs", self.custom_outdir)
        if d:
            self.custom_outdir = d
            self._batch_paused_midway = False
            self._batch_initial_total = 0
            self._batch_done_count = 0
            self._batch_accumulated_sec = 0.0
            self.save_settings()
            self._refresh_status_badges()
            self.scan_outputs()

    def open_outputs_dir(self):
        os.makedirs(self.custom_outdir, exist_ok=True)
        os.startfile(self.custom_outdir)

    def open_trace_log(self):
        from core.crash_logger import PIPELINE_TRACE_LOG_PATH, trace_log
        if not PIPELINE_TRACE_LOG_PATH.exists():
            trace_log("SYSTEM", "Khởi tạo file nhật ký chi tiết pipeline_trace.log")
        try:
            os.startfile(str(PIPELINE_TRACE_LOG_PATH))
        except Exception:
            pass

    def clear_log(self):
        self._last_log_ts = None
        self._log_buffer.clear()

    def log(self, text: str):
        now = time.monotonic()
        delta_s = (now - self._last_log_ts) if self._last_log_ts is not None else None
        delta = f" | +{delta_s:.1f}s" if delta_s is not None else ""
        self._last_log_ts = now
        ts = datetime.now().strftime("%H:%M:%S")
        clean = (text or "").lstrip("\n")
        line = f"[{ts}{delta}] {clean}"
        self._log_buffer.push(line)
        self._update_live_part_from_log(clean)
        try:
            from core.crash_logger import trace_log
            trace_log("UPLOAD", f"{clean}" + (f" (+{delta_s:.2f}s)" if delta_s is not None else ""))
        except Exception:
            pass

    def _refresh_upload_metrics(self, note: str):
        account = db_manager.find_account_by_note(note)
        if not account:
            return
        for index, item in enumerate(self.all_folders):
            if item.get("name") == note:
                item.update(_queue_metrics(account))
                self.queue_model.notify_row_changed(index - self.current_page * self.page_size)

    def _update_live_part_from_log(self, clean_log: str):
        """Cập nhật trực tiếp số Part đang đăng trên dòng active (VD: ⚡ Ô 1 • P3/9) mà không nháy bảng."""
        if "[Ô " not in clean_log or "Part " not in clean_log:
            return
        m_note = re.match(r"^\[Ô\s+\d+/\d+\s*\|\s*([^\]]+)\]", clean_log)
        if not m_note:
            return
        note_key = m_note.group(1).strip()
        m_part = re.search(r"\[XỬ LÝ PART\s+(\d+)\]|Part\s+(\d+):\s*CHỐT ĐƠN", clean_log)
        if not m_part:
            return
        part_num = int(m_part.group(1) or m_part.group(2) or 0)
        if part_num <= 0:
            return
        for idx, it in enumerate(self.all_folders):
            if it.get("name") == note_key and it.get("in_progress"):
                if it.get("current_part") == part_num:
                    return
                it["current_part"] = part_num
                start = self.current_page * self.page_size
                row = idx - start
                if 0 <= row < self.queue_model.rowCount():
                    self.queue_model.notify_row_changed(row)
                return

    def _get_gpm_api_url(self) -> str:
        """Return configured GPM URL immediately without blocking GUI thread."""
        from core.gpm_service import gpm_service
        return (gpm_service.base_url or DEFAULT_GPM_URL).strip()

    def scan_outputs(self, on_done_callback=None, silent_log: bool = False):
        """Quét chi tiết kho outputs kiểu v32 Pro: gom sub-roots, đọc sổ tiến độ dở dang & lý do lỗi."""
        if not hasattr(self, "_scan_done_cbs"):
            self._scan_done_cbs = []
        if callable(on_done_callback):
            self._scan_done_cbs.append(on_done_callback)
        if not silent_log:
            self._want_verbose_scan_log = True
        # Treat any existing worker object as busy, even if its OS thread has already
        # ended: its queued done/finished signals may not have been delivered yet.
        # Starting a second scan now would let the old queued done_sig overwrite the
        # new result and swallow callbacks.
        if getattr(self, "_scan_worker", None) is not None:
            self._pending_rescan = True
            return
        # A new scan is about to start, so any pending rescan request is satisfied by it.
        self._pending_rescan = False
        self._scan_done_processed = False

        outdir = self.custom_outdir
        if not silent_log and not self.session_busy and not getattr(self, "producer_active", False) and not getattr(self, "is_running_batch", False):
            # Quét kho thủ công khi đang nghỉ -> trả về chế độ quét thư mục thuần
            self.producer_planned_accounts = []
            self.producer_lot_label = ""
            self._current_rendering_note = ""

        planned_snapshot = list(getattr(self, "producer_planned_accounts", []) or [])
        cur_rend_snapshot = str(getattr(self, "_current_rendering_note", "") or "").strip().upper()
        producer_active_snap = bool(getattr(self, "producer_active", False))
        session_id = self._session_id
        session_started_ns = self._session_started_ns
        session_accounts = dict(self._session_accounts)
        session_folders = dict(self._session_folders)
        generation = self._producer_generation

        class _ScanWorker(QThread):
            done_sig = Signal(list)

            def run(self_w):
                folders: List[Dict[str, Any]] = []
                base = Path(outdir)
                if not base.is_dir():
                    self_w.done_sig.emit(folders)
                    return

                acc_by_note: Dict[str, Dict[str, Any]] = {}
                groups_map: Dict[int, Dict[str, Any]] = {}
                done_ids = set()
                try:
                    if session_id:
                        done_ids = db_manager.get_render_session_done_ids(session_id)
                    groups_map = {g["id"]: g for g in db_manager.get_all_source_groups()}
                    for a in db_manager.get_all_tiktok_accounts():
                        for key_f in ("phone_note", "gpm_note"):
                            n = (a.get(key_f) or "").strip().upper()
                            if n:
                                acc_by_note[n] = a
                except Exception:
                    pass

                progress_map: Dict[str, Dict[str, Any]] = {}
                for prog_candidate in (base / "TIEN_DO_DANG_VIDEO.json", base.parent / "TIEN_DO_DANG_VIDEO.json"):
                    if prog_candidate.is_file():
                        try:
                            raw_p = json.loads(prog_candidate.read_text(encoding="utf-8"))
                            if isinstance(raw_p, dict):
                                progress_map.update(raw_p)
                        except Exception:
                            pass

                system_dirs = {"test_v32", "del_output", "blackbox_diagnostics"}
                sub_category_names = {"canh_video", "canhvideo", "xao_video", "xao_local", "nuoi_nick"}
                roots_to_scan: List[Path] = []
                if base.name.lower() == "outputs":
                    for sub_n in ("canh_video", "canhvideo", "xao_video", "xao_local", "nuoi_nick"):
                        sp = base / sub_n
                        if sp.is_dir():
                            roots_to_scan.append(sp)
                roots_to_scan.append(base)

                def _safe_mtime(directory: Path) -> float:
                    try:
                        return directory.stat().st_mtime
                    except OSError:
                        return 0.0

                seen_paths = set()
                for root_dir in roots_to_scan:
                    for entry in sorted(root_dir.iterdir()):
                        if not entry.is_dir():
                            continue
                        low_name = entry.name.lower()
                        if low_name in system_dirs:
                            continue
                        if root_dir == base and base.name.lower() == "outputs" and low_name in sub_category_names:
                            continue
                        if (entry / "uploaded.txt").exists():
                            continue

                        folder_note = entry.name.strip()
                        target_dir = entry
                        session_account = session_accounts.get(folder_note.upper())
                        requested = None
                        if session_id:
                            if not session_account or session_account["id"] in done_ids:
                                continue
                            requested = session_folders.get(session_account["id"])
                            if not requested or requested.parent != entry.resolve():
                                continue
                            current_account = acc_by_note.get(folder_note.upper())
                            if current_account and current_account.get("id") != session_account["id"]:
                                continue

                        def _scan_dir_media(d_check: Path):
                            if (d_check / "uploaded.txt").exists():
                                return [], "video"
                            v_files = list(d_check.glob("*.mp4"))
                            if v_files:
                                return v_files, "video"
                            info_f = d_check / "video_info.json"
                            p_files = (
                                list(d_check.glob("*.jpg"))
                                + list(d_check.glob("*.jpeg"))
                                + list(d_check.glob("*.png"))
                            )
                            if p_files and info_f.is_file():
                                try:
                                    inf_d = json.loads(info_f.read_text(encoding="utf-8"))
                                    if str(inf_d.get("post_type") or "").lower() == "photo":
                                        return p_files, "photo"
                                except Exception:
                                    pass
                            elif p_files and any("(" in f.stem and ")" in f.stem for f in p_files):
                                return p_files, "photo"
                            return [], "video"

                        media_files, detected_post_type = ([], "video") if requested else _scan_dir_media(entry)
                        if not media_files:
                            subs = [requested] if requested else sorted(
                                [d for d in entry.iterdir() if d.is_dir() and "del_output" not in d.name.lower()],
                                key=_safe_mtime,
                                reverse=True,
                            )
                            for s in subs:
                                if not s.is_dir() or (s / "uploaded.txt").exists():
                                    continue
                                # Bỏ qua ngay subfolder có render_state = failed/cancelled để không chặn lô hợp lệ khác
                                st_sub = s / "render_state.json"
                                if st_sub.is_file():
                                    try:
                                        sub_st_val = str(json.loads(st_sub.read_text(encoding="utf-8")).get("status") or "").lower()
                                        if sub_st_val in ("failed", "cancelled", "error"):
                                            continue
                                    except Exception:
                                        pass
                                sub_media, sub_ptype = _scan_dir_media(s)
                                # Gối đầu Part-by-Part: chấp nhận folder đang rendering có expected_files dù Part 1 chưa xong!
                                if not sub_media and producer_active_snap and st_sub.is_file():
                                    try:
                                        _st_j = json.loads(st_sub.read_text(encoding="utf-8"))
                                        if str(_st_j.get("status") or "").lower() == "rendering" and _st_j.get("expected_files"):
                                            sub_media = [s / fn for fn in _st_j["expected_files"]]
                                            sub_ptype = "video"
                                    except Exception:
                                        pass
                                if sub_media:
                                    target_dir = s
                                    media_files = sub_media
                                    detected_post_type = sub_ptype
                                    break
                        if not media_files:
                            continue

                        norm_target = str(target_dir.resolve())
                        if norm_target in seen_paths:
                            continue
                        seen_paths.add(norm_target)

                        acc_info = acc_by_note.get(folder_note.upper()) or session_account or {}
                        gpm_code = (acc_info.get("gpm_note") or "").strip() or folder_note
                        tt_url = (acc_info.get("tiktok_url") or "").strip()
                        grp_obj = groups_map.get(acc_info.get("source_group_id"), {}) if acc_info else {}
                        src_name = grp_obj.get("name", "-") if grp_obj else "-"
                        src_avatar = (grp_obj.get("avatar_path") or "").strip() if grp_obj else ""
                        src_country = (grp_obj.get("country_code") or acc_info.get("group_country_code") or "VN").strip()
                        sound_pool_name = (acc_info.get("sound_pool_name") or "").strip()

                        is_rendering = any(f.name.startswith((".tmp_render_", ".tmp_photo_")) for f in media_files)
                        is_streaming_render = False
                        render_failed_or_cancelled = False
                        render_prog = ""
                        for st_dir in (target_dir, entry):
                            st_file = st_dir / "render_state.json"
                            if st_file.is_file():
                                try:
                                    st_data = json.loads(st_file.read_text(encoding="utf-8"))
                                    st_val = str(st_data.get("status") or "").lower()
                                    if st_val in ("failed", "cancelled", "error"):
                                        render_failed_or_cancelled = True
                                        break
                                    c_cnt = int(st_data.get("completed_count") if st_data.get("completed_count") is not None else len(media_files))
                                    t_cnt = int(st_data.get("target_count") if st_data.get("target_count") is not None else len(media_files))
                                    if st_val == "rendering" or (st_val not in ("finished", "completed", "uploaded") and c_cnt < t_cnt):
                                        is_rendering = True
                                        render_prog = f"{c_cnt}/{t_cnt}"
                                        if producer_active_snap and st_val == "rendering" and isinstance(st_data.get("expected_files"), list) and st_data["expected_files"]:
                                            is_streaming_render = True
                                    break
                                except Exception:
                                    pass
                        if render_failed_or_cancelled:
                            continue

                        valid_media = [f for f in media_files if not f.name.startswith((".tmp_render_", ".tmp_photo_"))]
                        if not valid_media and not is_rendering:
                            continue

                        # Với Photo Carousel đa ảnh (carousel_remix=True), đếm số Part = số bài đăng (photo_items), không đếm số ảnh lẻ
                        effective_part_count = len(valid_media)
                        if detected_post_type == "photo":
                            info_json_f = target_dir / "video_info.json"
                            if info_json_f.is_file():
                                try:
                                    inf_meta = json.loads(info_json_f.read_text(encoding="utf-8"))
                                    p_items = inf_meta.get("photo_items")
                                    if isinstance(p_items, list) and p_items and any(isinstance(x, dict) and isinstance(x.get("filenames"), list) for x in p_items):
                                        valid_names_set = {vf.name for vf in valid_media}
                                        active_posts = [
                                            it for it in p_items
                                            if any(fn in valid_names_set for fn in (it.get("filenames") or [it.get("filename")]))
                                        ]
                                        if active_posts:
                                            effective_part_count = len(active_posts)
                                except Exception:
                                    pass

                        def _has_marker(fname: str) -> Optional[Path]:
                            for d_chk in (target_dir, entry):
                                p_chk = d_chk / fname
                                if p_chk.exists():
                                    if session_account and session_account.get("render_session_retry"):
                                        try:
                                            if p_chk.stat().st_mtime_ns <= session_started_ns:
                                                continue
                                        except OSError:
                                            pass
                                    return p_chk
                            return None

                        need_login = _has_marker("CAN_DANG_NHAP_LAI.txt") is not None
                        gpm_missing = _has_marker("MAT_GPM.txt") is not None
                        err_marker = _has_marker("LOG_LOI_DANG.txt")
                        error_skipped = err_marker is not None
                        err_reason = ""
                        if err_marker is not None:
                            try:
                                lines_e = [ln.strip() for ln in err_marker.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                                if lines_e:
                                    err_reason = lines_e[-1].split("|")[-1].strip()
                            except Exception:
                                pass

                        # Đọc tổng số Part gốc (từ manifest.json / render_state.json / TIEN_DO_DANG_VIDEO.json)
                        # và số Part đã đăng trước đó (tránh hiện nhầm 2/2 thay vì 1/3 khi Part 1 đã xóa sau khi up!)
                        total_orig = effective_part_count
                        for meta_name, meta_key in (("manifest.json", "total_parts"), ("render_state.json", "target_count")):
                            mf = target_dir / meta_name
                            if mf.is_file():
                                try:
                                    mv_val = int(json.loads(mf.read_text(encoding="utf-8")).get(meta_key) or 0)
                                    if mv_val > total_orig:
                                        total_orig = mv_val
                                except Exception:
                                    pass

                        p_entry = progress_map.get(gpm_code) or progress_map.get(gpm_code.upper()) or progress_map.get(folder_note) or {}
                        posted_cnt = 0
                        if isinstance(p_entry, dict):
                            if isinstance(p_entry.get("videos"), list):
                                total_orig = max(total_orig, len(p_entry["videos"]))
                            if isinstance(p_entry.get("posted_files"), list):
                                posted_cnt = len(p_entry["posted_files"])
                        deleted_already = max(0, total_orig - effective_part_count)
                        saved_parts = min(total_orig, max(posted_cnt, deleted_already))
                        effective_part_count = max(effective_part_count, total_orig)

                        folders.append({
                            "account_id": int(acc_info.get("id") or 10**9),
                            "render_session_id": session_id,
                            "name": gpm_code,
                            "folder_name": folder_note,
                            "post_type": detected_post_type,
                            "sound_pool_name": sound_pool_name,
                            "source_name": src_name,
                            "source_avatar": src_avatar,
                            **_queue_metrics(acc_info),
                            "path": str(target_dir),
                            "root_note_path": str(entry),
                            "tiktok_url": tt_url,
                            "title": tt_url.replace("https://www.", "").replace("https://", "") if tt_url else (valid_media[0].stem if valid_media else folder_note),
                            "so_part": effective_part_count,
                            "saved_parts": saved_parts,
                            "time": _safe_mtime(target_dir),
                            "done": False,
                            "in_progress": False,
                            "is_rendering": is_rendering,
                            "is_streaming_render": is_streaming_render,
                            "render_progress": render_prog,
                            "need_login": need_login,
                            "gpm_missing": gpm_missing,
                            "error_skipped": error_skipped,
                            "error_reason": err_reason,
                            "country_code": src_country,
                            "gpm_name": gpm_code,
                            "gpm_uuid": (acc_info.get("gpm_id") or "").strip(),
                            "pinned_vpn_slug": (acc_info.get("pinned_vpn_slug") or "").strip().lower(),
                            "last_vpn_slug": (acc_info.get("last_vpn_slug") or "").strip().lower(),
                        })

                # Nếu đang/vừa chạy Đăng Kèm Xào theo lô (VD: T3 - 50 nick), bổ sung đầy đủ các kênh trong lô
                # để Tab Đăng hiển thị full danh sách (Đã đăng hôm nay / Đang xào / Chờ xào) & giữ trạng thái khi dừng!
                if planned_snapshot:
                    seen_note_keys = set()
                    for f_item in folders:
                        for kf in ("name", "folder_name"):
                            kv = (f_item.get(kf) or "").strip().upper()
                            if kv:
                                seen_note_keys.add(kv)
                    today_str = datetime.now().strftime("%Y-%m-%d")
                    for p_idx, p_acc in enumerate(planned_snapshot):
                        p_note = (p_acc.get("gpm_note") or p_acc.get("phone_note") or f"Nick #{p_acc.get('id')}").strip()
                        p_key = p_note.upper()
                        if not p_key or p_key in seen_note_keys:
                            continue
                        seen_note_keys.add(p_key)

                        acc_full = acc_by_note.get(p_key) or p_acc
                        if session_id and acc_full.get("id") != p_acc["id"]:
                            acc_full = p_acc
                        note_dir = base / p_note
                        uploaded_today = (p_acc["id"] in done_ids if session_id else
                                          str(acc_full.get("last_uploaded_date") or "").strip() == today_str)
                        done_time_str = "Phiên này" if session_id else today_str
                        nk_path = note_dir / "NHAT_KY_DANG_VIDEO.txt"
                        if not session_id and not uploaded_today and nk_path.is_file():
                            try:
                                tail_ln = nk_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-10:]
                                for ln in reversed(tail_ln):
                                    if f"[{today_str}" in ln and "[OK]" in ln:
                                        uploaded_today = True
                                        try:
                                            done_time_str = ln.split("]", 1)[0].split(" ", 1)[-1].strip()
                                        except Exception:
                                            done_time_str = today_str
                                        break
                            except Exception:
                                pass

                        grp_obj = groups_map.get(acc_full.get("source_group_id"), {}) if acc_full else {}
                        src_name = grp_obj.get("name", "-") if grp_obj else (acc_full.get("source_group_name") or "-")
                        src_avatar = (grp_obj.get("avatar_path") or "").strip() if grp_obj else (acc_full.get("group_avatar_path") or "").strip()
                        src_country = (grp_obj.get("country_code") or acc_full.get("group_country_code") or "VN").strip()
                        tt_url = (acc_full.get("tiktok_url") or "").strip()
                        p_mode = "photo" if str(acc_full.get("content_mode") or "video").strip().lower() == "photo" else "video"
                        is_cur_rend = (not uploaded_today) and bool(cur_rend_snapshot and p_key == cur_rend_snapshot)

                        folders.append({
                            "account_id": int(acc_full.get("id") or 10**9),
                            "render_session_id": session_id,
                            "planned_idx": p_idx,
                            "planned_placeholder": True,
                            "name": p_note,
                            "folder_name": p_note,
                            "post_type": p_mode,
                            "sound_pool_name": (acc_full.get("sound_pool_name") or "").strip(),
                            "source_name": src_name,
                            "source_avatar": src_avatar,
                            **_queue_metrics(acc_full),
                            "path": str(note_dir),
                            "root_note_path": str(note_dir),
                            "tiktok_url": tt_url,
                            "title": tt_url.replace("https://www.", "").replace("https://", "") if tt_url else p_note,
                            "so_part": 0,
                            "saved_parts": 0,
                            "time": 0.0,
                            "done": uploaded_today,
                            "done_seq": float(p_idx) if uploaded_today else 0.0,
                            "done_at": done_time_str or today_str if uploaded_today else "",
                            "done_short_dur": ("Phiên này" if session_id else "Hôm nay") if uploaded_today else "",
                            "done_duration": ("Đã đăng trong phiên" if session_id else "Đã đăng trong hôm nay") if uploaded_today else "",
                            "in_progress": False,
                            "is_rendering": is_cur_rend,
                            "waiting_render": (not uploaded_today) and (not is_cur_rend),
                            "render_progress": "",
                            "need_login": False,
                            "gpm_missing": False,
                            "error_skipped": False,
                            "error_reason": "",
                            "country_code": src_country,
                            "gpm_name": p_note,
                            "pinned_vpn_slug": (acc_full.get("pinned_vpn_slug") or "").strip().lower(),
                            "last_vpn_slug": (acc_full.get("last_vpn_slug") or "").strip().lower(),
                        })
                self_w.done_sig.emit(folders)

        def _on_scanned(folders: List[Dict[str, Any]], _w=None):
            if _w is not None and getattr(self, "_scan_worker", None) is not _w:
                return
            if generation != self._producer_generation:
                return
            self._scan_done_processed = True

            def _row_key(row):
                if row.get("render_session_id"):
                    return row["render_session_id"], row["account_id"]
                return row.get("name")

            prev_by_name = {_row_key(row): row for row in self.all_folders
                            if (row.get("render_session_id") or 0) == session_id}
            seen_names = set()
            for index, f in enumerate(folders):
                nm = _row_key(f)
                seen_names.add(nm)
                prev = prev_by_name.get(nm)
                if prev:
                    if session_id and (prev.get("session_terminal") or prev.get("done") or prev.get("in_progress")):
                        folders[index] = prev
                        continue
                    if prev.get("in_progress"):
                        if prev.get("path") != f.get("path"):
                            folders[index] = prev
                            continue
                        f["in_progress"] = True
                        f["is_rendering"] = False
                        f["slot_idx"] = prev.get("slot_idx")
                        if prev.get("current_part"):
                            f["current_part"] = prev.get("current_part")
                    if prev.get("done"):
                        f["done"] = True
                        f["is_rendering"] = False
                        for k_keep in ("done_seq", "done_duration", "done_short_dur", "done_at"):
                            if k_keep in prev:
                                f[k_keep] = prev[k_keep]
                    if "upload_retries" in prev:
                        f["upload_retries"] = prev["upload_retries"]
                    if "chrome_crash_retries" in prev:
                        f["chrome_crash_retries"] = prev["chrome_crash_retries"]

            # Luôn giữ lại các kênh đã đăng xong trong ca hiện tại ở cuối bảng (mờ đi) giống v32 Pro
            for nm, prev in prev_by_name.items():
                if nm not in seen_names and (prev.get("done") or (session_id and (prev.get("in_progress") or prev.get("session_terminal")))):
                    folders.append(prev)

            self.all_folders = folders
            self._sort_folders()

            c_ready = sum(
                1 for x in folders
                if not x.get("done") and not x.get("in_progress") and not x.get("is_rendering") and not x.get("waiting_render")
                and not x.get("need_login") and not x.get("gpm_missing") and not x.get("error_skipped")
            )
            c_rend = sum(1 for x in folders if x.get("is_rendering") and not x.get("done"))
            c_run = sum(1 for x in folders if x.get("in_progress") and not x.get("done"))
            c_login = sum(1 for x in folders if x.get("need_login") and not x.get("done"))
            c_gpm = sum(1 for x in folders if x.get("gpm_missing") and not x.get("done") and not x.get("need_login"))
            c_err_skip = sum(1 for x in folders if x.get("error_skipped") and not x.get("done") and not x.get("need_login") and not x.get("gpm_missing"))
            c_done = sum(1 for x in folders if x.get("done"))
            c_saved = sum(1 for x in folders if int(x.get("saved_parts", 0) or 0) > 0 and not x.get("done"))
            total_parts = sum(int(x.get("so_part", 0) or 0) for x in folders if not x.get("done"))

            try:
                from core.crash_logger import trace_log
                trace_log("SCAN", f"outputs scanned: total={len(folders)} | ready={c_ready} | rendering_locked={c_rend} | uploading={c_run} | err={c_login + c_gpm + c_err_skip} | done={c_done}")
            except Exception:
                pass

            if getattr(self, "_want_verbose_scan_log", False):
                self._want_verbose_scan_log = False
                kho_name = Path(outdir).name or outdir
                details = [f"⏳ Chờ đăng: {c_ready} ({total_parts} video)"]
                if c_run:
                    details.append(f"⚡ Đang chạy: {c_run}")
                if c_rend:
                    details.append(f"🎬 Đang xào: {c_rend}")
                if c_login:
                    details.append(f"⚠️ Cần Login: {c_login}")
                if c_gpm:
                    details.append(f"⚠️ Mất GPM: {c_gpm}")
                if c_err_skip:
                    details.append(f"❌ Lỗi treo: {c_err_skip}")
                if c_done:
                    details.append(f"✅ Đã xong: {c_done}")
                if c_saved:
                    details.append(f"💾 Lưu dở tiến độ: {c_saved}")
                self.log(f"🔍 [QUÉT KHO '{kho_name}'] Thấy {len(folders)} lô — " + " | ".join(details))

            if not getattr(self, "is_running_batch", False):
                self.current_page = 0
            self.render_page()

            # If another scan was requested while this one ran, wait until the worker
            # thread has fully finished (see _on_scan_worker_finished) instead of calling
            # scan_outputs() from here while isRunning() may still be True.
            if getattr(self, "_pending_rescan", False):
                return
            cbs = list(getattr(self, "_scan_done_cbs", []))
            self._scan_done_cbs = []
            for cb in cbs:
                if callable(cb):
                    cb()

        w = _ScanWorker(self)
        self._scan_worker = w
        w.done_sig.connect(lambda folders, _scan_w=w: _on_scanned(folders, _scan_w))

        def _on_scan_worker_finished(_w=w):
            if getattr(self, "_scan_worker", None) is not _w:
                return
            self._scan_worker = None
            pending_cbs = bool(getattr(self, "_scan_done_cbs", None))
            need_again = bool(getattr(self, "_pending_rescan", False)) or (
                pending_cbs and not getattr(self, "_scan_done_processed", False)
            )
            self._pending_rescan = False
            if need_again:
                QTimer.singleShot(0, lambda: self.scan_outputs(silent_log=True))

        w.finished.connect(_on_scan_worker_finished)
        w.finished.connect(w.deleteLater)
        w.start()

    def _sort_folders(self):
        """Sắp xếp chuẩn v32 Pro: Lỗi ghim đầu -> Đang chạy -> Chờ đăng -> Chờ thử lại -> Đang xào -> Đã xong dồn xuống đáy."""
        key_fn = lambda f: (int(f.get("account_id", 10**9)), (f.get("name") or "").lower())
        need_login = sorted([f for f in self.all_folders if f.get("need_login") and not f.get("done")], key=key_fn)
        gpm_miss = sorted([f for f in self.all_folders if f.get("gpm_missing") and not f.get("done") and not f.get("need_login")], key=key_fn)
        err_skip = sorted([f for f in self.all_folders if f.get("error_skipped") and not f.get("done") and not f.get("need_login") and not f.get("gpm_missing")], key=key_fn)
        running = sorted([f for f in self.all_folders if f.get("in_progress") and not f.get("done")], key=lambda f: int(f.get("slot_idx", 99)))
        pending_fresh = sorted(
            [
                f for f in self.all_folders
                if not f.get("done") and not f.get("in_progress") and not f.get("is_rendering") and not f.get("waiting_render")
                and not f.get("need_login") and not f.get("gpm_missing") and not f.get("error_skipped")
                and int(f.get("upload_retries", 0) or 0) == 0
            ],
            key=key_fn,
        )
        retrying = sorted(
            [
                f for f in self.all_folders
                if not f.get("done") and not f.get("in_progress") and not f.get("is_rendering") and not f.get("waiting_render")
                and not f.get("need_login") and not f.get("gpm_missing") and not f.get("error_skipped")
                and int(f.get("upload_retries", 0) or 0) > 0
            ],
            key=lambda f: (int(f.get("upload_retries", 0)), int(f.get("account_id", 10**9))),
        )
        rendering = sorted(
            [f for f in self.all_folders if f.get("is_rendering") and not f.get("done") and not f.get("in_progress")],
            key=key_fn,
        )
        waiting_render = sorted(
            [f for f in self.all_folders if f.get("waiting_render") and not f.get("is_rendering") and not f.get("done") and not f.get("in_progress")],
            key=lambda f: int(f.get("planned_idx", f.get("account_id", 10**9))),
        )
        done = sorted(
            [f for f in self.all_folders if f.get("done")],
            key=lambda f: float(f.get("done_seq", 0.0) or 0.0),
        )
        self.all_folders = need_login + gpm_miss + err_skip + running + pending_fresh + retrying + rendering + waiting_render + done

    def change_page(self, delta: int):
        total_pages = max(1, (len(self.all_folders) + self.page_size - 1) // self.page_size)
        self.current_page = max(0, min(total_pages - 1, self.current_page + delta))
        self.render_page()

    def _update_summary_strip(self):
        if not hasattr(self, "lbl_summary"):
            return
        total = len(self.all_folders)
        c_run = sum(1 for x in self.all_folders if x.get("in_progress") and not x.get("done"))
        c_wait = sum(
            1 for x in self.all_folders
            if not x.get("done") and not x.get("in_progress") and not x.get("is_rendering") and not x.get("waiting_render")
            and not x.get("need_login") and not x.get("gpm_missing") and not x.get("error_skipped")
        )
        c_rend = sum(1 for x in self.all_folders if x.get("is_rendering") and not x.get("done"))
        c_wait_rend = sum(1 for x in self.all_folders if x.get("waiting_render") and not x.get("is_rendering") and not x.get("done"))
        c_err = sum(1 for x in self.all_folders if (x.get("need_login") or x.get("gpm_missing") or x.get("error_skipped")) and not x.get("done"))
        c_done = sum(1 for x in self.all_folders if x.get("done"))

        lot_tag = f" ({self.producer_lot_label})" if getattr(self, "producer_lot_label", "") else ""
        badges = [f"<span style='color:#cbd5e1;font-weight:700;'>📋 Tổng{lot_tag}: {total} lô</span>"]
        if c_run:
            badges.append(f"<span style='color:#38bdf8;font-weight:700;'>⚡ Đang đăng: {c_run}</span>")
        badges.append(f"<span style='color:#fbbf24;font-weight:600;'>⏳ Chờ đăng: {c_wait}</span>")
        if c_rend:
            badges.append(f"<span style='color:#c084fc;font-weight:600;'>🎬 Đang xào: {c_rend}</span>")
        if c_wait_rend:
            badges.append(f"<span style='color:#94a3b8;font-weight:600;'>🕒 Chờ xào: {c_wait_rend}</span>")
        if c_err:
            badges.append(f"<span style='color:#f87171;font-weight:700;'>⚠️ Treo/Lỗi: {c_err}</span>")
        badges.append(f"<span style='color:#64748b;font-weight:600;'>✅ Đã xong: {c_done}</span>")
        self.lbl_summary.setText(" &nbsp;•&nbsp; ".join(badges))

    def _on_open_folder_row(self, row: int):
        item = self.queue_model.item_at(row)
        if not isinstance(item, dict):
            return
        p_str = item.get("path") or ""
        parent_str = item.get("root_note_path") or (str(Path(p_str).parent) if p_str else "")
        if item.get("done"):
            target = p_str if os.path.exists(p_str) else (parent_str if os.path.exists(parent_str) else self.custom_outdir)
            if os.path.exists(target):
                os.startfile(target)
        elif p_str and os.path.exists(p_str):
            os.startfile(p_str)

    def render_page(self):
        self._sort_folders()
        total = len(self.all_folders)
        total_pages = max(1, (total + self.page_size - 1) // self.page_size)
        self.current_page = min(self.current_page, total_pages - 1)
        start = self.current_page * self.page_size
        page_items = self.all_folders[start : start + self.page_size]

        self.queue_model.set_items(page_items)
        self._update_summary_strip()
        self.lbl_page.setText(f"Trang {self.current_page + 1}/{total_pages}")
        self.btn_prev.setEnabled(self.current_page > 0)
        self.btn_next.setEnabled(self.current_page + 1 < total_pages)

    def _create_source_cell_widget(self, item: Dict[str, Any], dimmed: bool = False) -> QWidget:
        import core.source_service as source_service

        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(6, 3, 6, 3)
        lay.setSpacing(8)

        lbl_thumb = QLabel()
        lbl_thumb.setFixedSize(34, 34)
        lbl_thumb.setAlignment(Qt.AlignCenter)

        avatar_path = (item.get("source_avatar") or "").strip()
        country = (item.get("country_code") or "VN").strip().upper()
        flag = source_service.get_country_flag(country)

        has_img = False
        if avatar_path:
            cache = getattr(self, "_avatar_cache", None)
            if cache is None:
                cache = {}
                self._avatar_cache = cache
            scaled = cache.get(avatar_path)
            if scaled is None and os.path.exists(avatar_path):
                pix = QPixmap(avatar_path)
                if not pix.isNull():
                    raw_scaled = pix.scaled(32, 32, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    ox = max(0, (raw_scaled.width() - 32) // 2)
                    oy = max(0, (raw_scaled.height() - 32) // 2)
                    scaled = raw_scaled.copy(ox, oy, 32, 32)
                    cache[avatar_path] = scaled
            if scaled is not None:
                lbl_thumb.setPixmap(scaled)
                b_col = "#334155" if dimmed else "#3b82f6"
                lbl_thumb.setStyleSheet(f"background-color: #1e1e2d; border: 1px solid {b_col}; border-radius: 5px; padding: 0px;")
                has_img = True

        if not has_img:
            lbl_thumb.setText(flag)
            lbl_thumb.setStyleSheet("background-color: #1e293b; border: 1px solid #334155; border-radius: 5px; font-size: 15px; padding: 0px;")

        tcol = QVBoxLayout()
        tcol.setContentsMargins(0, 0, 0, 0)
        tcol.setSpacing(1)

        src_title = item.get("source_name") or "-"
        is_photo_item = str(item.get("post_type") or "video").lower() == "photo"
        sp_name = (item.get("sound_pool_name") or "").strip()
        lbl_name = QLabel(f"🖼️ {src_title}" if is_photo_item else src_title)
        nm_col = "#64748b" if dimmed else "#f8fafc"
        sub_col = "#475569" if dimmed else ("#2dd4bf" if is_photo_item else "#94a3b8")
        lbl_name.setStyleSheet(f"font-weight: 700; color: {nm_col}; font-size: 12px; background: transparent;")
        sub_txt = f"🎵 {sp_name or (flag + ' ' + country)}" if is_photo_item else f"{flag} {country}"
        lbl_sub = QLabel(sub_txt)
        lbl_sub.setStyleSheet(f"color: {sub_col}; font-size: 10px; background: transparent;")

        tcol.addWidget(lbl_name)
        tcol.addWidget(lbl_sub)
        w.setToolTip(
            f"Chế độ 2 • Kho Ảnh: {src_title} ({flag} {country}) + Kho Nhạc: {sp_name or '-'}"
            if is_photo_item
            else f"Nguồn: {src_title} ({flag} {country})"
        )
        lay.addWidget(lbl_thumb, 0)
        lay.addLayout(tcol, 1)
        if dimmed:
            eff = QGraphicsOpacityEffect(w)
            eff.setOpacity(0.38)
            w.setGraphicsEffect(eff)
        return w

    def show_context_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        idx = self.current_page * self.page_size + row
        if idx >= len(self.all_folders):
            return
        item = self.all_folders[idx]

        menu = QMenu(self)
        if item.get("need_login"):
            act = menu.addAction("🔓 Hồi sinh (Đã Login lại)")
            act.triggered.connect(lambda: self._revive_item(item, "CAN_DANG_NHAP_LAI.txt", "need_login"))
        if item.get("gpm_missing"):
            act = menu.addAction("🔄 Hồi sinh (Đã sửa tên GPM)")
            act.triggered.connect(lambda: self._revive_item(item, "MAT_GPM.txt", "gpm_missing"))
        if item.get("error_skipped"):
            act = menu.addAction("🔄 Thử lại lô lỗi")
            act.triggered.connect(lambda: self._revive_item(item, "LOG_LOI_DANG.txt", "error_skipped"))
        act_vpn = menu.addAction("🔒 Đổi Mã VPN Cố Định...")
        act_vpn.triggered.connect(lambda: self._change_item_pinned_vpn(item))
        act_dir = menu.addAction("📁 Mở thư mục video")
        act_dir.triggered.connect(
            lambda: os.startfile(item["path"]) if os.path.exists(item["path"]) else (os.path.exists(self.custom_outdir) and os.startfile(self.custom_outdir))
        )
        if any(x.get("done") for x in self.all_folders) and not self.is_running_batch:
            menu.addSeparator()
            act_clear_done = menu.addAction("🧹 Ẩn các kênh đã đăng xong khỏi bảng")
            act_clear_done.triggered.connect(self._clear_finished_rows)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _clear_finished_rows(self):
        self.all_folders = [x for x in self.all_folders if not x.get("done")]
        self._batch_paused_midway = False
        self._batch_done_count = 0
        self._batch_initial_total = 0
        self.current_page = 0
        self.render_page()

    def _on_table_double_clicked(self, row: int, col: int):
        if col != 1:
            return
        idx = self.current_page * self.page_size + row
        if 0 <= idx < len(self.all_folders):
            self._change_item_pinned_vpn(self.all_folders[idx])

    def _change_item_pinned_vpn(self, item: Dict[str, Any]):
        from PySide6.QtWidgets import QInputDialog
        from core.uploader.geo_proximities import filter_initial_home_candidates

        ma_note = item.get("name") or ""
        acc = db_manager.find_account_by_note(ma_note)
        if not acc:
            QMessageBox.information(self, "Chưa có trong Quản Lý Nick", f"Không tìm thấy nick '{ma_note}' trong cơ sở dữ liệu.")
            return

        cmap = v32_vpn.load_country_map()
        cc = (item.get("country_code") or "").strip().upper()
        if cc in cmap:
            native = filter_initial_home_candidates(cc, cmap[cc])
            rest = [s.strip().lower() for s in cmap[cc] if s.strip().lower() not in native]
            slug_opts = native + rest
        else:
            slug_opts = sorted({s.strip().lower() for sl in cmap.values() for s in sl if s.strip()})

        auto_lbl = "⚪ Tự động chia đều & khóa ở lần đầu (Xóa khóa cũ)"
        choices = [auto_lbl] + slug_opts
        cur_p = (item.get("pinned_vpn_slug") or acc.get("pinned_vpn_slug") or "").strip().lower()
        if cur_p and cur_p not in slug_opts:
            choices.insert(1, cur_p)
        def_idx = choices.index(cur_p) if cur_p in choices else 0

        picked, ok = QInputDialog.getItem(
            self,
            f"🔒 Mã VPN — {ma_note}",
            f"Chọn mã VPN cố định cho kênh {ma_note} ({cc or 'VPN'}):",
            choices,
            def_idx,
            True,
        )
        if not ok:
            return
        clean = "" if (picked == auto_lbl or str(picked).startswith("⚪")) else str(picked).strip().lower().split(" ")[0]
        db_manager.set_accounts_pinned_vpn([acc["id"]], clean)
        item["pinned_vpn_slug"] = clean
        if not clean:
            item["last_vpn_slug"] = ""
        self.render_page()

    def _revive_item(self, item: Dict[str, Any], marker_name: str, flag_key: str):
        for base_d in {item.get("path"), item.get("root_note_path")}:
            if not base_d:
                continue
            try:
                mp = os.path.join(base_d, marker_name)
                if os.path.exists(mp):
                    os.remove(mp)
            except Exception:
                pass
        item[flag_key] = False
        item.pop("upload_retries", None)
        item.pop("error_reason", None)
        self._sort_folders()
        self.render_page()
        self.log(f"✅ Đã hồi sinh '{item['name']}' vào hàng đợi.")

    def get_upload_config_summary(self) -> Dict[str, Any]:
        """Trả về cấu hình hiện tại đang đặt ở Tab Đăng để Tab Xào hiển thị & chạy Đăng kèm."""
        vpn_text = self.vpn_choice.currentText()
        is_cli_vpn = "cli" in vpn_text.lower()
        eff_slots = 1 if is_cli_vpn else max(1, self.spin_parallel.value())
        return {
            "vpn_choice": vpn_text,
            "parallel": eff_slots,
            "schedule_days": int(self.spin_days.value()),
            "upload_mode_label": self.cbo_upload_mode.currentText(),
            "turbo": bool(self.chk_turbo.isChecked()),
            "hide_desktop2": bool(self.chk_hide_desktop2.isChecked()),
            "follow_gui": bool(self.chk_follow_gui.isChecked()),
        }

    def _is_allowed_by_producer_scope(self, item: Dict[str, Any]) -> bool:
        allowed = getattr(self, "producer_allowed_notes", None)
        if (item.get("render_session_id") or 0) != self._session_id:
            return False
        if self._session_id:
            account_id = item.get("account_id")
            if not self.session_busy or self._session_folders.get(account_id) != Path(item["path"]):
                return False
        if allowed is None:
            return True
        nm = (item.get("name") or "").strip().upper()
        fn = (item.get("folder_name") or "").strip().upper()
        return (nm in allowed) or (fn in allowed)

    def _can_dispatch(self, item: Dict[str, Any]) -> bool:
        return (not any(item.get(flag) for flag in (
                    "done", "in_progress", "waiting_render", "planned_placeholder", "need_login",
                    "gpm_missing", "error_skipped", "session_terminal"))
                and (not item.get("is_rendering") or item.get("is_streaming_render"))
                and self._is_allowed_by_producer_scope(item))

    def _record_session_status(self, item, status):
        try:
            recorded = db_manager.mark_render_folder_status(
                item["render_session_id"], item["account_id"], item["path"], status
            )
            if not recorded:
                self.log(f"⚠️ [{item['name']}] Phiên không nhận thư mục {item['path']} ({status}).")
        except Exception as exc:
            recorded = False
            self.log(f"⚠️ [{item['name']}] Không ghi được trạng thái phiên ({status}): {exc}")
        if status in ("failed", "done"):
            self.session_changed_signal.emit()
        return recorded

    def _is_overlapped_pipeline_mode(self) -> bool:
        """Trả về True khi đang chạy chế độ Vừa Xào Vừa Đăng (chỉ gửi thông báo Telegram lúc up thành công)."""
        return bool(
            getattr(self, "_is_pipeline_upload_batch", False)
            or getattr(self, "producer_active", False)
            or getattr(self, "producer_allowed_notes", None) is not None
        )

    def _resolve_channel_avatar_path(self, item: Optional[Dict[str, Any]], ma_note: str) -> str:
        """Lấy đường dẫn ảnh avatar của nhóm nguồn gắn với kênh để đính kèm thông báo Telegram."""
        av = str((item or {}).get("source_avatar") or "").strip()
        if av and os.path.isfile(av):
            return av
        note_key = str(ma_note or "").strip().upper()
        if not note_key:
            return ""
        try:
            for acc in db_manager.get_all_accounts() or []:
                gn = str(acc.get("gpm_note") or "").strip().upper()
                gname = str(acc.get("gpm_profile_name") or "").strip().upper()
                if note_key in (gn, gname):
                    av = str(acc.get("group_avatar_path") or "").strip()
                    if av and os.path.isfile(av):
                        return av
                    gid = acc.get("source_group_id")
                    if gid:
                        grp = db_manager.get_source_group(gid) or {}
                        av = str(grp.get("avatar_path") or "").strip()
                        if av and os.path.isfile(av):
                            return av
                    break
        except Exception:
            pass
        return ""

    def start_stage_1(self, from_producer: bool = False):
        if not isinstance(from_producer, bool):
            from_producer = False
        if self.cleanup_busy or (self.session_busy and not from_producer):
            return
        if not from_producer:
            flush = getattr(self.window(), "_flush_job_settings", self.save_settings)
            if not flush():
                return
        if from_producer:
            self._is_pipeline_upload_batch = True
        elif not getattr(self, "producer_active", False):
            self.producer_allowed_notes = None
            self._is_pipeline_upload_batch = False

        try:
            v32_gpm.set_tool_main_window(self.window(), enable_follow=self.chk_follow_gui.isChecked())
            v32_gpm.set_hide_desktop2(self.chk_hide_desktop2.isChecked())
        except Exception:
            pass

        eligible = [row for row in self.all_folders if self._can_dispatch(row)]
        if not eligible and not self.workers and not getattr(self, "producer_active", False):
            self.log("🏁 Không còn lô video nào chờ đăng.")
            return

        was_running = getattr(self, "is_running_batch", False)
        is_resuming = False
        if not was_running:
            if not getattr(self, "_batch_paused_midway", False):
                # Ca mới hoàn toàn: dọn các mục done cũ đã xóa khỏi ổ cứng (nhưng giữ lại kênh đã xong hôm nay của lô đang chạy)
                self.all_folders = [x for x in self.all_folders if (not x.get("done")) or x.get("planned_placeholder")]
                self._batch_initial_total = 0
                self._batch_done_count = 0
                self._batch_accumulated_sec = 0.0

            done_in_scope = sum(
                1 for x in self.all_folders
                if x.get("done") and self._is_allowed_by_producer_scope(x)
            )
            is_resuming = bool(getattr(self, "_batch_paused_midway", False) and done_in_scope > 0)
            self._batch_paused_midway = False
            self._batch_started_ts = time.monotonic()
            self._batch_done_count = done_in_scope
            allowed_set = getattr(self, "producer_allowed_notes", None)
            prev_init = int(getattr(self, "_batch_initial_total", 0) or 0) if is_resuming else 0
            self._batch_initial_total = max(
                prev_init,
                done_in_scope + len(eligible),
                len(allowed_set) if allowed_set else 0,
            )
            cfg_s = self.get_upload_config_summary()
            self.log(
                f"📋 [CẤU HÌNH ĐĂNG] VPN: {cfg_s['vpn_choice']} | Lịch: {cfg_s['schedule_days']} ngày | "
                f"Luồng: {cfg_s['parallel']} | Kiểu: {cfg_s['upload_mode_label']} | "
                f"Turbo: {'Bật' if cfg_s['turbo'] else 'Tắt'}"
            )

        self.is_running_batch = True
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._last_log_ts = None

        try:
            v32_vpn.reset_daily_weights(self.log)
        except Exception:
            pass

        if not self._batch_started_tele and (eligible or getattr(self, "producer_allowed_notes", None)):
            self._batch_started_tele = True
            if not self._is_overlapped_pipeline_mode():
                total_plan = self._get_batch_total_channels()
                if is_resuming:
                    rem_plan = max(0, total_plan - self._batch_done_count)
                    _send_tele(
                        f"▶️ <b>[TIẾP TỤC ĐĂNG KHO]</b>\n"
                        f"📋 Tiến độ: <b>{self._batch_done_count}/{total_plan}</b> kênh <i>(Còn {rem_plan} kênh)</i> | "
                        f"Luồng: <b>{self.spin_parallel.value()}</b> | Lịch: <b>{self.spin_days.value()} ngày</b>\n"
                        f"🌐 VPN: <b>{self.vpn_choice.currentText()}</b>"
                    )
                else:
                    _send_tele(
                        f"🚀 <b>[BẮT ĐẦU ĐĂNG KHO]</b>\n"
                        f"📋 Tổng số kênh: <b>{total_plan}</b> kênh | Luồng: <b>{self.spin_parallel.value()}</b> | Lịch: <b>{self.spin_days.value()} ngày</b>\n"
                        f"🌐 VPN: <b>{self.vpn_choice.currentText()}</b>"
                    )

        self._dispatch_workers()

    def _dispatch_workers(self):
        if not self.is_running_batch:
            return

        vpn_text = self.vpn_choice.currentText()
        is_cli_vpn = "cli" in vpn_text.lower()
        max_slots = 1 if is_cli_vpn else max(1, self.spin_parallel.value())
        api_url = self._get_gpm_api_url()
        schedule_days = self.spin_days.value()
        country_map = v32_vpn.load_country_map()

        free_slots = [s for s in range(1, max_slots + 1) if s not in self.workers]
        for slot_idx in free_slots:
            busy_regions = set(self.active_regions.values())
            pending = [row for row in self.all_folders if self._can_dispatch(row)]

            target = None
            chosen_region = None
            if is_cli_vpn and pending:
                # Ưu tiên bốc kênh có cùng cụm VPN đang kết nối sẵn (0 giây đổi VPN!), hoặc gom nhóm theo mã VPN cố định
                cur_vpn = (getattr(v32_vpn, "CURRENT_CONNECTED_VPN_SLUG", None) or "").strip().lower()
                if cur_vpn:
                    same_vpn_item = next(
                        (it for it in pending if (it.get("pinned_vpn_slug") or "").strip().lower() == cur_vpn),
                        None,
                    )
                    if same_vpn_item is not None:
                        target = same_vpn_item
                if target is None:
                    target = pending[0]
            else:
                for item in pending:
                    cc = (item.get("country_code") or "").upper()
                    if not cc:
                        for p in item["name"].split("-"):
                            if p.upper() in country_map:
                                cc = p.upper()
                                break
                    pinned_s = (item.get("pinned_vpn_slug") or "").strip().lower()
                    if pinned_s:
                        regions = [pinned_s] + [s.strip().lower() for s in country_map.get(cc, []) if s.strip().lower() != pinned_s]
                    else:
                        regions = [s.strip().lower() for s in country_map.get(cc, []) if s.strip()]
                    avail = [r for r in regions if r not in busy_regions]
                    if avail or not regions:
                        target = item
                        chosen_region = avail[0] if avail else None
                        break

            if not target:
                break

            if target.get("render_session_id"):
                if not self._record_session_status(target, "uploading"):
                    target.update(session_terminal=True, error_skipped=True, is_rendering=False,
                                  error_reason="Không xác nhận được thư mục của phiên")
                    QTimer.singleShot(0, self._dispatch_workers)
                    continue
            target["producer_generation"] = self._producer_generation
            target["in_progress"] = True
            target["slot_idx"] = slot_idx
            if chosen_region:
                self.active_regions[slot_idx] = chosen_region

            sched_lbl = "Đăng Ngay" if schedule_days == 0 else f"Lịch {schedule_days} ngày"
            self.log(f"🚀 [Ô {slot_idx}/{max_slots}] Bốc lô: {target['name']} ({target['so_part']} part | {sched_lbl})")
            worker = MercedesUploadWorker(
                ma_note=target["name"],
                vpn_choice=vpn_text,
                folder_path=target["path"],
                api_url=api_url,
                schedule_days=schedule_days,
                country_code=target.get("country_code") or None,
                slot_idx=slot_idx,
                total_slots=max_slots,
                target_item=target,
                target_region=chosen_region,
                use_turbo=self.chk_turbo.isChecked(),
                upload_mode="sequential",
                gpm_name=target.get("gpm_name"),
                gpm_uuid=target.get("gpm_uuid") or None,
            )
            worker.log_msg.connect(self.log)
            worker.metrics_saved.connect(self._refresh_upload_metrics)
            worker.task_done.connect(self.on_worker_finished)
            self.workers[slot_idx] = worker
            worker.start()

        self.render_page()

        if not self.workers:
            if not any(self._can_dispatch(row) for row in self.all_folders):
                if getattr(self, "producer_active", False) or self._producer_scan_pending:
                    if not getattr(self, "_logged_waiting_producer", False):
                        self._logged_waiting_producer = True
                        self.log("⏳ [GỐI ĐẦU] Đang đợi Luồng Xào xuất xong kênh tiếp theo...")
                    return
                self._logged_waiting_producer = False
                suppress_batch_tele = self._is_overlapped_pipeline_mode()
                self.is_running_batch = False
                self.producer_allowed_notes = None
                self._is_pipeline_upload_batch = False
                self.btn_start.setEnabled(True)
                self.btn_stop.setEnabled(False)
                done_cnt = sum(1 for x in self.all_folders if x.get("done"))
                err_cnt = sum(1 for x in self.all_folders if x.get("error_skipped") or x.get("need_login") or x.get("gpm_missing"))
                self.log(f"🎉 Hoàn tất kho! Xong: {done_cnt} | Treo lại: {err_cnt}")
                self._log_buffer.flush_now()
                self._start_cleanup(
                    lambda: (
                        v32_gpm.close_all_active_profiles(None, api_url),
                        v32_vpn.stop_all_proxies(),
                        v32_vpn.restore_expressvpn_split_on_exit(),
                    )
                )
                if self._batch_started_tele:
                    self._batch_started_tele = False
                    if not suppress_batch_tele:
                        total_plan = self._get_batch_total_channels()
                        active_sec = float(getattr(self, "_batch_accumulated_sec", 0.0) or 0.0)
                        if self._batch_started_ts:
                            active_sec += max(0.0, time.monotonic() - float(self._batch_started_ts))
                        batch_dur = _format_upload_duration_vi(active_sec)
                        _send_tele(
                            f"🎉 <b>[HOÀN TẤT ĐĂNG KHO]</b>\n"
                            f"✅ Đã đăng xong: <b>{self._batch_done_count}/{total_plan}</b> kênh | Treo lại: <b>{err_cnt}</b>\n"
                            f"⏱️ Tổng thời gian cả lô: <b>{batch_dur}</b>"
                        )
                self._batch_paused_midway = False
                self._batch_initial_total = 0
                self._batch_done_count = 0
                self._batch_accumulated_sec = 0.0
                self._batch_started_ts = None
                self._release_producer_session()
        else:
            self._logged_waiting_producer = False

    def _get_batch_total_channels(self) -> int:
        """Tính tổng số kênh của ca đăng hiện tại (chuẩn xác cho cả Chỉ Đăng Kho lẫn Đăng Kèm Xào)."""
        allowed_set = getattr(self, "producer_allowed_notes", None)
        scoped_items = [
            x for x in self.all_folders
            if self._is_allowed_by_producer_scope(x)
            and (
                x.get("done")
                or x.get("in_progress")
                or (not x.get("need_login") and not x.get("gpm_missing") and not x.get("error_skipped"))
            )
        ]
        total = max(
            int(getattr(self, "_batch_initial_total", 0) or 0),
            len(scoped_items),
            int(getattr(self, "_batch_done_count", 0) or 0),
        )
        if allowed_set:
            total = max(total, len(allowed_set))
        return max(1, total)

    def _sync_producer_outdir(self):
        """Khi chạy Đăng kèm Xào, tab Đăng bắt buộc quét đúng kho outputs của bản AutoTT hiện tại."""
        expected = str(OUTPUTS_DIR)
        try:
            same = os.path.normcase(os.path.abspath(self.custom_outdir)) == os.path.normcase(os.path.abspath(expected))
        except Exception:
            same = False
        if same:
            return
        old = str(self.custom_outdir or "")
        self.custom_outdir = expected
        try:
            if hasattr(self, "lbl_kho"):
                self.lbl_kho.setText(f"Kho: {self.custom_outdir}")
            self.log(
                f"⚠️ [ĐỒNG BỘ KHO] Kho Đăng đang trỏ '{old}' (khác kho Render) "
                f"-> tự chuyển về đúng kho hiện tại: {expected}"
            )
            self.save_settings()
        except Exception:
            pass

    def ensure_producer_upload(self):
        """Được gọi khi pipeline bắt đầu chờ hàng đợi: quét lại & chắc chắn tab Đăng đã bật."""
        if not getattr(self, "producer_active", False):
            return
        self._sync_producer_outdir()
        if self.is_running_batch and self.workers:
            return

        self._scan_producer_queue()

    def _release_producer_session(self):
        if not self.session_busy:
            return
        self.session_busy = False
        self._session_id = 0
        self._session_accounts.clear()
        self._session_folders.clear()
        self.producer_planned_accounts = []
        self.producer_allowed_notes = None
        self._is_pipeline_upload_batch = False
        self.btn_start.setEnabled(not self.cleanup_busy)
        self.btn_stop.setEnabled(False)
        self.session_changed_signal.emit()

    def _scan_producer_queue(self):
        if self._producer_scan_pending:
            self.scan_outputs(silent_log=True)
            return
        generation = self._producer_generation
        self._producer_scan_pending = True

        def _after_scan():
            if generation != self._producer_generation:
                return
            self._producer_scan_pending = False
            if self.session_busy:
                for row in self.all_folders:
                    if (not row.get("session_terminal") and not row.get("done") and not row.get("in_progress")
                            and any(row.get(flag) for flag in ("need_login", "gpm_missing", "error_skipped"))
                            and self._is_allowed_by_producer_scope(row)):
                        row["session_terminal"] = True
                        self._record_session_status(row, "failed")
            if self.is_running_batch:
                self._dispatch_workers()
            elif any(self._can_dispatch(row) for row in self.all_folders):
                self.start_stage_1(from_producer=True)
            elif not self.producer_active:
                self._release_producer_session()

        self.scan_outputs(on_done_callback=_after_scan, silent_log=True)

    def _accept_producer_folder(self, note: str, folder: str) -> bool:
        if not getattr(self, "producer_active", False):
            return False
        key = str(note or "").strip().upper()
        if self.producer_allowed_notes is not None and key not in self.producer_allowed_notes:
            return False
        if not self._session_id:
            return True
        account = self._session_accounts.get(key)
        if not account or not folder:
            return False
        target = Path(folder).resolve()
        if target.parent.name.strip().upper() != key or not target.is_relative_to(Path(self.custom_outdir).resolve()):
            return False
        saved_folder = account.get("render_session_folder")
        if saved_folder and target != Path(saved_folder).resolve():
            return False
        return self._session_folders.setdefault(account["id"], target) == target

    def set_producer_active(
        self,
        active: bool,
        allowed_notes: Optional[set] = None,
        planned_accounts: Optional[List[Dict[str, Any]]] = None,
        lot_label: str = "",
    ):
        """Được TabRender gọi khi bắt đầu / kết thúc Đăng kèm Xào."""
        self.producer_active = bool(active)
        if active:
            self._producer_generation += 1
            self._producer_scan_pending = False
            self._is_pipeline_upload_batch = True
            self._sync_producer_outdir()
            self.producer_allowed_notes = None
            if allowed_notes is not None:
                self.producer_allowed_notes = {str(n).strip().upper() for n in allowed_notes if str(n).strip()}
            planned = [dict(account) for account in planned_accounts or []]
            self._session_id = next((account["render_session_id"] for account in planned
                                     if account.get("render_session_id")), 0)
            self.session_busy = bool(self._session_id)
            self._session_started_ns = time.time_ns()
            self._session_folders.clear()
            self._session_accounts.clear()
            if self.session_busy:
                for account in planned:
                    key = (account.get("gpm_note") or account.get("phone_note") or "").strip().upper()
                    if key and account.get("id") and account.get("render_session_id") == self._session_id:
                        if self.producer_allowed_notes is None or key in self.producer_allowed_notes:
                            self._session_accounts[key] = account
                planned = list(self._session_accounts.values())
                self.all_folders = []
                self._batch_paused_midway = False
                self.btn_start.setEnabled(False)
                self.btn_stop.setEnabled(True)
            if planned_accounts is not None:
                self.producer_planned_accounts = planned
                self.producer_lot_label = str(lot_label or "").strip()
                self._current_rendering_note = ""
                self._scan_producer_queue()
        else:
            self._current_rendering_note = ""
            # Chuyển các mục đang gắn cờ Đang xào của placeholder về Chờ xào nếu bị dừng giữa chừng
            changed = False
            for item in self.all_folders:
                if item.get("planned_placeholder") and item.get("is_rendering") and not item.get("done"):
                    item["is_rendering"] = False
                    item["waiting_render"] = True
                    changed = True
            if changed:
                self.render_page()
            if self.session_busy or self.is_running_batch:
                self._scan_producer_queue()

    def notify_producer_channel_started(self, note: str = "", folder: str = ""):
        """Được TabRender gọi ngay khi bắt đầu xào 1 kênh để TabUpload cập nhật trạng thái Đang xào tức thì."""
        if not self._accept_producer_folder(note, folder):
            return
        key = str(note or "").strip().upper()
        self._current_rendering_note = key
        if not key:
            return
        changed = False
        for item in self.all_folders:
            if not item.get("planned_placeholder") or item.get("done") or item.get("in_progress"):
                continue
            nm = (item.get("name") or "").strip().upper()
            if nm == key:
                if not item.get("is_rendering") or item.get("waiting_render"):
                    item["is_rendering"] = True
                    item["waiting_render"] = False
                    changed = True
            elif item.get("is_rendering"):
                item["is_rendering"] = False
                item["waiting_render"] = True
                changed = True
        if changed:
            self.render_page()
        # 🚀 GỐI ĐẦU: Ngay khi GPU bắt đầu render Part 1 của kênh -> lập tức quét & mở VPN + Chrome GPM canh sẵn!
        self._scan_producer_queue()

    def notify_producer_channel_ready(self, note: str = "", folder: str = ""):
        """Được TabRender gọi ngay khi 1 kênh vừa xào xong để TabUpload quét & bốc đi đăng ngay."""
        if self._accept_producer_folder(note, folder):
            self._scan_producer_queue()

    def stop_upload(self):
        if self.cleanup_busy:
            return
        stopped_session = self.session_busy
        self._producer_generation += 1
        self._producer_scan_pending = False
        self.producer_active = False
        self.is_running_batch = False
        self.producer_allowed_notes = None
        self._is_pipeline_upload_batch = False
        self.log("🛑 Đã dừng toàn bộ tiến trình đăng!")
        workers_list = list(self.workers.values())
        self.workers.clear()
        self.active_regions.clear()

        vpn_txt = self.vpn_choice.currentText()
        api_u = self._get_gpm_api_url()
        slot_count = len(workers_list)

        for w in workers_list:
            w.stop()
            self._retire_worker(w)

        def _bg_cleanup():
            for slot_idx in range(1, slot_count + 1):
                try:
                    v32_vpn.disconnect_vpn(vpn_txt, None, thread_id=slot_idx)
                except Exception:
                    pass
            try:
                v32_gpm.close_all_active_profiles(None, api_u)
            except Exception:
                pass
            try:
                v32_vpn.stop_all_proxies()
            except Exception:
                pass
            try:
                v32_vpn.restore_expressvpn_split_on_exit()
            except Exception:
                pass

        self._start_cleanup(_bg_cleanup)

        for item in self.all_folders:
            if item.get("in_progress"):
                item["in_progress"] = False
                item.pop("slot_idx", None)

        if getattr(self, "_batch_started_ts", None):
            self._batch_accumulated_sec = float(getattr(self, "_batch_accumulated_sec", 0.0) or 0.0) + max(
                0.0, time.monotonic() - float(self._batch_started_ts)
            )
            self._batch_started_ts = None

        has_done = any(x.get("done") for x in self.all_folders)
        has_rem = any(
            not x.get("done") and not x.get("need_login") and not x.get("gpm_missing") and not x.get("error_skipped")
            for x in self.all_folders
        )
        self._batch_paused_midway = bool(has_done and has_rem)

        self.btn_stop.setEnabled(False)
        self._batch_started_tele = False
        self.render_page()
        if stopped_session:
            self._release_producer_session()
            self.session_stopped_signal.emit()

    def on_worker_finished(self, success: bool, msg: str, slot_idx: int, target_item: Dict[str, Any]):
        if "producer_generation" in (target_item or {}) and target_item["producer_generation"] != self._producer_generation:
            if success and target_item.get("render_session_id"):
                self._record_session_status(target_item, "done")
            return
        old_w = self.workers.pop(slot_idx, None)
        if old_w:
            self._retire_worker(old_w)
        self.active_regions.pop(slot_idx, None)

        ma_note = (target_item or {}).get("name", "N/A")
        target_path = (target_item or {}).get("path")
        item = next((row for row in self.all_folders
                     if row.get("name") == ma_note and row.get("path") == target_path
                     and row.get("render_session_id") == (target_item or {}).get("render_session_id")), target_item)
        bind = {}
        if item:
            item["in_progress"] = False
            item.pop("slot_idx", None)
            try:
                bind = db_manager.find_account_by_note(ma_note) or {}
                if success and bind:
                    item.update(_queue_metrics(bind))
                    item["tiktok_url"] = bind.get("tiktok_url") or item.get("tiktok_url", "")
                if bind.get("pinned_vpn_slug"):
                    item["pinned_vpn_slug"] = bind["pinned_vpn_slug"]
                if bind.get("last_vpn_slug"):
                    item["last_vpn_slug"] = bind["last_vpn_slug"]
            except Exception:
                pass

        started_ts = (
            (target_item or {}).get("_upload_started_ts")
            or (item or {}).get("_upload_started_ts")
            or time.monotonic()
        )
        channel_elapsed_sec = max(0.0, time.monotonic() - float(started_ts))
        dur_str = _format_upload_duration_vi(channel_elapsed_sec)

        self.log(f"[Ô {slot_idx}] {msg} (⏱️ {dur_str})")

        if not success:
            cur_idx_try = min(self._get_batch_total_channels(), int(getattr(self, "_batch_done_count", 0) or 0) + 1)
            tot_ch = self._get_batch_total_channels()
            quiet_pipeline_tele = self._is_overlapped_pipeline_mode()
            if "GPM_NOT_FOUND" in msg:
                self._mark_error(item, "MAT_GPM.txt", "gpm_missing", msg)
                if not quiet_pipeline_tele:
                    _send_tele(f"⚠️ <b>[MẤT GPM - KÊNH {cur_idx_try}/{tot_ch}]</b> Note: <code>{ma_note}</code>")
            elif "NEED_LOGIN" in msg:
                self._mark_error(item, "CAN_DANG_NHAP_LAI.txt", "need_login", msg)
                if not quiet_pipeline_tele:
                    _send_tele(f"⚠️ <b>[CẦN LOGIN - KÊNH {cur_idx_try}/{tot_ch}]</b> Note: <code>{ma_note}</code>")
            elif "LOCAL_STORAGE_ERROR" in msg:
                # Lỗi ổ đĩa/quyền ghi file cục bộ: KHÔNG phải lỗi VPN -> không đổi IP, không tự chạy lại (tránh đăng trùng)
                self._mark_error(item, "LOG_LOI_DANG.txt", "error_skipped", msg)
                self.log(
                    f"🛑 [LỖI LƯU FILE CỤC BỘ] '{ma_note}': {msg} "
                    "— giữ nguyên VPN, KHÔNG đổi IP, KHÔNG tự đăng lại để tránh trùng."
                )
                if not quiet_pipeline_tele:
                    _send_tele(
                        f"🛑 <b>[LỖI LƯU FILE CỤC BỘ - KÊNH {cur_idx_try}/{tot_ch}]</b> Note: <code>{ma_note}</code>\n"
                        f"• Chi tiết: {msg}\n"
                        f"• Không đổi VPN, không tự đăng lại để tránh đăng trùng."
                    )
            elif "CHROME_CRASHED" in msg:
                # [PORT TOOL UP XÀO] Chrome/Driver bị đóng đột ngột: mở lại GPM và chạy nối tiếp từ Part đang dở
                # nhờ sổ tiến độ TIEN_DO_DANG_VIDEO.json, tuyệt đối không đổi VPN oan.
                c_retries = int(item.get("chrome_crash_retries", 0)) if item else 0
                if item and c_retries < 2:
                    item["chrome_crash_retries"] = c_retries + 1
                    self.log(f"🔄 [MỞ LẠI CHROME GPM {c_retries + 1}/3] Chrome/Driver bị đóng giữa chừng -> Mở lại '{ma_note}' chạy nối tiếp tiến độ (giữ nguyên VPN)...")
                else:
                    self._mark_error(item, "LOG_LOI_DANG.txt", "error_skipped", f"{msg} (Chrome sập 3 lần liên tiếp)")
                    if not quiet_pipeline_tele:
                        _send_tele(
                            f"❌ <b>[LỖI CHROME SẬP - KÊNH {cur_idx_try}/{tot_ch}]</b> Note: <code>{ma_note}</code>\n"
                            f"• Chi tiết: {msg}\n"
                            f"• Thời gian thử: <b>{dur_str}</b>"
                        )
            else:
                retries = int(item.get("upload_retries", 0)) if item else 0
                if item and retries < 2:
                    item["upload_retries"] = retries + 1
                    try:
                        v32_vpn.mark_current_vpn_failed(self.log)
                    except Exception:
                        pass
                    self.log(f"🔄 [ĐỔI VPN THỬ LẠI {retries + 1}/3] Giữ '{ma_note}' để đổi IP mới chạy tiếp...")
                else:
                    self._mark_error(item, "LOG_LOI_DANG.txt", "error_skipped", f"{msg} (Thử lại 3 lần không đạt)")
                    if not quiet_pipeline_tele:
                        _send_tele(
                            f"❌ <b>[LỖI TREO - KÊNH {cur_idx_try}/{tot_ch}]</b> Note: <code>{ma_note}</code>\n"
                            f"• Chi tiết: {msg}\n"
                            f"• Thời gian thử: <b>{dur_str}</b>"
                        )
            self._sort_folders()
            self.render_page()
            if self.is_running_batch:
                QTimer.singleShot(2000, self._dispatch_workers)
            return

        # Thành công: đánh dấu done trước, ghi nhận mốc hoàn thành để đẩy xuống dưới cùng & làm mờ như v32 Pro
        total_sec_int = max(1, int(round(channel_elapsed_sec)))
        m_int, s_int = divmod(total_sec_int, 60)
        short_dur = f"{m_int}p{s_int:02d}s" if m_int > 0 else f"{s_int}s"
        if item:
            item["done"] = True
            item["done_seq"] = time.monotonic()
            item["done_duration"] = dur_str
            item["done_short_dur"] = short_dur
            item["done_at"] = datetime.now().strftime("%H:%M:%S")
            item.pop("current_part", None)
            item.pop("saved_parts", None)
            item.pop("upload_retries", None)
            item.pop("chrome_crash_retries", None)
            item.pop("error_skipped", None)
            item.pop("error_reason", None)
        done_in_scope = sum(
            1 for x in self.all_folders
            if x.get("done") and self._is_allowed_by_producer_scope(x)
        )
        self._batch_done_count = max(int(getattr(self, "_batch_done_count", 0) or 0) + 1, done_in_scope)
        cur_done = self._batch_done_count
        total_channels = self._get_batch_total_channels()
        if item:
            p_dir = Path(item["path"])
            is_photo_done = str(item.get("post_type") or "video").lower() == "photo"
            unit_done = "ảnh" if is_photo_done else "part"
            try:
                out_base = Path(self.custom_outdir).resolve()
                p_resolved = p_dir.resolve()
                note_root = p_resolved.parent
                session_saved = not item.get("render_session_id") or self._record_session_status(item, "done")
                # 1. COMMIT COMPLETED VĨNH VIỄN VÀO SQLITE TRƯỚC TIÊN (Chỉ xóa thư mục khi DB đã chốt xong!)
                db_committed = db_manager.mark_job_completed_by_folder(str(p_resolved), ma_note)
                if db_committed and session_saved:
                    # 2. CHỈ XÓA ĐÚNG THƯ MỤC VIDEO HIỆN TẠI (p_resolved), TUYỆT ĐỐI KHÔNG rmtree(note_root) LÀM MẤT JOB MỚI!
                    if p_resolved.exists() and p_resolved != out_base:
                        shutil.rmtree(p_resolved, ignore_errors=True)
                    # Chỉ dọn thư mục cha outputs/<MA_NOTE>/ nếu bên trong đã trống hoàn toàn
                    if note_root.exists() and note_root != out_base and note_root.parent == out_base:
                        try:
                            if not any(note_root.iterdir()):
                                note_root.rmdir()
                        except Exception:
                            pass
                # Xóa luôn tiến độ của kênh này trong TIEN_DO_DANG_VIDEO.json để lần sau không bao giờ đọc nhầm tiến độ cũ
                for prog_f in (out_base / "TIEN_DO_DANG_VIDEO.json", note_root / "TIEN_DO_DANG_VIDEO.json"):
                    if prog_f.is_file():
                        try:
                            pdata = json.loads(prog_f.read_text(encoding="utf-8"))
                            if isinstance(pdata, dict):
                                changed_p = False
                                for k_del in (ma_note, ma_note.upper(), item.get("name", ""), item.get("folder_name", "")):
                                    if k_del and k_del in pdata:
                                        pdata.pop(k_del, None)
                                        changed_p = True
                                if changed_p:
                                    safe_atomic_write_json(prog_f, pdata)
                        except Exception:
                            pass
                # Ghi mốc đã đăng hôm nay vào SQLite DB & chỉ chốt COMPLETED đúng thư mục video vừa đăng
                try:
                    db_manager.mark_account_uploaded_today(ma_note, output_folder=str(p_resolved))
                    if bind.get("id"):
                        try:
                            swap = db_manager.auto_swap_low_views_account(bind["id"])
                            if swap.get("message"):
                                self.log(f"[AUTO ĐỔI YT] [{ma_note}] {swap['message']}")
                        except Exception as exc:
                            self.log(f"⚠️ [AUTO ĐỔI YT] [{ma_note}] {exc}")
                    self.account_uploaded_signal.emit(ma_note)
                except Exception:
                    pass
            except Exception as exc:
                self.log(f"⚠️ Lỗi dọn file sau khi up: {exc}")

            vpn_status = ""
            snap_vpn = (target_item or {}).get("_vpn_tele_snapshot") or (item or {}).get("_vpn_tele_snapshot")
            try:
                vpn_line = snap_vpn or v32_vpn.get_current_vpn_tele_status()
                if vpn_line:
                    vpn_status = f"\n{vpn_line}"
            except Exception:
                pass
            done_at = datetime.now().strftime("%H:%M:%S %d/%m")
            avatar_path = self._resolve_channel_avatar_path(item, ma_note)
            tele_msg = (
                f"🌾 <b>[UP XONG KÊNH {cur_done}/{total_channels}] {ma_note}</b> ({item.get('so_part', 0)} {unit_done})\n"
                f"⏱️ Thời gian đăng: <b>{dur_str}</b> <i>(Xong lúc {done_at})</i>"
                f"{vpn_status}"
            )
            if avatar_path:
                _send_tele(tele_msg, photo_path=avatar_path)
            else:
                _send_tele(tele_msg)

        self._sort_folders()
        self.render_page()
        if self.is_running_batch:
            QTimer.singleShot(2000, self._dispatch_workers)

    def _mark_error(self, item: Optional[Dict[str, Any]], marker_file: str, flag_key: str, reason: str):
        if not item:
            return
        item[flag_key] = True
        item["error_reason"] = reason
        if item.get("render_session_id"):
            item.update(session_terminal=True, is_rendering=False)
            self._record_session_status(item, "failed")
        try:
            with open(os.path.join(item["path"], marker_file), "w", encoding="utf-8") as f:
                f.write(f"{time.ctime()} | {item['name']} | {reason}\n")
        except Exception:
            pass

    def export_channels_1day(self):
        out_p = Path(self.custom_outdir) / "DANH_SACH_1_NGAY_EXPORT.txt"
        list_1d = [x for x in self.all_folders if x.get("so_part", 0) <= 4]
        try:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"--- DANH SÁCH KÊNH <= 4 PART ({time.ctime()}) ---"]
            for it in list_1d:
                lines.append(f"Note: {it['name']} | Part: {it['so_part']} | {it['title']}")
            out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.log(f"✅ Đã xuất {len(list_1d)} kênh vào {out_p.name}")
            subprocess.Popen(["notepad.exe", str(out_p)])
        except Exception as exc:
            self.log(f"❌ Lỗi xuất file: {exc}")

    def _upload_values(self) -> Dict[str, Any]:
        return {
            "vpn_choice": self.vpn_choice.currentText(),
            "parallel": self.spin_parallel.value(),
            "upload_mode_idx": self.cbo_upload_mode.currentIndex(),
            "schedule_days": self.spin_days.value(),
            "turbo": self.chk_turbo.isChecked(),
            "hide_desktop2": self.chk_hide_desktop2.isChecked(),
            "follow_gui": self.chk_follow_gui.isChecked(),
            "custom_outdir": self.custom_outdir,
        }

    def save_settings(self) -> bool:
        values = self._upload_values()
        changes = {key: value for key, value in values.items() if self._saved_upload[key] != value}
        if not changes:
            return True
        if not save_upload_config(changes, UPLOAD_CFG_FILE):
            self.log("❌ Không lưu được cấu hình đăng. Kiểm tra upload_config.json và quyền ghi thư mục data.")
            return False
        self._saved_upload = values
        self.upload_config_changed_signal.emit()
        return True

    def load_settings(self):
        data = load_upload_config(UPLOAD_CFG_FILE)
        with ExitStack() as blockers:
            for widget in (self.vpn_choice, self.spin_parallel, self.cbo_upload_mode, self.spin_days,
                           self.chk_turbo, self.chk_hide_desktop2, self.chk_follow_gui):
                blockers.enter_context(QSignalBlocker(widget))
            self.vpn_choice.setCurrentText(str(data["vpn_choice"]))
            self.spin_parallel.setValue(data["parallel"])
            self.cbo_upload_mode.setCurrentIndex(0)
            self.spin_days.setValue(data["schedule_days"])
            self.chk_turbo.setChecked(bool(data["turbo"]))
            self.chk_hide_desktop2.setChecked(bool(data["hide_desktop2"]))
            self.chk_follow_gui.setChecked(bool(data["follow_gui"]))
        folder = str(data.get("custom_outdir") or OUTPUTS_DIR)
        self.custom_outdir = folder if os.path.isdir(folder) else str(OUTPUTS_DIR)
        self._on_hide_desktop2_changed(live_move=False)
        self._on_vpn_choice_changed(self.vpn_choice.currentText(), persist=False)
        self._saved_upload = self._upload_values()
