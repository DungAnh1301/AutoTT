"""
Centralized Runtime Logger, Crash Catcher & Error Analyzer for Tool Up Xào.
Captures stdout/stderr, Python exceptions, Thread exceptions, Qt warnings/fatals,
and C-level segfaults into temp/app_runtime.log and temp/app_crash.log.
Also provides an automatic Vietnamese error analyzer (CLI & GUI).
"""

import io
import os
import sys
import json
import logging
import datetime
import traceback
import threading
import subprocess
import faulthandler
from pathlib import Path
from logging.handlers import RotatingFileHandler
from typing import List, Dict, Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import TEMP_DIR, APP_VERSION

RUNTIME_LOG_PATH = TEMP_DIR / "app_runtime.log"
CRASH_LOG_PATH = TEMP_DIR / "app_crash.log"
PIPELINE_TRACE_LOG_PATH = TEMP_DIR / "pipeline_trace.log"

_INITIALIZED = False
_FAULT_FILE = None
_TRACE_LOCK = threading.Lock()


# Known error patterns -> plain Vietnamese diagnosis & fix hint
DIAGNOSIS_RULES = [
    (
        "destroyed while thread is still running",
        "Đóng cửa sổ/Dialog khi QThread nền vẫn đang chạy.",
        "Thêm closeEvent() để gọi worker.wait() hoặc ngắt kết nối trước khi đóng dialog."
    ),
    (
        "modulenotfounderror",
        "Thiếu thư viện Python khi đóng gói EXE (PyInstaller).",
        "Thêm tên module hoặc collect_submodules(...) vào hidden_imports trong ToolUpXao.spec rồi build lại."
    ),
    (
        "winerror 10061",
        "Không kết nối được tới GPM Login (cổng API chưa mở hoặc sai port).",
        "Mở phần mềm GPM Login và kiểm tra lại cổng API trong Tab Cài Đặt (mặc định 19995 hoặc 13600)."
    ),
    (
        "0xc0000409",
        "Lỗi Qt6 Fatal Abort (thường do đóng dialog khi QThread đang chạy hoặc cập nhật UI từ luồng phụ).",
        "Kiểm tra thao tác cuối trước khi tắt; đảm bảo mọi cập nhật UI đi qua Qt Signal."
    ),
    (
        "0xc0000005",
        "Lỗi truy cập bộ nhớ (Access Violation) trong thư viện C/Qt/FFmpeg.",
        "Kiểm tra driver GPU hoặc thử bật chế độ Force CPU trong Tab Render."
    ),
    (
        "ip guard chặn đứng",
        "Trình duyệt GPM không qua được VPN hoặc có nguy cơ lộ IP Việt Nam.",
        "Kiểm tra ExpressVPN đã bật Split-Tunnel VPN-Only (quyền Admin) và cụm VPN quốc gia đó còn sống."
    ),
    (
        "i/o timeout",
        "Kết nối tải Google Drive (rclone) bị nghẽn hoặc ngắt socket giữa chừng.",
        "Hệ thống tự động retry 3 vòng; nếu lặp lại liên tục hãy kiểm tra mạng gốc hoặc Split-Tunnel ExpressVPN."
    ),
    (
        "token expired",
        "Phiên đăng nhập OAuth Google Drive của rclone đã hết hạn.",
        "Vào Tab Cài Đặt bấm Đăng nhập lại Google Drive."
    ),
    (
        "ratelimitexceeded",
        "Google Drive giới hạn tần suất gọi API tạm thời.",
        "Đợi 1-2 phút rồi chạy lại; hạn chế chạy đồng thời nhiều tiến trình quét Drive."
    ),
    (
        "moov atom not found",
        "File MP4 nguồn bị hỏng header hoặc tải chưa trọn vẹn.",
        "Tool tự động loại bỏ clip hỏng và bốc clip khác thay thế."
    ),
    (
        "need_login",
        "Tài khoản TikTok trên profile GPM bị văng phiên đăng nhập.",
        "Mở profile GPM đăng nhập lại TikTok Studio rồi chuột phải chọn 'Hồi sinh (Đã Login lại)'."
    ),
    (
        "ffmpeg",
        "Lỗi liên quan đến FFmpeg khi xử lý video/âm thanh.",
        "Kiểm tra ffmpeg.exe đã có trong PATH hoặc thư mục tool chưa."
    ),
    (
        "database is locked",
        "CSDL SQLite đang bị khóa bởi tiến trình khác.",
        "Đóng các bản Tool Up Xào đang chạy song song rồi mở lại."
    ),
    (
        "permissionerror",
        "Không có quyền ghi/xóa tệp (thường do file đang được chương trình khác mở).",
        "Đóng ToolUpXao.exe hoặc thư mục/file đang mở rồi thử lại."
    ),
]


def trace_log(tag: str, message: str):
    """
    Ghi nhật ký chi tiết có mốc thời gian mili-giây vào temp/pipeline_trace.log (flush tức thì)
    để đọc trực tiếp / theo dõi lỗi thời gian thực khi chạy Xào, Tải Drive, VPN & Đăng TikTok.
    """
    if not message:
        return
    try:
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        clean_tag = (tag or "TRACE").strip().upper()
        with _TRACE_LOCK:
            if PIPELINE_TRACE_LOG_PATH.exists() and PIPELINE_TRACE_LOG_PATH.stat().st_size > 5 * 1024 * 1024:
                bak = TEMP_DIR / "pipeline_trace.old.log"
                try:
                    if bak.exists():
                        bak.unlink()
                    PIPELINE_TRACE_LOG_PATH.replace(bak)
                except Exception:
                    pass
            with open(PIPELINE_TRACE_LOG_PATH, "a", encoding="utf-8") as tf:
                for ln in str(message).rstrip().splitlines():
                    tf.write(f"[{now_str}] [{clean_tag}] {ln}\n")
                tf.flush()
    except Exception:
        pass


def diagnose_text(text: str) -> List[Dict[str, str]]:
    """Matches error text against known patterns and returns Vietnamese diagnoses."""
    lower = text.lower()
    matches = []
    seen = set()
    for pattern, cause, fix in DIAGNOSIS_RULES:
        if pattern in lower and pattern not in seen:
            seen.add(pattern)
            matches.append({"pattern": pattern, "cause": cause, "fix": fix})
    return matches


class _StreamTee(io.TextIOBase):
    """Forwards print()/stderr output to both original stream (if any) and runtime log."""
    def __init__(self, original_stream, logger_obj: logging.Logger, level: int):
        self.original = original_stream
        self.logger = logger_obj
        self.level = level
        self._buf = ""

    def write(self, s: str) -> int:
        if not s:
            return 0
        if self.original is not None:
            try:
                self.original.write(s)
            except Exception:
                pass
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line_clean = line.rstrip("\r")
            if line_clean:
                self.logger.log(self.level, line_clean)
        return len(s)

    def flush(self):
        if self._buf.strip():
            self.logger.log(self.level, self._buf.strip())
            self._buf = ""
        if self.original is not None:
            try:
                self.original.flush()
            except Exception:
                pass


def _write_crash_entry(title: str, detail: str):
    """Appends a formatted crash entry with auto-diagnosis to temp/app_crash.log."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode = "EXE (Frozen)" if getattr(sys, "frozen", False) else "Source (Python)"
    diags = diagnose_text(detail)

    lines = [
        "",
        "=" * 72,
        f"[{ts}] {title}",
        f"Phiên bản: {APP_VERSION} | Chế độ: {mode}",
        "-" * 72,
        detail.rstrip(),
    ]
    if diags:
        lines.append("-" * 72)
        lines.append("🔎 PHÂN TÍCH TỰ ĐỘNG:")
        for d in diags:
            lines.append(f"  • Nguyên nhân: {d['cause']}")
            lines.append(f"  • Cách xử lý : {d['fix']}")
    lines.append("=" * 72)

    try:
        with open(CRASH_LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def init_crash_and_runtime_logging():
    """Initializes runtime logging, stdout/stderr tee, faulthandler, and Qt/Python hooks."""
    global _INITIALIZED, _FAULT_FILE
    if _INITIALIZED:
        return
    _INITIALIZED = True

    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Rotating runtime logger (max 2MB x 3 files)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
        fh = RotatingFileHandler(
            RUNTIME_LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root_logger.addHandler(fh)

    # 2. Tee stdout/stderr so print() in EXE (console=False) is still recorded
    io_logger = logging.getLogger("STDOUT")
    if not isinstance(sys.stdout, _StreamTee):
        sys.stdout = _StreamTee(sys.stdout, io_logger, logging.INFO)
    err_logger = logging.getLogger("STDERR")
    if not isinstance(sys.stderr, _StreamTee):
        sys.stderr = _StreamTee(sys.stderr, err_logger, logging.ERROR)

    # 3. C-level faulthandler
    try:
        _FAULT_FILE = open(CRASH_LOG_PATH, "a", encoding="utf-8")
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
    except Exception:
        pass

    # 4. Python main-thread unhandled exception hook
    def _excepthook(exc_type, exc_value, exc_tb):
        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logging.critical("Unhandled exception:\n%s", tb_str)
        _write_crash_entry(f"CRASH: {exc_type.__name__}", tb_str)
        if sys.__excepthook__:
            sys.__excepthook__(exc_type, exc_value, exc_tb)

    # 5. Background thread unhandled exception hook
    def _thread_excepthook(args):
        tb_str = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        t_name = args.thread.name if args.thread else "unknown"
        logging.critical("Thread crash (%s):\n%s", t_name, tb_str)
        _write_crash_entry(f"THREAD CRASH ({t_name}): {args.exc_type.__name__}", tb_str)

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook

    # 6. Qt message handler (captures QtWarning, QtCritical, QtFatal)
    try:
        from PySide6.QtCore import qInstallMessageHandler, QtMsgType

        def _qt_msg_handler(mode, context, message):
            if mode in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                loc = f"{context.file}:{context.line}" if context and context.file else "Qt"
                logging.error("Qt [%s] %s (%s)", mode.name, message, loc)
                _write_crash_entry(f"QT {mode.name}", f"{message}\nLocation: {loc}")
            elif mode == QtMsgType.QtWarningMsg:
                logging.warning("Qt [Warning] %s", message)

        qInstallMessageHandler(_qt_msg_handler)
    except Exception:
        pass


def get_windows_crash_events(limit: int = 5) -> List[Dict[str, str]]:
    """Reads recent AutoTT.exe Application Error events from Windows Event Viewer."""
    if sys.platform != "win32":
        return []
    ps_cmd = (
        f"Get-WinEvent -FilterHashtable @{{LogName='Application'; Level=2}} -MaxEvents 30 -ErrorAction SilentlyContinue "
        f"| Where-Object {{ $_.Message -match 'AutoTT|Qt6Core' }} "
        f"| Select-Object -First {limit} @{{N='time';E={{$_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss')}}}}, "
        f"@{{N='msg';E={{$_.Message}}}} | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = res.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return data if isinstance(data, list) else []
    except Exception:
        return []


def build_diagnostic_report(tail_lines: int = 40) -> str:
    """Builds a human-readable Vietnamese diagnostic report from logs and Windows events."""
    out = []
    out.append("=" * 72)
    out.append("🩺 AUTOTT STUDIO - BÁO CÁO PHÂN TÍCH LỖI & NHẬT KÝ HOẠT ĐỘNG")
    out.append("=" * 72)

    # 1. Crash log
    out.append(f"\n[1] Nhật ký Crash ({CRASH_LOG_PATH}):")
    if CRASH_LOG_PATH.exists() and CRASH_LOG_PATH.stat().st_size > 0:
        lines = CRASH_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        snippet = "\n".join(lines[-tail_lines:])
        out.append(snippet)
    else:
        out.append("  ✅ Chưa ghi nhận crash nào trong app_crash.log.")

    # 2. Recent ERROR/CRITICAL lines from runtime log
    out.append(f"\n[2] Lỗi gần đây trong Runtime Log ({RUNTIME_LOG_PATH}):")
    if RUNTIME_LOG_PATH.exists() and RUNTIME_LOG_PATH.stat().st_size > 0:
        r_lines = RUNTIME_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        err_lines = [l for l in r_lines if "[ERROR]" in l or "[CRITICAL]" in l or "Traceback" in l]
        if err_lines:
            out.append("\n".join(err_lines[-20:]))
            diags = diagnose_text("\n".join(err_lines[-20:]))
            if diags:
                out.append("\n🔎 Gợi ý nguyên nhân từ Runtime Log:")
                for d in diags:
                    out.append(f"  • {d['cause']} -> {d['fix']}")
        else:
            out.append("  ✅ Không có dòng [ERROR] nào trong app_runtime.log.")
    else:
        out.append("  ℹ️ Chưa có app_runtime.log.")

    # 3. Windows Event Viewer native crashes (0xc0000409, 0xc0000005, etc.)
    out.append("\n[3] Lỗi cấp hệ thống Windows (Event Viewer - ToolUpXao / Qt6Core):")
    win_events = get_windows_crash_events(limit=3)
    if win_events:
        for ev in win_events:
            out.append(f"  • [{ev.get('time', '')}] {ev.get('msg', '').strip()}")
            diags = diagnose_text(ev.get("msg", ""))
            for d in diags:
                out.append(f"    => Nguyên nhân: {d['cause']}")
                out.append(f"    => Cách sửa  : {d['fix']}")
    else:
        out.append("  ✅ Không có lỗi hệ thống Windows nào gần đây.")

    # 4. Pipeline detailed trace log (Xào + Drive + VPN + Đăng)
    out.append(f"\n[4] Nhật ký Chi Tiết Luồng Chạy Gần Nhất ({PIPELINE_TRACE_LOG_PATH}):")
    if PIPELINE_TRACE_LOG_PATH.exists() and PIPELINE_TRACE_LOG_PATH.stat().st_size > 0:
        t_lines = PIPELINE_TRACE_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        out.append("\n".join(t_lines[-60:]))
    else:
        out.append("  ℹ️ Chưa có dữ liệu trong pipeline_trace.log.")

    out.append("\n" + "=" * 72)
    return "\n".join(out)


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    print(build_diagnostic_report())
