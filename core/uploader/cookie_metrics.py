# -*- coding: utf-8 -*-
"""
tiktok_cookie_helper.py (Tool Up Xào Edition)
Tự động thu thập, lưu trữ và quản lý Cookie TikTok Full quyền (CDP Network.getAllCookies)
từ lần đầu tiên đăng video kênh đó trên GPM-Login, phục vụ quét Follow và View 30D.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

from data.db_manager import db_manager


def extract_tiktok_cookies_from_driver(driver) -> Tuple[str, str, int, bool]:
    """
    Trích xuất toàn bộ cookie của TikTok (full quyền) từ trình duyệt Chrome GPM qua CDP.
    Trả về: (cookie_header_str, cookie_json_str, cookie_count, has_session)
    """
    if not driver:
        return "", "[]", 0, False

    all_cookies = []
    # 1. Lấy qua CDP Network.getAllCookies (Full quyền: HttpOnly + Secure + Session + ttwid)
    try:
        cdp_res = driver.execute_cdp_cmd("Network.getAllCookies", {})
        if isinstance(cdp_res, dict) and "cookies" in cdp_res:
            all_cookies = cdp_res["cookies"]
    except Exception:
        all_cookies = []

    # 2. Fallback: Selenium get_cookies()
    if not all_cookies:
        try:
            all_cookies = driver.get_cookies() or []
        except Exception:
            all_cookies = []

    if not all_cookies:
        return "", "[]", 0, False

    tiktok_cookies = []
    for c in all_cookies:
        dom = str(c.get("domain") or "").strip().lower()
        if "tiktok.com" in dom:
            tiktok_cookies.append(c)

    if not tiktok_cookies:
        return "", "[]", 0, False

    parts = []
    for c in tiktok_cookies:
        k = c.get("name")
        v = c.get("value")
        if k and v is not None:
            parts.append(f"{k}={v}")

    cookie_header_str = "; ".join(parts)
    cookie_json_str = json.dumps(tiktok_cookies, ensure_ascii=False)
    has_session = any(c.get("name") in ("sessionid", "sessionid_ss", "sid_tt", "sid_guard") for c in tiktok_cookies)

    return cookie_header_str, cookie_json_str, len(tiktok_cookies), has_session


_JS_FETCH_PASSPORT_USERNAME = """
const done = arguments[arguments.length - 1];
const timer = setTimeout(() => done(''), 2200);
try {
    fetch('https://www.tiktok.com/passport/web/account/info/', {credentials: 'include'})
        .then(r => r.json())
        .then(j => {
            clearTimeout(timer);
            const d = (j && j.data) ? j.data : {};
            done(String(d.username || d.unique_id || '').trim());
        })
        .catch(() => { clearTimeout(timer); done(''); });
} catch (e) {
    clearTimeout(timer);
    done('');
}
"""


def extract_tiktok_url_from_driver(driver) -> str:
    """Tự động dò chính xác 100% link kênh TikTok (@username) của nick đang đăng nhập trên GPM Chrome."""
    if not driver:
        return ""
    try:
        cur_u = (driver.current_url or "").lower()
        if "tiktok.com" not in cur_u:
            return ""
    except Exception:
        return ""

    # 1. Ưu tiên cao nhất: Hỏi trực tiếp API phiên đăng nhập nội bộ /passport/web/account/info/ (~80ms, chuẩn 100%)
    try:
        driver.set_script_timeout(3)
        uname = str(driver.execute_async_script(_JS_FETCH_PASSPORT_USERNAME) or "").strip().lstrip("@")
        if uname and re.fullmatch(r"[A-Za-z0-9._]{2,64}", uname):
            return f"https://www.tiktok.com/@{uname}"
    except Exception:
        pass

    # 2. Fallback DOM trên trang TikTok Studio / Creator Center
    try:
        if "tiktokstudio" in cur_u or "creator-center" in cur_u:
            from selenium.webdriver.common.by import By
            for a in driver.find_elements(By.CSS_SELECTOR, "a[href*='/@']"):
                href = (a.get_attribute("href") or "").strip()
                m_u = re.search(r"https?://(?:www\.)?tiktok\.com/@([A-Za-z0-9._]+)", href)
                if m_u:
                    return f"https://www.tiktok.com/@{m_u.group(1)}"
            page_src = driver.page_source or ""
            m_uid = re.search(r'"uniqueId"\s*:\s*"([A-Za-z0-9._]+)"', page_src)
            if m_uid:
                return f"https://www.tiktok.com/@{m_uid.group(1)}"
    except Exception:
        pass
    return ""


def find_account_by_note(ma_note: str) -> Optional[Dict[str, Any]]:
    """Tìm tài khoản trong bảng tiktok_accounts của Tool Up Xào theo Note GPM / Mã Note ĐT / GPM ID."""
    clean = str(ma_note or "").strip().upper()
    if not clean:
        return None
    suffix = clean.split("-", 1)[1] if "-" in clean else clean
    for acc in db_manager.get_all_tiktok_accounts():
        gpm_n = (acc.get("gpm_note") or "").strip().upper()
        phone_n = (acc.get("phone_note") or "").strip().upper()
        gpm_id = (acc.get("gpm_id") or "").strip().upper()
        if clean in (gpm_n, phone_n, gpm_id):
            return acc
        # Khớp hậu tố số máy (ví dụ PK-27-2 <-> US-27-2)
        if suffix and len(suffix) >= 3:
            if (gpm_n.endswith(f"-{suffix}") or phone_n.endswith(f"-{suffix}")):
                return acc
    return None


def has_cookie_for_note(note: str, db_instance=None) -> bool:
    acc = find_account_by_note(note)
    if not acc:
        return False
    return bool(str(acc.get("cookies") or "").strip())


def get_cookie_for_note(note: str, db_instance=None) -> str:
    acc = find_account_by_note(note)
    if not acc:
        return ""
    return str(acc.get("cookies") or "").strip()


def save_cookie_for_note(
    note: str,
    cookie_str: str,
    cookie_json: str = "",
    tiktok_url: str = "",
    db_instance=None
) -> bool:
    """Lưu Cookie (và Link TikTok nếu có) vào bảng tiktok_accounts của Tool Up Xào."""
    acc = find_account_by_note(note)
    if not acc:
        return False
    clean_cookie = str(cookie_str or cookie_json or "").strip()
    if not clean_cookie:
        return False

    new_url = (tiktok_url or "").strip() or (acc.get("tiktok_url") or "").strip()
    db_manager.update_tiktok_account(
        account_id=acc["id"],
        cookies=clean_cookie,
        tiktok_url=new_url if new_url else None,
    )
    return True


def clear_cookie_for_note(note: str, db_instance=None) -> bool:
    acc = find_account_by_note(note)
    if not acc:
        return False
    return db_manager.update_tiktok_account(acc["id"], cookies="")


def auto_save_cookie_if_missing(ma_note: str, driver, db_instance=None, log_func=None) -> bool:
    """
    TỰ ĐỘNG LẤY COOKIE + LINK KÊNH Ở LẦN ĐẦU TIÊN UP KÊNH ĐÓ:
    1. Tìm nick trong bảng tiktok_accounts (Quản Lý Nick).
    2. Nếu nick chưa có Cookie (hoặc chưa có Link TikTok @username):
       - Hút Full Cookie qua CDP Network.getAllCookies (0.1s ngay trên tab TikTok Studio đang mở).
       - Dò Link TikTok (@username) nếu chưa có.
       - Lưu ngay vào SQLite và kích hoạt quét ngầm Follow lần đầu!
    """
    clean_n = str(ma_note or "").strip().upper()
    if not clean_n or not driver:
        return False

    acc = find_account_by_note(clean_n)
    if not acc:
        return False

    existing_cookie = str(acc.get("cookies") or "").strip()
    existing_url = str(acc.get("tiktok_url") or "").strip()

    def _log(msg: str):
        if log_func:
            if hasattr(log_func, "emit"):
                log_func.emit(msg)
            elif callable(log_func):
                log_func(msg)

    def _handle_of(u: str) -> str:
        m = re.search(r"/@([A-Za-z0-9._]+)", u or "")
        return m.group(1).lower() if m else ""

    live_url = extract_tiktok_url_from_driver(driver)
    url_mismatched = bool(
        live_url and existing_url and _handle_of(live_url) and _handle_of(live_url) != _handle_of(existing_url)
    )

    if existing_cookie and existing_url and not url_mismatched:
        return False

    try:
        cookie_header, cookie_json, count, has_session = extract_tiktok_cookies_from_driver(driver)
        detected_url = live_url or existing_url

        if count > 0 or detected_url:
            cookie_to_save = cookie_header or existing_cookie
            if url_mismatched:
                _log(
                    f"🔧 [TỰ ĐỘNG NẮN LINK] Phát hiện kênh thật trong GPM [{clean_n}] là {live_url} "
                    f"(đang lưu lệch: {existing_url}) -> Đã tự khớp lại chuẩn!"
                )
                try:
                    with db_manager.get_connection() as conn:
                        conn.execute(
                            """
                            UPDATE tiktok_accounts
                            SET followers = 0, views_7d = 0, views_30d_checked_at = '', prev_followers = 0, prev_views_7d = 0,
                                studio_views_7d = NULL, studio_views_7d_checked_at = '', auto_swap_pending_at = '',
                                followers_delta = 0, views_7d_delta = 0, metrics_baseline_date = '', avatar_path = ''
                            WHERE id = ?
                            """,
                            (int(acc["id"]),),
                        )
                except Exception:
                    pass
            db_manager.update_tiktok_account(
                account_id=acc["id"],
                cookies=cookie_to_save if cookie_to_save else None,
                tiktok_url=detected_url if detected_url else None,
            )
            if count > 0 and not existing_cookie:
                session_tag = " (Full Session)" if has_session else ""
                url_tag = f" | Kênh: {detected_url}" if detected_url else ""
                _log(f"🍪 [AUTO COOKIE] Đã tự động lấy {count} Cookie TikTok lần đầu cho [{clean_n}]{session_tag}{url_tag}!")

            if detected_url:
                def _bg_metrics(aid: int, t_url: str, c_str: str):
                    try:
                        from core.tiktok_metrics import fetch_tiktok_stats
                        st = fetch_tiktok_stats(t_url, cookie_str=c_str)
                        fl = int(st.get("follower_count") or 0)
                        db_manager.update_account_metrics(
                            account_id=aid,
                            followers=fl,
                            tiktok_url=st.get("canonical_url") or t_url,
                        )
                    except Exception:
                        pass

                threading.Thread(
                    target=_bg_metrics,
                    args=(acc["id"], detected_url, cookie_to_save),
                    daemon=True,
                ).start()
            return True
    except Exception:
        pass

    return False


class UploadInsights:
    def __init__(self, note, log, on_saved=None):
        self.note = note
        self.log = log
        self.on_saved = on_saved
        self.started = False
        self.pending = False
        self.saved = False
        self.account = None
        self.next_poll = 0.0

    def start(self, driver):
        if self.started:
            return
        self.started = True
        try:
            from core.tiktok_metrics import tiktok_metrics_collector
            self.account = db_manager.find_account_by_note(self.note)
            tiktok_metrics_collector.start_upload_insights(driver)
            self.pending = True
            self.log(f"📊 [CHECK STUDIO] [{self.note}] Đang quét ngầm View 30D và 7D trong lúc Up...")
        except Exception as exc:
            self.log(f"⚠️ [CHECK STUDIO] [{self.note}] Sẽ quét lại sau đăng: {exc}")

    def poll(self, driver):
        if not self.pending or time.monotonic() < self.next_poll:
            return
        self.next_poll = time.monotonic() + 0.5
        try:
            result = driver.execute_script("return window.__autoTTInsights;")
            if result is None:
                return
            self.pending = False
            from core.tiktok_metrics import tiktok_metrics_collector
            metrics = tiktok_metrics_collector.parse_studio_insight_metrics(result)
            views = metrics["views_30d"]
            weekly = metrics["views_7d"]
            followers = metrics["followers"]
            if views is None and weekly is None:
                data = result.get("data") if isinstance(result, dict) else None
                if isinstance(data, dict):
                    history = data.get("vv_history", data.get("video_views"))
                    reason = f"{len(history)}/30 mục, kỳ hoặc giá trị không hợp lệ" if isinstance(history, list) else "thiếu lịch sử lượt xem video"
                else:
                    reason = "không có phản hồi hợp lệ"
                self.log(f"⚠️ [CHECK STUDIO] [{self.note}] {reason}, sẽ thử lại sau đăng")
                return
            account = self.account
            if not account:
                return
            saved = db_manager.update_account_metrics(
                account_id=account["id"], followers=followers, views_30d=views,
                studio_views_7d=weekly, expected_source_id=account.get("youtube_channel_id"),
                status="graduated" if followers is not None and followers >= 10000 else None,
            )
            if saved:
                self.saved = views is not None
                summary = f"View 30D: {views:,}" if views is not None else "Chưa xác minh View 30D"
                if not self.saved:
                    summary += ", sẽ thử lại sau đăng"
                if weekly is not None:
                    summary += f" | View 7D: {weekly:,}"
                self.log(f"✅ [CHECK STUDIO] [{self.note}] API | {summary}")
                if self.on_saved:
                    self.on_saved(self.note)
                if views is not None:
                    _analyze_studio_views(account["id"], views)
        except Exception as exc:
            self.pending = False
            self.log(f"⚠️ [CHECK STUDIO] [{self.note}] Lỗi quét ngầm: {exc}")


def _analyze_studio_views(account_id, views):
    if views >= 50000:
        try:
            from core.ai_niche_analyzer import trigger_auto_analyze_viral_tiktok
            trigger_auto_analyze_viral_tiktok(account_id, min_views_7d=50000)
        except Exception:
            pass


def auto_check_studio_metrics_after_upload(ma_note: str, driver, log_func=None, *, upload_account=None) -> bool:
    """
    Tiện đang bật VPN + mở Chrome GPM sau khi đăng xong toàn bộ các Part:
    vào thẳng TikTok Studio Overview (https://www.tiktok.com/tiktokstudio?lang=en)
    để đọc Follow, View 30D, link kênh @username và Cookie mới nhất,
    rồi lưu thẳng vào SQLite (tiktok_accounts).
    """
    if not driver or not ma_note:
        return False

    def _log(msg: str):
        if log_func:
            if hasattr(log_func, "emit"):
                log_func.emit(msg)
            elif callable(log_func):
                log_func(msg)

    clean_n = str(ma_note).strip()
    try:
        if upload_account:
            acc = db_manager.get_tiktok_account(upload_account["id"])
        else:
            acc = db_manager.find_account_by_note(clean_n)
            if not acc:
                acc = next((row for row in db_manager.get_all_tiktok_accounts()
                            if (row.get("gpm_id") or "").strip().casefold() == clean_n.casefold()), None)
    except Exception as exc:
        _log(f"⚠️ [CHECK STUDIO] [{clean_n}] Lỗi đọc tài khoản: {exc}")
        return False

    if not acc:
        _log(f"⚠️ [CHECK STUDIO] Không tìm thấy tài khoản [{clean_n}]")
        return False

    aid = int(acc["id"])
    existing_url = str(acc.get("tiktok_url") or "").strip()
    existing_cookie = str(acc.get("cookies") or "").strip()

    try:
        _log(f"📊 [CHECK STUDIO] [{clean_n}] Đang quét Follow, View 30D và 7D...")
        live_url = extract_tiktok_url_from_driver(driver)

        # Điều hướng về trang chủ TikTok Studio (đủ ngữ cảnh cookie để gọi insight API 30 ngày & dự phòng DOM Analytics)
        try:
            driver.get("https://www.tiktok.com/tiktokstudio?lang=en")
            time.sleep(2.5)
        except Exception:
            pass

        from core.tiktok_metrics import (
            tiktok_metrics_collector,
            fetch_tiktok_stats,
            download_tiktok_avatar,
        )

        metrics = tiktok_metrics_collector.scrape_metrics_from_driver(driver)
        if metrics.get("status") in ("error", "expired"):
            _log(f"⚠️ [CHECK STUDIO] [{clean_n}] {metrics.get('message')} | Giữ nguyên View 30D")
            return False
        cookies = metrics.get("cookies") or existing_cookie
        detected_url = live_url or metrics.get("tiktok_url") or existing_url
        followers = int(metrics.get("followers") or 0)
        views_30d = metrics.get("views_30d") if metrics.get("views_30d_verified") else None
        weekly = metrics.get("studio_views_7d")
        video_count = None

        # Bổ sung/fallback qua HTTP Embed cho Follow / video_count / avatar (KHÔNG ghi đè View 30D đã xác thực từ Studio)
        if detected_url and (followers == 0 or not acc.get("avatar_path")):
            try:
                st = fetch_tiktok_stats(detected_url, cookie_str=cookies)
                if followers == 0:
                    followers = int(st.get("follower_count") or 0)
                if st.get("video_count") is not None:
                    video_count = int(st["video_count"])
                detected_url = st.get("canonical_url") or detected_url
                if st.get("avatar_url") and not acc.get("avatar_path"):
                    av_local = download_tiktok_avatar(st["avatar_url"], aid)
                    if av_local:
                        db_manager.update_account_avatar(aid, av_local)
            except Exception:
                pass

        prev_status = str(acc.get("status") or "").lower()
        if followers >= 10000:
            status = "graduated"
        elif prev_status in ("paused", "soaking", "graduated"):
            status = prev_status
        else:
            status = metrics.get("status") or "ready"

        saved = db_manager.update_account_metrics(
            account_id=aid,
            followers=followers or None,
            views_30d=views_30d,
            studio_views_7d=weekly,
            expected_source_id=(upload_account or acc).get("youtube_channel_id"),
            video_count=video_count,
            cookies=cookies if cookies else None,
            status=status,
            tiktok_url=detected_url or None,
        )
        if not saved:
            _log(f"⚠️ [CHECK STUDIO] [{clean_n}] Không lưu được chỉ số")
            return False
        if views_30d is None:
            detail = f" | View 7D: {weekly:,}" if weekly is not None else ""
            _log(f"⚠️ [CHECK STUDIO] [{clean_n}] Không đọc được View 30D, giữ nguyên số cũ{detail}")
            return weekly is not None
        _log(
            f"✅ [CHECK STUDIO] [{clean_n}] {metrics.get('views_30d_source', 'Studio')} | Follow: {followers:,} | View 30D: {views_30d:,}"
            + (f" | View 7D: {weekly:,}" if weekly is not None else "")
            + (f" | Kênh: {detected_url}" if detected_url else "")
        )
        _analyze_studio_views(aid, views_30d)
        return True
    except Exception as e:
        _log(f"⚠️ [CHECK STUDIO] Bỏ qua quét chỉ số sau đăng ({e})")
        return False
