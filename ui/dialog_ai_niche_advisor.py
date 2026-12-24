# -*- coding: utf-8 -*-
"""
AI Niche & Viral Key-Pivot Advisor Dialog (`ui/dialog_ai_niche_advisor.py`)
- Tab 1: AI đọc link kênh YouTube nguồn -> gắn nhãn chủ đề/ngách, tóm tắt nội dung & từ khóa tìm kênh tương tự.
- Tab 2: AI phân tích kênh TikTok nổ View 7d to -> phân tích hợp nội dung gì & đề xuất từ khóa bẻ key thêm nguồn.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.ai_niche_analyzer import analyze_viral_tiktok_account, analyze_youtube_source
from data.db_manager import db_manager
from ui.table_delegates import get_rounded_avatar_pixmap


def _fmt_num(val: int) -> str:
    n = int(val or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


class _AiBatchWorker(QThread):
    progress_sig = Signal(int, int, str)
    item_done_sig = Signal(str, int, dict)
    finished_sig = Signal(int, int)

    def __init__(self, mode: str, items: List[Dict[str, Any]], all_yt: Optional[List[Dict[str, Any]]] = None, parent=None):
        super().__init__(parent)
        self.mode = mode  # "youtube" | "tiktok"
        self.items = list(items)
        self.all_yt = all_yt
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        ok_cnt = 0
        fail_cnt = 0
        total = len(self.items)
        for idx, row in enumerate(self.items, 1):
            if self._stop:
                break
            rid = int(row["id"])
            label = str(
                row.get("name") or row.get("gpm_note") or row.get("phone_note") or f"#{rid}"
            ).strip()
            self.progress_sig.emit(idx, total, f"🧠 ({idx}/{total}) Đang phân tích [{label}]...")
            try:
                if self.mode == "youtube":
                    res = analyze_youtube_source(
                        row,
                        log_func=lambda m, i=idx, t=total: self.progress_sig.emit(i, t, m),
                    )
                else:
                    res = analyze_viral_tiktok_account(
                        row,
                        all_yt_channels=self.all_yt,
                        log_func=lambda m, i=idx, t=total: self.progress_sig.emit(i, t, m),
                    )
                if res.get("ok"):
                    ok_cnt += 1
                else:
                    fail_cnt += 1
                self.item_done_sig.emit(self.mode, rid, res)
            except Exception as exc:
                fail_cnt += 1
                self.item_done_sig.emit(self.mode, rid, {"ok": False, "error": str(exc)})
        self.finished_sig.emit(ok_cnt, fail_cnt)


class AiNicheAdvisorDialog(QDialog):
    def __init__(self, initial_tab: int = 0, parent=None):
        super().__init__(parent)
        self.setWindowTitle("🧠 AI Phân Tích Nguồn YouTube & Đề Xuất Bẻ Key Kênh Nổ View")
        self.resize(1120, 700)
        self._worker: Optional[_AiBatchWorker] = None
        self._yt_rows: List[Dict[str, Any]] = []
        self._tt_rows: List[Dict[str, Any]] = []
        self._init_ui(initial_tab)
        self.reload_all()

    def _init_ui(self, initial_tab: int):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        hdr = QLabel(
            "🧠 <b>AI Phân Tích Ngách & Bẻ Key Tìm Nguồn</b> — "
            "<span style='color:#94a3b8;'>AI đọc mẫu video kênh YouTube để tóm tắt chủ đề, đồng thời phân tích kênh TikTok đang nổ View 7d "
            "để gợi ý từ khóa bẻ key tìm nguồn YouTube mới khớp tệp.</span>"
        )
        hdr.setWordWrap(True)
        root.addWidget(hdr)

        self.tabs = QTabWidget()

        # ================= TAB 1: YOUTUBE SOURCES =================
        tab_yt = QWidget()
        lyt = QVBoxLayout(tab_yt)
        lyt.setContentsMargins(6, 6, 6, 6)
        lyt.setSpacing(6)

        tb_yt = QHBoxLayout()
        self.btn_yt_sel = QPushButton("🧠 Phân Tích Kênh Chọn")
        self.btn_yt_sel.setProperty("class", "btn-primary")
        self.btn_yt_sel.clicked.connect(self.on_analyze_selected_yt)
        tb_yt.addWidget(self.btn_yt_sel)

        self.btn_yt_missing = QPushButton("⚡ Phân Tích Tất Cả Chưa Có")
        self.btn_yt_missing.setProperty("class", "btn-success")
        self.btn_yt_missing.clicked.connect(self.on_analyze_missing_yt)
        tb_yt.addWidget(self.btn_yt_missing)

        btn_yt_copy = QPushButton("📋 Copy Từ Khóa")
        btn_yt_copy.clicked.connect(self.on_copy_yt_keywords)
        tb_yt.addWidget(btn_yt_copy)

        self.btn_yt_stop = QPushButton("⏹️ Dừng")
        self.btn_yt_stop.setProperty("class", "btn-danger")
        self.btn_yt_stop.setEnabled(False)
        self.btn_yt_stop.clicked.connect(self.on_stop_worker)
        tb_yt.addWidget(self.btn_yt_stop)

        tb_yt.addStretch()
        btn_ref1 = QPushButton("↻ Tải lại")
        btn_ref1.clicked.connect(self.reload_all)
        tb_yt.addWidget(btn_ref1)
        lyt.addLayout(tb_yt)

        self.tbl_yt = QTableWidget(0, 6)
        self.tbl_yt.setHorizontalHeaderLabels([
            "Kênh YouTube",
            "QG",
            "Nick Gắn",
            "Chủ Đề / Ngách (AI)",
            "Tóm Tắt Nội Dung",
            "Từ Khóa Tìm Nguồn Tương Tự",
        ])
        self.tbl_yt.setIconSize(QSize(26, 26))
        self.tbl_yt.setAlternatingRowColors(True)
        self.tbl_yt.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_yt.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tbl_yt.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_yt.verticalHeader().setVisible(False)
        self.tbl_yt.verticalHeader().setDefaultSectionSize(36)
        self.tbl_yt.itemSelectionChanged.connect(self._on_yt_row_selected)
        h1 = self.tbl_yt.horizontalHeader()
        h1.setSectionResizeMode(0, QHeaderView.Interactive)
        self.tbl_yt.setColumnWidth(0, 210)
        h1.setSectionResizeMode(1, QHeaderView.Fixed)
        self.tbl_yt.setColumnWidth(1, 52)
        h1.setSectionResizeMode(2, QHeaderView.Interactive)
        self.tbl_yt.setColumnWidth(2, 105)
        h1.setSectionResizeMode(3, QHeaderView.Interactive)
        self.tbl_yt.setColumnWidth(3, 200)
        h1.setSectionResizeMode(4, QHeaderView.Stretch)
        h1.setSectionResizeMode(5, QHeaderView.Interactive)
        self.tbl_yt.setColumnWidth(5, 220)
        lyt.addWidget(self.tbl_yt, 1)

        self.txt_yt_detail = QTextEdit()
        self.txt_yt_detail.setReadOnly(True)
        self.txt_yt_detail.setMaximumHeight(125)
        self.txt_yt_detail.setPlaceholderText("Chọn 1 kênh YouTube ở trên để xem chi tiết phân tích chủ đề & từ khóa bẻ key...")
        lyt.addWidget(self.txt_yt_detail)

        self.tabs.addTab(tab_yt, "🎬 Phân Tích Nguồn YouTube")

        # ================= TAB 2: VIRAL TIKTOK KEY-PIVOT =================
        tab_tt = QWidget()
        ltt = QVBoxLayout(tab_tt)
        ltt.setContentsMargins(6, 6, 6, 6)
        ltt.setSpacing(6)

        tb_tt = QHBoxLayout()
        self.btn_tt_sel = QPushButton("🔥 Phân Tích Nick Chọn")
        self.btn_tt_sel.setProperty("class", "btn-primary")
        self.btn_tt_sel.clicked.connect(self.on_analyze_selected_tt)
        tb_tt.addWidget(self.btn_tt_sel)

        self.btn_tt_top5 = QPushButton("🚀 Phân Tích Top 5 Nick Nổ View")
        self.btn_tt_top5.setProperty("class", "btn-success")
        self.btn_tt_top5.clicked.connect(self.on_analyze_top5_tt)
        tb_tt.addWidget(self.btn_tt_top5)

        btn_tt_copy = QPushButton("📋 Copy Đề Xuất Bẻ Key")
        btn_tt_copy.clicked.connect(self.on_copy_tt_keys)
        tb_tt.addWidget(btn_tt_copy)

        self.btn_tt_stop = QPushButton("⏹️ Dừng")
        self.btn_tt_stop.setProperty("class", "btn-danger")
        self.btn_tt_stop.setEnabled(False)
        self.btn_tt_stop.clicked.connect(self.on_stop_worker)
        tb_tt.addWidget(self.btn_tt_stop)

        tb_tt.addStretch()
        btn_ref2 = QPushButton("↻ Tải lại")
        btn_ref2.clicked.connect(self.reload_all)
        tb_tt.addWidget(btn_ref2)
        ltt.addLayout(tb_tt)

        self.tbl_tt = QTableWidget(0, 7)
        self.tbl_tt.setHorizontalHeaderLabels([
            "Mã Note",
            "QG",
            "Follow",
            "View 30D 🔥",
            "Nguồn YT Đang Gắn",
            "Hợp Nội Dung Gì (AI)",
            "Đề Xuất Bẻ Key Tìm Nguồn",
        ])
        self.tbl_tt.setAlternatingRowColors(True)
        self.tbl_tt.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_tt.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tbl_tt.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_tt.verticalHeader().setVisible(False)
        self.tbl_tt.verticalHeader().setDefaultSectionSize(34)
        self.tbl_tt.itemSelectionChanged.connect(self._on_tt_row_selected)
        h2 = self.tbl_tt.horizontalHeader()
        h2.setSectionResizeMode(0, QHeaderView.Interactive)
        self.tbl_tt.setColumnWidth(0, 115)
        h2.setSectionResizeMode(1, QHeaderView.Fixed)
        self.tbl_tt.setColumnWidth(1, 48)
        h2.setSectionResizeMode(2, QHeaderView.Fixed)
        self.tbl_tt.setColumnWidth(2, 72)
        h2.setSectionResizeMode(3, QHeaderView.Fixed)
        self.tbl_tt.setColumnWidth(3, 86)
        h2.setSectionResizeMode(4, QHeaderView.Interactive)
        self.tbl_tt.setColumnWidth(4, 175)
        h2.setSectionResizeMode(5, QHeaderView.Stretch)
        h2.setSectionResizeMode(6, QHeaderView.Stretch)
        ltt.addWidget(self.tbl_tt, 1)

        self.txt_tt_detail = QTextEdit()
        self.txt_tt_detail.setReadOnly(True)
        self.txt_tt_detail.setMaximumHeight(145)
        self.txt_tt_detail.setPlaceholderText("Chọn 1 nick TikTok ở trên để xem chi tiết kênh hợp nội dung gì & danh sách từ khóa bẻ key tìm nguồn YouTube mới...")
        ltt.addWidget(self.txt_tt_detail)

        self.tabs.addTab(tab_tt, "🔥 Kênh TikTok Nổ View & Bẻ Key")
        self.tabs.setCurrentIndex(1 if initial_tab == 1 else 0)
        root.addWidget(self.tabs, 1)

        # Status & progress bar
        stat_row = QHBoxLayout()
        self.lbl_status = QLabel("Sẵn sàng. Chọn kênh rồi bấm nút Phân Tích AI.")
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 11px;")
        self.prog = QProgressBar()
        self.prog.setMaximumWidth(220)
        self.prog.setMaximumHeight(16)
        self.prog.setVisible(False)
        btn_close = QPushButton("Đóng")
        btn_close.setMinimumWidth(80)
        btn_close.clicked.connect(self.accept)
        stat_row.addWidget(self.lbl_status, 1)
        stat_row.addWidget(self.prog)
        stat_row.addWidget(btn_close)
        root.addLayout(stat_row)

    def reload_all(self):
        self._yt_rows = db_manager.list_youtube_channels()
        self.tbl_yt.setRowCount(len(self._yt_rows))
        for r, ch in enumerate(self._yt_rows):
            nm = str(ch.get("name") or ch.get("channel_url") or "").strip()
            it0 = QTableWidgetItem(nm)
            it0.setData(Qt.UserRole, int(ch["id"]))
            av_p = str(ch.get("avatar_path") or "").strip()
            pix = get_rounded_avatar_pixmap(av_p, 26)
            if pix is not None and not pix.isNull():
                it0.setIcon(QIcon(pix))
            self.tbl_yt.setItem(r, 0, it0)
            self.tbl_yt.setItem(r, 1, QTableWidgetItem(str(ch.get("country_code") or "US").upper()))
            self.tbl_yt.setItem(r, 2, QTableWidgetItem(str(ch.get("assigned_notes") or "Kho dự phòng")))
            self.tbl_yt.setItem(r, 3, QTableWidgetItem(str(ch.get("ai_niche") or "— Chưa phân tích —")))
            self.tbl_yt.setItem(r, 4, QTableWidgetItem(str(ch.get("ai_summary") or "")))
            self.tbl_yt.setItem(r, 5, QTableWidgetItem(str(ch.get("ai_keywords") or "")))

        self._tt_rows = db_manager.get_all_tiktok_accounts()
        self._tt_rows.sort(
            key=lambda a: (int(a.get("views_7d") or 0), int(a.get("followers") or 0)),
            reverse=True,
        )
        self.tbl_tt.setRowCount(len(self._tt_rows))
        for r, acc in enumerate(self._tt_rows):
            note = str(acc.get("gpm_note") or acc.get("phone_note") or f"#{acc['id']}").strip()
            it0 = QTableWidgetItem(note)
            it0.setData(Qt.UserRole, int(acc["id"]))
            self.tbl_tt.setItem(r, 0, it0)
            cc = str(acc.get("country_code") or acc.get("group_country_code") or "US").upper()
            self.tbl_tt.setItem(r, 1, QTableWidgetItem(cc))
            self.tbl_tt.setItem(r, 2, QTableWidgetItem(_fmt_num(int(acc.get("followers") or 0))))
            self.tbl_tt.setItem(r, 3, QTableWidgetItem(_fmt_num(int(acc.get("views_7d") or 0))))
            self.tbl_tt.setItem(r, 4, QTableWidgetItem(str(acc.get("source_group_name") or "—")))
            self.tbl_tt.setItem(r, 5, QTableWidgetItem(str(acc.get("ai_content_fit") or "— Chưa phân tích —")))
            self.tbl_tt.setItem(r, 6, QTableWidgetItem(str(acc.get("ai_key_suggestions") or "")))

    def _on_yt_row_selected(self):
        rows = sorted({i.row() for i in self.tbl_yt.selectedIndexes()})
        if not rows or rows[0] >= len(self._yt_rows):
            return
        ch = self._yt_rows[rows[0]]
        niche = ch.get("ai_niche") or "(Chưa phân tích)"
        summ = ch.get("ai_summary") or "(Bấm '🧠 Phân Tích Kênh Chọn' để AI đọc mẫu video & tóm tắt)"
        kws = ch.get("ai_keywords") or "(Chưa có)"
        self.txt_yt_detail.setHtml(
            f"<b>🎬 {ch.get('name') or ch.get('channel_url')}</b> [{ch.get('country_code', 'US')}]<br>"
            f"<b>🏷️ Chủ đề / Ngách:</b> <span style='color:#38bdf8;'>{niche}</span><br>"
            f"<b>📝 Nội dung chính:</b> {summ}<br>"
            f"<b>🔑 Từ khóa tìm nguồn tương tự:</b> <span style='color:#34d399;'>{kws}</span>"
        )

    def _on_tt_row_selected(self):
        rows = sorted({i.row() for i in self.tbl_tt.selectedIndexes()})
        if not rows or rows[0] >= len(self._tt_rows):
            return
        acc = self._tt_rows[rows[0]]
        note = acc.get("gpm_note") or acc.get("phone_note") or f"#{acc['id']}"
        fit = acc.get("ai_content_fit") or "(Bấm '🔥 Phân Tích Nick Chọn' để AI phân tích kênh hợp nội dung gì)"
        sugg = str(acc.get("ai_key_suggestions") or "(Chưa có)").replace("\n", "<br>")
        self.txt_tt_detail.setHtml(
            f"<b>🔥 {note}</b> [{acc.get('country_code', 'US')}] — "
            f"Follow: <b>{int(acc.get('followers') or 0):,}</b> | "
            f"View 30D: <b style='color:#f59e0b;'>{int(acc.get('views_7d') or 0):,}</b><br>"
            f"<b>🎯 Hợp nội dung gì:</b> <span style='color:#38bdf8;'>{fit}</span><br>"
            f"<b>🗝️ Đề xuất bẻ key tìm nguồn YouTube:</b><br><span style='color:#34d399;'>{sugg}</span>"
        )

    def _set_busy(self, busy: bool):
        self.btn_yt_sel.setEnabled(not busy)
        self.btn_yt_missing.setEnabled(not busy)
        self.btn_tt_sel.setEnabled(not busy)
        self.btn_tt_top5.setEnabled(not busy)
        self.btn_yt_stop.setEnabled(busy)
        self.btn_tt_stop.setEnabled(busy)
        self.prog.setVisible(busy)

    def _start_batch(self, mode: str, items: List[Dict[str, Any]]):
        if self._worker and self._worker.isRunning():
            QMessageBox.information(self, "Đang chạy", "Tiến trình AI phân tích đang chạy, vui lòng đợi hoặc bấm Dừng!")
            return
        if not items:
            QMessageBox.information(self, "Không có mục nào", "Không có kênh nào để phân tích.")
            return
        self._set_busy(True)
        self.prog.setRange(0, len(items))
        self.prog.setValue(0)
        self._worker = _AiBatchWorker(mode, items, all_yt=self._yt_rows, parent=self)
        self._worker.progress_sig.connect(self._on_progress)
        self._worker.item_done_sig.connect(self._on_item_done)
        self._worker.finished_sig.connect(self._on_finished)
        self._worker.start()

    def _on_progress(self, cur: int, total: int, msg: str):
        self.prog.setMaximum(max(1, total))
        self.prog.setValue(cur)
        self.lbl_status.setText(msg)

    def _on_item_done(self, mode: str, rid: int, res: dict):
        self.reload_all()
        if not res.get("ok"):
            self.lbl_status.setText(f"⚠️ Lỗi phân tích #{rid}: {res.get('error', '')}")

    def _on_finished(self, ok_cnt: int, fail_cnt: int):
        self._set_busy(False)
        self.reload_all()
        self.lbl_status.setText(f"✅ Hoàn tất phân tích AI: {ok_cnt} thành công, {fail_cnt} lỗi.")

    def on_stop_worker(self):
        if self._worker and self._worker.isRunning():
            self._worker.stop()
            self.lbl_status.setText("⏹️ Đang dừng tiến trình phân tích AI...")

    def on_analyze_selected_yt(self):
        rows = sorted({i.row() for i in self.tbl_yt.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "Chưa chọn kênh", "Hãy chọn ít nhất 1 kênh YouTube trong bảng!")
            return
        items = [self._yt_rows[r] for r in rows if r < len(self._yt_rows)]
        self._start_batch("youtube", items)

    def on_analyze_missing_yt(self):
        items = [ch for ch in self._yt_rows if not str(ch.get("ai_niche") or "").strip()]
        if not items:
            QMessageBox.information(self, "Đã đủ", "Tất cả kênh YouTube đã được AI phân tích rồi!")
            return
        self._start_batch("youtube", items)

    def on_analyze_selected_tt(self):
        rows = sorted({i.row() for i in self.tbl_tt.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "Chưa chọn nick", "Hãy chọn ít nhất 1 nick TikTok trong bảng!")
            return
        items = [self._tt_rows[r] for r in rows if r < len(self._tt_rows)]
        self._start_batch("tiktok", items)

    def on_analyze_top5_tt(self):
        items = self._tt_rows[:5]
        if not items:
            QMessageBox.information(self, "Chưa có nick", "Chưa có nick TikTok nào trong danh sách!")
            return
        self._start_batch("tiktok", items)

    def on_copy_yt_keywords(self):
        rows = sorted({i.row() for i in self.tbl_yt.selectedIndexes()})
        if not rows or rows[0] >= len(self._yt_rows):
            return
        kws = str(self._yt_rows[rows[0]].get("ai_keywords") or "").strip()
        if kws:
            QApplication.clipboard().setText(kws)
            self.lbl_status.setText(f"📋 Đã copy từ khóa nguồn: {kws[:80]}")

    def on_copy_tt_keys(self):
        rows = sorted({i.row() for i in self.tbl_tt.selectedIndexes()})
        if not rows or rows[0] >= len(self._tt_rows):
            return
        kws = str(self._tt_rows[rows[0]].get("ai_key_suggestions") or "").strip()
        if kws:
            QApplication.clipboard().setText(kws)
            self.lbl_status.setText("📋 Đã copy đề xuất bẻ key vào Clipboard!")

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._worker.stop()
            self._worker.wait(1500)
        super().closeEvent(event)
