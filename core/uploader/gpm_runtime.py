import shutil
import requests

import re

import time

import os

import sys

import json

import subprocess

import urllib.parse

import threading

from pathlib import Path


def normalize_gpm_api_url(api_url):

    """Chuẩn hóa URL API GPM: hỗ trợ nhập số Port (vd 19995), IP:Port, hoặc URL đầy đủ."""

    if not api_url:

        return "http://127.0.0.1:13600/api/v3"

    raw = str(api_url).strip().rstrip("/")

    if raw.isdigit():

        return f"http://127.0.0.1:{raw}/api/v3"

    if not raw.startswith("http://") and not raw.startswith("https://"):

        raw = f"http://{raw}"

    if not raw.endswith("/api/v3"):

        if "/api/v" not in raw:

            raw = f"{raw}/api/v3"

    return raw


def get_configured_gpm_api_url():
    """Đồng nhất 1 nguồn duy nhất với core.gpm_service (tự đọc api_port.dat trên mọi máy)."""
    try:
        from core.gpm_service import gpm_service
        if gpm_service.base_url:
            return normalize_gpm_api_url(gpm_service.base_url)
    except Exception:
        pass
    return "http://127.0.0.1:13600/api/v3"


def check_gpm_alive(api_url):

    """Kiểm tra nhanh xem endpoint GPM API có đang sống và phản hồi không."""

    try:

        url = normalize_gpm_api_url(api_url)

        r = requests.get(f"{url}/profiles", timeout=1.5)

        if r.status_code == 200 and "success" in r.text:

            return True

    except Exception:

        pass

    return False


def _save_detected_gpm_api(url):

    """Lưu URL GPM tự nhận diện được vào cả 2 file cấu hình để toàn bộ tool dùng chung."""

    for cfg_rel in ["system_data/uploader_config.json", "clipcut_config.json"]:

        for p in [Path(cfg_rel), Path.cwd() / cfg_rel, Path(__file__).resolve().parent / cfg_rel]:

            if p.exists():

                try:

                    with open(p, "r", encoding="utf-8") as f:

                        data = json.load(f)

                    data["api_gpm"] = url

                    data["gpm_api"] = url

                    with open(p, "w", encoding="utf-8") as f:

                        json.dump(data, f, indent=4, ensure_ascii=False)

                except Exception:

                    pass


def calculate_grid_window(slot_idx: int = 1, total_slots: int = 4) -> tuple[int, int, int, int]:

    """

    Tính toán tọa độ và kích thước cửa sổ chia lưới màn hình:

    Hỗ trợ linh hoạt từ 1 đến 10 ô:

    - 1 ô: Toàn màn hình

    - 2 ô: 2 cột x 1 hàng (chia đôi)

    - 3-4 ô: 2 cột x 2 hàng (4 góc)

    - 5-6 ô: 3 cột x 2 hàng

    - 7-8 ô: 4 cột x 2 hàng

    - 9+ ô: 3 cột x 3 hàng

    """

TOOL_MAIN_WINDOW_HWND = None

ENABLE_FOLLOW_TOOL_GUI = True

ENABLE_HIDE_DESKTOP2 = True


def set_hide_desktop2(enabled: bool = True):

    """Bật/tắt chế độ tự động đẩy Chrome GPM sang Desktop 2 ngay khi khởi chạy."""

    global ENABLE_HIDE_DESKTOP2

    ENABLE_HIDE_DESKTOP2 = bool(enabled)


def _restore_foreground_window_safely(prev_hwnd: int):

    """Trả lại tiêu điểm chuột/phím cho cửa sổ người dùng đang thao tác nếu Chrome vừa cướp focus lúc mở."""

    if os.name != "nt" or not prev_hwnd:

        return

    try:

        import ctypes

        user32 = ctypes.windll.user32

        kernel32 = ctypes.windll.kernel32

        if not user32.IsWindow(prev_hwnd):

            return

        cur_fg = user32.GetForegroundWindow()

        if not cur_fg or cur_fg == prev_hwnd:

            return

        cur_tid = kernel32.GetCurrentThreadId()

        fg_tid = user32.GetWindowThreadProcessId(cur_fg, None)

        if fg_tid and fg_tid != cur_tid:

            user32.AttachThreadInput(cur_tid, fg_tid, True)

        user32.SetForegroundWindow(prev_hwnd)

        if fg_tid and fg_tid != cur_tid:

            user32.AttachThreadInput(cur_tid, fg_tid, False)

    except Exception:

        pass


def _start_instant_desktop2_catcher(existing_hwnds: set, prev_fg_hwnd: int = 0, log_func=None):

    """Đón lõng cửa sổ GPM Chrome mới vừa chớm hiện (<40ms) và đẩy thẳng sang Desktop 2 tức thì."""

    if os.name != "nt" or not ENABLE_HIDE_DESKTOP2:

        return

    def _worker():

        try:

            from core.uploader.virtual_desktop import (

                Win11VirtualDesktopController,

                find_running_gpm_chrome_windows,

            )

            deadline = time.time() + 6.5

            known = set(existing_hwnds or set())

            while time.time() < deadline and ENABLE_HIDE_DESKTOP2:

                wins = find_running_gpm_chrome_windows()

                new_wins = [w for w in wins if w["hwnd"] not in known]

                if new_wins:

                    ctrl = Win11VirtualDesktopController()

                    try:

                        for w in new_wins:

                            res = ctrl.move_hwnd_to_desktop(w["hwnd"], desktop_number_1based=2)

                            known.add(w["hwnd"])

                            if res.get("ok") and log_func:

                                log_func("🙈 [DESKTOP 2] Đã đẩy Chrome sang Desktop 2.")

                    finally:

                        ctrl.close()

                    _restore_foreground_window_safely(prev_fg_hwnd)

                    return

                time.sleep(0.035)

        except Exception:

            pass

    threading.Thread(target=_worker, daemon=True).start()


def set_tool_main_window(window_or_hwnd, enable_follow: bool = True):

    """Lưu handle của cửa sổ Tool chính để các cửa sổ Chrome tự động đi theo Desktop/Màn hình của Tool."""

    global TOOL_MAIN_WINDOW_HWND, ENABLE_FOLLOW_TOOL_GUI

    ENABLE_FOLLOW_TOOL_GUI = bool(enable_follow)

    if window_or_hwnd is None:

        TOOL_MAIN_WINDOW_HWND = None

        return

    try:

        if hasattr(window_or_hwnd, "winId"):

            TOOL_MAIN_WINDOW_HWND = int(window_or_hwnd.winId())

        elif isinstance(window_or_hwnd, int):

            TOOL_MAIN_WINDOW_HWND = window_or_hwnd

    except Exception:

        TOOL_MAIN_WINDOW_HWND = None


def get_monitor_work_area_of_window(hwnd=None):

    """

    Trả về (left, top, width, height) của Monitor đang chứa cửa sổ hwnd.

    Nếu không có hwnd hoặc lỗi, trả về Primary Monitor.

    """

    if os.name == "nt":

        try:

            import ctypes

            from ctypes import wintypes, Structure, byref


            class RECT(Structure):

                _fields_ = [('left', wintypes.LONG), ('top', wintypes.LONG), ('right', wintypes.LONG), ('bottom', wintypes.LONG)]


            class MONITORINFO(Structure):

                _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', RECT), ('rcWork', RECT), ('dwFlags', wintypes.DWORD)]


            user32 = ctypes.windll.user32

            if hwnd:

                hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST

            else:

                hmon = user32.MonitorFromWindow(user32.GetDesktopWindow(), 1)  # MONITOR_DEFAULTTOPRIMARY


            mi = MONITORINFO()

            mi.cbSize = ctypes.sizeof(MONITORINFO)

            if user32.GetMonitorInfoW(hmon, byref(mi)):

                ml = mi.rcWork.left

                mt = mi.rcWork.top

                mw = mi.rcWork.right - mi.rcWork.left

                mh = mi.rcWork.bottom - mi.rcWork.top

                return ml, mt, mw, mh

        except Exception:

            pass


    try:

        import ctypes

        user32 = ctypes.windll.user32

        sw = user32.GetSystemMetrics(0)

        sh = user32.GetSystemMetrics(1) - 40

        return 0, 0, sw, sh

    except Exception:

        return 0, 0, 1920, 1040


def move_window_to_same_desktop(target_hwnd, ref_hwnd):

    """

    Chuyển cửa sổ target_hwnd sang cùng Virtual Desktop (Desktop 2, 3...) với ref_hwnd

    sử dụng COM interface IVirtualDesktopManager chính thức của Windows.

    """

    if os.name != "nt" or not target_hwnd or not ref_hwnd:

        return False

    try:

        import ctypes

        from ctypes import wintypes, byref, Structure, POINTER, c_void_p, WINFUNCTYPE


        class GUID(Structure):

            _fields_ = [

                ('Data1', wintypes.DWORD),

                ('Data2', wintypes.WORD),

                ('Data3', wintypes.WORD),

                ('Data4', wintypes.BYTE * 8)

            ]


        ole32 = ctypes.oledll.ole32

        ole32.CoInitialize(None)

        clsid = GUID()

        iid = GUID()

        ole32.CLSIDFromString(ctypes.c_wchar_p('{AA509086-5CA9-4C25-8F95-589D3C07B48A}'), byref(clsid))

        ole32.IIDFromString(ctypes.c_wchar_p('{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}'), byref(iid))


        vdm = c_void_p()

        hr = ole32.CoCreateInstance(byref(clsid), None, 1, byref(iid), byref(vdm))

        if hr != 0 or not vdm:

            return False


        vtable = ctypes.cast(vdm, POINTER(POINTER(c_void_p))).contents

        GetWindowDesktopId_t = WINFUNCTYPE(ctypes.HRESULT, c_void_p, c_void_p, POINTER(GUID))

        GetWindowDesktopId = GetWindowDesktopId_t(vtable[4])

        MoveWindowToDesktop_t = WINFUNCTYPE(ctypes.HRESULT, c_void_p, c_void_p, POINTER(GUID))

        MoveWindowToDesktop = MoveWindowToDesktop_t(vtable[5])


        ref_desk_id = GUID()

        hr_get = GetWindowDesktopId(vdm, ref_hwnd, byref(ref_desk_id))

        if hr_get == 0:

            hr_move = MoveWindowToDesktop(vdm, target_hwnd, byref(ref_desk_id))

            return hr_move == 0

    except Exception:

        pass

    return False


def get_chrome_hwnd_from_driver(driver):

    """Lấy HWND thực tế của cửa sổ Chrome đang mở thông qua kỹ thuật định danh document.title chớp nhoáng."""

    if not driver:

        return None

    try:

        import ctypes, time, json

        user32 = ctypes.windll.user32

        unique_mark = f"__MERCEDES_CHROME_{int(time.time() * 1000)}__"

        orig_title = ""

        try:

            orig_title = driver.title or ""

        except Exception:

            pass


        driver.execute_script(f"document.title = '{unique_mark}';")

        time.sleep(0.04)

        hwnd = user32.FindWindowW(None, unique_mark)

        if not hwnd:

            hwnd = user32.FindWindowW("Chrome_WidgetWin_1", unique_mark)


        if orig_title:

            try:

                driver.execute_script(f"document.title = {json.dumps(orig_title)};")

            except Exception:

                pass

        return hwnd

    except Exception:

        return None


def calculate_grid_window(slot_idx: int = 1, total_slots: int = 4, ref_hwnd=None):

    """

    Tính toán tọa độ (x, y, w, h) cho từng ô trên màn hình dựa vào slot_idx và total_slots.

    Hỗ trợ đa màn hình: Tự động tính toán theo đúng màn hình đang chứa cửa sổ Tool.

    """

    if ref_hwnd is None:

        ref_hwnd = TOOL_MAIN_WINDOW_HWND


    ml, mt, sw, sh = get_monitor_work_area_of_window(ref_hwnd)


    t_slots = max(1, int(total_slots))

    if t_slots <= 1:

        # Chế độ 1 luồng: Chiều ngang thon gọn (~750px), cao ~660px, neo sát góc trên bên phải của màn hình

        w = min(750, int(sw * 0.40))

        h = min(sh, max(580, int(sh * 0.65)))

        x = ml + (sw - w)

        y = mt

        return x, y, w, h

    elif t_slots == 2:

        cols, rows = 2, 1

    elif t_slots <= 4:

        cols, rows = 2, 2

    elif t_slots <= 6:

        cols, rows = 3, 2

    elif t_slots <= 8:

        cols, rows = 4, 2

    else:

        cols, rows = 3, 3


    w = int(sw / cols)

    h = int(sh / rows)


    idx = (max(1, int(slot_idx)) - 1) % (cols * rows)

    col = idx % cols

    row = idx // cols


    x = ml + col * w

    y = mt + row * h

    return x, y, w, h


def apply_window_grid(driver, slot_idx: int = 1, total_slots: int = 4, log_func=None, ref_hwnd=None):

    """Cưỡng chế cửa sổ Chrome vào đúng ô lưới màn hình qua Selenium và tự động ném sang cùng Desktop/Màn hình với Tool."""

    if not driver:

        return

    if ref_hwnd is None:

        ref_hwnd = TOOL_MAIN_WINDOW_HWND


    try:

        x, y, w, h = calculate_grid_window(slot_idx, total_slots, ref_hwnd=ref_hwnd)
        try:
            _ = driver.current_window_handle
        except Exception:
            if hasattr(driver, "window_handles") and driver.window_handles:
                try:
                    driver.switch_to.window(driver.window_handles[-1])
                except Exception:
                    pass

        driver.set_window_rect(x=x, y=y, width=w, height=h)


        # TỰ ĐỘNG ĐẨY SANG DESKTOP 2 HOẶC ĐI THEO CỬA SỔ TOOL

        if ENABLE_HIDE_DESKTOP2:

            try:

                from core.uploader.virtual_desktop import move_all_gpm_windows_to_desktop

                move_all_gpm_windows_to_desktop(desktop_number_1based=2)

            except Exception:

                pass

        elif ENABLE_FOLLOW_TOOL_GUI and ref_hwnd:

            try:

                chrome_hwnd = get_chrome_hwnd_from_driver(driver)

                if chrome_hwnd:

                    moved = move_window_to_same_desktop(chrome_hwnd, ref_hwnd)

                    if moved and log_func:

                        log_func("🪟 [ĐI THEO TOOL] Đã tự động ném Chrome sang cùng Desktop với cửa sổ Tool!")

            except Exception:

                pass


        if log_func:

            log_func(f"📐 [CHIA KHUNG HÌNH] Đã xếp Chrome vào Ô {slot_idx}/{total_slots}: Tọa độ ({x}, {y}) - Kích thước {w}x{h}")

    except Exception as e:

        if log_func:

            log_func(f"📐 [KHUNG HÌNH] Cửa sổ Ô {slot_idx}/{total_slots} đã được định hình tại ({x}, {y} - {w}x{h})")


def auto_detect_gpm_api(force_scan=False):

    """

    Tự động quét và phát hiện Port GPM Login đang chạy trên máy (không cần người dùng gõ tay).

    1. Kiểm tra URL đã lưu trước đó trong uploader_config.json / clipcut_config.json.

    2. Quét các cổng phổ biến: 13600, 19995, 20000, 14500, 5000, 8012...

    3. Quét tất cả cổng LISTENING trên localhost qua netstat.

    4. Nếu tìm thấy cổng sống, tự động lưu lại cấu hình và trả về URL chuẩn.

    """

    if not force_scan:

        configured = get_configured_gpm_api_url()

        if configured and check_gpm_alive(configured):

            return configured


    candidates = [13600, 19995, 20000, 14500, 5000, 8012]

    try:

        sub_flags = 0x08000000 if os.name == "nt" else 0

        res = subprocess.run(

            ["netstat", "-ano", "-p", "tcp"],

            capture_output=True, text=True, errors="ignore", timeout=3, creationflags=sub_flags

        )

        for line in res.stdout.splitlines():

            parts = line.split()

            if len(parts) >= 4 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":

                addr = parts[1]

                if ":" in addr:

                    p_str = addr.rsplit(":", 1)[-1]

                    if p_str.isdigit():

                        p_val = int(p_str)

                        if p_val not in candidates and 1000 <= p_val <= 65535:

                            candidates.append(p_val)

    except Exception:

        pass


    for port in candidates:

        try:

            test_url = f"http://127.0.0.1:{port}/api/v3"

            r = requests.get(f"{test_url}/profiles", timeout=0.25)

            if r.status_code == 200 and "success" in r.text:

                _save_detected_gpm_api(test_url)

                return test_url

        except Exception:

            continue


    return get_configured_gpm_api_url() or "http://127.0.0.1:13600/api/v3"


def _kill_browser_by_debug_port(remote_port, log_func=None):

    """Tắt đúng Chrome sở hữu cổng DevTools trong âm thầm tuyệt đối (không hiện CMD, không mất chuột phím)."""

    try:

        port_str = str(remote_port).split(":")[-1].strip()

        if not port_str.isdigit():

            return False

        target_port = int(port_str)

        my_pid = os.getpid()

        killed_pids = set()


        # 1. Ưu tiên psutil xử lý trực tiếp trong Kernel Windows (0ms, không spawn cmd/taskkill)

        try:

            import psutil

            for conn in psutil.net_connections(kind='tcp'):

                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == target_port:

                    pid = conn.pid

                    if pid and pid > 4 and pid != my_pid and pid not in killed_pids:

                        try:

                            proc = psutil.Process(pid)

                            for child in proc.children(recursive=True):

                                try: child.kill()

                                except Exception: pass

                            proc.kill()

                            killed_pids.add(pid)

                        except Exception:

                            pass

        except Exception:

            pass


        # 2. Fallback bằng netstat + taskkill với cờ CREATE_NO_WINDOW tuyệt đối ẩn cửa sổ

        if not killed_pids:

            sub_flags = 0x08000000 if os.name == "nt" else 0

            si = None

            if os.name == "nt":

                si = subprocess.STARTUPINFO()

                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW

            result = subprocess.run(

                ["netstat", "-ano", "-p", "tcp"],

                capture_output=True, text=True, errors="ignore", timeout=6,

                creationflags=sub_flags, startupinfo=si

            )

            pids = set()

            for line in result.stdout.splitlines():

                cols = line.split()

                if len(cols) >= 5 and cols[0].upper() == "TCP" and cols[3].upper() == "LISTENING":

                    local_addr = cols[1]

                    if local_addr.rsplit(":", 1)[-1] == port_str and cols[-1].isdigit():

                        pid = int(cols[-1])

                        if pid > 4 and pid != my_pid:

                            pids.add(pid)

            for pid in pids:

                if pid == my_pid:

                    continue

                subprocess.run(

                    ["taskkill", "/F", "/PID", str(pid), "/T"],

                    capture_output=True, timeout=8,

                    creationflags=sub_flags, startupinfo=si

                )

                killed_pids.add(pid)


        if killed_pids:

            if log_func: log_func(f"🧹 Đã đóng Chrome giữ cổng {port_str} trong âm thầm (PID: {', '.join(map(str, sorted(killed_pids)))})")

            return True

    except Exception as e:

        if log_func: log_func(f"⚠️ Không thể đóng Chrome theo cổng DevTools: {e}")

    return False


def kill_all_orphan_gpm_chromes(log_func=None, exclude_pids=None):
    """
    Quét sạch toàn bộ Chrome Zombie / Worker mồ côi của GPM Login.
    Tự động nhận diện 100% độc lập mọi máy tính / VPS (không hardcode User/đường dẫn),
    tuyệt đối không bao giờ đụng vào Chrome cá nhân của người dùng.
    """
    try:
        import psutil
        # An toàn đa luồng: nếu đang có profile GPM khác chạy song song thì KHÔNG kill toàn cục
        if ACTIVE_PROFILES_MAP:
            return
        exclude = set(exclude_pids or [])
        exclude.add(os.getpid())
        killed = 0
        for p in psutil.process_iter(['pid', 'name', 'exe']):
            try:
                pid = p.info.get('pid')
                if not pid or pid in exclude:
                    continue
                name = (p.info.get('name') or '').lower()
                if 'chrome' not in name and 'gpmdriver' not in name:
                    continue

                is_gpm_proc = False
                if 'gpmdriver' in name:
                    is_gpm_proc = True
                else:
                    exe = (p.info.get('exe') or '').lower().replace('\\', '/')
                    if 'gpmlogin' in exe or 'gpm_browser' in exe or '/gpm/' in exe or 'gpmsoft' in exe:
                        is_gpm_proc = True
                    elif not is_gpm_proc:
                        try:
                            cmdline = ' '.join(p.cmdline() or []).lower()
                            if '--gpm-disable-machine-id' in cmdline or 'gpmsoft' in cmdline or 'gpm_browser' in cmdline or 'gpmlogin' in cmdline or '\\gpm\\' in cmdline or '/gpm/' in cmdline or 'e:\\gpm' in cmdline:
                                is_gpm_proc = True
                        except Exception:
                            pass

                if is_gpm_proc:
                    try:
                        p.kill()
                    except Exception:
                        try:
                            sub_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                            subprocess.run(["taskkill", "/F", "/PID", str(pid), "/T"], capture_output=True, timeout=5, creationflags=sub_flags)
                        except Exception:
                            pass
                    killed += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            except Exception:
                pass
        if killed > 0:
            time.sleep(0.5)
            if log_func:
                log_func(f"🧹 [DỌN SẠCH GPM] Đã giải phóng {killed} tiến trình Chrome/Worker ngầm mồ côi của GPM.")
    except Exception:
        pass


CURRENT_ACTIVE_PROFILE = None

ACTIVE_PROFILES_MAP = {}


def close_gpm_profile(profile_id, remote_port=None, log_func=None, api_url=None, clean_proxy=True):

    """Đóng đúng một profile GPM và dứt điểm kill tiến trình Chrome sở hữu cổng DevTools."""

    global CURRENT_ACTIVE_PROFILE, ACTIVE_PROFILES_MAP

    if CURRENT_ACTIVE_PROFILE and CURRENT_ACTIVE_PROFILE.get("id") == profile_id:

        CURRENT_ACTIVE_PROFILE = None

    ACTIVE_PROFILES_MAP.pop(profile_id, None)


    api_url = normalize_gpm_api_url(api_url or get_configured_gpm_api_url())

    try:

        res = requests.get(f"{api_url}/profiles/close/{profile_id}", timeout=5).json()

        if res.get("success"):

            if log_func: log_func("🛑 Đã gửi lệnh yêu cầu GPM đóng profile...")

        else:

            if log_func: log_func(f"⚠️ GPM API chưa đóng được profile: {res.get('message', 'không rõ lỗi')}")

    except Exception as e:

        if log_func: log_func(f"⚠️ API đóng profile GPM không phản hồi: {e}")


    # Xóa sạch proxy trên profile GPM nếu được yêu cầu để giữ profile sạch

    if clean_proxy and profile_id:

        try:

            requests.post(f"{api_url}/profiles/update/{profile_id}", json={"raw_proxy": ""}, timeout=3)

            if log_func: log_func("🧹 [GPM] Đã thu hồi & làm sạch proxy của Profile.")

        except Exception:

            pass


    # BẮT BUỘC: Luôn kiểm tra và kill dứt điểm tiến trình Chrome đang giữ cổng debug của profile này!

    # Tuyệt đối không để Chrome tiếp tục sống lơ lửng trên màn hình sau khi hoàn thành.

    if remote_port:

        _kill_browser_by_debug_port(remote_port, log_func)

    # Quét dọn sạch các worker / extension mồ côi còn sót lại của profile vừa đóng
    kill_all_orphan_gpm_chromes(log_func)

    return True


def close_current_active_profile(log_func=None, api_url=None):

    """Đóng profile Chrome GPM đang lưu trữ (nếu có)."""

    global CURRENT_ACTIVE_PROFILE

    if not CURRENT_ACTIVE_PROFILE:

        return False

    old_id = CURRENT_ACTIVE_PROFILE.get("id")

    old_port = CURRENT_ACTIVE_PROFILE.get("remote_port") or CURRENT_ACTIVE_PROFILE.get("port")

    old_url = api_url or CURRENT_ACTIVE_PROFILE.get("api_url")

    if log_func:

        log_func(f"🧹 [DỌN DẸP] Đang đóng Chrome GPM đang chạy ({old_id[:8]}...)...")

    ok = close_gpm_profile(old_id, old_port, log_func=log_func, api_url=old_url)

    CURRENT_ACTIVE_PROFILE = None

    return ok


def close_all_active_profiles(log_func=None, api_url=None):

    """Đóng sạch tất cả các profile Chrome GPM đang mở trong chế độ đa luồng."""

    global CURRENT_ACTIVE_PROFILE, ACTIVE_PROFILES_MAP

    profiles_to_close = list(ACTIVE_PROFILES_MAP.values())

    if CURRENT_ACTIVE_PROFILE and CURRENT_ACTIVE_PROFILE.get("id") not in ACTIVE_PROFILES_MAP:

        profiles_to_close.append(CURRENT_ACTIVE_PROFILE)


    if not profiles_to_close:

        return False


    if log_func:

        log_func(f"🧹 [DỌN DẸP TẤT CẢ] Đang đóng sạch {len(profiles_to_close)} profile Chrome GPM...")


    for p in profiles_to_close:

        p_id = p.get("id")

        p_port = p.get("remote_port") or p.get("port")

        p_url = api_url or p.get("api_url")

        try:

            close_gpm_profile(p_id, p_port, log_func=log_func, api_url=p_url, clean_proxy=True)

        except Exception:

            pass

    ACTIVE_PROFILES_MAP.clear()

    CURRENT_ACTIVE_PROFILE = None

    return True


def get_gpm_root_dynamically(api_url=None):

    """Tự động bốc Path GPM từ API lấy từ GUI hoặc dò ổ đĩa"""

    # Lớp 1: Hỏi thẳng API lấy từ GUI

    if api_url:

        api_url = normalize_gpm_api_url(api_url)

        try:

            # Dùng đúng link từ GUI để hỏi settings

            res = requests.get(f"{api_url}/settings", timeout=5).json()

            api_path = res.get("data", {}).get("profile_path")

            if api_path: 

                return api_path.replace("\\", "/")

        except:

            pass


    # Lớp 2: Dò các ổ đĩa phổ biến nếu API không nhả lúa hoặc api_url trống

    for drive in ["E", "D", "C", "F"]:

        test_path = f"{drive}:/GPM"

        if os.path.exists(test_path):

            return test_path


    return None


_last_clean_blobs_time = 0.0


def clean_tiktok_blobs(api_url=None):

    """Lệnh trảm rác - Dùng api_url từ GUI để định vị (Debounce 60s để tránh spam lệnh cmd/rd)"""

    global _last_clean_blobs_time

    now = time.time()

    if now - _last_clean_blobs_time < 60.0:

        return

    _last_clean_blobs_time = now


    root_path = get_gpm_root_dynamically(api_url)

    if not root_path:

        print("⚠️ Cảnh báo: Không tìm thấy thư mục GPM để dọn rác!")

        return


    win_path = os.path.normpath(root_path)

    try:

        cleaned_cnt = 0

        if os.path.isdir(win_path):

            for entry_name in os.listdir(win_path):

                blob_target = os.path.join(win_path, entry_name, "Default", "IndexedDB", "https_www.tiktok.com_0.indexeddb.blob")

                if os.path.exists(blob_target):

                    shutil.rmtree(blob_target, ignore_errors=True)

                    cleaned_cnt += 1

        if cleaned_cnt > 0:

            print(f"🧹 Đã gặt sạch rác TikTok ({cleaned_cnt} profiles) tại: {win_path}")

    except Exception as e:

        print(f"❌ Lỗi khi dọn rác: {e}")


def clean_profile_before_launch(p_id, profile_path=None, api_url=None, log_func=None):
    """
    Tối ưu hóa profile trước khi khởi động:
    1. Dọn sạch thư mục Default/Sessions (loại bỏ các tab cũ bị treo/lưu lại từ phiên trước),
       giúp Chrome bật lên ngay với 1 tab sạch sẽ trong 1-5 giây thay vì khôi phục 8-10 tab cũ gây nghẽn mạng 75s.
       Lưu ý: Cookies & thông tin đăng nhập TikTok vẫn bảo toàn 100% trong Default/Network/Cookies.
    2. Gỡ sạch extension ExpressVPN nếu còn sót lại.
    3. Xóa các file lockfile/Singleton mồ côi nếu có.
    """
    try:
        root_path = get_gpm_root_dynamically(api_url)
        if not root_path or not os.path.exists(root_path):
            return
        ext_id = 'fgddmllnllkalaagkghckoinaemmogpe'
        target_dir = None
        if profile_path and os.path.isdir(os.path.join(root_path, profile_path)):
            target_dir = os.path.join(root_path, profile_path)
        else:
            for d in os.listdir(root_path):
                if (p_id and p_id in d) or (profile_path and profile_path in d):
                    fp = os.path.join(root_path, d)
                    if os.path.isdir(fp):
                        target_dir = fp
                        break
        if not target_dir:
            return

        # 1. Dọn sạch Sessions (xóa tab rác phiên trước, chấm dứt việc Chrome phục hồi 8-10 tab làm đơ 75s)
        sess_dir = os.path.join(target_dir, 'Default', 'Sessions')
        if os.path.exists(sess_dir):
            try:
                shutil.rmtree(sess_dir, ignore_errors=True)
            except Exception:
                pass

        # 2. Xóa lockfile mồ côi
        for lf in ['lockfile', 'SingletonLock', 'SingletonSocket', 'SingletonCookie']:
            lp = os.path.join(target_dir, lf)
            if os.path.exists(lp):
                try:
                    os.remove(lp)
                except Exception:
                    pass

        # 3. Gỡ sạch extension ExpressVPN
        for sub in [
            os.path.join(target_dir, 'Default', 'GPMSoft', 'Extensions', ext_id),
            os.path.join(target_dir, 'Default', 'Extensions', ext_id),
            os.path.join(target_dir, 'Default', 'Local Extension Settings', ext_id),
            os.path.join(target_dir, 'Default', 'Sync Extension Settings', ext_id),
            os.path.join(target_dir, 'Default', 'DNR Extension Rules', ext_id)
        ]:
            if os.path.exists(sub):
                try:
                    shutil.rmtree(sub, ignore_errors=True)
                except Exception:
                    pass

        pref = os.path.join(target_dir, 'Default', 'Preferences')
        if os.path.exists(pref):
            try:
                import json
                with open(pref, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                ext_settings = data.get('extensions', {}).get('settings', {})
                if ext_id in ext_settings:
                    del ext_settings[ext_id]
                    with open(pref, 'w', encoding='utf-8') as f:
                        json.dump(data, f)
            except Exception:
                pass
    except Exception:
        pass


clean_profile_expressvpn_ext = clean_profile_before_launch


def get_all_profiles(api_url, log_func=None):

    """Mạch cưỡng chế lật trang - Vét sạch 156+ Profile của sếp Hảo"""

    api_url = normalize_gpm_api_url(api_url)

    all_p = []

    page = 1

    page_size = 50 

    

    while True:

        try:

            url = f"{api_url}/profiles?page={page}&page_size={page_size}"

            res = requests.get(url, timeout=4).json()

            

            if not res.get("success"):

                if log_func: log_func(f"⚠️ API báo lỗi ở trang {page}")

                break

            

            data = res.get("data", [])

            if not data:

                break

                

            all_p.extend(data)

            

            total_in_api = res.get("pagination", {}).get("total", 0)

            if total_in_api > 0 and len(all_p) >= total_in_api:

                break

                

            if len(data) < page_size:

                break

                

            page += 1

            time.sleep(0.05)

            

        except Exception as e:

            if log_func: log_func(f"❌ Lỗi quét API GPM: {e}")

            break

            

    if log_func: log_func(f"✅ Đã quét xong! Tổng kho thực tế: {len(all_p)} Profile")

    return all_p


def extract_note_suffix(name):

    """

    Tách đuôi số của mã Note, bỏ qua mã quốc gia hoặc tiền tố chữ (ví dụ: US-53-5 -> 53-5, 53-5 -> 53-5, tiktok-Us-3-4 -> 3-4, 64-BL-1-1 -> 1-1).

    """

    clean = str(name or "").strip()

    if not clean:

        return ""

    m = re.search(r'[-_](\d+[-_]\d+.*)$', clean)

    if m:

        return m.group(1).upper()

    m2 = re.search(r'(\d+[-_]\d+.*)$', clean)

    if m2:

        return m2.group(1).upper()

    return clean.upper()


def get_duplicate_gpm_suffix_profiles(api_url=None, profiles=None):

    """

    Quét toàn bộ GPM profiles và tìm các nhóm trùng đuôi số (không tính mã quốc gia).

    Trả về dict: {suffix: [list of profile dicts]} (chỉ các nhóm có >= 2 profiles).

    """

    from collections import defaultdict

    if profiles is None:

        profiles = get_all_profiles(api_url)

    

    suffix_map = defaultdict(list)

    for p in profiles:

        name = str(p.get("name") or "").strip()

        suf = extract_note_suffix(name)

        if suf:

            suffix_map[suf].append(p)

            

    return {suf: plist for suf, plist in suffix_map.items() if len(plist) > 1}


def find_gpm_duplicates_for_note(note, api_url=None, profiles=None):

    """

    Kiểm tra xem mã Note (hoặc đuôi số của nó, ví dụ 53-5) có trùng đuôi số với profile nào khác trên GPM không.

    Trả về tuple: (suffix, [danh sách profile trùng đuôi])

    """

    suf = extract_note_suffix(note)

    if not suf:

        return "", []

    if profiles is None:

        profiles = get_all_profiles(api_url)

    

    matches = []

    for p in profiles:

        p_name = str(p.get("name") or "").strip()

        p_suf = extract_note_suffix(p_name)

        if p_suf == suf:

            matches.append(p)

    return suf, matches


def get_next_sequential_note(country_code="US", part_idx=1, database=None, api_url=None):

    """

    Tự động tính toán mã Note tiếp theo theo cơ chế số STT TĂNG DẦN:

    1. Quét toàn bộ GPM profiles và toàn bộ database (slot_1, slot_2, mercedes, active db).

    2. Tìm số Series lớn nhất (bỏ qua số dị dạng hoặc ngày tháng > 10000).

    3. Trả về mã note tiếp theo: {country_code}-{max_series + 1}-{part_idx}

       Ví dụ nếu max_series hiện tại là 110:

       - country_code="PK", part_idx=1 -> 'PK-111-1'

       - country_code="US", part_idx=2 -> 'US-111-2'

    """

    api_url = normalize_gpm_api_url(api_url or get_configured_gpm_api_url())

    code = str(country_code or "US").strip().upper() or "US"

    p_idx = max(1, int(part_idx or 1))


    max_s = 0

    # 1. Quét GPM

    try:

        profiles = get_all_profiles(api_url)

        for p in profiles:

            name = str(p.get("name") or "").strip()

            suf = extract_note_suffix(name)

            if suf:

                m = re.match(r"^(\d+)[-_](\d+)$", suf)

                if m:

                    s = int(m.group(1))

                    if 0 < s < 10000 and s > max_s:

                        max_s = s

    except Exception:

        pass


    # 2. Quét các Database

    import glob

    import sqlite3

    db_paths = glob.glob("system_data/*.db")

    for db_p in db_paths:

        try:

            conn = sqlite3.connect(db_p)

            for tbl in ["channels", "local_accounts"]:

                try:

                    for row in conn.execute(f"SELECT note FROM {tbl}").fetchall():

                        n = str(row[0] or "").strip()

                        suf = extract_note_suffix(n)

                        if suf:

                            m = re.match(r"^(\d+)[-_](\d+)$", suf)

                            if m:

                                s = int(m.group(1))

                                if 0 < s < 10000 and s > max_s:

                                    max_s = s

                except Exception:

                    pass

            conn.close()

        except Exception:

            pass


    next_s = max_s + 1 if max_s > 0 else 1

    next_note = f"{code}-{next_s}-{p_idx}"

    return next_note, next_s, max_s


def get_low_number_duplicates_report(max_low_series=50, api_url=None, profiles=None):

    """

    Lọc danh sách các mã số thấp (mã từ hồi xưa <= max_low_series, ví dụ 1-1, 2-2...)

    đang có từ 2 profile trở lên trùng nhau trên GPM.

    Trả về dict: {suffix: {"series": series_num, "profiles": [profile_list]}}

    """

    dups = get_duplicate_gpm_suffix_profiles(api_url=api_url, profiles=profiles)

    low_dups = {}

    for suf, plist in sorted(dups.items()):

        m = re.match(r"^(\d+)[-_](\d+)$", suf)

        if m:

            s_num = int(m.group(1))

            if s_num <= max_low_series:

                low_dups[suf] = {

                    "suffix": suf,

                    "series": s_num,

                    "profiles": plist,

                    "count": len(plist),

                    "names": [str(p.get("name") or "") for p in plist]

                }

    return low_dups


def delete_gpm_profile(profile_id, api_url=None, log_func=None, mode=2):

    """

    Xóa profile trên GPM Login qua API v3 chính thức:

    POST /api/v3/profiles/delete/{profile_id}?mode=2 (mode 2: dọn cả dữ liệu thư mục profile).

    """

    api_url = normalize_gpm_api_url(api_url or get_configured_gpm_api_url())

    p_id = str(profile_id).strip()

    if not p_id:

        return False, "Thiếu Profile ID để xóa!"


    # 1. Gọi POST /api/v3/profiles/delete/{profile_id}?mode=2

    try:

        r = requests.post(f"{api_url}/profiles/delete/{p_id}?mode={mode}", timeout=10).json()

        if r.get("success"):

            if log_func: log_func(f"🗑️ Đã xóa profile GPM [{p_id}] qua V3 delete API (mode={mode})")

            return True, "Xóa thành công"

    except Exception as e:

        if log_func: log_func(f"⚠️ Lỗi gọi delete GPM: {e}")


    # 2. Dự phòng: GET /v2/delete?id={id}

    try:

        base_url = re.sub(r'/api/v\d+.*$', '', api_url, flags=re.IGNORECASE).rstrip('/') or "http://127.0.0.1:13600"

        r2 = requests.get(f"{base_url}/v2/delete?id={p_id}", timeout=5)

        if r2.status_code == 200 and "ok" in r2.text.lower():

            if log_func: log_func(f"🗑️ Đã xóa profile GPM [{p_id}] qua V2 delete API")

            return True, "Xóa thành công"

    except Exception:

        pass


    return False, f"Không thể xóa profile {p_id} trên GPM!"


def find_profile_by_name(profile_name, api_url=None, log_func=None, raw_gpm_name=None):

    """

    Tìm profile GPM theo tên profile (ưu tiên API search nhanh ~50ms, dự phòng quét lật trang).

    Hỗ trợ đối soát thông minh:

    1. Tìm theo profile_name chính xác.

    2. Nếu không thấy: kiểm tra raw_gpm_name (tên GPM gốc được lưu trong Database).

    3. Nếu vẫn không thấy: tự động tra cứu trong Database Local xem note này có raw_gpm_name không.

    4. Nếu vẫn không thấy: khớp thông minh theo đuôi số ID (ví dụ PK-76-1 khớp với profile SA-76-1).

    """

    import re

    api_url = normalize_gpm_api_url(api_url or get_configured_gpm_api_url())

    clean_name = str(profile_name or "").strip()

    if not clean_name and not raw_gpm_name:

        return None


    candidates = []

    if clean_name:

        candidates.append(clean_name)

    if raw_gpm_name and str(raw_gpm_name).strip():

        r_clean = str(raw_gpm_name).strip()

        if r_clean not in candidates:

            candidates.append(r_clean)


    # Nếu chưa có raw_gpm_name, thử tra cứu nhanh từ LocalSlotDatabase

    if len(candidates) == 1 and clean_name:

        try:

            from local_slot_database import LocalSlotDatabase

            db = LocalSlotDatabase()

            acc = db.get_account(clean_name)

            if acc and acc.get("raw_gpm_name"):

                r_db = str(acc.get("raw_gpm_name")).strip()

                if r_db and r_db not in candidates:

                    candidates.append(r_db)

        except Exception:

            pass


    # 1. Gọi API search nhanh của GPM theo từng candidate

    for cand in candidates:

        try:

            url = f"{api_url}/profiles?search={requests.utils.quote(cand)}"

            res = requests.get(url, timeout=3).json()

            if res.get("success"):

                for p in res.get("data", []):

                    p_name = str(p.get("name", "")).strip()

                    if p_name.casefold() == cand.casefold():

                        if cand != clean_name and log_func:

                            log_func(f"💡 Tìm thấy profile GPM gốc: [{p_name}] cho Note [{clean_name}]")

                        return p

        except Exception:

            pass


    # 2. Dự phòng: quét lật trang toàn bộ profiles

    profiles = get_all_profiles(api_url, log_func=log_func)

    for cand in candidates:

        for p in profiles:

            p_name = str(p.get("name", "")).strip()

            if p_name.casefold() == cand.casefold():

                if cand != clean_name and log_func:

                    log_func(f"💡 Tìm thấy profile GPM gốc: [{p_name}] cho Note [{clean_name}]")

                return p


    # 3. Khớp thông minh theo hậu tố số ID (ví dụ: '53-5', 'PK-53-5', 'US-53-5' đều nhận diện đuôi '53-5')

    if clean_name:

        target_suf = extract_note_suffix(clean_name).casefold()

        if target_suf:

            matching_profiles = []

            for p in profiles:

                p_name = str(p.get("name", "")).strip()

                p_suf = extract_note_suffix(p_name).casefold()

                if p_suf == target_suf:

                    matching_profiles.append(p)

            

            if len(matching_profiles) == 1:

                p = matching_profiles[0]

                p_name = str(p.get("name", "")).strip()

                if log_func:

                    log_func(f"💡 Khớp thông minh profile GPM theo đuôi ID: [{p_name}] cho Note [{clean_name}]")

                return p

            elif len(matching_profiles) > 1:

                # Nếu có nhiều profile trùng đuôi số, thử khớp prefix quốc gia của clean_name

                prefix_clean = clean_name.split("-")[0].split("_")[0].casefold()

                matched_with_prefix = []

                for p in matching_profiles:

                    p_name = str(p.get("name", "")).strip()

                    p_prefix = p_name.split("-")[0].split("_")[0].casefold()

                    if prefix_clean and prefix_clean == p_prefix:

                        matched_with_prefix.append(p)

                if len(matched_with_prefix) == 1:

                    p = matched_with_prefix[0]

                    p_name = str(p.get("name", "")).strip()

                    if log_func:

                        log_func(f"💡 Khớp chính xác quốc gia và đuôi ID profile GPM: [{p_name}] cho Note [{clean_name}]")

                    return p

                # Nếu không khớp prefix hoặc có nhiều profile cùng prefix:

                # TUYỆT ĐỐI KHÔNG TỰ CHỌN BỪA PROFILE ĐẦU TIÊN để tránh đổi nhầm profile!

                if log_func:

                    log_func(f"⚠️ Phát hiện {len(matching_profiles)} profile GPM trùng đuôi [{target_suf}]: {[str(x.get('name')) for x in matching_profiles]}. Không thể tự ý đoán profile!")

                return None


    return None


def rename_gpm_profile(

old_name, new_name, api_url=None, log_func=None, raw_gpm_name=None):

    """

    Đổi tên profile trên GPM Login qua API một cách QUYẾT LIỆT VÀ CHUẨN XÁC:

    1. Kiểm tra tồn tại profile cũ. Nếu có nhiều profile trùng mã số thấp mà không khớp tên chính xác,

       tuyệt đối không đoán bừa mà báo lỗi rõ ràng để người dùng xử lý.

    2. Kiểm tra xung đột: Đảm bảo tên mới chưa tồn tại trên GPM dưới profile ID khác.

    3. Thực thi đổi tên qua cả Endpoint V2 và V3.

    4. Đối soát quyết liệt đa chiều (Direct ID check + Search API check) lặp lại đến 6 lần.

    5. Chỉ khi GPM thực tế phản hồi đúng 100% tên mới mới kết luận thành công.

       Nếu GPM không đổi, trả về False ngay lập tức để chặn sửa Database!

    """

    global CURRENT_ACTIVE_PROFILE

    api_url = normalize_gpm_api_url(api_url or get_configured_gpm_api_url())


    def write_log(txt):

        if log_func:

            log_func(txt)

        else:

            try:

                print(txt)

            except Exception:

                pass


    old_name_clean = str(old_name or "").strip()

    new_name_clean = str(new_name or "").strip()

    if not old_name_clean or not new_name_clean:

        return False, "Mã Note cũ và mới không được để trống!"


    if old_name_clean.casefold() == new_name_clean.casefold():

        return False, "Mã Note mới trùng với mã Note hiện tại!"


    # Bước 1: Tìm profile tương ứng với tên cũ

    target = find_profile_by_name(old_name_clean, api_url=api_url, log_func=log_func, raw_gpm_name=raw_gpm_name)

    if not target:

        # Kiểm tra xem có phải do trùng nhiều profile đuôi số không

        suf, dups = find_gpm_duplicates_for_note(old_name_clean, api_url=api_url)

        if len(dups) > 1:

            dup_names = [str(p.get("name") or "") for p in dups]

            return False, (

                f"❌ Phát hiện {len(dups)} profile GPM đang trùng số [{suf}]: {dup_names}.\n"

                f"Vì các mã số thấp bị trùng từ trước, tool không thể tự ý đoán profile để đổi tên!\n"

                f"Vui lòng vào '🔍 Trùng GPM' dọn bớt profile thừa hoặc chỉ định rõ tên profile chính xác trên GPM."

            )

        return False, f"Không tìm thấy profile có tên [{old_name_clean}] trên GPM-Login!"


    profile_id = target.get("id")


    # Bước 2: Kiểm tra xung đột tên mới trên GPM (tránh trùng lặp thêm profile)

    existing_new = find_profile_by_name(new_name_clean, api_url=api_url, log_func=None)

    if existing_new and existing_new.get("id") != profile_id:

        return False, (

            f"❌ Trên GPM đã tồn tại profile mang tên [{new_name_clean}] (ID: {existing_new.get('id')[:8]}...)!\n"

            f"Không thể đổi tên sang [{new_name_clean}] để tránh xung đột dữ liệu trên GPM."

        )


    # Xác định Base URL gốc của GPM (bỏ /api/v3 hoặc /v3)

    base_url = re.sub(r'/api/v\d+.*$', '', api_url, flags=re.IGNORECASE).rstrip('/') or "http://127.0.0.1:13600"


    success_renamed = False


    # Bước 3a: Dùng API /v2/update (Endpoint cốt lõi đổi tên profile trong GPM Login)

    try:

        url_v2 = f"{base_url}/v2/update?id={profile_id}&name={requests.utils.quote(new_name_clean)}"

        res_v2 = requests.get(url_v2, timeout=4)

        if res_v2.status_code == 200 and "true" in res_v2.text.lower():

            success_renamed = True

            write_log(f"✅ GPM V2 API đổi tên thành công: [{new_name_clean}]")

    except Exception as e_v2:

        write_log(f"⚠️ Gọi GPM V2 update: {e_v2}")


    # Bước 3b: Gọi thêm POST /api/v3/profiles/update/{profile_id} để đồng bộ cả V3

    try:

        update_url = f"{api_url}/profiles/update/{profile_id}"

        payload = {

            "profile_name": new_name_clean,

            "name": new_name_clean,

            "title": new_name_clean,

            "note": new_name_clean,

        }

        requests.post(

            update_url,

            json=payload,

            headers={"Content-Type": "application/json"},

            timeout=3

        )

    except Exception:

        pass


    # Bước 4: ĐỐI SOÁT THỰC TẾ QUYẾT LIỆT TRÊN GPM (Thử lại đến 6 lần, mỗi lần cách 0.4s)

    # BẮT BUỘC tên profile trả về từ GPM phải khớp 100% với new_name_clean mới tính là thành công!

    success_verified = False

    last_act_name = ""

    for attempt in range(1, 7):

        time.sleep(0.4)

        try:

            check_res = requests.get(f"{api_url}/profiles/{profile_id}", timeout=4).json()

            act_name = str(check_res.get("data", {}).get("name", "")).strip()

            last_act_name = act_name

            if act_name.casefold() == new_name_clean.casefold():

                # Cross-check qua search API để chắc chắn GPM đã cập nhật chỉ mục tìm kiếm

                try:

                    s_res = requests.get(f"{api_url}/profiles?search={requests.utils.quote(new_name_clean)}", timeout=3).json()

                    s_list = s_res.get("data", [])

                    found_in_search = any(p.get("id") == profile_id for p in s_list)

                except Exception:

                    found_in_search = True


                if found_in_search or attempt >= 2:

                    success_verified = True

                    write_log(f"✅ [ĐỐI SOÁT GPM THÀNH CÔNG CHUẨN XÁC 100%] Lần {attempt}: Tên thực tế trên GPM đã đổi thành [{act_name}]!")

                    break

            else:

                write_log(f"⏳ [Đang đối soát lần {attempt}/6] GPM chưa cập nhật xong (tên hiện tại: '{act_name}', kỳ vọng: '{new_name_clean}')...")

                # Thử kích hoạt lại update nếu lần đầu GPM chưa nhận

                try:

                    requests.get(f"{base_url}/v2/update?id={profile_id}&name={requests.utils.quote(new_name_clean)}", timeout=3)

                    requests.post(f"{api_url}/profiles/update/{profile_id}", json={"name": new_name_clean, "profile_name": new_name_clean, "title": new_name_clean, "note": new_name_clean}, timeout=3)

                except Exception:

                    pass

        except Exception as e_chk:

            write_log(f"⚠️ [Đang đối soát lần {attempt}/6] Lỗi truy vấn API kiểm tra: {e_chk}")


    if not success_verified:

        err_msg = (

            f"⛔ GPM THỰC TẾ CHƯA ĐỔI TÊN!\n"

            f"Đã kiểm tra 6 lần qua API nhưng tên trên GPM vẫn là [{last_act_name or 'Chưa xác định'}] (kỳ vọng: [{new_name_clean}]).\n"

            f"Tool ĐÃ HỦY THAO TÁC và giữ nguyên mã Note cũ để bảo vệ toàn vẹn dữ liệu!"

        )

        write_log(f"❌ {err_msg}")

        return False, err_msg


    if CURRENT_ACTIVE_PROFILE and CURRENT_ACTIVE_PROFILE.get("id") == profile_id:

        CURRENT_ACTIVE_PROFILE["name"] = new_name_clean

    write_log(f"✅ Đã đổi tên Profile GPM: [{old_name_clean}] ➔ [{new_name_clean}] (ID: {profile_id[:8]}...)")

    return True, f"Đã đổi tên Profile GPM thành công: [{new_name_clean}]"


def open_gpm_profile(profile_name, log_func=None, api_url=None, close_prev=True, raw_gpm_name=None, proxy=None, slot_idx=None, total_slots=4, gpm_uuid=None):

    """Mạch khớp lệnh 1:1 và mở trình duyệt.

    Quy tắc chuyển giao an toàn:

    Sau khi đổi VPN khác -> tìm thấy GPM chuẩn của profile_name -> mới tắt Chrome cũ đi -> rồi bật Chrome mới!

    Hỗ trợ tìm kiếm theo cả raw_gpm_name (profile GPM gốc) và hậu tố đuôi số.

    Hỗ trợ gán proxy (127.0.0.1:port) tự động vào profile trước khi mở.

    Hỗ trợ chia khung hình theo ô (slot_idx: 1..total_slots).

    """

    global CURRENT_ACTIVE_PROFILE, ACTIVE_PROFILES_MAP

    api_url = normalize_gpm_api_url(api_url or get_configured_gpm_api_url())


    def write_log(txt):

        if log_func:

            log_func(txt)

        else:

            try:

                print(txt)

            except Exception:

                try:

                    sys.stdout.buffer.write(f"{txt}\n".encode("utf-8", errors="replace"))

                    sys.stdout.buffer.flush()

                except Exception:

                    pass


    # Chỉ dọn Chrome/Worker Zombie khi không có luồng song song khác đang mở profile GPM
    if not ACTIVE_PROFILES_MAP:
        kill_all_orphan_gpm_chromes(log_func)

    # TRUYỀN API_URL TỪ GUI VÀO ĐÂY ĐỂ DỌN RÁC

    import threading
    threading.Thread(target=clean_tiktok_blobs, args=(api_url,), daemon=True).start()


    try:

        # 1. Định danh GPM kép: Ưu tiên UUID thật (bất tử khi đổi Note), fallback tìm theo Note + auto-retry 3 lần!
        target = None
        clean_uuid = str(gpm_uuid or "").strip()
        if clean_uuid and len(clean_uuid) >= 24 and "-" in clean_uuid:
            try:
                chk_r = requests.get(f"{api_url}/profiles/{clean_uuid}", timeout=4)
                if chk_r.status_code == 200:
                    chk_j = chk_r.json()
                    if chk_j.get("success") and isinstance(chk_j.get("data"), dict):
                        target = {"id": clean_uuid, "name": chk_j["data"].get("name") or raw_gpm_name or profile_name}
                        write_log(f"🆔 [GPM UUID] Khớp thẳng Profile theo UUID cố định: {clean_uuid[:8]}... (Note: {profile_name})")
            except Exception:
                pass

        if not target:
            for _gpm_try in range(1, 4):
                target = find_profile_by_name(profile_name, api_url=api_url, log_func=log_func, raw_gpm_name=raw_gpm_name)
                if target:
                    break
                if _gpm_try < 3:
                    write_log(f"⏳ [GPM Thử lại {_gpm_try}/3] Chưa thấy '{profile_name}' trong cache GPM -> Làm mới sau 1.5s...")
                    try:
                        GPM_PROFILE_CACHE.clear()
                    except Exception:
                        pass
                    time.sleep(1.5)

        if not target:
            write_log(f"⚠️ [GPM NOT FOUND] Đã thử 3 lần nhưng không tìm thấy Profile '{profile_name}' (UUID: {clean_uuid or 'chưa có'}) trên GPM-Login!")
            return False, f"GPM_NOT_FOUND: Không tìm thấy Profile nào tên: {profile_name}"

        p_id = target['id']
        actual_name = target.get('name') or profile_name
        write_log(f"✅ Đã tìm thấy GPM chuẩn [{actual_name}] cho Note [{profile_name}]: ID {p_id[:8]}...")


        # 1.4. NẾU CÓ TRUYỀN PROXY -> TỰ ĐỘNG GÁN VÀO PROFILE GPM

        if proxy:

            try:

                write_log(f"🌐 [GPM] Đang gán proxy {proxy} vào Profile [{actual_name}]...")

                update_res = requests.post(

                    f"{api_url}/profiles/update/{p_id}",

                    json={"raw_proxy": str(proxy).strip()},

                    headers={"Content-Type": "application/json"},

                    timeout=5

                ).json()

                if update_res.get("success"):

                    write_log(f"✅ [GPM] Đã đồng bộ Proxy {proxy} thành công!")

                else:

                    write_log(f"⚠️ [GPM] Phản hồi cập nhật proxy: {update_res}")

            except Exception as e_px:

                write_log(f"⚠️ [GPM] Lỗi gọi API cập nhật proxy: {e_px}")


        # 1.5. ĐÃ TÌM THẤY GPM CHUẨN -> NẾU CÓ CHROME CŨ ĐANG CHẠY THÌ MỚI TẮT ĐI TRƯỚC KHI BẬT CHROME MỚI

        if close_prev and CURRENT_ACTIVE_PROFILE:

            old_id = CURRENT_ACTIVE_PROFILE.get("id")

            old_port = CURRENT_ACTIVE_PROFILE.get("remote_port") or CURRENT_ACTIVE_PROFILE.get("port")

            old_name = CURRENT_ACTIVE_PROFILE.get("name") or "Cũ"

            if old_id and old_id != p_id:

                write_log(f"🧹 [CHUYỂN GIAO] Đã đổi VPN & tìm thấy GPM chuẩn [{actual_name}] -> Đang tắt Chrome cũ [{old_name}] ({old_id[:8]}...)...")

                close_gpm_profile(old_id, old_port, log_func=log_func, api_url=api_url)

                time.sleep(1.2)


        # 2. Ra lệnh mở qua API v3 (BẬT CHROME MỚI, hỗ trợ chia khung hình theo ô)

        grid_params = ""

        if slot_idx:

            gx, gy, gw, gh = calculate_grid_window(slot_idx, total_slots=total_slots)

            grid_params = f"?win_pos={gx},{gy}&win_size={gw},{gh}&win_scale=0.8"

            write_log(f"📐 [KHUNG HÌNH] Đang mở Chrome tại Ô {slot_idx}/{total_slots} ({gx}, {gy} - {gw}x{gh})...")


        # Thêm cờ dập popup, tối ưu hiệu năng và triệt tiêu nghẽn mạng lúc khởi động
        crash_flags = [
            "--disable-features=NetworkChangeNotifier,WinHttpNetworkService,CalculateNativeWinOcclusion,AudioServiceOutOfProcess",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--disable-client-side-phishing-detection",
            "--disable-sync",
            "--disable-default-apps",
            "--remote-allow-origins=*",
            "--lang=en-US",
            "--accept-lang=en-US,en;q=0.9"
        ]
        # Nếu dùng ExpressVPN CLI toàn máy (không truyền proxy riêng), thêm --no-proxy-server
        # để Chrome không bao giờ gọi Windows WinHTTP dò WPAD gây treo 60s!
        if not proxy:
            crash_flags.append("--no-proxy-server")

        flags_space = urllib.parse.quote(" ".join(crash_flags))

        flags_comma = urllib.parse.quote(",".join(crash_flags))

        # GPM API v3 nhận 'addination_args' (space-separated); các bản khác nhận 'add_args' (comma-separated). Truyền cả 2:

        add_crash_arg = f"addination_args={flags_space}&add_args={flags_comma}"

        if grid_params:

            grid_params += f"&{add_crash_arg}"

        else:

            grid_params = f"?{add_crash_arg}"


        clean_profile_before_launch(p_id, profile_path=target.get('profile_path'), api_url=api_url, log_func=write_log)

        write_log(f"🚀 Đang kích nổ bật Chrome mới cho [{actual_name}]...")

        prev_fg_hwnd = 0
        if ENABLE_HIDE_DESKTOP2 and os.name == "nt":
            try:
                import ctypes
                from core.uploader.virtual_desktop import find_running_gpm_chrome_windows
                prev_fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
                before_hwnds = {w["hwnd"] for w in find_running_gpm_chrome_windows()}
                _start_instant_desktop2_catcher(before_hwnds, prev_fg_hwnd=prev_fg_hwnd, log_func=write_log)
            except Exception:
                pass

        open_url = f"{api_url}/profiles/start/{p_id}{grid_params}"

        res = requests.get(open_url, timeout=20).json()

        if ENABLE_HIDE_DESKTOP2 and os.name == "nt":
            try:
                from core.uploader.virtual_desktop import move_all_gpm_windows_to_desktop
                move_all_gpm_windows_to_desktop(desktop_number_1based=2)
                _restore_foreground_window_safely(prev_fg_hwnd)
            except Exception:
                pass


        if res.get("success"):

            data = res.get("data", {})

            remote_port = data.get("remote_debugging_address")

            driver_path = data.get("driver_path")

            

            write_log(f"🚀 Trình duyệt đã lên tại Port: {remote_port}")


            

            browser_info = {

                "id": p_id,

                "name": actual_name,

                "note": profile_name,

                "port": remote_port.split(":")[-1],

                "remote_port": remote_port,

                "driver": driver_path,

                "api_url": api_url,

                "slot_idx": slot_idx

            }

            CURRENT_ACTIVE_PROFILE = browser_info

            ACTIVE_PROFILES_MAP[p_id] = browser_info

            return True, browser_info

        else:

            return False, f"❌ GPM từ chối mở: {res.get('message')}"


    except Exception as e:

        return False, f"❌ Lỗi kết nối API GPM: {str(e)}"


