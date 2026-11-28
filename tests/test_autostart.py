import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lol_helper.autostart import (
    LolWatcherState,
    build_helper_command,
    build_task_xml,
    sync_auto_start,
)


class AutoStartWatcherStateTests(unittest.TestCase):
    def test_triggers_once_per_lol_session_and_rearms_after_lol_exits(self):
        state = LolWatcherState()
        # Idle before LOL launches
        self.assertFalse(state.evaluate(set(), app_running=False))
        # LeagueClient.exe appears -> trigger once
        self.assertTrue(state.evaluate({100}, app_running=False))
        # LeagueClientUx.exe joins same session -> do not trigger again
        self.assertFalse(state.evaluate({100, 200}, app_running=True))
        # User manually exits helper while LOL is still open -> do not respawn
        self.assertFalse(state.evaluate({100, 200}, app_running=False))
        # LOL closes -> re-arm
        self.assertFalse(state.evaluate(set(), app_running=False))
        # LOL starts again -> trigger once
        self.assertTrue(state.evaluate({300}, app_running=False))

    def test_manual_helper_launch_marks_session_handled(self):
        state = LolWatcherState()
        self.assertFalse(state.evaluate({100}, app_running=True))
        self.assertFalse(state.evaluate({100}, app_running=False))


class AutoStartCommandAndXmlTests(unittest.TestCase):
    def test_frozen_command_uses_exe_directly(self):
        exe, args, cwd = build_helper_command(
            "--watch",
            frozen=True,
            executable=r"C:\Tools\LOL-Helper.exe",
        )
        self.assertTrue(exe.endswith("LOL-Helper.exe"))
        self.assertEqual(args, ["--watch"])
        self.assertEqual(cwd, str(Path(exe).parent))

    def test_source_command_prefers_pythonw_when_available(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            py = base / "python.exe"
            pyw = base / "pythonw.exe"
            script = base / "main.py"
            py.touch()
            pyw.touch()
            script.touch()
            exe, args, cwd = build_helper_command(
                "--watch",
                frozen=False,
                executable=str(py),
                script_path=script,
            )
            self.assertEqual(Path(exe), pyw.resolve())
            self.assertEqual(args, [str(script.resolve()), "--watch"])
            self.assertEqual(cwd, str(base.resolve()))

    def test_task_xml_escapes_paths_and_disables_battery_and_time_limits(self):
        xml = build_task_xml(
            r"D:\Games & Tools\LOL-Helper.exe",
            ["--watch"],
            r"D:\Games & Tools",
        )
        self.assertIn("<LogonTrigger>", xml)
        self.assertIn("<RunLevel>HighestAvailable</RunLevel>", xml)
        self.assertIn("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>", xml)
        self.assertIn("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)
        self.assertIn("D:\\Games &amp; Tools\\LOL-Helper.exe", xml)
        self.assertIn("<Arguments>--watch</Arguments>", xml)

    def test_sync_auto_start_toggles_task_and_watcher(self):
        with patch("lol_helper.autostart.sys.platform", "win32"), patch(
            "lol_helper.autostart.install_auto_start_task", return_value=True
        ) as install, patch(
            "lol_helper.autostart.ensure_watcher_running", return_value=True
        ) as ensure, patch(
            "lol_helper.autostart.stop_watcher"
        ) as stop, patch(
            "lol_helper.autostart.uninstall_auto_start_task", return_value=True
        ) as uninstall:
            self.assertTrue(sync_auto_start(True, logger=Mock()))
            install.assert_called_once()
            ensure.assert_called_once()
            stop.assert_not_called()
            uninstall.assert_not_called()

            self.assertTrue(sync_auto_start(False, logger=Mock()))
            stop.assert_called_once()
            uninstall.assert_called_once()


if __name__ == "__main__":
    unittest.main()
