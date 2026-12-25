# ⚡ AutoTT Pro (`v1.4.8`)

Hệ thống quản lý dàn kênh TikTok đa quốc gia (GPMLogin + Sticky ExpressVPN/Proxy) kết hợp **100% Nguồn Kênh YouTube**: Tự động quét bốc video chưa đăng (3 Tầng + Cache SQLite `0.01s`), Render 9:16 Chia Part GPU NVENC và **Chạy Cuốn Chiếu (Render Xong ➔ Đăng Luôn ➔ Tự Xóa File Rác)**.

---

## 🚀 Cài đặt nhanh trên máy mới

**Quyền Administrator trên Windows:** AutoTT kiểm tra quyền mỗi lần khởi động, kể cả khi VPN đã được cấu hình. Nếu chưa có quyền, hãy chọn **Yes** khi Windows hỏi. Nếu từ chối, AutoTT sẽ không mở. Nếu đã chạy với quyền Admin, Windows không cần hỏi lại.

### Cách 1: Bản Portable (khuyên dùng — không cần cài Python)

1. Dùng file **`AutoTT-Portable-v1.4.8-win64.zip`** hoặc tải bản đã phát hành tại mục **[Releases](https://github.com/DungAnh1301/AutoTT/releases/latest)**.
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

> Khi đổi máy hoặc giải nén sang thư mục mới, dùng `AutoTT-Migrate-Data.bat` để mang theo dữ liệu và cấu hình. Không chia sẻ công khai thư mục `data/` hoặc các bản sao lưu.

---

## ✨ Tính năng cốt lõi

### Chạy theo nhóm và phiên từ v1.4.8

- **Nick TikTok**: nick cũ và mới mặc định ở **T1**. Tích các nick, chuột phải lên một nick đã tích → **Gán nhóm** để tạo T2, T3 hoặc tên tùy chọn. Nhóm không phụ thuộc quốc gia, nguồn YouTube hay thứ trong tuần. Xóa nhóm đưa nick về T1 và xóa tiến độ riêng của nhóm đó, không xóa nick hoặc lịch sử video.
- **Quét & Render**: chọn nhóm, bỏ tích nick không muốn chạy rồi chọn **Quét → Render → Đăng** hoặc **Cất kho**. Mỗi nhóm và mục **Tất cả** có phiên riêng. Danh sách được chốt khi bắt đầu. Không tự chạy lượt mới qua 0h. Cất kho tính xong khi có thành phẩm; đăng tự động chỉ tính xong khi đăng thành công.
- Chọn **Tiếp tục** sau khi dừng hoặc mở lại, **Chạy lại lỗi** sau khi kiểm tra các nick lỗi. Nếu bị ngắt lúc đang đăng, đối chiếu các phần đã đăng trên TikTok trước khi tiếp tục. Nếu không còn đúng thư mục, tool báo lỗi thay vì tự thay bằng video khác.
- **Tạo phiên mới** cho phép chạy lại nick đã xong, không xóa lịch sử video. Số ngày đăng chỉ dùng chia lịch các phần. Phiên đầu tiên sau khi nâng cấp không tự suy ra tiến độ của bản cũ: nên chạy hết lô cũ hoặc bỏ tích nick đã xong trước khi bắt đầu.

### Các chức năng khác

1. **Quản Lý Dàn Nick & Đổi Nóng Kênh YouTube (`Tab 1`)**
   - Lưu nick TikTok, profile GPM, cụm VPN và chỉ số **Follow / View 30D (Δ) / View 7D** trong SQLite. Hai cột view cũng hiện trên hàng đợi đăng. Dấu `?` là chưa có số đã xác minh, không phải 0 view.
   - Nút **`📊 Quét View`**: quét các nick đã tích, hoặc tất cả nick có link TikTok nếu không tích nick nào. Ưu tiên quét ẩn Follow, View 30D và 7D qua HTTP. Helper `temp/autott_curl_helper.exe` được tự copy từ `curl.exe` của Windows và thêm vào ExpressVPN Split Tunnel (chỉ helper này đi VPN, không ảnh hưởng `curl.exe` hệ thống). Nếu cookie hết hạn hoặc cần quét bù 30D, tool có thể mở GPM Chrome. Quét xong tự ngắt VPN nếu trước đó VPN đang tắt.
   - **View 30D và 7D:** tính riêng hai kỳ từ cùng lịch sử lượt xem video của Studio. Nếu dữ liệu không ghi ngày thì bỏ tối đa hai dòng chờ cập nhật ở cuối. Kỳ thiếu ngày hoặc có số không hợp lệ sẽ giữ kết quả cũ, không dùng số cũ để đổi nguồn. Di chuột lên cột view để xem lần xác minh gần nhất.
   - **🎲 Auto đổi YT** (mặc định tắt): tích nick → bấm nút → bật → chọn **một** kỳ 30D hoặc 7D → tự nhập ngưỡng view chung cho các nick đã tích → **Áp dụng**. Cả hai kỳ đều không có ngưỡng mặc định. Chỉ đổi nếu lượt xem thấp hơn số đã nhập. Để sửa hoặc tắt, chọn lại các nick, chỉnh ngưỡng hoặc bỏ dấu bật rồi áp dụng.
   - Sau mỗi lần quét Studio thành công (kể cả quét ngầm lúc đăng), chỉ nick đang chạy và đã gắn nguồn mới được xét. AutoTT chờ hết job render/đăng rồi bốc ngẫu nhiên nguồn cùng quốc gia, còn lượt, chưa cạn và chưa từng gắn cho nick. Nếu kho hết thì giữ nguồn cũ. Tối đa một lần tự đổi mỗi nick mỗi ngày theo giờ máy; kết quả chờ quá 24 giờ không còn hiệu lực.
   - **Tắt tool sạch:** đóng AutoTT (kể cả khi đang quét) sẽ dừng worker hợp tác và ngắt ExpressVPN; **giữ nguyên cấu hình ExpressVPN Split Tunnel** (không tắt, không xóa rules GPM/helper) để lần mở sau dùng ngay.
   - Đổi thủ công: bấm **`🔄 Đổi YT`** để dán link mới hoặc bốc 1-Click từ **Kho Dự Bị** cùng quốc gia. AutoTT lưu lịch sử và đặt lại mốc đo tăng trưởng khi đổi nguồn.
2. **Kho Kênh YouTube & Chống Đăng Trùng Vĩnh Viễn (`Tab 2`)**
   - Thuật toán Đào Sâu 3 Tầng (`yt-dlp` + `bin/deno.exe` + `youtube_cookies.txt`) kết hợp Cache SQLite siêu tốc.
   - Mọi `video_id` đã Render & Đăng đều lưu cứng `COMPLETED` vĩnh viễn, tuyệt đối không bao giờ đăng lại.
- **Tự động cập nhật:** mỗi lần mở/khởi động lại AutoTT sẽ tự kiểm tra GitHub Release mới; nếu có bản mới sẽ tự tải, cài và khởi động lại (không hỏi xác nhận), giữ nguyên dữ liệu/cấu hình. Nếu đang Render/Upload sẽ chờ xong job rồi mới cập nhật. Có nút **Kiểm tra cập nhật** ở thanh bên và tab Hệ thống.
- **Bảo vệ cấu hình khi cập nhật:** trình cập nhật sao lưu cấu hình Đăng, Render, Hệ thống và `countries.txt` vào `data/backups/pre_update_*/`. Nếu không sao lưu được, bản cập nhật sẽ dừng. Trước khi mở lại tool, trình cập nhật kiểm tra và khôi phục các tệp bị mất hoặc thay đổi.
- **Chuyển sang thư mục mới:** kéo thư mục AutoTT cũ vào **`AutoTT-Migrate-Data.bat`** ở thư mục mới. Tool sao lưu dữ liệu hiện có ở đích trước khi chuyển.
3. **Chạy Cuốn Chiếu "Render Cái Đăng Luôn" (`Tab 3` + `Tab 4`)**
   - Tab **Quét & Render** tự lưu khi chỉnh thông số. Bấm **Lưu cấu hình** để ghi và kiểm tra lại cả cấu hình Đăng lẫn Render. Nếu có lỗi, kiểm tra quyền ghi thư mục `data/` và bấm lưu lại trước khi chạy.
   - Tải trước video YouTube gối đầu bằng mạng gốc VN ➔ Render 9:16 Chia Part GPU NVENC (CapCut 20dB Limiter, Blur/Crop, Lọc màu, Thẻ Tiêu Đề bo góc đa ngôn ngữ) ➔ Đẩy sang mở GPM + VPN đăng lên TikTok Studio ngay khi xong từng kênh và tự xóa sạch file `.mp4`.

---

## 🛠 Dành cho nhà phát triển

- **Build EXE & đóng gói portable:**
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\package_portable.ps1 -Version v1.4.8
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
