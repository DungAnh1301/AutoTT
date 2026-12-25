import os
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import main


class TestAdministratorStartup(unittest.TestCase):
    def setUp(self):
        self.windows = Mock()
        self.shell = self.windows.shell32
        self.shell.IsUserAnAdmin.return_value = False
        self.shell.ShellExecuteW.return_value = 33
        self.arguments = ["AutoTT", "--label", "Thư mục có dấu"]
        self.enterContext(patch.object(main.ctypes, "windll", self.windows, create=True))
        self.enterContext(patch.object(main, "os", SimpleNamespace(name="nt", environ=os.environ)))
        self.enterContext(patch.object(main.sys, "argv", self.arguments.copy()))
        self.enterContext(patch.object(main.sys, "frozen", False, create=True))

    def test_elevated_launch_does_not_prompt_twice(self):
        self.shell.IsUserAnAdmin.return_value = True
        main.sys.argv.insert(1, main._UAC_RELAUNCH)
        main._ensure_admin_on_startup()
        self.assertEqual(main.sys.argv, self.arguments)
        self.shell.ShellExecuteW.assert_not_called()
        self.windows.user32.MessageBoxW.assert_not_called()

    def test_source_uses_runas_and_preserves_arguments_even_with_old_opt_out(self):
        with patch.dict(os.environ, AUTOTT_NO_UAC="1"), patch.object(Path, "is_file", return_value=True):
            with self.assertRaises(SystemExit) as exit_status:
                main._ensure_admin_on_startup()
        self.assertEqual(exit_status.exception.code, 0)
        params = [str(Path(main.__file__).resolve()), main._UAC_RELAUNCH, *self.arguments[1:]]
        self.shell.ShellExecuteW.assert_called_once_with(
            None, "runas", str(Path(main.sys.executable).with_name("pythonw.exe")),
            subprocess.list2cmdline(params), str(main.BASE_DIR), 1,
        )
        self.windows.user32.MessageBoxW.assert_not_called()

    def test_portable_relaunch_uses_exe_directory_without_python_script(self):
        main.sys.frozen = True
        executable = main.BASE_DIR / "Portable folder" / "AutoTT.exe"
        with patch.object(main.sys, "executable", str(executable)), self.assertRaises(SystemExit) as exit_status:
            main._ensure_admin_on_startup()
        self.assertEqual(exit_status.exception.code, 0)
        self.shell.ShellExecuteW.assert_called_once_with(
            None, "runas", str(executable), subprocess.list2cmdline([main._UAC_RELAUNCH, *self.arguments[1:]]),
            str(executable.parent), 1,
        )

    def test_declined_or_blocked_uac_stops_before_app_initialization(self):
        with patch.object(main, "QApplication") as app, patch.object(main, "_acquire_single_instance_mutex") as mutex:
            for result in (0, 5, 32, OSError("UAC blocked")):
                with self.subTest(result=result):
                    self.shell.ShellExecuteW.side_effect = [result]
                    self.windows.user32.MessageBoxW.reset_mock()
                    with self.assertRaises(SystemExit) as exit_status:
                        main.main()
                    self.assertEqual(exit_status.exception.code, 1)
                    self.windows.user32.MessageBoxW.assert_called_once()
            app.assert_not_called()
            mutex.assert_not_called()

    def test_failed_elevation_does_not_loop(self):
        main.sys.argv.insert(1, main._UAC_RELAUNCH)
        with self.assertRaises(SystemExit) as exit_status:
            main._ensure_admin_on_startup()
        self.assertEqual(exit_status.exception.code, 1)
        self.shell.ShellExecuteW.assert_not_called()
        self.windows.user32.MessageBoxW.assert_called_once()

    def test_non_windows_launch_is_unchanged(self):
        main.os.name = "posix"
        main._ensure_admin_on_startup()
        self.shell.IsUserAnAdmin.assert_not_called()
        self.shell.ShellExecuteW.assert_not_called()
