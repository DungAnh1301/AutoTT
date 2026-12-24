# -*- coding: utf-8 -*-
"""
QPainter Custom Table Delegates for AutoTT (`ui/table_delegates.py`) — Inspired by Tool_up_xao:
- Vẽ Avatar kênh YouTube bo góc mềm mượt (có cache RAM + tự động tải bù ngầm cho các kênh cũ chưa có ảnh!).
- Vẽ Pill Badge sắc nét cho Quốc gia (`US`, `BL`, `DE`...), Chế độ lọc (`★ Ưu tiên Dài`, `▶ Chỉ Video Dài`...),
  Trạng thái (`● Sẵn sàng`, `● Đang chạy`...) — loại bỏ 100% lỗi chữ cờ `us US` xấu xí trên Windows!
"""

from __future__ import annotations

import os
import re
import threading
from typing import Dict, Optional, Set, Tuple

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidgetItem


def natural_sort_key(text: str):
    """Tách chuỗi & số để sắp xếp tự nhiên (VD: US-500-2 < US-500-10)."""
    parts = re.split(r"(\d+)", str(text or "").strip().lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p != "")


class SortableTableItem(QTableWidgetItem):
    """QTableWidgetItem hỗ trợ sắp xếp theo số/natural-sort/cột vẽ bằng Delegate."""

    def __init__(self, text: str = "", sort_key=None):
        super().__init__(text)
        self._sort_key = sort_key

    def __lt__(self, other):
        if isinstance(other, SortableTableItem) and self._sort_key is not None and other._sort_key is not None:
            try:
                return self._sort_key < other._sort_key
            except TypeError:
                return str(self._sort_key) < str(other._sort_key)
        return super().__lt__(other)

from core.source_service import download_channel_avatar, fast_probe_youtube_channel, strip_broken_win_flags
from data.db_manager import db_manager


FILTER_BADGE_MAP: Dict[str, Tuple[str, str, str, str]] = {
    "PRIORITY_LONG": ("▶ Video Dài", "#0c2538", "#0284c7", "#38bdf8"),
    "ONLY_LONG":     ("▶ Video Dài", "#0c2538", "#0284c7", "#38bdf8"),
    "ONLY_SHORT":    ("⚡ Shorts", "#2e1f0a", "#d97706", "#fbbf24"),
    "ALL":           ("▶ Video Dài", "#0c2538", "#0284c7", "#38bdf8"),
}

COUNTRY_PALETTES: Dict[str, Tuple[str, str, str]] = {
    "US": ("#0c2438", "#0284c7", "#38bdf8"),
    "BL": ("#2b1222", "#e11d48", "#fb7185"),
    "PL": ("#2b1222", "#e11d48", "#fb7185"),
    "DE": ("#29200a", "#d97706", "#fbbf24"),
    "JP": ("#28142c", "#a855f7", "#d8b4fe"),
    "KR": ("#0e2433", "#06b6d4", "#67e8f9"),
    "UK": ("#171c36", "#6366f1", "#a5b4fc"),
    "GB": ("#171c36", "#6366f1", "#a5b4fc"),
    "VN": ("#2d1016", "#ef4444", "#fca5a5"),
    "SG": ("#0a2b22", "#10b981", "#6ee7b7"),
}


class _AvatarBgFetcher(QObject):
    avatar_ready = Signal(int, str)

    def __init__(self):
        super().__init__()
        self._inflight: Set[int] = set()
        self._lock = threading.Lock()

    def request_if_needed(self, ch_id: int, avatar_url: str = "", channel_url: str = ""):
        if not ch_id:
            return
        with self._lock:
            if ch_id in self._inflight:
                return
            self._inflight.add(ch_id)

        def _worker():
            try:
                u = (avatar_url or "").strip()
                if not u and channel_url:
                    info = fast_probe_youtube_channel(channel_url)
                    u = info.get("avatar_url") or ""
                if u:
                    saved = download_channel_avatar(u, ch_id)
                    if saved and os.path.isfile(saved):
                        db_manager.update_youtube_channel(ch_id, avatar_url=u, avatar_path=saved)
                        self.avatar_ready.emit(ch_id, saved)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._inflight.discard(ch_id)

        threading.Thread(target=_worker, daemon=True).start()


avatar_bg_fetcher = _AvatarBgFetcher()
_PIXMAP_CACHE: Dict[Tuple[str, int], QPixmap] = {}


def get_rounded_avatar_pixmap(path: str, size: int = 30) -> Optional[QPixmap]:
    if not path:
        return None
    key = (path, size)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached if not cached.isNull() else None
    if not os.path.isfile(path):
        return None
    pix = QPixmap(path)
    if pix.isNull():
        _PIXMAP_CACHE[key] = QPixmap()
        return None
    scaled = pix.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    ox = max(0, (scaled.width() - size) // 2)
    oy = max(0, (scaled.height() - size) // 2)
    cropped = scaled.copy(ox, oy, size, size)
    _PIXMAP_CACHE[key] = cropped
    return cropped


def draw_avatar_box(painter: QPainter, rect: QRectF, pix: Optional[QPixmap], fallback_name: str, radius: float = 8.0):
    if pix is not None:
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(clip)
        painter.drawPixmap(int(rect.x()), int(rect.y()), pix)
        painter.restore()
        painter.setPen(QPen(QColor("#22d3ee"), 1.1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)
        return

    # Monogram đẹp mắt khi đang tải hoặc chưa có ảnh
    clean = (fallback_name or "YT").strip()
    parts = [w[0].upper() for w in clean.split() if w and w[0].isalnum()]
    initials = "".join(parts[:2]) if parts else "YT"
    hue_palette = [("#0f2b3c", "#38bdf8"), ("#0c2e24", "#34d399"), ("#2b1628", "#f472b6"), ("#271f0d", "#fbbf24")]
    bg_hex, fg_hex = hue_palette[sum(ord(c) for c in clean) % len(hue_palette)]

    painter.setPen(QPen(QColor(fg_hex), 1.0))
    painter.setBrush(QColor(bg_hex))
    painter.drawRoundedRect(rect, radius, radius)
    f = QFont("Segoe UI", 9, QFont.Bold)
    painter.setFont(f)
    painter.setPen(QColor(fg_hex))
    painter.drawText(rect, Qt.AlignCenter, initials)


def draw_pill(
    painter: QPainter,
    cell_rect: QRect,
    text: str,
    bg_hex: str,
    border_hex: str,
    fg_hex: str,
    font: QFont,
    min_w: int = 38,
    pad_x: int = 9,
    height: int = 21,
):
    fm = QFontMetrics(font)
    tw = max(min_w, min(cell_rect.width() - 8, fm.horizontalAdvance(text) + pad_x * 2))
    th = min(height, cell_rect.height() - 6)
    px = cell_rect.x() + (cell_rect.width() - tw) / 2.0
    py = cell_rect.y() + (cell_rect.height() - th) / 2.0
    pr = QRectF(px, py, tw, th)

    painter.setPen(QPen(QColor(border_hex), 1.0))
    painter.setBrush(QColor(bg_hex))
    painter.drawRoundedRect(pr, th / 2.0, th / 2.0)
    painter.setFont(font)
    painter.setPen(QColor(fg_hex))
    elided = fm.elidedText(text, Qt.ElideRight, int(tw - 8))
    painter.drawText(pr, Qt.AlignCenter, elided)


class YouTubeChannelsDelegate(QStyledItemDelegate):
    """Vẽ bảng Kho Kênh YouTube chuẩn Studio: Avatar bo tròn + Pill Quốc gia + Typography sắc nét."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.f_name = QFont("Segoe UI Semibold", 10)
        self.f_name.setBold(True)
        self.f_uc = QFont("Consolas", 9)
        self.f_pill = QFont("Segoe UI", 8, QFont.Bold)
        self.f_num = QFont("Segoe UI Semibold", 9, QFont.Bold)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        row_item = index.model().index(index.row(), 0)
        ch = row_item.data(Qt.UserRole)
        if not isinstance(ch, dict):
            return

        col = index.column()
        rect = option.rect
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        if col == 0:
            sz = 30
            ax = rect.x() + (rect.width() - sz) / 2.0
            ay = rect.y() + (rect.height() - sz) / 2.0
            av_path = str(ch.get("avatar_path") or "").strip()
            pix = get_rounded_avatar_pixmap(av_path, sz)
            if pix is None and ch.get("id"):
                avatar_bg_fetcher.request_if_needed(
                    int(ch["id"]),
                    str(ch.get("avatar_url") or ""),
                    str(ch.get("channel_url") or ""),
                )
            draw_avatar_box(painter, QRectF(ax, ay, sz, sz), pix, str(ch.get("name") or "YT"), radius=8.0)

        elif col == 1:
            cc = str(ch.get("country_code") or "US").upper()
            bg, bd, fg = COUNTRY_PALETTES.get(cc, ("#12202e", "#3b82f6", "#93c5fd"))
            draw_pill(painter, rect, cc, bg, bd, fg, self.f_pill, min_w=36, pad_x=8)

        elif col == 2:
            nm = strip_broken_win_flags(ch.get("name") or "—") or "—"
            ai_niche = str(ch.get("ai_niche") or "").strip()
            ai_kw = str(ch.get("ai_keywords") or "").strip()
            kw_line = f"{ai_niche} • {ai_kw}" if (ai_niche and ai_kw) else (ai_kw or ai_niche)
            tw = max(20, rect.width() - 16)
            if kw_line:
                painter.setFont(self.f_name)
                painter.setPen(QColor("#f8fafc"))
                elided = QFontMetrics(self.f_name).elidedText(nm, Qt.ElideRight, tw)
                painter.drawText(QRect(rect.x() + 8, rect.y() + 3, tw, 18), Qt.AlignLeft | Qt.AlignVCenter, elided)

                f_kw = QFont("Segoe UI", 8)
                painter.setFont(f_kw)
                painter.setPen(QColor("#34d399"))
                elided_kw = QFontMetrics(f_kw).elidedText(f"🔑 {kw_line}", Qt.ElideRight, tw)
                painter.drawText(QRect(rect.x() + 8, rect.y() + 21, tw, 15), Qt.AlignLeft | Qt.AlignVCenter, elided_kw)
            else:
                painter.setFont(self.f_name)
                painter.setPen(QColor("#f8fafc"))
                elided = QFontMetrics(self.f_name).elidedText(nm, Qt.ElideRight, tw)
                painter.drawText(QRect(rect.x() + 8, rect.y(), tw, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, elided)

        elif col == 3:
            uc_txt = str(ch.get("channel_id") or ch.get("handle") or ch.get("channel_url") or "").strip()
            painter.setFont(self.f_uc)
            painter.setPen(QColor("#38bdf8"))
            tw = max(20, rect.width() - 14)
            elided = QFontMetrics(self.f_uc).elidedText(uc_txt, Qt.ElideRight, tw)
            painter.drawText(QRect(rect.x() + 7, rect.y(), tw, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, elided)

        elif col == 4:
            assigned = str(ch.get("assigned_notes") or "").strip()
            if assigned:
                draw_pill(painter, rect, f"● {assigned}", "#082c22", "#10b981", "#34d399", self.f_pill, min_w=64)
            else:
                draw_pill(painter, rect, "Dự phòng", "#131c26", "#2c3e50", "#94a3b8", self.f_pill, min_w=64)

        elif col == 5:
            fmode = str(ch.get("filter_mode") or "ONLY_LONG").upper()
            lbl, bg, bd, fg = FILTER_BADGE_MAP.get(fmode, (fmode, "#16202c", "#334155", "#cbd5e1"))
            draw_pill(painter, rect, lbl, bg, bd, fg, self.f_pill, min_w=86)

        elif col == 6:
            used_c = int(ch.get("used_videos_count") or 0)
            cache_c = int(ch.get("cached_valid_count") or 0)
            painter.setFont(self.f_num)
            painter.setPen(QColor("#e2e8f0" if (used_c or cache_c) else "#64748b"))
            painter.drawText(rect, Qt.AlignCenter, f"{used_c} / {cache_c}")

        elif col == 7:
            cyc = int(ch.get("cycle_count") or 0)
            max_c = int(index.data(Qt.UserRole + 2) or 3)
            if cyc >= max_c:
                draw_pill(painter, rect, f"{cyc} / {max_c}", "#3b0d19", "#f43f5e", "#fda4af", self.f_pill, min_w=44)
            else:
                draw_pill(painter, rect, f"{cyc} / {max_c}", "#111b26", "#293b4d", "#cbd5e1", self.f_pill, min_w=44)

        elif col == 8:
            if ch.get("is_exhausted"):
                draw_pill(painter, rect, "! Cạn bài", "#3b0d19", "#f43f5e", "#fda4af", self.f_pill, min_w=76)
            else:
                draw_pill(painter, rect, "● Sẵn sàng", "#072b21", "#10b981", "#34d399", self.f_pill, min_w=76)

        painter.restore()


class AccountsStyledDelegate(QStyledItemDelegate):
    """Vẽ bảng Nick TikTok chuẩn Tool_up_xao: Checkbox nét + Avatar Kênh YouTube + Pill trạng thái."""

    def __init__(self, is_operating: bool = True, parent=None):
        super().__init__(parent)
        self.is_operating = is_operating
        self.f_bold = QFont("Segoe UI Semibold", 9, QFont.Bold)
        self.f_sub = QFont("Segoe UI", 8)
        self.f_pill = QFont("Segoe UI", 8, QFont.Bold)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        col = index.column()
        if col not in (0, 2, 4, 10, 11, 12):
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        row_item = index.model().index(index.row(), 0)
        acc = row_item.data(Qt.UserRole)
        if not isinstance(acc, dict):
            return

        rect = option.rect
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        if col == 0:
            cs_val = row_item.data(Qt.CheckStateRole)
            checked = (cs_val == Qt.Checked) or (cs_val == 2)
            sz = 15
            bx = rect.x() + (rect.width() - sz) / 2.0
            by = rect.y() + (rect.height() - sz) / 2.0
            box = QRectF(bx, by, sz, sz)
            if checked:
                painter.setPen(QPen(QColor("#10b981"), 1.4))
                painter.setBrush(QColor("#059669"))
                painter.drawRoundedRect(box, 3.5, 3.5)
                pen_chk = QPen(QColor("#ffffff"), 1.9)
                pen_chk.setCapStyle(Qt.RoundCap)
                pen_chk.setJoinStyle(Qt.RoundJoin)
                painter.setPen(pen_chk)
                painter.drawLine(QPoint(int(bx + 3.5), int(by + 7.8)), QPoint(int(bx + 6.5), int(by + 10.8)))
                painter.drawLine(QPoint(int(bx + 6.5), int(by + 10.8)), QPoint(int(bx + 11.8), int(by + 4.5)))
            else:
                painter.setPen(QPen(QColor("#3b5168"), 1.2))
                painter.setBrush(QColor("#0a1017"))
                painter.drawRoundedRect(box, 3.5, 3.5)

        elif col == 2:
            pinned = str(acc.get("pinned_vpn_slug") or "").strip()
            cc = str(acc.get("group_country_code") or acc.get("country_code") or "US").upper()
            if pinned:
                draw_pill(painter, rect, pinned, "#082c22", "#10b981", "#34d399", self.f_pill, min_w=42)
            else:
                bg, bd, fg = COUNTRY_PALETTES.get(cc, ("#12202e", "#3b82f6", "#93c5fd"))
                draw_pill(painter, rect, cc, bg, bd, fg, self.f_pill, min_w=36)

        elif col == 4:
            if self.is_operating:
                sz = 28
                ax = rect.x() + 7
                ay = rect.y() + (rect.height() - sz) / 2.0
                av_p = str(acc.get("group_avatar_path") or "").strip()
                pix = get_rounded_avatar_pixmap(av_p, sz)
                yt_id = acc.get("youtube_channel_id")
                if pix is None and yt_id:
                    avatar_bg_fetcher.request_if_needed(
                        int(yt_id),
                        str(acc.get("group_avatar_url") or ""),
                        str(acc.get("youtube_channel_url") or ""),
                    )
                yt_name = strip_broken_win_flags(acc.get("source_group_name") or "Chưa rõ") or "Chưa rõ"
                draw_avatar_box(painter, QRectF(ax, ay, sz, sz), pix, yt_name, radius=7.0)

                tx = int(ax + sz + 8)
                tw = max(20, rect.right() - tx - 6)
                cc = str(acc.get("group_country_code") or acc.get("country_code") or "US").upper()
                exh = bool(acc.get("youtube_is_exhausted"))

                painter.setFont(self.f_bold)
                painter.setPen(QColor("#fda4af" if exh else "#f8fafc"))
                disp_nm = f"{yt_name} [Cạn]" if exh else yt_name
                elided = QFontMetrics(self.f_bold).elidedText(disp_nm, Qt.ElideRight, tw)
                painter.drawText(QRect(tx, rect.y() + 3, tw, 17), Qt.AlignLeft | Qt.AlignVCenter, elided)

                painter.setFont(self.f_sub)
                ai_sugg = str(acc.get("ai_key_suggestions") or "").strip()
                ai_fit = str(acc.get("ai_content_fit") or "").strip()
                yt_niche = str(acc.get("youtube_ai_niche") or "").strip()
                if ai_sugg or ai_fit:
                    hint_raw = (ai_sugg or ai_fit).replace("\n", ", ")
                    hint_txt = QFontMetrics(self.f_sub).elidedText(f"💡 Gợi ý: {hint_raw}", Qt.ElideRight, tw)
                    painter.setPen(QColor("#fbbf24"))
                    painter.drawText(QRect(tx, rect.y() + 20, tw, 14), Qt.AlignLeft | Qt.AlignVCenter, hint_txt)
                elif yt_niche:
                    sub_txt = QFontMetrics(self.f_sub).elidedText(f"[{cc}] • 🔑 {yt_niche}", Qt.ElideRight, tw)
                    painter.setPen(QColor("#34d399"))
                    painter.drawText(QRect(tx, rect.y() + 20, tw, 14), Qt.AlignLeft | Qt.AlignVCenter, sub_txt)
                else:
                    painter.setPen(QColor("#38bdf8"))
                    sub_id = str(acc.get("youtube_uc_id") or "").strip()
                    sub_txt = f"[{cc}] • {sub_id[:16]}..." if len(sub_id) > 16 else (f"[{cc}] • {sub_id}" if sub_id else f"[{cc}]")
                    painter.drawText(QRect(tx, rect.y() + 20, tw, 14), Qt.AlignLeft | Qt.AlignVCenter, sub_txt)
            else:
                last_yt = str(acc.get("last_source_group_name") or "").strip()
                txt = f"Kênh cũ: {last_yt}" if last_yt else "Chưa gắn kênh YouTube"
                ai_sugg = str(acc.get("ai_key_suggestions") or acc.get("ai_content_fit") or "").strip()
                tw = max(20, rect.width() - 12)
                if ai_sugg:
                    painter.setFont(self.f_sub)
                    painter.setPen(QColor("#94a3b8"))
                    painter.drawText(QRect(rect.x() + 8, rect.y() + 3, tw, 16), Qt.AlignLeft | Qt.AlignVCenter, QFontMetrics(self.f_sub).elidedText(txt, Qt.ElideRight, tw))
                    painter.setPen(QColor("#fbbf24"))
                    hint_txt = QFontMetrics(self.f_sub).elidedText(f"💡 Gợi ý: {ai_sugg.replace(chr(10), ', ')}", Qt.ElideRight, tw)
                    painter.drawText(QRect(rect.x() + 8, rect.y() + 19, tw, 15), Qt.AlignLeft | Qt.AlignVCenter, hint_txt)
                else:
                    painter.setFont(self.f_sub)
                    painter.setPen(QColor("#64748b"))
                    painter.drawText(QRect(rect.x() + 8, rect.y(), tw, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, txt)

        elif col == 10:
            st = str(acc.get("status") or "running").lower()
            fl = int(acc.get("followers") or 0)
            if self.is_operating:
                if st == "graduated" or (fl >= 10000 and st != "paused"):
                    draw_pill(painter, rect, "★ 10K+", "#251238", "#a855f7", "#d8b4fe", self.f_pill, min_w=54)
                elif st == "paused":
                    draw_pill(painter, rect, "❚❚ Nghỉ", "#2c1e08", "#f59e0b", "#fcd34d", self.f_pill, min_w=54)
                else:
                    draw_pill(painter, rect, "● Chạy", "#072b21", "#10b981", "#34d399", self.f_pill, min_w=54)
            else:
                if st == "soaking":
                    draw_pill(painter, rect, "Ngâm 0V", "#0c2438", "#0284c7", "#38bdf8", self.f_pill, min_w=58)
                else:
                    draw_pill(painter, rect, "Dự phòng", "#131c26", "#2c3e50", "#94a3b8", self.f_pill, min_w=58)

        elif col == 11:
            lbl = "↻ Đổi" if self.is_operating else "+ Gắn"
            draw_pill(painter, rect, lbl, "#0d2235", "#0284c7", "#38bdf8", self.f_pill, min_w=48)

        elif col == 12:
            draw_pill(painter, rect, "↗ GPM", "#122620", "#059669", "#34d399", self.f_pill, min_w=46)

        painter.restore()
