"""Checks that uninstall reverses what install recorded, and nothing else."""

import os
import re

import pytest
from conftest import RULES
from harness import (
    FOLDER,
    REASON,
    TRIGGERS,
    Sandbox,
    only,
    rule,
    rule_target,
    trigger_target,
)

################################################################################
# Globals
################################################################################

SMALL = only("startup", event_rule=[rule("one")])
TARGETS = [trigger_target("startup"), rule_target("one")]
UNDO_STEPS = ["wslpath", "remove", "disable-linger", *(f"disable {name}" for name in TARGETS)]
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")


################################################################################
# Functions
################################################################################


def lose(sandbox: Sandbox, work: str) -> None:
    """lose

    Undoes part of an install behind the tool's back.

    Args:
        sandbox (Sandbox): A sandbox with `SMALL` installed.
        work (str): What to undo.
    """
    state = sandbox.state
    if work in ("tasks", "everything"):
        state["folders"][FOLDER] = {}
    if work in ("folder", "everything"):
        del state["folders"][FOLDER]
    if work in ("linger", "everything"):
        state["linger"] = False
    if work in ("links", "everything"):
        for path in sandbox.units.iterdir():
            path.unlink()
    if work in ("generated files", "everything"):
        for path in sandbox.generated.iterdir():
            path.unlink()
    if work in ("generated folder", "everything"):
        for path in sandbox.generated.iterdir():
            path.unlink()
        sandbox.generated.rmdir()
    sandbox.state = state


################################################################################
# Tests
################################################################################


def test_reverses_everything(sandbox: Sandbox) -> None:
    """test_reverses_everything

    After install and uninstall, linked targets, linger, tasks, folder, generated files and record
    are as before, and the exit status is 0 (REQ-059, REQ-061, REQ-063, REQ-064, REQ-067, REQ-068,
    REQ-069, REQ-072, REQ-107).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure({"event_rule": list(RULES.values())})
    before = sandbox.snapshot()
    sandbox.install()
    sandbox.uninstall()
    assert sandbox.snapshot() == before
    assert not sandbox.generated.exists()


def test_holds_are_ended(sandbox: Sandbox) -> None:
    """test_holds_are_ended

    Uninstall ends the running holds after removing the tasks that could start them again
    (REQ-060).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install()
    sandbox.state |= {"holds": 2}
    changes = sandbox.uninstall().changes
    assert changes[:2] == ["remove", "pkill"]
    assert sandbox.state["holds"] == 0


def test_no_hold_to_end(sandbox: Sandbox) -> None:
    """test_no_hold_to_end

    Without a running hold, uninstall succeeds and the log says that there was nothing to undo
    (REQ-060, REQ-071, REQ-090).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install()
    assert re.search(r"WARNING.*nothing left to undo.*pkill", sandbox.uninstall().err)


def test_holds_that_cannot_be_ended(sandbox: Sandbox) -> None:
    """test_holds_that_cannot_be_ended

    When ending the holds fails, uninstall says so and the next one tries again (REQ-060, REQ-071,
    REQ-073).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    before = sandbox.snapshot()
    sandbox.install()
    sandbox.state |= {"holds": 1}
    sandbox.fault("pkill")
    assert REASON in sandbox.uninstall(status=1).err
    sandbox.clear_faults()
    assert sandbox.uninstall().changes == ["remove", "pkill"]
    assert sandbox.snapshot() == before


def test_holds_outlast_a_declined_removal(sandbox: Sandbox) -> None:
    """test_holds_outlast_a_declined_removal

    While the tasks are still there, their holds keep running (REQ-060, REQ-073).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install()
    sandbox.state |= {"holds": 2}
    sandbox.fault("remove")
    assert "pkill" not in sandbox.uninstall(status=1).labels
    assert sandbox.state["holds"] == 2


def test_order(sandbox: Sandbox) -> None:
    """test_order

    Uninstall undoes the newest step first: tasks, linger, then the targets in reverse, each stopped
    before it is unlinked, with the generated files deleted last (REQ-059, REQ-066, REQ-067).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    config = only("startup", "lock", event_rule=[rule("one"), rule("two")])
    installed = sandbox.install(config)
    links = [label for label in installed.changes if label.startswith("link ")]
    targets = [label.removeprefix("link ") for label in links]
    sandbox.state |= {"active": targets}
    done = sandbox.uninstall()
    assert done.changes[:2] == ["remove", "disable-linger"]
    unlinked = [label for label in done.changes if label.startswith("disable ")]
    assert unlinked == [label.replace("link", "disable", 1) for label in reversed(links)]
    for name in targets:
        assert done.changes.index(f"stop {name}") < done.changes.index(f"disable {name}")
    assert done.call(unlinked[-1]).generated == sorted([rule_target("one"), rule_target("two")])
    assert sandbox.state["active"] == []


@pytest.mark.parametrize(
    "later", [only("idle", folder="\\Other\\"), "", "not valid", '[tasks]\nsurprise = "x"\n', None]
)
def test_ignores_the_configuration(sandbox: Sandbox, later: dict[str, object] | str | None) -> None:
    """test_ignores_the_configuration

    Uninstall goes by the record, whether the configuration has since changed, become invalid or
    disappeared (REQ-059).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        later (dict[str, object] | str | None): The configuration at uninstall, or None for none.
    """
    before = sandbox.snapshot()
    sandbox.install(SMALL)
    if later is None:
        sandbox.config.unlink()
    else:
        sandbox.configure(later)
    sandbox.uninstall()
    sandbox.config.unlink(missing_ok=True)
    assert sandbox.snapshot() == before


def test_works_outside_the_installing_distro_environment(sandbox: Sandbox) -> None:
    """test_works_outside_the_installing_distro_environment

    Uninstall doesn't depend on the distro's name being known (REQ-059).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    before = sandbox.snapshot()
    sandbox.install()
    assert sandbox.run("uninstall", WSL_DISTRO_NAME=None).status == 0
    assert sandbox.snapshot() == before


@pytest.mark.parametrize("content", ["nothing", "a task", "a folder"])
def test_existing_task_folder_stays(sandbox: Sandbox, content: str) -> None:
    """test_existing_task_folder_stays

    A task folder that was there before install stays, even when empty (REQ-053, REQ-063).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        content (str): What the folder holds.
    """
    folders: dict[str, dict[str, str]] = {"\\": {}, FOLDER: {}}
    if content == "a task":
        folders[FOLDER]["Other"] = "<Task/>"
    if content == "a folder":
        folders[f"{FOLDER}Inner\\"] = {}
    sandbox.state |= {"folders": folders}
    sandbox.install(only("lock"))
    done = sandbox.uninstall()
    assert "DeleteFolder(" not in done.call("remove").script
    assert sandbox.state["folders"] == folders


@pytest.mark.parametrize("added", [f"{FOLDER}", f"{FOLDER}Inner\\"])
def test_created_folder_in_use_stays(sandbox: Sandbox, added: str) -> None:
    """test_created_folder_in_use_stays

    A task folder install created stays when the owner has since put a task or a folder in it, and
    uninstall still succeeds (REQ-063, REQ-072, REQ-107).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        added (str): The folder that holds the owner's task.
    """
    sandbox.install(only("lock"))
    state = sandbox.state
    state["folders"].setdefault(added, {})["Other"] = "<Task/>"
    sandbox.state = state
    done = sandbox.uninstall()
    assert "DeleteFolder(" in done.call("remove").script
    after = sandbox.state["folders"]
    assert FOLDER in after
    assert after[added] == {"Other": "<Task/>"}
    assert "On Lock" not in after[FOLDER]
    assert not sandbox.record.exists()


def test_task_of_another_install_stays(sandbox: Sandbox) -> None:
    """test_task_of_another_install_stays

    A task that has a recorded name but came from elsewhere stays, with a warning, and uninstall
    still succeeds (REQ-072, REQ-062, REQ-107).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install()
    state = sandbox.state
    other = re.sub(
        r"<Source>.*?</Source>", "<Source>other</Source>", state["folders"][FOLDER]["On Lock"]
    )
    state["folders"][FOLDER]["On Lock"] = other
    sandbox.state = state
    assert re.search(r"WARNING.*On Lock", sandbox.uninstall().err)
    assert sandbox.state["folders"][FOLDER] == {"On Lock": other}
    assert not sandbox.record.exists()


def test_root_folder_is_never_removed(sandbox: Sandbox) -> None:
    """test_root_folder_is_never_removed

    Tasks in the root folder are removed one by one, next to everyone else's (REQ-030, REQ-063).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    before = sandbox.state
    sandbox.install(only("lock", folder="\\"))
    assert "DeleteFolder(" not in sandbox.uninstall().call("remove").script
    assert sandbox.state == before


def test_linger_that_was_on_stays(sandbox: Sandbox) -> None:
    """test_linger_that_was_on_stays

    Uninstall leaves linger on when install found it on (REQ-064).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.state |= {"linger": True}
    sandbox.install(only("lock"))
    assert "disable-linger" not in sandbox.uninstall().labels
    assert sandbox.state["linger"] is True


@pytest.mark.parametrize("step", UNDO_STEPS)
def test_failed_step_is_kept_and_the_rest_undone(sandbox: Sandbox, step: str) -> None:
    """test_failed_step_is_kept_and_the_rest_undone

    When one step fails, uninstall reports it, finishes the others and exits with 1; the next
    uninstall does only what is left (REQ-070, REQ-071, REQ-073, REQ-090, REQ-107, REQ-108).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        step (str): The call that fails.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.install()
    tasks = sandbox.tasks()
    sandbox.fault(step)
    done = sandbox.uninstall(status=1)
    assert REASON in done.err
    assert sandbox.record.is_file()
    failed_tasks = step in ("wslpath", "remove")
    assert sandbox.tasks() == (tasks if failed_tasks else {})
    assert sandbox.state["linger"] is (step == "disable-linger")
    assert set(sandbox.links()) == {name for name in TARGETS if step == f"disable {name}"}
    sandbox.clear_faults()
    again = sandbox.uninstall()
    expected = "remove" if failed_tasks else step
    assert [label for label in again.changes if not label.startswith("stop ")] == [expected]
    assert sandbox.snapshot() == before


@pytest.mark.parametrize("name", TARGETS)
def test_failed_stop(sandbox: Sandbox, name: str) -> None:
    """test_failed_stop

    A target that can't be stopped is reported and doesn't keep the other steps from being undone;
    the exit status and the record agree on whether anything is left (REQ-066, REQ-070, REQ-071,
    REQ-072, REQ-073).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        name (str): The target.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.install()
    sandbox.fault(f"stop {name}")
    done = sandbox.run("uninstall")
    assert REASON in done.err
    assert name in done.err
    assert set(sandbox.links()) <= {name}
    assert sandbox.tasks() == {}
    assert sandbox.state["linger"] is False
    assert done.status == int(sandbox.record.exists())
    if done.status == 1:
        sandbox.clear_faults()
        sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_every_step_fails(sandbox: Sandbox) -> None:
    """test_every_step_fails

    With every step failing, each is still tried and reported, and nothing is forgotten (REQ-070,
    REQ-071, REQ-073, REQ-108).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.install()
    steps = [step for step in UNDO_STEPS if step != "wslpath"]
    for step in steps:
        sandbox.fault(step, text=f"reason for {step}.")
    done = sandbox.uninstall(status=1)
    assert [label for label in done.changes if not label.startswith("stop ")] != []
    for step in steps:
        assert f"reason for {step}." in done.err
    sandbox.clear_faults()
    sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_command_for_linger(sandbox: Sandbox) -> None:
    """test_command_for_linger

    When linger can't be turned off, the owner is told the command that does it (REQ-065).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install(only("lock"))
    sandbox.fault("disable-linger")
    assert "loginctl disable-linger example" in sandbox.uninstall(status=1).err


def test_missing_powershell(sandbox: Sandbox) -> None:
    """test_missing_powershell

    When Windows PowerShell can't be started, the tasks stay recorded and the rest is undone
    (REQ-070, REQ-073, REQ-108).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.install()
    wrapper = sandbox.powershell.rename(sandbox.powershell.with_name("away"))
    sandbox.uninstall(status=1)
    assert sandbox.links() == {}
    assert sandbox.state["linger"] is False
    wrapper.rename(sandbox.powershell)
    assert sandbox.uninstall().changes == ["remove"]
    assert sandbox.snapshot() == before


@NOT_ROOT
def test_generated_target_cannot_be_deleted(sandbox: Sandbox) -> None:
    """test_generated_target_cannot_be_deleted

    A generated file that can't be deleted stays recorded, and the next uninstall deletes it
    (REQ-068, REQ-070, REQ-071, REQ-073, REQ-108).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.install()
    sandbox.generated.chmod(0o555)
    try:
        done = sandbox.uninstall(status=1)
    finally:
        sandbox.generated.chmod(0o755)
    assert rule_target("one") in done.err
    assert sandbox.links() == {}
    assert sandbox.tasks() == {}
    sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_generated_folder_in_use_stays(sandbox: Sandbox) -> None:
    """test_generated_folder_in_use_stays

    The folder of generated targets stays while it holds a file of the owner's (REQ-068, REQ-069,
    REQ-107).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install(SMALL)
    (sandbox.generated / "mine").touch()
    sandbox.uninstall()
    assert [path.name for path in sandbox.generated.iterdir()] == ["mine"]


@pytest.mark.parametrize(
    "work",
    ["tasks", "folder", "linger", "links", "generated files", "generated folder", "everything"],
)
def test_work_already_gone_counts_as_undone(sandbox: Sandbox, work: str) -> None:
    """test_work_already_gone_counts_as_undone

    A step the owner already undid by hand isn't a failure, and the record goes (REQ-067, REQ-070,
    REQ-072, REQ-107).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        work (str): What is already gone.
    """
    sandbox.configure(SMALL)
    before = sandbox.snapshot()
    sandbox.install()
    lose(sandbox, work)
    sandbox.uninstall()
    assert sandbox.snapshot() == before


def test_without_a_record(sandbox: Sandbox) -> None:
    """test_without_a_record

    With nothing installed, uninstall says so, changes nothing and succeeds (REQ-074).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    before = sandbox.snapshot()
    done = sandbox.uninstall()
    assert "nothing to uninstall" in (done.out + done.err).lower()
    assert done.changes == []
    assert sandbox.snapshot() == before


@pytest.mark.parametrize(
    "content",
    [
        *(b"", b"not a record", b"\xff\xfe\x00", None),
        *(b"null", b"{}", b"[]", b"7", b'{"targets": []}', b"[1]", b'[["link"]]'),
        *(b'[["link", 1]]', b'[["unknown", "x"]]', b'[["tasks", {}]]'),
        b'[["tasks", {"folder": "x", "names": [1], "source": "x", "elevated": true,'
        b' "created_folder": true}]]',
    ],
)
def test_unreadable_record(sandbox: Sandbox, content: bytes | None) -> None:
    """test_unreadable_record

    With a record that is empty, garbage, cut off or of another shape, uninstall changes nothing
    and fails (REQ-075).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        content (bytes | None): The record's content, or None for the first half of a real one.
    """
    sandbox.install(SMALL)
    real = sandbox.record.read_bytes()
    sandbox.record.write_bytes(real[: len(real) // 2] if content is None else content)
    before = sandbox.snapshot()
    done = sandbox.uninstall(status=1)
    assert done.changes == []
    assert done.err
    assert sandbox.snapshot() == before


def test_only_its_own_targets(sandbox: Sandbox) -> None:
    """test_only_its_own_targets

    Units the owner linked, such as a disabled trigger's target, stay linked (REQ-059, REQ-067).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    mine = sandbox.units / trigger_target("idle")
    mine.symlink_to(sandbox.tool / "units" / trigger_target("idle"))
    sandbox.install({"triggers": {"idle": False}})
    assert len(sandbox.links()) == len(TRIGGERS)
    sandbox.uninstall()
    assert list(sandbox.links()) == [trigger_target("idle")]


def test_install_works_again_afterwards(sandbox: Sandbox) -> None:
    """test_install_works_again_afterwards

    Uninstalling makes way for an install with another configuration (REQ-044, REQ-072).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install(SMALL)
    sandbox.uninstall()
    sandbox.install(only("idle"))
    assert set(sandbox.links()) == {trigger_target("idle")}
