"""
TikTok Metrics & Cookie Collector
Đồng bộ Followers và View 30D từ TikTok Studio.
Tuyệt đối không lấy chỉ số Tổng View Toàn Thời Gian.
"""

import json
import logging
import os
import random
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Any, Optional, Tuple, List

import requests
from core.gpm_service import gpm_service
from data.db_manager import db_manager

logger = logging.getLogger(__name__)

# Cache ánh xạ 19-digit TikTok User ID -> canonical_url để tự động nắn lại link bị dán lệch khi Quét Chỉ Số
_WEB_UID_TO_URL_CACHE: Dict[str, str] = {}

_SENSITIVE_COOKIE_KEYS = {
    "sessionid", "sessionid_ss", "sid_guard", "sid_tt", "uid_tt", "uid_tt_ss",
    "multi_sids", "sid_ucp_v1", "ssid_ucp_v1", "d_ticket", "last_login_method",
    "passport_auth_status",
}

_DIRECT_HTTP_MARKER = "__AUTOTT_DIRECT_HTTP_CODE__:"


def _curl_config_quote(value: Any) -> str:
    """Quote 1 giá trị cho curl config (-K -) và chặn newline để không chèn option lạ."""
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _is_cancelled(cancel_check) -> bool:
    try:
        return bool(callable(cancel_check) and cancel_check())
    except Exception:
        return False


def _run_curl_insight_request(
    url: str,
    headers: Dict[str, str],
    timeout: float = 30.0,
    curl_exe: str = "",
    cancel_check=None,
) -> Tuple[int, str, str]:
    """
    GET JSON bằng curl.exe trực tiếp (OS socket, không dùng proxy env).
    URL + headers (kể cả Cookie) truyền qua stdin -K - để không lộ trong command line.
    Có thể hủy giữa chừng qua cancel_check (dùng khi đóng tool / dừng quét).
    Trả về (http_status, body_text, error_text).
    """
    exe = str(curl_exe or "").strip()
    if not exe or not os.path.isfile(exe):
        return 0, "", "Không tìm thấy curl.exe để gọi HTTP trực tiếp"
    config_lines = [
        f"url = {_curl_config_quote(url)}",
        'request = "GET"',
    ]
    for key, val in (headers or {}).items():
        config_lines.append(f"header = {_curl_config_quote(f'{key}: {val}')}")
    config_text = "\n".join(config_lines) + "\n"
    env = os.environ.copy()
    for key in list(env.keys()):
        if key.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "no_proxy"):
            env.pop(key, None)
    connect_timeout = max(3.0, min(10.0, float(timeout) / 3.0))
    marker = "\n" + _DIRECT_HTTP_MARKER
    args = [
        exe, "-q", "-sS", "--compressed", "--noproxy", "*",
        "--connect-timeout", f"{connect_timeout:.0f}",
        "--max-time", f"{float(timeout):.0f}",
        "-K", "-",
        "-w", marker + "%{http_code}",
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    attempts = 3
    last_err = ""
    for attempt in range(attempts):
        if _is_cancelled(cancel_check):
            return 0, "", "Đã hủy quét"
        proc = None
        result_box: Dict[str, Any] = {}
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
                env=env,
            )

            def _communicate(p=proc, box=result_box):
                try:
                    out, err = p.communicate(input=config_text)
                    box["stdout"] = out or ""
                    box["stderr"] = err or ""
                except Exception as exc:  # pragma: no cover - defensive
                    box["exc"] = exc

            reader = threading.Thread(target=_communicate, daemon=True)
            reader.start()
            deadline = time.monotonic() + float(timeout) + 8.0
            timed_out = False
            cancelled = False
            while reader.is_alive():
                if _is_cancelled(cancel_check):
                    cancelled = True
                    break
                if time.monotonic() > deadline:
                    timed_out = True
                    break
                reader.join(timeout=0.1)
            if cancelled or timed_out:
                try:
                    proc.kill()
                except Exception:
                    pass
                reader.join(timeout=2.0)
                if cancelled:
                    return 0, "", "Đã hủy quét"
                last_err = f"curl quá thời gian chờ ({float(timeout):.0f}s)"
                if attempt < attempts - 1:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                return 0, "", last_err
            if "exc" in result_box:
                return 0, "", f"Lỗi chạy curl: {result_box['exc']}"
            stdout = result_box.get("stdout", "")
            stderr = str(result_box.get("stderr", "") or "").strip()
            returncode = proc.returncode if proc.returncode is not None else 0
        except Exception as exc:
            return 0, "", f"Lỗi chạy curl: {exc}"
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
        if returncode != 0:
            last_err = f"curl exit {returncode}: {stderr[:240]}"
            # Mới thêm curl vào Split Tunnel / VPN vừa Connected: DNS/route có thể chưa sẵn -> thử lại
            if returncode in (6, 7, 28, 35, 52, 56) and attempt < attempts - 1:
                time.sleep(1.2 * (attempt + 1))
                continue
            return 0, "", last_err
        idx = stdout.rfind(marker)
        if idx < 0:
            last_err = f"curl không trả mã HTTP (stderr: {stderr[:200]})"
            if attempt < attempts - 1:
                time.sleep(1.2 * (attempt + 1))
                continue
            return 0, "", last_err
        body = stdout[:idx]
        http_status = 0
        try:
            http_status = int(stdout[idx + len(marker):].strip().split()[0])
        except Exception:
            pass
        return http_status, body, ""
    return 0, "", last_err


def _normalize_cookie_header(raw_cookie: str) -> str:
    """Convert either JSON cookie list or raw Cookie header string into 'k=v; k2=v2' header format."""
    raw = str(raw_cookie or "").strip()
    if not raw:
        return ""
    if raw.startswith("["):
        try:
            items = json.loads(raw)
            if isinstance(items, list):
                parts = [
                    f"{c.get('name')}={c.get('value')}"
                    for c in items
                    if isinstance(c, dict) and c.get("name") and c.get("value") is not None
                ]
                return "; ".join(parts)
        except Exception:
            pass
    return raw


def get_shared_safe_browser_cookie() -> str:
    """
    Lấy chuỗi Cookie trình duyệt ẩn danh (ttwid, msToken, odin_tt...) từ bất kỳ nick nào đã lưu trong DB.
    Tuyệt đối lọc bỏ sessionid/danh tính nick để an toàn 100% khi quét từ mạng Việt Nam.
    """
    try:
        for acc in db_manager.get_all_tiktok_accounts():
            raw = _normalize_cookie_header(acc.get("cookies") or "")
            if len(raw) > 20:
                safe_parts = [
                    x.strip() for x in raw.split(";")
                    if "=" in x and x.split("=", 1)[0].strip() not in _SENSITIVE_COOKIE_KEYS
                ]
                if safe_parts:
                    return "; ".join(safe_parts)
    except Exception:
        pass
    return ""


def _http_get_html_impersonated(url: str, headers: Dict[str, str], timeout: int = 12) -> str:
    """Ưu tiên curl_cffi giả lập TLS Chrome để chống chặn/rate-limit khi quét hàng trăm nick; fallback urllib."""
    try:
        from curl_cffi import requests as cffi_req
        resp = cffi_req.get(url, headers=headers, impersonate="chrome", timeout=timeout)
        if resp.status_code == 200 and resp.text:
            return resp.text
        if resp.status_code in (429, 503, 502, 504):
            raise RuntimeError(f"HTTP {resp.status_code}")
    except ImportError:
        pass
    except RuntimeError:
        raise
    except Exception:
        pass

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _fetch_profile_ssr_fallback(username: str, headers: Dict[str, str], timeout: int = 12) -> Optional[Dict[str, Any]]:
    """
    Nhánh dự phòng HTTP 100% (KHÔNG mở GPM): đọc trang profile https://www.tiktok.com/@username
    khi /embed/@username tạm thời không trả dữ liệu (VD: kênh mới lập hoặc mới chỉ có bài Photo).
    """
    profile_url = f"https://www.tiktok.com/@{username}"
    html = _http_get_html_impersonated(profile_url, headers=headers, timeout=timeout)
    if not html:
        return None
    m = re.search(
        r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
        html,
        re.DOTALL,
    )
    if not m:
        return None
    data = json.loads(m.group(1))
    u_detail = data.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {})
    u_info = u_detail.get("userInfo") if isinstance(u_detail, dict) else None
    if not isinstance(u_info, dict) or not u_info.get("user"):
        return None
    user_obj = u_info.get("user") or {}
    stats_obj = u_info.get("stats") or u_info.get("statsV2") or {}
    clean_user = user_obj.get("uniqueId") or username
    avatar_url = (
        user_obj.get("avatarThumb")
        or user_obj.get("avatarMedium")
        or user_obj.get("avatarLarger")
        or ""
    )
    user_uid = str(user_obj.get("id") or "").strip()
    canonical_u = f"https://www.tiktok.com/@{clean_user}"
    if user_uid:
        _WEB_UID_TO_URL_CACHE[user_uid] = canonical_u
    return {
        "user_uid": user_uid,
        "username": f"@{clean_user}",
        "nickname": user_obj.get("nickname") or "",
        "follower_count": int(stats_obj.get("followerCount") or 0),
        "video_count": int(stats_obj.get("videoCount") or 0),
        "views_7d": None,  # Trang profile SSR không chứa danh sách video, giữ nguyên views_7d cũ nếu cần
        "count_7d": 0,
        "canonical_url": canonical_u,
        "avatar_url": str(avatar_url or "").strip(),
    }


def download_tiktok_avatar(avatar_url: str, account_id: int) -> str:
    """Tải và lưu cache ảnh avatar kênh TikTok vào data/avatars/tiktok_acc_<id>.jpg."""
    url = str(avatar_url or "").strip()
    if not url or not url.startswith("http") or not account_id:
        return ""
    try:
        from config.settings import AVATARS_DIR
        AVATARS_DIR.mkdir(parents=True, exist_ok=True)
        dst = AVATARS_DIR / f"tiktok_acc_{int(account_id)}.jpg"
        tmp = AVATARS_DIR / f".tmp_tiktok_acc_{int(account_id)}.jpg"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://www.tiktok.com/",
        }
        r = requests.get(url, headers=headers, timeout=8)
        if r.status_code == 200 and r.content and len(r.content) > 400:
            tmp.write_bytes(r.content)
            os.replace(str(tmp), str(dst))
            return str(dst)
    except Exception:
        pass
    return ""


def fetch_and_save_tiktok_avatar(account_id: int, tiktok_url: str, cookie_str: Optional[str] = None) -> str:
    """Lấy avatar kênh TikTok qua HTTP ngầm (0% GPM/VPN) và lưu vào DB."""
    if not account_id or not str(tiktok_url or "").strip():
        return ""
    try:
        st = fetch_tiktok_stats(tiktok_url, cookie_str=cookie_str)
        av_url = str(st.get("avatar_url") or "").strip()
        if not av_url:
            return ""
        local_p = download_tiktok_avatar(av_url, account_id)
        if local_p:
            db_manager.update_account_avatar(account_id, local_p)
            return local_p
    except Exception:
        pass
    return ""


def fetch_tiktok_stats(username_or_url: str, cookie_str: Optional[str] = None) -> Dict[str, Any]:
    """
    Bốc số liệu Followers & View 7D chuẩn xác qua HTTP ngầm (TikTok Embed + Profile SSR fallback)
    mà TUYỆT ĐỐI KHÔNG mở trình duyệt GPM hay đổi VPN.
    Luôn lọc sạch sessionid để bảo vệ 100% kênh ngoại không bị lộ IP Việt Nam.
    """
    target = str(username_or_url or "").strip()
    if not target:
        raise ValueError("Chưa có link hoặc username TikTok")

    m = re.search(r"@([a-zA-Z0-9_.-]+)", target)
    if m:
        username = m.group(1)
    else:
        username = target.rstrip("/").split("/")[-1].lstrip("@")

    if not username:
        raise ValueError("Không nhận diện được username TikTok từ URL")

    url = f"https://www.tiktok.com/embed/@{username}"
    user_agents = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ]

    norm_cookie = _normalize_cookie_header(cookie_str or "")
    safe_cookie = ""
    if norm_cookie:
        safe_parts = [
            x.strip() for x in norm_cookie.split(";")
            if "=" in x and x.split("=", 1)[0].strip() not in _SENSITIVE_COOKIE_KEYS
        ]
        if safe_parts:
            safe_cookie = "; ".join(safe_parts)

    if not safe_cookie or "ttwid" not in safe_cookie:
        shared = get_shared_safe_browser_cookie()
        if shared:
            safe_cookie = shared

    max_retries = 2
    last_err = None
    for attempt in range(max_retries):
        headers = {
            "User-Agent": user_agents[attempt % len(user_agents)],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.google.com/",
        }
        if safe_cookie:
            headers["Cookie"] = safe_cookie
        try:
            html = _http_get_html_impersonated(url, headers=headers, timeout=10)

            m_json = re.search(r'<script id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>', html)
            if not m_json:
                raise ValueError("Không lấy được dữ liệu cấu trúc TikTok Embed")

            data = json.loads(m_json.group(1))
            source_data = data.get("source", {}).get("data", {})
            for _, val in source_data.items():
                if isinstance(val, dict) and "userInfo" in val:
                    uinfo = val["userInfo"]
                    videos = val.get("videoList", [])
                    now_ts = time.time()
                    seven_days_sec = 7 * 86400

                    views_7d = 0
                    count_7d = 0
                    recent_videos: List[Dict[str, Any]] = []
                    for v in videos:
                        vid_id_str = str(v.get("id") or "")
                        play_count = int(v.get("playCount") or 0)
                        created_ts = int(vid_id_str) >> 32 if vid_id_str.isdigit() else 0
                        recent_videos.append({
                            "id": vid_id_str,
                            "play_count": play_count,
                            "created_ts": created_ts,
                        })
                        if vid_id_str.isdigit():
                            if (now_ts - created_ts) <= seven_days_sec:
                                views_7d += play_count
                                count_7d += 1

                    clean_user = uinfo.get("uniqueId") or username
                    avatar_url = (
                        uinfo.get("avatarThumb")
                        or uinfo.get("avatarMedium")
                        or uinfo.get("avatarLarger")
                        or uinfo.get("avatar")
                        or uinfo.get("profilePicture")
                        or ""
                    )
                    # Lấy tổng số video chính xác:
                    # - Embed trả danh sách video thực tế (tối đa 10 bài gần nhất) -> luôn phản ánh tức thì bài mới đăng.
                    # - Profile SSR trả stats.videoCount (đủ khi kênh > 10 video), nhưng TikTok hay cache chậm 1-2 bài mới.
                    # => Lấy max(ssr_video_count, len(videos)) để không bao giờ bị thấp hơn số video thực tế đang hiển thị!
                    embed_vid_count = len(videos)
                    ssr_vid_count: Optional[int] = None
                    ssr_user_uid: str = ""
                    try:
                        ssr_headers = {
                            "User-Agent": headers["User-Agent"],
                            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                            "Accept-Language": "en-US,en;q=0.9",
                        }
                        if safe_cookie:
                            ssr_headers["Cookie"] = safe_cookie
                        ssr_info = _fetch_profile_ssr_fallback(clean_user, headers=ssr_headers, timeout=8)
                        if ssr_info:
                            if ssr_info.get("video_count") is not None:
                                ssr_vid_count = int(ssr_info["video_count"])
                            ssr_user_uid = str(ssr_info.get("user_uid") or "").strip()
                    except Exception:
                        pass

                    video_count: Optional[int]
                    if ssr_vid_count is not None:
                        video_count = max(ssr_vid_count, embed_vid_count)
                    elif embed_vid_count < 10:
                        video_count = embed_vid_count
                    else:
                        video_count = None

                    user_uid = ssr_user_uid or str(uinfo.get("id") or "").strip()
                    canonical_u = f"https://www.tiktok.com/@{clean_user}"
                    if user_uid:
                        _WEB_UID_TO_URL_CACHE[user_uid] = canonical_u

                    return {
                        "user_uid": user_uid,
                        "username": f"@{clean_user}",
                        "nickname": uinfo.get("nickname") or "",
                        "follower_count": int(uinfo.get("followerCount") or 0),
                        "video_count": video_count,
                        "views_7d": views_7d,
                        "count_7d": count_7d,
                        "recent_videos": recent_videos,
                        "canonical_url": canonical_u,
                        "avatar_url": str(avatar_url or "").strip(),
                    }
            raise ValueError(f"Không tìm thấy thông tin kênh @{username}")
        except Exception as err:
            last_err = err
            if attempt < max_retries - 1:
                time.sleep(0.8 + random.uniform(0.1, 0.3))
                continue

    # Dự phòng HTTP 2: thử đọc trực tiếp SSR @username (vẫn 0% Chrome, 0% VPN)
    try:
        fb_headers = {
            "User-Agent": user_agents[0],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if safe_cookie:
            fb_headers["Cookie"] = safe_cookie
        ssr_res = _fetch_profile_ssr_fallback(username, headers=fb_headers, timeout=10)
        if ssr_res:
            return ssr_res
    except Exception:
        pass

    if last_err:
        raise last_err
    raise ValueError(f"Không lấy được dữ liệu TikTok @{username}")


def parse_metric_number(text: Any) -> int:
    """
    Parse formatted metric numbers (e.g. '125.4K', '1.2M', '1,450', '250') into integer.
    """
    if text is None:
        return 0
    if isinstance(text, (int, float)):
        return int(text)

    s = str(text).strip().upper()
    if not s or s == "-" or s == "N/A":
        return 0

    # Remove commas and spaces
    s = s.replace(",", "").replace(" ", "")

    # Check suffix
    multiplier = 1
    if s.endswith("K"):
        multiplier = 1_000
        s = s[:-1]
    elif s.endswith("M"):
        multiplier = 1_000_000
        s = s[:-1]
    elif s.endswith("B"):
        multiplier = 1_000_000_000
        s = s[:-1]

    try:
        # Extract number portion
        match = re.search(r"[-+]?\d*\.?\d+", s)
        if match:
            num = float(match.group(0))
            return int(num * multiplier)
        return 0
    except Exception:
        return 0


class TikTokMetricsCollector:
    """Collector for TikTok Studio metrics & session cookies using GPM automation."""

    STUDIO_URL = "https://www.tiktok.com/tiktokstudio"
    CREATOR_URL = "https://www.tiktok.com/creator-center"
    ANALYTICS_URL = "https://www.tiktok.com/tiktokstudio/analytics"

    def __init__(self, gpm_client=None):
        self.gpm = gpm_client or gpm_service

    def extract_cookies(self, driver) -> Tuple[str, bool]:
        """
        Extract full TikTok cookies from active browser session via CDP Network.getAllCookies
        (fallback to driver.get_cookies()).
        Returns: (cookies_str, is_logged_in_flag)
        """
        try:
            from core.uploader.cookie_metrics import extract_tiktok_cookies_from_driver
            cookie_header, cookie_json, count, has_session = extract_tiktok_cookies_from_driver(driver)
            if count > 0:
                return cookie_header or cookie_json, has_session
        except Exception:
            pass

        try:
            cookies = driver.get_cookies()
            if not cookies:
                return "", False

            cookie_dict = {c["name"]: c["value"] for c in cookies if c.get("name")}
            has_session = any(key in cookie_dict for key in ["sessionid", "sessionid_ss", "tt_chain_token", "sid_guard"])
            cookies_json = json.dumps(cookies, ensure_ascii=False)
            return cookies_json, has_session
        except Exception as e:
            logger.error(f"Lỗi extract cookies: {e}")
            return "", False

    # Endpoint data/insight cần đủ 7 loại history. Số ngày/end_days lấy đúng theo
    # công thức của TikTok Studio frontend (xem get_insight_window_params).
    _INSIGHT_HISTORY_TYPES = (
        "vv_history",
        "pv_history",
        "like_history",
        "comment_history",
        "share_history",
        "follower_num_history",
        "reached_audience_history",
    )
    # Giữ tên cũ để tương thích ngược với các module/test đang tham chiếu.
    _INSIGHT_HISTORY_TYPES_58D = _INSIGHT_HISTORY_TYPES
    _INSIGHT_TARGET_DAYS = 30
    _INSIGHT_REFERER = 'https://www.tiktok.com/tiktokstudio/analytics/?dateRange={"type":"fixed","pastDay":28}'

    @staticmethod
    def get_insight_window_params(target_days=30, now_utc=None, now_local=None):
        """
        Tái tạo đúng công thức cửa sổ ngày của TikTok Studio (AnalyticsInsightV2):
            n = (ngày UTC > ngày local) ? 1 : 0
            end_days = 1 + n
            days = 2*(target + n) - end_days + 1 + 2 = 2*target + n + 2
        Ví dụ target=30:
            - Máy UTC+7 (VN, ngày local >= ngày UTC): days=62, end_days=1
            - Máy timezone âm (US, ngày UTC đi trước local): days=63, end_days=2
        """
        if now_utc is None:
            now_utc = datetime.now(timezone.utc)
        if now_local is None:
            now_local = datetime.now().astimezone()
        n = 1 if now_utc.date() > now_local.date() else 0
        days = 2 * int(target_days) + n + 2
        end_days = 1 + n
        return days, end_days

    @staticmethod
    def _parse_insight_day(raw_date):
        raw_date = str(raw_date or "").strip()
        if not raw_date:
            return None
        try:
            if re.fullmatch(r"[0-9]{10}([0-9]{3})?", raw_date):
                return datetime.fromtimestamp(int(raw_date[:10]), timezone.utc).date()
            return date.fromisoformat(raw_date)
        except (ValueError, OverflowError, OSError):
            return None

    @classmethod
    def parse_video_views_30d(cls, payload, today, target_days=30):
        history = payload.get("vv_history")
        if history is None:
            history = payload.get("video_views")
        target_days = int(target_days or cls._INSIGHT_TARGET_DAYS)
        if not isinstance(history, list) or len(history) < target_days:
            return None
        expected_days = {today - timedelta(days=offset) for offset in range(1, target_days + 1)}
        parsed = []
        has_date_field = False
        for entry in history:
            if not isinstance(entry, dict):
                return None
            raw_date = entry.get("date", entry.get("time", entry.get("timestamp", "")))
            if raw_date not in (None, ""):
                has_date_field = True
            raw_value = entry.get("value", entry.get("count"))
            if raw_value is None:
                # API thật trả {"status": 2} cho ngày chưa có số liệu -> không có value
                if "status" not in entry:
                    return None
                value = None
            elif not re.fullmatch(r"[0-9]{1,15}", str(raw_value)):
                return None
            else:
                value = int(raw_value)
            parsed.append((cls._parse_insight_day(raw_date), value))

        if has_date_field:
            if any(day is None for day, _ in parsed):
                return None
            days = [day for day, _ in parsed]
            if len(set(days)) != len(days):
                return None
            if not expected_days.issubset(set(days)):
                return None
            return sum(value for day, value in parsed if day in expected_days and value is not None)

        # Payload thật của /aweme/v2/data/insight/ không kèm cột ngày.
        # Studio frontend: đếm số dòng non-OK ở CUỐI mảng, bỏ tối đa 2 dòng,
        # rồi cộng 30 dòng OK gần nhất (value thiếu tính 0).
        trailing_non_ok = 0
        for entry in reversed(history):
            if entry.get("status", 0) in (0, "0"):
                break
            trailing_non_ok += 1
        trim = min(trailing_non_ok, 2)
        ready = parsed[:-trim] if trim else parsed
        if len(ready) < target_days:
            return None
        window = ready[-target_days:]
        return sum(value for _, value in window if value is not None)

    @classmethod
    def get_insight_cutoff_timestamp(cls, payload, target_days=30, now_local=None):
        """
        Trả về timestamp (giây UTC) của MỐC KẾT THÚC ngày cuối cùng đã có số liệu trong vv_history
        (tức 00:00 UTC của ngày hôm sau). TikTok Studio Analytics trễ 1-2 ngày: các dòng cuối
        status != 0 (chưa chốt) bị bỏ, nên dữ liệu chỉ tính đến hết ngày
        now - (end_days + trim) ngày. Video tạo SAU mốc này chắc chắn chưa nằm trong vv_history.
        Trả None nếu payload không có vv_history hợp lệ.
        """
        if not isinstance(payload, dict):
            return None
        history = payload.get("vv_history")
        if not isinstance(history, list) or not history:
            return None
        trailing_non_ok = 0
        for entry in reversed(history):
            if not isinstance(entry, dict):
                return None
            if entry.get("status", 0) in (0, "0"):
                break
            trailing_non_ok += 1
        trim = min(trailing_non_ok, 2)
        extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
        raw_now = extra.get("now")
        now_utc = None
        try:
            if raw_now not in (None, ""):
                now_ts = float(raw_now)
                if now_ts > 1e12:
                    now_ts /= 1000.0
                now_utc = datetime.fromtimestamp(now_ts, tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            now_utc = None
        if now_utc is None:
            now_utc = datetime.now(timezone.utc)
        if now_local is None:
            now_local = datetime.now().astimezone()
        shift = 1 if now_utc.date() > now_local.date() else 0
        end_days = 1 + shift
        last_ready_day = (now_utc - timedelta(days=end_days + trim)).date()
        cutoff_end = datetime(
            last_ready_day.year, last_ready_day.month, last_ready_day.day,
            tzinfo=timezone.utc
        ) + timedelta(days=1)
        return int(cutoff_end.timestamp())

    @staticmethod
    def adjust_views_30d_for_new_videos(views_30d, cutoff_ts, recent_videos):
        """
        Bù view thật của các video mới đăng SAU ngày Analytics đã chốt.
        Video tạo sau cutoff chắc chắn chưa có view nào trong vv_history -> cộng toàn bộ playCount
        (lấy từ Embed HTTP, không mở GPM). Trả (views_adjusted, added_views, added_videos).
        """
        try:
            base = int(views_30d or 0)
            cutoff = int(cutoff_ts or 0)
        except (TypeError, ValueError):
            return int(views_30d or 0), 0, 0
        added = 0
        count = 0
        seen_ids = set()
        for video in recent_videos or []:
            if not isinstance(video, dict):
                continue
            vid = str(video.get("id") or "")
            if vid and vid in seen_ids:
                continue
            try:
                created_ts = int(video.get("created_ts") or 0)
                play_count = int(video.get("play_count") or 0)
            except (TypeError, ValueError):
                continue
            if created_ts > cutoff and play_count > 0:
                added += play_count
                count += 1
                if vid:
                    seen_ids.add(vid)
        return base + added, added, count

    _INSIGHT_SCRIPT = """
        (async () => {
            try {
                const targetDays = 30;
                const historyTypes = [
                    "vv_history", "pv_history", "like_history", "comment_history",
                    "share_history", "follower_num_history", "reached_audience_history"
                ];
                const now = new Date();
                const utcDate = now.toISOString().slice(0, 10);
                const localDate = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
                const shift = utcDate > localDate ? 1 : 0;
                const days = 2 * targetDays + shift + 2;
                const endDays = 1 + shift;
                const typeRequests = historyTypes.map(t => ({ insigh_type: t, days, end_days: endDays }));
                typeRequests.push({ insigh_type: "follower_num" });
                const req = encodeURIComponent(JSON.stringify(typeRequests));
                const url = "https://www.tiktok.com/aweme/v2/data/insight/?aid=1988&app_language=en&type_requests=" + req;
                const resp = await fetch(url, {
                    credentials: "include",
                    headers: { "Accept": "application/json, text/plain, */*" },
                    referrer: "https://www.tiktok.com/tiktokstudio/analytics/?dateRange=%7B%22type%22%3A%22fixed%22%2C%22pastDay%22%3A28%7D"
                });
                if (!resp.ok) { done({ ok: false, status: resp.status }); return; }
                const data = await resp.json();
                done({ ok: true, data, today: localDate });
            } catch (err) {
                done({ ok: false, error: String(err) });
            }
        })();
    """

    def start_upload_insights(self, driver):
        driver.execute_script("""
            window.__autoTTInsights = null;
            const done = result => { window.__autoTTInsights = result; };
        """ + self._INSIGHT_SCRIPT)

    def parse_studio_insights(self, result) -> Tuple[Optional[int], Optional[int]]:
        if not isinstance(result, dict) or not result.get("ok"):
            return None, None
        data = result.get("data")
        if not isinstance(data, dict) or data.get("status_code", 0) not in (0, "0"):
            return None, None
        followers = None
        follower_data = data.get("follower_num")
        if isinstance(follower_data, dict):
            try:
                followers = max(0, int(float(follower_data.get("value"))))
            except (ValueError, TypeError, OverflowError):
                pass
        try:
            today = date.fromisoformat(result["today"]) if "today" in result else date.today()
        except (TypeError, ValueError):
            return None, followers
        return self.parse_video_views_30d(data, today), followers

    _INSIGHT_DIRECT_REFERER = (
        'https://www.tiktok.com/tiktokstudio/analytics/'
        '?dateRange=%7B%22type%22%3A%22fixed%22%2C%22pastDay%22%3A28%7D'
    )
    _INSIGHT_DIRECT_UA = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36"
    )

    @staticmethod
    def _cookie_has_session(cookie_header: str) -> bool:
        raw = _normalize_cookie_header(cookie_header)
        for part in raw.split(";"):
            if "=" not in part:
                continue
            name, val = part.split("=", 1)
            if name.strip() in {"sessionid", "sessionid_ss", "tt_chain_token", "sid_guard"} and val.strip():
                return True
        return False

    @classmethod
    def build_insight_url(cls, target_days=None) -> str:
        """URL data/insight đủ 7 history + follower_num, với days/end_days theo đúng công thức Studio."""
        target = cls._INSIGHT_TARGET_DAYS if target_days is None else int(target_days)
        days, end_days = cls.get_insight_window_params(target)
        requests_payload = [
            {"insigh_type": history_type, "days": days, "end_days": end_days}
            for history_type in cls._INSIGHT_HISTORY_TYPES
        ]
        requests_payload.append({"insigh_type": "follower_num"})
        encoded = urllib.parse.quote(
            json.dumps(requests_payload, separators=(",", ":")), safe=""
        )
        return (
            "https://www.tiktok.com/aweme/v2/data/insight/"
            "?aid=1988&app_language=en&type_requests=" + encoded
        )

    @classmethod
    def build_insight_headers(cls, cookie_header: str) -> Dict[str, str]:
        return {
            "accept": "application/json, text/plain, */*",
            "accept-language": "en-US,en;q=0.9",
            "referer": cls._INSIGHT_DIRECT_REFERER,
            "user-agent": cls._INSIGHT_DIRECT_UA,
            "sec-ch-ua": '"Chromium";v="118", "Google Chrome";v="118", "Not=A?Brand";v="99"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "cookie": _normalize_cookie_header(cookie_header),
        }

    def fetch_insight_direct_http(self, cookie_header: str, timeout: float = 30.0, cancel_check=None) -> Dict[str, Any]:
        """
        Quét View 30D + Followers ẩn bằng HTTP trực tiếp (curl.exe qua VPN của nick),
        dùng cookie Chrome đã lưu trong DB — KHÔNG mở Chrome/GPM.
        Trả về dict: ok, views_30d, followers; nếu cookie hết hạn -> needs_gpm=True.
        """
        from core.uploader.vpn_engine import get_direct_http_helper_path

        curl_exe = get_direct_http_helper_path()
        if not curl_exe:
            return {
                "ok": False,
                "needs_gpm": True,
                "error": "Không tìm thấy curl.exe cho quét ẩn View 30D",
            }
        http_status, body, err = _run_curl_insight_request(
            self.build_insight_url(),
            self.build_insight_headers(cookie_header),
            timeout=timeout,
            curl_exe=curl_exe,
            cancel_check=cancel_check,
        )
        if err:
            return {"ok": False, "http_status": http_status, "cancelled": _is_cancelled(cancel_check), "error": err}
        try:
            payload = json.loads(body) if body else None
        except Exception as exc:
            return {
                "ok": False,
                "http_status": http_status,
                "needs_gpm": True,
                "error": f"Phản hồi insight không phải JSON (HTTP {http_status}): {exc}",
            }
        if not isinstance(payload, dict):
            return {
                "ok": False,
                "http_status": http_status,
                "needs_gpm": True,
                "error": f"Phản hồi insight không hợp lệ (HTTP {http_status})",
            }
        status_code = payload.get("status_code")
        status_msg = str(payload.get("status_msg") or "").strip()
        if http_status == 200 and status_code in (0, "0"):
            views_30d, followers = self.parse_studio_insights({
                "ok": True,
                "data": payload,
                "today": date.today().isoformat(),
            })
            if views_30d is not None:
                return {
                    "ok": True,
                    "http_status": 200,
                    "status_code": status_code,
                    "views_30d": views_30d,
                    "views_30d_cutoff_ts": self.get_insight_cutoff_timestamp(payload),
                    "followers": followers,
                }
            return {
                "ok": False,
                "http_status": http_status,
                "status_code": status_code,
                "needs_gpm": True,
                "error": "API insight không trả đủ 30 ngày hợp lệ",
            }
        needs_gpm = bool(
            http_status in (401, 403)
            or (isinstance(status_code, int) and status_code != 0)
            or http_status >= 400
        )
        detail = status_msg or f"status_code={status_code}"
        return {
            "ok": False,
            "http_status": http_status,
            "status_code": status_code,
            "needs_gpm": needs_gpm,
            "error": f"TikTok insight thất bại (HTTP {http_status}, {detail})",
        }

    def _fetch_studio_views_30d_via_api(self, driver) -> Tuple[Optional[int], Optional[int]]:
        try:
            result = driver.execute_async_script(
                "const done = arguments[arguments.length - 1];" + self._INSIGHT_SCRIPT
            )
            return self.parse_studio_insights(result)
        except Exception as exc:
            logger.debug(f"Không gọi được insight API 30D trực tiếp: {exc}")
            return None, None

    def _select_studio_30d_dropdown(self, driver) -> bool:
        """Chỉ đọc Analytics khi trang hiển thị kỳ 30 ngày."""
        try:
            cur_u = (driver.current_url or "").lower()
            if "/tiktokstudio/analytics" not in cur_u:
                driver.get("https://www.tiktok.com/tiktokstudio/analytics?lang=en")
                time.sleep(3.0)
            clicked = driver.execute_script(
                """
                const periods = ['last 30 days', '30 ngày qua', '30 days'];
                const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
                const label = el => (el.innerText || '').trim().toLowerCase();
                const controls = () => Array.from(document.querySelectorAll(
                    'button, [role="button"], [role="combobox"], [aria-haspopup], [aria-selected="true"]'
                )).filter(el => visible(el) && !el.closest('[role="listbox"], [role="menu"], [role="option"]'));
                const active = () => controls().some(el => periods.includes(label(el)) &&
                    !el.matches('[aria-expanded="true"], [aria-selected="false"], [aria-pressed="false"]'));
                const trigger = controls().find(el => ['last 7 days', '7 ngày qua', '7 days', 'last 28 days', '28 ngày qua', '28 days'].includes(label(el)));
                if (!trigger) return active();
                trigger.click();
                return new Promise(resolve => setTimeout(() => {
                    const option = Array.from(document.querySelectorAll('[role="option"], [role="menuitem"], li, button, span, div'))
                        .find(el => visible(el) && periods.includes(label(el)));
                    if (!option) return resolve(false);
                    option.click();
                    setTimeout(() => resolve(active() && !controls().some(el => el.getAttribute('aria-expanded') === 'true')), 1800);
                }, 450));
                """
            )
            return bool(clicked)
        except Exception as exc:
            logger.debug(f"Không chọn được kỳ 30 ngày trên TikTok Studio: {exc}")
        return False

    def scrape_metrics_from_driver(self, driver) -> Dict[str, Any]:
        """
        Scrape Followers và View 30 ngày (View 30D) trực tiếp từ TikTok Studio trong Chrome GPM.
        Ưu tiên API insight, dự phòng bộ lọc 30 ngày trên Analytics.
        """
        followers = 0
        views_30d = 0
        views_30d_verified = False
        is_logged_in = False

        try:
            # 1. First navigate to Studio / Creator Center
            current_url = driver.current_url.lower()
            if "tiktok.com" not in current_url:
                driver.get(self.STUDIO_URL)
                time.sleep(3.5)

            current_url = driver.current_url.lower()
            # If redirected to login page, user is not logged in
            if "login" in current_url:
                return {
                    "is_logged_in": False,
                    "followers": 0,
                    "views_7d": 0,
                    "views_30d": 0,
                    "views_30d_verified": False,
                    "status": "expired",
                    "message": "Trình duyệt chưa đăng nhập TikTok"
                }

            # 2. Extract cookies
            cookies_json, is_logged_in = self.extract_cookies(driver)

            # 2.5. Ưu tiên đọc chuẩn View 30 ngày từ API thống kê nội bộ của TikTok Studio
            api_v30, api_fl = self._fetch_studio_views_30d_via_api(driver)
            if api_v30 is not None:
                views_30d = int(api_v30)
                views_30d_verified = True
            if api_fl is not None and api_fl > 0:
                followers = int(api_fl)

            read_dom_views = not views_30d_verified and self._select_studio_30d_dropdown(driver)

            # 3. Scrape Followers (nếu API chưa trả)
            try:
                from selenium.webdriver.common.by import By

                if followers == 0:
                    follower_candidates = []
                    selectors = [
                        "[data-e2e='follower-count']",
                        "[data-e2e='followers-count']",
                        ".follower-count",
                        ".number-text",
                        ".overview-item-value",
                        ".metric-card-value"
                    ]
                    for sel in selectors:
                        try:
                            elems = driver.find_elements(By.CSS_SELECTOR, sel)
                            for elem in elems:
                                txt = elem.text.strip()
                                if txt:
                                    follower_candidates.append(txt)
                        except Exception:
                            pass

                    for cand in follower_candidates:
                        parsed = parse_metric_number(cand)
                        if parsed > 0:
                            followers = parsed
                            break

                if read_dom_views:
                    elements = driver.find_elements(By.CSS_SELECTOR, "[data-e2e='overview-video-views']")
                    values = [element.text.strip() for element in elements if element.is_displayed()]
                    if not values:
                        lines = driver.find_element(By.TAG_NAME, "body").text.splitlines()
                        values = [lines[index + 1].strip() for index, label in enumerate(lines[:-1])
                                  if label.strip().lower() in ("lượt xem video", "video views")]
                    if len(values) == 1 and re.fullmatch(r"[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4}", values[0]):
                        views_30d = int(values[0].replace(",", ""))
                        views_30d_verified = True

                if followers == 0:
                    try:
                        body_text = driver.find_element(By.TAG_NAME, "body").text
                        lines = [line.strip() for line in body_text.splitlines() if line.strip()]
                        for i, line in enumerate(lines):
                            lower_line = line.lower()
                            if followers == 0 and ("người theo dõi" in lower_line or "followers" in lower_line):
                                for offset in [-1, 1, 2]:
                                    idx = i + offset
                                    if 0 <= idx < len(lines):
                                        val = parse_metric_number(lines[idx])
                                        if val > 0:
                                            followers = val
                                            break
                    except Exception as e:
                        logger.debug(f"Fallback text scan failed: {e}")

            except Exception as e:
                logger.warning(f"Lỗi phân tích DOM TikTok Studio: {e}")

            # Auto-detect the account's own TikTok channel URL / @username
            detected_url = ""
            try:
                import re as _re
                from selenium.webdriver.common.by import By
                for a in driver.find_elements(By.CSS_SELECTOR, "a[href*='/@']"):
                    href = (a.get_attribute("href") or "").strip()
                    m_u = _re.search(r"https?://(?:www\.)?tiktok\.com/@([A-Za-z0-9._]+)", href)
                    if m_u:
                        detected_url = f"https://www.tiktok.com/@{m_u.group(1)}"
                        break
                if not detected_url:
                    page_src = driver.page_source or ""
                    m_uid = _re.search(r'"uniqueId"\s*:\s*"([A-Za-z0-9._]+)"', page_src)
                    if m_uid:
                        detected_url = f"https://www.tiktok.com/@{m_uid.group(1)}"
            except Exception:
                pass

            status = "ready" if is_logged_in else "expired"
            return {
                "is_logged_in": is_logged_in,
                "cookies": cookies_json,
                "followers": followers,
                "views_7d": views_30d,
                "views_30d": views_30d,
                "views_30d_verified": views_30d_verified,
                "views_30d_source": "Analytics" if read_dom_views else "API",
                "tiktok_url": detected_url,
                "status": status,
                "message": "Đã đọc View 30D" if views_30d_verified else "Không đọc được View 30D"
            }

        except Exception as e:
            return {
                "is_logged_in": False,
                "cookies": "",
                "followers": 0,
                "views_7d": 0,
                "views_30d": 0,
                "views_30d_verified": False,
                "status": "error",
                "message": f"Lỗi cào TikTok Studio: {str(e)}"
            }

    def _sync_account_fast_embed(
        self,
        account_id: int,
        acc_info: Dict[str, Any],
        existing_url: str,
        existing_cookie: str,
    ) -> Dict[str, Any]:
        """Legacy HTTP Embed scan: cập nhật Followers/video_count/avatar, KHÔNG đụng View 30D."""
        try:
            st = fetch_tiktok_stats(existing_url, cookie_str=existing_cookie)
            cookie_sids = set(re.findall(r"\b[67]\d{18}\b", existing_cookie))
            web_uid = str(st.get("user_uid") or "").strip()
            healed_note = ""

            # TỰ ĐỘNG NẮN LINK LỆCH NGAY KHI QUÉT CHỈ SỐ (nếu Cookie GPM đã lưu multi_sids khác với link dán tay)
            if cookie_sids and web_uid and web_uid not in cookie_sids:
                matched_real_url = next((_WEB_UID_TO_URL_CACHE[s] for s in cookie_sids if s in _WEB_UID_TO_URL_CACHE), "")
                if not matched_real_url:
                    # Thử dò nhanh các link lân cận trong cùng Lô / DB chưa có trong cache
                    cur_lot = (acc_info.get("phone_note") or "").strip()
                    all_accs = db_manager.get_all_tiktok_accounts()
                    ordered = sorted(
                        all_accs,
                        key=lambda a: (0 if (a.get("phone_note") or "").strip() == cur_lot else 1, abs(int(a.get("id") or 0) - int(account_id))),
                    )
                    known_urls = set(_WEB_UID_TO_URL_CACHE.values())
                    for cand in ordered[:25]:
                        cu = (cand.get("tiktok_url") or "").strip()
                        if not cu or cu in known_urls:
                            continue
                        try:
                            cst = fetch_tiktok_stats(cu)
                            cuid = str(cst.get("user_uid") or "").strip()
                            if cuid in cookie_sids:
                                matched_real_url = cst.get("canonical_url") or cu
                                break
                        except Exception:
                            continue

                if matched_real_url and matched_real_url != existing_url:
                    logger.info(f"[AUTO-HEAL LINK] Nick #{account_id}: {existing_url} -> {matched_real_url}")
                    with db_manager.get_connection() as conn:
                        conn.execute(
                            """
                            UPDATE tiktok_accounts
                            SET tiktok_url = ?, followers = 0, views_7d = 0, views_30d_checked_at = '', prev_followers = 0, prev_views_7d = 0,
                                followers_delta = 0, views_7d_delta = 0, metrics_baseline_date = '', avatar_path = ''
                            WHERE id = ?
                            """,
                            (matched_real_url, int(account_id)),
                        )
                    acc_info["views_7d"] = 0
                    existing_url = matched_real_url
                    st = fetch_tiktok_stats(existing_url, cookie_str=existing_cookie)
                    healed_note = f" | 🔧 Đã tự nắn link chuẩn: {matched_real_url}"

            followers = int(st.get("follower_count") or 0)
            # Quét nhanh HTTP Embed chỉ đọc tối đa 10 video gần nhất -> KHÔNG ghi đè View 30D chuẩn đã quét từ TikTok Studio!
            views_7d = int(acc_info.get("views_7d") or 0)
            raw_vc = st.get("video_count")
            video_count = int(raw_vc) if raw_vc is not None else None
            canonical_url = st.get("canonical_url") or existing_url

            prev_status = (acc_info.get("status") or "").lower()
            if followers >= 10000:
                status = "graduated"
            elif prev_status in ("paused", "soaking", "graduated"):
                status = prev_status
            else:
                status = "ready"

            db_manager.update_account_metrics(
                account_id=account_id,
                followers=followers,
                views_7d=None,
                video_count=video_count,
                status=status,
                tiktok_url=canonical_url,
            )
            if st.get("avatar_url"):
                av_local = download_tiktok_avatar(st["avatar_url"], account_id)
                if av_local:
                    db_manager.update_account_avatar(account_id, av_local)
            vc_disp = video_count if video_count is not None else int(acc_info.get("video_count") or 0)
            return {
                "success": True,
                "account_id": account_id,
                "followers": followers,
                "views_7d": views_7d,
                "video_count": vc_disp,
                "status": status,
                "has_cookies": bool(existing_cookie),
                "recent_videos": st.get("recent_videos") or [],
                "message": f"Quét nhanh thành công: {followers:,} followers, {vc_disp:,} video, giữ nguyên View 30D{healed_note}",
            }
        except Exception as fast_err:
            logger.info(f"[FAST SYNC] Không quét được HTTP cho nick #{account_id} ({existing_url}): {fast_err}")
            return {
                "success": False,
                "account_id": account_id,
                "message": f"Không quét được HTTP: {fast_err}",
            }

    def _sync_account_direct_insight(
        self,
        account_id: int,
        acc_info: Dict[str, Any],
        existing_url: str,
        existing_cookie: str,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """
        Quét ẩn Followers + View 30D bằng HTTP trực tiếp (curl.exe qua VPN của nick) từ cookie DB.
        Trả về needs_gpm=True nếu cookie hết hạn/không có phiên -> caller fallback GPM Chrome.
        """
        from core.vpn_manager import detect_account_country

        def _aborted():
            return {
                "success": False,
                "account_id": account_id,
                "cancelled": True,
                "message": "Đã hủy quét",
            }

        if _is_cancelled(cancel_check):
            return _aborted()
        country_code = detect_account_country(acc_info)
        note_label = (acc_info.get("gpm_note") or acc_info.get("phone_note") or "").strip()
        if not self._cookie_has_session(existing_cookie):
            return {"needs_gpm": True, "reason": "cookie không có session đăng nhập"}

        if country_code != "VN":
            from core.uploader import vpn_engine as vpn_engine_mod

            if _is_cancelled(cancel_check):
                return _aborted()
            if not vpn_engine_mod.ensure_direct_http_split_helper_ready():
                return {
                    "needs_gpm": True,
                    "reason": "curl.exe chưa được cấu hình đi qua ExpressVPN Split Tunnel",
                }
            from core.vpn_manager import ensure_vpn_for_country, get_current_vpn_status

            vpn_guard = ensure_vpn_for_country(country_code, ma_note=note_label, cancel_check=cancel_check)
            if _is_cancelled(cancel_check):
                return _aborted()
            if not vpn_guard.get("success"):
                logger.warning(
                    f"[VPN GUARD] Blocked hidden scan for account {account_id} ({country_code}): "
                    f"{vpn_guard.get('message')}"
                )
                return {
                    "success": False,
                    "account_id": account_id,
                    "blocked_by_vpn": True,
                    "message": vpn_guard.get("message") or "Không bật được VPN cho nick",
                }
            if not get_current_vpn_status().get("connected"):
                return {
                    "success": False,
                    "account_id": account_id,
                    "blocked_by_vpn": True,
                    "message": f"⛔ CHẶN QUÉT ẨN! VPN chưa Connected cho [{note_label or account_id}] ({country_code}).",
                }

        direct = self.fetch_insight_direct_http(existing_cookie, cancel_check=cancel_check)
        if _is_cancelled(cancel_check):
            return _aborted()
        if not direct.get("ok"):
            # Cookie hết hạn / curl bị chặn / API lỗi -> fallback GPM Chrome (đã qua VPN guard ở trên)
            return {"needs_gpm": True, "reason": direct.get("error") or "cookie hết hạn"}

        studio_views = int(direct.get("views_30d") or 0)
        insight_views = studio_views
        insight_followers = direct.get("followers")

        # Cập nhật best-effort metadata (video_count, avatar, tự nắn link) qua Embed như luồng cũ.
        embed_res: Optional[Dict[str, Any]] = None
        try:
            embed_res = self._sync_account_fast_embed(account_id, acc_info, existing_url, existing_cookie)
        except Exception as embed_exc:
            logger.info(f"[HIDDEN SCAN] Embed metadata lỗi cho nick #{account_id}: {embed_exc}")
        if _is_cancelled(cancel_check):
            return _aborted()

        # Bù view thật của video đăng sau ngày Analytics chốt (TikTok lag 1-2 ngày)
        cutoff_ts = direct.get("views_30d_cutoff_ts")
        recent_videos = (embed_res or {}).get("recent_videos") if isinstance(embed_res, dict) else []
        live_added = 0
        live_added_videos = 0
        if cutoff_ts and recent_videos:
            insight_views, live_added, live_added_videos = self.adjust_views_30d_for_new_videos(
                studio_views, cutoff_ts, recent_videos
            )

        cur = db_manager.get_tiktok_account(account_id) or {}
        if insight_followers is not None:
            followers = int(insight_followers)
        elif isinstance(embed_res, dict) and embed_res.get("followers") is not None:
            followers = int(embed_res["followers"])
        else:
            followers = int(cur.get("followers") or acc_info.get("followers") or 0)

        prev_status = (cur.get("status") or acc_info.get("status") or "").lower()
        if followers >= 10000:
            status = "graduated"
        elif prev_status in ("paused", "soaking", "graduated"):
            status = prev_status
        else:
            status = "ready"

        db_manager.update_account_metrics(
            account_id=account_id,
            followers=followers,
            views_30d=insight_views,
            status=status,
        )
        vc_disp = int(cur.get("video_count") or acc_info.get("video_count") or 0)
        msg = f"Quét ẩn HTTP: {followers:,} followers, View 30D: {insight_views:,}"
        if live_added > 0:
            msg += f" (Studio {studio_views:,} + {live_added:,} view {live_added_videos} video mới)"
        return {
            "success": True,
            "account_id": account_id,
            "followers": followers,
            "views_7d": insight_views,
            "views_30d_studio": studio_views,
            "views_30d_live_added": live_added,
            "views_30d_live_added_videos": live_added_videos,
            "video_count": vc_disp,
            "status": status,
            "has_cookies": True,
            "hidden_direct": True,
            "message": msg,
        }

    def sync_account(
        self,
        account_id: int,
        gpm_id: str,
        close_browser_after: bool = False,
        force_gpm: bool = False,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """
        Complete end-to-end sync workflow for a single TikTok account:
        - Hidden HTTP Path (force_gpm=False, có cookie DB): gọi API insight trực tiếp bằng curl.exe
          qua VPN của nick để lấy Followers + View 30D, KHÔNG mở Chrome/GPM.
          Cookie hết hạn/không có phiên -> tự fallback mở GPM Chrome để làm mới cookie.
        - Legacy Fast Path (không có cookie): HTTP Embed cập nhật Followers, giữ nguyên View 30D.
        - Browser Path (force_gpm=True hoặc fallback): mở GPM profile (VPN guard), lấy cookie + chỉ số.
        - cancel_check: callable trả True khi người dùng bấm Dừng / đóng tool -> dừng sớm an toàn.
        """
        def _aborted():
            return {
                "success": False,
                "account_id": account_id,
                "cancelled": True,
                "message": "Đã hủy quét",
            }

        if _is_cancelled(cancel_check):
            return _aborted()
        acc_info = db_manager.get_tiktok_account(account_id) or {}
        existing_url = (acc_info.get("tiktok_url") or "").strip()
        existing_cookie = (acc_info.get("cookies") or "").strip()

        # CHẾ ĐỘ QUÉT ẨN (force_gpm=False): ưu tiên HTTP trực tiếp + cookie DB (fallback GPM nếu cookie hết hạn)
        if not force_gpm:
            if not existing_url:
                return {
                    "success": False,
                    "account_id": account_id,
                    "message": "Chưa có Link Kênh TikTok (Hãy điền link hoặc chọn '🍪 Lấy Cookie từ GPM')",
                }
            if not existing_cookie:
                return self._sync_account_fast_embed(account_id, acc_info, existing_url, existing_cookie)

            direct_res = self._sync_account_direct_insight(
                account_id, acc_info, existing_url, existing_cookie, cancel_check=cancel_check
            )
            if _is_cancelled(cancel_check):
                return _aborted()
            if not direct_res.get("needs_gpm"):
                return direct_res

            logger.info(
                f"[HIDDEN SCAN] Nick #{account_id}: cookie không dùng được ({direct_res.get('reason')}) -> fallback GPM Chrome"
            )
            acc_info = db_manager.get_tiktok_account(account_id) or acc_info
            existing_url = (acc_info.get("tiktok_url") or existing_url).strip()
            existing_cookie = (acc_info.get("cookies") or existing_cookie).strip()
            if not existing_url:
                return {
                    "success": False,
                    "account_id": account_id,
                    "message": "Chưa có Link Kênh TikTok để fallback GPM",
                }

        # 0. IP Protection Guard: Ensure foreign accounts NEVER open GPM with VN IP
        from core.vpn_manager import detect_account_country, ensure_vpn_for_country
        country_code = detect_account_country(acc_info)
        note_label = (acc_info.get("gpm_note") or acc_info.get("phone_note") or "").strip()
        if country_code != "VN":
            vpn_guard = ensure_vpn_for_country(country_code, ma_note=note_label, cancel_check=cancel_check)
            if _is_cancelled(cancel_check):
                return _aborted()
            if not vpn_guard.get("success"):
                logger.warning(f"[VPN GUARD] Blocked sync for account {account_id} ({country_code}): {vpn_guard.get('message')}")
                return {
                    "success": False,
                    "blocked_by_vpn": True,
                    "message": vpn_guard.get("message")
                }

        if _is_cancelled(cancel_check):
            return _aborted()
        gpm_res = self.gpm.start_profile(gpm_id)
        if not gpm_res.get("success"):
            return {
                "success": False,
                "message": gpm_res.get("message", "Không thể khởi động profile GPM")
            }

        remote_addr = gpm_res.get("remote_debugging_address")
        driver_path = gpm_res.get("driver_path")

        if not remote_addr:
            return {
                "success": False,
                "message": "GPM không trả về địa chỉ remote debugging (CDP)"
            }

        driver = None
        blocked_ip_leak = False
        try:
            driver = self.gpm.connect_selenium_cdp(remote_addr, driver_path=driver_path)
            if country_code != "VN":
                from core.uploader.vpn_engine import verify_chrome_vpn_ip
                if not verify_chrome_vpn_ip(driver, ma_note=note_label or country_code):
                    blocked_ip_leak = True
                    return {
                        "success": False,
                        "blocked_by_vpn": True,
                        "message": f"⛔ CHẶN VÀO TIKTOK! Chrome GPM của [{note_label or account_id}] chưa nhận IP VPN nước ngoài.",
                    }
            metrics = self.scrape_metrics_from_driver(driver)

            cookies = metrics.get("cookies", "") or existing_cookie
            detected_url = metrics.get("tiktok_url") or existing_url
            followers = int(metrics.get("followers", 0) or 0)
            views_7d = int(metrics.get("views_30d", metrics.get("views_7d", 0)) or 0)
            views_verified = bool(metrics.get("views_30d_verified"))
            video_count: Optional[int] = None

            # Nếu đã lấy được link kênh từ GPM mà DOM Studio chưa hiện số, quét bồi qua Embed (không ghi đè View 30D đã xác thực)
            if detected_url and followers == 0:
                try:
                    st = fetch_tiktok_stats(detected_url, cookie_str=cookies)
                    if followers == 0:
                        followers = int(st.get("follower_count") or 0)
                    if st.get("video_count") is not None:
                        video_count = int(st["video_count"])
                    detected_url = st.get("canonical_url") or detected_url
                    if st.get("avatar_url"):
                        av_local = download_tiktok_avatar(st["avatar_url"], account_id)
                        if av_local:
                            db_manager.update_account_avatar(account_id, av_local)
                except Exception:
                    pass

            current_acc = db_manager.get_tiktok_account(account_id) or {}
            prev_status = (current_acc.get("status") or "").lower()

            if followers >= 10000:
                status = "graduated"
            elif prev_status in ("paused", "soaking", "graduated"):
                status = prev_status
            else:
                status = metrics.get("status", "ready")

            db_manager.update_account_metrics(
                account_id=account_id,
                followers=followers,
                views_30d=views_7d if views_verified else None,
                video_count=video_count,
                cookies=cookies if cookies else None,
                status=status,
                tiktok_url=detected_url or None
            )

            return {
                "success": True,
                "account_id": account_id,
                "followers": followers,
                "views_7d": views_7d if views_verified else int(current_acc.get("views_7d") or 0),
                "status": status,
                "has_cookies": bool(cookies),
                "message": f"Đồng bộ: {followers:,} followers, " + (f"View 30D: {views_7d:,}" if views_verified else "chưa đọc được View 30D, giữ số cũ")
            }

        except Exception as e:
            logger.error(f"Lỗi trong quá trình sync_account {account_id}: {e}")
            db_manager.update_tiktok_account(account_id, status="error")
            return {
                "success": False,
                "account_id": account_id,
                "message": f"Lỗi kết nối trình duyệt: {str(e)}"
            }
        finally:
            should_close = close_browser_after or blocked_ip_leak or driver is None
            if driver is not None and should_close:
                try:
                    driver.quit()
                except Exception:
                    pass
            if should_close:
                try:
                    self.gpm.stop_profile(gpm_id)
                except Exception:
                    pass


# Global singleton instance
tiktok_metrics_collector = TikTokMetricsCollector()
