"""Fixtures shared by every test file."""

from dataclasses import dataclass
from pathlib import Path

import pytest
from harness import Run, Sandbox, rule
from task_xml import Task

################################################################################
# Globals
################################################################################

QUERY = '*[System[(EventID>=4 and EventID<9) and Provider[@Name="A & B\'s"]]]'
RULES = {
    "by-source": rule("by-source", source="Example Source", id=None),
    "by-id": rule("by-id", id=4625, log="Security"),
    "by-both": rule("by-both", source="Example-Source", id=7),
    "by-query": rule("by-query", query=QUERY, log="Example-Vendor/Operational"),
    "lowest-id": rule("lowest-id", id=0),
    "highest-id": rule("highest-id", id=65535),
    "non-ascii": rule("non-ascii", source="Größe 日本 🎸", id=None, log="Журнал"),
    "0-digit-first": rule("0-digit-first", source="A\\B", id=None),
    "off-battery": rule("off-battery", on_battery=False),
}


@dataclass(frozen=True)
class Installed:
    """Installed

    A finished install that tests share and only read.
    """

    sandbox: Sandbox
    run: Run
    tasks: dict[str, Task]

    def task(self, target: str) -> Task:
        """task

        Finds the only task that starts a target.

        Args:
            target (str): The target's name.

        Returns:
            Task: The task.
        """
        found = [task for task in self.tasks.values() if task.target == target]
        assert len(found) == 1, f"expected one task for {target}, got {found}"
        return found[0]


################################################################################
# Functions
################################################################################


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    """sandbox

    Gives a test a tool folder and a simulated computer of its own.

    Args:
        tmp_path (Path): The test's temporary folder.

    Returns:
        Sandbox: The sandbox, with nothing installed.
    """
    return Sandbox(tmp_path)


@pytest.fixture
def bare_sandbox(tmp_path: Path) -> Sandbox:
    """bare_sandbox

    Gives the harness's own tests a simulated computer without the tool.

    Args:
        tmp_path (Path): The test's temporary folder.

    Returns:
        Sandbox: The sandbox.
    """
    return Sandbox(tmp_path, with_tool=False)


@pytest.fixture(scope="session")
def default_install(tmp_path_factory: pytest.TempPathFactory) -> Installed:
    """default_install

    Installs once without a configuration. Tests only read the result.

    Args:
        tmp_path_factory (pytest.TempPathFactory): Makes the temporary folder.

    Returns:
        Installed: The install.
    """
    sandbox = Sandbox(tmp_path_factory.mktemp("default"))
    return Installed(sandbox, sandbox.install(), sandbox.tasks())


@pytest.fixture(scope="session")
def rules_install(tmp_path_factory: pytest.TempPathFactory) -> Installed:
    """rules_install

    Installs once with every kind of event rule and the rest at its default. Tests only read the
    result.

    Args:
        tmp_path_factory (pytest.TempPathFactory): Makes the temporary folder.

    Returns:
        Installed: The install.
    """
    sandbox = Sandbox(tmp_path_factory.mktemp("rules"))
    run = sandbox.install({"event_rule": list(RULES.values())})
    return Installed(sandbox, run, sandbox.tasks())
