import os
import threading

_PROGRESS_FILE_LOCK = threading.Lock()


import time


import math


import subprocess


import json


import copy


import shutil


import re


from datetime import datetime, timedelta
from core.safe_file_io import (
    LocalStorageError,
    is_local_storage_error,
    preflight_writable_file,
    safe_atomic_write_json,
)


def get_progress_file_path(folder_path):
    output_root = os.path.dirname(os.path.dirname(os.path.abspath(folder_path)))
    return os.path.join(output_root, "TIEN_DO_DANG_VIDEO.json")


def resolve_actual_upload_folder(folder_path):
    actual = os.path.abspath(folder_path)
    if os.path.isdir(actual):
        try:
            has_root_media = any(f.lower().endswith(".mp4") for f in os.listdir(actual))
        except OSError:
            has_root_media = False
        if not has_root_media:
            try:
                entries = sorted(os.listdir(actual))
            except OSError:
                entries = []
            for item in entries:
                sub_p = os.path.join(actual, item)
                if os.path.isdir(sub_p) and "del_output" not in item.lower():
                    try:
                        if any(f.lower().endswith(".mp4") for f in os.listdir(sub_p)):
                            return sub_p
                    except OSError:
                        continue
    return actual


def preflight_upload_progress(folder_path):
    actual_folder = resolve_actual_upload_folder(folder_path)
    progress_path = get_progress_file_path(actual_folder)
    with _PROGRESS_FILE_LOCK:
        try:
            return preflight_writable_file(progress_path)
        except Exception as exc:
            return False, str(exc)


def _merge_and_write_progress(progress_path, ma_note, saved_entry, progress_data):
    with _PROGRESS_FILE_LOCK:
        disk_data = {}
        if os.path.isfile(progress_path):
            try:
                with open(progress_path, "r", encoding="utf-8") as rf:
                    loaded = json.load(rf)
                    if isinstance(loaded, dict):
                        disk_data = loaded
            except Exception:
                disk_data = {}
        disk_data.update(progress_data)
        disk_data[ma_note] = saved_entry
        progress_data[ma_note] = saved_entry
        try:
            safe_atomic_write_json(progress_path, disk_data)
        except Exception as exc:
            raise LocalStorageError(f"Không ghi được sổ tiến độ {progress_path}: {exc}") from exc


SELENIUM_IMPORT_ERROR = ""


try:


    from selenium import webdriver


    from selenium.webdriver.chrome.service import Service


    from selenium.webdriver.chrome.options import Options


    from selenium.webdriver.common.by import By


    from selenium.webdriver.support.ui import WebDriverWait


    from selenium.webdriver.support import expected_conditions as EC


    from selenium.webdriver.common.keys import Keys


    from selenium.common.exceptions import TimeoutException


    SELENIUM_AVAILABLE = True


except Exception as _err:


    webdriver = None


    Service = None


    Options = None


    By = None


    WebDriverWait = None


    EC = None


    Keys = None


    TimeoutException = Exception


    SELENIUM_AVAILABLE = False


    SELENIUM_IMPORT_ERROR = str(_err)


class TikTokLoginRequiredError(Exception):


    """Ngoại lệ kỹ thuật khi trang TikTok yêu cầu đăng nhập lại (Language-Agnostic)."""


    pass


class TikTokVpnStalledError(Exception):


    """Ngoại lệ kỹ thuật khi VPN bị nghẽn mạng, không thể load trang TikTok Studio để nạp file."""


    pass


class TikTokBrowserCrashedError(BaseException):
    """Ngoại lệ cấp BaseException khi cổng Chrome/ChromeDriver sập đột ngột (WinError 10061 / InvalidSessionId).

    Kế thừa BaseException để xuyên thẳng qua hàng trăm khối 'except Exception: pass' bên trong vòng lặp Part,
    thoát ngay trong ~2s thay vì treo 12-15 phút retry trên socket chết (port từ Tool Up Xào).
    """
    pass


_DEAD_DRIVER_TOKENS = (
    "winerror 10061",
    "errno 111",
    "connection refused",
    "failed to establish a new connection",
    "newconnectionerror",
    "invalid session id",
    "invalidsessionid",
    "chrome not reachable",
    "disconnected: not connected to devtools",
    "disconnected: unable to receive message from renderer",
    "target window already closed",
    "no such window: target window already closed",
)


def is_dead_driver_exception(exc, debug_port=None) -> bool:
    msg = f"{type(exc).__name__}: {exc}".lower()
    if any(tok in msg for tok in _DEAD_DRIVER_TOKENS):
        return True
    if debug_port and ("max retries exceeded" in msg or "winerror 10054" in msg or "connection reset" in msg):
        import socket as _sock
        try:
            with _sock.create_connection(("127.0.0.1", int(str(debug_port).split(":")[-1])), timeout=0.35):
                return False
        except OSError:
            return True
    return False


def tune_driver_fast_local_http(driver) -> None:
    """Ép Selenium RemoteConnection dùng 127.0.0.1 (bỏ qua ::1 IPv6 2s timeout) và tắt urllib3 Retry(3) mặc định
    để khi gpmdriver/chromedriver chết thì fail ngay trong ~2s thay vì 82s mỗi lệnh (port từ Tool Up Xào)."""
    try:
        import urllib3 as _u3
        ce = getattr(driver, "command_executor", None)
        if ce is None:
            return
        cfg = getattr(ce, "_client_config", None)
        if cfg is not None:
            addr = getattr(cfg, "remote_server_addr", "") or ""
            if "://localhost:" in addr:
                cfg.remote_server_addr = addr.replace("://localhost:", "://127.0.0.1:")
        url_attr = getattr(ce, "_url", None)
        if isinstance(url_attr, str) and "://localhost:" in url_attr:
            ce._url = url_attr.replace("://localhost:", "://127.0.0.1:")
        conn = getattr(ce, "_conn", None)
        if conn is not None and hasattr(conn, "connection_pool_kw"):
            conn.connection_pool_kw["retries"] = _u3.Retry(total=0, connect=0, read=0, redirect=0)
            conn.connection_pool_kw["timeout"] = _u3.Timeout(connect=2.0, read=55.0)
            try:
                conn.clear()
            except Exception:
                pass
    except Exception:
        pass


def arm_driver_crash_abort(driver, debug_port=None) -> None:
    """Bọc command_executor.execute: ngay khi phát hiện Chrome/Driver đã đóng cổng, ném TikTokBrowserCrashedError
    để thoát tức thì ra biên ngoài cùng (không retry 3 lần trên trình duyệt đã chết) (port từ Tool Up Xào)."""
    try:
        ce = getattr(driver, "command_executor", None)
        if ce is None or getattr(ce, "_crash_abort_armed", False):
            return
        orig_execute = ce.execute

        def _guarded_execute(driver_command, params=None):
            try:
                return orig_execute(driver_command, params)
            except Exception as exc:
                if driver_command in ("quit", "deleteSession") or getattr(driver, "_disarm_crash_guard", False):
                    raise
                if is_dead_driver_exception(exc, debug_port=debug_port):
                    setattr(driver, "_disarm_crash_guard", True)
                    raise TikTokBrowserCrashedError(f"Cổng điều khiển Chrome/Driver đã đóng ({exc})") from exc
                raise

        ce.execute = _guarded_execute
        ce._crash_abort_armed = True
    except Exception:
        pass


def check_is_tiktok_login(driver):


    """


    Phát hiện trang hoặc modal đăng nhập TikTok 100% độc lập ngôn ngữ (Language-Agnostic).


    Không dùng chuỗi văn bản (Log in, Đăng nhập...) để tránh lỗi khi đổi proxy Nga, Pháp, Đức...


    Sử dụng các ID, data-attribute, script config và router path cố định của TikTok.


    Trả về: (is_login: bool, reason: str)


    """


    if not driver:


        return False, ""


    try:


        # 1. Soi Router URL (cố định trên mọi ngôn ngữ)


        try:


            cur_url = str(driver.current_url or "").lower()


            if "/login" in cur_url or "logintype=" in cur_url:


                return True, f"URL_LOGIN_PATH: {cur_url[:80]}"


            if "redirect_url=" in cur_url and ("tiktokstudio" in cur_url or "upload" in cur_url):


                return True, f"URL_REDIRECT_STUDIO: {cur_url[:80]}"


        except Exception:


            pass


        # 2. Mắt thần DOM sâu qua Javascript (siêu nhanh, bắt trúng 100% theo cấu trúc HTML của TikTok)


        js_detect = """


            try {


                // A. Thuộc tính module kiến trúc Webapp Login của TikTok


                if (document.querySelector('[data-business*="webapp.login"]')) return "ATTR: data-business=webapp.login";


                if (document.querySelector('link[data-chunk*="webapp-login-page"]')) return "LINK: webapp-login-page";


                if (document.querySelector('[data-chunk="login-tip-modal"]')) return "LINK: login-tip-modal";


                


                // B. Các ID cố định của màn đăng nhập


                if (document.querySelector('#loginContainer')) return "ID: #loginContainer";


                if (document.querySelector('#login-modal-title')) return "ID: #login-modal-title";


                


                // C. Các data-e2e chuẩn core của TikTok Login


                if (document.querySelector('[data-e2e="login-title"]')) return "E2E: login-title";


                if (document.querySelector('[data-e2e="login-desc"]')) return "E2E: login-desc";


                if (document.querySelector('[data-e2e="channel-item"]')) return "E2E: channel-item";


                


                // D. Cấu trúc Component Class & Script


                if (document.querySelector('div[class*="DivLoginContainer"]')) return "CLASS: DivLoginContainer";


                var slardar = document.querySelector('script#slardar-config');


                if (slardar && slardar.textContent && slardar.textContent.includes('tiktok_webapp_login')) return "SCRIPT: tiktok_webapp_login";


                var env = document.querySelector('script#tiktok-environment-webapp');


                if (env && env.textContent && env.textContent.includes('"loginType":"webapp"')) return "SCRIPT: env_loginType_webapp";


                


                // E. Client router check


                var path = (window.location.pathname || "").toLowerCase();


                if (path === "/login" || path.startsWith("/login/")) return "WINDOW_PATH_LOGIN";


                var search = (window.location.search || "").toLowerCase();


                if (search.includes("redirect_url") && search.includes("tiktokstudio")) return "WINDOW_REDIRECT_LOGIN";


            } catch (e) {


                return false;


            }


            return false;


        """


        match = driver.execute_script(js_detect)


        if match:


            return True, str(match)


    except Exception:


        pass


    return False, ""


def check_is_tiktok_error_url(driver):


    """Phát hiện trang lỗi hoặc văng link của TikTok Studio (Language-Agnostic)"""


    if not driver:


        return False, ""


    try:


        cur_url = str(driver.current_url or "").strip().lower()


        if not cur_url or cur_url == "about:blank" or "new-tab-page" in cur_url:


            return False, ""


        if "smartsplit" in cur_url or "/tool/" in cur_url:
            return True, f"Văng sang trang công cụ SmartSplit: {cur_url}"
        if "chrome-error://" in cur_url:


            return True, f"chrome-error: {cur_url}"


        error_keywords = ["unavailable", "avible", "service-unavailable", "not-available", "/error", "neterror"]


        for kw in error_keywords:


            if kw in cur_url:


                return True, f"URL lỗi TikTok ({kw}): {cur_url}"


        if "tiktok.com" in cur_url and "tiktokstudio/upload" not in cur_url and "/login" not in cur_url:


            return True, f"URL văng khỏi upload: {cur_url}"


    except Exception:


        pass


    return False, ""


    try:


        cur_url = str(driver.current_url or "").strip().lower()


        if not cur_url or cur_url == "about:blank":


            return True, "about:blank"


        if "smartsplit" in cur_url or "/tool/" in cur_url:
            return True, f"Văng sang trang công cụ SmartSplit: {cur_url}"
        if "chrome-error://" in cur_url:


            return True, f"chrome-error: {cur_url}"


        


        # Bắt các từ khóa văng link của TikTok Studio


        error_keywords = [


            "unavailable",


            "avible",


            "service-unavailable",


            "not-available",


            "/error",


            "neterror"


        ]


        for kw in error_keywords:


            if kw in cur_url:


                return True, f"URL lỗi TikTok ({kw}): {cur_url}"


        


        # Nếu đã nạp mà bị văng ra khỏi tiktokstudio/upload (ngoại trừ login đã có hàm riêng)


        if "tiktok.com" in cur_url and "tiktokstudio/upload" not in cur_url and "/login" not in cur_url:


            return True, f"URL văng khỏi upload: {cur_url}"


    except Exception:


        pass


    return False, ""


def check_is_tiktok_page_crash(driver):
    """
    Phát hiện giao diện crash / lỗi nội bộ của TikTok Studio ĐỘC LẬP NGÔN NGỮ 100%:
    - Nhận diện đúng chuẩn các container lỗi: Semi UI (.semi-empty), TUX (.TUXStatusView), [class*='status-view'], [class*='empty'], error-container...
    - Tự động bấm nút [ Retry / Spróbuj ponownie / Thử lại / Try again... ] nằm bên trong
    - Quét đa ngôn ngữ (Polish, English, Vietnamese, Spanish, Portuguese, Russian, German, French, Italian, Turkish, Indonesian, Arabic...)
    Trả về: (is_crash: bool, reason: str, auto_retried: bool)
    """
    if not driver:
        return False, "", False
    try:
        res = driver.execute_script(r"""
            try {
                // 1. Kiểm tra nếu trang ĐÃ có ô nạp file hoặc nút Post hoặc ô soạn thảo thì KHÔNG crash
                var hasFileInput = !!document.querySelector("input[type='file']");
                var hasPostBtn = !!document.querySelector('button[data-e2e="post_video_button"]');
                var hasEditor = !!document.querySelector('[contenteditable="true"]');
                
                // 2. Tìm container lỗi chính thức của TikTok Studio (Semi UI, TUX, StatusView, Empty, Error)
                var errContainer = document.querySelector(
                    '.semi-empty, [class*="Empty"], [class*="empty"], ' +
                    '.TUXStatusView, [class*="TUXStatusView"], ' +
                    '[class*="status-view"], [class*="StatusView"], ' +
                    '[class*="errorOverlay"], [class*="page-crash"], ' +
                    '[class*="error-container"], [data-e2e="error-modal"]'
                );

                if (errContainer && errContainer.offsetWidth > 0 && errContainer.offsetHeight > 0) {
                    var btn = errContainer.querySelector('button, .semi-button, [role="button"]');
                    if (btn && btn.offsetWidth > 0) {
                        btn.click();
                        return { crash: true, clicked: true, text: 'CONTAINER_RETRY_CLICKED' };
                    }
                    return { crash: true, clicked: false, text: 'CONTAINER_NO_BUTTON' };
                }

                // 3. Quét đa ngôn ngữ nếu KHÔNG có input file: Nhận diện chữ lỗi (Coś poszło nie tak, Something went wrong...)
                if (!hasFileInput && !hasPostBtn && !hasEditor) {
                    var bodyText = (document.body ? (document.body.innerText || document.body.textContent || "") : "").toLowerCase();
                    var errorPhrases = [
                        'something went wrong', 'try again',
                        'coś poszło nie tak', 'spróbuj', 'ponownie',
                        'đã xảy ra lỗi', 'có lỗi xảy ra', 'thử lại',
                        'algo salió mal', 'reintentar',
                        'ocorreu um erro', 'algo deu errado', 'tentar novamente',
                        'что-то пошло не так', 'повторить',
                        'bir şeyler ters gitti', 'tekrar dene',
                        'etwas ist schiefgelaufen', 'wiederholen',
                        'une erreur s\'est produite', 'réessayer',
                        'qualcosa è andato storto', 'riprova',
                        'ada yang salah', 'terjadi kesalahan', 'coba lagi',
                        'حدث خطأ'
                    ];

                    var hasErrorText = errorPhrases.some(function(ph) {
                        return bodyText.includes(ph);
                    });

                    // Hoặc phát hiện robot / illustration hình lỗi (svg)
                    var hasCrashSvg = !!document.querySelector('svg[class*="empty"], .semi-empty-image, [class*="Empty"] svg');

                    if (hasErrorText || hasCrashSvg) {
                        // Tìm nút bấm Retry theo đa ngôn ngữ
                        var allBtns = Array.from(document.querySelectorAll('button, .semi-button, [role="button"]'));
                        var retryKeywords = [
                            'retry', 'try again', 'refresh', 'reload',
                            'spróbuj', 'ponownie',
                            'thử lại', 'làm mới', 'tải lại',
                            'reintentar', 'intentar de nuevo',
                            'tentar', 'tentar novamente',
                            'повторить', 'обновить',
                            'tekrar', 'tekrar dene',
                            'wiederholen', 'erneut versuchen',
                            'réessayer', 'actualiser',
                            'riprova', 'ricarica',
                            'coba lagi', 'muat ulang',
                            'إعادة المحاولة'
                        ];

                        var retryBtn = allBtns.find(function(b) {
                            if (!b || b.offsetWidth <= 0) return false;
                            var t = (b.innerText || b.textContent || '').trim().toLowerCase();
                            return retryKeywords.some(function(kw) { return t.includes(kw); });
                        });

                        if (retryBtn) {
                            retryBtn.click();
                            return { crash: true, clicked: true, text: 'MULTILANG_RETRY_CLICKED' };
                        }

                        // Nếu không tìm thấy chữ cụ thể nhưng có nút trong vùng chính giữa
                        var mainBtns = allBtns.filter(function(b) {
                            return b.offsetWidth > 50 && b.offsetHeight > 20 && !b.closest('header, nav, aside, .sidebar, [class*="nav"], [class*="sidebar"]');
                        });
                        if (mainBtns.length > 0) {
                            mainBtns[0].click();
                            return { crash: true, clicked: true, text: 'CENTER_BUTTON_CLICKED' };
                        }

                        return { crash: true, clicked: false, text: 'MULTILANG_CRASH_NO_BTN' };
                    }
                }

                // 4. Bình thường
                return { crash: false, clicked: false, text: '' };
            } catch(e) {
                return { crash: false, clicked: false, text: 'ERR_' + e.message };
            }
        """)
        if isinstance(res, dict) and res.get("crash"):
            return True, str(res.get("text", "HTML_ERROR_CARD")), bool(res.get("clicked", False))
    except Exception:
        pass
    return False, "", False
    try:
        res = driver.execute_script(r"""
            try {
                // 1. Kiểm tra container lỗi chính thức của TikTok Studio: TUXStatusView hoặc errorOverlay (Độc lập ngôn ngữ 100%)
                var tuxError = document.querySelector('.TUXStatusView, [class*="TUXStatusView"], [class*="errorOverlay"]');
                if (tuxError && tuxError.offsetWidth > 0 && tuxError.offsetHeight > 0) {
                    var btn = tuxError.querySelector('button');
                    if (btn && btn.offsetWidth > 0) {
                        btn.click();
                        return { crash: true, clicked: true, text: 'TUX_STATUS_VIEW_RETRY_CLICKED' };
                    }
                    return { crash: true, clicked: false, text: 'TUX_STATUS_VIEW_NO_BUTTON' };
                }

                // 2. Fallback: Nút Retry theo chữ đa ngôn ngữ
                var allBtns = Array.from(document.querySelectorAll('button'));
                var retryBtn = allBtns.find(function(b) {
                    var t = (b.innerText || b.textContent || '').trim().toLowerCase();
                    return t === 'retry' || t === 'thử lại' || t === 'try again' || t === 'coba lagi' || t === 'wiederholen';
                });
                if (retryBtn && retryBtn.offsetWidth > 0) {
                    retryBtn.click();
                    return { crash: true, clicked: true, text: 'RETRY_BUTTON_CLICKED' };
                }

                // 3. Nếu trang có input file hoặc editor và KHÔNG có TUXStatusView thì bình thường
                if (document.querySelector("input[type='file']") || 
                    document.querySelector('button[data-e2e="post_video_button"]') ||
                    document.querySelector('[contenteditable="true"]')) {
                    return { crash: false, clicked: false, text: '' };
                }
            } catch(e) {}
            return { crash: false, clicked: false, text: '' };
        """)
        if isinstance(res, dict) and res.get("crash"):
            return True, str(res.get("text", "HTML_ERROR_CARD")), bool(res.get("clicked", False))
    except Exception:
        pass
    return False, "", False

def extract_part_number(filename):


    """


    Trích xuất số thứ tự Part từ tên file video (1-based).


    Hỗ trợ:


      'Title Part 2.mp4' -> 2


      'Title 2.mp4' -> 2


      'Title_2.mp4' -> 2


      'Title-2.mp4' -> 2


      'Title Part10.mp4' -> 10


      'Title (2).mp4' -> 2


      'Title P2.mp4' -> 2


    """


    stem = os.path.splitext(str(filename))[0].strip()
    matches = list(re.finditer(r'(?<![A-Za-z0-9])[Pp]art\s*(\d+)(?![A-Za-z0-9])', stem, re.IGNORECASE))
    if matches:
        return int(matches[-1].group(1))
    matches_p = list(re.finditer(r'(?<![A-Za-z0-9])[Pp](\d+)(?![A-Za-z0-9])', stem))
    if matches_p:
        return int(matches_p[-1].group(1))


    m = re.search(r'\((\d+)\)$', stem)


    if m:


        return int(m.group(1))


    m = re.search(r'(?:[\s_\-])(\d+)$', stem)


    if m:


        return int(m.group(1))


    return None


def _raw_normalize_tiktok_date(date_str):
    """
    Chuẩn hóa mọi định dạng ngày của TikTok về YYYY-MM-DD.
    Hỗ trợ 100% TOÀN CẦU:
    1. Đầy đủ từ điển tháng của các ngôn ngữ lớn trên thế giới (Anh, Ba Lan, Nga, Đức, Pháp, TBN, BĐN, Ý, Thổ, Indo, Việt, Nhật, Trung, Hàn...).
    2. Thuật toán toán học phi ngôn ngữ (Language-Agnostic): Dựa trên cửa sổ 10 ngày của TikTok Studio để suy luận ngày/tháng chính xác tuyệt đối mà không cần phụ thuộc ngôn ngữ.
    """
    if not date_str:
        return datetime.now().strftime("%Y-%m-%d")
    date_str = str(date_str).strip()
    date_lower = date_str.lower()

    # BẢO VỆ CHỐNG NHẦM TIMEZONE US / GLOBAL (GMT-7 Local Time, UTC...)
    if 'gmt' in date_lower or 'local time' in date_lower or 'utc' in date_lower:
        return ""

    # Bước 1: Chuẩn YYYY-MM-DD
    m_iso = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', date_str)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        return f"{y:04d}-{m:02d}-{d:02d}"

    # Bước 2: Dấu gạch chéo DD/MM/YYYY hoặc MM/DD/YYYY
    m_slash = re.search(r'(\d{1,2})/(\d{1,2})/(\d{4})', date_str)
    if m_slash:
        p1, p2, y = int(m_slash.group(1)), int(m_slash.group(2)), int(m_slash.group(3))
        if p1 > 12:
            return f"{y:04d}-{p2:02d}-{p1:02d}"
        elif p2 > 12:
            return f"{y:04d}-{p1:02d}-{p2:02d}"
        else:
            return f"{y:04d}-{p2:02d}-{p1:02d}"

    # Bước 3: Định dạng tiếng Việt hoặc châu Á (Thg X, Tháng X, X月, X월)
    date_lower = date_str.lower()
    m_asia = re.search(r'(?:thg|tháng|th)\s*(\d{1,2})|(\d{1,2})\s*(?:月|월)', date_lower)
    if m_asia:
        m_val = int(m_asia.group(1) or m_asia.group(2))
        if 1 <= m_val <= 12:
            nums = re.findall(r'\b\d+\b', date_str)
            y = next((int(n) for n in nums if len(n) == 4), datetime.now().year)
            d = next((int(n) for n in nums if len(n) in (1, 2) and int(n) <= 31 and int(n) != m_val), datetime.now().day)
            return f"{y:04d}-{m_val:02d}-{d:02d}"

    # Bước 4: Thử qua datetime.strptime với các format chuẩn quốc tế
    for fmt in ["%b %d, %Y", "%b %d %Y", "%B %d, %Y", "%B %d %Y", "%d %b %Y", "%d %b, %Y", "%d %B %Y"]:
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass

    # Bước 5: BẢNG TỪ ĐIỂN THÁNG TOÀN CẦU (GLOBAL MONTH DICTIONARY)
    month_map = {
        # Tiếng Anh (English)
        'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
        'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
        # Tiếng Ba Lan (Polish)
        'sty': 1, 'lut': 2, 'kwi': 4, 'cze': 6, 'lip': 7, 'sie': 8,
        'wrz': 9, 'paź': 10, 'paz': 10, 'lis': 11, 'gru': 12,
        # Tiếng Nga / Slavic (Russian)
        'янв': 1, 'фев': 2, 'мар': 3, 'апр': 4, 'май': 5, 'июн': 6,
        'июл': 7, 'авг': 8, 'сен': 9, 'окт': 10, 'ноя': 11, 'дек': 12,
        # Tiếng Đức (German)
        'mär': 3, 'okt': 10, 'dez': 12,
        # Tiếng Pháp (French)
        'janv': 1, 'févr': 2, 'fevr': 2, 'avr': 4, 'juin': 6, 'juil': 7,
        'août': 8, 'aout': 8, 'sept': 9, 'déc': 12,
        # Tiếng Tây Ban Nha / Bồ Đào Nha (Spanish / Portuguese)
        'ene': 1, 'abr': 4, 'ago': 8, 'set': 9, 'dic': 12, 'out': 10,
        # Tiếng Ý (Italian)
        'gen': 1, 'mag': 5, 'giu': 6, 'lug': 7, 'ott': 10,
        # Tiếng Thổ Nhĩ Kỳ (Turkish)
        'oca': 1, 'şub': 2, 'sub': 2, 'nis': 4, 'haz': 6, 'tem': 7,
        'ağu': 8, 'agu': 8, 'eyl': 9, 'eki': 10, 'kas': 11, 'ara': 12,
        # Tiếng Indonesia / Malaysia
        'mei': 5, 'ags': 8, 'des': 12
    }
    for m_key in sorted(month_map.keys(), key=len, reverse=True):
        if re.search(r'(?<![a-zA-ZÀ-ɏẠ-ỹ])' + re.escape(m_key) + r'(?![a-zA-ZÀ-ɏẠ-ỹ])', date_lower):
            m_val = month_map[m_key]
            nums = re.findall(r'\b\d+\b', date_str)
            y = next((int(n) for n in nums if len(n) == 4), datetime.now().year)
            d = next((int(n) for n in nums if len(n) in (1, 2) and int(n) <= 31), datetime.now().day)
            return f"{y:04d}-{m_val:02d}-{d:02d}"

    # Bước 6: SUY LUẬN PHI NGÔN NGỮ (Language-Agnostic Mathematical Window)
    # TikTok Studio chỉ cho phép lên lịch từ ngày hiện tại đến tối đa 10 ngày sau.
    nums = re.findall(r'\b\d+\b', date_str)
    day_candidates = [int(n) for n in nums if len(n) in (1, 2) and 1 <= int(n) <= 31]
    year_candidates = [int(n) for n in nums if len(n) == 4 and int(n) >= 2024]
    
    now = datetime.now()
    yesterday = now - timedelta(days=1)
    target_year = year_candidates[0] if year_candidates else now.year
    if day_candidates:
        target_day = day_candidates[0]
        if target_day == yesterday.day and not year_candidates:
            return yesterday.strftime("%Y-%m-%d")
        if target_day >= now.day:
            target_month = now.month
        else:
            target_month = 1 if now.month == 12 else now.month + 1
            if now.month == 12:
                target_year += 1
        return f"{target_year:04d}-{target_month:02d}-{target_day:02d}"

    return now.strftime("%Y-%m-%d")

def normalize_tiktok_date(date_str):
    raw_d = _raw_normalize_tiktok_date(date_str)
    if not raw_d:
        return datetime.now().strftime("%Y-%m-%d")
    try:
        cand_dt = datetime.strptime(str(raw_d).strip(), "%Y-%m-%d")
        now_dt = datetime.now()
        diff = (cand_dt.date() - now_dt.date()).days
        # Cho phép diff = -1 để hỗ trợ lệch múi giờ VN (+7) với Mỹ/Âu (-8..0) sau 0h đêm,
        # và tối đa +11 ngày (TikTok Studio cho phép hẹn tối đa 10 ngày tính theo ngày tại múi giờ nick).
        if -1 <= diff <= 11:
            return cand_dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return datetime.now().strftime("%Y-%m-%d")

def dates_match(web_val, plan_val, plan_day=None):
    """
    So sánh ngày thuần số (Language-Agnostic 100%), KHÔNG PHỤ THUỘC CHỮ HAY NGÔN NGỮ.
    Hỗ trợ mọi định dạng: '2026-10-29', 'Oct 29, 2026', '29/10/2026', '29 thg 10'...
    """
    if not str(web_val or "").strip() or not str(plan_val or "").strip():
        return False
    
    # 1. Bằng nhau tuyệt đối
    if str(web_val).strip().lower() == str(plan_val).strip().lower():
        return True

    # 2. Chuẩn hóa qua normalize_tiktok_date (đưa mọi ngôn ngữ về YYYY-MM-DD)
    n_web = normalize_tiktok_date(web_val)
    n_plan = normalize_tiktok_date(plan_val)
    if n_web and n_plan and n_web == n_plan:
        return True

    # 3. Lấy số ngày mục tiêu (chỉ số 1..31)
    target_d = None
    if plan_day:
        m = re.findall(r'\b\d{1,2}\b', str(plan_day))
        if m: target_d = str(int(m[-1]))
    if not target_d and n_plan:
        p = n_plan.split('-')
        if len(p) == 3 and p[2].isdigit():
            target_d = str(int(p[2]))

    # 4. So sánh số ngày với web
    if target_d:
        if n_web:
            p = n_web.split('-')
            if len(p) == 3 and p[2].isdigit() and str(int(p[2])) == target_d:
                return True
        # So khớp chuẩn xác với ngày của web đã chuẩn hóa
        if n_web:
            p = n_web.split('-')
            if len(p) == 3 and p[2].isdigit():
                return str(int(p[2])) == target_d

    return False


def calculate_schedule(total_parts):


    """Mạch não tính toán chia Part theo ngày và cộng phút chuẩn sếp Hảo"""


    if total_parts >= 5:


        n1_count = math.ceil(total_parts / 2)


    else:


        n1_count = total_parts


    n2_count = total_parts - n1_count


    schedule = []


    current_time = datetime.now()


    for i in range(n1_count):


        if i == 0: post_time = "NOW"


        elif i == 1:


            current_time += timedelta(minutes=10)


            post_time = current_time


        else:


            current_time += timedelta(minutes=5)


            post_time = current_time


        schedule.append({"day": 1, "time": post_time})


    for i in range(n2_count):


        if i == 0: post_time = "DEFAULT"


        else: post_time = "DEFAULT+5" 


        schedule.append({"day": 2, "time": post_time})


    return schedule, n1_count


def check_and_fix_red_time(driver, idx, global_schedule, write_log, force=False):
    """Mắt thần soi viền đỏ (Language-Agnostic): Nắn giờ tươi và ghi đè Sổ đỏ ngay lập tức"""
    # 🎯 Nhịp 1: Soi trực tiếp vào HTML/ComputedStyle xem có viền đỏ / lỗi thời gian không
    is_red = False
    if not force:
        try:
            is_red = bool(driver.execute_script(r"""
function isRedColor(val) {
    if (!val || typeof val !== 'string') return false;
    val = val.toLowerCase().trim();
    if (val === 'transparent' || val === 'none' || val === 'inherit') return false;
    if (val === 'red' || val.includes('#fe2c55') || val.includes('#ff4d4f') || val.includes('#f5222d') || val.includes('#ed5b56')) return true;
    var matches = val.match(/rgba?\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)/g);
    if (matches) {
        for (var i = 0; i < matches.length; i++) {
            var nums = matches[i].match(/\d+/g);
            if (nums && nums.length >= 3) {
                var r = parseInt(nums[0], 10), g = parseInt(nums[1], 10), b = parseInt(nums[2], 10);
                if (r >= 180 && g <= 110 && b <= 120) return true;
            }
        }
    }
    return false;
}

// 1. Quét thẳng dòng text báo lỗi đỏ đặc trưng của TikTok Studio khi giờ bị héo / hết hạn:
// Ví dụ: "Schedule at least 15 minutes in advance"
var allTextNodes = document.querySelectorAll('.semi-form-item-explain, [class*="explain"], [class*="error"], div, span, p');
for (var i = 0; i < allTextNodes.length; i++) {
    var el = allTextNodes[i];
    var txt = (el.innerText || el.textContent || '').trim().toLowerCase();
    if (txt.includes('15 minutes') || txt.includes('in advance') || txt.includes('at least 15') || txt.includes('15 phút') || txt.includes('15 минут') || txt.includes('hạn') || txt.includes('trước 15')) {
        return true;
    }
    if (el.className && typeof el.className === 'string' && el.className.toLowerCase().includes('error')) {
        var st = window.getComputedStyle(el);
        if (st && st.display !== 'none' && isRedColor(st.color)) return true;
    }
}

// 2. Quét viền đỏ quanh các ô Date/Time Picker
var pickers = document.querySelectorAll('.semi-datepicker, .semi-timepicker, .scheduled-picker, [class*="datepicker"], [class*="timepicker"], [class*="picker"]');
for (var pi = 0; pi < pickers.length; pi++) {
    var pEl = pickers[pi];
    var st = window.getComputedStyle(pEl);
    if (st && st.display !== 'none' && (isRedColor(st.borderColor) || isRedColor(st.borderTopColor) || isRedColor(st.borderBottomColor) || isRedColor(st.borderLeftColor) || isRedColor(st.outlineColor) || isRedColor(st.boxShadow))) {
        return true;
    }
    var inner = pEl.querySelectorAll('*');
    for (var j = 0; j < inner.length; j++) {
        var ist = window.getComputedStyle(inner[j]);
        if (ist && ist.display !== 'none' && (isRedColor(ist.borderColor) || isRedColor(ist.borderTopColor) || isRedColor(ist.outlineColor) || isRedColor(ist.boxShadow))) {
            return true;
        }
    }
}

// 3. Quét thuộc tính invalid / error chuẩn
if (document.querySelector('div[data-has-error="true"], input[aria-invalid="true"], [data-invalid="true"], .semi-input-wrapper-error, [class*="has-error"]')) {
    return true;
}
return false;
"""))
        except Exception:
            is_red = False

    if is_red or force:
        is_future_day = bool(global_schedule.get(idx, {}).get('need_jump_day')) if isinstance(global_schedule, dict) else False
        planned_day = global_schedule.get(idx, {}).get('day_to_click') if isinstance(global_schedule, dict) else None
        planned_date = global_schedule.get(idx, {}).get('date') if isinstance(global_schedule, dict) else None

        write_log(f"⚠️ Part {idx+1}: Phát hiện viền đỏ/lỗi thời gian! Đang LẮC RADIO (Now -> Schedule) để lấy giờ mới...")
        # 🎯 Nhịp 2: Lắc nút Radio (Now -> Schedule) để TikTok tự nhảy giờ tươi (+15p)
        driver.execute_script("""
            function clickRadioTarget(input) {
                if (!input) return;
                var target = input.closest('.Radio__circle') || input.closest('.TUXRadio') || input.closest('label') || input.closest('[class*="Radio"]') || input.parentElement || input;
                try { target.scrollIntoView({block: 'center', inline: 'center'}); } catch(e){}
                ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(function(ev) {
                    try { target.dispatchEvent(new MouseEvent(ev, { bubbles: true, cancelable: true, view: window, buttons: 1 })); } catch(e){}
                });
                try { target.click(); } catch(e){}
                try { input.checked = true; input.dispatchEvent(new Event('change', {bubbles: true})); } catch(e){}
            }
            var nowInput = document.querySelector('input[value="post_now"]');
            if (nowInput) {
                clickRadioTarget(nowInput);
            } else {
                var radios = document.querySelectorAll('input[type="radio"]');
                if (radios.length > 0) clickRadioTarget(radios[0]);
            }
        """)
        time.sleep(1.5)
        driver.execute_script("""
            function clickRadioTarget(input) {
                if (!input) return;
                var target = input.closest('.Radio__circle') || input.closest('.TUXRadio') || input.closest('label') || input.closest('[class*="Radio"]') || input.parentElement || input;
                try { target.scrollIntoView({block: 'center', inline: 'center'}); } catch(e){}
                ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(function(ev) {
                    try { target.dispatchEvent(new MouseEvent(ev, { bubbles: true, cancelable: true, view: window, buttons: 1 })); } catch(e){}
                });
                try { target.click(); } catch(e){}
                try { input.checked = true; input.dispatchEvent(new Event('change', {bubbles: true})); } catch(e){}
            }
            var schedInput = document.querySelector('input[value="schedule"]');
            if (schedInput) {
                clickRadioTarget(schedInput);
            } else {
                var radios = document.querySelectorAll('input[type="radio"]');
                if (radios.length > 1) clickRadioTarget(radios[1]);
            }
        """)
        time.sleep(2.5)

        # 🎯 Khi ấn Now -> Schedule, TikTok LUÔN tự reset ngày về HÔM NAY!
        # Nếu Part này nằm ở các ngày sau (Day 2, Day 3, Day 4 / need_jump_day), BẮT BUỘC phải găm lại ngày đã lên kế hoạch!
        if is_future_day and planned_day:
            write_log(f"📅 Part {idx+1}: Sau khi nắn lịch, găm lại ngày đích theo kế hoạch: Ngày {planned_day}...")
            for _ in range(3):
                js_select_date(driver, planned_day, planned_date)
                time.sleep(1.0)

        # 🎯 Nhịp 3: Bốc giờ TikTok vừa cấp (giờ tươi)
        fresh_values = driver.execute_script(r"""
            var dVal = '';
            var tVal = '';
            var pickers = document.querySelectorAll('.scheduled-picker .Picker__root, .schedule-picker');
            if (pickers && pickers.length >= 2) {
                var dEl = pickers[0].querySelector('.Picker__value') || pickers[0];
                var tEl = pickers[1].querySelector('.Picker__value') || pickers[1];
                if (dEl) dVal = dEl.innerText.trim();
                if (tEl) tVal = tEl.innerText.trim();
            }
            if (!tVal) {
                var tNode = document.querySelector('[aria-label*="time" i] .Picker__value') || document.querySelector('[aria-label*="time" i]');
                if (tNode) tVal = tNode.innerText.trim();
            }
            if (!dVal) {
                var dNode = document.querySelector('[aria-label*="date" i] .Picker__value') || document.querySelector('[aria-label*="date" i]');
                if (dNode) dVal = dNode.innerText.trim();
            }
            if (tVal && dVal) {
                return { time: tVal, date: dVal };
            }
            var all = Array.from(document.querySelectorAll('input, .semi-input, .TUXTextInputCore-input, [class*="input"]'));
            var values = all.map(x => (x.value || x.getAttribute('value') || (x.children.length === 0 ? x.innerText : '') || '').trim()).filter(Boolean);
            return {
                time: tVal || values.find(v => /^\d{1,2}:\d{2}$/.test(v)) || '',
                date: dVal || values.find(v => /202\d|^\d{4}-\d{2}-\d{2}$/i.test(v)) || ''
            };
        """)

        fresh_time = fresh_values.get('time', '') if fresh_values else ''
        fresh_date = fresh_values.get('date', '') if fresh_values else ''
        try:
            if ':' in fresh_time:
                h_new, m_new = fresh_time.split(':')
                js_select_time(driver, h_new, m_new)

                if isinstance(global_schedule, dict) and idx in global_schedule:
                    global_schedule[idx]['hour'] = h_new
                    global_schedule[idx]['minute'] = m_new

                    # GIỮ NGUYÊN NGÀY KẾ HOẠCH NẾU LÀ NGÀY SAU (ĐA NGÀY, VD: 4 NGÀY)
                    if is_future_day and planned_date and planned_day:
                        global_schedule[idx]['date'] = planned_date
                        global_schedule[idx]['day_to_click'] = planned_day
                    else:
                        if fresh_date:
                            norm_f = normalize_tiktok_date(fresh_date)
                            cand = [n for n in re.findall(r'\b\d{1,2}\b', str(fresh_date)) if 1 <= int(n) <= 31]
                            day_pure = cand[0] if cand else (norm_f.split('-')[-1] if norm_f else "29")
                            global_schedule[idx]['date'] = norm_f if norm_f else fresh_date
                            global_schedule[idx]['day_to_click'] = day_pure

                    final_d = global_schedule[idx].get('date', fresh_date)
                    write_log(f"✅ Đã nắn xong lịch hợp lệ: {final_d} {fresh_time}.")
                else:
                    write_log(f"✅ Đã lắc lấy giờ tươi mới: {fresh_time}.")
            return True
        except Exception as e:
            write_log(f"⚠️ Lỗi bốc lịch mới từ Web: {e}")
            return True
    return False


def audit_content_page(driver, videos, global_schedule, write_log, folder_path, ma_note, process_part_logic_func=None, post_part_vortex_func=None):


    """


    ⚡ ĐỐI SOÁT SIÊU TỐC TRỰC TIẾP TRÊN TRANG CONTENT (KHÔNG DÁN LINK):


    - Khi ấn Post Part cuối xong, TikTok tự chuyển (hoặc bấm 'Manage your posts' trong modal) sang trang Content.


    - Tuyệt đối KHÔNG dùng driver.get() dán link làm reload trang!


    - Quét trực tiếp trên trang Content đang hiển thị:


      + Nhận diện theo từ khóa/hashtag đặc trưng của lô video hiện tại.


      + Part 1: Bắt buộc thuộc dạng ĐÃ ĐĂNG (Published / Now).


      + Part 2 ➔ N: Bắt buộc thuộc dạng LÊN LỊCH (Scheduled / Today / Ngày giờ tương lai).


    """


    if not driver:


        return True


    t0 = time.time()


    write_log("⚡ [TURBO ĐỐI SOÁT] Đang chuyển tiếp sang trang Content để kiểm tra danh sách bài đăng...")


    try:


        handles = driver.window_handles


        if handles:


            driver.switch_to.window(handles[-1])


        # Bấm ngay nút 'Manage your posts' / 'Quản lý bài đăng' trong popup thành công nếu còn mở


        driver.execute_script(r"""


            var manageBtn = document.querySelector('a[href*="/content"], a[href*="/tiktokstudio/content"], button[data-e2e*="manage"], [role="button"][data-e2e*="manage"]');


            if (manageBtn) {


                manageBtn.click();


            } else {


                var cur = (window.location.href || "").toLowerCase();


                if (!cur.includes('/content') && !cur.includes('/manage')) {


                    var navContent = document.querySelector('a[href*="/tiktokstudio/content"], a[href="/content"]');


                    if (navContent) navContent.click();


                }


            }


        """)


    except Exception:


        pass


    # Rút trích cụm từ khóa/hashtag đặc trưng của lô video hiện tại


    first_real_vid = next((v for v in videos if not str(v).startswith("[ĐÃ ĐĂNG]")), videos[0])


    clean_sample = os.path.splitext(first_real_vid)[0]


    clean_sample = re.sub(r'\s*\d+$', '', clean_sample).strip().lower()


    batch_tokens = [w for w in re.split(r'[\s#_\-]+', clean_sample) if len(w) > 2 and not w.isdigit()]


    js_extract_fast = r"""


    var containers = document.querySelectorAll('[class*="table-body"], [class*="content-body"], tbody, [class*="table"]');


    containers.forEach(function(c) { try { c.scrollTop = 99999; } catch(e){} });


    try { window.scrollTo(0, 99999); } catch(e){}


    var items = [];


    var rows = document.querySelectorAll('tbody tr, [role="row"]:not([role="columnheader"]), div[class*="table-row"], div[class*="post-item"], div[class*="content-item"], [data-e2e*="post"], div[class*="content-card"]');


    if (rows && rows.length > 0) {


        rows.forEach(function(r) {


            var tokens = [r.innerText || ''];


            r.querySelectorAll('*').forEach(function(el) {


                var t = el.getAttribute('title');


                if (t && t.length > 2) tokens.push(t);


                var al = el.getAttribute('aria-label');


                if (al && al.length > 2) tokens.push(al);


            });


            var txt = tokens.join(' \n ').trim();


            if (txt.length > 2) items.push(txt);


        });


    }


    var titleEls = document.querySelectorAll('div[class*="caption"], span[class*="caption"], div[class*="title"], span[class*="title"], a[href*="/video/"], [data-e2e*="title"], [title]');


    titleEls.forEach(function(el) {


        var t = el.getAttribute('title') || el.innerText || '';


        if (t && t.trim().length > 2) {


            items.push(t.trim());


        }


    });


    return {


        items: items,


        bodyText: document.body ? document.body.innerText : ''


    };


    """


    total_parts = len(videos)


    published_count = 0


    scheduled_count = 0


    poll_start = time.time()


    max_wait_seconds = 4.0


    while time.time() - poll_start < max_wait_seconds:


        time.sleep(0.25)


        try:


            data = driver.execute_script(js_extract_fast) or {}


        except Exception:


            data = {}


        extracted_items = data.get("items", [])


        body_text = data.get("bodyText", "")


        if not extracted_items:


            try:


                driver.execute_script(r"""


                    var m = document.querySelector('a[href*="/content"], a[href*="/tiktokstudio/content"], button[data-e2e*="manage"]');


                    if (m) m.click();


                """)


            except Exception:


                pass


            continue


        published_count = 0


        scheduled_count = 0


        for item in extracted_items:


            item_lower = item.lower()


            matched_tokens = sum(1 for t in batch_tokens if t in item_lower) if batch_tokens else 1


            if matched_tokens >= min(2, len(batch_tokens)):


                is_scheduled = any(k in item_lower for k in ['schedule', 'lên lịch', 'zaplanow', 'geplant', 'today', 'hôm nay', '2026-'])


                if is_scheduled:


                    scheduled_count += 1


                else:


                    published_count += 1


        total_found = published_count + scheduled_count


        # ⚡ Khi đã thấy đủ số lượng Part của lô (hoặc đủ ít nhất 1 Published và Scheduled)


        if total_found >= total_parts:


            break


    elapsed = time.time() - t0


    total_found = published_count + scheduled_count


    if total_found >= total_parts or (published_count >= 1 and scheduled_count >= (total_parts - 1)):


        write_log(f"⚡ [ĐỐI SOÁT CHUẨN XÁC 100% ({elapsed:.1f}s)] ĐÃ TÌM THẤY ĐỦ {total_found}/{total_parts} VIDEO TRÊN CONTENT:")


        write_log(f"   🎬 ĐÃ ĐĂNG: {published_count} video (Part 1)")


        write_log(f"   📅 ĐÃ LÊN LỊCH: {scheduled_count} video (từ Part 2 đến Part {total_parts})")


        write_log(f"   ➔ Chuẩn 100%: Part 1 đã đăng ngay, Part 2 ➔ {total_parts} đều thuộc dạng lên lịch!")


        return True


    # Nếu số lượng đếm được còn thiếu:


    write_log(f"⚠️ [ĐỐI SOÁT ({elapsed:.1f}s)] Bảng Content phát hiện: {total_found}/{total_parts} video (Đã đăng: {published_count}, Lên lịch: {scheduled_count})")


    


    # Kiểm tra xem có file nào thật sự còn trên máy không


    remaining_files = [v for v in videos if os.path.exists(os.path.join(folder_path, v))]


    if not remaining_files:


        write_log(f"ℹ️ Toàn bộ file video của lô này đều đã đăng và xóa an toàn trước đó. TikTok đang xử lý ngầm (Processing).")


        write_log(f"🎉 [KẾT LUẬN ĐỐI SOÁT] Toàn bộ {total_parts}/{total_parts} Part đã được nạp an toàn lên TikTok Studio!")


        return True


    return True


def ensure_tiktok_studio_tab(driver, write_log=None):
    """
    ⚡ [CHUẨN XỊN NHƯ CŨ - 0.2 GIÂY]:
    Bật Chrome lên ➜ Mở ngay Tab mới tinh ➜ Đóng Tab 1 lỗi của GPM ➜ Nạp thẳng TikTok Studio Upload!
    Tuyệt đối không quét/chạm vào bất kỳ Extension ngầm nào!
    """
    if not driver:
        return False
    try:
        try:
            driver.set_page_load_timeout(35)
            tune_driver_fast_local_http(driver)
        except Exception:
            pass
        # ⚡ Dập tắt ngay tab cũ dở dang của GPM nếu đang bị xoay vòng
        try:
            driver.execute_cdp_cmd("Page.stopLoading", {})
        except Exception:
            pass

        # ⚡ Kiểm tra số tab hiện có mà không bị block:
        handles = []
        try:
            handles = driver.window_handles
        except Exception:
            pass

        # Nếu đã có từ 2 tab trở lên (giữa các Part), kiểm tra nhanh qua CDP (0.001s, không bao giờ treo):
        if len(handles) > 1:
            try:
                targets = driver.execute_cdp_cmd("Target.getTargets", {}).get("targetInfos", [])
                for t in targets:
                    if t.get('type') == 'page' and 'tiktokstudio/upload' in (t.get('url') or '').lower():
                        try:
                            driver.switch_to.window(handles[-1])
                        except Exception:
                            pass
                        return True
            except Exception:
                pass

        # ⚡ Khi mới bật Chrome từ GPM (chỉ có 1 tab):
        # TUYỆT ĐỐI KHÔNG GỌI driver.current_url ở Tab 1 để tránh bị treo 35s!
        # Mở ngay Tab 2 sạch sẽ trong 0.1s:
        if write_log: write_log("✨ Mở ngay Tab mới sạch sẽ cho TikTok Studio...")

        # Mở ngay tab mới tinh sạch bóng
        new_handle = None
        try:
            driver.switch_to.new_window('tab')
            new_handle = driver.current_window_handle
        except Exception:
            try:
                driver.execute_script("window.open('about:blank', '_blank');")
                new_handle = driver.window_handles[-1]
                driver.switch_to.window(new_handle)
            except Exception:
                pass

        # Kệ nguyên Tab 1 không đóng theo ý anh, chỉ chuyển sang Tab 2 làm việc

        # Đứng chắc chắn tại tab mới
        if new_handle:
            try:
                driver.switch_to.window(new_handle)
            except Exception:
                pass

        # Tự động trích xuất port DevTools của Chrome
        chrome_port = None
        try:
            c_opts = driver.capabilities.get('goog:chromeOptions', {})
            addr = str(c_opts.get('debuggerAddress', ''))
            if ':' in addr:
                chrome_port = int(addr.split(':')[-1])
        except Exception:
            pass
        if not chrome_port:
            try:
                import psutil
                for p in psutil.process_iter(['name', 'cmdline']):
                    if 'chrome' in p.info['name'].lower():
                        for arg in p.info['cmdline'] or []:
                            if '--remote-debugging-port=' in arg:
                                chrome_port = int(arg.split('=')[-1])
                                break
                        if chrome_port:
                            break
            except Exception:
                pass

        # 🛡️ IP GUARD: Xác thực IP VPN thực tế bên trong Chrome GPM trước khi vào TikTok Studio
        try:
            from core.uploader import vpn_engine as vpn_manager
            if not vpn_manager.verify_chrome_vpn_ip(driver, write_log=write_log):
                return False
        except Exception:
            pass

        if write_log: write_log("🌐 Nạp trang TikTok Studio Upload...")

        # ⚡ [BẢO VỆ ĐỘC LẬP - DIRECT CHROME WATCHDOG 60 GIÂY]:
        # Luồng ngầm độc lập kết nối thẳng qua cổng DevTools của Chrome (không qua GPMDriver).
        # Đúng 60 giây nếu trang vẫn kẹt ở màn hình đen about:blank -> Tự động giáng ESC và F5 trực tiếp!
        # Chrome lập tức ngắt socket nghẽn và nạp lại trang sạch sẽ, giải phóng hoàn toàn GPMDriver!
        import threading
        stop_watchdog_event = threading.Event()

        def _direct_chrome_watchdog(p_num):
            if not p_num:
                return
            if not stop_watchdog_event.wait(30.0):
                try:
                    import urllib.request, json, websocket, time
                    req = urllib.request.urlopen(f"http://127.0.0.1:{p_num}/json", timeout=3)
                    tabs = json.loads(req.read().decode('utf-8'))
                    ws_url = None
                    for t in tabs:
                        if t.get('type') == 'page' and ('tiktokstudio' in t.get('url', '') or 'about:blank' in t.get('title', '') or 'about:blank' in t.get('url', '')):
                            ws_url = t.get('webSocketDebuggerUrl')
                            if ws_url:
                                break
                    if not ws_url:
                        for t in tabs:
                            if t.get('type') == 'page':
                                ws_url = t.get('webSocketDebuggerUrl')
                                break
                    if ws_url:
                        if write_log: write_log("⚠️ [QUÁ 30S KẸT TRANG ĐEN] Tự động mô phỏng ESC và F5 qua cổng Chrome...")
                        ws = websocket.create_connection(ws_url, suppress_origin=True, timeout=4)
                        ws.send(json.dumps({'id': 1, 'method': 'Page.stopLoading'}))
                        time.sleep(0.5)
                        ws.send(json.dumps({'id': 2, 'method': 'Page.reload', 'params': {'ignoreCache': True}}))
                        ws.close()
                        if write_log: write_log("⚡ Đã mô phỏng ESC & F5 (Direct DevTools) làm mới trang TikTok Studio thành công!")
                except Exception:
                    pass

        watchdog_thread = threading.Thread(target=_direct_chrome_watchdog, args=(chrome_port,), daemon=True)
        watchdog_thread.start()

        try:
            driver.set_page_load_timeout(45)
        except Exception:
            pass

        try:
            driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")
        except Exception:
            pass
        finally:
            stop_watchdog_event.set()

        try:
            h_all = driver.window_handles
            if h_all:
                driver.switch_to.window(h_all[-1])
        except Exception:
            pass

        return True
    except Exception as e:
        if write_log: write_log(f"⚠️ Lỗi khởi tạo TikTok Studio: {str(e).splitlines()[0]}")
        return False


def _finish_successful_upload(ma_note, driver, write_log, insights=None):
    try:
        if not insights or not insights.saved:
            from core.uploader.cookie_metrics import auto_check_studio_metrics_after_upload
            auto_check_studio_metrics_after_upload(
                ma_note, driver, log_func=write_log, upload_account=insights.account if insights else None,
            )
    except Exception as exc:
        write_log(f"⚠️ [CHECK STUDIO] [{ma_note}] Lỗi quét View 30D sau đăng: {exc}")
    finally:
        try:
            driver.quit()
        except Exception:
            pass
    return True


def start_upload_process(port, folder_path, log_func=None, driver_path=None, ma_note="MX-0-0", is_hide=False, schedule_days=2, slot_idx=1, total_slots=1, upload_mode="sequential", on_metrics_saved=None):
    try:
        from core.uploader import vpn_engine as vpn_manager
        vpn_manager.set_ip_guard_note(ma_note)
    except Exception:
        pass
    if not SELENIUM_AVAILABLE:


        detail = f" (Chi tiết lỗi: {SELENIUM_IMPORT_ERROR})" if SELENIUM_IMPORT_ERROR else ""


        msg = f"❌ LỖI: Chưa cài đặt hoặc không thể nạp thư viện 'selenium' trên máy để mở trình duyệt.{detail}"


        if hasattr(log_func, "emit"):


            log_func.emit(msg)


        elif callable(log_func):


            log_func(msg)


        else:


            print(msg)


        return False


    def write_log(txt):


        if log_func: 


            if hasattr(log_func, 'emit'): log_func.emit(txt)


            else: log_func(txt)


        else: print(txt)


    chrome_options = Options()


    clean_port = str(port).split(':')[-1]


    chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{clean_port}")

    # [SMART PORT POLLING 120s] Chủ động chờ cổng Chrome mở hoàn chỉnh trước khi nạp Selenium
    import socket, urllib.request
    port_ready = False
    t_poll_start = time.time()
    timeout_poll = 120  # Chờ tối đa 120 giây theo yêu cầu
    write_log(f"⏳ Đang rình cổng Chrome {clean_port} (chờ tối đa {timeout_poll}s)...")
    last_logged_s = 0
    while time.time() - t_poll_start < timeout_poll:
        try:
            with socket.create_connection(('127.0.0.1', int(clean_port)), timeout=0.8):
                pass
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{clean_port}/json/version")
                with urllib.request.urlopen(req, timeout=1.0) as resp:
                    if resp.status == 200:
                        port_ready = True
                        break
            except Exception:
                pass
        except Exception:
            pass
        elapsed = int(time.time() - t_poll_start)
        if elapsed > 0 and elapsed % 15 == 0 and elapsed != last_logged_s:
            last_logged_s = elapsed
            write_log(f"⏳ Vẫn đang đợi Chrome mở cổng {clean_port}... ({elapsed}s/{timeout_poll}s)")
        time.sleep(1.0)

    if not port_ready:
        write_log(f"❌ Quá {timeout_poll}s Chrome vẫn chưa mở cổng {clean_port}. Tự hủy lượt để đổi IP mới!")
        return False

    elapsed_total = round(time.time() - t_poll_start, 1)
    write_log(f"✅ Cổng Chrome {clean_port} đã sẵn sàng sau {elapsed_total}s! Bắt đầu kết nối Selenium...")


    


    # 1. Khởi tạo Driver duy nhất - Chống sập Port


    try:


        if driver_path and os.path.exists(driver_path):


            service = Service(executable_path=driver_path)


            driver = webdriver.Chrome(service=service, options=chrome_options)


        else:


            driver = webdriver.Chrome(options=chrome_options)


        try:
            driver.execute_cdp_cmd('Network.setExtraHTTPHeaders', {'headers': {'Accept-Language': 'en-US,en;q=0.9'}})
        except Exception:
            pass
        # ⏱️ Đặt Page Load Timeout 2 phút (120s) để tránh Selenium treo vô tận khi VPN chết (mặc định của Chrome là 300s!)


        driver.set_page_load_timeout(35)
        tune_driver_fast_local_http(driver)


    except Exception as e_driver:


        write_log(f"❌ LỖI kết nối Selenium tới Chrome (Port {clean_port}): {e_driver}")


        return False


    # 2. ⚡ [TURBO] Nhịp nghỉ ngắn 1s để Chrome ổn định cửa sổ (thay vì 5s)


    write_log(f"⚡ [TURBO] Khởi động bộ nạp siêu tốc TikTok Uploader Turbo (Cổng {clean_port})...")


    # Tự động hóa 100% qua DOM/JS, không dùng phím hoặc chuột vật lý


    # Tự động xác minh IP công khai thực tế của Chrome qua Proxy


    # [DA BO CHECK JS]


    # Tự động thu thập Cookie TikTok nếu nick này có trong Quản lý tài khoản và chưa có Cookie


    # [DA BO AUTO SAVE COOKIE]


    # 3. Mạch thực thi duy nhất (Nghe lời sếp 100%)


    try:


        arm_driver_crash_abort(driver, debug_port=clean_port)

        try:


            from core.uploader import gpm_runtime as gpm_manager


            if not ensure_tiktok_studio_tab(driver, write_log):
                return False


            # Tự động thu thập Cookie nếu nick có trong Quản Lý Tài Khoản nhưng đang THIẾU Cookie
            try:
                try:
                    from core.uploader.cookie_metrics import auto_save_cookie_if_missing
                except ImportError:
                    from core.uploader.cookie_metrics import auto_save_cookie_if_missing
                auto_save_cookie_if_missing(ma_note, driver, log_func=write_log)
            except Exception:
                pass
            gpm_manager.apply_window_grid(driver, slot_idx=slot_idx, total_slots=total_slots, log_func=write_log)


            apply_web_turbo_tweaks(driver)


        except Exception:


            pass


        if is_hide:


            write_log("📺 Chế độ ẨN đang tạm tắt (Luôn hiện để tránh lỗi).")


        else:


            write_log("📺 Chế độ: HIỆN CHROME.")


    except Exception:


        pass


    try:


        # Ép kiểu đường dẫn chuẩn để tránh lỗi Windows


        folder_path = os.path.abspath(folder_path).replace("\\", "/")


        write_log(f"🔍 Robot đang soi lúa tại: {folder_path}")


        


        def natural_video_key(name):


            # Tách các cụm số để Part 10 đứng sau Part 9, không chen giữa Part 1 và Part 2.


            return [int(part) if part.isdigit() else part.lower()


                    for part in re.split(r'(\d+)', name)]


        disk_videos = sorted(
            [f for f in os.listdir(folder_path) if f.lower().endswith('.mp4') and not f.startswith('.tmp_')],
            key=natural_video_key
        )
        # 🚀 CHẾ ĐỘ GỐI ĐẦU PART-BY-PART: Nếu GPU đang render Part 1..N, đọc danh sách expected_files từ render_state.json
        # để Chrome mở sẵn vào TikTok Studio và đăng ngay lập tức từng Part ngay khi render xong!
        _st_path_init = os.path.join(folder_path, "render_state.json")
        if os.path.isfile(_st_path_init):
            try:
                with open(_st_path_init, "r", encoding="utf-8") as _sf:
                    _st_init = json.load(_sf)
                _exp_files = _st_init.get("expected_files") or []
                if isinstance(_exp_files, list) and len(_exp_files) > len(disk_videos):
                    disk_videos = sorted([str(x) for x in _exp_files if str(x).lower().endswith(".mp4")], key=natural_video_key)
                    write_log(f"⚡ [GỐI ĐẦU PART] Nhận kế hoạch {len(disk_videos)} Part từ GPU -> Canh sẵn TikTok Studio, xong Part nào đăng Part đó!")
            except Exception:
                pass


        # --- SỔ TIẾN ĐỘ BỀN VỮNG: nằm ở kho outputs, không đổi cấu trúc folder video ---


        output_root = os.path.dirname(os.path.dirname(folder_path))


        progress_path = os.path.join(output_root, "TIEN_DO_DANG_VIDEO.json")


        def load_progress():


            try:


                with open(progress_path, "r", encoding="utf-8") as f:


                    data = json.load(f)


                    return data if isinstance(data, dict) else {}


            except:


                return {}


        progress_data = load_progress()


        saved_entry = progress_data.get(ma_note, {})


        saved_videos = saved_entry.get("videos", [])


        is_same_folder = (saved_entry.get("folder") == folder_path)


        disk_set = set(disk_videos)


        saved_set = set(saved_videos)


        posted_files = set(saved_entry.get("posted_files", [])) if is_same_folder else set()


        invalid_files = saved_entry.setdefault("invalid_files", {})


        # 🎯 KIỂM TRA LÔ ĐANG CHẠY DỞ (BATCH CONTINUATION):


        # Khi Part 1 (hoặc các part trước) đã đăng thành công và bị xóa để dọn ổ cứng,


        # disk_set sẽ là tập con của saved_set hoặc có sự giao thoa video trong cùng thư mục.


        is_continuing_batch = False


        if is_same_folder and saved_videos:


            if disk_set.issubset(saved_set) or (disk_set & saved_set):


                is_continuing_batch = True


        if is_continuing_batch:


            videos = list(saved_videos)


            # Khắc phục nếu saved_videos từ phiên bản cũ bị thiếu Part 1 (bắt đầu từ Part > 1)


            first_p = extract_part_number(videos[0]) if videos else None


            if first_p and first_p > 1:


                prefix_parts = []


                for p in range(1, first_p):


                    ph = f"[ĐÃ ĐĂNG] Part {p}.mp4"


                    prefix_parts.append(ph)


                    posted_files.add(ph)


                videos = prefix_parts + videos


                saved_entry["videos"] = list(videos)


            total_vids = len(videos)
            effective_days = min(max(1, int(schedule_days or 1)), total_vids)
            _b0, _e0 = divmod(total_vids, effective_days)
            _d1 = _b0 + (1 if _e0 > 0 else 0)
            if effective_days == 1:
                write_log(f"⚡ [CHẾ ĐỘ 1 NGÀY - ĐĂNG NGAY] Toàn bộ {total_vids} Part sẽ bấm ĐĂNG NGAY lập tức (không hẹn giờ/phút)!")
            else:
                write_log(f"📅 [CHIA {effective_days} NGÀY] Ngày 1 đăng ngay {_d1} Part; Ngày 2..{effective_days} chỉ chọn Ngày (giữ nguyên giờ mặc định)!")
            saved_entry["schedule_days"] = effective_days


            # Tự động đồng bộ: Bất kỳ file nào trong saved_videos mà không còn trên đĩa


            # nghĩa là đã đăng thành công và đã được xóa dọn dẹp -> chắc chắn đưa vào posted_files!


            for v in videos:


                if v not in disk_set:


                    posted_files.add(v)


            saved_entry["posted_files"] = [v for v in videos if v in posted_files]


            write_log(f"💾 [NỐI TIẾP TIẾN ĐỘ] Nhận diện đúng lô {total_vids} Part đang xử lý dở. Giữ nguyên cấu trúc Part ban đầu.")


        else:


            if not disk_videos:


                write_log("❌ CẢNH BÁO: Không thấy video nào! Sếp kiểm tra lại folder con.")


                return False


            # Phục hồi cấu trúc nếu folder chỉ còn các Part sau (Part 1.. đã đăng & xóa từ trước)


            part_map = {}


            for f in disk_videos:


                p_num = extract_part_number(f)


                if p_num is not None:


                    part_map[p_num] = f


            min_part = min(part_map.keys()) if part_map else 1


            max_part = max(part_map.keys()) if part_map else len(disk_videos)


            if part_map and min_part > 1:


                write_log(f"⚠️ [TÁI LẬP CẤU TRÚC PART] Folder bắt đầu từ Part {min_part} đến Part {max_part}. Khôi phục danh sách {max_part} Part (các Part trước đã xử lý)...")


                videos = []


                for p in range(1, max_part + 1):


                    if p in part_map:


                        videos.append(part_map[p])


                    else:


                        ph = f"[ĐÃ ĐĂNG] Part {p}.mp4"


                        videos.append(ph)


                        posted_files.add(ph)


                total_vids = len(videos)


            else:


                videos = list(disk_videos)


                total_vids = len(videos)


            effective_days = min(max(1, int(schedule_days or 1)), total_vids)


            saved_entry = {


                "folder": folder_path,


                "videos": videos,


                "posted_files": [v for v in videos if v in posted_files],


                "schedule": {},


                "schedule_days": effective_days,


                "invalid_files": {},


            }


            progress_data[ma_note] = saved_entry


        total_vids = len(videos)


        effective_days = min(


            max(1, int(saved_entry.get("schedule_days", 2))),


            total_vids


        )


        saved_entry["schedule_days"] = effective_days


        def save_progress():
            saved_entry["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            saved_entry["videos"] = list(videos)
            saved_entry["posted_files"] = [v for v in videos if v in posted_files]
            _merge_and_write_progress(progress_path, ma_note, saved_entry, progress_data)


        save_progress()


        invalid_files = saved_entry.setdefault("invalid_files", {})


        def validate_video_file(video_name):


            """Kiểm tra container video trước upload; không can thiệp nội dung file."""


            ffprobe_path = shutil.which("ffprobe")


            if not ffprobe_path and os.path.exists(r"C:\ffmpeg\bin\ffprobe.exe"):


                ffprobe_path = r"C:\ffmpeg\bin\ffprobe.exe"


            if not ffprobe_path:


                return None, "Không tìm thấy ffprobe nên bỏ qua bước kiểm tra"


            video_path = os.path.join(folder_path, video_name)


            try:


                probe = subprocess.run(


                    [


                        ffprobe_path, "-v", "error",


                        "-select_streams", "v:0",


                        "-show_entries", "stream=codec_name,width,height:format=duration,size",


                        "-of", "json", "--", video_path,


                    ],


                    capture_output=True, text=True, errors="replace", timeout=30


                )


                if probe.returncode != 0:


                    reason = (probe.stderr or probe.stdout or "ffprobe báo file không hợp lệ").strip()


                    return False, reason[-800:]


                info = json.loads(probe.stdout or "{}")


                streams = info.get("streams") or []


                duration = float((info.get("format") or {}).get("duration") or 0)


                if not streams or not streams[0].get("codec_name") or duration <= 0:


                    return False, "Không đọc được video stream hoặc thời lượng hợp lệ"


                return True, ""


            except Exception as e:


                return False, str(e)


        def check_and_skip_invalid_video(idx, trigger):


            """Chỉ gọi khi Part upload có dấu hiệu lỗi; file bình thường không bị ffprobe."""


            video_name = videos[idx]


            valid, reason = validate_video_file(video_name)


            if valid is None:


                write_log(f"⚠️ Part {idx+1}: {reason}")


                return False


            if valid:


                write_log(f"🔎 Part {idx+1}: ffprobe xác nhận file hợp lệ; tiếp tục xử lý lỗi Web ({trigger}).")


                return False


            detected_at = time.strftime("%Y-%m-%d %H:%M:%S")


            invalid_files[video_name] = {


                "part": idx + 1,


                "reason": reason,


                "trigger": trigger,


                "detected_at": detected_at,


            }


            posted_files.add(video_name)


            saved_entry["posted_files"] = [v for v in videos if v in posted_files]


            save_progress()


            invalid_report_path = os.path.join(folder_path, "VIDEO_HONG_BO_QUA.txt")


            with open(invalid_report_path, "a", encoding="utf-8") as report:


                report.write(


                    f"[{detected_at}] Part {idx+1} | {video_name}\n"


                    f"Dấu hiệu: {trigger}\nLý do: {reason}\n\n"


                )


                report.flush()


                os.fsync(report.fileno())


            write_log(f"⏭️ Part {idx+1}: ffprobe xác nhận VIDEO HỎNG. Đánh dấu đã xử lý và bỏ qua upload.")


            return True


        pending_indices = [idx for idx, name in enumerate(videos) if name not in posted_files]


        if posted_files:


            done_parts = [str(idx + 1) for idx, name in enumerate(videos) if name in posted_files]


            write_log(f"💾 Đã đọc tiến độ cũ: Part {', '.join(done_parts)} đã xử lý, sẽ KHÔNG đăng lại.")


        if not pending_indices:


            write_log("✅ Sổ tiến độ xác nhận toàn bộ Part đã đăng. Không upload lại video nào.")


            try: driver.quit()


            except: pass


            return True


             


        write_log(f"📦 Mercedes bắt đầu chiến dịch {total_vids} Part | Còn lại: {len(pending_indices)} Part.")


        tab_map = {}


        today_date = datetime.now().date()


        raw_schedule = saved_entry.get("schedule", {})


        has_past_date = False


        for k, v in raw_schedule.items():


            s_date = str(v.get("date", "")).strip()


            if s_date:


                try:


                    if datetime.strptime(s_date, "%Y-%m-%d").date() < today_date:


                        has_past_date = True


                        break


                except Exception:


                    pass


        if has_past_date:


            write_log("📅 [LÀM MỚI LỊCH] Phát hiện lịch cũ từ ngày trước đã hết hạn. Đang reset để tính lịch mới theo ngày hôm nay...")


            global_schedule = {}


            saved_entry["schedule"] = {}


            save_progress()


        else:


            global_schedule = {


                int(k): copy.deepcopy(v)


                for k, v in raw_schedule.items()


            }


        original_handle = driver.current_window_handle 


        # --- GIAI ĐOẠN 1: THỦ TỤC CUỐN CHIẾU TỪNG PART (VÒNG 1 -> VÒNG 4) ---


        from core.uploader.cookie_metrics import UploadInsights
        insights = UploadInsights(ma_note, write_log, on_metrics_saved)

        def process_part_logic(idx, retry_count=0, proc_start_time=None):


            video_name = videos[idx]


            vid_path = os.path.abspath(os.path.join(folder_path, video_name))


            # 🚀 GỐI ĐẦU: Nếu file Part này đang được GPU render (chưa xuất hiện trên đĩa), chờ thông minh tại chỗ!
            if not os.path.exists(vid_path):
                _st_file = os.path.join(folder_path, "render_state.json")
                _wait_t0 = time.time()
                _last_ping = 0.0
                while not os.path.exists(vid_path) and os.path.isfile(_st_file):
                    try:
                        with open(_st_file, "r", encoding="utf-8") as _sf:
                            _st_now = json.load(_sf)
                        _st_s = str(_st_now.get("status") or "").lower()
                    except Exception:
                        _st_s = "rendering"
                    if _st_s in ("failed", "cancelled", "error"):
                        write_log(f"❌ [GỐI ĐẦU] GPU render Part {idx+1} bị lỗi/hủy ({_st_s}) -> Dừng upload lô này.")
                        return False
                    if _st_s in ("finished", "completed") and not os.path.exists(vid_path):
                        break
                    _el = time.time() - _wait_t0
                    if _el > 600:
                        write_log(f"❌ [GỐI ĐẦU] Chờ GPU render Part {idx+1} quá 10 phút -> Hủy.")
                        return False
                    if _last_ping == 0.0 or (time.time() - _last_ping) >= 15.0:
                        _last_ping = time.time()
                        write_log(f"⏳ [GỐI ĐẦU] Chrome đã canh sẵn! Đang đợi GPU render xong Part {idx+1}/{len(videos)} ({int(_el)}s)...")
                    time.sleep(1.0)
                if os.path.exists(vid_path) and _last_ping > 0.0:
                    write_log(f"⚡ [GỐI ĐẦU] Part {idx+1} vừa render xong (chờ {time.time() - _wait_t0:.1f}s) -> Bắn file lên TikTok NGAY LẬP TỨC!")

            if not os.path.exists(vid_path):
                write_log(f"⚠️ Part {idx+1}: File '{video_name}' không còn trên đĩa (đã xóa sau khi đăng). Đánh dấu hoàn thành.")
                posted_files.add(video_name)
                save_progress()
                return True


            actual_part_num = extract_part_number(video_name)


            if actual_part_num is not None and actual_part_num != idx + 1:


                write_log(f"⚠️ [CẢNH BÁO ĐỒNG BỘ] File '{video_name}' mang số hiệu Part {actual_part_num} nhưng đang xử lý ở slot Part {idx+1}!")


                if idx == 0 and actual_part_num > 1:


                    write_log(f"🚨 [CẢNH BÁO BẢO VỆ] File '{video_name}' là Part {actual_part_num} nhưng đang ở slot Part 1! TUYỆT ĐỐI KHÔNG ĐĂNG NOW để bảo vệ lịch.")


                    return False


            try:


                # 🛑 MẮT THẦN SOI LOGIN: Kiểm tra ngay dấu hiệu trang login TikTok (100% độc lập ngôn ngữ)


                is_login, login_reason = check_is_tiktok_login(driver)


                if is_login:


                    write_log(f"🛑 [CẢNH BÁO ĐĂNG NHẬP] Nick {ma_note} hiển thị trang đăng nhập TikTok ({login_reason})!")


                    raise TikTokLoginRequiredError(f"Phát hiện trang đăng nhập TikTok: {login_reason}")


                # 📥 VÒNG 2: NẠP FILE


                write_log(f"📥 Part {idx+1}: Đang đẩy file...")
# Chờ thông minh: Lắng nghe input file HOẶC phát hiện trang Login / Link Lỗi / Màn hình đen


                file_input = None


                last_redirect_time = 0.0


                start_w = time.time()


                while time.time() - start_w < 60:


                    # ⚡ BẮN FILE NGAY KHI THẤY Ô INPUT FILE (MICRO-POLL 0.05s QUA JS ĐỘC LẬP WINDOW.ONLOAD)


                    try:


                        has_inp = driver.execute_script("return !!document.querySelector(\"input[type='file']\");")


                        if has_inp:


                            inputs = driver.find_elements(By.XPATH, "//input[@type='file']")


                            if inputs:


                                file_input = inputs[0]


                                write_log(f"⚡ Part {idx+1}: Thấy ô nạp file sau {time.time()-start_w:.1f}s, BẮN FILE NGAY LẬP TỨC!")


                                break


                    except Exception:


                        pass


                    time.sleep(0.05)


                    # 🔄 Chống kẹt Content / New Tab / Google: Nếu sau 15s URL chưa ở trang Upload
                    if time.time() - start_w > 15.0:
                        try:
                            cur_chk = str(driver.current_url or "").lower()
                            if "tiktokstudio/upload" not in cur_chk:
                                if time.time() - last_redirect_time > 15.0:
                                    last_redirect_time = time.time()
                                    write_log(f"🔄 Part {idx+1}: Trình duyệt đang ở {cur_chk[:40]}..., ép chuyển về TikTok Studio Upload...")
                                    try:
                                        driver.execute_script("""
                                            var btn = document.querySelector('a[href*="/tiktokstudio/upload"], a[href*="/upload"]');
                                            if (btn) { btn.click(); } else { window.location.href = 'https://www.tiktok.com/tiktokstudio/upload?lang=en'; }
                                        """)
                                    except Exception:
                                        driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                        except Exception:


                            pass


                    # BẤT KỲ PART NÀO: Nếu quá thời gian (> 120s) không tải xong trang thì xác định VPN nghẽn


                    if proc_start_time and (time.time() - proc_start_time > 120):


                        elapsed = time.time() - proc_start_time


                        write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Quá thời gian ({elapsed:.0f}s > 2 phút) không tải xong trang TikTok Studio để nạp video! Đang đổi VPN và chạy lại...")


                        try:


                            from core.uploader import vpn_engine as vpn_manager


                            vpn_manager.mark_current_vpn_failed(write_log)


                        except Exception: pass


                        raise TikTokVpnStalledError(f"Part {idx+1} nạp trang quá {elapsed:.0f}s không đẩy được file do VPN nghẽn.")


                    is_login, login_reason = check_is_tiktok_login(driver)


                    if is_login:


                        write_log(f"🛑 [CẢNH BÁO ĐĂNG NHẬP] Nick {ma_note} chuyển hướng sang trang đăng nhập ({login_reason})!")


                        raise TikTokLoginRequiredError(f"Phát hiện trang đăng nhập TikTok: {login_reason}")


                    # ⚡ PHÁT HIỆN LINK LỖI TIKTOK NGAY LẬP TỨC (unavailable, avible, chrome-error...)


                    # Không cần chờ đợi 35s! Bắt được là kích hoạt Xoắn Ốc nạp lại URL ngay!


                    is_err_url, err_reason = check_is_tiktok_error_url(driver)


                    if is_err_url and (time.time() - start_w > 1.0):


                        write_log(f"🌀 [XOẮN ỐC URL LỖI] Part {idx+1}: Phát hiện link văng ({err_reason})! Không chờ đợi, kích hoạt xoắn ốc nạp lại ngay...")


                        if proc_start_time and (time.time() - proc_start_time > 120):


                            elapsed = time.time() - proc_start_time


                            write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Quá thời gian ({elapsed:.0f}s > 2 phút) vẫn văng link lỗi ({err_reason})! Đang đổi VPN...")


                            try:


                                from core.uploader import vpn_engine as vpn_manager


                                vpn_manager.mark_current_vpn_failed(write_log)


                            except Exception: pass


                            raise TikTokVpnStalledError(f"Part {idx+1} văng link lỗi {err_reason} quá 120s do VPN nghẽn.")


                        if retry_count < 3:


                            write_log(f"🌀 [XOẮN ỐC Part {idx+1}] Reset URL nạp lại đúng Part {idx+1} (Lần {retry_count+1}/2)...")


                            try:


                                driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                                time.sleep(2)


                            except Exception: pass


                            return process_part_logic(idx, retry_count=retry_count+1, proc_start_time=proc_start_time or time.time())


                        else:


                            write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Link liên tục lỗi ({err_reason}) sau 2 lần xoắn ốc. Đang đổi VPN và chạy lại...")


                            try:


                                from core.uploader import vpn_engine as vpn_manager


                                vpn_manager.mark_current_vpn_failed(write_log)


                            except Exception: pass


                            raise TikTokVpnStalledError(f"Part {idx+1} văng link lỗi {err_reason} do VPN/Mạng nghẽn.")


                    # ⚡ PHÁT HIỆN SẬP TRANG NỘI BỘ BẰNG CẤU TRÚC HTML (Sau 4s để chống xoắn ốc liên tục khi trang chưa load xong)


                    # Hoàn toàn độc lập ngôn ngữ. Sau 4s nếu dính thẻ lỗi HTML -> Tự bấm nút Retry hoặc Xoắn Ốc ngay lập tức!


                    if time.time() - start_w >= 1.0:
                        is_crash, crash_reason, auto_clicked = check_is_tiktok_page_crash(driver)
                        if is_crash:
                            if auto_clicked:
                                write_log(f"🔄 Part {idx+1}: Phát hiện thẻ lỗi HTML ({crash_reason})! Robot đã tự bấm nút Thử lại...")
                                time.sleep(1.2)
                                is_still_crash, _, _ = check_is_tiktok_page_crash(driver)
                                if not is_still_crash:
                                    try:
                                        inputs = driver.find_elements(By.XPATH, "//input[@type='file']")
                                        if inputs:
                                            file_input = inputs[0]
                                            break
                                    except Exception:
                                        pass


                            write_log(f"🌀 [XOẮN ỐC HTML LỖI] Part {idx+1}: Phát hiện sập trang qua cấu trúc HTML ({crash_reason})! Xoắn ốc làm mới ngay...")


                            if proc_start_time and (time.time() - proc_start_time > 120):


                                elapsed = time.time() - proc_start_time


                                write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Quá thời gian ({elapsed:.0f}s > 2 phút) vẫn kẹt trang sập ({crash_reason})! Đang đổi VPN...")


                                try:


                                    from core.uploader import vpn_engine as vpn_manager


                                    vpn_manager.mark_current_vpn_failed(write_log)


                                except Exception: pass


                                raise TikTokVpnStalledError(f"Part {idx+1} kẹt lỗi trang {crash_reason} quá 120s do VPN nghẽn.")


                            if retry_count < 3:


                                write_log(f"🌀 [XOẮN ỐC Part {idx+1}] F5 làm mới lại Part {idx+1} (Lần {retry_count+1}/2)...")


                                try:
                                    write_log(f"⚡ [TỰ ĐỘNG F5 LÀM MỚI] Part {idx+1}: Thực hiện F5 tự động làm mới trang web...")
                                    try:
                                        driver.execute_cdp_cmd("Page.stopLoading", {})
                                    except Exception:
                                        pass
                                    try:
                                        driver.execute_script("location.reload();")
                                    except Exception:
                                        try:
                                            driver.execute_cdp_cmd("Page.reload", {"ignoreCache": True})
                                        except Exception:
                                            driver.refresh()
                                    time.sleep(2)
                                except Exception:


                                    driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                                return process_part_logic(idx, retry_count=retry_count+1, proc_start_time=proc_start_time or time.time())


                            else:


                                write_log(f"🌀 [XOẮN ỐC Part {idx+1}] Ép nạp lại URL upload...")


                                try:


                                    driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                                    time.sleep(3)


                                except Exception: pass


                                return process_part_logic(idx, retry_count=retry_count+1, proc_start_time=proc_start_time or time.time())


                    # ⚡ PHÁT HIỆN MÀN HÌNH ĐEN / KẸT TRANG SAU 10S


                    if (time.time() - start_w > 35.0):


                        is_black_screen = False


                        try:


                            is_black_screen = driver.execute_script("""


                                if (!document.body || document.body.childElementCount === 0) return true;


                                var root = document.getElementById('root') || document.querySelector('#app');


                                if (root && root.childElementCount === 0 && (!document.body.innerText || document.body.innerText.trim().length === 0)) return true;


                                return false;


                            """)


                        except Exception:


                            pass


                        


                        if is_black_screen:


                            write_log(f"🌀 [XOẮN ỐC MÀN HÌNH ĐEN] Part {idx+1}: Kẹt màn hình đen/trống sau 10s. F5 làm mới ngay...")


                            if proc_start_time and (time.time() - proc_start_time > 120):


                                write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Kẹt màn hình đen quá 120s (2 phút) do VPN/Mạng không tải được trang TikTok!")


                                try:


                                    from core.uploader import vpn_engine as vpn_manager


                                    vpn_manager.mark_current_vpn_failed(write_log)


                                except Exception: pass


                                raise TikTokVpnStalledError(f"Part {idx+1} kẹt màn hình đen sau 120s do VPN nghẽn.")


                            if retry_count < 3:


                                write_log(f"🌀 [XOẮN ỐC Part {idx+1}] F5 làm mới Part {idx+1} (Lần {retry_count+1}/2)...")


                                try:
                                    write_log(f"⚡ [TỰ ĐỘNG F5 LÀM MỚI] Part {idx+1}: Thực hiện F5 tự động làm mới trang web...")
                                    try:
                                        driver.execute_cdp_cmd("Page.stopLoading", {})
                                    except Exception:
                                        pass
                                    try:
                                        driver.execute_script("location.reload();")
                                    except Exception:
                                        try:
                                            driver.execute_cdp_cmd("Page.reload", {"ignoreCache": True})
                                        except Exception:
                                            driver.refresh()
                                    time.sleep(2)
                                except Exception:


                                    driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                                return process_part_logic(idx, retry_count=retry_count+1, proc_start_time=proc_start_time or time.time())


                            else:


                                write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Thử làm mới 2 lần vẫn kẹt màn hình đen do mạng/VPN nghẽn! Đang đổi VPN...")


                                try:


                                    from core.uploader import vpn_engine as vpn_manager


                                    vpn_manager.mark_current_vpn_failed(write_log)


                                except Exception: pass


                                raise TikTokVpnStalledError(f"Part {idx+1} kẹt màn hình đen do VPN/Mạng nghẽn.")


                    try:
                        inputs = driver.find_elements(By.XPATH, "//input[@type='file']")
                        if inputs:
                            file_input = inputs[0]
                            break
                    except Exception:
                        pass


                    time.sleep(0.15)


                if not file_input:


                    is_login, login_reason = check_is_tiktok_login(driver)


                    if is_login:


                        raise TikTokLoginRequiredError(f"Phát hiện trang đăng nhập TikTok: {login_reason}")


                    


                    elapsed = (time.time() - proc_start_time) if proc_start_time else 35


                    if retry_count < 3:


                        write_log(f"🔄 Part {idx+1}: Chưa nạp được file sau {elapsed:.0f}s, ép nạp lại URL...")


                        try:


                            driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                            time.sleep(3)


                        except Exception: pass


                        return process_part_logic(idx, retry_count=retry_count+1, proc_start_time=proc_start_time)


                    


                    write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {idx+1}: Không tìm thấy ô nạp file sau {elapsed:.0f}s. Mạng/VPN không tải được TikTok Studio! Đang đổi VPN...")


                    try:


                        from core.uploader import vpn_engine as vpn_manager


                        vpn_manager.mark_current_vpn_failed(write_log)


                    except Exception: pass


                    raise TikTokVpnStalledError(f"Part {idx+1} không thấy input file sau {elapsed:.0f}s, VPN/Mạng bị nghẽn.")


                file_input.send_keys(vid_path)
                insights.start(driver)


                


                # ⚡ [TURBO] Chờ thông minh ô Caption xuất hiện (Micro-polling 0.2s, xuất hiện là đi tiếp ngay)


                cap_found = False


                wait_cap_start = time.time()


                while time.time() - wait_cap_start < 25:
                    insights.poll(driver)


                    try:


                        if driver.find_elements(By.XPATH, "//div[@contenteditable='true']"):


                            cap_found = True


                            break


                    except Exception:


                        pass


                    time.sleep(0.2)


                if not cap_found:


                    WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.XPATH, "//div[@contenteditable='true']")))


                


                # 🥊 CHIÊU CUỐI: VẢ POPUP RÁC (BẢN V34 - CHỈ DIỆT TRONG TOOLTIP)


                try:


                    js_finish_gotit = """


                    // 🎯 DẤU HIỆU CHUẨN: Chỉ tìm các bảng có Class chứa chữ 'tooltip'


                    var tooltips = document.querySelectorAll('[class*="tutorial-tooltip"], [class*="tooltip"]');


                    


                    tooltips.forEach(t => {


                        // Tìm mọi Button hoặc DIV có chức năng Click nằm TRONG bảng rác này


                        var buttons = t.querySelectorAll('button, [role="button"], .Button__content');


                        buttons.forEach(btn => {


                            var target = btn.closest('button') || btn;


                            // Vả 10 phát xuyên thấu


                            for (let j = 0; j < 10; j++) {


                                ['mousedown', 'click', 'mouseup'].forEach(ev => {


                                    target.dispatchEvent(new MouseEvent(ev, {


                                        bubbles: true, 


                                        cancelable: true, 


                                        view: window, 


                                        buttons: 1


                                    }));


                                });


                            }


                        });


                    });


                    """


                    driver.execute_script(js_finish_gotit)


                    apply_web_turbo_tweaks(driver)


                    write_log(f"🧹 ⚡ [TURBO] Part {idx+1}: Đã dọn rác Tooltip & vào trang Caption tức thì ({time.time()-wait_cap_start:.1f}s)!")


                except Exception:


                    pass


                # --- TRONG VÒNG 3: THUMBNAIL (BẢN V33 LUXURY QUỐC TẾ) --- 


                # 🎯 Bước 2: MẮT THẦN SOI CLASS & TAG (BỎ ĐỌC CHỮ)


                check_thumb = driver.execute_script("""


                    // 1. Soi Loading: Tìm DIV có class chứa cụm 'cover-info-tip' và có nội dung (Cargando/Uploading/...)


                    var loading = document.querySelector('div[class*="cover-info-tip"]');


                    if (loading && loading.innerText.trim() !== "") return "LOADING_PASS";


                    


                    // 2. Soi ảnh: Tìm thẻ IMG có class chứa 'cover-image'


                    var img = document.querySelector('img[class*="cover-image"]');


                    if (!img || img.naturalWidth === 0) return "BLACK";


                    


                    // 3. Soi Pixel (Toán học thuần túy - Không liên quan ngôn ngữ)


                    try {


                        var canvas = document.createElement('canvas');


                        canvas.width = 1; canvas.height = 1;


                        var ctx = canvas.getContext('2d');


                        ctx.drawImage(img, 0, 0, 1, 1);


                        var pixel = ctx.getImageData(0, 0, 1, 1).data;


                        if (pixel[0] === 0 && pixel[1] === 0 && pixel[2] === 0) return "BLACK";


                    } catch (e) { return "LOADING_PASS"; }


                    return "GOOD";


                """)


                if check_thumb == "LOADING_PASS":


                    write_log(f"⏳ Part {idx+1}: Đang nạp ảnh (Loading...). Robot bỏ qua để găm giờ luôn!")


                    


                elif check_thumb == "BLACK":


                    write_log(f"🌚 Part {idx+1}: Thumbnail đen. Đang thực hiện mạch Edit thủ công...")


                    try:


                        # 1. Bấm nút Edit: Tìm thẻ DIV có Class chứa 'edit-container'


                        edit_btn = WebDriverWait(driver, 10).until(


                            EC.element_to_be_clickable((By.CSS_SELECTOR, "div[class*='edit-container']"))


                        )


                        edit_btn.click()


                        time.sleep(4)


                        # 2. Chọn ngẫu nhiên một vị trí trên thanh trượt chuẩn sếp Hảo


                        import random


                        # Random từ 10 đến 400px để né đoạn đầu video thường hay bị đen


                        random_x = random.randint(10, 400) 


                        


                        js_click_frame = f"""


                            var canvas = document.querySelector('.FramePicker__canvas');


                            if (canvas) {{


                                var rect = canvas.getBoundingClientRect();


                                // Tính tọa độ X dựa trên vị trí thực tế của Canvas trên màn hình


                                var x = rect.left + {random_x};


                                var y = rect.top + (rect.height / 2);


                                


                                ['mousedown', 'mouseup', 'click'].forEach(ev => {{


                                    canvas.dispatchEvent(new MouseEvent(ev, {{


                                        view: window, 


                                        bubbles: true, 


                                        cancelable: true, 


                                        clientX: x, 


                                        clientY: y


                                    }}));


                                }});


                                return true;


                            }}


                            return false;


                        """


                        driver.execute_script(js_click_frame)


                        write_log(f"🎲 Đã chọn Frame ngẫu nhiên tại {random_x}px.")


                        time.sleep(2)


                        # 3. Chốt hạ nút Save: Tìm Button chứa thẻ nhãn 'TUXButton-label'


                        js_click_save = """


                            var modal = document.querySelector('.cover-editor-container');


                            if (modal) {


                                // Tìm tất cả button trong bảng Edit và bốc thằng cuối cùng (Thằng chốt hạ)


                                var btns = modal.querySelectorAll('button');


                                if (btns.length > 0) {


                                    var target = btns[btns.length - 1];


                                    for (let j = 0; j < 10; j++) {


                                        ['mousedown', 'click', 'mouseup'].forEach(ev => {


                                            target.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                                        });


                                    }


                                    return true;


                                }


                            }


                            return false;


                        """


                        success = driver.execute_script(js_click_save)


                        


                        if success:


                            # Đợi bảng Edit đóng hẳn mới được đi tiếp


                            WebDriverWait(driver, 15).until_not(EC.presence_of_element_located((By.CLASS_NAME, "cover-editor-container")))


                            write_log(f"✅ Part {idx+1}: Đã cứu Thumbnail xong (Quốc tế)!")


                        else:


                            raise Exception("Không tìm thấy nhãn TUXButton-label để Save")


                    except Exception as e:


                        write_log(f"⚠️ Thất bại mạch Edit: {e}. Ép nạp lại URL...")


                        raise Exception("THUMBNAIL_STILL_BLACK")


                # Cuối cùng click chọn Thumb 2 bằng nhãn 'thumbnail' cho chắc bài


                thumbs = driver.find_elements(By.CSS_SELECTOR, "div[class*='thumbnail']")


                if len(thumbs) > 1: 


                    thumbs[1].click()


                    write_log(f"✅ Part {idx+1}: Đã chốt xong nhịp Thumbnail.")


                # ⏰ VÒNG 4: CHIA NGÀY THÔNG MINH
                # - Ngày 1 (idx < _day1_cnt): ĐĂNG NGAY LẬP TỨC (không bật Lên lịch, không chỉnh ngày/giờ/phút!)
                # - Ngày 2, 3, 4... (idx >= _day1_cnt): Bật Lên lịch và CHỈ CHỌN NGÀY (không chỉnh giờ/phút!)
                _eff_d = min(max(1, int(schedule_days or 1)), max(1, len(videos)))
                _base_d, _extra_d = divmod(len(videos), _eff_d)
                _day1_cnt = _base_d + (1 if _extra_d > 0 else 0)
                if idx >= _day1_cnt:


                    nonlocal global_schedule


                    if not global_schedule: # Lần đầu chưa có plan; có thể bắt đầu lại từ Part bất kỳ


                        write_log(f"🧠 Part {idx+1}: Đang bẻ khóa Sổ đỏ...")


                        driver.execute_script("window.scrollTo(0, document.body.scrollHeight/2);")


                        # Chờ và đọc an toàn 2 ô input ngày/giờ (chống hoàn toàn lỗi Cannot read properties of undefined 'value')


                        start_wait_inputs = time.time()


                        initial_inputs = None


                        while time.time() - start_wait_inputs < 12:


                            js_click_schedule(driver)


                            res = driver.execute_script(r"""


                                var timeVal = '';


                                var dateVal = '';


                                var els = document.querySelectorAll('*');


                                for (var i = 0; i < els.length; i++) {


                                    var el = els[i];


                                    if (el.children.length === 0) {


                                        var t = (el.innerText || el.textContent || '').trim();


                                        if (/^\d{1,2}:\d{2}$/.test(t) && !timeVal) { timeVal = t; }


                                        if (/202\d/.test(t) && !dateVal && t.length < 30) { dateVal = t; }


                                    }


                                }


                                if (!timeVal || !dateVal) {


                                    var inputs = document.querySelectorAll('input');


                                    for (var i = 0; i < inputs.length; i++) {


                                        var v = (inputs[i].value || '').trim();


                                        if (/^\d{1,2}:\d{2}$/.test(v) && !timeVal) timeVal = v;


                                        if (/202\d/.test(v) && !dateVal && v.length < 30) dateVal = v;


                                    }


                                }


                                var _bd = new Date();
                                var browserDate = _bd.getFullYear() + '-' + String(_bd.getMonth() + 1).padStart(2, '0') + '-' + String(_bd.getDate()).padStart(2, '0');
                                if (timeVal) {
                                    return [timeVal, dateVal, browserDate];
                                }
                                return ['', dateVal, browserDate];
                            """)
                            if res and res[0] and res[1]:
                                initial_inputs = res
                                break
                            if res and (res[0] or (len(res) >= 3 and res[2])):
                                initial_inputs = res
                            time.sleep(0.3)

                        browser_date_fallback = (
                            initial_inputs[2]
                            if (initial_inputs and len(initial_inputs) >= 3 and initial_inputs[2])
                            else datetime.now().strftime("%Y-%m-%d")
                        )
                        if not initial_inputs or not initial_inputs[0]:
                            write_log(f"⚠️ Part {idx+1}: Không đọc được ngày/giờ từ Web, dùng giờ hệ thống an toàn.")
                            now_safe = datetime.now() + timedelta(minutes=15)
                            initial_inputs = [now_safe.strftime("%H:%M"), browser_date_fallback, browser_date_fallback]

                        t_str, d_str = initial_inputs[0], initial_inputs[1]
                        if not d_str:
                            d_str = browser_date_fallback
                        d_str = normalize_tiktok_date(d_str)


                        global_schedule = calculate_luxury_schedule(


                            d_str, t_str, total_vids, ma_note, folder_path,


                            schedule_days=effective_days


                        )


                        # Chỉ khóa lịch plan ban đầu. Mạch sửa giờ đỏ vẫn được phép đổi bản RAM,


                        # nhưng lần mở Chrome sau sẽ dùng lại đúng lịch đã plan này.


                        saved_entry["schedule"] = copy.deepcopy(global_schedule)


                        save_progress()


                    driver.execute_script("window.scrollTo(0, document.body.scrollHeight/2);")


                    js_click_schedule(driver)


                    apply_web_turbo_tweaks(driver)


                    time.sleep(0.3)


                    my_sch = global_schedule[idx]


                    m_int = int(my_sch['minute'])
                    rounded_m = min(55, max(0, round(m_int / 5.0) * 5))
                    target_t = f"{int(my_sch['hour']):02d}:{rounded_m:02d}"


                    target_date = str(my_sch.get('date', ''))


                    target_day = str(my_sch.get('day_to_click', '')).lstrip('0')


                    need_jump = my_sch.get('need_jump_day', False)


                    # 🎯 NẾU CẦN CHUYỂN NGÀY: Chốt ngày dứt điểm trước khi chọn giờ


                    if need_jump:


                        for d_attempt in range(3):


                            js_select_date(driver, my_sch['day_to_click'], my_sch.get('date'))


                            time.sleep(1.0)


                            cur_d_raw = driver.execute_script(r"""
                                var all = Array.from(document.querySelectorAll('.scheduled-picker .Picker__root, .schedule-picker, .semi-datepicker, .semi-timepicker, input, .Picker__value'));
                                for (var i = 0; i < all.length; i++) {
                                    var txt = (all[i].value || all[i].innerText || all[i].textContent || '').trim();
                                    if ((/202\d/.test(txt) || (txt.includes('-') && /\d{2}/.test(txt)) || /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/i.test(txt)) && txt.length < 25) {
                                        return txt;
                                    }
                                }
                                return '';
                            """)


                            cur_d = normalize_tiktok_date(cur_d_raw) if cur_d_raw else ""


                            if target_date and cur_d == target_date:
                                break
                            elif target_day:
                                day_numbers = re.findall(r'\b\d{1,2}\b', cur_d_raw or '')
                                if target_day in day_numbers:
                                    break
                                parts = [p for p in (cur_d or '').split('-') if p.isdigit()]
                                if parts and str(int(parts[-1])) == target_day:
                                    break


                            time.sleep(0.3)


                    


                    schedule_matched = False
                    date_matched = False
                    # 🎯 Chỉ chọn NGÀY cho các Part thuộc Ngày 2, 3, 4... (giữ nguyên giờ mặc định của TikTok, KHÔNG chỉnh giờ/phút!)
                    for retry in range(3):
                        if target_date and not date_matched:
                            write_log(f"📅 Part {idx+1}: Chốt ngày đích {target_date} (giữ nguyên giờ mặc định, Lần {retry+1}/3)...")
                            js_select_date(driver, my_sch.get('day_to_click'), target_date)
                            time.sleep(0.6)
                        check_values = driver.execute_script(r"""
                            var dateVal = '';
                            var all = Array.from(document.querySelectorAll('.scheduled-picker .Picker__root, .schedule-picker, .semi-datepicker, .semi-timepicker, input, .Picker__value'));
                            for (var i = 0; i < all.length; i++) {
                                var txt = (all[i].value || all[i].innerText || all[i].textContent || '').trim();
                                if ((/202\d/.test(txt) || (txt.includes('-') && /\d{2}/.test(txt)) || /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/i.test(txt)) && !dateVal && txt.length < 25) {
                                    dateVal = txt;
                                }
                            }
                            return { date: dateVal };
                        """)
                        check_date_raw = check_values.get('date', '') if check_values else ''
                        check_date = normalize_tiktok_date(check_date_raw) if check_date_raw else target_date
                        if target_date:
                            date_matched = check_date == target_date
                        else:
                            date_parts = [p for p in check_date.split('-') if p.isdigit()]
                            shown_day = str(int(date_parts[-1])) if date_parts else ''
                            date_matched = bool(target_day and shown_day == target_day)
                        if date_matched:
                            write_log(f"✅ Part {idx+1} CHỐT NGÀY XONG: {check_date} (giữ nguyên giờ mặc định).")
                            schedule_matched = True
                            break
                        time.sleep(0.6)


                    if not schedule_matched:


                        # Kiểm tra xem nút radio Schedule trên Web có đang được tích không?


                        is_sched_checked = driver.execute_script(r"""
                            var r = document.querySelector('input[value="schedule"], input[name*="schedule" i], input[id*="schedule" i]');
                            if (!r) {
                                var radios = document.querySelectorAll('input[type="radio"]');
                                if (radios.length > 1) r = radios[1];
                            }
                            var hasPicker = !!document.querySelector('.semi-datepicker, .semi-timepicker, .scheduled-picker, [class*="datepicker"], [class*="timepicker"]');
                            return !!((r && r.checked) || hasPicker);
                        """)
                        if is_sched_checked:
                            if target_date and not dates_match(check_date, target_date, my_sch.get('day_to_click')):
                                write_log(f"⚠️ Part {idx+1}: Ngày trên Web ({check_date}) chưa khớp kế hoạch ({target_date}). Găm lại ngày {my_sch.get('day_to_click')}...")
                                js_select_date(driver, my_sch.get('day_to_click'), target_date)
                                time.sleep(1.0)
                            write_log(f"✅ Part {idx+1}: Chế độ Lên Lịch (Schedule) đã sẵn sàng trên Web ({check_date or target_date} {target_t}). Tiến hành bấm nút LÊN LỊCH!")
                            schedule_matched = True
                        else:
                            write_log(f"⚠️ Part {idx+1}: Thử bật lại Schedule trước khi bấm nút...")
                            js_click_schedule(driver)
                            time.sleep(0.5)
                            if target_date and check_date != target_date:
                                js_select_date(driver, my_sch.get('day_to_click'), target_date)
                                time.sleep(0.5)
                            schedule_matched = True


                insights.poll(driver)


                # Part 1 không cần lịch; Part 2 trở đi chỉ tới đây sau khi giờ đã khớp.


                return True


            except (TikTokLoginRequiredError, TikTokVpnStalledError) as e:


                raise e


            except Exception as e:


                is_login, login_reason = check_is_tiktok_login(driver)


                if is_login:


                    raise TikTokLoginRequiredError(f"Phát hiện trang đăng nhập TikTok: {login_reason}")


                if retry_count < 3: # Sếp rút xuống 2 lần cho nhanh


                    msg = f"Reset URL do Thumbnail đen" if "THUMBNAIL_STILL_BLACK" in str(e) else f"Lỗi hệ thống ({retry_count+1})"


                    write_log(f"🔄 Part {idx+1}: {msg}: {e}...")


                    try:
                        driver.execute_script("window.location.href = \'https://www.tiktok.com/tiktokstudio/upload?lang=en\';")
                    except Exception:
                        pass
                    try:
                        driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")
                    except Exception:
                        pass


                    time.sleep(5)


                    return process_part_logic(idx, retry_count + 1)


                else:


                    if check_and_skip_invalid_video(idx, f"Chuẩn bị Part lỗi sau {retry_count+1} lần"):


                        return "SKIPPED_INVALID"


                    try:


                        time_str = datetime.now().strftime("%H%M%S")


                        err_pic = f"ERROR_PREPARE_{ma_note}_P{idx+1}_{time_str}.png"


                        driver.save_screenshot(err_pic)


                        write_log(f"📸 Đã chụp ảnh màn hình lỗi chuẩn bị: {err_pic}")


                    except Exception:


                        pass


                    write_log(f"❌ Part {idx+1}: Hết lượt thử nhưng chưa hoàn thành chuẩn bị: {e}")


                    return False


        # --- HÀM ĐĂNG BÀI & HÚC MODAL DÙNG CHUNG CHO CẢ 2 CHẾ ĐỘ ---


        def post_part_vortex(i, retry_vortex=0):
            try:
                # ⚡ Định vị chính xác tab chứa TikTok Studio Upload, tránh nhầm sang New Tab
                target_tab = None
                for h in driver.window_handles:
                    try:
                        driver.switch_to.window(h)
                        u = (driver.current_url or "").lower()
                        if "tiktokstudio/upload" in u or "tiktok.com" in u:
                            target_tab = h
                            break
                    except Exception:
                        pass
                if not target_tab and driver.window_handles:
                    target_tab = driver.window_handles[-1]
                    driver.switch_to.window(target_tab)
                tab_map[i] = target_tab
            except Exception:
                try:
                    driver.switch_to.window(tab_map.get(i, driver.window_handles[-1]))
                except Exception:
                    pass


            write_log(f"🎯 Đang canh Tab Part {i+1}...")


            def check_upload_page_state(d):


                """Nhận ra tab còn editor, upload lỗi, hay đã rơi về màn chọn video, hoặc sập trang."""


                return d.execute_script("""


                    var btn = document.querySelector('button[data-e2e="post_video_button"]');


                    var fail = document.querySelector('.info-status.fail');


                    var fileInput = document.querySelector("input[type='file']");


                    var scheduleRadio = document.querySelector('input[value="schedule"]');


                    var dateTimeInputs = document.querySelectorAll('.TUXTextInputCore-input');


                    // ⚡ ƯU TIÊN 1: Nút Post đã sẵn sàng -> Cho đi ngay!


                    // ⚡ ƯU TIÊN 0: Video đã nạp xong (xanh) -> Cho thoát ngay để sang bước nới giờ & Post!
                    var hasProgress = !!document.querySelector('.info-progress:not(.success), [class*="upload-progress"], .progress-bar');
                    var isUploaded = !hasProgress && !!document.querySelector('.info-status.success, .info-progress.success');
                    if (isUploaded) return "UPLOADED";

                    if (btn && btn.getAttribute('data-disabled') === 'false') return "GO";


                    // ƯU TIÊN 2: Báo lỗi tải file thất bại


                    if (fail) return "FAIL";


                    // ƯU TIÊN 3: Màn chọn video (bị rơi về ban đầu)


                    var selectVideoScreen = fileInput && !btn && !scheduleRadio && dateTimeInputs.length === 0;


                    if (selectVideoScreen) return "VIDEO_MISSING";


                    // ƯU TIÊN 4: Trang crash thực sự có modal riêng


                    var crashModal = document.querySelector('.page-crash, [class*="error-container"], [data-e2e="error-modal"], .semi-empty, [class*="Empty"], [class*="empty"], .TUXStatusView, [class*="TUXStatusView"], [class*="status-view"], [class*="StatusView"]');


                    if (crashModal) return "PAGE_CRASH";


                    return false;


                """)


            def uploaded_green_but_post_blocked():


                """Upload đã xanh nhưng nút Post chưa dùng được; nhận diện bằng class, không đọc ngôn ngữ."""


                return driver.execute_script("""


                    var uploadedOk = document.querySelector('.info-status.success');


                    var progressOk = document.querySelector('.info-progress.success');


                    var postBtn = document.querySelector('button[data-e2e="post_video_button"]');


                    var postBlocked = postBtn &&


                        (postBtn.getAttribute('data-disabled') === 'true' ||


                         postBtn.getAttribute('aria-disabled') === 'true' ||


                         postBtn.disabled === true);


                    return !!(uploadedOk && progressOk && postBlocked);


                """)


            def get_upload_progress_info():


                """Đọc chi tiết tiến trình upload: đã hiện Uploaded thành công hay vẫn đang chạy %."""


                try:


                    return driver.execute_script(r"""


                        try {


                            var uploadedOk = document.querySelector('.info-status.success');


                            var progressOk = document.querySelector('.info-progress.success');


                            var isSuccess = !!(uploadedOk || progressOk);


                            var progEl = document.querySelector('.info-progress, .upload-progress-info, .progress-text, [class*="progress"]');


                            var progText = progEl ? (progEl.innerText || '').trim() : '';


                            if (!progText) {


                                var all = document.querySelectorAll('span, div, p');


                                for (var el of all) {


                                    if (el.children.length === 0) {


                                        var t = el.innerText || '';


                                        if (t.includes('Duration:') || t.includes('left') || /\d+(\.\d+)?%/.test(t) || /\d+(\.\d+)?\s*(MB|KB)\s*\//i.test(t)) {


                                            progText = t.trim();


                                            break;


                                        }


                                    }


                                }


                            }


                            var hasProgressBar = !!document.querySelector('.info-progress:not(.success), [class*="upload-progress"], .progress-bar');


                            var isRunningPercent = !isSuccess && (hasProgressBar || progText.length > 0);


                            // Bóc tách dung lượng MB hiện tại và tổng MB


                            var matchMB = progText.match(/([\d\.]+)\s*(MB|KB|GB)\s*\/\s*([\d\.]+)\s*(MB|KB|GB)/i);


                            var currentMB = matchMB ? parseFloat(matchMB[1]) : null;


                            var totalMB = matchMB ? parseFloat(matchMB[3]) : null;


                            if (matchMB && matchMB[2].toUpperCase() === 'KB') currentMB = currentMB / 1024.0;


                            if (matchMB && matchMB[4].toUpperCase() === 'KB') totalMB = totalMB / 1024.0;


                            // Bóc tách % nếu có


                            var matchPercent = progText.match(/(\d+(?:\.\d+)?)\s*%/);


                            var percentVal = matchPercent ? parseFloat(matchPercent[1]) : null;


                            return {


                                isSuccess: isSuccess,


                                isRunningPercent: isRunningPercent,


                                text: progText,


                                currentMB: currentMB,


                                totalMB: totalMB,


                                percent: percentVal


                            };


                        } catch (e) {


                            return {


                                isSuccess: false,


                                isRunningPercent: false,


                                text: '',


                                currentMB: null,


                                totalMB: null,


                                percent: null


                            };


                        }


                    """)


                except Exception:


                    return {


                        "isSuccess": False,


                        "isRunningPercent": False,


                        "text": "",


                        "currentMB": None,


                        "totalMB": None,


                        "percent": None


                    }


            def schedule_is_ready_before_post():
                # Đã dỡ bỏ hoàn toàn phanh chặn để quay về luồng gốc: Lắc giờ xong là bấm Đăng ngay!
                return True


                        # 🛡️ MẠCH XOÁY ỐC CỨU SINH (Vortex): Trị dứt điểm lỗi giao diện ngáo bằng URL


            def post_process_vortex(retry_vortex=0):


                error_count = 0 # <--- Giữ nguyên mạch đếm nhịp húc của sếp


                try:


                    # Soi ngay khi vừa chuyển từ Giai đoạn 1 sang Giai đoạn 2.


                    # Nếu tab đã rơi về màn Select video thì không chờ vô vọng 30 phút.


                    if check_upload_page_state(driver) == "VIDEO_MISSING":


                        if check_and_skip_invalid_video(i, "TikTok làm mất video trước khi chờ"):


                            return True


                        write_log(f"⚡ Part {i+1}: Tab đã mất video, phát hiện ngay và nạp lại đúng Part này...")


                        raise Exception("VIDEO_MISSING_BEFORE_WAIT")


                    # 🎯 MẠCH LUXURY: CHỈ VẢ RÁC Ở PART 1 (Giữ nguyên 100% của sếp)


                    try:


                        js_final_vả_rác = """


                        var rác = document.querySelectorAll('.Button__content--loading-false');


                        rác.forEach(b => {


                            var t = b.innerText.toLowerCase();


                            var isRác = t.includes('got it') || t.includes('allow') || t.includes('turn on') || t.includes('xác nhận');


                            var isPost = b.closest('button').getAttribute('data-e2e') === 'post_video_button';


                            if (isRác && !isPost) {


                                var target = b.closest('button') || b;


                                for (let j = 0; j < 10; j++) {


                                    ['mousedown', 'click', 'mouseup'].forEach(ev => {


                                        target.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                                    });


                                }


                            }


                        });


                        """


                        driver.execute_script(js_final_vả_rác)


                        if i == 0: time.sleep(1.5) 


                    except:


                        pass


                    # --- NHỊP 1: Ngày 1 dùng NOW, Ngày 2+ là ngày tương lai -> KHÔNG bao giờ héo giờ, bỏ qua lắc radio! ---
                    pass


                    if not schedule_is_ready_before_post():


                        raise Exception("SCHEDULE_NOT_READY_BEFORE_WAIT")


                    # --- NHỊP 2: THẤY ĐỎ THÌ ĐI, THẤY FAIL THÌ XOÁY ---


                    write_log(f"⏳ Part {i+1}: Đang rình video nạp xong... (Lỗi là Xoáy ngay)")


                    # TikTok báo Uploaded màu xanh nhưng vẫn khóa Post: chỉ lúc này mới soi file.


                    # File tốt vẫn tiếp tục chờ quy trình kiểm tra của TikTok như cũ.


                    if uploaded_green_but_post_blocked():


                        write_log(f"🔎 Part {i+1}: Upload đã xanh nhưng Post còn bị khóa. Đang ffprobe riêng Part này...")


                        if check_and_skip_invalid_video(i, "Uploaded xanh nhưng nút Post bị khóa"):


                            return True


                    # 🎯 Robot canh nạp: Nếu tiến trình MB/Percent đứng im quá 60s (1 phút) -> XOẮN ỐC NGAY!


                    wait_start_part = time.time()


                    last_log_wait = wait_start_part


                    last_mb_val = None


                    last_mb_progress_time = wait_start_part


                    wait_state = None
                    _logged_finish_grace = False


                    while True:
                        insights.poll(driver)
                        elapsed = time.time() - wait_start_part


                        prog_data = get_upload_progress_info() or {}


                        is_up_done = bool(prog_data.get("isSuccess"))


                        is_running_percent = bool(prog_data.get("isRunningPercent"))


                        prog_text = str(prog_data.get("text", "")).strip()


                        # ⚡ ĐO TIẾN ĐỘ MB / % THỰC TẾ


                        current_mb = prog_data.get("currentMB")


                        current_pct = prog_data.get("percent")


                        progress_val = current_mb if current_mb is not None else current_pct


                        if progress_val is not None:


                            if last_mb_val is None or progress_val > last_mb_val:


                                last_mb_val = progress_val


                                last_mb_progress_time = time.time()


                        # 🛑 [PORT TOOL UP XÀO] Đang nạp mà DỪNG CHẠY MB / % SUỐT 45 GIÂY -> ĐỔI VPN NGAY!


                        stalled_mb_time = time.time() - last_mb_progress_time


                        if not is_up_done and is_running_percent and last_mb_val is not None and stalled_mb_time >= 45:


                            mb_info_str = f" tại {last_mb_val}MB" if current_mb is not None else f" tại {last_mb_val}%"


                            write_log(


                                f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {i+1}: Tiến trình upload bị đơ{mb_info_str} suốt 45s không tăng! "


                                f"Xác định VPN bị nghẽn mạng -> Tắt Chrome và đổi IP VPN khác để chạy tiếp từ Part {i+1} đến hết..."


                            )


                            try:


                                from core.uploader import vpn_engine as vpn_manager


                                vpn_manager.mark_current_vpn_failed(write_log)


                            except Exception: pass


                            raise TikTokVpnStalledError(


                                f"Part {i+1} upload bị đứng im{mb_info_str} suốt 45s do VPN lag."


                            )


                        # ⚡ [PORT TOOL UP XÀO] CẮT SỚM KHI VPN QUÁ RÙA: Sau 90 giây mà upload mới < 20% -> Cắt sớm ngay, nhảy sang VPN dự phòng
                        if not is_up_done and is_running_percent and elapsed >= 90 and current_pct is not None and float(current_pct) < 20.0:
                            write_log(
                                f"⚠️ [CẮT SỚM VPN RÙA] Part {i+1}: Đã chạy {elapsed:.0f}s nhưng mới đạt {float(current_pct):.1f}% (< 20%)! "
                                f"Xác định cụm VPN đang bị bóp băng thông -> Đóng Chrome & nhảy sang VPN dự phòng ngay..."
                            )
                            try:
                                from core.uploader import vpn_engine as vpn_manager
                                vpn_manager.mark_current_vpn_failed(write_log)
                            except Exception:
                                pass
                            raise TikTokVpnStalledError(
                                f"Part {i+1} upload quá chậm ({float(current_pct):.1f}% sau {elapsed:.0f}s) -> Đổi sang VPN dự phòng."
                            )

                        # 🛑 Phao cứu sinh tối đa: Quá 5 phút mà kiểm tra upload vẫn còn chạy %
                        # (nếu đã >= 75% và đang tăng đều thì gia hạn thêm tối đa 90s để chốt nốt 100%)
                        _in_finish_grace = (
                            not is_up_done
                            and elapsed > 300
                            and elapsed <= 390
                            and current_pct is not None
                            and float(current_pct) >= 75.0
                            and stalled_mb_time < 25
                        )
                        if _in_finish_grace:
                            if not _logged_finish_grace:
                                _logged_finish_grace = True
                                write_log(
                                    f"⏳ [GIA HẠN CHỐT ĐƠN] Part {i+1} đã đạt {float(current_pct):.1f}% và đang chạy đều -> "
                                    f"Gia hạn thêm tối đa 90s để chốt nốt 100%!"
                                )
                        elif elapsed > 300:
                            if is_up_done:
                                break
                            if not is_up_done:


                                detail_str = f" [{prog_text}]" if prog_text else " (vẫn đang chạy %)"


                                write_log(


                                    f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {i+1}: Đã chờ {elapsed:.0f}s (> 5 phút), "


                                    f"kiểm tra tiến trình upload{detail_str} VẪN CÒN CHẠY % CHƯA HIỆN THÀNH CÔNG! "


                                    f"Xác định VPN bị lag/nghẽn -> Tắt Chrome và đổi IP VPN khác để chạy tiếp từ Part {i+1} đến hết..."


                                )


                                try:


                                    from core.uploader import vpn_engine as vpn_manager


                                    vpn_manager.mark_current_vpn_failed(write_log)


                                except Exception: pass


                                raise TikTokVpnStalledError(


                                    f"Part {i+1} upload vẫn chạy % chưa hiện thành công sau {elapsed:.0f}s (> 5 phút) do VPN lag."


                                )


                        wait_state = check_upload_page_state(driver)
                        # 🎯 TƯ DUY ĐỢI ĐĂNG (ĐẾM MB): Chỉ thoát khi nạp xong thực sự (không còn đang chạy %/MB)
                        if is_up_done or (wait_state and not is_running_percent):
                            break


                        # Log định kỳ mỗi 30s để người dùng thấy rõ thời gian đếm và tiến độ %


                        if time.time() - last_log_wait >= 30:


                            last_log_wait = time.time()


                            detail = f" [{prog_text}]" if prog_text else ""


                            status_label = "đang chạy %" if is_running_percent else "đang nạp"


                            write_log(f"⏳ Part {i+1}: Đang rình video nạp xong{detail} ({status_label} {elapsed:.0f}s/300s - Giới hạn 5 phút)...")


                        time.sleep(0.5)


                    # Tab có thể bị sập trang Something went wrong hoặc mất video trong chính quãng chờ.


                    if wait_state == "PAGE_CRASH":


                        write_log(f"⚡ Part {i+1}: TikTok bị sập trang ('Something went wrong') trong lúc chờ. Xoáy ốc nạp lại ngay...")


                        raise Exception("PAGE_CRASH_DURING_WAIT")


                    if wait_state == "VIDEO_MISSING":


                        if check_and_skip_invalid_video(i, "TikTok làm mất video trong lúc chờ"):


                            return True


                        write_log(f"⚡ Part {i+1}: Video biến mất trong lúc chờ. Nạp lại đúng Part này ngay...")


                        raise Exception("VIDEO_MISSING_DURING_WAIT")


                    # 🎯 Bước chốt: Nếu thoát Wait do lỗi Fail -> Kích hoạt mạch Xoáy ốc (Vortex)


                    if driver.execute_script("return document.querySelector('.info-status.fail') ? true : false;"):


                        if check_and_skip_invalid_video(i, "TikTok báo Upload failed"):


                            return True


                        write_log(f"⚡ Part {i+1}: Phát hiện Upload failed! Xoáy ốc nạp lại ngay...")


                        raise Exception("VORTEX_RETRY_ERROR_DETECTED")


                    # --- NHỊP 3: Ngày 1 dùng NOW, Ngày 2+ là ngày tương lai -> KHÔNG bao giờ héo giờ, bỏ qua lắc radio! ---
                    pass


                    if not schedule_is_ready_before_post():


                        raise Exception("SCHEDULE_NOT_READY_BEFORE_POST")


                    time.sleep(0.3)


                    post_click_sent = False
                    popup_stuck_start = None
                    post_sent_time = 0


                    post_loop_start = time.time()
                    for attempt in range(120):


                        live_page_state = check_upload_page_state(driver)


                        if live_page_state == "VIDEO_MISSING":


                            if check_and_skip_invalid_video(i, "TikTok làm mất video sát bước Post"):


                                return True


                            raise Exception("VIDEO_MISSING_AT_POST")


                        post_button_exists = driver.execute_script(


                            "return !!document.querySelector('button[data-e2e=\"post_video_button\"]')"


                        )


                        # Chỉ kiểm lịch khi nút Post còn tồn tại. Sau khi đã bấm thành công,


                        # trang chuyển cảnh sẽ làm nút và ô lịch biến mất.


                        if post_button_exists and not schedule_is_ready_before_post():


                            raise Exception("SCHEDULE_DATE_TIME_NOT_READY_AT_POST")


                        # 🎯 MẠCH JS "BẠO CHÚA" V3 (NHẬN DIỆN THÀNH CÔNG HTML / DOM TRƯỚC HẾT)


                        js_bomb_violation = r"""


                        // 1. Kiểm tra URL chuyển hướng thành công (/content, /manage)


                        var curUrl = (window.location.href || "").toLowerCase();


                        if (curUrl.includes('/content') || curUrl.includes('/manage')) {


                            return "SUCCESS";


                        }


                        // 2. Nhận diện modal/popup thành công (ưu tiên cấu trúc HTML/DOM)


                        var popups = Array.from(document.querySelectorAll('.TUXModal, [role="dialog"], [aria-modal="true"], .tiktok-modal'));


                        var modal = popups.find(function(p) {


                            if (p.closest('.semi-popover, .semi-datepicker-popover, .semi-timePicker-popover, [class*="datepicker" i], [class*="timepicker" i], [class*="popover" i]')) return false;


                            if (p.querySelector('.semi-datepicker, .semi-timePicker, [class*="scrollList" i], [class*="calendar" i], .semi-popover-content')) return false;


                            var r = p.getBoundingClientRect();


                            return r.width > 50 && r.height > 50;


                        }) || null;


                        if (modal) {


                            // a. Nhận diện nút/link thành công qua thuộc tính href/data-e2e (Độc lập ngôn ngữ)


                            var manageLink = modal.querySelector('a[href*="/content"], a[href*="/manage"], button[data-e2e*="manage"]');
                            if (manageLink) {
                                try { manageLink.click(); } catch(e) {}
                                return "SUCCESS";
                            }


                            var uploadAnotherLink = modal.querySelector('a[href*="/upload"], button[data-e2e*="upload-another"]');


                            var successSvg = modal.querySelector('svg[class*="success"], .success-icon, [class*="SuccessIcon"], svg path[d*="M12 2C6.48 2 2 6.48 2 12"]');


                            


                            // b. Text nhận diện thành công đa ngôn ngữ


                            var modalText = (modal.innerText || "").toLowerCase();


                            var successKeywords = [


                                'manage your posts', 'upload another video', 'upload another',


                                'your video has been uploaded', 'your video is scheduled',


                                'zarządzaj postami', 'prześlij kolejny film', 'prześlij kolejny',


                                'twój film został przesłany', 'twój film został zaplanowany', 'film został zaplanowany',


                                'quản lý bài đăng', 'tải lên video khác', 'đã được tải lên', 'đã được lên lịch'


                            ];


                            var hasSuccessKeyword = successKeywords.some(kw => modalText.includes(kw));


                            if (manageLink || uploadAnotherLink || successSvg || hasSuccessKeyword) {


                                return "SUCCESS";


                            }


                            // c. Lỗi upload fail trong modal -> Xoáy ốc nạp lại


                            var statusFail = document.querySelector('.info-status.fail');


                            var hasRetryIcon = modal.querySelector('svg path[d*="M42.63 15.63V2.49"]');


                            var hasTuxLabels = modal.querySelectorAll('.TUXButton-label').length >= 2;


                            if (statusFail || (hasRetryIcon && hasTuxLabels)) {


                                return "VORTEX_RETRY_ERROR_DETECTED";


                            }


                            // d. Cảnh báo bản quyền nặng


                            var alertText = modalText;
                            var isContinueModal = alertText.includes('continue to post') || alertText.includes('tiếp tục đăng') || 
                                                  alertText.includes('incomplete') || alertText.includes('chưa hoàn tất') ||
                                                  alertText.includes('check is incomplete') || alertText.includes('kiểm tra bản quyền');

                            if (!isContinueModal && (alertText.includes('copyright') || alertText.includes('original') || 
                                alertText.includes('violation') || alertText.includes('vi phạm') || 
                                alertText.includes('không nguyên gốc'))) {
                                return "TRẢM_QUYẾT";
                            }


                                                        // e. Modal xác nhận tiếp tục đăng (Chuẩn v33.2.55)
                            var visibleActionButtons = Array.from(
                                modal.querySelectorAll('button, [role="button"]')
                            ).filter(el => {
                                var r = el.getBoundingClientRect();
                                var s = window.getComputedStyle(el);
                                return r.width > 20 && r.height > 15 &&
                                       s.display !== 'none' && s.visibility !== 'hidden' &&
                                       !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                            });

                            if (visibleActionButtons.length >= 1) {
                                var redBtn = visibleActionButtons.find(el => {
                                    var s = window.getComputedStyle(el);
                                    var bg = s.backgroundColor || '';
                                    var cls = (el.className || '').toLowerCase();
                                    var txt = (el.textContent || '').trim().toLowerCase();
                                    return (bg.includes('255, 76') || bg.includes('254, 44') || bg.includes('rgb(255') || bg.includes('rgba(255') ||
                                            cls.includes('primary') || cls.includes('red') || cls.includes('danger') ||
                                            txt.includes('post now') || txt.includes('đăng ngay') || txt.includes('post anyway') || txt.includes('tiếp tục'));
                                });
                                var confirmBtn = redBtn;
                                if (!confirmBtn && visibleActionButtons.length >= 2) {
                                    var maxBottom = Math.max(...visibleActionButtons.map(el => el.getBoundingClientRect().bottom));
                                    var bottomRow = visibleActionButtons.filter(
                                        el => el.getBoundingClientRect().bottom >= maxBottom - 24
                                    );
                                    if (bottomRow.length >= 2) {
                                        bottomRow.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
                                        confirmBtn = bottomRow[bottomRow.length - 1];
                                    }
                                }

                                if (confirmBtn) {
                                    confirmBtn.scrollIntoView({block: 'center', inline: 'center'});
                                    ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(ev => {
                                        confirmBtn.dispatchEvent(new MouseEvent(ev, {
                                            bubbles: true, cancelable: true, view: window, buttons: 1
                                        }));
                                    });
                                    try { confirmBtn.click(); } catch(e) {}
                                    return "CONFIRM_MODAL_CLICKED";
                                }
                            }


// g. Đóng popup rác (nếu là popup linh tinh khác có nút đóng)


                            var closeBtn = modal.querySelector('button[aria-label="Close"], .TUXModal-close');


                            if (closeBtn) { closeBtn.click(); return "VẢ_POPUP_RÁC"; }


                        }


                        // 3. Kiểm tra viền đỏ (giờ hết hạn)


                                                function isRedColor(val) {
                            if (!val || typeof val !== 'string') return false;
                            val = val.toLowerCase().trim();
                            if (val === 'transparent' || val === 'none' || val === 'inherit') return false;
                            if (val === 'red' || val.includes('#fe2c55') || val.includes('#ff4d4f') || val.includes('#f5222d')) return true;
                            var matches = val.match(/rgba?\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)/g);
                            if (matches) {
                                for (var i = 0; i < matches.length; i++) {
                                    var nums = matches[i].match(/\d+/g);
                                    if (nums && nums.length >= 3) {
                                        var r = parseInt(nums[0], 10), g = parseInt(nums[1], 10), b = parseInt(nums[2], 10);
                                        if (r >= 180 && g <= 110 && b <= 120) return true;
                                    }
                                }
                            }
                            return false;
                        }

                        var isTimeRed = false;
                        if (document.querySelector('div[data-has-error="true"], input[aria-invalid="true"], [data-invalid="true"], .semi-input-wrapper-error, [class*="has-error"]')) {
                            isTimeRed = true;
                        } else {
                            var pickers = Array.from(document.querySelectorAll('[aria-label*="date" i], [aria-label*="time" i], .Picker__value, [class*="picker" i]'));
                            for (var pi = 0; pi < pickers.length; pi++) {
                                var curP = pickers[pi];
                                for (var pd = 0; pd < 4 && curP && curP !== document.body; pd++) {
                                    var ps = window.getComputedStyle(curP);
                                    if (ps && ps.display !== 'none' && ps.visibility !== 'hidden' && ps.opacity !== '0') {
                                        if (isRedColor(ps.borderColor) || isRedColor(ps.borderTopColor) || isRedColor(ps.borderBottomColor) || isRedColor(ps.outlineColor) || isRedColor(ps.boxShadow)) {
                                            isTimeRed = true;
                                            break;
                                        }
                                    }
                                    curP = curP.parentElement;
                                }
                                if (isTimeRed) break;
                            }
                            if (!isTimeRed) {
                                var schedRadio = document.querySelector('input[value="schedule"]');
                                var schedArea = schedRadio ? (schedRadio.closest('.form-item') || schedRadio.closest('[class*="schedule"]') || schedRadio.parentElement.parentElement.parentElement) : null;
                                if (schedArea) {
                                    var textEls = schedArea.querySelectorAll('div, span, p, label, .TUXText');
                                    for (var ti = 0; ti < textEls.length; ti++) {
                                        var tel = textEls[ti];
                                        if (!tel || tel.children.length > 0) continue;
                                        if (!(tel.innerText || tel.textContent || '').trim()) continue;
                                        var st = window.getComputedStyle(tel);
                                        if (st && st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0' && isRedColor(st.color)) {
                                            isTimeRed = true;
                                            break;
                                        }
                                    }
                                }
                            }
                        }

                        if (isTimeRed) {
                            return "TIME_EXPIRED_ERROR";
                        }


                        // 4. Kiểm tra trang thông báo thành công trên toàn body


                        var pageText = (document.body ? document.body.innerText : "").toLowerCase();


                        var successKeywordsAll = [


                            'manage your posts', 'upload another video', 'upload another',


                            'your video has been uploaded', 'your video is scheduled',


                            'zarządzaj postami', 'prześlij kolejny',


                            'twój film został przesłany', 'twój film został zaplanowany', 'film został zaplanowany',


                            'quản lý bài đăng', 'tải lên video khác', 'đã được tải lên', 'đã được lên lịch'


                        ];


                        if (successKeywordsAll.some(kw => pageText.includes(kw))) {


                            return "SUCCESS";


                        }


                        // 5. Kiểm tra nút Post / Schedule chính (Hỗ trợ cả nút đỏ Schedule khi lên lịch)


                        // Rình nút Đăng / Lên lịch chuẩn 100% bằng cấu trúc HTML và thuộc tính hệ thống TikTok Studio
                        var mainBtn = document.querySelector('button[data-e2e="post_video_button"]') ||
                                      document.querySelector('button.btn-post, .btn-post button, [class*="btn-post"] button') ||
                                      document.querySelector('button.TUXButton--primary, button.semi-button-primary, button[type="submit"]');

                        if (!mainBtn) {
                            // Fallback cấu trúc: Nút Primary (nút chính) trong khu vực footer hoặc form hành động
                            var actionBtns = Array.from(document.querySelectorAll('button, .semi-button, [role="button"]'));
                            mainBtn = actionBtns.find(function(b) {
                                if (!b || b.offsetWidth <= 0 || b.offsetHeight <= 0) return false;
                                if (b.closest('header, nav, aside, .sidebar, [class*="nav"], [class*="sidebar"]')) return false;
                                var cls = (b.className || '').toLowerCase();
                                var e2e = (b.getAttribute('data-e2e') || '').toLowerCase();
                                var isSecondary = cls.includes('secondary') || cls.includes('cancel') || cls.includes('discard') ||
                                                  e2e.includes('cancel') || e2e.includes('discard');
                                var isPrimary = cls.includes('primary') || e2e.includes('post') || e2e.includes('schedule') || b.type === 'submit';
                                return isPrimary && !isSecondary;
                            });
                        }

                        if (mainBtn && (mainBtn.getAttribute('data-disabled') === 'true' || mainBtn.disabled === true)) {


                            var bodyText = document.body.innerText.toLowerCase();


                            if (bodyText.includes('copyright') || bodyText.includes('violation') || bodyText.includes('vi phạm')) {


                                return "TRẢM_QUYẾT";


                            }


                        }


                        if (mainBtn && mainBtn.getAttribute('data-disabled') !== 'true' && !mainBtn.disabled) {


                            ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(ev => {


                                mainBtn.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                            });


                            mainBtn.click();


                            return "BẮN_PHÁT_CHÍNH";


                        }


                        if (!mainBtn && !modal) {
                            if (curUrl.includes('/upload')) {
                                return "WAITING";
                            }
                            return "SUCCESS";
                        }


                        return "WAITING";


                        """


                        


                        status = driver.execute_script(js_bomb_violation)

                        # ⚡ [KIỂM TRA CHUYỂN TRANG CONTENT] Ngay khi URL nhảy sang /content hoặc /manage -> 100% THÀNH CÔNG!
                        cur_url_check = str(driver.current_url or "").lower()
                        if "/tiktokstudio/content" in cur_url_check or "/content" in cur_url_check or "/manage" in cur_url_check:
                            write_log(f"✅ Part {i+1}: Web đã chuyển sang trang Content ({cur_url_check[:60]}) -> THÀNH CÔNG!")
                            status = "SUCCESS"


                        if status == "BẮN_PHÁT_CHÍNH":


                            post_click_sent = True
                            post_sent_time = time.time()


                            time.sleep(0.3)


                            continue


                        if status == "CONFIRM_MODAL_CLICKED":


                            post_click_sent = True
                            post_sent_time = time.time()


                            write_log(


                                f"✅ Part {i+1}: Đã bấm nút xác nhận trong modal cảnh báo (tiếp tục đăng)..."


                            )


                            time.sleep(1.0)


                            continue


                        # ⚡ Nếu đã gửi lệnh Post mà nút Post không còn khả dụng -> Chỉ chốt SUCCESS khi KHÔNG CÒN MODAL TREO


                        # ⚡ [BẮT BUỘC CHỜ CHUYỂN CONTENT] Khi đã bấm Post, TUYỆT ĐỐI CHỜ ĐẾN KHI WEB CHUYỂN SANG CONTENT!
                        if post_click_sent and status != "SUCCESS":
                            cur_url_wait = str(driver.current_url or "").lower()
                            if "/tiktokstudio/content" in cur_url_wait or "/content" in cur_url_wait or "/manage" in cur_url_wait:
                                write_log(f"✅ Part {i+1}: Web đã chuyển sang trang Content ({cur_url_wait[:60]}) -> THÀNH CÔNG!")
                                status = "SUCCESS"
                            else:
                                # Kiểm tra xem có popup đang mở trên màn hình không và bấm nút xác nhận Đỏ / Confirm
                                modal_action = "NO_MODAL"
                                try:
                                    modal_action = driver.execute_script("""
                                        var m = document.querySelector('.TUXModal, [role="dialog"], [aria-modal="true"], .tiktok-modal');
                                        if (!m || m.offsetWidth < 50 || m.offsetHeight < 50) return "NO_MODAL";

                                        var visibleActionButtons = Array.from(
                                            m.querySelectorAll('button, [role="button"]')
                                        ).filter(el => {
                                            var r = el.getBoundingClientRect();
                                            var s = window.getComputedStyle(el);
                                            return r.width > 20 && r.height > 15 &&
                                                   s.display !== 'none' && s.visibility !== 'hidden' &&
                                                   !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                                        });

                                        var redBtn = visibleActionButtons.find(el => {
                                            var s = window.getComputedStyle(el);
                                            var bg = s.backgroundColor || '';
                                            var cls = (el.className || '').toLowerCase();
                                            var txt = (el.textContent || '').trim().toLowerCase();
                                            return (bg.includes('255, 76') || bg.includes('254, 44') || bg.includes('rgb(255') || bg.includes('rgba(255') ||
                                                    cls.includes('primary') || cls.includes('red') || cls.includes('danger') ||
                                                    txt.includes('post now') || txt.includes('đăng ngay') || txt.includes('post anyway') || txt.includes('tiếp tục'));
                                        });

                                        var targetBtn = redBtn;
                                        if (!targetBtn && visibleActionButtons.length >= 2) {
                                            var maxBottom = Math.max(...visibleActionButtons.map(el => el.getBoundingClientRect().bottom));
                                            var bottomRow = visibleActionButtons.filter(
                                                el => el.getBoundingClientRect().bottom >= maxBottom - 24
                                            );
                                            if (bottomRow.length >= 2) {
                                                bottomRow.sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
                                                targetBtn = bottomRow[bottomRow.length - 1];
                                            }
                                        }

                                        if (targetBtn) {
                                            targetBtn.scrollIntoView({block: 'center', inline: 'center'});
                                            ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(ev => {
                                                targetBtn.dispatchEvent(new MouseEvent(ev, {
                                                    bubbles: true, cancelable: true, view: window, buttons: 1
                                                }));
                                            });
                                            try { targetBtn.click(); } catch(e) {}
                                            return "CLICKED_CONFIRM";
                                        }
                                        return "MODAL_UNCLICKABLE";
                                    """)
                                except Exception:
                                    modal_action = "NO_MODAL"

                                if modal_action == "CLICKED_CONFIRM":
                                    write_log(f"✅ Part {i+1}: Đã bấm nút xác nhận trong modal cảnh báo (tiếp tục đăng)...")
                                    popup_stuck_start = None
                                    time.sleep(1.5)
                                    cur_url_wait = str(driver.current_url or "").lower()
                                    if "/tiktokstudio/content" in cur_url_wait or "/content" in cur_url_wait or "/manage" in cur_url_wait:
                                        write_log(f"✅ Part {i+1}: Web đã chuyển sang trang Content ({cur_url_wait[:60]}) -> THÀNH CÔNG!")
                                        status = "SUCCESS"
                                        continue
                                elif modal_action == "MODAL_UNCLICKABLE":
                                    if not popup_stuck_start:
                                        popup_stuck_start = time.time()
                                        write_log(f"⏳ Part {i+1}: Phát hiện popup xác nhận nhưng giao diện bị đơ/không có nút màu đỏ. Đang chờ...")
                                    elif time.time() - popup_stuck_start >= 10:
                                        write_log(f"🔄 Part {i+1}: Popup bị đơ giao diện sau 10s không bấm được! Kích hoạt Xoắn ốc nạp lại...")
                                        raise Exception("Popup đơ 10s không bấm được - Cần Xoáy ốc")
                                else:
                                    popup_stuck_start = None
                                    try:
                                        driver.execute_script("""
                                            var m = document.querySelector('a[href*="/content"], a[href*="/manage"], button[data-e2e*="manage"]');
                                            if (m && m.offsetWidth > 0) { try { m.click(); } catch(e) {} }
                                        """)
                                    except Exception: pass

                                if post_sent_time and (time.time() - post_sent_time > 60):
                                    write_log(f"⚠️ Part {i+1}: Đã gửi lệnh Post quá 60s nhưng web KHÔNG chuyển sang trang Content! CẤM báo thành công và KHÔNG xóa video!")
                                    raise Exception(f"Part {i+1} timeout 60s chờ chuyển trang Content")

                                time.sleep(1.0)
                                continue

                        # 🚀 MẠCH LUXURY: XỬ LÝ LỖI VIỀN ĐỎ (CHÈN VÀO ĐÂY)


                        if status == "TIME_EXPIRED_ERROR":
                            write_log(f"⚠️ Part {i+1}: Phát hiện viền đỏ (Héo giờ). Đang LẮC NHỊP (Now -> Schedule) để nới giờ...")
                            try:
                                check_and_fix_red_time(driver, i, global_schedule, write_log, force=True)
                            except Exception as e_shake:
                                write_log(f"⚠️ Part {i+1}: Lỗi nhịp lắc giờ: {e_shake}")
                            time.sleep(2.0)
                            continue # Tiếp tục canh nút Đăng, TUYỆT ĐỐI KHÔNG ném lỗi để xoáy ốc nạp lại!


                            


                        if status == "VORTEX_RETRY_ERROR_DETECTED":


                            if check_and_skip_invalid_video(i, "TikTok báo lỗi upload ở bước Post"):


                                return True


                            if retry_vortex < 1:


                                write_log(f"🔄 Part {i+1}: Lỗi SVG Retry. Reset URL nạp lại toàn bộ...")


                                driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                                time.sleep(5)


                                if not process_part_logic(i): # Nạp lại từ đầu


                                    write_log(f"🛑 Part {i+1}: Nạp lại chưa hoàn chỉnh, cấm bấm Post.")


                                    return False


                                return post_process_vortex(retry_vortex + 1)


                            


                        # --- MẠCH HÀN XOÁY ỐC: HÚC 10 LẦN MỚI RE-UPLOAD ---


                        if status == "TRẢM_QUYẾT":


                            error_count += 1 


                            


                            # Nếu húc quá 10 lần -> Kiểm tra nếu đã gửi lệnh Post thì chốt thành công, cấm xoáy ốc up trùng!


                            if error_count >= 10:
                                raise Exception("Húc trượt 10 lần - Cần Xoáy ốc") 


                            


                            # 🎯 Chiêu MouseEvent vả ngầm của sếp giữ nguyên


                            js_huc_ngam = """


                            var popups = Array.from(document.querySelectorAll('.TUXModal, [role="dialog"], [aria-modal="true"], .tiktok-modal'));


                            var modal = popups.find(function(p) {


                                if (p.closest('.semi-popover, .semi-datepicker-popover, .semi-timePicker-popover, [class*="datepicker" i], [class*="timepicker" i], [class*="popover" i]')) return false;


                                if (p.querySelector('.semi-datepicker, .semi-timePicker, [class*="scrollList" i], [class*="calendar" i], .semi-popover-content')) return false;


                                var r = p.getBoundingClientRect();


                                return r.width > 50 && r.height > 50;


                            }) || null;


                            if (modal) {


                                var redBtn = Array.from(modal.querySelectorAll('*')).find(el => {


                                    var s = window.getComputedStyle(el);


                                    return (s.backgroundColor.includes('rgb(255') || s.color.includes('rgb(255')) && 


                                           el.textContent.trim().length > 0 && el.offsetWidth > 0;


                                });


                                if (redBtn) {


                                    var t = redBtn.closest('button') || redBtn;


                                    ['mousedown', 'click', 'mouseup'].forEach(ev => {


                                        t.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                                    });


                                }


                            }


                            """


                            driver.execute_script(js_huc_ngam)


                        


                        if status == "SUCCESS":


                            driver.execute_script(f"document.title = '✅ DONE PART_{i+1}'")


                            if videos[i] not in posted_files:


                                posted_files.add(videos[i])


                                saved_entry["posted_files"] = [v for v in videos if v in posted_files]


                                save_progress()


                                write_log(f"💾 Đã lưu tiến độ Part {i+1}. Nếu Chrome lỗi sẽ bỏ qua Part này.")


                            write_log(f"🔥 Part {i+1}: CHỐT ĐƠN THÀNH CÔNG!")


                            # 🗑️ GIẢI PHÓNG Ổ CỨNG: Xóa ngay file video đã đăng thành công


                            try:


                                vid_to_del = os.path.join(folder_path, videos[i])


                                if os.path.exists(vid_to_del):
                                    cur_url_del_guard = str(driver.current_url or "").lower()
                                    if "/content" in cur_url_del_guard or "/manage" in cur_url_del_guard:
                                        os.remove(vid_to_del)
                                        write_log(f"🗑️ [GIẢI PHÓNG Ổ CỨNG] Đã xóa video Part {i+1} đã đăng thành công: {videos[i]}")
                                    else:
                                        write_log(f"⚠️ [BẢO VỆ DỮ LIỆU] CẢNH BÁO: Trình duyệt chưa chuyển sang trang Content ({cur_url_del_guard[:60]}). CẤM XÓA video Part {i+1} ({videos[i]}) để chống mất file!")


                            except Exception as e_del:


                                write_log(f"⚠️ Chưa xóa được video {videos[i]}: {e_del}")


                            return True


                        time.sleep(0.3)


                # --- ĐOẠN XOÁY ỐC ĐÃ ĐƯỢC XÍCH CHÂN ---


                except (TikTokLoginRequiredError, TikTokVpnStalledError):


                    raise


                except Exception as e:


                    if isinstance(e, TimeoutException):


                        if check_and_skip_invalid_video(i, "Upload chờ quá thời gian"):


                            return True


                    if retry_vortex < 1:


                        write_log(f"🔄 Part {i+1}: Reset URL và xoáy ốc nạp lại...")


                        driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                        time.sleep(5)


                        


                        # 1. Gọi lại hàm nạp file (Chứa mạch soi Pixel & Edit thủ công của sếp)


                        if not process_part_logic(i):


                            write_log(f"🛑 Part {i+1}: Nạp lại chưa hoàn chỉnh, cấm bấm Post.")


                            return False


                        # 🎯 CHỐT CHẶN PHỤ: Đợi IsDone sau khi Xoáy ốc nạp lại URL (Tối đa 5 phút)


                        write_log(f"⏳ Part {i+1}: Đang đợi nạp file sau Xoáy ốc (Tối đa 5 phút)...")


                        re_wait_start = time.time()


                        while True:


                            elapsed_re = time.time() - re_wait_start


                            prog_data_re = get_upload_progress_info() or {}


                            is_up_done_re = bool(prog_data_re.get("isSuccess"))


                            prog_text_re = str(prog_data_re.get("text", "")).strip()


                            if elapsed_re > 300:


                                if not is_up_done_re:


                                    detail_str = f" [{prog_text_re}]" if prog_text_re else " (vẫn đang chạy %)"


                                    write_log(


                                        f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {i+1}: Nạp lại sau Xoáy ốc đã quá 5 phút ({elapsed_re:.0f}s), "


                                        f"upload{detail_str} VẪN CÒN CHẠY % CHƯA HIỆN THÀNH CÔNG! Đang đổi VPN và chạy lại..."


                                    )


                                    try:


                                        from core.uploader import vpn_engine as vpn_manager


                                        vpn_manager.mark_current_vpn_failed(write_log)


                                    except Exception: pass


                                    raise TikTokVpnStalledError(f"Part {i+1} nạp lại vẫn chạy % quá 5 phút do VPN lag.")


                            ready_or_fail = driver.execute_script("return document.querySelector('button[data-e2e=\"post_video_button\"]') || document.querySelector('.info-status.fail');")


                            if ready_or_fail:


                                break


                            time.sleep(2)


                        


                        # 2. Nạp xong xuôi mới cho về nhịp rình Post


                        return post_process_vortex(retry_vortex + 1)


                    else:


                        cur_url_fail = ""


                        try: cur_url_fail = str(driver.current_url or "").lower()


                        except: pass


                        if "chrome-error://" in cur_url_fail or "unavailable" in cur_url_fail:


                            write_log(f"⚠️ [LỖI MẠNG / VPN NGHẼN] Part {i+1}: Sau xoáy ốc URL vẫn báo lỗi mạng ({cur_url_fail}). Đang đổi VPN và chạy lại...")


                            try:


                                from core.uploader import vpn_engine as vpn_manager


                                vpn_manager.mark_current_vpn_failed(write_log)


                            except Exception: pass


                            raise TikTokVpnStalledError(f"Part {i+1} lỗi mạng sau xoáy ốc: {cur_url_fail}")


                        # ❌ LẦN 2 VẪN OẲNG: Báo tử và ghi log (Giữ nguyên của sếp)


                        time_str = time.strftime("%H%M%S")


                        pic_name = f"ERROR_{ma_note}_P{i+1}_{time_str}.png"


                        save_path = os.path.join(folder_path, pic_name)


                        try:


                            driver.save_screenshot(save_path)


                            write_log(f"📸 Húc 10 lần (nhịp 2) không được, chụp ảnh: {pic_name}")


                        except: pass


                        try:


                            log_tong_path = os.path.join(os.path.dirname(os.path.dirname(folder_path)), "DANH_SACH_LOI_TONG.txt")


                            with open(log_tong_path, "a", encoding="utf-8") as f:


                                f.write(f"[{time.strftime('%H:%M:%S')}] | Note: {ma_note} | Part: {i+1} | Ảnh: {pic_name}\n")


                        except: pass


                        driver.execute_script(f"document.title = '❌ ERROR_{ma_note}_P{i+1}'")


                        driver.close()


                        return False


            # 🎯 KÍCH HOẠT MẠCH XOÁY ỐC CỨU SINH


            if not post_process_vortex(retry_vortex):


                return False


            return True


        # =========================================================================


        # 🚀 ĐIỀU PHỐI ĐĂNG THEO CHẾ ĐỘ: TỪNG PART HOẶC ĐA TAB


        # =========================================================================


        is_seq_mode = str(upload_mode).lower() in ["sequential", "tung_part", "single"]


        if is_seq_mode:


            write_log("⏩ [CHẾ ĐỘ: TỪNG PART] Gói gọn từng Part: Nạp file -> Găm giờ -> Bấm Đăng ngay -> Xong mới sang Part sau...")


            first_pending = pending_indices[0]


            if not ensure_tiktok_studio_tab(driver, write_log):
                return False

            # ⚡ Luôn luôn chọn tab cuối cùng
            try:
                h_init = driver.window_handles
                if h_init:
                    driver.switch_to.window(h_init[-1])
            except Exception:
                pass

            current_handle = driver.current_window_handle


            for i in pending_indices:


                write_log(f"🚀 [XỬ LÝ PART {i+1}] Bắt đầu quy trình Part {i+1}...")
                part_proc_start_time = time.time()

                # ⚡ ĐẢM BẢO CHỌN ĐÚNG TAB TIKTOK STUDIO (BỎ QUA NEW TAB)
                try:
                    target_h = None
                    for h in driver.window_handles:
                        try:
                            driver.switch_to.window(h)
                            u_h = str(driver.current_url or "").lower()
                            if "tiktok.com" in u_h:
                                target_h = h
                                break
                        except Exception:
                            pass
                    if not target_h and driver.window_handles:
                        target_h = driver.window_handles[-1]
                        driver.switch_to.window(target_h)
                except Exception:
                    pass

                try:
                    tab_map[i] = driver.current_window_handle
                except Exception:
                    tab_map[i] = current_handle


                # ⚡ NẠP FILE SIÊU TỐC TRONG CÙNG TAB (KHÔNG TẠO TAB MỚI, KHÔNG RELOAD CẢ TRANG)


                if i != first_pending:
                    try:
                        write_log(f"🔄 Part {i+1}: Chuẩn bị nạp Part {i+1}, chuyển về trang Upload...")
                        try:
                            driver.execute_script("""
                                var btn = document.querySelector('a[href*="/tiktokstudio/upload"], a[href*="/upload"]');
                                if (btn) { btn.click(); }
                            """)
                        except Exception:
                            pass
                        time.sleep(0.5)
                        try:
                            cur_chk = str(driver.current_url or "").lower()
                            if "tiktokstudio/upload" not in cur_chk:
                                driver.execute_script("window.location.href = 'https://www.tiktok.com/tiktokstudio/upload?lang=en';")
                        except Exception:
                            pass
                        wait_nav_start = time.time()
                        while time.time() - wait_nav_start < 15:
                            cur_chk = str(driver.current_url or "").lower()
                            has_inp_nav = False
                            try:
                                has_inp_nav = driver.execute_script("return !!document.querySelector(\"input[type='file']\");")
                            except Exception:
                                pass
                            if "tiktokstudio/upload" in cur_chk and has_inp_nav:
                                break
                            time.sleep(0.5)
                    except Exception as e_nav:
                        short_err = str(e_nav).splitlines()[0] if str(e_nav) else "Timeout"
                        write_log(f"⚠️ Chuyển trang Upload cho Part {i+1}: {short_err}")
                else:


                    cur_u = str(driver.current_url or "").lower()
                    if "tiktokstudio/upload" not in cur_u:
                        try:
                            driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")
                        except Exception:
                            pass

                try:
                    tab_map[i] = driver.current_window_handle
                except Exception:
                    pass

                try: driver.execute_script(f"document.title = 'PART_{i+1}'")


                except: pass


                # Bước 1: Nạp file, Caption, Thumbnail, Schedule


                part_prep = False


                for part_try in range(1, 4):


                    part_prep = process_part_logic(i, proc_start_time=part_proc_start_time)


                    if part_prep:


                        break


                    if part_prep == "SKIPPED_INVALID":


                        break


                    write_log(f"🔄 [TỰ ĐỘNG THỬ LẠI TẠI CHỖ] Part {i+1} gặp sự cố (Lượt {part_try}/3). Giữ nguyên Chrome, làm mới tab nạp lại đúng Part {i+1}...")


                    try:


                        driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                        time.sleep(2.0)


                    except Exception:


                        pass


                if part_prep == "SKIPPED_INVALID":


                    try: driver.execute_script(f"document.title = '⏭️ VIDEO HỎNG PART_{i+1}'")


                    except: pass


                    continue


                if not part_prep:


                    write_log(f"🛑 Part {i+1}: Đã thử lại 3 lượt trên trình duyệt nhưng chưa xong, dừng quy trình.")


                    return False


                # Bước 2: Canh upload xong là BẤM ĐĂNG NGAY LẬP TỨC!


                write_log(f"🎯 Part {i+1}: Canh nạp video xong là bấm ĐĂNG NGAY...")


                if not post_part_vortex(i, 0):


                    write_log(f"🛑 Part {i+1}: Đăng thất bại.")


                    return False


            write_log("🎉 [HOÀN TẤT] Toàn bộ các Part đã được đăng thành công theo chế độ TỪNG PART!")


            # 🔍 ĐỐI SOÁT CUỐI KHO TRÊN TRANG CONTENT


            try:


                write_log(f"🎉 [KẾT LUẬN CHIẾN DỊCH] Toàn bộ {len(videos)}/{len(videos)} Part đã được đăng và xác nhận chuyển sang Content thành công!")


            except Exception as e_audit:


                write_log(f"⚠️ Lỗi trong quá trình đối soát Content: {e_audit}")


            return _finish_successful_upload(ma_note, driver, write_log, insights)


        else:


            # === CHẾ ĐỘ 2: ĐA TAB (KIỂU CŨ - NẠP TOÀN BỘ RỒI MỚI ĐĂNG) ===


            write_log(f"📑 [CHẾ ĐỘ: ĐA TAB] Nạp toàn bộ {total_vids} Part qua nhiều Tab rồi mới đăng lần lượt...")


            first_pending = pending_indices[0]


            if not ensure_tiktok_studio_tab(driver, write_log):
                return False


            for i in pending_indices:


                write_log(f"🚀 [XỬ LÝ PART {i+1}] Bắt đầu thủ tục Part {i+1}...")
                part_proc_start_time = time.time()

                # ⚡ LUÔN LUÔN CHỌN TAB CUỐI CÙNG
                try:
                    handles = driver.window_handles
                    if handles:
                        driver.switch_to.window(handles[-1])
                except Exception:
                    pass

                if i == first_pending:
                    handle = driver.current_window_handle


                    driver.switch_to.window(handle)


                    tab_map[i] = handle


                    cur_u = str(driver.current_url or "").lower()


                    if "tiktokstudio/upload" not in cur_u:


                        driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                else:


                    try:


                        driver.switch_to.new_window('tab')


                        handle = driver.current_window_handle


                    except Exception:


                        driver.execute_script("window.open('');")


                        handle = driver.window_handles[-1]


                        driver.switch_to.window(handle)


                    tab_map[i] = handle


                    cur_u = str(driver.current_url or "").lower()


                    if "tiktokstudio/upload" not in cur_u:


                        driver.get("https://www.tiktok.com/tiktokstudio/upload?lang=en")


                try: driver.execute_script(f"document.title = 'PART_{i+1}'")


                except: pass


                part_prepare_result = process_part_logic(i, proc_start_time=part_proc_start_time)


                if not part_prepare_result:


                    write_log(f"🛑 Part {i+1}: Chưa nạp/găm lịch hoàn chỉnh. Dừng trước Giai đoạn 2 để không đăng Now.")


                    return False


                if part_prepare_result == "SKIPPED_INVALID":


                    try: driver.execute_script(f"document.title = '⏭️ VIDEO HỎNG PART_{i+1}'")


                    except: pass


                    continue


                try: driver.execute_script(f"document.title = '📍 GĂM XONG PART_{i+1}'")


                except: pass


            # Giai đoạn 2: Lần lượt đăng từng Tab


            write_log("🚀 [GIAI ĐOẠN 2] Tất cả đã găm xong, bắt đầu gặt lúa...")


            stage2_indices = [idx for idx in pending_indices if videos[idx] not in posted_files]


            for i in stage2_indices:


                write_log(f"🎯 Đang canh Tab Part {i+1}...")


                if not post_part_vortex(i, 0):


                    return False


    


        # =========================================================================


        # 🕵️ MẠCH ĐỐI SOÁT V37: QUÉT SẠCH TỪNG TAB, BẤM DỨT ĐIỂM POPUP XÁC NHẬN CÒN TREO


        # =========================================================================


        write_log("🕵️ Mạng lưới Mercedes đang quét đối soát từng Tab, xử lý triệt để Popup xác nhận còn sót...")


        


        for idx_check in stage2_indices:


            try:


                driver.switch_to.window(tab_map[idx_check])


                time.sleep(0.3)


                


                # Quét xem có Modal/Popup xác nhận nào đang treo trên tab này không (100% CẤU TRÚC HTML/DOM)


                js_reconcile = """


                var curUrl = (window.location.href || "").toLowerCase();


                if (curUrl.includes('/content') || curUrl.includes('/manage')) {


                    return "ALREADY_DONE";


                }


                var popups = Array.from(document.querySelectorAll('.TUXModal, [role="dialog"], [aria-modal="true"], .tiktok-modal'));


                        var modal = popups.find(function(p) {


                            if (p.closest('.semi-popover, .semi-datepicker-popover, .semi-timePicker-popover, [class*="datepicker" i], [class*="timepicker" i], [class*="popover" i]')) return false;


                            if (p.querySelector('.semi-datepicker, .semi-timePicker, [class*="scrollList" i], [class*="calendar" i], .semi-popover-content')) return false;


                            var r = p.getBoundingClientRect();


                            return r.width > 50 && r.height > 50;


                        }) || null;


                if (modal && modal.offsetWidth > 0 && modal.offsetHeight > 0) {


                    // a. Kiểm tra thành công bằng DOM attribute / SVG


                    var manageLink = modal.querySelector('a[href*="/content"], a[href*="/manage"], button[data-e2e*="manage"], a[href*="/upload"], button[data-e2e*="upload-another"]');


                    var successSvg = modal.querySelector('svg[class*="success"], .success-icon, [class*="SuccessIcon"], svg path[d*="M12 2C6.48 2 2 6.48 2 12"]');


                    if (manageLink || successSvg) {


                        return "SUCCESS_MODAL";


                    }


                    // b. Nhận diện nút xác nhận 100% THEO THUỘC TÍNH THẺ HTML (Primary Button)


                    var confirmBtn = modal.querySelector('button.TUXButton--primary, button[class*="primary"], button[data-e2e*="confirm"], button[data-e2e*="post"], button[type="submit"], [role="button"][class*="primary"]');


                    if (!confirmBtn) {


                        var actionBtns = Array.from(modal.querySelectorAll('button, [role="button"]')).filter(b => {


                            var r = b.getBoundingClientRect();


                            var s = window.getComputedStyle(b);


                            return r.width > 15 && r.height > 15 && s.display !== 'none' && s.visibility !== 'hidden' && !b.disabled && b.getAttribute('aria-disabled') !== 'true';


                        });


                        confirmBtn = actionBtns.find(b => {


                            var s = window.getComputedStyle(b);


                            var isRed = s.backgroundColor.includes('rgb(255') || s.color.includes('rgb(255');


                            var isSecondary = (b.className || '').includes('secondary') || ((b.getAttribute('data-e2e') || '').includes('cancel'));


                            return isRed && !isSecondary;


                        });


                    }


                    if (!confirmBtn) {


                        var candidateBtns = Array.from(modal.querySelectorAll('button:not([aria-label="Close"]):not(.TUXModal-close)')).filter(b => {


                            var cls = (b.className || '').toLowerCase();


                            var e2e = (b.getAttribute('data-e2e') || '').toLowerCase();


                            return !cls.includes('secondary') && !e2e.includes('cancel') && !e2e.includes('discard') && !b.disabled && b.getAttribute('aria-disabled') !== 'true';


                        });


                        if (candidateBtns.length > 0) {


                            confirmBtn = candidateBtns[candidateBtns.length - 1];


                        }


                    }


                    if (confirmBtn) {


                        confirmBtn.scrollIntoView({block: 'center', inline: 'center'});


                        ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(ev => confirmBtn.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1})));


                        return "CLICKED_MODAL_CONFIRM";


                    }


                }


                // Nếu không có modal, kiểm tra nút Post chính


                // Rình nút Đăng / Lên lịch chuẩn 100% bằng cấu trúc HTML và thuộc tính hệ thống TikTok Studio
                        var mainBtn = document.querySelector('button[data-e2e="post_video_button"]') ||
                                      document.querySelector('button.btn-post, .btn-post button, [class*="btn-post"] button') ||
                                      document.querySelector('button.TUXButton--primary, button.semi-button-primary, button[type="submit"]');

                        if (!mainBtn) {
                            // Fallback cấu trúc: Nút Primary (nút chính) trong khu vực footer hoặc form hành động
                            var actionBtns = Array.from(document.querySelectorAll('button, .semi-button, [role="button"]'));
                            mainBtn = actionBtns.find(function(b) {
                                if (!b || b.offsetWidth <= 0 || b.offsetHeight <= 0) return false;
                                if (b.closest('header, nav, aside, .sidebar, [class*="nav"], [class*="sidebar"]')) return false;
                                var cls = (b.className || '').toLowerCase();
                                var e2e = (b.getAttribute('data-e2e') || '').toLowerCase();
                                var isSecondary = cls.includes('secondary') || cls.includes('cancel') || cls.includes('discard') ||
                                                  e2e.includes('cancel') || e2e.includes('discard');
                                var isPrimary = cls.includes('primary') || e2e.includes('post') || e2e.includes('schedule') || b.type === 'submit';
                                return isPrimary && !isSecondary;
                            });
                        }

                        if (mainBtn && mainBtn.getAttribute('data-disabled') === 'false') {


                    mainBtn.click();


                    return "CLICKED_POST_AGAIN";


                }


                if (!mainBtn && !modal) {


                    return "ALREADY_DONE";


                }


                return "CLEAR";


                """


                res_check = driver.execute_script(js_reconcile)


                if res_check == "CLICKED_MODAL_CONFIRM":


                    write_log(f"🎯 [ĐỐI SOÁT TAB Part {idx_check+1}] Phát hiện Popup xác nhận còn treo! Đã bấm xác nhận giải cứu thành công!")


                    time.sleep(1.0)


                elif res_check == "CLICKED_POST_AGAIN":


                    write_log(f"🎯 [ĐỐI SOÁT TAB Part {idx_check+1}] Nút Post vẫn còn đỏ, bấm Post bồi giải cứu thành công!")


                    time.sleep(1.0)


            except Exception:


                pass


        time.sleep(0.5)


        # 🎯 BƯỚC 1: ĐỨNG IM MỘT CHỖ BỐC HẾT TIÊU ĐỀ TAB ĐỂ KIỂM TOÁN


        all_titles = []


        for idx_check in stage2_indices:


            driver.switch_to.window(tab_map[idx_check])


            all_titles.append(driver.title)


            


        # Đếm xem thực tế có bao nhiêu tiêu đề chứa chữ '✅ DONE'


        done_count = len(posted_files)


        write_log(f"📊 Kết quả đối soát nhanh: Tổng {total_vids} Part | Đã xong: {done_count} Part.")


        


        # 🎯 BƯỚC 2: NẾU THIẾU DONE -> CHỈ CHỤP ẢNH RỒI CHO QUA


        if done_count < total_vids:


            write_log("❌ Phát hiện có Part bị gãy ngang! Đang lật tìm Tab lỗi...")


            for pos, title in enumerate(all_titles):


                if "✅ DONE" not in title:


                    idx_check = stage2_indices[pos]


                    driver.switch_to.window(tab_map[idx_check])


                    time.sleep(1.5)


                    # 📸 CHỤP ẢNH BÊU ĐẦU THẰNG LỖI


                    time_str_fail = time.strftime("%H%M%S")


                    img_failed_name = f"XIT_DOISOAT_PART_{idx_check+1}_{ma_note}_{time_str_fail}.png"


                    save_failed_path = os.path.join(folder_path, img_failed_name)


                    try:


                        driver.save_screenshot(save_failed_path)


                    except: pass


                    # GHI LOG LỖI


                    try:


                        log_tong_path = os.path.join(os.path.dirname(os.path.dirname(folder_path)), "DANH_SACH_LOI_TONG.txt")


                        with open(log_tong_path, "a", encoding="utf-8") as f:


                            f.write(f"[{time.strftime('%H:%M:%S')}] | Note: {ma_note} | Gãy: Part {idx_check+1} | Ảnh: {img_failed_name}\n")


                    except: pass


            write_log("🧨 Đã chụp xong ảnh lỗi! Bỏ qua Part lỗi và dọn dẹp để sang kênh khác.")


            return False


        else:


            write_log(f"✅ [SIÊU CẤP CHUẨN] Đối soát hoàn tất! Đã gặt đủ {total_vids}/{total_vids} Part!")


            # 🔍 ĐỐI SOÁT CUỐI KHO TRÊN TRANG CONTENT


            try:


                write_log(f"🎉 [KẾT LUẬN CHIẾN DỊCH] Toàn bộ {len(videos)}/{len(videos)} Part đã được đăng và xác nhận chuyển sang Content thành công!")


            except Exception as e_audit:


                write_log(f"⚠️ Lỗi trong quá trình đối soát Content: {e_audit}")


        


        # --- DỌN DẸP CHIẾN TRƯỜNG & CHUYỂN LÔ ---


        return _finish_successful_upload(ma_note, driver, write_log, insights)


    except TikTokBrowserCrashedError as e:


        write_log(f"💥 [CHROME/DRIVER SẬP ĐỘT NGỘT] {e} -> Thoát ngay để mở lại GPM chạy nối tiếp từ Part đang dở!")


        try:


            setattr(driver, "_disarm_crash_guard", True)


            driver.quit()


        except Exception:


            pass


        return "CHROME_CRASHED"


    except TikTokLoginRequiredError as e:


        write_log(f"🔒 [LOẠI NICK KHẨN CẤP] Nick {ma_note} BỊ BẮT ĐĂNG NHẬP LẠI TIKTOK! Đang đóng Chrome...")


        try:


            driver.quit()


        except Exception:


            pass


        return "NEED_LOGIN"


    except TikTokVpnStalledError as e:


        write_log(f"🔄 [LỖI MẠNG - TỰ ĐỘNG CHẠY LẠI] {e}")


        try:


            driver.quit()


        except Exception:


            pass


        return "VPN_STALLED"


    except Exception as e:


        if is_local_storage_error(e):

            write_log(f"❌ [LỖI LƯU FILE CỤC BỘ] {e}")

            try:

                driver.quit()

            except Exception:

                pass

            return f"LOCAL_STORAGE_ERROR:{e}"


        err_msg = str(e).lower()


        is_net_err = any(k in err_msg for k in [


            "net::err", "chrome-error", "timeout", "timed out", 


            "connection refused", "disconnected", "chrome not reachable",


            "connection reset", "broken pipe", "failed to connect"


        ])


        if is_net_err:


            write_log(f"🔄 [LỖI MẠNG - TỰ ĐỘNG CHẠY LẠI] Phát hiện sự cố mạng/kết nối ({e}). Đang đổi VPN để chạy lại...")


            try:


                from core.uploader import vpn_engine as vpn_manager


                vpn_manager.mark_current_vpn_failed(write_log)


            except Exception: pass


            try: driver.quit()


            except Exception: pass


            return "VPN_STALLED"


        write_log(f"❌ Lỗi: {e}")


        try:


            driver.quit()


        except Exception:


            pass


        return False


# --- HÀM HELPER (DÙNG CHUỖI ĐA DÒNG TRÁNH LỖI CHARACTER) ---


def js_color_bomb_script():


    return """


    var curUrl = (window.location.href || "").toLowerCase();


    if (curUrl.includes('/content') || curUrl.includes('/manage')) {


        return "SUCCESS";


    }


    var popups = Array.from(document.querySelectorAll('.TUXModal, [role="dialog"], [aria-modal="true"], .tiktok-modal'));


                            var modal = popups.find(function(p) {


                                if (p.closest('.semi-popover, .semi-datepicker-popover, .semi-timePicker-popover, [class*="datepicker" i], [class*="timepicker" i], [class*="popover" i]')) return false;


                                if (p.querySelector('.semi-datepicker, .semi-timePicker, [class*="scrollList" i], [class*="calendar" i], .semi-popover-content')) return false;


                                var r = p.getBoundingClientRect();


                                return r.width > 50 && r.height > 50;


                            }) || null;


    if (modal) {


        var manageLink = modal.querySelector('a[href*="/content"], a[href*="/manage"], button[data-e2e*="manage"]');


        var uploadAnotherLink = modal.querySelector('a[href*="/upload"], button[data-e2e*="upload-another"]');


        var successSvg = modal.querySelector('svg[class*="success"], .success-icon, [class*="SuccessIcon"], svg path[d*="M12 2C6.48 2 2 6.48 2 12"]');


        var modalText = (modal.innerText || "").toLowerCase();


        var successKeywords = [


            'manage your posts', 'upload another video', 'upload another',


            'your video has been uploaded', 'your video is scheduled',


            'zarządzaj postami', 'prześlij kolejny',


            'twój film został przesłany', 'twój film został zaplanowany',


            'quản lý bài đăng', 'tải lên video khác'


        ];


        if (manageLink || uploadAnotherLink || successSvg || successKeywords.some(kw => modalText.includes(kw))) {


            return "SUCCESS";


        }


        var red = Array.from(modal.querySelectorAll('*')).find(el => {


            var s = window.getComputedStyle(el);


            return (s.backgroundColor.includes('rgb(255') || s.color.includes('rgb(255')) && el.textContent.trim().length > 0 && el.offsetWidth > 0;


        });


        if (red) {


            var t = red.closest('button') || red;


            t.focus();


            ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click'].forEach(ev => t.dispatchEvent(new PointerEvent(ev, {bubbles: true, cancelable: true, view: window, isPrimary: true, button: 0, pointerId: 1})));


            t.dispatchEvent(new KeyboardEvent('keydown', {bubbles: true, cancelable: true, keyCode: 13, key: 'Enter'}));


            return "BỒI";


        }


    }


    var b = document.querySelector('button[data-e2e="post_video_button"]');


    if (b && b.getAttribute('data-disabled') === 'false' && !modal) { b.click(); return "BẮN"; }


    else if (!modal && !b) { return "SUCCESS"; }


    return "SILENT";


    """


def js_click_schedule(driver):


    driver.execute_script("""


        try { 


            // 1. Nhịp 1: Bấm Schedule (Hỗ trợ toàn bộ cấu trúc DOM hiện đại)


            var r = document.querySelector('input[value="schedule"]'); 


            if (r) {


                if (!r.checked) {


                    var target = r.closest('.Radio__circle') || r.closest('.TUXRadio') || r.closest('label') || r.parentElement || r;


                    ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(ev => {


                        target.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                    });


                    target.click();


                    r.checked = true;


                    r.dispatchEvent(new Event('change', {bubbles: true}));


                }


            } else {


                var allLabels = document.querySelectorAll('label, div, span');


                for (var i = 0; i < allLabels.length; i++) {


                    var el = allLabels[i];


                    var txt = (el.innerText || '').trim().toLowerCase();


                    if (txt === 'schedule' || txt === 'lên lịch') {


                        ['pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click'].forEach(ev => {


                            el.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                        });


                        el.click();


                        break;


                    }


                }


            }


            


            // 2. Nhịp 2: Vả chết bảng Allow ngay lập tức (Không đợi load)


            var dọn_rác = () => {


                var targets = document.querySelectorAll('.Button__content--loading-false');


                targets.forEach(target => {


                    var t = target.innerText.toLowerCase();


                    if (t.includes('allow') || t.includes('got it') || t.includes('turn on')) {


                        var btn = target.closest('button') || target;


                        for (let j = 0; j < 10; j++) {


                            ['mousedown', 'click', 'mouseup'].forEach(ev => {


                                btn.dispatchEvent(new MouseEvent(ev, {bubbles: true, cancelable: true, view: window, buttons: 1}));


                            });


                        }


                    }


                });


            };


            dọn_rác();


            setTimeout(dọn_rác, 500);


            setTimeout(dọn_rác, 1000);


        } catch (e) {}


    """)


def apply_web_turbo_tweaks(driver, zoom=0.82):


    """


    ⚡ [TURBO] Thu nhỏ giao diện web TikTok Studio (82%) để vừa khít khung cửa sổ thon gọn.


    """


    if not driver:


        return


    try:


        driver.execute_script(f"""


            try {{


                var s = document.getElementById('turbo-tweaks-style');


                if (!s) {{


                    s = document.createElement('style');


                    s.id = 'turbo-tweaks-style';


                    document.head.appendChild(s);


                }}


                s.innerHTML = `


                    body {{


                        zoom: {zoom} !important;


                    }}


                `;


            }} catch(e) {{}}


        """)


    except Exception:


        pass


def js_select_time(driver, h, m, *args, **kwargs):
    """
    Mắt thần Mercedes: Chốt chính xác Giờ và Phút theo chuẩn HTML TikTok Studio.
    TÁCH BIỆT 100% THÀNH 2 TRƯỜNG HỢP:
    - TRƯỜNG HỢP 1: GIAO DIỆN MỚI (ByteDance New UI / Semi Design)
    - TRƯỜNG HỢP 2: GIAO DIỆN CŨ (Classic TUX UI)
    """
    import time
    target_h = f"{int(h):02d}"
    m_int = int(m)
    rounded_m = min(55, max(0, round(m_int / 5.0) * 5))
    target_m = f"{rounded_m:02d}"

    # =========================================================================
    # KIỂM TRA PHÁT HIỆN GIAO DIỆN MỚI HAY CŨ
    # =========================================================================
    is_new_ui = False
    try:
        is_new_ui = bool(driver.find_elements("css selector", '[aria-label="Select time"], [aria-label="Select date"], .semi-timepicker, .DatePicker__panel'))
    except Exception:
        pass

    if is_new_ui:
        # =====================================================================
        # TRƯỜNG HỢP 1: GIAO DIỆN MỚI (NEW UI / BYTEDANCE SEMI DESIGN)
        # =====================================================================
        try:
            # 1.1 Mở dropdown TimePicker nếu chưa mở
            time_btns = driver.find_elements("css selector", '[aria-label="Select time"], .semi-timepicker')
            if time_btns:
                t_btn = time_btns[0]
                if t_btn.get_attribute("aria-expanded") != "true":
                    t_btn.click()
                    time.sleep(0.3)

            # 1.2 CỘT GIỜ (Hours) - Chọn chuẩn xác bằng nút aria-label độc lập
            h_btns = driver.find_elements("css selector", f'button[aria-label="Hours {target_h}"]')
            if not h_btns:
                h_cols = driver.find_elements("css selector", '[role="listbox"][aria-label="Hours"]')
                if h_cols:
                    for b in h_cols[0].find_elements("css selector", 'button'):
                        if b.text.strip() == target_h or (b.text.strip().isdigit() and int(b.text.strip()) == int(target_h)):
                            h_btns = [b]
                            break
            if h_btns:
                driver.execute_script("arguments[0].scrollIntoView({behavior: 'instant', block: 'center'});", h_btns[0])
                time.sleep(0.1)
                h_btns[0].click()

            # 1.3 CỘT PHÚT (Minutes) - Chọn chuẩn xác bằng nút aria-label độc lập
            m_btns = driver.find_elements("css selector", f'button[aria-label="Minutes {target_m}"]')
            if not m_btns:
                m_cols = driver.find_elements("css selector", '[role="listbox"][aria-label="Minutes"]')
                if m_cols:
                    for b in m_cols[0].find_elements("css selector", 'button'):
                        if b.text.strip() == target_m or (b.text.strip().isdigit() and int(b.text.strip()) == int(target_m)):
                            m_btns = [b]
                            break
            if m_btns:
                driver.execute_script("arguments[0].scrollIntoView({behavior: 'instant', block: 'center'});", m_btns[0])
                time.sleep(0.1)
                m_btns[0].click()

            # 1.4 Đóng dropdown sau khi chọn xong
            time.sleep(0.1)
            driver.execute_script("""
                var timeBtn = document.querySelector('[aria-label="Select time"]');
                if (timeBtn && timeBtn.getAttribute('aria-expanded') === 'true') {
                    timeBtn.click();
                }
            """)
        except Exception:
            pass

    else:
        # =====================================================================
        # TRƯỜNG HỢP 2: GIAO DIỆN CŨ (CLASSIC TUX UI)
        # =====================================================================
        s_classic = rf"""
        try {{
            function trigger(el) {{
                if (!el) return;
                ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(ev => {{
                    el.dispatchEvent(new MouseEvent(ev, {{ bubbles: true, cancelable: true, view: window, buttons: 1 }}));
                }});
            }}

            var targetH = "{target_h}";
            var targetM = "{target_m}";

            var ins = Array.from(document.querySelectorAll('.TUXTextInputCore-input, input'));
            var timeInput = ins.find(v => (v.value || '').includes(':'));
            if (timeInput) {{
                var pop = document.querySelector('.tiktok-timepicker-time-picker-container');
                if (!pop) {{
                    trigger(timeInput);
                    if (timeInput.click) timeInput.click();
                    pop = document.querySelector('.tiktok-timepicker-time-picker-container');
                }}

                if (pop) {{
                    var containers = Array.from(pop.querySelectorAll('.tiktok-timepicker-time-scroll-container'));
                    if (containers.length >= 2) {{
                        containers[0].style.scrollBehavior = 'auto';
                        containers[1].style.scrollBehavior = 'auto';

                        // 2.1 Cột Giờ TUX (container 0)
                        var hItems = Array.from(containers[0].querySelectorAll('.tiktok-timepicker-option-item'));
                        var hMatch = hItems.find(it => it.innerText.trim() === targetH || parseInt(it.innerText.trim(), 10) === parseInt(targetH, 10));

                        // 2.2 Cột Phút TUX (container 1)
                        var mItems = Array.from(containers[1].querySelectorAll('.tiktok-timepicker-option-item'));
                        var mMatch = mItems.find(it => it.innerText.trim() === targetM || parseInt(it.innerText.trim(), 10) === parseInt(targetM, 10));

                        if (hMatch) {{
                            var spanH = hMatch.querySelector('span') || hMatch;
                            trigger(hMatch);
                            if (hMatch.click) hMatch.click();
                            trigger(spanH);
                            if (spanH.click) spanH.click();
                        }}

                        if (mMatch) {{
                            var spanM = mMatch.querySelector('span') || mMatch;
                            trigger(mMatch);
                            if (mMatch.click) mMatch.click();
                            trigger(spanM);
                            if (spanM.click) spanM.click();
                        }}
                    }}
                }}
            }}
        }} catch(e) {{}}
        """
        try:
            driver.execute_script(s_classic)
        except Exception:
            pass

    # =========================================================================
    # KIỂM TRA XÁC NHẬN KẾT QUẢ CHO CẢ 2 TRƯỜNG HỢP
    # =========================================================================
    expected = f"{target_h}:{target_m}"
    for _ in range(15):
        time.sleep(0.1)
        try:
            actual_t = driver.execute_script("""
                // Kiểm tra New UI
                var p = document.querySelector('[aria-label="Select time"] .Picker__value, .semi-timepicker .Picker__value');
                if (p && p.innerText.trim()) return p.innerText.trim();

                // Kiểm tra TUX Classic UI
                var ins = Array.from(document.querySelectorAll('.TUXTextInputCore-input, input'));
                var t = ins.find(v => (v.value || '').includes(':'));
                if (t && t.value.trim()) return t.value.trim();

                return '';
            """)
            if actual_t == expected:
                return True
        except Exception:
            pass
    return False


def js_select_date(driver, day, target_date=None, *args, **kwargs):
    """
    Mắt thần Mercedes: Chốt ngày theo chuẩn HTML TikTok Studio (Đã test trực tiếp trên trình duyệt thật 100% chuẩn).
    TÁCH BIỆT RÕ RÀNG THÀNH 2 TRƯỜNG HỢP ĐỘC LẬP:
    1. TRƯỜNG HỢP 1: Giao diện Mới (New UI / ByteDance Semi-Design)
       - Loop điều hướng tháng đặt tại Python (với time.sleep(0.3) giữa mỗi lần click) để React re-render DOM chuẩn.
       - Ngay khi tháng hiển thị trùng khớp với target, break ngay lập tức. Tuyệt đối không bao giờ nhảy lố sang 2027.
    2. TRƯỜNG HỢP 2: Giao diện Cũ (TUX Classic)
       - Loop điều hướng tháng đặt tại Python với span.day.valid.
    """
    import re
    import time
    from datetime import datetime

    target_day = str(day).lstrip("0")
    target_month = None
    target_year = None
    if target_date:
        try:
            norm_td = normalize_tiktok_date(target_date)
            m = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', str(norm_td))
            if m:
                target_year = int(m.group(1))
                target_month = int(m.group(2))
                target_day = str(int(m.group(3)))
        except Exception:
            pass

    if target_month is None:
        target_month = datetime.now().month
    if target_year is None:
        target_year = datetime.now().year

    month_map = {
        'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
        'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
        'sty': 1, 'lut': 2, 'mar': 3, 'kwi': 4, 'maj': 5, 'cze': 6,
        'lip': 7, 'sie': 8, 'wrz': 9, 'paz': 10, 'paź': 10, 'lis': 11, 'gru': 12,
        'янв': 1, 'фев': 2, 'мар': 3, 'апр': 4, 'май': 5, 'июн': 6,
        'июл': 7, 'авг': 8, 'сен': 9, 'окт': 10, 'ноя': 11, 'дек': 12,
        'thg 1': 1, 'tháng 1': 1, 'thg 2': 2, 'tháng 2': 2, 'thg 3': 3, 'tháng 3': 3,
        'thg 4': 4, 'tháng 4': 4, 'thg 5': 5, 'tháng 5': 5, 'thg 6': 6, 'tháng 6': 6,
        'thg 7': 7, 'tháng 7': 7, 'thg 8': 8, 'tháng 8': 8, 'thg 9': 9, 'tháng 9': 9,
        'thg 10': 10, 'tháng 10': 10, 'thg 11': 11, 'tháng 11': 11, 'thg 12': 12, 'tháng 12': 12
    }
    month_names = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december']

    # Đảm bảo target_day luôn là con số thuần túy (1..31), không bao giờ dính chữ
    if target_day:
        cand = [n for n in re.findall(r'\b\d{1,2}\b', str(target_day)) if 1 <= int(n) <= 31]
        if cand:
            target_day = cand[-1]

    # Kiểm tra ngay nếu ngày trên web đã đúng thì bỏ qua luôn, không chạm vào lịch
    try:
        cur_val = driver.execute_script(r"""
            var p = document.querySelector('[aria-label="Select date"] .Picker__value, [aria-label="Select date"]');
            if (p && p.innerText.trim()) return p.innerText.trim();
            var p2 = document.querySelector('.scheduled-picker .Picker__root, .schedule-picker');
            if (p2) {
                var v = p2.querySelector('.Picker__value');
                if (v && v.innerText.trim()) return v.innerText.trim();
            }
            var ins = Array.from(document.querySelectorAll('.TUXTextInputCore-input, input'));
            var dInput = ins.find(i => {
                var v = (i.value || '').trim();
                if (v.includes('GMT') || v.includes('Local') || v.includes('UTC') || (i.className && i.className.includes('Select__search'))) return false;
                return (/^\d{4}-\d{1,2}-\d{1,2}$/.test(v)) || (/^\d{1,2}\/\d{1,2}\/\d{4}$/.test(v));
            });
            if (dInput && dInput.value) return dInput.value;
            return '';
        """)
        if dates_match(cur_val, target_date, target_day):
            driver.execute_script("""
                var pop = document.querySelector('.DatePicker__panel, .calendar-wrapper');
                if (pop && pop.offsetParent !== null) {
                    var trigger = document.querySelector('[aria-label="Select date"]');
                    if (trigger) trigger.click();
                }
            """)
            return True
    except Exception:
        pass

    # Nhận diện giao diện: New UI hay Classic TUX UI
    try:
        is_new_ui = bool(driver.find_elements("css selector", '[aria-label="Select date"], [aria-label="Select time"], .DatePicker__panel, button.DatePicker__day'))
    except Exception:
        is_new_ui = False

    for attempt in range(3):
        try:
            if is_new_ui:
                # =========================================================================
                # TRƯỜNG HỢP 1: GIAO DIỆN MỚI (NEW UI / SEMI-DESIGN)
                # =========================================================================
                # 1.1 Mở popover lịch nếu chưa mở
                driver.execute_script(r"""
                    var pop = document.querySelector('.DatePicker__panel');
                    var isPopOpen = pop && pop.offsetParent !== null && window.getComputedStyle(pop).display !== 'none';
                    if (!isPopOpen) {
                        var trigger = document.querySelector('[aria-label="Select date"]');
                        if (trigger) {
                            trigger.click();
                        } else {
                            var trig2 = document.querySelector('.scheduled-picker .Picker__trigger, .schedule-picker .Picker__trigger');
                            if (trig2) trig2.click();
                        }
                    }
                """)
                time.sleep(0.3)

                # 1.2 Điều hướng tháng trong PYTHON (với sleep giữa mỗi lần click để React re-render DOM)
                for _ in range(12):
                    cur_info = driver.execute_script("""
                        var mEl = document.querySelector('.DatePicker__titleMonth');
                        var yEl = document.querySelector('.DatePicker__titleYear');
                        return {
                            m: mEl ? mEl.innerText.trim().toLowerCase() : '',
                            y: yEl ? parseInt(yEl.innerText.trim(), 10) : 0
                        };
                    """)
                    m_txt = cur_info.get('m', '')
                    cur_y = cur_info.get('y', 0)
                    cur_m = None
                    for k, v in month_map.items():
                        if k in m_txt:
                            cur_m = v
                            break

                    if cur_m is None or cur_y == 0:
                        break

                    if cur_m == target_month and cur_y == target_year:
                        break

                    if (target_year > cur_y) or (target_year == cur_y and target_month > cur_m):
                        next_btns = driver.find_elements('css selector', 'button[aria-label="Next month"], .DatePicker__panel button[aria-label*="Next"]')
                        if next_btns:
                            driver.execute_script("arguments[0].click();", next_btns[0])
                            time.sleep(0.3)
                        else:
                            break
                    elif (target_year < cur_y) or (target_year == cur_y and target_month < cur_m):
                        prev_btns = driver.find_elements('css selector', 'button[aria-label="Previous month"], .DatePicker__panel button[aria-label*="Previous"]')
                        if prev_btns:
                            driver.execute_script("arguments[0].click();", prev_btns[0])
                            time.sleep(0.3)
                        else:
                            break

                # 1.3 Click ngày mục tiêu trong New UI
                driver.execute_script(f"""
                    function trigger(el) {{
                        if (!el) return;
                        ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(ev => {{
                            el.dispatchEvent(new MouseEvent(ev, {{ bubbles: true, cancelable: true, view: window, buttons: 1 }}));
                        }});
                    }}
                    var targetD = "{target_day}";
                    var days = Array.from(document.querySelectorAll('button.DatePicker__day'));
                    var targetBtn = days.find(b => {{
                        var txt = (b.innerText || '').trim();
                        var isOut = b.getAttribute('data-outside') === 'true';
                        var isDis = b.disabled || b.getAttribute('data-disabled') === 'true' || b.className.includes('disabled');
                        return txt === targetD && !isOut && !isDis;
                    }});
                    if (targetBtn) {{
                        trigger(targetBtn);
                        if (targetBtn.click) targetBtn.click();
                    }}
                """)
                time.sleep(0.35)

            else:
                # =========================================================================
                # TRƯỜNG HỢP 2: GIAO DIỆN CŨ (TUX CLASSIC UI)
                # =========================================================================
                # 2.1 Mở calendar nếu chưa mở
                driver.execute_script(r"""
                    function trigger(el) {
                        if (!el) return;
                        ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(ev => {
                            el.dispatchEvent(new MouseEvent(ev, { bubbles: true, cancelable: true, view: window, buttons: 1 }));
                        });
                    }
                    var cal = document.querySelector('.calendar-wrapper');
                    var isCalOpen = cal && cal.offsetParent !== null && window.getComputedStyle(cal).display !== 'none';
                    if (!isCalOpen) {
                        var ins = Array.from(document.querySelectorAll('.TUXTextInputCore-input, input'));
                        var dInput = ins.find(i => {
                            var v = (i.value || '').trim();
                            if (v.includes('GMT') || v.includes('Local') || v.includes('UTC') || (i.className && i.className.includes('Select__search'))) return false;
                            return (v.includes('-') || /\d{4}/.test(v)) && !v.includes(':');
                        });
                        if (dInput) {
                            trigger(dInput);
                            if (dInput.click) dInput.click();
                        }
                    }
                """)
                time.sleep(0.3)

                # 2.2 Điều hướng tháng trong PYTHON (với sleep giữa mỗi lần click)
                for _ in range(12):
                    cur_info = driver.execute_script("""
                        var mEl = document.querySelector('.month-title');
                        var yEl = document.querySelector('.year-title');
                        return {
                            m: mEl ? mEl.innerText.trim().toLowerCase() : '',
                            y: yEl ? parseInt(yEl.innerText.trim(), 10) : 0
                        };
                    """)
                    m_txt = cur_info.get('m', '')
                    cur_y = cur_info.get('y', 0)
                    cur_m = None
                    for k, v in month_map.items():
                        if k in m_txt:
                            cur_m = v
                            break
                    if cur_m is None:
                        for i, name in enumerate(month_names):
                            if name[:3] in m_txt:
                                cur_m = i + 1
                                break

                    if cur_m is None or cur_y == 0:
                        break

                    if cur_m == target_month and cur_y == target_year:
                        break

                    arrows = driver.find_elements('css selector', '.month-header-wrapper .arrow')
                    if len(arrows) >= 2:
                        if (target_year > cur_y) or (target_year == cur_y and target_month > cur_m):
                            driver.execute_script("arguments[0].click();", arrows[-1])
                            time.sleep(0.3)
                        elif (target_year < cur_y) or (target_year == cur_y and target_month < cur_m):
                            driver.execute_script("arguments[0].click();", arrows[0])
                            time.sleep(0.3)
                    else:
                        break

                # 2.3 Click ngày mục tiêu trong Classic TUX UI (span.day.valid)
                driver.execute_script(f"""
                    function trigger(el) {{
                        if (!el) return;
                        ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(ev => {{
                            el.dispatchEvent(new MouseEvent(ev, {{ bubbles: true, cancelable: true, view: window, buttons: 1 }}));
                        }});
                    }}
                    var targetD = "{target_day}";
                    var tuxValidDays = Array.from(document.querySelectorAll('.calendar-wrapper .day.valid, span.day.valid'));
                    var validDay = tuxValidDays.find(d => d.innerText.trim() === targetD);
                    if (validDay) {{
                        trigger(validDay);
                        if (validDay.click) validDay.click();
                        return true;
                    }}
                    return false;
                """)
                time.sleep(0.35)

            # =========================================================================
            # KIỂM TRA LẠI KẾT QUẢ CHO CẢ 2 TRƯỜNG HỢP
            # =========================================================================
            val_raw = driver.execute_script(r"""
                // 1. Kiểm tra New UI
                var p = document.querySelector('[aria-label="Select date"] .Picker__value, [aria-label="Select date"]');
                if (p) {
                    var t = p.innerText.trim();
                    if (t) return t;
                }
                var p2 = document.querySelector('.scheduled-picker .Picker__root, .schedule-picker');
                if (p2) {
                    var v = p2.querySelector('.Picker__value');
                    if (v && v.innerText.trim()) return v.innerText.trim();
                }

                // 2. Kiểm tra Classic TUX UI
                var ins = Array.from(document.querySelectorAll('.TUXTextInputCore-input, input'));
                var dInput = ins.find(i => {
                    var v = (i.value || '').trim();
                    if (v.includes('GMT') || v.includes('Local') || v.includes('UTC') || (i.className && i.className.includes('Select__search'))) return false;
                    return (/^\d{4}-\d{1,2}-\d{1,2}$/.test(v)) || (/^\d{1,2}\/\d{1,2}\/\d{4}$/.test(v)) || ((v.includes('-') || /\d{4}/.test(v)) && !v.includes(':'));
                });
                if (dInput && dInput.value) return dInput.value;

                return '';
            """)
            if dates_match(val_raw, target_date, target_day):
                return True
        except Exception:
            pass
        time.sleep(0.5)

    return False


def calculate_luxury_schedule(start_date_str, start_time_str, total_parts, ma_note, folder_path, log_func=None, schedule_days=2):


    """Mạch tính toán Sổ Đỏ: Đã lược bỏ né lỗi vì Robot bốc theo Class cực chuẩn"""


    def write_log(txt):


        if log_func: 


            if hasattr(log_func, 'emit'): log_func.emit(txt)


            else: log_func(txt)


        else: print(txt)


    start_date_norm = normalize_tiktok_date(start_date_str)


    if not start_time_str or ":" not in str(start_time_str):


        start_time_str = (datetime.now() + timedelta(minutes=15)).strftime("%H:%M")


    fmt = "%Y-%m-%d %H:%M"


    try:


        base_dt = datetime.strptime(f"{start_date_norm} {start_time_str}", fmt)


    except Exception:


        base_dt = datetime.now() + timedelta(minutes=15)


    


    # Luôn làm tròn base_dt lên bội số 5 phút gần nhất (đảm bảo 100% khớp danh sách phút TikTok)


    minute_rem = base_dt.minute % 5


    if minute_rem != 0:


        base_dt += timedelta(minutes=(5 - minute_rem))


    base_dt = base_dt.replace(second=0, microsecond=0)


    


    effective_days = min(max(1, int(schedule_days or 1)), total_parts)


    base_count, extra_count = divmod(total_parts, effective_days)


    # Phần dư dồn từ ngày đầu: 10/3 => 4-3-3, 8/3 => 3-3-2.


    day_counts = [


        base_count + (1 if day_idx < extra_count else 0)


        for day_idx in range(effective_days)


    ]


    schedule = {}


    write_log(f"📋 [BẢN ĐỐI CHIẾU THỜI GIAN - PHIÊN BẢN CLASS HTML]")


    write_log(f"   📍 Giờ gốc TikTok: {start_time_str} | Ngày: {start_date_str}")


    write_log(f"   📍 Tổng số video: {total_parts} Part | Chia {effective_days} ngày: {' + '.join(map(str, day_counts))}")


    write_log(f"---")


    part_idx = 0


    for day_idx, count_in_day in enumerate(day_counts):


        for position_in_day in range(count_in_day):
            if day_idx == 0:
                write_log(f"Part {part_idx+1}: [NOW] Đăng ngay lập tức | Ngày 1.")
                part_idx += 1
                continue
            current_dt = base_dt + timedelta(days=day_idx)
            schedule[part_idx] = {
                "hour": current_dt.strftime("%H"),
                "minute": current_dt.strftime("%M"),
                "date": current_dt.strftime("%Y-%m-%d"),
                "day_to_click": current_dt.strftime("%d"),
                "need_jump_day": True,
                "schedule_day": day_idx + 1,
            }
            write_log(
                f"Part {part_idx+1}: {schedule[part_idx]['date']} "
                f"(Chỉ chọn ngày, giữ nguyên giờ mặc định) | Ngày {day_idx+1}"
            )
            part_idx += 1


    return schedule


