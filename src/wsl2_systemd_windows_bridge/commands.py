"""Runs other programs and logs what came of it."""

import logging
import subprocess

from . import BridgeError

log = logging.getLogger(__name__)


def run(
    command: list[str],
    label: str | None = None,
    script: str | None = None,
    harmless: str | None = None,
) -> str:
    """run

    Runs a command and logs it. A failure raises `BridgeError`, unless its error output shows that
    there was nothing left to do.

    Args:
        command (list[str]): The program and its arguments.
        label (str | None): What to call the command in messages, instead of its arguments.
        script (str | None): Text for the command's standard input.
        harmless (str | None): Error text that makes a failure only a warning.

    Returns:
        str: The command's standard output.
    """
    name = label or " ".join(command)
    try:
        done = subprocess.run(  # noqa: S603 - fixed programs, no shell, checked arguments
            command,
            input=script,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise BridgeError(f"{name} could not be started: {error}") from error
    if done.returncode == 0:
        log.info("Ran %s", name)
        return done.stdout
    message = f"{name} failed ({done.returncode}): {(done.stderr or done.stdout).strip()}"
    if harmless is None or harmless not in message:
        raise BridgeError(message)
    log.warning("There was nothing left to undo: %s", message)
    return done.stdout
