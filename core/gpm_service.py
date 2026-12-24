"""
GPM Service - Giao tiếp với GPM API cục bộ (GPMLogin).
Hỗ trợ mở Profile, lấy port remote debugging CDP, kết nối Selenium và đóng Profile.
"""

import logging
import os
import time
from pathlib import Path
import requests
from typing import Dict, Any, Optional, Tuple, List
from config.settings import DEFAULT_GPM_URL, load_app_settings, save_app_settings

logger = logging.getLogger(__name__)


def auto_detect_gpm_url() -> Optional[str]:
    """
    Tự động quét và phát hiện URL GPM API trên PC (chuẩn cơ chế v32_pro):
    1. Quét tiến trình GPMLogin.exe đang chạy -> lấy đường dẫn thư mục -> đọc api_port.dat.
    2. Quét các đường dẫn cài đặt tiêu chuẩn của GPMLogin:
       - %LOCALAPPDATA%/Programs/GPMLogin/api_port.dat
       - C:/Program Files/GPMLogin/api_port.dat
       - C:/Program Files (x86)/GPMLogin/api_port.dat
       - %APPDATA%/GPMLogin/api_port.dat
    3. Thử kết nối nhanh các cổng phổ biến: [13600, 19995, 19996, 19997, 19998, 14321, 5555].
    """
    # 1. Quét từ tiến trình đang chạy qua psutil
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if "gpmlogin" in pname:
                    exe_path = proc.info.get("exe")
                    if exe_path:
                        port_file = Path(exe_path).parent / "api_port.dat"
                        if port_file.exists():
                            port = port_file.read_text(encoding="utf-8").strip()
                            if port.isdigit():
                                candidate = f"http://127.0.0.1:{port}"
                                if _ping_gpm_api(candidate):
                                    logger.info(f"Phát hiện GPM từ tiến trình GPMLogin: {candidate}")
                                    return candidate
            except Exception:
                continue
    except Exception as e:
        logger.debug(f"psutil scan error: {e}")

    # 2. Quét các vị trí cài đặt tiêu chuẩn
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "GPMLogin" / "api_port.dat",
        Path("C:/Program Files/GPMLogin/api_port.dat"),
        Path("C:/Program Files (x86)/GPMLogin/api_port.dat"),
        Path(os.environ.get("APPDATA", "")) / "GPMLogin" / "api_port.dat",
    ]
    for p in candidates:
        if p.exists():
            try:
                port = p.read_text(encoding="utf-8").strip()
                if port.isdigit():
                    candidate = f"http://127.0.0.1:{port}"
                    if _ping_gpm_api(candidate):
                        logger.info(f"Phát hiện GPM từ tệp api_port.dat ({p}): {candidate}")
                        return candidate
            except Exception:
                pass

    # 3. Quét nhanh các cổng phổ biến
    common_ports = [13600, 19995, 19996, 19997, 19998, 14321, 5555]
    for port in common_ports:
        candidate = f"http://127.0.0.1:{port}"
        if _ping_gpm_api(candidate):
            logger.info(f"Phát hiện GPM qua cổng mở: {candidate}")
            return candidate

    return None


def _ping_gpm_api(url: str, timeout: float = 1.2) -> bool:
    """Kiểm tra nhanh endpoint GPM API có phản hồi hay không."""
    try:
        res = requests.get(f"{url.rstrip('/')}/api/v3/profiles", timeout=timeout)
        return res.status_code in [200, 401, 403]
    except Exception:
        return False


def find_gpm_executable() -> Optional[str]:
    """Locate GPMLogin.exe on any Windows machine without hardcoding user paths."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    candidates = [
        os.path.join(local_app, "Programs", "GPMLogin", "GPMLogin.exe"),
        os.path.join(local_app, "GPMLogin", "GPMLogin.exe"),
        os.path.join(user_profile, "AppData", "Local", "Programs", "GPMLogin", "GPMLogin.exe"),
    ]
    for drv in ("C:\\", "D:\\", "E:\\", "F:\\"):
        candidates.extend([
            os.path.join(drv, "Program Files", "GPMLogin", "GPMLogin.exe"),
            os.path.join(drv, "Program Files (x86)", "GPMLogin", "GPMLogin.exe"),
            os.path.join(drv, "GPMLogin", "GPMLogin.exe"),
        ])
    for p in candidates:
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return None


class GPMService:
    def __init__(self, base_url: str = None, timeout: float = 10.0):
        # Nạp URL từ cấu hình đã lưu nếu có
        saved_settings = load_app_settings()
        saved_url = saved_settings.get("gpm_url", "")
        self.base_url = (base_url or saved_url or "").rstrip("/")
        self.timeout = timeout

    def is_api_available(self) -> Tuple[bool, str]:
        """Check if local GPM API server is running and reachable."""
        if not self.base_url:
            return False, "Chưa cấu hình URL GPM (Bấm '⚡ Tự Động Quét GPM')"
        try:
            # Try hitting profile list or base endpoint
            res = requests.get(f"{self.base_url}/api/v3/profiles", timeout=3.0)
            if res.status_code in [200, 401, 403]:
                return True, "Kết nối GPM API thành công"
            return False, f"GPM API trả về mã HTTP {res.status_code}"
        except requests.exceptions.ConnectionError:
            return False, f"Không thể kết nối GPM tại {self.base_url}. Vui lòng mở ứng dụng GPMLogin."
        except Exception as e:
            return False, f"Lỗi kết nối GPM: {str(e)}"

    def ensure_gpm_running(self, wait_seconds: float = 15.0) -> Tuple[bool, str]:
        """
        If GPMLogin API is not yet reachable, automatically launch GPMLogin.exe minimized
        in the background and wait until its local API port comes online.
        """
        if _ping_gpm_api(self.base_url, timeout=0.8):
            return True, self.base_url

        detected = auto_detect_gpm_url()
        if detected:
            self.base_url = detected
            return True, detected

        # Do not auto-launch GUI app during unit tests
        import sys
        if "unittest" in sys.modules:
            return False, "Skipped auto-launch in unittest"

        exe_path = find_gpm_executable()
        if not exe_path:
            return False, "Không tìm thấy GPMLogin.exe trên máy."

        try:
            import subprocess, time
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 7  # SW_SHOWMINNOACTIVE (chạy thu nhỏ dưới khay, không cướp tiêu điểm)
            subprocess.Popen([exe_path], cwd=os.path.dirname(exe_path), startupinfo=si)

            deadline = time.time() + wait_seconds
            while time.time() < deadline:
                time.sleep(0.7)
                if _ping_gpm_api(self.base_url, timeout=0.6):
                    return True, self.base_url
                detected = auto_detect_gpm_url()
                if detected:
                    self.base_url = detected
                    return True, detected
            return False, "Đã mở GPMLogin nhưng API chưa phản hồi kịp."
        except Exception as e:
            return False, f"Không thể tự bật GPMLogin.exe: {e}"

    def list_profiles(self, per_page: int = 500, *, strict: bool = False) -> List[Dict[str, Any]]:
        """
        Fetch ALL profiles managed in GPM with automatic pagination.
        Handles large profile collections (hundreds or thousands of profiles).
        """
        ready, message = self.ensure_gpm_running()
        if strict and not ready:
            raise RuntimeError(f"Không thể kết nối GPM: {message}")
        all_profiles: List[Dict[str, Any]] = []
        page = 1
        url = f"{self.base_url}/api/v3/profiles"
        try:
            while True:
                res = requests.get(
                    url,
                    params={"page": page, "per_page": per_page},
                    timeout=self.timeout
                )
                if res.status_code != 200:
                    if strict:
                        raise RuntimeError(f"GPM trả về HTTP {res.status_code} khi kiểm tra tên")
                    logger.warning(f"GPM list_profiles page {page} trả về HTTP {res.status_code}")
                    break

                data = res.json()
                if isinstance(data, list):
                    all_profiles.extend(data)
                    break

                if isinstance(data, dict):
                    batch = data.get("data", [])
                    if strict and (data.get("success") is False or not isinstance(batch, list) or not batch):
                        raise RuntimeError("Không đọc được đầy đủ danh sách profile GPM")
                    if not batch:
                        break
                    all_profiles.extend(batch)

                    pagination = data.get("pagination", {})
                    if strict and "total_page" not in pagination and len(batch) >= per_page:
                        raise RuntimeError("Không xác định được số trang danh sách GPM")
                    total_page = int(pagination.get("total_page", 1))
                    if page >= total_page:
                        break
                    page += 1
                else:
                    if strict:
                        raise RuntimeError("GPM trả về danh sách profile không hợp lệ")
                    break

            return all_profiles
        except Exception as e:
            if strict:
                raise RuntimeError(f"Không kiểm tra được danh sách GPM: {e}") from e
            logger.error(f"Lỗi lấy danh sách profile GPM: {e}")
            return all_profiles

    def start_profile(
        self,
        profile_id: str,
        win_scale: float = 0.8,
        win_pos: str = "0,0"
    ) -> Dict[str, Any]:
        """
        Start a GPM Profile by UUID or Profile ID.
        Returns dict containing:
        - success (bool)
        - remote_debugging_address (str): host:port to connect CDP
        - driver_path (str): path to chromedriver provided by GPM
        - message (str)
        - raw (dict)
        """
        profile_id = str(profile_id).strip()
        if not profile_id:
            return {"success": False, "message": "Mã Profile GPM không hợp lệ"}

        self.ensure_gpm_running()

        try:
            from core.vpn_manager import ensure_gpm_only_split_tunnel
            ensure_gpm_only_split_tunnel(force_switch_from_bypass=False)
        except Exception:
            pass

        params = {
            "win_scale": win_scale,
            "win_pos": win_pos
        }

        # Khởi động Chrome GPM có thể mất hơn 10 giây (nhất là máy nhiều profile):
        # dùng timeout riêng rộng hơn timeout đọc thường để không báo lỗi oan khi GPM vẫn đang mở Chrome.
        start_timeout = max(float(self.timeout or 10.0), 45.0)

        # Try API v3 first
        url_v3 = f"{self.base_url}/api/v3/profiles/start/{profile_id}"
        try:
            res = requests.get(url_v3, params=params, timeout=start_timeout)
            if res.status_code == 200:
                data = res.json()
                return self._parse_start_response(data)
            elif res.status_code == 404:
                # Fallback to query param version
                url_fallback = f"{self.base_url}/v2/start?profile_id={profile_id}"
                res_fb = requests.get(url_fallback, timeout=start_timeout)
                if res_fb.status_code == 200:
                    return self._parse_start_response(res_fb.json())

            return {
                "success": False,
                "message": f"GPM API HTTP {res.status_code}: {res.text[:120]}"
            }
        except requests.exceptions.ConnectionError:
            return {
                "success": False,
                "message": f"Không thể kết nối GPM tại {self.base_url}. Hãy chắc chắn rằng bạn đã khởi động GPMLogin và bật API!"
            }
        except Exception as e:
            return {
                "success": False,
                "message": f"Lỗi khi gọi API GPM Start: {str(e)}"
            }

    def _parse_start_response(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Parse GPM start API response to extract CDP debugger address and driver path."""
        if not isinstance(data, dict):
            return {"success": False, "message": "Dữ liệu trả về từ GPM không đúng định dạng"}

        # Success flag
        success = data.get("success", False)
        message = data.get("message", "Thành công")

        res_data = data.get("data") or data
        remote_address = ""
        driver_path = ""

        if isinstance(res_data, dict):
            # Address can be under remote_debugging_address, debugger_address, or port
            remote_address = (
                res_data.get("remote_debugging_address")
                or res_data.get("debugger_address")
                or ""
            )
            if not remote_address and "port" in res_data:
                remote_address = f"127.0.0.1:{res_data['port']}"

            driver_path = res_data.get("driver_path", "")

        return {
            "success": success or bool(remote_address),
            "remote_debugging_address": remote_address,
            "driver_path": driver_path,
            "message": message,
            "raw": data
        }

    def stop_profile(self, profile_id: str) -> Dict[str, Any]:
        """Stop/close a running GPM profile."""
        profile_id = str(profile_id).strip()
        if not profile_id:
            return {"success": False, "message": "Mã Profile GPM rỗng"}

        url = f"{self.base_url}/api/v3/profiles/close/{profile_id}"
        try:
            res = requests.get(url, timeout=self.timeout)
            if res.status_code == 200:
                data = res.json()
                return {
                    "success": data.get("success", True),
                    "message": data.get("message", "Đã đóng profile GPM thành công")
                }
            # Fallback
            url_fb = f"{self.base_url}/v2/stop?profile_id={profile_id}"
            res_fb = requests.get(url_fb, timeout=self.timeout)
            if res_fb.status_code == 200:
                return {"success": True, "message": "Đã đóng profile GPM"}

            return {"success": False, "message": f"GPM Close HTTP {res.status_code}"}
        except Exception as e:
            return {"success": False, "message": f"Lỗi khi đóng profile GPM: {str(e)}"}

    def get_profile_info(self, profile_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single GPM profile's details to inspect its current state/name."""
        profile_id = str(profile_id or "").strip()
        if not profile_id:
            return None

        url = f"{self.base_url}/api/v3/profiles/{profile_id}"
        try:
            res = requests.get(url, timeout=min(self.timeout, 3.0))
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, dict):
                    if isinstance(data.get("data"), dict):
                        return data["data"]
                    if data.get("id") or data.get("name") or data.get("profile_name"):
                        return data
        except Exception:
            pass

        # Fallback: search in list_profiles()
        for p in self.list_profiles():
            if str(p.get("id", "")).strip() == profile_id:
                return p
        return None

    def verify_profile_name(self, profile_id: str, expected_name: str) -> Dict[str, Any]:
        """
        Double-checks on GPMLogin whether the profile's name actually matches expected_name.
        """
        expected = str(expected_name or "").strip()
        info = self.get_profile_info(profile_id)
        if not info:
            return {
                "verified": False,
                "expected_name": expected,
                "actual_name": "",
                "message": "Không đọc được lại thông tin profile từ GPMLogin để kiểm tra."
            }

        actual = str(info.get("name") or info.get("profile_name") or "").strip()
        if str(info.get("id") or "").strip() != str(profile_id).strip():
            return {"verified": False, "expected_name": expected, "actual_name": "",
                    "message": "GPM trả về sai hoặc thiếu ID profile khi kiểm tra tên."}
        ok = (actual == expected)
        return {
            "verified": ok,
            "expected_name": expected,
            "actual_name": actual,
            "message": (
                f"Đã xác nhận trên GPM: '{actual}'"
                if ok else
                f"GPM chưa đổi tên (Kỳ vọng: '{expected}', Thực tế trên GPM: '{actual}')"
            )
        }

    def rename_profile(self, profile_id: str, new_name: str, verify: bool = True) -> Dict[str, Any]:
        """Rename a profile in GPMLogin via v3 API and optionally verify it took effect."""
        profile_id = str(profile_id or "").strip()
        new_name = str(new_name or "").strip()
        if not profile_id or not new_name:
            return {"success": False, "verified": False, "message": "Thiếu profile_id hoặc tên mới"}

        self.ensure_gpm_running()
        url = f"{self.base_url}/api/v3/profiles/update/{profile_id}"
        last_err = ""
        for payload in ({"profile_name": new_name}, {"name": new_name}):
            try:
                res = requests.post(url, json=payload, timeout=min(self.timeout, 3.0))
                if res.status_code == 200:
                    if not verify:
                        return {"success": True, "verified": True, "message": f"Đã gửi lệnh đổi tên GPM thành {new_name}"}
                    for attempt in range(3):
                        if attempt:
                            time.sleep(0.4)
                        check = self.verify_profile_name(profile_id, new_name)
                        if check.get("verified"):
                            return {"success": True, **check}
                        last_err = check.get("message", "")
                        if not check.get("actual_name"):
                            return {"success": False, **check}
                else:
                    last_err = f"GPM Rename HTTP {res.status_code}"
            except Exception as e:
                last_err = f"Không thể kết nối GPM: {str(e)}"
                break

        return {
            "success": False,
            "verified": False,
            "message": last_err or "Không thể xác nhận đổi tên trên GPMLogin"
        }

    def connect_selenium_cdp(
        self,
        remote_debugging_address: str,
        driver_path: Optional[str] = None
    ):
        """
        Connect Selenium WebDriver to Chrome via CDP remote debugging port.
        Returns a selenium.webdriver.Chrome instance.
        """
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        options = Options()
        options.add_experimental_option("debuggerAddress", remote_debugging_address)
        # Suppress noise
        options.add_argument("--no-first-run")
        options.add_argument("--no-default-browser-check")

        if driver_path and os.path.exists(driver_path):
            service = Service(executable_path=driver_path)
            driver = webdriver.Chrome(service=service, options=options)
        else:
            driver = webdriver.Chrome(options=options)

        return driver


# Singleton instance
gpm_service = GPMService()
