"""Loads the optional configuration, applies the defaults and checks every value."""

import os
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from . import BridgeError

################################################################################
# Globals
################################################################################

# The built-in triggers and their tasks' names, in Task Scheduler's own wording.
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
BATTERY_KEYS = (*TRIGGER_TASKS, "keepalive", "hold", "update")
DEFAULT_FOLDER = "\\wsl2-systemd-windows-bridge\\"
EVENT_ID_MAX = 65535


class Format(NamedTuple):
    """Format

    The pattern a whole text has to match, and its description for error messages.
    """

    pattern: re.Pattern[str]
    allowed: str


# Text ends up in single-quoted PowerShell strings, task arguments and XML. PowerShell reads the
# curly quotes U+2018 to U+201E as plain ones, and XML can't hold U+FFFE and U+FFFF.
CONTROLS = r"\x00-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff"
UNSAFE = CONTROLS + r"'\"<>&\u2018-\u201e"
UNSAFE_NAMES = "quotes, <, >, &, control characters or spaces at the ends"
# Removing a task could read *, ?, [, ] and ` as wildcards and match another folder, and Windows
# could read / as a nested one.
FOLDER = Format(
    re.compile(rf"\\(?:(?!\s)[^\\/*?\[\]`{UNSAFE}]+(?<!\s)\\)?"),
    rf"'\' or one folder like '\Custom\', its name without \, /, *, ?, [, ], `, {UNSAFE_NAMES}",
)
DISTRO = Format(
    re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*"),
    "a distro name of ASCII letters, digits, '.', '_' and '-', starting with a letter or digit",
)
RULE_NAME = Format(
    re.compile(r"[a-z0-9][a-z0-9-]*"),
    "lowercase ASCII letters, digits and '-', starting with a letter or digit",
)
LOG = Format(
    re.compile(rf"(?!\s)[^\\{UNSAFE}]+(?<!\s)"), rf"an event log's name without \, {UNSAFE_NAMES}"
)
SOURCE = Format(
    re.compile(rf"(?!\s)[^{UNSAFE}]+(?<!\s)"), f"an event source's name without {UNSAFE_NAMES}"
)
QUERY = Format(
    re.compile(rf"(?=.*\S)[^{CONTROLS}]+"),
    "an XPath filter that isn't blank, on one line and without control characters",
)


@dataclass(frozen=True)
class EventRule:
    """EventRule

    A trigger of the owner's: the entries in one event log that an XPath filter selects.
    """

    name: str
    log: str
    query: str
    on_battery: bool


@dataclass(frozen=True)
class Settings:
    """Settings

    The whole configuration.
    """

    triggers: tuple[str, ...]
    rules: tuple[EventRule, ...]
    folder: str
    keepalive: bool
    update: bool
    on_battery: dict[str, bool]


################################################################################
# Functions
################################################################################


def invalid(setting: str, allowed: str, value: object) -> BridgeError:
    """invalid

    Builds the error for a wrong value.

    Args:
        setting (str): The setting's full name.
        allowed (str): What the setting may be.
        value (object): The value found, or None for a missing one.

    Returns:
        BridgeError: The error.
    """
    try:
        found = "nothing" if value is None else repr(value)
    except ValueError:  # Python refuses to print very long numbers
        found = "a number too long to show"
    return BridgeError(f"{setting} must be {allowed}, got {found}")


def check_table(value: object, name: str, known: Iterable[str]) -> dict[str, Any]:
    """check_table

    Checks that a value is a table with only known settings.

    Args:
        value (object): The value.
        name (str): The table's name for messages.
        known (Iterable[str]): The settings it may hold.

    Returns:
        dict[str, Any]: The table.
    """
    if not isinstance(value, dict):
        raise invalid(name, "a table", value)
    known = list(known)
    unknown = [key for key in value if key not in known]
    if unknown:
        raise BridgeError(f"unknown setting {unknown[0]!r} in {name}; allowed: {', '.join(known)}")
    return value


def read_flag(table: dict[str, Any], name: str, key: str) -> bool:
    """read_flag

    Reads an on/off setting. All of them are on by default.

    Args:
        table (dict[str, Any]): The table.
        name (str): The table's name for messages.
        key (str): The setting.

    Returns:
        bool: The value.
    """
    value = table.get(key, True)
    if not isinstance(value, bool):
        raise invalid(f"{name}.{key}", "true or false", value)
    return value


def check_text(value: object, setting: str, form: Format) -> str:
    """check_text

    Checks that a value is text in the right format.

    Args:
        value (object): The value.
        setting (str): The setting's full name.
        form (Format): The format.

    Returns:
        str: The value.
    """
    if not isinstance(value, str) or not form.pattern.fullmatch(value):
        raise invalid(setting, form.allowed, value)
    return value


def read_filter(table: dict[str, Any], name: str) -> str:
    """read_filter

    Reads which log entries a rule matches: its query, or its source and/or event ID.

    Args:
        table (dict[str, Any]): The rule.
        name (str): The rule's name for messages.

    Returns:
        str: The XPath filter.
    """
    given = [key for key in ("query", "source", "id") if key in table]
    if not given or (given[0] == "query" and len(given) > 1):
        allowed = "a rule with either a query, or a source and/or an id"
        raise BridgeError(f"{name} must be {allowed}, got {' and '.join(given) or 'none of them'}")
    if "query" in table:
        return check_text(table["query"], f"{name}.query", QUERY)
    conditions = []
    if "source" in table:
        source = check_text(table["source"], f"{name}.source", SOURCE)
        conditions.append(f"Provider[@Name='{source}']")
    if "id" in table:
        event_id = table["id"]
        # Not isinstance: true and false are integers to Python.
        if type(event_id) is not int or not 0 <= event_id <= EVENT_ID_MAX:
            raise invalid(f"{name}.id", f"a whole number from 0 to {EVENT_ID_MAX}", event_id)
        conditions.append(f"EventID={event_id}")
    return f"*[System[{' and '.join(conditions)}]]"


def read_rules(tables: object) -> tuple[EventRule, ...]:
    """read_rules

    Reads the event rules.

    Args:
        tables (object): The value of `event_rule`.

    Returns:
        tuple[EventRule, ...]: The rules in order.
    """
    if not isinstance(tables, list):
        raise invalid("event_rule", "a list of tables, each starting with [[event_rule]]", tables)
    rules: dict[str, EventRule] = {}
    for number, value in enumerate(tables, 1):
        where = f"event_rule #{number}"
        table = check_table(value, where, ("name", "log", "source", "id", "query", "on_battery"))
        name = check_text(table.get("name"), f"{where}.name", RULE_NAME)
        if name in rules:
            raise invalid(f"{where}.name", "different from every other rule's name", name)
        rules[name] = EventRule(
            name=name,
            log=check_text(table.get("log"), f"{where}.log", LOG),
            query=read_filter(table, where),
            on_battery=read_flag(table, where, "on_battery"),
        )
    return tuple(rules.values())


def parse(data: dict[str, Any]) -> Settings:
    """parse

    Checks every setting and applies the defaults.

    Args:
        data (dict[str, Any]): The configuration file's content.

    Returns:
        Settings: The whole configuration.
    """
    check_table(data, "the file", ("triggers", "tasks", "on_battery", "event_rule"))
    triggers = check_table(data.get("triggers", {}), "triggers", TRIGGER_TASKS)
    tasks = check_table(data.get("tasks", {}), "tasks", ("folder", "keepalive", "update"))
    on_battery = check_table(data.get("on_battery", {}), "on_battery", BATTERY_KEYS)
    keepalive = read_flag(tasks, "tasks", "keepalive")
    update = read_flag(tasks, "tasks", "update")
    if update and not keepalive:
        raise BridgeError(
            "tasks.update must be false when tasks.keepalive is false, got true: "
            "the update task starts the keep-alive task"
        )
    return Settings(
        triggers=tuple(key for key in TRIGGER_TASKS if read_flag(triggers, "triggers", key)),
        rules=read_rules(data.get("event_rule", [])),
        folder=check_text(tasks.get("folder", DEFAULT_FOLDER), "tasks.folder", FOLDER),
        keepalive=keepalive,
        update=update,
        on_battery={key: read_flag(on_battery, "on_battery", key) for key in BATTERY_KEYS},
    )


def load(path: Path) -> Settings:
    """load

    Loads the configuration. Without the file, everything is at its default.

    Args:
        path (Path): The configuration file.

    Returns:
        Settings: The whole configuration.
    """
    try:
        with path.open("rb") as file:
            return parse(tomllib.load(file))
    except FileNotFoundError:
        return parse({})
    # Python refuses very long numbers with ValueError and deep nesting with RecursionError.
    except (BridgeError, OSError, ValueError, RecursionError) as error:
        raise BridgeError(f"{path}: {error}") from error


def current_distro() -> str:
    """current_distro

    Finds the distro the tool runs in.

    Returns:
        str: The distro's name.
    """
    try:
        return check_text(os.environ.get("WSL_DISTRO_NAME"), "WSL_DISTRO_NAME", DISTRO)
    except BridgeError as error:
        raise BridgeError(
            f"{error}; run install from a normal WSL terminal, since services, and tmux run as "
            "one, don't have this variable"
        ) from error
