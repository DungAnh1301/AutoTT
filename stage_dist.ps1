param(
    [switch]$IncludeLocalData
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$builtDist = Join-Path $root "dist\AutoTT"
$distDir = Join-Path $root "release_v12\AutoTT"

# 0. Sync fresh PyInstaller build from dist\AutoTT -> release_v12\AutoTT
if (Test-Path $builtDist) {
    New-Item -ItemType Directory -Force -Path $distDir | Out-Null
    Get-ChildItem -LiteralPath $builtDist -Force |
        Where-Object { $_.Name -notin @('data', 'config', 'countries.txt', 'downloads', 'outputs', 'temp') } |
        Copy-Item -Recurse -Force -Destination $distDir
}

# 1. Remove accidental nested proxy_engine copy if present
$nested = Join-Path $root "core\uploader\proxy_engine\proxy_engine"
if (Test-Path $nested) {
    Remove-Item -Recurse -Force $nested -ErrorAction SilentlyContinue
}

# 2. Ensure runtime folders inside release\AutoTT
foreach ($sub in @("data", "data\avatars", "data\backups", "downloads", "outputs", "temp", "bin", "config", "assets", "proxy_engine", "proxy_engine\bin")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $distDir $sub) | Out-Null
}

# 3. Copy assets & countries.txt (NEVER copy live DB/cookies/settings unless -IncludeLocalData is explicitly passed)
Copy-Item -Recurse -Force (Join-Path $root "assets\*") (Join-Path $distDir "assets\")
if ((Test-Path (Join-Path $root "countries.txt")) -and -not (Test-Path (Join-Path $distDir "countries.txt"))) {
    Copy-Item -Force (Join-Path $root "countries.txt") (Join-Path $distDir "countries.txt")
}
if ($IncludeLocalData) {
    if (Test-Path (Join-Path $root "config\youtube_cookies.txt")) {
        Copy-Item -Force (Join-Path $root "config\youtube_cookies.txt") (Join-Path $distDir "config\youtube_cookies.txt")
    }
    foreach ($cfgFile in @("autott.db", "app_settings.json", "render_config.json", "upload_config.json", "upload_v32_config.json")) {
        $srcCfg = Join-Path $root "data\$cfgFile"
        $dstCfg = Join-Path $distDir "data\$cfgFile"
        if (Test-Path $srcCfg) {
            Copy-Item -Force $srcCfg $dstCfg
        }
    }
}

# 4. Link/copy deno.exe and agy.exe into release\AutoTT\bin\
$denoSrc = Join-Path $root "bin\deno.exe"
$denoDst = Join-Path $distDir "bin\deno.exe"
if ((Test-Path $denoSrc) -and -not (Test-Path $denoDst)) {
    New-Item -ItemType HardLink -Path $denoDst -Target $denoSrc -ErrorAction SilentlyContinue | Out-Null
    if (-not (Test-Path $denoDst)) { Copy-Item -Force $denoSrc $denoDst }
}

# 5. Stage proxy_engine (ca, catalogs, sing-box.exe) for multi-thread Proxy Farm
$peSrc = Join-Path $root "core\uploader\proxy_engine"
if (Test-Path (Join-Path $peSrc "ca")) {
    Copy-Item -Recurse -Force (Join-Path $peSrc "ca") (Join-Path $distDir "proxy_engine\")
}
if (Test-Path (Join-Path $peSrc "catalogs")) {
    Copy-Item -Recurse -Force (Join-Path $peSrc "catalogs") (Join-Path $distDir "proxy_engine\")
}
$sbSrc = Join-Path $peSrc "bin\sing-box.exe"
$sbDst = Join-Path $distDir "proxy_engine\bin\sing-box.exe"
if ((Test-Path $sbSrc) -and -not (Test-Path $sbDst)) {
    New-Item -ItemType HardLink -Path $sbDst -Target $sbSrc -ErrorAction SilentlyContinue | Out-Null
    if (-not (Test-Path $sbDst)) { Copy-Item -Force $sbSrc $sbDst }
}

# 6. Build/copy REAL native AutoTT.exe directly onto Desktop (with embedded 7-layer HD icon + cache refresh)
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$ico = Join-Path $root "assets\app_icon.ico"
$cs  = Join-Path $root "desktop_launcher.cs"
$rootExe = Join-Path $root "AutoTT.exe"
$desktop = [Environment]::GetFolderPath("Desktop")
$oldLnk  = Join-Path $desktop "AutoTT.lnk"
$deskExe = Join-Path $desktop "AutoTT.exe"

if (Test-Path $oldLnk) { Remove-Item -Force $oldLnk -ErrorAction SilentlyContinue }
if ((Test-Path $csc) -and (Test-Path $cs)) {
    & $csc /nologo /optimize+ /target:winexe "/win32icon:$ico" "/out:$rootExe" /r:System.Windows.Forms.dll $cs
    Copy-Item -Force $rootExe $deskExe
}
Start-Process "ie4uinit.exe" -ArgumentList "-show" -WindowStyle Hidden -Wait -ErrorAction SilentlyContinue

Write-Host "✅ Staged $distDir and placed real EXE with HD icon on Desktop: $deskExe"
