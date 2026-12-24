# -*- coding: utf-8 -*-
"""
Interactive 9:16 Overlay Position & Color Studio (`ui/dialog_overlay_studio.py`):
- Kéo thả trực tiếp bằng chuột để chỉnh tọa độ Y của Hộp Tiêu Đề (Title) và Hộp Part (part2) trên khung 9:16!
- Chọn tùy ý Màu Nền Hộp, Màu Chữ (với bảng màu nhanh + bảng màu tự do), Cỡ chữ Tiêu đề, Cỡ chữ Part & Zoom khung giữa.
- Tọa độ lưu theo phần trăm chiều cao (0.00..0.95) khớp 100% từng pixel khi FFmpeg render ra 1080x1920!
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


from core.video_renderer import ASPECT_DIMENSIONS, format_part_badge, parse_aspect_dimensions


class _DraggableCanvas916(QWidget):
    """Khung mô phỏng đa tỷ lệ (9:16, 3:4, 4:5, 1:1, 16:9) cho phép kéo thả Title & Part mượt 60 FPS."""

    coords_changed = Signal()

    def __init__(self, state: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.setFixedSize(360, 576)
        self.setMouseTracking(True)
        self.state = state
        self._dragging: Optional[str] = None
        self._drag_offset_y: float = 0.0
        self._drag_start_pos: QPointF = QPointF()
        self._drag_start_sx: float = 160.0
        self._drag_start_sy: float = 160.0
        self._drag_start_vx: float = 0.0
        self._drag_start_vy: float = 0.0
        self._frame_rect = QRectF(18, 0, 324, 576)
        self._vid_rect = QRectF()
        self._header_rect = QRectF()
        self._part_rect = QRectF()

    def _get_video_scales(self):
        dz = float(self.state.get("blur_zoom_val", 1.60) or 1.60) * 100.0
        sx = float(self.state.get("video_scale_x") or 0.0)
        sy = float(self.state.get("video_scale_y") or 0.0)
        return (sx if sx > 0 else dz), (sy if sy > 0 else dz)

    def _compute_rects(self):
        TW, TH = parse_aspect_dimensions(self.state.get("aspect") or "9:16 (1080x1920)")
        max_w, max_h = float(self.width() - 8), float(self.height() - 8)
        scale = min(max_w / float(TW), max_h / float(TH))
        W = float(TW) * scale
        H = float(TH) * scale
        ox = (self.width() - W) / 2.0
        oy = (self.height() - H) / 2.0
        self._frame_rect = QRectF(ox, oy, W, H)

        sx_pct, sy_pct = self._get_video_scales()
        vx_pct = float(self.state.get("video_x_pct") or 0.0)
        vy_pct = float(self.state.get("video_y_pct") or 0.0)
        # Công thức co bóp ngang/dọc + vị trí X/Y chuẩn CapCut khớp 100% FFmpeg!
        fit_s = min(float(TW) / 1920.0, float(TH) / 1080.0)
        vw = 1920.0 * fit_s * (sx_pct / 100.0) * scale
        vh = 1080.0 * fit_s * (sy_pct / 100.0) * scale
        vx = ox + (W - vw) / 2.0 + vx_pct * W
        vy = oy + (H - vh) / 2.0 + vy_pct * H
        self._vid_rect = QRectF(vx, vy, vw, vh)
        v_top = max(oy, vy)
        v_bot = min(oy + H, vy + vh)

        is_sharp = self.state.get("banner_style", "sharp_sync") != "rounded"
        h_fsize = max(8, int(int(self.state.get("header_font_size", 52)) * scale))
        f_h = QFont("Segoe UI")
        f_h.setBold(True)
        f_h.setPixelSize(h_fsize)
        fm_h = QFontMetrics(f_h)
        h_box_w = W * (0.86 if is_sharp else 0.80)
        h_box_h = fm_h.height() * 2 + max(10.0, 48.0 * scale)
        hx = ox + (W - h_box_w) / 2.0

        hy_pct = float(self.state.get("header_y_pct", -1.0))
        if 0.0 <= hy_pct <= 0.92:
            hy = oy + max(4.0, min(H - h_box_h - 4.0, H * hy_pct))
        else:
            top_sp = v_top - oy
            hy = oy + (max(24.0 * scale * 4, (top_sp - h_box_h) / 2.0 + 3.0) if top_sp >= h_box_h + 16 else 18.0)
        self._header_rect = QRectF(hx, hy, h_box_w, h_box_h)

        p_fsize = max(9, int(int(self.state.get("part_font_size", 68)) * scale))
        f_p = QFont("Segoe UI")
        f_p.setBold(True)
        f_p.setPixelSize(p_fsize)
        fm_p = QFontMetrics(f_p)
        p_fmt = str(self.state.get("part_fmt") or ("part" if is_sharp else "Part"))
        p_lbl = format_part_badge(p_fmt, 2)
        p_box_w = fm_p.horizontalAdvance(p_lbl) + (max(18.0, 92.0 * scale) if is_sharp else max(14.0, 68.0 * scale))
        p_box_h = fm_p.height() + (max(10.0, 56.0 * scale) if is_sharp else max(8.0, 28.0 * scale))
        px = ox + (W - p_box_w) / 2.0

        py_pct = float(self.state.get("part_y_pct", -1.0))
        if 0.0 <= py_pct <= 0.95:
            py = oy + max(4.0, min(H - p_box_h - 4.0, H * py_pct))
        else:
            bot_sp = (oy + H) - v_bot
            py = (v_bot + (bot_sp - p_box_h) * 0.52) if bot_sp >= p_box_h + 16 else (oy + H - p_box_h - 24.0)
        self._part_rect = QRectF(px, py, p_box_w, p_box_h)

        return ox, oy, W, H, v_top, v_bot, f_h, f_p, p_lbl, is_sharp, TW, TH

    def paintEvent(self, event):
        ox, oy, W, H, v_top, v_bot, f_h, f_p, p_lbl, is_sharp, TW, TH = self._compute_rects()

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        # Nền ngoài stage
        p.fillRect(0, 0, self.width(), self.height(), QColor("#090d12"))

        # 1. Nền mờ tối của đúng khung hình đang chọn (9:16 / 3:4 / 4:5 / 1:1 / 16:9)
        p.fillRect(self._frame_rect, QColor("#121720"))

        # 2. Khung Video Dài YouTube 16:9 — cầm 4 góc/4 cạnh để co bóp ngang/dọc & cầm giữa để kéo vị trí X/Y như CapCut!
        sx_pct, sy_pct = self._get_video_scales()
        raw_vr = self._vid_rect
        clipped_vr = self._frame_rect.intersected(raw_vr)
        p.save()
        p.setClipRect(self._frame_rect)
        p.fillRect(raw_vr, QColor("#182536"))
        cx, cy = raw_vr.center().x(), raw_vr.center().y()
        rw, rh = raw_vr.width(), raw_vr.height()
        p.fillRect(QRectF(raw_vr.left(), cy + rh * 0.16, rw, rh * 0.34), QColor("#111b27"))
        p.setPen(QPen(QColor(148, 163, 184, 42), 1.0))
        p.drawLine(int(raw_vr.left() + rw / 3), int(raw_vr.top()), int(raw_vr.left() + rw / 3), int(raw_vr.bottom()))
        p.drawLine(int(raw_vr.left() + rw * 2 / 3), int(raw_vr.top()), int(raw_vr.left() + rw * 2 / 3), int(raw_vr.bottom()))
        head_rx = max(6.0, rw * 0.08)
        head_ry = max(6.0, rh * 0.14)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(56, 189, 248, 60))
        p.drawEllipse(QPointF(cx, cy - rh * 0.08), head_rx, head_ry)
        p.drawRoundedRect(QRectF(cx - rw * 0.14, cy + head_ry * 0.35, rw * 0.28, rh * 0.32), 8.0, 8.0)
        p.restore()

        # Viền trắng + 4 nút tròn cầm kéo co bóp ở 4 góc (giống hệt CapCut!)
        hr = clipped_vr if (clipped_vr.width() >= 20 and clipped_vr.height() >= 20) else raw_vr
        is_vid_active = self._dragging in ("video_move", "tl", "tr", "bl", "br", "l", "r", "t", "b")
        p.setPen(QPen(QColor("#34d399") if is_vid_active else QColor("#e2e8f0"), 1.6))
        p.setBrush(Qt.NoBrush)
        p.drawRect(hr)
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(QColor("#0f172a"), 1.2))
        for pt in (hr.topLeft(), hr.topRight(), hr.bottomLeft(), hr.bottomRight()):
            p.drawEllipse(pt, 5.0, 5.0)
        p.setPen(QColor("#cbd5e1"))
        p.setFont(QFont("Segoe UI", 8, QFont.Bold))
        p.drawText(hr, Qt.AlignCenter, f"VIDEO 16:9 ({TW}×{TH})\nNgang {sx_pct:.0f}% • Dọc {sy_pct:.0f}%")

        # Safe zone guide
        p.setPen(QPen(QColor(245, 158, 11, 80), 1.0, Qt.DotLine))
        p.drawLine(int(ox), int(oy + H * 0.80), int(ox + W), int(oy + H * 0.80))

        rad = 0.0 if is_sharp else 7.0

        # 3. Hộp Tiêu Đề
        if self.state.get("show_header", True):
            bg_h = QColor(self.state.get("header_bg_color") or "#056ED9")
            fg_h = QColor(self.state.get("header_text_color") or "#FFFFFF")
            p.setBrush(bg_h)
            p.setPen(QPen(QColor("#34d399"), 2.0) if self._dragging == "header" else Qt.NoPen)
            if rad > 0:
                p.drawRoundedRect(self._header_rect, rad, rad)
            else:
                p.drawRect(self._header_rect)
            p.setFont(f_h)
            p.setPen(fg_h)
            p.drawText(self._header_rect, Qt.AlignCenter, "College Student Pulled Over\nArrested for DUI")

        # 4. Hộp Part
        if self.state.get("show_part", True):
            p_bg_hex = self.state.get("part_bg_color") or self.state.get("header_bg_color") or "#056ED9"
            bg_p = QColor(p_bg_hex)
            fg_p = QColor(self.state.get("part_text_color") or "#FFFFFF")
            p.setBrush(bg_p)
            p.setPen(QPen(QColor("#34d399"), 2.0) if self._dragging == "part" else Qt.NoPen)
            if rad > 0:
                p.drawRoundedRect(self._part_rect, rad, rad)
            else:
                p.drawRect(self._part_rect)
            p.setFont(f_p)
            p.setPen(fg_p)
            p.drawText(self._part_rect, Qt.AlignCenter, p_lbl)

        # Viền khung hình
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#2b3e54"), 2.0))
        p.drawRect(self._frame_rect)
        p.end()

    def _hit_test_video(self, pos: QPointF) -> Optional[str]:
        hr = self._frame_rect.intersected(self._vid_rect)
        if hr.width() < 20 or hr.height() < 20:
            hr = self._vid_rect
        r = 10.0
        for tag, pt in (("tl", hr.topLeft()), ("tr", hr.topRight()), ("bl", hr.bottomLeft()), ("br", hr.bottomRight())):
            if abs(pos.x() - pt.x()) <= r and abs(pos.y() - pt.y()) <= r:
                return tag
        if abs(pos.x() - hr.left()) <= 7.0 and hr.top() <= pos.y() <= hr.bottom():
            return "l"
        if abs(pos.x() - hr.right()) <= 7.0 and hr.top() <= pos.y() <= hr.bottom():
            return "r"
        if abs(pos.y() - hr.top()) <= 7.0 and hr.left() <= pos.x() <= hr.right():
            return "t"
        if abs(pos.y() - hr.bottom()) <= 7.0 and hr.left() <= pos.x() <= hr.right():
            return "b"
        if hr.contains(pos):
            return "video_move"
        return None

    def mousePressEvent(self, event):
        pos = event.position()
        if self.state.get("show_header", True) and self._header_rect.contains(pos):
            self._dragging = "header"
            self._drag_offset_y = pos.y() - self._header_rect.top()
            self.setCursor(Qt.ClosedHandCursor)
            self.update()
            return
        if self.state.get("show_part", True) and self._part_rect.contains(pos):
            self._dragging = "part"
            self._drag_offset_y = pos.y() - self._part_rect.top()
            self.setCursor(Qt.ClosedHandCursor)
            self.update()
            return
        vhit = self._hit_test_video(pos)
        if vhit:
            self._dragging = vhit
            self._drag_start_pos = pos
            self._drag_start_sx, self._drag_start_sy = self._get_video_scales()
            self._drag_start_vx = float(self.state.get("video_x_pct") or 0.0)
            self._drag_start_vy = float(self.state.get("video_y_pct") or 0.0)
            self.setCursor(Qt.ClosedHandCursor if vhit == "video_move" else Qt.SizeAllCursor)
            self.update()

    def mouseMoveEvent(self, event):
        pos = event.position()
        oy = self._frame_rect.top()
        W = max(10.0, self._frame_rect.width())
        H = max(10.0, self._frame_rect.height())
        if self._dragging == "header":
            rel_y = max(4.0, min(H - self._header_rect.height() - 4.0, (pos.y() - self._drag_offset_y) - oy))
            self.state["header_y_pct"] = round(rel_y / H, 4)
            self.coords_changed.emit()
            self.update()
        elif self._dragging == "part":
            rel_y = max(4.0, min(H - self._part_rect.height() - 4.0, (pos.y() - self._drag_offset_y) - oy))
            self.state["part_y_pct"] = round(rel_y / H, 4)
            self.coords_changed.emit()
            self.update()
        elif self._dragging == "video_move":
            dx = (pos.x() - self._drag_start_pos.x()) / W
            dy = (pos.y() - self._drag_start_pos.y()) / H
            self.state["video_x_pct"] = round(max(-0.5, min(0.5, self._drag_start_vx + dx)), 4)
            self.state["video_y_pct"] = round(max(-0.5, min(0.5, self._drag_start_vy + dy)), 4)
            self.coords_changed.emit()
            self.update()
        elif self._dragging in ("tl", "tr", "bl", "br", "l", "r", "t", "b"):
            TW, TH = parse_aspect_dimensions(self.state.get("aspect") or "9:16 (1080x1920)")
            fit_s = min(float(TW) / 1920.0, float(TH) / 1080.0)
            stage_s = W / float(TW)
            base_w_px = max(10.0, 1920.0 * fit_s * stage_s)
            base_h_px = max(10.0, 1080.0 * fit_s * stage_s)
            dx = pos.x() - self._drag_start_pos.x()
            dy = pos.y() - self._drag_start_pos.y()
            sx, sy = self._drag_start_sx, self._drag_start_sy
            if self._dragging in ("tr", "br", "r"):
                sx = self._drag_start_sx + (2.0 * dx / base_w_px) * 100.0
            elif self._dragging in ("tl", "bl", "l"):
                sx = self._drag_start_sx - (2.0 * dx / base_w_px) * 100.0
            if self._dragging in ("bl", "br", "b"):
                sy = self._drag_start_sy + (2.0 * dy / base_h_px) * 100.0
            elif self._dragging in ("tl", "tr", "t"):
                sy = self._drag_start_sy - (2.0 * dy / base_h_px) * 100.0
            self.state["video_scale_x"] = round(max(30.0, min(250.0, sx)), 1)
            self.state["video_scale_y"] = round(max(30.0, min(250.0, sy)), 1)
            self.state["blur_zoom_val"] = round(self.state["video_scale_y"] / 100.0, 2)
            self.coords_changed.emit()
            self.update()
        else:
            if (self.state.get("show_header", True) and self._header_rect.contains(pos)) or (
                self.state.get("show_part", True) and self._part_rect.contains(pos)
            ):
                self.setCursor(Qt.OpenHandCursor)
            else:
                vh = self._hit_test_video(pos)
                if vh in ("tl", "br"):
                    self.setCursor(Qt.SizeFDiagCursor)
                elif vh in ("tr", "bl"):
                    self.setCursor(Qt.SizeBDiagCursor)
                elif vh in ("l", "r"):
                    self.setCursor(Qt.SizeHorCursor)
                elif vh in ("t", "b"):
                    self.setCursor(Qt.SizeVerCursor)
                elif vh == "video_move":
                    self.setCursor(Qt.OpenHandCursor)
                else:
                    self.setCursor(Qt.ArrowCursor)

    def mouseReleaseEvent(self, event):
        if self._dragging:
            self._dragging = None
            self.setCursor(Qt.ArrowCursor)
            self.update()


class OverlayPositionStudioDialog(QDialog):
    """Hộp thoại Chỉnh Màu Chữ, Màu Nền & Kéo Thả Tọa Độ Title / Part trực tiếp trên khung 9:16."""

    def __init__(self, initial_cfg: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.setWindowTitle("👁️ Studio Chỉnh Tọa Độ & Màu Chữ 9:16 (Kéo Thả Trực Tiếp)")
        self.resize(700, 610)
        self.state = dict(initial_cfg)
        self._init_ui()
        self._refresh_labels()

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(14)

        # LEFT: INTERACTIVE 9:16 CANVAS
        left_v = QVBoxLayout()
        lbl_tip = QLabel("👆 Cầm 4 góc trắng CO BÓP Video • Kéo giữa để dời Video / Tiêu đề / Part:")
        lbl_tip.setStyleSheet("color: #34d399; font-weight: 700; font-size: 11px;")
        left_v.addWidget(lbl_tip)

        self.canvas = _DraggableCanvas916(self.state, self)
        self.canvas.coords_changed.connect(lambda *_: self._refresh_labels())
        left_v.addWidget(self.canvas, 0, Qt.AlignCenter)
        root.addLayout(left_v)

        # RIGHT: COLOR, FONT SIZE, ZOOM & COORDINATES CONTROLS
        right_v = QVBoxLayout()
        right_v.setSpacing(10)

        gb_col = QGroupBox("🎨 1. Màu Tiêu Đề && Màu Part Riêng Biệt")
        fc = QFormLayout(gb_col)
        fc.setSpacing(6)

        # Màu nền Tiêu đề
        bg_row = QHBoxLayout()
        self.btn_bg = QPushButton("Nền Tiêu đề")
        self.btn_bg.clicked.connect(self._pick_bg)
        bg_row.addWidget(self.btn_bg, 1)
        for hx in ("#056ED9", "#FF2D55", "#000000", "#FFFFFF", "#FACC15"):
            sw = QPushButton()
            sw.setFixedSize(20, 20)
            sw.setStyleSheet(f"background: {hx}; border: 1px solid #475569; border-radius: 4px;")
            sw.clicked.connect(lambda _=False, h=hx: self._set_bg(h))
            bg_row.addWidget(sw)
        fc.addRow("Nền Tiêu đề:", bg_row)

        # Màu chữ Tiêu đề
        fg_row = QHBoxLayout()
        self.btn_fg = QPushButton("Chữ Tiêu đề")
        self.btn_fg.clicked.connect(self._pick_fg)
        fg_row.addWidget(self.btn_fg, 1)
        for hx in ("#FFFFFF", "#000000", "#FACC15", "#38BDF8", "#34D399"):
            sw = QPushButton()
            sw.setFixedSize(20, 20)
            sw.setStyleSheet(f"background: {hx}; border: 1px solid #475569; border-radius: 4px;")
            sw.clicked.connect(lambda _=False, h=hx: self._set_fg(h))
            fg_row.addWidget(sw)
        fc.addRow("Chữ Tiêu đề:", fg_row)

        # Màu nền Part (riêng!)
        pbg_row = QHBoxLayout()
        self.btn_pbg = QPushButton("Nền Part")
        self.btn_pbg.clicked.connect(self._pick_pbg)
        pbg_row.addWidget(self.btn_pbg, 1)
        for hx in ("#056ED9", "#000000", "#FF2D55", "#FFFFFF", "#FACC15"):
            sw = QPushButton()
            sw.setFixedSize(20, 20)
            sw.setStyleSheet(f"background: {hx}; border: 1px solid #475569; border-radius: 4px;")
            sw.clicked.connect(lambda _=False, h=hx: self._set_pbg(h))
            pbg_row.addWidget(sw)
        fc.addRow("Nền Part:", pbg_row)

        # Màu chữ Part (riêng!)
        pfg_row = QHBoxLayout()
        self.btn_pfg = QPushButton("Chữ Part")
        self.btn_pfg.clicked.connect(self._pick_pfg)
        pfg_row.addWidget(self.btn_pfg, 1)
        for hx in ("#FFFFFF", "#000000", "#FACC15", "#38BDF8", "#34D399"):
            sw = QPushButton()
            sw.setFixedSize(20, 20)
            sw.setStyleSheet(f"background: {hx}; border: 1px solid #475569; border-radius: 4px;")
            sw.clicked.connect(lambda _=False, h=hx: self._set_pfg(h))
            pfg_row.addWidget(sw)
        fc.addRow("Chữ Part:", pfg_row)

        self.cbo_style = QComboBox()
        self.cbo_style.addItem("🟦 Vuông (part1, part2)", "sharp_sync")
        self.cbo_style.addItem("🟥 Bo Góc (Part 1, Part 2)", "rounded")
        idx_s = self.cbo_style.findData(self.state.get("banner_style", "sharp_sync"))
        if idx_s >= 0:
            self.cbo_style.setCurrentIndex(idx_s)
        self.cbo_style.currentIndexChanged.connect(self._on_style_changed)
        fc.addRow("Kiểu Hộp:", self.cbo_style)

        self.txt_part_fmt = QLineEdit(str(self.state.get("part_fmt") or "Part"))
        self.txt_part_fmt.setPlaceholderText("VD: Part, Phần, Tập, #, part...")
        self.txt_part_fmt.setToolTip("Nhập chữ hiển thị trên hộp Part (nhập gì hiện luôn trên khung mẫu bên trái!)")
        self.txt_part_fmt.textChanged.connect(self._on_part_fmt_changed)
        fc.addRow("Chữ nhãn Part:", self.txt_part_fmt)
        right_v.addWidget(gb_col)

        gb_sz = QGroupBox("📐 2. Khung Hình, Cỡ Chữ && Zoom")
        fs = QFormLayout(gb_sz)
        fs.setSpacing(6)

        self.cbo_aspect = QComboBox()
        for k in ASPECT_DIMENSIONS.keys():
            self.cbo_aspect.addItem(k, k)
        idx_a = self.cbo_aspect.findData(self.state.get("aspect", "9:16 (1080x1920)"))
        if idx_a >= 0:
            self.cbo_aspect.setCurrentIndex(idx_a)
        self.cbo_aspect.currentIndexChanged.connect(self._on_size_changed)
        fs.addRow("Khung hình:", self.cbo_aspect)

        self.spin_hsize = QSpinBox()
        self.spin_hsize.setRange(28, 84)
        self.spin_hsize.setSuffix(" px")
        self.spin_hsize.setValue(int(self.state.get("header_font_size", 52) or 52))
        self.spin_hsize.valueChanged.connect(self._on_size_changed)
        fs.addRow("Cỡ chữ Tiêu đề:", self.spin_hsize)

        self.spin_psize = QSpinBox()
        self.spin_psize.setRange(32, 100)
        self.spin_psize.setSuffix(" px")
        self.spin_psize.setValue(int(self.state.get("part_font_size", 68) or 68))
        self.spin_psize.valueChanged.connect(self._on_size_changed)
        fs.addRow("Cỡ chữ Part:", self.spin_psize)

        # Co bóp Ngang / Dọc độc lập như CapCut (Scale X %, Scale Y %)
        _dz = float(self.state.get("blur_zoom_val", 1.60) or 1.60) * 100.0
        _init_sx = float(self.state.get("video_scale_x") or _dz)
        _init_sy = float(self.state.get("video_scale_y") or _dz)
        scale_row = QHBoxLayout()
        scale_row.setSpacing(6)
        self.spin_scale_x = QSpinBox()
        self.spin_scale_x.setRange(30, 250)
        self.spin_scale_x.setPrefix("Ngang ")
        self.spin_scale_x.setSuffix("%")
        self.spin_scale_x.setValue(int(round(_init_sx)))
        self.spin_scale_x.valueChanged.connect(self._on_size_changed)
        scale_row.addWidget(self.spin_scale_x, 1)

        self.spin_scale_y = QSpinBox()
        self.spin_scale_y.setRange(30, 250)
        self.spin_scale_y.setPrefix("Dọc ")
        self.spin_scale_y.setSuffix("%")
        self.spin_scale_y.setValue(int(round(_init_sy)))
        self.spin_scale_y.valueChanged.connect(self._on_size_changed)
        scale_row.addWidget(self.spin_scale_y, 1)
        fs.addRow("Co bóp Video:", scale_row)

        # Vị trí X / Y (pixel lệch tâm) như CapCut
        TW0, TH0 = parse_aspect_dimensions(self.state.get("aspect") or "9:16 (1080x1920)")
        pos_row = QHBoxLayout()
        pos_row.setSpacing(6)
        self.spin_pos_x = QSpinBox()
        self.spin_pos_x.setRange(-600, 600)
        self.spin_pos_x.setPrefix("X ")
        self.spin_pos_x.setSuffix("px")
        self.spin_pos_x.setValue(int(round(float(self.state.get("video_x_pct") or 0.0) * TW0)))
        self.spin_pos_x.valueChanged.connect(self._on_size_changed)
        pos_row.addWidget(self.spin_pos_x, 1)

        self.spin_pos_y = QSpinBox()
        self.spin_pos_y.setRange(-960, 960)
        self.spin_pos_y.setPrefix("Y ")
        self.spin_pos_y.setSuffix("px")
        self.spin_pos_y.setValue(int(round(float(self.state.get("video_y_pct") or 0.0) * TH0)))
        self.spin_pos_y.valueChanged.connect(self._on_size_changed)
        pos_row.addWidget(self.spin_pos_y, 1)
        fs.addRow("Vị trí Video:", pos_row)
        right_v.addWidget(gb_sz)

        gb_pos = QGroupBox("📍 3. Tọa Độ Đang Kéo (Trên Khung 1080×1920)")
        vp = QVBoxLayout(gb_pos)
        self.lbl_coords = QLabel("")
        self.lbl_coords.setStyleSheet("color: #38bdf8; font-family: Consolas, monospace; font-size: 11px;")
        vp.addWidget(self.lbl_coords)

        btn_reset = QPushButton("↺ Đặt lại vị trí tự động chuẩn mẫu")
        btn_reset.clicked.connect(self._reset_positions)
        vp.addWidget(btn_reset)
        right_v.addWidget(gb_pos)

        right_v.addStretch()

        bot = QHBoxLayout()
        btn_cancel = QPushButton("Hủy")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("💾 Áp Dụng && Lưu")
        btn_ok.setProperty("class", "btn-success")
        btn_ok.setMinimumHeight(34)
        btn_ok.clicked.connect(self.accept)
        bot.addWidget(btn_cancel)
        bot.addWidget(btn_ok, 1)
        right_v.addLayout(bot)

        root.addLayout(right_v, 1)

    def _set_bg(self, hx: str):
        self.state["header_bg_color"] = hx
        self._refresh_labels()
        self.canvas.update()

    def _set_fg(self, hx: str):
        self.state["header_text_color"] = hx
        self._refresh_labels()
        self.canvas.update()

    def _set_pbg(self, hx: str):
        self.state["part_bg_color"] = hx
        self._refresh_labels()
        self.canvas.update()

    def _set_pfg(self, hx: str):
        self.state["part_text_color"] = hx
        self._refresh_labels()
        self.canvas.update()

    def _pick_bg(self):
        c = QColorDialog.getColor(QColor(self.state.get("header_bg_color") or "#056ED9"), self, "Chọn Màu Nền Tiêu Đề")
        if c.isValid():
            self._set_bg(c.name())

    def _pick_fg(self):
        c = QColorDialog.getColor(QColor(self.state.get("header_text_color") or "#FFFFFF"), self, "Chọn Màu Chữ Tiêu Đề")
        if c.isValid():
            self._set_fg(c.name())

    def _pick_pbg(self):
        c = QColorDialog.getColor(QColor(self.state.get("part_bg_color") or "#056ED9"), self, "Chọn Màu Nền Part")
        if c.isValid():
            self._set_pbg(c.name())

    def _pick_pfg(self):
        c = QColorDialog.getColor(QColor(self.state.get("part_text_color") or "#FFFFFF"), self, "Chọn Màu Chữ Part")
        if c.isValid():
            self._set_pfg(c.name())

    def _on_style_changed(self):
        self.state["banner_style"] = self.cbo_style.currentData() or "sharp_sync"
        self.canvas.update()

    def _on_part_fmt_changed(self, text: str):
        self.state["part_fmt"] = text
        self.canvas.update()

    def _on_size_changed(self):
        self.state["aspect"] = self.cbo_aspect.currentData() or "9:16 (1080x1920)"
        TW, TH = parse_aspect_dimensions(self.state["aspect"])
        self.state["header_font_size"] = int(self.spin_hsize.value())
        self.state["part_font_size"] = int(self.spin_psize.value())
        self.state["video_scale_x"] = float(self.spin_scale_x.value())
        self.state["video_scale_y"] = float(self.spin_scale_y.value())
        self.state["blur_zoom_val"] = round(self.state["video_scale_y"] / 100.0, 2)
        self.state["video_x_pct"] = round(float(self.spin_pos_x.value()) / max(1.0, float(TW)), 4)
        self.state["video_y_pct"] = round(float(self.spin_pos_y.value()) / max(1.0, float(TH)), 4)
        self._refresh_labels()
        self.canvas.update()

    def _reset_positions(self):
        self.state["header_y_pct"] = -1.0
        self.state["part_y_pct"] = -1.0
        self.state["video_scale_x"] = 160.0
        self.state["video_scale_y"] = 160.0
        self.state["blur_zoom_val"] = 1.60
        self.state["video_x_pct"] = 0.0
        self.state["video_y_pct"] = 0.0
        self._refresh_labels()
        self.canvas.update()

    def _style_color_btn(self, btn: QPushButton, hx: str, prefix: str, is_text_btn: bool = False):
        c = QColor(hx)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        btn.setText(f"{prefix} {hx.upper()}")
        if is_text_btn:
            bg = "#0f172a" if lum > 165 else "#e2e8f0"
            btn.setStyleSheet(f"background: {bg}; color: {hx}; font-weight: bold; border: 1px solid {hx};")
        else:
            fg = "#0f172a" if lum > 165 else "#ffffff"
            btn.setStyleSheet(f"background: {hx}; color: {fg}; font-weight: bold;")

    def _refresh_labels(self):
        bg = str(self.state.get("header_bg_color") or "#056ED9")
        fg = str(self.state.get("header_text_color") or "#FFFFFF")
        pbg = str(self.state.get("part_bg_color") or bg)
        pfg = str(self.state.get("part_text_color") or fg)

        self._style_color_btn(self.btn_bg, bg, "Nền", is_text_btn=False)
        self._style_color_btn(self.btn_fg, fg, "Chữ", is_text_btn=True)
        self._style_color_btn(self.btn_pbg, pbg, "Nền", is_text_btn=False)
        self._style_color_btn(self.btn_pfg, pfg, "Chữ", is_text_btn=True)

        TW, TH = parse_aspect_dimensions(self.state.get("aspect") or "9:16 (1080x1920)")
        sx_v, sy_v = self.canvas._get_video_scales()
        vx_px = int(round(float(self.state.get("video_x_pct") or 0.0) * TW))
        vy_px = int(round(float(self.state.get("video_y_pct") or 0.0) * TH))
        for sp, val in ((self.spin_scale_x, int(round(sx_v))), (self.spin_scale_y, int(round(sy_v))), (self.spin_pos_x, vx_px), (self.spin_pos_y, vy_px)):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)
        hy = float(self.state.get("header_y_pct", -1.0))
        py = float(self.state.get("part_y_pct", -1.0))
        h_str = f"{hy*100:.1f}% (Y={int(TH*hy)}px)" if hy >= 0 else "Tự động căn giữa dải trên"
        p_str = f"{py*100:.1f}% (Y={int(TH*py)}px)" if py >= 0 else "Tự động căn giữa dải dưới"
        self.lbl_coords.setText(f"• Khung  : {TW}×{TH}\n• Tiêu đề: {h_str}\n• Part   : {p_str}")

    def get_result_cfg(self) -> Dict[str, Any]:
        return dict(self.state)
