"""
Telegram Notifier Module for Tool Up Xào (Chat 7)
Sends rich real-time HTML notifications and warning alerts via Telegram Bot API.
Handles pipeline completion, checkpoint/cookie expiration alerts, and error reports.
"""

import html
import logging
import datetime
from typing import Optional, Dict, Any, List

import requests

from config.settings import load_app_settings

logger = logging.getLogger("TelegramNotifier")


class TelegramNotifier:
    """Handles Telegram Bot API communication for Tool Up Xào."""

    def __init__(self, bot_token: Optional[str] = None, chat_id: Optional[str] = None):
        self._custom_token = bot_token
        self._custom_chat_id = chat_id

    def _get_credentials(self) -> tuple[str, str, Dict[str, Any]]:
        settings = load_app_settings()
        token = (self._custom_token or settings.get("tele_bot_token", "")).strip()
        chat_id = (self._custom_chat_id or settings.get("tele_chat_id", "")).strip()
        return token, chat_id, settings

    def send_message(
        self,
        text: str,
        chat_id: Optional[str] = None,
        bot_token: Optional[str] = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True
    ) -> Dict[str, Any]:
        """
        Send a raw text/HTML message to Telegram chat.
        Returns dict with success (bool), status_code, and message/response.
        """
        token, default_chat, _ = self._get_credentials()
        active_token = (bot_token or token).strip()
        active_chat = (chat_id or default_chat).strip()

        if not active_token:
            return {"success": False, "message": "Chưa cấu hình Telegram Bot Token!"}
        if not active_chat:
            return {"success": False, "message": "Chưa cấu hình Telegram Chat ID!"}

        api_url = f"https://api.telegram.org/bot{active_token}/sendMessage"
        payload = {
            "chat_id": active_chat,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview
        }

        try:
            resp = requests.post(api_url, json=payload, timeout=5)
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code == 200 and data.get("ok"):
                return {"success": True, "data": data, "message": "Gửi thông báo Telegram thành công!"}
            else:
                err_desc = data.get("description", f"HTTP {resp.status_code}: {resp.text}")
                logger.warning(f"Telegram API error: {err_desc}")
                return {"success": False, "message": f"Telegram API lỗi: {err_desc}"}
        except requests.exceptions.Timeout:
            logger.error("Telegram request timed out.")
            return {"success": False, "message": "Gửi Telegram thất bại do quá thời gian chờ (Timeout)."}
        except requests.exceptions.RequestException as ex:
            logger.error(f"Telegram network exception: {ex}")
            return {"success": False, "message": f"Lỗi kết nối Telegram: {str(ex)}"}
        except Exception as ex:
            logger.error(f"Telegram unexpected error: {ex}")
            return {"success": False, "message": f"Lỗi không xác định: {str(ex)}"}

    def send_photo(
        self,
        photo_path: str,
        caption: str = "",
        chat_id: Optional[str] = None,
        bot_token: Optional[str] = None,
        parse_mode: str = "HTML",
    ) -> Dict[str, Any]:
        """Send an image with caption to Telegram chat, falling back to send_message if needed."""
        import os
        if not photo_path or not os.path.isfile(photo_path):
            return self.send_message(caption, chat_id=chat_id, bot_token=bot_token, parse_mode=parse_mode)

        token, default_chat, _ = self._get_credentials()
        active_token = (bot_token or token).strip()
        active_chat = (chat_id or default_chat).strip()
        if not active_token or not active_chat:
            return self.send_message(caption, chat_id=chat_id, bot_token=bot_token, parse_mode=parse_mode)

        api_url = f"https://api.telegram.org/bot{active_token}/sendPhoto"
        try:
            with open(photo_path, "rb") as f:
                resp = requests.post(
                    api_url,
                    data={"chat_id": active_chat, "caption": caption[:1024], "parse_mode": parse_mode},
                    files={"photo": f},
                    timeout=10,
                )
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code == 200 and data.get("ok"):
                return {"success": True, "data": data, "message": "Gửi ảnh Telegram thành công!"}
        except Exception as ex:
            logger.warning(f"sendPhoto fallback sang send_message: {ex}")
        return self.send_message(caption, chat_id=chat_id, bot_token=bot_token, parse_mode=parse_mode)

    def test_connection(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Send a test message to verify Bot Token and Chat ID."""
        now_str = datetime.datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
        test_msg = (
            "🚀 <b>[TOOL UP XÀO] KẾT NỐI TELEGRAM THÀNH CÔNG</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ <b>Thời gian:</b> <code>{now_str}</code>\n"
            "🤖 <b>Trạng thái:</b> Bot hoạt động bình thường\n"
            "🔔 <b>Thông báo:</b> Sẵn sàng nhận báo cáo chu trình 1-Click tự động hóa!\n"
            "━━━━━━━━━━━━━━━━━━━━━━"
        )
        return self.send_message(test_msg, chat_id=chat_id, bot_token=bot_token)

    def notify_pipeline_start(self, channel_names: List[str]) -> bool:
        """Notify start of 1-Click pipeline execution."""
        _, _, settings = self._get_credentials()
        if not settings.get("notify_upload", True):
            return False

        now_str = datetime.datetime.now().strftime("%H:%M:%S")
        channels_str = ", ".join([f"<code>{html.escape(c)}</code>" for c in channel_names[:5]])
        if len(channel_names) > 5:
            channels_str += f" và {len(channel_names) - 5} kênh khác"

        msg = (
            "⚡ <b>[TOOL UP XÀO] BẮT ĐẦU CHU TRÌNH 1-CLICK</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ <b>Thời điểm:</b> {now_str}\n"
            f"👥 <b>Số lượng:</b> {len(channel_names)} kênh\n"
            f"🎯 <b>Danh sách:</b> {channels_str}\n"
            "🔄 <i>Tiến trình: Lấy nguồn ➔ Xào video ➔ Up TikTok Studio</i>\n"
            "━━━━━━━━━━━━━━━━━━━━━━"
        )
        res = self.send_message(msg)
        return res.get("success", False)

    def notify_channel_completed(
        self,
        channel_name: str,
        gpm_id: str,
        video_title: str,
        total_parts: int,
        uploaded_count: int,
        failed_count: int,
        schedule_details: Optional[List[Dict[str, Any]]] = None
    ) -> bool:
        """
        Send detailed success report when a channel finishes all parts.
        """
        _, _, settings = self._get_credentials()
        if not settings.get("notify_upload", True):
            return False

        now_str = datetime.datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
        status_icon = "🎉" if failed_count == 0 else "⚠️"
        status_text = "THÀNH CÔNG RỰC RỠ" if failed_count == 0 else "HOÀN TẤT VỚI MỘT SỐ CẢNH BÁO"

        parts_schedule_str = ""
        if schedule_details:
            lines = []
            for item in schedule_details:
                part_idx = item.get("part", 1)
                st = item.get("status", "success")
                time_info = item.get("time_str", "Đăng ngay")
                icon = "✅" if st == "success" else "❌"
                lines.append(f"  {icon} <b>Part {part_idx}:</b> <code>{time_info}</code>")
            parts_schedule_str = "\n".join(lines)
        else:
            parts_schedule_str = f"  ✅ Đã tải lên: {uploaded_count}/{total_parts} Part"

        msg = (
            f"{status_icon} <b>[BÁO CÁO KÊNH] {status_text}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📱 <b>Kênh TikTok:</b> <b>{html.escape(channel_name)}</b>\n"
            f"🔑 <b>GPM Profile:</b> <code>{html.escape(gpm_id)}</code>\n"
            f"🎬 <b>Video gốc:</b> {html.escape(video_title[:60])}...\n"
            f"📦 <b>Tổng Part:</b> {uploaded_count}/{total_parts} thành công\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ <b>Lịch đăng chi tiết:</b>\n{parts_schedule_str}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 <i>Thời gian hoàn tất: {now_str}</i>"
        )
        res = self.send_message(msg)
        return res.get("success", False)

    def notify_checkpoint_alert(
        self,
        channel_name: str,
        gpm_id: str,
        error_msg: str
    ) -> bool:
        """
        Urgent alert when TikTok requires manual re-login or cookie expires.
        """
        _, _, settings = self._get_credentials()
        if not settings.get("notify_error", True):
            return False

        now_str = datetime.datetime.now().strftime("%H:%M:%S - %d/%m/%Y")
        msg = (
            "🚨 <b>[CẢNH BÁO KHẨN CẤP] TIKTOK CHECKPOINT / HẾT HẠN COOKIE</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>Kênh gặp sự cố:</b> <b>{html.escape(channel_name)}</b>\n"
            f"🔑 <b>Mã GPM ID:</b> <code>{html.escape(gpm_id)}</code>\n"
            f"❌ <b>Chi tiết lỗi:</b> {html.escape(str(error_msg))}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💡 <b>Hành động yêu cầu:</b>\n"
            "👉 Vui lòng mở GPMLogin, truy cập TikTok Studio và đăng nhập lại ngay!\n"
            f"🕒 <i>Ghi nhận lúc: {now_str}</i>"
        )
        res = self.send_message(msg)
        return res.get("success", False)

    def notify_general_error(
        self,
        channel_name: str,
        step_name: str,
        error_msg: str
    ) -> bool:
        """Send error alert during any stage of the pipeline."""
        _, _, settings = self._get_credentials()
        if not settings.get("notify_error", True):
            return False

        now_str = datetime.datetime.now().strftime("%H:%M:%S")
        msg = (
            "❌ <b>[SỰ CỐ CHU TRÌNH] LỖI THỰC THI</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📱 <b>Kênh:</b> <b>{html.escape(channel_name)}</b>\n"
            f"⚙️ <b>Giai đoạn lỗi:</b> {html.escape(step_name)}\n"
            f"⚠️ <b>Nội dung lỗi:</b> <code>{html.escape(str(error_msg)[:300])}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 <i>Thời điểm: {now_str}</i>"
        )
        res = self.send_message(msg)
        return res.get("success", False)


# Singleton instance
telegram_notifier = TelegramNotifier()


def send_telegram_msg(msg: str, is_error: bool = False):
    """Gửi thông báo Telegram bất đồng bộ (tôn trọng cấu hình notify_error)."""
    import threading
    if is_error:
        try:
            from config.settings import load_app_settings
            if not load_app_settings().get("notify_error", True):
                return
        except Exception:
            pass

    def _bg():
        try:
            telegram_notifier.send_message(str(msg or ""))
        except Exception:
            pass

    threading.Thread(target=_bg, daemon=True).start()
