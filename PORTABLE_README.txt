AutoTT v1.4.5 - BAN PORTABLE (Windows 10/11 64-bit)
====================================================

CACH CHAY
---------
1. Giai nen toan bo thu muc AutoTT ra mot noi bat ky (vd: D:\AutoTT).
2. Mo thu muc AutoTT, chay AutoTT.exe (hoac Run-AutoTT.bat).
3. Lan dau chay, tool se tu tao database va cau hinh tai thu muc data\.

QUET VIEW KHI UP VA AUTO DOI YOUTUBE
-------------------------------------
- Khi Up, tool tu quet View 30D va 7D tu TikTok Studio. Khong can bam Quet View.
- Auto doi YT mac dinh tat. Tich cac nick, bam Auto doi YT, bat, chon 30D hoac 7D,
  nhap nguong view chung va bam Ap dung.
- Chi doi neu view da xac minh thap hon nguong. Cho het render va dang xong moi
  chon kenh du phong cung quoc gia, toi da mot lan moi nick trong ngay.

TU DONG CAP NHAT
----------------
- Moi lan mo/khoi dong lai, AutoTT tu kiem tra GitHub Release moi.
- Co ban moi se tu tai, cai va khoi dong lai; giu nguyen data\, config\, downloads\, outputs\, temp\.
- Neu dang Render/Upload, tool se cho xong job roi moi cap nhat.

DA KEM SAN TRONG BO CAI
-----------------------
- Python runtime + PySide6 + cac thu vien can thiet
- FFmpeg + FFprobe (thu muc bin\)
- Deno (bin\deno.exe) cho yt-dlp
- Sing-box + Proxy Engine (proxy_engine\)
- Quet an View 30D va 7D: tool tu copy curl.exe cua Windows thanh temp\autott_curl_helper.exe
  va chi them helper nay vao ExpressVPN Split Tunnel (khong dung curl he thong).

CAN CAI THEM TREN MAY MOI (DE DUNG DAY DU TINH NANG)
----------------------------------------------------
- GPMLogin (de mo profile va dang TikTok Studio)
- ExpressVPN (de doi IP theo quoc gia)
- Cookie YouTube / API key / tai khoan TikTok: KHONG kem trong bo cai.
  Hay mo phan Cai dat trong tool de nhap cau hinh cua ban.

CHUYEN DU LIEU TU BAN CU (v1.3.0 / v1.3.1)
-------------------------------------------
- Tai file AutoTT-Migrate-Data.bat trong muc Release (hoac file co san trong thu muc AutoTT).
- Dat file BAT vao thu muc chua AutoTT.exe cua ban moi roi nhan dup.
- Tool se tu tim thu muc AutoTT cu; neu chua tim thay se hien hop thoai chon thu muc co data\autott.db.
- Tu dong copy database (SQLite Online Backup, an toan ca khi dang co WAL/dang chay), file JSON cau hinh, cookie YouTube, bin\agy.exe, avatars/backups.
- Du lieu dang co trong thu muc moi (neu co) se duoc backup vao data\backups\pre_migrate_<thoi gian>\ truoc khi ghi de.

TAT TOOL & VPN
--------------
- Dong AutoTT (kể cả khi đang quét View) sẽ dừng quét an toàn và ngắt ExpressVPN.
- Cấu hình ExpressVPN Split Tunnel (danh sách app GPM/HTTP helper) được GIỮ NGUYÊN,
  không bị tắt hay xóa khi đóng tool.

LUU Y
-----
- Khong kem database, cookie, API key hay du lieu ca nhan nao.
- Neu can mang du lieu tu may cu, hay copy thu cong:
    data\autott.db
    data\app_settings.json
  qua may moi (khong chia se cong khai).
- Tinh nang dat tieu de AI tu dong la tuy chon: neu may co Codex CLI /
  Antigravity CLI / Gemini CLI thi tool se dung; neu khong co, tool dung
  tieu de goc va van render/dang binh thuong.
