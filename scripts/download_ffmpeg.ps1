param(
    [string]$OutDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "bin")
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
$zipPath = Join-Path $env:TEMP ("ffmpeg-essentials-" + [guid]::NewGuid().ToString("N") + ".zip")
$extractDir = Join-Path $env:TEMP ("ffmpeg-extract-" + [guid]::NewGuid().ToString("N"))

Write-Host "Downloading FFmpeg Essentials..."
$curl = Get-Command curl.exe -ErrorAction SilentlyContinue
if ($curl) {
    & $curl.Source -L --fail --retry 3 -o $zipPath $url
    if ($LASTEXITCODE -ne 0) { throw "curl failed with exit code $LASTEXITCODE" }
} else {
    Invoke-WebRequest -Uri $url -OutFile $zipPath -UseBasicParsing
}

Write-Host "Extracting ffmpeg.exe and ffprobe.exe..."
Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

foreach ($name in @("ffmpeg.exe", "ffprobe.exe")) {
    $found = Get-ChildItem -Path $extractDir -Recurse -Filter $name | Select-Object -First 1
    if (-not $found) { throw "Missing $name in FFmpeg archive" }
    Copy-Item -Force $found.FullName (Join-Path $OutDir $name)
}

Remove-Item -Recurse -Force $extractDir, $zipPath -ErrorAction SilentlyContinue
Write-Host "FFmpeg is ready in $OutDir"
