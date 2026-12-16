"""Reads Windows task definitions by meaning rather than by text.

Settings a definition leaves out read as Task Scheduler's own defaults.
"""

import shlex
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

################################################################################
# Globals
################################################################################

NAMESPACE = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
DEFAULTS = {
    "AllowStartOnDemand": "true",
    "DisallowStartIfOnBatteries": "true",
    "Enabled": "true",
    "ExecutionTimeLimit": "PT72H",
    "IdleSettings/RestartOnIdle": "false",
    "IdleSettings/StopOnIdleEnd": "true",
    "MultipleInstancesPolicy": "IgnoreNew",
    "RunOnlyIfIdle": "false",
    "RunOnlyIfNetworkAvailable": "false",
    "StopIfGoingOnBatteries": "true",
}

################################################################################
# Functions
################################################################################


def path(names: str) -> str:
    """path

    Puts Task Scheduler's namespace on each step of a path.

    Args:
        names (str): Element names separated by `/`.

    Returns:
        str: The path for ElementTree.
    """
    return "/".join(NAMESPACE + name for name in names.split("/"))


def text(element: ET.Element, names: str, default: str = "") -> str:
    """text

    Reads the text of a descendant.

    Args:
        element (ET.Element): Where to start.
        names (str): The path to the descendant.
        default (str): What to return without it.

    Returns:
        str: The text without surrounding whitespace.
    """
    return (element.findtext(path(names)) or default).strip()


@dataclass(frozen=True)
class Subscription:
    """Subscription

    The event log and the filter of an event trigger.
    """

    log: str
    query: str


@dataclass(frozen=True)
class Trigger:
    """Trigger

    One trigger of a task.
    """

    kind: str
    element: ET.Element = field(compare=False)

    @property
    def user(self) -> str:
        """user

        Reads the user the trigger is limited to.

        Returns:
            str: The user, or nothing for any user.
        """
        return text(self.element, "UserId")

    @property
    def state_change(self) -> str:
        """state_change

        Reads the session change the trigger waits for.

        Returns:
            str: The change, or nothing for other kinds of trigger.
        """
        return text(self.element, "StateChange")

    @property
    def subscription(self) -> Subscription:
        """subscription

        Reads the event trigger's subscription, which must select from one log with one filter.

        Returns:
            Subscription: The log and the filter.
        """
        root = ET.fromstring(text(self.element, "Subscription"))
        assert root.tag == "QueryList"
        queries = list(root)
        assert [query.tag for query in queries] == ["Query"]
        selects = list(queries[0])
        assert [select.tag for select in selects] == ["Select"]
        log = selects[0].get("Path") or queries[0].get("Path") or ""
        assert queries[0].get("Path") in (None, log)
        return Subscription(log, selects[0].text or "")


@dataclass(frozen=True)
class Task:
    """Task

    One scheduled task.
    """

    name: str
    xml: str = field(repr=False)

    @property
    def root(self) -> ET.Element:
        """root

        Parses the definition.

        Returns:
            ET.Element: The `Task` element.
        """
        return ET.fromstring(self.xml)

    @property
    def triggers(self) -> list[Trigger]:
        """triggers

        Lists the task's triggers, which must all be enabled.

        Returns:
            list[Trigger]: The triggers in order; empty without any.
        """
        found = self.root.findall(path("Triggers/*"))
        assert all(text(trigger, "Enabled", "true") == "true" for trigger in found)
        return [Trigger(trigger.tag.removeprefix(NAMESPACE), trigger) for trigger in found]

    @property
    def actions(self) -> list[tuple[str, str]]:
        """actions

        Lists the programs the task runs.

        Returns:
            list[tuple[str, str]]: Each command and its argument line, in order.
        """
        found = self.root.findall(path("Actions/*"))
        assert all(action.tag == NAMESPACE + "Exec" for action in found)
        return [(text(action, "Command"), text(action, "Arguments")) for action in found]

    @property
    def target(self) -> str:
        """target

        Finds the systemd target the task starts.

        Returns:
            str: The target's name, or nothing when the task doesn't start one.
        """
        last = shlex.split(self.actions[-1][1], posix=False)[-1]
        return last if last.endswith(".target") else ""

    def principal(self, name: str, default: str = "") -> str:
        """principal

        Reads a property of the one account the task runs as.

        Args:
            name (str): `UserId`, `LogonType` or `RunLevel`.
            default (str): What to return without it.

        Returns:
            str: The property.
        """
        assert len(self.root.findall(path("Principals/Principal"))) == 1
        return text(self.root, f"Principals/Principal/{name}", default)

    def setting(self, name: str) -> str:
        """setting

        Reads a setting, or Task Scheduler's default for it.

        Args:
            name (str): The setting's path below `Settings`.

        Returns:
            str: The value.
        """
        return text(self.root, f"Settings/{name}", DEFAULTS[name])

    def meaning(self) -> str:
        """meaning

        Writes the definition in a form that is equal for equal tasks, without the registration
        details, which may hold a time.

        Returns:
            str: The canonical definition.
        """
        root = self.root
        for details in root.findall(path("RegistrationInfo")):
            root.remove(details)
        return ET.canonicalize(ET.tostring(root, "unicode"), strip_text=True)
