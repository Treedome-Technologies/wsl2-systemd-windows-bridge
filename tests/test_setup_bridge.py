"""
test_setup_bridge

Tests for setup-bridge.py. subprocess.run is replaced by a fake that records
systemctl/loginctl commands and reads each PowerShell script from stdin
(decoding the inner script of an elevated run), so nothing touches the real
user systemd instance, linger, or Task Scheduler. The unit files are checked
with systemd-analyze when it is installed.
"""

import base64
import contextlib
import dataclasses
import importlib.util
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

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import settings  # noqa: E402

SPEC = importlib.util.spec_from_file_location("setup_bridge", PROJECT_DIR / "setup-bridge.py")
setup_bridge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup_bridge)

######################################################################################
#                                      Globals                                       #
######################################################################################

DEFAULTS = settings.load(Path("/nonexistent/config.toml"))
RULE = settings.Rule(name="ps-start", log="Windows PowerShell", source="", id=400, query="")
USER = "PC\\user"
FAKE_POWERSHELL = "/fake/powershell.exe"
NS = {"t": setup_bridge.TASK_NS}
TARGETS = [f"windows-{trigger}.target" for trigger in settings.TRIGGERS]

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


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

    def __call__(self, args, input, capture_output, text, encoding):
        """
        __call__

        Records the call and returns a canned result.

        Args:
            args (list): The command line.
            input (str): Standard input (the PowerShell script).
            capture_output (bool): Ignored.
            text (bool): Ignored.
            encoding (str): Ignored.

        Returns:
            SimpleNamespace: returncode, stdout, stderr.
        """
        stdout = ""
        if args[0] == FAKE_POWERSHELL:
            inner = re.search(r"FromBase64String\('([^']+)'\)", input)
            call = ("powershell", bool(inner), base64.b64decode(inner.group(1)).decode() if inner else input)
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


def undo(targets):
    """
    undo

    The systemctl commands uninstall runs for the given linked targets.

    Args:
        targets (list): Linked targets, in install order.

    Returns:
        list: The expected commands.
    """
    return [("systemctl", "--user", action, target) for target in reversed(targets) for action in ("stop", "disable")]


class InstallTest(unittest.TestCase):
    """
    InstallTest

    setup-bridge.py against a FakeRun, with STATE_FILE and GENERATED_DIR in a temp folder.
    """

    def setUp(self):
        """
        setUp

        Points STATE_FILE and GENERATED_DIR at a temp folder.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name, path in (("STATE_FILE", "install-state.json"), ("GENERATED_DIR", "generated")):
            patcher = mock.patch.object(setup_bridge, name, self.tmp / path)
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
            mock.patch.object(setup_bridge.subprocess, "run", fake),
            mock.patch.object(setup_bridge.settings, "load", return_value=config),
            mock.patch.object(setup_bridge.settings, "powershell", return_value=FAKE_POWERSHELL),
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

        Default config plus a rule: trigger targets, the generated rule
        target, linger, then the elevated registration of every task;
        uninstall reverses it and deletes the record and generated files.
        """
        fake = self.use(FakeRun(probe="no-folder\r\n"), rules=(RULE,))
        self.assertEqual(setup_bridge.install(), 0)
        rule_file = self.tmp / "generated" / "windows-event-ps-start.target"
        systemd = [call for call in fake.calls if call[0] != "powershell"]
        self.assertEqual(systemd, [
            *(("systemctl", "--user", "link", str(setup_bridge.UNIT_DIR / target)) for target in TARGETS),
            ("systemctl", "--user", "link", str(rule_file)),
            ("loginctl", "show-user", setup_bridge.getpass.getuser(), "--property=Linger", "--value"),
            ("loginctl", "enable-linger"),
        ])
        self.assertIn("Windows event rule ps-start", rule_file.read_text())
        user, probe, register = self.powershell_calls(fake)
        self.assertFalse(user[1] or probe[1])
        self.assertTrue(register[1])
        self.assertEqual(fake.calls[-1], register)
        names = [setup_bridge.TRIGGER_TASKS[trigger] for trigger in settings.TRIGGERS] + ["On Event ps-start", "Start WSL2", "Update WSL2"]
        for name in names:
            self.assertIn(f"-TaskName '{name}'", register[2])
        state = json.loads(setup_bridge.STATE_FILE.read_text())
        self.assertEqual(state["tasks"], {
            "folder": "\\wsl2-systemd-windows-bridge\\", "names": names, "elevated": True, "created_folder": True,
        })

        fake.calls.clear()
        self.assertEqual(setup_bridge.uninstall(), 0)
        unregister = fake.calls[0]
        self.assertEqual(unregister[:2], ("powershell", True))
        self.assertLess(unregister[2].index("'Update WSL2'"), unregister[2].index("'On Logon'"))
        self.assertIn("DeleteFolder('wsl2-systemd-windows-bridge', 0)", unregister[2])
        self.assertEqual(
            fake.calls[1:],
            [("loginctl", "disable-linger"), *undo(TARGETS + ["windows-event-ps-start.target"])],
        )
        self.assertFalse(setup_bridge.STATE_FILE.exists())
        self.assertFalse((self.tmp / "generated").exists())

    def test_disabled_triggers_are_neither_linked_nor_scheduled(self):
        """
        test_disabled_triggers_are_neither_linked_nor_scheduled

        Only enabled triggers get a target and a task.
        """
        fake = self.use(FakeRun(), triggers=("lock", "unlock"), keepalive=False, update=False)
        setup_bridge.install()
        links = [call[-1] for call in fake.calls if call[:3] == ("systemctl", "--user", "link")]
        self.assertEqual(links, [str(setup_bridge.UNIT_DIR / "windows-lock.target"),
                                 str(setup_bridge.UNIT_DIR / "windows-unlock.target")])
        self.assertEqual(json.loads(setup_bridge.STATE_FILE.read_text())["tasks"]["names"], ["On Lock", "On Unlock"])

    def test_nothing_enabled_never_touches_windows(self):
        """
        test_nothing_enabled_never_touches_windows

        No triggers, no rules, and no keep-alive: no PowerShell call at all.
        """
        fake = self.use(FakeRun(), triggers=(), keepalive=False, update=False)
        setup_bridge.install()
        setup_bridge.uninstall()
        self.assertEqual(self.powershell_calls(fake), [])

    def test_without_update_or_startup_nothing_is_elevated(self):
        """
        test_without_update_or_startup_nothing_is_elevated

        With update off and no startup trigger, everything registers without UAC.
        """
        fake = self.use(FakeRun(), update=False, triggers=settings.TRIGGERS[1:])
        setup_bridge.install()
        register = self.powershell_calls(fake)[-1]
        self.assertFalse(register[1])
        self.assertNotIn("Update WSL2", register[2])
        fake.calls.clear()
        setup_bridge.uninstall()
        self.assertFalse(fake.calls[0][1])

    def test_startup_trigger_alone_needs_elevation(self):
        """
        test_startup_trigger_alone_needs_elevation

        Only an administrator can register a task that runs without a
        logged-on user, so startup elevates registration even without update.
        """
        fake = self.use(FakeRun(), update=False, keepalive=False, triggers=("startup",))
        setup_bridge.install()
        self.assertTrue(self.powershell_calls(fake)[-1][1])
        self.assertTrue(json.loads(setup_bridge.STATE_FILE.read_text())["tasks"]["elevated"])

    def test_existing_task_stops_install_before_anything_changes(self):
        """
        test_existing_task_stops_install_before_anything_changes

        A task with the same name is reported and nothing is installed.
        """
        fake = self.use(FakeRun(probe="exists:On Lock\r\n"))
        with self.assertLogs(setup_bridge.log, "ERROR") as logs:
            self.assertEqual(setup_bridge.install(), 1)
        self.assertIn("On Lock", logs.output[0])
        self.assertEqual([call[0] for call in fake.calls], ["powershell", "powershell"])
        self.assertFalse(setup_bridge.STATE_FILE.exists())

    def test_existing_folder_is_not_removed(self):
        """
        test_existing_folder_is_not_removed

        A folder that existed before install is left on uninstall.
        """
        fake = self.use(FakeRun(probe=""))
        setup_bridge.install()
        fake.calls.clear()
        setup_bridge.uninstall()
        self.assertNotIn("DeleteFolder", fake.calls[0][2])

    def test_second_install_is_refused(self):
        """
        test_second_install_is_refused

        Installing over an existing install record fails without running anything.
        """
        fake = self.use(FakeRun(), triggers=(), keepalive=False, update=False)
        setup_bridge.install()
        fake.calls.clear()
        with self.assertLogs(setup_bridge.log, "ERROR"):
            self.assertEqual(setup_bridge.install(), 1)
        self.assertEqual(fake.calls, [])

    def test_failed_registration_rolls_everything_back(self):
        """
        test_failed_registration_rolls_everything_back

        If registering the tasks fails (for example UAC declined), the tasks,
        linger, targets, and generated files are undone and the record deleted.
        """
        fake = self.use(FakeRun(probe="no-folder", fail=(" -Xml ",)), rules=(RULE,))
        with self.assertLogs(setup_bridge.log, "ERROR"):
            self.assertEqual(setup_bridge.install(), 1)
        register = next(i for i, call in enumerate(fake.calls) if " -Xml " in str(call))
        self.assertIn("Unregister-ScheduledTask", fake.calls[register + 1][2])
        self.assertEqual(
            fake.calls[register + 2:],
            [("loginctl", "disable-linger"), *undo(TARGETS + ["windows-event-ps-start.target"])],
        )
        self.assertFalse(setup_bridge.STATE_FILE.exists())
        self.assertFalse((self.tmp / "generated").exists())

    def test_failed_link_rolls_back_only_what_was_done(self):
        """
        test_failed_link_rolls_back_only_what_was_done

        A failing first link undoes just that target.
        """
        fake = self.use(FakeRun(fail=(("systemctl", "--user", "link"),)), keepalive=False, update=False)
        with self.assertLogs(setup_bridge.log, "ERROR"):
            self.assertEqual(setup_bridge.install(), 1)
        link = next(i for i, call in enumerate(fake.calls) if call[:3] == ("systemctl", "--user", "link"))
        self.assertEqual(fake.calls[link + 1:], undo(TARGETS[:1]))

    def test_settings_or_powershell_errors_stop_install(self):
        """
        test_settings_or_powershell_errors_stop_install

        An invalid config.toml, or no wslpath, fails install before anything runs.
        """
        for patch in (
            mock.patch.object(setup_bridge.settings, "load", side_effect=settings.SettingsError("bad")),
            mock.patch.object(setup_bridge.settings, "powershell", side_effect=settings.SettingsError("no wslpath")),
        ):
            fake = self.use(FakeRun())
            with self.subTest(patch=patch), patch, self.assertLogs(setup_bridge.log, "ERROR"):
                self.assertEqual(setup_bridge.install(), 1)
            self.assertEqual(fake.calls, [])
            self.assertFalse(setup_bridge.STATE_FILE.exists())

    def test_linger_that_was_already_on_is_left_alone(self):
        """
        test_linger_that_was_already_on_is_left_alone

        Install does not enable linger and uninstall does not disable it.
        """
        fake = self.use(FakeRun(linger="yes"), triggers=(), keepalive=False, update=False)
        setup_bridge.install()
        setup_bridge.uninstall()
        self.assertNotIn(("loginctl", "enable-linger"), fake.calls)
        self.assertNotIn(("loginctl", "disable-linger"), fake.calls)

    def test_uninstall_without_a_record_does_nothing(self):
        """
        test_uninstall_without_a_record_does_nothing

        No install record means nothing to undo.
        """
        fake = self.use(FakeRun())
        with self.assertLogs(setup_bridge.log, "WARNING"):
            self.assertEqual(setup_bridge.uninstall(), 0)
        self.assertEqual(fake.calls, [])

    def test_unreadable_record_is_reported(self):
        """
        test_unreadable_record_is_reported

        A corrupt install record fails uninstall without running anything.
        """
        fake = self.use(FakeRun())
        setup_bridge.STATE_FILE.write_text("{not json")
        with self.assertLogs(setup_bridge.log, "ERROR"):
            self.assertEqual(setup_bridge.uninstall(), 1)
        self.assertEqual(fake.calls, [])

    def test_main_without_arguments_prints_help(self):
        """
        test_main_without_arguments_prints_help

        No arguments prints usage and returns 1.
        """
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["setup-bridge.py"]), contextlib.redirect_stdout(out):
            self.assertEqual(setup_bridge.main(), 1)
        self.assertIn("usage:", out.getvalue())

    def test_main_dispatches_the_action(self):
        """
        test_main_dispatches_the_action

        `install` and `uninstall` run the matching function.
        """
        self.use(FakeRun(), triggers=(), keepalive=False, update=False)
        with mock.patch.object(sys, "argv", ["setup-bridge.py", "install"]):
            self.assertEqual(setup_bridge.main(), 0)
        self.assertTrue(setup_bridge.STATE_FILE.exists())
        with mock.patch.object(sys, "argv", ["setup-bridge.py", "uninstall"]):
            self.assertEqual(setup_bridge.main(), 0)
        self.assertFalse(setup_bridge.STATE_FILE.exists())


class TaskDefinitionTest(unittest.TestCase):
    """
    TaskDefinitionTest

    The generated task XML, PowerShell scripts, and unit files.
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
        return {name: (elevated, ET.fromstring(xml)) for name, elevated, xml in setup_bridge.windows_tasks(config, USER)}

    def triggers(self, task):
        """
        triggers

        The trigger element names of a parsed task.

        Args:
            task (Element): Parsed task XML.

        Returns:
            list: Trigger tag names without the namespace.
        """
        trigger_list = task.find("t:Triggers", NS)
        return [] if trigger_list is None else [t.tag.split("}")[1] for t in trigger_list]

    def test_session_triggers_map_to_task_scheduler_state_changes(self):
        """
        test_session_triggers_map_to_task_scheduler_state_changes

        Each session trigger is a SessionStateChangeTrigger for this user with
        the matching state change.
        """
        tasks = self.tasks()
        for trigger, state in setup_bridge.SESSION_STATES.items():
            task = tasks[setup_bridge.TRIGGER_TASKS[trigger]][1]
            self.assertEqual(task.findtext("t:Triggers/t:SessionStateChangeTrigger/t:StateChange", namespaces=NS), state)
            self.assertEqual(task.findtext("t:Triggers/t:SessionStateChangeTrigger/t:UserId", namespaces=NS), USER)

    def test_trigger_task_starts_its_target_unelevated_and_queues(self):
        """
        test_trigger_task_starts_its_target_unelevated_and_queues

        Runs systemctl --user start --no-block on its target, not elevated,
        queueing rather than dropping a trigger that fires while it runs.
        """
        elevated, task = self.tasks(distro="Ubuntu")["On Lock"]
        self.assertFalse(elevated)
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:RunLevel", namespaces=NS), "LeastPrivilege")
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:LogonType", namespaces=NS), "InteractiveToken")
        self.assertEqual(task.findtext("t:Settings/t:MultipleInstancesPolicy", namespaces=NS), "Queue")
        self.assertEqual(task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=NS), "PT5M")
        self.assertEqual(task.findtext("t:Actions/t:Exec/t:Command", namespaces=NS), setup_bridge.CONHOST)
        self.assertEqual(
            task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS),
            f"--headless {setup_bridge.WSL} -d Ubuntu --exec systemctl --user start --no-block windows-lock.target",
        )

    def test_logon_idle_and_resume_triggers(self):
        """
        test_logon_idle_and_resume_triggers

        logon is a LogonTrigger, idle an IdleTrigger that keeps running when
        the user returns, and resume the Power-Troubleshooter wake event.
        """
        tasks = self.tasks()
        self.assertEqual(self.triggers(tasks["On Logon"][1]), ["LogonTrigger"])
        idle = tasks["On Idle"][1]
        self.assertEqual(self.triggers(idle), ["IdleTrigger"])
        self.assertEqual(idle.findtext("t:Settings/t:IdleSettings/t:StopOnIdleEnd", namespaces=NS), "false")
        self.assertIsNone(tasks["On Lock"][1].find("t:Settings/t:IdleSettings", NS))
        subscription = tasks["On Resume"][1].findtext("t:Triggers/t:EventTrigger/t:Subscription", namespaces=NS)
        self.assertEqual(subscription, setup_bridge.event_subscription("System", setup_bridge.WAKE_QUERY))

    def test_startup_task_runs_at_boot_without_a_logged_on_user(self):
        """
        test_startup_task_runs_at_boot_without_a_logged_on_user

        A boot trigger, S4U (no stored password, runs whether or not the user
        is logged on), normal privileges, and registered elevated.
        """
        elevated, task = self.tasks()["On Startup"]
        self.assertTrue(elevated)
        self.assertEqual(self.triggers(task), ["BootTrigger"])
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:LogonType", namespaces=NS), "S4U")
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:RunLevel", namespaces=NS), "LeastPrivilege")
        self.assertIn("windows-startup.target", task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS))

    def test_event_rule_task_and_query(self):
        """
        test_event_rule_task_and_query

        A rule becomes an event-triggered task on its log; its query is built
        from source and/or id, or taken as given.
        """
        task = self.tasks(rules=(RULE,))["On Event ps-start"][1]
        subscription = ET.fromstring(task.findtext("t:Triggers/t:EventTrigger/t:Subscription", namespaces=NS))
        self.assertEqual(subscription.find("Query").get("Path"), "Windows PowerShell")
        self.assertEqual(subscription.findtext("Query/Select"), "*[System[EventID=400]]")
        self.assertIn("windows-event-ps-start.target", task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS))
        for rule, query in (
            (dataclasses.replace(RULE, source="Src", id=None), "*[System[Provider[@Name='Src']]]"),
            (dataclasses.replace(RULE, source="Src"), "*[System[Provider[@Name='Src'] and EventID=400]]"),
            (dataclasses.replace(RULE, id=None, query="*[System[Level=2]]"), "*[System[Level=2]]"),
        ):
            self.assertEqual(setup_bridge.rule_query(rule), query)

    def test_update_task_updates_then_starts_the_start_task(self):
        """
        test_update_task_updates_then_starts_the_start_task

        Elevated, triggered on logon and wake, one-hour limit, and its two
        actions in order with the start task's full path.
        """
        elevated, task = self.tasks()["Update WSL2"]
        self.assertTrue(elevated)
        self.assertEqual(task.findtext("t:Principals/t:Principal/t:RunLevel", namespaces=NS), "HighestAvailable")
        self.assertEqual(self.triggers(task), ["LogonTrigger", "EventTrigger"])
        self.assertEqual(task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=NS), "PT1H")
        actions = [(a.findtext("t:Command", namespaces=NS), a.findtext("t:Arguments", namespaces=NS))
                   for a in task.findall("t:Actions/t:Exec", NS)]
        self.assertEqual(actions, [
            (setup_bridge.WSL, "--update"),
            (setup_bridge.SCHTASKS, '/run /tn "\\wsl2-systemd-windows-bridge\\Start WSL2"'),
        ])

    def test_start_task_keeps_wsl_running(self):
        """
        test_start_task_keeps_wsl_running

        Not elevated, no time limit, no second instance; no triggers of its
        own when the update task starts it, logon and wake otherwise.
        """
        elevated, task = self.tasks()["Start WSL2"]
        self.assertFalse(elevated)
        self.assertEqual(self.triggers(task), [])
        self.assertEqual(task.findtext("t:Settings/t:MultipleInstancesPolicy", namespaces=NS), "IgnoreNew")
        self.assertEqual(task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=NS), "PT0S")
        self.assertEqual(
            task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS),
            f"--headless {setup_bridge.WSL} --exec /usr/bin/sleep infinity",
        )
        without_update = self.tasks(update=False)
        self.assertNotIn("Update WSL2", without_update)
        self.assertEqual(self.triggers(without_update["Start WSL2"][1]), ["LogonTrigger", "EventTrigger"])

    def test_without_keepalive_only_trigger_tasks_remain(self):
        """
        test_without_keepalive_only_trigger_tasks_remain

        keepalive = false drops the start and update tasks.
        """
        names = list(self.tasks(keepalive=False, update=False))
        self.assertEqual(names, [setup_bridge.TRIGGER_TASKS[trigger] for trigger in settings.TRIGGERS])

    def test_task_names_read_like_windows_tasks(self):
        """
        test_task_names_read_like_windows_tasks

        Title Case names in Task Scheduler's own "On ..." trigger wording, one
        per trigger; the keep-alive tasks have fixed names.
        """
        self.assertEqual(setup_bridge.TRIGGER_TASKS, {
            "startup": "On Startup",
            "logon": "On Logon",
            "lock": "On Lock",
            "unlock": "On Unlock",
            "connect-local": "On Local Connect",
            "disconnect-local": "On Local Disconnect",
            "connect-remote": "On Remote Connect",
            "disconnect-remote": "On Remote Disconnect",
            "idle": "On Idle",
            "resume": "On Resume",
        })
        self.assertEqual(list(setup_bridge.TRIGGER_TASKS), list(settings.TRIGGERS))
        self.assertEqual((setup_bridge.START_TASK, setup_bridge.UPDATE_TASK), ("Start WSL2", "Update WSL2"))

    def test_powershell_scripts_go_through_stdin(self):
        """
        test_powershell_scripts_go_through_stdin

        Non-elevated, the script is stdin to a fixed bootstrap command, so
        its size never reaches the command line. Elevated, it is embedded for
        a temp file run by Start-Process -Verb RunAs.
        """
        script = setup_bridge.register_script(DEFAULTS.folder, setup_bridge.windows_tasks(DEFAULTS, USER))
        with mock.patch.object(setup_bridge.settings, "powershell", return_value=FAKE_POWERSHELL), \
                mock.patch.object(setup_bridge.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="", stderr="")
            setup_bridge.powershell(script, "register")
            self.assertEqual(run.call_args.args[0], [FAKE_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", setup_bridge.BOOTSTRAP])
            self.assertIn(script, run.call_args.kwargs["input"])
            self.assertTrue(run.call_args.kwargs["input"].endswith("exit 0"))
            setup_bridge.powershell(script, "register", elevated=True)
            outer = run.call_args.kwargs["input"]
        self.assertIn("-Verb RunAs", outer)
        self.assertIn("-File", outer)
        inner = base64.b64decode(re.search(r"FromBase64String\('([^']+)'\)", outer).group(1)).decode()
        self.assertIn(script, inner)

    def test_probe_and_unregister_scripts(self):
        """
        test_probe_and_unregister_scripts

        The probe looks up the folder in COM form and each task in it;
        unregister goes newest first and deletes only a created folder.
        """
        probe = setup_bridge.probe_script("\\Custom\\", ["a", "b"])
        self.assertIn("GetFolder('\\Custom')", probe)
        self.assertIn("GetTask('b')", probe)
        self.assertIn("GetFolder('\\')", setup_bridge.probe_script("\\", ["a"]))
        script = setup_bridge.unregister_script("\\Custom\\", ["a", "b"], remove_folder=False)
        self.assertLess(script.index("'b'"), script.index("'a'"))
        self.assertNotIn("DeleteFolder", script)

    def test_every_trigger_has_exactly_one_target_file(self):
        """
        test_every_trigger_has_exactly_one_target_file

        units/ holds a windows-<trigger>.target for each trigger and nothing else.
        """
        names = {path.name for path in setup_bridge.UNIT_DIR.iterdir()}
        self.assertEqual(names, set(TARGETS))

    def test_targets_stop_once_reached(self):
        """
        test_targets_stop_once_reached

        Every target, built-in or generated, stops when unneeded, so each
        firing logs "Reached target" (an already-active target would log
        nothing) and the target never looks permanently active.
        """
        units = [path.read_text() for path in setup_bridge.UNIT_DIR.iterdir()]
        units.append(setup_bridge.render_rule_target(RULE))
        for text in units:
            self.assertIn("\nStopWhenUnneeded=yes\n", text)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze not installed")
    def test_unit_files_verify(self):
        """
        test_unit_files_verify

        systemd-analyze accepts every trigger target and a generated rule target.
        """
        with tempfile.TemporaryDirectory() as tmp:
            rule_target = Path(tmp) / "windows-event-ps-start.target"
            rule_target.write_text(setup_bridge.render_rule_target(RULE))
            units = [str(path) for path in sorted(setup_bridge.UNIT_DIR.iterdir())] + [str(rule_target)]
            result = subprocess.run(["systemd-analyze", "--user", "verify", *units], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
