import socket
import shutil
import urllib.request
import subprocess

import time

import os

import random

import sys

import re

import json

from datetime import datetime


EXPRESSVPN_CLI = r"C:\Program Files\ExpressVPN\expressvpnctl.exe"
EXPRESSVPN_SETTINGS_PATH = r"C:\Program Files\ExpressVPN\data\settings.json"

import threading
_IP_GUARD_TLS = threading.local()
REAL_VN_PUBLIC_IP = None


def set_ip_guard_note(ma_note: str):
    """Lưu mã Note hiện tại theo từng luồng worker để IP Guard kiểm tra đúng quốc gia."""
    try:
        _IP_GUARD_TLS.ma_note = str(ma_note or "").strip()
    except Exception:
        pass


def get_ip_guard_note() -> str:
    try:
        return str(getattr(_IP_GUARD_TLS, "ma_note", "") or "").strip()
    except Exception:
        return ""


def set_real_vn_public_ip(ip_str: str):
    global REAL_VN_PUBLIC_IP
    if ip_str and isinstance(ip_str, str) and "." in ip_str:
        REAL_VN_PUBLIC_IP = ip_str.strip()


def capture_real_vn_public_ip(timeout: float = 2.0, force: bool = False) -> str:
    """Lấy nhanh IP mạng Việt Nam gốc (chỉ gọi khi VPN đang ngắt kết nối; dùng cache nếu đã có)."""
    global REAL_VN_PUBLIC_IP
    if REAL_VN_PUBLIC_IP and not force:
        return REAL_VN_PUBLIC_IP
    for url in ("https://api.ipify.org?format=json", "https://ipinfo.io/json"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                ip = str(data.get("ip") or "").strip()
                country = str(data.get("country") or "").strip().upper()
                if ip and (not country or country == "VN"):
                    REAL_VN_PUBLIC_IP = ip
                    return ip
        except Exception:
            continue
    return REAL_VN_PUBLIC_IP or ""


def get_countries_file_path():
    """Tìm đúng countries.txt ở thư mục gốc Tool Up Xào."""
    try:
        from config.settings import BASE_DIR
        p = str(BASE_DIR / "countries.txt")
        if os.path.exists(p):
            return p
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        candidates = [
            os.path.join(os.path.dirname(sys.executable), "countries.txt"),
            os.path.join(os.getcwd(), "countries.txt"),
        ]
    else:
        candidates = [
            os.path.join(os.getcwd(), "countries.txt"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "countries.txt"),
        ]
    for file_path in candidates:
        if os.path.exists(file_path):
            return file_path
    return candidates[0]


def get_expressvpn_regions(timeout=20):

    """Đọc trực tiếp toàn bộ location hợp lệ từ ExpressVPN CLI."""

    if not os.path.exists(EXPRESSVPN_CLI):

        raise FileNotFoundError("Không tìm thấy expressvpnctl.exe trong Program Files\\ExpressVPN")

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    result = subprocess.run(

        [EXPRESSVPN_CLI, "get", "regions"], capture_output=True, text=True,

        encoding="utf-8", errors="replace", timeout=timeout, creationflags=flags

    )

    if result.returncode != 0:

        raise RuntimeError((result.stderr or result.stdout or "ExpressVPN CLI không trả dữ liệu").strip())

    regions = []

    for raw in result.stdout.splitlines():

        slug = raw.strip().lower()

        if slug and slug != "smart" and re.fullmatch(r"[a-z0-9().-]+", slug):

            regions.append(slug)

    if not regions:

        raise RuntimeError("Danh sách ExpressVPN đang trống")

    return list(dict.fromkeys(regions))


def group_expressvpn_regions(regions):

    """Gom location thành nhóm quốc gia để GUI có thể thêm cả nước một lần."""

    multiword_countries = {

        "hong-kong", "new-zealand", "south-africa", "south-korea",

        "sri-lanka", "united-arab-emirates", "saudi-arabia",

        "czech-republic", "north-macedonia", "bosnia-and-herzegovina",

        "isle-of-man", "puerto-rico", "cayman-islands",

        "trinidad-and-tobago", "dominican-republic", "costa-rica"

    }

    # Các nước có nhiều location mang cùng tiền tố sẽ được gom tự động.

    first_token_count = {}

    for slug in regions:

        first = slug.split("-", 1)[0]

        first_token_count[first] = first_token_count.get(first, 0) + 1


    groups = {}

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

            # Bỏ số thứ tự cuối để brazil và brazil-2 nằm cùng một nhóm.

            country = re.sub(r"-\d+$", "", slug)

        groups.setdefault(country, []).append(slug)

    return dict(sorted(groups.items(), key=lambda item: item[0]))


def get_db_instance():

    try:

        from pathlib import Path

        import sys

        if getattr(sys, "frozen", False):

            base_dir = Path(sys.executable).parent

        else:

            base_dir = Path(__file__).resolve().parent

        db_path = base_dir / "system_data" / "mercedes.db"

        from local_database import LocalDatabase

        return LocalDatabase(db_path)

    except Exception:

        return None


def save_country_mapping(prefix, slugs):

    """Thêm/cập nhật một mã Note/Quốc gia vào Database mercedes.db và đồng bộ ra file countries.txt."""

    prefix = prefix.strip().upper()

    if not re.fullmatch(r"[A-Z0-9_]{1,12}", prefix):

        raise ValueError("Mã viết tắt chỉ được gồm chữ, số hoặc dấu gạch dưới (tối đa 12 ký tự)")

    clean_slugs = list(dict.fromkeys(s.strip().lower() for s in slugs if s.strip()))

    if not clean_slugs:

        raise ValueError("Chưa chọn quốc gia/location nào")


    # 1. Lưu trực tiếp vào Database

    db = get_db_instance()

    if db:

        try:

            db.save_vpn_country_mapping(prefix, clean_slugs)

        except Exception as exc:

            print(f"⚠️ Không thể lưu vào database: {exc}")


    # 2. Đồng bộ ra file txt để người dùng mở notepad nếu muốn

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

                suffix = ""

                if "|" in stripped:

                    suffix = "|" + stripped.split("|", 1)[1]

                lines[idx] = new_line + suffix

                replaced = True

                break

    if not replaced:

        if lines and lines[-1].strip():

            lines.append(new_line)

        else:

            lines[-1:] = [new_line]


    try:

        temp_path = file_path + ".tmp"

        with open(temp_path, "w", encoding="utf-8", newline="\n") as f:

            f.write("\n".join(lines) + "\n")

            f.flush()

            os.fsync(f.fileno())

        os.replace(temp_path, file_path)

    except Exception:

        pass

    return file_path


def delete_country_mapping(prefix):

    """Xóa mã quốc gia khỏi Database và file countries.txt."""

    prefix = str(prefix or "").strip().upper()

    if not prefix:

        return

    db = get_db_instance()

    if db:

        try:

            db.delete_vpn_country_mapping(prefix)

        except Exception as exc:

            print(f"⚠️ Lỗi xóa trong DB: {exc}")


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

        except Exception:

            pass


def load_country_map():

    """Tự động nạp danh sách quốc gia từ countries.txt và đồng bộ hai chiều với Database Mercedes."""

    db = get_db_instance()

    file_path = get_countries_file_path()

    merged_cmap = {}


    # 1. Đọc từ Database trước

    if db:

        try:

            db_cmap = db.get_vpn_country_map()

            if db_cmap and isinstance(db_cmap, dict):

                for k, v in db_cmap.items():

                    k_clean = str(k).strip().upper()

                    if isinstance(v, list) and v:

                        merged_cmap[k_clean] = [str(x).strip().lower() for x in v if str(x).strip()]

                    elif isinstance(v, str) and v:

                        merged_cmap[k_clean] = [x.strip().lower() for x in v.split(",") if x.strip()]

        except Exception as exc:

            print(f"⚠️ Lỗi đọc vpn_country_mappings từ DB: {exc}")


    # 2. Đọc từ file countries.txt và gộp vào merged_cmap

    file_needs_rewrite = False

    if os.path.exists(file_path):

        try:

            with open(file_path, "r", encoding="utf-8") as f:

                for line in f:

                    raw_line = line.strip()

                    if not raw_line or raw_line.startswith("#"):

                        continue

                    if ":" in raw_line:

                        post_text = ""

                        if "|" in raw_line:

                            target_part, post_text = raw_line.split("|", 1)

                        else:

                            target_part = raw_line

                        key, val = target_part.split(":", 1)

                        key = key.strip().upper()

                        slug_list = [v.strip().lower() for v in val.split(",") if v.strip()]

                        if slug_list:

                            merged_cmap[key] = slug_list

                            if db:

                                try:

                                    db.save_vpn_country_mapping(key, slug_list, post_text.strip())

                                except Exception:

                                    pass

        except Exception as e:

            print(f"❌ Lỗi đọc file countries.txt: {e}")

    else:

        file_needs_rewrite = True


    # 3. Tự động ghi bù các quốc gia từ Database ra file countries.txt nếu file bị thiếu

    if merged_cmap:

        try:

            existing_file_keys = set()

            if os.path.exists(file_path):

                with open(file_path, "r", encoding="utf-8") as f:

                    for line in f:

                        l = line.strip()

                        if l and not l.startswith("#") and ":" in l:

                            existing_file_keys.add(l.split(":", 1)[0].strip().upper())

            missing_keys = set(merged_cmap.keys()) - existing_file_keys

            if missing_keys or file_needs_rewrite:

                with open(file_path, "a", encoding="utf-8") as f:

                    for k in sorted(missing_keys):

                        f.write(f"{k}:{','.join(merged_cmap[k])}\n")

        except Exception:

            pass


    return merged_cmap


# =============================================================================

# ⚖️ HỆ THỐNG ĐÁNH GIÁ TRỌNG SỐ ĐỘNG TRONG NGÀY (DYNAMIC DAILY WEIGHTS)

# - Chỉ áp dụng trong ngày hôm đấy (tự động reset khi sang ngày mới).

# - Ban đầu mỗi location trong mã có tỉ lệ ngang nhau (ví dụ 3 location = 33.3%).

# - Cứ mỗi lần thử mà location bị xịt (<1.0 MB/s): Tỉ lệ của nó GIẢM 1 NỬA (50%),

#   phần % giảm tự động bù đều sang cho các location còn lại.

# =============================================================================


def get_daily_weights_file():
    """Đường dẫn lưu trữ trọng số VPN trong ngày tại data/vpn_daily_weights.json."""
    from pathlib import Path
    try:
        from config.settings import BASE_DIR
        f_dir = BASE_DIR / "data"
        f_dir.mkdir(parents=True, exist_ok=True)
        return f_dir / "vpn_daily_weights.json"
    except Exception:
        base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        f_dir = base_dir / "system_data"
        f_dir.mkdir(parents=True, exist_ok=True)
        return f_dir / "vpn_daily_weights.json"


def _load_daily_weights():

    today = datetime.now().strftime("%Y-%m-%d")

    w_file = get_daily_weights_file()

    if w_file.exists():

        try:

            with open(w_file, "r", encoding="utf-8") as f:

                data = json.load(f)

                if data.get("date") == today and isinstance(data.get("weights"), dict):

                    return data

        except Exception:

            pass

    # Sang ngày mới hoặc file chưa có: Khởi tạo mới ngày hôm nay

    new_data = {"date": today, "weights": {}}

    _save_daily_weights(new_data)

    return new_data


def _save_daily_weights(data):

    w_file = get_daily_weights_file()

    try:

        tmp = w_file.with_suffix(".tmp")

        with open(tmp, "w", encoding="utf-8") as f:

            json.dump(data, f, ensure_ascii=False, indent=2)

        tmp.replace(w_file)

    except Exception:

        pass


def reset_daily_weights(log_func=None):
    """
    Làm mới toàn bộ trọng số tỉ lệ các cụm VPN về mặc định (100% bình đẳng).
    Được gọi tự động mỗi khi bắt đầu một ca/đợt chạy mới để tạo cơ hội cho
    các cụm IP trước đó bị lag có thể đã hồi phục.
    """
    today = datetime.now().strftime("%Y-%m-%d")
    new_data = {"date": today, "weights": {}}
    _save_daily_weights(new_data)
    txt = "🔄 [RESET VPN] Đã làm mới tỉ lệ trọng số các cụm VPN về mặc định (100% bình đẳng) cho đợt chạy mới!"
    if log_func:
        if hasattr(log_func, "emit"):
            try: log_func.emit(txt)
            except Exception: pass
        elif callable(log_func):
            try: log_func(txt)
            except Exception: pass
        else:
            print(txt)


def get_weighted_slug_order(prefix: str, slugs: list) -> tuple[list, dict]:

    """

    Sắp xếp thứ tự bốc ngẫu nhiên các location theo trọng số chất lượng trong ngày hôm nay.

    - Ban đầu mỗi location có trọng số 1.0 (tỉ lệ ngang nhau).

    - Location nào bị xịt sẽ bị giảm 50% trọng số, tự động bù % sang các location còn lại.

    - Dùng thuật toán A-Res (Weighted Random Sampling) để bốc thứ tự ưu tiên.

    Trả về (ordered_slugs, percent_display_dict).

    """

    clean_slugs = [s.strip().lower() for s in slugs if s.strip()]

    if not clean_slugs:

        return [], {}

    if len(clean_slugs) == 1:

        return clean_slugs, {clean_slugs[0]: 100.0}


    data = _load_daily_weights()

    prefix_w = data["weights"].setdefault(prefix.upper(), {})


    # Đảm bảo tất cả các slug đều có trọng số (mặc định 1.0)

    current_w = {}

    for s in clean_slugs:

        current_w[s] = float(prefix_w.get(s, 1.0))


    total_w = sum(current_w.values()) or 1.0

    pct_dict = {s: round((current_w[s] / total_w) * 100, 1) for s in clean_slugs}


    # Bốc thăm chuẩn xác theo phân phối xác suất (Weighted Random Sampling without replacement)
    # Cụm tỉ lệ cao sẽ có cơ hội xếp đầu cao tương ứng; cụm bé vẫn có cơ hội xếp đầu nhưng với tỉ lệ thấp đúng chuẩn.
    remaining_slugs = list(clean_slugs)
    remaining_weights = [current_w[s] for s in remaining_slugs]
    ordered = []
    while remaining_slugs:
        chosen = random.choices(remaining_slugs, weights=remaining_weights, k=1)[0]
        ordered.append(chosen)
        idx = remaining_slugs.index(chosen)
        remaining_slugs.pop(idx)
        remaining_weights.pop(idx)

    ordered_pct_dict = {s: pct_dict[s] for s in ordered}
    return ordered, ordered_pct_dict


def penalize_vpn_slug(prefix: str, slug: str, available_slugs: list = None) -> str:

    """

    Phạt giảm 1 nửa trọng số (chia đôi) của location bị xịt trong ngày hôm nay.

    Tự động bù phần trăm bị mất cho các location còn lại.

    Trả về chuỗi format tỉ lệ % mới của các location để in log.

    """

    prefix = prefix.upper()

    slug = slug.strip().lower()

    data = _load_daily_weights()

    prefix_w = data["weights"].setdefault(prefix, {})

    old_w = float(prefix_w.get(slug, 1.0))

    new_w = max(0.01, old_w * 0.5)

    prefix_w[slug] = round(new_w, 4)

    _save_daily_weights(data)


    # Tính lại % hiển thị cho tất cả slug của prefix này

    if available_slugs:

        all_slugs = [s.strip().lower() for s in available_slugs if s.strip()]

    else:

        COUNTRY_MAP = load_country_map()

        all_slugs = COUNTRY_MAP.get(prefix) or list(prefix_w.keys()) or [slug]


    tot = sum(prefix_w.get(s, 1.0) for s in all_slugs) or 1.0
    sorted_slugs = sorted(all_slugs, key=lambda s: prefix_w.get(s, 1.0), reverse=True)
    pct_parts = [f"{s.upper()} ({round((prefix_w.get(s, 1.0) / tot) * 100, 1)}%)" for s in sorted_slugs]
    return ", ".join(pct_parts)


def reward_vpn_slug(prefix: str, slug: str):

    """Ghi nhận location chạy tốt trong ngày (giữ hoặc phục hồi nhẹ nếu trước đó bị phạt)."""

    prefix = prefix.upper()

    slug = slug.strip().lower()

    data = _load_daily_weights()

    prefix_w = data["weights"].setdefault(prefix, {})

    if slug in prefix_w and prefix_w[slug] < 1.0:

        prefix_w[slug] = min(1.0, round(prefix_w[slug] * 1.25, 4))

        _save_daily_weights(data)


CURRENT_CONNECTED_VPN_SLUG = None

LAST_FAILED_VPN_SLUG = None

IS_SLOW_NETWORK_MODE = False

CURRENT_VPN_INFO = {

    "provider": "",

    "slug": "",

    "speed_mb_s": 0.0,

    "speed_mbps": 0.0,

    "tier": "",

    "elapsed": 0.0,

    "status": "none"

}


def get_current_vpn_tele_status() -> str:

    """

    Trả về dòng trạng thái Telegram chi tiết về VPN và tốc độ mạng khi đăng.

    Ví dụ:

    🌐 VPN: <b>ExpressVPN (USA-DALLAS)</b> | ⚡ Tốc độ: <b>3.74 MB/s (29.9 Mbps - SIÊU TỐC)</b>

    """

    global CURRENT_VPN_INFO, CURRENT_CONNECTED_VPN_SLUG

    slug = (CURRENT_VPN_INFO.get("slug") or CURRENT_CONNECTED_VPN_SLUG or "").upper()

    if not slug or CURRENT_VPN_INFO.get("status") == "direct":

        return "🌐 VPN: <b>⚠️ KHÔNG CÓ VPN (NGUY HIỂM)</b>"


    provider = CURRENT_VPN_INFO.get("provider") or "ExpressVPN"

    speed_mb_s = CURRENT_VPN_INFO.get("speed_mb_s", 0.0)

    speed_mbps = CURRENT_VPN_INFO.get("speed_mbps", 0.0)

    tier = CURRENT_VPN_INFO.get("tier", "")


    if speed_mb_s > 0:

        tier_tag = f" - {tier}" if tier else ""

        return f"🌐 VPN: <b>{provider} ({slug})</b> | ⚡ Tốc độ: <b>{speed_mb_s} MB/s ({speed_mbps} Mbps{tier_tag})</b>"

    else:

        return f"🌐 VPN: <b>{provider} ({slug})</b>"


def is_slow_network_mode() -> bool:

    """Trả về True nếu VPN hiện tại bị chậm (sau 3 lần đổi) và đang bật chế độ nới lỏng timeout."""

    global IS_SLOW_NETWORK_MODE

    return bool(IS_SLOW_NETWORK_MODE)


def set_slow_network_mode(val: bool):

    """Cài đặt trạng thái chế độ mạng chậm."""

    global IS_SLOW_NETWORK_MODE

    IS_SLOW_NETWORK_MODE = bool(val)


# Tích hợp engine Proxy Farm

try:

    from proxy_engine import proxy_farm_manager

except ImportError:

    try:

        from core.uploader.proxy_engine import proxy_farm_manager

    except ImportError:

        proxy_farm_manager = None


def check_hma_status() -> tuple[bool, str]:

    """Kiểm tra token HMA đã được phân quyền/sẵn sàng trên máy chưa."""

    if proxy_farm_manager and hasattr(proxy_farm_manager, "is_hma_ready"):

        if proxy_farm_manager.is_hma_ready():

            return True, "🟢 HMA Token đã sẵn sàng"

        return False, "⚠️ HMA chưa kích hoạt token trên máy này"

    from pathlib import Path

    auth_path = Path(r"C:\ProgramData\ProxyFarm\hma\auth")
    if (auth_path.is_file() and auth_path.stat().st_size > 0) or (auth_path.is_dir() and any(auth_path.iterdir())):
        return True, "🟢 HMA Token đã sẵn sàng"

    return False, "⚠️ HMA chưa kích hoạt token trên máy này"


def activate_hma(log_func=None) -> tuple[bool, str]:

    """Kích hoạt quyền đọc HMA Token 1-click cho máy tính mới qua UAC."""

    if proxy_farm_manager and hasattr(proxy_farm_manager, "enable_hma_support"):

        return proxy_farm_manager.enable_hma_support(log_func)

    return False, "Không tìm thấy module proxy_farm_manager"


def mark_current_vpn_failed(log_func=None):

    """Ghi nhận IP hiện tại bị lỗi/lag để tự động chọn cụm IP khác ở lần kết nối kế tiếp."""

    global CURRENT_CONNECTED_VPN_SLUG, LAST_FAILED_VPN_SLUG

    LAST_FAILED_VPN_SLUG = CURRENT_CONNECTED_VPN_SLUG

    txt = f"⚠️ [VPN] Ghi nhận IP '{CURRENT_CONNECTED_VPN_SLUG or 'hiện tại'}' bị nghẽn/lag quá 5 phút. Sẽ ưu tiên chọn IP khác ở lượt kết nối tiếp theo!"

    if log_func:

        if hasattr(log_func, "emit"):

            try: log_func.emit(txt)

            except Exception: pass

        elif callable(log_func):

            try: log_func(txt)

            except Exception: pass

        else:

            print(txt)


def clear_failed_vpn_slugs():

    global LAST_FAILED_VPN_SLUG

    LAST_FAILED_VPN_SLUG = None


def check_public_ip(timeout=4) -> dict:

    """Kiểm tra IP công khai và mã quốc gia thực tế qua API bên ngoài"""

    import urllib.request, json

    try:

        req = urllib.request.Request("http://ip-api.com/json", headers={"User-Agent": "Mozilla/5.0"})

        with urllib.request.urlopen(req, timeout=timeout) as resp:

            data = json.loads(resp.read().decode("utf-8"))

            return {

                "ip": data.get("query", ""),

                "country": data.get("country", ""),

                "countryCode": data.get("countryCode", "")

            }

    except Exception:

        try:

            req2 = urllib.request.Request("https://api.ipify.org?format=json", headers={"User-Agent": "Mozilla/5.0"})

            with urllib.request.urlopen(req2, timeout=timeout) as resp:

                data2 = json.loads(resp.read().decode("utf-8"))

                return {"ip": data2.get("ip", ""), "country": "Unknown", "countryCode": ""}

        except Exception:

            return {"ip": "Unknown", "country": "Unknown", "countryCode": ""}


def measure_vpn_speed(timeout=1.2, proxy_url=None, bytes_count=262144) -> dict:

    """

    Đo SIÊU TỐC tốc độ Upload thực tế của VPN/Proxy trong tối đa <= 0.5 giây:

    - Bắn 256KB payload trực tiếp lên Cloudflare Edge Anycast IP (bỏ qua DNS Windows để không bao giờ bị nghẽn 12s).

    - Phân loại chính xác 3 mốc:

      * SIÊU TỐC: >= 2.5 MB/s (>= 20 Mbps)

      * CHUẨN:    1.0 - 2.4 MB/s (8 - 20 Mbps)

      * LOẠI:     < 1.0 MB/s (< 8 Mbps hoặc lỗi)

    """

    import ssl, http.client, time, urllib.request, socket

    t0 = time.time()

    payload = b'0' * bytes_count


    # 1. Nếu có proxy_url riêng (Proxy Farm): Bắn qua ProxyHandler

    if proxy_url:

        try:

            p_addr = proxy_url if "://" in proxy_url else f"http://{proxy_url}"

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': p_addr, 'https': p_addr}))

            req = urllib.request.Request(

                'https://speed.cloudflare.com/__up',

                data=payload,

                method='POST',

                headers={'User-Agent': 'Mozilla/5.0', 'Content-Type': 'application/octet-stream'}

            )

            with opener.open(req, timeout=timeout) as resp:

                resp.read()

                elapsed = time.time() - t0

                if elapsed <= 0: elapsed = 0.001

                speed_mb_s = (bytes_count / (1024 * 1024)) / elapsed

                speed_mbps = speed_mb_s * 8

                tier = "SIÊU TỐC" if speed_mb_s >= 2.5 else ("CHUẨN" if speed_mb_s >= 1.0 else "LOẠI")

                return {

                    "ok": speed_mb_s >= 1.0,

                    "speed_mb_s": round(speed_mb_s, 2),

                    "speed_mbps": round(speed_mbps, 1),

                    "ping_ms": int(elapsed * 1000),

                    "grade": tier,

                    "tier": tier,

                    "elapsed": round(elapsed, 2)

                }

        except Exception as e:

            return {

                "ok": False,

                "speed_mb_s": 0.0,

                "speed_mbps": 0.0,

                "ping_ms": 9999,

                "grade": "LOẠI",

                "tier": "LOẠI",

                "error": str(e),

                "elapsed": round(time.time() - t0, 2)

            }


    # 2. Đo VPN toàn máy qua Direct Anycast Socket 1.1.1.1 / 1.0.0.1 (8 nhịp micro-retry)
    last_err = ""
    targets = [('1.1.1.1', 80), ('1.0.0.1', 80)]

    for attempt in range(8):
        target_ip, target_port = targets[attempt % len(targets)]
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(2.5)
            s.connect((target_ip, target_port))
            t_send = time.time()
            msg = f'POST /cdn-cgi/trace HTTP/1.1\r\nHost: {target_ip}\r\nContent-Length: {bytes_count}\r\nConnection: close\r\n\r\n'.encode('latin1') + payload
            s.sendall(msg)
            s.recv(1024)
            t_finish = time.time()
            s.close()

            upload_time = t_finish - t_send
            if upload_time <= 0: upload_time = 0.001
            speed_mb_s = (bytes_count / (1024 * 1024)) / upload_time
            speed_mbps = speed_mb_s * 8
            tier = "SIÊU TỐC" if speed_mb_s >= 2.5 else ("CHUẨN" if speed_mb_s >= 1.0 else "LOẠI")
            return {
                "ok": speed_mb_s >= 1.0,
                "speed_mb_s": round(speed_mb_s, 2),
                "speed_mbps": round(speed_mbps, 1),
                "ping_ms": int(upload_time * 1000),
                "grade": tier,
                "tier": tier,
                "elapsed": round(upload_time, 2)
            }
        except Exception as e:
            last_err = str(e)
            time.sleep(0.5)

    # 3. Phao cứu sinh: Fallback qua HTTPS Cloudflare nếu Direct Socket IP bị chặn bởi ISP/PTA hoặc WinError 10065
    try:
        t0_http = time.time()
        req = urllib.request.Request(
            'https://speed.cloudflare.com/__up',
            data=payload,
            method='POST',
            headers={'User-Agent': 'Mozilla/5.0', 'Content-Type': 'application/octet-stream'}
        )
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            resp.read()
            upload_time = time.time() - t0_http
            if upload_time <= 0: upload_time = 0.001
            speed_mb_s = (bytes_count / (1024 * 1024)) / upload_time
            speed_mbps = speed_mb_s * 8
            tier = "SIÊU TỐC" if speed_mb_s >= 2.5 else ("CHUẨN" if speed_mb_s >= 1.0 else "LOẠI")
            return {
                "ok": speed_mb_s >= 1.0,
                "speed_mb_s": round(speed_mb_s, 2),
                "speed_mbps": round(speed_mbps, 1),
                "ping_ms": int(upload_time * 1000),
                "grade": tier,
                "tier": tier,
                "elapsed": round(upload_time, 2)
            }
    except Exception as e:
        last_err = f"{last_err} | Fallback: {e}"

    return {
        "ok": False,
        "speed_mb_s": 0.0,
        "speed_mbps": 0.0,
        "ping_ms": 9999,
        "grade": "LOẠI",
        "tier": "LOẠI",
        "error": last_err or "Timeout",
        "elapsed": round(time.time() - t0, 2)
    }


_VPN_TRANSITION_COUNTER = 0
_VPN_TRANSITION_LOCK = threading.Lock()


def _enter_vpn_transition():
    global _VPN_TRANSITION_COUNTER
    with _VPN_TRANSITION_LOCK:
        _VPN_TRANSITION_COUNTER += 1


def _exit_vpn_transition():
    global _VPN_TRANSITION_COUNTER
    with _VPN_TRANSITION_LOCK:
        _VPN_TRANSITION_COUNTER = max(0, _VPN_TRANSITION_COUNTER - 1)


def is_vpn_transitioning() -> bool:
    return _VPN_TRANSITION_COUNTER > 0


def wait_until_vpn_stable(max_wait: float = 15.0) -> bool:
    """Đợi tới khi quá trình tắt/bật VPN & dọn card ảo hoàn tất và bảng định tuyến thông mạng."""
    t0 = time.time()
    switched = False
    while _VPN_TRANSITION_COUNTER > 0 and (time.time() - t0) < max_wait:
        switched = True
        time.sleep(0.35)
    if switched:
        _wait_for_network_route(max_wait=max(3.0, max_wait - (time.time() - t0)))
    return True


def _safe_cli_disconnect(cmd_path, flags, timeout_wait=4.0):
    """Ngắt ExpressVPN CLI an toàn và đợi card mạng Windows xả sạch về Disconnected."""
    _enter_vpn_transition()
    try:
        try:
            subprocess.run(f'{cmd_path} disconnect', shell=True, capture_output=True, timeout=8, creationflags=flags)
        except Exception:
            pass
        t0 = time.time()
        while time.time() - t0 < timeout_wait:
            try:
                st_res = subprocess.run(f'{cmd_path} get connectionstate', shell=True, capture_output=True, text=True, timeout=3, creationflags=flags)
                if st_res.stdout.strip().lower() in ["disconnected", "not connected", ""]:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        time.sleep(0.5)
    finally:
        _exit_vpn_transition()


def _safe_cli_connect(cmd_path, server_slug, flags, max_probes=35, cancel_check=None):
    """
    Kết nối ExpressVPN CLI với số lần thăm dò 35 nhịp * 0.3s (~10.5s),
    phù hợp với các node quốc tế/ảo như pakistan.
    """
    _enter_vpn_transition()
    try:
        if callable(cancel_check) and cancel_check():
            return False, "Đã hủy quét"
        try:
            subprocess.run(f'{cmd_path} connect "{server_slug}"', shell=True, capture_output=True, timeout=15, creationflags=flags)
        except Exception:
            pass
        is_conn = False
        last_st = ""
        for _ in range(max_probes):
            if callable(cancel_check) and cancel_check():
                return False, "Đã hủy quét"
            time.sleep(0.3)
            try:
                st_res = subprocess.run(f'{cmd_path} get connectionstate', shell=True, capture_output=True, text=True, timeout=3, creationflags=flags)
                last_st = st_res.stdout.strip()
                if last_st == "Connected":
                    is_conn = True
                    break
            except Exception:
                pass
        return is_conn, last_st
    finally:
        _exit_vpn_transition()


def _wait_for_network_route(max_wait=8.0, cancel_check=None):
    import socket, time
    """
    Chờ bảng định tuyến Windows (Routing Table & Default Gateway) thông hoàn toàn sau khi đổi VPN.
    Chấm dứt triệt để lỗi [WinError 10065] (A socket operation was attempted to an unreachable host).
    """
    t0 = time.time()
    targets = [('1.1.1.1', 80), ('1.0.0.1', 80)]
    while time.time() - t0 < max_wait:
        if callable(cancel_check) and cancel_check():
            return False
        for ip, port in targets:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(1.0)
                s.connect((ip, port))
                s.close()
                return True
            except OSError:
                pass
        time.sleep(0.4)
    return False

def start_vpn_stage(ma_note, vpn_choice, log_signal=None, country_code=None, thread_id=1, target_region=None, cancel_check=None):

    """

    Khởi động kênh VPN/Proxy cho profile:

    - Nếu là HMA hoặc ExpressVPN Proxy Farm: Khởi chạy cổng Proxy riêng biệt 127.0.0.1:2900x (User-space sing-box, không giật mạng).

    - Nếu là ExpressVPN CLI cũ: Gọi expressvpnctl toàn máy.

    - Hỗ trợ target_region để đảm bảo không trùng vùng giữa các luồng.

    - Trả về: (True/False, chuỗi kết quả hoặc proxy_str ví dụ '127.0.0.1:29001')

    """

    global CURRENT_CONNECTED_VPN_SLUG, LAST_FAILED_VPN_SLUG, CURRENT_VPN_INFO

    def write_log(txt):
        try:
            from core.crash_logger import trace_log
            trace_log("VPN", str(txt))
        except Exception:
            pass
        if log_signal:

            if hasattr(log_signal, "emit"):

                try: log_signal.emit(txt)

                except Exception: pass

            elif callable(log_signal):

                try: log_signal(txt)

                except Exception: pass

        else: print(txt)


    choice_str = str(vpn_choice or "").strip()

    choice_lower = choice_str.lower()


    # BẢO VỆ NICK TIKTOK: BẮT BUỘC PHẢI DÙNG VPN/PROXY!

    # Tuyệt đối không cho phép đăng bài bằng IP mạng thật (không fake VPN là hỏng nick).

    if not choice_str or "không dùng" in choice_lower or "none" in choice_lower or "bỏ qua" in choice_lower or "direct" in choice_lower:

        err_msg = "❌ [BẢO VỆ NICK] BẮT BUỘC PHẢI DÙNG VPN/PROXY ĐỂ ĐĂNG TIKTOK! Đăng bằng IP mạng thật (không fake VPN) sẽ làm hỏng nick. Vui lòng chọn VPN (ExpressVPN hoặc HMA)!"

        write_log(err_msg)

        try:

            from core.telegram_notifier import send_telegram_msg

            send_telegram_msg(

                f"🚨 <b>[CẢNH BÁO BẢO VỆ NICK - CHẶN UPLOAD]</b>\n"

                f"📌 <b>Note:</b> <code>{ma_note}</code>\n"

                f"❌ <b>Lý do:</b> Chưa cấu hình VPN hoặc chọn 'Không dùng VPN'!\n"

                f"🛡️ <i>Robot đã CHẶN UPLOAD bằng IP mạng thật để tránh hỏng nick TikTok.</i>",

                is_error=True

            )

        except Exception:

            pass

        return False, err_msg


    # Phân tích mã quốc gia từ country_code hoặc ma_note

    COUNTRY_MAP = load_country_map()

    prefix = ""

    if country_code and str(country_code).strip():

        prefix = str(country_code).strip().upper()

    else:

        parts = str(ma_note).split("-")

        for p in parts:

            p_up = p.strip().upper()

            if p_up in COUNTRY_MAP:

                prefix = p_up

                break

        if not prefix and parts:

            prefix = parts[0].strip().upper()


    # BẮT BUỘC: Kiểm tra mã quốc gia phải có trong Cấu Hình Quốc Gia VPN

    # TUYỆT ĐỐI KHÔNG FALLBACK VỀ VIỆT NAM KHI THIẾU MÃ QUỐC GIA!

    if not prefix or prefix not in COUNTRY_MAP or not COUNTRY_MAP.get(prefix):

        err = f"❌ [LỖI BẢO VỆ NICK] Mã quốc gia [{prefix or ma_note}] CHƯA ĐƯỢC CẤU HÌNH VPN trong Cấu Hình Quốc Gia (countries.txt)! Tool ĐÃ DỪNG LẠI NGAY LẬP TỨC để bảo vệ nick, tuyệt đối KHÔNG đổi bừa sang IP Việt Nam!"

        write_log(err)

        return False, err


    # Lấy danh sách location/quốc gia đã khai báo cho mã Note này
    available_slugs = [str(s).strip().lower() for s in COUNTRY_MAP[prefix] if str(s).strip()]

    # =========================================================================
    # CƠ CHẾ STICKY VPN ("1 KÊNH = 1 CỤM CỐ ĐỊNH + DỰ PHÒNG ĐỊA LÝ HAVERSINE KM")
    # =========================================================================
    from core.uploader.geo_proximities import (
        PREFIX_TO_NATIVE_ROOT,
        build_geo_failover_chain,
        filter_initial_home_candidates,
        get_slug_geo_info,
    )
    try:
        from data.db_manager import db_manager as _sticky_db
    except Exception:
        _sticky_db = None

    acc_binding = _sticky_db.get_account_vpn_binding(ma_note) if _sticky_db else {"account_id": None, "pinned_vpn_slug": "", "last_vpn_slug": ""}
    pinned_slug = (acc_binding.get("pinned_vpn_slug") or "").strip().lower()
    acc_id_bound = acc_binding.get("account_id")

    # Nếu kênh vừa được Chuyển Nguồn sang quốc gia mới (VD: từ PK sang US), tự động mở khóa cụm cũ không khớp quốc gia
    if pinned_slug and pinned_slug not in available_slugs:
        expected_root = PREFIX_TO_NATIVE_ROOT.get(prefix)
        pinned_geo = get_slug_geo_info(pinned_slug)
        pinned_root = pinned_geo[3] if pinned_geo else ""
        if expected_root and pinned_root and expected_root != pinned_root:
            write_log(
                f"🔄 [CHUYỂN QUỐC GIA] Kênh {ma_note} đổi sang mã {prefix} -> Gỡ cụm cũ '{pinned_slug.upper()}' để gán cụm mới thuộc {prefix}!"
            )
            if _sticky_db and acc_id_bound:
                _sticky_db.set_accounts_pinned_vpn([acc_id_bound], "")
            pinned_slug = ""

    is_already_pinned = bool(pinned_slug)
    native_home_candidates = filter_initial_home_candidates(prefix, available_slugs) or list(available_slugs)
    is_single_vpn_country = len(native_home_candidates) <= 1

    if _sticky_db and len(native_home_candidates) > 1:
        ranked_native_candidates = _sticky_db.rank_balanced_initial_vpn_slugs(native_home_candidates)
    else:
        ranked_native_candidates = list(native_home_candidates)

    if target_region and str(target_region).strip() and not is_already_pinned:
        t_clean = str(target_region).strip().lower()
        if t_clean in ranked_native_candidates:
            ranked_native_candidates.remove(t_clean)
        ranked_native_candidates.insert(0, t_clean)
        is_single_vpn_country = len(ranked_native_candidates) <= 1

    if is_already_pinned:
        home_slug = pinned_slug
    else:
        home_slug = ranked_native_candidates[0] if ranked_native_candidates else available_slugs[0]

    # Chỉ cần đo kiểm tra điều kiện tốc độ khi: Kênh CHƯA GÁN và quốc gia có >= 2 cụm VPN để chọn lựa!
    need_initial_qualification = (not is_already_pinned) and (not is_single_vpn_country)

    failover_chain = build_geo_failover_chain(prefix, home_slug, COUNTRY_MAP, max_fallbacks=4)
    if need_initial_qualification:
        # Khi gán lần đầu cho nước nhiều VPN: ưu tiên duyệt các ứng viên CÙNG QUỐC GIA (ít nick dùng nhất) trước
        qual_slugs = list(dict.fromkeys(ranked_native_candidates[:5] + [e["slug"] for e in failover_chain]))
        available_slugs = qual_slugs
    else:
        available_slugs = [entry["slug"] for entry in failover_chain] if failover_chain else [home_slug]
    chain_by_slug = {entry["slug"]: entry for entry in failover_chain}

    backup_preview = ", ".join(
        f"{e['slug'].upper()} ({e['tier_label']}" + (f" {e['distance_km']}km)" if e["distance_km"] > 0 else ")")
        for e in failover_chain[1:]
    )
    if is_already_pinned:
        write_log(
            f"🔒 [ĐÃ GÁN CỐ ĐỊNH] Kênh {ma_note} -> Dùng thẳng cụm {home_slug.upper()} (không cần test lại tốc độ)"
            + (f" | Dự phòng bảo trì: {backup_preview}" if backup_preview else "")
        )
    elif is_single_vpn_country:
        write_log(
            f"⚡ [QUỐC GIA 1 VPN - CHỌN LUÔN] Mã {prefix} chỉ có 1 cụm gốc ({home_slug.upper()}) -> Khóa & dùng luôn không cần test!"
        )
    else:
        cand_preview = ", ".join(s.upper() for s in ranked_native_candidates[:5])
        write_log(
            f"🆕 [CHƯA GÁN - KIỂM TRA ĐIỀU KIỆN] Kênh {ma_note} ({prefix} có {len(native_home_candidates)} cụm) -> "
            f"Sẽ test điều kiện lần lượt: {cand_preview} để chọn cụm khỏe khóa cố định!"
        )

    def _record_sticky_vpn_connected(connected_slug: str):
        c_slug = (connected_slug or "").strip().lower()
        entry = chain_by_slug.get(c_slug, {"tier_code": "HOME", "tier_label": "NHÀ CHÍNH", "distance_km": 0.0})
        if not _sticky_db:
            return
        # Nếu lần đầu tiên chạy mà cụm bản địa bảo trì phải nhảy sang QUỐC GIA LÂN CẬN, vẫn đóng đinh home_slug gốc cho kênh!
        if not is_already_pinned and entry.get("tier_code") == "NEARBY_COUNTRY" and home_slug:
            if acc_id_bound:
                _sticky_db.set_accounts_pinned_vpn([acc_id_bound], home_slug)
            _sticky_db.save_account_vpn_usage(ma_note, c_slug, pin_if_empty=False)
            write_log(
                f"⚡ [TẠM LÁNH BẢO TRÌ] Cụm gốc {home_slug.upper()} đang bảo trì -> Tạm dùng {c_slug.upper()} "
                f"({entry.get('tier_label')}, cách {entry.get('distance_km', 0)} km). Đã giữ nhà chính {home_slug.upper()} cho ca sau!"
            )
            return

        res_bind = _sticky_db.save_account_vpn_usage(ma_note, c_slug, pin_if_empty=True)
        final_home = (res_bind.get("pinned_vpn_slug") or home_slug).upper()
        if res_bind.get("newly_pinned"):
            write_log(f"🔒 [ĐÃ KHÓA CỤM GỐC] Đóng đinh vĩnh viễn kênh {ma_note} -> {final_home}")
        elif c_slug != home_slug:
            write_log(
                f"⚡ [TẠM LÁNH BẢO TRÌ] Cụm gốc {home_slug.upper()} đang bảo trì -> Tạm dùng {c_slug.upper()} "
                f"({entry.get('tier_label')}, cách {entry.get('distance_km', 0)} km). Ca tới sẽ tự quay về {home_slug.upper()}!"
            )
        else:
            write_log(f"🔒 [ĐÚNG NHÀ CHÍNH] Kênh {ma_note} đang chạy đúng cụm cố định {final_home}.")


    # =========================================================================

    # CHẾ ĐỘ 1: HMA PROXY FARM (Khuyên dùng - Đa luồng độc lập, linh hoạt theo khai báo)

    # =========================================================================

    if "hma" in choice_lower:

        if not proxy_farm_manager:

            write_log("❌ [HMA FARM] Không tìm thấy module proxy_farm_manager!")

            return False, "Thiếu proxy_farm_manager"


        port = 29000 + int(thread_id)

        write_log(f"🔍 [CHECK NOTE]: {ma_note} | 📍 Mã Note: {prefix} (Có {len(available_slugs)} vùng khả dụng: {', '.join(available_slugs)})")


        max_retries = min(len(available_slugs), 4)

        for attempt in range(max_retries):

            chosen_slug = available_slugs[attempt]

            target_iso = proxy_farm_manager.resolve_slug_to_iso(chosen_slug)

            write_log(f"🌐 [HMA FARM Lần {attempt+1}/{max_retries}] Kích hoạt cổng {port} -> Vùng: '{chosen_slug}' (ISO: {target_iso})...")


            ok, res_msg = proxy_farm_manager.start_proxy_port(

                port=port,

                country_code=target_iso,

                provider="hma",

                log_func=write_log

            )

            if ok:
                proxy_str = f"127.0.0.1:{port}"
                if not need_initial_qualification:
                    CURRENT_CONNECTED_VPN_SLUG = chosen_slug
                    LAST_FAILED_VPN_SLUG = None
                    CURRENT_VPN_INFO = {
                        "provider": "HMA",
                        "slug": chosen_slug,
                        "speed_mb_s": 0.0,
                        "speed_mbps": 0.0,
                        "tier": "CỐ ĐỊNH",
                        "elapsed": 0.0,
                        "status": "connected",
                    }
                    write_log(f"✅ [HMA FARM] Cổng {port} đã thông mạch! Dùng thẳng vùng cố định: {chosen_slug.upper()}")
                    _record_sticky_vpn_connected(chosen_slug)
                    return True, proxy_str

                write_log(f"⚡ [KIỂM TRA ĐIỀU KIỆN] Đo tốc độ cổng {port} ({chosen_slug})...")
                speed_res = measure_vpn_speed(timeout=2.5, proxy_url=proxy_str)
                up_speed = speed_res.get("speed_mb_s", 0)
                up_mbps = speed_res.get("speed_mbps", 0)
                grade = speed_res.get("grade", "")

                if speed_res.get("ok") or attempt >= max_retries - 1:

                    CURRENT_CONNECTED_VPN_SLUG = chosen_slug

                    LAST_FAILED_VPN_SLUG = None

                    CURRENT_VPN_INFO = {

                        "provider": "HMA",

                        "slug": chosen_slug,

                        "speed_mb_s": up_speed,

                        "speed_mbps": up_mbps,

                        "tier": grade,

                        "elapsed": speed_res.get("elapsed", 0),

                        "status": "connected"

                    }

                    if speed_res.get("ok"):

                        write_log(f"🚀 [SPEEDTEST] Cổng {port} ĐẠT CHUẨN [{grade}]: {up_speed} MB/s ({up_mbps} Mbps)!")

                    else:

                        write_log(f"⚠️ [SPEEDTEST] Cổng {port} tốc độ thấp ({up_speed} MB/s) nhưng là cụm duy nhất.")

                    write_log(f"✅ [HMA FARM] Cổng {port} đã thông mạch! Proxy: {proxy_str} -> Quốc gia: {target_iso} (Vùng: {chosen_slug})")
                    _record_sticky_vpn_connected(chosen_slug)
                    return True, proxy_str

                else:

                    write_log(f"⚠️ [SPEEDTEST] Cổng {port} ({chosen_slug}) bị chậm ({up_speed} MB/s < 0.7 MB/s)! Đang đổi vùng khác...")

                    if proxy_farm_manager:

                        proxy_farm_manager.stop_proxy_port(port, log_func=None)

                    continue

            else:

                write_log(f"⚠️ Vùng '{chosen_slug}' ({target_iso}) trên cổng {port} chưa thông: {res_msg}. Đổi sang vùng tiếp theo...")


        return False, f"⚠️ Tất cả các vùng được gán cho mã Note {prefix} đều chưa thông sau thời gian chờ."


    # =========================================================================

    # CHẾ ĐỘ 2: EXPRESSVPN PROXY FARM (OpenVPN User-space qua sing-box)

    # =========================================================================

    if "express" in choice_lower and "cli" not in choice_lower and ("proxy" in choice_lower or "farm" in choice_lower or "đa luồng" in choice_lower):

        if not proxy_farm_manager:

            write_log("❌ [EXPRESS FARM] Không tìm thấy module proxy_farm_manager!")

            return False, "Thiếu proxy_farm_manager"


        port = 29000 + int(thread_id)

        write_log(f"🔍 [CHECK NOTE]: {ma_note} | 📍 Mã Note: {prefix} (Có {len(available_slugs)} vùng khả dụng: {', '.join(available_slugs)})")


        max_retries = min(len(available_slugs), 4)

        for attempt in range(max_retries):

            chosen_slug = available_slugs[attempt]

            target_iso = proxy_farm_manager.resolve_slug_to_iso(chosen_slug)

            write_log(f"🌐 [EXPRESS FARM Lần {attempt+1}/{max_retries}] Kích hoạt cổng {port} -> Vùng: '{chosen_slug}' (ISO: {target_iso})...")


            ok, res_msg = proxy_farm_manager.start_proxy_port(

                port=port,

                country_code=target_iso,

                provider="expressvpn",

                log_func=write_log

            )

            if ok:

                proxy_str = f"127.0.0.1:{port}"

                CURRENT_CONNECTED_VPN_SLUG = chosen_slug

                LAST_FAILED_VPN_SLUG = None

                CURRENT_VPN_INFO = {

                    "provider": "ExpressVPN (Farm)",

                    "slug": chosen_slug,

                    "speed_mb_s": 0.0,

                    "speed_mbps": 0.0,

                    "tier": "",

                    "elapsed": 0.0,

                    "status": "connected"

                }

                write_log(f"✅ [EXPRESS FARM] Cổng {port} đã thông mạch! Proxy: {proxy_str} -> Quốc gia: {target_iso} (Vùng: {chosen_slug})")
                _record_sticky_vpn_connected(chosen_slug)
                return True, proxy_str

            else:

                write_log(f"⚠️ Vùng '{chosen_slug}' ({target_iso}) trên cổng {port} chưa thông: {res_msg}. Đổi sang vùng tiếp theo...")


        return False, f"⚠️ Tất cả các vùng được gán cho mã Note {prefix} đều chưa thông sau thời gian chờ."


    # =========================================================================

    # CHẾ ĐỘ 3: EXPRESSVPN CLI CŨ (Fallback toàn hệ thống)

    # =========================================================================

    split_ready, missing_gpm = get_missing_personal_bypass_apps()
    if not split_ready or missing_gpm:
        if is_running_as_admin() or has_expressvpn_split_control_permission():
            write_log("🛡️ [SPLIT-TUNNEL] Đang tự bật chế độ VPN-Only cho GPM trước khi nối ExpressVPN CLI...")
            set_expressvpn_split_mode(True, log_func=write_log)
            split_ready, _ = get_expressvpn_split_app_status()
        if not split_ready:
            write_log("⚠️ [CẢNH BÁO SPLIT-TUNNEL] ExpressVPN chưa ở chế độ VPN-Only (bấm '⚠️ VPN-Only' 1 lần để cấp quyền) — mạng máy có thể đi qua VPN!")

    cmd_path = r'"C:\Program Files\ExpressVPN\expressvpnctl.exe"'

    raw_exe_path = r"C:\Program Files\ExpressVPN\expressvpnctl.exe"

    if not os.path.exists(raw_exe_path):

        err_msg = f"❌ [BẢO VỆ NICK] Không tìm thấy phần mềm ExpressVPN tại '{raw_exe_path}'! Bắt buộc phải cài đặt ExpressVPN để bảo vệ nick TikTok!"

        write_log(err_msg)

        return False, err_msg

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        # =====================================================================
        # TRƯỜNG HỢP A: ĐÃ GÁN MÃ CỐ ĐỊNH HOẶC QUỐC GIA CHỈ CÓ 1 VPN DUY NHẤT
        # -> KHÔNG CẦN ĐO TEST TỐC ĐỘ! Cứ kết nối thông mạch là dùng luôn!
        #    (Chỉ khi cụm đó bảo trì không kết nối được mới tạm nhảy lân cận)
        # =====================================================================
        if not need_initial_qualification:
            cur_connected_slug = (CURRENT_CONNECTED_VPN_SLUG or "").strip().lower()
            if cur_connected_slug and cur_connected_slug == home_slug:
                try:
                    st_res = subprocess.run(
                        f"{cmd_path} get connectionstate",
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=3,
                        creationflags=flags,
                    )
                    cur_state = st_res.stdout.strip()
                except Exception:
                    cur_state = ""

                if cur_state == "Connected":
                    write_log(
                        f"🔄 [ĐỔI IP MỚI] Cụm {home_slug.upper()} đang nối sẵn -> Ngắt & kết nối lại để đổi IP mới sạch cho nick!"
                    )
                    _safe_cli_disconnect(cmd_path, flags)
                    time.sleep(0.8)

            last_conn_state = "Disconnected"
            for idx_chain, chain_item in enumerate(failover_chain):
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                server_slug = chain_item["slug"]
                tier_label = chain_item["tier_label"]
                dist_km = chain_item["distance_km"]
                is_home_step = (idx_chain == 0)

                if is_home_step:
                    write_log(f"🌐 [DÙNG THẲNG CỤM GỐC] Kết nối {server_slug.upper()} (bỏ qua test tốc độ)...")
                    max_tries_here = 2
                else:
                    dist_txt = f", cách {dist_km} km" if dist_km > 0 else " (cùng thành phố)"
                    write_log(
                        f"🛟 [Tầng {idx_chain+1}/{len(failover_chain)} - {tier_label}] Cụm gốc bảo trì -> "
                        f"Tạm nhảy sang {server_slug.upper()}{dist_txt}..."
                    )
                    max_tries_here = 2 if len(failover_chain) <= 2 else 1

                for try_c in range(1, max_tries_here + 1):
                    if callable(cancel_check) and cancel_check():
                        return False, "Đã hủy quét"
                    if try_c > 1:
                        write_log(f"🔄 [VPN Thử lại {try_c}/{max_tries_here}] Kết nối lại {server_slug.upper()}...")
                    _safe_cli_disconnect(cmd_path, flags)
                    if callable(cancel_check) and cancel_check():
                        return False, "Đã hủy quét"
                    is_connected, last_conn_state = _safe_cli_connect(
                        cmd_path, server_slug, flags, max_probes=35, cancel_check=cancel_check
                    )
                    if callable(cancel_check) and cancel_check():
                        return False, "Đã hủy quét"
                    if not is_connected:
                        write_log(
                            f"⚠️ [VPN] Cụm {server_slug.upper()} chưa kết nối được ở lần {try_c}/{max_tries_here} ({last_conn_state})."
                        )
                        continue

                    route_ok = _wait_for_network_route(max_wait=8.0, cancel_check=cancel_check)
                    if callable(cancel_check) and cancel_check():
                        return False, "Đã hủy quét"
                    if route_ok or idx_chain == len(failover_chain) - 1:
                        set_slow_network_mode(False)
                        CURRENT_CONNECTED_VPN_SLUG = server_slug
                        LAST_FAILED_VPN_SLUG = None
                        CURRENT_VPN_INFO = {
                            "provider": "ExpressVPN",
                            "slug": server_slug,
                            "speed_mb_s": 0.0,
                            "speed_mbps": 0.0,
                            "tier": "CỐ ĐỊNH",
                            "elapsed": 0.0,
                            "status": "connected",
                        }
                        _record_sticky_vpn_connected(server_slug)
                        write_log(f"🌍 XÁC NHẬN NỘI BỘ -> Đã thông mạch {prefix} ({server_slug.upper()})!")
                        return True, f"✅ Done {prefix}"
                    else:
                        write_log(f"⚠️ [MẤT ROUTE] Cụm {server_slug.upper()} Connected nhưng chưa thông bảng định tuyến.")

                LAST_FAILED_VPN_SLUG = server_slug

        # =====================================================================
        # TRƯỜNG HỢP B: KÊNH CHƯA GÁN & QUỐC GIA CÓ NHIỀU VPN (VD: US, DE, UK...)
        # -> BẮT BUỘC KIỂM TRA ĐỦ ĐIỀU KIỆN (>= 1.0 MB/s)!
        #    Nếu chưa đủ điều kiện -> Chọn lại VPN khác CÙNG QUỐC GIA để test tiếp!
        # =====================================================================
        else:
            same_country_pool = ranked_native_candidates[:5]
            best_same_country_slug = ""
            best_same_country_speed = -1.0
            best_same_country_mbps = 0.0
            last_conn_state = "Disconnected"

            for idx_cand, server_slug in enumerate(same_country_pool):
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                write_log(
                    f"🧪 [TEST CHỌN CỤM {idx_cand+1}/{len(same_country_pool)} - {prefix}] "
                    f"Đang kết nối & kiểm tra điều kiện cụm {server_slug.upper()}..."
                )
                _safe_cli_disconnect(cmd_path, flags)
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                is_connected, last_conn_state = _safe_cli_connect(
                    cmd_path, server_slug, flags, max_probes=35, cancel_check=cancel_check
                )
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                if not is_connected:
                    write_log(
                        f"⚠️ [KHÔNG ĐỦ ĐIỀU KIỆN] Cụm {server_slug.upper()} không kết nối được ({last_conn_state}) -> Đổi sang cụm khác cùng quốc gia {prefix}..."
                    )
                    LAST_FAILED_VPN_SLUG = server_slug
                    continue

                route_ok = _wait_for_network_route(max_wait=8.0, cancel_check=cancel_check)
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                if not route_ok:
                    write_log(
                        f"⚠️ [KHÔNG ĐỦ ĐIỀU KIỆN] Cụm {server_slug.upper()} không thông định tuyến -> Đổi sang cụm khác cùng quốc gia {prefix}..."
                    )
                    LAST_FAILED_VPN_SLUG = server_slug
                    continue

                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                speed_res = measure_vpn_speed(timeout=2.0, bytes_count=262144)
                up_speed = float(speed_res.get("speed_mb_s", 0.0) or 0.0)
                up_mbps = float(speed_res.get("speed_mbps", 0.0) or 0.0)
                tier = speed_res.get("tier", "LOẠI")
                elapsed = float(speed_res.get("elapsed", 0.0) or 0.0)

                if up_speed > best_same_country_speed:
                    best_same_country_speed = up_speed
                    best_same_country_mbps = up_mbps
                    best_same_country_slug = server_slug

                if speed_res.get("ok") and tier in ["CHUẨN", "SIÊU TỐC"]:
                    reward_vpn_slug(prefix, server_slug)
                    set_slow_network_mode(False)
                    CURRENT_CONNECTED_VPN_SLUG = server_slug
                    LAST_FAILED_VPN_SLUG = None
                    CURRENT_VPN_INFO = {
                        "provider": "ExpressVPN",
                        "slug": server_slug,
                        "speed_mb_s": up_speed,
                        "speed_mbps": up_mbps,
                        "tier": tier,
                        "elapsed": elapsed,
                        "status": "connected",
                    }
                    write_log(
                        f"🚀 [ĐỦ ĐIỀU KIỆN -> CHỐT GÁN] {server_slug.upper()} ĐẠT [{tier}]: "
                        f"{up_speed} MB/s ({up_mbps} Mbps) trong {elapsed}s!"
                    )
                    _record_sticky_vpn_connected(server_slug)
                    write_log(f"🌍 XÁC NHẬN NỘI BỘ -> Đã thông mạch {prefix} ({server_slug.upper()})!")
                    return True, f"✅ Done {prefix}"

                penalize_vpn_slug(prefix, server_slug, available_slugs=native_home_candidates)
                write_log(
                    f"⚠️ [CHƯA ĐỦ ĐIỀU KIỆN] Cụm {server_slug.upper()} chỉ đạt {up_speed} MB/s (< 1.0 MB/s) "
                    f"-> Chọn lại cụm VPN khác cùng quốc gia {prefix}..."
                )

            # Nếu đã thử hết các ứng viên cùng quốc gia mà đường truyền gốc hôm nay chỉ đạt < 1.0 MB/s nhưng có cụm thông mạch:
            # Chốt cụm khỏe nhất trong cùng quốc gia vừa đo để không gãy ca chạy
            if best_same_country_slug and best_same_country_speed >= 0.15:
                reconn_ok = True
                if CURRENT_CONNECTED_VPN_SLUG != best_same_country_slug:
                    _safe_cli_disconnect(cmd_path, flags)
                    is_reconn, last_conn_state = _safe_cli_connect(
                        cmd_path, best_same_country_slug, flags, max_probes=35, cancel_check=cancel_check
                    )
                    if callable(cancel_check) and cancel_check():
                        return False, "Đã hủy quét"
                    if is_reconn:
                        _wait_for_network_route(max_wait=8.0, cancel_check=cancel_check)
                    else:
                        reconn_ok = False
                        write_log(f"❌ [VPN RECONNECT THẤT BẠI] Không kết nối lại được cụm {best_same_country_slug.upper()} ({last_conn_state}) -> Chuyển nhánh dự phòng!")
                if reconn_ok:
                    set_slow_network_mode(True)
                    CURRENT_CONNECTED_VPN_SLUG = best_same_country_slug
                    LAST_FAILED_VPN_SLUG = None
                    CURRENT_VPN_INFO = {
                        "provider": "ExpressVPN",
                        "slug": best_same_country_slug,
                        "speed_mb_s": max(0.0, best_same_country_speed),
                        "speed_mbps": best_same_country_mbps,
                        "tier": "MẠNG CHẬM",
                        "elapsed": 0.0,
                        "status": "connected",
                    }
                    write_log(
                        f"⚠️ [CHỐT CỤM TỐT NHẤT TRONG NƯỚC] Đã thử {len(same_country_pool)} cụm {prefix}, "
                        f"chọn cụm khỏe nhất {best_same_country_slug.upper()} ({best_same_country_speed} MB/s) & bật Chế độ Mạng Chậm!"
                    )
                    _record_sticky_vpn_connected(best_same_country_slug)
                    return True, f"✅ Done {prefix}"

            # Phao cuối: cả quốc gia bảo trì -> thử sang quốc gia lân cận trong failover_chain
            neighbor_backups = [x for x in failover_chain if x["slug"] not in same_country_pool]
            for nb_item in neighbor_backups:
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                nb_slug = nb_item["slug"]
                write_log(
                    f"🛟 [CẢ NƯỚC BẢO TRÌ -> LÂN CẬN] Tạm thử {nb_slug.upper()} ({nb_item['tier_label']}, {nb_item['distance_km']} km)..."
                )
                _safe_cli_disconnect(cmd_path, flags)
                is_connected, last_conn_state = _safe_cli_connect(
                    cmd_path, nb_slug, flags, max_probes=35, cancel_check=cancel_check
                )
                if callable(cancel_check) and cancel_check():
                    return False, "Đã hủy quét"
                if is_connected and _wait_for_network_route(max_wait=8.0, cancel_check=cancel_check):
                    CURRENT_CONNECTED_VPN_SLUG = nb_slug
                    LAST_FAILED_VPN_SLUG = None
                    CURRENT_VPN_INFO = {
                        "provider": "ExpressVPN",
                        "slug": nb_slug,
                        "speed_mb_s": 0.0,
                        "speed_mbps": 0.0,
                        "tier": "DỰ PHÒNG",
                        "elapsed": 0.0,
                        "status": "connected",
                    }
                    chain_by_slug[nb_slug] = nb_item
                    _record_sticky_vpn_connected(nb_slug)
                    return True, f"✅ Done {prefix}"

        # Nếu đã thử hết cả Nhà Chính lẫn toàn bộ các tầng lân cận mà vẫn không thông: kiểm tra rò rỉ card ảo Wintun
        if str(last_conn_state or "").strip().lower() == "connecting":
            ghost_wintun = count_ghost_expressvpn_wintun_devices()
            if ghost_wintun >= 15:
                if is_running_as_admin():
                    write_log(f"🧹 [AUTO-HEAL VPN] Phát hiện {ghost_wintun} card ảo ExpressVPNWintun bị kẹt -> Đang tự dọn sạch & khởi động lại ExpressVpnService...")
                    cleanup_ghost_expressvpn_wintun_devices(allow_uac=False, log_func=write_log)
                else:
                    write_log(f"⚠️ [KẸT CARD ẢO WINTUN] Phát hiện {ghost_wintun} card ảo ExpressVPNWintun tồn đọng làm ExpressVPN xoay mãi! Hãy bấm nút '🔄 Fix Xoay VPN' để dọn sạch (0 cần reset máy).")

        tried_names = ", ".join(x["slug"].upper() for x in failover_chain)
        err_msg = (
            f"❌ [BẢO VỆ NICK] Cả cụm chính ({home_slug.upper()}) lẫn các cụm dự phòng lân cận ({tried_names}) "
            f"đều đang bảo trì/mất kết nối ({last_conn_state})! Tạm dừng kênh {ma_note} để bảo vệ an toàn tuyệt đối cho nick!"
        )
        write_log(err_msg)
        try:
            from core.telegram_notifier import send_telegram_msg
            send_telegram_msg(
                f"🚨 <b>[CẢNH BÁO BẢO VỆ NICK - CỤM VPN BẢO TRÌ]</b>\n"
                f"📌 <b>Note:</b> <code>{ma_note}</code>\n"
                f"🔒 <b>Nhà chính:</b> <code>{home_slug.upper()}</code>\n"
                f"❌ Đã thử qua chuỗi lân cận ({tried_names}) nhưng đều không thông!\n"
                f"🛡️ <i>Robot đã tạm hoãn kênh này để bảo vệ an toàn vị trí cho nick TikTok.</i>",
                is_error=True,
            )
        except Exception:
            pass
        return False, err_msg


    except Exception as e:

        return False, f"❌ Lỗi: {str(e)}"


def scan_gpm_vpn_only_apps() -> list[str]:
    """
    Tự động quét FULL các trình duyệt GPM (mọi phiên bản Chrome, Firefox...) CỘNG THÊM GPMLogin.exe & lmodule.exe:
    - Bắt buộc cho cả GPMLogin.exe đi qua VPN để khi GPMLogin mở profile (Local IP), chính GPMLogin.exe
      nhận đúng cờ quốc gia VPN ngoại (không hiện cờ VN) và gán đúng Múi giờ / WebRTC IP ngoại cho Chrome!
    - Các app cá nhân khác (rclone Google Drive, FFmpeg, Zalo, Chrome ngoài...) vẫn đi mạng VN 100%.
    """
    if os.name != "nt":
        return []

    browser_target_names = {
        "chrome.exe", "firefox.exe", "chrome_proxy.exe",
        "plugin-container.exe", "private_browsing.exe",
    }
    launcher_target_names = {
        "gpmlogin.exe", "lmodule.exe",
    }

    gpm_app_dirs = []
    local_app = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    for app_dir in (
        os.path.join(local_app, r"Programs\GPMLogin") if local_app else "",
        os.path.join(pf, "GPMLogin"),
        os.path.join(pf86, "GPMLogin"),
    ):
        if app_dir and os.path.isdir(app_dir) and app_dir not in gpm_app_dirs:
            gpm_app_dirs.append(app_dir)

    # Nếu GPMLogin cài ở ổ đĩa khác, lấy theo tiến trình GPMLogin.exe đang chạy
    try:
        import psutil
        for p in psutil.process_iter(["name", "exe"]):
            nm = (p.info.get("name") or "").lower()
            exe = p.info.get("exe") or ""
            if "gpmlogin" in nm and exe:
                cand_app_dir = os.path.dirname(exe)
                if os.path.isdir(cand_app_dir) and cand_app_dir not in gpm_app_dirs:
                    gpm_app_dirs.append(cand_app_dir)
    except Exception:
        pass

    found = []
    seen = set()

    def _add_exe(path_str: str):
        full_p = os.path.normpath(path_str)
        low = full_p.lower()
        if low not in seen and os.path.isfile(full_p):
            seen.add(low)
            found.append(full_p)

    for app_dir in gpm_app_dirs:
        # 1. Thêm GPMLogin.exe & lmodule.exe ở thư mục gốc GPMLogin
        try:
            for fname in os.listdir(app_dir):
                if fname.lower() in launcher_target_names:
                    _add_exe(os.path.join(app_dir, fname))
        except Exception:
            pass

        # 2. Quét toàn bộ nhân trình duyệt bên trong gpm_browser
        browser_root = os.path.join(app_dir, "gpm_browser")
        if os.path.isdir(browser_root):
            for cur_root, _, files in os.walk(browser_root):
                for fname in files:
                    if fname.lower() in browser_target_names:
                        _add_exe(os.path.join(cur_root, fname))

    return found


def get_direct_http_helper_path() -> str:
    """
    Đường dẫn helper curl.exe RIÊNG của AutoTT (copy từ System32 sang temp/autott_curl_helper.exe).
    Dùng bản copy riêng để chỉ helper này đi qua ExpressVPN Split Tunnel, KHÔNG đưa curl.exe hệ thống
    vào danh sách VPN (tránh làm curl ngoài đời bị chặn khi VPN đang tắt).
    """
    if os.name != "nt":
        return shutil.which("curl") or ""
    try:
        try:
            from config.settings import TEMP_DIR
            helper_dir = str(TEMP_DIR)
        except Exception:
            helper_dir = os.path.join(os.environ.get("TEMP", "."), "AutoTT")
        helper = os.path.join(helper_dir, "autott_curl_helper.exe")
        try:
            if os.path.isfile(helper) and os.path.getsize(helper) > 100000:
                return os.path.abspath(helper)
        except Exception:
            pass
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        src = os.path.join(sys_root, "System32", "curl.exe")
        if not os.path.isfile(src):
            return ""
        os.makedirs(helper_dir, exist_ok=True)
        tmp_dst = helper + ".tmp"
        shutil.copyfile(src, tmp_dst)
        os.replace(tmp_dst, helper)
        return os.path.abspath(helper)
    except Exception:
        return ""


def scan_vpn_only_apps() -> list[str]:
    """
    Toàn bộ app phải đi qua VPN khi ExpressVPN bật Split Tunnel include-only:
    - GPMLogin.exe + lmodule.exe + mọi nhân Chrome/Firefox trong gpm_browser.
    - Helper curl.exe riêng (temp/autott_curl_helper.exe) cho quét ẩn Followers/View 30D trực tiếp bằng cookie DB.
    """
    apps = list(scan_gpm_vpn_only_apps())
    helper = get_direct_http_helper_path()
    if helper:
        norm = {os.path.normpath(p).lower() for p in apps}
        if os.path.normpath(helper).lower() not in norm:
            apps.append(helper)
    return apps


def ensure_direct_http_split_helper_ready(log_func=None) -> bool:
    """
    Đảm bảo curl.exe nằm trong danh sách app đi qua VPN (Split Tunnel include-only).
    Trả về False nếu không xác nhận được an toàn -> caller TUYỆT ĐỐI không gửi cookie nick ngoại
    qua curl vì sẽ lộ IP mạng nhà.
    """
    if os.name != "nt":
        return bool(get_direct_http_helper_path())
    helper = get_direct_http_helper_path()
    if not helper:
        return False
    evpn_settings_path = EXPRESSVPN_SETTINGS_PATH
    if not os.path.isfile(evpn_settings_path):
        return False
    try:
        with open(evpn_settings_path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        include_only = bool(data.get("splitTunnelEnabled")) and data.get("defaultRoute") is False
        if not include_only:
            # Không phải chế độ chỉ định app: khi VPN Connected toàn bộ traffic (kể cả curl) đi VPN.
            return True
        enabled, vpn_only = get_expressvpn_split_app_status()
        target = os.path.normpath(helper).lower()
        if enabled and target in vpn_only:
            return True
        if is_running_as_admin() or has_expressvpn_split_control_permission():
            set_expressvpn_split_mode(True, log_func=log_func)
            enabled, vpn_only = get_expressvpn_split_app_status()
            return bool(enabled and target in vpn_only)
        return False
    except Exception:
        return False


def scan_personal_pc_apps() -> list[str]:
    """Alias giữ tương thích ngược: trả về danh sách app GPM/Tool cần đi qua VPN."""
    return scan_gpm_vpn_only_apps()


def get_expressvpn_split_app_status() -> tuple[bool, set[str]]:
    """Đọc trạng thái Split Tunnel chế độ VPN-only (include + defaultRoute=False) từ ExpressVPN settings.json."""
    evpn_settings_path = r"C:\Program Files\ExpressVPN\data\settings.json"
    if os.name != "nt" or not os.path.isfile(evpn_settings_path):
        return True, set()
    try:
        with open(evpn_settings_path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        enabled = bool(data.get("splitTunnelEnabled")) and (data.get("defaultRoute") is False)
        vpn_only = set()
        for r in data.get("splitTunnelRules") or []:
            if isinstance(r, dict) and str(r.get("mode", "")).lower() == "include":
                p = str(r.get("path") or "").strip().strip('"')
                if p:
                    vpn_only.add(os.path.normpath(p).lower())
        return enabled, vpn_only
    except Exception:
        return False, set()


def get_missing_personal_bypass_apps() -> tuple[bool, list[str]]:
    """Trả về (vpn_only_mode_ready, danh_sách_GPM_app_chưa_vào_VPN_only)."""
    evpn_settings_path = r"C:\Program Files\ExpressVPN\data\settings.json"
    if os.name != "nt" or not os.path.isfile(evpn_settings_path):
        return True, []
    enabled, vpn_only = get_expressvpn_split_app_status()
    gpm_apps = scan_vpn_only_apps()
    missing = [p for p in gpm_apps if os.path.normpath(p).lower() not in vpn_only]
    return enabled, missing


def apply_personal_app_bypasses_cli() -> tuple[bool, list[str]]:
    """Giữ tương thích: chế độ VPN-only yêu cầu quyền Admin để ghi settings.json & restart ExpressVpnService."""
    enabled, missing = get_missing_personal_bypass_apps()
    return (enabled and len(missing) == 0), missing


def is_running_as_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _is_split_tunnel_setup_marked_done() -> bool:
    if os.name != "nt":
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MercedesShortDeno", 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, "SplitTunnelFullDone")
            return int(val) == 1
    except Exception:
        return False


def _mark_split_tunnel_setup_done():
    if os.name != "nt":
        return
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\MercedesShortDeno") as k:
            winreg.SetValueEx(k, "SplitTunnelFullDone", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass


_WATCHDOG_STARTED = False


def start_vpn_only_exit_watchdog():
    """Đã tắt cơ chế tự tắt Split Tunneling khi thoát Tool: luôn giữ nguyên Split ON để bảo vệ GPM Chrome."""
    return


def has_expressvpn_split_control_permission() -> bool:
    """Kiểm tra xem user hiện tại đã có quyền ghi settings.json + Start/Stop ExpressVpnService (0 cần UAC) chưa."""
    if os.name != "nt":
        return True
    if is_running_as_admin():
        return True
    evpn_settings_path = r"C:\Program Files\ExpressVPN\data\settings.json"
    if not os.path.isfile(evpn_settings_path):
        return True
    try:
        with open(evpn_settings_path, "r+", encoding="utf-8"):
            pass
    except Exception:
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["sc.exe", "sdshow", "ExpressVpnService"],
            capture_output=True, text=True, timeout=5, creationflags=flags,
        )
        sddl = (res.stdout or "").strip()
        # Kiểm tra ACE của IU (Interactive User) hoặc BU (Users) đã có đủ RP (Start) và WP (Stop)
        for m in re.finditer(r"\(A;;([^;]*);;;(IU|BU)\)", sddl):
            rights = m.group(1)
            if "RP" in rights and "WP" in rights:
                return True
        return False
    except Exception:
        return False


def set_expressvpn_split_mode(enable_gpm_only: bool, log_func=None) -> bool:
    """
    Bật (True: chỉ GPM đi qua VPN) hoặc Tắt (False: trả mạng nhà bình thường) Split Tunneling
    trực tiếp bằng quyền User thường (0 cần UAC nếu đã cấp quyền 1 lần).
    """
    if os.name != "nt":
        return True
    evpn_settings_path = r"C:\Program Files\ExpressVPN\data\settings.json"
    if not os.path.isfile(evpn_settings_path):
        return False

    try:
        if enable_gpm_only:
            split_ok, missing = get_missing_personal_bypass_apps()
            if split_ok and not missing:
                return True
            apps_vpn_only = scan_vpn_only_apps()
            if not apps_vpn_only:
                return False
            new_rules = [{"linkTarget": "", "mode": "include", "path": p.replace("\\", "/").strip()} for p in apps_vpn_only if p.strip()]
        else:
            with open(evpn_settings_path, "r", encoding="utf-8", errors="replace") as f:
                cur_data = json.load(f)
            has_inc = any(
                isinstance(r, dict) and str(r.get("mode", "")).lower() == "include"
                for r in (cur_data.get("splitTunnelRules") or [])
            )
            if not (cur_data.get("splitTunnelEnabled") and (cur_data.get("defaultRoute") is False or has_inc)):
                return True
            new_rules = []

        if not (is_running_as_admin() or has_expressvpn_split_control_permission()):
            return False

        _enter_vpn_transition()
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Stop-Service -Name 'ExpressVpnService' -Force -ErrorAction SilentlyContinue"],
                capture_output=True, timeout=15, creationflags=flags,
            )
            time.sleep(0.8)

            with open(evpn_settings_path, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            if enable_gpm_only:
                data["splitTunnelEnabled"] = True
                data["defaultRoute"] = False
                data["splitTunnelRules"] = new_rules
            else:
                data["splitTunnelEnabled"] = False
                data["defaultRoute"] = True
                data["splitTunnelRules"] = []

            with open(evpn_settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)

            subprocess.run(
                ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Start-Service -Name 'ExpressVpnService' -ErrorAction SilentlyContinue"],
                capture_output=True, timeout=15, creationflags=flags,
            )
            time.sleep(1.5)
            if enable_gpm_only:
                start_vpn_only_exit_watchdog()
            return True
        finally:
            _exit_vpn_transition()
    except Exception as exc:
        if callable(log_func):
            try:
                log_func(f"⚠️ [SPLIT-TUNNEL] Lỗi đổi trạng thái Split ({enable_gpm_only}): {exc}")
            except Exception:
                pass
        return False


def ensure_gpm_vpn_only_on_startup():
    """Dọn card mạng ảo (Registry + Wintun nếu Admin) và kiểm tra 1 lần lúc mở Tool: nếu Split Tunneling đang tắt hoặc thiếu nhân GPM thì tự bật lại ngay."""
    if os.name != "nt":
        return
    try:
        if is_running_as_admin() and count_ghost_expressvpn_wintun_devices() >= 5:
            cleanup_ghost_expressvpn_wintun_devices(allow_uac=False)
        elif has_expressvpn_networklist_permission():
            clean_expressvpn_network_profiles()
    except Exception:
        pass
    try:
        split_ready, missing = get_missing_personal_bypass_apps()
        if (not split_ready or missing) and (is_running_as_admin() or has_expressvpn_split_control_permission()):
            set_expressvpn_split_mode(True)
    except Exception:
        pass


def restore_expressvpn_split_on_exit():
    """
    Chạy lúc tắt Tool: ngắt VPN và TẮT LUÔN ExpressVPN Split Tunnel (VPN-Only GPM),
    trả toàn bộ mạng máy tính về trạng thái bình thường. Lần mở Tool sau sẽ tự bật lại khi cần.
    """
    if os.name != "nt":
        return
    try:
        disconnect_vpn("ExpressVPN")
    except Exception:
        pass
    try:
        set_expressvpn_split_mode(False)
    except Exception:
        pass


def has_full_vpn_optimization() -> bool:
    """Kiểm tra thực tế xem máy đã cấp đủ quyền (NetworkList + ExpressVPN Split Control 0 cần UAC) chưa."""
    if not has_expressvpn_networklist_permission():
        return False
    return has_expressvpn_split_control_permission()


def has_expressvpn_networklist_permission() -> bool:
    """Kiểm tra nhanh (0.001s) xem máy đã cấp quyền tự động dọn nhánh NetworkList cho Tool chưa."""
    if os.name != "nt":
        return True
    try:
        import winreg
        access_rw = winreg.KEY_READ | winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY
        for sub in (
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles",
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Signatures\Unmanaged",
        ):
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0, access_rw):
                pass
        return True
    except Exception:
        return False


def grant_expressvpn_networklist_permission_uac() -> tuple[bool, str]:
    """Hiện bảng hỏi quyền UAC chuẩn của Windows (1 lần duy nhất) để cấp quyền dọn mạng & bật/tắt Split ExpressVPN không cần UAC."""
    if os.name != "nt":
        return True, "OK"

    reg_ok = has_expressvpn_networklist_permission()
    split_perm_ok = has_expressvpn_split_control_permission()
    if reg_ok and split_perm_ok:
        clean_expressvpn_network_profiles()
        _mark_split_tunnel_setup_done()
        return True, "Đã có sẵn toàn bộ quyền tối ưu mạng & tự bật/tắt Split ExpressVPN (0 cần UAC)."

    import tempfile, ctypes
    from ctypes import wintypes as wt

    evpn_data_dir = r"C:\Program Files\ExpressVPN\data"
    evpn_settings_path = r"C:\Program Files\ExpressVPN\data\settings.json"
    split_ps_lines = f"""
try {{
    # 1. Cap quyen ghi ke thua (OI)(CI)M tren thu muc ExpressVPN\\data va settings.json (chong mat quyen khi ExpressVPN v14 ghi de file moi)
    if (Test-Path '{evpn_data_dir}') {{
        & icacls.exe '{evpn_data_dir}' /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null
    }}
    if (Test-Path '{evpn_settings_path}') {{
        & icacls.exe '{evpn_settings_path}' /grant '*S-1-5-32-545:(M)' | Out-Null
    }}
    # 2. Cap quyen Start/Stop (RPWP) cho Interactive User (IU) tren ExpressVpnService
    $curSddl = (& sc.exe sdshow ExpressVpnService | Out-String).Trim()
    if ($curSddl -and $curSddl -match 'D:') {{
        if ($curSddl -notmatch '\\(A;;[^;]*RP[^;]*WP[^;]*;;;IU\\)') {{
            if ($curSddl -match '\\(A;;([^;]*);;;IU\\)') {{
                $oldRights = $Matches[1]
                $newRights = $oldRights
                if ($newRights -notmatch 'RP') {{ $newRights += 'RP' }}
                if ($newRights -notmatch 'WP') {{ $newRights += 'WP' }}
                $newSddl = $curSddl -replace '\\(A;;[^;]*;;;IU\\)', "(A;;$newRights;;;IU)"
            }} else {{
                $newSddl = $curSddl -replace 'D:', 'D:(A;;CCLCSWRPWPLOCRRC;;;IU)'
            }}
            & sc.exe sdset ExpressVpnService $newSddl | Out-Null
        }}
    }}
}} catch {{}}
"""

    ps_script = r"""$ErrorActionPreference = 'Continue'
$sid = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-545')
$rule = New-Object System.Security.AccessControl.RegistryAccessRule(
    $sid,
    [System.Security.AccessControl.RegistryRights]::FullControl,
    [System.Security.AccessControl.InheritanceFlags]::ContainerInherit,
    [System.Security.AccessControl.PropagationFlags]::None,
    [System.Security.AccessControl.AccessControlType]::Allow
)

$targets = @(
    'SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles',
    'SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Signatures\Unmanaged'
)

foreach ($sub in $targets) {
    try {
        $regKey = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($sub, $true)
        if ($regKey) {
            $acl = $regKey.GetAccessControl()
            $acl.SetAccessRule($rule)
            $regKey.SetAccessControl($acl)
            foreach ($childName in $regKey.GetSubKeyNames()) {
                try {
                    $ck = $regKey.OpenSubKey($childName, $true)
                    if ($ck) {
                        $cAcl = $ck.GetAccessControl()
                        $cAcl.SetAccessRule($rule)
                        $ck.SetAccessControl($cAcl)
                        $ck.Close()
                    }
                } catch {}
            }
            $regKey.Close()
        }
    } catch {}
}

# Don sach toan bo cau hinh ExpressVPN rac ton dong tren may nguoi dung moi
foreach ($k in @(Get-ChildItem -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles' -ErrorAction SilentlyContinue)) {
    try {
        $prop = Get-ItemProperty -LiteralPath $k.PSPath -ErrorAction SilentlyContinue
        if ([string]$prop.ProfileName -like 'ExpressVPN*' -or [string]$prop.Description -like 'ExpressVPN*' -or [string]$prop.ProfileName -eq 'Identifying...') {
            Remove-Item -LiteralPath $k.PSPath -Recurse -Force -ErrorAction SilentlyContinue
        }
    } catch {}
}
foreach ($s in @(Get-ChildItem -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Signatures\Unmanaged' -ErrorAction SilentlyContinue)) {
    try {
        $sprop = Get-ItemProperty -LiteralPath $s.PSPath -ErrorAction SilentlyContinue
        if ([string]$sprop.FirstNetwork -like 'ExpressVPN*' -or [string]$sprop.Description -like 'ExpressVPN*' -or [string]$sprop.FirstNetwork -eq 'Identifying...') {
            Remove-Item -LiteralPath $s.PSPath -Recurse -Force -ErrorAction SilentlyContinue
        }
    } catch {}
}
Restart-Service -Name 'netprofm' -Force -ErrorAction SilentlyContinue
""" + split_ps_lines
    tmp_ps1 = os.path.join(tempfile.gettempdir(), f"mercedes_nla_setup_{os.getpid()}.ps1")
    try:
        with open(tmp_ps1, "w", encoding="utf-8-sig") as f:
            f.write(ps_script)

        class SHELLEXECUTEINFOW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD),
                ("fMask", wt.ULONG),
                ("hwnd", wt.HWND),
                ("lpVerb", wt.LPCWSTR),
                ("lpFile", wt.LPCWSTR),
                ("lpParameters", wt.LPCWSTR),
                ("lpDirectory", wt.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wt.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", wt.LPCWSTR),
                ("hkeyClass", wt.HKEY),
                ("dwHotKey", wt.DWORD),
                ("hIconOrMonitor", wt.HANDLE),
                ("hProcess", wt.HANDLE),
            ]

        if is_running_as_admin():
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", tmp_ps1],
                capture_output=True, timeout=90, creationflags=flags
            )
        else:
            sei = SHELLEXECUTEINFOW()
            sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
            sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
            sei.lpVerb = "runas"
            sei.lpFile = "powershell.exe"
            sei.lpParameters = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{tmp_ps1}"'
            sei.nShow = 0  # SW_HIDE (không hiện cửa sổ CMD đen, chỉ hiện bảng Yes/No UAC chuẩn của Windows)

            ok = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
            if not ok:
                return False, "Bạn đã từ chối bảng cấp quyền UAC hoặc hệ thống chặn yêu cầu."

            if sei.hProcess:
                ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 90000)
                ctypes.windll.kernel32.CloseHandle(sei.hProcess)

        if has_expressvpn_networklist_permission():
            clean_expressvpn_network_profiles()
            if has_expressvpn_split_control_permission():
                _mark_split_tunnel_setup_done()
                return True, (
                    "Đã cấp quyền 1 lần thành công!\n"
                    "• Mở Tool: tự kiểm tra 1 lần và bật Split ON nếu đang tắt.\n"
                    "• Khi dừng/thoát Tool: giữ nguyên Split ON (GPM Chrome không có mạng nếu chưa bật VPN)."
                )
            return True, "Đã cấp quyền dọn mạng ảo thành công (nhưng chưa nhận diện đủ quyền Split ExpressVPN)."
        return False, "Chưa nhận diện đủ quyền trên Registry. Vui lòng thử lại."
    except Exception as e:
        return False, str(e)
    finally:
        try:
            if os.path.exists(tmp_ps1):
                os.remove(tmp_ps1)
        except Exception:
            pass


def clean_expressvpn_network_profiles(log_func=None):
    """Tự động xóa cấu hình mạng ảo ExpressVPN vừa sinh ra trong Windows Registry (chống nghẽn NlaSvc 90s)."""
    if os.name != "nt":
        return 0
    try:
        import winreg
        access_rw = winreg.KEY_READ | winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY
        access_r = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        deleted_profiles = 0

        # 1. Xóa trong NetworkList\Profiles
        prof_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, prof_path, 0, access_rw) as pk:
            n_sub = winreg.QueryInfoKey(pk)[0]
            sub_names = [winreg.EnumKey(pk, i) for i in range(n_sub)]
            for sname in sub_names:
                is_evpn = False
                try:
                    with winreg.OpenKey(pk, sname, 0, access_r) as sk:
                        pname = ""
                        pdesc = ""
                        try:
                            pname = str(winreg.QueryValueEx(sk, "ProfileName")[0] or "")
                        except OSError:
                            pass
                        try:
                            pdesc = str(winreg.QueryValueEx(sk, "Description")[0] or "")
                        except OSError:
                            pass
                        if pname.startswith("ExpressVPN") or pdesc.startswith("ExpressVPN"):
                            is_evpn = True
                except OSError:
                    pass
                if is_evpn:
                    try:
                        winreg.DeleteKeyEx(pk, sname, winreg.KEY_WOW64_64KEY, 0)
                        deleted_profiles += 1
                    except OSError:
                        pass

        # 2. Xóa chữ ký tương ứng trong NetworkList\Signatures\Unmanaged
        sig_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Signatures\Unmanaged"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sig_path, 0, access_rw) as uk:
            n_sig = winreg.QueryInfoKey(uk)[0]
            sig_names = [winreg.EnumKey(uk, i) for i in range(n_sig)]
            for sname in sig_names:
                is_evpn_sig = False
                try:
                    with winreg.OpenKey(uk, sname, 0, access_r) as sk:
                        fnet = ""
                        sdesc = ""
                        try:
                            fnet = str(winreg.QueryValueEx(sk, "FirstNetwork")[0] or "")
                        except OSError:
                            pass
                        try:
                            sdesc = str(winreg.QueryValueEx(sk, "Description")[0] or "")
                        except OSError:
                            pass
                        if fnet.startswith("ExpressVPN") or sdesc.startswith("ExpressVPN"):
                            is_evpn_sig = True
                except OSError:
                    pass
                if is_evpn_sig:
                    try:
                        winreg.DeleteKeyEx(uk, sname, winreg.KEY_WOW64_64KEY, 0)
                    except OSError:
                        pass

        if deleted_profiles > 0 and log_func:
            log_func(f"🧹 [NLA CLEAN] Đã tự động xóa {deleted_profiles} cấu hình mạng ảo ExpressVPN vừa dùng.")
        return deleted_profiles
    except Exception:
        return 0


def count_ghost_expressvpn_wintun_devices() -> int:
    """Đếm số card mạng ảo SWD\\ExpressVPNWintun bị rò rỉ/tồn đọng trong Windows Device Manager."""
    if os.name != "nt":
        return 0
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["pnputil", "/enum-devices", "/class", "Net"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, creationflags=flags,
        )
        return len(re.findall(r"SWD\\ExpressVPNWintun\\[^\r\n]+", res.stdout or "", re.IGNORECASE))
    except Exception:
        return 0


def cleanup_ghost_expressvpn_wintun_devices(allow_uac: bool = True, log_func=None) -> tuple[bool, str]:
    """
    Dọn sạch toàn bộ card mạng ảo SWD\\ExpressVPNWintun bị rò rỉ trong Windows Device Manager
    + dọn NetworkList + khởi động lại ExpressVpnService (chữa dứt điểm lỗi ExpressVPN xoay Connecting không cần reset máy).
    """
    if os.name != "nt":
        return True, "OK"

    before_cnt = count_ghost_expressvpn_wintun_devices()
    if not is_running_as_admin() and not allow_uac:
        return False, f"Phát hiện {before_cnt} card ảo ExpressVPNWintun bị kẹt (cần quyền Admin/UAC để dọn)."

    import ctypes
    import tempfile
    from ctypes import wintypes as wt

    ps_script = r"""$ErrorActionPreference = 'SilentlyContinue'
$cli = 'C:\Program Files\ExpressVPN\expressvpnctl.exe'
if (Test-Path $cli) { & $cli disconnect | Out-Null }
Stop-Service -Name 'ExpressVpnService' -Force
Start-Sleep -Seconds 1
Get-Process -Name 'lightway*' | Stop-Process -Force

# Xoa toan bo card ao SWD\ExpressVPNWintun ton dong trong Device Manager
$out = (& pnputil /enum-devices /class Net | Out-String)
$matches = [regex]::Matches($out, 'SWD\\ExpressVPNWintun\\[^\r\n]+', 'IgnoreCase')
foreach ($m in $matches) {
    $instId = $m.Value.Trim()
    if ($instId) {
        & pnputil /remove-device "$instId" | Out-Null
    }
}

# Don sach NetworkList Profiles & Signatures cua ExpressVPN
foreach ($k in @(Get-ChildItem -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles')) {
    $prop = Get-ItemProperty -LiteralPath $k.PSPath
    if ([string]$prop.ProfileName -like 'ExpressVPN*' -or [string]$prop.Description -like 'ExpressVPN*' -or [string]$prop.ProfileName -eq 'Identifying...') {
        Remove-Item -LiteralPath $k.PSPath -Recurse -Force
    }
}
foreach ($s in @(Get-ChildItem -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Signatures\Unmanaged')) {
    $sprop = Get-ItemProperty -LiteralPath $s.PSPath
    if ([string]$sprop.FirstNetwork -like 'ExpressVPN*' -or [string]$sprop.Description -like 'ExpressVPN*' -or [string]$sprop.FirstNetwork -eq 'Identifying...') {
        Remove-Item -LiteralPath $s.PSPath -Recurse -Force
    }
}
Restart-Service -Name 'netprofm' -Force
Start-Sleep -Seconds 1
Start-Service -Name 'ExpressVpnService'
Start-Sleep -Seconds 3
"""
    tmp_ps1 = os.path.join(tempfile.gettempdir(), f"mercedes_wintun_clean_{os.getpid()}.ps1")
    try:
        with open(tmp_ps1, "w", encoding="utf-8-sig") as f:
            f.write(ps_script)

        if is_running_as_admin():
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", tmp_ps1],
                capture_output=True, timeout=90, creationflags=flags,
            )
        else:
            class SHELLEXECUTEINFOW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wt.DWORD),
                    ("fMask", wt.ULONG),
                    ("hwnd", wt.HWND),
                    ("lpVerb", wt.LPCWSTR),
                    ("lpFile", wt.LPCWSTR),
                    ("lpParameters", wt.LPCWSTR),
                    ("lpDirectory", wt.LPCWSTR),
                    ("nShow", ctypes.c_int),
                    ("hInstApp", wt.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wt.LPCWSTR),
                    ("hkeyClass", wt.HKEY),
                    ("dwHotKey", wt.DWORD),
                    ("hIconOrMonitor", wt.HANDLE),
                    ("hProcess", wt.HANDLE),
                ]

            sei = SHELLEXECUTEINFOW()
            sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
            sei.fMask = 0x00000040
            sei.lpVerb = "runas"
            sei.lpFile = "powershell.exe"
            sei.lpParameters = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{tmp_ps1}"'
            sei.nShow = 0
            if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
                return False, "Bạn đã hủy bảng cấp quyền UAC."
            if sei.hProcess:
                ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 90000)
                ctypes.windll.kernel32.CloseHandle(sei.hProcess)

        after_cnt = count_ghost_expressvpn_wintun_devices()
        removed = max(0, before_cnt - after_cnt)
        msg = (
            f"✅ Đã dọn sạch {removed} card ảo ExpressVPNWintun (còn {after_cnt}) "
            f"& khởi động lại ExpressVpnService thành công! Không cần reset máy tính."
        )
        if callable(log_func):
            log_func(msg)
        return True, msg
    except Exception as exc:
        return False, f"Lỗi khi dọn card ảo ExpressVPNWintun: {exc}"
    finally:
        try:
            if os.path.exists(tmp_ps1):
                os.remove(tmp_ps1)
        except Exception:
            pass


_VPN_DISCONNECT_WINTUN_COUNTER = 0


def quick_prune_ghost_wintun_if_admin(min_threshold: int = 10, log_func=None) -> int:
    """Dọn nhanh các card ảo SWD\\ExpressVPNWintun đang ngắt kết nối (0 cần restart service, chỉ chạy khi có Admin)."""
    if os.name != "nt" or not is_running_as_admin():
        return 0
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["pnputil", "/enum-devices", "/class", "Net", "/disconnected"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, creationflags=flags,
        )
        ids = [m.strip() for m in re.findall(r"SWD\\ExpressVPNWintun\\[^\r\n]+", res.stdout or "", re.IGNORECASE) if m.strip()]
        if len(ids) < min_threshold:
            return 0
        removed = 0
        for inst_id in ids:
            r2 = subprocess.run(
                ["pnputil", "/remove-device", inst_id],
                capture_output=True, text=True, timeout=6, creationflags=flags,
            )
            if r2.returncode == 0:
                removed += 1
        if removed > 0 and callable(log_func):
            log_func(f"🧹 [WINTUN CLEAN] Đã tự dọn sạch {removed} card ảo ExpressVPNWintun tồn đọng (chống kẹt xoay VPN).")
        return removed
    except Exception:
        return 0


def disconnect_vpn(vpn_choice="ExpressVPN", log_signal=None, thread_id=1):

    """

    Ngắt kết nối VPN/Proxy sau khi hoàn tất tác vụ:

    - Nếu là Proxy Farm: Tắt sing-box của port tương ứng (2900x), giữ nguyên mạng máy tính.

    - Nếu là CLI cũ: Gọi expressvpnctl disconnect.

    """

    def write_log(txt):
        try:
            from core.crash_logger import trace_log
            trace_log("VPN", str(txt))
        except Exception:
            pass
        if log_signal:

            if hasattr(log_signal, "emit"): log_signal.emit(txt)

            else: log_signal(txt)

        else: print(txt)


    choice_str = str(vpn_choice or "").strip()

    choice_lower = choice_str.lower()


    if not choice_str or "không dùng" in choice_lower or "none" in choice_lower or "bỏ qua" in choice_lower:

        stop_all_proxies()

        return True


    # Ngắt cổng Proxy Farm

    if "hma" in choice_lower or ("express" in choice_lower and "cli" not in choice_lower and ("proxy" in choice_lower or "farm" in choice_lower or "đa luồng" in choice_lower)):

        if proxy_farm_manager:

            port = 29000 + int(thread_id)

            write_log(f"🔌 [PROXY FARM] Đang giải phóng cổng proxy {port}...")

            proxy_farm_manager.stop_proxy_port(port, log_func=write_log)

            return True

        return True


    # Ngắt CLI cũ

    _enter_vpn_transition()
    try:

        write_log("🔌 [VPN] Đang ngắt kết nối ExpressVPN CLI...")

        cmd_path = r'cd /d "C:\Program Files\ExpressVPN" && .\expressvpnctl'

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        subprocess.run(f'{cmd_path} disconnect', shell=True, capture_output=True, timeout=10, creationflags=flags)


        is_disconnected = False
        for _ in range(8):
            res = subprocess.run(f'{cmd_path} get connectionstate', shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, creationflags=flags)
            st = res.stdout.strip().lower()
            if "not connected" in st or "disconnected" in st or "unable to connect" in st or not st:
                is_disconnected = True
                break
            time.sleep(0.25)


        if is_disconnected:

            write_log("✅ [VPN] Xác nhận ExpressVPN đã ngắt kết nối hoàn toàn.")

        else:

            write_log("⚠️ [VPN] ExpressVPN đang ngắt mạng, gửi thêm một lệnh cưỡng chế...")

            subprocess.run(f'{cmd_path} disconnect', shell=True, capture_output=True, timeout=5, creationflags=flags)

        

        # Tự động dọn sạch cấu hình mạng ảo ExpressVPN vừa dùng trong Registry (tránh tích tụ gây treo NlaSvc 90s)
        clean_expressvpn_network_profiles(log_func=write_log)
        global _VPN_DISCONNECT_WINTUN_COUNTER
        _VPN_DISCONNECT_WINTUN_COUNTER += 1
        if _VPN_DISCONNECT_WINTUN_COUNTER % 8 == 0:
            quick_prune_ghost_wintun_if_admin(min_threshold=8, log_func=write_log)
        _wait_for_network_route(max_wait=6.0)
        capture_real_vn_public_ip(timeout=2.0)

        # Đảm bảo sing-box không chạy ngầm khi đang dùng ExpressVPN CLI

        stop_all_proxies()

        return True

    except Exception as exc:

        write_log(f"⚠️ [VPN] Lỗi ngắt kết nối ExpressVPN: {exc}")

        stop_all_proxies()

        return False
    finally:
        _exit_vpn_transition()


def verify_chrome_vpn_ip(driver, ma_note: str = "", write_log=None) -> bool:
    """
    IP GUARD: Kiểm tra trực tiếp IP thực tế bên trong trình duyệt Chrome GPM trước khi vào TikTok Studio.
    - Nếu Note thuộc VN (bắt đầu bằng 'VN'): cho qua.
    - Nếu Note nước ngoài: bắt buộc IP thực tế trong Chrome phải khác IP VN gốc và country != 'VN'.
    """
    if not driver:
        return False

    effective_note = str(ma_note or get_ip_guard_note() or "").strip()
    note_up = effective_note.upper()
    if note_up == "VN" or note_up.startswith("VN-") or note_up.startswith("VN_"):
        if write_log:
            write_log(f"ℹ️ [IP GUARD] Note '{effective_note}' là kênh VN — không cần VPN nước ngoài.")
        return True

    def _log(msg: str):
        try:
            from core.crash_logger import trace_log
            trace_log("IP_GUARD", str(msg))
        except Exception:
            pass
        if write_log:
            write_log(msg)

    _log("🛡️ [IP GUARD] Đang kiểm tra IP VPN thực tế trong Chrome GPM trước khi vào TikTok...")

    temp_handle = None
    orig_handle = None
    try:
        try:
            orig_handle = driver.current_window_handle
        except Exception:
            orig_handle = None

        # Nếu đang đứng ở tab background của extension thì mở tab sạch để kiểm tra
        need_new_tab = False
        try:
            cur_url = (driver.current_url or "").lower()
            if cur_url.startswith("chrome-extension://") or cur_url.startswith("chrome://"):
                need_new_tab = True
        except Exception:
            need_new_tab = True

        if need_new_tab:
            try:
                driver.switch_to.new_window("tab")
                temp_handle = driver.current_window_handle
            except Exception:
                try:
                    driver.execute_script("window.open('about:blank', '_blank');")
                    temp_handle = driver.window_handles[-1]
                    driver.switch_to.window(temp_handle)
                except Exception:
                    pass

        try:
            driver.set_page_load_timeout(15)
        except Exception:
            pass

        ip_val = ""
        country_val = ""

        check_endpoints = (
            ("https://ipinfo.io/json", "ip", "country"),
            ("http://ip-api.com/json", "query", "countryCode"),
            ("https://api.ipify.org?format=json", "ip", ""),
        )
        for url, ip_key, country_key in check_endpoints:
            try:
                driver.get(url)
                raw = driver.execute_script(
                    "return document.body ? document.body.innerText.trim() : '';"
                ) or ""
                if "{" in raw and "}" in raw:
                    raw = raw[raw.find("{"):raw.rfind("}") + 1]
                    data = json.loads(raw)
                    cand_ip = str(data.get(ip_key) or "").strip()
                    cand_country = str(data.get(country_key) or "").strip().upper() if country_key else ""
                    if cand_ip:
                        ip_val = cand_ip
                        country_val = cand_country
                        break
            except Exception:
                continue

        if not ip_val:
            _log("🚨 [IP GUARD CHẶN ĐỨNG] Không thể xác thực IP VPN bên trong Chrome GPM! Hủy vào TikTok để bảo vệ kênh.")
            try:
                driver.get("about:blank")
            except Exception:
                pass
            return False

        is_vn_country = (country_val == "VN")
        is_vn_ip = bool(REAL_VN_PUBLIC_IP and ip_val == REAL_VN_PUBLIC_IP)
        if is_vn_country or is_vn_ip:
            _log(
                f"🚨 [IP GUARD CHẶN ĐỨNG] Chrome GPM đang lộ IP Việt Nam ({ip_val}, {country_val or 'VN'}) "
                f"trong khi Note '{effective_note or 'N/A'}' yêu cầu VPN nước ngoài! Hủy vào TikTok để bảo vệ kênh."
            )
            try:
                driver.get("about:blank")
            except Exception:
                pass
            return False

        _log(f"🛡️ [IP GUARD OK] Chrome GPM đã xác thực IP VPN: {ip_val} ({country_val or 'FOREIGN'}) — An toàn vào TikTok Studio.")
        return True
    except Exception as e:
        _log(f"🚨 [IP GUARD CHẶN ĐỨNG] Lỗi kiểm tra IP Chrome GPM ({str(e).splitlines()[0]}). Hủy vào TikTok.")
        return False
    finally:
        if temp_handle:
            try:
                driver.close()
                if orig_handle and orig_handle in driver.window_handles:
                    driver.switch_to.window(orig_handle)
                elif driver.window_handles:
                    driver.switch_to.window(driver.window_handles[-1])
            except Exception:
                pass


def stop_all_proxies():

    """Tắt toàn bộ proxy farm khi thoát chương trình hoặc khi không dùng HMA."""

    if proxy_farm_manager and hasattr(proxy_farm_manager, "stop_all_proxies"):

        try:

            proxy_farm_manager.stop_all_proxies()

        except Exception:

            pass


