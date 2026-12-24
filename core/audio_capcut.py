"""
Audio Filter Pipeline - Chuẩn CapCut 20dB Limiter Chống Vỡ Tiếng
Kế thừa và tối ưu hóa từ Mercedes Video Engine.

Bộ lọc âm thanh:
- volume=1.8 (Khuếch đại âm lượng to rõ chuẩn TikTok/CapCut)
- acompressor=threshold=0.089:ratio=5:attack=20:release=250 (Nén dải động, đẩy các tiếng nhỏ lên)
- asoftclip=type=tanh (Cắt mềm sóng âm chống biến dạng sóng vuông)
- alimiter=level_in=1:level_out=0.95:limit=0.95:attack=5:release=50 (Giới hạn đỉnh tuyệt đối, triệt tiêu rè hoàn toàn)
"""

from typing import Optional, List


CAPCUT_LIMITER_FILTER = (
    "volume=1.8,"
    "acompressor=threshold=0.089:ratio=5:attack=20:release=250,"
    "asoftclip=type=tanh,"
    "alimiter=level_in=1:level_out=0.95:limit=0.95:attack=5:release=50"
)


def get_capcut_audio_filter() -> str:
    """Trả về chuỗi filter âm thanh chuẩn CapCut 20dB Limiter chống méo tiếng."""
    return CAPCUT_LIMITER_FILTER


def build_audio_filter_chain(
    enable_limiter: bool = True,
    enable_pitch: bool = False,
    pitch_factor: float = 1.04,
    speed_factor: float = 1.0,
    bgm_path: Optional[str] = None,
    bgm_volume: float = 0.15
) -> str:
    """
    Xây dựng chuỗi bộ lọc âm thanh hoàn chỉnh cho FFmpeg (-af).
    
    Tham số:
    - enable_limiter: Bật bộ lọc CapCut Limiter 20dB chống rè
    - enable_pitch: Bật biến điệu Pitch nhẹ (+4%) lách bản quyền âm thanh
    - pitch_factor: Hệ số pitch (mặc định 1.04)
    - speed_factor: Hệ số gia tốc (ví dụ 1.05x)
    - bgm_path: Đường dẫn file nhạc nền trộn thêm (nếu có)
    - bgm_volume: Tỷ lệ âm lượng nhạc nền
    """
    filters: List[str] = []

    # 1. Biến điệu Pitch (asetrate + aresample + atempo bù trừ để giữ nguyên thời lượng)
    if enable_pitch and pitch_factor != 1.0:
        rate = int(48000 * pitch_factor)
        tempo_comp = 1.0 / pitch_factor
        filters.append(f"asetrate={rate},aresample=48000,atempo={tempo_comp:.4f}")

    # 2. Gia tốc tốc độ (atempo)
    if speed_factor != 1.0:
        filters.append(f"atempo={speed_factor:.4f}")

    # 3. CapCut Limiter 20dB chống rè
    if enable_limiter:
        filters.append(CAPCUT_LIMITER_FILTER)

    return ",".join(filters) if filters else "anull"
