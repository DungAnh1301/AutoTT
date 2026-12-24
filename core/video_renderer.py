# -*- coding: utf-8 -*-
"""
Mercedes 9:16 Render Engine for AutoTT (`core/mercedes_render.py`) — Upgraded post 3-AI Audit:
1. Windowed Silence Detection: Probes ONLY ±6s windows around planned cut points (<0.3s total even on 2-hour videos!).
2. Unified AI Title Overlay: Draws the CLI-rewritten `display_title` onto the rounded Title Banner Card so Video Hook & TikTok Caption match 100%!
3. Guaranteed `try...finally` Raw & Temp Cleanup: Zero disk leaks even if FFmpeg fails or cancels mid-render!
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageColor, ImageDraw, ImageFont

from config.settings import OUTPUTS_DIR, TEMP_DIR
from core.ai_title_writer import resolve_prefetched_caption_pack, sanitize_caption_line
from core.audio_capcut import get_capcut_audio_filter
from core.gpu_checker import (
    get_gpu_hardware_name,
    get_preferred_video_encoder_with_reason,
    resolve_ffmpeg_binary,
    resolve_ffprobe_binary,
)

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

COLOR_PRESETS: Dict[str, str] = {
    "Gốc (Không chỉnh màu)": "",
    "Tươi màu & Sắc nét": "eq=saturation=1.14:contrast=1.06:brightness=0.015,unsharp=5:5:0.85:5:5:0.0",
    "Làm sắc nét (Sharpen)": "unsharp=5:5:1.0:5:5:0.0",
    "Ấm màu Điện ảnh (Warm)": "colorbalance=rs=0.06:gs=0.02:bs=-0.05,eq=saturation=1.10:contrast=1.05",
    "Lạnh màu Hiện đại (Cool)": "colorbalance=rs=-0.04:gs=0.01:bs=0.06,eq=saturation=1.08:contrast=1.05",
    "Tăng tương phản (Punchy)": "eq=contrast=1.14:saturation=1.12:gamma=0.98",
}


def format_part_badge(part_fmt: str, idx: int) -> str:
    """Định dạng nhãn Part theo mẫu người dùng nhập (VD: 'Part' -> 'Part 2', 'Phần' -> 'Phần 2', '#'/'#1' -> '#2', 'part' -> 'part2')."""
    raw = str(part_fmt or "").strip()
    if not raw:
        return f"Part {idx}"
    m_num = re.match(r"^(.*?)(\d+)$", raw)
    if m_num:
        return f"{m_num.group(1)}{idx}"
    if raw in ("#", "P", "p", "part"):
        return f"{raw}{idx}"
    return f"{raw} {idx}"


def ffprobe_media_info(video_path: str) -> Dict[str, Any]:
    ffprobe_bin = resolve_ffprobe_binary()
    default_info = {"duration": 0.0, "width": 1920, "height": 1080, "has_audio": True, "has_video": False}
    if not video_path or not os.path.isfile(video_path):
        return default_info
    cmd = [
        ffprobe_bin, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", video_path,
    ]
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=12, creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return default_info
        data = json.loads(res.stdout)
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        w, h = 1920, 1080
        has_v = False
        has_a = False
        for s in data.get("streams") or []:
            ctype = s.get("codec_type")
            if ctype == "video" and not has_v:
                has_v = True
                w = int(s.get("width") or 1920)
                h = int(s.get("height") or 1080)
                if dur <= 0 and s.get("duration"):
                    dur = float(s["duration"])
            elif ctype == "audio":
                has_a = True
        return {"duration": dur, "width": w, "height": h, "has_audio": has_a, "has_video": has_v}
    except Exception:
        return default_info


def probe_silences_around_boundaries(
    video_path: str,
    approx_boundaries: List[float],
    total_duration: float,
    half_window: float = 6.0,
) -> List[float]:
    """
    Quét `silencedetect` siêu tốc CHỈ trong các cửa sổ hẹp ±6s quanh các điểm cắt dự kiến (đã gộp chồng lấn).
    Giảm thời gian giải mã âm thanh từ 6-10s xuống ~0.2s và hỗ trợ chính xác cả video dài 1-2 tiếng!
    """
    if not approx_boundaries or total_duration <= 20.0:
        return []
    ffmpeg_bin = resolve_ffmpeg_binary()

    # Xây dựng & gộp các khoảng [lo, hi] chồng nhau
    raw_spans = sorted(
        (max(0.0, b - half_window), min(total_duration, b + half_window))
        for b in approx_boundaries
        if 5.0 < b < (total_duration - 5.0)
    )
    if not raw_spans:
        return []

    merged: List[Tuple[float, float]] = [raw_spans[0]]
    for lo, hi in raw_spans[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + 2.0:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))

    mids: List[float] = []
    for lo, hi in merged:
        span_len = max(1.0, hi - lo)
        cmd = [
            ffmpeg_bin, "-hide_banner",
            "-ss", f"{lo:.2f}",
            "-t", f"{span_len:.2f}",
            "-i", video_path,
            "-vn", "-af", "silencedetect=noise=-30dB:d=0.30",
            "-f", "null", "-",
        ]
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, creationflags=CREATE_NO_WINDOW,
            )
            starts: List[float] = []
            for line in (res.stderr or "").splitlines():
                if "silence_start:" in line:
                    try:
                        starts.append(float(line.split("silence_start:")[1].strip().split()[0]))
                    except Exception:
                        pass
                elif "silence_end:" in line and starts:
                    try:
                        end_rel = float(line.split("silence_end:")[1].strip().split()[0])
                        s_rel = starts.pop(0)
                        mids.append(lo + (s_rel + end_rel) * 0.5)
                    except Exception:
                        pass
        except Exception:
            continue
    return sorted(mids)


def _parse_split_count(raw_spec: str) -> int:
    s = str(raw_spec or "3").strip()
    if "~" in s or "-" in s:
        sep = "~" if "~" in s else "-"
        parts = s.split(sep, 1)
        try:
            lo = max(1, int(parts[0].strip()))
            hi = max(lo, int(parts[1].strip()))
            return random.randint(lo, hi)
        except Exception:
            return 3
    try:
        return max(1, int(s))
    except Exception:
        return 3


def _snap_to_silence(target_t: float, silences: List[float], min_t: float, max_t: float, window: float = 4.5) -> float:
    if not silences:
        return target_t
    near = [s for s in silences if max(min_t, target_t - window) <= s <= min(max_t, target_t + window)]
    if not near:
        return target_t
    return min(near, key=lambda x: abs(x - target_t))


def plan_mercedes_cuts(
    video_path: str,
    total_duration: float,
    split_mode: str = "sub_60s",
    split_count_spec: str = "3~5",
) -> List[Tuple[float, float]]:
    dur = max(1.0, float(total_duration))
    mode = (split_mode or "sub_60s").strip().lower()
    if mode == "single" or dur <= 63.0:
        return [(0.0, dur)]

    target_parts = _parse_split_count(split_count_spec)
    if target_parts <= 1:
        return [(0.0, dur)]

    # Bước 1: Tính các điểm cắt dự kiến để quét silence cửa sổ hẹp
    approx_points: List[float] = []
    if mode == "sub_60s":
        ideal = dur / target_parts
        step_est = 55.5 if ideal >= 54.0 else ideal
        for idx in range(1, target_parts + 1):
            pt = idx * step_est
            if pt < dur - 8.0:
                approx_points.append(pt)
    else:
        step_est = dur / target_parts
        for idx in range(1, target_parts):
            approx_points.append(idx * step_est)

    silences = probe_silences_around_boundaries(video_path, approx_points, dur, half_window=6.0)
    cuts: List[Tuple[float, float]] = []

    if mode == "sub_60s":
        ideal = dur / target_parts
        curr = 0.0
        for idx in range(target_parts):
            rem = dur - curr
            if rem < 12.0:
                break
            if ideal >= 54.0:
                raw_len = random.uniform(52.0, min(58.5, rem))
                cand_end = min(dur, curr + raw_len)
                cand_end = _snap_to_silence(cand_end, silences, curr + 38.0, min(dur, curr + 59.2))
            else:
                parts_left = target_parts - idx
                raw_len = rem / parts_left
                cand_end = dur if parts_left == 1 else _snap_to_silence(curr + raw_len, silences, curr + 12.0, dur - 10.0)

            if (dur - cand_end) < 10.0 and idx == target_parts - 1 and cand_end <= curr + 59.5:
                cand_end = dur
            if cand_end - curr < 10.0:
                if cuts:
                    prev_s, _ = cuts[-1]
                    if dur - prev_s <= 65.0:
                        cuts[-1] = (prev_s, dur)
                break
            cuts.append((round(curr, 3), round(cand_end, 3)))
            curr = cand_end
        return cuts or [(0.0, min(dur, 58.0))]

    step = dur / target_parts
    curr = 0.0
    for idx in range(target_parts):
        if idx == target_parts - 1:
            t1 = dur
        else:
            raw_end = (idx + 1) * step
            t1 = _snap_to_silence(raw_end, silences, curr + max(12.0, step * 0.65), dur - 10.0)
        if t1 > curr + 3.0:
            cuts.append((round(curr, 3), round(t1, 3)))
            curr = t1
    return cuts or [(0.0, dur)]


def _pick_multinational_font(text: str, country_code: str, size: int) -> ImageFont.FreeTypeFont:
    fonts_dir = Path("C:/Windows/Fonts")
    cc = (country_code or "US").strip().upper()
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", text) or cc in ("JP", "CN", "TW"):
        candidates = ["YuGothB.ttc", "msgothic.ttc", "msyhbd.ttc"]
    elif re.search(r"[\uac00-\ud7af]", text) or cc == "KR":
        candidates = ["malgunbd.ttf", "malgun.ttf"]
    elif re.search(r"[\u0e00-\u0e7f]", text) or cc == "TH":
        candidates = ["leelawdb.ttf", "tahomabd.ttf"]
    elif re.search(r"[\u0600-\u06ff]", text) or cc in ("SA", "PK", "AE"):
        candidates = ["tahomabd.ttf", "arialbd.ttf", "segoeui.ttf"]
    elif re.search(r"[\u0400-\u04ff]", text) or cc in ("RU", "UA"):
        candidates = ["seguibl.ttf", "segoeuib.ttf", "arialbd.ttf"]
    elif re.search(r"[àáảãạăắằẳẵặâấầẩẫậđèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵąęśćżźńł]", text, re.I) or cc in ("VN", "PL", "BL"):
        candidates = ["segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"]
    else:
        candidates = ["segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"]

    candidates.extend(["segoeuib.ttf", "arialbd.ttf", "tahomabd.ttf"])
    for fname in candidates:
        p = fonts_dir / fname
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_balanced_two_lines(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> List[str]:
    clean = " ".join(text.split()).strip()
    if not clean:
        return []
    bb = font.getbbox(clean)
    if (bb[2] - bb[0]) <= max_w:
        return [clean]

    words = clean.split(" ")
    if len(words) >= 2:
        best_pair = None
        best_diff = 10**9
        for i in range(1, len(words)):
            l1 = " ".join(words[:i])
            l2 = " ".join(words[i:])
            w1 = font.getbbox(l1)[2] - font.getbbox(l1)[0]
            w2 = font.getbbox(l2)[2] - font.getbbox(l2)[0]
            if w1 <= max_w and w2 <= max_w:
                diff = abs(w1 - w2)
                if diff < best_diff:
                    best_diff = diff
                    best_pair = [l1, l2]
        if best_pair:
            return best_pair

    mid = len(clean) // 2
    split_pos = clean.rfind(" ", 0, mid + 10)
    if split_pos <= 0:
        split_pos = mid
    l1 = clean[:split_pos].strip()
    l2 = clean[split_pos:].strip()
    if len(l2) > 36:
        l2 = l2[:34].rstrip() + "…"
    return [l1, l2] if l1 else [l2]


def create_overlay_png(
    out_png: Path,
    canvas_w: int,
    canvas_h: int,
    fg_h: int,
    title_text: str,
    part_label: str,
    country_code: str,
    show_header: bool,
    header_bg_hex: str,
    header_fg_hex: str,
    show_part: bool,
    part_bg_hex: str,
    part_fg_hex: str,
    sharp_box: bool = True,
    header_y_pct: float = -1.0,
    part_y_pct: float = -1.0,
    header_font_size: int = 52,
    part_font_size: int = 68,
) -> bool:
    if not show_header and not show_part:
        return False

    img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    eff_fg_h = min(canvas_h, fg_h)
    v_top = max(0, (canvas_h - eff_fg_h) // 2)
    v_bot = min(canvas_h, (canvas_h + eff_fg_h) // 2)

    def _rgb(hex_str: str, fallback: Tuple[int, int, int]) -> Tuple[int, int, int]:
        try:
            return ImageColor.getrgb(hex_str.strip())
        except Exception:
            return fallback

    def _safe_fg(bg_rgb: Tuple[int, int, int], raw_fg_hex: str) -> Tuple[int, int, int]:
        fg_rgb = _rgb(raw_fg_hex, (255, 255, 255))
        # Chỉ tự đảo màu nếu màu chữ trùng khít màu nền (cách nhau < 25 điểm RGB) để luôn tôn trọng màu chữ người dùng chọn!
        dist = abs(bg_rgb[0] - fg_rgb[0]) + abs(bg_rgb[1] - fg_rgb[1]) + abs(bg_rgb[2] - fg_rgb[2])
        if dist < 25:
            lum_bg = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
            return (15, 23, 42) if lum_bg > 150 else (255, 255, 255)
        return fg_rgb

    drawn_any = False
    box_rad = 0 if sharp_box else 20

    if show_header and title_text.strip():
        clean_t = re.sub(r"#\S+", "", title_text).strip() or title_text.strip()
        if len(clean_t) > 76:
            clean_t = clean_t[:74].rsplit(" ", 1)[0] + "…"
        max_text_w = canvas_w - 148
        f_sz = max(28, min(88, int(header_font_size or 52)))
        font_h = _pick_multinational_font(clean_t, country_code, f_sz)
        lines = _wrap_balanced_two_lines(clean_t, font_h, max_text_w)
        if lines:
            metrics = []
            max_lw = 0
            for ln in lines:
                bb = font_h.getbbox(ln)
                lw, lh = bb[2] - bb[0], bb[3] - bb[1]
                metrics.append((ln, lw, lh, bb[0], bb[1]))
                max_lw = max(max_lw, lw)

            spacing = 14
            total_th = sum(m[2] for m in metrics) + spacing * (len(metrics) - 1)
            pad_x, pad_y = 44, 24
            min_card_w = int(canvas_w * 0.86) if sharp_box else 0
            card_w = min(canvas_w - 76, max(min_card_w, max_lw + pad_x * 2))
            card_h = total_th + pad_y * 2
            card_x = (canvas_w - card_w) // 2

            if header_y_pct is not None and 0.0 <= float(header_y_pct) <= 0.92:
                card_y = max(20, min(canvas_h - card_h - 20, int(canvas_h * float(header_y_pct))))
            elif v_top >= card_h + 90:
                card_y = max(135, (v_top - card_h) // 2 + 12)
            else:
                card_y = 140

            bg_c = _rgb(header_bg_hex, (5, 110, 217))
            fg_c = _safe_fg(bg_c, header_fg_hex)
            if box_rad > 0:
                draw.rounded_rectangle([card_x, card_y, card_x + card_w, card_y + card_h], radius=box_rad, fill=bg_c + (248,))
            else:
                draw.rectangle([card_x, card_y, card_x + card_w, card_y + card_h], fill=bg_c + (255,))

            cy = card_y + pad_y
            for ln, lw, lh, ox, oy in metrics:
                lx = card_x + (card_w - lw) // 2 - ox
                draw.text((lx, cy - oy), ln, font=font_h, fill=fg_c + (255,))
                cy += lh + spacing
            drawn_any = True

    if show_part and part_label.strip():
        pf_sz = max(30, min(110, int(part_font_size or (68 if sharp_box else 56))))
        font_p = _pick_multinational_font(part_label, "US", pf_sz)
        bb = font_p.getbbox(part_label)
        pw, ph = bb[2] - bb[0], bb[3] - bb[1]
        pad_px = 46 if sharp_box else 34
        pad_py = 28 if sharp_box else 14
        box_w = pw + pad_px * 2
        box_h = ph + pad_py * 2
        bx = (canvas_w - box_w) // 2

        bot_space = canvas_h - v_bot
        if part_y_pct is not None and 0.0 <= float(part_y_pct) <= 0.95:
            by = max(20, min(canvas_h - box_h - 20, int(canvas_h * float(part_y_pct))))
        elif bot_space >= box_h + 100:
            by = v_bot + int((bot_space - box_h) * 0.52)
        else:
            by = canvas_h - box_h - 155

        p_bg = _rgb(part_bg_hex, (5, 110, 217))
        p_fg = _safe_fg(p_bg, part_fg_hex)
        p_rad = 0 if sharp_box else 16
        if p_rad > 0:
            draw.rounded_rectangle([bx, by, bx + box_w, by + box_h], radius=p_rad, fill=p_bg + (235,))
        else:
            draw.rectangle([bx, by, bx + box_w, by + box_h], fill=p_bg + (255,))
        draw.text((bx + (box_w - pw) // 2 - bb[0], by + pad_py - bb[1]), part_label, font=font_p, fill=p_fg + (255,))
        drawn_any = True

    if drawn_any:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(out_png))
    return drawn_any


ASPECT_DIMENSIONS = {
    "9:16 (1080x1920)": (1080, 1920),
    "3:4 (1080x1440)": (1080, 1440),
    "4:5 (1080x1350)": (1080, 1350),
    "1:1 (1080x1080)": (1080, 1080),
    "16:9 (1920x1080)": (1920, 1080),
}


def parse_aspect_dimensions(aspect_str: str) -> Tuple[int, int]:
    s = str(aspect_str or "").strip()
    if s in ASPECT_DIMENSIONS:
        return ASPECT_DIMENSIONS[s]
    if "3:4" in s:
        return (1080, 1440)
    if "4:5" in s:
        return (1080, 1350)
    if "1:1" in s:
        return (1080, 1080)
    if "16:9" in s:
        return (1920, 1080)
    return (1080, 1920)


def render_youtube_job(
    job_info: Dict[str, Any],
    raw_video_path: str,
    render_cfg: Dict[str, Any],
    output_base_dir: Optional[str | Path] = None,
    log_func: Optional[Callable[[str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    cleanup_raw_after: bool = True,
    on_render_started: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    def _log(msg: str):
        if log_func:
            log_func(msg)

    job_folder: Optional[Path] = None
    try:
        ffmpeg_bin = resolve_ffmpeg_binary()
        media = ffprobe_media_info(raw_video_path)
        dur = float(media["duration"] or 0.0)
        src_w = max(2, int(media["width"] or 1920))
        src_h = max(2, int(media["height"] or 1080))

        if dur <= 0.5 or not media["has_video"]:
            return {"success": False, "message": "File video tải về bị lỗi hoặc không có hình ảnh!"}

        ma_note = str(job_info.get("account_note") or "NoNote").strip()
        safe_note = re.sub(r'[\\/*?:"<>|]', "_", ma_note).strip() or "Account"
        vid = re.sub(r"[^A-Za-z0-9_-]", "", str(job_info.get("video_id") or "vid"))
        orig_title = str(job_info.get("title_original") or vid).strip()
        country_code = str(job_info.get("country_code") or "US").strip().upper()
        custom_tags = str(job_info.get("default_hashtags") or "").strip()

        split_mode = str(render_cfg.get("split_mode") or "sub_60s")
        split_count_spec = str(render_cfg.get("split_count") or "3~5")

        _t_cut = time.monotonic()
        _log(f"✂️ [{ma_note}] Đang phân tích nhịp nghỉ âm thanh & chia Part ({dur:.0f}s)...")
        cuts = plan_mercedes_cuts(
            video_path=raw_video_path,
            total_duration=dur,
            split_mode=split_mode,
            split_count_spec=split_count_spec,
        )
        total_parts = len(cuts)
        _log(f"✂️ [{ma_note}] Chốt {total_parts} Part (mất {time.monotonic() - _t_cut:.1f}s)")

        # Lấy gói Tiêu đề đã Prefetch ngầm bằng CLI Local (tuân thủ chính xác 100% số Timeout cài ở Tab Hệ Thống!)
        from config.settings import load_app_settings as _load_app_cfg
        ai_mode = str(render_cfg.get("ai_title_mode") or "keep_original")
        cli_wait_sec = max(5.0, float(_load_app_cfg().get("cli_timeout_sec", 22) or 22))
        pack = resolve_prefetched_caption_pack(
            original_title=orig_title,
            country_code=country_code,
            custom_hashtags=custom_tags,
            ai_mode=ai_mode,
            video_id=vid,
            wait_timeout=cli_wait_sec,
            log_func=_log,
        )
        display_title = pack["display_title"]
        caption_full = pack["full_caption"]
        if pack.get("engine_used") and pack["engine_used"] != "keep_original":
            _log(f"✨ [{ma_note}] Tiêu đề CLI ({pack['engine_used']}): {display_title[:65]}")

        safe_caption_stem = sanitize_caption_line(caption_full)[:135].strip().rstrip(".")
        if not safe_caption_stem:
            safe_caption_stem = f"Video {vid}"

        out_root = Path(output_base_dir or OUTPUTS_DIR)
        job_folder = out_root / safe_note / vid
        job_folder.mkdir(parents=True, exist_ok=True)

        def _write_state_atomic(st_dict: Dict[str, Any]):
            if not state_file:
                return
            try:
                tmp_st = state_file.with_suffix(".json.tmp")
                tmp_st.write_text(json.dumps(st_dict, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(str(tmp_st), str(state_file))
            except Exception:
                pass

        # Tính trước danh sách tên file chuẩn cho tất cả Part 1..N để luồng Đăng gối đầu biết trước cấu trúc ngay từ giây 0!
        clean_stem_for_file = re.sub(r"(?i)\bpart\s*\d+\b", "", safe_caption_stem).strip(" -|—") if total_parts > 1 else safe_caption_stem
        clean_stem_for_file = re.sub(r"\s{2,}", " ", clean_stem_for_file).strip() or f"Video {vid}"
        expected_part_names = [
            f"{clean_stem_for_file}{f' Part {i}' if total_parts > 1 else ''}.mp4"
            for i in range(1, total_parts + 1)
        ]

        render_finished_ok = False
        render_was_cancelled = False
        state_file = job_folder / "render_state.json"
        _write_state_atomic({
            "status": "rendering",
            "completed_count": 0,
            "target_count": total_parts,
            "expected_files": expected_part_names,
        })
        if callable(on_render_started):
            try:
                on_render_started(str(job_folder.resolve()))
            except Exception:
                pass

        (job_folder / "video_info.txt").write_text(
            f"{ma_note}\n{total_parts}\n{caption_full}\n{orig_title}\n",
            encoding="utf-8",
        )

        TW, TH = parse_aspect_dimensions(render_cfg.get("aspect") or "9:16 (1080x1920)")
        speed_str = str(render_cfg.get("speed_mode") or "1.05x")
        speed_val = 1.15 if "1.15" in speed_str else (1.05 if "1.05" in speed_str else 1.0)
        bg_style = str(render_cfg.get("bg_style") or "Mờ Zoom (Blur)")
        blur_zoom = float(render_cfg.get("blur_zoom_val") or 1.0)
        _raw_co = render_cfg.get("center_offset")
        center_offset = 0.5 if _raw_co is None or _raw_co == "" else float(_raw_co)
        color_preset_name = str(render_cfg.get("color_preset") or "Tươi màu & Sắc nét")
        color_filter = COLOR_PRESETS.get(color_preset_name, "")
        force_cpu = bool(render_cfg.get("force_cpu", False))

        enc_type, _enc_args, enc_reason = get_preferred_video_encoder_with_reason(ffmpeg_bin, force_cpu=force_cpu)
        use_gpu = enc_type != "cpu"
        if use_gpu:
            enc_label = {
                "nvenc": "GPU NVIDIA NVENC",
                "amf": "GPU AMD AMF",
                "qsv": "GPU Intel QSV",
            }.get(enc_type, f"GPU {enc_type.upper()}")
            _log(f"🚀 [{ma_note}] Render {total_parts} Part bằng {enc_label} ({get_gpu_hardware_name() or enc_type})...")
        else:
            reason_txt = f" ({enc_reason})" if enc_reason else ""
            _log(f"🎬 [{ma_note}] Render {total_parts} Part bằng CPU libx264{reason_txt}...")

        is_crop_fill = "Cắt tràn" in bg_style or not bool(render_cfg.get("blur_bg", True))
        vx_pct = float(render_cfg.get("video_x_pct") or 0.0)
        vy_pct = float(render_cfg.get("video_y_pct") or 0.0)
        if is_crop_fill:
            fg_w, fg_h = TW, TH
            ov_x, ov_y = 0, 0
        else:
            fit_s = min(TW / src_w, TH / src_h)
            sx_pct = float(render_cfg.get("video_scale_x") or 0.0)
            sy_pct = float(render_cfg.get("video_scale_y") or 0.0)
            if sx_pct <= 0:
                sx_pct = blur_zoom * 100.0
            if sy_pct <= 0:
                sy_pct = blur_zoom * 100.0
            fg_w = max(2, int(src_w * fit_s * (sx_pct / 100.0)) // 2 * 2)
            fg_h = max(2, int(src_h * fit_s * (sy_pct / 100.0)) // 2 * 2)
            ov_x = int(round((TW - fg_w) / 2.0 + vx_pct * TW))
            ov_y = int(round((TH - fg_h) / 2.0 + vy_pct * TH))

        rendered_parts: List[Dict[str, Any]] = []

        for idx, (t0, t1) in enumerate(cuts, start=1):
            if is_cancelled and is_cancelled():
                render_was_cancelled = True
                return {"success": False, "cancelled": True, "message": "Đã dừng Render."}

            part_suffix = f" Part {idx}" if total_parts > 1 else ""
            # Chống xung đột tên file khi tiêu đề gốc chứa sẵn 'Part 2' hoặc 'P2' (tránh Uploader bắt nhầm số Part!)
            clean_stem_for_file = re.sub(r"(?i)\bpart\s*\d+\b", "", safe_caption_stem).strip(" -|—") if total_parts > 1 else safe_caption_stem
            clean_stem_for_file = re.sub(r"\s{2,}", " ", clean_stem_for_file).strip() or f"Video {vid}"
            final_name = f"{clean_stem_for_file}{part_suffix}.mp4"
            final_path = job_folder / final_name
            tmp_ascii_path = job_folder / f".tmp_render_p{idx:02d}.mp4"

            b_style = str(render_cfg.get("banner_style") or "sharp_sync")
            is_sharp = b_style != "rounded"
            hdr_hex = str(render_cfg.get("header_bg_color") or "#056ED9")
            p_fmt = str(render_cfg.get("part_fmt") or ("part" if is_sharp else "Part"))
            part_badge = format_part_badge(p_fmt, idx) if (total_parts > 1 and render_cfg.get("show_part", True)) else ""

            part_bg = str(render_cfg.get("part_bg_color") or hdr_hex or "#056ED9")
            overlay_png = TEMP_DIR / f"ov_{safe_note}_{vid}_p{idx}_{os.getpid()}.png"
            has_overlay = create_overlay_png(
                out_png=overlay_png,
                canvas_w=TW,
                canvas_h=TH,
                fg_h=min(TH, fg_h),
                title_text=display_title,
                part_label=part_badge,
                country_code=country_code,
                show_header=bool(render_cfg.get("show_header", True)),
                header_bg_hex=hdr_hex,
                header_fg_hex=str(render_cfg.get("header_text_color") or "#FFFFFF"),
                show_part=bool(part_badge),
                part_bg_hex=part_bg,
                part_fg_hex=str(render_cfg.get("part_text_color") or render_cfg.get("header_text_color") or "#FFFFFF"),
                sharp_box=is_sharp,
                header_y_pct=float(render_cfg.get("header_y_pct", -1.0)),
                part_y_pct=float(render_cfg.get("part_y_pct", -1.0)),
                header_font_size=int(render_cfg.get("header_font_size", 52) or 52),
                part_font_size=int(render_cfg.get("part_font_size", 68) or 68),
            )

            raw_seg_dur = max(1.0, t1 - t0)
            out_seg_dur = raw_seg_dur / speed_val

            fg_chain = f"[orig]scale={fg_w}:{fg_h}:flags=lanczos[fg]"

            if is_crop_fill:
                scale_f = max(TW / src_w, TH / src_h)
                sw = max(TW, int(src_w * scale_f) // 2 * 2)
                sh = max(TH, int(src_h * scale_f) // 2 * 2)
                crop_x = max(0, min(sw - TW, int(center_offset * sw - TW / 2)))
                crop_y = max(0, (sh - TH) // 2)
                v_chain = f"[0:v]scale={sw}:{sh},crop={TW}:{TH}:{crop_x}:{crop_y},setsar=1"
            elif "Đen" in bg_style:
                v_chain = (
                    f"color=c=black:s={TW}x{TH}[bg];"
                    f"[0:v]split[orig][_unused];[_unused]nullsink;{fg_chain};"
                    f"[bg][fg]overlay={ov_x}:{ov_y}:shortest=1,setsar=1"
                )
            else:
                # Tối ưu 36x tốc độ: thu nền mờ xuống 1/6 kích thước trước khi boxblur rồi phóng mượt lại TWxTH
                bw = max(160, (TW // 6) // 2 * 2)
                bh = max(160, (TH // 6) // 2 * 2)
                v_chain = (
                    f"[0:v]split[orig][bgsrc];"
                    f"[bgsrc]scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=fast_bilinear,"
                    f"crop={bw}:{bh},boxblur=6:2,scale={TW}:{TH}:flags=bilinear,eq=brightness=-0.07[bg];"
                    f"{fg_chain};"
                    f"[bg][fg]overlay={ov_x}:{ov_y}:shortest=1,setsar=1"
                )

            post_v: List[str] = []
            if render_cfg.get("mirror", False):
                post_v.append("hflip")
            if color_filter:
                post_v.append(color_filter)
            elif render_cfg.get("quality_boost", True):
                post_v.append("unsharp=5:5:0.8:5:5:0.0")
            if speed_val > 1.0:
                post_v.append(f"setpts=PTS/{speed_val}")

            if post_v:
                v_chain += "," + ",".join(post_v)

            fc_parts: List[str] = []
            if has_overlay and overlay_png.is_file():
                fc_parts.append(f"{v_chain}[vbase]")
                fc_parts.append("[vbase][1:v]overlay=0:0,format=yuv420p[vout]")
            else:
                fc_parts.append(f"{v_chain},format=yuv420p[vout]")

            a_filters: List[str] = []
            if speed_val > 1.0:
                a_filters.append(f"atempo={speed_val}")
            if render_cfg.get("limiter_20db", True):
                a_filters.append(get_capcut_audio_filter())

            has_audio = bool(media.get("has_audio"))
            if has_audio:
                af_expr = ",".join(a_filters) if a_filters else "anull"
                fc_parts.append(f"[0:a]{af_expr}[aout]")

            def _build_ffmpeg_cmd(encoder_type: str) -> List[str]:
                cmd = [
                    ffmpeg_bin, "-hide_banner", "-y",
                    "-ss", f"{t0:.3f}",
                    "-t", f"{raw_seg_dur:.3f}",
                    "-i", raw_video_path,
                ]
                if has_overlay and overlay_png.is_file():
                    cmd += ["-i", str(overlay_png)]
                cmd += [
                    "-avoid_negative_ts", "make_zero",
                    "-map_metadata", "-1",
                    "-filter_complex", ";".join(fc_parts),
                    "-map", "[vout]",
                ]
                if has_audio:
                    cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k"]
                else:
                    cmd += ["-an"]

                if encoder_type == "nvenc":
                    cmd += [
                        "-r", "30",
                        "-c:v", "h264_nvenc", "-preset", "p2", "-rc", "vbr", "-cq", "28",
                        "-b:v", "2500k", "-maxrate", "3200k", "-bufsize", "6400k",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-g", "60",
                    ]
                elif encoder_type == "amf":
                    cmd += [
                        "-r", "30",
                        "-c:v", "h264_amf", "-quality", "speed", "-rc", "cbr",
                        "-b:v", "2500k", "-maxrate", "3200k", "-bufsize", "6400k",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-g", "60",
                    ]
                elif encoder_type == "qsv":
                    cmd += [
                        "-r", "30",
                        "-c:v", "h264_qsv", "-preset", "veryfast",
                        "-b:v", "2500k", "-maxrate", "3200k", "-bufsize", "6400k",
                        "-pix_fmt", "nv12", "-movflags", "+faststart", "-g", "60",
                    ]
                else:
                    cmd += [
                        "-r", "30",
                        "-c:v", "libx264", "-crf", "27", "-preset", "veryfast",
                        "-maxrate", "3200k", "-bufsize", "6400k",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-g", "60",
                    ]
                cmd += ["-loglevel", "error", "-progress", "pipe:1", "-nostats", "-t", f"{out_seg_dur:.3f}", str(tmp_ascii_path)]
                return cmd

            def _run_ffmpeg_with_progress(encoder_type: str) -> Tuple[int, str]:
                cmd = _build_ffmpeg_cmd(encoder_type)
                err_log_path = job_folder / f".ffmpeg_err_p{idx}.log"
                err_fh = open(err_log_path, "w", encoding="utf-8", errors="replace")
                proc: Optional[subprocess.Popen] = None
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=err_fh,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=CREATE_NO_WINDOW,
                    )
                    last_pct_logged = 0
                    cur_speed = ""
                    if proc.stdout:
                        for raw_line in proc.stdout:
                            if is_cancelled and is_cancelled():
                                try:
                                    proc.terminate()
                                    proc.wait(timeout=3)
                                except Exception:
                                    try:
                                        proc.kill()
                                        proc.wait(timeout=2)
                                    except Exception:
                                        pass
                                return -999, ""
                            ln = raw_line.strip()
                            if ln.startswith("speed="):
                                cur_speed = ln.split("=", 1)[1].strip()
                            elif ln.startswith("out_time_us="):
                                try:
                                    us = int(ln.split("=", 1)[1].strip())
                                    pct = int(min(99, max(0, (us / 1_000_000.0) / max(1.0, out_seg_dur) * 100)))
                                    if pct >= last_pct_logged + 25:
                                        last_pct_logged = (pct // 25) * 25
                                        spd_txt = f" ({cur_speed})" if cur_speed and cur_speed != "N/A" else ""
                                        _log(f"   ⏳ [{ma_note}] Part {idx}/{total_parts}: {last_pct_logged}%{spd_txt}...")
                                except Exception:
                                    pass
                    rc_val = proc.wait(timeout=900)
                except Exception as exc:
                    if proc:
                        try:
                            proc.kill()
                            proc.wait(timeout=2)
                        except Exception:
                            pass
                    return -1, str(exc)[:180]
                finally:
                    if proc and proc.stdout:
                        try:
                            proc.stdout.close()
                        except Exception:
                            pass
                    try:
                        err_fh.close()
                    except Exception:
                        pass
                err_tail = ""
                if err_log_path.is_file():
                    try:
                        lines = [l.strip() for l in err_log_path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
                        if lines:
                            err_tail = " | ".join(lines[-2:])[:220]
                    except Exception:
                        pass
                    try:
                        err_log_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                return rc_val, err_tail

            try:
                rc, ff_err = _run_ffmpeg_with_progress(enc_type)
                if rc == -999:
                    render_was_cancelled = True
                    return {"success": False, "cancelled": True, "message": "Đã dừng Render."}
                if (rc != 0 or not tmp_ascii_path.is_file() or tmp_ascii_path.stat().st_size < 15_000) and use_gpu:
                    reason = f" ({ff_err})" if ff_err else f" (exit {rc})"
                    _log(f"⚠️ [{ma_note}] GPU {enc_type.upper()} lỗi ở Part {idx}{reason} -> Chuyển sang CPU libx264 cứu hộ...")
                    rc, ff_err = _run_ffmpeg_with_progress("cpu")
                    if rc == -999:
                        render_was_cancelled = True
                        return {"success": False, "cancelled": True, "message": "Đã dừng Render."}
                if rc != 0:
                    err_detail = f": {ff_err}" if ff_err else ""
                    _log(f"❌ [{ma_note}] FFmpeg lỗi Part {idx}/{total_parts} (exit {rc}){err_detail}")
                    tmp_ascii_path.unlink(missing_ok=True)
                    _write_state_atomic({"status": "failed", "completed_count": len(rendered_parts), "target_count": total_parts})
                    return {"success": False, "message": f"FFmpeg lỗi Part {idx}/{total_parts} (exit {rc}){err_detail}"}
            finally:
                overlay_png.unlink(missing_ok=True)

            check_info = ffprobe_media_info(str(tmp_ascii_path))
            min_expected_dur = max(0.5, min(2.0, out_seg_dur * 0.5))
            if not check_info["has_video"] or check_info["duration"] < min_expected_dur:
                tmp_ascii_path.unlink(missing_ok=True)
                _write_state_atomic({"status": "failed", "completed_count": len(rendered_parts), "target_count": total_parts})
                return {
                    "success": False,
                    "message": f"Render Part {idx}/{total_parts} thất bại (ffprobe duration={check_info['duration']:.1f}s < {min_expected_dur:.1f}s)!",
                }

            if final_path.exists():
                final_path.unlink(missing_ok=True)
            os.replace(str(tmp_ascii_path), str(final_path))

            rendered_parts.append({
                "part_index": idx,
                "file_path": str(final_path.resolve()),
                "duration": float(check_info["duration"]),
            })
            _write_state_atomic({
                "status": "rendering",
                "completed_count": idx,
                "target_count": total_parts,
                "expected_files": expected_part_names,
            })
            _log(f"   ✅ [{ma_note}] Xong Part {idx}/{total_parts} ({check_info['duration']:.1f}s)")

        manifest = {
            "job_id": job_info.get("job_id"),
            "account_id": job_info.get("account_id"),
            "account_note": ma_note,
            "gpm_id": job_info.get("gpm_id") or "",
            "pinned_vpn_slug": job_info.get("pinned_vpn_slug") or "",
            "country_code": country_code,
            "youtube_channel_id": job_info.get("youtube_channel_id"),
            "video_id": vid,
            "title_original": orig_title,
            "display_title": display_title,
            "caption_final": caption_full,
            "total_parts": total_parts,
            "parts": rendered_parts,
        }
        (job_folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_state_atomic({"status": "finished", "completed_count": total_parts, "target_count": total_parts})
        render_finished_ok = True

        return {
            "success": True,
            "output_folder": str(job_folder.resolve()),
            "caption_final": caption_full,
            "display_title": display_title,
            "total_parts": total_parts,
            "parts": rendered_parts,
        }
    finally:
        # ĐÃ FIX: Bất kể thành công, lỗi giữa chừng hay bấm hủy đều dọn sạch file .tmp_, file raw YouTube và cập nhật render_state!
        if job_folder and job_folder.is_dir():
            for stale_tmp in list(job_folder.glob(".tmp_render_*")) + list(job_folder.glob(".ffmpeg_err_p*.log")):
                try:
                    stale_tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            if not locals().get("render_finished_ok", False):
                st_f = job_folder / "render_state.json"
                if st_f.is_file():
                    try:
                        st_status = "cancelled" if locals().get("render_was_cancelled", False) else "failed"
                        done_n = len(locals().get("rendered_parts", []) or [])
                        tot_n = int(locals().get("total_parts", 0) or 0)
                        tmp_st = st_f.with_suffix(".json.tmp")
                        tmp_st.write_text(
                            json.dumps({"status": st_status, "completed_count": done_n, "target_count": tot_n}, indent=2),
                            encoding="utf-8",
                        )
                        os.replace(str(tmp_st), str(st_f))
                    except Exception:
                        pass
        if cleanup_raw_after and raw_video_path and os.path.isfile(raw_video_path):
            try:
                os.remove(raw_video_path)
            except Exception:
                pass
