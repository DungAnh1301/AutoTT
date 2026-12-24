# -*- coding: utf-8 -*-
"""
Master Window for AutoTT (`ui/main_window.py`) — v1.2 Compact Top-Bar Studio Edition:
- Sleek 42px Top Command Bar (replaces wide vertical sidebar — 100% distinct from Tool_up_xao & super compact!).
- 1-Click `🌍 QG & VPN` ExpressVPN Country Manager accessible from ANY tab.
- 5 Lazy-Mounted Tabs + Overlapped Producer-Consumer Wiring between TabRender and TabUpload.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QProcess, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config.settings import APP_NAME, APP_VERSION, BASE_DIR
from core.gpm_service import gpm_service
from core.gpu_checker import detect_hardware_encoder
from core.vpn_manager import is_expressvpn_installed, load_country_map
from core.yt_downloader import ensure_deno_binary, get_active_youtube_cookie_file
from ui.dialog_manage_countries import ManageCountriesDialog
from ui.tab_accounts import TabAccounts
from ui.tab_render import TabRender
from ui.tab_settings import TabSettings
from ui.tab_upload import TabUpload
from ui.tab_youtube_sources import TabYouTubeSources

_DETACHED_SHUTDOWN_THREADS = []


class _GpmPingWorker(QThread):
    status_ready = Signal(bool, int)

    def run(self):
        url = (gpm_service.base_url or "").strip()
        try:
            parsed = urlparse(url)
            port = parsed.port or 19995
        except Exception:
            port = 19995
        try:
            is_ok, _ = gpm_service.is_api_available()
        except Exception:
            is_ok = False
        self.status_ready.emit(bool(is_ok), int(port))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} Studio [{APP_VERSION}] — YouTube ➔ Local CLI ➔ Render ➔ TikTok")
        self.resize(1220, 680)
        self.setMinimumSize(980, 580)

        # Đồng bộ countries.txt <-> SQLite ngay lúc mở app
        try:
            load_country_map()
        except Exception:
            pass

        self.init_ui()
        self.setup_shortcuts()
        self.refresh_footer_badges()

        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.refresh_footer_badges)
        self.status_timer.start(15000)

        if "unittest" not in sys.modules:
            QTimer.singleShot(600, self._check_vpn_optimization_on_startup)

    def _check_vpn_optimization_on_startup(self):
        if os.name != "nt":
            return
        try:
            from core.uploader import gpm_runtime as v32_gpm
            from core.uploader import vpn_engine as v32_vpn

            follow_ok = True
            hide_d2 = True
            from config.settings import UPLOAD_CFG_FILE
            cfg_f = UPLOAD_CFG_FILE
            if cfg_f.is_file():
                try:
                    ucfg = json.loads(cfg_f.read_text(encoding="utf-8"))
                    follow_ok = bool(ucfg.get("follow_gui", True))
                    hide_d2 = bool(ucfg.get("hide_desktop2", True))
                except Exception:
                    pass
            v32_gpm.set_tool_main_window(self, enable_follow=follow_ok)
            v32_gpm.set_hide_desktop2(hide_d2)
            if v32_vpn.is_running_as_admin() or v32_vpn.has_full_vpn_optimization():
                threading.Thread(target=v32_vpn.ensure_gpm_vpn_only_on_startup, daemon=True).start()
            if "unittest" not in sys.modules:
                from core.cloud_sync import pull_cloud_state
                threading.Thread(target=pull_cloud_state, daemon=True).start()
        except Exception:
            pass

    @staticmethod
    def _is_thread_running(w) -> bool:
        if w is None:
            return False
        try:
            return bool(w.isRunning())
        except RuntimeError:
            return False

    @staticmethod
    def _safe_wait_or_detach_thread(w, timeout_ms: int = 2000):
        """Chờ QThread dừng; nếu vẫn đang kẹt I/O thì gỡ parent để Qt không bắn QtFatalMsg khi hủy cửa sổ."""
        if w is None:
            return
        try:
            if not w.isRunning():
                return
            if not w.wait(timeout_ms) and w.isRunning():
                w.setParent(None)
                _DETACHED_SHUTDOWN_THREADS.append(w)
        except RuntimeError:
            pass

    def closeEvent(self, event):
        if hasattr(self, "status_timer") and self.status_timer.isActive():
            self.status_timer.stop()
        pw = getattr(self, "_ping_worker", None)
        self._safe_wait_or_detach_thread(pw, 1200)
        rend_inst = self._tab_instances.get(2)
        if rend_inst is not None:
            rw = getattr(rend_inst, "worker", None)
            if self._is_thread_running(rw):
                try:
                    rend_inst.stop_pipeline()
                except Exception:
                    rw.cancel()
                self._safe_wait_or_detach_thread(rw, 2500)
        up_inst = self._tab_instances.get(3)
        if up_inst is not None:
            if getattr(up_inst, "is_running_batch", False) or getattr(up_inst, "workers", None):
                try:
                    up_inst.stop_upload()
                except Exception:
                    pass
            for w in list(getattr(up_inst, "workers", ()) or ()) + list(getattr(up_inst, "_retired_workers", ()) or ()):
                self._safe_wait_or_detach_thread(w, 2000)
            sw = getattr(up_inst, "_scan_worker", None)
            self._safe_wait_or_detach_thread(sw, 1200)
        for tab_idx, attrs in (
            (0, ("sync_worker",)),
            (1, ("enrich_worker",)),
            (4, ("_codex_inst_w", "_cli_test_worker", "_ff_worker")),
        ):
            t_inst = self._tab_instances.get(tab_idx)
            if t_inst is None:
                continue
            for attr in attrs:
                w = getattr(t_inst, attr, None)
                if self._is_thread_running(w):
                    try:
                        if hasattr(w, "cancel"):
                            w.cancel()
                        elif hasattr(w, "stop"):
                            w.stop()
                    except Exception:
                        pass
                    self._safe_wait_or_detach_thread(w, 1500)
        if not getattr(self, "_is_reloading", False) and "unittest" not in sys.modules and os.environ.get("AUTOTT_NO_UAC") != "1":
            if os.environ.get("AUTOTT_RELOADING") != "1":
                try:
                    from core.uploader import vpn_engine as v32_vpn
                    v32_vpn.restore_expressvpn_split_on_exit()
                except Exception:
                    pass
        super().closeEvent(event)

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = self._build_slim_sidebar()
        root.addWidget(sidebar)

        self.content_stack = QStackedWidget()
        self.content_stack.setStyleSheet("background-color: #0b1015;")

        self._tab_factories = {
            0: TabAccounts,
            1: TabYouTubeSources,
            2: TabRender,
            3: TabUpload,
            4: TabSettings,
        }
        self._tab_instances = {}
        self._tab_placeholders = {}

        for idx in range(5):
            ph = QWidget()
            self._tab_placeholders[idx] = ph
            self.content_stack.addWidget(ph)

        self._ensure_tab_mounted(0)
        root.addWidget(self.content_stack, 1)

        self.nav_buttons[0].setChecked(True)
        self.content_stack.setCurrentIndex(0)

    def _build_slim_sidebar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("slimSidebar")
        bar.setFixedWidth(158)
        lay = QVBoxLayout(bar)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(5)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(2, 0, 2, 6)
        brand = QLabel("⚡ AutoTT")
        brand.setStyleSheet("font-size: 15px; font-weight: 900; color: #10b981; border: none;")
        ver = QLabel(APP_VERSION)
        ver.setStyleSheet(
            "font-size: 10px; font-weight: 700; color: #38bdf8; background: #102030; "
            "border: 1px solid #1e3a5f; border-radius: 4px; padding: 1px 4px;"
        )
        brand_row.addWidget(brand)
        brand_row.addStretch()
        brand_row.addWidget(ver)
        lay.addLayout(brand_row)

        nav_items = [
            ("👤 Nick TikTok", 0),
            ("📺 Kho YouTube", 1),
            ("🎬 Quét && Render", 2),
            ("🚀 Đăng Turbo", 3),
            ("⚙️ Hệ Thống", 4),
        ]
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = {}

        for text, idx in nav_items:
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setProperty("class", "side-nav")
            btn.clicked.connect(lambda _=False, i=idx: self.switch_tab(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons[idx] = btn
            lay.addWidget(btn)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #1e2d3d; margin: 4px 0px;")
        lay.addWidget(sep)

        self.btn_top_vpn_cc = QPushButton("🌍 QG && VPN")
        self.btn_top_vpn_cc.setProperty("class", "btn-primary")
        self.btn_top_vpn_cc.setToolTip("Mở Quản Lý Mã Quốc Gia & Cụm Server ExpressVPN (Chuẩn Tool Up Xào)")
        self.btn_top_vpn_cc.clicked.connect(self.open_global_country_manager)
        lay.addWidget(self.btn_top_vpn_cc)

        lay.addStretch()

        # Compact status box at bottom of slim left rail
        st_box = QFrame()
        st_box.setStyleSheet("background: #080d12; border: 1px solid #192635; border-radius: 6px;")
        sv = QVBoxLayout(st_box)
        sv.setContentsMargins(7, 6, 7, 6)
        sv.setSpacing(3)

        lbl_base = "font-size: 10px; font-weight: 700; color: #94a3b8; border: none; background: transparent;"
        self.lbl_gpm_status = QLabel("⚪ GPM...")
        self.lbl_gpm_status.setStyleSheet(lbl_base)
        self.lbl_yt_status = QLabel("⚪ YT...")
        self.lbl_yt_status.setStyleSheet(lbl_base)
        self.lbl_gpu_status = QLabel("⚪ GPU...")
        self.lbl_gpu_status.setStyleSheet(lbl_base)
        self.lbl_vpn_badge = QLabel("⚪ VPN...")
        self.lbl_vpn_badge.setStyleSheet(lbl_base)

        sv.addWidget(self.lbl_gpm_status)
        sv.addWidget(self.lbl_yt_status)
        sv.addWidget(self.lbl_gpu_status)
        sv.addWidget(self.lbl_vpn_badge)
        lay.addWidget(st_box)
        return bar

    def open_global_country_manager(self, select_code: str = ""):
        dlg = ManageCountriesDialog(self, select_code=select_code or None)
        if dlg.exec() == QDialog.Accepted or dlg.last_added_code:
            self._notify_countries_updated()

    def _notify_countries_updated(self):
        if 0 in self._tab_instances:
            self._tab_instances[0].reload_all_data()
        if 1 in self._tab_instances:
            self._tab_instances[1].refresh_country_selector()
            self._tab_instances[1].reload_data()
        if 2 in self._tab_instances:
            self._tab_instances[2].refresh_country_selector()
            self._tab_instances[2].reload_accounts()
        if 4 in self._tab_instances:
            self._tab_instances[4].refresh_diagnostics()
        self.refresh_footer_badges()

    def _ensure_tab_mounted(self, index: int):
        inst = self._tab_instances.get(index)
        if inst is not None:
            return inst
        factory = self._tab_factories.get(index)
        if factory is None:
            return None
        was_current = self.content_stack.currentIndex() == index
        inst = factory()
        self._tab_instances[index] = inst

        if index == 0:
            inst.accounts_updated_signal.connect(self._on_data_mutated)
        elif index == 1:
            inst.sources_changed_signal.connect(self._on_data_mutated)
        elif index == 2:
            inst.producer_started_signal.connect(self._on_producer_started)
            inst.producer_channel_started_signal.connect(self._on_producer_channel_started)
            inst.producer_channel_ready_signal.connect(self._on_producer_channel_ready)
            inst.producer_finished_signal.connect(self._on_producer_finished)
            inst.upload_config_changed_signal.connect(self._on_upload_cfg_changed)
        elif index == 3:
            inst.account_uploaded_signal.connect(self._on_account_uploaded)

        old_ph = self._tab_placeholders.pop(index, None)
        if old_ph is not None:
            self.content_stack.removeWidget(old_ph)
            old_ph.deleteLater()
        self.content_stack.insertWidget(index, inst)
        if was_current:
            self.content_stack.setCurrentIndex(index)
        return inst

    def switch_tab(self, index: int):
        inst = self._ensure_tab_mounted(index)
        self.nav_buttons[index].setChecked(True)
        self.content_stack.setCurrentIndex(index)
        if index == 0 and inst:
            inst.reload_all_data()
        elif index == 1 and inst:
            inst.refresh_country_selector()
            inst.reload_data()
        elif index == 2 and inst:
            inst.refresh_country_selector()
            inst.reload_accounts()
        elif index == 3 and inst and not getattr(inst, "is_running_batch", False):
            inst.scan_outputs(silent_log=True)
        elif index == 4 and inst:
            inst.load_values()

    def _on_data_mutated(self):
        if 1 in self._tab_instances:
            self._tab_instances[1].reload_data()
        if 2 in self._tab_instances:
            self._tab_instances[2].reload_accounts()

    def _on_upload_cfg_changed(self):
        if 3 in self._tab_instances:
            self._tab_instances[3].load_settings()

    def _on_account_uploaded(self, _ma_note: str):
        if 2 in self._tab_instances:
            self._tab_instances[2].reload_accounts()
        if 0 in self._tab_instances:
            self._tab_instances[0].reload_all_data()

    def _on_producer_started(self, planned_accounts: list, lot_label: str):
        up_tab: TabUpload = self._ensure_tab_mounted(3)
        up_tab.load_settings()
        notes = {
            str(a.get("gpm_note") or a.get("phone_note") or "").strip().upper()
            for a in planned_accounts
            if str(a.get("gpm_note") or a.get("phone_note") or "").strip()
        }
        up_tab.set_producer_active(True, allowed_notes=notes, planned_accounts=planned_accounts, lot_label=lot_label)

    def _on_producer_channel_started(self, ma_note: str):
        up_tab: TabUpload = self._ensure_tab_mounted(3)
        up_tab.notify_producer_channel_started(ma_note)

    def _on_producer_channel_ready(self, ma_note: str):
        up_tab: TabUpload = self._ensure_tab_mounted(3)
        up_tab.notify_producer_channel_ready(ma_note)

    def _on_producer_finished(self):
        if 3 in self._tab_instances:
            self._tab_instances[3].set_producer_active(False)

    def _set_pill(self, lbl: QLabel, text: str, color: str):
        lbl.setText(text)
        lbl.setStyleSheet(
            f"background: transparent; border: none; padding: 1px 0px; font-size: 11px; font-weight: 700; color: {color};"
        )

    def refresh_footer_badges(self):
        if not self._is_thread_running(getattr(self, "_ping_worker", None)):
            w = _GpmPingWorker(self)
            self._ping_worker = w
            w.status_ready.connect(self._on_gpm_ping_done)
            w.finished.connect(lambda _w=w: setattr(self, "_ping_worker", None) if getattr(self, "_ping_worker", None) is _w else None)
            w.finished.connect(w.deleteLater)
            w.start()

        deno_ok = bool(ensure_deno_binary())
        ck_ok = bool(get_active_youtube_cookie_file())
        if deno_ok and ck_ok:
            self._set_pill(self.lbl_yt_status, "🟢 Deno+Cookie", "#10b981")
        elif deno_ok:
            self._set_pill(self.lbl_yt_status, "🟡 Deno OK", "#fbbf24")
        else:
            self._set_pill(self.lbl_yt_status, "🔴 No Deno", "#f87171")

        enc_type, _enc_label = detect_hardware_encoder()
        if enc_type != "cpu":
            badge_txt = {"nvenc": "NVENC", "amf": "AMF", "qsv": "QSV"}.get(enc_type, enc_type.upper())
            self._set_pill(self.lbl_gpu_status, f"🟢 {badge_txt}", "#10b981")
        else:
            self._set_pill(self.lbl_gpu_status, "🔵 CPU", "#38bdf8")

        cmap = load_country_map()
        if is_expressvpn_installed():
            self._set_pill(self.lbl_vpn_badge, f"🟢 VPN ({len(cmap)} QG)", "#10b981")
        else:
            self._set_pill(self.lbl_vpn_badge, f"🟡 {len(cmap)} QG", "#fbbf24")

    def _on_gpm_ping_done(self, is_ok: bool, port: int):
        if is_ok:
            self._set_pill(self.lbl_gpm_status, f"🟢 GPM :{port}", "#10b981")
        else:
            self._set_pill(self.lbl_gpm_status, f"🔴 GPM :{port}", "#f87171")

    def setup_shortcuts(self):
        QShortcut(QKeySequence("F5"), self).activated.connect(self.restart_app)
        QShortcut(QKeySequence("Ctrl+R"), self).activated.connect(self.restart_app)

    def restart_app(self):
        self._is_reloading = True
        os.environ["AUTOTT_RELOADING"] = "1"
        if getattr(sys, "frozen", False):
            QProcess.startDetached(sys.executable, sys.argv[1:], str(BASE_DIR))
        else:
            script_path = str(Path(__file__).resolve().parent.parent / "main.py")
            QProcess.startDetached(sys.executable, [script_path], str(BASE_DIR))
        self.close()
        QApplication.quit()
