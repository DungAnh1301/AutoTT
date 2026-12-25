import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from config.settings import ensure_country_defaults
from core import updater


class TestUpdateConfig(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / "data"
        self.data.mkdir()

    def run_script(self, script):
        if not shutil.which("powershell.exe"):
            self.skipTest("Cần Windows PowerShell để kiểm thử trình cập nhật")
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference = 'Stop'\n$AppDir = (Get-Location).Path\n$LogDir = $AppDir\n" + script],
            cwd=self.root, capture_output=True, timeout=20, creationflags=updater.CREATE_NO_WINDOW,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_bundled_countries_only_seed_a_new_install(self):
        bundled = self.root / "_internal"
        bundled.mkdir()
        template = bundled / "countries.txt"
        template.write_bytes(b"US:original")
        ensure_country_defaults(self.root, bundled)
        self.assertEqual((self.root / "countries.txt").read_bytes(), b"US:original")
        template.write_bytes(b"US:updated")
        ensure_country_defaults(self.root, bundled)
        self.assertEqual((self.root / "countries.txt").read_bytes(), b"US:original")

    def test_updaters_snapshot_before_install_and_restore_before_launch(self):
        for script, install_step in (
            (updater._PORTABLE_UPDATE_PS1, "$newInternal ="),
            (updater._SOURCE_UPDATE_PS1, "pull --ff-only"),
        ):
            self.assertLess(script.index("$savedConfigs = @(Backup-AutoTTConfig)"), script.index(install_step))
            self.assertLess(script.index(install_step), script.index("\nRestore-AutoTTConfig\n"))
            self.assertLess(script.index("\nRestore-AutoTTConfig\n"), script.index("Start-Process -FilePath"))

    def test_update_guard_restores_deleted_and_replaced_files_byte_for_byte(self):
        originals = {
            self.data / "upload_config.json": b'{"schedule_days":2,"turbo":false}',
            self.data / "render_config.json": '{"split_count":"5~6","label":"Tập"}'.encode(),
            self.data / "app_settings.json": b'{"auto_update_check":false}',
            self.data / "upload_v32_config.json": b'{"schedule_days":0}',
            self.root / "countries.txt": b"FR:local-region\r\n",
        }
        for path, contents in originals.items():
            path.write_bytes(contents)
        original_time = (self.data / "app_settings.json").stat().st_mtime_ns
        self.run_script(updater._UPDATE_CONFIG_PS1 + r"""
            $savedConfigs = @(Backup-AutoTTConfig)
            Rename-Item -LiteralPath '.\data\render_config.json' -NewName 'missing.json'
            Set-Content -LiteralPath '.\data\upload_config.json' -Value '{"schedule_days":1}'
            Set-Content -LiteralPath '.\countries.txt' -Value 'US:default'
            Restore-AutoTTConfig
        """)
        backups = list((self.data / "backups").glob("pre_update_*"))
        self.assertEqual(len(backups), 1)
        for path, contents in originals.items():
            self.assertEqual(path.read_bytes(), contents)
            self.assertEqual((backups[0] / path.name).read_bytes(), contents)
        self.assertEqual((self.data / "app_settings.json").stat().st_mtime_ns, original_time)

    def test_source_update_allows_git_progress_but_rejects_failure(self):
        if not shutil.which("git.exe"):
            self.skipTest("Cần Git cho Windows")
        source = updater._SOURCE_UPDATE_PS1
        pull = source[source.index("    Push-Location"):source.index("    $venvPy =")]
        setup = "$git = Get-Command git.exe\n$env:GIT_TRACE = '1'\n"
        self.run_script(setup + pull.replace("pull --ff-only", "--version"))
        self.run_script(setup + "try {\n" + pull.replace("pull --ff-only", "--invalid-autott-option")
                        + "} catch { if ($_.Exception.Message -like 'git pull that bai:*') { exit 0 } }\nexit 1")

    def test_unwritable_backup_stops_install(self):
        (self.data / "backups").write_bytes(b"not a directory")
        (self.data / "upload_config.json").write_bytes(b'{"schedule_days":2}')
        self.run_script(updater._UPDATE_CONFIG_PS1 + r"""
            try { $savedConfigs = @(Backup-AutoTTConfig) } catch { exit 0 }
            exit 1
        """)

    def test_migration_keeps_valid_settings_and_converts_legacy_upload(self):
        old_data = self.root / "old" / "data"
        old_data.mkdir(parents=True)
        (old_data / "upload_v32_config.json").write_bytes(b'{"schedule_days":2}')
        (old_data / "render_config.json").write_bytes(b'{invalid')
        (old_data.parent / "countries.txt").write_bytes(b"FR:custom")
        (self.data / "upload_config.json").write_bytes(b'{"schedule_days":1}')
        (self.data / "render_config.json").write_bytes(b'{"split_count":"5~6"}')
        (self.root / "countries.txt").write_bytes(b"US:default")
        script = (Path(__file__).resolve().parents[1] / "AutoTT-Migrate-Data.bat").read_text(encoding="utf-8-sig")
        helper = script[script.index("function Write-MigratedFile"):]
        setup = script[script.index("$newCountries ="):script.index("# 1) Database:")]
        migrate = script[script.index("$hasUploadConfig ="):script.index("foreach ($sub in @('avatars', 'backups'))")]
        self.run_script(helper[:helper.index("\n}\n") + 3] + r"""
            $newDir = $AppDir
            $oldDir = Join-Path $AppDir 'old'
            $oldData = Join-Path $oldDir 'data'
            $newData = Join-Path $newDir 'data'
            $backupDir = Join-Path $newData 'backups'
            $hadExisting = $false
        """ + setup + migrate)
        self.assertEqual(json.loads((self.data / "upload_config.json").read_bytes())["schedule_days"], 2)
        self.assertEqual(json.loads((self.data / "render_config.json").read_bytes())["split_count"], "5~6")
        self.assertEqual((self.root / "countries.txt").read_bytes(), b"FR:custom")
        self.assertEqual((self.data / "backups" / "countries.txt").read_bytes(), b"US:default")
