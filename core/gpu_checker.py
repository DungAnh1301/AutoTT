# -*- coding: utf-8 -*-
"""
GPU Checker & Hardware Encoder Optimizer
Triển khai nguyên lý: 'GPU FIRST, CPU FALLBACK' - Tự động 100%.

- Dò tìm card đồ họa (NVIDIA, AMD, Intel).
- Thử nghiệm nhanh bộ mã hóa phần cứng: h264_nvenc (NVIDIA), h264_amf (AMD), h264_qsv (Intel).
- Chỉ cache kết quả thành công để một lần probe lỗi tạm thời không ép cả phiên render sang CPU.
- Cung cấp tham số tối ưu cho từng encoder phần cứng hoặc CPU libx264 fallback.
"""

import os
import sys
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Tuple, List, Optional

_GLOBAL_NVENC_AVAILABLE: Optional[bool] = None
_GLOBAL_GPU_NAME: Optional[str] = None
_CACHED_FFMPEG_BIN: Optional[str] = None
_CACHED_FFPROBE_BIN: Optional[str] = None
# Cache theo đường dẫn ffmpeg: {ffmpeg_path: (encoder_type, display_name)}
_ENCODER_CACHE: Dict[str, Tuple[str, str]] = {}

_ENCODER_LABELS = {
    "nvenc": "NVIDIA NVENC",
    "amf": "AMD AMF",
    "qsv": "Intel Quick Sync (QSV)",
    "cpu": "CPU libx264",
}


def _binary_candidates(win_name: str) -> List[Path]:
    """Danh sách đường dẫn ưu tiên: binary đi kèm app (kể cả bản PyInstaller onedir) trước C:/ffmpeg."""
    dirs: List[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        meipass = Path(getattr(sys, "_MEIPASS", exe_dir / "_internal"))
        dirs += [
            exe_dir / "bin",
            meipass / "bin",
            exe_dir,
            meipass,
            exe_dir / "_internal" / "bin",
        ]
    else:
        app_dir = Path(__file__).resolve().parent.parent
        dirs += [app_dir / "bin", app_dir]

    env_dir = str(os.environ.get("AUTOTT_FFMPEG_DIR") or "").strip()
    if env_dir:
        dirs.insert(0, Path(env_dir))

    dirs += [
        Path("C:/ffmpeg/bin"),
        Path(sys.executable).resolve().parent,
        Path(sys.executable).resolve().parent / "Scripts",
    ]
    dirs += [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip()]

    out: List[Path] = []
    seen = set()
    for d in dirs:
        try:
            cand = (d / win_name)
            key = str(cand).lower()
            if key in seen:
                continue
            seen.add(key)
            if cand.is_file():
                out.append(cand)
        except Exception:
            pass
    return out


def resolve_ffmpeg_binary(name: str = "ffmpeg") -> str:
    """Tìm đường dẫn binary ffmpeg một cách tin cậy nhất (ưu tiên bản đi kèm ứng dụng)."""
    global _CACHED_FFMPEG_BIN
    if _CACHED_FFMPEG_BIN and os.path.isfile(_CACHED_FFMPEG_BIN):
        return _CACHED_FFMPEG_BIN

    clean_name = name.lower()
    if clean_name.endswith(".exe"):
        clean_name = clean_name[:-4]
    win_name = clean_name + (".exe" if os.name == "nt" else "")

    cands = _binary_candidates(win_name)
    if cands:
        _CACHED_FFMPEG_BIN = str(cands[0].resolve())
        return _CACHED_FFMPEG_BIN

    found = shutil.which(clean_name) or shutil.which(win_name)
    resolved = str(found) if found else clean_name
    _CACHED_FFMPEG_BIN = resolved
    return resolved


def resolve_ffprobe_binary(name: str = "ffprobe") -> str:
    """Tìm đường dẫn binary ffprobe một cách tin cậy nhất (ưu tiên bản đi kèm ứng dụng)."""
    global _CACHED_FFPROBE_BIN
    if _CACHED_FFPROBE_BIN and os.path.isfile(_CACHED_FFPROBE_BIN):
        return _CACHED_FFPROBE_BIN

    clean_name = name.lower()
    if clean_name.endswith(".exe"):
        clean_name = clean_name[:-4]
    win_name = clean_name + (".exe" if os.name == "nt" else "")

    cands = _binary_candidates(win_name)
    if cands:
        _CACHED_FFPROBE_BIN = str(cands[0].resolve())
        return _CACHED_FFPROBE_BIN

    found = shutil.which(clean_name) or shutil.which(win_name)
    resolved = str(found) if found else clean_name
    _CACHED_FFPROBE_BIN = resolved
    return resolved


def get_gpu_hardware_name() -> str:
    """Tự động phát hiện tên card đồ họa thực tế (NVIDIA, AMD, Intel) trên hệ thống."""
    global _GLOBAL_GPU_NAME
    if _GLOBAL_GPU_NAME is not None:
        return _GLOBAL_GPU_NAME

    try:
        if os.name == 'nt':
            cmd = ['powershell', '-NoProfile', '-Command', 'Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name']
            sub_flags = 0x08000000  # CREATE_NO_WINDOW
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, creationflags=sub_flags)
            if res.returncode == 0:
                names = [line.strip() for line in res.stdout.splitlines() if line.strip()]
                # Ưu tiên GPU NVIDIA
                nv = [n for n in names if any(k in n.lower() for k in ['nvidia', 'geforce', 'rtx', 'gtx', 'quadro', 'tesla'])]
                if nv:
                    _GLOBAL_GPU_NAME = nv[0]
                    return _GLOBAL_GPU_NAME
                amd = [n for n in names if any(k in n.lower() for k in ['amd', 'radeon'])]
                if amd:
                    _GLOBAL_GPU_NAME = amd[0]
                    return _GLOBAL_GPU_NAME
                intel = [n for n in names if 'intel' in n.lower()]
                if intel:
                    _GLOBAL_GPU_NAME = intel[0]
                    return _GLOBAL_GPU_NAME
                valid = [n for n in names if not any(v in n.lower() for v in ['basic', 'remote', 'rdp', 'virtual', 'vga standard'])]
                if valid:
                    _GLOBAL_GPU_NAME = valid[0]
                    return _GLOBAL_GPU_NAME
    except Exception:
        pass

    _GLOBAL_GPU_NAME = "Unknown GPU / CPU"
    return _GLOBAL_GPU_NAME


def _probe_encoder(ffmpeg_bin: str, encoder_type: str) -> Tuple[bool, str]:
    """Thử encode 1 frame giả định ra null để xác nhận encoder phần cứng chạy thực tế."""
    if encoder_type == "nvenc":
        codec_args = ["-c:v", "h264_nvenc"]
    elif encoder_type == "amf":
        codec_args = ["-pix_fmt", "yuv420p", "-c:v", "h264_amf", "-quality", "speed", "-rc", "cbr", "-b:v", "1000k"]
    elif encoder_type == "qsv":
        codec_args = ["-pix_fmt", "nv12", "-c:v", "h264_qsv", "-preset", "veryfast", "-b:v", "1000k"]
    else:
        return False, "unknown encoder"

    cmd = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "nullsrc=s=256x256:d=0.05",
        *codec_args,
        "-f", "null", "-",
    ]
    sub_flags = 0x08000000 if os.name == "nt" else 0
    try:
        probe = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10, creationflags=sub_flags)
        if probe.returncode == 0:
            return True, ""
        err_lines = [ln.strip() for ln in ((probe.stderr or "") + "\n" + (probe.stdout or "")).splitlines() if ln.strip()]
        return False, " | ".join(err_lines[-2:])[:240] or f"exit {probe.returncode}"
    except subprocess.TimeoutExpired:
        return False, "probe timeout (10s)"
    except Exception as exc:
        return False, str(exc)[:200]


def detect_hardware_encoder(ffmpeg_bin: Optional[str] = None, force_recheck: bool = False) -> Tuple[str, str]:
    """
    Dò encoder phần cứng khả dụng theo thứ tự NVENC -> AMF -> QSV.
    Trả về (encoder_type, display_name); encoder_type='cpu' nếu không có.
    Chỉ cache khi thành công để lỗi tạm thời (driver bận, timeout) không khóa cứng cả phiên sang CPU.
    """
    ff = ffmpeg_bin or resolve_ffmpeg_binary("ffmpeg")
    cache_key = str(ff)

    if not force_recheck:
        cached = _ENCODER_CACHE.get(cache_key)
        if cached:
            return cached

    if ff and os.path.isfile(ff):
        for enc_type in ("nvenc", "amf", "qsv"):
            ok, _err = _probe_encoder(ff, enc_type)
            if ok:
                result = (enc_type, _ENCODER_LABELS.get(enc_type, enc_type.upper()))
                _ENCODER_CACHE[cache_key] = result
                if enc_type == "nvenc":
                    global _GLOBAL_NVENC_AVAILABLE
                    _GLOBAL_NVENC_AVAILABLE = True
                return result

    return ("cpu", _ENCODER_LABELS["cpu"])


def get_hardware_encoder_probe_errors(ffmpeg_bin: Optional[str] = None) -> List[str]:
    """Trả về log lỗi probe từng encoder (dùng khi cần chẩn đoán tại sao fallback CPU)."""
    ff = ffmpeg_bin or resolve_ffmpeg_binary("ffmpeg")
    errs: List[str] = []
    if not ff or not os.path.isfile(ff):
        return [f"Không tìm thấy ffmpeg: {ff}"]
    for enc_type in ("nvenc", "amf", "qsv"):
        ok, err = _probe_encoder(ff, enc_type)
        if not ok:
            errs.append(f"{enc_type}: {err}")
    return errs


def is_nvenc_available(ffmpeg_bin: Optional[str] = None) -> bool:
    """Tương thích API cũ: kiểm tra riêng NVIDIA NVENC (có cache thành công)."""
    global _GLOBAL_NVENC_AVAILABLE
    if _GLOBAL_NVENC_AVAILABLE is True:
        return True
    ff = ffmpeg_bin or resolve_ffmpeg_binary("ffmpeg")
    if not ff or not os.path.isfile(ff):
        return False
    ok, _err = _probe_encoder(ff, "nvenc")
    if ok:
        _GLOBAL_NVENC_AVAILABLE = True
        _ENCODER_CACHE[str(ff)] = ("nvenc", _ENCODER_LABELS["nvenc"])
    return ok


def get_preferred_video_encoder_with_reason(
    ffmpeg_bin: Optional[str] = None,
    force_cpu: bool = False,
) -> Tuple[str, List[str], str]:
    """
    Trả về (encoder_type, cmd_args, reason).
    - reason rỗng nếu dùng được GPU; có mô tả nếu fallback CPU.
    """
    if force_cpu:
        return ("cpu", ["-c:v", "libx264", "-preset", "fast", "-crf", "22"], "đang bật tùy chọn 'Ép CPU'")

    enc_type, _label = detect_hardware_encoder(ffmpeg_bin)
    if enc_type == "nvenc":
        return ("nvenc", [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-cq", "20",
            "-b:v", "6M",
            "-maxrate", "8M",
            "-bufsize", "12M"
        ], "")
    if enc_type == "amf":
        return ("amf", [
            "-c:v", "h264_amf",
            "-quality", "speed",
            "-rc", "cbr",
            "-b:v", "6M",
            "-maxrate", "8M",
            "-bufsize", "12M",
        ], "")
    if enc_type == "qsv":
        return ("qsv", [
            "-c:v", "h264_qsv",
            "-preset", "veryfast",
            "-b:v", "6M",
            "-maxrate", "8M",
            "-bufsize", "12M",
            "-pix_fmt", "nv12",
        ], "")

    ff = ffmpeg_bin or resolve_ffmpeg_binary("ffmpeg")
    gpu_name = get_gpu_hardware_name()
    if not ff or not os.path.isfile(ff):
        reason = f"không tìm thấy ffmpeg ({ff})"
    else:
        reason = f"không dò thấy encoder phần cứng khả dụng (GPU: {gpu_name}, ffmpeg: {ff})"
    return ("cpu", ["-c:v", "libx264", "-preset", "fast", "-crf", "22"], reason)


def get_preferred_video_encoder(
    ffmpeg_bin: Optional[str] = None,
    force_cpu: bool = False
) -> Tuple[str, List[str]]:
    """
    Trả về tuple (codec_type, cmd_args):
    - GPU: ('nvenc' | 'amf' | 'qsv', [...])
    - Không có GPU hoặc ép CPU: ('cpu', ['-c:v', 'libx264', ...])
    """
    enc_type, args, _reason = get_preferred_video_encoder_with_reason(ffmpeg_bin, force_cpu=force_cpu)
    return (enc_type, args)


def get_gpu_status_summary(ffmpeg_bin: Optional[str] = None) -> str:
    """Trả về chuỗi tóm tắt phần cứng tăng tốc đồ họa."""
    gpu_name = get_gpu_hardware_name()
    enc_type, label = detect_hardware_encoder(ffmpeg_bin)
    if enc_type != "cpu":
        return f"🚀 GPU {gpu_name} ({label} sẵn sàng)"
    if gpu_name and "Unknown" not in gpu_name:
        return f"🖥️ Hardware: {gpu_name} (Không dùng được NVENC/AMF/QSV -> CPU libx264)"
    return "⚙️ CPU Fallback: libx264 fast"
