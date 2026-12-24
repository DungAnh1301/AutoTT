# -*- coding: utf-8 -*-
"""
VPN Manager for Tool Up Xào (Tích hợp ExpressVPN & Quản lý Danh mục Quốc gia)
Chuẩn theo kiến trúc v32_pro: Quét trực tiếp location từ ExpressVPN CLI (expressvpnctl.exe)
và đồng bộ hai chiều với countries.txt & SQLite Database.
"""

import os
import sys
import re
import random
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Optional

import shutil
from data.db_manager import db_manager
from config.settings import BASE_DIR, load_app_settings, save_app_settings


def find_expressvpn_cli() -> str:
    """
    Tự động dò tìm đường dẫn expressvpnctl.exe trên mọi máy tính (không phụ thuộc tên user):
    1. Kiểm tra cấu hình đã lưu trong app_settings.json.
    2. Kiểm tra biến môi trường PATH.
    3. Quét tiến trình ExpressVPN đang chạy bằng psutil.
    4. Quét các thư mục cài đặt tiêu chuẩn qua biến môi trường Windows (%ProgramFiles%, %LOCALAPPDATA%).
    """
    # 1. Cấu hình đã lưu
    try:
        saved = load_app_settings().get("expressvpn_cli", "")
        if saved and os.path.exists(saved):
            return saved
    except Exception:
        pass

    # 2. PATH
    in_path = shutil.which("expressvpnctl")
    if in_path and os.path.exists(in_path):
        return in_path

    # 3. Quét tiến trình đang chạy
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if "expressvpn" in pname:
                    exe = proc.info.get("exe")
                    if exe:
                        cand = Path(exe).parent / "expressvpnctl.exe"
                        if cand.exists():
                            return str(cand)
            except Exception:
                continue
    except Exception:
        pass

    # 4. Quét thư mục cài đặt tiêu chuẩn qua biến môi trường hệ thống
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    app_data = os.environ.get("APPDATA", "")

    candidates = [
        Path(prog_files) / "ExpressVPN" / "expressvpnctl.exe",
        Path(prog_files_x86) / "ExpressVPN" / "expressvpnctl.exe",
        Path(r"C:\Program Files\ExpressVPN\expressvpnctl.exe"),
        Path(r"C:\Program Files (x86)\ExpressVPN\expressvpnctl.exe"),
        Path(local_app_data) / "Programs" / "ExpressVPN" / "expressvpnctl.exe" if local_app_data else None,
        Path(app_data) / "ExpressVPN" / "expressvpnctl.exe" if app_data else None,
    ]
    for c in candidates:
        if c and c.exists():
            return str(c)

    return str(Path(prog_files) / "ExpressVPN" / "expressvpnctl.exe")


_CACHED_EXPRESSVPN_CLI: Optional[str] = None
_COUNTRY_MAP_CACHE: Dict[str, Any] = {"path": "", "mtime": -1.0, "data": None}


def get_expressvpn_cli() -> str:
    """Lấy đường dẫn CLI hiện tại (có cache RAM, không quét lại psutil trên luồng UI)."""
    global _CACHED_EXPRESSVPN_CLI
    if _CACHED_EXPRESSVPN_CLI and os.path.exists(_CACHED_EXPRESSVPN_CLI):
        return _CACHED_EXPRESSVPN_CLI
    _CACHED_EXPRESSVPN_CLI = find_expressvpn_cli()
    return _CACHED_EXPRESSVPN_CLI


EXPRESSVPN_CLI = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "ExpressVPN", "expressvpnctl.exe")


def get_countries_file_path() -> str:
    """Tìm đúng đường dẫn countries.txt khi chạy source lẫn khi đóng gói EXE."""
    candidates = [
        str(BASE_DIR / "countries.txt"),
        os.path.join(os.getcwd(), "countries.txt"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "countries.txt"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "countries.txt"),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]


def is_expressvpn_installed() -> bool:
    """Kiểm tra xem ExpressVPN CLI đã được cài đặt trên máy hay chưa."""
    cli_path = get_expressvpn_cli()
    return bool(cli_path and os.path.exists(cli_path))


def get_expressvpn_regions(timeout: int = 15) -> List[str]:
    """Đọc trực tiếp toàn bộ region/location hợp lệ từ ExpressVPN CLI."""
    cli_path = get_expressvpn_cli()
    if not (cli_path and os.path.exists(cli_path)):
        raise FileNotFoundError(f"Không tìm thấy ExpressVPN CLI tại: {cli_path}")

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            [cli_path, "get", "regions"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags
        )
    except Exception as e:
        raise RuntimeError(f"Lỗi khi thực thi ExpressVPN CLI: {e}")

    if result.returncode != 0:
        err = (result.stderr or result.stdout or "ExpressVPN CLI không phản hồi").strip()
        raise RuntimeError(err)

    regions = []
    for raw in result.stdout.splitlines():
        slug = raw.strip().lower()
        if slug and slug != "smart" and re.fullmatch(r"[a-z0-9().-]+", slug):
            regions.append(slug)

    if not regions:
        raise RuntimeError("Danh sách regions của ExpressVPN trả về rỗng.")

    return list(dict.fromkeys(regions))


def group_expressvpn_regions(regions: List[str]) -> Dict[str, List[str]]:
    """Gom location thành các nhóm quốc gia chuẩn như v32_pro."""
    multiword_countries = {
        "hong-kong", "new-zealand", "south-africa", "south-korea",
        "sri-lanka", "united-arab-emirates", "saudi-arabia",
        "czech-republic", "north-macedonia", "bosnia-and-herzegovina",
        "isle-of-man", "puerto-rico", "cayman-islands",
        "trinidad-and-tobago", "dominican-republic", "costa-rica"
    }

    first_token_count: Dict[str, int] = {}
    for slug in regions:
        first = slug.split("-", 1)[0]
        first_token_count[first] = first_token_count.get(first, 0) + 1

    groups: Dict[str, List[str]] = {}
    for slug in regions:
        first = slug.split("-", 1)[0]
        special = next(
            (name for name in multiword_countries if slug == name or slug.startswith(name + "-")),
            None
        )
        if special:
            country = special
        elif first_token_count.get(first, 0) > 1:
            country = first
        else:
            # Bỏ số thứ tự cuối để brazil và brazil-2 nằm cùng một nhóm
            country = re.sub(r"-\d+$", "", slug)
        groups.setdefault(country, []).append(slug)

    return dict(sorted(groups.items(), key=lambda item: item[0]))


def load_country_map() -> Dict[str, List[str]]:
    """
    Nạp danh sách mapping Mã QG -> [server slugs] từ countries.txt (có cache mtime siêu tốc <0.01ms).
    """
    file_path = get_countries_file_path()
    try:
        cur_mtime = os.path.getmtime(file_path) if os.path.exists(file_path) else 0.0
    except OSError:
        cur_mtime = 0.0

    if (
        _COUNTRY_MAP_CACHE["data"] is not None
        and _COUNTRY_MAP_CACHE["path"] == file_path
        and _COUNTRY_MAP_CACHE["mtime"] == cur_mtime
    ):
        return {k: list(v) for k, v in _COUNTRY_MAP_CACHE["data"].items()}

    country_map: Dict[str, List[str]] = {}

    # 1. Đọc từ file countries.txt
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                for line in f:
                    raw = line.strip()
                    if not raw or raw.startswith("#"):
                        continue
                    if ":" in raw:
                        parts = raw.split(":", 1)
                        code = parts[0].strip().upper()
                        # Xử lý trường hợp có pipe | trọng số
                        slug_part = parts[1].split("|", 1)[0].strip()
                        slugs = [s.strip().lower() for s in slug_part.split(",") if s.strip()]
                        if code and slugs:
                            country_map[code] = slugs
        except Exception as e:
            print(f"⚠️ Lỗi đọc countries.txt: {e}")

    # 2. Đồng bộ các mã này vào SQLite countries chỉ 1 lần khi file thay đổi
    try:
        existing_db_codes = {c["code"].upper(): c for c in db_manager.get_all_countries(active_only=False)}
        for code, slugs in country_map.items():
            c_info = existing_db_codes.get(code)
            vpn_tag = ", ".join(slugs[:3])
            if not c_info:
                name_guess = slugs[0].split("-")[0].capitalize()
                db_manager.add_country(code=code, name=name_guess, flag=db_manager.code_to_flag(code), vpn_tag=vpn_tag)
            elif not c_info.get("vpn_tag"):
                db_manager.update_country(code=code, name=c_info["name"], flag=c_info["flag"], vpn_tag=vpn_tag)
    except Exception as exc:
        print(f"⚠️ Lỗi đồng bộ country_map sang DB: {exc}")

    _COUNTRY_MAP_CACHE["path"] = file_path
    _COUNTRY_MAP_CACHE["mtime"] = cur_mtime
    _COUNTRY_MAP_CACHE["data"] = {k: list(v) for k, v in country_map.items()}
    return country_map


def save_country_mapping(prefix: str, slugs: List[str]) -> str:
    """
    Thêm/cập nhật một mã Quốc gia và danh sách ExpressVPN server vào countries.txt và SQLite.
    """
    prefix = prefix.strip().upper()
    if not re.fullmatch(r"[A-Z0-9_]{1,12}", prefix):
        raise ValueError("Mã viết tắt chỉ được gồm chữ, số hoặc gạch dưới (1-12 ký tự)")

    clean_slugs = list(dict.fromkeys(s.strip().lower() for s in slugs if s.strip()))
    if not clean_slugs:
        raise ValueError("Chưa chọn server location nào cho mã này!")

    # 1. Lưu vào SQLite
    c_info = db_manager.get_country(prefix)
    vpn_tag = ", ".join(clean_slugs)
    if c_info:
        db_manager.update_country(code=prefix, name=c_info["name"], flag=c_info.get("flag", ""), vpn_tag=vpn_tag)
    else:
        name_guess = clean_slugs[0].split("-")[0].capitalize()
        db_manager.add_country(code=prefix, name=name_guess, flag=db_manager.code_to_flag(prefix), vpn_tag=vpn_tag)

    # 2. Lưu vào file countries.txt
    file_path = get_countries_file_path()
    lines = []
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    new_line = f"{prefix}:{','.join(clean_slugs)}"
    replaced = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and ":" in stripped:
            old_prefix = stripped.split(":", 1)[0].strip().upper()
            if old_prefix == prefix:
                lines[idx] = new_line
                replaced = True
                break

    if not replaced:
        if lines and lines[-1].strip():
            lines.append(new_line)
        else:
            lines.append(new_line)

    try:
        temp_path = file_path + ".tmp"
        with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, file_path)
        _COUNTRY_MAP_CACHE["data"] = None
    except Exception as exc:
        print(f"⚠️ Lỗi ghi file countries.txt: {exc}")

    return file_path


def delete_country_mapping(prefix: str):
    """Xóa mã quốc gia khỏi countries.txt."""
    prefix = str(prefix or "").strip().upper()
    if not prefix:
        return

    # Xóa trong SQLite nếu không có nhóm nguồn nào dùng
    db_manager.delete_country(prefix)

    file_path = get_countries_file_path()
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            new_lines = []
            for line in lines:
                s = line.strip()
                if s and not s.startswith("#") and ":" in s:
                    code = s.split(":", 1)[0].strip().upper()
                    if code == prefix:
                        continue
                new_lines.append(line)
            temp_path = file_path + ".tmp"
            with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(new_lines) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, file_path)
            _COUNTRY_MAP_CACHE["data"] = None
        except Exception as exc:
            print(f"⚠️ Lỗi xóa trong countries.txt: {exc}")


def pick_random_server_for_country(country_code: str) -> Optional[str]:
    """Chọn ngẫu nhiên 1 server slug ExpressVPN cho mã quốc gia."""
    country_map = load_country_map()
    code = (country_code or "VN").strip().upper()
    slugs = country_map.get(code, [])
    if slugs:
        return random.choice(slugs)
    # Thử tìm theo mã lowercase
    for k, v in country_map.items():
        if k.upper() == code:
            return random.choice(v)
    return None


def connect_vpn_region(region_slug: str, timeout: int = 25) -> Dict[str, Any]:
    """Kết nối ExpressVPN đến một server cụ thể bằng expressvpnctl."""
    cli_path = get_expressvpn_cli()
    if not (cli_path and os.path.exists(cli_path)):
        return {"success": False, "message": "ExpressVPN CLI chưa được cài đặt"}

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [cli_path, "connect", region_slug],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags
        )
        if res.returncode == 0:
            return {"success": True, "message": f"Đã kết nối VPN: {region_slug}", "output": res.stdout}
        else:
            return {"success": False, "message": res.stderr or res.stdout or "Kết nối VPN thất bại"}
    except Exception as e:
        return {"success": False, "message": f"Lỗi gọi ExpressVPN connect: {e}"}


def disconnect_vpn(timeout: int = 15) -> Dict[str, Any]:
    """Ngắt kết nối ExpressVPN."""
    cli_path = get_expressvpn_cli()
    if not (cli_path and os.path.exists(cli_path)):
        return {"success": False, "message": "ExpressVPN CLI chưa được cài đặt"}

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [cli_path, "disconnect"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags
        )
        return {"success": True, "message": "Đã ngắt kết nối ExpressVPN", "output": res.stdout}
    except Exception as e:
        return {"success": False, "message": f"Lỗi ngắt VPN: {e}"}


def get_current_vpn_status() -> Dict[str, Any]:
    """Lấy trạng thái kết nối ExpressVPN hiện tại."""
    cli_path = get_expressvpn_cli()
    if not (cli_path and os.path.exists(cli_path)):
        return {"installed": False, "status": "Not Installed"}

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [cli_path, "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=flags
        )
        out = (res.stdout or "").strip()
        is_connected = "Connected" in out and "Disconnected" not in out
        return {
            "installed": True,
            "connected": is_connected,
            "raw": out
        }
    except Exception as e:
        return {"installed": True, "connected": False, "error": str(e)}


def detect_account_country(account: Dict[str, Any]) -> str:
    """Detect target country code from assigned source group, gpm_note prefix (e.g., PK-53-3 -> PK), or phone_note."""
    import re
    g_code = (account.get("group_country_code") or "").strip().upper()
    if g_code:
        return g_code

    cmap = load_country_map()
    for field in ("gpm_note", "phone_note"):
        note = (account.get(field) or "").strip().upper()
        m = re.match(r"^([A-Z]{2,4})[-_]", note)
        if m:
            prefix = m.group(1)
            if prefix in cmap or prefix == "VN":
                return prefix
    return "VN"


def ensure_vpn_for_country(country_code: str, ma_note: str = "", cancel_check=None) -> Dict[str, Any]:
    """
    Safety guard before opening GPM for foreign accounts:
    - If country_code == 'VN', returns success immediately.
    - For foreign countries, activates Sticky VPN (pinned_vpn_slug + geo-proximity failover) via v32_upload.vpn_manager
      and ensures Split-Tunnel includes GPMLogin.exe + GPM Chrome before GPM launches.
    """
    code = (country_code or "VN").strip().upper()
    if code == "VN":
        return {"success": True, "country_code": "VN", "message": "Tài khoản VN - không cần VPN nước ngoài."}

    try:
        from core.uploader import vpn_engine as v32_vpn
        note_key = (ma_note or code).strip()
        ok, detail = v32_vpn.start_vpn_stage(
            ma_note=note_key,
            vpn_choice="ExpressVPN (CLI)",
            log_signal=None,
            country_code=code,
            cancel_check=cancel_check,
        )
        if ok and not (callable(cancel_check) and cancel_check()):
            used_slug = (v32_vpn.CURRENT_CONNECTED_VPN_SLUG or "").strip()
            return {
                "success": True,
                "country_code": code,
                "slug": used_slug,
                "message": f"Đã bật VPN cố định [{code}] ({used_slug}).",
            }
        return {
            "success": False,
            "country_code": code,
            "message": detail if (callable(cancel_check) and cancel_check()) else f"⛔ CHẶN MỞ GPM! {detail}",
        }
    except Exception:
        pass

    status = get_current_vpn_status()
    if not status.get("installed"):
        return {
            "success": False,
            "country_code": code,
            "message": f"⛔ CHẶN MỞ GPM! Nick thuộc quốc gia [{code}] nhưng chưa cài ExpressVPN — không thể quét bằng IP Việt Nam."
        }

    cmap = load_country_map()
    slugs = cmap.get(code, [])
    raw_lower = (status.get("raw") or "").lower()

    # Check if already connected to a matching server/country (exact slug or word-bounded prefix; avoids 'uk' matching 'ukraine')
    if status.get("connected") and slugs:
        for s in slugs:
            s_low = s.lower()
            country_prefix = s_low.split("-")[0]
            if s_low in raw_lower or (
                len(country_prefix) >= 2
                and re.search(rf"(?<![a-z]){re.escape(country_prefix)}(?![a-z])", raw_lower)
            ):
                return {"success": True, "country_code": code, "message": f"VPN đã kết nối sẵn ({code})."}

    # Try auto-connecting to a server for this country
    slug = pick_random_server_for_country(code)
    if not slug:
        return {
            "success": False,
            "country_code": code,
            "message": f"⛔ CHẶN MỞ GPM! Chưa cấu hình server ExpressVPN cho mã [{code}] trong countries.txt."
        }

    conn_res = connect_vpn_region(slug)
    if conn_res.get("success"):
        verify = get_current_vpn_status()
        if verify.get("connected"):
            return {"success": True, "country_code": code, "message": f"Đã tự động bật VPN [{code}] ({slug})."}

    return {
        "success": False,
        "country_code": code,
        "message": f"⛔ CHẶN MỞ GPM! Không thể bật ExpressVPN cho [{code}] ({conn_res.get('message', '')}). Đã hủy quét để tránh lộ IP Việt!"
    }


def scan_gpm_chrome_cores() -> List[str]:
    """
    Quét toàn bộ các nhân trình duyệt chrome.exe của GPMLogin trên máy
    (VD: gpm_browser_chromium_core_120, core_142, ...).
    Không quét Chrome cá nhân của Windows để chỉ riêng GPM đi qua VPN.
    """
    candidates = []
    local_app = os.environ.get("LOCALAPPDATA", "")
    app_data = os.environ.get("APPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    search_roots = [
        os.path.join(local_app, "Programs", "GPMLogin", "gpm_browser"),
        os.path.join(local_app, "GPMLogin", "gpm_browser"),
        os.path.join(app_data, "GPMLogin", "gpm_browser"),
        os.path.join(user_profile, "AppData", "Local", "Programs", "GPMLogin", "gpm_browser"),
        os.path.join(user_profile, "Downloads", "gpm_browser"),
    ]
    for drv in ("C:\\", "D:\\", "E:\\", "F:\\"):
        search_roots.extend([
            os.path.join(drv, "Program Files", "GPMLogin", "gpm_browser"),
            os.path.join(drv, "Program Files (x86)", "GPMLogin", "gpm_browser"),
            os.path.join(drv, "GPMLogin", "gpm_browser"),
            os.path.join(drv, "GPM", "gpm_browser"),
        ])
    seen = set()
    for root_dir in search_roots:
        if not root_dir or not os.path.isdir(root_dir):
            continue
        for dirpath, _, filenames in os.walk(root_dir):
            for fn in filenames:
                if fn.lower() in ("chrome.exe", "firefox.exe"):
                    full_p = os.path.abspath(os.path.join(dirpath, fn))
                    norm_key = full_p.lower().replace("\\", "/")
                    if norm_key not in seen:
                        seen.add(norm_key)
                        candidates.append(full_p)
    return candidates


def get_split_tunnel_rules() -> List[str]:
    """Đọc danh sách rule Split Tunnel hiện tại từ expressvpnctl (không cần quyền Admin)."""
    cli_path = get_expressvpn_cli()
    if not (cli_path and os.path.exists(cli_path)):
        return []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [cli_path, "get", "split-app"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=6, creationflags=flags
        )
        if res.returncode == 0 and res.stdout:
            return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    except Exception:
        pass
    return []


def scan_personal_apps_to_bypass() -> List[str]:
    """
    Quét các ứng dụng cá nhân phổ biến trên máy (Chrome cá nhân, Edge, Cốc Cốc, Firefox ngoài,
    Zalo, Telegram, CapCut, Discord, VS Code, GPMLogin.exe...) để đưa vào danh sách bypass:
    giúp máy tính nhà đi mạng gốc VN, chỉ riêng trình duyệt trong GPMLogin/gpm_browser đi qua VPN.
    """
    local_app = os.environ.get("LOCALAPPDATA", "")
    app_data = os.environ.get("APPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    candidates = [
        os.path.join(prog_files, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(prog_x86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(prog_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(prog_files, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(local_app, "CocCoc", "Browser", "Application", "browser.exe"),
        os.path.join(prog_files, "Mozilla Firefox", "firefox.exe"),
        os.path.join(prog_x86, "Mozilla Firefox", "firefox.exe"),
        os.path.join(local_app, "Programs", "Zalo", "Zalo.exe"),
        os.path.join(app_data, "Telegram Desktop", "Telegram.exe"),
        os.path.join(local_app, "CapCut", "Apps", "CapCut.exe"),
        os.path.join(local_app, "Discord", "Update.exe"),
        os.path.join(local_app, "Programs", "Microsoft VS Code", "Code.exe"),
    ]
    found, seen = [], set()
    for p in candidates:
        if p and os.path.isfile(p):
            full_p = os.path.abspath(p)
            norm = full_p.lower().replace("\\", "/")
            if norm not in seen:
                seen.add(norm)
                found.append(full_p)
    return found


def ensure_gpm_only_split_tunnel(force_switch_from_bypass: bool = False) -> Dict[str, Any]:
    """
    Cơ chế Split Tunnel VPN-only chuẩn mới nhất (v33.8.117):
    - CHỈ add toàn bộ trình duyệt trong GPMLogin/gpm_browser (mode: "include", defaultRoute: false)
      trong ExpressVPN settings.json để 100% app cá nhân tự đi mạng nhà VN.
    - Đồng thời cấp quyền & dọn sạch Registry NetworkList chống nghẽn card ảo 60-90s.
    """
    from core.uploader import vpn_engine as v32_vpn

    gpm_apps = v32_vpn.scan_vpn_only_apps()
    reg_ok = v32_vpn.has_expressvpn_networklist_permission()
    split_ok, missing = v32_vpn.get_missing_personal_bypass_apps()

    if reg_ok and split_ok and not missing and not force_switch_from_bypass:
        v32_vpn.clean_expressvpn_network_profiles()
        return {
            "success": True,
            "mode": "vpn_only_include_gpm",
            "gpm_cores": gpm_apps,
            "updated": False,
            "message": f"Đã bật VPN-only chuẩn: CHỈ {len(gpm_apps)} app GPM/HTTP helper đi qua VPN, toàn bộ máy tính đi mạng VN.",
        }

    if not force_switch_from_bypass and not v32_vpn.is_running_as_admin():
        return {
            "success": True,
            "mode": "vpn_only_include_gpm",
            "gpm_cores": gpm_apps,
            "updated": False,
            "message": f"Phát hiện {len(gpm_apps)} app GPM/HTTP helper (cần cấp quyền tối ưu 1 lần).",
        }

    ok, detail = v32_vpn.grant_expressvpn_networklist_permission_uac()
    if ok:
        v32_vpn.start_vpn_only_exit_watchdog()
    return {
        "success": ok,
        "mode": "vpn_only_include_gpm",
        "gpm_cores": gpm_apps,
        "updated": ok,
        "message": detail,
    }
