"""
settings

Loads config.toml, which is optional: every key has a default (see
config.example.toml), and every event and task is enabled unless the file
turns it off. Shared by the bridge and the installer.
"""

import functools
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

######################################################################################
#                                      Globals                                       #
######################################################################################

CONFIG_FILE = Path(__file__).resolve().parent / "config.toml"

# Windows PowerShell's standard location; see powershell() for the WSL path.
POWERSHELL_WINDOWS = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

EVENTS = ("logon", "logoff", "lock", "unlock", "suspend", "resume", "shutdown")

TASK_DEFAULTS = {
    "enabled": True,
    "folder": "\\wsl2-windows-events\\",
    "distro": "",
    "start_task_name": "Start WSL2",
    "update": True,
    "update_task_name": "Update WSL2",
}

# Values end up in PowerShell single-quoted strings and task arguments, so
# quotes and backslashes are kept out of names.
NAME_PATTERN = re.compile(r"[^\\'\"]+")
FOLDER_PATTERN = re.compile(r"\\([^\\'\"]+\\)?")
DISTRO_PATTERN = re.compile(r"[A-Za-z0-9._-]*")

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


class SettingsError(Exception):
    """
    SettingsError

    Raised for an unreadable or invalid config.toml.
    """


@dataclass(frozen=True)
class Settings:
    """
    Settings

    The effective configuration.

    Args:
        events (tuple): Enabled event names, in EVENTS order.
        tasks (bool): Whether install creates Windows tasks.
        folder (str): Task Scheduler folder, "\\" or "\\Name\\".
        distro (str): WSL distro for the start task; "" for the default distro.
        start_task_name (str): Name of the task that starts WSL.
        update (bool): Whether an elevated task runs `wsl --update` first.
        update_task_name (str): Name of the update task.
    """

    events: tuple
    tasks: bool
    folder: str
    distro: str
    start_task_name: str
    update: bool
    update_task_name: str


@functools.cache
def powershell():
    """
    powershell

    Finds powershell.exe as a WSL path. wslpath applies this distro's mount
    root for Windows drives (configurable in wsl.conf); an absolute path is
    needed because systemd runs units with a minimal PATH.

    Returns:
        str: The path.
    """
    try:
        result = subprocess.run(["wslpath", "-u", POWERSHELL_WINDOWS], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SettingsError(f"cannot locate powershell.exe with wslpath: {exc}") from exc
    return result.stdout.strip()


def check(value, kind, key, pattern=None):
    """
    check

    Checks one setting's type, and for strings, its format.

    Args:
        value (object): The value.
        kind (type): bool or str.
        key (str): Setting name for messages.
        pattern (re.Pattern): Full-match pattern for strings, if any.

    Returns:
        object: The value.
    """
    if not isinstance(value, kind) or (pattern and not pattern.fullmatch(value)):
        raise SettingsError(f"invalid value for {key}: {value!r}")
    return value


def load(path=CONFIG_FILE):
    """
    load

    Reads config.toml if it exists and applies the defaults.

    Args:
        path (Path): Config file.

    Returns:
        Settings: The effective configuration.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SettingsError(f"cannot read {path}: {exc}") from exc

    for table, known in (("", {"events", "tasks"}), ("events", set(EVENTS)), ("tasks", set(TASK_DEFAULTS))):
        values = data.get(table, {}) if table else data
        if not isinstance(values, dict):
            raise SettingsError(f"[{table}] must be a table")
        unknown = values.keys() - known
        if unknown:
            raise SettingsError(f"unknown settings in [{table or 'top level'}]: {', '.join(sorted(unknown))}")

    events = data.get("events", {})
    tasks = {**TASK_DEFAULTS, **data.get("tasks", {})}
    if tasks["start_task_name"] == tasks["update_task_name"]:
        raise SettingsError("tasks.start_task_name and tasks.update_task_name must differ")
    return Settings(
        events=tuple(event for event in EVENTS if check(events.get(event, True), bool, f"events.{event}")),
        tasks=check(tasks["enabled"], bool, "tasks.enabled"),
        folder=check(tasks["folder"], str, "tasks.folder", FOLDER_PATTERN),
        distro=check(tasks["distro"], str, "tasks.distro", DISTRO_PATTERN),
        start_task_name=check(tasks["start_task_name"], str, "tasks.start_task_name", NAME_PATTERN),
        update=check(tasks["update"], bool, "tasks.update"),
        update_task_name=check(tasks["update_task_name"], str, "tasks.update_task_name", NAME_PATTERN),
    )
