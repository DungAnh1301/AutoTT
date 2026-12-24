# -*- coding: utf-8 -*-
"""
Dialog Đổi Nóng / Gắn Link Kênh YouTube cho Nick TikTok (`ui/dialog_swap_youtube.py`) — Chuẩn v32_pro:
- Chọn nhanh từ Dropdown Kho Dự Phòng (tự xếp ⭐ kênh khớp Quốc gia lên đầu) hoặc bấm `🎲 1-Click Tự Bốc`.
- Hoặc chỉ dán ĐÚNG 1 LINK YOUTUBE -> tự động đọc Tên kênh & Channel ID (UC...) sau 500ms + kiểm tra trùng trực tiếp!
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import QSize, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from config.settings import load_app_settings
from core.source_service import extract_country_from_note, get_country_flag
from data.db_manager import db_manager
from ui.dialog_youtube_editor import _YtProbeWorker
from ui.table_delegates import get_rounded_avatar_pixmap

FILTER_OPTIONS = [
    ("ONLY_LONG", "📹 Chỉ lấy Video Dài (> 60s)"),
    ("PRIORITY_LONG", "🎬 Ưu tiên Video Dài (Hết dài lấy Shorts)"),
    ("ONLY_SHORT", "📱 Chỉ lấy YouTube Shorts (<= 60s)"),
    ("ALL", "🌐 Lấy tất cả mới nhất"),
]


class SwapYouTubeChannelDialog(QDialog):
    def __init__(self, account: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.account = account
        self.account_id = int(account["id"])
        self.note_label = (account.get("gpm_note") or account.get("phone_note") or f"Nick #{self.account_id}").strip()
        self.changed = False
        self._yt_worker: Optional[_YtProbeWorker] = None
        self._last_probed_url = ""

        self.setWindowTitle(f"🔄 Đổi / Gắn Kênh YouTube (1 Link Chuẩn v32 Pro) — {self.note_label}")
        self.resize(620, 420)
        self.init_ui()
        self.load_reserve_and_history()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        cur_yt = self.account.get("source_group_name") or "(Chưa gắn kênh YouTube)"
        cur_url = self.account.get("youtube_channel_url") or ""
        info_card = QFrame()
        info_card.setStyleSheet("background-color: #101720; border: 1px solid #1e2c3a; border-radius: 6px; padding: 6px;")
        iv = QVBoxLayout(info_card)
        iv.setContentsMargins(6, 4, 6, 4)
        lbl_cur = QLabel(
            f"<b>Nick:</b> <span style='color:#38bdf8;'>{self.note_label}</span> &nbsp;|&nbsp; "
            f"<b>Kênh hiện tại:</b> <span style='color:#fbbf24;'>{cur_yt}</span>"
            + (f"<br><span style='color:#94a3b8;font-size:11px;'>{cur_url}</span>" if cur_url else "")
        )
        lbl_cur.setWordWrap(True)
        iv.addWidget(lbl_cur)
        root.addWidget(info_card)

        gb_res = QGroupBox("🗄️ Cách 1: Chọn từ Kho Dự Phòng (Tự bốc chỉ chọn cùng quốc gia)")
        rv = QVBoxLayout(gb_res)
        rv.setSpacing(6)

        combo_row = QHBoxLayout()
        combo_row.setSpacing(6)
        self.cbo_reserve = QComboBox()
        self.cbo_reserve.setIconSize(QSize(26, 26))
        combo_row.addWidget(self.cbo_reserve, 1)

        btn_pick_combo = QPushButton("✅ Gắn Kênh Đang Chọn")
        btn_pick_combo.setProperty("class", "btn-primary")
        btn_pick_combo.clicked.connect(self.on_pick_combo_reserve)
        combo_row.addWidget(btn_pick_combo)

        btn_auto_swap = QPushButton("🎲 1-Click Tự Bốc")
        btn_auto_swap.setProperty("class", "btn-success")
        btn_auto_swap.clicked.connect(self.on_auto_swap_reserve)
        combo_row.addWidget(btn_auto_swap)
        rv.addLayout(combo_row)
        root.addWidget(gb_res)

        # CÁCH 2: DÁN 1 LINK YOUTUBE DUY NHẤT (TỰ ĐỘNG ĐỌC TÊN KÊNH & UC SAU 500MS)
        gb_new = QGroupBox("🔗 Cách 2: Dán 1 Link Kênh YouTube Mới Trực Tiếp")
        form = QFormLayout(gb_new)
        form.setSpacing(6)

        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        self.txt_url = QLineEdit()
        self.txt_url.setPlaceholderText("Dán 1 link kênh YouTube (VD: https://www.youtube.com/@tenkenh hoặc /channel/UC...)")
        url_row.addWidget(self.txt_url, 1)

        self.btn_read_yt = QPushButton("🔍 Đọc Kênh")
        self.btn_read_yt.setProperty("class", "btn-primary")
        self.btn_read_yt.clicked.connect(lambda: self.probe_youtube(silent=False))
        url_row.addWidget(self.btn_read_yt)
        form.addRow("URL YouTube:", url_row)

        self._yt_timer = QTimer(self)
        self._yt_timer.setSingleShot(True)
        self._yt_timer.setInterval(500)
        self._yt_timer.timeout.connect(lambda: self.probe_youtube(silent=True))
        self.txt_url.textChanged.connect(self._on_url_changed)

        self.lbl_yt_probe = QLabel("Dán link để tự động nhận diện Tên kênh & Mã UC...")
        self.lbl_yt_probe.setStyleSheet("color: #38bdf8; font-size: 11px;")
        form.addRow("Trạng thái:", self.lbl_yt_probe)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText("Tên kênh (Tự động điền khi đọc link)")
        meta_row.addWidget(self.txt_name, 2)

        self.cbo_country = QComboBox()
        default_cc = (
            self.account.get("group_country_code")
            or self.account.get("country_code")
            or extract_country_from_note(self.note_label, "US")
        ).upper()
        for c in db_manager.get_all_countries():
            code = c["code"].upper()
            self.cbo_country.addItem(f"[{code}] {c['name']}", code)
        idx_cc = self.cbo_country.findData(default_cc)
        if idx_cc >= 0:
            self.cbo_country.setCurrentIndex(idx_cc)
        meta_row.addWidget(self.cbo_country, 1)
        form.addRow("Tên / QG:", meta_row)

        self.txt_tags = QLineEdit()
        self.txt_tags.setPlaceholderText("Hashtag riêng (tùy chọn — mặc định lấy Video Dài YouTube)")
        form.addRow("Hashtag:", self.txt_tags)

        btn_apply_url = QPushButton("⚡ Lưu & Đổi Sang Link Kênh Này")
        btn_apply_url.setProperty("class", "btn-success")
        btn_apply_url.setMinimumHeight(30)
        btn_apply_url.clicked.connect(self.on_apply_direct_url)
        form.addRow("", btn_apply_url)
        root.addWidget(gb_new)

        self.lbl_hist = QLabel("")
        self.lbl_hist.setWordWrap(True)
        self.lbl_hist.setStyleSheet("color: #94a3b8; font-size: 11px;")
        root.addWidget(self.lbl_hist)

        bot = QHBoxLayout()
        if self.account.get("youtube_channel_id"):
            btn_unassign = QPushButton("📦 Gỡ Kênh & Đưa Về Kho Dự Phòng")
            btn_unassign.clicked.connect(self.on_unassign)
            bot.addWidget(btn_unassign)
        bot.addStretch()
        btn_close = QPushButton("Đóng")
        btn_close.setMinimumWidth(85)
        btn_close.clicked.connect(self.reject)
        bot.addWidget(btn_close)
        root.addLayout(bot)

    def _on_url_changed(self, text: str):
        u = (text or "").strip()
        if u and u != self._last_probed_url and ("youtube.com" in u.lower() or "youtu.be" in u.lower() or u.startswith(("@", "UC"))):
            self._yt_timer.start(500)

    def probe_youtube(self, silent: bool = False):
        u = self.txt_url.text().strip()
        if not u:
            return
        if self._yt_worker is not None:
            try:
                if self._yt_worker.isRunning():
                    return
            except RuntimeError:
                self._yt_worker = None
        self._last_probed_url = u
        self.btn_read_yt.setEnabled(False)
        self.lbl_yt_probe.setText("⏳ <i>Đang tự động đọc thông tin YouTube...</i>")
        w = _YtProbeWorker(u, silent=silent, parent=self)
        self._yt_worker = w
        w.done_sig.connect(self._on_probe_done)
        w.finished.connect(lambda _w=w: setattr(self, "_yt_worker", None) if getattr(self, "_yt_worker", None) is _w else None)
        w.finished.connect(w.deleteLater)
        w.start()

    def closeEvent(self, event):
        w = getattr(self, "_yt_worker", None)
        if w is not None:
            try:
                if w.isRunning():
                    w.wait(2000)
            except RuntimeError:
                pass
        super().closeEvent(event)

    def _on_probe_done(self, ok: bool, _orig: str, data: dict, _av_bytes: bytes, err: str, _silent: bool):
        self.btn_read_yt.setEnabled(True)
        if not ok:
            self.lbl_yt_probe.setText(f"⚠️ Chưa đọc tự động ({str(err)[:45]}) — vẫn bấm Lưu được")
            self.lbl_yt_probe.setStyleSheet("color: #f59e0b; font-size: 11px;")
            return
        nm = data.get("name") or ""
        cid = data.get("channel_id") or ""
        if nm:
            self.txt_name.setText(nm)
        ex = db_manager.find_youtube_channel_by_url_or_uc(data.get("channel_url") or "", cid)
        dup_note = ""
        if ex:
            full = [c for c in db_manager.list_youtube_channels() if int(c["id"]) == int(ex["id"])]
            ass = (full[0].get("assigned_notes") if full else "") or ""
            dup_note = f" | ⚠️ Đang chạy ở: {ass}" if ass else " | ℹ️ Đã có trong Kho"
        self.lbl_yt_probe.setText(f"✅ <b>{nm}</b> ({cid or 'OK'}){dup_note}")
        self.lbl_yt_probe.setStyleSheet("color: #10b981; font-size: 11px;")

    def load_reserve_and_history(self):
        hist = db_manager.get_account_channel_history(self.account_id)
        used_yt_ids = {int(h["youtube_channel_id"]) for h in hist}
        if hist:
            names = [f"{'🟢 ' if h['is_active'] else '❌ '}{h['channel_name']}" for h in hist[:5]]
            self.lbl_hist.setText("📜 <b>Lịch sử kênh của nick này:</b> " + " ➔ ".join(reversed(names)))
        else:
            self.lbl_hist.setText("📜 Nick này chưa từng đổi kênh YouTube lần nào.")

        pref = (
            self.account.get("group_country_code")
            or self.account.get("country_code")
            or extract_country_from_note(self.note_label, "US")
        ).upper()
        max_cycles = int(load_app_settings().get("max_channel_cycles", 3) or 3)
        res_list = [
            ch for ch in db_manager.list_youtube_channels(pool_status="reserve")
            if int(ch["id"]) not in used_yt_ids
            and not ch.get("is_exhausted")
            and int(ch.get("cycle_count") or 0) < max_cycles
            and int(ch.get("active_accounts_count") or 0) == 0
        ]
        res_list.sort(
            key=lambda r: (
                0 if str(r.get("country_code") or "").upper() == pref else 1,
                int(r.get("cycle_count") or 0),
            )
        )
        self.cbo_reserve.clear()
        if not res_list:
            self.cbo_reserve.addItem("⚠️ Kho dự phòng chưa có kênh sạch phù hợp", None)
        else:
            for ch in res_list:
                cc = (ch.get("country_code") or "US").upper()
                star = "★ " if cc == pref else ""
                cyc = int(ch.get("cycle_count") or 0)
                niche = str(ch.get("ai_niche") or "").strip()
                niche_tag = f" • {niche}" if niche else ""
                label = f"{star}[{cc}] {ch['name']} ({cyc}/{max_cycles}){niche_tag}"
                av_p = str(ch.get("avatar_path") or "").strip()
                pix = get_rounded_avatar_pixmap(av_p, 26)
                if pix is not None and not pix.isNull():
                    self.cbo_reserve.addItem(QIcon(pix), label, int(ch["id"]))
                else:
                    self.cbo_reserve.addItem(label, int(ch["id"]))

    def on_pick_combo_reserve(self):
        yt_id = self.cbo_reserve.currentData()
        if not yt_id:
            QMessageBox.information(self, "Kho dự phòng", "Chưa có kênh dự phòng khả dụng để chọn.")
            return
        try:
            assigned = db_manager.assign_youtube_channel_to_account(self.account_id, int(yt_id), reason="reserve_swap")
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Chưa đổi được nguồn YouTube", str(exc))
            return
        if assigned:
            self.changed = True
            self.accept()

    def on_apply_direct_url(self):
        raw_url = self.txt_url.text().strip()
        if not raw_url:
            QMessageBox.warning(self, "Thiếu link", "Vui lòng dán 1 link Kênh YouTube mới!")
            return
        try:
            res = db_manager.assign_new_youtube_url_to_account(
                account_id=self.account_id,
                raw_youtube_url=raw_url,
                name=self.txt_name.text().strip(),
                country_code=self.cbo_country.currentData() or "US",
                filter_mode="ONLY_LONG",
                default_hashtags=self.txt_tags.text().strip(),
                reason="low_views_swap",
            )
            if res.get("success"):
                if res.get("youtube_channel_id"):
                    try:
                        from core.ai_niche_analyzer import trigger_auto_analyze_youtube_source
                        trigger_auto_analyze_youtube_source(int(res["youtube_channel_id"]))
                    except Exception:
                        pass
                self.changed = True
                self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi gán link", str(exc))

    def on_auto_swap_reserve(self):
        try:
            res = db_manager.swap_account_to_reserve_channel(self.account_id, reason="auto_reserve_swap")
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Chưa đổi được nguồn YouTube", str(exc))
            return
        if res.get("success"):
            QMessageBox.information(self, "Đã đổi kênh", res["message"])
            self.changed = True
            self.accept()
        else:
            QMessageBox.warning(self, "Kho dự phòng trống", res.get("message") or "Không tìm thấy kênh phù hợp.")

    def on_unassign(self):
        db_manager.assign_youtube_channel_to_account(self.account_id, None, reason="move_to_backup")
        db_manager.update_tiktok_account(self.account_id, status="reserve")
        self.changed = True
        self.accept()
