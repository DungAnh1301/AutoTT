"""
SRT Subtitle Helper - Cắt và Reset Mốc Thời Gian Phụ Đề Chuẩn Xác
Đảm bảo khi chia sang Part 2, Part 3..., thời gian phụ đề được lùi về 00:00:00 của từng Part.
"""

import os
import re
from pathlib import Path
from typing import List, Dict, Any, Optional


def parse_srt_time(time_str: str) -> float:
    """
    Chuyển đổi chuỗi mốc thời gian dạng HH:MM:SS,mmm hoặc HH:MM:SS.mmm thành số giây (float).
    Ví dụ: '00:01:23,450' -> 83.450
    """
    time_str = time_str.strip().replace(",", ".")
    parts = time_str.split(":")
    if len(parts) == 3:
        h, m, s = parts
        return float(h) * 3600 + float(m) * 60 + float(s)
    elif len(parts) == 2:
        m, s = parts
        return float(m) * 60 + float(s)
    return float(time_str)


def format_srt_time(seconds: float) -> str:
    """
    Chuyển đổi số giây thành định dạng SRT chuẩn: HH:MM:SS,mmm
    Ví dụ: 83.450 -> '00:01:23,450'
    """
    if seconds < 0:
        seconds = 0.0
    millis = int(round((seconds - int(seconds)) * 1000))
    if millis >= 1000:
        seconds += 1.0
        millis = 0
    total_seconds = int(seconds)
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    secs = total_seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def parse_srt_file(srt_path: str) -> List[Dict[str, Any]]:
    """
    Đọc và phân tích file SRT thành danh sách các khối phụ đề:
    [{'index': 1, 'start': float, 'end': float, 'text': str}, ...]
    """
    if not os.path.isfile(srt_path):
        return []

    content = ""
    for enc in ["utf-8-sig", "utf-8", "latin-1", "cp1252"]:
        try:
            with open(srt_path, "r", encoding=enc) as f:
                content = f.read()
            break
        except UnicodeDecodeError:
            continue

    if not content:
        return []

    # Chuẩn hóa xuống dòng
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", content.strip())
    subtitles = []

    time_pattern = re.compile(
        r"(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})"
    )

    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue

        # Tìm dòng thời gian
        time_line_idx = -1
        start_sec = None
        end_sec = None

        for idx, line in enumerate(lines):
            match = time_pattern.search(line)
            if match:
                time_line_idx = idx
                start_sec = parse_srt_time(match.group(1))
                end_sec = parse_srt_time(match.group(2))
                break

        if time_line_idx != -1 and start_sec is not None and end_sec is not None:
            text_lines = lines[time_line_idx + 1:]
            sub_text = "\n".join(text_lines).strip()
            if sub_text:
                subtitles.append({
                    "start": start_sec,
                    "end": end_sec,
                    "text": sub_text
                })

    return subtitles


def slice_and_reset_srt(
    input_srt_path: str,
    part_start_sec: float,
    part_end_sec: float,
    output_srt_path: str
) -> bool:
    """
    Cắt danh sách phụ đề trong khoảng [part_start_sec, part_end_sec] và
    LÙI MỐC THỜI GIAN VỀ 00:00:00 của Part đó.
    
    Ví dụ: Part 2 từ 180s đến 360s:
    - Subtitle gốc ở 185s -> lùi về 5s (00:00:05,000)
    - Subtitle gốc ở 240s -> lùi về 60s (00:01:00,000)
    
    Trả về True nếu có ít nhất 1 dòng sub hợp lệ được xuất ra.
    """
    subs = parse_srt_file(input_srt_path)
    if not subs:
        return False

    out_subs: List[Dict[str, Any]] = []

    for item in subs:
        s_orig = item["start"]
        e_orig = item["end"]

        # Kiểm tra sub có giao với khoảng của part không
        if e_orig <= part_start_sec or s_orig >= part_end_sec:
            continue

        # Tính toán mốc mới tương đối so với đầu Part
        new_start = max(0.0, s_orig - part_start_sec)
        new_end = min(part_end_sec - part_start_sec, e_orig - part_start_sec)

        # Bỏ qua sub quá ngắn (< 0.1s)
        if new_end - new_start < 0.1:
            continue

        out_subs.append({
            "start": new_start,
            "end": new_end,
            "text": item["text"]
        })

    if not out_subs:
        return False

    os.makedirs(os.path.dirname(os.path.abspath(output_srt_path)), exist_ok=True)

    with open(output_srt_path, "w", encoding="utf-8") as f:
        for idx, sub in enumerate(out_subs, start=1):
            s_str = format_srt_time(sub["start"])
            e_str = format_srt_time(sub["end"])
            f.write(f"{idx}\n{s_str} --> {e_str}\n{sub['text']}\n\n")

    return True


def escape_ffmpeg_sub_path(path: str) -> str:
    r"""
    Chuẩn hóa đường dẫn file SRT trên Windows cho FFmpeg filter `subtitles=filename=...`.
    Quy tắc:
    - Đổi tất cả dấu gạch chéo ngược '\' thành '/'
    - Escape dấu hai chấm ':' thành '\:'
    - Escape dấu ngoặc vuông và dấu nháy đơn
    """
    abs_path = str(Path(path).resolve()).replace("\\", "/")
    escaped = (
        abs_path
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )
    return escaped
