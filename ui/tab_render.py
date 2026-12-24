# -*- coding: utf-8 -*-
"""
Tab 3: Quét Kênh YouTube Chưa Up ➔ CLI AI Prefetch ➔ Render GPU NVENC ➔ Đẩy Đăng Luôn (`ui/tab_render.py`).
Thiết kế lại theo AI Spec: Bàn làm việc Ngang 3 Cột (Danh sách Kênh | Thông số Render Gọn | Nhật ký Live)
— triệt tiêu hoàn toàn cảm giác dài lênh khênh theo chiều dọc!
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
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

from config.settings import BASE_DIR, UPLOAD_CFG_FILE, load_app_settings, load_render_config, save_render_config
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
    producer_channel_started_signal = Signal(str)
    producer_channel_ready_signal = Signal(str)
    producer_finished_signal = Signal()
    upload_config_changed_signal = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker: Optional[AutoTTPipelineWorker] = None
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
        self.refresh_country_selector()
        self.load_cfg_to_ui()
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
        left_w.setMinimumWidth(235)
        lv = QVBoxLayout(left_w)
        lv.setContentsMargins(0, 0, 3, 0)
        lv.setSpacing(4)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(4)
        self.cbo_group_filter = QComboBox()
        self.cbo_cc_filter = self.cbo_group_filter
        self.cbo_group_filter.setMinimumWidth(86)
        self.cbo_group_filter.setMaximumWidth(115)
        self.cbo_group_filter.setToolTip("Chọn Nhóm kênh (VD: Nhóm 1, Nhóm 2...)")
        self.cbo_group_filter.currentIndexChanged.connect(self.reload_accounts)
        filter_row.addWidget(self.cbo_group_filter)

        self.txt_lot_filter = QLineEdit()
        self.txt_lot_filter.setPlaceholderText("Tìm mã...")
        self.txt_lot_filter.textChanged.connect(self.reload_accounts)
        filter_row.addWidget(self.txt_lot_filter, 1)
        lv.addLayout(filter_row)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(4)
        btn_all = QPushButton("Chưa up")
        btn_all.setToolTip("Chọn toàn bộ kênh chưa đăng hôm nay")
        btn_all.clicked.connect(lambda: self._select_rows(only_not_uploaded=True))
        sel_row.addWidget(btn_all, 1)

        btn_all_force = QPushButton("Tất cả")
        btn_all_force.setToolTip("Chọn tất cả kênh trong danh sách")
        btn_all_force.clicked.connect(lambda: self._select_rows(only_not_uploaded=False))
        sel_row.addWidget(btn_all_force, 1)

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
        self.spin_zoom.setRange(0.7, 2.2)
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
        self.cbo_up_vpn.currentTextChanged.connect(lambda _: self._save_upload_cfg())
        g3.addWidget(self.cbo_up_vpn, 0, 1)

        g3.addWidget(QLabel("Ngày:"), 0, 2)
        self.spin_up_days = QSpinBox()
        self.spin_up_days.setRange(0, 10)
        self.spin_up_days.setValue(0)
        self.spin_up_days.setSpecialValueText("Ngay")
        self.spin_up_days.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.spin_up_days.setAlignment(Qt.AlignCenter)
        self.spin_up_days.setMaximumWidth(48)
        self.spin_up_days.setToolTip("Ngay (0) = Đăng ngay lập tức từng Part; 1..10 = Chia lịch N ngày")
        self.spin_up_days.valueChanged.connect(lambda _: self._save_upload_cfg())
        g3.addWidget(self.spin_up_days, 0, 3)

        up_chk_row = QHBoxLayout()
        up_chk_row.setSpacing(6)
        self.chk_up_hide_d2 = QCheckBox("🙈 Ẩn Chrome (Desktop 2)")
        self.chk_up_hide_d2.setToolTip("Bỏ tích = Hiện Chrome trực tiếp; Tích = Ẩn sang Desktop 2")
        self.chk_up_hide_d2.stateChanged.connect(lambda _: self._save_upload_cfg())
        up_chk_row.addWidget(self.chk_up_hide_d2, 1)

        btn_up_kho = QPushButton("📁 Kho")
        btn_up_kho.setToolTip("Chọn thư mục kho outputs chứa video đăng")
        btn_up_kho.setMaximumWidth(64)
        btn_up_kho.clicked.connect(self._browse_upload_outdir)
        up_chk_row.addWidget(btn_up_kho)
        g3.addLayout(up_chk_row, 1, 0, 1, 4)
        mv.addWidget(gb_up)

        mv.addStretch()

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
        self.btn_stop.clicked.connect(self.stop_pipeline)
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

    def refresh_group_selector(self):
        cur = self.cbo_group_filter.currentData() or "GROUP_1"
        self.cbo_group_filter.blockSignals(True)
        self.cbo_group_filter.clear()
        self.cbo_group_filter.addItem("Nhóm 1", "GROUP_1")
        idx = self.cbo_group_filter.findData(cur)
        self.cbo_group_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.cbo_group_filter.blockSignals(False)

    def refresh_country_selector(self):
        self.refresh_group_selector()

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
            self.spin_zoom.setValue(round(self.video_scale_y / 100.0, 2))
            self.collect_ui_cfg()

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
        self.load_upload_cfg_to_ui()

    def load_upload_cfg_to_ui(self):
        import json as _json
        data = {}
        if UPLOAD_CFG_FILE.is_file():
            try:
                data = _json.loads(UPLOAD_CFG_FILE.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        widgets = (self.cbo_up_vpn, self.spin_up_days, self.chk_up_hide_d2)
        for w in widgets:
            w.blockSignals(True)
        vpn_txt = str(data.get("vpn_choice") or "ExpressVPN CLI")
        idx_v = self.cbo_up_vpn.findText(vpn_txt)
        if idx_v >= 0:
            self.cbo_up_vpn.setCurrentIndex(idx_v)
        raw_days = data.get("schedule_days", 0)
        self.spin_up_days.setValue(max(0, int(raw_days if raw_days is not None else 0)))
        self.chk_up_hide_d2.setChecked(bool(data.get("hide_desktop2", False)))
        self._up_custom_outdir = str(data.get("custom_outdir") or str(BASE_DIR / "outputs"))
        for w in widgets:
            w.blockSignals(False)

    def _browse_upload_outdir(self):
        cur = getattr(self, "_up_custom_outdir", str(BASE_DIR / "outputs"))
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục kho Outputs để đăng", cur)
        if chosen:
            self._up_custom_outdir = chosen
            self._save_upload_cfg()
            self.log(f"📁 Đã đổi thư mục kho đăng: {chosen}")

    def _save_upload_cfg(self):
        import json as _json
        data = {}
        if UPLOAD_CFG_FILE.is_file():
            try:
                data = _json.loads(UPLOAD_CFG_FILE.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data.setdefault("parallel", 1)
        data.setdefault("follow_gui", True)
        data.setdefault("turbo", True)
        data.update({
            "vpn_choice": self.cbo_up_vpn.currentText(),
            "schedule_days": max(0, int(self.spin_up_days.value())),
            "hide_desktop2": bool(self.chk_up_hide_d2.isChecked()),
            "custom_outdir": getattr(self, "_up_custom_outdir", data.get("custom_outdir") or str(BASE_DIR / "outputs")),
        })
        try:
            UPLOAD_CFG_FILE.parent.mkdir(parents=True, exist_ok=True)
            UPLOAD_CFG_FILE.write_text(_json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        self.upload_config_changed_signal.emit()

    def collect_ui_cfg(self) -> Dict[str, Any]:
        spd_raw = self.cbo_speed.currentText()
        spd = "None" if "None" in spd_raw else spd_raw
        bg = self.cbo_bg_style.currentText()
        is_sharp = self.banner_style != "rounded"
        cli_eng = str(load_app_settings().get("cli_preferred_engine") or "cli_auto")
        new_cfg = {
            "filter_mode": "ONLY_LONG",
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
            "ai_title_mode": cli_eng,
            "max_ready_backlog": 4,
        }
        save_render_config(new_cfg)
        self.cfg.update(new_cfg)
        return dict(self.cfg)

    def reload_accounts(self):
        group_sel = self.cbo_group_filter.currentData() or "GROUP_1"
        lot_kw = self.txt_lot_filter.text().strip().lower()
        today = datetime.now().strftime("%Y-%m-%d")

        active_accs = [
            a for a in db_manager.get_active_accounts()
            if (a.get("status") or "running").lower() not in ("paused", "graduated")
        ]
        filtered: List[Dict[str, Any]] = []
        for a in active_accs:
            if group_sel != "GROUP_1":
                acc_grp = str(a.get("group_name") or "GROUP_1").strip()
                if acc_grp != group_sel:
                    continue
            note = (a.get("gpm_note") or a.get("phone_note") or "").strip()
            if lot_kw and lot_kw not in note.lower():
                continue
            filtered.append(a)

        # Ghi nhớ trạng thái tích hiện tại để chuyển tab qua lại KHÔNG tự tích lại full bảng!
        has_prev_rows = bool(getattr(self, "_has_loaded_accounts", False))
        prev_checked_ids = set()
        prev_known_ids = set()
        if has_prev_rows:
            for r_old in range(self.tbl_accs.rowCount()):
                it_old = self.tbl_accs.item(r_old, 0)
                if not it_old:
                    continue
                acc_old = it_old.data(Qt.UserRole) or {}
                aid_old = acc_old.get("id")
                if aid_old is not None:
                    prev_known_ids.add(int(aid_old))
                    if it_old.checkState() == Qt.Checked:
                        prev_checked_ids.add(int(aid_old))

        was_sorting = self.tbl_accs.isSortingEnabled()
        self.tbl_accs.setSortingEnabled(False)
        try:
            self.tbl_accs.setRowCount(len(filtered))
            for r, acc in enumerate(filtered):
                aid = int(acc["id"])
                note = (acc.get("gpm_note") or acc.get("phone_note") or f"#{aid}").strip()
                done_today = str(acc.get("last_uploaded_date") or "").strip() == today

                chk = SortableTableItem("", sort_key=aid)
                chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                if has_prev_rows and aid in prev_known_ids:
                    should_check = aid in prev_checked_ids
                else:
                    should_check = not done_today
                chk.setCheckState(Qt.Checked if should_check else Qt.Unchecked)
                chk.setData(Qt.UserRole, acc)
                self.tbl_accs.setItem(r, 0, chk)
                self.tbl_accs.setItem(r, 1, SortableTableItem(note, sort_key=natural_sort_key(note)))

                cc = (acc.get("group_country_code") or "US").upper()
                yt_nm = acc.get("source_group_name") or "—"
                self.tbl_accs.setItem(r, 2, SortableTableItem(f"[{cc}] {yt_nm}", sort_key=(cc, yt_nm.lower())))

                it_td = SortableTableItem("✅ Xong" if done_today else "⏳ Chờ", sort_key=(1 if done_today else 0, natural_sort_key(note)))
                it_td.setForeground(QColor("#10b981" if done_today else "#fbbf24"))
                it_td.setTextAlignment(Qt.AlignCenter)
                self.tbl_accs.setItem(r, 3, it_td)
        finally:
            if was_sorting:
                self.tbl_accs.setSortingEnabled(True)
        self._has_loaded_accounts = True

    def _select_rows(self, only_not_uploaded: bool):
        today = datetime.now().strftime("%Y-%m-%d")
        for r in range(self.tbl_accs.rowCount()):
            it = self.tbl_accs.item(r, 0)
            if not it:
                continue
            acc = it.data(Qt.UserRole) or {}
            done_today = str(acc.get("last_uploaded_date") or "").strip() == today
            it.setCheckState(Qt.Checked if (not only_not_uploaded or not done_today) else Qt.Unchecked)

    def _unselect_all(self):
        for r in range(self.tbl_accs.rowCount()):
            it = self.tbl_accs.item(r, 0)
            if it:
                it.setCheckState(Qt.Unchecked)

    def log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._log_buf.push(f"[{ts}] {msg}")

    def start_pipeline(self, auto_upload: bool = True):
        if self.worker and self.worker.isRunning():
            return
        selected = [
            self.tbl_accs.item(r, 0).data(Qt.UserRole)
            for r in range(self.tbl_accs.rowCount())
            if self.tbl_accs.item(r, 0) and self.tbl_accs.item(r, 0).checkState() == Qt.Checked
        ]
        if not selected:
            QMessageBox.information(self, "Chưa chọn kênh", "Hãy tích chọn ít nhất 1 kênh đang chạy ở bảng bên trái!")
            return

        cfg = self.collect_ui_cfg()
        cfg["auto_upload_after_render"] = auto_upload
        self._auto_upload_active = auto_upload

        self.btn_stream_run.setEnabled(False)
        self.btn_render_only.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.prog.setRange(0, len(selected))
        self.prog.setValue(0)

        mode_str = "QUÉT ➔ RENDER ➔ ĐĂNG LUÔN" if auto_upload else "CHỈ RENDER CẤT KHO"
        self.log(f"⚡ BẮT ĐẦU {mode_str} ({len(selected)} KÊNH)...")

        if auto_upload:
            lot_lbl = self.txt_lot_filter.text().strip() or f"{len(selected)} nick"
            self.producer_started_signal.emit(selected, lot_lbl)

        self.worker = AutoTTPipelineWorker(
            accounts=selected,
            render_config=cfg,
            auto_swap_on_exhausted=True,
            skip_uploaded_today=True,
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

    def _on_channel_started(self, ma_note: str):
        if getattr(self, "_auto_upload_active", False):
            self.producer_channel_started_signal.emit(ma_note)

    def _on_channel_ready(self, ma_note: str, out_folder: str):
        if getattr(self, "_auto_upload_active", False):
            self.producer_channel_ready_signal.emit(ma_note)

    def _on_backlog_stall(self, _ready_cnt: int = 0):
        if getattr(self, "_auto_upload_active", False):
            self.producer_backlog_signal.emit()

    def stop_pipeline(self):
        if self.worker and self.worker.isRunning():
            self.log("🛑 Đang dừng an toàn luồng Tải & Render...")
            self.worker.cancel()

    def _on_finished(self, ok_cnt: int, fail_cnt: int, exh_cnt: int):
        self.btn_stream_run.setEnabled(True)
        self.btn_render_only.setEnabled(True)
        self.btn_stop.setEnabled(False)
        if getattr(self, "_auto_upload_active", False):
            self.producer_finished_signal.emit()
        self.log(f"🏁 HOÀN TẤT: Thành công {ok_cnt} | Lỗi {fail_cnt} | Cạn bài {exh_cnt}.")
        self.reload_accounts()
