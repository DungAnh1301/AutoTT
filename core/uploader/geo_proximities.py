"""
Offline GPS Coordinate & Haversine Proximity Engine for Sticky VPN Failover.

- Mỗi mã VPN (ExpressVPN / HMA slug) được gắn tọa độ thực tế (lat, lon, utc_offset, country_root).
- Tính khoảng cách đường chim bay trên mặt cầu Trái Đất (công thức Haversine - đơn vị km) trong < 1ms offline.
- Xây dựng chuỗi dự phòng 4 tầng khi cụm Nhà Chính bảo trì:
  1. HOME          : Cụm Nhà Chính đã khóa chặt cho kênh (0 km)
  2. SAME_CITY     : Cụm anh em cùng thành phố / nội đô (<= 25 km, VD: usa-miami-2, germany-frankfurt-3)
  3. NEARBY_CITY   : Thành phố lân cận trong cùng quốc gia (ưu tiên lệch <= 1 múi giờ, xếp từ gần đến xa, loại đảo xa > 4000 km)
  4. NEARBY_COUNTRY: Quốc gia lân cận gần nhất (dùng khi quốc gia gốc chỉ có 1 cụm hoặc sập toàn bộ)
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple


# (latitude, longitude, utc_offset_hours, country_root)
SLUG_GEO_DB: Dict[str, Tuple[float, float, float, str]] = {
    # --- Australia (AU) ---
    "australia-sydney": (-33.8688, 151.2093, 10.0, "au"),
    "australia-woolloomooloo": (-33.8704, 151.2223, 10.0, "au"),
    "australia-melbourne": (-37.8136, 144.9631, 10.0, "au"),
    "australia-brisbane": (-27.4698, 153.0251, 10.0, "au"),
    "australia-adelaide": (-34.9285, 138.6007, 9.5, "au"),
    "australia-perth": (-31.9505, 115.8605, 8.0, "au"),
    # --- Asia-Pacific ---
    "bangladesh": (23.8103, 90.4125, 6.0, "bd"),
    "hong-kong": (22.3193, 114.1694, 8.0, "hk"),
    "indonesia": (-6.2088, 106.8456, 7.0, "id"),
    "india": (19.0760, 72.8777, 5.5, "in"),
    "japan-tokyo": (35.6762, 139.6503, 9.0, "jp"),
    "japan-shibuya": (35.6580, 139.7016, 9.0, "jp"),
    "japan-yokohama": (35.4437, 139.6380, 9.0, "jp"),
    "japan-osaka": (34.6937, 135.5023, 9.0, "jp"),
    "malaysia": (3.1390, 101.6869, 8.0, "my"),
    "philippines": (14.5995, 120.9842, 8.0, "ph"),
    "singapore-cbd": (1.2839, 103.8515, 8.0, "sg"),
    "singapore-marina-bay": (1.2816, 103.8636, 8.0, "sg"),
    "singapore-jurong": (1.3329, 103.7436, 8.0, "sg"),
    "south-korea": (37.5665, 126.9780, 9.0, "kr"),
    "taiwan": (25.0330, 121.5654, 8.0, "tw"),
    "thailand": (13.7563, 100.5018, 7.0, "tl"),
    "vietnam": (10.8231, 106.6297, 7.0, "vn"),
    # --- South Asia / Middle East / CIS ---
    "pakistan": (24.8607, 67.0011, 5.0, "pk"),
    "united-arab-emirates": (25.2048, 55.2708, 4.0, "ae"),
    "saudi-arabia": (24.7136, 46.6753, 3.0, "sa"),
    "azerbaijan": (40.4093, 49.8671, 4.0, "az"),
    "kazakhstan": (43.2220, 76.8512, 5.0, "kz"),
    "belarus": (53.9006, 27.5590, 3.0, "by"),
    "turkey": (41.0082, 28.9784, 3.0, "tr"),
    "egypt": (30.0444, 31.2357, 2.0, "eg"),
    "israel": (32.0853, 34.7818, 2.0, "il"),
    # --- Europe ---
    "poland": (52.2297, 21.0122, 1.0, "bl"),
    "germany-frankfurt": (50.1109, 8.6821, 1.0, "de"),
    "germany-nuremberg": (49.4521, 11.0767, 1.0, "de"),
    "germany-berlin": (52.5200, 13.4050, 1.0, "de"),
    "netherlands-amsterdam": (52.3676, 4.9041, 1.0, "nl"),
    "netherlands-rotterdam": (51.9244, 4.4777, 1.0, "nl"),
    "netherlands-the-hague": (52.0705, 4.3007, 1.0, "nl"),
    "france-paris": (48.8566, 2.3522, 1.0, "fr"),
    "france-strasbourg": (48.5734, 7.7521, 1.0, "fr"),
    "france-alsace": (48.3182, 7.4416, 1.0, "fr"),
    "france-marseille": (43.2965, 5.3698, 1.0, "fr"),
    "spain-madrid": (40.4168, -3.7038, 1.0, "es"),
    "spain-barcelona": (41.3874, 2.1686, 1.0, "es"),
    "spain-valencia": (39.4699, -0.3763, 1.0, "es"),
    "italy-milan": (45.4642, 9.1900, 1.0, "it"),
    "italy-naples": (40.8518, 14.2681, 1.0, "it"),
    "italy-cosenza": (39.2983, 16.2537, 1.0, "it"),
    "uk-london": (51.5074, -0.1278, 0.0, "uk"),
    "uk-east-london": (51.5155, -0.0550, 0.0, "uk"),
    "uk-docklands": (51.5050, -0.0235, 0.0, "uk"),
    "uk-wembley": (51.5560, -0.2795, 0.0, "uk"),
    "uk-tottenham": (51.5882, -0.0700, 0.0, "uk"),
    "uk-midlands": (52.4862, -1.8904, 0.0, "uk"),
    "uk-manchester": (53.4808, -2.2426, 0.0, "uk"),
    # --- Americas (BR, MX, CA) ---
    "brazil": (-23.5505, -46.6333, -3.0, "br"),
    "mexico": (19.4326, -99.1332, -6.0, "mx"),
    "canada-toronto": (43.6532, -79.3832, -5.0, "ca"),
    "canada-montreal": (45.5017, -73.5673, -5.0, "ca"),
    "canada-vancouver": (49.2827, -123.1207, -8.0, "ca"),
    # --- United States (US - All 62 ExpressVPN Slugs) ---
    "usa-miami": (25.7617, -80.1918, -5.0, "us"),
    "usa-tampa": (27.9506, -82.4572, -5.0, "us"),
    "usa-atlanta": (33.7490, -84.3880, -5.0, "us"),
    "usa-charleston-south-carolina": (32.7765, -79.9311, -5.0, "us"),
    "usa-charlotte": (35.2271, -80.8431, -5.0, "us"),
    "usa-virginia-beach": (36.8529, -75.9780, -5.0, "us"),
    "usa-washington-dc": (38.9072, -77.0369, -5.0, "us"),
    "usa-baltimore": (39.2904, -76.6122, -5.0, "us"),
    "usa-wilmington": (39.7391, -75.5398, -5.0, "us"),
    "usa-philadelphia": (39.9526, -75.1652, -5.0, "us"),
    "usa-new-jersey": (40.7357, -74.1724, -5.0, "us"),
    "usa-new-york": (40.7128, -74.0060, -5.0, "us"),
    "usa-brooklyn": (40.6782, -73.9442, -5.0, "us"),
    "usa-bridgeport": (41.1792, -73.1894, -5.0, "us"),
    "usa-providence": (41.8240, -71.4128, -5.0, "us"),
    "usa-boston": (42.3601, -71.0589, -5.0, "us"),
    "usa-manchester": (42.9956, -71.4548, -5.0, "us"),
    "usa-portland-maine": (43.6591, -70.2568, -5.0, "us"),
    "usa-burlington": (44.4759, -73.2121, -5.0, "us"),
    "usa-charleston-west-virginia": (38.3498, -81.6326, -5.0, "us"),
    "usa-columbus": (39.9612, -82.9988, -5.0, "us"),
    "usa-detroit": (42.3314, -83.0458, -5.0, "us"),
    "usa-indianapolis": (39.7684, -86.1581, -5.0, "us"),
    "usa-louisville": (38.2527, -85.7585, -5.0, "us"),
    "usa-nashville": (36.1627, -86.7816, -6.0, "us"),
    "usa-birmingham": (33.5186, -86.8104, -6.0, "us"),
    "usa-jackson": (32.2988, -90.1848, -6.0, "us"),
    "usa-new-orleans": (29.9511, -90.0715, -6.0, "us"),
    "usa-little-rock": (34.7465, -92.2896, -6.0, "us"),
    "usa-st.-louis": (38.6270, -90.1994, -6.0, "us"),
    "usa-chicago": (41.8781, -87.6298, -6.0, "us"),
    "usa-lincoln-park": (41.9214, -87.6513, -6.0, "us"),
    "usa-milwaukee": (43.0389, -87.9065, -6.0, "us"),
    "usa-minneapolis": (44.9778, -93.2650, -6.0, "us"),
    "usa-des-moines": (41.5868, -93.6250, -6.0, "us"),
    "usa-omaha": (41.2565, -95.9345, -6.0, "us"),
    "usa-sioux-falls": (43.5446, -96.7311, -6.0, "us"),
    "usa-fargo": (46.8772, -96.7898, -6.0, "us"),
    "usa-wichita": (37.6872, -97.3301, -6.0, "us"),
    "usa-oklahoma-city": (35.4676, -97.5164, -6.0, "us"),
    "usa-dallas": (32.7767, -96.7970, -6.0, "us"),
    "usa-houston": (29.7604, -95.3698, -6.0, "us"),
    "usa-denver": (39.7392, -104.9903, -7.0, "us"),
    "usa-cheyenne": (41.1400, -104.8202, -7.0, "us"),
    "usa-billings": (45.7833, -108.5007, -7.0, "us"),
    "usa-salt-lake-city": (40.7608, -111.8910, -7.0, "us"),
    "usa-boise": (43.6150, -116.2023, -7.0, "us"),
    "usa-albuquerque": (35.0844, -106.6504, -7.0, "us"),
    "usa-phoenix": (33.4484, -112.0740, -7.0, "us"),
    "usa-las-vegas": (36.1699, -115.1398, -8.0, "us"),
    "usa-los-angeles": (34.0522, -118.2437, -8.0, "us"),
    "usa-santa-monica": (34.0195, -118.4912, -8.0, "us"),
    "usa-san-francisco": (37.7749, -122.4194, -8.0, "us"),
    "usa-portland-oregon": (45.5152, -122.6784, -8.0, "us"),
    "usa-seattle": (47.6062, -122.3321, -8.0, "us"),
    "usa-anchorage": (61.2181, -149.9003, -9.0, "us"),
    "usa-honolulu": (21.3069, -157.8583, -10.0, "us"),
}

# Tâm quốc gia dự phòng khi người dùng tự thêm 1 thành phố mới chưa có trong bảng chi tiết
COUNTRY_CENTROIDS: Dict[str, Tuple[float, float, float, str]] = {
    "australia": (-33.8688, 151.2093, 10.0, "au"),
    "brazil": (-23.5505, -46.6333, -3.0, "br"),
    "canada": (43.6532, -79.3832, -5.0, "ca"),
    "germany": (50.1109, 8.6821, 1.0, "de"),
    "spain": (40.4168, -3.7038, 1.0, "es"),
    "france": (48.8566, 2.3522, 1.0, "fr"),
    "hong-kong": (22.3193, 114.1694, 8.0, "hk"),
    "italy": (45.4642, 9.1900, 1.0, "it"),
    "japan": (35.6762, 139.6503, 9.0, "jp"),
    "netherlands": (52.3676, 4.9041, 1.0, "nl"),
    "singapore": (1.2839, 103.8515, 8.0, "sg"),
    "uk": (51.5074, -0.1278, 0.0, "uk"),
    "usa": (39.8283, -98.5795, -6.0, "us"),
}

# Ánh xạ mã tiền tố Note GPM -> country_root chuẩn của cụm bản địa
PREFIX_TO_NATIVE_ROOT: Dict[str, str] = {
    "AU": "au",
    "BD": "bd",
    "BL": "bl",
    "PL": "bl",
    "BR": "br",
    "CA": "ca",
    "DE": "de",
    "ES": "es",
    "FR": "fr",
    "HK": "hk",
    "ID": "id",
    "IN": "in",
    "IT": "it",
    "JP": "jp",
    "KR": "kr",
    "MX": "mx",
    "MY": "my",
    "NL": "nl",
    "PH": "ph",
    "PK": "pk",
    "SA": "sa",
    "SG": "sg",
    "TH": "tl",
    "TL": "tl",
    "TW": "tw",
    "UK": "uk",
    "GB": "uk",
    "US": "us",
    "VN": "vn",
    # IR và RU không có server bản địa trên ExpressVPN nên dùng cụm được khai báo trong countries.txt
}

# Các đảo xa / vùng biệt lập không nên tự động gán làm Nhà Chính mặc định cho nick lục địa
REMOTE_OUTLIER_SLUGS = {"usa-honolulu", "usa-anchorage"}


def normalize_base_city_slug(slug: str) -> str:
    """Chuẩn hóa hậu tố đánh số cụm cùng thành phố: 'usa-miami-2' -> 'usa-miami', 'germany-frankfurt-3' -> 'germany-frankfurt'."""
    s = (slug or "").strip().lower()
    return re.sub(r"-\d+$", "", s)


def get_slug_geo_info(slug: str) -> Optional[Tuple[float, float, float, str]]:
    """Tra cứu (lat, lon, utc_offset, country_root) của một mã VPN bất kỳ."""
    s = (slug or "").strip().lower()
    if not s:
        return None
    if s in SLUG_GEO_DB:
        return SLUG_GEO_DB[s]
    base = normalize_base_city_slug(s)
    if base in SLUG_GEO_DB:
        return SLUG_GEO_DB[base]
    for prefix_key, coords in COUNTRY_CENTROIDS.items():
        if base == prefix_key or base.startswith(prefix_key + "-"):
            return coords
    return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Tính khoảng cách đường chim bay giữa 2 tọa độ GPS trên mặt cầu Trái Đất (km)."""
    r_earth = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * (math.sin(d_lam / 2.0) ** 2)
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(r_earth * c, 1)


def distance_between_slugs_km(slug_a: str, slug_b: str) -> Optional[float]:
    """Trả về khoảng cách (km) giữa 2 mã VPN, hoặc None nếu không xác định được tọa độ."""
    ga = get_slug_geo_info(slug_a)
    gb = get_slug_geo_info(slug_b)
    if not ga or not gb:
        return None
    if normalize_base_city_slug(slug_a) == normalize_base_city_slug(slug_b):
        return 0.0
    return haversine_km(ga[0], ga[1], gb[0], gb[1])


def filter_initial_home_candidates(prefix: str, declared_slugs: List[str]) -> List[str]:
    """
    Lọc danh sách các cụm xứng đáng làm 'Nhà Chính' khi gán tự động lần đầu:
    - Với quốc gia có server bản địa (VD: PK có 'pakistan' kèm dự phòng 'united-arab-emirates,saudi-arabia'):
      CHỈ giữ cụm bản địa ('pakistan') làm Nhà Chính, không lấy nước dự phòng làm Nhà Chính!
    - Với US: Loại trừ đảo xa 'usa-honolulu' và 'usa-anchorage' để nick Mỹ lục địa không bị bốc nhầm.
    """
    cleaned = []
    seen = set()
    for raw in declared_slugs or []:
        s = (raw or "").strip().lower()
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    if not cleaned:
        return []

    native_root = PREFIX_TO_NATIVE_ROOT.get((prefix or "").strip().upper())
    if native_root:
        native_only = [
            s for s in cleaned
            if (get_slug_geo_info(s) or (0, 0, 0, ""))[3] == native_root
        ]
        if native_only:
            cleaned = native_only

    non_outliers = [s for s in cleaned if normalize_base_city_slug(s) not in REMOTE_OUTLIER_SLUGS and s not in REMOTE_OUTLIER_SLUGS]
    return non_outliers if non_outliers else cleaned


def build_geo_failover_chain(
    prefix: str,
    home_slug: str,
    country_map: Dict[str, List[str]],
    max_fallbacks: int = 4,
    max_neighbor_country_km: float = 2800.0,
) -> List[Dict[str, Any]]:
    """
    Xây dựng chuỗi dự phòng địa lý 4 tầng xuất phát từ cụm Nhà Chính `home_slug`:
      1. HOME           : Chính xác `home_slug` (0 km)
      2. SAME_CITY      : Cụm cùng gốc thành phố (VD: usa-miami-2) hoặc nội đô <= 25 km cùng quốc gia
      3. NEARBY_CITY    : Thành phố lân cận cùng quốc gia (ưu tiên lệch <= 1h múi giờ, xếp theo km tăng dần, loại đảo xa > 4000 km)
      4. NEARBY_COUNTRY : Quốc gia lân cận sát nhất (từ danh sách khai báo hoặc trên bản đồ <= 2800 km)
    """
    home = (home_slug or "").strip().lower()
    pfx = (prefix or "").strip().upper()
    declared = [str(s).strip().lower() for s in (country_map or {}).get(pfx, []) if str(s).strip()]

    if not home:
        init_cands = filter_initial_home_candidates(pfx, declared)
        home = init_cands[0] if init_cands else (declared[0] if declared else "")
    if not home:
        return []

    chain: List[Dict[str, Any]] = [{
        "slug": home,
        "tier_code": "HOME",
        "tier_label": "NHÀ CHÍNH",
        "distance_km": 0.0,
        "tz_diff_h": 0.0,
    }]
    if max_fallbacks <= 0:
        return chain

    home_geo = get_slug_geo_info(home)
    home_base = normalize_base_city_slug(home)

    # Tập hợp toàn bộ ứng viên tiềm năng (ưu tiên cụm trong quốc gia khai báo + các cụm lân cận toàn bản đồ)
    all_known_slugs: List[str] = []
    seen_slugs = {home}
    for s in declared:
        if s not in seen_slugs:
            seen_slugs.add(s)
            all_known_slugs.append(s)
    for cc_key, slug_list in (country_map or {}).items():
        if str(cc_key or "").strip().upper() == "VN" and home != "vietnam":
            continue
        for raw_s in slug_list or []:
            s = str(raw_s).strip().lower()
            if not s or (s == "vietnam" and home != "vietnam"):
                continue
            if s not in seen_slugs:
                seen_slugs.add(s)
                all_known_slugs.append(s)

    if not home_geo:
        # Fallback thuần theo danh sách khai báo nếu là slug tùy chỉnh hoàn toàn lạ
        for s in declared:
            if s != home:
                chain.append({
                    "slug": s,
                    "tier_code": "SAME_CITY" if normalize_base_city_slug(s) == home_base else "NEARBY_CITY",
                    "tier_label": "CÙNG THÀNH PHỐ" if normalize_base_city_slug(s) == home_base else "DỰ PHÒNG LÂN CẬN",
                    "distance_km": 0.0,
                    "tz_diff_h": 0.0,
                })
                if len(chain) >= 1 + max_fallbacks:
                    break
        return chain

    h_lat, h_lon, h_tz, h_root = home_geo
    same_city_bucket: List[Dict[str, Any]] = []
    nearby_city_bucket: List[Dict[str, Any]] = []
    nearby_country_bucket: List[Dict[str, Any]] = []
    declared_set = set(declared)

    for cand in all_known_slugs:
        c_geo = get_slug_geo_info(cand)
        if not c_geo:
            if cand in declared_set:
                nearby_city_bucket.append({
                    "slug": cand,
                    "tier_code": "NEARBY_CITY",
                    "tier_label": "TP LÂN CẬN",
                    "distance_km": 999.0,
                    "tz_diff_h": 0.0,
                    "_declared": 0,
                })
            continue

        c_lat, c_lon, c_tz, c_root = c_geo
        c_base = normalize_base_city_slug(cand)
        dist_km = 0.0 if c_base == home_base else haversine_km(h_lat, h_lon, c_lat, c_lon)
        tz_diff = round(abs(c_tz - h_tz), 1)
        is_declared_for_prefix = 0 if cand in declared_set else 1

        if c_root == h_root:
            if c_base == home_base or dist_km <= 30.0:
                same_city_bucket.append({
                    "slug": cand,
                    "tier_code": "SAME_CITY",
                    "tier_label": "CÙNG THÀNH PHỐ",
                    "distance_km": dist_km,
                    "tz_diff_h": tz_diff,
                    "_declared": is_declared_for_prefix,
                })
            elif dist_km <= 4200.0:
                # Loại trừ nhảy xuyên đại dương > 4200 km (như Miami -> Honolulu 7815 km)
                nearby_city_bucket.append({
                    "slug": cand,
                    "tier_code": "NEARBY_CITY",
                    "tier_label": "TP LÂN CẬN",
                    "distance_km": dist_km,
                    "tz_diff_h": tz_diff,
                    "_declared": is_declared_for_prefix,
                })
        else:
            if cand in declared_set or dist_km <= max_neighbor_country_km:
                nearby_country_bucket.append({
                    "slug": cand,
                    "tier_code": "NEARBY_COUNTRY",
                    "tier_label": "QUỐC GIA LÂN CẬN",
                    "distance_km": dist_km,
                    "tz_diff_h": tz_diff,
                    "_declared": is_declared_for_prefix,
                })

    same_city_bucket.sort(key=lambda x: (x["_declared"], x["distance_km"], x["slug"]))
    # Ưu tiên thành phố cùng múi giờ (lệch <= 1h) trước, sau đó theo số km gần nhất
    nearby_city_bucket.sort(key=lambda x: (0 if x["tz_diff_h"] <= 1.0 else 1, x["distance_km"], x["_declared"], x["slug"]))
    # Với quốc gia lân cận: ưu tiên quốc gia đã khai báo sẵn trong countries.txt của mã đó (như PK -> UAE -> SA), rồi tới số km gần nhất
    nearby_country_bucket.sort(key=lambda x: (x["_declared"], x["distance_km"], x["tz_diff_h"], x["slug"]))

    ordered = same_city_bucket + nearby_city_bucket + nearby_country_bucket
    for item in ordered:
        item.pop("_declared", None)
        chain.append(item)
        if len(chain) >= 1 + max_fallbacks:
            break

    return chain
