param(
    [string]$OutDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "bin")
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$url = "https://github.com/GyanD/codexffmpeg/releases/download/8.0.1/ffmpeg-8.0.1-essentials_build.zip"
$expectedSha256 = "E2AAEAA0FDBC397D4794828086424D4AAA2102CEF1FB6874F6FFD29C0B88B673"
$zipPath = Join-Path $env:TEMP ("ffmpeg-essentials-" + [guid]::NewGuid().ToString("N") + ".zip")
$extractDir = Join-Path $env:TEMP ("ffmpeg-extract-" + [guid]::NewGuid().ToString("N"))

Write-Host "Downloading FFmpeg 8.0.1 Essentials (tuong thich NVENC API 13.0, driver NVIDIA 5xx+)"
$curl = Get-Command curl.exe -ErrorAction SilentlyContinue
if ($curl) {
    & $curl.Source -L --fail --retry 3 -o $zipPath $url
    if ($LASTEXITCODE -ne 0) { throw "curl failed with exit code $LASTEXITCODE" }
} else {
    Invoke-WebRequest -Uri $url -OutFile $zipPath -UseBasicParsing
}

$actualSha256 = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash
if ($actualSha256 -ne $expectedSha256) { throw "FFmpeg SHA256 mismatch: $actualSha256" }

Write-Host "Extracting ffmpeg.exe and ffprobe.exe..."
Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

foreach ($name in @("ffmpeg.exe", "ffprobe.exe")) {
    $found = Get-ChildItem -Path $extractDir -Recurse -Filter $name | Select-Object -First 1
    if (-not $found) { throw "Missing $name in FFmpeg archive" }
    Copy-Item -Force $found.FullName (Join-Path $OutDir $name)
}

Remove-Item -Recurse -Force $extractDir, $zipPath -ErrorAction SilentlyContinue
Write-Host "FFmpeg is ready in $OutDir"
