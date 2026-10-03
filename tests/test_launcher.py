import json
import logging
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from lol_helper.config import Settings
from lol_helper.launcher import launch_game


class GameLauncherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.executable = Path(folder.name) / "英雄联盟 WeGame" / "launcher.exe"
        self.executable.parent.mkdir()
        self.executable.touch()
        self.settings = Settings(game_executable=str(self.executable))
        self.logger = Mock(spec=logging.Logger)
        platform = patch("lol_helper.launcher.sys.platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)
        popen = patch("lol_helper.launcher.subprocess.Popen")
        self.popen = popen.start()
        self.addCleanup(popen.stop)
        self.popen.return_value.pid = 12345
        self.popen.return_value.wait.side_effect = subprocess.TimeoutExpired("launcher", 2)

    def test_starts_executable_once_in_its_own_working_directory(self):
        self.assertIsNone(launch_game(self.settings, self.logger))
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args.args, ([str(self.executable)],))
        self.assertEqual(self.popen.call_args.kwargs["cwd"], str(self.executable.parent))
        self.assertEqual(self.popen.call_args.kwargs["creationflags"],
                         getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_disabled_launch_does_not_open_game(self):
        self.settings.launch_game_on_startup = False
        self.assertIsNone(launch_game(self.settings, self.logger))
        self.popen.assert_not_called()

    def test_missing_executable_reports_failure_without_raising(self):
        self.executable.unlink()
        error = launch_game(self.settings, self.logger)
        self.assertIn(str(self.executable), error)
        self.popen.assert_not_called()
        self.logger.warning.assert_called_once()

    def test_process_creation_failure_reports_failure_without_raising(self):
        self.popen.side_effect = OSError("launch denied")
        error = launch_game(self.settings, self.logger)
        self.assertIn(str(self.executable), error)
        self.logger.warning.assert_called_once()

    def test_expands_environment_variables_in_executable_path(self):
        self.settings.game_executable = "$LOL_HELPER_TEST_EXECUTABLE"
        with patch.dict("os.environ", LOL_HELPER_TEST_EXECUTABLE=str(self.executable)):
            self.assertIsNone(launch_game(self.settings, self.logger))
        self.assertEqual(self.popen.call_args.args, ([str(self.executable)],))

    def test_reports_immediate_abnormal_exit(self):
        self.popen.return_value.wait.side_effect = None
        self.popen.return_value.wait.return_value = 5
        self.assertIn("5", launch_game(self.settings, self.logger))
        self.logger.warning.assert_called_once()

    def test_accepts_successful_handoff_exit(self):
        self.popen.return_value.wait.side_effect = None
        self.popen.return_value.wait.return_value = 0
        self.assertIsNone(launch_game(self.settings, self.logger))
        self.logger.warning.assert_not_called()

    def test_frozen_launch_restores_dll_directory_even_when_creation_fails(self):
        bundle = str(self.executable.parent / "_MEI_test")
        kernel32 = Mock()
        kernel32.SetDllDirectoryW.return_value = 1
        with patch("lol_helper.launcher.sys.frozen", True, create=True), \
                patch("lol_helper.launcher.sys._MEIPASS", bundle, create=True), \
                patch("lol_helper.launcher.ctypes.WinDLL", return_value=kernel32, create=True):
            self.popen.side_effect = lambda *_args, **_kwargs: self._fail_after_dll_reset(kernel32)
            self.assertIsNotNone(launch_game(self.settings, self.logger))
        self.assertEqual(kernel32.SetDllDirectoryW.call_args_list, [call(None), call(bundle)])

    def _fail_after_dll_reset(self, kernel32):
        kernel32.SetDllDirectoryW.assert_called_once_with(None)
        raise OSError("launch denied")

    def test_frozen_launch_does_not_pass_bundle_paths_or_private_variables(self):
        bundle = self.executable.parent / "_MEI_test"
        system_path = str(self.executable.parent / "system")
        kernel32 = Mock()
        kernel32.SetDllDirectoryW.return_value = 1
        environment = {"PATH": os.pathsep.join([str(bundle), str(bundle / "DLLs"), system_path]),
                       "_PYI_APPLICATION_HOME_DIR": str(bundle), "KEEP_ME": "value"}
        with patch("lol_helper.launcher.sys.frozen", True, create=True), \
                patch("lol_helper.launcher.sys._MEIPASS", str(bundle), create=True), \
                patch("lol_helper.launcher.ctypes.WinDLL", return_value=kernel32, create=True), \
                patch.dict("os.environ", environment, clear=True):
            self.assertIsNone(launch_game(self.settings, self.logger))
        child_env = self.popen.call_args.kwargs["env"]
        self.assertEqual(child_env["PATH"], system_path)
        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", child_env)
        self.assertEqual(child_env["KEEP_ME"], "value")


class LauncherSettingsTests(unittest.TestCase):
    def test_old_config_uses_direct_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text('{"auto_accept": false, "game_shortcut": "old.lnk"}', encoding="utf-8")
            settings = Settings.load(path)
        self.assertFalse(settings.auto_accept)
        self.assertTrue(settings.launch_game_on_startup)
        self.assertEqual(settings.game_executable,
                         r"D:\WeGameApps\英雄联盟\WeGameLauncher\launcher.exe")

    def test_custom_launch_settings_roundtrip(self):
        expected = Settings(launch_game_on_startup=False,
                            game_executable="C:/Games/英雄联盟/launcher.exe")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            expected.save(path)
            self.assertEqual(Settings.load(path), expected)

    def test_invalid_launch_fields_keep_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            for executable in (None, 42, "  ", ["launcher.exe"]):
                with self.subTest(executable=executable):
                    path.write_text(json.dumps({
                        "launch_game_on_startup": "false",
                        "game_executable": executable,
                    }), encoding="utf-8")
                    self.assertEqual(Settings.load(path), Settings())


if __name__ == "__main__":
    unittest.main()
