#!/usr/bin/env python3
"""
install

Installs or removes wsl2-windows-events as configured by config.toml
(optional; see config.example.toml, where everything is enabled by default).
Each step is recorded in STATE_FILE before it is taken, and uninstall
reverses the recorded steps in reverse order, so it removes exactly what
install did even if config.toml changed in between:

  install                                       uninstall
  systemctl --user link <each enabled target>   (Windows) unregister the tasks, and
  write the service unit, then                    the folder if install created it
    systemctl --user enable --now <service>       and it is now empty
  loginctl enable-linger (only if it was off)   loginctl disable-linger (only if
  (Windows) register the tasks                    install turned it on)
                                                systemctl --user stop, disable <service>,
                                                  then delete the service unit
                                                systemctl --user stop, disable <each target>

The service unit is generated (not kept in git) so its ExecStart names this
checkout's location and the Python running the install.

Windows tasks: the start task runs `wsl.exe --exec sleep infinity` so WSL
starts and stays up, and does nothing while that keep-alive is running.
With update enabled, an elevated update task runs `wsl --update` on logon and
wake and then starts the start task, which has no triggers of its own;
without it, the start task has the logon and wake triggers itself.
Tasks are registered and unregistered through PowerShell over WSL interop,
elevated (one UAC prompt) only when the update task is involved. Install
refuses to replace an existing task.

Units are stopped before they are disabled: disabling a running unit removes
its unit file out from under it and can leave it in the failed state.

Usage:
  install.py install
  install.py uninstall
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
SCRIPT = PROJECT_DIR / "wsl2-windows-events.py"
SERVICE_FILE = PROJECT_DIR / "wsl2-windows-events.service"
STATE_FILE = PROJECT_DIR / "install-state.json"

# Windows looks these up in its system folder, so no path is needed.
WSL = "wsl.exe"
CONHOST = "conhost.exe"
SCHTASKS = "schtasks.exe"

TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
WAKE_QUERY = (
    '<QueryList><Query Id="0" Path="System"><Select Path="System">'
    "*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]"
    "</Select></Query></QueryList>"
)

# An elevated PowerShell cannot send output back, so it leaves its error here.
ERROR_LOG = r"$env:TEMP\wsl2-windows-events-install.log"

log = logging.getLogger(__name__)

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


def run(args, required=True, label=None):
    """
    run

    Runs a command and logs it. A failure raises when required, and is
    logged as a warning otherwise (an undo step may find its work already gone).

    Args:
        args (list): The command line.
        required (bool): Whether a non-zero exit raises RuntimeError.
        label (str): What to call the command in the log, instead of its arguments.

    Returns:
        subprocess.CompletedProcess: The result.
    """
    command = label or " ".join(args)
    result = subprocess.run(args, capture_output=True, text=True)
    error = (result.stderr or result.stdout).strip()
    if result.returncode == 0:
        log.info("Ran %s", command)
    elif required:
        raise RuntimeError(f"{command} failed ({result.returncode}): {error}")
    else:
        log.warning("%s failed (%d): %s", command, result.returncode, error)
    return result


def encode(script):
    """
    encode

    Encodes a PowerShell script for -EncodedCommand (base64 of UTF-16LE).

    Args:
        script (str): The script.

    Returns:
        str: The encoded script.
    """
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def quote(path):
    """
    quote

    Quotes a path for a unit file's ExecStart: double quotes with backslashes
    and quotes escaped, and % doubled so it is not read as a specifier.

    Args:
        path (Path): The path.

    Returns:
        str: The quoted path.
    """
    text = str(path).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{text}"'


def render_service(python, script):
    """
    render_service

    Builds the service unit.

    Args:
        python (str): Python interpreter.
        script (Path): The bridge script.

    Returns:
        str: The unit file contents.
    """
    return (
        "[Unit]\n"
        "Description=Publish Windows session and power events as systemd targets\n"
        "\n"
        "[Service]\n"
        f"ExecStart={quote(python)} {quote(script)} run\n"
        "Restart=always\n"
        "RestartSec=30\n"
        "# 2 = invalid config.toml: restarting would only fail again.\n"
        "RestartPreventExitStatus=2\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def powershell(script, label, elevated=False, required=True):
    """
    powershell

    Runs a PowerShell script on Windows. Elevated, it is started with
    Start-Process -Verb RunAs (a UAC prompt) and reports failure through
    ERROR_LOG, since its output cannot be captured.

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
        inner = prefix + f"try {{\n{script}\n}} catch {{\n$_ | Out-String | Set-Content -Path {ERROR_LOG}\nexit 1\n}}\nexit 0"
        script = (
            "$p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
            f"-ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{encode(inner)}'\n"
            f"if ($p.ExitCode) {{ Get-Content -Path {ERROR_LOG}; Remove-Item -Path {ERROR_LOG}; exit 1 }}"
        )
    command = [settings.powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand", encode(prefix + script + "\nexit 0")]
    return run(command, required, label + (" (elevated)" if elevated else ""))


def task_xml(user, description, triggers, elevated, time_limit, actions):
    """
    task_xml

    Builds a Task Scheduler task definition: runs as `user` only while they
    are logged on, never starts a second instance, and ignores battery state.

    Args:
        user (str): Windows account (DOMAIN\\name).
        description (str): Task description.
        triggers (list): "logon" and/or "wake" (the Power-Troubleshooter event
            1); empty for a task only started by another task.
        elevated (bool): Run with highest privileges.
        time_limit (str): ISO 8601 duration; "PT0S" for no limit.
        actions (list): (program, arguments) pairs, run in order.

    Returns:
        str: The task XML.
    """
    task = ET.Element("Task", version="1.2", xmlns=TASK_NS)
    ET.SubElement(ET.SubElement(task, "RegistrationInfo"), "Description").text = description
    trigger_list = ET.SubElement(task, "Triggers") if triggers else None
    for trigger in triggers:
        if trigger == "logon":
            ET.SubElement(ET.SubElement(trigger_list, "LogonTrigger"), "UserId").text = user
        else:
            ET.SubElement(ET.SubElement(trigger_list, "EventTrigger"), "Subscription").text = WAKE_QUERY
    principal = ET.SubElement(ET.SubElement(task, "Principals"), "Principal", id="Author")
    ET.SubElement(principal, "UserId").text = user
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "HighestAvailable" if elevated else "LeastPrivilege"
    task_settings = ET.SubElement(task, "Settings")
    for key, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("ExecutionTimeLimit", time_limit),
    ):
        ET.SubElement(task_settings, key).text = value
    action_list = ET.SubElement(task, "Actions", Context="Author")
    for program, arguments in actions:
        action = ET.SubElement(action_list, "Exec")
        ET.SubElement(action, "Command").text = program
        ET.SubElement(action, "Arguments").text = arguments
    return ET.tostring(task, encoding="unicode")


def windows_tasks(config, user):
    """
    windows_tasks

    Defines the tasks for the configuration: the start task, plus the
    elevated update task when update is enabled.

    Args:
        config (settings.Settings): The configuration.
        user (str): Windows account the tasks run as.

    Returns:
        list: (name, elevated, xml) per task, in registration order.
    """
    distro = f"-d {config.distro} " if config.distro else ""
    start = (config.start_task_name, False, task_xml(
        user, "Starts WSL and keeps it running (wsl2-windows-events).",
        [] if config.update else ["logon", "wake"], False, "PT0S",
        [(CONHOST, f"--headless {WSL} {distro}--exec /usr/bin/sleep infinity")],
    ))
    if not config.update:
        return [start]
    update = (config.update_task_name, True, task_xml(
        user, "Updates WSL, then starts the start task (wsl2-windows-events).",
        ["logon", "wake"], True, "PT1H",
        [(WSL, "--update"), (SCHTASKS, f'/run /tn "{config.folder}{config.start_task_name}"')],
    ))
    return [start, update]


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
        if config.tasks:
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

    state = {"targets": [], "service": False, "linger": False, "tasks": None}
    try:
        save_state(state)
        for event in config.events:
            target = f"windows-{event}.target"
            state["targets"].append(target)
            save_state(state)
            run(["systemctl", "--user", "link", str(UNIT_DIR / target)])
        state["service"] = True
        save_state(state)
        SERVICE_FILE.write_text(render_service(sys.executable, SCRIPT), encoding="utf-8")
        run(["systemctl", "--user", "enable", "--now", str(SERVICE_FILE)])
        linger = run(["loginctl", "show-user", getpass.getuser(), "--property=Linger", "--value"])
        if linger.stdout.strip() != "yes":
            state["linger"] = True
            save_state(state)
            run(["loginctl", "enable-linger"])
        if tasks:
            state["tasks"] = {
                "folder": config.folder,
                "names": [name for name, _, _ in tasks],
                "elevated": config.update,
                "created_folder": not folder_exists,
            }
            save_state(state)
            powershell(register_script(config.folder, tasks), "register the Windows tasks", elevated=config.update)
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
    if state["service"]:
        run(["systemctl", "--user", "stop", SERVICE_FILE.name], required=False)
        run(["systemctl", "--user", "disable", SERVICE_FILE.name], required=False)
        SERVICE_FILE.unlink(missing_ok=True)
    for target in reversed(state["targets"]):
        run(["systemctl", "--user", "stop", target], required=False)
        run(["systemctl", "--user", "disable", target], required=False)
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
    parser = argparse.ArgumentParser(description="Install or remove wsl2-windows-events.")
    parser.add_argument("action", choices=["install", "uninstall"])
    if len(sys.argv) == 1:
        parser.print_help()
        return 1
    action = parser.parse_args().action
    return install() if action == "install" else uninstall()


if __name__ == "__main__":
    sys.exit(main())
