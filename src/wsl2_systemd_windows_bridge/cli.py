"""The command line: install and uninstall."""

import argparse
import logging
import sys

from .installer import install, uninstall

ACTIONS = {"install": install, "uninstall": uninstall}


def main() -> int:
    """main

    Runs the action given on the command line, or prints the usage without one.

    Returns:
        int: The exit status.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(module)s.%(funcName)s:%(lineno)d: %(message)s",
    )
    parser = argparse.ArgumentParser(
        prog="setup-bridge",
        description="Run systemd units in WSL2 on Windows events.",
    )
    parser.add_argument(
        "action", choices=ACTIONS, help="set everything up, or undo exactly what install did"
    )
    if len(sys.argv) == 1:
        parser.print_help()
        return 1
    return ACTIONS[parser.parse_args().action]()
