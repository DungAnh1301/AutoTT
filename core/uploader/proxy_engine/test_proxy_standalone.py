"""
Test độc lập lõi proxy_farm_manager
"""
import sys
import time
from pathlib import Path

# Configure utf-8 stdout on Windows
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# Thêm đường dẫn hiện tại vào sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from proxy_farm_manager import (
    is_hma_ready,
    start_proxy_port,
    stop_proxy_port,
    stop_all_proxies,
    check_proxy_public_ip,
    get_hma_servers_by_country
)

def main():
    print("=" * 60)
    print("🧪 KIỂM TRA LÕI PROXY FARM MANAGER TRÊN MÁY TÍNH")
    print("=" * 60)

    # 1. Kiểm tra Token HMA
    print("\n1. Kiểm tra Token HMA Windows...")
    ready = is_hma_ready()
    print(f"-> HMA Token sẵn sàng: {'✅ CÓ' if ready else '❌ CHƯA'}")
    if not ready:
        print("❌ Token HMA chưa sẵn sàng. Dừng test.")
        return

    # 2. Kiểm tra danh mục server HMA
    servers = get_hma_servers_by_country()
    print(f"-> Danh mục HMA hỗ trợ: {len(servers)} quốc gia")
    print(f"   + Mỹ (US): {len(servers.get('US', []))} servers")
    print(f"   + Ba Lan (PL): {len(servers.get('PL', []))} servers")
    print(f"   + Ả Rập (AE): {len(servers.get('AE', []))} servers")

    # 3. Khởi động Cổng 1 (29001) - Quốc gia Mỹ (US)
    print("\n2. Khởi động Cổng 29001 (US - Mỹ)...")
    ok1, res1 = start_proxy_port(29001, "US", provider="hma")
    print(f"-> Kết quả: {ok1} | Info: {res1}")
    if ok1:
        time.sleep(2)
        print("   Đang test IP thực tế qua cổng 29001...")
        check1 = check_proxy_public_ip(29001)
        print(f"   Result: {check1}")

    # 4. Khởi động Cổng 2 (29002) - Quốc gia Ba Lan (PL) SONG SONG
    print("\n3. Khởi động Cổng 29002 (PL - Ba Lan) CHẠY SONG SONG...")
    ok2, res2 = start_proxy_port(29002, "PL", provider="hma")
    print(f"-> Kết quả: {ok2} | Info: {res2}")
    if ok2:
        time.sleep(2)
        print("   Đang test IP thực tế qua cổng 29002...")
        check2 = check_proxy_public_ip(29002)
        print(f"   Result: {check2}")

    # 5. Dọn dẹp
    print("\n4. Dọn dẹp tắt hết cổng proxy...")
    stop_all_proxies()
    print("✅ Đã tắt toàn bộ proxy!")

if __name__ == "__main__":
    main()
