# Plan: Nguồn YouTube Dự Phòng Riêng Cho Từng Nick TikTok

> Tổng hợp tư vấn kiến trúc từ **Sol (`gpt-6.1-sol`)** & **DeepSeek (`deepseek-chat`)** đối chiếu trực tiếp với schema `AutoTT`.

## 1. Schema SQLite (`data/db_manager.py`)
Tạo bảng mới `account_backup_channels` (tự động migrate trong `init_db()`):
- Cột: `id`, `account_id` (FK `tiktok_accounts` ON DELETE CASCADE), `youtube_channel_id` (FK `youtube_channels` ON DELETE CASCADE), `priority INTEGER DEFAULT 0`, `status TEXT DEFAULT 'queued'` (`queued` | `consumed` | `skipped` | `cancelled`), `skip_reason TEXT`, `created_at TEXT`, `consumed_at TEXT`.
- **Index chống xung đột & tăng tốc**:
  - `CREATE UNIQUE INDEX uq_abc_queued_yt ON account_backup_channels(youtube_channel_id) WHERE status = 'queued'` — 1 kênh YouTube chỉ được giữ chỗ `queued` cho duy nhất 1 nick tại 1 thời điểm (chống giữ chỗ kép).
  - `CREATE INDEX idx_abc_queue ON account_backup_channels(account_id, status, priority, id)` — duyệt hàng đợi theo đúng thứ tự ưu tiên.

## 2. Quy Tắc Giữ Chỗ & Tránh Xung Đột (Soft-Lock)
- Kênh đang `queued` cho Nick A được **khóa giữ chỗ riêng**:
  - Mọi truy vấn **Kho Dự Phòng Chung** (`swap_account_to_reserve_channel`, `Random Nguồn`, dropdown chọn nguồn cho Nick B) đều lọc `NOT EXISTS (SELECT 1 FROM account_backup_channels WHERE youtube_channel_id = yc.id AND status = 'queued')`.
  - Ở tab **Kho Kênh YouTube**, kênh đó vẫn hiển thị rõ bằng pill `🔒 DP: <Mã Note>` để dễ kiểm soát.
- Khi thêm link YouTube mới tinh trực tiếp vào hàng đợi dự phòng của nick: tự động `upsert_youtube_channel(pool_status='reserve')` + tải Avatar + kích hoạt AI phân tích từ khóa ngầm + thêm vào `account_backup_channels`.
- Khi gỡ khỏi hàng đợi dự phòng: cập nhật `status = 'cancelled'` -> kênh tự động trả về **Kho Dự Phòng Chung**.

## 3. Luồng Tự Động Đổi Nguồn 2 Tầng (`swap_account_to_reserve_channel`)
Dùng chung 1 hàm atomic (`self._write_lock`) cho cả 3 điểm: **1-Click Tự Bốc**, **Đổi Hàng Loạt (`🎲 Đổi Dự Bị`)**, và **Tự Đổi Khi Cạn Video (`auto_swap_on_exhausted`)**:
1. **Tầng 1 — Hàng Đợi Dự Phòng Riêng (`queued`, xếp theo `priority ASC, id ASC`)**:
   - Kiểm tra lại từng kênh: còn tồn tại, chưa cạn (`is_exhausted = 0`), chưa gắn nick khác, chưa từng nằm trong lịch sử `account_channel_links` của nick này.
   - Nếu kênh lỗi/cạn/trùng lịch sử -> đánh dấu `status = 'skipped'` + lưu `skip_reason` rồi tự động nhảy sang kênh dự phòng kế tiếp.
   - Gặp kênh hợp lệ đầu tiên -> chuyển `status = 'consumed'`, gắn làm nguồn chính (`_apply_youtube_channel_transition`), ghi lịch sử & tăng `source_change_count`.
2. **Tầng 2 — Fallback Kho Dự Phòng Chung**:
   - Chỉ khi hàng đợi riêng trống (hoặc toàn bộ bị skip) mới tự động bốc kênh sạch cùng quốc gia từ Kho Chung (vẫn bỏ qua các kênh đang bị nick khác giữ chỗ).

## 4. Giao Diện (UX Gọn Đẹp)
1. **Hộp thoại Đổi / Gắn Nguồn (`ui/dialog_swap_youtube.py`)**:
   - Thêm khung **`🔒 Nguồn Dự Phòng Riêng (N)`** hiển thị danh sách có **Avatar tròn + Tên kênh + `🔑 Keyword AI`**, hỗ trợ: `+ Thêm từ Kho`, `+ Dán Link YT mới`, `▲/▼ Đổi thứ tự`, `🗑️ Gỡ`.
   - Nút **`🎲 1-Click Tự Bốc`** hiển thị rõ nguồn kế tiếp sẽ đổi sang là **🔒 Dự phòng riêng** hay **🌐 Kho chung**.
2. **Hộp thoại Thêm / Sửa Nick (`ui/dialog_youtube_editor.py`)**:
   - Thêm 1 dòng gọn **`🔒 Dự phòng riêng`** cho phép gắn nhanh 1 hoặc nhiều link/kênh dự phòng ngay lúc thêm/sửa nick.
3. **Bảng Quản Lý Nick (`ui/tab_accounts.py` & `ui/table_delegates.py`) & Kho YouTube (`ui/tab_youtube_sources.py`)**:
   - Bảng Nick: thêm badge nhỏ gọn **`🔒 DP: N`** (rê chuột hiện danh sách nguồn dự phòng theo thứ tự).
   - Bảng Kho YouTube: cột `Nick Gắn` hiện pill **`🔒 DP: <Mã Note>`** cho các kênh đang được giữ chỗ riêng.

## 5. Kiểm Thử
- Unit test DB: giữ chỗ kép bị chặn, đổi nguồn ưu tiên tầng 1 (dự phòng riêng) ➔ tự skip kênh cạn ➔ fallback tầng 2 (kho chung), gỡ dự phòng trả về kho chung.
- Headless PySide6 mount test các dialog & bảng + `tests/test_autott_suite.py`.
