"""Checks what install does, in which order, and that a failed install leaves nothing behind."""

import os
import re

import pytest
from conftest import RULES, Installed
from harness import (
    DISTRO,
    FOLDER,
    KEEPALIVE,
    REASON,
    SID,
    TRIGGERS,
    UPDATE,
    USER,
    Sandbox,
    install_labels,
    only,
    rule,
    rule_target,
    trigger_target,
)

################################################################################
# Globals
################################################################################

SMALL = only("startup", event_rule=[rule("one")])
SMALL_LINKS = install_labels(["startup"], ["one"])
STEPS = [*SMALL_LINKS, "enable-linger", "create"]
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")


################################################################################
# Tests
################################################################################


def test_success(default_install: Installed) -> None:
    """test_success

    A complete install exits with success and leaves a record (REQ-056, REQ-106).

    Args:
        default_install (Installed): The default install.
    """
    assert default_install.run.status == 0
    assert default_install.sandbox.record.is_file()


def test_links(rules_install: Installed) -> None:
    """test_links

    Each enabled target is linked once, from the tool folder itself (REQ-049).

    Args:
        rules_install (Installed): An install with event rules.
    """
    sandbox = rules_install.sandbox
    units = {trigger_target(t): str(sandbox.tool / "units" / trigger_target(t)) for t in TRIGGERS}
    generated = {rule_target(name): str(sandbox.generated / rule_target(name)) for name in RULES}
    assert sandbox.links() == units | generated
    links = [label for label in rules_install.run.labels if label.startswith("link ")]
    assert sorted(links) == sorted(install_labels(TRIGGERS, RULES))


def test_order(rules_install: Installed) -> None:
    """test_order

    Built-in targets come first, then generated ones, then linger, and the tasks last (REQ-054).

    Args:
        rules_install (Installed): An install with event rules.
    """
    changes = rules_install.run.changes
    built_in, generated = len(TRIGGERS), len(RULES)
    assert set(changes[:built_in]) == set(install_labels(TRIGGERS))
    assert set(changes[built_in : built_in + generated]) == set(install_labels([], RULES))
    assert changes[built_in + generated :] == ["enable-linger", "create"]
    assert rules_install.run.labels[-1] == "create"


def test_reads_come_before_changes(rules_install: Installed) -> None:
    """test_reads_come_before_changes

    The user is read and the task folder probed once each, before any change (REQ-047, REQ-048).

    Args:
        rules_install (Installed): An install with event rules.
    """
    labels = rules_install.run.labels
    first_change = labels.index(rules_install.run.changes[0])
    assert [x for x in labels[:first_change] if x in ("identity", "probe")] == ["identity", "probe"]
    assert labels.count("identity") == labels.count("probe") == 1


@pytest.mark.parametrize("linger", [False, True])
def test_linger(sandbox: Sandbox, linger: bool) -> None:
    """test_linger

    Install turns linger on only when it is off (REQ-050).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        linger (bool): Whether linger is already on.
    """
    sandbox.state |= {"linger": linger}
    done = sandbox.install(only("lock"))
    assert ("enable-linger" in done.labels) is not linger
    assert sandbox.state["linger"] is True


def test_nothing_enabled(sandbox: Sandbox) -> None:
    """test_nothing_enabled

    With nothing enabled, install calls no Windows program, leaves linger alone and succeeds, and
    so does uninstall (REQ-051, REQ-055, REQ-106).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(only())
    before = sandbox.snapshot()
    done = sandbox.install()
    assert done.changes == []
    assert "powershell" not in {call.program for call in done.calls}
    sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_only_keepalive(sandbox: Sandbox) -> None:
    """test_only_keepalive

    The keep-alive task alone is enough to call Windows and to need linger (REQ-050, REQ-055).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    done = sandbox.install(only(keepalive=True))
    assert done.changes == ["enable-linger", "create"]
    assert list(sandbox.tasks()) == [KEEPALIVE]


def test_only_event_rules(sandbox: Sandbox) -> None:
    """test_only_event_rules

    An event rule alone is enough to call Windows and to need linger (REQ-050, REQ-055).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    done = sandbox.install(only(event_rule=[rule()]))
    assert done.changes == [*install_labels([], ["example"]), "enable-linger", "create"]


def test_refuses_a_second_install(sandbox: Sandbox) -> None:
    """test_refuses_a_second_install

    With an install record present, install changes nothing and fails (REQ-044, REQ-058).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install(only("lock"))
    before = sandbox.snapshot()
    done = sandbox.install(status=1)
    assert done.changes == []
    assert "uninstall" in done.err
    assert sandbox.snapshot() == before


def test_refuses_with_an_unreadable_record(sandbox: Sandbox) -> None:
    """test_refuses_with_an_unreadable_record

    A record counts even when it can't be read (REQ-044).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.record.write_bytes(b"\xff not a record")
    before = sandbox.snapshot()
    assert sandbox.install(status=1).changes == []
    assert sandbox.snapshot() == before


def test_refuses_each_existing_task(sandbox: Sandbox, rules_install: Installed) -> None:
    """test_refuses_each_existing_task

    Install refuses when any one task it would create exists, names it, and leaves it as it was
    (REQ-048, REQ-058).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        rules_install (Installed): An install with the same tasks.
    """
    sandbox.configure({"event_rule": list(RULES.values())})
    clean = sandbox.state
    for name in rules_install.tasks:
        sandbox.state = clean | {"folders": clean["folders"] | {FOLDER: {name: "<Task/>"}}}
        before = sandbox.snapshot()
        done = sandbox.install(status=1)
        assert done.changes == []
        assert name in done.err
        assert sandbox.snapshot() == before


def test_names_the_first_existing_task(sandbox: Sandbox) -> None:
    """test_names_the_first_existing_task

    With several tasks in the way, the error names the first one found (REQ-048).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    taken = {UPDATE: "<Task/>", KEEPALIVE: "<Task/>"}
    sandbox.state |= {"folders": {"\\": {}, FOLDER: taken}}
    done = sandbox.install(status=1)
    first = done.call("probe").out.splitlines()[0].removeprefix("exists:")
    assert first in done.err


def test_other_tasks_are_no_obstacle(sandbox: Sandbox) -> None:
    """test_other_tasks_are_no_obstacle

    Unrelated tasks in the folder, and tasks of the same name elsewhere, stay and don't stop
    install (REQ-048).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    folders = {"\\": {"On Lock": "<Task/>"}, FOLDER: {"Other": "<Task/>"}}
    sandbox.state |= {"folders": folders}
    sandbox.install(only("lock"))
    after = sandbox.state["folders"]
    assert after["\\"] == folders["\\"]
    assert set(after[FOLDER]) == {"Other", "On Lock"}
    assert after[FOLDER]["Other"] == "<Task/>"


def test_tasks_are_never_replaced(default_install: Installed) -> None:
    """test_tasks_are_never_replaced

    The create script doesn't ask Windows to overwrite a task that appears after the probe
    (REQ-048).

    Args:
        default_install (Installed): The default install.
    """
    assert "-force" not in default_install.run.call("create").script.lower()


def test_task_created_after_the_probe(sandbox: Sandbox) -> None:
    """test_task_created_after_the_probe

    When the create run finds a task in its way, the install fails and is undone (REQ-057,
    REQ-058).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault("create", "partial", "Cannot create a task: it already exists.")
    assert "already exists" in sandbox.install(status=1).err
    assert sandbox.snapshot() == before


def test_hidden_task_survives_the_undo(sandbox: Sandbox) -> None:
    """test_hidden_task_survives_the_undo

    When a task of another account's is in the way and the probe can't see it, install fails and its
    undo leaves that task alone (REQ-048, REQ-057, REQ-062).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    other = "<Task><RegistrationInfo><Source>other</Source></RegistrationInfo></Task>"
    name = "On Event one"
    sandbox.state |= {"hidden": [name], "folders": {"\\": {}, FOLDER: {name: other}}}
    before = sandbox.snapshot()
    error = sandbox.install(status=1).err
    assert "already exists" in error
    assert re.search(rf"WARNING.*{name}", error)
    assert sandbox.snapshot() == before


def test_steps_are_recorded_first(rules_install: Installed) -> None:
    """test_steps_are_recorded_first

    When a change is made, the install record already names it (REQ-056).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for call in rules_install.run.calls:
        if call.label.startswith("link "):
            assert call.record is not None, call.label
            assert call.label.removeprefix("link ") in call.record
        if call.label == "enable-linger":
            assert call.record is not None
            assert "linger" in call.record.lower()
    created = rules_install.run.call("create").record
    assert created is not None
    for name in [FOLDER.strip("\\"), *rules_install.tasks]:
        assert name in created


def test_nothing_is_recorded_before_the_probe(rules_install: Installed) -> None:
    """test_nothing_is_recorded_before_the_probe

    No change is under way while install still may refuse (REQ-045, REQ-048).

    Args:
        rules_install (Installed): An install with event rules.
    """
    assert rules_install.run.call("probe").generated == []


@pytest.mark.parametrize("mode", ["fail", "fail-after"])
@pytest.mark.parametrize("step", STEPS)
def test_failed_step_is_undone(sandbox: Sandbox, step: str, mode: str) -> None:
    """test_failed_step_is_undone

    When a step fails, with or without having had its effect, everything is as before, the error is
    shown and install exits with 1 (REQ-057, REQ-058, REQ-090).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        step (str): The call that fails.
        mode (str): Whether it fails before or after doing its work.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault(step, mode)
    done = sandbox.install(status=1)
    assert REASON in done.err
    assert sandbox.snapshot() == before


@pytest.mark.parametrize("step", ["wslpath", "identity", "probe"])
def test_failed_read_changes_nothing(sandbox: Sandbox, step: str) -> None:
    """test_failed_read_changes_nothing

    When install can't read what it needs from Windows, it changes nothing and fails (REQ-047,
    REQ-048, REQ-058).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        step (str): The call that fails.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault(step)
    done = sandbox.install(status=1)
    assert REASON in done.err
    assert done.changes == []
    assert sandbox.snapshot() == before


def test_failed_linger_read(sandbox: Sandbox) -> None:
    """test_failed_linger_read

    When linger can't be read, install either fails and is undone, or turns linger on and completes
    (REQ-050, REQ-057).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault("show-user")
    done = sandbox.run("install")
    assert REASON in done.err
    if done.status == 0:
        assert sandbox.state["linger"] is True
        sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_missing_powershell(sandbox: Sandbox) -> None:
    """test_missing_powershell

    When Windows PowerShell can't be started, install fails cleanly (REQ-058, REQ-099).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.powershell.unlink()
    assert sandbox.install(status=1).err
    assert sandbox.snapshot() == before


@NOT_ROOT
def test_generated_target_cannot_be_written(sandbox: Sandbox) -> None:
    """test_generated_target_cannot_be_written

    A generated target that can't be written fails the install and undoes it (REQ-014, REQ-057,
    REQ-058).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    sandbox.generated.mkdir()
    (sandbox.generated / "kept").touch()
    before = sandbox.snapshot()
    sandbox.generated.chmod(0o555)
    try:
        sandbox.install(status=1)
        assert sandbox.snapshot() == before
    finally:
        sandbox.generated.chmod(0o755)


@NOT_ROOT
def test_record_cannot_be_written(sandbox: Sandbox) -> None:
    """test_record_cannot_be_written

    Without a place for the install record, install changes nothing and fails (REQ-056, REQ-058).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.tool.chmod(0o555)
    try:
        assert "create" not in sandbox.install(status=1).labels
        assert sandbox.snapshot() == before
    finally:
        sandbox.tool.chmod(0o755)


@pytest.mark.parametrize("undo", ["remove", "disable-linger", "disable windows-startup.target"])
def test_failed_undo_can_be_finished_later(sandbox: Sandbox, undo: str) -> None:
    """test_failed_undo_can_be_finished_later

    When undoing a failed install fails too, the rest is undone and a later uninstall finishes it
    (REQ-057, REQ-058, REQ-070, REQ-073).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        undo (str): The undo call that fails.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault("create", "partial")
    sandbox.fault(undo)
    sandbox.install(status=1)
    assert sandbox.record.is_file()
    assert set(sandbox.links()) <= {trigger_target("startup")}
    sandbox.clear_faults()
    sandbox.uninstall()
    assert sandbox.snapshot() == before


@pytest.mark.parametrize("mode", ["kill", "kill-after", "interrupt"])
@pytest.mark.parametrize("step", STEPS)
def test_interrupted_install_can_be_undone(sandbox: Sandbox, step: str, mode: str) -> None:
    """test_interrupted_install_can_be_undone

    After an install that is killed or stopped with Ctrl+C at any step, uninstall puts everything
    back (REQ-056, REQ-072, REQ-098).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        step (str): The call during which install stops.
        mode (str): How and when it is stopped.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault(step, mode)
    sandbox.execute([str(sandbox.tool / "setup-bridge"), "install"])
    sandbox.clear_faults()
    sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_install_killed_between_two_tasks(sandbox: Sandbox) -> None:
    """test_install_killed_between_two_tasks

    Uninstall also removes the tasks of a create run that only got halfway (REQ-061, REQ-098).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.fault("create", "kill-partial")
    done = sandbox.execute([str(sandbox.tool / "setup-bridge"), "install"])
    assert done.status < 0
    assert len(sandbox.tasks()) == 1
    sandbox.clear_faults()
    sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_user_stays_out_of_local_files(rules_install: Installed) -> None:
    """test_user_stays_out_of_local_files

    No file in the tool folder, the home or the temporary folder holds the Windows user's name or
    SID (REQ-087).

    Args:
        rules_install (Installed): An install with event rules.
    """
    sandbox = rules_install.sandbox
    secrets = [SID, USER, USER.replace("\\", "\\\\")]
    for folder in (sandbox.tool, sandbox.home, sandbox.base / "temp"):
        for path in folder.rglob("*"):
            if path.is_file():
                content = path.read_bytes()
                assert not [secret for secret in secrets if secret.encode() in content], path


def test_tool_folder_with_unusual_name(tmp_path_factory: pytest.TempPathFactory) -> None:
    """test_tool_folder_with_unusual_name

    The tool works from a folder with spaces and non-ASCII letters in its name (REQ-049, REQ-097).

    Args:
        tmp_path_factory (pytest.TempPathFactory): Makes the temporary folder.
    """
    sandbox = Sandbox(tmp_path_factory.mktemp("named"), folder="my tööl folder")
    before = sandbox.snapshot()
    sandbox.install()
    target = trigger_target("lock")
    assert sandbox.links()[target] == str(sandbox.tool / "units" / target)
    assert DISTRO in sandbox.tasks()["On Lock"].xml
    sandbox.uninstall()
    assert sandbox.snapshot() == before
