"""Checks how the tool runs PowerShell: scripts, elevation, text and errors."""

import re

import pytest
from conftest import Installed
from harness import FOLDER, REASON, SID, Call, Config, Sandbox, only, rule, rule_target

################################################################################
# Globals
################################################################################

WINDOWS_LIMIT = 32767
STOP_AT_ERRORS = re.compile(r"\$ErrorActionPreference\s*=\s*['\"]Stop['\"]", re.IGNORECASE)
WORK = re.compile(
    r"GetCurrent\(\)|GetTask\(|Register-ScheduledTask|RunAs|DeleteFolder\(", re.IGNORECASE
)
DELETION = re.compile(r"Remove-Item|\[(System\.)?IO\.File\]::Delete", re.IGNORECASE)


################################################################################
# Functions
################################################################################


def powershell_calls(sandbox: Sandbox, config: Config) -> list[Call]:
    """powershell_calls

    Installs and uninstalls, and collects the PowerShell runs.

    Args:
        sandbox (Sandbox): A fresh sandbox.
        config (Config): The configuration.

    Returns:
        list[Call]: The identity, probe, create and remove runs.
    """
    calls = sandbox.install(config).calls + sandbox.uninstall().calls
    return [call for call in calls if call.program == "powershell"]


################################################################################
# Tests
################################################################################


@pytest.mark.parametrize(
    ("config", "elevated"),
    [
        ({}, True),
        ({"triggers": {"startup": False}, "tasks": {"update": False}}, False),
        (only("lock", "logon", event_rule=[rule()]), False),
        (only("startup"), True),
        (only(keepalive=True), False),
        (only("startup", keepalive=True), True),
        (only(keepalive=True, update=True), True),
    ],
)
def test_elevation(sandbox: Sandbox, config: Config, elevated: bool) -> None:
    """test_elevation

    Creating and removing the tasks each ask for elevation once, and only when a task needs an
    administrator; reading never does (REQ-079, REQ-080).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        config (Config): The configuration.
        elevated (bool): Whether elevation is needed.
    """
    calls = powershell_calls(sandbox, config)
    assert [(call.label, call.elevated) for call in calls] == [
        ("identity", False),
        ("probe", False),
        ("create", elevated),
        ("remove", elevated),
    ]
    for call in calls:
        assert call.stdin.count("-Verb RunAs") == int(call.elevated)
        assert "RunAs" not in call.script or not call.elevated


def test_failed_install_asks_at_most_once_each(sandbox: Sandbox) -> None:
    """test_failed_install_asks_at_most_once_each

    A failed install doesn't repeat the elevated runs (REQ-080).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(only("startup"))
    sandbox.fault("create")
    sandbox.fault("remove")
    labels = sandbox.install(status=1).labels
    assert labels.count("create") == 1
    assert labels.count("remove") <= 1


def test_scripts_stop_at_the_first_error(sandbox: Sandbox) -> None:
    """test_scripts_stop_at_the_first_error

    Every script, and the real script inside an elevated one, turns errors into failures before it
    does anything, and ends with `exit 0` (REQ-093, REQ-094).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    calls = powershell_calls(sandbox, only("startup"))
    assert len(calls) == 4
    for call in calls:
        for script in {call.stdin, call.script}:
            stop, work = STOP_AT_ERRORS.search(script), WORK.search(script)
            assert stop is not None, script
            assert work is not None, script
            assert stop.start() < work.start(), script
            assert script.split()[-2:] == ["exit", "0"], script


def test_exit_status_decides(sandbox: Sandbox) -> None:
    """test_exit_status_decides

    A run that prints errors but exits with 0 succeeded, and a silent one that exits otherwise
    failed (REQ-094).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(only("lock"))
    before = sandbox.snapshot()
    sandbox.fault("create", "fail-after", "")
    sandbox.install(status=1)
    assert sandbox.snapshot() == before


@pytest.mark.parametrize("step", ["create", "remove"])
def test_elevated_error_is_reported(sandbox: Sandbox, step: str) -> None:
    """test_elevated_error_is_reported

    The error text of an elevated run reaches the owner, non-ASCII letters included (REQ-071,
    REQ-090, REQ-095, REQ-097).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        step (str): The elevated run that fails.
    """
    sandbox.configure(only("startup"))
    if step == "remove":
        sandbox.install()
    sandbox.fault(step)
    done = sandbox.run("install" if step == "create" else "uninstall")
    assert done.status == 1
    assert done.call(step).elevated
    assert REASON in done.err


def test_elevated_run_cleans_up(sandbox: Sandbox) -> None:
    """test_elevated_run_cleans_up

    An elevated run deletes the script file it wrote once the elevated process ends (REQ-084).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    for call in powershell_calls(sandbox, only("startup")):
        if call.elevated:
            assert DELETION.search(call.stdin, call.stdin.index("-Verb RunAs")), call.label


def test_long_scripts(sandbox: Sandbox) -> None:
    """test_long_scripts

    Scripts far beyond Windows' command-line limit arrive whole, on standard input, with the same
    short command line every time (REQ-013, REQ-096).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    rules = [
        rule(f"rule-{number}", query=f"*[System[EventID={number}]]" + " " * 8000)
        for number in range(10)
    ]
    before = sandbox.snapshot()
    calls = powershell_calls(sandbox, only(event_rule=rules))
    create = next(call for call in calls if call.label == "create")
    assert len(create.script) > 2 * WINDOWS_LIMIT
    assert create.script.count("Register-ScheduledTask") == 10
    commands = {tuple(call.arguments) for call in calls}
    assert len(commands) == 1
    command = commands.pop()
    assert len(" ".join(command)) < WINDOWS_LIMIT
    sandbox.config.unlink()
    assert sandbox.snapshot() == before


def test_non_ascii_text(sandbox: Sandbox) -> None:
    """test_non_ascii_text

    Non-ASCII text goes to PowerShell and comes back unchanged, and both sides are told to use
    UTF-8 (REQ-097).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    name = "BEISPIEL\\jürgen-日本-🎸"
    sandbox.state |= {"identity": [name, SID]}
    folder = "\\Größe 日本\\"
    query = "*[EventData[Data='naïve “Ω” 🎸']]"
    rules = [rule(query=query)]
    sandbox.install(only("lock", folder=folder, event_rule=rules))
    (task,) = [t for t in sandbox.tasks(folder).values() if t.target == rule_target("example")]
    assert task.triggers[0].subscription.query == query
    assert task.principal("UserId") in (name, SID)
    for call in sandbox.uninstall().calls:
        if call.program == "powershell":
            assert folder in call.script
            assert re.search(r"utf-?8", call.arguments[-1], re.IGNORECASE)


def test_powershell_is_found_through_wslpath(default_install: Installed) -> None:
    """test_powershell_is_found_through_wslpath

    PowerShell is run from where `wslpath` says it is, whatever the drive mount root (REQ-101). The
    stand-in for a PowerShell on `PATH` refuses to run, and the one `wslpath` names answers.

    Args:
        default_install (Installed): The default install.
    """
    labels = default_install.run.labels
    assert labels.index("wslpath") < labels.index("identity")


def test_folder_reaches_every_script(sandbox: Sandbox) -> None:
    """test_folder_reaches_every_script

    The probe, create and remove scripts all work on the one task folder (REQ-052, REQ-061).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    for call in powershell_calls(sandbox, only("startup")):
        if call.label != "identity":
            assert FOLDER.strip("\\") in call.script
