"""
settings

Loads config.toml, which is optional: every key has a default (see
config.example.toml), and every trigger and task is enabled unless the file
turns it off. Also locates powershell.exe for the installer.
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

# Built-in triggers; each becomes a Windows task and windows-<trigger>.target.
# TODO: an "at startup" (before sign-in) trigger needs a task that runs
# whether or not the user is logged on (S4U), which only an administrator can
# register (verified: Access is denied otherwise). Still to verify with an
# elevated spike: that WSL started by such a task is the same instance the
# user's later logon uses, and that `systemctl --user` works there.
TRIGGERS = (
    "logon",
    "lock",
    "unlock",
    "connect-local",
    "disconnect-local",
    "connect-remote",
    "disconnect-remote",
    "idle",
    "resume",
)

TASK_DEFAULTS = {
    "folder": "\\wsl2-systemd-windows-bridge\\",
    "distro": "",
    "keepalive": True,
    "start_task_name": "Start WSL2",
    "update": True,
    "update_task_name": "Update WSL2",
}

RULE_KEYS = {"name", "log", "source", "id", "query"}

# Values end up in PowerShell single-quoted strings, task arguments, and XML,
# so quotes, backslashes, and markup characters are kept out of them.
NAME_PATTERN = re.compile(r"[^\\'\"<>&]+")
FOLDER_PATTERN = re.compile(r"\\([^\\'\"<>&]+\\)?")
DISTRO_PATTERN = re.compile(r"[A-Za-z0-9._-]*")
RULE_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


class SettingsError(Exception):
    """
    SettingsError

    Raised for an unreadable or invalid config.toml, or when powershell.exe
    cannot be located.
    """


@dataclass(frozen=True)
class Rule:
    """
    Rule

    A custom event-log trigger: a Windows task that fires on matching events
    and starts windows-event-<name>.target.

    Args:
        name (str): Rule name, used in the task and target names.
        log (str): Event log to watch, e.g. "System".
        source (str): Event provider name; "" for any.
        id (int): Event ID; None for any.
        query (str): XPath filter instead of source/id; "" if not used.
    """

    name: str
    log: str
    source: str
    id: int
    query: str


@dataclass(frozen=True)
class Settings:
    """
    Settings

    The effective configuration.

    Args:
        triggers (tuple): Enabled built-in triggers, in TRIGGERS order.
        rules (tuple): Custom event-log rules (Rule).
        folder (str): Task Scheduler folder, "\\" or "\\Name\\".
        distro (str): WSL distro for the tasks; "" for the default distro.
        keepalive (bool): Whether a task starts WSL at logon and on wake and
            keeps it running.
        start_task_name (str): Name of that task.
        update (bool): Whether an elevated task runs `wsl --update` before
            starting it.
        update_task_name (str): Name of the update task.
    """

    triggers: tuple
    rules: tuple
    folder: str
    distro: str
    keepalive: bool
    start_task_name: str
    update: bool
    update_task_name: str


@functools.cache
def powershell():
    """
    powershell

    Finds powershell.exe as a WSL path. wslpath applies this distro's mount
    root for Windows drives (configurable in wsl.conf).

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
        kind (type): bool, int, or str.
        key (str): Setting name for messages.
        pattern (re.Pattern): Full-match pattern for strings, if any.

    Returns:
        object: The value.
    """
    # bool is a subclass of int; an int setting must not accept true/false.
    wrong_type = not isinstance(value, kind) or (kind is int and isinstance(value, bool))
    if wrong_type or (pattern and not pattern.fullmatch(value)):
        raise SettingsError(f"invalid value for {key}: {value!r}")
    return value


def check_table(values, name, known):
    """
    check_table

    Checks that a config table is a table with only known keys.

    Args:
        values (object): The parsed table.
        name (str): Table name for messages.
        known (set): Allowed keys.

    Returns:
        dict: The table.
    """
    if not isinstance(values, dict):
        raise SettingsError(f"[{name}] must be a table")
    unknown = values.keys() - known
    if unknown:
        raise SettingsError(f"unknown settings in [{name}]: {', '.join(sorted(unknown))}")
    return values


def load_rule(values, index):
    """
    load_rule

    Validates one [[event_rule]] table: a name and log, plus either a query
    or a source and/or id.

    Args:
        values (object): The parsed table.
        index (int): Position, for messages.

    Returns:
        Rule: The rule.
    """
    where = f"event_rule #{index + 1}"
    check_table(values, where, RULE_KEYS)
    for key in ("name", "log"):
        if key not in values:
            raise SettingsError(f"{where} needs a {key}")
    query = check(values.get("query", ""), str, f"{where}.query")
    source = check(values.get("source", ""), str, f"{where}.source", re.compile(r"[^'\"<>&]*"))
    event_id = values.get("id")
    if event_id is not None:
        check(event_id, int, f"{where}.id")
    if bool(query) == bool(source or event_id is not None):
        raise SettingsError(f"{where} needs either a query, or a source and/or id")
    return Rule(
        name=check(values["name"], str, f"{where}.name", RULE_NAME_PATTERN),
        log=check(values["log"], str, f"{where}.log", NAME_PATTERN),
        source=source,
        id=event_id,
        query=query,
    )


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

    check_table(data, "top level", {"triggers", "tasks", "event_rule"})
    triggers = check_table(data.get("triggers", {}), "triggers", set(TRIGGERS))
    tasks = {**TASK_DEFAULTS, **check_table(data.get("tasks", {}), "tasks", set(TASK_DEFAULTS))}
    rule_tables = data.get("event_rule", [])
    if not isinstance(rule_tables, list):
        raise SettingsError("event_rule must be an array of tables ([[event_rule]])")
    rules = tuple(load_rule(values, index) for index, values in enumerate(rule_tables))

    names = [rule.name for rule in rules]
    if len(names) != len(set(names)):
        raise SettingsError("event_rule names must be unique")
    if tasks["start_task_name"] == tasks["update_task_name"]:
        raise SettingsError("tasks.start_task_name and tasks.update_task_name must differ")
    if tasks["update"] and not tasks["keepalive"]:
        raise SettingsError("tasks.update needs tasks.keepalive: the update task starts the keep-alive task")
    return Settings(
        triggers=tuple(trigger for trigger in TRIGGERS if check(triggers.get(trigger, True), bool, f"triggers.{trigger}")),
        rules=rules,
        folder=check(tasks["folder"], str, "tasks.folder", FOLDER_PATTERN),
        distro=check(tasks["distro"], str, "tasks.distro", DISTRO_PATTERN),
        keepalive=check(tasks["keepalive"], bool, "tasks.keepalive"),
        start_task_name=check(tasks["start_task_name"], str, "tasks.start_task_name", NAME_PATTERN),
        update=check(tasks["update"], bool, "tasks.update"),
        update_task_name=check(tasks["update_task_name"], str, "tasks.update_task_name", NAME_PATTERN),
    )
