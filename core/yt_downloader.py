# -*- coding: utf-8 -*-
"""
YouTube Downloader with Automatic Deno JS-Challenge Solver & Multi-Fragment Acceleration.
Always uses direct host internet (outside GPM VPN split-tunnel) for maximum speed.
"""

from __future__ import annotations

import os
import re
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from config.settings import BIN_DIR, DOWNLOADS_DIR, YOUTUBE_COOKIE_FILE, load_app_settings


def get_active_youtube_cookie_file() -> Optional[str]:
    settings = load_app_settings()
    custom_p = str(settings.get("youtube_cookie_file") or "").strip()
    candidates = [
        Path(custom_p) if custom_p else None,
        YOUTUBE_COOKIE_FILE,
    ]
    for p in candidates:
        if p and p.is_file() and p.stat().st_size > 32:
            return str(p.resolve())
    return None


def ensure_deno_binary(log_func: Optional[Callable[[str], None]] = None) -> Optional[str]:
    """Đảm bảo bin/deno.exe sẵn sàng trong PATH để yt-dlp giải mã JS challenge của YouTube."""
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    deno_exe = BIN_DIR / "deno.exe"
    if str(BIN_DIR) not in os.environ.get("PATH", ""):
        os.environ["PATH"] = str(BIN_DIR) + os.pathsep + os.environ.get("PATH", "")

    if deno_exe.is_file():
        return str(deno_exe)

    # Tải tự động từ GitHub Releases nếu chạy trên máy mới hoàn toàn
    try:
        if log_func:
            log_func("📥 [AUTO-SETUP] Đang tải deno.exe cho yt-dlp...")
        deno_url = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
        zip_path = BIN_DIR / "deno.zip"
        urllib.request.urlretrieve(deno_url, str(zip_path))
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(BIN_DIR)
        zip_path.unlink(missing_ok=True)
        if deno_exe.is_file():
            if log_func:
                log_func("✅ [AUTO-SETUP] Đã cài đặt deno.exe thành công!")
            return str(deno_exe)
    except Exception as exc:
        if log_func:
            log_func(f"⚠️ [AUTO-SETUP] Không thể tự tải deno.exe: {exc}")
    return None


class DownloadCancelledError(Exception):
    pass


def download_youtube_video(
    video_id: str,
    video_url: str = "",
    output_dir: Optional[str | Path] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
    log_func: Optional[Callable[[str], None]] = None,
    note_prefix: str = "",
    is_cancelled: Optional[Callable[[], bool]] = None,
    duration_sec: int = 0,
) -> Dict[str, Any]:
    """
    Tải video YouTube về thư mục tạm bằng tên file ASCII sạch `downloads/yt_<video_id>.mp4`.
    Ưu tiên H.264 (avc1) + AAC (mp4a) Full HD 1080p để FFmpeg cắt/render mượt không nghẽn giải mã AV1.
    """
    import yt_dlp

    pfx = f"[{note_prefix}] " if note_prefix else ""
    ensure_deno_binary(log_func=log_func)
    vid = re.sub(r"[^A-Za-z0-9_-]", "", str(video_id or "").strip())
    if not vid:
        return {"success": False, "message": "video_id rỗng!"}

    target_url = (video_url or f"https://www.youtube.com/watch?v={vid}").strip()
    dl_dir = Path(output_dir or DOWNLOADS_DIR)
    dl_dir.mkdir(parents=True, exist_ok=True)

    final_mp4 = dl_dir / f"yt_{vid}.mp4"
    if final_mp4.is_file() and final_mp4.stat().st_size > 200_000:
        if log_func:
            sz_mb = final_mp4.stat().st_size / (1024 * 1024)
            log_func(f"📦 {pfx}Dùng file tải sẵn trong cache ({vid}, {sz_mb:.1f} MB)")
        return {
            "success": True,
            "file_path": str(final_mp4.resolve()),
            "video_id": vid,
            "cached_disk": True,
        }

    # Xóa file .part rác cũ nếu có
    for old_tmp in dl_dir.glob(f"yt_{vid}.*"):
        if old_tmp != final_mp4:
            try:
                old_tmp.unlink(missing_ok=True)
            except Exception:
                pass

    last_emit = [0.0]
    last_milestone = [0]

    def _hook(d: Dict[str, Any]):
        if is_cancelled and is_cancelled():
            raise DownloadCancelledError("Đã hủy tải video theo yêu cầu người dùng.")
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            pct = (downloaded * 100.0 / total) if total > 0 else 0.0
            spd = d.get("speed") or 0
            spd_mb = f"{spd / (1024 * 1024):.1f} MB/s" if spd else "..."
            eta = d.get("eta")
            eta_txt = f", còn ~{int(eta)}s" if isinstance(eta, (int, float)) and eta > 0 else ""
            if progress_callback:
                now = time.monotonic()
                if now - last_emit[0] >= 0.35:
                    last_emit[0] = now
                    progress_callback(min(99.0, pct), f"Đang tải {vid}: {pct:.0f}% ({spd_mb})")
            if log_func and total > 0:
                ms = int(pct // 25) * 25
                if ms >= 25 and ms > last_milestone[0]:
                    last_milestone[0] = ms
                    log_func(f"   📥 {pfx}Tải {vid}: {ms}% ({spd_mb}{eta_txt})")
        elif d.get("status") == "finished":
            if progress_callback:
                progress_callback(100.0, f"Đã tải xong luồng {vid}, đang đóng gói MP4...")
            if log_func and last_milestone[0] < 100:
                last_milestone[0] = 100
                log_func(f"   🔄 {pfx}Tải xong luồng {vid}, đang ghép hình+tiếng MP4...")

    cookie_file = get_active_youtube_cookie_file()
    outtmpl = str(dl_dir / f"yt_{vid}.%(ext)s")

    from core.gpu_checker import resolve_ffmpeg_binary
    ffmpeg_bin = resolve_ffmpeg_binary()

    # Dưới 60 phút & <= 1GB: tải 1080p 30fps; từ 60 phút trở lên hoặc > 1GB (hoặc nguồn 60fps): hạ xuống 720p 30fps
    is_long_heavy = int(duration_sec or 0) >= 60 * 60
    if is_long_heavy:
        fmt_str = (
            "bestvideo[height<=720][fps<=30][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height<=720][fps<=30][ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo[height<=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height<=720]+bestaudio/"
            "best[height<=720]/best"
        )
    else:
        fmt_str = (
            "bestvideo[height<=1080][fps<=30][filesize<=1024M][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height<=1080][fps<=30][filesize_approx<=1024M][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height<=720][fps<=30][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[height<=720][fps<=30][ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo[height<=1080][fps<=30][ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo[height<=720]+bestaudio/"
            "best[height<=1080]/best"
        )

    ydl_opts: Dict[str, Any] = {
        "format": fmt_str,
        "merge_output_format": "mp4",
        "outtmpl": outtmpl,
        "concurrent_fragment_downloads": 8,
        "retries": 4,
        "fragment_retries": 4,
        "socket_timeout": 20,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [_hook],
        "headers": {"Accept-Language": "*"},
    }
    if ffmpeg_bin and os.path.isfile(ffmpeg_bin):
        ydl_opts["ffmpeg_location"] = str(Path(ffmpeg_bin).parent)
    if cookie_file:
        ydl_opts["cookiefile"] = cookie_file

    # Kế hoạch thử nghiệm: giữ cookie + format linh hoạt trước khi bỏ cookie.
    # Trước đây lỗi "Requested format is not available" lại bỏ cookie ngay -> bị 403.
    fallback_fmt = "bestvideo*[height<=1080]+bestaudio/best[height<=1080]/best"
    fallback_low_fmt = "bestvideo*[height<=720]+bestaudio/best[height<=720]/best"
    attempts: List[Dict[str, Any]] = [
        {"label": "format ưu tiên + cookie", "cookie": cookie_file, "format": fmt_str},
    ]
    if cookie_file:
        attempts += [
            {"label": "format linh hoạt + cookie", "cookie": cookie_file, "format": fallback_fmt},
            {"label": "format 720p không cookie", "cookie": None, "format": fallback_low_fmt},
        ]
    else:
        attempts += [
            {"label": "format linh hoạt", "cookie": None, "format": fallback_fmt},
            {"label": "format 720p linh hoạt", "cookie": None, "format": fallback_low_fmt},
        ]

    def _cleanup_partial():
        for tmp_f in dl_dir.glob(f"yt_{vid}.*"):
            if tmp_f != final_mp4:
                try:
                    tmp_f.unlink(missing_ok=True)
                except Exception:
                    pass

    last_err = ""
    total_attempts = len(attempts)
    for attempt_idx, plan in enumerate(attempts):
        if is_cancelled and is_cancelled():
            return {"success": False, "cancelled": True, "message": "Dừng tải."}
        if attempt_idx > 0:
            _cleanup_partial()
        try:
            opts_try = dict(ydl_opts)
            opts_try["format"] = plan["format"]
            if plan.get("cookie"):
                opts_try["cookiefile"] = plan["cookie"]
            else:
                opts_try.pop("cookiefile", None)
            with yt_dlp.YoutubeDL(opts_try) as ydl:
                info = ydl.extract_info(target_url, download=True)

            # Xác định file thực tế sau khi merge
            if final_mp4.is_file() and final_mp4.stat().st_size > 100_000:
                return {
                    "success": True,
                    "file_path": str(final_mp4.resolve()),
                    "video_id": vid,
                    "title": (info or {}).get("title") or "",
                    "duration": (info or {}).get("duration") or 0,
                }
            for cand in sorted(dl_dir.glob(f"yt_{vid}.*"), key=lambda p: p.stat().st_size, reverse=True):
                if cand.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov") and cand.stat().st_size > 100_000:
                    return {
                        "success": True,
                        "file_path": str(cand.resolve()),
                        "video_id": vid,
                        "title": (info or {}).get("title") or "",
                        "duration": (info or {}).get("duration") or 0,
                    }
            last_err = "File tải về rỗng hoặc chưa hoàn chỉnh."
        except DownloadCancelledError as ce:
            _cleanup_partial()
            return {"success": False, "cancelled": True, "message": str(ce)}
        except Exception as exc:
            last_err = str(exc)
            is_last = attempt_idx >= total_attempts - 1
            if log_func:
                if not is_last:
                    next_label = attempts[attempt_idx + 1]["label"]
                    log_func(f"⚠️ {pfx}Tải {vid} lần {attempt_idx + 1}/{total_attempts} lỗi: {last_err[:110]} -> Delay 1.2s thử lại ({next_label})...")
                else:
                    log_func(f"❌ {pfx}Tải {vid} thất bại lần {attempt_idx + 1}/{total_attempts}: {last_err[:140]}")
            if not is_last:
                time.sleep(1.2)

    return {"success": False, "message": f"Lỗi tải YouTube ({vid}): {last_err[:160]}"}
