"""Defines the Windows scheduled tasks as Task Scheduler XML."""

import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .settings import TRIGGER_TASKS, Settings

################################################################################
# Globals
################################################################################

NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
SESSION_STATES = {
    "lock": "SessionLock",
    "unlock": "SessionUnlock",
    "connect-local": "ConsoleConnect",
    "disconnect-local": "ConsoleDisconnect",
    "connect-remote": "RemoteConnect",
    "disconnect-remote": "RemoteDisconnect",
}
# "The system has returned from a low power state."
WAKE = "*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]"
# Winlogon's entry for the sign-out of the user with this SID.
SIGN_OUT = (
    "*[System[Provider[@Name='Microsoft-Windows-Winlogon'] and EventID=7002]"
    " and EventData[Data[@Name='UserSid']='{sid}']]"
)

KEEPALIVE_TASK = "Start WSL2"
BOOT_HOLD_TASK = "Start WSL2 At Startup"
SIGN_OUT_TASK = "Restart WSL2 After Sign-out"
UPDATE_TASK = "Update WSL2"
HOLD_TASKS = (KEEPALIVE_TASK, BOOT_HOLD_TASK, SIGN_OUT_TASK)
# What keeps the distro running. The 0 adds nothing to the wait; it tells the tool's own holds
# from any other sleep, so that uninstall ends only those.
HOLD = "/usr/bin/sleep infinity 0"

# Windows finds these in its system folder.
CONHOST = "conhost.exe"
WSL = "wsl.exe"
SCHTASKS = "schtasks.exe"

NO_LIMIT = "PT0S"
# Tells the tasks of this install from any others of the same name.
SOURCE = f"wsl2-systemd-windows-bridge {uuid.uuid4().hex}"

Action = tuple[str, str]


@dataclass(frozen=True)
class Task:
    """Task

    A scheduled task, and whether only an administrator can create and remove it.
    """

    name: str
    xml: str
    needs_admin: bool


################################################################################
# Functions
################################################################################


def target_name(name: str) -> str:
    """target_name

    Names the systemd target of a trigger, or of an event rule given as `event-<rule name>`.

    Args:
        name (str): The trigger's name.

    Returns:
        str: The target's file name.
    """
    return f"windows-{name}.target"


def event_trigger(log: str, query: str) -> ET.Element:
    """event_trigger

    Builds a trigger that fires on entries in an event log.

    Args:
        log (str): The event log.
        query (str): The XPath filter.

    Returns:
        ET.Element: The trigger.
    """
    subscription = ET.Element("QueryList")
    select = ET.SubElement(ET.SubElement(subscription, "Query", Id="0", Path=log), "Select")
    select.set("Path", log)
    select.text = query
    trigger = ET.Element("EventTrigger")
    ET.SubElement(trigger, "Subscription").text = ET.tostring(subscription, "unicode")
    return trigger


def logon_trigger(user: str) -> ET.Element:
    """logon_trigger

    Builds a trigger that fires when a user signs in.

    Args:
        user (str): The Windows user.

    Returns:
        ET.Element: The trigger.
    """
    trigger = ET.Element("LogonTrigger")
    ET.SubElement(trigger, "UserId").text = user
    return trigger


def built_in_trigger(name: str, user: str) -> ET.Element:
    """built_in_trigger

    Builds the Windows trigger of a built-in trigger.

    Args:
        name (str): The built-in trigger.
        user (str): The Windows user whose session counts.

    Returns:
        ET.Element: The trigger.
    """
    if name == "startup":
        return ET.Element("BootTrigger")
    if name == "idle":
        return ET.Element("IdleTrigger")
    if name == "logon":
        return logon_trigger(user)
    if name == "resume":
        return event_trigger("System", WAKE)
    trigger = ET.Element("SessionStateChangeTrigger")
    ET.SubElement(trigger, "UserId").text = user
    ET.SubElement(trigger, "StateChange").text = SESSION_STATES[name]
    return trigger


def define(
    name: str,
    description: str,
    user: str,
    triggers: list[ET.Element],
    actions: list[Action],
    *,
    time_limit: str,
    on_battery: bool,
    instances: str = "IgnoreNew",
    signed_out: bool = False,
    elevated: bool = False,
) -> Task:
    """define

    Builds a task definition.

    Args:
        name (str): The task's name.
        description (str): What the task does.
        user (str): The Windows user it runs as.
        triggers (list[ET.Element]): Its triggers; none for a task another one starts.
        actions (list[Action]): Each program and its arguments, run in order.
        time_limit (str): How long it may run, as an ISO 8601 duration.
        on_battery (bool): Whether it runs on battery.
        instances (str): What to do when it is started while it runs.
        signed_out (bool): Whether it runs whether or not the user is signed in (`S4U`, which
            stores no password), rather than only in the user's session.
        elevated (bool): Whether it runs with highest privileges.

    Returns:
        Task: The task.
    """
    battery_off = "false" if on_battery else "true"
    task = ET.Element("Task", version="1.2", xmlns=NAMESPACE)
    about = f"{description} (wsl2-systemd-windows-bridge)"
    details = ET.SubElement(task, "RegistrationInfo")
    ET.SubElement(details, "Source").text = SOURCE
    ET.SubElement(details, "Description").text = about
    if triggers:
        ET.SubElement(task, "Triggers").extend(triggers)
    principal = ET.SubElement(ET.SubElement(task, "Principals"), "Principal", id="Author")
    options = ET.SubElement(task, "Settings")
    # By default Task Scheduler ends an idle task the moment the user returns.
    idle = ET.SubElement(options, "IdleSettings")
    for parent, key, value in (
        (principal, "UserId", user),
        (principal, "LogonType", "S4U" if signed_out else "InteractiveToken"),
        (principal, "RunLevel", "HighestAvailable" if elevated else "LeastPrivilege"),
        (idle, "StopOnIdleEnd", "false"),
        (idle, "RestartOnIdle", "false"),
        (options, "MultipleInstancesPolicy", instances),
        (options, "DisallowStartIfOnBatteries", battery_off),
        (options, "StopIfGoingOnBatteries", battery_off),
        (options, "ExecutionTimeLimit", time_limit),
    ):
        ET.SubElement(parent, key).text = value
    action_list = ET.SubElement(task, "Actions", Context="Author")
    for program, arguments in actions:
        action = ET.SubElement(action_list, "Exec")
        ET.SubElement(action, "Command").text = program
        ET.SubElement(action, "Arguments").text = arguments
    return Task(name, ET.tostring(task, "unicode"), signed_out or elevated)


def in_distro(distro: str, command: str) -> Action:
    """in_distro

    Builds the action that runs a command in the distro without a console window.

    Args:
        distro (str): The distro.
        command (str): The Linux command line.

    Returns:
        Action: The program and its arguments.
    """
    return CONHOST, f"--headless {WSL} -d {distro} --exec {command}"


def trigger_tasks(config: Settings, distro: str, user: str) -> list[Task]:
    """trigger_tasks

    Defines the tasks that start a target: one per enabled trigger and one per event rule.

    Args:
        config (Settings): The configuration.
        distro (str): The distro the tasks run in.
        user (str): The Windows user.

    Returns:
        list[Task]: The tasks.
    """
    found = [
        (TRIGGER_TASKS[name], name, built_in_trigger(name, user), config.on_battery[name])
        for name in config.triggers
    ] + [
        (
            f"On Event {rule.name}",
            f"event-{rule.name}",
            event_trigger(rule.log, rule.query),
            rule.on_battery,
        )
        for rule in config.rules
    ]
    return [
        define(
            task_name,
            f"Starts {target_name(name)} in WSL",
            user,
            [trigger],
            [in_distro(distro, f"systemctl --user start --no-block {target_name(name)}")],
            time_limit="PT5M",
            on_battery=on_battery,
            instances="Queue",
            signed_out=name == "startup",
        )
        for task_name, name, trigger, on_battery in found
    ]


def hold_tasks(config: Settings, distro: str, user: str, sid: str) -> list[Task]:
    """hold_tasks

    Defines the tasks that keep WSL running, and the one that updates it.

    Args:
        config (Settings): The configuration, with keep-alive on.
        distro (str): The distro to keep running.
        user (str): The Windows user.
        sid (str): The Windows user's SID.

    Returns:
        list[Task]: The tasks.
    """
    # WSL stops a distro once no Windows process holds it; systemd services don't count.
    hold = in_distro(distro, HOLD)
    logon_and_wake = [logon_trigger(user), event_trigger("System", WAKE)]
    tasks = [
        define(
            KEEPALIVE_TASK,
            "Starts WSL and keeps it running while you are signed in",
            user,
            [] if config.update else logon_and_wake,
            [hold],
            time_limit=NO_LIMIT,
            on_battery=config.on_battery["keepalive"],
        )
    ]
    if "startup" in config.triggers:
        tasks += [
            define(
                BOOT_HOLD_TASK,
                "Starts WSL at boot and keeps it running",
                user,
                [ET.Element("BootTrigger")],
                [hold],
                time_limit=NO_LIMIT,
                on_battery=config.on_battery["hold"],
                signed_out=True,
            ),
            # A distro that runs through a sign-out loses the Windows drives and Windows interop.
            define(
                SIGN_OUT_TASK,
                "Restarts the distro when you sign out and keeps it running",
                user,
                [event_trigger("System", SIGN_OUT.format(sid=sid))],
                [(WSL, f"--terminate {distro}"), hold],
                time_limit=NO_LIMIT,
                on_battery=config.on_battery["hold"],
                instances="StopExisting",
                signed_out=True,
            ),
        ]
    if config.update:
        tasks.append(
            define(
                UPDATE_TASK,
                f"Updates WSL, then starts the task {KEEPALIVE_TASK}",
                user,
                logon_and_wake,
                [(WSL, "--update"), (SCHTASKS, f'/run /tn "{config.folder}{KEEPALIVE_TASK}"')],
                time_limit="PT1H",
                on_battery=config.on_battery["update"],
                elevated=True,
            )
        )
    return tasks


def define_tasks(config: Settings, distro: str, user: str, sid: str) -> list[Task]:
    """define_tasks

    Defines every task the configuration asks for.

    Args:
        config (Settings): The configuration.
        distro (str): The distro the tasks run in.
        user (str): The Windows user.
        sid (str): The Windows user's SID.

    Returns:
        list[Task]: The tasks, in the order to create them.
    """
    holds = hold_tasks(config, distro, user, sid) if config.keepalive else []
    return trigger_tasks(config, distro, user) + holds
