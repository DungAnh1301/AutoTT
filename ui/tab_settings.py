# -*- coding: utf-8 -*-
"""
Tab 5: Cấu Hình Hệ Thống — v1.2 Zero-Scroll 2x2 Grid Dashboard (`ui/tab_settings.py`):
- Khôi phục 100% khung ExpressVPN & Mã Quốc Gia chuẩn Tool Up Xào (`🌍 QG & VPN`, `🛡️ VPN GPM`, `⚡ Quét CLI`, `🔍 Check`, `🛑 Ngắt VPN`).
- Bố cục Lưới 2x2 siêu gọn: hiển thị trọn vẹn trên 1 màn hình, KHÔNG cần thanh cuộn dọc lênh khênh!
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config.settings import (
    BACKUPS_DIR,
    DEFAULT_AI_PROMPT_TEMPLATE,
    YOUTUBE_COOKIE_FILE,
    load_app_settings,
    save_app_settings,
)
from core.ai_title_writer import discover_local_clis, invoke_single_cli_engine
from core.gpm_service import auto_detect_gpm_url, gpm_service
from core.gpu_checker import get_gpu_status_summary, resolve_ffmpeg_binary
from core.telegram_notifier import telegram_notifier
from core.vpn_manager import (
    disconnect_vpn,
    ensure_gpm_only_split_tunnel,
    find_expressvpn_cli,
    get_current_vpn_status,
    load_country_map,
)
from core.yt_downloader import ensure_deno_binary, get_active_youtube_cookie_file
from data.db_manager import db_manager
from ui.dialog_manage_countries import ManageCountriesDialog


class _CliTestWorker(QThread):
    done_sig = Signal(bool, str, str)

    def __init__(self, engine_key: str, timeout_sec: int, parent=None):
        super().__init__(parent)
        self.engine_key = engine_key
        self.timeout_sec = timeout_sec

    def run(self):
        sample_prompt = (
            "Rewrite into ONE short viral Polish video title (45-65 chars) + 5 Polish hashtags, "
            "single line only, no quotes: \"Niesamowite odkrycie archeologów pod starą kamienicą w Krakowie\""
        )
        ok, line, info = invoke_single_cli_engine(self.engine_key, sample_prompt, timeout_sec=self.timeout_sec)
        self.done_sig.emit(ok, line, info)


class TabSettings(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._cli_test_worker = None
        self.init_ui()
        self.load_values()

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(8)

        # =================================================================
        # CARD 1 (TOP-LEFT): EXPRESSVPN & QUỐC GIA (CHUẨN TOOL UP XÀO)
        # =================================================================
        gb_vpn = QGroupBox("🌍 1. ExpressVPN & Mã Quốc Gia (Chuẩn Tool Up Xào)")
        v_vpn = QVBoxLayout(gb_vpn)
        v_vpn.setSpacing(6)

        vpn_top = QHBoxLayout()
        btn_open_cc = QPushButton("🌍 Quản Lý QG & Server VPN")
        btn_open_cc.setProperty("class", "btn-primary")
        btn_open_cc.clicked.connect(self.open_vpn_country_manager)
        vpn_top.addWidget(btn_open_cc)

        btn_gpm_split = QPushButton("🛡️ VPN-Only GPM")
        btn_gpm_split.setToolTip("Chỉ cho trình duyệt GPM đi qua ExpressVPN, máy tính cá nhân đi mạng nhà VN")
        btn_gpm_split.clicked.connect(self.on_sync_gpm_split)
        vpn_top.addWidget(btn_gpm_split)

        btn_disc = QPushButton("🛑 Ngắt VPN")
        btn_disc.setProperty("class", "btn-danger")
        btn_disc.clicked.connect(self.on_disconnect_vpn)
        vpn_top.addWidget(btn_disc)
        vpn_top.addStretch()
        v_vpn.addLayout(vpn_top)

        cli_path_row = QHBoxLayout()
        self.txt_vpn_cli = QLineEdit()
        self.txt_vpn_cli.setPlaceholderText("Đường dẫn expressvpnctl.exe...")
        cli_path_row.addWidget(self.txt_vpn_cli, 1)

        btn_browse_vpn = QPushButton("📂")
        btn_browse_vpn.setFixedWidth(30)
        btn_browse_vpn.clicked.connect(self.on_browse_vpn_cli)
        cli_path_row.addWidget(btn_browse_vpn)

        btn_scan_vpn = QPushButton("⚡ Quét CLI")
        btn_scan_vpn.clicked.connect(self.on_auto_detect_vpn)
        cli_path_row.addWidget(btn_scan_vpn)

        btn_chk_vpn = QPushButton("🔍 Check")
        btn_chk_vpn.clicked.connect(self.on_check_vpn_status)
        cli_path_row.addWidget(btn_chk_vpn)
        v_vpn.addLayout(cli_path_row)

        self.chk_auto_vpn = QCheckBox("Tự động kết nối ExpressVPN theo quốc gia kênh khi chạy Upload / mở GPM")
        self.chk_auto_vpn.setChecked(True)
        v_vpn.addWidget(self.chk_auto_vpn)

        self.lbl_vpn_status = QLabel("")
        self.lbl_vpn_status.setWordWrap(True)
        self.lbl_vpn_status.setStyleSheet("color: #34d399; font-size: 11px;")
        v_vpn.addWidget(self.lbl_vpn_status)
        v_vpn.addStretch()
        grid.addWidget(gb_vpn, 0, 0)

        # =================================================================
        # CARD 2 (TOP-RIGHT): CLI AI LOCAL & GPM / GPU
        # =================================================================
        gb_cli = QGroupBox("🤖 2. CLI AI Local (0% API Key) & Môi Trường GPM / GPU")
        f_cli = QFormLayout(gb_cli)
        f_cli.setSpacing(6)

        gpm_row = QHBoxLayout()
        self.txt_gpm_url = QLineEdit()
        gpm_row.addWidget(self.txt_gpm_url, 1)
        btn_detect_gpm = QPushButton("⚡ Quét Port GPM")
        btn_detect_gpm.clicked.connect(self.on_detect_gpm)
        gpm_row.addWidget(btn_detect_gpm)
        f_cli.addRow("GPM API:", gpm_row)

        cli_row = QHBoxLayout()
        self.cbo_cli_pref = QComboBox()
        self._populate_ai_engine_choices()
        cli_row.addWidget(self.cbo_cli_pref, 1)

        cli_row.addWidget(QLabel("Timeout:"))
        self.spin_cli_timeout = QSpinBox()
        self.spin_cli_timeout.setRange(8, 60)
        self.spin_cli_timeout.setSuffix("s")
        self.spin_cli_timeout.setValue(22)
        cli_row.addWidget(self.spin_cli_timeout)

        self.btn_test_cli = QPushButton("🧪 Test AI")
        self.btn_test_cli.setProperty("class", "btn-primary")
        self.btn_test_cli.clicked.connect(self.on_test_selected_cli)
        cli_row.addWidget(self.btn_test_cli)
        f_cli.addRow("Nguồn AI:", cli_row)

        sheet_row = QHBoxLayout()
        self.txt_ai_sheet_url = QLineEdit()
        self.txt_ai_sheet_url.setPlaceholderText("Link Google Sheet chứa API Key dùng chung (tùy chọn — để trống tự đọc Codex config)")
        sheet_row.addWidget(self.txt_ai_sheet_url, 1)
        btn_sync_sheet = QPushButton("🔄 Nạp Key")
        btn_sync_sheet.setToolTip("Tải ngay danh sách API Key dùng chung từ Google Sheet (hỗ trợ cả xingchiapi Sol & agentrouter DeepSeek)")
        btn_sync_sheet.clicked.connect(self.on_sync_ai_sheet)
        sheet_row.addWidget(btn_sync_sheet)

        self.btn_install_codex = QPushButton("⬇️ Cài Codex")
        self.btn_install_codex.setToolTip("Tự động cài đặt Codex CLI (@openai/codex) cho máy mới để chạy Sol (xingchiapi) & DeepSeek (agentrouter)")
        self.btn_install_codex.clicked.connect(self.on_install_codex_cli)
        sheet_row.addWidget(self.btn_install_codex)
        f_cli.addRow("Sheet API:", sheet_row)

        self.txt_cli_prompt = QPlainTextEdit()
        self.txt_cli_prompt.setMaximumHeight(68)
        f_cli.addRow("Prompt:", self.txt_cli_prompt)

        cyc_row = QHBoxLayout()
        self.spin_max_cycles = QSpinBox()
        self.spin_max_cycles.setRange(1, 20)
        self.spin_max_cycles.setValue(3)
        cyc_row.addWidget(self.spin_max_cycles)
        self.lbl_diag = QLabel("")
        self.lbl_diag.setStyleSheet("color: #38bdf8; font-size: 11px;")
        cyc_row.addWidget(self.lbl_diag, 1)
        f_cli.addRow("Đời nick/Kênh:", cyc_row)
        grid.addWidget(gb_cli, 0, 1)

        # =================================================================
        # CARD 3 (BOTTOM-LEFT): COOKIE YOUTUBE (FIREFOX ZERO-ROTATION)
        # =================================================================
        gb_yt = QGroupBox("🍪 3. Cookie YouTube (Firefox 1 Lần Dùng Mãi - Zero-Rotation)")
        v_yt = QVBoxLayout(gb_yt)
        v_yt.setSpacing(6)

        yt_top = QHBoxLayout()
        self.txt_cookie_path = QLineEdit()
        yt_top.addWidget(self.txt_cookie_path, 1)
        self.btn_ff_cookie = QPushButton("🦊 Lấy Cookie (Firefox)")
        self.btn_ff_cookie.setProperty("class", "btn-success")
        self.btn_ff_cookie.setToolTip(
            "Mở Firefox cô lập để đăng nhập YouTube 1 lần -> tự xuất cookies.txt chuẩn Zero-Rotation và xóa profile ngay để cookie sống siêu lâu!"
        )
        self.btn_ff_cookie.clicked.connect(self.on_harvest_youtube_cookie_firefox)
        yt_top.addWidget(self.btn_ff_cookie)

        btn_pick_cookie = QPushButton("📂 File")
        btn_pick_cookie.setToolTip("Chọn file cookies.txt có sẵn trên máy")
        btn_pick_cookie.clicked.connect(self.on_pick_cookie_file)
        yt_top.addWidget(btn_pick_cookie)
        v_yt.addLayout(yt_top)

        self.lbl_ff_status = QLabel("💡 Bấm '🦊 Lấy Cookie (Firefox)' -> đăng nhập YouTube 1 lần, tool tự lấy cookie Zero-Rotation sống lâu (không bị chết nhanh như Chrome).")
        self.lbl_ff_status.setWordWrap(True)
        self.lbl_ff_status.setStyleSheet("color: #34d399; font-size: 11px;")
        v_yt.addWidget(self.lbl_ff_status)

        self.txt_cookie_raw = QPlainTextEdit()
        self.txt_cookie_raw.setPlaceholderText("# Netscape HTTP Cookie File\nBấm '🦊 Lấy Cookie (Firefox)' hoặc dán nội dung cookies.txt YouTube vào đây...")
        v_yt.addWidget(self.txt_cookie_raw, 1)
        grid.addWidget(gb_yt, 1, 0)

        # =================================================================
        # CARD 4 (BOTTOM-RIGHT): TELEGRAM, BACKUP & SAVE
        # =================================================================
        gb_tele = QGroupBox("📲 4. Telegram, Sao Lưu SQLite & Lưu Cấu Hình")
        v_tele = QVBoxLayout(gb_tele)
        v_tele.setSpacing(6)

        f_tele = QFormLayout()
        f_tele.setSpacing(6)
        self.txt_tele_token = QLineEdit()
        self.txt_tele_token.setPlaceholderText("123456789:AAH...")
        f_tele.addRow("Bot Token:", self.txt_tele_token)

        tele_row = QHBoxLayout()
        self.txt_tele_chat = QLineEdit()
        self.txt_tele_chat.setPlaceholderText("-100xxxxxxxxxx")
        tele_row.addWidget(self.txt_tele_chat, 1)
        btn_test_tele = QPushButton("📨 Test")
        btn_test_tele.clicked.connect(self.on_test_telegram)
        tele_row.addWidget(btn_test_tele)
        f_tele.addRow("Chat ID:", tele_row)
        v_tele.addLayout(f_tele)

        self.lbl_clis_found = QLabel("")
        self.lbl_clis_found.setWordWrap(True)
        self.lbl_clis_found.setStyleSheet("font-size: 11px; color: #94a3b8;")
        v_tele.addWidget(self.lbl_clis_found)

        upd_row = QHBoxLayout()
        self.chk_auto_update = QCheckBox("Tự động kiểm tra và cập nhật khi mở AutoTT")
        self.chk_auto_update.setChecked(True)
        upd_row.addWidget(self.chk_auto_update, 1)
        self.btn_check_update = QPushButton("🔄 Kiểm tra cập nhật")
        self.btn_check_update.clicked.connect(self.on_check_update)
        upd_row.addWidget(self.btn_check_update)
        v_tele.addLayout(upd_row)

        v_tele.addStretch()

        bot_act = QHBoxLayout()
        btn_backup = QPushButton("💾 Backup DB")
        btn_backup.clicked.connect(self.on_manual_backup)
        bot_act.addWidget(btn_backup)

        btn_open_bk = QPushButton("📂 Thư Mục Backup")
        btn_open_bk.clicked.connect(lambda: os.startfile(str(BACKUPS_DIR)))
        bot_act.addWidget(btn_open_bk)

        bot_act.addStretch()

        btn_save = QPushButton("💾 LƯU CẤU HÌNH")
        btn_save.setProperty("class", "btn-success")
        btn_save.setMinimumHeight(32)
        btn_save.setMinimumWidth(145)
        btn_save.clicked.connect(self.on_save)
        bot_act.addWidget(btn_save)
        v_tele.addLayout(bot_act)
        grid.addWidget(gb_tele, 1, 1)

        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 1)
        root.addLayout(grid, 1)

    def _populate_ai_engine_choices(self):
        cur = self.cbo_cli_pref.currentData() if self.cbo_cli_pref.count() > 0 else None
        clis = discover_local_clis()
        self.cbo_cli_pref.blockSignals(True)
        self.cbo_cli_pref.clear()
        self.cbo_cli_pref.addItem("🧠 Sol (XingchiAPI mặc định)", "cli_auto")
        if clis.get("cli_agy"):
            self.cbo_cli_pref.addItem("🚀 Antigravity CLI (agy)", "cli_agy")
        if clis.get("cli_gemini"):
            self.cbo_cli_pref.addItem("✨ Gemini CLI", "cli_gemini")
        idx = self.cbo_cli_pref.findData(cur) if cur else 0
        self.cbo_cli_pref.setCurrentIndex(idx if idx >= 0 else 0)
        self.cbo_cli_pref.blockSignals(False)

    def load_values(self):
        self._populate_ai_engine_choices()
        s = load_app_settings()
        self.txt_gpm_url.setText(str(s.get("gpm_url") or ""))
        self.txt_vpn_cli.setText(str(s.get("expressvpn_cli") or find_expressvpn_cli()))
        self.chk_auto_vpn.setChecked(bool(s.get("auto_vpn_on_upload", True)))
        self.txt_cookie_path.setText(str(s.get("youtube_cookie_file") or YOUTUBE_COOKIE_FILE))

        pref = str(s.get("cli_preferred_engine") or "cli_auto")
        idx_p = self.cbo_cli_pref.findData(pref)
        if idx_p >= 0:
            self.cbo_cli_pref.setCurrentIndex(idx_p)

        self.spin_cli_timeout.setValue(int(s.get("cli_timeout_sec", 22) or 22))
        self.txt_ai_sheet_url.setText(str(s.get("ai_sheet_url") or ""))
        self.txt_cli_prompt.setPlainText(str(s.get("cli_custom_prompt") or DEFAULT_AI_PROMPT_TEMPLATE))
        self.spin_max_cycles.setValue(int(s.get("max_channel_cycles", 3) or 3))
        self.txt_tele_token.setText(str(s.get("tele_bot_token") or ""))
        self.txt_tele_chat.setText(str(s.get("tele_chat_id") or ""))
        self.chk_auto_update.setChecked(bool(s.get("auto_update_check", True)))

        active_ck = get_active_youtube_cookie_file()
        if active_ck and Path(active_ck).is_file():
            try:
                self.txt_cookie_raw.setPlainText(Path(active_ck).read_text(encoding="utf-8", errors="ignore"))
            except Exception:
                pass
        self.refresh_diagnostics()

    def refresh_diagnostics(self):
        deno_p = ensure_deno_binary()
        ff_p = resolve_ffmpeg_binary()
        gpu_s = get_gpu_status_summary()
        ck = get_active_youtube_cookie_file()
        self.lbl_diag.setText(
            f"{'🟢 Deno' if deno_p else '🔴 Deno'} · {'🟢 FFmpeg' if ff_p else '🔴 FFmpeg'} · "
            f"{gpu_s} · {'🟢 Cookie' if ck else '🟡 0 Cookie'}"
        )

        cmap = load_country_map()
        cli_p = self.txt_vpn_cli.text().strip() or find_expressvpn_cli()
        cli_ok = bool(cli_p and os.path.exists(cli_p))
        self.lbl_vpn_status.setText(
            f"{'🟢 ExpressVPN CLI OK' if cli_ok else '🟡 Chưa thấy ExpressVPN CLI'} — "
            f"Đã nạp <b>{len(cmap)}</b> mã quốc gia ({', '.join(list(sorted(cmap.keys()))[:10])}...)"
        )

        clis = discover_local_clis()
        found_names = [
            name for name, key in [("codex (Sol)", "cli_sol"), ("agy", "cli_agy"), ("gemini", "cli_gemini")]
            if clis.get(key)
        ]
        from core.ai_title_writer import read_codex_web_api_config
        codex_api = read_codex_web_api_config()
        api_tag = (
            f"🟢 Codex Web API ({codex_api['model']} @ {codex_api['base_url'].replace('https://', '')})"
            if codex_api else "🟡 Chưa có Codex Web API"
        )
        sheet_tag = " · 🟢 Sheet API" if self.txt_ai_sheet_url.text().strip() else ""
        self.lbl_clis_found.setText(
            f"🌐 {api_tag}{sheet_tag}<br>🤖 CLI trên máy: <b>{', '.join(found_names) if found_names else 'Chưa phát hiện'}</b>"
        )

    def on_install_codex_cli(self):
        from core.ai_title_writer import discover_local_clis, install_codex_cli

        existing = discover_local_clis().get("cli_sol")
        if existing:
            QMessageBox.information(self, "Codex CLI sẵn sàng", f"✅ Máy đã cài sẵn Codex CLI:\n{existing}")
            return

        if getattr(self, "_codex_inst_w", None) and self._codex_inst_w.isRunning():
            return

        self.btn_install_codex.setEnabled(False)
        self.btn_install_codex.setText("⏳ Đang cài...")

        class _CodexInstWorker(QThread):
            prog_sig = Signal(str)
            done_sig = Signal(dict)

            def run(self_w):
                res = install_codex_cli(progress_cb=self_w.prog_sig.emit)
                self_w.done_sig.emit(res)

        self._codex_inst_w = _CodexInstWorker(self)
        self._codex_inst_w.prog_sig.connect(lambda m: self.lbl_clis_found.setText(m))
        self._codex_inst_w.done_sig.connect(self._on_codex_installed)
        self._codex_inst_w.start()

    def _on_codex_installed(self, res: dict):
        self.btn_install_codex.setEnabled(True)
        self.btn_install_codex.setText("⬇️ Cài Codex")
        self.refresh_diagnostics()
        if res.get("success"):
            QMessageBox.information(self, "Cài Codex CLI thành công", str(res.get("message") or "OK"))
        else:
            QMessageBox.warning(self, "Lỗi cài Codex CLI", str(res.get("message") or "Thất bại"))

    def on_sync_ai_sheet(self):
        from core.ai_title_writer import fetch_sheet_api_pool
        from core.cloud_sync import DEFAULT_CLOUD_SYNC_URL, pull_cloud_state

        url = self.txt_ai_sheet_url.text().strip() or DEFAULT_CLOUD_SYNC_URL
        self.txt_ai_sheet_url.setText(url)
        if "script.google.com" in url:
            res = pull_cloud_state(url=url, force_overwrite_cookie=False)
            if res.get("ok"):
                save_app_settings({"ai_sheet_url": url})
                self.load_values()
                QMessageBox.information(
                    self,
                    "☁️ Đồng bộ ReviewVideoPro_Sync thành công",
                    f"✅ Đã kéo từ kho dùng chung ReviewVideoPro_Sync:\n"
                    f"• Codex / Sol API Keys: {len(res.get('api_keys') or [])} key\n"
                    f"• Claude API Keys: {len(res.get('claude_keys') or [])} key\n"
                    f"• Cookie YouTube sống: {res.get('cookies_count', 0)} cookie"
                    + (f"\n• Đã tự nạp cookie của: {res['cookie_owner_applied']}" if res.get("cookie_owner_applied") else ""),
                )
            else:
                QMessageBox.warning(self, "Lỗi đồng bộ Cloud Sync", str(res.get("error") or "Không kết nối được."))
            return

        entries = fetch_sheet_api_pool(url, force_refresh=True)
        if entries:
            save_app_settings({"ai_sheet_url": url})
            self.refresh_diagnostics()
            QMessageBox.information(
                self,
                "Nạp Key Sheet thành công",
                f"✅ Đã nạp thành công {len(entries)} API Key từ Google Sheet!\n"
                f"Endpoint mặc định: {entries[0]['base_url']} ({entries[0]['model']})",
            )
        else:
            QMessageBox.warning(
                self,
                "Không đọc được Sheet",
                "Không tìm thấy API Key hợp lệ trong Google Sheet.\nKiểm tra lại quyền chia sẻ (Bất kỳ ai có liên kết -> Người xem)!",
            )

    def open_vpn_country_manager(self):
        dlg = ManageCountriesDialog(self)
        if dlg.exec() == QDialog.Accepted or dlg.last_added_code:
            self.refresh_diagnostics()
            win = self.window()
            if hasattr(win, "_notify_countries_updated"):
                win._notify_countries_updated()

    def on_browse_vpn_cli(self):
        p, _ = QFileDialog.getOpenFileName(self, "Chọn expressvpnctl.exe", r"C:\Program Files", "Executable (*.exe)")
        if p:
            self.txt_vpn_cli.setText(p)
            save_app_settings({"expressvpn_cli": p})
            self.refresh_diagnostics()

    def on_auto_detect_vpn(self):
        found = find_expressvpn_cli()
        self.txt_vpn_cli.setText(found)
        if os.path.exists(found):
            save_app_settings({"expressvpn_cli": found})
            QMessageBox.information(self, "ExpressVPN CLI", f"✅ Đã dò thấy ExpressVPN CLI tại:\n{found}")
        else:
            QMessageBox.warning(self, "Chưa thấy", "Không tìm thấy expressvpnctl.exe trên máy.")
        self.refresh_diagnostics()

    def on_check_vpn_status(self):
        st = get_current_vpn_status()
        if not st.get("installed"):
            QMessageBox.warning(self, "ExpressVPN", "Chưa tìm thấy ExpressVPN CLI.")
            return
        QMessageBox.information(
            self,
            "Trạng thái ExpressVPN",
            f"Kết nối: {'🟢 Đang bật' if st.get('connected') else '⚪ Đang tắt'}\n\nChi tiết:\n{st.get('raw') or st.get('error', '')}",
        )

    def on_disconnect_vpn(self):
        res = disconnect_vpn()
        QMessageBox.information(self, "ExpressVPN", res.get("message", ""))
        self.refresh_diagnostics()

    def on_sync_gpm_split(self):
        res = ensure_gpm_only_split_tunnel(force_switch_from_bypass=True)
        if res.get("success"):
            QMessageBox.information(self, "VPN-Only GPM", res.get("message", "Đã tối ưu VPN-Only cho GPM!"))
        else:
            QMessageBox.warning(self, "VPN-Only GPM", res.get("message", "Chưa thể cập nhật Split-Tunnel."))

    def on_test_selected_cli(self):
        prev_w = getattr(self, "_cli_test_worker", None)
        if prev_w is not None:
            try:
                if prev_w.isRunning():
                    return
            except RuntimeError:
                self._cli_test_worker = None
        eng = self.cbo_cli_pref.currentData() or "cli_auto"
        if eng == "cli_auto":
            eng = "cli_sol"
        self.btn_test_cli.setEnabled(False)
        self.btn_test_cli.setText("⏳...")
        w = _CliTestWorker(eng, int(self.spin_cli_timeout.value()), self)
        self._cli_test_worker = w
        w.done_sig.connect(self._on_cli_test_done)
        w.finished.connect(lambda _w=w: setattr(self, "_cli_test_worker", None) if getattr(self, "_cli_test_worker", None) is _w else None)
        w.finished.connect(w.deleteLater)
        w.start()

    def _on_cli_test_done(self, ok: bool, line: str, info: str):
        self.btn_test_cli.setEnabled(True)
        self.btn_test_cli.setText("🧪 Test CLI")
        if ok:
            QMessageBox.information(self, "CLI Hoạt Động Ngon Lành!", f"✅ {info}\n\nTiêu đề mẫu sinh ra:\n{line}")
        else:
            QMessageBox.warning(self, "CLI Chưa Phản Hồi", f"⚠️ {info}")

    def on_detect_gpm(self):
        found = auto_detect_gpm_url()
        if found:
            self.txt_gpm_url.setText(found)
            gpm_service.base_url = found
            save_app_settings({"gpm_url": found})
            QMessageBox.information(self, "Đã tìm thấy GPM", f"✅ Kết nối GPMLogin thành công tại: {found}")
        else:
            QMessageBox.warning(self, "Chưa thấy GPM", "Không phát hiện cổng GPMLogin đang mở.")

    def on_harvest_youtube_cookie_firefox(self):
        from core.firefox_cookie_harvester import (
            capture_cookies_via_firefox,
            find_firefox_exe,
            install_firefox_lightweight,
        )

        if getattr(self, "_ff_worker", None) and self._ff_worker.isRunning():
            QMessageBox.information(self, "Đang chạy", "Tiến trình lấy Cookie YouTube qua Firefox đang chạy rồi!")
            return

        need_install = not bool(find_firefox_exe())
        if need_install:
            if QMessageBox.question(
                self,
                "Cài đặt Mozilla Firefox nhẹ",
                "Máy chưa có Mozilla Firefox.\nBạn có muốn tool tự động cài Firefox nhẹ (khoảng 30-60s) để lấy Cookie YouTube sống lâu không?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            ) != QMessageBox.Yes:
                return

        self.btn_ff_cookie.setEnabled(False)
        self.btn_ff_cookie.setText("⏳ Đang lấy...")
        self.lbl_ff_status.setStyleSheet("color: #38bdf8; font-size: 11px;")
        self.lbl_ff_status.setText("🦊 Đang chuẩn bị trình duyệt Firefox cô lập...")

        class _FFCookieWorker(QThread):
            progress_sig = Signal(str)
            done_sig = Signal(dict)

            def run(self_w):
                if need_install:
                    inst_res = install_firefox_lightweight(progress_cb=self_w.progress_sig.emit)
                    if not inst_res.get("success"):
                        self_w.done_sig.emit(inst_res)
                        return
                res = capture_cookies_via_firefox(
                    platform_key="youtube",
                    progress_cb=self_w.progress_sig.emit,
                    timeout_sec=300,
                )
                self_w.done_sig.emit(res)

        self._ff_worker = _FFCookieWorker(self)
        self._ff_worker.progress_sig.connect(lambda m: self.lbl_ff_status.setText(m))
        self._ff_worker.done_sig.connect(self._on_ff_cookie_done)
        self._ff_worker.start()

    def _on_ff_cookie_done(self, res: dict):
        self.btn_ff_cookie.setEnabled(True)
        self.btn_ff_cookie.setText("🦊 Lấy Cookie (Firefox)")
        if res.get("success") and res.get("cookies_text"):
            raw_txt = str(res["cookies_text"])
            YOUTUBE_COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
            YOUTUBE_COOKIE_FILE.write_text(raw_txt, encoding="utf-8")
            self.txt_cookie_path.setText(str(YOUTUBE_COOKIE_FILE))
            self.txt_cookie_raw.setPlainText(raw_txt)
            self.on_save()
            cnt = int(res.get("cookie_count") or 0)
            self.lbl_ff_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 700;")
            self.lbl_ff_status.setText(
                f"✅ Đã lấy xong {cnt} Cookie YouTube (Zero-Rotation), lưu local & tự đẩy lên Sheet COOKIES!"
            )
        else:
            msg = str(res.get("message") or "Không lấy được cookie YouTube.")
            self.lbl_ff_status.setStyleSheet("color: #f87171; font-size: 11px;")
            self.lbl_ff_status.setText(f"⚠️ {msg}")

    def on_pick_cookie_file(self):
        p, _ = QFileDialog.getOpenFileName(self, "Chọn file Cookie YouTube (.txt)", "", "Text Files (*.txt);;All Files (*)")
        if p:
            self.txt_cookie_path.setText(p)
            try:
                raw_txt = Path(p).read_text(encoding="utf-8", errors="ignore")
                self.txt_cookie_raw.setPlainText(raw_txt)
                if raw_txt.strip():
                    save_app_settings({"youtube_cookie_file": p})
                    import threading as _th
                    from core.cloud_sync import upload_my_cookie
                    _th.Thread(target=upload_my_cookie, args=(Path(p),), daemon=True).start()
                    self.lbl_ff_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 700;")
                    self.lbl_ff_status.setText(f"☁️ Đã nạp {Path(p).name} & tự động bắn lên tab COOKIES!")
            except Exception:
                pass

    def on_save(self):
        ck_path = Path(self.txt_cookie_path.text().strip() or str(YOUTUBE_COOKIE_FILE))
        raw_ck = self.txt_cookie_raw.toPlainText().strip()
        if raw_ck:
            try:
                ck_path.parent.mkdir(parents=True, exist_ok=True)
                ck_path.write_text(raw_ck + "\n", encoding="utf-8")
                # Tự động bắn cookie YouTube vừa thêm/sửa lên kho chung ReviewVideoPro_Sync (tab COOKIES)!
                import threading as _th
                from core.cloud_sync import upload_my_cookie
                _th.Thread(target=upload_my_cookie, args=(ck_path,), daemon=True).start()
            except Exception:
                pass

        new_gpm = self.txt_gpm_url.text().strip()
        if new_gpm:
            gpm_service.base_url = new_gpm.rstrip("/")

        save_app_settings({
            "gpm_url": new_gpm,
            "expressvpn_cli": self.txt_vpn_cli.text().strip(),
            "auto_vpn_on_upload": self.chk_auto_vpn.isChecked(),
            "youtube_cookie_file": str(ck_path),
            "cli_preferred_engine": self.cbo_cli_pref.currentData() or "cli_auto",
            "cli_timeout_sec": int(self.spin_cli_timeout.value()),
            "ai_sheet_url": self.txt_ai_sheet_url.text().strip(),
            "cli_custom_prompt": self.txt_cli_prompt.toPlainText().strip() or DEFAULT_AI_PROMPT_TEMPLATE,
            "max_channel_cycles": int(self.spin_max_cycles.value()),
            "tele_bot_token": self.txt_tele_token.text().strip(),
            "tele_chat_id": self.txt_tele_chat.text().strip(),
            "auto_update_check": self.chk_auto_update.isChecked(),
        })
        self.refresh_diagnostics()
        QMessageBox.information(self, "Đã lưu", "✅ Đã lưu toàn bộ cấu hình hệ thống!")

    def on_check_update(self):
        win = self.window()
        if hasattr(win, "check_for_updates"):
            win.check_for_updates(manual=True)
        else:
            QMessageBox.information(self, "Cập nhật", "Không tìm thấy trình kiểm tra cập nhật.")

    def on_test_telegram(self):
        self.on_save()
        if telegram_notifier.send_message("🚀 <b>[AutoTT v1.2]</b> Kết nối thông báo Telegram thành công!"):
            QMessageBox.information(self, "Telegram OK", "✅ Đã gửi tin nhắn thử nghiệm tới Telegram!")
        else:
            QMessageBox.warning(self, "Lỗi Telegram", "Không gửi được tin nhắn. Kiểm tra Bot Token & Chat ID.")

    def on_manual_backup(self):
        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        dst = BACKUPS_DIR / f"autott_manual_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        with db_manager.get_connection() as conn:
            esc = str(dst.resolve()).replace("'", "''")
            conn.execute(f"VACUUM INTO '{esc}';")
        QMessageBox.information(self, "Đã sao lưu", f"✅ Đã tạo bản sao lưu an toàn:\n{dst}")
