# -*- coding: utf-8 -*-
"""
Virtualized Model + QPainter ItemDelegate for TabUpload Queue Table.
Replaces per-row QWidgets (Source Avatar widget, Link QPushButton, Open Folder QPushButton + QGraphicsOpacityEffect)
with pure QPainter rendering (0 child QWidgets, <0.5ms page render, <0.05ms live Part update).
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
)

import core.source_service as source_service


def _upload_vpn_info(item: Dict[str, Any], is_done: bool) -> Tuple[str, str, str]:
    dim = "#475569"
    p_vpn = (item.get("pinned_vpn_slug") or "").strip().lower()
    l_vpn = (item.get("last_vpn_slug") or "").strip().lower()
    if p_vpn and l_vpn and l_vpn != p_vpn:
        return (
            f"⚡ {l_vpn}",
            dim if is_done else "#f59e0b",
            f"Ca trước tạm nhảy: {l_vpn}\nCụm gốc cố định: {p_vpn} (Ca tới tự về gốc)",
        )
    if p_vpn:
        return (
            p_vpn,
            dim if is_done else ("#10b981" if l_vpn == p_vpn else "#38bdf8"),
            f"🔒 Cụm VPN cố định: {p_vpn}",
        )
    if l_vpn:
        return l_vpn, dim if is_done else "#94a3b8", f"Lần gần nhất dùng: {l_vpn}"
    return "Tự gán", dim if is_done else "#64748b", "Lần đăng đầu tiên sẽ tự chia đều thành phố & khóa cố định"


def _upload_part_info(item: Dict[str, Any]) -> Tuple[str, str, str]:
    is_done = bool(item.get("done"))
    is_active = bool(item.get("in_progress") and not is_done)
    is_photo_item = str(item.get("post_type") or "video").lower() == "photo"
    so_p = int(item.get("so_part", 0) or 0)
    cur_p = int(item.get("current_part", 0) or 0)
    sav_p = int(item.get("saved_parts", 0) or 0)

    if is_done:
        base_txt = f"{so_p}/{so_p}" if so_p else "✓"
    elif item.get("waiting_render") and so_p == 0:
        base_txt = "—"
    elif is_active and cur_p > 0:
        base_txt = f"{cur_p}/{max(cur_p, so_p)}"
    elif sav_p > 0:
        base_txt = f"{sav_p}/{so_p}"
    else:
        base_txt = f"{so_p} ảnh" if is_photo_item else str(so_p)

    part_txt = f"🖼️ {base_txt}" if is_photo_item else base_txt
    if is_done:
        fg = "#475569"
    elif item.get("waiting_render") and so_p == 0:
        fg = "#64748b"
    elif is_active and cur_p > 0:
        fg = "#38bdf8"
    elif sav_p > 0:
        fg = "#fbbf24"
    else:
        fg = "#2dd4bf" if is_photo_item else "#f8fafc"

    tip = ""
    if sav_p > 0 and not is_done:
        tip = f"Đã lưu tiến độ {sav_p}/{so_p} {'ảnh' if is_photo_item else 'Part'} (sẽ bỏ qua {sav_p} mục đầu khi đăng tiếp)"
    elif is_photo_item:
        tip = f"Chế độ 2: {so_p} ảnh Thumbnail nét gốc + Nhạc Chung"
    return part_txt, fg, tip


def _upload_status_info(item: Dict[str, Any]) -> Tuple[str, str, bool, str]:
    is_done = bool(item.get("done"))
    is_active = bool(item.get("in_progress") and not is_done)
    so_p = int(item.get("so_part", 0) or 0)
    cur_p = int(item.get("current_part", 0) or 0)
    sav_p = int(item.get("saved_parts", 0) or 0)
    retries_cnt = int(item.get("upload_retries", 0) or 0)

    tip = ""
    if is_done:
        short_d = item.get("done_short_dur") or ""
        txt = f"✅ Xong ({short_d})" if short_d else "✅ Đã xong"
        col = "#4b7a6b"
        tip = f"Đã đăng hoàn tất lúc {item.get('done_at', '')} — Thời gian: {item.get('done_duration', '')}\nĐã tự động dọn video .mp4 giải phóng ổ cứng."
    elif is_active:
        s_idx = item.get("slot_idx", 1)
        txt = f"⚡ Ô {s_idx} • P{cur_p}/{max(cur_p, so_p)}" if cur_p > 0 else f"⚡ Ô {s_idx} Đang đăng"
        col = "#38bdf8"
        tip = f"Đang đăng trực tiếp trên Ô {s_idx}"
    elif item.get("is_rendering"):
        prog = item.get("render_progress") or ""
        txt, col = (f"🎬 Đang xào ({prog})" if prog else "🎬 Đang xào..."), "#c084fc"
    elif item.get("waiting_render"):
        txt, col = "🕒 Chờ xào", "#94a3b8"
        tip = "Đang nằm trong danh sách lô — chờ Luồng Xào xử lý lần lượt rồi tự động chuyển sang đăng."
    elif item.get("need_login"):
        txt, col = "⚠️ Cần Login", "#f59e0b"
        tip = "TikTok bắt đăng nhập lại! Chuột phải chọn 'Hồi sinh' sau khi login xong."
    elif item.get("gpm_missing"):
        txt, col = "⚠️ Mất GPM", "#fb923c"
        tip = "Không tìm thấy profile trên GPM Login! Kiểm tra tên GPM rồi chuột phải Hồi sinh."
    elif item.get("error_skipped"):
        txt, col = "❌ Lỗi (Treo)", "#ef4444"
        tip = f"Lý do treo: {item.get('error_reason') or 'Thử 3 lần không đạt'}\nVideo vẫn còn nguyên. Chuột phải chọn 'Thử lại lô lỗi'."
    elif retries_cnt > 0:
        txt, col = f"🔄 Thử lại ({retries_cnt + 1}/3)", "#c084fc"
        tip = f"Đã thử {retries_cnt}/3 lượt — chờ đổi IP VPN mới để đăng tiếp các Part còn lại."
    elif sav_p > 0:
        txt, col = f"⏳ Chờ ({sav_p}/{so_p}p)", "#fbbf24"
        tip = f"Đã đăng trước {sav_p}/{so_p} Part — sẽ đăng nốt từ Part {sav_p + 1}."
    else:
        txt, col = "⏳ Chờ đăng", "#94a3b8"

    is_bold = bool(is_active or item.get("need_login") or item.get("gpm_missing") or item.get("error_skipped"))
    return txt, col, is_bold, tip


class UploadQueueTableModel(QAbstractTableModel):
    """Pure in-memory model for the upload queue."""

    HEADERS = ["Mã GPM", "Mã VPN", "Nguồn", "Link TikTok", "Follow", "View 30D", "Part", "Trạng Thái", "Mở", "View 7D"]
    ROLE_ITEM_DICT = Qt.UserRole + 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: List[Dict[str, Any]] = []
        self._font_bold = QFont()
        self._font_bold.setBold(True)
        self._font_strike = QFont()
        self._font_strike.setStrikeOut(True)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole) -> Any:
        if orientation == Qt.Horizontal and role == Qt.DisplayRole and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None

    def set_items(self, items: List[Dict[str, Any]]):
        self.beginResetModel()
        self._rows = list(items)
        self.endResetModel()

    def item_at(self, row: int) -> Optional[Dict[str, Any]]:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def notify_row_changed(self, row: int):
        if 0 <= row < len(self._rows):
            self.dataChanged.emit(self.index(row, 0), self.index(row, len(self.HEADERS) - 1))

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if not (0 <= row < len(self._rows)):
            return None
        item = self._rows[row]
        if role == self.ROLE_ITEM_DICT:
            return item

        is_done = bool(item.get("done"))
        is_active = bool(item.get("in_progress") and not is_done)

        if role == Qt.BackgroundRole:
            if is_done:
                return QColor("#0d101b")
            if is_active:
                return QColor("#0d2238")
            return None

        if col == 0:
            if role == Qt.DisplayRole:
                return item.get("name", "-")
            if role == Qt.ForegroundRole:
                return QColor("#475569" if is_done else ("#38bdf8" if is_active else "#f8fafc"))
            if role == Qt.FontRole:
                return self._font_strike if is_done else (self._font_bold if is_active else None)
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            return None

        if col == 1:
            txt, fg, tip = _upload_vpn_info(item, is_done)
            if role == Qt.DisplayRole:
                return txt
            if role == Qt.ForegroundRole:
                return QColor(fg)
            if role == Qt.ToolTipRole:
                return tip
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            return None

        if col == 2:
            src_title = item.get("source_name") or "-"
            is_photo_item = str(item.get("post_type") or "video").lower() == "photo"
            if role == Qt.DisplayRole:
                return f"🖼️ {src_title}" if is_photo_item else src_title
            if role == Qt.ToolTipRole:
                country = (item.get("country_code") or "VN").strip().upper()
                flag = source_service.get_country_flag(country)
                sp_name = (item.get("sound_pool_name") or "").strip()
                if is_photo_item:
                    return f"Chế độ 2 • Kho Ảnh: {src_title} ({flag} {country}) + Kho Nhạc: {sp_name or '-'}"
                return f"Nguồn: {src_title} ({flag} {country})"
            return None

        if col == 3:
            tt_url = (item.get("tiktok_url") or "").strip()
            if role == Qt.DisplayRole:
                if tt_url:
                    return tt_url.replace("https://www.", "").replace("https://", "")
                return item.get("title", "-")
            if role == Qt.ForegroundRole:
                if is_done:
                    return QColor("#475569")
                return QColor("#38bdf8" if tt_url else "#cbd5e1")
            if role == Qt.ToolTipRole:
                return f"Mở {tt_url}" if tt_url else item.get("path", "")
            if role == Qt.UserRole:
                return tt_url
            return None

        if col == 4:
            if role == Qt.DisplayRole:
                return f"{int(item.get('followers', 0) or 0):,}"
            if role == Qt.ForegroundRole:
                return QColor("#475569" if is_done else "#e2e8f0")
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            return None

        if col in (5, 9):
            checked = item.get("views_30d_checked_at" if col == 5 else "studio_views_7d_checked_at")
            value = item.get("views_7d" if col == 5 else "studio_views_7d")
            label = self.HEADERS[col]
            if role == Qt.DisplayRole:
                return f"{int(value):,}" if checked and value is not None else "?"
            if role == Qt.ToolTipRole:
                return f"{label} đã kiểm tra lúc {checked.replace('T', ' ')}" if checked else f"Chưa xác minh {label} từ Studio."
            if role == Qt.ForegroundRole:
                return QColor("#475569" if is_done else "#e2e8f0")
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            return None

        if col == 6:
            txt, fg, tip = _upload_part_info(item)
            if role == Qt.DisplayRole:
                return txt
            if role == Qt.ForegroundRole:
                return QColor(fg)
            if role == Qt.ToolTipRole and tip:
                return tip
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            return None

        if col == 7:
            txt, fg, bold, tip = _upload_status_info(item)
            if role == Qt.DisplayRole:
                return txt
            if role == Qt.ForegroundRole:
                return QColor(fg)
            if role == Qt.FontRole and bold:
                return self._font_bold
            if role == Qt.ToolTipRole and tip:
                return tip
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignCenter)
            return None

        if col == 8:
            if role == Qt.DisplayRole:
                return "📁"
            if role == Qt.ToolTipRole:
                if is_done:
                    return "Đã đăng xong & dọn video (Bấm để mở thư mục kho cha)"
                return f"Mở thư mục: {item.get('path', '')}"
            return None

        return None


class UploadQueueDelegate(QStyledItemDelegate):
    """Zero-Widget QPainter Delegate for TabUpload (Col 2 Source Avatar, Col 3 Clickable Link, Col 8 Folder Button)."""

    link_clicked = Signal(str)
    open_folder_clicked = Signal(int)

    def __init__(self, view: QTableView, avatar_cache: Optional[Dict[str, QPixmap]] = None):
        super().__init__(view)
        self._view = view
        self._avatar_cache: Dict[str, QPixmap] = avatar_cache if avatar_cache is not None else {}
        self._hover_row = -1
        self._hover_col = -1
        self._view.viewport().installEventFilter(self)

        self._font_bold = QFont()
        self._font_bold.setPixelSize(12)
        self._font_bold.setBold(True)

        self._font_sub = QFont()
        self._font_sub.setPixelSize(10)

        self._font_link = QFont()
        self._font_link.setPixelSize(12)

        self._font_link_u = QFont()
        self._font_link_u.setPixelSize(12)
        self._font_link_u.setUnderline(True)

        self._font_flag = QFont()
        self._font_flag.setPixelSize(14)

    def eventFilter(self, obj, event):
        try:
            if event.type() == QEvent.Leave and self._view is not None:
                vp = self._view.viewport()
                if obj is vp and self._hover_row != -1:
                    m = self._view.model()
                    old_idx = m.index(self._hover_row, self._hover_col) if m is not None else QModelIndex()
                    self._hover_row, self._hover_col = -1, -1
                    vp.unsetCursor()
                    if old_idx.isValid():
                        vp.update(self._view.visualRect(old_idx))
        except RuntimeError:
            return False
        return super().eventFilter(obj, event)

    @staticmethod
    def _open_btn_rect(cell_rect: QRect) -> QRect:
        w, h = 30, 24
        return QRect(cell_rect.x() + (cell_rect.width() - w) // 2, cell_rect.y() + (cell_rect.height() - h) // 2, w, h)

    def _get_avatar(self, path: str) -> Optional[QPixmap]:
        if not path:
            return None
        cached = self._avatar_cache.get(path)
        if cached is not None:
            return cached if not cached.isNull() else None
        if not os.path.exists(path):
            self._avatar_cache[path] = QPixmap()
            return None
        pix = QPixmap(path)
        if pix.isNull():
            self._avatar_cache[path] = QPixmap()
            return None
        raw = pix.scaled(32, 32, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        ox, oy = max(0, (raw.width() - 32) // 2), max(0, (raw.height() - 32) // 2)
        cropped = raw.copy(ox, oy, 32, 32)
        self._avatar_cache[path] = cropped
        return cropped

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        col = index.column()
        if col not in (2, 3, 8):
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        item = index.data(UploadQueueTableModel.ROLE_ITEM_DICT)
        if not isinstance(item, dict):
            return

        row = index.row()
        rect = option.rect
        is_done = bool(item.get("done"))
        hovered = (row == self._hover_row and col == self._hover_col)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if is_done:
            painter.setOpacity(0.42)

        if col == 2:
            sz = 32
            tx = rect.x() + 7
            ty = rect.y() + (rect.height() - sz) // 2
            tr = QRectF(tx, ty, sz, sz)
            avatar_path = (item.get("source_avatar") or "").strip()
            country = (item.get("country_code") or "VN").strip().upper()
            flag = source_service.get_country_flag(country)
            pix = self._get_avatar(avatar_path)

            if pix is not None:
                clip = QPainterPath()
                clip.addRoundedRect(tr, 5.0, 5.0)
                painter.save()
                painter.setClipPath(clip)
                painter.drawPixmap(int(tx), int(ty), pix)
                painter.restore()
                painter.setPen(QPen(QColor("#334155" if is_done else "#3b82f6"), 1.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(tr, 5.0, 5.0)
            else:
                painter.setPen(QPen(QColor("#334155"), 1.0))
                painter.setBrush(QColor("#1e293b"))
                painter.drawRoundedRect(tr, 5.0, 5.0)
                painter.setFont(self._font_flag)
                painter.setPen(QColor("#f8fafc"))
                painter.drawText(tr, Qt.AlignCenter, flag)

            tl = int(tx + sz + 8)
            tw = max(20, rect.right() - tl - 5)
            src_title = item.get("source_name") or "-"
            is_photo_item = str(item.get("post_type") or "video").lower() == "photo"
            sp_name = (item.get("sound_pool_name") or "").strip()
            title_str = f"🖼️ {src_title}" if is_photo_item else src_title
            sub_str = f"🎵 {sp_name or (flag + ' ' + country)}" if is_photo_item else f"{flag} {country}"

            painter.setFont(self._font_bold)
            painter.setPen(QColor("#f8fafc"))
            elided_t = QFontMetrics(self._font_bold).elidedText(title_str, Qt.ElideRight, tw)
            painter.drawText(QRect(tl, rect.y() + 5, tw, 18), Qt.AlignLeft | Qt.AlignVCenter, elided_t)

            painter.setFont(self._font_sub)
            painter.setPen(QColor("#2dd4bf" if is_photo_item else "#94a3b8"))
            elided_s = QFontMetrics(self._font_sub).elidedText(sub_str, Qt.ElideRight, tw)
            painter.drawText(QRect(tl, rect.y() + 23, tw, 15), Qt.AlignLeft | Qt.AlignVCenter, elided_s)
            painter.restore()
            return

        if col == 3:
            tt_url = (item.get("tiktok_url") or "").strip()
            disp = tt_url.replace("https://www.", "").replace("https://", "") if tt_url else item.get("title", "-")
            text_r = QRect(rect.x() + 7, rect.y(), max(20, rect.width() - 12), rect.height())
            if tt_url:
                f_use = self._font_link_u if hovered else self._font_link
                painter.setFont(f_use)
                painter.setPen(QColor("#7dd3fc" if hovered else "#38bdf8"))
            else:
                painter.setFont(self._font_link)
                painter.setPen(QColor("#cbd5e1"))
            elided = QFontMetrics(painter.font()).elidedText(disp, Qt.ElideRight, text_r.width())
            painter.drawText(text_r, Qt.AlignLeft | Qt.AlignVCenter, elided)
            painter.restore()
            return

        if col == 8:
            btn_r = QRectF(self._open_btn_rect(rect))
            painter.setPen(QPen(QColor("#60a5fa" if hovered else "#334155"), 1.0))
            painter.setBrush(QColor("#334155" if hovered else "#1e293b"))
            painter.drawRoundedRect(btn_r, 5.0, 5.0)
            painter.setFont(self._font_link)
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(btn_r, Qt.AlignCenter, "📁")
            painter.restore()
            return

        painter.restore()

    def editorEvent(self, event: QEvent, model: QAbstractTableModel, option: QStyleOptionViewItem, index: QModelIndex) -> bool:
        etype = event.type()
        col, row = index.column(), index.row()

        if etype == QEvent.MouseMove:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            is_interactive = False
            if col == 3 and bool((index.data(Qt.UserRole) or "").strip()):
                is_interactive = True
            elif col == 8 and self._open_btn_rect(option.rect).contains(pos):
                is_interactive = True

            new_state = (row, col) if is_interactive else (-1, -1)
            if new_state != (self._hover_row, self._hover_col):
                prev_r, prev_c = self._hover_row, self._hover_col
                self._hover_row, self._hover_col = new_state
                if is_interactive:
                    self._view.viewport().setCursor(Qt.PointingHandCursor)
                else:
                    self._view.viewport().unsetCursor()
                if prev_r >= 0 and prev_c >= 0:
                    p_idx = model.index(prev_r, prev_c)
                    if p_idx.isValid():
                        self._view.viewport().update(self._view.visualRect(p_idx))
                self._view.viewport().update(option.rect)
            return False

        if etype in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease) and event.button() == Qt.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if col == 3:
                tt_url = (index.data(Qt.UserRole) or "").strip()
                if tt_url and option.rect.contains(pos):
                    if etype == QEvent.MouseButtonRelease:
                        self.link_clicked.emit(tt_url)
                    return True
            elif col == 8 and self._open_btn_rect(option.rect).contains(pos):
                if etype == QEvent.MouseButtonRelease:
                    self.open_folder_clicked.emit(row)
                return True

        return super().editorEvent(event, model, option, index)
