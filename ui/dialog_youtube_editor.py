# -*- coding: utf-8 -*-
"""
Hộp thoại Thêm / Sửa Kênh YouTube & Nick TikTok chuẩn v32_pro (`ui/dialog_youtube_editor.py`):
- Form thu gọn cân đối (không bị kéo dài ô Tên kênh), có khung **Avatar 52x52 bo tròn xem trước trực tiếp**!
- Dán 1 link YouTube -> sau 0.3s tự đọc Tên kênh + Channel ID (UC...) + tải hiện luôn Avatar ngay trên hộp thoại!
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import requests
from PySide6.QtCore import QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPen, QColor, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from config.settings import load_app_settings
from core.gpm_service import gpm_service
from core.source_service import (
    download_channel_avatar,
    extract_country_from_note,
    fast_probe_youtube_channel,
    normalize_youtube_input,
)
from core.tiktok_metrics import fetch_tiktok_stats
from core.vpn_manager import load_country_map
from data.db_manager import db_manager
from ui.dialog_manage_countries import ManageCountriesDialog
from ui.table_delegates import get_rounded_avatar_pixmap


def _fmt_short(val: int) -> str:
    n = int(val or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.1f}K".replace(".0K", "K")
    return f"{n:,}"


def _make_rounded_preview(raw_pix: QPixmap, sz: int = 52) -> QPixmap:
    out = QPixmap(sz, sz)
    out.fill(Qt.transparent)
    scaled = raw_pix.scaled(sz, sz, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    ox = max(0, (scaled.width() - sz) // 2)
    oy = max(0, (scaled.height() - sz) // 2)
    cropped = scaled.copy(ox, oy, sz, sz)

    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(1, 1, sz - 2, sz - 2), 11.0, 11.0)
    p.save()
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.restore()
    p.setPen(QPen(QColor("#10b981"), 1.5))
    p.drawRoundedRect(QRectF(1, 1, sz - 2, sz - 2), 11.0, 11.0)
    p.end()
    return out


def parse_bulk_youtube_lines(raw_text: str) -> List[str]:
    """Tách danh sách link kênh YouTube (mỗi dòng 1 link), bỏ dòng trống và trùng lặp thô."""
    out: List[str] = []
    seen: set[str] = set()
    for line in str(raw_text or "").splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        key = item.lower().rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def bulk_import_youtube_channels(
    raw_lines: List[str],
    country_code: str,
    default_hashtags: str = "",
    db=None,
    probe_fn=None,
    progress_cb=None,
    cancel_check=None,
) -> Dict[str, Any]:
    """Thêm hàng loạt kênh YouTube vào Kho Dự Phòng; tự bỏ qua kênh đã trùng (URL / UC ID)."""
    import threading as _th

    target_db = db or db_manager
    prober = probe_fn or fast_probe_youtube_channel
    cc = (country_code or "US").strip().upper()
    tags = str(default_hashtags or "").strip()

    added_ids: List[int] = []
    skipped_dup: List[str] = []
    failed_items: List[str] = []
    seen_urls: set[str] = set()
    seen_ucs: set[str] = set()
    total = len(raw_lines)

    for idx, raw_url in enumerate(raw_lines, start=1):
        if cancel_check and cancel_check():
            break
        if progress_cb:
            progress_cb(idx, total, raw_url, len(added_ids), len(skipped_dup), len(failed_items))

        try:
            norm = normalize_youtube_input(raw_url)
            pre_url = str(norm.get("channel_url") or raw_url).strip()
            pre_uc = str(norm.get("channel_id") or "").strip()

            # 1. Kiểm tra trùng nhanh trước khi gọi mạng
            if (pre_url.lower().rstrip("/") in seen_urls) or (pre_uc and pre_uc.lower() in seen_ucs):
                skipped_dup.append(raw_url)
                continue
            if target_db.find_youtube_channel_by_url_or_uc(channel_url=pre_url, channel_id=pre_uc):
                skipped_dup.append(raw_url)
                continue

            # 2. Đọc nhanh thông tin kênh (tên, UC ID, avatar)
            info: Dict[str, Any] = {}
            try:
                info = prober(raw_url) or {}
            except Exception:
                info = {}

            final_url = str(info.get("channel_url") or pre_url or raw_url).strip()
            final_uc = str(info.get("channel_id") or pre_uc or "").strip()
            final_name = str(info.get("name") or norm.get("name") or "").strip()
            avatar_url = str(info.get("avatar_url") or "").strip()

            # 3. Kiểm tra trùng lần 2 sau khi có UC ID thật (bắt cả trùng @handle vs /channel/UC...)
            if (final_url.lower().rstrip("/") in seen_urls) or (final_uc and final_uc.lower() in seen_ucs):
                skipped_dup.append(raw_url)
                continue
            if target_db.find_youtube_channel_by_url_or_uc(channel_url=final_url, channel_id=final_uc):
                skipped_dup.append(raw_url)
                continue

            cid = target_db.upsert_youtube_channel(
                channel_url=final_url or final_uc,
                name=final_name,
                channel_id=final_uc,
                avatar_url=avatar_url,
                country_code=cc,
                filter_mode="ONLY_LONG",
                default_hashtags=tags,
                pool_status="reserve",
            )
            if cid:
                added_ids.append(int(cid))
                if final_url:
                    seen_urls.add(final_url.lower().rstrip("/"))
                if final_uc:
                    seen_ucs.add(final_uc.lower())

                # Tải avatar + phân tích AI chạy nền (chỉ khi dùng DB chính)
                if target_db is db_manager:
                    if avatar_url:
                        def _bg_av(u=avatar_url, ch_id=int(cid)):
                            try:
                                saved_av = download_channel_avatar(u, ch_id)
                                if saved_av:
                                    db_manager.update_youtube_channel(ch_id, avatar_path=saved_av)
                            except Exception:
                                pass
                        _th.Thread(target=_bg_av, daemon=True).start()
                    try:
                        from core.ai_niche_analyzer import trigger_auto_analyze_youtube_source
                        trigger_auto_analyze_youtube_source(int(cid))
                    except Exception:
                        pass
            else:
                failed_items.append(raw_url)
        except Exception:
            failed_items.append(raw_url)

    return {
        "added": len(added_ids),
        "added_ids": added_ids,
        "skipped": len(skipped_dup),
        "skipped_items": skipped_dup,
        "failed": len(failed_items),
        "failed_items": failed_items,
    }


class _YtBulkAddWorker(QThread):
    progress_sig = Signal(int, int, str, int, int, int)
    done_sig = Signal(dict)

    def __init__(self, lines: List[str], country_code: str, tags: str = "", parent=None):
        super().__init__(parent)
        self.lines = list(lines)
        self.country_code = country_code
        self.tags = tags
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        res = bulk_import_youtube_channels(
            raw_lines=self.lines,
            country_code=self.country_code,
            default_hashtags=self.tags,
            progress_cb=lambda i, t, u, a, s, f: self.progress_sig.emit(i, t, u, a, s, f),
            cancel_check=lambda: self._cancelled,
        )
        self.done_sig.emit(res)


class _YtProbeWorker(QThread):
    done_sig = Signal(bool, str, dict, bytes, str, bool)

    def __init__(self, raw_url: str, silent: bool = True, parent=None):
        super().__init__(parent)
        self.raw_url = raw_url.strip()
        self.silent = silent

    def run(self):
        try:
            data = fast_probe_youtube_channel(self.raw_url)
            av_bytes = b""
            av_url = data.get("avatar_url") or ""
            if av_url.startswith("http"):
                try:
                    r = requests.get(av_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
                    if r.status_code == 200 and len(r.content) > 300:
                        av_bytes = r.content
                except Exception:
                    pass
            self.done_sig.emit(True, self.raw_url, data, av_bytes, "", self.silent)
        except Exception as exc:
            self.done_sig.emit(False, self.raw_url, {}, b"", str(exc), self.silent)


class _TtProbeWorker(QThread):
    done_sig = Signal(bool, dict, str, bool)

    def __init__(self, tt_url: str, silent: bool = True, parent=None):
        super().__init__(parent)
        self.tt_url = tt_url.strip()
        self.silent = silent

    def run(self):
        try:
            res = fetch_tiktok_stats(self.tt_url)
            self.done_sig.emit(True, res, "", self.silent)
        except Exception as exc:
            self.done_sig.emit(False, {}, str(exc), self.silent)


class YouTubeChannelEditorDialog(QDialog):
    _LAST_RESERVE_COUNTRY: str = ""

    def __init__(
        self,
        parent=None,
        reserve: bool = True,
        channel_data: Optional[Dict[str, Any]] = None,
        account_data: Optional[Dict[str, Any]] = None,
        default_country: str = "",
    ):
        super().__init__(parent)
        self.reserve = bool(reserve)
        self.channel_data = dict(channel_data or {})
        self.account_data = dict(account_data or {})
        self.selected_reserve_id: Optional[int] = None
        self._auto_reserve_country = ""
        self._yt_worker: Optional[_YtProbeWorker] = None
        self._tt_worker: Optional[_TtProbeWorker] = None
        self._bulk_worker: Optional[_YtBulkAddWorker] = None
        self._bulk_mode: bool = False
        self._avatar_url: str = str(self.channel_data.get("avatar_url") or "")
        self.tiktok_followers: int = int(self.account_data.get("followers") or 0)
        self.tiktok_views_7d: int = int(self.account_data.get("views_7d") or 0)
        self._picked_gpm_id: str = str(self.account_data.get("gpm_id") or "")

        # Kích thước gọn gàng (480px ngang -> ô Tên kênh vừa vặn, không bị dài ngoằng!)
        if self.reserve:
            is_edit = bool(self.channel_data.get("id"))
            self.setWindowTitle("Sửa Kênh Dự Phòng" if is_edit else "Thêm Kênh YouTube Dự Phòng")
            self.setFixedWidth(485)
        else:
            is_edit = bool(self.account_data.get("id"))
            self.setWindowTitle("Sửa Kênh Active" if is_edit else "Thêm Kênh / Nick Mới")
            self.setFixedWidth(505)

        self._init_ui(default_country)
        self._load_initial_avatar()
        QTimer.singleShot(80, self._check_duplicate_status)

    def _init_ui(self, default_country: str):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Thanh chuyển chế độ Thêm 1 Kênh / Thêm Hàng Loạt (chỉ hiện khi thêm mới vào Kho Dự Phòng)
        is_add_reserve = self.reserve and not bool(self.channel_data.get("id"))
        if is_add_reserve:
            mode_row = QHBoxLayout()
            mode_row.setSpacing(6)
            self.btn_mode_single = QPushButton("➕ Thêm 1 Kênh")
            self.btn_mode_single.setCheckable(True)
            self.btn_mode_single.setChecked(True)
            self.btn_mode_single.setMinimumHeight(32)
            self.btn_mode_single.clicked.connect(lambda: self._set_bulk_mode(False))

            self.btn_mode_bulk = QPushButton("📋 Thêm Hàng Loạt (nhiều dòng)")
            self.btn_mode_bulk.setCheckable(True)
            self.btn_mode_bulk.setChecked(False)
            self.btn_mode_bulk.setMinimumHeight(32)
            self.btn_mode_bulk.clicked.connect(lambda: self._set_bulk_mode(True))

            mode_row.addWidget(self.btn_mode_single, 1)
            mode_row.addWidget(self.btn_mode_bulk, 1)
            root.addLayout(mode_row)

        self._single_panel = QWidget()
        form = QFormLayout(self._single_panel)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(7)

        init_yt_url = str(
            self.channel_data.get("channel_url")
            or self.account_data.get("youtube_channel_url")
            or ""
        ).strip()
        self._initial_yt_url = init_yt_url
        self._last_auto_yt_url = init_yt_url

        self.url = QLineEdit(init_yt_url)
        self.url.setPlaceholderText(
            "Dán 1 link kênh YouTube (@handle hoặc UC...)"
            if self.reserve
            else "Dán 1 link YouTube (trống = Nick Ngâm)"
        )

        self._yt_timer = QTimer(self)
        self._yt_timer.setSingleShot(True)
        self._yt_timer.setInterval(150)
        self._yt_timer.timeout.connect(lambda: self.fetch_youtube(silent=True))
        self.url.textChanged.connect(self._on_yt_url_changed)

        self.btn_read_yt = QPushButton("Đọc Kênh")
        self.btn_read_yt.setProperty("class", "btn-primary")
        self.btn_read_yt.clicked.connect(lambda: self.fetch_youtube(silent=False))

        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        url_row.addWidget(self.url, 1)
        url_row.addWidget(self.btn_read_yt)

        if self.reserve:
            last_c = (
                YouTubeChannelEditorDialog._LAST_RESERVE_COUNTRY
                or db_manager.get_meta("last_reserve_country", "")
                or default_country
                or "US"
            )
            init_cc = str(self.channel_data.get("country_code") or last_c).strip().upper()
            form.addRow("URL YouTube (*):", url_row)
        else:
            init_cc = str(
                self.account_data.get("group_country_code")
                or self.account_data.get("country_code")
                or extract_country_from_note(self.account_data.get("gpm_note") or "", default_country or "US")
            ).strip().upper()

            res_row = QHBoxLayout()
            res_row.setSpacing(6)
            self.combo_reserve = QComboBox()
            self.combo_reserve.setIconSize(QSize(26, 26))
            self.combo_reserve.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.btn_auto_pick_reserve = QPushButton("⚡ Tự Chọn 1 Kênh")
            self.btn_auto_pick_reserve.setProperty("class", "btn-primary")
            self.btn_auto_pick_reserve.setToolTip(
                "Chỉ tự chọn kênh chưa gắn nick và cùng quốc gia trong Kho Dự Phòng"
            )
            self.btn_auto_pick_reserve.clicked.connect(self.auto_pick_unused_reserve)

            btn_ref_res = QPushButton("↻")
            btn_ref_res.setFixedWidth(28)
            btn_ref_res.clicked.connect(lambda: self.populate_reserve_combo(self._current_active_country()))
            res_row.addWidget(self.combo_reserve, 1)
            res_row.addWidget(self.btn_auto_pick_reserve)
            res_row.addWidget(btn_ref_res)

            self.populate_reserve_combo(init_cc)
            self.combo_reserve.currentIndexChanged.connect(self._on_reserve_selected)

            form.addRow("Kho Dự Phòng:", res_row)
            form.addRow("Hoặc URL YT:", url_row)

        # KHUNG AVATAR + TÊN KÊNH + CHANNEL ID GỌN ĐẸP CHUẨN STUDIO
        ch_card = QFrame()
        ch_card.setStyleSheet("QFrame { background: #101822; border: 1px solid #1e2e40; border-radius: 8px; }")
        ch_lay = QHBoxLayout(ch_card)
        ch_lay.setContentsMargins(10, 8, 10, 8)
        ch_lay.setSpacing(10)

        self.lbl_avatar = QLabel("YT")
        self.lbl_avatar.setFixedSize(52, 52)
        self.lbl_avatar.setAlignment(Qt.AlignCenter)
        self.lbl_avatar.setStyleSheet(
            "background: #0b2232; color: #38bdf8; font-weight: 800; font-size: 14px; "
            "border: 1px solid #0284c7; border-radius: 11px;"
        )
        ch_lay.addWidget(self.lbl_avatar)

        meta_v = QVBoxLayout()
        meta_v.setSpacing(5)

        init_name = str(self.channel_data.get("name") or self.account_data.get("source_group_name") or "").strip()
        if init_name in ("—", "Chưa rõ"):
            init_name = ""
        self.name = QLineEdit(init_name)
        self.name.setPlaceholderText("Tên kênh YouTube (tự điền)")
        self.name.textChanged.connect(lambda _: self._check_duplicate_status())
        meta_v.addWidget(self.name)

        init_uc = str(self.channel_data.get("channel_id") or "").strip()
        self._initial_yt_metadata = (init_name, init_uc)
        self.channel_id = QLineEdit(init_uc)
        self.channel_id.setPlaceholderText("Channel ID: UC... (tự điền)")
        self.channel_id.setStyleSheet("font-family: Consolas, monospace; font-size: 11px; color: #38bdf8;")
        self.channel_id.textChanged.connect(lambda _: self._check_duplicate_status())
        meta_v.addWidget(self.channel_id)

        ch_lay.addLayout(meta_v, 1)
        form.addRow("Kênh nhận diện:", ch_card)

        self.yt_status_lbl = QLabel("Dán link YouTube để tự lấy Avatar, Tên kênh & Mã UC...")
        self.yt_status_lbl.setStyleSheet("color: #38bdf8; font-size: 11px;")
        form.addRow("Trạng thái:", self.yt_status_lbl)

        self.dup_status_lbl = QLabel("")
        self.dup_status_lbl.setWordWrap(True)
        self.dup_status_lbl.setStyleSheet("font-size: 11px;")
        form.addRow("Kiểm tra:", self.dup_status_lbl)

        root.addWidget(self._single_panel)

        # Khung dán nhiều link (mỗi dòng 1 link kênh YouTube) cho chế độ Thêm Hàng Loạt
        self._bulk_panel = QWidget()
        bv = QVBoxLayout(self._bulk_panel)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(6)

        lbl_bulk_hint = QLabel("Dán danh sách link kênh YouTube — <b>mỗi dòng 1 link</b> (@handle hoặc UC...). Kênh trùng sẽ tự bỏ qua:")
        lbl_bulk_hint.setWordWrap(True)
        lbl_bulk_hint.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        bv.addWidget(lbl_bulk_hint)

        self.txt_bulk_urls = QPlainTextEdit()
        self.txt_bulk_urls.setMinimumHeight(170)
        self.txt_bulk_urls.setPlaceholderText(
            "https://www.youtube.com/@KenhMot\n"
            "https://www.youtube.com/@KenhHai\n"
            "https://www.youtube.com/channel/UCxxxxxxxxxxxx"
        )
        self.txt_bulk_urls.setStyleSheet(
            "QPlainTextEdit { background: #0b121a; color: #f8fafc; border: 1px solid #1e2e40; "
            "border-radius: 6px; padding: 6px; font-family: Consolas, monospace; font-size: 11px; }"
        )
        self.txt_bulk_urls.textChanged.connect(self._on_bulk_text_changed)
        bv.addWidget(self.txt_bulk_urls)

        self.bulk_status_lbl = QLabel("Chưa nhập dòng link nào.")
        self.bulk_status_lbl.setStyleSheet("color: #38bdf8; font-size: 11px;")
        bv.addWidget(self.bulk_status_lbl)

        self.bulk_prog = QProgressBar()
        self.bulk_prog.setFixedHeight(16)
        self.bulk_prog.setVisible(False)
        bv.addWidget(self.bulk_prog)

        self._bulk_panel.setVisible(False)
        root.addWidget(self._bulk_panel)

        shared_form = QFormLayout()
        shared_form.setContentsMargins(0, 0, 0, 0)
        shared_form.setSpacing(7)

        self.txt_tags = QLineEdit(str(self.channel_data.get("default_hashtags") or ""))
        self.txt_tags.setPlaceholderText("#hashtag (tùy chọn — mặc định lấy Video Dài YouTube)")
        shared_form.addRow("Hashtag:", self.txt_tags)

        if self.reserve:
            self.country = QComboBox()
            self.country.setMinimumWidth(175)
            self.country.setPlaceholderText("Chọn mã quốc gia")
            self.country.setStyleSheet("font-weight: 800; color: #34d399; font-size: 13px;")
            self._reload_reserve_countries(init_cc)
            btn_countries = QPushButton("🌍 QG && VPN")
            btn_countries.clicked.connect(self.open_country_vpn_config)

            cc_row = QHBoxLayout()
            cc_row.setSpacing(6)
            cc_row.addWidget(self.country)
            cc_row.addWidget(btn_countries)
            cc_row.addStretch(1)
            shared_form.addRow("Mã Quốc Gia (*):", cc_row)
        else:
            is_edit_acc = bool(self.account_data.get("id"))
            self.phone_note = QLineEdit(str(self.account_data.get("phone_note") or ""))
            self.phone_note.setPlaceholderText("VD: Máy 01 / Lô 1")
            shared_form.addRow("Note ĐT:", self.phone_note)

            note_row = QHBoxLayout()
            note_row.setSpacing(6)
            self.note = QLineEdit(str(self.account_data.get("gpm_note") or ""))
            self.note.setPlaceholderText("VD: BL-1-1, US-27-1")
            self.note.textChanged.connect(self._on_note_changed)
            note_row.addWidget(self.note, 1)

            if is_edit_acc:
                self.note.setReadOnly(True)
                self.note.setStyleSheet("background-color: #141c24; color: #94a3b8; font-weight: bold;")
            else:
                btn_pick_gpm = QPushButton("Chọn GPM")
                btn_pick_gpm.clicked.connect(self._pick_single_gpm_profile)
                note_row.addWidget(btn_pick_gpm)

            shared_form.addRow("Note GPM (*):", note_row)

            self.lbl_auto_country = QLabel(f"Tự nhận diện từ Note: <b>[{init_cc}]</b>")
            self.lbl_auto_country.setStyleSheet("color: #34d399; font-size: 11px;")
            shared_form.addRow("Quốc gia:", self.lbl_auto_country)

            self._initial_tt_url = str(self.account_data.get("tiktok_url") or "").strip()
            self.tiktok_url = QLineEdit(self._initial_tt_url)
            self.tiktok_url.setPlaceholderText("Để trống được — tự quét & kiểm tra khi vào Chrome GPM!")
            self.tiktok_url.editingFinished.connect(self._auto_fetch_tiktok_if_needed)
            if is_edit_acc and self._initial_tt_url:
                self.tiktok_url.setReadOnly(True)
                self.tiktok_url.setStyleSheet("background-color: #141c24; color: #94a3b8;")

            self.btn_read_tt = QPushButton("Đọc TT")
            self.btn_read_tt.clicked.connect(lambda: self.fetch_tiktok(silent=False))
            tt_row = QHBoxLayout()
            tt_row.setSpacing(6)
            tt_row.addWidget(self.tiktok_url, 1)
            tt_row.addWidget(self.btn_read_tt)
            shared_form.addRow("Link TikTok:", tt_row)

            checked = self.account_data.get("views_30d_checked_at")
            init_tt_txt = (
                f"Followers: <b>{_fmt_short(self.tiktok_followers)}</b>  •  View 30D: <b>{_fmt_short(self.tiktok_views_7d) if checked else '?'}</b>"
                if (self.tiktok_followers or self.tiktok_views_7d or checked)
                else "Để trống — lần đầu vào Chrome đăng sẽ tự điền & đối chiếu link TikTok chuẩn"
            )
            self.tiktok_stats_lbl = QLabel(init_tt_txt)
            self.tiktok_stats_lbl.setStyleSheet("color: #34d399; font-size: 11px;")
            shared_form.addRow("Số liệu TT:", self.tiktok_stats_lbl)

        root.addLayout(shared_form)

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.btn_cancel = QPushButton("Hủy")
        self.btn_cancel.setMinimumHeight(40)
        self.btn_cancel.setFixedWidth(86)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)

        self.btn_save = QPushButton("💾 Lưu Kênh")
        self.btn_save.setProperty("class", "btn-success")
        self.btn_save.setDefault(True)
        self.btn_save.setMinimumHeight(40)
        self.btn_save.setStyleSheet(
            "QPushButton { background: #059669; color: #ffffff; border: 1px solid #10b981; "
            "border-radius: 7px; font-size: 13px; font-weight: 800; padding: 6px 18px; }"
            "QPushButton:hover { background: #10b981; }"
            "QPushButton:pressed { background: #047857; }"
        )
        self.btn_save.clicked.connect(self.on_save_clicked)

        bot.addWidget(self.btn_cancel)
        bot.addWidget(self.btn_save, 1)
        root.addLayout(bot)

        if is_add_reserve:
            self._update_mode_button_styles()

    def _update_mode_button_styles(self):
        active_css = (
            "QPushButton { background: #0f2d3f; color: #38bdf8; border: 1px solid #0284c7; "
            "border-radius: 6px; font-weight: 700; font-size: 12px; }"
        )
        idle_css = (
            "QPushButton { background: #101822; color: #94a3b8; border: 1px solid #1e2e40; "
            "border-radius: 6px; font-weight: 600; font-size: 12px; }"
            "QPushButton:hover { color: #e2e8f0; border-color: #334155; }"
        )
        if hasattr(self, "btn_mode_single"):
            self.btn_mode_single.setChecked(not self._bulk_mode)
            self.btn_mode_single.setStyleSheet(active_css if not self._bulk_mode else idle_css)
        if hasattr(self, "btn_mode_bulk"):
            self.btn_mode_bulk.setChecked(self._bulk_mode)
            self.btn_mode_bulk.setStyleSheet(active_css if self._bulk_mode else idle_css)

    def _set_bulk_mode(self, enabled: bool):
        if self._bulk_worker and self._bulk_worker.isRunning():
            return
        self._bulk_mode = bool(enabled)
        self._single_panel.setVisible(not self._bulk_mode)
        self._bulk_panel.setVisible(self._bulk_mode)
        self.btn_save.setText("💾 Thêm Hàng Loạt" if self._bulk_mode else "💾 Lưu Kênh")
        self._update_mode_button_styles()
        if self._bulk_mode:
            self._on_bulk_text_changed()
            self.txt_bulk_urls.setFocus()
        self.adjustSize()

    def _on_bulk_text_changed(self):
        lines = parse_bulk_youtube_lines(self.txt_bulk_urls.toPlainText())
        if not lines:
            self.bulk_status_lbl.setText("Chưa nhập dòng link nào.")
            self.bulk_status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        else:
            self.bulk_status_lbl.setText(f"Đã nhận <b>{len(lines)}</b> link kênh hợp lệ — kênh trùng trong kho sẽ tự động bỏ qua.")
            self.bulk_status_lbl.setStyleSheet("color: #34d399; font-size: 11px;")

    def _on_cancel_clicked(self):
        if self._bulk_worker and self._bulk_worker.isRunning():
            self._bulk_worker.cancel()
            self.bulk_status_lbl.setText("⏳ Đang dừng thêm hàng loạt...")
            return
        self.reject()

    def _start_bulk_save(self, c_code: str, tags: str):
        lines = parse_bulk_youtube_lines(self.txt_bulk_urls.toPlainText())
        if not lines:
            QMessageBox.warning(self, "Chưa có link", "Hãy dán ít nhất 1 dòng link kênh YouTube!")
            return

        YouTubeChannelEditorDialog._LAST_RESERVE_COUNTRY = c_code
        db_manager.set_meta("last_reserve_country", c_code)
        self._ensure_vpn_country_configured(c_code)

        self.btn_save.setEnabled(False)
        self.btn_save.setText("⏳ Đang thêm...")
        self.txt_bulk_urls.setReadOnly(True)
        if hasattr(self, "btn_mode_single"):
            self.btn_mode_single.setEnabled(False)
            self.btn_mode_bulk.setEnabled(False)
        self.bulk_prog.setVisible(True)
        self.bulk_prog.setRange(0, len(lines))
        self.bulk_prog.setValue(0)

        self._bulk_worker = _YtBulkAddWorker(lines, c_code, tags, self)
        self._bulk_worker.progress_sig.connect(self._on_bulk_progress)
        self._bulk_worker.done_sig.connect(self._on_bulk_done)
        self._bulk_worker.finished.connect(self._on_bulk_thread_finished)
        self._bulk_worker.start()

    def _on_bulk_progress(self, idx: int, total: int, raw_url: str, added: int, skipped: int, failed: int):
        self.bulk_prog.setValue(idx)
        short_u = raw_url if len(raw_url) <= 42 else (raw_url[:39] + "...")
        self.bulk_status_lbl.setText(
            f"⏳ Đang xử lý {idx}/{total}: {short_u}  |  ✅ +{added}  •  ⏭️ Trùng: {skipped}"
            + (f"  •  ⚠️ Lỗi: {failed}" if failed else "")
        )
        self.bulk_status_lbl.setStyleSheet("color: #38bdf8; font-size: 11px;")

    def _on_bulk_done(self, res: dict):
        added = int(res.get("added") or 0)
        skipped = int(res.get("skipped") or 0)
        failed = int(res.get("failed") or 0)
        self.btn_save.setEnabled(True)
        self.btn_save.setText("💾 Thêm Hàng Loạt")
        self.txt_bulk_urls.setReadOnly(False)
        if hasattr(self, "btn_mode_single"):
            self.btn_mode_single.setEnabled(True)
            self.btn_mode_bulk.setEnabled(True)
        self.bulk_prog.setValue(self.bulk_prog.maximum())
        self.bulk_status_lbl.setText(
            f"✅ Hoàn tất: Thêm mới <b>{added}</b> kênh  •  Bỏ qua trùng <b>{skipped}</b>"
            + (f"  •  Lỗi <b>{failed}</b>" if failed else "")
        )
        self.bulk_status_lbl.setStyleSheet("color: #10b981; font-size: 11px;")

        summary = f"✅ Đã thêm mới: {added} kênh\n⏭️ Bỏ qua (đã trùng): {skipped} kênh"
        if failed:
            summary += f"\n⚠️ Lỗi không lưu được: {failed} dòng"
        QMessageBox.information(self, "Kết Quả Thêm Hàng Loạt", summary)
        if added > 0:
            self.accept()

    def _on_bulk_thread_finished(self):
        w = self._bulk_worker
        self._bulk_worker = None
        if w is not None:
            try:
                w.deleteLater()
            except Exception:
                pass

    def _load_initial_avatar(self):
        av_p = str(self.channel_data.get("avatar_path") or self.account_data.get("group_avatar_path") or "").strip()
        if av_p:
            pix = QPixmap(av_p)
            if not pix.isNull():
                self.lbl_avatar.setStyleSheet("background: transparent; border: none;")
                self.lbl_avatar.setPixmap(_make_rounded_preview(pix, 52))

    def _current_active_country(self) -> str:
        if self.reserve:
            return self.country.currentData() or ""
        note_txt = self.note.text().strip() if hasattr(self, "note") else ""
        if self.account_data.get("id"):
            country = self.account_data.get("group_country_code") or self.account_data.get("country_code")
            if country:
                return country.strip().upper()
        return extract_country_from_note(note_txt, "US")

    def populate_reserve_combo(self, preferred_country: str = ""):
        if not hasattr(self, "combo_reserve"):
            return
        self.combo_reserve.blockSignals(True)
        self.combo_reserve.clear()

        is_edit = bool(self.account_data.get("id"))
        default_lbl = "— Giữ nguyên / Tự dán 1 link YouTube —" if is_edit else "— Tự dán 1 link YouTube (hoặc Nick Ngâm) —"
        self.combo_reserve.addItem(default_lbl, None)

        pref = (preferred_country or "").strip().upper()
        max_cycles = int(load_app_settings().get("max_channel_cycles", 3) or 3)
        reserves = [
            ch for ch in db_manager.list_youtube_channels(pool_status="reserve")
            if not ch.get("is_exhausted") and int(ch.get("cycle_count") or 0) < max_cycles and int(ch.get("active_accounts_count") or 0) == 0
        ]

        if not reserves:
            self.combo_reserve.addItem("(Kho dự phòng hiện đang trống)", None)
        else:
            reserves.sort(
                key=lambda r: (
                    0 if (pref and str(r.get("country_code") or "").upper() == pref) else 1,
                    str(r.get("country_code") or "").upper(),
                    int(r.get("cycle_count") or 0),
                )
            )
            for r in reserves:
                c = str(r.get("country_code") or "US").upper()
                star = "★ " if (pref and c == pref) else ""
                cyc = int(r.get("cycle_count") or 0)
                nm = str(r.get("name") or "Không tên").strip()
                niche = str(r.get("ai_niche") or "").strip()
                niche_tag = f"  •  {niche}" if niche else ""
                label = f"{star}[{c}] {nm} ({cyc}/{max_cycles}){niche_tag}"
                av_p = str(r.get("avatar_path") or "").strip()
                pix = get_rounded_avatar_pixmap(av_p, 26)
                if pix is not None and not pix.isNull():
                    self.combo_reserve.addItem(QIcon(pix), label, r)
                else:
                    self.combo_reserve.addItem(label, r)

        self.combo_reserve.blockSignals(False)

    def _reset_reserve_selection(self):
        self._auto_reserve_country = ""
        self.selected_reserve_id = None
        self.combo_reserve.setCurrentIndex(0)
        self._yt_timer.stop()
        self._last_auto_yt_url = self._initial_yt_url
        self.url.setText(self._initial_yt_url)
        self.name.setText(self._initial_yt_metadata[0])
        self.channel_id.setText(self._initial_yt_metadata[1])

    def auto_pick_unused_reserve(self) -> bool:
        if not hasattr(self, "combo_reserve"):
            return False
        pref_cc = self._current_active_country()
        prev_selected_id = self.selected_reserve_id
        self.populate_reserve_combo(pref_cc)

        candidates = []
        for idx in range(self.combo_reserve.count()):
            data = self.combo_reserve.itemData(idx)
            if isinstance(data, dict) and str(data.get("country_code") or "").strip().upper() == pref_cc:
                candidates.append((idx, data))

        if not candidates:
            if prev_selected_id:
                self._reset_reserve_selection()
            QMessageBox.information(
                self,
                "Hết kênh trong kho",
                f"Không còn nguồn YouTube [{pref_cc}] phù hợp. Không tự chọn kênh khác quốc gia.",
            )
            return False

        # Nếu đang chọn sẵn 1 kênh và còn kênh khác, ưu tiên xoay sang kênh khác khi bấm lại
        pool = [c for c in candidates if int(c[1]["id"]) != int(prev_selected_id or 0)] or candidates
        chosen_idx, chosen_data = pool[0]

        self.combo_reserve.setCurrentIndex(chosen_idx)
        self._auto_reserve_country = pref_cc
        c_cc = str(chosen_data.get("country_code") or "US").upper()
        c_name = str(chosen_data.get("name") or "Không tên").strip()
        self.yt_status_lbl.setText(f"⚡ Đã tự chọn kênh chưa gắn (cùng nước [{c_cc}]): <b>{c_name}</b>")
        self.yt_status_lbl.setStyleSheet("color: #10b981; font-size: 11px;")
        return True

    def _on_reserve_selected(self, _idx: int):
        self._auto_reserve_country = ""
        data = self.combo_reserve.currentData()
        if not data:
            self.selected_reserve_id = None
            return
        self.selected_reserve_id = int(data["id"])
        c_url = str(data.get("channel_url") or "").strip()
        c_id = str(data.get("channel_id") or "").strip()
        c_name = str(data.get("name") or "").strip()
        c_cc = str(data.get("country_code") or "US").upper()

        self._last_auto_yt_url = c_url
        self.url.setText(c_url)
        self.name.setText(c_name)
        self.channel_id.setText(c_id)
        av_p = str(data.get("avatar_path") or "").strip()
        pix = get_rounded_avatar_pixmap(av_p, 52)
        if pix is not None:
            self.lbl_avatar.setStyleSheet("background: transparent; border: none;")
            self.lbl_avatar.setPixmap(_make_rounded_preview(pix, 52))

        self.yt_status_lbl.setText(f"Đã chọn từ Kho Dự Phòng: <b>{c_name}</b> [{c_cc}]")
        self.yt_status_lbl.setStyleSheet("color: #10b981; font-size: 11px;")
        self._check_duplicate_status()

    def _on_yt_url_changed(self, text: str):
        clean_url = (text or "").strip()
        if hasattr(self, "combo_reserve") and self.selected_reserve_id:
            cur_data = self.combo_reserve.currentData()
            if cur_data and str(cur_data.get("channel_url") or "").strip() != clean_url:
                self.selected_reserve_id = None
                self.combo_reserve.blockSignals(True)
                self.combo_reserve.setCurrentIndex(0)
                self.combo_reserve.blockSignals(False)

        if clean_url and ("youtube.com" in clean_url.lower() or "youtu.be" in clean_url.lower() or clean_url.startswith(("@", "UC"))):
            if clean_url != self._last_auto_yt_url and clean_url != self._initial_yt_url:
                self._yt_timer.start(380)
        self._check_duplicate_status()

    def _on_note_changed(self, text: str):
        cc = extract_country_from_note(text, "")
        if self.selected_reserve_id and self._auto_reserve_country and self._auto_reserve_country != self._current_active_country():
            self._reset_reserve_selection()
        if hasattr(self, "lbl_auto_country"):
            disp = f"[{cc}]" if cc else "Mặc định [US]"
            self.lbl_auto_country.setText(f"Tự nhận diện từ Note: <b>{disp}</b>")
        if hasattr(self, "combo_reserve") and self.combo_reserve.currentIndex() == 0:
            self.populate_reserve_combo(cc or "US")
        self._check_duplicate_status()

    def _pick_single_gpm_profile(self):
        existing_ids = {str(a.get("gpm_id") or "").strip() for a in db_manager.get_all_tiktok_accounts()}
        profiles = [
            p for p in (gpm_service.list_profiles() or [])
            if str(p.get("id") or "").strip() and str(p.get("id") or "").strip() not in existing_ids
        ]
        if not profiles:
            QMessageBox.information(self, "GPM", "Không thấy Profile GPM mới nào chưa nhập.")
            return
        items = [f"{p.get('name')}  |  {p.get('id')}" for p in profiles]
        picked, ok = QInputDialog.getItem(self, "Chọn Profile GPMLogin", "Chọn Profile GPM:", items, 0, False)
        if ok and picked:
            idx = items.index(picked)
            prof = profiles[idx]
            self._picked_gpm_id = str(prof.get("id") or "").strip()
            nm = str(prof.get("name") or "").strip()
            self.note.setText(nm)
            if not self.phone_note.text().strip():
                self.phone_note.setText(nm)

    def _reload_reserve_countries(self, preferred: str):
        self.country.clear()
        for code, servers in sorted(load_country_map().items()):
            self.country.addItem(f"{code}  •  {len(servers)} máy chủ", code)
        self.country.setCurrentIndex(self.country.findData(preferred))

    def open_country_vpn_config(self):
        code = self._current_active_country()
        dlg = ManageCountriesDialog(self, select_code=code or None)
        accepted = dlg.exec() == QDialog.Accepted
        picked = dlg.get_selected_code() if accepted or dlg.last_added_code else code
        self._reload_reserve_countries(picked)

    def fetch_youtube(self, silent: bool = False):
        raw = self.url.text().strip()
        if not raw:
            if not silent:
                QMessageBox.warning(self, "Thiếu URL", "Hãy dán 1 link kênh YouTube hợp lệ!")
            return
        if self._yt_worker and self._yt_worker.isRunning():
            return

        self._last_auto_yt_url = raw
        self.btn_read_yt.setEnabled(False)
        self.yt_status_lbl.setText("<i>Đang đọc Avatar, Tên kênh & Mã UC...</i>")
        self.yt_status_lbl.setStyleSheet("color: #38bdf8; font-size: 11px;")

        self._yt_worker = _YtProbeWorker(raw, silent=silent, parent=self)
        self._yt_worker.done_sig.connect(self._on_yt_probe_done)
        self._yt_worker.start()

    def _on_yt_probe_done(self, ok: bool, orig_url: str, data: dict, av_bytes: bytes, err: str, silent: bool):
        self.btn_read_yt.setEnabled(True)
        if not ok:
            self.yt_status_lbl.setText(f"Chưa đọc tự động ({err[:45]}) — vẫn có thể tự nhập & Lưu.")
            self.yt_status_lbl.setStyleSheet("color: #f59e0b; font-size: 11px;")
            if not silent:
                QMessageBox.warning(self, "Không đọc được YouTube", err)
            return

        ch_name = data.get("name") or ""
        ch_id = data.get("channel_id") or ""
        canon = data.get("channel_url") or ""
        if ch_name:
            self.name.setText(ch_name)
        if ch_id:
            self.channel_id.setText(ch_id)
        if av_bytes:
            self._avatar_bytes = av_bytes
        if canon and canon != orig_url and "/watch?v=" in orig_url:
            self._last_auto_yt_url = canon
            self.url.setText(canon)
        if data.get("avatar_url"):
            self._avatar_url = data["avatar_url"]

        if av_bytes:
            pix = QPixmap()
            if pix.loadFromData(av_bytes) and not pix.isNull():
                self.lbl_avatar.setStyleSheet("background: transparent; border: none;")
                self.lbl_avatar.setPixmap(_make_rounded_preview(pix, 52))

        self.yt_status_lbl.setText(f"● Đã nhận diện: <b>{ch_name or 'Kênh YouTube'}</b> ({ch_id or 'OK'})")
        self.yt_status_lbl.setStyleSheet("color: #10b981; font-size: 11px;")
        self._check_duplicate_status()

    def _auto_fetch_tiktok_if_needed(self):
        if not hasattr(self, "tiktok_url"):
            return
        u = self.tiktok_url.text().strip()
        if u and u != getattr(self, "_last_auto_tt_url", ""):
            self._last_auto_tt_url = u
            self.fetch_tiktok(silent=True)

    def fetch_tiktok(self, silent: bool = False):
        if not hasattr(self, "tiktok_url"):
            return
        u = self.tiktok_url.text().strip()
        if not u:
            return
        if self._tt_worker and self._tt_worker.isRunning():
            return
        self.btn_read_tt.setEnabled(False)
        self.tiktok_stats_lbl.setText("<i>Đang quét Follow...</i>")
        self._tt_worker = _TtProbeWorker(u, silent=silent, parent=self)
        self._tt_worker.done_sig.connect(self._on_tt_probe_done)
        self._tt_worker.start()

    def _on_tt_probe_done(self, ok: bool, res: dict, err: str, _silent: bool):
        self.btn_read_tt.setEnabled(True)
        if not ok:
            self.tiktok_stats_lbl.setText(f"Chưa đọc được TikTok ({err[:40]})")
            self.tiktok_stats_lbl.setStyleSheet("color: #f87171; font-size: 11px;")
            return
        self.tiktok_followers = int(res.get("follower_count") or 0)
        canon = str(res.get("canonical_url") or "").strip()
        if canon and not self.tiktok_url.text().strip().startswith("http"):
            self.tiktok_url.setText(canon)
        self.tiktok_stats_lbl.setText(
            f"● {res.get('username', '')}  •  Followers: <b>{_fmt_short(self.tiktok_followers)}</b>  •  "
            f"View 30D: <b>chưa quét trong lần này</b>"
        )
        self.tiktok_stats_lbl.setStyleSheet("color: #10b981; font-size: 11px;")

    def _find_existing_yt_matches(self) -> Optional[Dict[str, Any]]:
        url = self.url.text().strip()
        cid = self.channel_id.text().strip()
        if not url and not cid:
            return None
        found = db_manager.find_youtube_channel_by_url_or_uc(url, cid)
        if not found:
            return None
        return db_manager.get_youtube_channel(int(found["id"]))

    def _check_duplicate_status(self):
        if not self.reserve:
            note = self.note.text().strip() if hasattr(self, "note") else ""
            if note:
                found_acc = db_manager.find_account_by_note(note)
                if found_acc and int(found_acc["id"]) != int(self.account_data.get("id") or 0):
                    self.dup_status_lbl.setText(f"Mã Note '{note}' đã tồn tại (sẽ bị chặn lưu)")
                    self.dup_status_lbl.setStyleSheet("color: #f87171; font-weight: bold; font-size: 11px;")
                    return

            if self.selected_reserve_id:
                self.dup_status_lbl.setText("● Kênh sạch từ Kho Dự Phòng (sẽ chuyển sang Active khi lưu)")
                self.dup_status_lbl.setStyleSheet("color: #10b981; font-weight: bold; font-size: 11px;")
                return

            ex_yt = self._find_existing_yt_matches()
            if ex_yt:
                full_list = [c for c in db_manager.list_youtube_channels() if int(c["id"]) == int(ex_yt["id"])]
                assigned_notes = (full_list[0].get("assigned_notes") if full_list else "") or ""
                if assigned_notes and assigned_notes.casefold() != note.casefold():
                    self.dup_status_lbl.setText(f"Kênh này đang gắn ở Note: {assigned_notes} (vẫn có thể lưu)")
                    self.dup_status_lbl.setStyleSheet("color: #f59e0b; font-weight: bold; font-size: 11px;")
                    return
                if ex_yt.get("pool_status") == "reserve":
                    self.dup_status_lbl.setText("Kênh đang có sẵn trong Kho Dự Phòng (Lưu sẽ gắn luôn)")
                    self.dup_status_lbl.setStyleSheet("color: #38bdf8; font-size: 11px;")
                    return
            elif not self.url.text().strip():
                self.dup_status_lbl.setText("Chưa dán link YouTube -> Lưu vào Kho Dự Phòng / Ngâm")
                self.dup_status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
                return
        else:
            ex_yt = self._find_existing_yt_matches()
            if ex_yt and int(ex_yt["id"]) != int(self.channel_data.get("id") or 0):
                full_list = [c for c in db_manager.list_youtube_channels() if int(c["id"]) == int(ex_yt["id"])]
                assigned_notes = (full_list[0].get("assigned_notes") if full_list else "") or ""
                where = f"Note: {assigned_notes}" if assigned_notes else "Kho Dự Phòng"
                self.dup_status_lbl.setText(f"Kênh đã có trong {where} (Lưu sẽ cập nhật)")
                self.dup_status_lbl.setStyleSheet("color: #f59e0b; font-weight: bold; font-size: 11px;")
                return

        self.dup_status_lbl.setText("")

    def _ensure_vpn_country_configured(self, country_code: str):
        code = (country_code or "").strip().upper()
        if not code or code == "VN":
            return
        cmap = load_country_map()
        if code not in cmap or not cmap.get(code):
            ans = QMessageBox.question(
                self,
                "Chưa gán ExpressVPN",
                f"Mã quốc gia '{code}' chưa được gán server ExpressVPN trong countries.txt!\n"
                f"Mở cấu hình ExpressVPN cho mã '{code}' ngay bây giờ?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if ans == QMessageBox.Yes:
                dlg = ManageCountriesDialog(self, select_code=code)
                dlg.exec()

    def on_save_clicked(self):
        try:
            self._save_channel_or_account()
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Chưa lưu được nguồn YouTube", str(exc))

    def _save_channel_or_account(self):
        fmode = "ONLY_LONG"
        tags = self.txt_tags.text().strip()
        raw_yt = self.url.text().strip()
        uc_id = self.channel_id.text().strip()
        yt_name = self.name.text().strip()

        if self.reserve:
            c_code = self._current_active_country()
            if not c_code or c_code not in load_country_map():
                self._reload_reserve_countries(c_code)
                QMessageBox.warning(self, "Thiếu Mã Quốc Gia", "Hãy chọn mã quốc gia trong danh sách hoặc thêm mã tại QG & VPN.")
                return
            if self._bulk_mode:
                self._start_bulk_save(c_code, tags)
                return
            if not raw_yt and not uc_id:
                QMessageBox.warning(self, "Thiếu Link YouTube", "Hãy dán 1 Link kênh YouTube hoặc Channel ID!")
                return

            ex_yt = self._find_existing_yt_matches()
            if ex_yt and int(ex_yt["id"]) != int(self.channel_data.get("id") or 0):
                if QMessageBox.question(
                    self,
                    "Kênh Đã Tồn Tại",
                    f"Kênh '{ex_yt.get('name') or raw_yt}' đã có trong CSDL. Cập nhật lại thông tin?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes,
                ) != QMessageBox.Yes:
                    return

            YouTubeChannelEditorDialog._LAST_RESERVE_COUNTRY = c_code
            db_manager.set_meta("last_reserve_country", c_code)
            self._ensure_vpn_country_configured(c_code)

            if self.channel_data.get("id"):
                cid = int(self.channel_data["id"])
                norm = normalize_youtube_input(raw_yt or uc_id)
                db_manager.update_youtube_channel(
                    cid,
                    channel_url=norm["channel_url"] or raw_yt,
                    channel_id=uc_id or norm["channel_id"],
                    name=yt_name or self.channel_data.get("name") or raw_yt,
                    country_code=c_code,
                    filter_mode=fmode,
                    default_hashtags=tags,
                )
            else:
                cid = db_manager.upsert_youtube_channel(
                    channel_url=raw_yt or uc_id,
                    name=yt_name,
                    channel_id=uc_id,
                    avatar_url=self._avatar_url,
                    country_code=c_code,
                    filter_mode=fmode,
                    default_hashtags=tags,
                    pool_status="reserve",
                )
            if cid:
                self._persist_cached_avatar_async(cid)
            if cid:
                try:
                    from core.ai_niche_analyzer import trigger_auto_analyze_youtube_source
                    trigger_auto_analyze_youtube_source(cid)
                except Exception:
                    pass
            self.accept()
            return

        note = self.note.text().strip()
        if not note:
            QMessageBox.warning(self, "Thiếu Mã Note", "Vui lòng nhập Mã Note GPM (VD: BL-1-1, US-01-1)!")
            return

        found_acc = db_manager.find_account_by_note(note)
        edit_acc_id = int(self.account_data.get("id") or 0)
        if found_acc and int(found_acc["id"]) != edit_acc_id:
            QMessageBox.critical(self, "Mã Note Bị Trùng", f"Mã Note '{note}' đã tồn tại trong danh sách!")
            return

        c_code = extract_country_from_note(note, "US")

        yt_db_id: Optional[int] = None
        if self.selected_reserve_id:
            yt_db_id = int(self.selected_reserve_id)
        elif raw_yt or uc_id:
            ex_yt = self._find_existing_yt_matches()
            if ex_yt:
                full_list = [c for c in db_manager.list_youtube_channels() if int(c["id"]) == int(ex_yt["id"])]
                assigned_notes = (full_list[0].get("assigned_notes") if full_list else "") or ""
                if assigned_notes and assigned_notes.casefold() != note.casefold():
                    if QMessageBox.question(
                        self,
                        "Trùng Kênh YouTube",
                        f"Kênh '{ex_yt.get('name') or raw_yt}' đang gắn ở Note: {assigned_notes}.\nVẫn gắn tiếp cho '{note}'?",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.Yes,
                    ) != QMessageBox.Yes:
                        return
            yt_db_id = db_manager.upsert_youtube_channel(
                channel_url=raw_yt or uc_id,
                name=yt_name,
                channel_id=uc_id,
                avatar_url=self._avatar_url,
                country_code=c_code,
                filter_mode=fmode,
                default_hashtags=tags,
                pool_status="assigned",
            )
            if yt_db_id:
                self._persist_cached_avatar_async(yt_db_id)
            if yt_db_id:
                try:
                    from core.ai_niche_analyzer import trigger_auto_analyze_youtube_source
                    trigger_auto_analyze_youtube_source(yt_db_id)
                except Exception:
                    pass

        if yt_db_id:
            source = db_manager.get_youtube_channel(yt_db_id)
            if not source:
                raise ValueError("Nguồn YouTube đã bị xóa. Hãy chọn lại nguồn.")
            c_code = source.get("country_code") or c_code
        self._ensure_vpn_country_configured(c_code)
        phone_val = self.phone_note.text().strip() or note
        tt_val = self.tiktok_url.text().strip()

        if edit_acc_id:
            cur_yt_id = self.account_data.get("youtube_channel_id")
            db_manager.update_tiktok_account(
                edit_acc_id,
                phone_note=phone_val,
                tiktok_url=tt_val,
                youtube_channel_id=yt_db_id if yt_db_id != cur_yt_id else "NO_CHANGE",
                country_code=c_code if not yt_db_id else None,
                followers=self.tiktok_followers,
            )
            if yt_db_id != cur_yt_id and not yt_db_id:
                db_manager.update_tiktok_account(edit_acc_id, status="reserve")
        else:
            gpm_id = self._picked_gpm_id or note
            db_manager.add_tiktok_account(
                phone_note=phone_val,
                gpm_note=note,
                gpm_id=gpm_id,
                youtube_channel_id=yt_db_id,
                tiktok_url=tt_val,
                country_code=c_code,
                followers=self.tiktok_followers,
                status="running" if yt_db_id else "reserve",
            )

        self.accept()

    def _persist_cached_avatar_async(self, channel_db_id: int):
        """Ghi ngay avatar đã tải sẵn lúc probe (0ms) hoặc tải nền nếu chưa có — không làm đơ nút Lưu."""
        import os as _os
        import threading as _th
        from config.settings import AVATARS_DIR

        av_bytes = getattr(self, "_avatar_bytes", b"")
        if av_bytes and len(av_bytes) > 300:
            try:
                AVATARS_DIR.mkdir(parents=True, exist_ok=True)
                dst = AVATARS_DIR / f"yt_ch_{int(channel_db_id)}.jpg"
                tmp = AVATARS_DIR / f".tmp_yt_ch_{int(channel_db_id)}.jpg"
                tmp.write_bytes(av_bytes)
                _os.replace(str(tmp), str(dst))
                db_manager.update_youtube_channel(channel_db_id, avatar_path=str(dst))
                return
            except Exception:
                pass
        if self._avatar_url:
            url_copy = str(self._avatar_url)

            def _bg_dl():
                saved_av = download_channel_avatar(url_copy, channel_db_id)
                if saved_av:
                    db_manager.update_youtube_channel(channel_db_id, avatar_path=saved_av)

            _th.Thread(target=_bg_dl, daemon=True).start()

    def closeEvent(self, event):
        if self._bulk_worker is not None:
            try:
                if self._bulk_worker.isRunning():
                    self._bulk_worker.cancel()
                    self._bulk_worker.wait(3000)
            except RuntimeError:
                pass
        for attr in ("_yt_worker", "_tt_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    if w.isRunning():
                        w.wait(2000)
                except RuntimeError:
                    pass
        super().closeEvent(event)
