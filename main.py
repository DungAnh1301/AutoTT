# -*- coding: utf-8 -*-
r"""
AutoTT — Entry Point (`E:\AutoTT\main.py`).
YouTube Channel Harvester ➔ Mercedes 9:16 GPU Render ➔ TikTok Studio Turbo v32.
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QMessageBox, QToolTip

from config.settings import APP_NAME, ASSETS_DIR
from core.crash_logger import init_crash_and_runtime_logging

_SINGLE_INSTANCE_MUTEX = None


def load_stylesheet(app: QApplication):
    tip_pal = QToolTip.palette()
    bg_col = QColor("#1e293b")
    fg_col = QColor("#f8fafc")
    tip_pal.setColor(QPalette.ToolTipBase, bg_col)
    tip_pal.setColor(QPalette.ToolTipText, fg_col)
    tip_pal.setColor(QPalette.Window, bg_col)
    tip_pal.setColor(QPalette.WindowText, fg_col)
    tip_pal.setColor(QPalette.Text, fg_col)
    QToolTip.setPalette(tip_pal)

    qss_file = ASSETS_DIR / "styles.qss"
    if qss_file.exists():
        app.setStyleSheet(qss_file.read_text(encoding="utf-8"))


def _ensure_admin_on_startup():
    """Xin quyền Administrator trên Windows để điều khiển ExpressVPN Split-Tunnel (VPN-Only GPM) mượt mà."""
    if os.name != "nt" or "unittest" in sys.modules:
        return
    if os.environ.get("AUTOTT_NO_UAC") == "1":
        return
    try:
        import ctypes
        import subprocess
        if ctypes.windll.shell32.IsUserAnAdmin():
            return
        # Nếu máy đã được cấp quyền tối ưu từ lần trước (NetworkList + ExpressVPN Split Control)
        # thì chạy quyền User thường là đủ -> KHÔNG xin UAC mỗi lần mở tool (tránh bị Windows/policy chặn python).
        try:
            from core.uploader import vpn_engine as _v32_vpn
            if _v32_vpn.has_full_vpn_optimization():
                return
        except Exception:
            pass
        exe = sys.executable
        if getattr(sys, "frozen", False):
            params = subprocess.list2cmdline(sys.argv[1:])
        else:
            pyw = Path(exe).with_name("pythonw.exe")
            if pyw.is_file():
                exe = str(pyw)
            script = str(Path(__file__).resolve())
            params = subprocess.list2cmdline([script] + sys.argv[1:])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(BASE_DIR), 1)
        if rc > 32:
            sys.exit(0)
        # rc <= 32: UAC bị hủy / Windows chặn nâng quyền -> vẫn chạy tiếp quyền User thường,
        # không hiện lỗi "block python" hay crash khởi động.
    except SystemExit:
        raise
    except Exception:
        pass


def _on_process_exit():
    if os.environ.get("AUTOTT_RELOADING") == "1":
        return
    try:
        from core.uploader import vpn_engine as v32_vpn
        v32_vpn.restore_expressvpn_split_on_exit()
    except Exception:
        pass


def _set_windows_app_id():
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DungAnh.AutoTT.Studio.12")
    except Exception:
        pass


def _acquire_single_instance_mutex() -> bool:
    """Đảm bảo chỉ 1 cửa sổ AutoTT chạy cùng lúc để không dọn nhầm job đang render."""
    global _SINGLE_INSTANCE_MUTEX
    if os.name != "nt" or "unittest" in sys.modules or os.environ.get("AUTOTT_ALLOW_MULTI") == "1":
        return True
    try:
        import ctypes
        ERROR_ALREADY_EXISTS = 183
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\AutoTT_Studio_SingleInstance_Mutex")
        if not mutex:
            return True
        if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            ctypes.windll.kernel32.CloseHandle(mutex)
            return False
        _SINGLE_INSTANCE_MUTEX = mutex
        return True
    except Exception:
        return True


def main():
    _ensure_admin_on_startup()
    _set_windows_app_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)

    if not _acquire_single_instance_mutex():
        QMessageBox.warning(
            None,
            f"{APP_NAME} đang chạy",
            "AutoTT Studio hiện đang mở ở một cửa sổ khác.\n"
            "Không mở 2 cửa sổ cùng lúc để tránh xung đột database và video đang render.",
        )
        sys.exit(0)

    try:
        import atexit
        atexit.register(_on_process_exit)
    except Exception:
        pass

    init_crash_and_runtime_logging()
    from ui.main_window import MainWindow

    icon_path = ASSETS_DIR / "app_icon.ico"
    app_icon = QIcon(str(icon_path)) if icon_path.exists() else None
    if app_icon is not None:
        app.setWindowIcon(app_icon)

    load_stylesheet(app)
    window = MainWindow()
    if app_icon is not None:
        window.setWindowIcon(app_icon)
    window.show()

    exit_code = app.exec()
    try:
        from ui.main_window import wait_for_detached_shutdown_threads
        wait_for_detached_shutdown_threads(timeout_ms=120000)
    except Exception:
        pass
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
