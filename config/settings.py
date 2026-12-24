# -*- coding: utf-8 -*-
"""
Global Settings & Path Configuration for AutoTT (100% Local CLI Edition).
"""

import os
import sys
import json
from pathlib import Path
from typing import Dict, Any

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    _meipass = getattr(sys, "_MEIPASS", None)
    ASSETS_DIR = (
        Path(_meipass) / "assets"
        if _meipass and (Path(_meipass) / "assets").exists()
        else BASE_DIR / "assets"
    )
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    ASSETS_DIR = BASE_DIR / "assets"

BIN_DIR = BASE_DIR / "bin"
CONFIG_DIR = BASE_DIR / "config"
DATA_DIR = BASE_DIR / "data"
AVATARS_DIR = DATA_DIR / "avatars"
BACKUPS_DIR = DATA_DIR / "backups"
DOWNLOADS_DIR = BASE_DIR / "downloads"
OUTPUTS_DIR = BASE_DIR / "outputs"
TEMP_DIR = BASE_DIR / "temp"

if BIN_DIR.exists():
    os.environ["PATH"] = str(BIN_DIR) + os.pathsep + os.environ.get("PATH", "")

DB_PATH = DATA_DIR / "autott.db"
SETTINGS_FILE = DATA_DIR / "app_settings.json"
RENDER_CFG_FILE = DATA_DIR / "render_config.json"
UPLOAD_CFG_FILE = DATA_DIR / "upload_config.json"
LEGACY_UPLOAD_CFG_FILE = DATA_DIR / "upload_v32_config.json"
YOUTUBE_COOKIE_FILE = CONFIG_DIR / "youtube_cookies.txt"

if not UPLOAD_CFG_FILE.exists() and LEGACY_UPLOAD_CFG_FILE.is_file():
    try:
        UPLOAD_CFG_FILE.parent.mkdir(parents=True, exist_ok=True)
        UPLOAD_CFG_FILE.write_text(LEGACY_UPLOAD_CFG_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    except Exception:
        pass

DEFAULT_GPM_URL = "http://127.0.0.1:19995"

APP_NAME = "AutoTT"
APP_SUBTITLE = "YOUTUBE CHANNEL ➔ CLI AI ➔ GPU RENDER ➔ TIKTOK AUTO"
APP_VERSION = "v1.3.2"

DEFAULT_AI_PROMPT_TEMPLATE = (
    "Original video title: \"{original_title}\"\n"
    "Target market language hint: {language} (CRITICAL: ALWAYS keep the EXACT SAME LANGUAGE as the original title!).\n"
    "Tasks:\n"
    "1. Rewrite into ONE catchy, curiosity-driven viral short-video title (40-68 characters) in the EXACT SAME LANGUAGE.\n"
    "2. Do NOT use quotes, markdown, explanations, or emojis.\n"
    "3. Append 6-8 relevant trending hashtags in that same language.\n"
    "Output strictly ONE single line: <New Title> #tag1 #tag2 ..."
)

DEFAULT_RENDER_CONFIG: Dict[str, Any] = {
    "filter_mode": "ONLY_LONG",
    "split_mode": "sub_60s",
    "split_count": "3~5",
    "max_part_duration": 180,
    "max_video_duration_min": 120,      # Tự bỏ hẳn video dài quá 2 tiếng (>120 phút)
    "aspect": "9:16 (1080x1920)",
    "blur_bg": True,
    "bg_style": "Mờ Zoom (Blur)",
    "blur_zoom_val": 1.60,
    "center_offset": 0.5,
    "speed_mode": "1.05x",
    "mirror": False,
    "quality_boost": True,
    "color_preset": "Tươi màu & Sắc nét",
    "limiter_20db": True,
    "show_header": True,
    "banner_style": "sharp_sync",       # sharp_sync (Hộp vuông chuẩn mẫu Mỹ + part2 cùng màu) | rounded (Bo góc)
    "header_bg_color": "#056ED9",
    "header_text_color": "#FFFFFF",
    "header_y_pct": -1.0,               # -1 = tự căn giữa dải mờ trên; 0.02..0.85 = tọa độ Y kéo tay!
    "header_font_size": 52,
    "show_part": True,
    "part_fmt": "part",                 # 'part' -> part1, part2 | 'Part ' -> Part 1, Part 2
    "part_bg_color": "#056ED9",
    "part_text_color": "#FFFFFF",
    "part_y_pct": -1.0,                 # -1 = tự căn giữa dải mờ dưới; 0.05..0.95 = tọa độ Y kéo tay!
    "part_font_size": 68,
    "ai_title_mode": "cli_auto",        # keep_original | cli_auto | cli_agy | cli_sol | cli_deepseek | cli_gemini
    "auto_upload_after_render": True,
    "recycle_when_exhausted": False,
    "global_dedupe": True,
    "prefetch_workers": 2,
    "max_ready_backlog": 4,             # Backpressure: tối đa 4 kênh READY nằm chờ Upload để không đầy SSD!
    "min_free_disk_gb": 10,             # Tự động tạm dừng tải/render nếu ổ cứng còn dưới 10 GB
    "force_cpu": False,
}

DEFAULT_UPLOAD_CONFIG: Dict[str, Any] = {
    "is_schedule": True,
    "schedule_days": 2,
    "interval_minutes": 30,
    "first_part_now": False,
    "auto_hashtag": True,
}

DEFAULT_APP_SETTINGS: Dict[str, Any] = {
    "gpm_url": DEFAULT_GPM_URL,
    "vpn_provider": "ExpressVPN",
    "expressvpn_cli": r"C:\Program Files\ExpressVPN\expressvpnctl.exe",
    "auto_vpn_on_upload": True,
    "youtube_cookie_file": str(YOUTUBE_COOKIE_FILE),
    "cli_preferred_engine": "cli_auto",  # cli_auto | web_api_sheet | cli_agy | cli_sol | cli_deepseek | cli_gemini
    "cli_timeout_sec": 22,
    "cli_custom_prompt": DEFAULT_AI_PROMPT_TEMPLATE,
    "ai_sheet_url": os.environ.get("AUTOTT_CLOUD_SYNC_URL", ""),
    "cloud_sync_secret": os.environ.get("AUTOTT_CLOUD_SYNC_SECRET", ""),
    "ai_api_base_url": "https://api.xingchiapi.com/v1",
    "ai_api_model": "gpt-6.1-sol",
    "downloads_dir": str(DOWNLOADS_DIR),
    "outputs_dir": str(OUTPUTS_DIR),
    "temp_dir": str(TEMP_DIR),
    "tele_bot_token": "",
    "tele_chat_id": "",
    "notify_render": True,
    "notify_upload": True,
    "notify_error": True,
    "render_threads": 1,
    "upload_threads": 1,
    "max_channel_cycles": 3,
    "auto_update_check": True,
}

for _p in [BIN_DIR, CONFIG_DIR, DATA_DIR, AVATARS_DIR, BACKUPS_DIR, DOWNLOADS_DIR, OUTPUTS_DIR, TEMP_DIR]:
    _p.mkdir(parents=True, exist_ok=True)


def load_app_settings() -> Dict[str, Any]:
    settings = dict(DEFAULT_APP_SETTINGS)
    if SETTINGS_FILE.exists():
        try:
            loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                settings.update(loaded)
        except Exception:
            pass
    # Loại bỏ các key API cũ nếu còn lưu trong file json cũ
    settings.pop("deepseek_api_key", None)
    settings.pop("gemini_api_key", None)
    return settings


def save_app_settings(new_settings: Dict[str, Any]) -> bool:
    try:
        current = load_app_settings()
        current.update(new_settings)
        current.pop("deepseek_api_key", None)
        current.pop("gemini_api_key", None)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, SETTINGS_FILE)
        return True
    except Exception:
        return False


def load_render_config() -> Dict[str, Any]:
    cfg = dict(DEFAULT_RENDER_CONFIG)
    if RENDER_CFG_FILE.exists():
        try:
            loaded = json.loads(RENDER_CFG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                # Chuyển đổi tự động config cũ 'deepseek' / 'gemini' sang CLI tương ứng
                old_ai = str(loaded.get("ai_title_mode") or "")
                if old_ai == "deepseek":
                    loaded["ai_title_mode"] = "cli_deepseek"
                elif old_ai == "gemini":
                    loaded["ai_title_mode"] = "cli_agy"
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def save_render_config(new_cfg: Dict[str, Any]) -> bool:
    try:
        cur = load_render_config()
        cur.update(new_cfg)
        tmp = RENDER_CFG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, RENDER_CFG_FILE)
        return True
    except Exception:
        return False
