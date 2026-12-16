# Architecture

## Overview
An installer, not a service. `setup-bridge` runs once in WSL: it loads the configuration, links one systemd user target per trigger and event rule, turns on linger, and creates Windows Task Scheduler tasks through PowerShell over WSL interop. From then on nothing of the tool runs: Task Scheduler detects each trigger and runs `wsl.exe`, which starts the matching target, and the owner's units attached to that target run. A keep-alive task holds WSL open from logon. With the startup trigger, two more tasks hold it while nobody is signed in: a boot-hold task from boot, and a sign-out restart task that restarts the distro at each sign-out and holds it again, so every sign-in starts with working drives and Windows interop. Every task targets the distro install runs in. Uninstall reverses the steps recorded in the install record.

## Components
| Component | Responsibility |
|---|---|
| `setup-bridge` | The launcher: puts `src/` on Python's path and runs `cli.py`, from any current directory |
| `src/wsl2_systemd_windows_bridge/` | The code, in the modules below |
| `__init__.py` | `BridgeError`, the one error for problems the owner is told about |
| `cli.py` | The command line and the log format |
| `settings.py` | Loads the optional `config.toml`, applies the defaults, validates every value and rejects unknown keys; turns each event rule's source and ID into its XPath filter; the built-in triggers with their task names (`TRIGGER_TASKS`); the distro install runs in |
| `tasks.py` | Builds the task definitions and event subscriptions as XML, and names the targets; calls nothing |
| `windows.py` | Every PowerShell script and how it runs: reads the user, probes the task folder, creates and removes the tasks, elevated when needed |
| `installer.py` | Install and uninstall: the order of the steps, the install record, the targets, linger, and undoing a failed install |
| `commands.py` | Runs a program, logs it and turns a failure into a `BridgeError` |
| `units/windows-<trigger>.target` | One target per built-in trigger: a description and `StopWhenUnneeded=yes`, nothing else |
| `generated/windows-event-<name>.target` | One target per event rule, written by install (local, not in git) |
| `config.example.toml` | Documents every setting at its default |
| `config.toml` | The owner's optional configuration (local, not in git) |
| `install-state.json` | The install record: a JSON list of steps in the order they were taken, each its kind (`generate`, `link`, `linger`, `tasks`) and what undoing it takes (local, not in git) |
| `tests/` | `pytest` suites that run the command as a black box on a simulated computer |
| Windows Task Scheduler | Detects the triggers and runs the tasks (not part of the repo) |
| Keep-alive task | "Start WSL2": runs `wsl.exe -d <distro> --exec /usr/bin/sleep infinity 0` as `InteractiveToken`, so WSL stays up while the user is logged on |
| Update task | "Update WSL2": at logon and wake, runs `wsl.exe --update` with highest privileges, then starts the keep-alive task |
| Boot-hold task | "Start WSL2 At Startup": with keep-alive and the startup trigger, runs the same hold as `S4U` from boot, so WSL stays up before the first sign-in |
| Sign-out restart task | "Restart WSL2 After Sign-out": created with the boot-hold task; on the installing user's sign-out, runs `wsl.exe --terminate <distro>`, then the same hold, as `S4U` |
| systemd user manager in WSL | Starts the targets and the owner's units (not part of the repo) |

## Data flow
Install:
1. Refuse if the install record exists (REQ-044). Load and validate the configuration (REQ-045).
2. If any task is needed: determine and validate the distro (REQ-046), read the Windows user's name and SID (`WindowsIdentity::GetCurrent()`, REQ-047), build every task's XML, and probe the task folder through COM `Schedule.Service`; refuse if any task name exists (REQ-048); note whether the folder exists.
3. Record, then take, each step (REQ-056): write each generated target; `systemctl --user link` each built-in target, then each generated one; with any task, `loginctl enable-linger <user>` if linger is off (REQ-051), then create every task in one PowerShell run, elevated if the startup or update task is among them (the hold tasks exist only with the startup task; REQ-079).
4. On any failure, run uninstall on what was recorded (REQ-057). With nothing enabled there is no step, and so no record.

Uninstall: read the record and undo its steps, newest first: remove the tasks newest first, and the folder if install created it and it is empty, then end the running holds; disable linger if install enabled it; stop then disable each target; delete the generated files and the empty `generated/` folder. Each step leaves the record once it is undone or its work turns out to be gone; one that fails stays, the rest goes on, and the exit status is 1 (REQ-070 to REQ-073). The record is deleted with its last step.

A trigger firing:
```
Windows condition -> Task Scheduler task
  -> conhost.exe --headless wsl.exe -d <distro> --exec systemctl --user start --no-block windows-<name>.target
  -> systemd starts the target -> each WantedBy= unit runs -> target stops when unneeded
```

A sign-out, with the hold tasks:
```
Winlogon writes System event 7002 for the installing user
  -> "Restart WSL2 After Sign-out" stops its previous instance, if any
  -> wsl.exe --terminate <distro>   (the user's units stop; the boot-hold task's wsl.exe exits)
  -> wsl.exe -d <distro> --exec /usr/bin/sleep infinity 0   (a fresh distro boot, held until the next sign-out)
```

PowerShell from WSL: the tool runs `powershell.exe -NoProfile -NonInteractive -Command <bootstrap>` and writes the script to its standard input; the bootstrap reads all of it as UTF-8 and runs it with `Invoke-Expression`. Elevated: the stdin script writes the inner script, embedded as base64, to `%TEMP%`, starts it with `Start-Process -Verb RunAs -File` (one UAC prompt), deletes it, and reads its output, or on failure the error message, from a second temp file beside the first; a failure without that file is reported with the exit status.

## Trust boundaries and threat model
| Boundary | Untrusted input | Threats | Mitigation |
|---|---|---|---|
| Configuration file | Folder, rule names, logs, sources, IDs, queries | A value that ends a quoted PowerShell string, a task argument or XML markup and injects code or task settings, including into the elevated run; a typo silently changing what is installed | Patterns per value, matched against the whole text, with no quotes (curly ones included, which PowerShell reads as plain quotes) or `<>&`, and backslashes only in an event source (REQ-076); no control character or line break anywhere, so no value can end the here-string around a task's XML (REQ-077); XML built and escaped by ElementTree (REQ-078); unknown keys and wrong types rejected (REQ-035, REQ-036); everything validated before any change (REQ-045) |
| WSL to Windows (interop) | Scripts the tool builds; the Windows user name and SID read back | Quoting errors or a too-long command line breaking a script; a script half-run reported as success | Scripts on standard input to a fixed bootstrap (REQ-096); stop at the first error and an exit status that reflects it (REQ-093, REQ-094); elevated errors reported back (REQ-095); the user name and SID only ever placed in XML (REQ-078) and kept nowhere else (REQ-087) |
| Elevation (UAC) | The elevated script in `%TEMP%` | More privilege than needed; a script left on disk; another process of the same user changing the script between write and elevated start | Elevation only for the startup task (with the hold tasks it brings) or the update task (REQ-079), once per run (REQ-080); the script deleted afterwards (REQ-084). Accepted: a process already running as the user can tamper with `%TEMP%`, as with any UAC prompt it could also trigger itself |
| Task Scheduler | The created tasks | Tasks running with more rights than needed; a stored password; tasks replaced or deleted that the tool doesn't own | Normal privileges except the update task (REQ-081, REQ-082); `S4U` (startup, boot-hold and sign-out restart tasks) and `InteractiveToken`, no password (REQ-083); install refuses existing names (REQ-048); uninstall removes only tasks that carry the install's ID and only a folder it created (REQ-061, REQ-062, REQ-063) |
| Event logs | Entries matched by a rule; the sign-out event | A rule firing on entries anyone can write, starting the owner's units; another account's sign-out, or a forged sign-out event, restarting the owner's distro | The owner chooses each rule's log and filter; a target only starts the owner's own units, with no data from the entry passed on. The sign-out restart task matches only `Microsoft-Windows-Winlogon` event 7002 in the System log whose `UserSid` is the installing user's SID (REQ-020, REQ-021); only the system writes the System log (an administrator could too, but already controls the machine), and the worst a forged entry does is restart the distro |
| Install record | The recorded steps | A changed record putting other values into the remove script, which may run elevated | Only its shape is checked (REQ-075). Accepted: whoever can change the record can change the tool itself |
| Repository | Files in git | A user name, tool folder path or mount root leaking | Read at install, found with `wslpath`, bare program names (REQ-085); local files ignored (REQ-088) |

## Design decisions
- **Task Scheduler's own triggers:** gives Task Scheduler's exact semantics, idle detection included, with no listener process.
- **Targets as the interface:** consumers attach with `WantedBy=` and need nothing from the tool. Starting a target that is already active still starts every oneshot unit it wants, each time (verified).
- **`StopWhenUnneeded=yes` on every target:** systemd logs "Reached target" only on a state change, so a target left active logs nothing on later firings (observed: an unlock after wake ran but logged nothing). Stopping when unneeded makes each firing a full Reached/Stopped cycle (verified: three starts gave three consumer runs and three pairs).
- **`--no-block`:** the task returns at once; targets are ordered after the units they want, so a blocking start would wait for every consumer.
- **`wsl.exe --exec`, not a login shell:** it provides `XDG_RUNTIME_DIR` and the user bus address, so `systemctl --user` works (verified). It needs the user manager running, which linger guarantees.
- **`conhost.exe --headless`:** runs `wsl.exe` without a console window.
- **Queue, 5-minute limit on trigger and rule tasks:** a trigger that fires while the previous run is going (quick lock and unlock) is not dropped.
- **Idle task with `StopOnIdleEnd=false`:** otherwise Task Scheduler ends it the moment the user returns. Task Scheduler counts a locked or away session as idle (observed: "On Idle" ran one second after "On Lock" when the user chose Sleep).
- **Sleep:** it can end a running task early (result 0x8007042B); the target then completes after wake. After a wake, WSL's clock lags Windows' until it resyncs, so journal and Task Scheduler times can differ by several seconds.
- **Startup task as `S4U` at `LeastPrivilege`:** fires at boot before sign-in without a stored password. Windows refuses to register an `S4U` task without elevation (verified: Access is denied), so it makes registration elevated while the task itself runs unelevated. Verified after a reboot: it ran at boot, `systemctl --user` worked, the target was reached, and the later logon used the same WSL instance.
- **Holding WSL while nobody is signed in:** WSL stops a distro once no client holds it (`instanceIdleTimeout`, default 15 s), and systemd services do not count, so the startup task alone does not keep WSL up until sign-in (observed: with no hold, the distro shut down about 30 s after boot). Two `S4U` tasks at `LeastPrivilege`, both with `sleep infinity` and no time limit, created only with keep-alive and the startup trigger (whose elevation they share):
  - *Boot-hold task* ("Start WSL2 At Startup"): `BootTrigger`, `IgnoreNew`, no wake trigger. Verified: it keeps WSL up at the sign-in screen and through sleep, and the first sign-in attaches to the same distro boot.
  - *Sign-out restart task* ("Restart WSL2 After Sign-out"): an `EventTrigger` on System event 7002 from `Microsoft-Windows-Winlogon`, filtered on `EventData/Data[@Name='UserSid']` = the installing user's SID, `StopExisting`; actions `wsl.exe --terminate <distro>`, then the hold. A distro left running across a sign-out loses the Windows drive mounts (every access fails with EIO after the next sign-in) and the Windows interop of long-running processes (an SSH-agent relay that kept the signed-out session's `WSL_INTEROP`) until WSL restarts. That is WSL's behavior, not Task Scheduler's: an `S4U` Windows program runs through a sign-out untouched. Restarting at sign-out turns every later sign-in into the state of the first sign-in after boot, which works. Services stop once at sign-out (`ExecStop=` runs) and start again within seconds; the startup target does not fire for that restart.
  - Verified over four sign-outs: WSL was back about 11 to 13 s after sign-out (once about 90 s), services ran while signed out, and after every sign-in the Windows drives, Windows programs and the SSH-agent relay worked, including a cold boot, sign-in, sign-out, sign-in sequence.
  - Every task names the distro (`-d`, the one install runs in, REQ-046), so all tasks target the distro install linked the targets into; `--terminate` needs a name anyway.
  - Separate from the keep-alive rather than turning it into `S4U`: the keep-alive, the update task and their requirements stay as they are.
  - Two hold tasks rather than one: the restart's `--terminate` at boot could kill the distro the startup task just started, before its target's units finish.
  - Not chosen: holding through sign-out and repairing at sign-in (remounting drives as root with options rebuilt from `/proc/mounts`, which do not show `uid`/`gid`) repairs drives but cannot reach the stale `WSL_INTEROP` of processes that outlived the session, and adds a root code path; ending the hold at the first sign-in is simpler but leaves services down while signed out.
  - Out of the tool's control: whether drives and Windows programs work for services while nobody is signed in (WSL's and Windows' behavior in an `S4U` session), and the sign-out event's timing during shutdown.
  - After sign-in the boot-hold (or restart) task and the keep-alive both hold the same instance, which is harmless (REQ-022).
- **Every other task `InteractiveToken`:** runs only while the user is logged on, in their desktop session.
- **Keep-alive task:** a user service does not keep the WSL instance alive; something must hold a `wsl.exe` session open. `wsl.exe -d <distro> --exec /usr/bin/sleep infinity 0` with no time limit, and `IgnoreNew` so further starts do nothing; it attaches to a WSL instance already running.
- **Holds ended from Linux:** stopping a hold's task from Windows leaves its `wsl.exe` running (observed: both holds outlived an uninstall that stopped their tasks first). So uninstall ends the process the hold runs, after removing the tasks, and `wsl.exe` ends with it. The process is told from any other `sleep` by its exact command line, with a `0` that adds nothing to the wait.
- **Separate update task:** one task would stay running because of the keep-alive, so its wake trigger and the update would be skipped, and the keep-alive would run elevated. The update task (highest privileges, 1-hour limit, logon and wake) runs `wsl --update`, then `schtasks /run` on the keep-alive task, which then has no triggers of its own.
- **Not provided:** sign-out and shutdown targets: sign-out stops the user's units (it ends WSL, or with the hold tasks restarts the distro), so `ExecStop=` covers it within the short time WSL allows; Windows can end WSL at shutdown before any `ExecStop=` runs; a Windows task would race the teardown either way; Task Scheduler has no pre-sleep trigger; schedules are systemd timers.
- **Script on standard input:** the command line stays small however many tasks there are (Windows' limit is 32767 characters), with no quoting. `-Command -` would run stdin line by line and break multi-line constructs. Verified: a 60 KB script, here-strings, caught exceptions, non-ASCII text, and the exit code all work.
- **`exit 0` at the end of every script:** an exception the script catches itself still makes `powershell.exe` exit 1 (observed).
- **Elevated runs through a temp file:** an elevated process cannot read the caller's stdin, and its output cannot be captured, so its output, or the error, comes back through a second temp file.
- **One elevation for all tasks:** creating and removing them are each one PowerShell run, elevated only when the startup or update task is involved; it comes last in install so declining the prompt leaves only the earlier steps to undo. The undo asks once more, since a failed run may have created some tasks; with that declined too, the tasks stay in the record for a later uninstall.
- **Event subscriptions as `QueryList` XML:** built with ElementTree for escaping. A rule's XPath is its own query, or `*[System[Provider[@Name='..'] and EventID=..]]` from its source and/or ID.
- **Session triggers for the installing user:** `SessionStateChangeTrigger` with `UserId`, so another account's lock does not fire them.
- **Task names in Task Scheduler's wording:** Title Case "On ..." ("On Lock", "On Local Connect"); rule tasks "On Event \<name\>"; fixed "Start WSL2", "Update WSL2", "Start WSL2 At Startup" and "Restart WSL2 After Sign-out". Targets keep systemd-style names.
- **Tasks carry the install's ID:** names alone don't show who created a task. If the unelevated probe can't see another account's task, creating fails on it, and the elevated undo would otherwise remove it. Install writes a random ID into each task's `Source` and the record, and only tasks with that ID are removed (REQ-062).
- **One-level task folder:** a single folder to probe, record and remove.
- **Install record written before each step:** uninstall reverses exactly what happened, newest first, so editing the configuration in between is safe, and a failed install rolls back by running uninstall, which tolerates steps that never happened. The record is written to a temporary file that then replaces it, so being killed leaves a whole record, the old or the new one.
- **Generated targets written before any link:** undoing newest first then unlinks every target before it deletes a file.
- **Work already gone is told from failure by the error:** `systemctl stop` says "not loaded" and `disable` says "does not exist"; `Unregister-ScheduledTask` fails with the category `ObjectNotFound` (not yet confirmed on a real system). Every other error fails the step. The probe treats a task or folder it isn't allowed to read as an error, not as missing, or the rollback of the failing create could remove someone else's task.
- **No wildcards in the task folder's name:** `Unregister-ScheduledTask` takes wildcards in the folder, so `*`, `?`, `[`, `]` and backtick are refused in the configuration (REQ-076). Otherwise uninstall could remove tasks of the same name from another folder.
- **Stop before disable:** disabling an active unit removes its file from under it and can leave it failed (observed with a timer).
- **`disable` undoes `link`:** it removes the link also for units with no `[Install]` section and for links whose file is gone (verified; the unit folder ends byte-identical).
- **Linger commands name the user:** a WSL shell runs outside every logind session, so without a name `loginctl` fails with "No such device or address" (observed).
- **Linger owned only if turned on:** recorded only when install enabled it, so uninstall never turns off linger that was already on.
- **Nothing machine-specific in git:** the Windows user, its SID and the distro are read at install, `powershell.exe` is mapped with `wslpath` (which applies the distro's mount root), and tasks use bare Windows program names, which Windows finds in its system folder.
- **Validation with descriptions:** each pattern is paired with its description, so error messages can't drift from what is checked.

## Dependencies
| Dependency | Why | License |
|---|---|---|
| Python 3.11+ standard library | `tomllib`, `xml.etree.ElementTree`, `subprocess`, `logging`, `argparse` | PSF |
| procps (`pkill`) in WSL | Ending the holds | GPL-2.0+ (part of the distro) |
| systemd (`systemctl`, `loginctl`) in WSL | User targets and linger | LGPL-2.1+ (part of the distro) |
| `wslpath`, `wsl.exe` | Path mapping and interop, starting commands in WSL | Part of WSL (MIT) |
| Windows PowerShell, Task Scheduler, `conhost.exe`, `schtasks.exe` | Creating, removing and running the tasks | Part of Windows (proprietary) |
| `systemd-analyze` (tests only, optional) | Verifies the target files | LGPL-2.1+ |
| pytest (tests only) | Runs the tests | MIT |
| Hypothesis (tests only) | Generates input for the property-based tests | MPL-2.0 |
