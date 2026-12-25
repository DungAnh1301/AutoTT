# -*- coding: utf-8 -*-
"""
Auto Update Engine cho AutoTT.

- Kiểm tra GitHub Release mới nhất của DungAnh1301/AutoTT.
- Tự động tải gói portable (AutoTT-Portable-*-win64.zip) kèm thanh tiến độ.
- Bản portable (PyInstaller): script PowerShell chờ app thoát, giải nén & thay file ứng dụng,
  giữ nguyên data/, config/, downloads/, outputs/, temp/ rồi khởi động lại.
- Bản chạy từ mã nguồn: script chạy `git pull --ff-only`, cập nhật requirements (nếu có .venv)
  rồi khởi động lại main.py.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from config.settings import APP_VERSION, BASE_DIR, TEMP_DIR

GITHUB_REPO = "DungAnh1301/AutoTT"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases/latest"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def parse_version(raw: str) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", str(raw or ""))[:4]]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums)


def is_newer_version(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def is_portable_install() -> bool:
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def check_latest_release(timeout_sec: int = 10) -> Dict[str, Any]:
    """Gọi GitHub API lấy release mới nhất. Không bao giờ raise exception."""
    result: Dict[str, Any] = {
        "ok": False,
        "current_version": APP_VERSION,
        "latest_version": "",
        "has_update": False,
        "asset_name": "",
        "download_url": "",
        "asset_size": 0,
        "notes": "",
        "html_url": RELEASES_PAGE,
        "published_at": "",
        "error": "",
    }
    try:
        req = urllib.request.Request(
            LATEST_RELEASE_API,
            headers={
                "User-Agent": f"AutoTT/{APP_VERSION}",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(req, timeout=max(5, int(timeout_sec))) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        tag = str(data.get("tag_name") or data.get("name") or "").strip()
        if not tag:
            raise ValueError("GitHub release thiếu tag_name")
        assets = data.get("assets") or []
        chosen: Dict[str, Any] = {}
        for a in assets:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name") or "")
            low = name.lower()
            if low.startswith("autott-portable-") and low.endswith("-win64.zip"):
                chosen = a
                break
        if not chosen:
            for a in assets:
                if not isinstance(a, dict):
                    continue
                name = str(a.get("name") or "")
                low = name.lower()
                if low.endswith(".zip") and "autott" in low and "portable" in low:
                    chosen = a
                    break
        result.update({
            "ok": True,
            "latest_version": tag,
            "has_update": is_newer_version(tag, APP_VERSION),
            "asset_name": str(chosen.get("name") or ""),
            "download_url": str(chosen.get("browser_download_url") or ""),
            "asset_size": int(chosen.get("size") or 0),
            "notes": str(data.get("body") or ""),
            "html_url": str(data.get("html_url") or RELEASES_PAGE),
            "published_at": str(data.get("published_at") or ""),
        })
    except Exception as exc:
        result["error"] = str(exc)[:240]
    return result


def download_update(
    url: str,
    dest_path: str | Path,
    progress_cb: Optional[Callable[[int, int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    timeout_sec: int = 60,
) -> Dict[str, Any]:
    """Tải gói update về dest_path (ghi file .part rồi đổi tên sau khi kiểm tra ZIP hợp lệ)."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        part.unlink(missing_ok=True)
    except Exception:
        pass

    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": f"AutoTT/{APP_VERSION}",
                "Accept": "application/octet-stream",
            },
        )
        with urllib.request.urlopen(req, timeout=max(15, int(timeout_sec))) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            last_pct = -1
            with open(part, "wb") as fh:
                while True:
                    if cancel_check and cancel_check():
                        raise RuntimeError("Đã hủy tải bản cập nhật.")
                    chunk = resp.read(512 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    pct = int(downloaded * 100 / total) if total > 0 else 0
                    if progress_cb and pct != last_pct:
                        last_pct = pct
                        progress_cb(pct, downloaded, total)
        if part.stat().st_size < 1_000_000:
            raise RuntimeError("File cập nhật quá nhỏ hoặc tải chưa đủ.")
        if not zipfile.is_zipfile(part):
            raise RuntimeError("File tải về không phải gói ZIP hợp lệ.")
        with zipfile.ZipFile(part, "r") as zf:
            names = zf.namelist()
            if not any(n.replace("\\", "/").lower().endswith("/autott.exe") or n.lower() == "autott.exe" for n in names):
                raise RuntimeError("Gói cập nhật không chứa AutoTT.exe.")
        os.replace(part, dest)
        return {"success": True, "file_path": str(dest.resolve()), "size": dest.stat().st_size}
    except Exception as exc:
        try:
            part.unlink(missing_ok=True)
        except Exception:
            pass
        return {"success": False, "error": str(exc)[:240]}


_UPDATE_CONFIG_PS1 = r'''
$savedConfigs = @()
function Test-AutoTTConfig([string]$path, [byte[]]$bytes) {
    if (-not [System.IO.File]::Exists($path)) { return $false }
    return [System.Collections.StructuralComparisons]::StructuralEqualityComparer.Equals([System.IO.File]::ReadAllBytes($path), $bytes)
}

function Backup-AutoTTConfig {
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $backupDir = Join-Path $AppDir "data\backups\pre_update_$stamp"
    foreach ($relative in @('data\upload_config.json', 'data\render_config.json', 'data\app_settings.json', 'data\upload_v32_config.json', 'countries.txt')) {
        $original = Join-Path $AppDir $relative
        if (-not (Test-Path -LiteralPath $original -PathType Leaf)) { continue }
        [System.IO.Directory]::CreateDirectory($backupDir) | Out-Null
        $backup = Join-Path $backupDir ([System.IO.Path]::GetFileName($original))
        $bytes = [System.IO.File]::ReadAllBytes($original)
        [System.IO.File]::Copy($original, $backup)
        if (-not (Test-AutoTTConfig $backup $bytes)) {
            throw "Khong xac minh duoc ban sao cau hinh: $backup"
        }
        [pscustomobject]@{ Original = $original; Backup = $backup; Bytes = $bytes }
    }
}

function Restore-AutoTTConfig {
    $failures = @()
    foreach ($entry in $savedConfigs) {
        try {
            if (Test-AutoTTConfig $entry.Original $entry.Bytes) { continue }
            [System.IO.File]::WriteAllBytes($entry.Original, $entry.Bytes)
            if (-not (Test-AutoTTConfig $entry.Original $entry.Bytes)) {
                throw 'Khoi phuc khong thanh cong'
            }
        } catch {
            $failures += $entry.Backup
        }
    }
    if ($failures.Count -gt 0) {
        $message = "Tam dung khoi dong de tranh dung sai cau hinh. Kiem tra ban sao: " + ($failures -join '; ')
        try { Add-Content -LiteralPath (Join-Path $LogDir 'update_error.log') -Value $message -Encoding UTF8 } catch {}
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show($message, 'AutoTT Update') | Out-Null
        exit 1
    }
}
'''


_PORTABLE_UPDATE_PS1 = r'''
param(
    [int]$ParentPid,
    [string]$ZipPath,
    [string]$AppDir,
    [string]$ExeName,
    [string]$LogDir
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$appFull = [System.IO.Path]::GetFullPath($AppDir).TrimEnd('\')
$work = Join-Path $env:TEMP ("autott_upd_" + [guid]::NewGuid().ToString("N"))
''' + _UPDATE_CONFIG_PS1 + r'''

function Stop-AppProcesses {
    try {
        $prefix = $appFull + '\'
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | ForEach-Object {
            if ([int]$_.ProcessId -eq $PID) { return }
            $ep = [string]$_.ExecutablePath
            if (-not $ep) { return }
            try { $epFull = [System.IO.Path]::GetFullPath($ep) } catch { return }
            if ($epFull.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                try { Stop-Process -Id ([int]$_.ProcessId) -Force -ErrorAction SilentlyContinue } catch {}
            }
        }
    } catch {}
}

function Move-DirAside([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return "" }
    $old = $path + ".old_" + [guid]::NewGuid().ToString("N")
    for ($i = 0; $i -lt 30; $i++) {
        try {
            [System.IO.Directory]::Move($path, $old)
            return $old
        } catch {
            if ($i -eq 5 -or $i -eq 15 -or $i -eq 24) { Stop-AppProcesses | Out-Null }
            Start-Sleep -Milliseconds 1000
        }
    }
    return $null
}

function Copy-FileWithRetry([string]$srcFile, [string]$dstFile) {
    for ($i = 0; $i -lt 20; $i++) {
        try {
            Copy-Item -LiteralPath $srcFile -Destination $dstFile -Force -ErrorAction Stop
            return
        } catch {
            if ($i -eq 4 -or $i -eq 10) { Stop-AppProcesses | Out-Null }
            Start-Sleep -Milliseconds 500
        }
    }
    throw "Khong the ghi file: $dstFile"
}

try {
    try { [System.IO.Directory]::SetCurrentDirectory($env:TEMP) } catch {}
    try { Wait-Process -Id $ParentPid -Timeout 30 -ErrorAction SilentlyContinue } catch {}
    Stop-AppProcesses
    Start-Sleep -Milliseconds 1200
    if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $work)
    $exeItem = Get-ChildItem -LiteralPath $work -Recurse -Filter $ExeName -File | Select-Object -First 1
    if (-not $exeItem) { throw "Khong tim thay $ExeName trong goi cap nhat" }
    $src = $exeItem.Directory.FullName
    $preserve = @('data', 'config', 'downloads', 'outputs', 'temp')
    $savedConfigs = @(Backup-AutoTTConfig)

    $newInternal = Join-Path $src '_internal'
    $oldInternal = Join-Path $AppDir '_internal'
    $aside = ""
    $overlay = $false
    if (Test-Path -LiteralPath $newInternal) {
        if (Test-Path -LiteralPath $oldInternal) {
            $aside = Move-DirAside $oldInternal
            if ($null -eq $aside) {
                $overlay = $true
            }
        }
        try {
            if (-not $overlay) {
                Copy-Item -LiteralPath $newInternal -Destination $oldInternal -Recurse -Force
            } else {
                # Fallback: ghi de truc tiep vao _internal cu neu khong the doi ten (file dang bi khoa).
                & robocopy $newInternal $oldInternal /E /IS /NFL /NDL /NJH /NJS /NP /R:15 /W:1 | Out-Null
                if ($LASTEXITCODE -ge 8) { throw "robocopy _internal loi (exit $LASTEXITCODE)" }
            }
        } catch {
            if ($aside -and -not (Test-Path -LiteralPath $oldInternal)) {
                try { [System.IO.Directory]::Move($aside, $oldInternal) } catch {}
            }
            throw
        }
        if ($aside) {
            for ($i = 0; $i -lt 8; $i++) {
                try {
                    Remove-Item -LiteralPath $aside -Recurse -Force -ErrorAction Stop
                    break
                } catch {
                    Start-Sleep -Milliseconds 500
                }
            }
        }
    }

    Get-ChildItem -LiteralPath $src -Force | ForEach-Object {
        $nm = $_.Name.ToLowerInvariant()
        if ($preserve -contains $nm) { return }
        if ($nm -eq '_internal') { return }
        $dst = Join-Path $AppDir $_.Name
        if ($nm -eq 'countries.txt' -and (Test-Path -LiteralPath $dst)) { return }
        if ($_.PSIsContainer) {
            New-Item -ItemType Directory -Force -Path $dst | Out-Null
            & robocopy $_.FullName $dst /E /IS /NFL /NDL /NJH /NJS /NP /R:15 /W:1 | Out-Null
            if ($LASTEXITCODE -ge 8) { throw ("robocopy loi: " + $_.Name + " (exit " + $LASTEXITCODE + ")") }
        } else {
            Copy-FileWithRetry $_.FullName $dst
        }
    }
    foreach ($d in $preserve) {
        New-Item -ItemType Directory -Force -Path (Join-Path $AppDir $d) | Out-Null
    }
    Get-ChildItem -LiteralPath $AppDir -Directory -Filter '_internal.old_*' -ErrorAction SilentlyContinue | ForEach-Object {
        try { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction Stop } catch {}
    }
    try {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        Add-Content -LiteralPath (Join-Path $LogDir 'update.log') -Value ("[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] Portable update OK") -Encoding UTF8
    } catch {}
} catch {
    $err = $_.Exception.Message
    try {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        Add-Content -LiteralPath (Join-Path $LogDir 'update_error.log') -Value ("[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $err) -Encoding UTF8
    } catch {}
    try {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show("Cap nhat AutoTT that bai:`n`n$err`n`nTool se khoi dong lai phien ban cu.", "AutoTT Update") | Out-Null
    } catch {}
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $ZipPath -Force -ErrorAction SilentlyContinue
}
Restore-AutoTTConfig
Start-Process -FilePath (Join-Path $AppDir $ExeName) -WorkingDirectory $AppDir
'''

_SOURCE_UPDATE_PS1 = r'''
param(
    [int]$ParentPid,
    [string]$AppDir,
    [string]$LogDir
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
''' + _UPDATE_CONFIG_PS1 + r'''
try { Wait-Process -Id $ParentPid -Timeout 90 -ErrorAction SilentlyContinue } catch {}
Start-Sleep -Milliseconds 1000
$errMsg = ""
try {
    $git = Get-Command git.exe -ErrorAction SilentlyContinue
    if (-not $git) { throw "Khong tim thay git.exe de cap nhat ma nguon" }
    $savedConfigs = @(Backup-AutoTTConfig)
    Push-Location $AppDir
    try {
        $ErrorActionPreference = 'Continue'
        $out = & $git.Source pull --ff-only 2>&1
        if ($LASTEXITCODE -ne 0) { throw ("git pull that bai: " + (($out | Out-String).Trim())) }
    } finally {
        $ErrorActionPreference = 'Stop'
        Pop-Location
    }
    $venvPy = Join-Path $AppDir '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPy) {
        & $venvPy -m pip install --no-input --no-cache-dir --disable-pip-version-check -r (Join-Path $AppDir 'requirements.txt') | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Khong cap nhat duoc thu vien Python (exit $LASTEXITCODE)" }
    }
} catch {
    $errMsg = $_.Exception.Message
    try {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        Add-Content -LiteralPath (Join-Path $LogDir 'update_error.log') -Value ("[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $errMsg) -Encoding UTF8
    } catch {}
    try {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show("Cap nhat AutoTT that bai:`n`n$errMsg`n`nTool se khoi dong lai phien ban cu.", "AutoTT Update") | Out-Null
    } catch {}
}
Restore-AutoTTConfig
$venvPyw = Join-Path $AppDir '.venv\Scripts\pythonw.exe'
if (Test-Path -LiteralPath $venvPyw) {
    Start-Process -FilePath $venvPyw -ArgumentList 'main.py' -WorkingDirectory $AppDir
} else {
    $pyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($pyw) {
        Start-Process -FilePath $pyw.Source -ArgumentList 'main.py' -WorkingDirectory $AppDir
    } else {
        Start-Process -FilePath (Join-Path $AppDir 'run.bat') -WorkingDirectory $AppDir
    }
}
'''


def _launch_detached_ps1(script_path: Path, args: list[str]) -> None:
    cmd = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-WindowStyle", "Hidden", "-File", str(script_path),
    ] + args
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )


def launch_portable_updater(zip_path: str | Path) -> Dict[str, Any]:
    zip_p = Path(zip_path)
    if not zip_p.is_file():
        return {"success": False, "error": "Không tìm thấy file ZIP cập nhật."}
    app_dir = Path(sys.executable).resolve().parent
    exe_name = Path(sys.executable).name
    script_dir = Path(tempfile.gettempdir()) / "AutoTT_updater"
    script_dir.mkdir(parents=True, exist_ok=True)
    script_path = script_dir / "apply_portable_update.ps1"
    try:
        script_path.write_text(_PORTABLE_UPDATE_PS1.strip() + "\n", encoding="utf-8-sig")
        _launch_detached_ps1(script_path, [
            "-ParentPid", str(os.getpid()),
            "-ZipPath", str(zip_p.resolve()),
            "-AppDir", str(app_dir),
            "-ExeName", exe_name,
            "-LogDir", str(TEMP_DIR),
        ])
        return {"success": True, "message": "Đã khởi tạo tiến trình cập nhật. AutoTT sẽ tự khởi động lại."}
    except Exception as exc:
        return {"success": False, "error": str(exc)[:240]}


def launch_source_updater() -> Dict[str, Any]:
    app_dir = Path(BASE_DIR).resolve()
    if not (app_dir / ".git").exists():
        return {"success": False, "error": "Bản chạy mã nguồn không có thư mục .git để tự cập nhật. Hãy tải bản portable mới hoặc git pull thủ công."}
    script_dir = Path(tempfile.gettempdir()) / "AutoTT_updater"
    script_dir.mkdir(parents=True, exist_ok=True)
    script_path = script_dir / "apply_source_update.ps1"
    try:
        script_path.write_text(_SOURCE_UPDATE_PS1.strip() + "\n", encoding="utf-8-sig")
        _launch_detached_ps1(script_path, [
            "-ParentPid", str(os.getpid()),
            "-AppDir", str(app_dir),
            "-LogDir", str(TEMP_DIR),
        ])
        return {"success": True, "message": "Đã khởi tạo tiến trình cập nhật mã nguồn. AutoTT sẽ tự khởi động lại."}
    except Exception as exc:
        return {"success": False, "error": str(exc)[:240]}


def apply_update_and_restart(zip_path: Optional[str | Path] = None) -> Dict[str, Any]:
    if is_portable_install():
        if not zip_path:
            return {"success": False, "error": "Thiếu file ZIP cập nhật."}
        return launch_portable_updater(zip_path)
    return launch_source_updater()
