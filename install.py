#!/usr/bin/env python3
"""
install

Installs or removes the wsl2-windows-events service and its event targets.
Uninstall undoes the install steps in reverse order:

  install                                      uninstall
  systemctl --user link <each units/*.target>  loginctl disable-linger (only if
  systemctl --user enable --now <service>        install turned it on)
    (links, enables, and starts the service)   systemctl --user stop <service>
  loginctl enable-linger (only if it was off)  systemctl --user disable <service>
                                               systemctl --user stop <each target>
                                               systemctl --user disable <each target>
                                                 (removes its link)

Units are stopped before they are disabled: disabling a running unit removes
its unit file out from under it and can leave it in the failed state.

Linger lets the user manager, and so the service, run as soon as WSL starts
rather than only while a login session is open. Install records that it
turned linger on in LINGER_MARKER so uninstall never turns off linger that
was already on.

Usage:
  install.py install
  install.py uninstall
"""

import argparse
import getpass
import logging
import subprocess
import sys
from pathlib import Path

######################################################################################
#                                      Globals                                       #
######################################################################################

PROJECT_DIR = Path(__file__).resolve().parent
UNIT_DIR = PROJECT_DIR / "units"
SERVICE_FILE = UNIT_DIR / "wsl2-windows-events.service"
TARGET_FILES = sorted(UNIT_DIR.glob("windows-*.target"))
LINGER_MARKER = PROJECT_DIR / ".linger-enabled-by-install"

log = logging.getLogger(__name__)

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


def run(args, required=True):
    """
    run

    Runs a command and logs it. A failure raises when required, and is
    logged as a warning otherwise (an undo step may find its work already gone).

    Args:
        args (list): The command line.
        required (bool): Whether a non-zero exit raises RuntimeError.

    Returns:
        subprocess.CompletedProcess: The result.
    """
    command = " ".join(args)
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode == 0:
        log.info("Ran %s", command)
    elif required:
        raise RuntimeError(f"{command} failed ({result.returncode}): {result.stderr.strip()}")
    else:
        log.warning("%s failed (%d): %s", command, result.returncode, result.stderr.strip())
    return result


def install():
    """
    install

    Links the targets, enables and starts the service, then turns on linger
    if it was off. A failure at any step rolls back whatever was done.

    Returns:
        int: 0 on success, 1 on failure.
    """
    try:
        for target in TARGET_FILES:
            run(["systemctl", "--user", "link", str(target)])
        run(["systemctl", "--user", "enable", "--now", str(SERVICE_FILE)])
        state = run(["loginctl", "show-user", getpass.getuser(), "--property=Linger", "--value"])
        if state.stdout.strip() != "yes":
            LINGER_MARKER.touch()
            run(["loginctl", "enable-linger"])
    except (RuntimeError, OSError) as exc:
        log.error("Install failed: %s; rolling back", exc)
        uninstall()
        return 1
    log.info("Installed %s", SERVICE_FILE.name)
    return 0


def uninstall():
    """
    uninstall

    Turns linger back off if install turned it on, stops and disables the
    service, then stops and unlinks each target.

    Returns:
        int: 0 once the steps have been attempted.
    """
    if LINGER_MARKER.exists():
        if run(["loginctl", "disable-linger"], required=False).returncode == 0:
            LINGER_MARKER.unlink()
    run(["systemctl", "--user", "stop", SERVICE_FILE.name], required=False)
    run(["systemctl", "--user", "disable", SERVICE_FILE.name], required=False)
    for target in reversed(TARGET_FILES):
        run(["systemctl", "--user", "stop", target.name], required=False)
        run(["systemctl", "--user", "disable", target.name], required=False)
    log.info("Uninstalled %s", SERVICE_FILE.name)
    return 0


######################################################################################
#                                        Main                                        #
######################################################################################


def main():
    """
    main

    Parses the command line and runs install or uninstall; with no
    arguments, prints help.

    Returns:
        int: Exit status.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")
    parser = argparse.ArgumentParser(description="Install or remove the wsl2-windows-events systemd user service.")
    parser.add_argument("action", choices=["install", "uninstall"])
    if len(sys.argv) == 1:
        parser.print_help()
        return 1
    action = parser.parse_args().action
    return install() if action == "install" else uninstall()


if __name__ == "__main__":
    sys.exit(main())
