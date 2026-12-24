# -*- coding: utf-8 -*-
"""
Source & Country Utility Service for AutoTT (100% YouTube Channel Source).
"""

import os
import re
import uuid
import shutil
from pathlib import Path
from typing import List, Dict, Any, Optional
import requests

from config.settings import AVATARS_DIR


def extract_country_from_note(note: str, default_code: str = "VN") -> str:
    """
    Trích xuất mã quốc gia từ Mã Note (VD: 'US-27-1' -> 'US', 'BL-1-2' -> 'BL', 'PK_05' -> 'PK').
    """
    raw = str(note or "").strip()
    if not raw:
        return default_code.upper()
    if re.fullmatch(r"[A-Za-z]{2}", raw):
        return raw.upper()
    m = re.search(r"(?:^|[-_\s\d])([A-Za-z]{2})(?:[-_\s\d]|$)", raw)
    if m:
        code = m.group(1).upper()
        # Chuẩn hóa một số mã quen dùng bên Mercedes (BL -> PL nếu cần hoặc giữ nguyên theo bảng countries)
        return code
    return default_code.upper()


def get_country_flag(country_code: str) -> str:
    """Trả về cờ quốc gia theo mã ISO 2 ký tự (hỗ trợ cả mã nội bộ như BL -> 🇵🇱, UK -> 🇬🇧)."""
    code = str(country_code or "").strip().upper()
    alias = {"UK": "GB", "BL": "PL"}
    iso = alias.get(code, code)
    if len(iso) == 2 and iso.isalpha():
        try:
            return "".join(chr(127397 + ord(c)) for c in iso)
        except Exception:
            pass
    return "🌐"


def normalize_youtube_input(raw_url_or_id: str) -> Dict[str, str]:
    """
    Chuẩn hóa mọi đầu vào YouTube về dict:
    {'channel_url': ..., 'channel_id': 'UC...', 'handle': '@...', 'video_id_hint': '...'}
    Hỗ trợ:
    - UCxxxxxxxxxxxxxxxxxxxxxx
    - @tenkenh
    - https://www.youtube.com/@tenkenh/videos
    - https://www.youtube.com/channel/UC.../shorts
    - https://www.youtube.com/watch?v=xxxxx hoặc https://youtu.be/xxxxx (sẽ dùng video_id_hint để lấy kênh gốc!)
    """
    s = str(raw_url_or_id or "").strip()
    if not s:
        return {"channel_url": "", "channel_id": "", "handle": "", "video_id_hint": ""}

    # 1. Raw UC channel ID
    if re.fullmatch(r"UC[A-Za-z0-9_-]{20,28}", s):
        return {
            "channel_url": f"https://www.youtube.com/channel/{s}",
            "channel_id": s,
            "handle": "",
            "video_id_hint": "",
        }

    # 2. Raw @handle
    if s.startswith("@") and " " not in s and "/" not in s:
        return {
            "channel_url": f"https://www.youtube.com/{s}",
            "channel_id": "",
            "handle": s,
            "video_id_hint": "",
        }

    if not s.startswith(("http://", "https://")) and ("youtube.com" in s.lower() or "youtu.be" in s.lower()):
        s = "https://" + s.lstrip("/")

    # 3. Link video /watch?v= hoặc youtu.be/ hoặc /shorts/ -> trích video_id để harvester tự dò ngược về kênh
    m_watch = re.search(r"(?:v=|youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})", s)
    if m_watch and "/channel/" not in s and "/@" not in s:
        vid = m_watch.group(1)
        return {
            "channel_url": f"https://www.youtube.com/watch?v={vid}",
            "channel_id": "",
            "handle": "",
            "video_id_hint": vid,
        }

    # 4. Link /channel/UC...
    m_uc = re.search(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{20,28})", s)
    if m_uc:
        uc = m_uc.group(1)
        return {
            "channel_url": f"https://www.youtube.com/channel/{uc}",
            "channel_id": uc,
            "handle": "",
            "video_id_hint": "",
        }

    # 5. Link /@handle
    m_handle = re.search(r"youtube\.com/(@[^/?#\s]+)", s)
    if m_handle:
        hd = m_handle.group(1)
        return {
            "channel_url": f"https://www.youtube.com/{hd}",
            "channel_id": "",
            "handle": hd,
            "video_id_hint": "",
        }

    # 6. Link /c/ hoặc /user/
    m_custom = re.search(r"youtube\.com/(?:c|user)/([^/?#\s]+)", s)
    if m_custom:
        slug = m_custom.group(1)
        return {
            "channel_url": f"https://www.youtube.com/@{slug}",
            "channel_id": "",
            "handle": f"@{slug}",
            "video_id_hint": "",
        }

    return {"channel_url": s, "channel_id": "", "handle": "", "video_id_hint": ""}


def parse_bulk_youtube_lines(raw_text: str, default_country: str = "US") -> List[Dict[str, str]]:
    """
    Đọc nhiều dòng link kênh YouTube:
    Hỗ trợ các định dạng:
    - https://www.youtube.com/@abc
    - https://www.youtube.com/@abc | Tên gợi nhớ | US
    - UCxxxx | Tên kênh | Note
    """
    items: List[Dict[str, str]] = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        url_part = parts[0]
        name_part = parts[1] if len(parts) >= 2 else ""
        cc_part = parts[2] if len(parts) >= 3 and len(parts[2]) <= 4 else default_country

        m_http = re.search(r"(https?://[^\s<>\"]+)", url_part)
        target = m_http.group(1) if m_http else url_part
        norm = normalize_youtube_input(target)
        if not norm["channel_url"]:
            continue
        guess_name = name_part or norm["handle"] or norm["channel_id"] or target
        items.append({
            "channel_url": norm["channel_url"],
            "channel_id": norm["channel_id"],
            "handle": norm["handle"],
            "video_id_hint": norm["video_id_hint"],
            "name": guess_name,
            "country_code": (cc_part or default_country).strip().upper(),
        })
    return items


def save_avatar_file(source_image_path: str, prefix: str = "yt") -> str:
    if not source_image_path or not os.path.exists(source_image_path):
        return ""
    AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    src = Path(source_image_path)
    ext = src.suffix.lower() if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else ".jpg"
    dest = AVATARS_DIR / f"{prefix}_{uuid.uuid4().hex[:8]}{ext}"
    shutil.copy2(src, dest)
    return str(dest)


def strip_broken_win_flags(text: str) -> str:
    """Loại bỏ ký tự cờ Unicode (Regional Indicators) bị Windows hiển thị lỗi thành chữ 'us', 'gb' nhỏ."""
    return re.sub(r"[\U0001F1E6-\U0001F1FF]{2}", "", str(text or "")).strip()


def download_channel_avatar(avatar_url: str, channel_db_id: int) -> str:
    url = str(avatar_url or "").strip()
    if not url.startswith("http") or not channel_db_id:
        return ""
    url = re.sub(r"=s\d+(-c[^\"\s]*)?$", "=s176-c-k-c0x00ffffff-no-rj", url)
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0"},
            timeout=6,
        )
        if r.status_code != 200 or not r.content or len(r.content) <= 300:
            return ""
        for target_dir in (AVATARS_DIR, AVATARS_DIR.parent.parent / "assets" / "avatars_cache"):
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                dst = target_dir / f"yt_ch_{int(channel_db_id)}.jpg"
                tmp = target_dir / f".tmp_yt_ch_{int(channel_db_id)}.jpg"
                tmp.write_bytes(r.content)
                os.replace(str(tmp), str(dst))
                return str(dst)
            except Exception:
                continue
    except Exception:
        pass
    return ""


def fast_probe_youtube_channel(raw_url_or_id: str) -> Dict[str, str]:
    """
    Đọc siêu tốc (<0.35s) Tên kênh + Channel ID (UC...) + Avatar HD trực tiếp từ trang kênh YouTube
    mà không cần chờ khởi tạo yt-dlp nặng nề (tự fallback sang yt-dlp nếu là link video lẻ).
    """
    import html as html_mod

    norm = normalize_youtube_input(raw_url_or_id)
    target_url = norm["channel_url"] or str(raw_url_or_id or "").strip()
    if not target_url:
        raise ValueError("URL YouTube trống!")

    # Nhánh 0: Nếu dán link video lẻ (/watch?v=... hoặc /shorts/...), dùng oEmbed (~150ms) đổi sang URL kênh thay vì chờ yt-dlp!
    if norm.get("video_id_hint"):
        try:
            oe = requests.get(
                "https://www.youtube.com/oembed",
                params={"url": f"https://www.youtube.com/watch?v={norm['video_id_hint']}", "format": "json"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=4,
            )
            if oe.status_code == 200:
                oe_data = oe.json()
                author_url = str(oe_data.get("author_url") or "").strip()
                if author_url:
                    target_url = author_url
                    norm = normalize_youtube_input(author_url)
        except Exception:
            pass

    # Nhánh 1: Đọc trực tiếp og:title, og:image, externalId siêu tốc (~0.3s) nếu là link kênh/@handle/UC
    if not norm.get("video_id_hint"):
        try:
            r = requests.get(
                target_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                cookies={"CONSENT": "YES+cb"},
                timeout=6,
            )
            if r.status_code == 200 and r.text:
                txt = r.text
                m_title = re.search(r'property="og:title"\s+content="([^"]+)"', txt)
                m_img = re.search(r'property="og:image"\s+content="([^"]+)"', txt)
                m_uc = (
                    re.search(r'channel_id=(UC[A-Za-z0-9_-]{20,28})', txt)
                    or re.search(r'"externalId":"(UC[A-Za-z0-9_-]{20,28})"', txt)
                    or re.search(r'youtube\.com/channel/(UC[A-Za-z0-9_-]{20,28})', txt)
                )
                m_hd = re.search(r'youtube\.com/(@[A-Za-z0-9_.-]+)', txt)
                ch_name = html_mod.unescape(m_title.group(1)).strip() if m_title else ""
                ch_id = m_uc.group(1) if m_uc else norm.get("channel_id", "")
                avatar_u = html_mod.unescape(m_img.group(1)).strip() if m_img else ""
                avatar_u = re.sub(r"=s\d+(-c[^\"\s]*)?$", "=s176-c-k-c0x00ffffff-no-rj", avatar_u)
                handle = m_hd.group(1) if m_hd else norm.get("handle", "")
                if ch_name and ch_name.lower() != "youtube":
                    return {
                        "name": ch_name,
                        "channel_id": ch_id,
                        "handle": handle,
                        "channel_url": f"https://www.youtube.com/channel/{ch_id}" if ch_id and not handle else target_url,
                        "avatar_url": avatar_u,
                    }
        except Exception:
            pass

    # Nhánh 2: Fallback yt-dlp (ví dụ khi người dùng dán link 1 video lẻ /watch?v=...)
    import yt_dlp
    from core.yt_downloader import ensure_deno_binary, get_active_youtube_cookie_file

    ensure_deno_binary()
    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": 1,
        "socket_timeout": 12,
    }
    ck = get_active_youtube_cookie_file()
    if ck:
        opts["cookiefile"] = ck
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target_url, download=False) or {}

    ch_name = str(info.get("channel") or info.get("uploader") or info.get("title") or "").strip()
    ch_id = str(info.get("channel_id") or norm.get("channel_id") or "").strip()
    handle = str(norm.get("handle") or info.get("uploader_id") or "").strip()
    if handle and not handle.startswith("@") and not handle.startswith("UC"):
        handle = "@" + handle

    avatar_u = ""
    for th in reversed(info.get("thumbnails") or []):
        tu = str(th.get("url") or "")
        if "yt3.ggpht.com" in tu or "yt3.googleusercontent.com" in tu or th.get("width") == th.get("height"):
            avatar_u = re.sub(r"=s\d+(-c[^\"\s]*)?$", "=s176-c-k-c0x00ffffff-no-rj", tu)
            break

    canon = f"https://www.youtube.com/channel/{ch_id}" if ch_id.startswith("UC") else target_url
    if not avatar_u and ch_id.startswith("UC"):
        try:
            r2 = requests.get(canon, headers={"User-Agent": "Mozilla/5.0"}, cookies={"CONSENT": "YES+cb"}, timeout=5)
            m2 = re.search(r'property="og:image"\s+content="([^"]+)"', r2.text)
            if m2:
                avatar_u = re.sub(r"=s\d+(-c[^\"\s]*)?$", "=s176-c-k-c0x00ffffff-no-rj", m2.group(1))
        except Exception:
            pass

    return {
        "name": ch_name,
        "channel_id": ch_id,
        "handle": handle,
        "channel_url": canon,
        "avatar_url": avatar_u,
    }
