"""Runs systemd units in WSL2 on Windows events: installs the Windows tasks and systemd targets."""


class BridgeError(Exception):
    """BridgeError

    A problem to tell the owner about in one message, without a traceback.
    """
