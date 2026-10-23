#!/usr/bin/env python3
"""
setup-bridge

Installs or removes wsl2-systemd-windows-bridge as configured by config.toml
(optional; see config.example.toml, where everything is enabled by default).
Each step is recorded in STATE_FILE before it is taken, and uninstall
reverses the recorded steps in reverse order, so it removes exactly what
install did even if config.toml changed in between:

  install                                       uninstall
  systemctl --user link <each trigger target>   (Windows) unregister the tasks, and
  write and link a target per event rule          the folder if install created it
  loginctl enable-linger (only if it was off)     and it is now empty
  (Windows) register the tasks                  loginctl disable-linger (only if
                                                  install turned it on)
                                                systemctl --user stop, disable <each target>,
                                                  then delete the generated rule targets

Windows tasks, all in one Task Scheduler folder:
- one per enabled trigger and per event rule, running
  `wsl.exe --exec systemctl --user start --no-block windows-<name>.target`;
  the startup task runs at boot whether or not the user is logged on (S4U);
- with keepalive, a start task running `wsl.exe --exec sleep infinity` so
  WSL starts and stays up (it does nothing while that keep-alive runs);
- with update, an elevated update task that runs `wsl --update` on logon and
  wake and then starts the start task, which then has no triggers of its own;
  without update, the start task has the logon and wake triggers itself.

Tasks are registered and unregistered through PowerShell over WSL interop,
elevated (one UAC prompt) only when the startup or update task is involved.
Install refuses to replace an existing task.

Units are stopped before they are disabled: disabling a running unit removes
its unit file out from under it and can leave it in the failed state.

Usage:
  setup-bridge.py install
  setup-bridge.py uninstall
"""

import argparse
import base64
import getpass
import json
import logging
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import settings

######################################################################################
#                                      Globals                                       #
######################################################################################

PROJECT_DIR = Path(__file__).resolve().parent
UNIT_DIR = PROJECT_DIR / "units"
GENERATED_DIR = PROJECT_DIR / "generated"
STATE_FILE = PROJECT_DIR / "install-state.json"

# Windows looks these up in its system folder, so no path is needed.
WSL = "wsl.exe"
CONHOST = "conhost.exe"
SCHTASKS = "schtasks.exe"

TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"

# "The system has returned from a low power state."
WAKE_QUERY = "*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]"

# Task Scheduler session-state trigger for each session trigger.
SESSION_STATES = {
    "lock": "SessionLock",
    "unlock": "SessionUnlock",
    "connect-local": "ConsoleConnect",
    "disconnect-local": "ConsoleDisconnect",
    "connect-remote": "RemoteConnect",
    "disconnect-remote": "RemoteDisconnect",
}

# Task names: Title Case, in Task Scheduler's own "On ..." trigger wording.
# Event rule tasks are "On Event <rule name>".
TRIGGER_TASKS = {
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
}
START_TASK = "Start WSL2"
UPDATE_TASK = "Update WSL2"

# Reads the whole script from stdin and runs it: no command-line length limit,
# no quoting, and multi-line constructs work (unlike `-Command -`).
BOOTSTRAP = (
    "[Console]::InputEncoding = [Text.Encoding]::UTF8; "
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "Invoke-Expression ([Console]::In.ReadToEnd())"
)

# An elevated PowerShell cannot read the caller's stdin or send output back,
# so it runs its script from a file and leaves its error in another.
ELEVATED_SCRIPT = "(Join-Path $env:TEMP 'wsl2-systemd-windows-bridge-install.ps1')"
ELEVATED_ERROR = "(Join-Path $env:TEMP 'wsl2-systemd-windows-bridge-install.log')"

log = logging.getLogger(__name__)

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


def run(args, required=True, label=None, stdin=None):
    """
    run

    Runs a command and logs it. A failure raises when required, and is
    logged as a warning otherwise (an undo step may find its work already gone).

    Args:
        args (list): The command line.
        required (bool): Whether a non-zero exit raises RuntimeError.
        label (str): What to call the command in the log, instead of its arguments.
        stdin (str): Text to pass on standard input.

    Returns:
        subprocess.CompletedProcess: The result.
    """
    command = label or " ".join(args)
    result = subprocess.run(args, input=stdin, capture_output=True, text=True, encoding="utf-8")
    error = (result.stderr or result.stdout).strip()
    if result.returncode == 0:
        log.info("Ran %s", command)
    elif required:
        raise RuntimeError(f"{command} failed ({result.returncode}): {error}")
    else:
        log.warning("%s failed (%d): %s", command, result.returncode, error)
    return result


def powershell(script, label, elevated=False, required=True):
    """
    powershell

    Runs a PowerShell script on Windows, fed through stdin. Elevated, the
    script is written to a temp file and started with Start-Process -Verb
    RunAs (a UAC prompt); it reports failure through a second temp file.

    Args:
        script (str): The script; it stops at the first error.
        label (str): What to call it in the log.
        elevated (bool): Whether to run it as administrator.
        required (bool): Whether a failure raises RuntimeError.

    Returns:
        subprocess.CompletedProcess: The result.
    """
    # Errors stop the script before the final `exit 0`, which is needed
    # because an exception the script itself catches still makes
    # powershell.exe exit 1.
    prefix = "$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"
    if elevated:
        inner = (
            prefix
            + f"try {{\n{script}\n}} catch {{\n$_ | Out-String | Set-Content -Path {ELEVATED_ERROR}\nexit 1\n}}\nexit 0"
        )
        encoded = base64.b64encode(inner.encode("utf-8")).decode("ascii")
        script = (
            f"$script = {ELEVATED_SCRIPT}\n"
            f"[IO.File]::WriteAllText($script, [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')), "
            "[Text.UTF8Encoding]::new($true))\n"
            "try {\n"
            "$p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
            "-ArgumentList ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"' + $script + '\"')\n"
            "} finally { Remove-Item -Path $script -ErrorAction SilentlyContinue }\n"
            f"if ($p.ExitCode) {{ Get-Content -Path {ELEVATED_ERROR}; Remove-Item -Path {ELEVATED_ERROR}; exit 1 }}"
        )
    command = [settings.powershell(), "-NoProfile", "-NonInteractive", "-Command", BOOTSTRAP]
    return run(command, required, label + (" (elevated)" if elevated else ""), prefix + script + "\nexit 0")


def event_subscription(log_name, query):
    """
    event_subscription

    Builds a Task Scheduler event-trigger subscription (an event-log QueryList).

    Args:
        log_name (str): Event log, e.g. "System".
        query (str): XPath filter for events in that log.

    Returns:
        str: The subscription XML.
    """
    query_list = ET.Element("QueryList")
    query_element = ET.SubElement(query_list, "Query", Id="0", Path=log_name)
    ET.SubElement(query_element, "Select", Path=log_name).text = query
    return ET.tostring(query_list, encoding="unicode")


def rule_query(rule):
    """
    rule_query

    The XPath filter for an event rule: its own query, or one built from its
    source and/or id.

    Args:
        rule (settings.Rule): The rule.

    Returns:
        str: The XPath filter.
    """
    if rule.query:
        return rule.query
    conditions = []
    if rule.source:
        conditions.append(f"Provider[@Name='{rule.source}']")
    if rule.id is not None:
        conditions.append(f"EventID={rule.id}")
    return f"*[System[{' and '.join(conditions)}]]"


def task_xml(user, description, triggers, elevated, time_limit, actions, instances="IgnoreNew",
             logon_type="InteractiveToken"):
    """
    task_xml

    Builds a Task Scheduler task definition that runs as `user` and ignores
    battery state.

    Args:
        user (str): Windows account (DOMAIN\\name).
        description (str): Task description.
        triggers (list): Trigger tuples: ("boot",), ("logon",), ("idle",),
            ("session", <state change>), or ("event", <subscription>); empty
            for a task only started by another task.
        elevated (bool): Run with highest privileges.
        time_limit (str): ISO 8601 duration; "PT0S" for no limit.
        actions (list): (program, arguments) pairs, run in order.
        instances (str): MultipleInstancesPolicy when it is triggered again
            while running.
        logon_type (str): "InteractiveToken" (only while the user is logged
            on, in their session) or "S4U" (whether or not they are logged on,
            no stored password).

    Returns:
        str: The task XML.
    """
    task = ET.Element("Task", version="1.2", xmlns=TASK_NS)
    ET.SubElement(ET.SubElement(task, "RegistrationInfo"), "Description").text = description
    trigger_list = ET.SubElement(task, "Triggers") if triggers else None
    for kind, *value in triggers:
        if kind == "boot":
            ET.SubElement(trigger_list, "BootTrigger")
        elif kind == "logon":
            ET.SubElement(ET.SubElement(trigger_list, "LogonTrigger"), "UserId").text = user
        elif kind == "idle":
            ET.SubElement(trigger_list, "IdleTrigger")
        elif kind == "session":
            trigger = ET.SubElement(trigger_list, "SessionStateChangeTrigger")
            ET.SubElement(trigger, "UserId").text = user
            ET.SubElement(trigger, "StateChange").text = value[0]
        else:
            ET.SubElement(ET.SubElement(trigger_list, "EventTrigger"), "Subscription").text = value[0]
    principal = ET.SubElement(ET.SubElement(task, "Principals"), "Principal", id="Author")
    ET.SubElement(principal, "UserId").text = user
    ET.SubElement(principal, "LogonType").text = logon_type
    ET.SubElement(principal, "RunLevel").text = "HighestAvailable" if elevated else "LeastPrivilege"
    task_settings = ET.SubElement(task, "Settings")
    for key, value in (
        ("MultipleInstancesPolicy", instances),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("ExecutionTimeLimit", time_limit),
    ):
        ET.SubElement(task_settings, key).text = value
    if ("idle",) in triggers:
        # Otherwise Task Scheduler stops the task as soon as the user is back.
        idle = ET.SubElement(task_settings, "IdleSettings")
        ET.SubElement(idle, "StopOnIdleEnd").text = "false"
        ET.SubElement(idle, "RestartOnIdle").text = "false"
    action_list = ET.SubElement(task, "Actions", Context="Author")
    for program, arguments in actions:
        action = ET.SubElement(action_list, "Exec")
        ET.SubElement(action, "Command").text = program
        ET.SubElement(action, "Arguments").text = arguments
    return ET.tostring(task, encoding="unicode")


def windows_tasks(config, user):
    """
    windows_tasks

    Defines the tasks for the configuration: one per trigger and event rule,
    plus the keep-alive start task and the elevated update task if enabled.

    Args:
        config (settings.Settings): The configuration.
        user (str): Windows account the tasks run as.

    Returns:
        list: (name, elevated, xml) per task, in registration order.
    """
    distro = f"-d {config.distro} " if config.distro else ""
    wake = ("event", event_subscription("System", WAKE_QUERY))

    def fire(name, target, triggers, logon_type="InteractiveToken"):
        # Only an administrator can register a task that runs without the
        # user logged on (S4U), so such a task makes registration elevated.
        return (name, logon_type == "S4U", task_xml(
            user, f"Starts {target} in WSL (wsl2-systemd-windows-bridge).", triggers, False, "PT5M",
            [(CONHOST, f"--headless {WSL} {distro}--exec systemctl --user start --no-block {target}")], "Queue",
            logon_type,
        ))

    tasks = []
    for trigger in config.triggers:
        name, target = TRIGGER_TASKS[trigger], f"windows-{trigger}.target"
        if trigger == "startup":
            tasks.append(fire(name, target, [("boot",)], "S4U"))
            continue
        if trigger in SESSION_STATES:
            triggers = [("session", SESSION_STATES[trigger])]
        elif trigger == "resume":
            triggers = [wake]
        else:
            triggers = [(trigger,)]
        tasks.append(fire(name, target, triggers))
    for rule in config.rules:
        tasks.append(fire(
            f"On Event {rule.name}", f"windows-event-{rule.name}.target",
            [("event", event_subscription(rule.log, rule_query(rule)))],
        ))

    if config.keepalive:
        tasks.append((START_TASK, False, task_xml(
            user, "Starts WSL and keeps it running (wsl2-systemd-windows-bridge).",
            [] if config.update else [("logon",), wake], False, "PT0S",
            [(CONHOST, f"--headless {WSL} {distro}--exec /usr/bin/sleep infinity")],
        )))
        if config.update:
            tasks.append((UPDATE_TASK, True, task_xml(
                user, "Updates WSL, then starts the start task (wsl2-systemd-windows-bridge).",
                [("logon",), wake], True, "PT1H",
                [(WSL, "--update"), (SCHTASKS, f'/run /tn "{config.folder}{START_TASK}"')],
            )))
    return tasks


def render_rule_target(rule):
    """
    render_rule_target

    Builds the target unit for an event rule.

    Args:
        rule (settings.Rule): The rule.

    Returns:
        str: The unit file contents.
    """
    return (
        f"[Unit]\nDescription=Windows event rule {rule.name} (wsl2-systemd-windows-bridge)\n"
        "StopWhenUnneeded=yes\n"
    )


def folder_path(folder):
    """
    folder_path

    Converts a configured folder ("\\" or "\\Name\\") to the form the Task
    Scheduler COM API takes ("\\" or "\\Name").

    Args:
        folder (str): Configured folder.

    Returns:
        str: The COM folder path.
    """
    return folder.rstrip("\\") or "\\"


def probe_script(folder, names):
    """
    probe_script

    Builds a script that prints "no-folder" if the folder is missing, and
    "exists:<name>" for each of the names already registered in it.

    Args:
        folder (str): Configured folder.
        names (list): Task names.

    Returns:
        str: The script.
    """
    lines = [
        "$s = New-Object -ComObject Schedule.Service; $s.Connect()",
        f"try {{ $f = $s.GetFolder('{folder_path(folder)}') }} catch {{ 'no-folder'; exit 0 }}",
    ]
    lines += [f"try {{ $null = $f.GetTask('{name}'); 'exists:{name}' }} catch {{ }}" for name in names]
    return "\n".join(lines)


def register_script(folder, tasks):
    """
    register_script

    Builds a script that registers the tasks (creating the folder if needed).

    Args:
        folder (str): Configured folder.
        tasks (list): (name, elevated, xml) per task.

    Returns:
        str: The script.
    """
    return "\n".join(
        f"Register-ScheduledTask -TaskPath '{folder}' -TaskName '{name}' -Xml @'\n{xml}\n'@ | Out-Null"
        for name, _, xml in tasks
    )


def unregister_script(folder, names, remove_folder):
    """
    unregister_script

    Builds a script that unregisters the tasks, newest first, and removes the
    folder if asked to and it is empty. Tasks or a folder already gone are fine.

    Args:
        folder (str): Configured folder.
        names (list): Task names, in registration order.
        remove_folder (bool): Whether install created the folder.

    Returns:
        str: The script.
    """
    lines = [
        f"Unregister-ScheduledTask -TaskPath '{folder}' -TaskName '{name}' -Confirm:$false -ErrorAction SilentlyContinue"
        for name in reversed(names)
    ]
    if remove_folder:
        name = folder.strip("\\")
        lines.append(
            "try {\n$s = New-Object -ComObject Schedule.Service; $s.Connect()\n"
            f"$f = $s.GetFolder('{folder_path(folder)}')\n"
            f"if ($f.GetTasks(1).Count -eq 0 -and $f.GetFolders(0).Count -eq 0) {{ $s.GetFolder('\\').DeleteFolder('{name}', 0) }}\n"
            "} catch { }"
        )
    return "\n".join(lines)


def save_state(state):
    """
    save_state

    Writes the install record.

    Args:
        state (dict): What install has done so far.
    """
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def install():
    """
    install

    Installs everything config.toml enables, recording each step before it
    is taken. A failure at any step rolls back whatever was done.

    Returns:
        int: 0 on success, 1 on failure.
    """
    if STATE_FILE.exists():
        log.error("Already installed (%s exists); run uninstall first", STATE_FILE.name)
        return 1
    try:
        config = settings.load()
        tasks, folder_exists = [], True
        if config.triggers or config.rules or config.keepalive:
            user = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().Name", "read the Windows user")
            tasks = windows_tasks(config, user.stdout.strip())
            found = powershell(probe_script(config.folder, [name for name, _, _ in tasks]), "check for existing tasks")
            lines = [line.strip() for line in found.stdout.splitlines()]
            taken = [line[len("exists:"):] for line in lines if line.startswith("exists:")]
            if taken:
                log.error("Task %s%s already exists; delete it first", config.folder, taken[0])
                return 1
            folder_exists = "no-folder" not in lines
    except (settings.SettingsError, RuntimeError, OSError) as exc:
        log.error("%s", exc)
        return 1

    state = {"targets": [], "generated": [], "linger": False, "tasks": None}
    try:
        save_state(state)
        for trigger in config.triggers:
            target = f"windows-{trigger}.target"
            state["targets"].append(target)
            save_state(state)
            run(["systemctl", "--user", "link", str(UNIT_DIR / target)])
        for rule in config.rules:
            target = f"windows-event-{rule.name}.target"
            path = GENERATED_DIR / target
            state["generated"].append(str(path))
            save_state(state)
            GENERATED_DIR.mkdir(exist_ok=True)
            path.write_text(render_rule_target(rule), encoding="utf-8")
            state["targets"].append(target)
            save_state(state)
            run(["systemctl", "--user", "link", str(path)])
        linger = run(["loginctl", "show-user", getpass.getuser(), "--property=Linger", "--value"])
        if linger.stdout.strip() != "yes":
            state["linger"] = True
            save_state(state)
            run(["loginctl", "enable-linger"])
        if tasks:
            elevated = any(task_elevated for _, task_elevated, _ in tasks)
            state["tasks"] = {
                "folder": config.folder,
                "names": [name for name, _, _ in tasks],
                "elevated": elevated,
                "created_folder": not folder_exists,
            }
            save_state(state)
            powershell(register_script(config.folder, tasks), "register the Windows tasks", elevated=elevated)
    except (settings.SettingsError, RuntimeError, OSError) as exc:
        log.error("Install failed: %s; rolling back", exc)
        uninstall()
        return 1
    log.info("Installed")
    return 0


def uninstall():
    """
    uninstall

    Reverses the steps recorded in STATE_FILE, newest first, then deletes it.

    Returns:
        int: 0 once the steps have been attempted, 1 if the record is unreadable.
    """
    if not STATE_FILE.exists():
        log.warning("Nothing to uninstall: no %s", STATE_FILE.name)
        return 0
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.error("Cannot read %s: %s", STATE_FILE.name, exc)
        return 1

    tasks = state["tasks"]
    if tasks:
        try:
            powershell(
                unregister_script(tasks["folder"], tasks["names"], tasks["created_folder"]),
                "unregister the Windows tasks", elevated=tasks["elevated"], required=False,
            )
        except settings.SettingsError as exc:
            log.warning("Could not unregister the Windows tasks: %s", exc)
    if state["linger"] and run(["loginctl", "disable-linger"], required=False).returncode:
        log.warning("Linger is still on; turn it off with: loginctl disable-linger")
    for target in reversed(state["targets"]):
        run(["systemctl", "--user", "stop", target], required=False)
        run(["systemctl", "--user", "disable", target], required=False)
    for name in reversed(state["generated"]):
        Path(name).unlink(missing_ok=True)
    if state["generated"] and GENERATED_DIR.is_dir() and not any(GENERATED_DIR.iterdir()):
        GENERATED_DIR.rmdir()
    STATE_FILE.unlink()
    log.info("Uninstalled")
    return 0


######################################################################################
#                                        Main                                        #
######################################################################################


def main():
    """
    main

    Parses the command line and runs install or uninstall; with no
    arguments, prints help.

    Returns:
        int: Exit status.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")
    parser = argparse.ArgumentParser(description="Install or remove wsl2-systemd-windows-bridge.")
    parser.add_argument("action", choices=["install", "uninstall"])
    if len(sys.argv) == 1:
        parser.print_help()
        return 1
    action = parser.parse_args().action
    return install() if action == "install" else uninstall()


if __name__ == "__main__":
    sys.exit(main())
