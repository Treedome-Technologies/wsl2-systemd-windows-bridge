"""Installs the targets, linger and the Windows tasks, and undoes exactly that.

Install adds each step to the install record before taking it. Uninstall undoes the recorded steps,
newest first, and drops each one from the record once it is undone.
"""

import getpass
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import BridgeError, settings, windows
from .commands import run
from .tasks import HOLD, HOLD_TASKS, SOURCE, Task, define_tasks, target_name

################################################################################
# Globals
################################################################################

TOOL_FOLDER = Path(__file__).resolve().parents[2]
UNITS = TOOL_FOLDER / "units"
GENERATED = TOOL_FOLDER / "generated"
CONFIG = TOOL_FOLDER / "config.toml"
RECORD = TOOL_FOLDER / "install-state.json"

# A recorded step: its kind, a key of `UNDO`, and what its undo function takes.
Step = tuple[str, Any]

log = logging.getLogger(__name__)

################################################################################
# Functions
################################################################################


def save_record(steps: list[Step]) -> None:
    """save_record

    Writes the install record, or deletes it when no step is left. The record is replaced in one
    go, so that being killed never leaves half of one.

    Args:
        steps (list[Step]): The steps taken and not undone, oldest first.
    """
    new = RECORD.with_name(f"{RECORD.name}.tmp")
    if not steps:
        new.unlink(missing_ok=True)
        RECORD.unlink()
        return
    new.write_text(json.dumps(steps, indent=2) + "\n", "utf-8")
    new.replace(RECORD)


def plan_tasks(config: settings.Settings) -> tuple[list[Task], bool]:
    """plan_tasks

    Defines the tasks and checks that none of them exists yet. Calls Windows only when there is a
    task to create.

    Args:
        config (settings.Settings): The configuration.

    Returns:
        tuple[list[Task], bool]: The tasks, and whether their folder exists.
    """
    if not (config.triggers or config.rules or config.keepalive):
        return [], True
    tasks = define_tasks(config, settings.current_distro(), *windows.read_user())
    folder_exists, taken = windows.probe(config.folder, [task.name for task in tasks])
    if taken:
        raise BridgeError(f"the task {config.folder}{taken[0]} already exists; remove it first")
    return tasks, folder_exists


def take_steps(config: settings.Settings, tasks: list[Task], folder_exists: bool) -> None:
    """take_steps

    Writes the generated targets, links every target, turns linger on and creates the tasks,
    recording each step first.

    Args:
        config (settings.Settings): The configuration.
        tasks (list[Task]): The tasks to create.
        folder_exists (bool): Whether the task folder exists.
    """
    steps: list[Step] = []

    def record(kind: str, argument: Any) -> None:
        """record

        Adds a step to the install record.

        Args:
            kind (str): The kind of step.
            argument (Any): What undoing it takes.
        """
        steps.append((kind, argument))
        save_record(steps)

    targets = [UNITS / target_name(trigger) for trigger in config.triggers]
    for rule in config.rules:
        target = GENERATED / target_name(f"event-{rule.name}")
        record("generate", target.name)
        GENERATED.mkdir(exist_ok=True)
        target.write_text(
            f"[Unit]\nDescription=Windows event rule {rule.name} (wsl2-systemd-windows-bridge)\n"
            "StopWhenUnneeded=yes\n",
            "utf-8",
        )
        targets.append(target)
    for target in targets:
        record("link", target.name)
        run(["systemctl", "--user", "link", str(target)])
    if not tasks:
        return
    # loginctl only finds the user by itself in a logind session, which a WSL shell isn't in.
    user = getpass.getuser()
    linger = run(["loginctl", "show-user", user, "--property=Linger", "--value"])
    if linger.strip() != "yes":
        record("linger", None)
        run(["loginctl", "enable-linger", user])
    elevated = any(task.needs_admin for task in tasks)
    removal = {
        "folder": config.folder,
        "names": [task.name for task in tasks],
        "source": SOURCE,
        "elevated": elevated,
        "created_folder": not folder_exists,
    }
    record("tasks", removal)
    windows.create_tasks(config.folder, tasks, elevated=elevated)


def install() -> int:
    """install

    Installs what the configuration enables. When a step fails, undoes the ones taken.

    Returns:
        int: The exit status.
    """
    if RECORD.exists():
        log.error("Already installed (%s exists); run uninstall first", RECORD.name)
        return 1
    try:
        config = settings.load(CONFIG)
        tasks, folder_exists = plan_tasks(config)
    except BridgeError as error:
        log.error("Nothing installed: %s", error)
        return 1
    try:
        take_steps(config, tasks, folder_exists)
    except (BridgeError, OSError) as error:
        log.error("Install failed and is being undone: %s", error)
        uninstall()
        return 1
    log.info("Installed")
    return 0


def undo_generate(name: str) -> None:
    """undo_generate

    Deletes a generated target, and the folder of generated targets once it is empty.

    Args:
        name (str): The target's file name.
    """
    (GENERATED / name).unlink(missing_ok=True)
    if GENERATED.is_dir() and not any(GENERATED.iterdir()):
        GENERATED.rmdir()


def undo_link(name: str) -> None:
    """undo_link

    Stops and unlinks a target. Disabling an active unit can leave it failed, so a target that
    can't be stopped stays linked.

    Args:
        name (str): The target's file name.
    """
    run(["systemctl", "--user", "stop", name], harmless="not loaded")
    run(["systemctl", "--user", "disable", name], harmless="does not exist")


def undo_linger(_: None) -> None:
    """undo_linger

    Turns linger off.

    Args:
        _ (None): Not used.
    """
    command = ["loginctl", "disable-linger", getpass.getuser()]
    try:
        run(command)
    except BridgeError:
        log.warning("Linger is still on; to turn it off, run: %s", " ".join(command))
        raise


def undo_tasks(removal: dict[str, Any]) -> None:
    """undo_tasks

    Removes the Windows tasks, then ends the holds they started: a removed or stopped task leaves
    its `wsl.exe` running, which ends with the Linux process it runs.

    Args:
        removal (dict[str, Any]): The arguments of `windows.remove_tasks`.
    """
    for name in windows.remove_tasks(**removal):
        log.warning("The task %s%s isn't from this install and stays", removal["folder"], name)
    if set(HOLD_TASKS) & set(removal["names"]):
        # pkill exits with 1 when there is no hold to end.
        run(
            ["pkill", "--euid", str(os.geteuid()), "--exact", "--full", HOLD],
            harmless="failed (1)",
        )


UNDO: dict[str, Callable[[Any], None]] = {
    "generate": undo_generate,
    "link": undo_link,
    "linger": undo_linger,
    "tasks": undo_tasks,
}


def valid_step(step: object) -> bool:
    """valid_step

    Tells whether a value from the install record is a step that install writes.

    Args:
        step (object): The value.

    Returns:
        bool: True for a step.
    """
    match step:
        case ["generate" | "link", str()] | ["linger", None]:
            return True
        case [
            "tasks",
            {
                "folder": str(),
                "names": [*names],
                "source": str(),
                "elevated": bool(),
                "created_folder": bool(),
            },
        ]:
            return all(isinstance(name, str) for name in names)
    return False


def uninstall() -> int:
    """uninstall

    Undoes the recorded steps, newest first. A step that can't be undone stays in the record.

    Returns:
        int: The exit status.
    """
    try:
        steps = json.loads(RECORD.read_text("utf-8"))
        if not (isinstance(steps, list) and steps and all(map(valid_step, steps))):
            raise ValueError("it isn't a record that install wrote")
    except FileNotFoundError:
        log.info("Nothing to uninstall: there is no %s", RECORD.name)
        return 0
    except (OSError, ValueError) as error:
        log.error("%s can't be read, so nothing was changed: %s", RECORD.name, error)
        return 1
    failed: list[Step] = []
    while steps:
        step = steps.pop()
        kind, argument = step
        try:
            UNDO[kind](argument)
            save_record(steps + failed)
        except (BridgeError, OSError) as error:
            log.error("%s", error)
            failed.insert(0, step)
    if failed:
        log.error("Not everything could be undone; run uninstall again to finish")
        return 1
    log.info("Uninstalled")
    return 0
