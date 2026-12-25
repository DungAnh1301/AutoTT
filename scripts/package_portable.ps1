param(
    [string]$Version = "v1.4.8",
    [string]$StageRoot = (Join-Path $env:TEMP "AutoTT_portable_stage"),
    [string]$OutZip = "",
    [switch]$SkipBuild,
    [switch]$SkipFfmpeg
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutZip) {
    $OutZip = Join-Path $root "AutoTT-Portable-$Version-win64.zip"
}

Push-Location $root
try {
    if (-not $SkipBuild) {
        Write-Host "[1/5] Building AutoTT.exe with PyInstaller..."
        $py = Join-Path $root ".venv\Scripts\python.exe"
        if (-not (Test-Path $py)) { $py = "python" }
        & $py -m PyInstaller --noconfirm --clean AutoTT.spec
        if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
    }

    $distDir = Join-Path $root "dist\AutoTT"
    if (-not (Test-Path (Join-Path $distDir "AutoTT.exe"))) {
        throw "Missing build output: $distDir\AutoTT.exe"
    }

    $stage = Join-Path $StageRoot "AutoTT"
    if (Test-Path $StageRoot) { Remove-Item -Recurse -Force $StageRoot }
    New-Item -ItemType Directory -Force -Path $stage | Out-Null

    Write-Host "[2/5] Copying clean PyInstaller build..."
    Get-ChildItem -LiteralPath $distDir -Force |
        Where-Object { $_.Name -notin @('data', 'config', 'countries.txt', 'downloads', 'outputs', 'temp') } |
        Copy-Item -Recurse -Force -Destination $stage

    # Never ship local data / secrets / caches
    $forbidden = @(
        "data\autott.db", "data\autott.db-shm", "data\autott.db-wal",
        "data\app_settings.json", "data\render_config.json",
        "data\upload_config.json", "data\upload_v32_config.json",
        "config\youtube_cookies.txt", "_internal\config\youtube_cookies.txt",
        "bin\agy.exe"
    )
    foreach ($rel in $forbidden) {
        $p = Join-Path $stage $rel
        if (Test-Path $p) { Remove-Item -Force -Recurse $p -ErrorAction SilentlyContinue }
    }
    Remove-Item -Recurse -Force (Join-Path $stage "_internal\assets\avatars_cache") -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force (Join-Path $stage "assets\avatars_cache") -ErrorAction SilentlyContinue
    Get-ChildItem -Path (Join-Path $stage "data") -Filter "*.json" -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue

    foreach ($sub in @(
        "assets", "assets\banners", "bin", "config",
        "data", "data\avatars", "data\backups",
        "downloads", "outputs", "temp",
        "proxy_engine", "proxy_engine\bin", "proxy_engine\ca", "proxy_engine\catalogs"
    )) {
        New-Item -ItemType Directory -Force -Path (Join-Path $stage $sub) | Out-Null
    }

    foreach ($f in @("assets\app_icon.ico", "assets\check_white.png", "assets\styles.qss")) {
        Copy-Item -Force (Join-Path $root $f) (Join-Path $stage $f)
    }
    Copy-Item -Recurse -Force (Join-Path $root "assets\banners\*") (Join-Path $stage "assets\banners")
    Copy-Item -Force (Join-Path $root "countries.txt") (Join-Path $stage "_internal\countries.txt")
    Copy-Item -Force (Join-Path $root "README.md") (Join-Path $stage "README.md")
    Copy-Item -Force (Join-Path $root "PORTABLE_README.txt") (Join-Path $stage "PORTABLE_README.txt")
    if (Test-Path -LiteralPath (Join-Path $root "AutoTT-Migrate-Data.bat")) {
        Copy-Item -Force (Join-Path $root "AutoTT-Migrate-Data.bat") (Join-Path $stage "AutoTT-Migrate-Data.bat")
    }

    Write-Host "[3/5] Staging Deno & Proxy Engine..."
    $denoDst = Join-Path $stage "bin\deno.exe"
    $denoSrc = Join-Path $root "bin\deno.exe"
    if (Test-Path $denoSrc) {
        Copy-Item -Force $denoSrc $denoDst
    } elseif (-not (Test-Path $denoDst)) {
        $denoZip = Join-Path $env:TEMP "deno-portable.zip"
        Invoke-WebRequest -Uri "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" -OutFile $denoZip -UseBasicParsing
        Expand-Archive -Path $denoZip -DestinationPath (Join-Path $stage "bin") -Force
        Remove-Item -Force $denoZip -ErrorAction SilentlyContinue
    }

    $peSrc = Join-Path $root "core\uploader\proxy_engine"
    Copy-Item -Recurse -Force (Join-Path $peSrc "ca") (Join-Path $stage "proxy_engine\")
    Copy-Item -Recurse -Force (Join-Path $peSrc "catalogs") (Join-Path $stage "proxy_engine\")
    Copy-Item -Force (Join-Path $peSrc "bin\sing-box.exe") (Join-Path $stage "proxy_engine\bin\sing-box.exe")

    Write-Host "[4/5] Staging FFmpeg..."
    $ffDst = Join-Path $stage "bin\ffmpeg.exe"
    if (-not $SkipFfmpeg -and -not (Test-Path $ffDst)) {
        $ffSrc = Join-Path $root "bin\ffmpeg.exe"
        $fpSrc = Join-Path $root "bin\ffprobe.exe"
        if ((Test-Path $ffSrc) -and (Test-Path $fpSrc)) {
            Copy-Item -Force $ffSrc $ffDst
            Copy-Item -Force $fpSrc (Join-Path $stage "bin\ffprobe.exe")
        } else {
            & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\download_ffmpeg.ps1") -OutDir (Join-Path $stage "bin")
            if ($LASTEXITCODE -ne 0) { throw "Failed to download FFmpeg" }
        }
    }

    @(
        "@echo off",
        "cd /d ""%~dp0""",
        "start """" ""%~dp0AutoTT.exe"""
    ) | Set-Content -Encoding ASCII (Join-Path $stage "Run-AutoTT.bat")

    Write-Host "[5/5] Creating ZIP archive..."
    $tmpZip = Join-Path $env:TEMP ("AutoTT-portable-" + [guid]::NewGuid().ToString("N") + ".zip")
    $sevenZip = Get-Command 7z.exe -ErrorAction SilentlyContinue
    Push-Location $StageRoot
    try {
        if ($sevenZip) {
            & $sevenZip.Source a -tzip -mx=5 -mmt=on $tmpZip "AutoTT" | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "7z failed with exit code $LASTEXITCODE" }
        } else {
            Compress-Archive -Path (Join-Path $StageRoot "AutoTT") -DestinationPath $tmpZip -CompressionLevel Optimal
        }
    } finally {
        Pop-Location
    }
    if (Test-Path $OutZip) {
        try { Remove-Item -Force $OutZip -ErrorAction Stop } catch {}
    }
    if (Test-Path $OutZip) {
        # Windows ACL may allow overwriting file contents while denying delete/replace.
        $srcStream = [System.IO.File]::OpenRead($tmpZip)
        try {
            $dstStream = [System.IO.File]::Open($OutZip, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
            try { $srcStream.CopyTo($dstStream) } finally { $dstStream.Dispose() }
        } finally {
            $srcStream.Dispose()
        }
        Remove-Item -Force $tmpZip -ErrorAction SilentlyContinue
    } else {
        Move-Item -Force $tmpZip $OutZip
    }

    $mb = [math]::Round((Get-Item $OutZip).Length / 1MB, 1)
    Write-Host "Portable package ready: $OutZip ($mb MB)"
} finally {
    Pop-Location
}
