# -*- coding: utf-8 -*-
"""
2-Way Cloud Sync for AutoTT (`core/cloud_sync.py`) — Dùng chung 100% kho Google Sheet `ReviewVideoPro_Sync`:
1. Đồng bộ kho API Key Codex / XingchiAPI (`api_keys`) + Claude (`claude_keys`) — máy mới mở lên chạy luôn.
2. Đồng bộ kho Cookie YouTube sống (`cookies`, nén gzip+base64) — lấy Firefox 1 lần tự đẩy lên cho cả team,
   máy mới chưa có cookie tự tải cookie sống về dùng ngay.
3. Tự khởi tạo `~/.codex/config.toml` trên máy mới khi có key Codex.
"""

from __future__ import annotations

import base64
import gzip
import logging
import os
import socket
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from config.settings import (
    YOUTUBE_COOKIE_FILE,
    load_app_settings,
    save_app_settings,
)

logger = logging.getLogger("AutoTT.CloudSync")

DEFAULT_CLOUD_SYNC_URL = os.environ.get("AUTOTT_CLOUD_SYNC_URL", "")
DEFAULT_CLOUD_SYNC_SECRET = os.environ.get("AUTOTT_CLOUD_SYNC_SECRET", "")


def get_sync_settings(cfg: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str]:
    c = cfg if isinstance(cfg, dict) else load_app_settings()
    url = str(c.get("ai_sheet_url") or DEFAULT_CLOUD_SYNC_URL).strip() or DEFAULT_CLOUD_SYNC_URL
    secret = str(c.get("cloud_sync_secret") or DEFAULT_CLOUD_SYNC_SECRET).strip() or DEFAULT_CLOUD_SYNC_SECRET
    owner = str(c.get("cloud_owner_name") or "").strip() or socket.gethostname()
    return url, secret, owner


def compress_cookie_text(cookie_text: str) -> str:
    raw = (cookie_text or "").encode("utf-8")
    return base64.b64encode(gzip.compress(raw, compresslevel=9)).decode("ascii")


def decompress_cookie_text(gz_b64: str) -> str:
    blob = base64.b64decode((gz_b64 or "").strip())
    try:
        return gzip.decompress(blob).decode("utf-8", errors="replace")
    except OSError:
        return blob.decode("utf-8", errors="replace")


def ensure_codex_config_toml(first_api_key: str = "") -> bool:
    """Tự khởi tạo `~/.codex/config.toml` chuẩn XingchiAPI cho máy mới chưa cài cấu hình Codex."""
    cfg_path = Path.home() / ".codex" / "config.toml"
    if cfg_path.is_file() and "model_providers.OpenAI" in cfg_path.read_text(encoding="utf-8", errors="replace"):
        return False
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    key_str = (first_api_key or "").strip().replace("\\", "\\\\").replace('"', '\\"')
    existing = cfg_path.read_text(encoding="utf-8", errors="replace") if cfg_path.is_file() else ""
    if existing.strip():
        provider_block = (
            "\n\n[model_providers.OpenAI]\n"
            'name = "OpenAI"\n'
            'base_url = "https://api.xingchiapi.com/v1"\n'
            'model_catalog_url = "https://api.xingchiapi.com/v1/models"\n'
            'wire_api = "responses"\n'
            "requires_openai_auth = false\n"
            f'experimental_bearer_token = "{key_str}"\n'
        )
        new_content = existing.rstrip() + provider_block
    else:
        new_content = (
            'model_provider = "OpenAI"\n'
            'model = "gpt-6.1-sol"\n'
            'review_model = "gpt-6.1-sol"\n'
            'web_search = "live"\n'
            "disable_response_storage = true\n"
            'network_access = "enabled"\n'
            "windows_wsl_setup_acknowledged = true\n\n"
            "[model_providers.OpenAI]\n"
            'name = "OpenAI"\n'
            'base_url = "https://api.xingchiapi.com/v1"\n'
            'model_catalog_url = "https://api.xingchiapi.com/v1/models"\n'
            'wire_api = "responses"\n'
            "requires_openai_auth = false\n"
            f'experimental_bearer_token = "{key_str}"\n'
        )
    tmp_cfg = cfg_path.with_suffix(".toml.tmp")
    tmp_cfg.write_text(new_content, encoding="utf-8")
    os.replace(str(tmp_cfg), str(cfg_path))
    logger.info("✅ [CloudSync] Đã tự khởi tạo cấu hình Codex CLI tại %s", cfg_path)
    return True


def pull_cloud_state(
    url: str = "",
    secret: str = "",
    force_overwrite_cookie: bool = False,
) -> Dict[str, Any]:
    """Kéo toàn bộ API key Codex/Claude & Cookie YouTube sống từ ReviewVideoPro_Sync."""
    import requests

    cfg = load_app_settings()
    eff_url, eff_secret, _owner = get_sync_settings(cfg)
    eff_url = (url or eff_url).strip()
    eff_secret = (secret or eff_secret).strip()

    if not eff_url or "script.google.com" not in eff_url:
        return {"ok": False, "skipped": True, "error": "URL không phải Apps Script Web App."}

    try:
        resp = requests.get(
            eff_url,
            params={"secret": eff_secret, "action": "pull"},
            timeout=20,
            allow_redirects=True,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return {"ok": False, "error": f"Lỗi kết nối Cloud Sync: {exc}"}

    if not isinstance(data, dict) or not data.get("ok"):
        return {"ok": False, "error": str((data or {}).get("error") or "Phản hồi Cloud Sync không hợp lệ.")}

    api_keys = [str(k).strip() for k in (data.get("api_keys") or []) if str(k).strip()]
    claude_keys = [str(k).strip() for k in (data.get("claude_keys") or []) if str(k).strip()]
    cookies = [c for c in (data.get("cookies") or []) if isinstance(c, dict) and c.get("cookie_gz_b64")]

    updates: Dict[str, Any] = {}
    if api_keys:
        updates["codex_api_keys"] = api_keys
        ensure_codex_config_toml(api_keys[0])
    if claude_keys:
        updates["claude_api_keys"] = claude_keys

    cookie_owner_applied = ""
    local_cookie = YOUTUBE_COOKIE_FILE
    need_cookie = force_overwrite_cookie or (not local_cookie.is_file()) or (local_cookie.stat().st_size < 100)
    if cookies and need_cookie:
        chosen = cookies[0]
        try:
            decoded = decompress_cookie_text(str(chosen["cookie_gz_b64"]))
            if len(decoded.strip()) >= 80:
                local_cookie.parent.mkdir(parents=True, exist_ok=True)
                tmp_ck = local_cookie.with_suffix(".txt.tmp")
                tmp_ck.write_text(decoded, encoding="utf-8")
                os.replace(str(tmp_ck), str(local_cookie))
                cookie_owner_applied = str(chosen.get("owner") or "Shared")
                updates["youtube_cookie_file"] = str(local_cookie)
                updates["active_cookie_owner"] = cookie_owner_applied
        except Exception as exc:
            logger.warning("⚠️ [CloudSync] Không giải mã được cookie dùng chung: %s", exc)

    if updates:
        save_app_settings(updates)

    return {
        "ok": True,
        "api_keys": api_keys,
        "claude_keys": claude_keys,
        "cookies_count": len(cookies),
        "cookie_owner_applied": cookie_owner_applied,
        "server_time": data.get("server_time", ""),
    }


def upload_my_cookie(cookie_path: Optional[str | Path] = None, owner: str = "") -> Dict[str, Any]:
    """Nén youtube_cookies.txt và đẩy lên ReviewVideoPro_Sync để chia sẻ cho cả team."""
    import requests

    cfg = load_app_settings()
    eff_url, eff_secret, default_owner = get_sync_settings(cfg)
    if not eff_url or "script.google.com" not in eff_url:
        return {"ok": False, "skipped": True, "error": "Chưa có Apps Script Cloud Sync URL."}

    ck_file = Path(cookie_path) if cookie_path else YOUTUBE_COOKIE_FILE
    if not ck_file.is_file() or ck_file.stat().st_size < 80:
        return {"ok": False, "error": "Chưa có file youtube_cookies.txt hợp lệ trên máy."}

    eff_owner = (owner or default_owner).strip() or socket.gethostname()
    gz_b64 = compress_cookie_text(ck_file.read_text(encoding="utf-8", errors="replace"))
    try:
        resp = requests.post(
            eff_url,
            json={
                "secret": eff_secret,
                "action": "upload_cookie",
                "owner": eff_owner,
                "cookie_gz_b64": gz_b64,
            },
            timeout=20,
            allow_redirects=True,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and data.get("ok"):
            return {"ok": True, "owner": eff_owner}
        return {"ok": False, "error": str((data or {}).get("error") or "Upload cookie thất bại.")}
    except Exception as exc:
        return {"ok": False, "error": f"Lỗi đẩy cookie lên Cloud Sync: {exc}"}
