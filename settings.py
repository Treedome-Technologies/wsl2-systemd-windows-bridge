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
TRIGGERS = (
    "startup",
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
    "update": True,
}

RULE_KEYS = {"name", "log", "source", "id", "query"}

# Values end up in PowerShell single-quoted strings, task arguments, and XML,
# so quotes, backslashes, and markup characters are kept out of them. Each
# pattern comes with the description used in error messages.
FOLDER = (re.compile(r"\\([^\\'\"<>&]+\\)?"), r"'\' or one folder like '\Custom\'")
DISTRO = (re.compile(r"[A-Za-z0-9._-]*"), "a WSL distro name (letters, digits, '.', '_', '-')")
RULE_NAME = (re.compile(r"[a-z0-9][a-z0-9-]*"), "lowercase letters, digits, and hyphens")
LOG = (re.compile(r"[^\\'\"<>&]+"), "an event log name without quotes, backslashes, or <>&")
SOURCE = (re.compile(r"[^'\"<>&]+"), "an event source without quotes or <>&")
QUERY = (re.compile(r"(?s).*\S.*"), "a non-empty XPath query")
BOOL = (None, "true or false")

EVENT_ID_MAX = 65535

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
        update (bool): Whether an elevated task runs `wsl --update` before
            starting it.
    """

    triggers: tuple
    rules: tuple
    folder: str
    distro: str
    keepalive: bool
    update: bool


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


def check(value, kind, key, rule):
    """
    check

    Checks one setting's type, and for strings, its format.

    Args:
        value (object): The value.
        kind (type): bool or str.
        key (str): Setting name for messages.
        rule (tuple): (full-match pattern or None, description of what is allowed).

    Returns:
        object: The value.
    """
    pattern, expected = rule
    if not isinstance(value, kind) or (pattern and not pattern.fullmatch(value)):
        raise SettingsError(f"{key} must be {expected}, got {value!r}")
    return value


def check_event_id(value, key):
    """
    check_event_id

    Checks an event ID: a whole number in Windows' 16-bit event ID range.

    Args:
        value (object): The value.
        key (str): Setting name for messages.

    Returns:
        int: The value.
    """
    # bool is a subclass of int; true/false must not pass as an ID.
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= EVENT_ID_MAX:
        raise SettingsError(f"{key} must be a whole number from 0 to {EVENT_ID_MAX}, got {value!r}")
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
    unknown = sorted(values.keys() - known)
    if unknown:
        plural = "s" if len(unknown) > 1 else ""
        raise SettingsError(f"unknown setting{plural} in [{name}]: {', '.join(unknown)}")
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
    name = check(values["name"], str, f"{where}.name", RULE_NAME)
    log_name = check(values["log"], str, f"{where}.log", LOG)
    query = check(values["query"], str, f"{where}.query", QUERY) if "query" in values else ""
    source = check(values["source"], str, f"{where}.source", SOURCE) if "source" in values else ""
    event_id = check_event_id(values["id"], f"{where}.id") if "id" in values else None
    if bool(query) == bool(source or event_id is not None):
        raise SettingsError(f"{where} needs either a query, or a source and/or id")
    return Rule(name=name, log=log_name, source=source, id=event_id, query=query)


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
    try:
        return parse(data)
    except SettingsError as exc:
        raise SettingsError(f"{path}: {exc}") from None


def parse(data):
    """
    parse

    Validates parsed config.toml data and applies the defaults. Every value
    is checked, and any unknown key is an error.

    Args:
        data (dict): The parsed TOML document.

    Returns:
        Settings: The effective configuration.
    """
    check_table(data, "top level", {"triggers", "tasks", "event_rule"})
    triggers = check_table(data.get("triggers", {}), "triggers", set(TRIGGERS))
    enabled = tuple(trigger for trigger in TRIGGERS if check(triggers.get(trigger, True), bool, f"triggers.{trigger}", BOOL))

    tasks = {**TASK_DEFAULTS, **check_table(data.get("tasks", {}), "tasks", set(TASK_DEFAULTS))}
    folder = check(tasks["folder"], str, "tasks.folder", FOLDER)
    distro = check(tasks["distro"], str, "tasks.distro", DISTRO)
    keepalive = check(tasks["keepalive"], bool, "tasks.keepalive", BOOL)
    update = check(tasks["update"], bool, "tasks.update", BOOL)
    if update and not keepalive:
        raise SettingsError("tasks.update needs tasks.keepalive: the update task starts the keep-alive task")

    rule_tables = data.get("event_rule", [])
    if not isinstance(rule_tables, list):
        raise SettingsError("event_rule must be an array of tables ([[event_rule]])")
    rules = tuple(load_rule(values, index) for index, values in enumerate(rule_tables))
    names = [rule.name for rule in rules]
    if len(names) != len(set(names)):
        raise SettingsError("event_rule names must be unique")

    return Settings(triggers=enabled, rules=rules, folder=folder, distro=distro, keepalive=keepalive, update=update)
