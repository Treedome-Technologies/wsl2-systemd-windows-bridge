"""
test_install

Tests for install.py. subprocess.run is replaced by a fake that records
systemctl/loginctl commands and decodes each PowerShell script it is given
(including the inner script of an elevated run), so nothing touches the
real user systemd instance, linger, or Task Scheduler.
"""

import base64
import contextlib
import dataclasses
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import install  # noqa: E402
import settings  # noqa: E402

######################################################################################
#                                      Globals                                       #
######################################################################################

DEFAULTS = settings.load(Path("/nonexistent/config.toml"))
USER = "PC\\user"
FAKE_POWERSHELL = "/fake/powershell.exe"
NS = {"t": install.TASK_NS}
TARGETS = [f"windows-{event}.target" for event in settings.EVENTS]

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


def decode(encoded):
    """
    decode

    Reverses install.encode.

    Args:
        encoded (str): base64 of UTF-16LE.

    Returns:
        str: The script.
    """
    return base64.b64decode(encoded).decode("utf-16-le")


class FakeRun:
    """
    FakeRun

    Stands in for subprocess.run. systemctl/loginctl calls are recorded as
    tuples; PowerShell calls as ("powershell", elevated, script), with the
    inner script of an elevated run decoded.

    Args:
        linger (str): What `loginctl show-user` reports.
        probe (str): What the existing-task check prints.
        fail (tuple): Command prefixes (tuples) or script substrings (str) that fail.
    """

    def __init__(self, linger="no", probe="", fail=()):
        """
        __init__

        Stores the canned answers and starts an empty call record.

        Args:
            linger (str): What `loginctl show-user` reports.
            probe (str): What the existing-task check prints.
            fail (tuple): Command prefixes (tuples) or script substrings (str) that fail.
        """
        self.linger = linger
        self.probe = probe
        self.fail = fail
        self.calls = []

    def __call__(self, args, capture_output, text):
        """
        __call__

        Records the call and returns a canned result.

        Args:
            args (list): The command line.
            capture_output (bool): Ignored.
            text (bool): Ignored.

        Returns:
            SimpleNamespace: returncode, stdout, stderr.
        """
        stdout = ""
        if args[0] == FAKE_POWERSHELL:
            script = decode(args[-1])
            inner = re.search(r"'-EncodedCommand','([^']+)'", script)
            call = ("powershell", bool(inner), decode(inner.group(1)) if inner else script)
            if "WindowsIdentity" in call[2]:
                stdout = USER + "\r\n"
            elif "exists:" in call[2]:
                stdout = self.probe
            failed = any(isinstance(item, str) and item in call[2] for item in self.fail)
        else:
            call = tuple(args)
            if call[:2] == ("loginctl", "show-user"):
                stdout = self.linger + "\n"
            failed = any(isinstance(item, tuple) and call[: len(item)] == item for item in self.fail)
        self.calls.append(call)
        return SimpleNamespace(returncode=1 if failed else 0, stdout=stdout, stderr="failed" if failed else "")


def systemctl_undo(service=True, targets=TARGETS):
    """
    systemctl_undo

    The systemctl commands uninstall runs for an install of the given units.

    Args:
        service (bool): Whether the service was enabled.
        targets (list): Linked targets, in install order.

    Returns:
        list: The expected commands.
    """
    units = ([install.SERVICE_FILE.name] if service else []) + list(reversed(targets))
    return [("systemctl", "--user", action, unit) for unit in units for action in ("stop", "disable")]


class InstallTest(unittest.TestCase):
    """
    InstallTest

    install.py against a FakeRun, with STATE_FILE and SERVICE_FILE in a temp folder.
    """

    def setUp(self):
        """
        setUp

        Points STATE_FILE and SERVICE_FILE at a temp folder.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, path in (("STATE_FILE", "install-state.json"), ("SERVICE_FILE", "wsl2-windows-events.service")):
            patcher = mock.patch.object(install, name, Path(tmp.name) / path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def use(self, fake, **overrides):
        """
        use

        Installs a FakeRun and a configuration for this test.

        Args:
            fake (FakeRun): The fake to use.
            **overrides: Settings fields to change from the defaults.

        Returns:
            FakeRun: The same fake.
        """
        config = dataclasses.replace(DEFAULTS, **overrides)
        for patcher in (
            mock.patch.object(install.subprocess, "run", fake),
            mock.patch.object(install.settings, "load", return_value=config),
            mock.patch.object(install.settings, "powershell", return_value=FAKE_POWERSHELL),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def powershell_calls(self, fake):
        """
        powershell_calls

        The PowerShell calls a fake recorded.

        Args:
            fake (FakeRun): The fake.

        Returns:
            list: ("powershell", elevated, script) entries.
        """
        return [call for call in fake.calls if call[0] == "powershell"]

    def test_full_install_and_uninstall_reverse_each_other(self):
        """
        test_full_install_and_uninstall_reverse_each_other

        Default config: targets, service, linger, then the elevated task
        registration; uninstall reverses it and deletes the record.
        """
        fake = self.use(FakeRun(probe="no-folder\r\n"))
        self.assertEqual(install.install(), 0)
        systemd = [call for call in fake.calls if call[0] != "powershell"]
        self.assertEqual(systemd, [
            *(("systemctl", "--user", "link", str(install.UNIT_DIR / target)) for target in TARGETS),
            ("systemctl", "--user", "enable", "--now", str(install.SERVICE_FILE)),
            ("loginctl", "show-user", install.getpass.getuser(), "--property=Linger", "--value"),
            ("loginctl", "enable-linger"),
        ])
        user, probe, register = self.powershell_calls(fake)
        self.assertFalse(user[1] or probe[1])
        self.assertTrue(register[1])
        self.assertEqual(fake.calls[-1], register)
        self.assertIn("-TaskName 'Start WSL2'", register[2])
        self.assertIn("-TaskName 'Update WSL2'", register[2])
        self.assertIn(
            f"ExecStart={install.quote(sys.executable)} {install.quote(install.SCRIPT)} run",
            install.SERVICE_FILE.read_text(),
        )
        state = json.loads(install.STATE_FILE.read_text())
        self.assertEqual(state["tasks"], {
            "folder": "\\wsl2-windows-events\\", "names": ["Start WSL2", "Update WSL2"],
            "elevated": True, "created_folder": True,
        })

        fake.calls.clear()
        self.assertEqual(install.uninstall(), 0)
        unregister = fake.calls[0]
        self.assertEqual(unregister[:2], ("powershell", True))
        self.assertLess(unregister[2].index("'Update WSL2'"), unregister[2].index("'Start WSL2'"))
        self.assertIn("DeleteFolder('wsl2-windows-events', 0)", unregister[2])
        self.assertEqual(fake.calls[1:], [("loginctl", "disable-linger"), *systemctl_undo()])
        self.assertFalse(install.STATE_FILE.exists())
        self.assertFalse(install.SERVICE_FILE.exists())

    def test_missing_powershell_stops_install_before_anything_changes(self):
        """
        test_missing_powershell_stops_install_before_anything_changes

        If wslpath cannot locate powershell.exe, install fails untouched.
        """
        fake = self.use(FakeRun())
        with mock.patch.object(install.settings, "powershell", side_effect=settings.SettingsError("no wslpath")), \
                self.assertLogs(install.log, "ERROR"):
            self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls, [])
        self.assertFalse(install.STATE_FILE.exists())

    def test_disabled_events_are_not_linked(self):
        """
        test_disabled_events_are_not_linked

        Only enabled events get their target linked.
        """
        fake = self.use(FakeRun(), events=("lock", "unlock"), tasks=False)
        install.install()
        links = [call[-1] for call in fake.calls if call[:3] == ("systemctl", "--user", "link")]
        self.assertEqual(links, [str(install.UNIT_DIR / "windows-lock.target"),
                                 str(install.UNIT_DIR / "windows-unlock.target")])

    def test_tasks_disabled_never_touches_windows(self):
        """
        test_tasks_disabled_never_touches_windows

        With [tasks] enabled = false there is no PowerShell call at all.
        """
        fake = self.use(FakeRun(), tasks=False)
        install.install()
        install.uninstall()
        self.assertEqual(self.powershell_calls(fake), [])

    def test_without_update_nothing_is_elevated(self):
        """
        test_without_update_nothing_is_elevated

        update = false registers only the start task, without UAC.
        """
        fake = self.use(FakeRun(), update=False)
        install.install()
        register = self.powershell_calls(fake)[-1]
        self.assertFalse(register[1])
        self.assertNotIn("Update WSL2", register[2])
        fake.calls.clear()
        install.uninstall()
        self.assertFalse(fake.calls[0][1])

    def test_existing_task_stops_install_before_anything_changes(self):
        """
        test_existing_task_stops_install_before_anything_changes

        A task with the same name is reported and nothing is installed.
        """
        fake = self.use(FakeRun(probe="exists:Start WSL2\r\n"))
        with self.assertLogs(install.log, "ERROR") as logs:
            self.assertEqual(install.install(), 1)
        self.assertIn("Start WSL2", logs.output[0])
        self.assertEqual([call[0] for call in fake.calls], ["powershell", "powershell"])
        self.assertFalse(install.STATE_FILE.exists())

    def test_existing_folder_is_not_removed(self):
        """
        test_existing_folder_is_not_removed

        A folder that existed before install is left on uninstall.
        """
        fake = self.use(FakeRun(probe=""))
        install.install()
        fake.calls.clear()
        install.uninstall()
        self.assertNotIn("DeleteFolder", fake.calls[0][2])

    def test_second_install_is_refused(self):
        """
        test_second_install_is_refused

        Installing over an existing install record fails without running anything.
        """
        fake = self.use(FakeRun(), tasks=False)
        install.install()
        fake.calls.clear()
        with self.assertLogs(install.log, "ERROR"):
            self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls, [])

    def test_failed_registration_rolls_everything_back(self):
        """
        test_failed_registration_rolls_everything_back

        If registering the tasks fails (for example UAC declined), the tasks,
        linger, service, and targets are undone and the record deleted.
        """
        fake = self.use(FakeRun(probe="no-folder", fail=("Register-ScheduledTask",)))
        with self.assertLogs(install.log, "ERROR"):
            self.assertEqual(install.install(), 1)
        register = next(i for i, call in enumerate(fake.calls) if " -Xml " in str(call))
        self.assertIn("Unregister-ScheduledTask", fake.calls[register + 1][2])
        self.assertEqual(fake.calls[register + 2:], [("loginctl", "disable-linger"), *systemctl_undo()])
        self.assertFalse(install.STATE_FILE.exists())

    def test_failed_link_rolls_back_only_what_was_done(self):
        """
        test_failed_link_rolls_back_only_what_was_done

        A failing first link undoes just that target.
        """
        fake = self.use(FakeRun(fail=(("systemctl", "--user", "link"),)), tasks=False)
        with self.assertLogs(install.log, "ERROR"):
            self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls[1:], systemctl_undo(service=False, targets=TARGETS[:1]))

    def test_settings_error_stops_install(self):
        """
        test_settings_error_stops_install

        An invalid config.toml fails install before anything runs.
        """
        fake = self.use(FakeRun())
        with mock.patch.object(install.settings, "load", side_effect=settings.SettingsError("bad")), \
                self.assertLogs(install.log, "ERROR"):
            self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls, [])

    def test_linger_that_was_already_on_is_left_alone(self):
        """
        test_linger_that_was_already_on_is_left_alone

        Install does not enable linger and uninstall does not disable it.
        """
        fake = self.use(FakeRun(linger="yes"), tasks=False)
        install.install()
        install.uninstall()
        self.assertNotIn(("loginctl", "enable-linger"), fake.calls)
        self.assertNotIn(("loginctl", "disable-linger"), fake.calls)

    def test_uninstall_without_a_record_does_nothing(self):
        """
        test_uninstall_without_a_record_does_nothing

        No install record means nothing to undo.
        """
        fake = self.use(FakeRun())
        with self.assertLogs(install.log, "WARNING"):
            self.assertEqual(install.uninstall(), 0)
        self.assertEqual(fake.calls, [])

    def test_unreadable_record_is_reported(self):
        """
        test_unreadable_record_is_reported

        A corrupt install record fails uninstall without running anything.
        """
        fake = self.use(FakeRun())
        install.STATE_FILE.write_text("{not json")
        with self.assertLogs(install.log, "ERROR"):
            self.assertEqual(install.uninstall(), 1)
        self.assertEqual(fake.calls, [])

    def test_main_without_arguments_prints_help(self):
        """
        test_main_without_arguments_prints_help

        No arguments prints usage and returns 1.
        """
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["install.py"]), contextlib.redirect_stdout(out):
            self.assertEqual(install.main(), 1)
        self.assertIn("usage:", out.getvalue())

    def test_main_dispatches_the_action(self):
        """
        test_main_dispatches_the_action

        `install` and `uninstall` run the matching function.
        """
        self.use(FakeRun(), tasks=False)
        with mock.patch.object(sys, "argv", ["install.py", "install"]):
            self.assertEqual(install.main(), 0)
        self.assertTrue(install.STATE_FILE.exists())
        with mock.patch.object(sys, "argv", ["install.py", "uninstall"]):
            self.assertEqual(install.main(), 0)
        self.assertFalse(install.STATE_FILE.exists())


class TaskDefinitionTest(unittest.TestCase):
    """
    TaskDefinitionTest

    The generated task XML and PowerShell scripts.
    """

    def tasks(self, **overrides):
        """
        tasks

        Parses the task definitions for a configuration.

        Args:
            **overrides: Settings fields to change from the defaults.

        Returns:
            dict: Task name -> (elevated, parsed XML root).
        """
        config = dataclasses.replace(DEFAULTS, **overrides)
        return {name: (elevated, ET.fromstring(xml)) for name, elevated, xml in install.windows_tasks(config, USER)}

    def test_update_task_updates_then_starts_the_start_task(self):
        """
        test_update_task_updates_then_starts_the_start_task

        Elevated, triggered on logon and wake, one-hour limit, and its two
        actions in order with the start task's full path.
        """
        elevated, task = self.tasks()["Update WSL2"]
        self.assertTrue(elevated)
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:RunLevel", namespaces=NS), "HighestAvailable")
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:LogonType", namespaces=NS), "InteractiveToken")
        self.assertEqual(task.findtext("t:Triggers/t:LogonTrigger/t:UserId", namespaces=NS), USER)
        self.assertEqual(task.findtext("t:Triggers/t:EventTrigger/t:Subscription", namespaces=NS), install.WAKE_QUERY)
        self.assertEqual(task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=NS), "PT1H")
        actions = [(a.findtext("t:Command", namespaces=NS), a.findtext("t:Arguments", namespaces=NS))
                   for a in task.findall("t:Actions/t:Exec", NS)]
        self.assertEqual(actions, [
            (install.WSL, "--update"),
            (install.SCHTASKS, '/run /tn "\\wsl2-windows-events\\Start WSL2"'),
        ])

    def test_start_task_keeps_wsl_running_unelevated(self):
        """
        test_start_task_keeps_wsl_running_unelevated

        Not elevated, no time limit, no second instance, battery-independent,
        logon-only when the update task chains to it.
        """
        elevated, task = self.tasks()["Start WSL2"]
        self.assertFalse(elevated)
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:RunLevel", namespaces=NS), "LeastPrivilege")
        self.assertEqual([t.tag.split("}")[1] for t in task.find("t:Triggers", NS)], ["LogonTrigger"])
        task_settings = {s.tag.split("}")[1]: s.text for s in task.find("t:Settings", NS)}
        self.assertEqual(task_settings, {
            "MultipleInstancesPolicy": "IgnoreNew", "DisallowStartIfOnBatteries": "false",
            "StopIfGoingOnBatteries": "false", "ExecutionTimeLimit": "PT0S",
        })
        self.assertEqual(
            task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS),
            f"--headless {install.WSL} --exec /usr/bin/sleep infinity",
        )

    def test_without_update_the_start_task_has_both_triggers(self):
        """
        test_without_update_the_start_task_has_both_triggers

        update = false: one task, triggered on logon and wake.
        """
        tasks = self.tasks(update=False)
        self.assertEqual(list(tasks), ["Start WSL2"])
        triggers = [t.tag.split("}")[1] for t in tasks["Start WSL2"][1].find("t:Triggers", NS)]
        self.assertEqual(triggers, ["LogonTrigger", "EventTrigger"])

    def test_distro_is_passed_to_wsl(self):
        """
        test_distro_is_passed_to_wsl

        A configured distro is selected with -d.
        """
        task = self.tasks(distro="Ubuntu")["Start WSL2"][1]
        self.assertIn(" -d Ubuntu --exec ", task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS))

    def test_elevated_command_wraps_the_script_and_fits_a_command_line(self):
        """
        test_elevated_command_wraps_the_script_and_fits_a_command_line

        Elevated, the script runs inside Start-Process -Verb RunAs; the full
        registration still fits Windows' 32767-character command line.
        """
        script = install.register_script(DEFAULTS.folder, install.windows_tasks(DEFAULTS, USER))
        fake = FakeRun()
        patch_powershell = mock.patch.object(install.settings, "powershell", return_value=FAKE_POWERSHELL)
        patch_powershell.start()
        self.addCleanup(patch_powershell.stop)
        with mock.patch.object(install.subprocess, "run", fake):
            install.powershell(script, "register", elevated=True)
        self.assertTrue(fake.calls[0][1])
        self.assertIn(script, fake.calls[0][2])
        with mock.patch.object(install.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="", stderr="")
            install.powershell(script, "register", elevated=True)
        outer = decode(run.call_args.args[0][-1])
        self.assertIn("-Verb RunAs", outer)
        self.assertLess(len(" ".join(run.call_args.args[0][1:])), 32767)

    def test_quote_escapes_for_execstart(self):
        """
        test_quote_escapes_for_execstart

        Spaces survive in quotes; backslashes, quotes, and % are escaped.
        """
        self.assertEqual(install.quote(Path('/a b/c"d%e\\f')), '"/a b/c\\"d%%e\\\\f"')

    def test_service_unit_runs_the_bridge_and_does_not_restart_on_config_errors(self):
        """
        test_service_unit_runs_the_bridge_and_does_not_restart_on_config_errors

        The generated unit starts the bridge with `run`, restarts it, and
        stops restarting on exit status 2.
        """
        unit = install.render_service("/usr/bin/python3", Path("/opt/some dir/wsl2-windows-events.py"))
        self.assertIn('ExecStart="/usr/bin/python3" "/opt/some dir/wsl2-windows-events.py" run\n', unit)
        for line in ("Restart=always", "RestartPreventExitStatus=2", "WantedBy=default.target"):
            self.assertIn(line + "\n", unit)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze not installed")
    def test_service_unit_verifies(self):
        """
        test_service_unit_verifies

        systemd-analyze accepts the unit generated for this checkout.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wsl2-windows-events.service"
            path.write_text(install.render_service(sys.executable, install.SCRIPT))
            result = subprocess.run(["systemd-analyze", "--user", "verify", str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_probe_checks_the_folder_and_each_name(self):
        """
        test_probe_checks_the_folder_and_each_name

        The probe looks up the folder in COM form and each task in it.
        """
        script = install.probe_script("\\Custom\\", ["Start WSL2", "Update WSL2"])
        self.assertIn("GetFolder('\\Custom')", script)
        self.assertIn("GetTask('Update WSL2')", script)
        self.assertIn("GetFolder('\\')", install.probe_script("\\", ["Start WSL2"]))


if __name__ == "__main__":
    unittest.main()
