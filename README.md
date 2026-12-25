# ⚡ AutoTT Pro (`v1.4.5`)

Hệ thống quản lý dàn kênh TikTok đa quốc gia (GPMLogin + Sticky ExpressVPN/Proxy) kết hợp **100% Nguồn Kênh YouTube**: Tự động quét bốc video chưa đăng (3 Tầng + Cache SQLite `0.01s`), Render 9:16 Chia Part GPU NVENC và **Chạy Cuốn Chiếu (Render Xong ➔ Đăng Luôn ➔ Tự Xóa File Rác)**.

---

## 🚀 Cài đặt nhanh trên máy mới

### Cách 1: Bản Portable (khuyên dùng — không cần cài Python)

1. Dùng file **`AutoTT-Portable-v1.4.5-win64.zip`** hoặc tải bản đã phát hành tại mục **[Releases](https://github.com/DungAnh1301/AutoTT/releases/latest)**.
2. Giải nén toàn bộ ra một thư mục bất kỳ (ví dụ `D:\AutoTT`).
3. Chạy **`AutoTT.exe`** (hoặc `Run-AutoTT.bat`) trong thư mục vừa giải nén.

Bản portable đã kèm sẵn: Python runtime, PySide6, `deno.exe`, `sing-box.exe`, `ffmpeg.exe`, `ffprobe.exe`, proxy engine và đầy đủ thư viện cần thiết.

> **Yêu cầu để dùng đầy đủ tính năng đăng TikTok:** cài sẵn **GPMLogin** và **ExpressVPN** trên máy. Nếu chưa cài, tool vẫn mở và dùng được các chức năng quản lý kho / tải / render video.

### Cách 2: Cài từ mã nguồn (tự động)

1. Cài **Git** (hoặc tải mã nguồn dạng ZIP từ GitHub rồi giải nén).
2. Mở thư mục dự án và chạy **`install.bat`**:
   - Tự cài Python 3.13.1 nếu máy chưa có Python 3.11+.
   - Tạo môi trường ảo `.venv` và cài thư viện trong `requirements.txt`.
   - Tự tải `ffmpeg.exe` / `ffprobe.exe` và `deno.exe` vào thư mục `bin\`.
   - Khởi tạo CSDL SQLite `data/autott.db`.
3. Chạy **`run.bat`** để mở AutoTT.

```bat
git clone https://github.com/DungAnh1301/AutoTT.git
cd AutoTT
install.bat
run.bat
```

---

## 🔐 Dữ liệu cá nhân & bảo mật

Repo và bản portable **không bao gồm**:
- Database tài khoản (`data/autott.db`)
- Cookie YouTube (`config/youtube_cookies.txt`)
- Cấu hình cá nhân và API key (`data/app_settings.json`, `render_config.json`, ...)
- Avatar/cache, video tải về, output render, log
- Các CLI AI tùy chọn (`agy.exe`, Codex CLI, Gemini CLI...)

Máy mới sẽ tự tạo CSDL và cấu hình mặc định ở lần chạy đầu tiên. Bạn cần tự nhập nick TikTok/GPM, cookie YouTube (nếu muốn tải video giới hạn), cấu hình VPN và API key trong phần **Cài đặt** của tool.

> Nếu cần chuyển dữ liệu từ máy cũ sang máy mới, hãy copy thủ công `data/autott.db` và `data/app_settings.json` qua đường riêng tư — **không commit các file này lên GitHub**.

---

## ✨ Tính năng cốt lõi

1. **Quản Lý Dàn Nick & Đổi Nóng Kênh YouTube (`Tab 1`)**
   - Lưu nick TikTok, profile GPM, cụm VPN và chỉ số **Follow / View 30D (Δ) / View 7D** trong SQLite. Hai cột view cũng hiện trên hàng đợi đăng. Dấu `?` là chưa có số đã xác minh, không phải 0 view.
   - Nút **`📊 Quét View`**: quét các nick đã tích, hoặc tất cả nick có link TikTok nếu không tích nick nào. Ưu tiên quét ẩn Follow, View 30D và 7D qua HTTP. Helper `temp/autott_curl_helper.exe` được tự copy từ `curl.exe` của Windows và thêm vào ExpressVPN Split Tunnel (chỉ helper này đi VPN, không ảnh hưởng `curl.exe` hệ thống). Nếu cookie hết hạn hoặc cần quét bù 30D, tool có thể mở GPM Chrome. Quét xong tự ngắt VPN nếu trước đó VPN đang tắt.
   - **View 30D và 7D:** tính riêng hai kỳ từ cùng lịch sử lượt xem video của Studio. Nếu dữ liệu không ghi ngày thì bỏ tối đa hai dòng chờ cập nhật ở cuối. Kỳ thiếu ngày hoặc có số không hợp lệ sẽ giữ kết quả cũ, không dùng số cũ để đổi nguồn. Di chuột lên cột view để xem lần xác minh gần nhất.
   - **🎲 Auto đổi YT** (mặc định tắt): tích nick → bấm nút → bật → chọn **một** kỳ 30D hoặc 7D → tự nhập ngưỡng view chung cho các nick đã tích → **Áp dụng**. Cả hai kỳ đều không có ngưỡng mặc định. Chỉ đổi nếu lượt xem thấp hơn số đã nhập. Để sửa hoặc tắt, chọn lại các nick, chỉnh ngưỡng hoặc bỏ dấu bật rồi áp dụng.
   - Sau mỗi lần quét Studio thành công (kể cả quét ngầm lúc đăng), chỉ nick đang chạy và đã gắn nguồn mới được xét. AutoTT chờ hết job render/đăng rồi bốc ngẫu nhiên nguồn cùng quốc gia, còn lượt, chưa cạn và chưa từng gắn cho nick. Nếu kho hết thì giữ nguồn cũ. Tối đa một lần tự đổi mỗi nick mỗi ngày theo giờ máy; kết quả chờ quá 24 giờ không còn hiệu lực.
   - **Tắt tool sạch:** đóng AutoTT (kể cả khi đang quét) sẽ dừng worker hợp tác và ngắt ExpressVPN; **giữ nguyên cấu hình ExpressVPN Split Tunnel** (không tắt, không xóa rules GPM/helper) để lần mở sau dùng ngay. Máy đã cấp đủ quyền tối ưu sẽ không xin UAC mỗi lần mở.
   - Đổi thủ công: bấm **`🔄 Đổi YT`** để dán link mới hoặc bốc 1-Click từ **Kho Dự Bị** cùng quốc gia. AutoTT lưu lịch sử và đặt lại mốc đo tăng trưởng khi đổi nguồn.
2. **Kho Kênh YouTube & Chống Đăng Trùng Vĩnh Viễn (`Tab 2`)**
   - Thuật toán Đào Sâu 3 Tầng (`yt-dlp` + `bin/deno.exe` + `youtube_cookies.txt`) kết hợp Cache SQLite siêu tốc.
   - Mọi `video_id` đã Render & Đăng đều lưu cứng `COMPLETED` vĩnh viễn, tuyệt đối không bao giờ đăng lại.
- **Tự động cập nhật:** mỗi lần mở/khởi động lại AutoTT sẽ tự kiểm tra GitHub Release mới; nếu có bản mới sẽ tự tải, cài và khởi động lại (không hỏi xác nhận), giữ nguyên dữ liệu/cấu hình. Nếu đang Render/Upload sẽ chờ xong job rồi mới cập nhật. Có nút **Kiểm tra cập nhật** ở thanh bên và tab Hệ thống.
- **Chuyển dữ liệu từ bản cũ (v1.3.0/v1.3.1):** tải file **`AutoTT-Migrate-Data.bat`** trong mục Release, thả vào thư mục chứa `AutoTT.exe` của bản mới rồi nhấp đúp (hoặc kéo-thả thư mục AutoTT cũ vào file BAT). Tool tự tìm thư mục cũ, dùng SQLite Online Backup để copy an toàn cả DB đang có WAL/đang chạy, tự backup dữ liệu cũ trong thư mục mới, copy cấu hình + cookie + `agy.exe`, rồi báo hoàn tất.
3. **Chạy Cuốn Chiếu "Render Cái Đăng Luôn" (`Tab 3` + `Tab 4`)**
   - Tải trước video YouTube gối đầu bằng mạng gốc VN ➔ Render 9:16 Chia Part GPU NVENC (CapCut 20dB Limiter, Blur/Crop, Lọc màu, Thẻ Tiêu Đề bo góc đa ngôn ngữ) ➔ Đẩy sang mở GPM + VPN đăng lên TikTok Studio ngay khi xong từng kênh và tự xóa sạch file `.mp4`.

---

## 🛠 Dành cho nhà phát triển

- **Build EXE & đóng gói portable:**
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\package_portable.ps1 -Version v1.4.5
  ```
  Script sẽ chạy PyInstaller theo `AutoTT.spec`, gom runtime sạch (không kèm dữ liệu cá nhân) và tạo file ZIP trong thư mục gốc.
- **Build EXE nhanh:** chạy `build_exe.bat`.
- **Chạy test:** `.venv\Scripts\python.exe -m unittest discover -s tests` (hoặc `python -m unittest discover -s tests`).

---

## 📁 Cấu trúc thư mục chính

| Đường dẫn | Mô tả |
|---|---|
| `main.py` | Điểm khởi chạy ứng dụng |
| `ui/` | Giao diện PySide6 (4 tab + dialog) |
| `core/` | Tải YouTube, render FFmpeg, VPN/GPM, uploader TikTok Studio |
| `data/db_manager.py` | Schema & truy vấn SQLite (tự khởi tạo DB mới) |
| `assets/` | Icon, stylesheet, banner |
| `countries.txt` | Danh sách mã quốc gia ➔ server ExpressVPN |
| `install.bat` / `run.bat` | Cài đặt & chạy từ mã nguồn |
| `scripts/` | Script tải FFmpeg và đóng gói portable |
