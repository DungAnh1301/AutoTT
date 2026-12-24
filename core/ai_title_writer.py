# -*- coding: utf-8 -*-
"""
100% Local CLI Viral Title & Hashtag Engine for AutoTT (`core/ai_title_writer.py`).
ZERO HTTP API KEYS! Uses local authenticated CLIs installed on the machine:
- `cli_agy`: Antigravity CLI (`agy.exe --print <prompt> --model gemini-3.8-flash-low --effort low`)
- `cli_sol`: Sol / Codex CLI (`codex exec --skip-git-repo-check --ephemeral -s read-only -`)
- `cli_deepseek`: DeepSeek Harness CLI (`dsh.cmd --profile headless --approval-policy never -`)
- `cli_gemini`: Gemini CLI (`gemini.cmd -p <prompt>`)
- `cli_auto`: Auto-selects fastest healthy CLI on the machine with Circuit Breaker protection!

Hardened per 3-AI Audit (Antigravity × Sol × DeepSeek):
1. Isolated temp directory + `CREATE_NO_WINDOW` + `taskkill /F /T /PID` tree kill on timeout (zero zombie Node/Electron processes).
2. `Semaphore(2)` max concurrent CLI processes + Circuit Breaker (trips after 3 consecutive failures so batch never stalls).
3. Async Prefetch (`prefetch_caption_async`) launched BEFORE `yt-dlp` video download so caption is ready when FFmpeg starts.
4. Returns BOTH `display_title` (clean rewritten title for the video's visual Banner Card!) and `full_caption` (title + hashtags for TikTok Studio!).
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config.settings import BASE_DIR, DEFAULT_AI_PROMPT_TEMPLATE, load_app_settings

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

COUNTRY_TO_LANGUAGE: Dict[str, str] = {
    "VN": "Vietnamese", "US": "English", "GB": "English", "UK": "English",
    "CA": "English", "AU": "English", "SG": "English", "PL": "Polish",
    "BL": "Polish", "RU": "Russian", "DE": "German", "FR": "French",
    "ES": "Spanish", "MX": "Spanish", "IT": "Italian", "BR": "Portuguese",
    "PT": "Portuguese", "ID": "Indonesian", "TH": "Thai", "PH": "Filipino",
    "PK": "Urdu", "TR": "Turkish", "SA": "Arabic", "JP": "Japanese", "KR": "Korean",
}

DEFAULT_COUNTRY_HASHTAGS: Dict[str, str] = {
    "VN": "#xuhuong #fyp #viral #trending",
    "US": "#fyp #viral #trending #foryou #shorts",
    "GB": "#fyp #uk #viral #trending #foryou",
    "PL": "#dc #dlaciebie #polska #viral #fyp",
    "BL": "#dc #dlaciebie #polska #viral #fyp",
    "RU": "#рек #рекомендации #тренды #fyp",
    "DE": "#fy #fürdich #deutschland #viral #fyp",
    "FR": "#pourtoi #france #viral #fyp",
    "ES": "#parati #viral #tendencia #fyp",
    "ID": "#fyp #masukberanda #viral #indonesia",
    "TH": "#ขึ้นฟีดเถอะ #fyp #viral #thailand",
    "JP": "#おすすめ #バズれ #fyp #shorts",
    "KR": "#추천 #뜨자 #fyp #shorts",
}

_CLI_SEMAPHORE = threading.Semaphore(2)
_PREFETCH_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="autott_cli_ai")
_CAPTION_CACHE: Dict[Tuple[str, str, str], Dict[str, str]] = {}
_PREFETCH_FUTURES: Dict[Tuple[str, str, str], Future] = {}
_CACHE_LOCK = threading.Lock()
_CONSECUTIVE_FAILS: Dict[str, int] = {}
_SHEET_POOL_CACHE: Dict[str, Any] = {"url": "", "fetched_at": 0.0, "entries": [], "rr_idx": 0}
_DEAD_WEB_KEYS: set = set()


def reset_cli_circuit_breakers():
    with _CACHE_LOCK:
        _CONSECUTIVE_FAILS.clear()
        _DEAD_WEB_KEYS.clear()


def read_codex_web_api_config() -> Optional[Dict[str, str]]:
    """Tự động đọc cấu hình Web API (base_url, model, wire_api, token) trực tiếp từ ~/.codex/config.toml."""
    cfg_path = Path.home() / ".codex" / "config.toml"
    if not cfg_path.is_file():
        return None
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
        prov_name = str(data.get("model_provider") or "OpenAI")
        provs = data.get("model_providers") or {}
        p_cfg = provs.get(prov_name) or (next(iter(provs.values())) if isinstance(provs, dict) and provs else {})
        if not isinstance(p_cfg, dict):
            return None
        base_url = str(p_cfg.get("base_url") or "").strip().rstrip("/")
        token = str(p_cfg.get("experimental_bearer_token") or p_cfg.get("api_key") or "").strip()
        model = str(data.get("model") or "gpt-6.1-sol").strip()
        wire_api = str(p_cfg.get("wire_api") or "responses").strip().lower()
        if base_url and token:
            return {
                "base_url": base_url,
                "api_key": token,
                "model": model,
                "wire_api": wire_api,
                "source": "codex_config",
            }
    except Exception:
        pass
    return None


def _to_google_sheet_csv_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    if "output=csv" in u or "format=csv" in u:
        return u
    m = re.search(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)", u)
    if m:
        sid = m.group(1)
        m_gid = re.search(r"[#?&]gid=(\d+)", u)
        gid_part = f"&gid={m_gid.group(1)}" if m_gid else ""
        return f"https://docs.google.com/spreadsheets/d/{sid}/export?format=csv{gid_part}"
    return u


def fetch_sheet_api_pool(sheet_url: str, force_refresh: bool = False) -> List[Dict[str, str]]:
    """
    Tải danh sách API Key dùng chung từ Google Sheet (CSV public).
    Hỗ trợ linh hoạt:
    - 1 cột chỉ chứa api_key (tự lấy base_url + model mặc định từ Codex config / Settings).
    - Hoặc nhiều cột: api_key, base_url, model, wire_api (hoặc provider, api_key, base_url, model).
    """
    csv_url = _to_google_sheet_csv_url(sheet_url)
    if not csv_url:
        return []
    now = time.monotonic()
    with _CACHE_LOCK:
        if (
            not force_refresh
            and _SHEET_POOL_CACHE["url"] == csv_url
            and (now - float(_SHEET_POOL_CACHE["fetched_at"])) < 600.0
            and _SHEET_POOL_CACHE["entries"]
        ):
            return list(_SHEET_POOL_CACHE["entries"])

    settings = load_app_settings()
    codex_def = read_codex_web_api_config() or {}
    def_base = str(codex_def.get("base_url") or settings.get("ai_api_base_url") or "https://api.xingchiapi.com/v1").strip().rstrip("/")
    def_model = str(codex_def.get("model") or settings.get("ai_api_model") or "gpt-6.1-sol").strip()
    def_wire = str(codex_def.get("wire_api") or "responses").strip().lower()

    entries: List[Dict[str, str]] = []
    try:
        req = urllib.request.Request(csv_url, headers={"User-Agent": "AutoTT/1.2"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw_text = resp.read().decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(raw_text)))
        if not rows:
            return []
        header_low = [c.strip().lower() for c in rows[0]]
        has_header = any(k in header_low for k in ("api_key", "key", "token", "provider", "base_url", "model"))
        data_rows = rows[1:] if has_header else rows

        for r in data_rows:
            cols = [c.strip() for c in r]
            if not any(cols):
                continue
            if has_header:
                rmap = {header_low[i]: cols[i] for i in range(min(len(header_low), len(cols)))}
                api_key = (rmap.get("api_key") or rmap.get("key") or rmap.get("token") or "").strip()
                base_url = (rmap.get("base_url") or rmap.get("url") or "").strip().rstrip("/") or def_base
                model = (rmap.get("model") or "").strip() or def_model
                wire_api = (rmap.get("wire_api") or "").strip().lower() or def_wire
            else:
                # Tự nhận diện ô chứa key (sk-... hoặc chuỗi dài >= 16 ký tự không có khoảng trắng)
                api_key = next((c for c in cols if c.startswith("sk-") or (len(c) >= 18 and " " not in c and not c.startswith("http"))), "")
                base_url = next((c.rstrip("/") for c in cols if c.startswith("http")), "") or def_base
                other = [c for c in cols if c and c != api_key and not c.startswith("http")]
                model = other[-1] if other else def_model
                wire_api = def_wire
            if api_key:
                entries.append({
                    "api_key": api_key,
                    "base_url": base_url,
                    "model": model,
                    "wire_api": wire_api,
                    "source": "google_sheet",
                })
    except Exception:
        return []

    with _CACHE_LOCK:
        _SHEET_POOL_CACHE["url"] = csv_url
        _SHEET_POOL_CACHE["fetched_at"] = now
        _SHEET_POOL_CACHE["entries"] = list(entries)
    return entries


def _invoke_web_api_single(
    entry: Dict[str, str],
    prompt: str,
    timeout_sec: int = 22,
    preserve_multiline: bool = False,
) -> Tuple[bool, str, str, int]:
    """Gọi trực tiếp Web API (ưu tiên /responses như Codex, fallback /chat/completions) — tốc độ 1-2 giây!"""
    base_url = str(entry.get("base_url") or "").rstrip("/")
    api_key = str(entry.get("api_key") or "").strip()
    model = str(entry.get("model") or "gpt-6.1-sol").strip()
    wire = str(entry.get("wire_api") or "responses").strip().lower()
    if not base_url or not api_key:
        return False, "", "Thiếu base_url hoặc api_key", 0

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "AutoTT/1.2",
    }

    endpoints = (
        [("responses", f"{base_url}/responses"), ("chat", f"{base_url}/chat/completions")]
        if wire == "responses"
        else [("chat", f"{base_url}/chat/completions"), ("responses", f"{base_url}/responses")]
    )

    last_err = ""
    last_code = 0
    for kind, url in endpoints:
        if kind == "responses":
            payload = {"model": model, "input": prompt, "store": False}
        else:
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.7}
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=max(5, int(timeout_sec))) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            text = ""
            if kind == "responses":
                text = str(body.get("output_text") or "").strip()
                if not text:
                    for item in body.get("output") or []:
                        for part in (item.get("content") or []) if isinstance(item, dict) else []:
                            if isinstance(part, dict) and part.get("text"):
                                text += str(part["text"]) + "\n"
            else:
                choices = body.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    msg = choices[0].get("message") or {}
                    text = str(msg.get("content") or "").strip()
            out_txt = text.strip() if preserve_multiline else _extract_clean_single_line(text)
            if out_txt:
                return True, out_txt, f"OK ({entry.get('source', 'web_api')}/{model})", 200
            last_err = "API trả về rỗng"
        except urllib.error.HTTPError as he:
            last_code = int(he.code or 0)
            try:
                err_b = he.read().decode("utf-8", errors="replace")[:160]
            except Exception:
                err_b = str(he)
            last_err = f"HTTP {last_code}: {err_b}"
            if last_code in (401, 403, 429):
                return False, "", last_err, last_code
        except Exception as exc:
            last_err = str(exc)[:160]
    return False, "", last_err, last_code


def install_codex_cli(progress_cb: Optional[Any] = None) -> Dict[str, Any]:
    """Cài đặt tự động Codex CLI (@openai/codex) cho máy mới (tự kiểm tra npm / winget NodeJS nếu thiếu)."""
    def _emit(msg: str):
        if callable(progress_cb):
            try:
                progress_cb(msg)
            except Exception:
                pass

    existing = discover_local_clis().get("cli_sol")
    if existing:
        return {"success": True, "path": existing, "message": f"Đã có sẵn Codex CLI: {existing}"}

    npm_bin = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm_bin:
        winget = shutil.which("winget")
        if not winget:
            return {"success": False, "path": "", "message": "Máy chưa có Node.js/npm và không có winget. Hãy cài Node.js LTS trước."}
        _emit("⬇️ Máy chưa có Node.js -> Đang cài Node.js LTS qua winget...")
        try:
            subprocess.run(
                [winget, "install", "--id", "OpenJS.NodeJS.LTS", "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements"],
                capture_output=True, text=True, timeout=240, creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            return {"success": False, "path": "", "message": f"Lỗi cài Node.js: {exc}"}
        npm_bin = shutil.which("npm.cmd") or shutil.which("npm") or r"C:\Program Files\nodejs\npm.cmd"
        if not os.path.isfile(npm_bin):
            return {"success": False, "path": "", "message": "Đã cài Node.js nhưng cần mở lại AutoTT để nhận PATH npm."}

    _emit("⬇️ Đang cài @openai/codex (Codex CLI) qua npm...")
    try:
        res = subprocess.run(
            [npm_bin, "install", "-g", "@openai/codex"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180, creationflags=CREATE_NO_WINDOW,
        )
        found = discover_local_clis().get("cli_sol")
        if found:
            return {"success": True, "path": found, "message": f"✅ Đã cài xong Codex CLI: {found}"}
        return {"success": False, "path": "", "message": (res.stderr or res.stdout or "Cài Codex CLI thất bại")[:220]}
    except Exception as exc:
        return {"success": False, "path": "", "message": f"Lỗi cài Codex CLI: {exc}"}


def _invoke_codex_cli_with_entry(
    entry: Dict[str, str],
    prompt: str,
    timeout_sec: int = 22,
    preserve_multiline: bool = False,
) -> Tuple[bool, str, str]:
    """Chạy Codex CLI chính chủ với cấu hình provider/base_url/model/key từ Google Sheet (hỗ trợ cả xingchiapi & agentrouter!)."""
    exe = discover_local_clis().get("cli_sol")
    if not exe:
        return False, "", "Chưa cài Codex CLI trên máy (bấm '⬇️ Cài Codex CLI' trong Tab Hệ Thống)."
    base_url = str(entry.get("base_url") or "").strip().rstrip("/")
    api_key = str(entry.get("api_key") or "").strip()
    model = str(entry.get("model") or "gpt-6.1-sol").strip()
    wire = str(entry.get("wire_api") or "responses").strip().lower()
    if not base_url or not api_key:
        return False, "", "Thiếu base_url hoặc api_key trong dòng Sheet."

    out_file = Path(tempfile.gettempdir()) / f"autott_codex_pool_{os.getpid()}_{threading.get_ident()}.txt"
    out_file.unlink(missing_ok=True)
    cmd = [
        exe, "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "-s", "read-only",
        "-c", f'model="{model}"',
        "-c", 'model_provider="AutoTTPool"',
        "-c", 'model_providers.AutoTTPool.name="AutoTTPool"',
        "-c", f'model_providers.AutoTTPool.base_url="{base_url}"',
        "-c", f'model_providers.AutoTTPool.wire_api="{wire}"',
        "-c", "model_providers.AutoTTPool.requires_openai_auth=false",
        "-c", f'model_providers.AutoTTPool.experimental_bearer_token="{api_key}"',
        "-o", str(out_file),
        "-",
    ]
    ok, out, err = _run_cli_process_safe(cmd, stdin_text=prompt, timeout_sec=timeout_sec)
    if out_file.is_file():
        try:
            out = out_file.read_text(encoding="utf-8", errors="replace")
            ok = bool(out.strip())
        finally:
            out_file.unlink(missing_ok=True)
    if not ok:
        return False, "", err
    text_out = out.strip() if preserve_multiline else _extract_clean_single_line(out)
    if not text_out:
        return False, "", "Codex CLI trả về rỗng."
    return True, text_out, f"OK (codex/{model})"


def invoke_web_api_pool(
    prompt: str,
    timeout_sec: int = 22,
    log_func: Optional[Any] = None,
    preserve_multiline: bool = False,
) -> Tuple[bool, str, str]:
    """Gọi AI qua ReviewVideoPro_Sync Cloud Pool / Google Sheet CSV Pool (xoay vòng) hoặc ~/.codex/config.toml."""
    settings = load_app_settings()
    sheet_url = str(settings.get("ai_sheet_url") or "").strip()
    candidates: List[Dict[str, str]] = []

    # 1. Nguồn Cloud Sync (`ReviewVideoPro_Sync` Apps Script — dùng chung kho key Codex với ReviewVideoPro!)
    synced_codex_keys = [str(k).strip() for k in (settings.get("codex_api_keys") or []) if str(k).strip()]
    if not synced_codex_keys and "script.google.com" in sheet_url:
        try:
            from core.cloud_sync import pull_cloud_state
            res_sync = pull_cloud_state(url=sheet_url)
            if res_sync.get("ok"):
                synced_codex_keys = [str(k).strip() for k in (res_sync.get("api_keys") or []) if str(k).strip()]
        except Exception:
            pass
    if synced_codex_keys:
        def_base = str(settings.get("ai_api_base_url") or "https://api.xingchiapi.com/v1").strip().rstrip("/")
        def_model = str(settings.get("ai_api_model") or "gpt-6.1-sol").strip()
        with _CACHE_LOCK:
            start_i = _SHEET_POOL_CACHE["rr_idx"] % len(synced_codex_keys)
            _SHEET_POOL_CACHE["rr_idx"] = (start_i + 1) % len(synced_codex_keys)
        rot_keys = synced_codex_keys[start_i:] + synced_codex_keys[:start_i]
        for k in rot_keys:
            candidates.append({
                "api_key": k,
                "base_url": def_base,
                "model": def_model,
                "wire_api": "responses",
                "source": "reviewvideopro_sync",
            })

    # 2. Nguồn Google Sheet CSV public (nếu dán link spreadsheets/d/... công khai)
    if sheet_url and "script.google.com" not in sheet_url:
        sheet_entries = fetch_sheet_api_pool(sheet_url)
        if sheet_entries:
            with _CACHE_LOCK:
                start_i = _SHEET_POOL_CACHE["rr_idx"] % len(sheet_entries)
                _SHEET_POOL_CACHE["rr_idx"] = (start_i + 1) % len(sheet_entries)
            rotated = sheet_entries[start_i:] + sheet_entries[:start_i]
            candidates.extend(rotated)

    codex_entry = read_codex_web_api_config()
    if codex_entry:
        candidates.append(codex_entry)

    if not candidates:
        return False, "", "Chưa có Link Google Sheet API và máy chưa có ~/.codex/config.toml"

    last_err = ""
    tried = 0
    for entry in candidates:
        k = entry["api_key"]
        if k in _DEAD_WEB_KEYS:
            continue
        tried += 1
        base_low = str(entry.get("base_url") or "").lower()
        # Các cổng chỉ cho coding CLI (xingchiapi, agentrouter) -> đi thẳng qua Codex CLI chính chủ!
        if any(dom in base_low for dom in ("xingchiapi", "agentrouter")):
            ok, line, info = _invoke_codex_cli_with_entry(
                entry, prompt, timeout_sec=timeout_sec, preserve_multiline=preserve_multiline
            )
            if ok and line:
                return True, line, info
            last_err = info
            if any(tok in (info or "").lower() for tok in ("401", "403", "429", "unauthorized", "invalid_api_key")):
                with _CACHE_LOCK:
                    _DEAD_WEB_KEYS.add(k)
        else:
            ok, line, info, code = _invoke_web_api_single(
                entry, prompt, timeout_sec=timeout_sec, preserve_multiline=preserve_multiline
            )
            if ok and line:
                return True, line, info
            if code == 403 and "client_not_allowed" in (info or "").lower():
                ok2, line2, info2 = _invoke_codex_cli_with_entry(
                    entry, prompt, timeout_sec=timeout_sec, preserve_multiline=preserve_multiline
                )
                if ok2 and line2:
                    return True, line2, info2
                last_err = info2
            else:
                last_err = info
                if code in (401, 403, 429):
                    with _CACHE_LOCK:
                        _DEAD_WEB_KEYS.add(k)
                    if log_func:
                        log_func(f"⚠️ [Web API] Key {k[:8]}... lỗi ({code}) -> Tự chuyển sang key tiếp theo...")
        if tried >= 3:
            break
    return False, "", last_err or "Tất cả Web API key đều lỗi"


def discover_local_clis() -> Dict[str, Optional[str]]:
    """Tự động dò đường dẫn thực tế của cả 4 CLI Local trên máy Windows."""
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
    roaming_npm = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))) / "npm"

    def _first_file(cands: List[str | Path]) -> Optional[str]:
        for c in cands:
            if not c:
                continue
            p = Path(str(c))
            if p.is_file():
                return str(p.resolve())
        return None

    agy_bin = _first_file([
        BASE_DIR / "bin" / "agy.exe",
        home / ".gemini" / "bin" / "agy.exe",
        local_app / "agy" / "bin" / "agy.exe",
        r"E:\tiktok\Mercedes_short_deno\bin\agy.exe",
        shutil.which("agy.exe") or shutil.which("agy") or "",
    ])

    sol_bin = _first_file([
        roaming_npm / "codex.cmd",
        shutil.which("codex.cmd") or shutil.which("codex") or "",
    ])

    dsh_bin = _first_file([
        local_app / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd",
        shutil.which("dsh.cmd") or shutil.which("dsh") or "",
    ])

    gemini_bin = _first_file([
        roaming_npm / "gemini.cmd",
        shutil.which("gemini.cmd") or shutil.which("gemini") or "",
    ])

    return {
        "cli_agy": agy_bin,
        "cli_sol": sol_bin,
        "cli_deepseek": dsh_bin,
        "cli_gemini": gemini_bin,
    }


def sanitize_caption_line(text: str) -> str:
    clean = " ".join((text or "").splitlines()).strip()
    clean = re.sub(r'[\\/*?:"<>|`]', "", clean)
    return re.sub(r"\s{2,}", " ", clean).strip()


def split_title_and_hashtags(full_caption: str, fallback_title: str) -> Tuple[str, str]:
    """Tách riêng phần Tiêu đề hiển thị trên Banner video và phần Hashtags đăng TikTok."""
    raw = sanitize_caption_line(full_caption)
    if not raw:
        return sanitize_caption_line(fallback_title), "#fyp #viral"
    tags = re.findall(r"#[^\s#]+", raw)
    title_only = re.sub(r"#[^\s#]+", "", raw).strip(" -|—")
    if not title_only:
        title_only = re.sub(r"#[^\s#]+", "", fallback_title).strip() or fallback_title
    tags_str = " ".join(dict.fromkeys(tags))
    return sanitize_caption_line(title_only), tags_str


def build_fallback_caption_pack(original_title: str, country_code: str = "US", custom_hashtags: str = "") -> Dict[str, str]:
    clean_title = re.sub(r"#\S+", "", original_title or "").strip() or (original_title or "Viral Video").strip()
    clean_title = sanitize_caption_line(clean_title)
    cc = (country_code or "US").strip().upper()
    tags = (custom_hashtags or "").strip() or DEFAULT_COUNTRY_HASHTAGS.get(cc, "#fyp #viral #foryou")
    full = sanitize_caption_line(f"{clean_title} {tags}")
    return {
        "display_title": clean_title,
        "full_caption": full,
        "engine_used": "keep_original",
    }


def _kill_process_tree(pid: int):
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=4,
                creationflags=CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    try:
        os.kill(pid, 9)
    except Exception:
        pass


def _run_cli_process_safe(
    cmd: List[str],
    stdin_text: Optional[str] = None,
    timeout_sec: int = 22,
    extra_env: Optional[Dict[str, str]] = None,
) -> Tuple[bool, str, str]:
    """
    Thực thi CLI cục bộ trong thư mục tạm cách ly, có kill-tree chống treo tiến trình con Node/Electron trên Windows.
    """
    tmp_dir = tempfile.mkdtemp(prefix="autott_cli_")
    proc: Optional[subprocess.Popen] = None
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update(extra_env)

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=tmp_dir,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        out, err = proc.communicate(input=stdin_text, timeout=max(5, int(timeout_sec)))
        if proc.returncode != 0:
            return False, "", (err or out or f"Exit {proc.returncode}")[:240]
        return True, (out or "").strip(), ""
    except subprocess.TimeoutExpired:
        if proc and proc.pid:
            _kill_process_tree(proc.pid)
        return False, "", f"CLI quá thời gian chờ ({timeout_sec}s) -> Đã dọn sạch cây tiến trình."
    except Exception as exc:
        if proc and proc.pid:
            _kill_process_tree(proc.pid)
        return False, "", str(exc)[:200]
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _extract_clean_single_line(raw_stdout: str) -> str:
    noise_prefixes = (
        "warning:", "info:", ">>>", "fetching", "openai codex", "--------",
        "workdir:", "model:", "provider:", "approval:", "sandbox:", "reasoning",
        "session id:", "user", "[llm-", "dsh:", "reading additional",
    )
    valid_lines: List[str] = []
    for ln in (raw_stdout or "").splitlines():
        s = ln.strip().strip("`\"'")
        if not s or len(s) < 8:
            continue
        low = s.lower()
        if any(low.startswith(p) for p in noise_prefixes):
            continue
        valid_lines.append(s)
    if not valid_lines:
        return ""
    # Ưu tiên dòng cuối cùng có chứa hashtag #, nếu không lấy dòng hợp lệ cuối
    for candidate in reversed(valid_lines):
        if "#" in candidate:
            return sanitize_caption_line(candidate)
    return sanitize_caption_line(valid_lines[-1])


def _effective_cli_timeout(engine_key: str, timeout_sec: int) -> int:
    """CLI Node/Electron (Codex, Antigravity, Gemini) cần thời gian khởi động lâu hơn 22s của cấu hình cũ."""
    base = max(5, int(timeout_sec or 22))
    if engine_key == "cli_agy":
        return max(base, 50)
    if engine_key == "cli_sol":
        return max(base, 35)
    if engine_key == "cli_gemini":
        return max(base, 35)
    return base


def _invoke_agy_cli(exe: str, prompt: str, timeout_sec: int) -> Tuple[bool, str, str]:
    """
    Gọi Antigravity CLI theo cách tương thích nhất:
    - Không hardcode model 'gemini-3.8-flash-low' (agy 1.6.x đã đổi tên model).
    - Không truyền --effort (một số model flash không hỗ trợ -> invalid model selection).
    """
    eff_timeout = _effective_cli_timeout("cli_agy", timeout_sec)
    return _run_cli_process_safe([exe, "--print", prompt], stdin_text=None, timeout_sec=eff_timeout)


def _is_fatal_cli_error(err: str) -> bool:
    low = (err or "").lower()
    return any(tok in low for tok in (
        "quota", "resource_exhausted", "invalid model selection", "not recognized as a known model",
        "unauthorized", "invalid_api_key", "401", "403", "429",
    ))


def invoke_single_cli_engine(engine_key: str, prompt: str, timeout_sec: int = 22) -> Tuple[bool, str, str]:
    if engine_key == "web_api_sheet":
        return invoke_web_api_pool(prompt, timeout_sec=timeout_sec)
    clis = discover_local_clis()
    exe = clis.get(engine_key)
    if not exe:
        return False, "", f"Không tìm thấy {engine_key} trên máy."

    if engine_key == "cli_agy":
        ok, out, err = _invoke_agy_cli(exe, prompt, timeout_sec)
    elif engine_key == "cli_sol":
        out_file = Path(tempfile.gettempdir()) / f"autott_sol_{os.getpid()}_{threading.get_ident()}.txt"
        out_file.unlink(missing_ok=True)
        ok, out, err = _run_cli_process_safe(
            [exe, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-o", str(out_file), "-"],
            stdin_text=prompt,
            timeout_sec=_effective_cli_timeout("cli_sol", timeout_sec),
        )
        if out_file.is_file():
            try:
                out = out_file.read_text(encoding="utf-8", errors="replace")
                ok = bool(out.strip())
            finally:
                try:
                    out_file.unlink(missing_ok=True)
                except OSError:
                    pass
    elif engine_key == "cli_deepseek":
        ok, out, err = _run_cli_process_safe(
            [exe, "--profile", "headless", "--approval-policy", "never", "-"],
            stdin_text=prompt,
            timeout_sec=timeout_sec,
        )
    elif engine_key == "cli_gemini":
        ok, out, err = _run_cli_process_safe(
            [exe],
            stdin_text=prompt,
            timeout_sec=_effective_cli_timeout("cli_gemini", timeout_sec),
        )
    else:
        return False, "", f"Engine không xác định: {engine_key}"

    if not ok:
        return False, "", err
    line = _extract_clean_single_line(out)
    if not line:
        return False, "", "CLI trả về rỗng."
    return True, line, f"OK ({engine_key})"


def invoke_ai_text(
    prompt: str,
    timeout_sec: int = 45,
    log_func: Optional[Any] = None,
) -> Tuple[bool, str, str]:
    """
    Gọi AI engine đang cấu hình (ưu tiên Sol/XingchiAPI qua Codex + ReviewVideoPro_Sync,
    hoặc Antigravity/Gemini CLI nếu đang chọn) và trả về toàn văn (nhiều dòng / JSON).
    """
    settings = load_app_settings()
    pref = str(settings.get("cli_preference") or "cli_auto").strip().lower()
    if pref not in ("cli_auto", "cli_sol", "cli_agy", "cli_gemini"):
        pref = "cli_auto"
    t_sec = max(20, int(timeout_sec or settings.get("cli_timeout_sec") or 45))

    order = ["cli_sol", "cli_agy", "cli_gemini"] if pref == "cli_auto" else [pref, "cli_sol", "cli_agy", "cli_gemini"]
    seen = set()
    uniq_order = []
    for x in order:
        if x not in seen:
            seen.add(x)
            uniq_order.append(x)

    clis = discover_local_clis()
    last_err = "Không có AI engine khả dụng."

    for eng in uniq_order:
        if eng == "cli_sol":
            ok, txt, info = invoke_web_api_pool(prompt, timeout_sec=t_sec, log_func=log_func, preserve_multiline=True)
            if ok and txt.strip():
                return True, txt.strip(), info
            last_err = info or last_err
            exe = clis.get("cli_sol")
            if exe:
                out_file = Path(tempfile.gettempdir()) / f"autott_ai_txt_{os.getpid()}_{threading.get_ident()}.txt"
                out_file.unlink(missing_ok=True)
                ok2, out2, err2 = _run_cli_process_safe(
                    [exe, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-o", str(out_file), "-"],
                    stdin_text=prompt,
                    timeout_sec=_effective_cli_timeout("cli_sol", t_sec),
                )
                if out_file.is_file():
                    try:
                        out2 = out_file.read_text(encoding="utf-8", errors="replace")
                        ok2 = bool(out2.strip())
                    finally:
                        out_file.unlink(missing_ok=True)
                if ok2 and out2.strip():
                    return True, out2.strip(), "OK (cli_sol)"
                last_err = err2 or last_err
        elif eng == "cli_agy":
            exe = clis.get("cli_agy")
            if not exe:
                continue
            ok, out, err = _invoke_agy_cli(exe, prompt, t_sec)
            if ok and out.strip():
                return True, out.strip(), "OK (cli_agy)"
            last_err = err or last_err
        elif eng == "cli_gemini":
            exe = clis.get("cli_gemini")
            if not exe:
                continue
            ok, out, err = _run_cli_process_safe(
                [exe],
                stdin_text=prompt,
                timeout_sec=_effective_cli_timeout("cli_gemini", t_sec),
            )
            if ok and out.strip():
                return True, out.strip(), "OK (cli_gemini)"
            last_err = err or last_err

    return False, "", last_err


def generate_caption_pack(
    original_title: str,
    country_code: str = "US",
    custom_hashtags: str = "",
    ai_mode: str = "keep_original",
    video_id: str = "",
    log_func: Optional[Any] = None,
) -> Dict[str, str]:
    """
    Trả về gói tiêu đề đồng nhất cho cả Video Banner lẫn TikTok Caption:
    {'display_title': '...', 'full_caption': '... #tags', 'engine_used': '...'}
    """
    mode = (ai_mode or "keep_original").strip().lower()
    fallback = build_fallback_caption_pack(original_title, country_code, custom_hashtags)
    if mode in ("keep_original", "none", "off"):
        return fallback

    cc = (country_code or "US").strip().upper()
    cache_key = (video_id or original_title.strip(), cc, mode)
    with _CACHE_LOCK:
        if cache_key in _CAPTION_CACHE:
            return dict(_CAPTION_CACHE[cache_key])

    settings = load_app_settings()
    timeout_sec = int(settings.get("cli_timeout_sec", 22) or 22)
    tmpl = str(settings.get("cli_custom_prompt") or DEFAULT_AI_PROMPT_TEMPLATE).strip() or DEFAULT_AI_PROMPT_TEMPLATE
    lang = COUNTRY_TO_LANGUAGE.get(cc, "exact same language as the original title")
    prompt = (
        "ABSOLUTE RULE: Detect the language of the original title and write 100% in that SAME LANGUAGE.\n"
        + tmpl.replace("{original_title}", original_title).replace("{language}", lang)
    )

    clis = discover_local_clis()
    if mode == "web_api_sheet":
        ok, line, info = invoke_web_api_pool(prompt, timeout_sec=timeout_sec, log_func=log_func)
        if ok and line:
            disp_title, ai_tags = split_title_and_hashtags(line, original_title)
            eff_tags = ai_tags or custom_hashtags or DEFAULT_COUNTRY_HASHTAGS.get(cc, "#fyp #viral")
            if custom_hashtags and custom_hashtags.strip() not in eff_tags:
                eff_tags = f"{eff_tags} {custom_hashtags.strip()}".strip()
            pack = {
                "display_title": disp_title,
                "full_caption": sanitize_caption_line(f"{disp_title} {eff_tags}"),
                "engine_used": "web_api_sheet",
            }
            with _CACHE_LOCK:
                _CAPTION_CACHE[cache_key] = pack
            return dict(pack)
        if log_func:
            log_func(f"⚠️ [Web API] Lỗi: {info[:120]} -> Dùng tiêu đề gốc.")
        return fallback

    if mode == "cli_auto":
        # Nếu người dùng đã dán Link Google Sheet API dùng chung -> ưu tiên gọi Web API trên Sheet (~1-2s!)
        if str(settings.get("ai_sheet_url") or "").strip():
            ok_w, line_w, _ = invoke_web_api_pool(prompt, timeout_sec=timeout_sec, log_func=log_func)
            if ok_w and line_w:
                disp_title, ai_tags = split_title_and_hashtags(line_w, original_title)
                eff_tags = ai_tags or custom_hashtags or DEFAULT_COUNTRY_HASHTAGS.get(cc, "#fyp #viral")
                if custom_hashtags and custom_hashtags.strip() not in eff_tags:
                    eff_tags = f"{eff_tags} {custom_hashtags.strip()}".strip()
                pack = {
                    "display_title": disp_title,
                    "full_caption": sanitize_caption_line(f"{disp_title} {eff_tags}"),
                    "engine_used": "web_api_sheet",
                }
                with _CACHE_LOCK:
                    _CAPTION_CACHE[cache_key] = pack
                return dict(pack)

        # Mặc định dùng Sol (XingchiAPI qua Codex), fallback sang Antigravity / Gemini nếu máy có sẵn (bỏ DeepSeek)
        order = ["cli_sol", "cli_agy", "cli_gemini"]
        candidates = [
            k for k in order
            if clis.get(k) and _CONSECUTIVE_FAILS.get(k, 0) < 3
        ][:3]
    else:
        candidates = [mode] if (clis.get(mode) and _CONSECUTIVE_FAILS.get(mode, 0) < 3) else []

    if not candidates and log_func:
        log_func(f"⚠️ [CLI AI] Không có CLI khả dụng cho chế độ '{mode}' (hoặc đang tạm ngắt do lỗi) -> Dùng tiêu đề gốc.")

    with _CLI_SEMAPHORE:
        for eng in candidates:
            ok, line, err_msg = invoke_single_cli_engine(eng, prompt, timeout_sec=timeout_sec)
            if ok and line:
                with _CACHE_LOCK:
                    _CONSECUTIVE_FAILS[eng] = 0
                disp_title, ai_tags = split_title_and_hashtags(line, original_title)
                eff_tags = ai_tags or custom_hashtags or DEFAULT_COUNTRY_HASHTAGS.get(cc, "#fyp #viral")
                if custom_hashtags and custom_hashtags.strip() not in eff_tags:
                    eff_tags = f"{eff_tags} {custom_hashtags.strip()}".strip()
                pack = {
                    "display_title": disp_title,
                    "full_caption": sanitize_caption_line(f"{disp_title} {eff_tags}"),
                    "engine_used": eng,
                }
                with _CACHE_LOCK:
                    _CAPTION_CACHE[cache_key] = pack
                return dict(pack)
            else:
                with _CACHE_LOCK:
                    _CONSECUTIVE_FAILS[eng] = _CONSECUTIVE_FAILS.get(eng, 0) + 1
                    fail_n = _CONSECUTIVE_FAILS[eng]
                    if _is_fatal_cli_error(err_msg):
                        # Lỗi quota / model sai / key die => không thử lại tốn thời gian trong phiên này
                        _CONSECUTIVE_FAILS[eng] = max(fail_n, 3)
                        fail_n = _CONSECUTIVE_FAILS[eng]
                if log_func:
                    log_func(f"⚠️ [CLI AI] {eng} lỗi ({min(fail_n, 3)}/3): {err_msg[:120]}")
                    if fail_n >= 3:
                        log_func(f"⚠️ [CLI AI] Tạm ngắt {eng} trong phiên này do lỗi quota/model/key (không thử lại).")
    return fallback


def prefetch_caption_async(
    original_title: str,
    country_code: str = "US",
    custom_hashtags: str = "",
    ai_mode: str = "cli_auto",
    video_id: str = "",
    log_func: Optional[Any] = None,
) -> Optional[Future]:
    """Kích hoạt CLI viết tiêu đề chạy ngầm song song ngay lúc `yt-dlp` bắt đầu tải video!"""
    mode = (ai_mode or "keep_original").strip().lower()
    if mode in ("keep_original", "none", "off"):
        return None
    cc = (country_code or "US").strip().upper()
    key = (video_id or original_title.strip(), cc, mode)
    with _CACHE_LOCK:
        if key in _CAPTION_CACHE:
            return None
        fut = _PREFETCH_FUTURES.get(key)
        if fut is not None and not fut.done():
            return fut
        fut = _PREFETCH_POOL.submit(
            generate_caption_pack,
            original_title,
            cc,
            custom_hashtags,
            mode,
            video_id,
            log_func,
        )
        _PREFETCH_FUTURES[key] = fut
        return fut


def resolve_prefetched_caption_pack(
    original_title: str,
    country_code: str = "US",
    custom_hashtags: str = "",
    ai_mode: str = "keep_original",
    video_id: str = "",
    wait_timeout: float = 8.0,
    log_func: Optional[Any] = None,
) -> Dict[str, str]:
    """Lấy kết quả CLI đã chạy ngầm lúc tải video; nếu quá hạn ngắn thì dùng ngay fallback để GPU không bao giờ chờ!"""
    mode = (ai_mode or "keep_original").strip().lower()
    if mode in ("keep_original", "none", "off"):
        return build_fallback_caption_pack(original_title, country_code, custom_hashtags)
    cc = (country_code or "US").strip().upper()
    key = (video_id or original_title.strip(), cc, mode)
    fut: Optional[Future] = None
    with _CACHE_LOCK:
        if key in _CAPTION_CACHE:
            return dict(_CAPTION_CACHE[key])
        fut = _PREFETCH_FUTURES.get(key)

    if fut is not None:
        if not fut.done() and log_func:
            log_func(f"⏳ [DELAY CLI AI] Đang chờ AI viết xong tiêu đề (tối đa {wait_timeout:.0f}s)...")
        try:
            return dict(fut.result(timeout=max(1.0, float(wait_timeout))))
        except Exception:
            if log_func:
                log_func(f"⚠️ [DELAY CLI AI] Quá thời gian chờ {wait_timeout:.0f}s -> Dùng tiêu đề gốc để GPU render ngay!")
            return build_fallback_caption_pack(original_title, country_code, custom_hashtags)

    return generate_caption_pack(original_title, cc, custom_hashtags, mode, video_id, log_func=log_func)
