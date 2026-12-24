# -*- coding: utf-8 -*-
"""
AI Niche & Viral Key-Pivot Analyzer (`core/ai_niche_analyzer.py`)
1. Đọc mẫu video của 1 link Kênh YouTube nguồn -> AI phân tích chủ đề/ngách, nội dung chính & từ khóa tìm kênh tương tự.
2. Đọc mẫu video + view của 1 Kênh TikTok đang nổ view to -> AI phân tích kênh hợp nội dung gì & đề xuất từ khóa bẻ key
   để tìm thêm nguồn YouTube mới (đồng thời gợi ý nguồn trong Kho Dự Phòng khớp nhất).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from config.settings import load_app_settings
from core.ai_title_writer import invoke_ai_text
from core.tiktok_metrics import _http_get_html_impersonated, get_shared_safe_browser_cookie, _normalize_cookie_header, _SENSITIVE_COOKIE_KEYS
from data.db_manager import db_manager


def _parse_json_object(raw_text: str) -> Dict[str, Any]:
    """Trích xuất JSON object sạch từ phản hồi AI (chịu được markdown ```json ... ``` hoặc chữ thừa)."""
    txt = str(raw_text or "").strip()
    if not txt:
        return {}
    # Thử tìm khối ```json ... ```
    m_fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, re.DOTALL | re.IGNORECASE)
    if m_fence:
        try:
            obj = json.loads(m_fence.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    # Thử cắt từ dấu { đầu tiên đến } cuối cùng
    i1 = txt.find("{")
    i2 = txt.rfind("}")
    if i1 >= 0 and i2 > i1:
        try:
            obj = json.loads(txt[i1 : i2 + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def fetch_youtube_channel_sample(
    channel_url: str,
    yt_id: Optional[int] = None,
    limit: int = 12,
) -> Dict[str, Any]:
    """
    Lấy nhanh tên kênh + mô tả + danh sách ~12 tiêu đề video gần nhất của nguồn YouTube.
    Ưu tiên đọc từ cache `youtube_videos` trong DB (0ms), nếu chưa đủ thì gọi yt-dlp `--flat-playlist`.
    """
    titles: List[str] = []
    channel_name = ""
    description = ""

    if yt_id:
        try:
            with db_manager.get_connection() as conn:
                rows = conn.execute(
                    "SELECT title_original FROM youtube_videos WHERE youtube_channel_id = ? AND is_excluded = 0 ORDER BY position_idx ASC, discovered_at DESC LIMIT ?",
                    (int(yt_id), int(limit)),
                ).fetchall()
                titles = [str(r["title_original"]).strip() for r in rows if r["title_original"]]
        except Exception:
            pass

    clean_url = str(channel_url or "").strip().rstrip("/")
    if clean_url and len(titles) < 5:
        probe_url = clean_url
        if not any(probe_url.lower().endswith(s) for s in ("/videos", "/shorts", "/streams")):
            probe_url = probe_url + "/videos"

        try:
            import yt_dlp
            ydl_opts = {
                "extract_flat": True,
                "playlistend": int(limit),
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "socket_timeout": 15,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                data = ydl.extract_info(probe_url, download=False) or {}
            if isinstance(data, dict):
                channel_name = str(data.get("channel") or data.get("uploader") or data.get("title") or "").strip()
                description = str(data.get("description") or "").strip()[:350]
                entries = data.get("entries") or []
                for e in entries:
                    if isinstance(e, dict):
                        t = str(e.get("title") or "").strip()
                        if t and t not in titles:
                            titles.append(t)
        except Exception:
            pass

    return {
        "channel_name": channel_name,
        "description": description,
        "titles": titles[:limit],
    }


def fetch_tiktok_channel_sample(tiktok_url: str, cookie_str: str = "") -> Dict[str, Any]:
    """
    Đọc nhanh danh sách video gần nhất + lượt xem + caption của kênh TikTok qua trang Embed công khai
    (0% GPM, 0% VPN, lọc sạch sessionid để an toàn tuyệt đối).
    """
    target = str(tiktok_url or "").strip()
    if not target:
        return {"username": "", "nickname": "", "followers": 0, "videos": []}

    m = re.search(r"@([a-zA-Z0-9_.-]+)", target)
    username = m.group(1) if m else target.rstrip("/").split("/")[-1].lstrip("@")
    if not username:
        return {"username": "", "nickname": "", "followers": 0, "videos": []}

    norm_cookie = _normalize_cookie_header(cookie_str or "")
    safe_cookie = ""
    if norm_cookie:
        safe_parts = [
            x.strip() for x in norm_cookie.split(";")
            if "=" in x and x.split("=", 1)[0].strip() not in _SENSITIVE_COOKIE_KEYS
        ]
        safe_cookie = "; ".join(safe_parts)
    if not safe_cookie or "ttwid" not in safe_cookie:
        safe_cookie = get_shared_safe_browser_cookie()

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.google.com/",
    }
    if safe_cookie:
        headers["Cookie"] = safe_cookie

    try:
        html = _http_get_html_impersonated(f"https://www.tiktok.com/embed/@{username}", headers=headers, timeout=12)
        m_json = re.search(r'<script id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>', html, re.DOTALL)
        if not m_json:
            return {"username": f"@{username}", "nickname": "", "followers": 0, "videos": []}
        data = json.loads(m_json.group(1))
        source_data = data.get("source", {}).get("data", {})
        for _, val in source_data.items():
            if isinstance(val, dict) and "userInfo" in val:
                uinfo = val["userInfo"]
                vlist = val.get("videoList") or []
                vids = []
                for v in vlist:
                    vids.append({
                        "desc": str(v.get("desc") or "").strip()[:180],
                        "plays": int(v.get("playCount") or 0),
                        "likes": int(v.get("diggCount") or 0),
                    })
                vids.sort(key=lambda x: x["plays"], reverse=True)
                return {
                    "username": f"@{uinfo.get('uniqueId') or username}",
                    "nickname": str(uinfo.get("nickname") or "").strip(),
                    "followers": int(uinfo.get("followerCount") or 0),
                    "videos": vids[:10],
                }
    except Exception:
        pass
    return {"username": f"@{username}", "nickname": "", "followers": 0, "videos": []}


def analyze_youtube_source(
    yt_row: Dict[str, Any],
    timeout_sec: int = 45,
    log_func: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    AI đọc kênh YouTube nguồn -> trả về & lưu vào DB:
    - ai_niche: Nhãn ngách ngắn gọn (VD: 'Kể chuyện Reddit / Gia đình')
    - ai_summary: Tóm tắt nội dung kênh làm gì, tệp người xem, kiểu kể chuyện
    - ai_keywords: 5 từ khóa tìm kênh YouTube tương tự để mở rộng nguồn
    """
    yt_id = int(yt_row["id"])
    ch_name = str(yt_row.get("name") or "").strip()
    ch_url = str(yt_row.get("channel_url") or "").strip()
    cc = str(yt_row.get("country_code") or "US").upper()

    if log_func:
        log_func(f"🔍 Đang đọc mẫu video của nguồn YouTube: {ch_name or ch_url}...")

    sample = fetch_youtube_channel_sample(ch_url, yt_id=yt_id, limit=12)
    real_name = ch_name or sample.get("channel_name") or ch_url
    titles = sample.get("titles") or []
    desc = sample.get("description") or ""

    titles_block = "\n".join(f"- {t}" for t in titles) if titles else "(Chưa lấy được danh sách tiêu đề video, hãy phân tích dựa trên tên kênh & URL)"

    prompt = (
        "Bạn là chuyên gia nghiên cứu ngách nội dung YouTube -> TikTok Reup/Cắt Part.\n"
        f"Thông tin kênh YouTube nguồn:\n"
        f"- Tên kênh: {real_name}\n"
        f"- Link: {ch_url}\n"
        f"- Quốc gia mục tiêu: {cc}\n"
        f"- Mô tả kênh: {desc or '(trống)'}\n"
        f"- Các tiêu đề video gần đây:\n{titles_block}\n\n"
        "Hãy phân tích và CHỈ TRẢ VỀ ĐÚNG 1 JSON OBJECT hợp lệ (không giải thích thêm bên ngoài JSON) với 3 trường:\n"
        '{\n'
        '  "niche": "Nhãn chủ đề ngắn gọn bằng tiếng Việt (3-7 từ, VD: Kể chuyện Reddit / Drama gia đình)",\n'
        '  "summary": "Tóm tắt thực chiến bằng tiếng Việt (1-2 câu): kênh này làm nội dung gì, điểm hút view là gì, hợp khán giả nào.",\n'
        '  "keywords": "5 từ khóa tìm kiếm trên YouTube (đúng ngôn ngữ của kênh/quốc gia mục tiêu, ngăn cách bằng dấu phẩy) để tìm thêm các kênh nguồn tương tự"\n'
        "}\n"
    )

    if log_func:
        log_func(f"🧠 Đang gửi AI phân tích chủ đề kênh [{real_name}]...")

    ok, raw, info = invoke_ai_text(prompt, timeout_sec=timeout_sec, log_func=log_func)
    if not ok:
        return {"ok": False, "error": info}

    parsed = _parse_json_object(raw)
    niche = str(parsed.get("niche") or "").strip()
    summary = str(parsed.get("summary") or "").strip()
    keywords = parsed.get("keywords") or ""
    if isinstance(keywords, list):
        keywords = ", ".join(str(x).strip() for x in keywords if str(x).strip())
    else:
        keywords = str(keywords).strip()

    if not niche:
        niche = raw.splitlines()[0][:80].strip()
    if not summary:
        summary = raw[:300].strip()

    db_manager.update_youtube_channel_ai_analysis(yt_id, niche, summary, keywords)
    return {
        "ok": True,
        "yt_id": yt_id,
        "ai_niche": niche,
        "ai_summary": summary,
        "ai_keywords": keywords,
        "engine": info,
    }


def analyze_viral_tiktok_account(
    acc_row: Dict[str, Any],
    all_yt_channels: Optional[List[Dict[str, Any]]] = None,
    timeout_sec: int = 45,
    log_func: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    AI phân tích 1 kênh TikTok (đặc biệt các kênh đang nổ View 7d to):
    - Đọc video thực tế đang ăn view trên kênh TikTok + nguồn YouTube đang gắn.
    - Trả về & lưu DB:
      + ai_content_fit: Kênh này hợp nội dung gì / tại sao nổ view / tệp người xem.
      + ai_key_suggestions: Danh sách từ khóa bẻ key tìm nguồn YouTube mới + gợi ý nguồn dự phòng khớp nhất.
    """
    aid = int(acc_row["id"])
    note = str(acc_row.get("gpm_note") or acc_row.get("phone_note") or f"Nick #{aid}").strip()
    cc = str(acc_row.get("country_code") or acc_row.get("group_country_code") or "US").upper()
    tt_url = str(acc_row.get("tiktok_url") or "").strip()
    followers = int(acc_row.get("followers") or 0)
    views_7d = int(acc_row.get("views_7d") or 0)
    yt_name = str(acc_row.get("source_group_name") or "").strip()
    yt_url = str(acc_row.get("youtube_channel_url") or "").strip()
    yt_id = acc_row.get("youtube_channel_id")

    if all_yt_channels is None:
        all_yt_channels = db_manager.list_youtube_channels()

    linked_yt = None
    reserve_niches: List[str] = []
    for ch in all_yt_channels:
        if yt_id and int(ch["id"]) == int(yt_id):
            linked_yt = ch
        elif int(ch.get("active_accounts_count") or 0) == 0 and ch.get("ai_niche"):
            reserve_niches.append(f"[{ch.get('country_code', 'US')}] {ch.get('name')} — {ch.get('ai_niche')}")

    if log_func:
        log_func(f"🔥 Đang lấy mẫu video thực tế của kênh TikTok [{note}]...")

    tt_sample = fetch_tiktok_channel_sample(tt_url, cookie_str=str(acc_row.get("cookies") or "")) if tt_url else {}
    top_vids = tt_sample.get("videos") or []

    vids_block = (
        "\n".join(f"- [{v['plays']:,} views] {v['desc'] or '(không caption)'}" for v in top_vids[:8])
        if top_vids
        else "(Chưa đọc được danh sách video TikTok trực tiếp — hãy phân tích dựa trên chỉ số & nguồn YouTube đang gắn)"
    )

    yt_context = f"{yt_name} ({yt_url})" if yt_url else "(Chưa gắn nguồn YouTube)"
    if linked_yt and linked_yt.get("ai_niche"):
        yt_context += f" | Ngách AI: {linked_yt.get('ai_niche')} — {linked_yt.get('ai_summary', '')}"
    elif yt_url:
        yt_samp = fetch_youtube_channel_sample(yt_url, yt_id=int(yt_id) if yt_id else None, limit=6)
        if yt_samp.get("titles"):
            yt_context += " | Tiêu đề YT mẫu: " + " ; ".join(yt_samp["titles"][:5])

    reserve_block = "\n".join(f"- {x}" for x in reserve_niches[:12]) if reserve_niches else "(Chưa có kênh dự phòng nào được AI gắn nhãn ngách)"

    prompt = (
        "Bạn là chuyên gia phân tích kênh TikTok nổ view và chiến lược 'bẻ key' tìm nguồn YouTube mới.\n"
        f"Dữ liệu kênh TikTok:\n"
        f"- Mã Nick: {note} | Quốc gia: {cc}\n"
        f"- Link TikTok: {tt_url or '(chưa có)'}\n"
        f"- Chỉ số hiện tại: {followers:,} Followers | {views_7d:,} Views (7 ngày gần nhất)\n"
        f"- Nguồn YouTube đang chạy: {yt_context}\n"
        f"- Top video gần đây trên TikTok (sắp xếp view cao nhất trước):\n{vids_block}\n\n"
        f"- Các kênh YouTube trong Kho Dự Phòng đã phân tích:\n{reserve_block}\n\n"
        "Hãy phân tích thực chiến và CHỈ TRẢ VỀ ĐÚNG 1 JSON OBJECT hợp lệ (không thêm chữ ngoài JSON) với 2 trường:\n"
        '{\n'
        '  "content_fit": "Tiếng Việt (2-3 câu ngắn gọn): Kênh này đang hợp dạng nội dung/ngách gì, yếu tố nào khiến video nổ view, nên giữ format/chủ đề nào.",\n'
        '  "key_suggestions": "Tiếng Việt + từ khóa tìm YouTube đúng ngôn ngữ quốc gia mục tiêu: liệt kê 5-7 từ khóa bẻ key ngon nhất để tìm thêm kênh YouTube nguồn cùng tệp (mỗi từ khóa cách nhau bởi dấu phẩy hoặc xuống dòng), và nếu có kênh phù hợp trong Kho Dự Phòng ở trên thì nêu tên gợi ý."\n'
        "}\n"
    )

    if log_func:
        log_func(f"🧠 Đang gửi AI phân tích bẻ key cho kênh [{note}] ({views_7d:,} view 7d)...")

    ok, raw, info = invoke_ai_text(prompt, timeout_sec=timeout_sec, log_func=log_func)
    if not ok:
        return {"ok": False, "error": info}

    parsed = _parse_json_object(raw)
    content_fit = str(parsed.get("content_fit") or "").strip()
    key_sugg = parsed.get("key_suggestions") or ""
    if isinstance(key_sugg, list):
        key_sugg = "\n".join(str(x).strip() for x in key_sugg if str(x).strip())
    else:
        key_sugg = str(key_sugg).strip()

    if not content_fit:
        content_fit = raw[:350].strip()

    db_manager.update_tiktok_account_ai_analysis(aid, content_fit, key_sugg)
    return {
        "ok": True,
        "account_id": aid,
        "ai_content_fit": content_fit,
        "ai_key_suggestions": key_sugg,
        "engine": info,
    }


_AUTO_LOCK = threading.Lock()
_AUTO_YT_INFLIGHT: set[int] = set()
_AUTO_TT_INFLIGHT: set[int] = set()


def trigger_auto_analyze_youtube_source(yt_id: int) -> None:
    """
    Chạy ngầm AI phân tích nguồn YouTube ngay sau khi thêm mới/cập nhật
    (chỉ chạy nếu nguồn đó chưa có tên keyword `ai_niche`).
    """
    if not yt_id:
        return
    yid = int(yt_id)
    with _AUTO_LOCK:
        if yid in _AUTO_YT_INFLIGHT:
            return
        _AUTO_YT_INFLIGHT.add(yid)

    def _job():
        try:
            rows = [c for c in db_manager.list_youtube_channels() if int(c["id"]) == yid]
            if not rows:
                return
            row = rows[0]
            if str(row.get("ai_niche") or "").strip():
                return
            analyze_youtube_source(row, timeout_sec=45)
        except Exception:
            pass
        finally:
            with _AUTO_LOCK:
                _AUTO_YT_INFLIGHT.discard(yid)

    threading.Thread(target=_job, daemon=True).start()


def trigger_auto_analyze_viral_tiktok(account_id: int, min_views_7d: int = 50000) -> None:
    """
    Chạy ngầm AI gợi ý key nội dung cho nick TikTok khi phát hiện View 7d nổi bật (>= min_views_7d)
    và chưa có gợi ý `ai_key_suggestions`.
    """
    if not account_id:
        return
    aid = int(account_id)
    with _AUTO_LOCK:
        if aid in _AUTO_TT_INFLIGHT:
            return
        _AUTO_TT_INFLIGHT.add(aid)

    def _job():
        try:
            acc = db_manager.get_tiktok_account(aid)
            if not acc:
                return
            if int(acc.get("views_7d") or 0) < int(min_views_7d):
                return
            if str(acc.get("ai_key_suggestions") or "").strip():
                return
            analyze_viral_tiktok_account(acc, timeout_sec=45)
        except Exception:
            pass
        finally:
            with _AUTO_LOCK:
                _AUTO_TT_INFLIGHT.discard(aid)

    threading.Thread(target=_job, daemon=True).start()
