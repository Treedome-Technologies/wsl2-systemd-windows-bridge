"""
test_wsl2_windows_events

Tests for wsl2-windows-events.py. PowerShell is replaced by a small Python
stand-in that prints event names, and systemctl by a recording fake, so
nothing touches Windows or the real user systemd instance. The unit files
are checked with systemd-analyze when it is installed.
"""

import base64
import contextlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))
SPEC =importlib.util.spec_from_file_location("wsl2_windows_events", PROJECT_DIR / "wsl2-windows-events.py")
we = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(we)

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


def source(*lines):
    """
    source

    Builds an event-source command that prints the given lines, like PowerShell would.

    Args:
        *lines (str): Lines to print (a trailing "\\r" mimics Windows line endings).

    Returns:
        list: The command line.
    """
    return [sys.executable, "-c", f"import sys; sys.stdout.write({''.join(f'{line}{chr(10)}' for line in lines)!r})"]


class FakeRunner:
    """
    FakeRunner

    Stands in for subprocess.run when publishing: records each command.

    Args:
        returncode (int): Exit status every command reports.
    """

    def __init__(self, returncode=0):
        """
        __init__

        Stores the exit status and starts an empty call record.

        Args:
            returncode (int): Exit status every command reports.
        """
        self.returncode = returncode
        self.calls = []

    def __call__(self, args, capture_output, text):
        """
        __call__

        Records the command and returns the configured result.

        Args:
            args (list): The command line.
            capture_output (bool): Ignored.
            text (bool): Ignored.

        Returns:
            SimpleNamespace: returncode and stderr.
        """
        self.calls.append(args)
        return SimpleNamespace(returncode=self.returncode, stderr="failed" if self.returncode else "")


def start(event):
    """
    start

    The command publish runs for an event.

    Args:
        event (str): Event name.

    Returns:
        list: The expected systemctl command line.
    """
    return ["systemctl", "--user", "start", "--no-block", f"windows-{event}.target"]


class BridgeTest(unittest.TestCase):
    """
    BridgeTest

    Publishing, the read loop, the PowerShell script, and the unit files.
    """

    def test_publish_starts_the_target_without_blocking(self):
        """
        test_publish_starts_the_target_without_blocking

        An event starts windows-<event>.target with --no-block.
        """
        runner = FakeRunner()
        with self.assertLogs(we.log, "INFO"):
            we.publish("unlock", runner)
        self.assertEqual(runner.calls, [start("unlock")])

    def test_publish_logs_a_failed_start(self):
        """
        test_publish_logs_a_failed_start

        A failing systemctl is logged as an error, not raised.
        """
        with self.assertLogs(we.log, "ERROR"):
            we.publish("lock", FakeRunner(returncode=1))

    def test_bridge_publishes_known_events_and_ignores_the_rest(self):
        """
        test_bridge_publishes_known_events_and_ignores_the_rest

        Known names are published (CRLF tolerated), blank lines skipped, and
        anything else logged as a warning.
        """
        runner = FakeRunner()
        with self.assertLogs(we.log, "INFO") as logs:
            status = we.bridge(source("ready", "unlock", "", "bogus", "resume\r"), runner=runner)
        self.assertEqual(status, 0)
        self.assertEqual(runner.calls, [start("unlock"), start("resume")])
        self.assertTrue(any("Listening" in line for line in logs.output))
        self.assertTrue(any("bogus" in line and "WARNING" in line for line in logs.output))

    def test_bridge_skips_disabled_events(self):
        """
        test_bridge_skips_disabled_events

        Only the enabled events are published; disabled ones are not warnings.
        """
        runner = FakeRunner()
        with self.assertNoLogs(we.log, "WARNING"):
            we.bridge(source("lock", "unlock", "suspend"), events=("unlock",), runner=runner)
        self.assertEqual(runner.calls, [start("unlock")])

    def test_bridge_returns_the_source_exit_status(self):
        """
        test_bridge_returns_the_source_exit_status

        The event source's exit status is passed back.
        """
        self.assertEqual(we.bridge([sys.executable, "-c", "raise SystemExit(3)"], runner=FakeRunner()), 3)

    def test_powershell_command_encodes_the_script(self):
        """
        test_powershell_command_encodes_the_script

        -EncodedCommand carries PS_SCRIPT as base64 UTF-16LE, and PowerShell
        runs MTA: in STA, SystemEvents' hidden window lives on the sleeping
        main thread, so no session or power event is ever dispatched.
        """
        with mock.patch.object(we.settings, "powershell", return_value="/fake/powershell.exe"):
            command = we.powershell_command()
        self.assertEqual(
            command[:-1], ["/fake/powershell.exe", "-MTA", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
        )
        self.assertEqual(base64.b64decode(command[-1]).decode("utf-16-le"), we.PS_SCRIPT)

    def test_script_and_python_agree_on_event_names(self):
        """
        test_script_and_python_agree_on_event_names

        Every name the C# handlers emit is in EVENTS, and vice versa.
        """
        self.assertEqual(set(re.findall(r'Emit\("(\w+)"\)', we.PS_SCRIPT)), set(we.EVENTS))

    def test_every_event_has_exactly_one_target_file(self):
        """
        test_every_event_has_exactly_one_target_file

        units/ holds a windows-<event>.target for each event and no others.
        """
        names = {path.name for path in (PROJECT_DIR / "units").glob("windows-*.target")}
        self.assertEqual(names, {f"windows-{event}.target" for event in we.EVENTS})

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze not installed")
    def test_target_files_verify(self):
        """
        test_target_files_verify

        systemd-analyze accepts every target file.
        """
        units = sorted(str(path) for path in (PROJECT_DIR / "units").iterdir())
        result = subprocess.run(["systemd-analyze", "--user", "verify", *units], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_main_without_arguments_prints_help(self):
        """
        test_main_without_arguments_prints_help

        No arguments prints usage and returns 1.
        """
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["wsl2-windows-events.py"]), contextlib.redirect_stdout(out):
            self.assertEqual(we.main(), 1)
        self.assertIn("usage:", out.getvalue())

    def test_main_run_fails_whenever_powershell_exits(self):
        """
        test_main_run_fails_whenever_powershell_exits

        Even a clean exit of the event source is a failure, so systemd restarts it.
        """
        with mock.patch.object(sys, "argv", ["wsl2-windows-events.py", "run"]), \
                mock.patch.object(we, "powershell_command", return_value=source("ready")), \
                mock.patch.object(we.settings, "load", return_value=SimpleNamespace(events=we.EVENTS)), \
                self.assertLogs(we.log, "ERROR"):
            self.assertEqual(we.main(), 1)

    def test_main_with_an_invalid_config_exits_2_without_starting_powershell(self):
        """
        test_main_with_an_invalid_config_exits_2_without_starting_powershell

        Exit status 2 (the one the unit does not restart on) for an invalid
        config.toml or when powershell.exe cannot be located.
        """
        error = we.settings.SettingsError("bad")
        for load, powershell in (
            ({"side_effect": error}, {"return_value": "/fake/powershell.exe"}),
            ({"return_value": SimpleNamespace(events=we.EVENTS)}, {"side_effect": error}),
        ):
            with self.subTest(load=load, powershell=powershell), \
                    mock.patch.object(sys, "argv", ["wsl2-windows-events.py", "run"]), \
                    mock.patch.object(we.settings, "load", **load), \
                    mock.patch.object(we.settings, "powershell", **powershell), \
                    mock.patch.object(we, "bridge") as bridge, \
                    self.assertLogs(we.log, "ERROR"):
                self.assertEqual(we.main(), 2)
            bridge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
