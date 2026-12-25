# -*- coding: utf-8 -*-
"""
Tab 3: Quét Kênh YouTube Chưa Up ➔ CLI AI Prefetch ➔ Render GPU NVENC ➔ Đẩy Đăng Luôn (`ui/tab_render.py`).
Thiết kế lại theo AI Spec: Bàn làm việc Ngang 3 Cột (Danh sách Kênh | Thông số Render Gọn | Nhật ký Live)
— triệt tiêu hoàn toàn cảm giác dài lênh khênh theo chiều dọc!
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config.settings import (
    OUTPUTS_DIR, UPLOAD_CFG_FILE, load_app_settings, load_render_config, load_upload_config,
    save_render_config, save_upload_config,
)
from core.video_renderer import COLOR_PRESETS
from core.pipeline_runner import AutoTTPipelineWorker
from core.source_service import get_country_flag
from core.vpn_manager import load_country_map
from data.db_manager import db_manager
from ui.table_delegates import SortableTableItem, natural_sort_key
from ui.ui_throttler import LogBatchBuffer


class TabRender(QWidget):
    producer_started_signal = Signal(list, str)
    producer_backlog_signal = Signal()
    producer_channel_started_signal = Signal(str, str)
    producer_channel_ready_signal = Signal(str, str)
    producer_finished_signal = Signal()
    producer_stop_signal = Signal()
    upload_config_changed_signal = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker: Optional[AutoTTPipelineWorker] = None
        self._new_session = False
        self._selection_key = None
        self._checked_accounts = {}
        self._auto_upload_active = False
        self._session_running = False
        self._config_errors = set()
        self.cfg = load_render_config()
        self.aspect_str = str(self.cfg.get("aspect") or "9:16 (1080x1920)")
        self.header_bg_hex = str(self.cfg.get("header_bg_color") or "#056ED9")
        self.header_fg_hex = str(self.cfg.get("header_text_color") or "#FFFFFF")
        self.part_bg_hex = str(self.cfg.get("part_bg_color") or self.header_bg_hex)
        self.part_fg_hex = str(self.cfg.get("part_text_color") or self.header_fg_hex)
        self.banner_style = str(self.cfg.get("banner_style") or "sharp_sync")
        self.part_fmt = str(self.cfg.get("part_fmt") or "Part")
        self.header_y_pct = float(self.cfg.get("header_y_pct", -1.0))
        self.part_y_pct = float(self.cfg.get("part_y_pct", -1.0))
        self.header_font_size = int(self.cfg.get("header_font_size", 52) or 52)
        self.part_font_size = int(self.cfg.get("part_font_size", 68) or 68)
        _dz = float(self.cfg.get("blur_zoom_val", 1.60) or 1.60) * 100.0
        self.video_scale_x = float(self.cfg.get("video_scale_x") or _dz)
        self.video_scale_y = float(self.cfg.get("video_scale_y") or _dz)
        self.video_x_pct = float(self.cfg.get("video_x_pct") or 0.0)
        self.video_y_pct = float(self.cfg.get("video_y_pct") or 0.0)
        self.init_ui()
        self.load_cfg_to_ui()
        self._connect_config_signals()
        self.reload_accounts()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # 3-COLUMN HORIZONTAL WORKBENCH (Zero vertical bloat!)
        splitter = QSplitter(Qt.Horizontal)

        # ==========================================================
        # COL 1 (LEFT): COMPACT QUEUE TABLE
        # ==========================================================
        left_w = QWidget()
        left_w.setMinimumWidth(270)
        lv = QVBoxLayout(left_w)
        lv.setContentsMargins(0, 0, 3, 0)
        lv.setSpacing(4)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(4)
        self.cbo_group_filter = QComboBox()
        self.cbo_cc_filter = self.cbo_group_filter
        self.cbo_group_filter.setMinimumWidth(86)
        self.cbo_group_filter.setMinimumContentsLength(12)
        self.cbo_group_filter.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cbo_group_filter.setToolTip("Chia nhóm bằng chuột phải ở tab Nick TikTok. Tên nhóm không phụ thuộc ngày.")
        self.cbo_group_filter.currentIndexChanged.connect(self._change_group)
        filter_row.addWidget(self.cbo_group_filter)

        self.txt_lot_filter = QLineEdit()
        self.txt_lot_filter.setPlaceholderText("Tìm mã...")
        self.txt_lot_filter.textChanged.connect(self.reload_accounts)
        filter_row.addWidget(self.txt_lot_filter, 1)
        lv.addLayout(filter_row)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(4)
        btn_all = QPushButton("Chọn tất cả")
        btn_all.setToolTip("Chọn các nick còn chờ trong phiên, không chọn lại nick đã xong hoặc lỗi")
        btn_all.clicked.connect(self._select_rows)
        sel_row.addWidget(btn_all, 1)

        btn_none = QPushButton("Bỏ chọn")
        btn_none.setToolTip("Bỏ chọn tất cả")
        btn_none.clicked.connect(self._unselect_all)
        sel_row.addWidget(btn_none, 1)

        btn_ref = QPushButton("↻")
        btn_ref.setFixedWidth(28)
        btn_ref.setToolTip("Tải lại danh sách kênh")
        btn_ref.clicked.connect(self.reload_accounts)
        sel_row.addWidget(btn_ref)
        lv.addLayout(sel_row)

        self.lbl_session = QLabel()
        self.lbl_session.setWordWrap(True)
        self.lbl_session.setStyleSheet("color: #93c5fd; font-weight: 600; font-size: 11px;")
        lv.addWidget(self.lbl_session)
        session_row = QHBoxLayout()
        session_row.setSpacing(3)
        self.btn_resume = QPushButton("Tiếp tục")
        self.btn_resume.clicked.connect(lambda: self.resume_session())
        self.btn_retry = QPushButton("Chạy lại lỗi")
        self.btn_retry.clicked.connect(lambda: self.resume_session(retry=True))
        self.btn_new = QPushButton("Tạo phiên mới")
        self.btn_new.clicked.connect(self.prepare_new_session)
        for button in (self.btn_resume, self.btn_retry, self.btn_new):
            session_row.addWidget(button)
        lv.addLayout(session_row)

        self.tbl_accs = QTableWidget(0, 4)
        self.tbl_accs.setHorizontalHeaderLabels(["✓", "Mã", "Nguồn YT", "TT"])
        self.tbl_accs.setAlternatingRowColors(True)
        self.tbl_accs.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_accs.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_accs.verticalHeader().setVisible(False)
        self.tbl_accs.verticalHeader().setDefaultSectionSize(26)
        self.tbl_accs.setSortingEnabled(True)
        self.tbl_accs.horizontalHeader().setSortIndicatorShown(True)
        ha = self.tbl_accs.horizontalHeader()
        ha.setSectionResizeMode(0, QHeaderView.Fixed)
        self.tbl_accs.setColumnWidth(0, 26)
        ha.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        ha.setSectionResizeMode(2, QHeaderView.Stretch)
        ha.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        lv.addWidget(self.tbl_accs, 1)
        splitter.addWidget(left_w)

        # ==========================================================
        # COL 2 (CENTER): COMPACT PARAMS + RUN CONTROLS
        # ==========================================================
        mid_w = QWidget()
        mid_w.setMinimumWidth(290)
        mv = QVBoxLayout(mid_w)
        mv.setContentsMargins(3, 0, 3, 0)
        mv.setSpacing(5)

        gb_part = QGroupBox("✂️ 1. Chia Part (Video Dài YouTube)")
        g1 = QGridLayout(gb_part)
        g1.setContentsMargins(6, 8, 6, 6)
        g1.setSpacing(4)

        g1.addWidget(QLabel("Cắt:"), 0, 0)
        self.cbo_split_mode = QComboBox()
        self.cbo_split_mode.addItem("⚡ Smart 52~59s", "sub_60s")
        self.cbo_split_mode.addItem("📏 Chia đều cả Video", "full_even")
        self.cbo_split_mode.addItem("1️⃣ Không chia Part", "single")
        g1.addWidget(self.cbo_split_mode, 0, 1)

        g1.addWidget(QLabel("Part:"), 0, 2)
        self.txt_split_count = QLineEdit("3~5")
        self.txt_split_count.setMaximumWidth(56)
        g1.addWidget(self.txt_split_count, 0, 3)
        mv.addWidget(gb_part)

        gb_vis = QGroupBox("🎨 2. Khung Hình, Màu & Âm Thanh")
        g2 = QGridLayout(gb_vis)
        g2.setContentsMargins(6, 8, 6, 6)
        g2.setSpacing(4)

        g2.addWidget(QLabel("Nền:"), 0, 0)
        self.cbo_bg_style = QComboBox()
        self.cbo_bg_style.addItems(["Mờ Zoom (Blur)", "Đen (Black)", "Cắt tràn viền (Crop 9:16)"])
        g2.addWidget(self.cbo_bg_style, 0, 1)

        g2.addWidget(QLabel("Zoom:"), 0, 2)
        self.spin_zoom = QDoubleSpinBox()
        self.spin_zoom.setRange(0.3, 2.5)
        self.spin_zoom.setSingleStep(0.05)
        self.spin_zoom.setValue(1.60)
        self.spin_zoom.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.spin_zoom.setAlignment(Qt.AlignCenter)
        self.spin_zoom.setMaximumWidth(62)
        g2.addWidget(self.spin_zoom, 0, 3)

        g2.addWidget(QLabel("Màu:"), 1, 0)
        self.cbo_color = QComboBox()
        self.cbo_color.addItems(list(COLOR_PRESETS.keys()))
        g2.addWidget(self.cbo_color, 1, 1)

        g2.addWidget(QLabel("Tốc:"), 1, 2)
        self.cbo_speed = QComboBox()
        self.cbo_speed.addItems(["1.05x", "1.15x", "None (1.0x)"])
        self.cbo_speed.setMaximumWidth(74)
        g2.addWidget(self.cbo_speed, 1, 3)

        chk_row = QHBoxLayout()
        chk_row.setSpacing(6)
        self.chk_limiter = QCheckBox("🔊 20dB")
        self.chk_limiter.setToolTip("Chuẩn hóa âm thanh 20dB Limiter kiểu CapCut")
        self.chk_limiter.setChecked(True)
        self.chk_mirror = QCheckBox("🪞 Lật")
        self.chk_mirror.setToolTip("Lật gương ngang khung hình")
        self.chk_force_cpu = QCheckBox("🖥️ CPU")
        self.chk_force_cpu.setToolTip("Ép render bằng CPU libx264 thay vì GPU NVENC")
        chk_row.addWidget(self.chk_limiter)
        chk_row.addWidget(self.chk_mirror)
        chk_row.addWidget(self.chk_force_cpu)
        chk_row.addStretch()
        g2.addLayout(chk_row, 2, 0, 1, 4)

        # Dòng chỉnh Chữ & Tọa độ gọn gàng (Toàn bộ khung hình, màu nền/chữ Title & Part + kéo tọa độ nằm trong 1 Studio!)
        banner_row = QHBoxLayout()
        banner_row.setSpacing(5)
        self.chk_header = QCheckBox("Tiêu đề")
        self.chk_header.setChecked(True)
        banner_row.addWidget(self.chk_header)

        self.chk_part_badge = QCheckBox("Part")
        self.chk_part_badge.setChecked(True)
        banner_row.addWidget(self.chk_part_badge)

        btn_preview = QPushButton("👁️ Màu && Khung Hình")
        btn_preview.setProperty("class", "btn-primary")
        btn_preview.setToolTip("Mở Studio: chọn tỷ lệ khung hình, màu nền/chữ riêng cho Tiêu đề & Part, cỡ chữ và kéo thả tọa độ")
        btn_preview.clicked.connect(self._show_916_preview)
        banner_row.addWidget(btn_preview, 1)
        g2.addLayout(banner_row, 3, 0, 1, 4)
        mv.addWidget(gb_vis)

        gb_up = QGroupBox("🚀 3. Cấu Hình Đăng TikTok")
        g3 = QGridLayout(gb_up)
        g3.setContentsMargins(6, 8, 6, 6)
        g3.setSpacing(4)

        g3.addWidget(QLabel("VPN:"), 0, 0)
        self.cbo_up_vpn = QComboBox()
        self.cbo_up_vpn.addItems(["ExpressVPN CLI", "HMA Proxy Farm", "ExpressVPN Proxy Farm"])
        g3.addWidget(self.cbo_up_vpn, 0, 1)

        g3.addWidget(QLabel("Ngày:"), 0, 2)
        self.spin_up_days = QSpinBox()
        self.spin_up_days.setRange(0, 10)
        self.spin_up_days.setSpecialValueText("Ngay")
        self.spin_up_days.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.spin_up_days.setAlignment(Qt.AlignCenter)
        self.spin_up_days.setMaximumWidth(48)
        self.spin_up_days.setToolTip("Ngay (0) = Đăng ngay lập tức từng Part; 1..10 = Chia lịch N ngày")
        g3.addWidget(self.spin_up_days, 0, 3)

        up_chk_row = QHBoxLayout()
        up_chk_row.setSpacing(6)
        self.chk_up_hide_d2 = QCheckBox("🙈 Ẩn Chrome (Desktop 2)")
        self.chk_up_hide_d2.setToolTip("Bỏ tích = Hiện Chrome trực tiếp; Tích = Ẩn sang Desktop 2")
        up_chk_row.addWidget(self.chk_up_hide_d2, 1)

        btn_up_kho = QPushButton("📁 Kho")
        btn_up_kho.setToolTip("Chọn thư mục kho outputs chứa video đăng")
        btn_up_kho.setMaximumWidth(64)
        btn_up_kho.clicked.connect(self._browse_upload_outdir)
        up_chk_row.addWidget(btn_up_kho)
        g3.addLayout(up_chk_row, 1, 0, 1, 4)
        mv.addWidget(gb_up)

        mv.addStretch()

        save_row = QHBoxLayout()
        self.btn_save_config = QPushButton("💾 Lưu cấu hình")
        self.btn_save_config.setProperty("class", "btn-primary")
        self.btn_save_config.setToolTip("Lưu và kiểm tra lại cấu hình Đăng và Render. Các thay đổi vẫn được tự động lưu.")
        self.btn_save_config.clicked.connect(self._save_config_now)
        save_row.addWidget(self.btn_save_config)
        self.lbl_save_status = QLabel("Tự động lưu")
        self.lbl_save_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_save_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        save_row.addWidget(self.lbl_save_status, 1)
        mv.addLayout(save_row)

        act_box = QHBoxLayout()
        act_box.setSpacing(4)

        self.btn_stream_run = QPushButton("⚡ QUÉT ➔ RENDER ➔ ĐĂNG")
        self.btn_stream_run.setProperty("class", "btn-success")
        self.btn_stream_run.setMinimumHeight(34)
        self.btn_stream_run.clicked.connect(lambda: self.start_pipeline(auto_upload=True))
        act_box.addWidget(self.btn_stream_run, 2)

        self.btn_render_only = QPushButton("🎬 Cất Kho")
        self.btn_render_only.setMinimumHeight(34)
        self.btn_render_only.clicked.connect(lambda: self.start_pipeline(auto_upload=False))
        act_box.addWidget(self.btn_render_only, 1)

        self.btn_stop = QPushButton("⏹️")
        self.btn_stop.setProperty("class", "btn-danger")
        self.btn_stop.setMinimumHeight(34)
        self.btn_stop.setFixedWidth(36)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setToolTip("Dừng cả render và đăng của phiên, giữ tiến độ để tiếp tục")
        self.btn_stop.clicked.connect(lambda: self.stop_pipeline())
        act_box.addWidget(self.btn_stop)
        mv.addLayout(act_box)

        self.prog = QProgressBar()
        self.prog.setFormat("Sẵn sàng chạy cuốn chiếu")
        mv.addWidget(self.prog)
        splitter.addWidget(mid_w)

        # ==========================================================
        # COL 3 (RIGHT): WIDE FULL-HEIGHT LIVE LOG CONSOLE
        # ==========================================================
        right_w = QWidget()
        right_w.setMinimumWidth(340)
        rv = QVBoxLayout(right_w)
        rv.setContentsMargins(4, 0, 0, 0)
        rv.setSpacing(4)

        log_hdr = QHBoxLayout()
        lbl_log = QLabel("📜 Nhật Ký Chi Tiết (Tiến Độ • Delay • Lỗi)")
        lbl_log.setStyleSheet("color: #34d399; font-weight: 700; font-size: 11px;")
        log_hdr.addWidget(lbl_log)
        log_hdr.addStretch()
        btn_clr = QPushButton("🧹 Xóa")
        btn_clr.clicked.connect(lambda: self._log_buf.clear())
        log_hdr.addWidget(btn_clr)
        rv.addLayout(log_hdr)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.txt_log.setMaximumBlockCount(1200)
        self.txt_log.setStyleSheet(
            "background-color: #080c10; color: #e2e8f0; font-family: Consolas, monospace; font-size: 11.5px; border: 1px solid #1e2c3a; padding: 4px;"
        )
        self._log_buf = LogBatchBuffer(self.txt_log, interval_ms=80, parent=self)
        rv.addWidget(self.txt_log, 1)
        splitter.addWidget(right_w)

        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 5)
        splitter.setSizes([255, 310, 485])
        root.addWidget(splitter, 1)

    def refresh_group_selector(self, accounts=None):
        if accounts is None:
            accounts = self._active_accounts()
        combo = self.cbo_group_filter
        current = combo.currentData() if combo.count() else db_manager.get_meta("last_render_group", "T1")
        counts = Counter(account.get("render_group") or "T1" for account in accounts)
        with QSignalBlocker(combo):
            combo.clear()
            for group in db_manager.list_render_groups():
                combo.addItem(f"{group} ({counts[group]} nick)", group)
            combo.addItem(f"Tất cả ({len(accounts)} nick)", "")
            index = combo.findData(current)
            combo.setCurrentIndex(max(0, index))
            if index < 0:
                self._new_session = False

    def _change_group(self):
        self._new_session = False
        with QSignalBlocker(self.txt_lot_filter):
            self.txt_lot_filter.clear()
        self.reload_accounts()

    def _active_accounts(self):
        return [account for account in db_manager.get_active_accounts()
                if (account.get("status") or "running").lower() not in ("paused", "graduated")]

    def refresh_country_selector(self):
        self.refresh_group_selector()

    def _connect_config_signals(self):
        for combo in (self.cbo_split_mode, self.cbo_bg_style, self.cbo_color, self.cbo_speed):
            combo.currentIndexChanged.connect(self._save_render_cfg)
        for check in (self.chk_limiter, self.chk_mirror, self.chk_force_cpu, self.chk_header, self.chk_part_badge):
            check.toggled.connect(self._save_render_cfg)
        self.txt_split_count.textChanged.connect(self._save_render_cfg)
        self.spin_zoom.valueChanged.connect(self._on_zoom_changed)
        self.cbo_up_vpn.currentTextChanged.connect(self._save_upload_cfg)
        self.spin_up_days.valueChanged.connect(self._save_upload_cfg)
        self.chk_up_hide_d2.toggled.connect(self._save_upload_cfg)

    def _on_zoom_changed(self, zoom: float):
        self.video_scale_x = self.video_scale_y = round(zoom * 100, 2)
        self._save_render_cfg()

    def _show_916_preview(self):
        from ui.dialog_overlay_studio import OverlayPositionStudioDialog

        cur_cfg = self.collect_ui_cfg()
        dlg = OverlayPositionStudioDialog(cur_cfg, parent=self)
        if dlg.exec() == QDialog.Accepted:
            updated = dlg.get_result_cfg()
            self.aspect_str = str(updated.get("aspect") or self.aspect_str)
            self.header_bg_hex = str(updated.get("header_bg_color") or self.header_bg_hex)
            self.header_fg_hex = str(updated.get("header_text_color") or self.header_fg_hex)
            self.part_bg_hex = str(updated.get("part_bg_color") or self.part_bg_hex)
            self.part_fg_hex = str(updated.get("part_text_color") or self.part_fg_hex)
            self.banner_style = str(updated.get("banner_style") or self.banner_style)
            self.part_fmt = str(updated.get("part_fmt") or self.part_fmt)
            self.header_y_pct = float(updated.get("header_y_pct", -1.0))
            self.part_y_pct = float(updated.get("part_y_pct", -1.0))
            self.header_font_size = int(updated.get("header_font_size", 52) or 52)
            self.part_font_size = int(updated.get("part_font_size", 68) or 68)
            self.video_scale_x = float(updated.get("video_scale_x", self.video_scale_x))
            self.video_scale_y = float(updated.get("video_scale_y", self.video_scale_y))
            self.video_x_pct = float(updated.get("video_x_pct", self.video_x_pct))
            self.video_y_pct = float(updated.get("video_y_pct", self.video_y_pct))
            with QSignalBlocker(self.spin_zoom):
                self.spin_zoom.setValue(round(self.video_scale_y / 100.0, 2))
            self._save_render_cfg()

    def load_cfg_to_ui(self):
        c = self.cfg
        idx_s = self.cbo_split_mode.findData(c.get("split_mode", "sub_60s"))
        if idx_s >= 0:
            self.cbo_split_mode.setCurrentIndex(idx_s)
        self.txt_split_count.setText(str(c.get("split_count", "3~5")))

        idx_bg = self.cbo_bg_style.findText(c.get("bg_style", "Mờ Zoom (Blur)"))
        if idx_bg >= 0:
            self.cbo_bg_style.setCurrentIndex(idx_bg)
        self.spin_zoom.setValue(float(c.get("blur_zoom_val", 1.60)))

        idx_col = self.cbo_color.findText(c.get("color_preset", "Tươi màu & Sắc nét"))
        if idx_col >= 0:
            self.cbo_color.setCurrentIndex(idx_col)

        spd = str(c.get("speed_mode", "1.05x"))
        idx_spd = self.cbo_speed.findText(spd, Qt.MatchStartsWith)
        if idx_spd >= 0:
            self.cbo_speed.setCurrentIndex(idx_spd)

        self.chk_limiter.setChecked(bool(c.get("limiter_20db", True)))
        self.chk_mirror.setChecked(bool(c.get("mirror", False)))
        self.chk_force_cpu.setChecked(bool(c.get("force_cpu", False)))
        self.chk_header.setChecked(bool(c.get("show_header", True)))
        self.chk_part_badge.setChecked(bool(c.get("show_part", True)))
        self._saved_render = self._render_values()
        self.load_upload_cfg_to_ui()

    def load_upload_cfg_to_ui(self):
        data = load_upload_config(UPLOAD_CFG_FILE)
        with QSignalBlocker(self.cbo_up_vpn), QSignalBlocker(self.spin_up_days), QSignalBlocker(self.chk_up_hide_d2):
            self.cbo_up_vpn.setCurrentText(str(data["vpn_choice"]))
            self.spin_up_days.setValue(data["schedule_days"])
            self.chk_up_hide_d2.setChecked(bool(data["hide_desktop2"]))
        self._up_custom_outdir = str(data.get("custom_outdir") or OUTPUTS_DIR)
        self._saved_upload = self._upload_values()

    def _browse_upload_outdir(self):
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục kho Outputs để đăng", self._up_custom_outdir)
        if chosen:
            self._up_custom_outdir = chosen
            if self._save_upload_cfg():
                self.log(f"📁 Đã đổi thư mục kho đăng: {chosen}")

    def _upload_values(self) -> Dict[str, Any]:
        return {
            "vpn_choice": self.cbo_up_vpn.currentText(),
            "schedule_days": self.spin_up_days.value(),
            "hide_desktop2": self.chk_up_hide_d2.isChecked(),
            "custom_outdir": self._up_custom_outdir,
        }

    def _show_save_status(self, section: str, saved: bool):
        if saved:
            self._config_errors.discard(section)
        else:
            self._config_errors.add(section)
        if self._config_errors:
            self.lbl_save_status.setText("Lỗi lưu: " + ", ".join(sorted(self._config_errors)))
            self.lbl_save_status.setStyleSheet("color: #fb7185; font-size: 11px; font-weight: 600;")
            self.lbl_save_status.setToolTip("Kiểm tra quyền ghi thư mục data rồi bấm Lưu cấu hình để thử lại.")
        else:
            self.lbl_save_status.setText(f"✓ Đã lưu lúc {datetime.now():%H:%M:%S}")
            self.lbl_save_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 600;")
            self.lbl_save_status.setToolTip("Đã đọc lại và xác nhận dữ liệu vừa lưu.")

    def _save_upload_cfg(self, *, force: bool = False) -> bool:
        values = self._upload_values()
        changes = {key: value for key, value in values.items() if self._saved_upload[key] != value}
        if force or "Đăng" in self._config_errors:
            changes = values
        if not changes:
            return True
        saved = save_upload_config(changes, UPLOAD_CFG_FILE)
        self._show_save_status("Đăng", saved)
        if not saved:
            self.log("❌ Không lưu được cấu hình đăng. Kiểm tra upload_config.json và quyền ghi thư mục data.")
            return False
        self._saved_upload = values
        self.upload_config_changed_signal.emit()
        return True

    def _render_values(self) -> Dict[str, Any]:
        spd_raw = self.cbo_speed.currentText()
        spd = "None" if "None" in spd_raw else spd_raw
        bg = self.cbo_bg_style.currentText()
        is_sharp = self.banner_style != "rounded"
        return {
            "aspect": self.aspect_str,
            "split_mode": self.cbo_split_mode.currentData() or "sub_60s",
            "split_count": self.txt_split_count.text().strip() or "3~5",
            "bg_style": bg,
            "blur_bg": "Cắt tràn" not in bg,
            "blur_zoom_val": float(self.spin_zoom.value()),
            "video_scale_x": float(self.video_scale_x),
            "video_scale_y": float(self.video_scale_y),
            "video_x_pct": float(self.video_x_pct),
            "video_y_pct": float(self.video_y_pct),
            "color_preset": self.cbo_color.currentText(),
            "speed_mode": spd,
            "limiter_20db": self.chk_limiter.isChecked(),
            "mirror": self.chk_mirror.isChecked(),
            "force_cpu": self.chk_force_cpu.isChecked(),
            "show_header": self.chk_header.isChecked(),
            "banner_style": self.banner_style,
            "header_bg_color": self.header_bg_hex,
            "header_text_color": self.header_fg_hex,
            "header_y_pct": self.header_y_pct,
            "header_font_size": self.header_font_size,
            "part_bg_color": self.part_bg_hex,
            "part_text_color": self.part_fg_hex,
            "part_y_pct": self.part_y_pct,
            "part_font_size": self.part_font_size,
            "part_fmt": self.part_fmt or ("part" if is_sharp else "Part"),
            "show_part": self.chk_part_badge.isChecked(),
        }

    def _save_render_cfg(self, *, force: bool = False) -> bool:
        values = self._render_values()
        if not force and "Render" not in self._config_errors and values == self._saved_render:
            return True
        saved = save_render_config(values)
        self._show_save_status("Render", saved)
        if not saved:
            self.log("❌ Không lưu được cấu hình render. Kiểm tra render_config.json và quyền ghi thư mục data.")
            return False
        self._saved_render = values
        self.cfg.update(values)
        return True

    def flush_settings(self, *, force: bool = False) -> bool:
        self.spin_up_days.interpretText()
        self.spin_zoom.interpretText()
        upload_ok = self._save_upload_cfg(force=force)
        return self._save_render_cfg(force=force) and upload_ok

    def _save_config_now(self):
        if self.flush_settings(force=True):
            days = self.spin_up_days.value()
            schedule = f"{days} ngày" if days else "Đăng ngay"
            self.log(f"✅ Đã lưu và kiểm tra cấu hình Đăng và Render. Lịch: {schedule}.")

    def collect_ui_cfg(self) -> Dict[str, Any]:
        cfg = {**self.cfg, **self._render_values()}
        cfg["ai_title_mode"] = str(load_app_settings().get("cli_preferred_engine") or "cli_auto")
        return cfg

    def _busy(self):
        window = self.window()
        upload = getattr(window, "_tab_instances", {}).get(3)
        return self._session_running or bool(upload and (
            getattr(upload, "session_busy", False) or getattr(upload, "cleanup_busy", False)
            or upload.is_running_batch or upload.workers
        ))

    def _show_session(self, session, group, visible_ids, group_ids):
        busy = self._busy()
        if not busy:
            self._auto_upload_active = False
        statuses = session["items"] if session else {}
        counts = Counter(statuses.values())
        visible = Counter(statuses.get(aid, "outside") for aid in visible_ids)
        done = counts["done"]
        failed = counts["failed"]
        total = sum(counts.values())
        remaining = total - done - failed
        label = group or "Tất cả"
        if session:
            mode = "Đăng" if session["auto_upload"] else "Cất kho"
            running = counts["running"] + counts["uploading"] if busy else 0
            unavailable = sum(aid not in group_ids and status != "done" for aid, status in statuses.items())
            warning = f"\n{unavailable} nick đã chuyển nhóm hoặc không còn hoạt động" if unavailable else ""
            self.lbl_session.setText(
                f"{label} · {mode} · Xong {done}/{total} · Lỗi {failed}\n"
                f"Đang chạy {running} · Chờ {remaining - running}{warning}"
            )
        else:
            hint = "Bỏ tích nick đã chạy ở bản cũ." if not self._new_session else "Kiểm tra nick trước khi chạy lại."
            self.lbl_session.setText(f"{label} · {len(visible_ids)} nick · Chọn nick để bắt đầu phiên\n{hint}")
        self.btn_resume.setEnabled(not busy and any(visible[state] for state in ("pending", "running", "ready", "uploading")))
        self.btn_retry.setEnabled(not busy and visible["failed"] > 0)
        self.btn_new.setEnabled(not busy and bool(session))
        self.btn_stream_run.setEnabled(not busy and not session and bool(visible_ids))
        self.btn_render_only.setEnabled(not busy and not session and bool(visible_ids))
        self.btn_stop.setEnabled(self._session_running or (busy and self._auto_upload_active))
        self.cbo_group_filter.setEnabled(not busy)
        self.btn_resume.setToolTip("Tiếp tục các nick đã tích còn dở, giữ nguyên chế độ của phiên")
        self.btn_retry.setToolTip("Chỉ chạy lại các nick lỗi trong phiên sau khi đã kiểm tra")
        if not self._session_running:
            self.prog.setRange(0, max(1, total))
            self.prog.setValue(done)
            self.prog.setFormat(f"Phiên: {done}/{total} xong · {failed} lỗi" if session else "Sẵn sàng chạy cuốn chiếu")

    def reload_accounts(self):
        active_accs = self._active_accounts()
        self.refresh_group_selector(active_accs)
        group = self.cbo_group_filter.currentData()
        lot_kw = self.txt_lot_filter.text().strip().lower()
        session = None if self._new_session else db_manager.get_render_session(group)
        statuses = session["items"] if session else {}
        selection_key = (group, session["id"] if session else None)
        if self._selection_key == selection_key:
            for row in range(self.tbl_accs.rowCount()):
                item = self.tbl_accs.item(row, 0)
                if item and item.flags() & Qt.ItemIsUserCheckable:
                    self._checked_accounts[item.data(Qt.UserRole)["id"]] = item.checkState() == Qt.Checked
        else:
            self._checked_accounts.clear()
        self._selection_key = selection_key
        filtered = []
        group_ids = set()
        for account in active_accs:
            if group and (account.get("render_group") or "T1") != group:
                continue
            group_ids.add(account["id"])
            note = (account.get("gpm_note") or account.get("phone_note") or "").strip()
            if not lot_kw or lot_kw in note.lower():
                filtered.append(account)

        self._show_session(session, group, {account["id"] for account in filtered}, group_ids)
        busy = self._busy()
        labels = {
            "done": ("✅ Xong", "#10b981"), "failed": ("Lỗi", "#fb7185"),
            "pending": ("Chờ", "#fbbf24"), "ready": ("Chờ đăng", "#60a5fa"),
            "running": ("Xử lý" if busy else "Dở dang", "#60a5fa"),
            "uploading": ("Đang up" if busy else "Up dở", "#60a5fa"),
            "outside": ("Ngoài phiên", "#94a3b8"),
        }
        was_sorting = self.tbl_accs.isSortingEnabled()
        self.tbl_accs.setSortingEnabled(False)
        try:
            self.tbl_accs.setRowCount(len(filtered))
            for row, account in enumerate(filtered):
                aid = int(account["id"])
                note = (account.get("gpm_note") or account.get("phone_note") or f"#{aid}").strip()
                status = statuses.get(aid, "outside" if session else "pending")
                selectable = status not in ("done", "outside", "failed")
                check = SortableTableItem("", sort_key=aid)
                check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled if selectable else Qt.NoItemFlags)
                check.setCheckState(Qt.Checked if selectable and self._checked_accounts.get(aid, True) else Qt.Unchecked)
                check.setData(Qt.UserRole, account)
                self.tbl_accs.setItem(row, 0, check)
                self.tbl_accs.setItem(row, 1, SortableTableItem(note, sort_key=natural_sort_key(note)))
                country = (account.get("group_country_code") or "US").upper()
                source = account.get("source_group_name") or "—"
                self.tbl_accs.setItem(row, 2, SortableTableItem(f"[{country}] {source}", sort_key=(country, source.lower())))
                label, color = labels[status]
                state = SortableTableItem(label, sort_key=(status, natural_sort_key(note)))
                state.setForeground(QColor(color))
                state.setTextAlignment(Qt.AlignCenter)
                self.tbl_accs.setItem(row, 3, state)
        finally:
            self.tbl_accs.setSortingEnabled(was_sorting)

    def _select_rows(self):
        for row in range(self.tbl_accs.rowCount()):
            item = self.tbl_accs.item(row, 0)
            if item and item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(Qt.Checked)

    def _unselect_all(self):
        for r in range(self.tbl_accs.rowCount()):
            it = self.tbl_accs.item(r, 0)
            if it:
                it.setCheckState(Qt.Unchecked)

    def log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._log_buf.push(f"[{ts}] {msg}")

    def prepare_new_session(self):
        if self._busy():
            return
        group = self.cbo_group_filter.currentData()
        if QMessageBox.question(
            self, "Tạo phiên mới", f"Chạy lượt mới cho {group or 'Tất cả'}? Các nick đã xong có thể được chạy lại. "
            "Tiến độ phiên cũ chỉ được thay thế khi bấm chạy. Lịch sử video vẫn được giữ.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._new_session = True
        self._selection_key = None
        with QSignalBlocker(self.txt_lot_filter):
            self.txt_lot_filter.clear()
        self.reload_accounts()

    def resume_session(self, retry: bool = False):
        self.start_pipeline(resume=True, retry=retry)

    def start_pipeline(self, auto_upload: bool = True, *, resume: bool = False, retry: bool = False):
        if self._busy() or (self.worker and self.worker.isRunning()):
            return
        if not self.flush_settings():
            QMessageBox.warning(self, "Chưa lưu cấu hình", "Không thể lưu cấu hình đăng hoặc render. Đã dừng để tránh chạy sai lịch.")
            return
        group = self.cbo_group_filter.currentData()
        session = db_manager.get_render_session(group)
        if (resume and not session) or (not resume and session and not self._new_session):
            self.reload_accounts()
            return
        selected_ids = []
        for row in range(self.tbl_accs.rowCount()):
            item = self.tbl_accs.item(row, 0)
            if item and (retry or item.checkState() == Qt.Checked):
                selected_ids.append(int(item.data(Qt.UserRole)["id"]))
        active = {int(account["id"]): account for account in self._active_accounts()
                  if not group or (account.get("render_group") or "T1") == group}
        selected = []
        for aid in dict.fromkeys(selected_ids):
            if aid not in active:
                continue
            if resume:
                status = session["items"].get(aid)
                if not status or status == "done" or (status == "failed") != retry:
                    continue
            selected.append(dict(active[aid]))
        if not selected:
            QMessageBox.information(self, "Không có nick phù hợp", "Kiểm tra nhóm, bộ lọc và các nick còn lại trong phiên.")
            return
        label = group or "Tất cả"
        notes = [(account.get("gpm_note") or account.get("phone_note") or "").strip().upper() for account in selected]
        if not all(notes) or len(set(notes)) != len(notes):
            QMessageBox.warning(self, "Trùng hoặc thiếu mã nick", "Kiểm tra mã note của các nick đã chọn để tránh đăng nhầm thư mục.")
            return
        if retry and QMessageBox.question(
            self, "Chạy lại nick lỗi", f"Chạy lại {len(selected)} nick lỗi của {label}? Hãy kiểm tra đăng nhập và các phần đã đăng trước khi thử lại.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        if resume:
            interrupted = sum(session["items"][account["id"]] == "uploading" for account in selected)
            if interrupted and QMessageBox.question(
                self, "Phiên bị gián đoạn", f"Có {interrupted} nick dừng khi đang đăng. Hãy kiểm tra tiến độ trên TikTok trước khi tiếp tục để tránh đăng trùng. Tiếp tục?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        try:
            db_manager.set_meta("last_render_group", group)
            if resume:
                auto_upload = session["auto_upload"]
                session_id = session["id"]
                for account in selected:
                    aid = account["id"]
                    account["render_session_folder"] = session["folders"].get(aid, "")
                    account["render_session_retry"] = retry
                    if retry and not db_manager.set_render_session_status(session_id, aid, "pending"):
                        raise RuntimeError("Không thể khôi phục nick lỗi trong phiên.")
            else:
                session_id = db_manager.create_render_session(group, [account["id"] for account in selected], auto_upload)
            for account in selected:
                account["render_session_id"] = session_id
        except Exception as exc:
            QMessageBox.warning(self, "Không thể lưu phiên", str(exc))
            self.reload_accounts()
            return
        self._new_session = False
        self._session_running = True
        self._auto_upload_active = auto_upload
        cfg = self.collect_ui_cfg()
        cfg["auto_upload_after_render"] = auto_upload
        self.reload_accounts()
        self.prog.setRange(0, len(selected))
        self.prog.setValue(0)
        mode = "QUÉT ➔ RENDER ➔ ĐĂNG" if auto_upload else "CHỈ RENDER CẤT KHO"
        action = "CHẠY LẠI LỖI" if retry else ("TIẾP TỤC" if resume else "BẮT ĐẦU")
        self.log(f"⚡ {action} {mode} · {label} · Phiên #{session_id} ({len(selected)} nick)")
        if auto_upload:
            self.producer_started_signal.emit(selected, label)
        self.worker = AutoTTPipelineWorker(
            accounts=selected,
            render_config=cfg,
            auto_swap_on_exhausted=True,
            parent=self,
        )
        self.worker.log_signal.connect(self.log)
        self.worker.progress_signal.connect(self._on_progress)
        self.worker.channel_started_signal.connect(self._on_channel_started)
        self.worker.channel_ready_signal.connect(self._on_channel_ready)
        self.worker.backlog_stall_signal.connect(self._on_backlog_stall)
        self.worker.finished_signal.connect(self._on_finished)
        self.worker.start()

    def _on_progress(self, cur: int, tot: int, text: str):
        self.prog.setRange(0, max(1, tot))
        self.prog.setValue(cur)
        self.prog.setFormat(text)
        self.reload_accounts()

    def _on_channel_started(self, ma_note: str, out_folder: str):
        if getattr(self, "_auto_upload_active", False):
            self.producer_channel_started_signal.emit(ma_note, out_folder)

    def _on_channel_ready(self, ma_note: str, out_folder: str):
        if getattr(self, "_auto_upload_active", False):
            self.producer_channel_ready_signal.emit(ma_note, out_folder)

    def _on_backlog_stall(self, _ready_cnt: int = 0):
        if getattr(self, "_auto_upload_active", False):
            self.producer_backlog_signal.emit()

    def stop_pipeline(self, *, stop_upload: bool = True):
        if self._auto_upload_active:
            self._auto_upload_active = False
            if stop_upload:
                self.producer_stop_signal.emit()
        if self.worker and self.worker.isRunning():
            self.log("🛑 Đang dừng an toàn luồng Tải & Render...")
            self.worker.cancel()
        self.reload_accounts()

    def _on_finished(self, ok_cnt: int, fail_cnt: int, exh_cnt: int):
        self._session_running = False
        if getattr(self, "_auto_upload_active", False):
            self.producer_finished_signal.emit()
        self.log(f"🏁 Kết thúc luồng render: Thành công {ok_cnt} | Lỗi {fail_cnt} | Cạn bài {exh_cnt}.")
        self.reload_accounts()
