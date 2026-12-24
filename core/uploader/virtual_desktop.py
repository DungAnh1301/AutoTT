"""
Điều khiển Windows 11 Virtual Desktop (Desktop 1, Desktop 2...) qua COM ImmersiveShell.
Cho phép:
  1. Tự động tạo Desktop 2 ngầm (KHÔNG làm nháy hay chuyển màn hình Desktop 1 đang dùng).
  2. Đẩy bất kỳ cửa sổ GPM Chromium (chrome.exe) đang chạy sang Desktop 2 mà KHÔNG cướp chuột/phím,
     KHÔNG thu nhỏ cửa sổ (tránh đóng băng DOM/WebGL/Timepicker của TikTok Studio),
     và tuyệt đối KHÔNG đụng tới Google Chrome cá nhân của người dùng.
"""
import ctypes
from ctypes import POINTER, Structure, WINFUNCTYPE, byref, c_int, c_long, c_void_p, wintypes
import os
import uuid


class GUID(Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]

    def to_uuid_str(self) -> str:
        raw = bytes(self)
        return str(uuid.UUID(bytes_le=raw))


def _guid(s: str) -> GUID:
    g = GUID()
    txt = s if s.startswith("{") else f"{{{s}}}"
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(txt), byref(g))
    return g


# CLSID & IID chuẩn trên Windows 11 (22H2 / 23H2 build 22621 - 22631+ & fallback)
CLSID_IMMERSIVE_SHELL = "{C2F03A33-21F5-47FA-B4BB-156362A2F239}"
IID_ISERVICE_PROVIDER = "{6D5140C1-7436-11CE-8034-00AA006009FA}"

CLSID_VIRTUAL_DESKTOP_MANAGER_INTERNAL = "{C5E0CDCA-7B6E-41B2-9FC4-D93975CC467B}"
# Thứ tự ưu tiên các IID của IVirtualDesktopManagerInternal theo bản Windows 11
CANDIDATE_VDMI_IIDS = [
    # Win11 22H2/23H2 (build 22621.2215+ / 22631.xxxx) -> GetCount(), CreateDesktop() không tham số HMONITOR
    ("{53F5CA0B-158F-4124-900C-057158060B27}", "win11_23h2"),
    # Win11 24H2 (build 26100+)
    ("{53F5CA0B-158F-4124-900C-057158060B27}", "win11_23h2"),
]

IID_IVIRTUAL_DESKTOP_23H2 = "{3F07F4BE-B107-441A-AF0F-39D82529072C}"
CLSID_APPLICATION_VIEW_COLLECTION = "{1841C6D7-4F9D-42C0-AF41-8747538F10E5}"
IID_IAPPLICATION_VIEW_COLLECTION = "{1841C6D7-4F9D-42C0-AF41-8747538F10E5}"
IID_IOBJECT_ARRAY = "{92CA9DCD-5622-4BBA-A805-5E9F541BD8C9}"

CLSID_VIRTUAL_DESKTOP_MANAGER_PUBLIC = "{AA509086-5CA9-4C25-8F95-589D3C07B48A}"
IID_IVIRTUAL_DESKTOP_MANAGER_PUBLIC = "{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}"


def _vtable(ptr: c_void_p):
    return ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents


def _release_com(ptr: c_void_p):
    if ptr and ptr.value:
        try:
            vt = _vtable(ptr)
            ReleaseFn = WINFUNCTYPE(wintypes.ULONG, c_void_p)(vt[2])
            ReleaseFn(ptr)
        except Exception:
            pass


class Win11VirtualDesktopController:
    """Bộ điều khiển COM gọn nhẹ để tạo Desktop 2 và di chuyển cửa sổ Chrome GPM sang Desktop 2."""

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Chỉ hỗ trợ hệ điều hành Windows.")
        self.ole32 = ctypes.oledll.ole32
        self.user32 = ctypes.windll.user32
        self.kernel32 = ctypes.windll.kernel32
        try:
            self.ole32.CoInitialize(None)
        except Exception:
            pass

        self.sp = c_void_p()
        self.vdmi = c_void_p()
        self.avc = c_void_p()
        self.vdm_pub = c_void_p()
        self._bind_interfaces()

    def _bind_interfaces(self):
        clsid_shell = _guid(CLSID_IMMERSIVE_SHELL)
        iid_sp = _guid(IID_ISERVICE_PROVIDER)
        # CLSCTX_LOCAL_SERVER = 4
        hr = self.ole32.CoCreateInstance(byref(clsid_shell), None, 4, byref(iid_sp), byref(self.sp))
        if hr != 0 or not self.sp.value:
            raise RuntimeError(f"Không kết nối được ImmersiveShell (hr=0x{hr & 0xFFFFFFFF:08X})")

        sp_vt = _vtable(self.sp)
        QueryService = WINFUNCTYPE(c_long, c_void_p, POINTER(GUID), POINTER(GUID), POINTER(c_void_p))(sp_vt[3])

        clsid_vdmi = _guid(CLSID_VIRTUAL_DESKTOP_MANAGER_INTERNAL)
        iid_vdmi = _guid("{53F5CA0B-158F-4124-900C-057158060B27}")
        hr_vdmi = QueryService(self.sp, byref(clsid_vdmi), byref(iid_vdmi), byref(self.vdmi))
        if hr_vdmi != 0 or not self.vdmi.value:
            raise RuntimeError(
                f"Không lấy được IVirtualDesktopManagerInternal trên bản Windows này (hr=0x{hr_vdmi & 0xFFFFFFFF:08X})"
            )

        clsid_avc = _guid(CLSID_APPLICATION_VIEW_COLLECTION)
        iid_avc = _guid(IID_IAPPLICATION_VIEW_COLLECTION)
        hr_avc = QueryService(self.sp, byref(clsid_avc), byref(iid_avc), byref(self.avc))
        if hr_avc != 0 or not self.avc.value:
            raise RuntimeError(
                f"Không lấy được IApplicationViewCollection (hr=0x{hr_avc & 0xFFFFFFFF:08X})"
            )

        clsid_pub = _guid(CLSID_VIRTUAL_DESKTOP_MANAGER_PUBLIC)
        iid_pub = _guid(IID_IVIRTUAL_DESKTOP_MANAGER_PUBLIC)
        self.ole32.CoCreateInstance(byref(clsid_pub), None, 1, byref(iid_pub), byref(self.vdm_pub))

    def close(self):
        _release_com(self.vdm_pub)
        _release_com(self.avc)
        _release_com(self.vdmi)
        _release_com(self.sp)
        self.vdm_pub = c_void_p()
        self.avc = c_void_p()
        self.vdmi = c_void_p()
        self.sp = c_void_p()

    def get_desktop_count(self) -> int:
        vt = _vtable(self.vdmi)
        GetCount = WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vt[3])
        cnt = c_int(0)
        hr = GetCount(self.vdmi, byref(cnt))
        if hr != 0:
            raise RuntimeError(f"GetCount thất bại: 0x{hr & 0xFFFFFFFF:08X}")
        return int(cnt.value)

    def get_desktop_guid(self, desktop_ptr: c_void_p) -> str:
        vt = _vtable(desktop_ptr)
        GetId = WINFUNCTYPE(c_long, c_void_p, POINTER(GUID))(vt[4])
        g = GUID()
        hr = GetId(desktop_ptr, byref(g))
        if hr != 0:
            return ""
        return g.to_uuid_str()

    def list_desktops(self) -> list:
        """Trả về danh sách [(index_1based, guid_str, com_ptr)] của mọi Virtual Desktop."""
        vt = _vtable(self.vdmi)
        GetDesktops = WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(vt[7])
        arr = c_void_p()
        hr = GetDesktops(self.vdmi, byref(arr))
        if hr != 0 or not arr.value:
            raise RuntimeError(f"GetDesktops thất bại: 0x{hr & 0xFFFFFFFF:08X}")

        arr_vt = _vtable(arr)
        ArrGetCount = WINFUNCTYPE(c_long, c_void_p, POINTER(wintypes.UINT))(arr_vt[3])
        ArrGetAt = WINFUNCTYPE(c_long, c_void_p, wintypes.UINT, POINTER(GUID), POINTER(c_void_p))(arr_vt[4])

        total = wintypes.UINT(0)
        ArrGetCount(arr, byref(total))
        iid_vd = _guid(IID_IVIRTUAL_DESKTOP_23H2)

        items = []
        for i in range(total.value):
            d_ptr = c_void_p()
            if ArrGetAt(arr, i, byref(iid_vd), byref(d_ptr)) == 0 and d_ptr.value:
                items.append((i + 1, self.get_desktop_guid(d_ptr), d_ptr))
        _release_com(arr)
        return items

    def get_current_desktop_info(self) -> tuple:
        vt = _vtable(self.vdmi)
        GetCurrentDesktop = WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(vt[6])
        cur_ptr = c_void_p()
        hr = GetCurrentDesktop(self.vdmi, byref(cur_ptr))
        if hr != 0 or not cur_ptr.value:
            return (1, "")
        cur_guid = self.get_desktop_guid(cur_ptr)
        _release_com(cur_ptr)
        desktops = self.list_desktops()
        cur_idx = 1
        for idx1, g_str, d_ptr in desktops:
            if g_str.lower() == cur_guid.lower():
                cur_idx = idx1
            _release_com(d_ptr)
        return (cur_idx, cur_guid)

    def ensure_desktop_number(self, desktop_number_1based: int = 2) -> tuple:
        """
        Đảm bảo Desktop thứ `desktop_number_1based` (mặc định Desktop 2) tồn tại.
        Nếu chưa có thì tự động gọi CreateDesktop() ngầm mà KHÔNG chuyển màn hình hiện tại!
        Trả về (desktop_ptr, guid_str, created_new). Caller có trách nhiệm _release_com(desktop_ptr).
        """
        target_num = max(1, int(desktop_number_1based))
        created_new = False
        vt = _vtable(self.vdmi)
        CreateDesktop = WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(vt[10])

        while self.get_desktop_count() < target_num:
            new_ptr = c_void_p()
            hr = CreateDesktop(self.vdmi, byref(new_ptr))
            if hr != 0 or not new_ptr.value:
                raise RuntimeError(f"CreateDesktop thất bại: 0x{hr & 0xFFFFFFFF:08X}")
            _release_com(new_ptr)
            created_new = True

        desktops = self.list_desktops()
        chosen_ptr = c_void_p()
        chosen_guid = ""
        for idx1, g_str, d_ptr in desktops:
            if idx1 == target_num and not chosen_ptr.value:
                chosen_ptr = d_ptr
                chosen_guid = g_str
            else:
                _release_com(d_ptr)
        return chosen_ptr, chosen_guid, created_new

    def get_window_desktop_info(self, hwnd: int) -> dict:
        info = {"on_current_desktop": None, "desktop_guid": "", "desktop_number": None}
        if not self.vdm_pub.value or not hwnd:
            return info
        vt = _vtable(self.vdm_pub)
        IsOnCurrent = WINFUNCTYPE(c_long, c_void_p, wintypes.HWND, POINTER(wintypes.BOOL))(vt[3])
        GetWinDeskId = WINFUNCTYPE(c_long, c_void_p, wintypes.HWND, POINTER(GUID))(vt[4])

        on_cur = wintypes.BOOL(0)
        if IsOnCurrent(self.vdm_pub, wintypes.HWND(hwnd), byref(on_cur)) == 0:
            info["on_current_desktop"] = bool(on_cur.value)

        g = GUID()
        if GetWinDeskId(self.vdm_pub, wintypes.HWND(hwnd), byref(g)) == 0:
            g_str = g.to_uuid_str()
            info["desktop_guid"] = g_str
            desktops = self.list_desktops()
            for idx1, dg, d_ptr in desktops:
                if dg.lower() == g_str.lower():
                    info["desktop_number"] = idx1
                _release_com(d_ptr)
        return info

    def move_hwnd_to_desktop(self, hwnd: int, desktop_number_1based: int = 2) -> dict:
        """
        Chuyển cửa sổ `hwnd` (kể cả của tiến trình ngoài như GPM chrome.exe) sang Desktop đích.
        KHÔNG chuyển màn hình hiện tại của người dùng, KHÔNG thu nhỏ cửa sổ.
        """
        if not hwnd or not self.user32.IsWindow(wintypes.HWND(hwnd)):
            return {"ok": False, "error": f"HWND {hwnd} không hợp lệ hoặc đã đóng."}

        GA_ROOT = 2
        root_hwnd = self.user32.GetAncestor(wintypes.HWND(hwnd), GA_ROOT) or hwnd

        desk_ptr, desk_guid, created_new = self.ensure_desktop_number(desktop_number_1based)
        if not desk_ptr.value:
            return {"ok": False, "error": f"Không lấy được con trỏ Desktop {desktop_number_1based}"}

        try:
            avc_vt = _vtable(self.avc)
            RefreshCollection = WINFUNCTYPE(c_long, c_void_p)(avc_vt[11])
            GetViewForHwnd = WINFUNCTYPE(c_long, c_void_p, wintypes.HWND, POINTER(c_void_p))(avc_vt[6])

            try:
                RefreshCollection(self.avc)
            except Exception:
                pass

            view_ptr = c_void_p()
            hr_view = GetViewForHwnd(self.avc, wintypes.HWND(root_hwnd), byref(view_ptr))
            if hr_view != 0 or not view_ptr.value:
                return {
                    "ok": False,
                    "error": f"GetViewForHwnd({root_hwnd}) trả về 0x{hr_view & 0xFFFFFFFF:08X}",
                }

            try:
                vdmi_vt = _vtable(self.vdmi)
                MoveViewToDesktop = WINFUNCTYPE(c_long, c_void_p, c_void_p, c_void_p)(vdmi_vt[4])
                hr_move = MoveViewToDesktop(self.vdmi, view_ptr, desk_ptr)
                if hr_move != 0:
                    return {
                        "ok": False,
                        "error": f"MoveViewToDesktop trả về 0x{hr_move & 0xFFFFFFFF:08X}",
                    }
            finally:
                _release_com(view_ptr)

            after = self.get_window_desktop_info(root_hwnd)
            rc = wintypes.RECT()
            self.user32.GetWindowRect(wintypes.HWND(root_hwnd), byref(rc))
            is_minimized = bool(self.user32.IsIconic(wintypes.HWND(root_hwnd)))
            return {
                "ok": True,
                "hwnd": int(root_hwnd),
                "target_desktop": desktop_number_1based,
                "target_guid": desk_guid,
                "created_new_desktop": created_new,
                "after_desktop_number": after.get("desktop_number"),
                "on_current_desktop": after.get("on_current_desktop"),
                "is_minimized": is_minimized,
                "rect": [rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top],
            }
        finally:
            _release_com(desk_ptr)


def find_running_gpm_chrome_windows() -> list:
    """
    Quét toàn bộ cửa sổ GPM Browser (chrome.exe / firefox.exe thuộc thư mục GPMLogin / gpm_browser).
    TUYỆT ĐỐI bỏ qua Google Chrome cá nhân (`Google\\Chrome\\Application\\chrome.exe`).
    """
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    GW_OWNER = 4

    results = []
    WNDENUMPROC = WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindow(hwnd, GW_OWNER) != 0:
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        cls_name = cls_buf.value or ""
        if "Chrome_WidgetWin" not in cls_name and "MozillaWindowClass" not in cls_name:
            return True

        title_len = user32.GetWindowTextLengthW(hwnd)
        if title_len <= 0:
            return True
        title_buf = ctypes.create_unicode_buffer(title_len + 2)
        user32.GetWindowTextW(hwnd, title_buf, title_len + 2)

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, byref(pid))
        exe_path = ""
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if hproc:
            pbuf = ctypes.create_unicode_buffer(1024)
            psz = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, byref(psz)):
                exe_path = pbuf.value
            kernel32.CloseHandle(hproc)

        low_exe = exe_path.lower()
        # Chỉ nhận trình duyệt của GPM (gpm_browser / gpmlogin), KHÔNG đụng Chrome cá nhân!
        if "gpm_browser" not in low_exe and "gpmlogin" not in low_exe:
            return True

        rc = wintypes.RECT()
        user32.GetWindowRect(hwnd, byref(rc))
        results.append(
            {
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "title": title_buf.value,
                "exe": exe_path,
                "rect": [rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top],
                "is_minimized": bool(user32.IsIconic(hwnd)),
            }
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def move_all_gpm_windows_to_desktop(desktop_number_1based: int = 2) -> dict:
    """Tìm mọi cửa sổ Chrome GPM đang mở và đẩy sang Desktop đích (mặc định Desktop 2)."""
    wins = find_running_gpm_chrome_windows()
    ctrl = Win11VirtualDesktopController()
    try:
        cur_idx, cur_guid = ctrl.get_current_desktop_info()
        moved = []
        for w in wins:
            before = ctrl.get_window_desktop_info(w["hwnd"])
            res = ctrl.move_hwnd_to_desktop(w["hwnd"], desktop_number_1based=desktop_number_1based)
            res["title"] = w["title"]
            res["pid"] = w["pid"]
            res["before_desktop_number"] = before.get("desktop_number")
            moved.append(res)
        return {
            "user_current_desktop": cur_idx,
            "total_desktops": ctrl.get_desktop_count(),
            "found_gpm_windows": len(wins),
            "results": moved,
        }
    finally:
        ctrl.close()
