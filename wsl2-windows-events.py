#!/usr/bin/env python3
"""
wsl2-windows-events

Publishes Windows session and power events to the systemd user manager in
WSL as targets, so any user unit can react to them with WantedBy= without
this tool knowing about it. A PowerShell script, run over WSL interop,
subscribes to the .NET SystemEvents and prints one event name per line; each
name starts windows-<name>.target.

  logon     a user logged on to the session (switch user, remote reconnect)
  logoff    the session is logging off
  lock      the workstation was locked
  unlock    the workstation was unlocked
  suspend   Windows is going to sleep
  resume    Windows woke from sleep
  shutdown  Windows is shutting down (best effort; WSL may already be stopping)

Events disabled in config.toml are skipped.

Usage:
  wsl2-windows-events.py run
"""

import argparse
import base64
import logging
import subprocess
import sys

import settings
from settings import EVENTS

######################################################################################
#                                      Globals                                       #
######################################################################################

# The handlers are C# so they run on SystemEvents' own thread without needing
# a PowerShell runspace. "ready" marks a successful subscription.
PS_SCRIPT = r"""
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using Microsoft.Win32;
public static class WindowsEvents {
    static void Emit(string name) { Console.Out.WriteLine(name); Console.Out.Flush(); }
    public static void Start() {
        SystemEvents.SessionSwitch += (sender, e) => {
            switch (e.Reason) {
                case SessionSwitchReason.SessionLogon: Emit("logon"); break;
                case SessionSwitchReason.SessionLogoff: Emit("logoff"); break;
                case SessionSwitchReason.SessionLock: Emit("lock"); break;
                case SessionSwitchReason.SessionUnlock: Emit("unlock"); break;
            }
        };
        SystemEvents.PowerModeChanged += (sender, e) => {
            if (e.Mode == PowerModes.Suspend) Emit("suspend");
            else if (e.Mode == PowerModes.Resume) Emit("resume");
        };
        SystemEvents.SessionEnding += (sender, e) => {
            if (e.Reason == SessionEndReasons.SystemShutdown) Emit("shutdown");
        };
    }
}
'@
[WindowsEvents]::Start()
[Console]::Out.WriteLine('ready'); [Console]::Out.Flush()
[System.Threading.Thread]::Sleep([System.Threading.Timeout]::Infinite)
"""

log = logging.getLogger(__name__)

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


def powershell_command():
    """
    powershell_command

    Builds the command line that runs PS_SCRIPT, passed with -EncodedCommand
    so no quoting or Windows-side file is involved.

    Returns:
        list: The command line.
    """
    encoded = base64.b64encode(PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    # MTA: in STA (powershell.exe's default) SystemEvents puts its hidden
    # window on the calling thread, which here only sleeps, so no event
    # would ever be dispatched. In MTA it runs its own message thread.
    return [settings.powershell(), "-MTA", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


def publish(event, runner=subprocess.run):
    """
    publish

    Starts windows-<event>.target without waiting, so a slow unit wanted by
    the target never delays the next event.

    Args:
        event (str): One of EVENTS.
        runner (callable): Command runner (subprocess.run signature).
    """
    target = f"windows-{event}.target"
    result = runner(["systemctl", "--user", "start", "--no-block", target], capture_output=True, text=True)
    if result.returncode == 0:
        log.info("%s: started %s", event, target)
    else:
        log.error("%s: starting %s failed (%d): %s", event, target, result.returncode, result.stderr.strip())


def bridge(command, events=EVENTS, runner=subprocess.run):
    """
    bridge

    Runs the event source and publishes each enabled event it prints until
    it exits; disabled events are skipped.

    Args:
        command (list): Event source command line (PowerShell in production).
        events (tuple): Enabled event names.
        runner (callable): Command runner passed to publish.

    Returns:
        int: The event source's exit status.
    """
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as proc:
        for line in proc.stdout:
            event = line.strip()
            if event == "ready":
                log.info("Listening for Windows events: %s", ", ".join(events))
            elif event in events:
                publish(event, runner)
            elif event in EVENTS:
                log.debug("%s: disabled, skipped", event)
            elif event:
                log.warning("Ignoring unexpected output: %s", event)
    return proc.returncode


######################################################################################
#                                        Main                                        #
######################################################################################


def main():
    """
    main

    Parses the command line; `run` bridges events until PowerShell exits,
    which is always a failure so systemd restarts the service. With no
    arguments, prints help.

    Returns:
        int: Exit status: 1 when PowerShell exits, 2 for an invalid
        config.toml (the unit does not restart on 2).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")
    parser = argparse.ArgumentParser(description="Publish Windows session and power events as systemd user targets.")
    parser.add_argument("action", choices=["run"])
    if len(sys.argv) == 1:
        parser.print_help()
        return 1
    parser.parse_args()
    try:
        config = settings.load()
        command = powershell_command()
    except settings.SettingsError as exc:
        log.error("%s", exc)
        return 2
    status = bridge(command, config.events)
    log.error("PowerShell exited with status %d", status)
    return 1


if __name__ == "__main__":
    sys.exit(main())
