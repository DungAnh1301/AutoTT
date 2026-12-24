# -*- coding: utf-8 -*-
"""
Tab 2: Kho Kênh YouTube, Kho Dự Phòng & Sổ Lịch Sử Chống Đăng Trùng (`ui/tab_youtube_sources.py`):
- Bổ sung cột Avatar bo góc sắc nét chuẩn Tool_up_xao (tự động tải bù ngầm Avatar cho mọi kênh trong DB!).
- Cột Tên Kênh vừa vặn (195px, không bị kéo dài ngoằng), Pill Quốc gia & Chế độ lọc chữ tiếng Việt đẹp mắt (0% lỗi cờ `us US`).
"""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config.settings import load_app_settings, save_app_settings
from core.vpn_manager import load_country_map
from core.yt_harvester import yt_harvester
from data.db_manager import db_manager
from ui.dialog_manage_countries import ManageCountriesDialog
from ui.dialog_youtube_editor import YouTubeChannelEditorDialog
from ui.table_delegates import SortableTableItem, YouTubeChannelsDelegate, avatar_bg_fetcher, natural_sort_key


class EnrichChannelsWorker(QThread):
    progress_sig = Signal(int, int, str)
    done_sig = Signal(int)

    def __init__(self, channel_ids: List[int], parent=None):
        super().__init__(parent)
        self.channel_ids = channel_ids
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        tot = len(self.channel_ids)
        cnt = 0
        for idx, cid in enumerate(self.channel_ids, start=1):
            if self._stop:
                break
            self.progress_sig.emit(idx, tot, f"Đang đồng bộ kênh #{cid} ({idx}/{tot})...")
            res = yt_harvester.resolve_and_enrich_channel(cid)
            if res:
                cnt += 1
        self.done_sig.emit(cnt)


class TabYouTubeSources(QWidget):
    sources_changed_signal = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enrich_worker: Optional[EnrichChannelsWorker] = None
        self.init_ui()
        avatar_bg_fetcher.avatar_ready.connect(self._on_bg_avatar_ready)
        self.refresh_country_selector()
        self.reload_data()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        tb = QHBoxLayout()
        tb.setSpacing(6)

        self.cbo_pool = QComboBox()
        self.cbo_pool.addItem("Tất cả Kho YouTube", "")
        self.cbo_pool.addItem("● Đang gắn Nick Active", "assigned")
        self.cbo_pool.addItem("○ Kho Dự Phòng (Chờ thay)", "reserve")
        self.cbo_pool.currentIndexChanged.connect(self.reload_data)
        tb.addWidget(self.cbo_pool)

        self.cbo_cc = QComboBox()
        self.cbo_cc.currentIndexChanged.connect(self.reload_data)
        tb.addWidget(self.cbo_cc)

        btn_mgr_cc = QPushButton("QG && VPN")
        btn_mgr_cc.setProperty("class", "btn-primary")
        btn_mgr_cc.clicked.connect(self.on_manage_countries)
        tb.addWidget(btn_mgr_cc)

        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Tìm tên kênh, @handle, UC..., ghi chú...")
        self.txt_search.textChanged.connect(self.reload_data)
        tb.addWidget(self.txt_search, 1)

        btn_add_one = QPushButton("+ Thêm Kênh Dự Phòng")
        btn_add_one.setProperty("class", "btn-success")
        btn_add_one.clicked.connect(self.on_add_single_channel)
        tb.addWidget(btn_add_one)

        btn_edit_one = QPushButton("Sửa")
        btn_edit_one.clicked.connect(self.on_edit_selected_channel)
        tb.addWidget(btn_edit_one)

        tb.addWidget(QLabel("Vòng:"))
        self.spin_max_cycles = QSpinBox()
        self.spin_max_cycles.setRange(1, 99)
        self.spin_max_cycles.setFixedWidth(56)
        self.spin_max_cycles.setValue(int(load_app_settings().get("max_channel_cycles", 3) or 3))
        self.spin_max_cycles.valueChanged.connect(self._on_max_cycles_changed)
        tb.addWidget(self.spin_max_cycles)

        self.btn_enrich = QPushButton("Đồng Bộ UC")
        self.btn_enrich.clicked.connect(self.on_enrich_all)
        tb.addWidget(self.btn_enrich)

        btn_ai_niche = QPushButton("🧠 AI Ngách & Bẻ Key")
        btn_ai_niche.setProperty("class", "btn-primary")
        btn_ai_niche.setToolTip("AI đọc mẫu video kênh YouTube để phân tích chủ đề & đề xuất từ khóa bẻ key từ kênh TikTok nổ view")
        btn_ai_niche.clicked.connect(self.on_open_ai_niche_advisor)
        tb.addWidget(btn_ai_niche)

        btn_ref = QPushButton("↻")
        btn_ref.setFixedWidth(30)
        btn_ref.clicked.connect(self.reload_data)
        tb.addWidget(btn_ref)
        root.addLayout(tb)

        self.prog = QProgressBar()
        self.prog.setVisible(False)
        self.prog.setMaximumHeight(15)
        root.addWidget(self.prog)

        self.tabs = QTabWidget()

        # 9 CỘT GỌN ĐẸP CHUẨN STUDIO (Cột Avatar riêng + Tên kênh vừa vặn 195px, không kéo dài vô tận!)
        self.tbl_channels = QTableWidget(0, 9)
        self.tbl_channels.setHorizontalHeaderLabels([
            "Avatar",
            "Quốc Gia",
            "Tên Kênh YouTube",
            "Channel ID / Link",
            "Nick Gắn",
            "Chế Độ Lọc",
            "Đã Up / Kho",
            "Vòng Đời",
            "Trạng Thái",
        ])
        self.tbl_channels.setAlternatingRowColors(True)
        self.tbl_channels.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_channels.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_channels.verticalHeader().setVisible(False)
        self.tbl_channels.verticalHeader().setDefaultSectionSize(40)
        self.tbl_channels.setItemDelegate(YouTubeChannelsDelegate(self.tbl_channels))
        self.tbl_channels.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl_channels.setSortingEnabled(True)
        self.tbl_channels.horizontalHeader().setSortIndicatorShown(True)
        self.tbl_channels.customContextMenuRequested.connect(self.on_channel_menu)
        self.tbl_channels.cellClicked.connect(self.on_channel_single_clicked)
        self.tbl_channels.cellDoubleClicked.connect(self.on_channel_double_clicked)

        hc = self.tbl_channels.horizontalHeader()
        hc.setSectionResizeMode(0, QHeaderView.Fixed)
        self.tbl_channels.setColumnWidth(0, 50)
        hc.setSectionResizeMode(1, QHeaderView.Fixed)
        self.tbl_channels.setColumnWidth(1, 68)
        hc.setSectionResizeMode(2, QHeaderView.Interactive)
        self.tbl_channels.setColumnWidth(2, 195)
        hc.setSectionResizeMode(3, QHeaderView.Interactive)
        self.tbl_channels.setColumnWidth(3, 225)
        hc.setSectionResizeMode(4, QHeaderView.Interactive)
        self.tbl_channels.setColumnWidth(4, 120)
        hc.setSectionResizeMode(5, QHeaderView.Fixed)
        self.tbl_channels.setColumnWidth(5, 134)
        hc.setSectionResizeMode(6, QHeaderView.Fixed)
        self.tbl_channels.setColumnWidth(6, 92)
        hc.setSectionResizeMode(7, QHeaderView.Fixed)
        self.tbl_channels.setColumnWidth(7, 80)
        hc.setSectionResizeMode(8, QHeaderView.Stretch)
        self.tabs.addTab(self.tbl_channels, "Kho Kênh YouTube")

        self.tbl_history = QTableWidget(0, 6)
        self.tbl_history.setHorizontalHeaderLabels([
            "Thời Gian",
            "Nick TikTok",
            "Kênh YouTube",
            "Video ID",
            "Tiêu Đề Gốc / Đã Đăng",
            "Trạng Thái",
        ])
        self.tbl_history.setAlternatingRowColors(True)
        self.tbl_history.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_history.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_history.verticalHeader().setVisible(False)
        self.tbl_history.verticalHeader().setDefaultSectionSize(32)
        self.tbl_history.setSortingEnabled(True)
        self.tbl_history.horizontalHeader().setSortIndicatorShown(True)
        hh = self.tbl_history.horizontalHeader()
        for ci in (0, 1, 2, 3, 5):
            hh.setSectionResizeMode(ci, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        self.tbl_history.cellDoubleClicked.connect(self.on_history_double_clicked)
        self.tabs.addTab(self.tbl_history, "Video Đã Render && Đăng (Chống Trùng)")

        root.addWidget(self.tabs, 1)

    def _on_bg_avatar_ready(self, ch_id: int, saved_path: str):
        for r in range(self.tbl_channels.rowCount()):
            it0 = self.tbl_channels.item(r, 0)
            if not it0:
                continue
            ch = it0.data(Qt.UserRole)
            if isinstance(ch, dict) and int(ch.get("id") or 0) == ch_id:
                ch["avatar_path"] = saved_path
                it0.setData(Qt.UserRole, ch)
                self.tbl_channels.viewport().update()
                break

    def _on_max_cycles_changed(self, val: int):
        save_app_settings({"max_channel_cycles": int(val)})
        self.reload_data()

    def refresh_country_selector(self):
        cur = self.cbo_cc.currentData() or "ALL"
        cmap = load_country_map()
        self.cbo_cc.blockSignals(True)
        self.cbo_cc.clear()
        self.cbo_cc.addItem("Mọi QG", "ALL")
        for c in db_manager.get_all_countries():
            code = c["code"].upper()
            cnt = len(cmap.get(code, []))
            v_str = f" ({cnt} VPN)" if cnt else ""
            self.cbo_cc.addItem(f"[{code}]{v_str}", code)
        idx = self.cbo_cc.findData(cur)
        if idx >= 0:
            self.cbo_cc.setCurrentIndex(idx)
        self.cbo_cc.blockSignals(False)

    def on_manage_countries(self):
        cur = self.cbo_cc.currentData()
        sel = "" if not cur or cur == "ALL" else str(cur)
        dlg = ManageCountriesDialog(self, select_code=sel or None)
        if dlg.exec() == QDialog.Accepted or dlg.last_added_code:
            self.refresh_country_selector()
            self.reload_data()
            self.sources_changed_signal.emit()

    def on_open_ai_niche_advisor(self):
        from ui.dialog_ai_niche_advisor import AiNicheAdvisorDialog
        dlg = AiNicheAdvisorDialog(initial_tab=0, parent=self)
        dlg.exec()
        self.reload_data()

    def reload_data(self):
        pool = self.cbo_pool.currentData() or None
        cc = self.cbo_cc.currentData() or "ALL"
        kw = self.txt_search.text().strip()
        saved_max_cyc = int(load_app_settings().get("max_channel_cycles", 3) or 3)
        if self.spin_max_cycles.value() != saved_max_cyc:
            self.spin_max_cycles.blockSignals(True)
            self.spin_max_cycles.setValue(saved_max_cyc)
            self.spin_max_cycles.blockSignals(False)
        max_cyc = saved_max_cyc
        channels = db_manager.list_youtube_channels(pool_status=pool, country_code=cc, search_keyword=kw)

        self.tabs.setTabText(0, f"Kho Kênh YouTube ({len(channels)})")
        self.tbl_channels.setUpdatesEnabled(False)
        was_ch_sort = self.tbl_channels.isSortingEnabled()
        self.tbl_channels.setSortingEnabled(False)
        try:
            self.tbl_channels.setRowCount(len(channels))
            for r, ch in enumerate(channels):
                sort_keys = {
                    0: int(ch.get("id") or 0),
                    1: str(ch.get("country_code") or "US").upper(),
                    2: str(ch.get("name") or "").strip().lower(),
                    3: str(ch.get("channel_id") or ch.get("channel_url") or "").strip().lower(),
                    4: natural_sort_key(ch.get("assigned_notes") or ""),
                    5: str(ch.get("filter_mode") or "ONLY_LONG").upper(),
                    6: (int(ch.get("used_videos_count") or 0), int(ch.get("cached_valid_count") or ch.get("total_cached_videos") or 0)),
                    7: int(ch.get("cycle_count") or 0),
                    8: (
                        2 if ch.get("is_exhausted") else (0 if int(ch.get("active_accounts_count") or 0) > 0 else 1),
                        str(ch.get("pool_status") or ""),
                    ),
                }
                it0 = SortableTableItem("", sort_key=sort_keys[0])
                it0.setData(Qt.UserRole, ch)
                self.tbl_channels.setItem(r, 0, it0)
                for col_i in range(1, 9):
                    it = SortableTableItem("", sort_key=sort_keys[col_i])
                    if col_i == 2:
                        tip_parts = [str(ch.get("name") or "")]
                        if ch.get("ai_niche"):
                            tip_parts.append(f"🏷️ Ngách: {ch['ai_niche']}")
                        if ch.get("ai_keywords"):
                            tip_parts.append(f"🔑 Từ khóa nguồn: {ch['ai_keywords']}")
                        if ch.get("ai_summary"):
                            tip_parts.append(f"📝 {ch['ai_summary']}")
                        if len(tip_parts) > 1:
                            it.setToolTip("\n".join(tip_parts))
                    elif col_i == 3:
                        it.setToolTip(f"Click để copy • Đúp chuột để mở:\n{ch.get('channel_url') or ''}")
                    elif col_i == 7:
                        it.setData(Qt.UserRole + 2, max_cyc)
                    self.tbl_channels.setItem(r, col_i, it)
        finally:
            if was_ch_sort:
                self.tbl_channels.setSortingEnabled(True)
            self.tbl_channels.setUpdatesEnabled(True)

        jobs = db_manager.get_recent_video_jobs(limit=300)
        self.tabs.setTabText(1, f"Video Đã Render && Đăng ({len(jobs)})")
        was_h_sort = self.tbl_history.isSortingEnabled()
        self.tbl_history.setSortingEnabled(False)
        try:
            self.tbl_history.setRowCount(len(jobs))
            for r, j in enumerate(jobs):
                ts = str(j.get("completed_at") or j.get("created_at") or "")[:19]
                it0 = SortableTableItem(ts, sort_key=ts)
                it0.setData(Qt.UserRole, j)
                self.tbl_history.setItem(r, 0, it0)
                note_h = j.get("account_note") or "—"
                self.tbl_history.setItem(r, 1, SortableTableItem(note_h, sort_key=natural_sort_key(note_h)))
                yt_h = j.get("youtube_channel_name") or "—"
                self.tbl_history.setItem(r, 2, SortableTableItem(yt_h, sort_key=yt_h.lower()))
                vid_h = j.get("video_id") or ""
                self.tbl_history.setItem(r, 3, SortableTableItem(vid_h, sort_key=vid_h.lower()))
                tit_h = j.get("title_final") or j.get("title_original") or ""
                self.tbl_history.setItem(r, 4, SortableTableItem(tit_h, sort_key=tit_h.lower()))

                st = str(j.get("state") or "")
                color_map = {
                    "COMPLETED": ("● Đã Đăng", "#10b981"),
                    "READY": ("★ Chờ Đăng", "#fbbf24"),
                    "RENDERING": ("↻ Đang Render", "#38bdf8"),
                    "DOWNLOADING": ("↓ Đang Tải", "#0ea5e9"),
                    "FAILED": ("× Lỗi", "#f87171"),
                }
                lbl, col = color_map.get(st, (st, "#cbd5e1"))
                it_st = SortableTableItem(lbl, sort_key=lbl)
                it_st.setForeground(QColor(col))
                it_st.setTextAlignment(Qt.AlignCenter)
                self.tbl_history.setItem(r, 5, it_st)
        finally:
            if was_h_sort:
                self.tbl_history.setSortingEnabled(True)

    def on_channel_single_clicked(self, row: int, col: int):
        if col == 3:
            it0 = self.tbl_channels.item(row, 0)
            if not it0:
                return
            ch = it0.data(Qt.UserRole) or {}
            val = str(ch.get("channel_url") or ch.get("channel_id") or "").strip()
            if val:
                QApplication.clipboard().setText(val)

    def on_add_single_channel(self):
        cur_cc = self.cbo_cc.currentData()
        def_cc = str(cur_cc) if (cur_cc and cur_cc != "ALL") else ""
        dlg = YouTubeChannelEditorDialog(self, reserve=True, default_country=def_cc)
        if dlg.exec() == QDialog.Accepted:
            self.refresh_country_selector()
            self.reload_data()
            self.sources_changed_signal.emit()

    def on_edit_selected_channel(self):
        row = self.tbl_channels.currentRow()
        if row < 0 or not self.tbl_channels.item(row, 0):
            QMessageBox.information(self, "Chọn kênh", "Hãy bấm chọn 1 dòng kênh YouTube trên bảng để sửa!")
            return
        ch = self.tbl_channels.item(row, 0).data(Qt.UserRole) or {}
        dlg = YouTubeChannelEditorDialog(self, reserve=True, channel_data=ch)
        if dlg.exec() == QDialog.Accepted:
            self.refresh_country_selector()
            self.reload_data()
            self.sources_changed_signal.emit()

    def on_enrich_all(self):
        if self.enrich_worker and self.enrich_worker.isRunning():
            self.enrich_worker.stop()
            return
        channels = db_manager.list_youtube_channels()
        if not channels:
            return
        ids = [int(c["id"]) for c in channels]
        self.prog.setVisible(True)
        self.prog.setRange(0, len(ids))
        self.btn_enrich.setText("Dừng")

        self.enrich_worker = EnrichChannelsWorker(ids, self)
        self.enrich_worker.progress_sig.connect(lambda c, t, msg: (self.prog.setValue(c), self.prog.setFormat(msg)))
        self.enrich_worker.done_sig.connect(self._on_enrich_finished)
        self.enrich_worker.start()

    def _on_enrich_finished(self, count: int):
        self.prog.setVisible(False)
        self.btn_enrich.setText("Đồng Bộ UC & Avatar")
        self.reload_data()
        self.sources_changed_signal.emit()
        QMessageBox.information(self, "Hoàn tất", f"Đã đồng bộ thông tin & Avatar cho {count} kênh YouTube!")

    def on_channel_double_clicked(self, row: int, col: int):
        it = self.tbl_channels.item(row, 0)
        if not it:
            return
        ch = it.data(Qt.UserRole) or {}
        if col == 3 and ch.get("channel_url"):
            QDesktopServices.openUrl(QUrl(ch["channel_url"]))
        else:
            dlg = YouTubeChannelEditorDialog(self, reserve=True, channel_data=ch)
            if dlg.exec() == QDialog.Accepted:
                self.refresh_country_selector()
                self.reload_data()
                self.sources_changed_signal.emit()

    def on_history_double_clicked(self, row: int, col: int):
        it = self.tbl_history.item(row, 0)
        if not it:
            return
        j = it.data(Qt.UserRole) or {}
        if j.get("video_url"):
            QDesktopServices.openUrl(QUrl(j["video_url"]))

    def on_channel_menu(self, pos):
        row = self.tbl_channels.rowAt(pos.y())
        if row < 0 or not self.tbl_channels.item(row, 0):
            return
        ch = self.tbl_channels.item(row, 0).data(Qt.UserRole) or {}
        cid = int(ch["id"])

        menu = QMenu(self)
        act_edit = menu.addAction("Sửa Kênh YouTube Này...")
        act_edit.triggered.connect(lambda: self._edit_channel_obj(ch))

        act_open = menu.addAction("Mở Kênh Trên Trình Duyệt")
        act_open.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(ch["channel_url"])) if ch.get("channel_url") else None)

        act_reset_cyc = menu.addAction("Đặt lại Vòng Đời về 0")
        act_reset_cyc.triggered.connect(lambda: (db_manager.update_youtube_channel(cid, cycle_count=0), self.reload_data()))

        act_reset_exh = menu.addAction("Mở khóa cờ 'Cạn bài' để quét lại")
        act_reset_exh.triggered.connect(lambda: (db_manager.update_youtube_channel(cid, is_exhausted=0, deep_scan_offset=0), self.reload_data()))

        menu.addSeparator()
        act_del = menu.addAction("Xóa Kênh YouTube Này")
        act_del.triggered.connect(lambda: self._delete_channel(cid, ch.get("name") or ""))
        menu.exec(self.tbl_channels.viewport().mapToGlobal(pos))

    def _edit_channel_obj(self, ch: dict):
        dlg = YouTubeChannelEditorDialog(self, reserve=True, channel_data=ch)
        if dlg.exec() == QDialog.Accepted:
            self.refresh_country_selector()
            self.reload_data()
            self.sources_changed_signal.emit()

    def _delete_channel(self, cid: int, name: str):
        if QMessageBox.question(
            self, "Xác nhận xóa", f"Xóa kênh YouTube '{name}' khỏi kho?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) == QMessageBox.Yes:
            db_manager.delete_youtube_channel(cid)
            self.reload_data()
            self.sources_changed_signal.emit()
