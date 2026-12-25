# -*- coding: utf-8 -*-
"""
Master Window for AutoTT (`ui/main_window.py`) — v1.2 Compact Top-Bar Studio Edition:
- Sleek 42px Top Command Bar (replaces wide vertical sidebar — 100% distinct from Tool_up_xao & super compact!).
- 1-Click `🌍 QG & VPN` ExpressVPN Country Manager accessible from ANY tab.
- 5 Lazy-Mounted Tabs + Overlapped Producer-Consumer Wiring between TabRender and TabUpload.
"""

from __future__ import annotations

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
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config.settings import APP_NAME, APP_VERSION, BASE_DIR, TEMP_DIR, load_app_settings, load_upload_config
from core.gpm_service import gpm_service
from core.gpu_checker import detect_hardware_encoder
from core.updater import (
    apply_update_and_restart,
    check_latest_release,
    download_update,
    is_portable_install,
)
from core.vpn_manager import is_expressvpn_installed, load_country_map
from core.yt_downloader import ensure_deno_binary, get_active_youtube_cookie_file
from ui.dialog_manage_countries import ManageCountriesDialog
from ui.tab_accounts import TabAccounts
from ui.tab_render import TabRender
from ui.tab_settings import TabSettings
from ui.tab_upload import TabUpload
from ui.tab_youtube_sources import TabYouTubeSources

_DETACHED_SHUTDOWN_THREADS = []


def wait_for_detached_shutdown_threads(timeout_ms: int = 120000):
    """Chờ các QThread đã gỡ parent lúc đóng cửa sổ (tránh QtFatalMsg: QThread destroyed while running)."""
    for w in list(_DETACHED_SHUTDOWN_THREADS):
        try:
            if w.isRunning():
                w.wait(int(timeout_ms))
        except Exception:
            pass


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


class _UpdateCheckWorker(QThread):
    done_sig = Signal(dict)

    def run(self):
        self.done_sig.emit(check_latest_release())


class _UpdateDownloadWorker(QThread):
    progress_sig = Signal(int, int, int)
    done_sig = Signal(dict)

    def __init__(self, url: str, dest_path: str, parent=None):
        super().__init__(parent)
        self.url = url
        self.dest_path = dest_path
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        res = download_update(
            self.url,
            self.dest_path,
            progress_cb=lambda pct, done, total: self.progress_sig.emit(int(pct), int(done), int(total)),
            cancel_check=lambda: self._cancelled,
        )
        self.done_sig.emit(res)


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

        self._update_check_worker = None
        self._update_download_worker = None
        self._release_info = None
        self._pending_update = None
        self._pending_update_timer = None
        self._updating_install = False

        if "unittest" not in sys.modules:
            QTimer.singleShot(600, self._check_vpn_optimization_on_startup)
            if os.environ.get("AUTOTT_NO_UPDATE_CHECK") != "1":
                # Kiểm tra GitHub Releases ngay khi mở app; có bản mới sẽ tự tải, cài và khởi động lại.
                QTimer.singleShot(2500, lambda: self._maybe_auto_check_update(manual=False))
                self.update_timer = QTimer(self)
                self.update_timer.timeout.connect(lambda: self._maybe_auto_check_update(manual=False))
                self.update_timer.start(6 * 60 * 60 * 1000)

    def _check_vpn_optimization_on_startup(self):
        if os.name != "nt":
            return
        try:
            from core.uploader import gpm_runtime as v32_gpm
            from core.uploader import vpn_engine as v32_vpn

            upload_cfg = load_upload_config()
            v32_gpm.set_tool_main_window(self, enable_follow=bool(upload_cfg["follow_gui"]))
            v32_gpm.set_hide_desktop2(bool(upload_cfg["hide_desktop2"]))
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

    @staticmethod
    def _run_shutdown_vpn_cleanup(timeout_sec: float = 20.0):
        """Ngắt VPN + tắt Split Tunnel khi đóng tool; chạy nền nhưng chờ hoàn tất để chắc chắn tính năng đã tắt."""
        try:
            from core.uploader import vpn_engine as v32_vpn
        except Exception:
            return
        done = threading.Event()

        def _cleanup():
            try:
                v32_vpn.restore_expressvpn_split_on_exit()
            except Exception:
                pass
            finally:
                done.set()

        th = threading.Thread(target=_cleanup, daemon=True)
        th.start()
        th.join(max(1.0, float(timeout_sec)))

    def _flush_job_settings(self, *, closing: bool = False, before_update: bool = False) -> bool:
        render = self._tab_instances.get(2)
        upload = self._tab_instances.get(3)
        render_ok = render is None or render.flush_settings(force=before_update)
        upload_ok = upload is None or upload.save_settings()
        if render_ok and upload_ok:
            return True
        message = "Không lưu được cấu hình đăng hoặc render. Kiểm tra tệp cấu hình và quyền ghi thư mục data."
        if not closing:
            QMessageBox.warning(self, "Chưa lưu cấu hình", message)
            return False
        return QMessageBox.question(
            self, "Chưa lưu cấu hình", message + "\nVẫn thoát và bỏ thay đổi chưa lưu?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes

    def closeEvent(self, event):
        if not self._flush_job_settings(closing=True):
            event.ignore()
            return
        if hasattr(self, "status_timer") and self.status_timer.isActive():
            self.status_timer.stop()
        if hasattr(self, "update_timer") and self.update_timer.isActive():
            self.update_timer.stop()
        pending_timer = getattr(self, "_pending_update_timer", None)
        if pending_timer is not None:
            try:
                pending_timer.stop()
            except Exception:
                pass
        if self._is_thread_running(getattr(self, "_update_check_worker", None)):
            self._safe_wait_or_detach_thread(self._update_check_worker, 1500)
        dl_w = getattr(self, "_update_download_worker", None)
        if self._is_thread_running(dl_w):
            try:
                dl_w.cancel()
            except Exception:
                pass
            self._safe_wait_or_detach_thread(dl_w, 1500)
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
            if getattr(up_inst, "is_running_batch", False) or getattr(up_inst, "workers", None) or getattr(up_inst, "session_busy", False):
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
                    # Worker quét ẩn có cancel_check (curl/VPN/embed) nên thường dừng < 1s;
                    # chờ rộng tay hơn để không phải detach QThread đang chạy.
                    self._safe_wait_or_detach_thread(w, 8000 if attr == "sync_worker" else 1500)
        if not getattr(self, "_is_reloading", False) and "unittest" not in sys.modules and os.environ.get("AUTOTT_NO_UAC") != "1":
            if os.environ.get("AUTOTT_RELOADING") != "1":
                self._run_shutdown_vpn_cleanup(timeout_sec=20.0)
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

        self.btn_update = QPushButton("🔄 Kiểm tra cập nhật")
        self.btn_update.setToolTip("Kiểm tra GitHub Release mới nhất và tự động cập nhật AutoTT")
        self.btn_update.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #38bdf8; background: #0f1c2b; "
            "border: 1px solid #1e3a5f; border-radius: 5px; padding: 5px 6px;"
        )
        self.btn_update.clicked.connect(self._on_update_button_clicked)
        lay.addWidget(self.btn_update)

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

    def _has_active_jobs(self) -> bool:
        rend_inst = self._tab_instances.get(2)
        if rend_inst is not None:
            rw = getattr(rend_inst, "worker", None)
            if self._is_thread_running(rw):
                return True
        up_inst = self._tab_instances.get(3)
        if up_inst is not None:
            if (getattr(up_inst, "is_running_batch", False) or getattr(up_inst, "session_busy", False)
                    or getattr(up_inst, "cleanup_busy", False)):
                return True
            if getattr(up_inst, "producer_active", False):
                return True
            if getattr(up_inst, "workers", None):
                return True
        return False

    def _set_update_button_style(self, mode: str = "idle"):
        if mode == "ready":
            self.btn_update.setStyleSheet(
                "font-size: 11px; font-weight: 800; color: #052e16; background: #34d399; "
                "border: 1px solid #10b981; border-radius: 5px; padding: 5px 6px;"
            )
        elif mode == "busy":
            self.btn_update.setStyleSheet(
                "font-size: 11px; font-weight: 700; color: #fbbf24; background: #2b1d0a; "
                "border: 1px solid #78350f; border-radius: 5px; padding: 5px 6px;"
            )
        else:
            self.btn_update.setStyleSheet(
                "font-size: 11px; font-weight: 700; color: #38bdf8; background: #0f1c2b; "
                "border: 1px solid #1e3a5f; border-radius: 5px; padding: 5px 6px;"
            )

    def _set_update_button_idle(self):
        self.btn_update.setEnabled(True)
        if self._release_info and self._release_info.get("has_update"):
            latest = self._release_info.get("latest_version") or "mới"
            self.btn_update.setText(f"⬆️ Cập nhật {latest}")
            self._set_update_button_style("ready")
        else:
            self.btn_update.setText("🔄 Kiểm tra cập nhật")
            self._set_update_button_style("idle")

    def _update_in_progress(self, include_check: bool = True) -> bool:
        if getattr(self, "_updating_install", False):
            return True
        if getattr(self, "_pending_update", None) is not None:
            return True
        if include_check and self._is_thread_running(getattr(self, "_update_check_worker", None)):
            return True
        if self._is_thread_running(getattr(self, "_update_download_worker", None)):
            return True
        return False

    def _maybe_auto_check_update(self, manual: bool = False):
        if not manual:
            s = load_app_settings()
            if not bool(s.get("auto_update_check", True)):
                return
        if self._update_in_progress():
            return
        self.check_for_updates(manual=manual)

    def check_for_updates(self, manual: bool = False):
        if self._update_in_progress():
            return
        if manual:
            self.btn_update.setEnabled(False)
            self.btn_update.setText("⏳ Đang kiểm tra...")
            self._set_update_button_style("busy")
        w = _UpdateCheckWorker(self)
        self._update_check_worker = w
        w.done_sig.connect(lambda res, m=manual: self._on_update_check_done(res, m))
        w.finished.connect(lambda _w=w: setattr(self, "_update_check_worker", None) if getattr(self, "_update_check_worker", None) is _w else None)
        w.finished.connect(w.deleteLater)
        w.start()

    def _on_update_check_done(self, res: dict, manual: bool = False):
        if not res.get("ok"):
            self._set_update_button_idle()
            if manual:
                QMessageBox.warning(self, "Lỗi kiểm tra cập nhật", str(res.get("error") or "Không thể kiểm tra GitHub Release."))
            return

        self._release_info = res
        if res.get("has_update"):
            latest = str(res.get("latest_version") or "")
            self.btn_update.setEnabled(False)
            self.btn_update.setText(f"⬆️ Có bản mới {latest}")
            self._set_update_button_style("ready")
            # Giống ReviewVideo Pro: tự động tải + cài + khởi động lại, không hỏi xác nhận.
            self.start_update_install(res, manual=manual)
            return

        self._set_update_button_idle()
        if manual:
            QMessageBox.information(self, "AutoTT", f"Bạn đang dùng bản mới nhất ({APP_VERSION}).")

    def _on_update_button_clicked(self):
        if getattr(self, "_pending_update", None) is not None:
            self._try_apply_pending_update()
            return
        if self._update_in_progress():
            return
        if self._release_info and self._release_info.get("has_update"):
            self.start_update_install(self._release_info, manual=True)
        else:
            self.check_for_updates(manual=True)

    def start_update_install(self, info: dict, manual: bool = False):
        if self._update_in_progress(include_check=False):
            return
        if not is_portable_install():
            # Bản chạy mã nguồn: không cần tải ZIP, chạy git pull rồi khởi động lại.
            self._queue_or_apply_update(None, info)
            return
        url = str(info.get("download_url") or "")
        if not url:
            self._set_update_button_idle()
            if manual:
                QMessageBox.warning(self, "Thiếu gói cập nhật", "GitHub Release này không có file ZIP portable đính kèm.")
            return
        latest = str(info.get("latest_version") or "")
        asset_name = str(info.get("asset_name") or f"AutoTT-Portable-{latest or 'new'}-win64.zip")
        dest = TEMP_DIR / asset_name
        self.btn_update.setEnabled(False)
        self.btn_update.setText(f"⏳ Đang tải {latest}...")
        self._set_update_button_style("busy")

        w = _UpdateDownloadWorker(url, str(dest), self)
        self._update_download_worker = w
        info = dict(info)
        info["_manual"] = bool(manual)
        w.progress_sig.connect(self._on_update_progress)
        w.done_sig.connect(lambda res, inf=info: self._on_update_download_done(res, inf))
        w.finished.connect(lambda _w=w: setattr(self, "_update_download_worker", None) if getattr(self, "_update_download_worker", None) is _w else None)
        w.finished.connect(w.deleteLater)
        w.start()

    def _on_update_progress(self, pct: int, done: int, total: int):
        try:
            if getattr(self, "_updating_install", False):
                return
            latest = str((self._release_info or {}).get("latest_version") or "")
            if total > 0:
                self.btn_update.setText(f"⏳ Đang tải {latest}... {int(pct)}%".replace("  ", " "))
            else:
                mb_done = done / (1024 * 1024)
                self.btn_update.setText(f"⏳ Đang tải {latest}... {mb_done:.1f} MB".replace("  ", " "))
        except Exception:
            pass

    def _on_update_download_done(self, res: dict, info: dict):
        self._update_download_worker = None
        if not res.get("success"):
            err = str(res.get("error") or "Tải bản cập nhật thất bại.")
            self._set_update_button_idle()
            if info.get("_manual") and "hủy" not in err.lower():
                QMessageBox.warning(self, "Tải cập nhật thất bại", err)
            return
        self._queue_or_apply_update(str(res.get("file_path") or ""), info)

    def _queue_or_apply_update(self, zip_path, info: dict):
        if getattr(self, "_updating_install", False):
            return
        latest = str(info.get("latest_version") or "mới")
        if self._has_active_jobs():
            self._pending_update = (zip_path, info)
            self.btn_update.setEnabled(True)
            self.btn_update.setText(f"⏳ Xong job sẽ lên {latest}")
            self._set_update_button_style("busy")
            if self._pending_update_timer is None:
                self._pending_update_timer = QTimer(self)
                self._pending_update_timer.timeout.connect(self._try_apply_pending_update)
            self._pending_update_timer.start(3000)
            return
        self._begin_update_restart(zip_path, info)

    def _try_apply_pending_update(self):
        pending = getattr(self, "_pending_update", None)
        if pending is None:
            timer = getattr(self, "_pending_update_timer", None)
            if timer is not None:
                timer.stop()
            return
        if self._has_active_jobs() or getattr(self, "_updating_install", False):
            return
        self._pending_update = None
        timer = getattr(self, "_pending_update_timer", None)
        if timer is not None:
            timer.stop()
        zip_path, info = pending
        self._begin_update_restart(zip_path, info)

    def _begin_update_restart(self, zip_path, info: dict):
        if getattr(self, "_updating_install", False):
            return
        if not self._flush_job_settings(before_update=True):
            self._set_update_button_idle()
            return
        res = apply_update_and_restart(zip_path)
        if not res.get("success"):
            self._set_update_button_idle()
            QMessageBox.warning(self, "Không thể cập nhật", str(res.get("error") or "Không thể chạy tiến trình cập nhật."))
            return
        self._updating_install = True
        self.btn_update.setEnabled(False)
        self.btn_update.setText("🔄 Đang khởi động lại để cập nhật...")
        self._set_update_button_style("busy")
        # Không hiện hộp thoại chờ bấm OK: tự đóng để tiến trình nền thay file rồi mở lại.
        QTimer.singleShot(300, self._perform_update_exit)

    def _perform_update_exit(self):
        # Watchdog: nếu tiến trình cũ kẹt khi thoát, ép thoát sau 15s để nhả khóa file _internal.
        def _force_exit_after_timeout():
            import time
            time.sleep(15)
            os._exit(0)
        threading.Thread(target=_force_exit_after_timeout, daemon=True, name="AutoTTUpdateForceExit").start()
        try:
            self.close()
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.quit()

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
            inst.producer_backlog_signal.connect(self._on_producer_backlog)
            inst.producer_finished_signal.connect(self._on_producer_finished)
            inst.producer_stop_signal.connect(self._stop_session_upload)
            inst.upload_config_changed_signal.connect(self._on_upload_cfg_changed)
        elif index == 3:
            inst.account_uploaded_signal.connect(self._on_account_uploaded)
            inst.session_changed_signal.connect(self._refresh_render_session)
            inst.session_stopped_signal.connect(self._stop_session_render)
            inst.upload_config_changed_signal.connect(self._on_upload_tab_saved)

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

    def _on_upload_tab_saved(self):
        if 2 in self._tab_instances:
            self._tab_instances[2].load_upload_cfg_to_ui()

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

    def _refresh_render_session(self):
        render = self._tab_instances.get(2)
        if render is not None:
            render.reload_accounts()

    def _stop_session_render(self):
        render = self._tab_instances.get(2)
        if render is not None:
            render.stop_pipeline(stop_upload=False)

    def _stop_session_upload(self):
        upload = self._tab_instances.get(3)
        if upload is not None and getattr(upload, "session_busy", False):
            upload.stop_upload()

    def _on_producer_channel_started(self, ma_note: str, folder: str):
        up_tab: TabUpload = self._ensure_tab_mounted(3)
        up_tab.notify_producer_channel_started(ma_note, folder)

    def _on_producer_channel_ready(self, ma_note: str, folder: str):
        up_tab: TabUpload = self._ensure_tab_mounted(3)
        up_tab.notify_producer_channel_ready(ma_note, folder)

    def _on_producer_backlog(self):
        up_tab: TabUpload = self._ensure_tab_mounted(3)
        if up_tab is not None and hasattr(up_tab, "ensure_producer_upload"):
            up_tab.ensure_producer_upload()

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
        if not self._flush_job_settings():
            return
        self._is_reloading = True
        os.environ["AUTOTT_RELOADING"] = "1"
        if getattr(sys, "frozen", False):
            QProcess.startDetached(sys.executable, sys.argv[1:], str(BASE_DIR))
        else:
            script_path = str(Path(__file__).resolve().parent.parent / "main.py")
            QProcess.startDetached(sys.executable, [script_path], str(BASE_DIR))
        self.close()
        QApplication.quit()
