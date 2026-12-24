"""
GPU Checker & Hardware Encoder Optimizer
Triển khai nguyên lý: 'GPU FIRST, CPU FALLBACK' - Tự động 100%.

- Dò tìm card đồ họa (NVIDIA GeForce RTX, GTX, Quadro, Tesla).
- Thử nghiệm nhanh bộ mã hóa phần cứng h264_nvenc trong ~0.15s, lưu cache vào RAM.
- Cung cấp tham số tối ưu cho NVIDIA NVENC (preset p4, cq 20) hoặc CPU libx264 (preset fast, crf 22).
"""

import os
import sys
import shutil
import subprocess
from pathlib import Path
from typing import Tuple, List, Optional

_GLOBAL_NVENC_AVAILABLE: Optional[bool] = None
_GLOBAL_GPU_NAME: Optional[str] = None
_CACHED_FFMPEG_BIN: Optional[str] = None
_CACHED_FFPROBE_BIN: Optional[str] = None


def resolve_ffmpeg_binary(name: str = "ffmpeg") -> str:
    """Tìm đường dẫn binary ffmpeg một cách tin cậy nhất."""
    global _CACHED_FFMPEG_BIN
    if _CACHED_FFMPEG_BIN and os.path.isfile(_CACHED_FFMPEG_BIN):
        return _CACHED_FFMPEG_BIN

    clean_name = name.lower()
    if clean_name.endswith(".exe"):
        clean_name = clean_name[:-4]
    win_name = clean_name + (".exe" if os.name == "nt" else "")

    app_dir = Path(__file__).resolve().parent.parent
    candidates = [
        Path("C:/ffmpeg/bin") / win_name,
        app_dir / "bin" / win_name,
        app_dir / win_name,
        Path(sys.executable).parent / win_name,
        Path(sys.executable).parent / "Scripts" / win_name,
    ]

    for cand in candidates:
        try:
            if cand.is_file():
                _CACHED_FFMPEG_BIN = str(cand.resolve())
                return _CACHED_FFMPEG_BIN
        except Exception:
            pass

    found = shutil.which(clean_name) or shutil.which(win_name)
    resolved = str(found) if found else clean_name
    _CACHED_FFMPEG_BIN = resolved
    return resolved


def resolve_ffprobe_binary(name: str = "ffprobe") -> str:
    """Tìm đường dẫn binary ffprobe một cách tin cậy nhất."""
    global _CACHED_FFPROBE_BIN
    if _CACHED_FFPROBE_BIN and os.path.isfile(_CACHED_FFPROBE_BIN):
        return _CACHED_FFPROBE_BIN

    clean_name = name.lower()
    if clean_name.endswith(".exe"):
        clean_name = clean_name[:-4]
    win_name = clean_name + (".exe" if os.name == "nt" else "")

    app_dir = Path(__file__).resolve().parent.parent
    candidates = [
        Path("C:/ffmpeg/bin") / win_name,
        app_dir / "bin" / win_name,
        app_dir / win_name,
        Path(sys.executable).parent / win_name,
        Path(sys.executable).parent / "Scripts" / win_name,
    ]

    for cand in candidates:
        try:
            if cand.is_file():
                _CACHED_FFPROBE_BIN = str(cand.resolve())
                return _CACHED_FFPROBE_BIN
        except Exception:
            pass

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
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=3, creationflags=sub_flags)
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


def is_nvenc_available(ffmpeg_bin: Optional[str] = None) -> bool:
    """
    Kiểm tra xem GPU NVIDIA NVENC có khả dụng và mã hóa thực tế được hay không.
    Thực hiện test encode 1 frame giả định ra null format.
    """
    global _GLOBAL_NVENC_AVAILABLE
    if _GLOBAL_NVENC_AVAILABLE is not None:
        return _GLOBAL_NVENC_AVAILABLE

    ff = ffmpeg_bin or resolve_ffmpeg_binary("ffmpeg")
    sub_flags = 0x08000000 if os.name == 'nt' else 0

    try:
        probe = subprocess.run(
            [ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "nullsrc=s=256x256:d=0.05", "-c:v", "h264_nvenc", "-f", "null", "-"],
            capture_output=True, timeout=3, creationflags=sub_flags
        )
        if probe.returncode == 0:
            _GLOBAL_NVENC_AVAILABLE = True
            return True
    except Exception:
        pass

    _GLOBAL_NVENC_AVAILABLE = False
    return False


def get_preferred_video_encoder(
    ffmpeg_bin: Optional[str] = None,
    force_cpu: bool = False
) -> Tuple[str, List[str]]:
    """
    Trả về tuple (codec_type, cmd_args):
    - Nếu có GPU NVIDIA: ('nvenc', ['-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '20', '-b:v', '6M', '-maxrate', '8M', '-bufsize', '12M'])
    - Nếu không có hoặc ép CPU: ('cpu', ['-c:v', 'libx264', '-preset', 'fast', '-crf', '22'])
    """
    if not force_cpu and is_nvenc_available(ffmpeg_bin):
        return ("nvenc", [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-cq", "20",
            "-b:v", "6M",
            "-maxrate", "8M",
            "-bufsize", "12M"
        ])
    return ("cpu", [
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "22"
    ])


def get_gpu_status_summary(ffmpeg_bin: Optional[str] = None) -> str:
    """Trả về chuỗi tóm tắt phần cứng tăng tốc đồ họa."""
    gpu_name = get_gpu_hardware_name()
    has_nv = is_nvenc_available(ffmpeg_bin)
    if has_nv:
        return f"🚀 GPU NVIDIA: {gpu_name} (Tăng tốc h264_nvenc sẵn sàng)"
    elif gpu_name and "Unknown" not in gpu_name:
        return f"🖥️ Hardware: {gpu_name} (Sử dụng CPU libx264)"
    return "⚙️ CPU Fallback: libx264 fast"
