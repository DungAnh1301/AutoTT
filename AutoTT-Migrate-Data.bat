@echo off
chcp 65001 >nul
set "AUTOTT_MIGRATE_BAT=%~f0"
set "AUTOTT_MIGRATE_ARG=%~1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$t=[IO.File]::ReadAllText($env:AUTOTT_MIGRATE_BAT,[Text.Encoding]::UTF8); $m='#__AUTOTT_PS_START__'; $i=$t.LastIndexOf($m); if($i -lt 0){exit 1}; Invoke-Expression $t.Substring($i+$m.Length)"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
#__AUTOTT_PS_START__
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function Show-Msg([string]$Message, [string]$Icon = 'Information') {
    if ($env:AUTOTT_MIGRATE_SILENT -eq '1') {
        Write-Output $Message
        return
    }
    [System.Windows.Forms.MessageBox]::Show(
        $Message,
        'AutoTT - Chuyen du lieu sang ban moi',
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::$Icon
    ) | Out-Null
}

function Fail([string]$Message) {
    Show-Msg $Message 'Error'
    exit 1
}

function Pick-Folder([string]$Description, [string]$InitialPath = '') {
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = $Description
    $dlg.ShowNewFolderButton = $false
    if ($InitialPath -and (Test-Path -LiteralPath $InitialPath)) {
        $dlg.SelectedPath = $InitialPath
    }
    if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        return $dlg.SelectedPath
    }
    return $null
}

function Has-OldData([string]$Dir) {
    if (-not $Dir) { return $false }
    $db = Join-Path $Dir 'data\autott.db'
    $cfg = Join-Path $Dir 'data\app_settings.json'
    return ((Test-Path -LiteralPath $db) -or (Test-Path -LiteralPath $cfg))
}

function Write-MigratedFile([string]$Destination, [byte[]]$Content) {
    $tempFile = $Destination + '.migrate_' + [guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllBytes($tempFile, $Content)
        if ([IO.File]::Exists($Destination)) {
            [IO.File]::Replace($tempFile, $Destination, [System.Management.Automation.Language.NullString]::Value)
        } else {
            [IO.File]::Move($tempFile, $Destination)
        }
    } finally {
        Remove-Item -LiteralPath $tempFile -Force -ErrorAction SilentlyContinue
    }
}

try {
    $batPath = $env:AUTOTT_MIGRATE_BAT
    if (-not $batPath) { $batPath = $MyInvocation.MyCommand.Path }
    $scriptDir = if ($batPath) { Split-Path -Parent $batPath } else { (Get-Location).Path }

    # Thu muc MOI: uu tien thu muc dang chua file BAT neu co AutoTT.exe, hoac thu muc AutoTT con ben trong.
    $newDir = ''
    if (Test-Path -LiteralPath (Join-Path $scriptDir 'AutoTT.exe')) {
        $newDir = $scriptDir
    } elseif (Test-Path -LiteralPath (Join-Path $scriptDir 'AutoTT\AutoTT.exe')) {
        $newDir = Join-Path $scriptDir 'AutoTT'
    } else {
        $newDir = Pick-Folder 'Chon thu muc AutoTT MOI (thu muc co AutoTT.exe, tu v1.3.3 tro len)' $scriptDir
        if (-not $newDir) { exit 0 }
    }

    if (-not (Test-Path -LiteralPath (Join-Path $newDir 'AutoTT.exe'))) {
        Fail "Thu muc MOI khong co AutoTT.exe:`n$newDir`n`nHay giai nen ban moi (v1.3.3 tro len) roi chon dung thu muc chua AutoTT.exe."
    }

    # Thu muc CU: nhan tu keo-tha vao BAT, hoac tu dong tim, hoac cho chon.
    $oldDir = $env:AUTOTT_MIGRATE_ARG
    if ($oldDir) { $oldDir = $oldDir.Trim('"') }
    if (-not $oldDir -or -not (Test-Path -LiteralPath $oldDir) -or -not (Has-OldData $oldDir)) {
        $candidates = New-Object System.Collections.Generic.List[string]
        $tryPaths = @(
            (Join-Path $scriptDir '..\AutoTT'),
            (Join-Path $scriptDir 'AutoTT_cu'),
            'E:\AutoTT',
            'D:\AutoTT',
            'C:\AutoTT',
            (Join-Path $env:USERPROFILE 'Desktop\AutoTT'),
            (Join-Path $env:USERPROFILE 'Downloads\AutoTT')
        )
        $parentDir = Split-Path -Parent $newDir
        if ($parentDir -and (Test-Path -LiteralPath $parentDir)) {
            Get-ChildItem -LiteralPath $parentDir -Directory -ErrorAction SilentlyContinue | ForEach-Object {
                if (Has-OldData $_.FullName) { $tryPaths += $_.FullName }
            }
        }
        foreach ($p in $tryPaths) {
            try {
                if (-not (Test-Path -LiteralPath $p)) { continue }
                $full = (Resolve-Path -LiteralPath $p).Path.TrimEnd('\')
                if (($full -ieq $newDir.TrimEnd('\')) -or ($full -ieq $scriptDir.TrimEnd('\'))) { continue }
                if (-not (Has-OldData $full)) { continue }
                if (-not ($candidates -contains $full)) { $candidates.Add($full) }
            } catch {}
        }
        $suggest = if ($candidates.Count -gt 0) { $candidates[0] } else { '' }
        $oldDir = Pick-Folder 'Chon thu muc AutoTT CU (noi co data\autott.db)' $suggest
        if (-not $oldDir) { exit 0 }
    }

    $oldDir = (Resolve-Path -LiteralPath $oldDir).Path.TrimEnd('\')
    $newDir = (Resolve-Path -LiteralPath $newDir).Path.TrimEnd('\')
    if ($oldDir -ieq $newDir) {
        Fail "Thu muc CU va MOI dang la cung mot thu muc:`n$newDir`n`nHay giai nen ban v1.3.3 ra thu muc khac roi chay lai."
    }

    $oldData = Join-Path $oldDir 'data'
    $newData = Join-Path $newDir 'data'
    $oldDb = Join-Path $oldData 'autott.db'
    if (-not (Test-Path -LiteralPath $oldDb)) {
        Fail "Khong tim thay database cu tai:`n$oldDb`n`nHay chon dung thu muc AutoTT cu (thu muc co data\autott.db)."
    }

    New-Item -ItemType Directory -Force -Path $newData | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $newDir 'config') | Out-Null

    # Sao luu du lieu dang co trong thu muc MOI (neu co) truoc khi ghi de.
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
    $backupDir = Join-Path $newData "backups\pre_migrate_$stamp"
    $hadExisting = $false
    foreach ($pat in @('autott.db', 'autott.db-wal', 'autott.db-shm', 'autott.db-journal', '*.json')) {
        Get-ChildItem -LiteralPath $newData -Filter $pat -File -ErrorAction SilentlyContinue | ForEach-Object {
            if (-not $hadExisting) { New-Item -ItemType Directory -Force -Path $backupDir | Out-Null; $hadExisting = $true }
            Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $backupDir $_.Name) -Force
        }
    }
    $newCookie = Join-Path $newDir 'config\youtube_cookies.txt'
    if (Test-Path -LiteralPath $newCookie) {
        if (-not $hadExisting) { New-Item -ItemType Directory -Force -Path $backupDir | Out-Null; $hadExisting = $true }
        Copy-Item -LiteralPath $newCookie -Destination (Join-Path $backupDir 'youtube_cookies.txt') -Force
    }

    $newCountries = Join-Path $newDir 'countries.txt'
    if (Test-Path -LiteralPath $newCountries -PathType Leaf) {
        if (-not $hadExisting) { New-Item -ItemType Directory -Force -Path $backupDir | Out-Null; $hadExisting = $true }
        Copy-Item -LiteralPath $newCountries -Destination (Join-Path $backupDir 'countries.txt') -Force
    }

    $copied = New-Object System.Collections.Generic.List[string]
    $warnings = New-Object System.Collections.Generic.List[string]

    # 1) Database: dung SQLite Online Backup API de copy an toan ca khi AutoTT cu dang chay / dang co WAL.
    $sqliteDll = Join-Path $newDir '_internal\sqlite3.dll'
    $dbMode = ''
    $sqliteErr = ''

    # Uu tien Python co san (venv ban cu / Python he thong) de backup DB, on dinh ca voi duong dan tieng Viet.
    $pyCandidates = @(
        (Join-Path $oldDir '.venv\Scripts\python.exe'),
        (Join-Path $oldDir 'venv\Scripts\python.exe'),
        (Join-Path $oldDir 'runtime\python\python.exe')
    )
    $pyCmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pyCmd) { $pyCandidates += $pyCmd.Source }
    foreach ($pyExe in $pyCandidates) {
        if ($dbMode) { break }
        if (-not $pyExe -or -not (Test-Path -LiteralPath $pyExe)) { continue }
        $tmpDb = Join-Path $newData ("autott.db.migrate_" + [guid]::NewGuid().ToString('N'))
        $pyFile = Join-Path $newData ("autott_migrate_" + [guid]::NewGuid().ToString('N') + ".py")
        $pyCode = "import sqlite3, sys`nsrc, dst = sys.argv[1], sys.argv[2]`ns = sqlite3.connect(src)`nd = sqlite3.connect(dst)`ntry:`n    s.backup(d)`nfinally:`n    d.close()`n    s.close()`nprint('OK')"
        [System.IO.File]::WriteAllText($pyFile, $pyCode, (New-Object System.Text.UTF8Encoding($false)))
        try {
            $pyOut = & $pyExe $pyFile $oldDb $tmpDb 2>&1
            if (($LASTEXITCODE -eq 0) -and (Test-Path -LiteralPath $tmpDb) -and ((Get-Item -LiteralPath $tmpDb).Length -gt 0)) {
                foreach ($f in @('autott.db', 'autott.db-wal', 'autott.db-shm', 'autott.db-journal')) {
                    Remove-Item -LiteralPath (Join-Path $newData $f) -Force -ErrorAction SilentlyContinue
                }
                Move-Item -LiteralPath $tmpDb -Destination (Join-Path $newData 'autott.db') -Force
                $dbMode = 'online-backup Python sqlite3 (an toan ca khi app cu dang chay)'
            } else {
                $sqliteErr = "Python backup: " + (($pyOut | Out-String).Trim())
            }
        } catch {
            $sqliteErr = "Python backup: " + $_.Exception.Message
        } finally {
            Remove-Item -LiteralPath $pyFile -Force -ErrorAction SilentlyContinue
            if (-not $dbMode -and (Test-Path -LiteralPath $tmpDb)) {
                Remove-Item -LiteralPath $tmpDb -Force -ErrorAction SilentlyContinue
            }
        }
    }

    if ((-not $dbMode) -and (Test-Path -LiteralPath $sqliteDll)) {
        $tmpDb = Join-Path $newData ("autott.db.migrate_" + [guid]::NewGuid().ToString('N'))
        try {
            $dllCs = $sqliteDll.Replace('"', '""')
            $cs = @"
using System;
using System.Runtime.InteropServices;
public static class AutoTTSqliteBackup {
    [DllImport(@"$dllCs", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_initialize();
    [DllImport(@"$dllCs", CallingConvention = CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
    private static extern int sqlite3_open_v2([MarshalAs(UnmanagedType.LPUTF8Str)] string filename, out IntPtr db, int flags, IntPtr vfs);
    [DllImport(@"$dllCs", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_close(IntPtr db);
    [DllImport(@"$dllCs", CallingConvention = CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
    private static extern IntPtr sqlite3_backup_init(IntPtr dest, [MarshalAs(UnmanagedType.LPUTF8Str)] string destName, IntPtr src, [MarshalAs(UnmanagedType.LPUTF8Str)] string srcName);
    [DllImport(@"$dllCs", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_backup_step(IntPtr backup, int pages);
    [DllImport(@"$dllCs", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_backup_finish(IntPtr backup);
    public static string Run(string src, string dst) {
        IntPtr dbSrc = IntPtr.Zero, dbDst = IntPtr.Zero, bk = IntPtr.Zero;
        try {
            int initRc = sqlite3_initialize();
            if (initRc != 0) return "init_rc=" + initRc;
            int rc = sqlite3_open_v2(src, out dbSrc, 0x00000002, IntPtr.Zero);
            if (rc != 0) return "open_src_rc=" + rc;
            rc = sqlite3_open_v2(dst, out dbDst, 0x00000006, IntPtr.Zero);
            if (rc != 0) return "open_dst_rc=" + rc;
            bk = sqlite3_backup_init(dbDst, "main", dbSrc, "main");
            if (bk == IntPtr.Zero) return "backup_init_failed";
            int step = 0;
            int tries = 0;
            while (tries < 80) {
                step = sqlite3_backup_step(bk, -1);
                if (step == 5 || step == 6) { System.Threading.Thread.Sleep(150); tries++; continue; }
                break;
            }
            sqlite3_backup_finish(bk); bk = IntPtr.Zero;
            if (step != 101) return "backup_step_rc=" + step;
            return "OK";
        } finally {
            if (bk != IntPtr.Zero) sqlite3_backup_finish(bk);
            if (dbDst != IntPtr.Zero) sqlite3_close(dbDst);
            if (dbSrc != IntPtr.Zero) sqlite3_close(dbSrc);
        }
    }
}
"@
            $oldTemp = $env:TEMP; $oldTmp = $env:TMP
            $compileTemp = Join-Path $newDir ("temp\_migrate_compile_" + [guid]::NewGuid().ToString('N'))
            try {
                New-Item -ItemType Directory -Force -Path $compileTemp | Out-Null
                $env:TEMP = $compileTemp; $env:TMP = $compileTemp
                Add-Type -TypeDefinition $cs -Language CSharp
            } finally {
                $env:TEMP = $oldTemp; $env:TMP = $oldTmp
            }
            $res = [AutoTTSqliteBackup]::Run($oldDb, $tmpDb)
            if ($res -ne 'OK' -or -not (Test-Path -LiteralPath $tmpDb) -or ((Get-Item -LiteralPath $tmpDb).Length -le 0)) {
                throw "SQLite online backup loi: $res"
            }
            foreach ($f in @('autott.db', 'autott.db-wal', 'autott.db-shm', 'autott.db-journal')) {
                Remove-Item -LiteralPath (Join-Path $newData $f) -Force -ErrorAction SilentlyContinue
            }
            Move-Item -LiteralPath $tmpDb -Destination (Join-Path $newData 'autott.db') -Force
            $dbMode = 'online-backup (an toan ca khi app cu dang chay)'
        } catch {
            if (Test-Path -LiteralPath $tmpDb) { Remove-Item -LiteralPath $tmpDb -Force -ErrorAction SilentlyContinue }
            $sqliteErr = $_.Exception.Message
        }
    }

    if (-not $dbMode) {
        # Fallback: copy bo db + wal + shm. Chi an toan nhat khi AutoTT cu da tat.
        foreach ($f in @('autott.db', 'autott.db-wal', 'autott.db-shm', 'autott.db-journal')) {
            Remove-Item -LiteralPath (Join-Path $newData $f) -Force -ErrorAction SilentlyContinue
        }
        foreach ($f in @('autott.db', 'autott.db-wal', 'autott.db-shm', 'autott.db-journal')) {
            $src = Join-Path $oldData $f
            if (Test-Path -LiteralPath $src) {
                Copy-Item -LiteralPath $src -Destination (Join-Path $newData $f) -Force
            }
        }
        $dbMode = 'copy file db+wal (khuyen nghi tat AutoTT cu truoc)'
        if ($sqliteErr) { $warnings.Add("SQLite online backup khong chay duoc ($sqliteErr) - da fallback copy file db+wal.") }
    }

    # 2) Copy cac file JSON cau hinh, cookie, agy.exe, avatars/backups.
    $hasUploadConfig = Test-Path -LiteralPath (Join-Path $oldData 'upload_config.json') -PathType Leaf
    $objectConfigs = @('app_settings.json', 'render_config.json', 'upload_config.json', 'upload_v32_config.json')
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    Get-ChildItem -LiteralPath $oldData -Filter '*.json' -File -ErrorAction SilentlyContinue | ForEach-Object {
        $name = $_.Name
        try {
            $bytes = [IO.File]::ReadAllBytes($_.FullName)
            $json = $utf8.GetString($bytes).TrimStart([char]0xFEFF).Trim()
            if (-not $json -or ($objectConfigs -contains $name -and -not $json.StartsWith('{'))) {
                throw 'Invalid configuration'
            }
            ConvertFrom-Json -InputObject $json -ErrorAction Stop | Out-Null
        } catch {
            $warnings.Add("Bo qua $name vi khong doc duoc hoac JSON khong hop le.")
            return
        }
        try {
            Write-MigratedFile (Join-Path $newData $name) $bytes
            $copied.Add($name)
            if (-not $hasUploadConfig -and $name -eq 'upload_v32_config.json') {
                Write-MigratedFile (Join-Path $newData 'upload_config.json') $bytes
                $copied.Add('upload_config.json (tu upload_v32_config.json)')
            }
        } catch {
            $warnings.Add("Khong copy duoc $name : $($_.Exception.Message)")
        }
    }
    $oldCountries = Join-Path $oldDir 'countries.txt'
    if (Test-Path -LiteralPath $oldCountries -PathType Leaf) {
        try {
            Write-MigratedFile $newCountries ([IO.File]::ReadAllBytes($oldCountries))
            $copied.Add('countries.txt')
        } catch {
            $warnings.Add("Khong copy duoc countries.txt: $($_.Exception.Message)")
        }
    }
    foreach ($sub in @('avatars', 'backups')) {
        $srcSub = Join-Path $oldData $sub
        if (Test-Path -LiteralPath $srcSub) {
            $dstSub = Join-Path $newData $sub
            New-Item -ItemType Directory -Force -Path $dstSub | Out-Null
            & robocopy $srcSub $dstSub /E /NFL /NDL /NJH /NJS /NP /R:1 /W:1 | Out-Null
            if ($LASTEXITCODE -ge 8) {
                $warnings.Add("Copy thu muc $sub bi loi (robocopy $LASTEXITCODE)")
            } else {
                $copied.Add("$sub\")
            }
        }
    }
    $oldCookie = Join-Path $oldDir 'config\youtube_cookies.txt'
    if (Test-Path -LiteralPath $oldCookie) {
        try {
            Copy-Item -LiteralPath $oldCookie -Destination $newCookie -Force -ErrorAction Stop
            $copied.Add('config\youtube_cookies.txt')
        } catch {
            $warnings.Add("Khong copy duoc youtube_cookies.txt: $($_.Exception.Message)")
        }
    }
    $oldAgy = Join-Path $oldDir 'bin\agy.exe'
    $newAgy = Join-Path $newDir 'bin\agy.exe'
    if ((Test-Path -LiteralPath $oldAgy) -and (-not (Test-Path -LiteralPath $newAgy))) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $newAgy) | Out-Null
        Copy-Item -LiteralPath $oldAgy -Destination $newAgy -Force
        $copied.Add('bin\agy.exe')
    }

    $newDb = Join-Path $newData 'autott.db'
    $dbSizeMb = [math]::Round((Get-Item -LiteralPath $newDb).Length / 1MB, 2)
    $msg = "CHUYEN DU LIEU XONG!`n`n"
    $msg += "Thu muc cu:  $oldDir`n"
    $msg += "Thu muc moi: $newDir`n"
    $msg += "Database:    autott.db ($dbSizeMb MB) - $dbMode`n"
    if ($copied.Count -gt 0) { $msg += "Da copy:     " + ($copied -join ', ') + "`n" }
    if ($hadExisting) { $msg += "Du lieu cu trong thu muc moi da duoc backup tai: data\backups\pre_migrate_$stamp`n" }
    if ($warnings.Count -gt 0) { $msg += "`nCANH BAO:`n- " + ($warnings -join "`n- ") + "`n" }
    $msg += "`nHay mo AutoTT.exe trong thu muc moi de kiem tra.`nNeu ban dang dang do tren AutoTT cu, hay de job do xong roi moi tat app cu."
    if ($warnings.Count -gt 0) { Show-Msg $msg 'Warning' } else { Show-Msg $msg 'Information' }
    exit 0
} catch {
    Show-Msg ("Co loi khi chuyen du lieu:`n`n" + $_.Exception.Message) 'Error'
    exit 1
}
