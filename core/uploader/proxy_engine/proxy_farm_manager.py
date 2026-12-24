"""
Proxy Farm Manager - Lõi quản lý Proxy Userspace Đa Luồng cho Tool v32_pro.
Hỗ trợ:
- HMA VPN (Tự động đọc token Windows qua %ProgramData%\\ProxyFarm\\hma\\auth)
- ExpressVPN (OpenVPN)
- Quản lý vòng đời tiến trình sing-box.exe cho từng cổng (29001 -> 2900N)
- Kill-Switch chống leak IP thật
"""

import os
import sys
import json
import time
import socket
import random
import subprocess
import threading
import urllib.request
from pathlib import Path

def _find_engine_dir() -> Path:
    candidates = [
        Path(__file__).resolve().parent,
        Path(sys.executable).parent / "app" / "proxy_engine" if getattr(sys, "frozen", False) else None,
        Path(sys.executable).parent / "proxy_engine" if getattr(sys, "frozen", False) else None,
        Path.cwd() / "proxy_engine",
        Path.cwd() / "app" / "proxy_engine",
    ]
    for c in candidates:
        if c and (c / "bin" / "sing-box.exe").exists():
            return c
    return Path(__file__).resolve().parent

HERE = _find_engine_dir()
BIN_DIR = HERE / "bin"
CA_DIR = HERE / "ca"
CATALOG_DIR = HERE / "catalogs"
SINGBOX_EXE = BIN_DIR / "sing-box.exe"

HMA_AUTH_PATH = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "ProxyFarm" / "hma" / "auth"
CONFIG_FILE = HERE.parent / "system_data" / "proxy_config.json"

ACTIVE_PROXIES = {}  # port -> dict(process, country, server_ip, provider, started_at)
LAST_USED_IPS = {}  # country_code -> last used server_ip
LOCK = threading.Lock()

# Bảng quy đổi mã Note/quốc gia thông dụng sang ISO-3166 của server HMA / ExpressVPN
COUNTRY_ALIASES = {
    "BL": "PL",  # Ba Lan
    "UK": "GB",  # Vương quốc Anh
    "IR": "AE",  # Ả Rập / UAE
    "RU": "BY",  # Belarus
}

_SLUG_TO_ISO_CACHE = None

def get_slug_to_iso_map() -> dict[str, str]:
    """Tự động xây dựng từ điển ánh xạ từ tên/slug địa phương sang mã ISO 2 chữ cái."""
    global _SLUG_TO_ISO_CACHE
    if _SLUG_TO_ISO_CACHE is not None:
        return _SLUG_TO_ISO_CACHE

    mapping = {
        "usa": "US", "uk": "GB", "united-kingdom": "GB", "russia": "RU",
        "vietnam": "VN", "poland": "PL", "germany": "DE", "france": "FR",
        "spain": "ES", "italy": "IT", "netherlands": "NL", "japan": "JP",
        "singapore": "SG", "australia": "AU", "canada": "CA", "mexico": "MX",
        "indonesia": "ID", "pakistan": "PK", "bangladesh": "BD",
        "saudi-arabia": "SA", "united-arab-emirates": "AE", "uae": "AE",
        "hong-kong": "HK", "taiwan": "TW", "brazil": "BR", "belarus": "BY",
        "south-korea": "KR", "korea": "KR", "philippines": "PH", "thailand": "TH",
        "malaysia": "MY", "turkey": "TR", "india": "IN", "egypt": "EG",
        "south-africa": "ZA", "switzerland": "CH", "sweden": "SE", "norway": "NO",
        "finland": "FI", "denmark": "DK", "ireland": "IE", "austria": "AT",
        "belgium": "BE", "portugal": "PT", "romania": "RO", "argentina": "AR",
        "chile": "CL", "colombia": "CO", "peru": "PE", "israel": "IL",
        "ukraine": "UA", "hungary": "HU", "greece": "GR", "czech-republic": "CZ",
        "new-zealand": "NZ", "sri-lanka": "LK", "costa-rica": "CR"
    }

    # Bổ sung từ HMA catalog
    hma_cat = CATALOG_DIR / "hma-ovpn-seed.json"
    if hma_cat.exists():
        try:
            with open(hma_cat, "r", encoding="utf-8") as f:
                data = json.load(f)
            for loc in data.get("locations", []):
                cc = loc.get("country")
                name = str(loc.get("countryName", "")).lower().strip()
                if cc and name:
                    import re
                    clean_slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
                    mapping.setdefault(clean_slug, cc)
        except Exception:
            pass

    # Bổ sung từ ExpressVPN catalog
    exp_cat = CATALOG_DIR / "expressvpn-servers.json"
    if exp_cat.exists():
        try:
            with open(exp_cat, "r", encoding="utf-8") as f:
                data = json.load(f)
            for s in data.get("servers", []):
                cc = s.get("country")
                name = str(s.get("countryName", "")).lower().strip()
                if cc and name:
                    import re
                    clean_slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
                    mapping.setdefault(clean_slug, cc)
        except Exception:
            pass

    _SLUG_TO_ISO_CACHE = mapping
    return mapping


def resolve_slug_to_iso(slug_or_code: str) -> str:
    """
    Quy đổi linh hoạt từ slug (ví dụ 'united-arab-emirates', 'pakistan', 'poland', 'usa-san-francisco')
    hoặc mã viết tắt sang mã ISO-3166 (AE, PK, PL, US, SA...) cho HMA và ExpressVPN.
    """
    raw = str(slug_or_code or "").strip()
    if not raw:
        return "VN"

    # Nếu đã là mã ISO 2 ký tự (ví dụ US, PL, AE, SA, PK...)
    if len(raw) == 2 and raw.isalpha():
        upper_code = raw.upper()
        return COUNTRY_ALIASES.get(upper_code, upper_code)

    slug = raw.lower().strip()
    iso_map = get_slug_to_iso_map()

    # 1. Khớp chính xác toàn bộ chuỗi
    if slug in iso_map:
        return iso_map[slug]

    # 2. Khớp các nước ghép từ dài nhất (ví dụ united-arab-emirates-2 -> AE, hong-kong-1 -> HK)
    multiwords = [
        "united-arab-emirates", "saudi-arabia", "south-korea", "czech-republic",
        "hong-kong", "new-zealand", "south-africa", "sri-lanka", "costa-rica",
        "dominican-republic", "puerto-rico", "isle-of-man", "bosnia-and-herzegovina",
        "north-macedonia", "cayman-islands", "trinidad-and-tobago", "united-kingdom"
    ]
    for multi in sorted(multiwords, key=len, reverse=True):
        if slug == multi or slug.startswith(multi + "-"):
            return iso_map.get(multi, "US")

    # 3. Khớp theo token đầu tiên (ví dụ: usa-los-angeles-1 -> usa -> US, france-paris -> FR)
    first_token = slug.split("-")[0]
    if first_token in iso_map:
        return iso_map[first_token]

    return ""


def normalize_country_code(code: str) -> str:
    """Quy chuẩn mã quốc gia hoặc slug sang ISO-3166"""
    return resolve_slug_to_iso(code)


def enable_hma_support(log_func=None) -> tuple[bool, str]:
    """
    Kích hoạt hỗ trợ HMA trên Windows (xin quyền Admin 1 lần duy nhất để đọc token).
    Áp dụng khi sang máy tính mới toanh.
    """
    ps_cmd = (
        "$p = [Environment]::GetFolderPath('CommonApplicationData') + '\\Privax\\HMA VPN\\HmaProVpn\\auth';"
        "$d = [Environment]::GetFolderPath('CommonApplicationData') + '\\ProxyFarm\\hma';"
        "if (Test-Path $p) {"
        "  New-Item -ItemType Directory -Path $d -Force | Out-Null;"
        "  Copy-Item $p \"$d\\auth\" -Force;"
        "  icacls ([Environment]::GetFolderPath('CommonApplicationData') + '\\ProxyFarm') /grant \"*S-1-5-32-545:(OI)(CI)RX\" /T /C /Q | Out-Null"
        "}"
    )
    try:
        import ctypes
        res = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "powershell.exe",
            f"-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command \"{ps_cmd}\"",
            None,
            1
        )
        if res > 32:
            for _ in range(12):
                time.sleep(0.5)
                if is_hma_ready():
                    return True, "Kích hoạt kết nối HMA thành công! Token đã sẵn sàng sử dụng."
            if is_hma_ready():
                return True, "Token HMA đã sẵn sàng sử dụng!"
            return False, "Chưa tìm thấy app HMA trên máy! Vui lòng cài HMA, đăng nhập và bấm Connect 1 lần trước."
        elif res == 1223:
            return False, "Bạn đã bấm Hủy / Từ chối (No) trên bảng xác nhận Admin!"
        else:
            return False, f"Không thể mở cửa sổ Admin (Mã: {res})"
    except Exception as e:
        return False, f"Lỗi kích hoạt HMA: {e}"


def get_proxy_config() -> dict:
    """Đọc cấu hình proxy_config.json"""
    default_cfg = {
        "provider": "hma",  # 'hma' hoặc 'expressvpn'
        "base_port": 29001,
        "max_threads": 4,
        "timeout": 8,
        "kill_switch": True,
        "expressvpn_username": "",
        "expressvpn_password": "",
    }
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                default_cfg.update(saved)
        except Exception:
            pass
    return default_cfg


def save_proxy_config(cfg: dict):
    """Lưu cấu hình proxy_config.json"""
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"Lỗi lưu proxy_config.json: {e}")


def read_hma_token() -> tuple[str, str]:
    """Đọc credentials của HMA từ Windows: (udid, password_hex_64)"""
    if not HMA_AUTH_PATH.exists():
        raise FileNotFoundError(
            f"Không tìm thấy token HMA tại {HMA_AUTH_PATH}. Vui lòng bấm 'Kích hoạt kết nối HMA' trước!"
        )
    with open(HMA_AUTH_PATH, "r", encoding="utf-8-sig") as f:
        lines = [line.strip() for line in f if line.strip()]
    if len(lines) < 2:
        raise ValueError("File token HMA không hợp lệ (cần ít nhất 2 dòng: udid và password)")
    return lines[0], lines[1]


def is_hma_ready() -> bool:
    """Kiểm tra token HMA đã sẵn sàng trên máy chưa"""
    try:
        u, p = read_hma_token()
        return bool(u and p and len(p) == 64)
    except Exception:
        return False


def load_ca_pem(filename: str) -> list[str]:
    """Đọc file certificate PEM thành danh sách các dòng"""
    ca_path = CA_DIR / filename
    if not ca_path.exists():
        raise FileNotFoundError(f"Không tìm thấy CA: {ca_path}")
    with open(ca_path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


# Cache catalogs
_HMA_CATALOG = None
_EXPRESS_CATALOG = None


def get_hma_servers_by_country() -> dict[str, list[str]]:
    """Trả về dict: CountryCode (2 ký tự viết hoa) -> danh sách IP server của HMA"""
    global _HMA_CATALOG
    if _HMA_CATALOG is not None:
        return _HMA_CATALOG
    catalog_path = CATALOG_DIR / "hma-ovpn-seed.json"
    if not catalog_path.exists():
        raise FileNotFoundError(f"Không tìm thấy catalog HMA: {catalog_path}")
    with open(catalog_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    result = {}
    for loc in data.get("locations", []):
        cc = str(loc.get("country", "")).upper()
        ips = loc.get("ips", [])
        if not ips and loc.get("ip"):
            ips = [loc.get("ip")]
        if cc:
            result.setdefault(cc, []).extend(ips)
    # Loại bỏ IP trùng lặp
    for cc in result:
        result[cc] = list(dict.fromkeys(result[cc]))
    _HMA_CATALOG = result
    return result


def get_expressvpn_servers_by_country() -> dict[str, list[str]]:
    """Trả về dict: CountryCode -> danh sách hostname/IP của ExpressVPN"""
    global _EXPRESS_CATALOG
    if _EXPRESS_CATALOG is not None:
        return _EXPRESS_CATALOG
    catalog_path = CATALOG_DIR / "expressvpn-servers.json"
    if not catalog_path.exists():
        raise FileNotFoundError(f"Không tìm thấy catalog ExpressVPN: {catalog_path}")
    with open(catalog_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("servers", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    result = {}
    for s in items:
        if not isinstance(s, dict):
            continue
        cc = str(s.get("country", "")).upper()
        host = s.get("host") or s.get("hostname") or s.get("ip")
        if cc and host:
            result.setdefault(cc, []).append(host)
    _EXPRESS_CATALOG = result
    return result


def resolve_host_to_ip(host_or_ip: str) -> str:
    """Phân giải hostname sang IPv4 nếu là domain"""
    try:
        # Nếu đã là IPv4
        socket.inet_aton(host_or_ip)
        return host_or_ip
    except Exception:
        pass
    # Phân giải DNS
    try:
        return socket.gethostbyname(host_or_ip)
    except Exception as e:
        raise RuntimeError(f"Không phân giải được DNS cho {host_or_ip}: {e}")


def pick_server(provider: str, country_code: str, exclude_ip: str = None) -> str:
    """Bốc ngẫu nhiên 1 server IP của quốc gia đó"""
    cc = normalize_country_code(country_code)
    if provider == "hma":
        cmap = get_hma_servers_by_country()
    else:
        cmap = get_expressvpn_servers_by_country()

    candidates = cmap.get(cc, [])
    if not candidates:
        raise ValueError(f"Không tìm thấy server Proxy Farm cho quốc gia '{cc}' (chặn fallback sang US để giữ cách ly quốc gia)")

    if exclude_ip and len(candidates) > 1 and exclude_ip in candidates:
        candidates = [c for c in candidates if c != exclude_ip]

    chosen = random.choice(candidates)
    return resolve_host_to_ip(chosen)


def render_singbox_config(port: int, provider: str, server_ip: str, clash_port: int) -> dict:
    """Tạo cấu hình JSON cho sing-box 1.14.2 ở chế độ userspace (system: false)"""
    inbound = {
        "type": "mixed",
        "tag": "in",
        "listen": "127.0.0.1",
        "listen_port": port
    }

    if provider == "hma":
        udid, password = read_hma_token()
        ca_cert = load_ca_pem("sectigo-r46.pem")
        endpoint = {
            "type": "openvpn-client",
            "tag": "ep",
            "system": False,
            "server": server_ip,
            "server_port": 1194,
            "network": "udp",
            "username": udid,
            "password": password,
            "tls": {
                "certificate": ca_cert,
                "server_name": "openvpn.gen-vpn.com",
                "remote_certificate_tls": "server"
            },
            "data_ciphers": ["AES-256-GCM"],
            "route_no_pull": True,
            "explicit_exit_notify": 2,
            "mtu": 1400
        }
    elif provider == "expressvpn":
        cfg = get_proxy_config()
        ev_user = cfg.get("expressvpn_username")
        ev_pass = cfg.get("expressvpn_password")
        if not ev_user or not ev_pass:
            raise ValueError("Chưa điền Username / Password cho ExpressVPN trong Cấu hình Proxy!")
        endpoint = {
            "type": "openvpn-client",
            "tag": "ep",
            "system": False,
            "server": server_ip,
            "server_port": 1195,
            "network": "udp",
            "username": ev_user,
            "password": ev_pass,
            "tls": {
                "certificate": load_ca_pem("expressvpn-ca.pem"),
                "client_certificate": load_ca_pem("expressvpn-client.crt"),
                "client_key": load_ca_pem("expressvpn-client.key"),
                "control_wrap": {
                    "type": "tls_auth",
                    "direction": "client",
                    "key": load_ca_pem("expressvpn-tls-auth.key")
                },
                "ns_certificate_type": "server"
            },
            "auth": "SHA512",
            "data_ciphers": ["AES-256-GCM", "AES-256-CBC"],
            "fragment": 1300,
            "mss_fix_disabled": True,
            "route_no_pull": True,
            "explicit_exit_notify": 2,
            "mtu": 1500
        }
    else:
        raise ValueError(f"Provider '{provider}' không được hỗ trợ!")

    config = {
        "log": {"level": "warn", "timestamp": True},
        "dns": {
            "servers": [
                {"type": "https", "server": "1.1.1.1", "tag": "dns-ep", "detour": "ep"}
            ],
            "final": "dns-ep",
            "strategy": "ipv4_only"
        },
        "endpoints": [endpoint],
        "inbounds": [inbound],
        "outbounds": [{"type": "block", "tag": "block"}],
        "route": {
            "rules": [{"inbound": ["in"], "outbound": "ep"}],
            "final": "block"
        },
        "experimental": {
            "clash_api": {
                "external_controller": f"127.0.0.1:{clash_port}",
                "secret": "secret"
            }
        }
    }
    return config


def wait_port_open(port: int, timeout_sec: float = 6.0) -> bool:
    """Kiểm tra xem cổng TCP đã mở và lắng nghe chưa"""
    start_time = time.time()
    while time.time() - start_time < timeout_sec:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def start_proxy_port(port: int, country_code: str, provider: str = "hma", log_func=None) -> tuple[bool, str]:
    """
    Khởi động 1 cổng proxy 127.0.0.1:{port} kết nối đến quốc gia {country_code}.
    Trả về: (ok: bool, info_or_error: str)
    """
    def log(msg):
        if log_func:
            if hasattr(log_func, "emit"):
                try: log_func.emit(msg)
                except Exception: pass
            elif callable(log_func):
                try: log_func(msg)
                except Exception: pass
        else:
            print(msg)

    if not SINGBOX_EXE.exists():
        return False, f"Không tìm thấy sing-box.exe tại {SINGBOX_EXE}"

    # Dừng cổng cũ nếu đang chạy trên port này
    stop_proxy_port(port)

    with LOCK:
        try:
            norm_cc = normalize_country_code(country_code)
            last_ip = LAST_USED_IPS.get(norm_cc)
            server_ip = pick_server(provider, country_code, exclude_ip=last_ip)
            LAST_USED_IPS[norm_cc] = server_ip
            clash_port = port + 1000  # Cổng phụ kiểm tra health

            cfg_dict = render_singbox_config(port, provider, server_ip, clash_port)
            cfg_json = json.dumps(cfg_dict)

            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                [str(SINGBOX_EXE), "run", "-c", "stdin"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=flags
            )

            # Truyền config qua stdin và đóng stdin
            proc.stdin.write(cfg_json.encode("utf-8"))
            proc.stdin.close()

            # Chờ cổng proxy mở
            if not wait_port_open(port, timeout_sec=6.0):
                # Kiểm tra lỗi nếu process chết sớm
                stderr_text = ""
                if proc.poll() is not None:
                    try:
                        stderr_text = proc.stderr.read().decode("utf-8", errors="replace")
                    except Exception:
                        pass
                try:
                    proc.kill()
                except Exception:
                    pass
                return False, f"Cổng {port} không thông mạch sau 6s. Lỗi engine: {stderr_text.strip() or 'Timeout'}"

            # Đóng stderr để tránh nghẽn buffer trên Windows khi sing-box chạy nền
            try:
                proc.stderr.close()
            except Exception:
                pass

            # Đợi 1.5s để OpenVPN endpoint hoàn tất handshake an toàn
            time.sleep(1.5)

            ACTIVE_PROXIES[port] = {
                "process": proc,
                "country": country_code,
                "server_ip": server_ip,
                "provider": provider,
                "started_at": time.time()
            }

            proxy_str = f"127.0.0.1:{port}"
            log(f"⚡ [PROXY FARM] Đã mở cổng {proxy_str} -> {provider.upper()} ({country_code.upper()} - {server_ip})")
            return True, proxy_str

        except Exception as e:
            return False, f"Lỗi khởi động Proxy cổng {port}: {str(e)}"


def kill_all_singbox_processes():
    """Dứt điểm tắt sạch mọi tiến trình sing-box.exe đang chạy trên Windows."""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(["taskkill", "/F", "/IM", "sing-box.exe", "/T"], capture_output=True, timeout=5, creationflags=flags)
    except Exception:
        pass


def stop_proxy_port(port: int, log_func=None):
    """Dừng tiến trình sing-box của cổng này"""
    with LOCK:
        info = ACTIVE_PROXIES.pop(port, None)
        if info:
            proc = info.get("process")
            if proc:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
        # Nếu không còn cổng proxy nào hoạt động -> dọn dẹp sạch sẽ sing-box
        if not ACTIVE_PROXIES:
            kill_all_singbox_processes()

    if log_func:
        msg = f"🔌 [PROXY FARM] Đã giải phóng cổng {port}."
        if hasattr(log_func, "emit"):
            try: log_func.emit(msg)
            except Exception: pass
        elif callable(log_func):
            try: log_func(msg)
            except Exception: pass


def stop_all_proxies():
    """Dừng toàn bộ proxy đang chạy và dọn sạch tiến trình sing-box.exe"""
    with LOCK:
        for port, info in list(ACTIVE_PROXIES.items()):
            proc = info.get("process")
            if proc:
                try:
                    proc.kill()
                except Exception:
                    pass
        ACTIVE_PROXIES.clear()
    kill_all_singbox_processes()


def check_proxy_public_ip(port: int, timeout: int = 5) -> dict:
    """Kiểm tra IP và Quốc gia thực tế đi ra qua cổng proxy 127.0.0.1:{port}"""
    proxy_handler = urllib.request.ProxyHandler({
        'http': f'http://127.0.0.1:{port}',
        'https': f'http://127.0.0.1:{port}'
    })
    opener = urllib.request.build_opener(proxy_handler)
    try:
        req = urllib.request.Request("http://ip-api.com/json", headers={"User-Agent": "Mozilla/5.0"})
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return {
                "ok": True,
                "ip": data.get("query", ""),
                "country": data.get("country", ""),
                "countryCode": data.get("countryCode", "")
            }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# Đảm bảo dọn dẹp khi script thoát
import atexit
atexit.register(stop_all_proxies)
