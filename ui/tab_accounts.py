# -*- coding: utf-8 -*-
"""
Tab 1: Quản Lý Dàn Kênh TikTok & GPMLogin (`ui/tab_accounts.py`) — v1.2 Ultra-Compact Edition:
- 2 dòng điều khiển siêu gọn (thay thế 4 hàng cao lênh khênh cũ) -> Bảng dữ liệu chiếm 88% màn hình!
- Tích hợp nút `🌍 QG & VPN` chuẩn Tool Up Xào ngay trên thanh công cụ & trong hộp thoại Thêm Nick.
- ZERO `setCellWidget` (mượt 120 FPS với 1.000+ nick).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.gpm_service import gpm_service
from config.settings import load_app_settings
from core.source_profile import read_profile_names, source_note
from core.source_service import extract_country_from_note, get_country_flag
from core.tiktok_metrics import tiktok_metrics_collector
from core.vpn_manager import load_country_map
from data.db_manager import db_manager
from ui.dialog_auto_youtube_swap import AutoYouTubeSwapDialog
from ui.dialog_manage_countries import ManageCountriesDialog
from ui.dialog_swap_youtube import SwapYouTubeChannelDialog
from ui.dialog_youtube_editor import YouTubeChannelEditorDialog
from ui.table_delegates import AccountsStyledDelegate, SortableTableItem, avatar_bg_fetcher, natural_sort_key


def fmt_num(val: int) -> str:
    n = int(val or 0)
    if n <= 0:
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.1f}K".replace(".0K", "K")
    return f"{n:,}"


def fmt_delta(val: int) -> str:
    d = int(val or 0)
    if d > 0:
        return f" (+{fmt_num(d)})"
    if d < 0:
        return f" (-{fmt_num(abs(d))})"
    return ""


def fmt_key_age(assigned_at_str: Optional[str]) -> tuple[str, int, str]:
    """Trả về (nhãn ngắn, số giây đã gắn, tooltip chi tiết) tính từ lúc gắn/đổi key gần nhất."""
    raw = str(assigned_at_str or "").strip()
    if not raw:
        return ("—", -1, "Chưa gắn key YouTube")
    dt_utc = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            dt_utc = datetime.strptime(raw[:26], fmt).replace(tzinfo=timezone.utc)
            break
        except ValueError:
            continue
    if dt_utc is None:
        return ("—", -1, f"Thời điểm gắn: {raw}")
    delta_sec = max(0, int((datetime.now(timezone.utc) - dt_utc).total_seconds()))
    days, rem = divmod(delta_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if delta_sec < 60:
        label = "Vừa gắn"
    elif delta_sec < 3600:
        label = f"{mins}p"
    elif delta_sec < 86400:
        label = f"{hours}g {mins}p" if (hours < 10 and mins > 0) else f"{hours}g"
    else:
        label = f"{days}n {hours}g" if (days < 30 and hours > 0) else f"{days}n"
    dt_local = dt_utc.astimezone()
    tooltip = (
        f"Gắn / đổi key lúc: {dt_local.strftime('%d/%m/%Y %H:%M')}\n"
        f"Đã gắn được: {days} ngày {hours} giờ {mins} phút"
    )
    return (label, delta_sec, tooltip)


class SyncMetricsWorker(QThread):
    progress_sig = Signal(int, int, str)
    finished_sig = Signal(int, int)

    def __init__(self, accounts: List[Dict[str, Any]], force_gpm: bool = False, parent=None):
        super().__init__(parent)
        self.accounts = accounts
        self.force_gpm = force_gpm
        self.swap_messages = []
        self.swap_count = 0
        self._stop = False
        self._cancel_event = threading.Event()

    def stop(self):
        self._stop = True
        self._cancel_event.set()

    def _is_cancelled(self) -> bool:
        return bool(self._stop or self._cancel_event.is_set())

    def run(self):
        total = len(self.accounts)
        ok_cnt = 0
        fail_cnt = 0
        was_vpn_connected = False
        if not self.force_gpm:
            try:
                from core.vpn_manager import get_current_vpn_status
                was_vpn_connected = bool(get_current_vpn_status().get("connected"))
            except Exception:
                was_vpn_connected = False
        try:
            # Tuần tự từng nick: quét ẩn dùng VPN toàn hệ thống của nick nên không chạy song song
            for idx, acc in enumerate(self.accounts, start=1):
                if self._is_cancelled():
                    break
                note = acc.get("gpm_note") or acc.get("phone_note") or f"#{acc['id']}"
                if self.force_gpm:
                    self.progress_sig.emit(idx, total, f"Đang đồng bộ {note} ({idx}/{total})...")
                else:
                    self.progress_sig.emit(idx, total, f"Đang quét ẩn {note} ({idx}/{total})...")
                try:
                    res = tiktok_metrics_collector.sync_account(
                        account_id=acc["id"],
                        gpm_id=acc.get("gpm_id", ""),
                        close_browser_after=True,
                        force_gpm=self.force_gpm,
                        cancel_check=self._is_cancelled,
                    )
                except Exception as exc:
                    res = {"success": False, "message": str(exc)}
                if isinstance(res, dict) and res.get("success"):
                    ok_cnt += 1
                    swap = res.get("auto_swap") or {}
                    if swap.get("success"):
                        self.swap_count += 1
                    if swap.get("message"):
                        self.swap_messages.append(f"{note}: {swap['message']}")
                    elif acc.get("auto_swap_metric"):
                        period = acc["auto_swap_metric"]
                        key = "studio_views_7d" if period == "7d" else "views_30d"
                        if res.get(key) is None:
                            self.swap_messages.append(f"{note}: Chưa xác minh View {period.upper()}, giữ nguồn cũ.")
                elif isinstance(res, dict) and res.get("cancelled"):
                    break
                else:
                    fail_cnt += 1
                if self._is_cancelled():
                    break
                self.progress_sig.emit(idx, total, f"Đã quét {note} ({idx}/{total})")
        finally:
            # Quét ẩn tự bật VPN cho nick ngoại -> quét xong trả VPN về trạng thái ban đầu
            if not self.force_gpm and not was_vpn_connected:
                try:
                    from core.vpn_manager import get_current_vpn_status
                    if get_current_vpn_status().get("connected") or self._is_cancelled():
                        from core.uploader import vpn_engine
                        vpn_engine.disconnect_vpn(
                            vpn_choice="ExpressVPN CLI",
                            log_signal=lambda s: None,
                            thread_id=1,
                        )
                except Exception:
                    pass
            self.finished_sig.emit(ok_cnt, fail_cnt)


class AddAccountQuickDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("➕ Thêm Nick TikTok & Quốc Gia VPN")
        self.resize(500, 290)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        form = QFormLayout()
        form.setSpacing(7)

        self.txt_gpm_note = QLineEdit()
        self.txt_gpm_note.setPlaceholderText("VD: US-01-1, BL-02-1 (Trùng tên Profile GPM)")
        self.txt_gpm_note.textChanged.connect(self._auto_sync_country_from_note)
        form.addRow("Mã Note / Tên GPM (*):", self.txt_gpm_note)

        cc_row = QHBoxLayout()
        self.cbo_country = QComboBox()
        cc_row.addWidget(self.cbo_country, 1)
        btn_mgr_cc = QPushButton("🌍 QG & VPN")
        btn_mgr_cc.setProperty("class", "btn-primary")
        btn_mgr_cc.clicked.connect(self._open_country_mgr)
        cc_row.addWidget(btn_mgr_cc)
        form.addRow("Quốc gia VPN:", cc_row)

        self.txt_gpm_id = QLineEdit()
        self.txt_gpm_id.setPlaceholderText("UUID Profile GPM (hoặc dùng nút ⚡ GPM để quét tự động)")
        form.addRow("GPM Profile ID (*):", self.txt_gpm_id)

        self.txt_phone = QLineEdit()
        self.txt_phone.setPlaceholderText("Ghi chú máy / lô (Tùy chọn)")
        form.addRow("Ghi chú máy:", self.txt_phone)

        self.txt_tt_url = QLineEdit()
        self.txt_tt_url.setPlaceholderText("https://www.tiktok.com/@username (Tùy chọn)")
        form.addRow("Link Kênh TikTok:", self.txt_tt_url)

        self.txt_yt_url = QLineEdit()
        self.txt_yt_url.setPlaceholderText("https://www.youtube.com/@tenkenh (Để trống -> Kho Dự Phòng)")
        form.addRow("Link Kênh YouTube:", self.txt_yt_url)

        lay.addLayout(form)
        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Hủy")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("💾 Lưu Nick")
        btn_save.setProperty("class", "btn-success")
        btn_save.clicked.connect(self.on_save)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        lay.addLayout(btns)
        self._reload_countries("US")

    def _reload_countries(self, prefer_code: str = "US"):
        cmap = load_country_map()
        self.cbo_country.clear()
        for c in db_manager.get_all_countries():
            code = c["code"].upper()
            cnt = len(cmap.get(code, []))
            vpn_note = f" ({cnt} VPN)" if cnt else ""
            self.cbo_country.addItem(f"{c.get('flag', '')} {code} - {c['name']}{vpn_note}", code)
        idx = self.cbo_country.findData((prefer_code or "US").upper())
        if idx >= 0:
            self.cbo_country.setCurrentIndex(idx)

    def _auto_sync_country_from_note(self, text: str):
        cc = extract_country_from_note(text, "")
        if cc:
            idx = self.cbo_country.findData(cc.upper())
            if idx >= 0:
                self.cbo_country.setCurrentIndex(idx)

    def _open_country_mgr(self):
        cur = self.cbo_country.currentData() or "US"
        dlg = ManageCountriesDialog(self, select_code=cur)
        if dlg.exec() == QDialog.Accepted or dlg.last_added_code:
            self._reload_countries(dlg.get_selected_code() or cur)

    def on_save(self):
        try:
            self._save_account()
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Chưa thêm được nick", str(exc))

    def _save_account(self):
        gpm_note = self.txt_gpm_note.text().strip()
        gpm_id = self.txt_gpm_id.text().strip() or gpm_note
        if not gpm_note:
            QMessageBox.warning(self, "Thiếu thông tin", "Vui lòng nhập Mã Note / Tên Profile GPM!")
            return
        yt_url = self.txt_yt_url.text().strip()
        cc = self.cbo_country.currentData() or extract_country_from_note(gpm_note, "US")
        yt_id = None
        if yt_url:
            yt_id = db_manager.upsert_youtube_channel(
                channel_url=yt_url,
                country_code=cc,
                pool_status="assigned",
            )
        db_manager.add_tiktok_account(
            phone_note=self.txt_phone.text().strip() or gpm_note,
            gpm_note=gpm_note,
            gpm_id=gpm_id,
            youtube_channel_id=yt_id,
            tiktok_url=self.txt_tt_url.text().strip(),
            country_code=cc,
            status="running" if yt_id else "reserve",
        )
        self.accept()


class GpmImportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("⚡ Quét & Nhập Hàng Loạt Profile Từ GPMLogin")
        self.resize(640, 440)
        self.profiles: List[Dict[str, Any]] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        top = QHBoxLayout()
        self.txt_filter = QLineEdit()
        self.txt_filter.setPlaceholderText("🔍 Lọc theo tên Profile GPM (VD: US-, BL-, PK-)...")
        self.txt_filter.textChanged.connect(self.populate_table)
        top.addWidget(self.txt_filter, 1)

        btn_reload = QPushButton("🔄 Quét Lại GPM")
        btn_reload.clicked.connect(self.fetch_gpm)
        top.addWidget(btn_reload)
        lay.addLayout(top)

        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Chọn", "Tên Profile GPM (Mã Note)", "GPM ID"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.verticalHeader().setDefaultSectionSize(28)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.tbl.setColumnWidth(0, 52)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        lay.addWidget(self.tbl, 1)

        bot = QHBoxLayout()
        btn_all = QPushButton("☑️ Chọn hết")
        btn_all.clicked.connect(lambda: self._set_all_checks(True))
        btn_none = QPushButton("⬜ Bỏ chọn")
        btn_none.clicked.connect(lambda: self._set_all_checks(False))
        bot.addWidget(btn_all)
        bot.addWidget(btn_none)
        bot.addStretch()

        btn_ok = QPushButton("📥 Nhập Đã Chọn")
        btn_ok.setProperty("class", "btn-success")
        btn_ok.clicked.connect(self.on_import)
        bot.addWidget(btn_ok)
        lay.addLayout(bot)

        self.fetch_gpm()

    def fetch_gpm(self):
        existing_ids = {str(a.get("gpm_id") or "").strip() for a in db_manager.get_all_tiktok_accounts()}
        raw = gpm_service.list_profiles() or []
        self.profiles = [
            p for p in raw
            if str(p.get("id") or "").strip() and str(p.get("id") or "").strip() not in existing_ids
        ]
        self.populate_table()

    def populate_table(self):
        kw = self.txt_filter.text().strip().lower()
        filtered = [p for p in self.profiles if not kw or kw in str(p.get("name") or "").lower()]
        self.tbl.setRowCount(len(filtered))
        for r, p in enumerate(filtered):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked)
            chk.setData(Qt.UserRole, p)
            self.tbl.setItem(r, 0, chk)
            self.tbl.setItem(r, 1, QTableWidgetItem(str(p.get("name") or "")))
            self.tbl.setItem(r, 2, QTableWidgetItem(str(p.get("id") or "")))

    def _set_all_checks(self, checked: bool):
        st = Qt.Checked if checked else Qt.Unchecked
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, 0)
            if it:
                it.setCheckState(st)

    def on_import(self):
        batch = []
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, 0)
            if it and it.checkState() == Qt.Checked:
                p = it.data(Qt.UserRole) or {}
                nm = str(p.get("name") or "").strip()
                gid = str(p.get("id") or "").strip()
                if gid:
                    batch.append({"phone_note": nm, "gpm_note": nm, "gpm_id": gid, "status": "reserve"})
        if not batch:
            QMessageBox.information(self, "Thông báo", "Chưa chọn profile nào để nhập.")
            return
        added = db_manager.batch_add_tiktok_accounts(batch)
        QMessageBox.information(self, "Hoàn tất", f"✅ Đã nhập {added} Nick GPM vào Kho Dự Phòng!")
        self.accept()


class TabAccounts(QWidget):
    accounts_updated_signal = Signal()
    GROUP_COLUMN = 15

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sync_worker: Optional[SyncMetricsWorker] = None
        self.active_card_filter: str = "all"
        self.init_ui()
        avatar_bg_fetcher.avatar_ready.connect(self._on_bg_avatar_ready)
        self.reload_all_data()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # ROW 1: Segmented Pool Switch + Inline Clickable Stat Chips + Search Box (All in ONE 28px line!)
        row1 = QHBoxLayout()
        row1.setSpacing(5)

        self.btn_view_op = QPushButton("🟢 Đang Khai Thác (0)")
        self.btn_view_op.setCheckable(True)
        self.btn_view_op.setChecked(True)
        self.btn_view_op.clicked.connect(lambda: self._switch_pool_view(0))

        self.btn_view_bk = QPushButton("📦 Kho Dự Phòng (0)")
        self.btn_view_bk.setCheckable(True)
        self.btn_view_bk.clicked.connect(lambda: self._switch_pool_view(1))

        seg_style = (
            "QPushButton { background: #101822; color: #94a3b8; border: 1px solid #223242; border-radius: 5px; padding: 3px 9px; font-weight: 700; }"
            "QPushButton:checked { background: #064e3b; color: #34d399; border: 1px solid #10b981; }"
        )
        self.btn_view_op.setStyleSheet(seg_style)
        self.btn_view_bk.setStyleSheet(seg_style)
        row1.addWidget(self.btn_view_op)
        row1.addWidget(self.btn_view_bk)

        # Inline stat filter chips
        self.filter_buttons: Dict[str, QPushButton] = {}
        chip_specs = [
            ("all", "Tổng", "#e2e8f0"),
            ("running", "Chạy", "#10b981"),
            ("paused", "Nghỉ", "#f59e0b"),
            ("attention", "Cạn/0V", "#f87171"),
            ("graduated", "10K+", "#38bdf8"),
        ]
        for key, label, col in chip_specs:
            btn = QPushButton(f"{label}: 0")
            btn.setCheckable(True)
            btn.setStyleSheet(
                f"QPushButton {{ background: #0d141c; color: {col}; border: 1px solid #1e2d3d; border-radius: 4px; padding: 2px 7px; font-size: 11px; font-weight: 700; }}"
                f"QPushButton:checked {{ border: 1px solid {col}; background: #162432; }}"
            )
            btn.clicked.connect(lambda _=False, k=key: self.set_card_filter(k))
            self.filter_buttons[key] = btn
            row1.addWidget(btn)
        self.filter_buttons["all"].setChecked(True)

        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("🔍 Tìm Mã Note, GPM, TikTok, YouTube, VPN...")
        self.txt_search.textChanged.connect(self.reload_all_data)
        row1.addWidget(self.txt_search, 1)

        btn_auto_yt = QPushButton("🎲 Auto đổi YT")
        btn_auto_yt.setProperty("class", "btn-primary")
        btn_auto_yt.setToolTip("Bật hoặc tắt tự đổi nguồn theo View 30D hoặc 7D cho các nick đã tích.")
        btn_auto_yt.clicked.connect(self.on_configure_auto_youtube_swap)
        row1.addWidget(btn_auto_yt)

        btn_refresh = QPushButton("🔄")
        btn_refresh.setFixedWidth(30)
        btn_refresh.clicked.connect(self.reload_all_data)
        row1.addWidget(btn_refresh)
        root.addLayout(row1)

        # ROW 2: Unified Compact Action & Batch Strip
        row2 = QHBoxLayout()
        row2.setSpacing(5)

        btn_add = QPushButton("➕ Thêm Kênh")
        btn_add.setProperty("class", "btn-success")
        btn_add.setToolTip("Thêm Nick / Kênh mới chuẩn v32_pro (chọn từ Kho Dự Phòng hoặc dán 1 link YouTube)")
        btn_add.clicked.connect(self.on_add_account)
        row2.addWidget(btn_add)

        btn_edit = QPushButton("✏️ Sửa")
        btn_edit.setToolTip("Sửa thông tin Kênh / Nick đang chọn chuẩn v32_pro")
        btn_edit.clicked.connect(self.on_edit_selected_account)
        row2.addWidget(btn_edit)

        btn_gpm = QPushButton("⚡ GPM")
        btn_gpm.setToolTip("Quét & nhập hàng loạt profile từ GPMLogin")
        btn_gpm.clicked.connect(self.on_import_gpm)
        row2.addWidget(btn_gpm)

        btn_vpn_cc = QPushButton("🌍 QG && VPN")
        btn_vpn_cc.setProperty("class", "btn-primary")
        btn_vpn_cc.setToolTip("Mở Quản Lý Mã Quốc Gia & Server ExpressVPN (Chuẩn Tool Up Xào)")
        btn_vpn_cc.clicked.connect(self.on_open_country_manager)
        row2.addWidget(btn_vpn_cc)

        self.btn_sync = QPushButton("📊 Quét View")
        self.btn_sync.setToolTip(
            "Quét các nick đã tích. Nếu không tích nick nào, quét tất cả nick có link TikTok.\n"
            "Đọc Follow, View 30D và 7D qua HTTP. Có thể mở GPM nếu cookie hết hạn hoặc thiếu số liệu.\n"
            "Nick đã bật Auto đổi YT có thể đổi nguồn sau lần quét này."
        )
        self.btn_sync.clicked.connect(lambda: self.on_sync_metrics(force_gpm=False))
        row2.addWidget(self.btn_sync)

        btn_rand_yt = QPushButton("🎲 Random Nguồn")
        btn_rand_yt.setToolTip("Chỉ chọn nguồn YouTube cùng quốc gia. Muốn đổi nước, nhấp phải vào nick → Đổi quốc gia.")
        btn_rand_yt.clicked.connect(self.on_random_assign_youtube)
        row2.addWidget(btn_rand_yt)

        btn_ai_key = QPushButton("🧠 AI Bẻ Key")
        btn_ai_key.setProperty("class", "btn-primary")
        btn_ai_key.setToolTip("AI phân tích nội dung nguồn YouTube & kênh TikTok nổ View 30D để đề xuất từ khóa bẻ key tìm nguồn mới")
        btn_ai_key.clicked.connect(self.on_open_ai_niche_advisor)
        row2.addWidget(btn_ai_key)

        row2.addSpacing(8)

        btn_chk_all = QPushButton("☑️ All")
        btn_chk_all.clicked.connect(lambda: self._set_current_table_checks(True))
        btn_chk_none = QPushButton("⬜ None")
        btn_chk_none.clicked.connect(lambda: self._set_current_table_checks(False))
        row2.addWidget(btn_chk_all)
        row2.addWidget(btn_chk_none)

        btn_bulk_swap = QPushButton("🎲 Đổi Dự Bị")
        btn_bulk_swap.setToolTip("Đổi hàng loạt nick đã tích sang Kênh YouTube Dự Bị cùng Quốc gia")
        btn_bulk_swap.clicked.connect(self.on_bulk_swap_reserve)
        row2.addWidget(btn_bulk_swap)

        btn_bulk_pause = QPushButton("⏯️ Chạy/Nghỉ")
        btn_bulk_pause.clicked.connect(self.on_bulk_toggle_pause)
        row2.addWidget(btn_bulk_pause)

        btn_bulk_backup = QPushButton("📦 Cất Kho")
        btn_bulk_backup.clicked.connect(self.on_bulk_move_to_backup)
        row2.addWidget(btn_bulk_backup)

        btn_bulk_del = QPushButton("🗑️ Xóa")
        btn_bulk_del.setProperty("class", "btn-danger")
        btn_bulk_del.clicked.connect(self.on_bulk_delete)
        row2.addWidget(btn_bulk_del)
        row2.addStretch()
        root.addLayout(row2)

        self.prog_bar = QProgressBar()
        self.prog_bar.setVisible(False)
        self.prog_bar.setMaximumHeight(15)
        root.addWidget(self.prog_bar)

        # STACKED HIGH-SPEED TABLES (Zero QTabWidget header bloat!)
        self.sub_tabs = QStackedWidget()
        self.tbl_op = self._create_accounts_table(is_operating=True)
        self.tbl_bk = self._create_accounts_table(is_operating=False)
        self.sub_tabs.addWidget(self.tbl_op)
        self.sub_tabs.addWidget(self.tbl_bk)
        root.addWidget(self.sub_tabs, 1)

    def _switch_pool_view(self, idx: int):
        self.btn_view_op.setChecked(idx == 0)
        self.btn_view_bk.setChecked(idx == 1)
        self.sub_tabs.setCurrentIndex(idx)

    def on_open_country_manager(self):
        dlg = ManageCountriesDialog(self)
        if dlg.exec() == QDialog.Accepted or dlg.last_added_code:
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def on_open_ai_niche_advisor(self):
        from ui.dialog_ai_niche_advisor import AiNicheAdvisorDialog
        dlg = AiNicheAdvisorDialog(initial_tab=1, parent=self)
        dlg.exec()
        self.reload_all_data()

    def set_card_filter(self, key: str):
        self.active_card_filter = key
        for k, b in self.filter_buttons.items():
            b.setChecked(k == key)
        self.reload_all_data()

    def _create_accounts_table(self, is_operating: bool) -> QTableWidget:
        headers = [
            "✓",
            "Mã Note",
            "Cụm VPN",
            "Kênh TikTok",
            "Kênh YouTube Đang Gắn" if is_operating else "Kênh YouTube Cũ",
            "Đã Up",
            "Đổi",
            "Tuổi Key",
            "Follow",
            "View 30D",
            "TT",
            "Đổi YT",
            "GPM",
            "View 7D",
            "Auto đổi YT",
            "Nhóm",
        ]
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setAlternatingRowColors(True)
        tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        tbl.verticalHeader().setDefaultSectionSize(44)
        tbl.setItemDelegate(AccountsStyledDelegate(is_operating=is_operating, parent=tbl))
        tbl.setContextMenuPolicy(Qt.CustomContextMenu)
        tbl.setSortingEnabled(True)
        tbl.horizontalHeader().setSortIndicatorShown(True)
        tbl.customContextMenuRequested.connect(lambda pos, t=tbl, op=is_operating: self.on_context_menu(pos, t, op))
        tbl.cellClicked.connect(lambda r, c, t=tbl: self.on_cell_single_clicked(t, r, c))
        tbl.cellDoubleClicked.connect(lambda r, c, t=tbl: self.on_cell_double_clicked(t, r, c))

        h = tbl.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Fixed)
        tbl.setColumnWidth(0, 32)
        h.setSectionResizeMode(1, QHeaderView.Interactive)
        tbl.setColumnWidth(1, 86)
        h.setSectionResizeMode(2, QHeaderView.Interactive)
        tbl.setColumnWidth(2, 76)
        h.setSectionResizeMode(3, QHeaderView.Interactive)
        tbl.setColumnWidth(3, 145)
        h.setSectionResizeMode(4, QHeaderView.Stretch)
        h.setSectionResizeMode(5, QHeaderView.Fixed)
        tbl.setColumnWidth(5, 52)
        h.setSectionResizeMode(6, QHeaderView.Fixed)
        tbl.setColumnWidth(6, 42)
        h.setSectionResizeMode(7, QHeaderView.Fixed)
        tbl.setColumnWidth(7, 66)
        h.setSectionResizeMode(8, QHeaderView.Interactive)
        tbl.setColumnWidth(8, 72)
        h.setSectionResizeMode(9, QHeaderView.Interactive)
        tbl.setColumnWidth(9, 76)
        h.setSectionResizeMode(10, QHeaderView.Fixed)
        tbl.setColumnWidth(10, 70)
        h.setSectionResizeMode(11, QHeaderView.Fixed)
        tbl.setColumnWidth(11, 62)
        h.setSectionResizeMode(12, QHeaderView.Fixed)
        tbl.setColumnWidth(12, 66)
        h.setSectionResizeMode(13, QHeaderView.Interactive)
        tbl.setColumnWidth(13, 76)
        h.setSectionResizeMode(14, QHeaderView.Interactive)
        tbl.setColumnWidth(14, 105)
        h.setSectionResizeMode(self.GROUP_COLUMN, QHeaderView.Interactive)
        tbl.setColumnWidth(self.GROUP_COLUMN, 66)
        h.moveSection(13, 10)
        h.moveSection(14, 11)
        h.moveSection(h.visualIndex(7), 11)
        h.moveSection(h.visualIndex(self.GROUP_COLUMN), 2)
        return tbl

    def _on_bg_avatar_ready(self, ch_id: int, saved_path: str):
        for tbl in (self.tbl_op, self.tbl_bk):
            updated = False
            for r in range(tbl.rowCount()):
                it0 = tbl.item(r, 0)
                if not it0:
                    continue
                acc = it0.data(Qt.UserRole)
                if isinstance(acc, dict) and int(acc.get("youtube_channel_id") or 0) == ch_id:
                    acc["group_avatar_path"] = saved_path
                    it0.setData(Qt.UserRole, acc)
                    updated = True
            if updated:
                tbl.viewport().update()

    def _matches_card_filter(self, acc: Dict[str, Any]) -> bool:
        f = self.active_card_filter
        if f == "all":
            return True
        st = (acc.get("status") or "running").lower()
        fl = int(acc.get("followers") or 0)
        v7 = int(acc.get("views_7d") or 0)
        up_cnt = int(acc.get("uploaded_videos_total") or 0)
        exh = bool(acc.get("youtube_is_exhausted"))
        is_grad = st == "graduated" or fl >= 10000

        if f == "graduated":
            return is_grad
        if f == "paused":
            return st == "paused"
        if f == "running":
            return bool(acc.get("youtube_channel_id")) and st not in ("paused", "graduated") and fl < 10000
        if f == "attention":
            return exh or st == "soaking" or (bool(acc.get("youtube_channel_id")) and up_cnt >= 3 and v7 == 0)
        return True

    def reload_all_data(self):
        kw = self.txt_search.text().strip()
        all_op = db_manager.get_active_accounts(search_keyword=kw)
        all_bk = db_manager.get_backup_accounts(search_keyword=kw)
        summary = db_manager.get_account_summary()

        att_cnt = sum(
            1 for a in (all_op + all_bk)
            if a.get("youtube_is_exhausted")
            or (a.get("status") or "").lower() == "soaking"
            or (a.get("youtube_channel_id") and int(a.get("uploaded_videos_total") or 0) >= 3 and int(a.get("views_7d") or 0) == 0)
        )
        self.filter_buttons["all"].setText(f"Tổng: {summary['total']}")
        self.filter_buttons["running"].setText(f"Chạy: {summary['running']}")
        self.filter_buttons["paused"].setText(f"Nghỉ: {summary['paused']}")
        self.filter_buttons["attention"].setText(f"Cạn/0V: {att_cnt}")
        self.filter_buttons["graduated"].setText(f"10K+: {summary['graduated']}")

        op_rows = [a for a in all_op if self._matches_card_filter(a)]
        bk_rows = [a for a in all_bk if self._matches_card_filter(a)]

        self.btn_view_op.setText(f"🟢 Đang Khai Thác ({len(op_rows)})")
        self.btn_view_bk.setText(f"📦 Kho Dự Phòng ({len(bk_rows)})")

        self._fill_table(self.tbl_op, op_rows, is_operating=True)
        self._fill_table(self.tbl_bk, bk_rows, is_operating=False)

    def _fill_table(self, tbl: QTableWidget, rows: List[Dict[str, Any]], is_operating: bool):
        tbl.setUpdatesEnabled(False)
        was_sorting = tbl.isSortingEnabled()
        tbl.setSortingEnabled(False)
        try:
            tbl.setRowCount(len(rows))
            for r, acc in enumerate(rows):
                aid = int(acc["id"])
                note = (acc.get("gpm_note") or acc.get("phone_note") or f"#{aid}").strip()

                chk = SortableTableItem("", sort_key=aid)
                chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk.setCheckState(Qt.Unchecked)
                chk.setData(Qt.UserRole, acc)
                tbl.setItem(r, 0, chk)

                it_note = SortableTableItem(note, sort_key=natural_sort_key(note))
                it_note.setTextAlignment(Qt.AlignCenter)
                it_note.setToolTip(f"GPM ID: {acc.get('gpm_id')}\nGhi chú: {acc.get('phone_note') or '-'}")
                tbl.setItem(r, 1, it_note)

                group = acc.get("render_group") or "T1"
                group_item = SortableTableItem(group, sort_key=natural_sort_key(group))
                group_item.setTextAlignment(Qt.AlignCenter)
                group_item.setToolTip(f"{group} · Chuột phải để gán nhóm")
                tbl.setItem(r, self.GROUP_COLUMN, group_item)

                pinned = (acc.get("pinned_vpn_slug") or "").strip()
                cc = (acc.get("group_country_code") or acc.get("country_code") or "US").upper()
                it_vpn = SortableTableItem(
                    f"🔒 {pinned}" if pinned else f"{get_country_flag(cc)} {cc}",
                    sort_key=(cc, pinned.lower()),
                )
                it_vpn.setForeground(QColor("#10b981" if pinned else "#94a3b8"))
                it_vpn.setTextAlignment(Qt.AlignCenter)
                tbl.setItem(r, 2, it_vpn)

                tt_url = (acc.get("tiktok_url") or "").strip()
                tt_disp = tt_url.split("tiktok.com/")[-1].rstrip("/") if "tiktok.com/" in tt_url else (tt_url or "Đúp quét")
                it_tt = SortableTableItem(tt_disp, sort_key=(0 if tt_url else 1, tt_disp.lower()))
                it_tt.setForeground(QColor("#38bdf8" if tt_url else "#64748b"))
                tbl.setItem(r, 3, it_tt)

                flag = get_country_flag(cc)
                if is_operating:
                    yt_name = acc.get("source_group_name") or "Chưa rõ"
                    exh = " ⚠️ [CẠN]" if acc.get("youtube_is_exhausted") else ""
                    it_yt = SortableTableItem(f"{flag} {yt_name}{exh}", sort_key=(yt_name or "").lower())
                    it_yt.setForeground(QColor("#f87171" if exh else "#f8fafc"))
                else:
                    last_yt = acc.get("last_source_group_name") or "—"
                    it_yt = SortableTableItem(
                        f"Cũ: {last_yt}" if last_yt != "—" else "Chưa gắn",
                        sort_key=(last_yt or "").lower(),
                    )
                    it_yt.setForeground(QColor("#94a3b8"))
                if acc.get("ai_key_suggestions") or acc.get("ai_content_fit"):
                    tip_lines = []
                    if acc.get("ai_content_fit"):
                        tip_lines.append(f"🎯 Hợp nội dung:\n{acc['ai_content_fit']}")
                    if acc.get("ai_key_suggestions"):
                        tip_lines.append(f"💡 Đề xuất bẻ key:\n{acc['ai_key_suggestions']}")
                    it_yt.setToolTip("\n\n".join(tip_lines))
                elif acc.get("youtube_ai_niche") or acc.get("youtube_ai_keywords"):
                    it_yt.setToolTip(
                        f"🔑 Ngách nguồn: {acc.get('youtube_ai_niche') or ''}\n"
                        f"Từ khóa: {acc.get('youtube_ai_keywords') or ''}"
                    )
                tbl.setItem(r, 4, it_yt)

                up_cnt = int(acc.get("uploaded_videos_total") or 0)
                it_up = SortableTableItem(str(up_cnt), sort_key=up_cnt)
                it_up.setTextAlignment(Qt.AlignCenter)
                tbl.setItem(r, 5, it_up)

                chg_cnt = int(acc.get("source_change_count") or 0)
                it_chg = SortableTableItem(f"{chg_cnt}", sort_key=chg_cnt)
                it_chg.setTextAlignment(Qt.AlignCenter)
                it_chg.setForeground(QColor("#ef4444" if chg_cnt >= 3 else ("#f59e0b" if chg_cnt == 2 else "#94a3b8")))
                if acc.get("source_change_history"):
                    it_chg.setToolTip("Lịch sử đổi kênh YouTube:\n" + str(acc["source_change_history"]))
                tbl.setItem(r, 6, it_chg)

                age_lbl, age_sec, age_tip = fmt_key_age(acc.get("key_assigned_at") if is_operating else None)
                it_age = SortableTableItem(age_lbl, sort_key=age_sec)
                it_age.setTextAlignment(Qt.AlignCenter)
                it_age.setToolTip(age_tip)
                if age_sec < 0:
                    it_age.setForeground(QColor("#64748b"))
                elif age_sec >= 7 * 86400:
                    it_age.setForeground(QColor("#10b981"))
                elif age_sec < 3 * 86400:
                    it_age.setForeground(QColor("#38bdf8"))
                else:
                    it_age.setForeground(QColor("#e2e8f0"))
                tbl.setItem(r, 7, it_age)

                fl = int(acc.get("followers") or 0)
                fl_d = int(acc.get("followers_delta") or 0)
                it_fl = SortableTableItem(f"{fmt_num(fl)}{fmt_delta(fl_d)}", sort_key=fl)
                it_fl.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if fl_d > 0:
                    it_fl.setForeground(QColor("#10b981"))
                tbl.setItem(r, 8, it_fl)

                period = (acc.get("auto_swap_metric") or "").upper()
                monthly = int(acc.get("views_7d") or 0)
                monthly_delta = int(acc.get("views_7d_delta") or 0)
                checked = acc.get("views_30d_checked_at")
                monthly_label = f"{monthly:,}" if period == "30D" else fmt_num(monthly)
                month_item = SortableTableItem(f"{monthly_label}{fmt_delta(monthly_delta)}" if checked else "?", sort_key=monthly if checked else -1)
                month_item.setToolTip(f"View 30D: {monthly:,}{fmt_delta(monthly_delta)} • {checked.replace('T', ' ')}" if checked else "Chưa xác minh đủ 30 ngày. Số cũ vẫn được giữ trong dữ liệu.")
                month_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                month_item.setForeground(QColor("#10b981" if monthly_delta > 0 else ("#f87171" if monthly == 0 and up_cnt >= 3 else "#e2e8f0")))
                tbl.setItem(r, 9, month_item)

                weekly = acc.get("studio_views_7d")
                week_checked = acc.get("studio_views_7d_checked_at")
                verified = weekly is not None and bool(week_checked)
                weekly_label = f"{weekly:,}" if verified and period == "7D" else fmt_num(weekly)
                week_item = SortableTableItem(weekly_label if verified else "?", sort_key=weekly if verified else -1)
                week_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                week_item.setToolTip(f"View 7D: {weekly:,} • {week_checked.replace('T', ' ')}" if verified else "Chưa xác minh đủ 7 ngày từ Studio.")
                tbl.setItem(r, 13, week_item)

                threshold = int(acc.get("auto_swap_threshold") or 0)
                rule = f"{period} < {threshold:,}" if period else "Tắt"
                auto_item = SortableTableItem(rule, sort_key=(period, threshold))
                auto_item.setTextAlignment(Qt.AlignCenter)
                auto_item.setForeground(QColor("#38bdf8" if period else "#64748b"))
                tooltip = f"Tự đổi khi View {rule}." if period else "Tích nick và bấm Auto đổi YT để bật."
                if (acc.get("auto_swap_pending_at") or "") > (datetime.now() - timedelta(days=1)).isoformat():
                    tooltip += " Chờ render và đăng xong."
                if acc.get("auto_swap_last_day"):
                    tooltip += f" Lần tự đổi gần nhất: {acc['auto_swap_last_day']}."
                auto_item.setToolTip(tooltip)
                tbl.setItem(r, 14, auto_item)

                st = (acc.get("status") or "running").lower()
                if is_operating:
                    if st == "graduated" or (fl >= 10000 and st != "paused"):
                        st_lbl, st_col, st_ord = "🎓 10K+", "#38bdf8", 0
                    elif st == "paused":
                        st_lbl, st_col, st_ord = "⏸️ Nghỉ", "#f59e0b", 2
                    else:
                        st_lbl, st_col, st_ord = "🟢 Chạy", "#10b981", 1
                else:
                    if st == "soaking":
                        st_lbl, st_col, st_ord = "🧊 Ngâm", "#38bdf8", 1
                    else:
                        st_lbl, st_col, st_ord = "📦 Chờ", "#94a3b8", 2
                it_st = SortableTableItem(st_lbl, sort_key=(st_ord, st_lbl))
                it_st.setForeground(QColor(st_col))
                it_st.setTextAlignment(Qt.AlignCenter)
                tbl.setItem(r, 10, it_st)

                it_swap = SortableTableItem("🔄 Đổi" if is_operating else "🔗 Gắn", sort_key=0)
                it_swap.setForeground(QColor("#38bdf8"))
                it_swap.setTextAlignment(Qt.AlignCenter)
                tbl.setItem(r, 11, it_swap)

                it_gpm = SortableTableItem("🌐 Mở", sort_key=0)
                it_gpm.setForeground(QColor("#34d399"))
                it_gpm.setTextAlignment(Qt.AlignCenter)
                tbl.setItem(r, 12, it_gpm)
        finally:
            if was_sorting:
                tbl.setSortingEnabled(True)
            tbl.setUpdatesEnabled(True)

    def _current_table(self) -> QTableWidget:
        return self.tbl_op if self.sub_tabs.currentIndex() == 0 else self.tbl_bk

    def _set_current_table_checks(self, checked: bool):
        tbl = self._current_table()
        st = Qt.Checked if checked else Qt.Unchecked
        for r in range(tbl.rowCount()):
            it = tbl.item(r, 0)
            if it:
                it.setCheckState(st)

    def _get_checked_accounts(self) -> List[Dict[str, Any]]:
        tbl = self._current_table()
        selected: List[Dict[str, Any]] = []
        for r in range(tbl.rowCount()):
            it = tbl.item(r, 0)
            if it and it.checkState() == Qt.Checked:
                selected.append(it.data(Qt.UserRole))
        return selected

    def on_cell_single_clicked(self, tbl: QTableWidget, row: int, col: int):
        it0 = tbl.item(row, 0)
        if not it0:
            return
        acc = it0.data(Qt.UserRole) or {}
        if col == 10:
            cur_st = (acc.get("status") or "running").lower()
            new_st = ("running" if cur_st == "paused" else "paused") if acc.get("youtube_channel_id") else ("reserve" if cur_st == "soaking" else "soaking")
            db_manager.update_tiktok_account(int(acc["id"]), status=new_st)
            self.reload_all_data()
        elif col == 11:
            self.open_swap_youtube_dialog(acc)
        elif col == 12:
            self.launch_gpm_safe(acc)

    def on_cell_double_clicked(self, tbl: QTableWidget, row: int, col: int):
        it0 = tbl.item(row, 0)
        if not it0:
            return
        acc = it0.data(Qt.UserRole) or {}
        if col == 2:
            self._edit_pinned_vpn(acc)
        elif col == 3:
            tt_u = (acc.get("tiktok_url") or "").strip()
            if tt_u:
                QDesktopServices.openUrl(QUrl(tt_u))
            else:
                self.on_sync_metrics(force_gpm=True, target_accounts=[acc])
        elif col == 4 and acc.get("youtube_channel_url"):
            QDesktopServices.openUrl(QUrl(acc["youtube_channel_url"]))

    def on_bulk_swap_reserve(self):
        checked = self._get_checked_accounts()
        if not checked:
            QMessageBox.information(self, "Chưa chọn nick", "Hãy tích chọn các nick cần đổi kênh ở cột đầu tiên!")
            return
        too_new = [a for a in checked if int(a.get("uploaded_videos_total") or 0) < 3 and not a.get("youtube_is_exhausted")]
        warn_extra = (
            f"\n\n⚠️ Có {len(too_new)} nick mới đăng < 3 bài (chưa đủ dữ liệu đánh giá 0 view). Vẫn đổi hết chứ?"
            if too_new else ""
        )
        if QMessageBox.question(
            self, "Xác nhận đổi kênh hàng loạt",
            f"Tự bốc kênh từ Kho Dự Bị cùng Quốc gia cho {len(checked)} nick đã chọn?{warn_extra}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes
        ) != QMessageBox.Yes:
            return

        ok_cnt = 0
        fail_notes = []
        for acc in checked:
            try:
                res = db_manager.swap_account_to_reserve_channel(int(acc["id"]), reason="bulk_reserve_swap")
            except (ValueError, RuntimeError) as exc:
                fail_notes.append(str(exc))
                continue
            if res.get("success"):
                ok_cnt += 1
            else:
                fail_notes.append(acc.get("gpm_note") or str(acc["id"]))
        self.reload_all_data()
        self.accounts_updated_signal.emit()
        msg = f"✅ Đã đổi kênh YouTube thành công cho {ok_cnt}/{len(checked)} nick!"
        if fail_notes:
            msg += f"\n⚠️ Chưa đổi được ({len(fail_notes)} nick): {', '.join(fail_notes[:8])}"
        QMessageBox.information(self, "Kết quả đổi hàng loạt", msg)

    def on_bulk_toggle_pause(self):
        checked = self._get_checked_accounts()
        if not checked:
            return
        for acc in checked:
            cur = (acc.get("status") or "running").lower()
            nxt = "running" if cur == "paused" else "paused"
            db_manager.update_tiktok_account(int(acc["id"]), status=nxt)
        self.reload_all_data()

    def on_bulk_move_to_backup(self):
        checked = self._get_checked_accounts()
        if not checked:
            return
        ids = [int(a["id"]) for a in checked]
        db_manager.batch_assign_account_source(ids, None, reason="bulk_to_backup")
        for aid in ids:
            db_manager.update_tiktok_account(aid, status="reserve")
        self.reload_all_data()
        self.accounts_updated_signal.emit()

    def on_bulk_delete(self):
        checked = self._get_checked_accounts()
        if not checked:
            return
        if QMessageBox.question(
            self, "Xóa hàng loạt", f"Xóa {len(checked)} nick đã chọn khỏi danh sách quản lý?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) == QMessageBox.Yes:
            db_manager.delete_tiktok_accounts([int(a["id"]) for a in checked])
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def open_swap_youtube_dialog(self, acc: Dict[str, Any]):
        dlg = SwapYouTubeChannelDialog(acc, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.changed:
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def launch_gpm_safe(self, acc: Dict[str, Any]):
        gpm_id = str(acc.get("gpm_id") or "").strip()
        if not gpm_id:
            return

        def _bg():
            try:
                from core.vpn_manager import detect_account_country, ensure_vpn_for_country
                cc = detect_account_country(acc)
                note = (acc.get("gpm_note") or acc.get("phone_note") or "").strip()
                if cc and cc != "VN":
                    ensure_vpn_for_country(cc, ma_note=note)
            except Exception:
                pass
            gpm_service.start_profile(gpm_id)

        threading.Thread(target=_bg, daemon=True).start()

    def _edit_pinned_vpn(self, acc: Dict[str, Any]):
        cmap = load_country_map()
        cc = (acc.get("group_country_code") or acc.get("country_code") or "US").upper()
        slugs = list(cmap.get(cc, []))
        if not slugs:
            if QMessageBox.question(
                self,
                "Chưa gán Server VPN",
                f"Mã quốc gia [{cc}] chưa có cụm server ExpressVPN trong countries.txt.\nBạn muốn mở bảng Quản Lý QG & VPN để gán ngay không?",
                QMessageBox.Yes | QMessageBox.No,
            ) == QMessageBox.Yes:
                dlg = ManageCountriesDialog(self, select_code=cc)
                dlg.exec()
                cmap = load_country_map()
                slugs = list(cmap.get(cc, []))
        opts = ["⚪ Tự động chia đều & khóa ở lần đầu"] + slugs
        cur = (acc.get("pinned_vpn_slug") or "").strip().lower()
        picked, ok = QInputDialog.getItem(
            self, f"🔒 Mã VPN Cố Định — {acc.get('gpm_note')}",
            f"Chọn cụm VPN cố định cho quốc gia {cc}:",
            opts, opts.index(cur) if cur in opts else 0, True,
        )
        if ok:
            clean = "" if picked.startswith("⚪") else picked.strip().lower()
            db_manager.set_accounts_pinned_vpn([int(acc["id"])], clean)
            self.reload_all_data()

    def _group_targets(self, table: QTableWidget, row: int) -> list[int]:
        if table.item(row, 0).checkState() == Qt.Checked:
            rows = [index for index in range(table.rowCount()) if table.item(index, 0).checkState() == Qt.Checked]
        else:
            rows = [index.row() for index in table.selectionModel().selectedRows()]
            if row not in rows:
                rows = [row]
        return [int(table.item(index, 0).data(Qt.UserRole)["id"]) for index in rows]

    def _add_group_menu(self, menu: QMenu, table: QTableWidget, row: int):
        targets = self._group_targets(table, row)
        groups = db_manager.list_render_groups()
        current = table.item(row, self.GROUP_COLUMN).text()
        submenu = menu.addMenu(f"Gán nhóm ({len(targets)} nick)")
        for name in groups:
            action = submenu.addAction(name.replace("&", "&&"))
            if len(targets) == 1 and name == current:
                action.setCheckable(True)
                action.setChecked(True)
            action.triggered.connect(lambda checked=False, group=name: self._change_group("assign", targets, group))
        submenu.addSeparator()
        create = submenu.addAction("Thêm nhóm và gán…")
        create.triggered.connect(lambda: self._change_group("create", targets))
        for operation, title in (("rename", "Đổi tên nhóm"), ("delete", "Xóa nhóm")):
            choices = submenu.addMenu(title)
            choices.setEnabled(len(groups) > 1)
            for name in groups:
                if name != "T1":
                    action = choices.addAction(name.replace("&", "&&"))
                    action.triggered.connect(lambda checked=False, mode=operation, group=name: self._change_group(mode, targets, group))

    def _change_group(self, operation: str, targets: list[int], name: str = ""):
        if getattr(self.window(), "_has_active_jobs", lambda: False)():
            QMessageBox.warning(self, "Đang chạy phiên", "Hãy dừng hoặc chờ phiên Render và Đăng hoàn tất trước khi sửa nhóm.")
            return
        checked = {account["id"] for account in self._get_checked_accounts()}
        try:
            if operation == "create":
                value, accepted = QInputDialog.getText(self, "Thêm nhóm và gán", f"Tên nhóm cho {len(targets)} nick (ví dụ T2):")
                if not accepted:
                    return
                name = db_manager.create_render_group(value)
            if operation in ("assign", "create"):
                db_manager.assign_render_group(targets, name)
            elif operation == "rename":
                value, accepted = QInputDialog.getText(self, "Đổi tên nhóm", "Tên nhóm mới:", text=name)
                if not accepted:
                    return
                db_manager.rename_render_group(name, value)
            elif operation == "delete":
                answer = QMessageBox.question(
                    self, "Xóa nhóm", f"Xóa nhóm “{name}” và tiến độ phiên đã lưu của nhóm này?\n"
                    "Tất cả nick trong nhóm sẽ chuyển về T1, không bị xóa.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
                db_manager.delete_render_group(name)
        except Exception as exc:
            QMessageBox.warning(self, "Không cập nhật được nhóm", str(exc))
            return
        self.reload_all_data()
        table = self._current_table()
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item.data(Qt.UserRole)["id"] in checked:
                item.setCheckState(Qt.Checked)
        self.accounts_updated_signal.emit()

    def on_context_menu(self, pos, tbl: QTableWidget, is_operating: bool):
        row = tbl.rowAt(pos.y())
        if row < 0 or not tbl.item(row, 0):
            return
        acc = tbl.item(row, 0).data(Qt.UserRole) or {}
        aid = int(acc["id"])
        cc = (acc.get("group_country_code") or acc.get("country_code") or "US").upper()
        menu = QMenu(self)

        act_edit_full = menu.addAction("✏️ Sửa Kênh / Nick (Chuẩn v32 Pro)...")
        act_edit_full.triggered.connect(lambda: self._open_v32_account_editor(acc))

        self._add_group_menu(menu, tbl, row)

        act_swap = menu.addAction("🔄 Đổi / Gắn Link Kênh YouTube...")
        act_swap.triggered.connect(lambda: self.open_swap_youtube_dialog(acc))

        act_country = menu.addAction(f"🌍 Đổi quốc gia ({cc})...")
        act_country.triggered.connect(lambda: self._change_account_country(acc))

        act_check = menu.addAction("🔎 Kiểm tra tên trên GPM")
        act_check.triggered.connect(lambda: self._check_gpm_name(aid))

        act_auto = menu.addAction("🎲 1-Click Đổi Ngay Sang Kênh Dự Bị Cùng Quốc Gia")
        act_auto.triggered.connect(lambda: self._quick_auto_swap(aid))

        act_tt = menu.addAction("✏️ Sửa Link Kênh TikTok...")
        act_tt.triggered.connect(lambda: self._edit_account_info(acc))

        act_vpn = menu.addAction(f"🔒 Đổi Cụm VPN Cố Định ({cc})...")
        act_vpn.triggered.connect(lambda: self._edit_pinned_vpn(acc))

        act_mgr_cc = menu.addAction(f"🌍 Cấu Hình Server ExpressVPN Cho Mã [{cc}]...")
        act_mgr_cc.triggered.connect(lambda: ManageCountriesDialog(self, select_code=cc).exec())

        menu.addSeparator()
        act_del = menu.addAction("🗑️ Xóa Nick Khỏi CSDL")
        act_del.triggered.connect(lambda: self._delete_account(aid, acc.get("gpm_note") or ""))
        menu.exec(tbl.viewport().mapToGlobal(pos))

    def _check_gpm_name(self, account_id: int):
        account = db_manager.get_tiktok_account(account_id) or {}
        profile_id = (account.get("gpm_id") or "").strip()
        note = (account.get("gpm_note") or "").strip()
        title = "Kiểm tra tên trên GPM"
        if not profile_id or not note or profile_id.casefold() == note.casefold():
            QMessageBox.warning(self, title, "Nick chưa có ID GPM riêng để đối chiếu chính xác.")
            return
        try:
            listed = read_profile_names().get(profile_id)
            if not listed:
                raise RuntimeError(f"Không tìm thấy ID {profile_id} trong danh sách GPM.")
            check = gpm_service.verify_profile_name(profile_id, note)
        except RuntimeError as exc:
            QMessageBox.warning(self, title, str(exc))
            return
        message = f"AutoTT: {note}\nDanh sách GPM: {listed}\n{check['message']}\nID: {profile_id}"
        if listed == note and check["verified"]:
            QMessageBox.information(self, title, message)
        else:
            QMessageBox.warning(self, title, message + "\nChưa xác nhận đồng bộ. Không thay đổi dữ liệu.")

    def _change_account_country(self, acc: Dict[str, Any]):
        current = (acc.get("group_country_code") or acc.get("country_code") or "US").strip().upper()
        countries = sorted(load_country_map())
        if not countries:
            QMessageBox.warning(self, "Đổi quốc gia", "Hãy thêm quốc gia trong QG & VPN trước.")
            return
        note = (acc.get("gpm_note") or acc.get("phone_note") or "").strip()
        target, ok = QInputDialog.getItem(
            self, "Đổi quốc gia", f"Quốc gia mới cho {note}:", countries,
            countries.index(current) if current in countries else 0, False,
        )
        if not ok or target == current:
            return
        try:
            new_note = source_note(note, target)
            message = f"Đổi {note} → {new_note} trên AutoTT và GPM, đồng thời bỏ ghim VPN cũ?"
            if acc.get("youtube_channel_id"):
                message += "\nNguồn YouTube cũ sẽ được gỡ. Nick chuyển vào Kho Dự Phòng và vẫn giữ lịch sử."
            if QMessageBox.question(self, "Đổi quốc gia", message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            db_manager.change_account_country(int(acc["id"]), target)
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Chưa đổi được quốc gia", str(exc))
            return
        self.txt_search.clear()
        self.set_card_filter("all")
        self.accounts_updated_signal.emit()
        self._switch_pool_view(1)
        QMessageBox.information(self, "Đã đổi quốc gia", f"Tích {new_note} trong Kho Dự Phòng rồi bấm Random Nguồn để chọn kênh [{target}].")

    def _quick_auto_swap(self, account_id: int):
        try:
            res = db_manager.swap_account_to_reserve_channel(account_id, reason="quick_context_swap")
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Chưa đổi được nguồn YouTube", str(exc))
            return
        if res.get("success"):
            QMessageBox.information(self, "Đã đổi kênh", res["message"])
            self.reload_all_data()
            self.accounts_updated_signal.emit()
        else:
            QMessageBox.warning(self, "Chưa thể đổi tự động", res.get("message") or "")

    def _edit_account_info(self, acc: Dict[str, Any]):
        new_url, ok = QInputDialog.getText(
            self, "Sửa Link Kênh TikTok", f"Link TikTok của {acc.get('gpm_note')}:", text=acc.get("tiktok_url") or ""
        )
        if ok:
            db_manager.update_tiktok_account(int(acc["id"]), tiktok_url=new_url.strip())
            self.reload_all_data()

    def _delete_account(self, account_id: int, label: str):
        if QMessageBox.question(
            self, "Xác nhận xóa", f"Xóa nick '{label}' khỏi danh sách quản lý?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) == QMessageBox.Yes:
            db_manager.delete_tiktok_account(account_id)
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def on_add_account(self):
        dlg = YouTubeChannelEditorDialog(self, reserve=False)
        if dlg.exec() == QDialog.Accepted:
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def on_edit_selected_account(self):
        tbl = self._current_table()
        row = tbl.currentRow()
        if row < 0 or not tbl.item(row, 0):
            QMessageBox.information(self, "Chọn kênh", "Hãy chọn 1 dòng trên bảng để sửa!")
            return
        acc = tbl.item(row, 0).data(Qt.UserRole) or {}
        self._open_v32_account_editor(acc)

    def _open_v32_account_editor(self, acc: Dict[str, Any]):
        yt_ch = db_manager.get_youtube_channel(int(acc["youtube_channel_id"])) if acc.get("youtube_channel_id") else {}
        dlg = YouTubeChannelEditorDialog(self, reserve=False, channel_data=yt_ch or {}, account_data=acc)
        if dlg.exec() == QDialog.Accepted:
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def on_import_gpm(self):
        if GpmImportDialog(self).exec() == QDialog.Accepted:
            self.reload_all_data()
            self.accounts_updated_signal.emit()

    def on_sync_metrics(self, force_gpm: bool = False, target_accounts: Optional[List[Dict[str, Any]]] = None):
        if self.sync_worker and self.sync_worker.isRunning():
            self.sync_worker.stop()
            return
        if target_accounts is None:
            target_accounts = self._get_checked_accounts() or db_manager.get_all_tiktok_accounts()
        targets = [account for account in target_accounts if account.get("tiktok_url") or force_gpm]
        if not targets:
            QMessageBox.information(self, "Chưa có link TikTok", "Click đúp cột 'Kênh TikTok' để lấy tự động từ GPM hoặc điền link @username.")
            return
        self.prog_bar.setVisible(True)
        self.prog_bar.setRange(0, len(targets))
        self.prog_bar.setValue(0)
        self.btn_sync.setText("⏹️ Dừng")

        self.sync_worker = SyncMetricsWorker(targets, force_gpm=force_gpm, parent=self)
        self.sync_worker.progress_sig.connect(lambda cur, tot, txt: (self.prog_bar.setValue(cur), self.prog_bar.setFormat(txt)))
        self.sync_worker.finished_sig.connect(self._on_sync_done)
        self.sync_worker.start()

    def _on_sync_done(self, ok_cnt: int, fail_cnt: int):
        self.prog_bar.setVisible(False)
        self.btn_sync.setText("📊 Quét View")
        self.reload_all_data()
        message = f"✅ Thành công: {ok_cnt} nick | ⚠️ Lỗi/Bỏ qua: {fail_cnt} nick."
        if self.sync_worker and self.sync_worker.swap_messages:
            if self.sync_worker.swap_count:
                self.accounts_updated_signal.emit()
            details = self.sync_worker.swap_messages
            message += f"\n\nAuto đổi YT: đã đổi {self.sync_worker.swap_count} nick.\n" + "\n".join(details[:8])
            if len(details) > 8:
                message += f"\n… và {len(details) - 8} nick khác."
        QMessageBox.information(self, "Hoàn tất quét chỉ số", message)

    def on_configure_auto_youtube_swap(self):
        checked = self._get_checked_accounts()
        if not checked:
            QMessageBox.information(self, "Auto đổi YT", "Hãy tích các nick cần cấu hình ở cột đầu tiên.")
            return
        rules = {(account.get("auto_swap_metric") or "", int(account.get("auto_swap_threshold") or 0)) for account in checked}
        metric, threshold = next(iter(rules)) if len(rules) == 1 else ("", 0)
        dialog = AutoYouTubeSwapDialog(len(checked), self, metric=metric, threshold=threshold, mixed=len(rules) > 1)
        if dialog.exec() != QDialog.Accepted:
            return
        selected_ids = {int(account["id"]) for account in checked}
        try:
            db_manager.configure_auto_youtube_swap(list(selected_ids), *dialog.settings())
        except Exception as exc:
            QMessageBox.warning(self, "Không lưu được Auto đổi YT", str(exc))
            return
        self.reload_all_data()
        table = self._current_table()
        for row in range(table.rowCount()):
            checkbox = table.item(row, 0)
            if checkbox.data(Qt.UserRole)["id"] in selected_ids:
                checkbox.setCheckState(Qt.Checked)

    def on_random_assign_youtube(self):
        import random

        checked = self._get_checked_accounts()
        if not checked:
            if self._current_table() is self.tbl_bk:
                QMessageBox.information(self, "Chưa chọn nick", "Hãy tích nick trong Kho Dự Phòng cần random nguồn cùng quốc gia.")
                return
            active_all = [
                a for a in db_manager.get_active_accounts()
                if (a.get("status") or "running").lower() not in ("paused", "graduated")
            ]
            if not active_all:
                QMessageBox.information(self, "Chưa có nick", "Không có nick nào đang chạy để random nguồn YouTube!")
                return
            if QMessageBox.question(
                self,
                "🎲 Random Nguồn YouTube",
                f"Bạn chưa tích riêng nick nào.\nRandom nguồn YouTube cùng quốc gia cho toàn bộ {len(active_all)} nick đang chạy?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            ) != QMessageBox.Yes:
                return
            targets = active_all
        else:
            if QMessageBox.question(
                self,
                "🎲 Random Nguồn YouTube",
                f"Random bốc nguồn YouTube mới từ Kho Dự Bị (cùng Quốc gia) cho {len(checked)} nick đã tích?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            ) != QMessageBox.Yes:
                return
            targets = checked

        max_cycles = int(load_app_settings().get("max_channel_cycles", 3) or 3)
        reserves = [
            c for c in db_manager.list_youtube_channels(pool_status="reserve")
            if not c.get("is_exhausted")
            and not int(c.get("active_accounts_count") or 0)
            and int(c.get("cycle_count") or 0) < max_cycles
        ]
        if not reserves:
            QMessageBox.warning(
                self,
                "Kho Dự Bị trống",
                "Hiện chưa có kênh YouTube nào sẵn sàng trong Kho Dự Bị!\nHãy thêm kênh vào tab '📺 Kho YouTube' trước.",
            )
            return

        used_ch_ids = set()
        ok_cnt = 0
        fail_notes: List[str] = []

        for acc in targets:
            aid = int(acc["id"])
            note = (acc.get("gpm_note") or acc.get("phone_note") or f"#{aid}").strip()
            acc_cc = (acc.get("group_country_code") or acc.get("country_code") or "US").strip().upper()
            cur_ch_id = acc.get("youtube_channel_id")

            pool = [
                c for c in reserves
                if c["id"] not in used_ch_ids
                and c["id"] != cur_ch_id
                and (c.get("country_code") or "").strip().upper() == acc_cc
            ]
            if not pool:
                fail_notes.append(f"{note}: hết nguồn [{acc_cc}]")
                continue

            picked = random.choice(pool)
            used_ch_ids.add(picked["id"])
            try:
                if not db_manager.assign_youtube_channel_to_account(aid, int(picked["id"]), reason="random_youtube_source"):
                    raise ValueError("Không tìm thấy nick TikTok.")
                ok_cnt += 1
            except Exception as exc:
                used_ch_ids.discard(picked["id"])
                fail_notes.append(f"{note}: {exc}")

        self.reload_all_data()
        self.accounts_updated_signal.emit()
        msg = f"🎲 Đã random đổi nguồn YouTube thành công cho {ok_cnt}/{len(targets)} nick!"
        if fail_notes:
            msg += f"\n⚠️ Chưa đổi được: {', '.join(fail_notes[:10])}"
        QMessageBox.information(self, "Random Nguồn YouTube", msg)

    def on_import_legacy_db(self):
        choices = [
            "1️⃣ Nhập tự động từ D:\\Tool_up_xao\\data\\tool_up_xao.db (Nick GPM + VPN + Chỉ số)",
            "2️⃣ Chọn file DB từ E:\\tiktok\\Mercedes_short_deno (Kênh YouTube + Kho Dự Bị + Lịch sử Video đã đăng)",
            "3️⃣ Chọn file .db bất kỳ trên máy...",
        ]
        picked, ok = QInputDialog.getItem(self, "📥 Nhập Dữ Liệu Từ Tool Cũ", "Chọn nguồn dữ liệu muốn nhập:", choices, 0, False)
        if not ok:
            return
        try:
            if picked.startswith("1️⃣"):
                res = db_manager.import_from_tool_up_xao(Path(r"D:\Tool_up_xao\data\tool_up_xao.db"))
                QMessageBox.information(self, "Nhập thành công", f"✅ Đã nhập {res['accounts']} Nick GPM & {res['youtube_channels']} Kênh YT!")
            else:
                start_dir = r"E:\tiktok\Mercedes_short_deno\system_data" if os.path.isdir(r"E:\tiktok\Mercedes_short_deno\system_data") else r"E:\tiktok\Mercedes_short_deno"
                fpath, _ = QFileDialog.getOpenFileName(self, "Chọn file SQLite (.db / .sqlite)", start_dir, "SQLite DB (*.db *.sqlite *.sqlite3);;All Files (*)")
                if not fpath:
                    return
                res = db_manager.import_from_mercedes_db(fpath)
                QMessageBox.information(
                    self, "Nhập thành công",
                    f"✅ Đã nhập:\n• Kênh YouTube: {res['youtube_channels']}\n• Kênh Dự Bị: {res['reserve_channels']}\n"
                    f"• Khớp Nick: {res['linked_accounts']}\n• Lịch sử Video chống trùng: {res['history_videos']}"
                )
            self.reload_all_data()
            self.accounts_updated_signal.emit()
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi nhập DB", str(exc))
