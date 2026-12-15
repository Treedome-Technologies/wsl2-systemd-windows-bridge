"""Checks the command line, the exit statuses and the log."""

import re

import pytest
from conftest import Installed
from harness import REASON, STATUS, Run, Sandbox, only

################################################################################
# Functions
################################################################################


def ran_lines(done: Run) -> list[str]:
    """ran_lines

    Collects the log lines about commands that succeeded.

    Args:
        done (Run): A run of the tool.

    Returns:
        list[str]: The text after "Ran " on each line.
    """
    return re.findall(r"\bRan (.+)", done.err)


################################################################################
# Tests
################################################################################


def test_no_action(sandbox: Sandbox) -> None:
    """test_no_action

    Without an action the tool prints its usage with both actions, does nothing and exits with 1
    (REQ-102, REQ-103, REQ-104).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    before = sandbox.snapshot()
    done = sandbox.run()
    text = (done.out + done.err).lower()
    assert done.status == 1
    assert "usage" in text
    assert re.search(r"\binstall\b", text)
    assert re.search(r"\buninstall\b", text)
    assert done.calls == []
    assert sandbox.snapshot() == before


@pytest.mark.parametrize(
    "arguments",
    [["status"], ["Install"], ["remove"], ["inst"], [""], ["install", "uninstall"], ["update"]],
)
def test_no_other_action(sandbox: Sandbox, arguments: list[str]) -> None:
    """test_no_other_action

    Anything but exactly `install` or `uninstall` is refused and does nothing (REQ-102).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        arguments (list[str]): The command line.
    """
    before = sandbox.snapshot()
    done = sandbox.run(*arguments)
    assert done.status != 0
    assert done.calls == []
    assert sandbox.snapshot() == before


def test_log_of_successful_commands(sandbox: Sandbox) -> None:
    """test_log_of_successful_commands

    Each command that succeeds is logged on standard error, the PowerShell runs included (REQ-088).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    for done in (sandbox.install(only("startup", "lock")), sandbox.uninstall()):
        lines = ran_lines(done)
        for call in done.calls:
            if call.program in ("systemctl", "loginctl"):
                command = " ".join([call.program, *call.arguments])
                assert any(command in line for line in lines), command
        runs = [call for call in done.calls if call.program == "powershell"]
        others = [line for line in lines if not re.search(r"systemctl|loginctl|wslpath", line)]
        assert len(others) == len(runs)


def test_powershell_runs_are_described(sandbox: Sandbox) -> None:
    """test_powershell_runs_are_described

    The log says what a PowerShell run does and shows none of its script, whether it succeeds or
    fails (REQ-090).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    install, uninstall = sandbox.install(only("startup")), sandbox.uninstall()
    assert any(re.search(r"creat|regist", line, re.IGNORECASE) for line in ran_lines(install))
    assert any(re.search(r"remov|delet", line, re.IGNORECASE) for line in ran_lines(uninstall))
    sandbox.fault("create")
    failed = sandbox.install(status=1)
    for done in (install, uninstall, failed):
        assert not re.search(r"ErrorActionPreference|ScheduledTask|FromBase64|<Task", done.err)
        assert "-NoProfile" not in done.err


@pytest.mark.parametrize("step", ["link windows-lock.target", "enable-linger", "identity"])
def test_log_of_failed_command(sandbox: Sandbox, step: str) -> None:
    """test_log_of_failed_command

    A command that fails is logged with its exit status and error output, and not as having
    succeeded (REQ-089).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        step (str): The call that fails.
    """
    sandbox.configure(only("lock"))
    sandbox.fault(step)
    done = sandbox.install(status=1)
    assert REASON in done.err
    assert re.search(rf"\b{STATUS}\b", done.err)
    assert not [line for line in ran_lines(done) if step.split()[0] in line.split()]


def test_log_goes_to_standard_error(default_install: Installed) -> None:
    """test_log_goes_to_standard_error

    Standard output carries none of the log (REQ-088).

    Args:
        default_install (Installed): The default install.
    """
    assert ran_lines(default_install.run)
    assert "Ran " not in default_install.run.out
