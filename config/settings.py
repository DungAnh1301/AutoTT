# -*- coding: utf-8 -*-
"""
Global Settings & Path Configuration for AutoTT (100% Local CLI Edition).
"""

import os
import sys
import json
from pathlib import Path
from typing import Dict, Any

from core.safe_file_io import safe_atomic_write_bytes, safe_atomic_write_json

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


def ensure_country_defaults(app_dir: Path, bundled_dir: Path) -> None:
    target = app_dir / "countries.txt"
    template = bundled_dir / "countries.txt"
    if not target.exists() and template.is_file():
        safe_atomic_write_bytes(target, template.read_bytes())


if getattr(sys, "frozen", False) and _meipass:
    ensure_country_defaults(BASE_DIR, Path(_meipass))

if not UPLOAD_CFG_FILE.exists() and LEGACY_UPLOAD_CFG_FILE.is_file():
    try:
        legacy_upload = json.loads(LEGACY_UPLOAD_CFG_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(legacy_upload, dict):
            safe_atomic_write_json(UPLOAD_CFG_FILE, legacy_upload)
    except Exception:
        pass

DEFAULT_GPM_URL = "http://127.0.0.1:19995"

APP_NAME = "AutoTT"
APP_SUBTITLE = "YOUTUBE CHANNEL ➔ CLI AI ➔ GPU RENDER ➔ TIKTOK AUTO"
APP_VERSION = "v1.4.8"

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
    "vpn_choice": "ExpressVPN CLI",
    "parallel": 1,
    "upload_mode_idx": 0,
    "turbo": True,
    "hide_desktop2": False,
    "follow_gui": True,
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
        safe_atomic_write_json(SETTINGS_FILE, current)
        return True
    except Exception:
        return False


def _read_config(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Cấu hình không hợp lệ: {path.name}")
    return data


def load_upload_config(path: Path | None = None) -> Dict[str, Any]:
    cfg = dict(DEFAULT_UPLOAD_CONFIG)
    try:
        cfg.update(_read_config(path or UPLOAD_CFG_FILE))
    except (OSError, ValueError):
        pass
    for key, minimum in (("schedule_days", 0), ("parallel", 1)):
        try:
            cfg[key] = min(10, max(minimum, int(cfg[key])))
        except (TypeError, ValueError, OverflowError):
            cfg[key] = DEFAULT_UPLOAD_CONFIG[key]
    return cfg


def save_upload_config(new_cfg: Dict[str, Any], path: Path | None = None) -> bool:
    target = path or UPLOAD_CFG_FILE
    try:
        current = _read_config(target)
        current.update(new_cfg)
        safe_atomic_write_json(target, current)
        return _read_config(target) == current
    except (OSError, TypeError, ValueError):
        return False


def load_render_config(*, strict: bool = False) -> Dict[str, Any]:
    cfg = dict(DEFAULT_RENDER_CONFIG)
    try:
        loaded = _read_config(RENDER_CFG_FILE)
    except (OSError, ValueError):
        if strict:
            raise
        return cfg
    old_ai = str(loaded.get("ai_title_mode") or "")
    if old_ai == "deepseek":
        loaded["ai_title_mode"] = "cli_deepseek"
    elif old_ai == "gemini":
        loaded["ai_title_mode"] = "cli_agy"
    cfg.update(loaded)
    return cfg


def save_render_config(new_cfg: Dict[str, Any]) -> bool:
    try:
        cur = load_render_config(strict=True)
        cur.update(new_cfg)
        safe_atomic_write_json(RENDER_CFG_FILE, cur)
        return _read_config(RENDER_CFG_FILE) == cur
    except Exception:
        return False
