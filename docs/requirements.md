# Requirements

Keywords: **SHALL** (mandatory), **SHALL NOT** (prohibited), **SHOULD** / **SHOULD NOT** (recommended / discouraged), and **MAY** (optional), as in RFC 2119 and RFC 8174. They're normative only in uppercase; text without one is context, not a requirement.

Each row holds one requirement with one keyword, so it can be tested on its own. Keep two in one row only when they're directly related and splitting them would add nothing, such as a SHALL and the SHALL NOT that closes its loophole. IDs run in reading order. Until the first release, renumber them to keep that order and update every citation; from the first release on they're permanent: never reuse or renumber them, and mark a dropped requirement "Removed" instead of deleting its row.

## 1. Scope
- **Purpose:** run systemd units in WSL2 on Windows events. Task Scheduler detects each trigger (startup, lock, unlock, logon, wake, an event-log entry…) and starts a matching systemd user target in WSL. WSL starts at boot, before anyone signs in, and is held running from then on, signed in or not, so user services stay up; each sign-out restarts the distro so the next sign-in starts clean.
- **Users:** the owner of one Windows account who runs WSL2 with systemd, at a WSL terminal (install and uninstall); the owner's own systemd units, which attach to the targets.
- **Built-in trigger:** one of the Windows conditions Task Scheduler detects that the tool covers: startup (before anyone signs in), logon, lock, unlock, local connect, local disconnect, remote connect, remote disconnect, idle, and resume from sleep.
- **Session trigger:** the built-in triggers that are changes of the user's session state: lock, unlock, and the four connect and disconnect triggers.
- **Event rule:** a trigger the owner defines on entries in one Windows event log, like Task Scheduler's "On an event".
- **Target:** a systemd user target in WSL, one per built-in trigger and one per event rule; the owner's units attach to it and run each time it starts. A *generated target* is one written at install for an event rule.
- **Consumer unit:** a unit of the owner's that attaches to a target.
- **Trigger task:** the Windows scheduled task that starts one built-in trigger's target when that trigger fires. A *rule task* is the same for an event rule. The *startup task* is the trigger task of the startup trigger.
- **Keep-alive task:** the Windows task that starts WSL and keeps it running while the installing user is logged on.
- **Boot-hold task:** the Windows task that starts WSL at boot and keeps it running whether or not the user is logged on. It starts only at boot, not on wake.
- **Sign-out restart task:** the Windows task that, each time the installing user signs out, restarts the distro and keeps it running whether or not the user is logged on.
- **Hold tasks:** the keep-alive, boot-hold and sign-out restart tasks; each holds WSL running.
- **Update task:** the Windows task that updates WSL and then starts the keep-alive task.
- **Task folder:** the one Task Scheduler folder that holds every task the tool creates.
- **Installing user:** the Windows account that runs install; every task runs as this account.
- **Distro:** the WSL distro install runs in: install links the targets into it, and every task targets it.
- **Configuration:** the optional settings file next to the tool. The *example configuration* documents every setting at its default.
- **Tool folder:** the folder holding the tool's files (a clone or a download), which install links the targets from.
- **Install record:** the local file in which install records each step before taking it, and from which uninstall works.
- **Linger:** systemd's setting that keeps a user's service manager running without a login session.
- **Elevation:** running as administrator after one Windows UAC prompt.
- **Out of scope:**
  - Sign-out and shutdown triggers: sign-out ends WSL or, with the hold tasks, restarts the distro, which stops systemd's units; consumer units use their own stop action, for which WSL allows only a short time. Windows can end WSL at shutdown before any stop action runs. A Windows task would race the teardown either way.
  - Repairing a distro left running across a sign-out: the tool restarts it at sign-out instead.
  - Whether services can reach Windows drives or start Windows programs while nobody is signed in: that is WSL's and Windows' own behavior, as for any task run whether the user is logged on or not.
  - A trigger before sleep: Task Scheduler has none, and a task fired by the sleep event runs only after wake.
  - Schedules: systemd timers cover them.
  - WSL1.
  - Applying a changed configuration to an existing install: uninstall, then install again.
  - Task folders more than one level deep.
  - Replacing or adopting tasks that already exist.

## 2. Functional requirements

### 2.1 Built-in triggers and targets
*As the owner, I want each Windows trigger to start a systemd target, so that my own units run on it with a plain `WantedBy=`.*

| ID | Requirement | Notes |
|---|---|---|
| REQ-001 | The tool SHALL provide one target for each built-in trigger. | `units/windows-<trigger>.target`: `startup`, `logon`, `lock`, `unlock`, `connect-local`, `disconnect-local`, `connect-remote`, `disconnect-remote`, `idle`, `resume` |
| REQ-002 | A target SHALL NOT start any unit of its own. | Targets hold only a description and `StopWhenUnneeded=yes`; consumers attach with `WantedBy=` |
| REQ-003 | For each enabled built-in trigger, install SHALL create one trigger task that fires on that trigger's Windows condition. | Startup: `BootTrigger`. Logon: `LogonTrigger` for the installing user. Session triggers: `SessionStateChangeTrigger` (`SessionLock`, `SessionUnlock`, `ConsoleConnect`, `ConsoleDisconnect`, `RemoteConnect`, `RemoteDisconnect`). Idle: `IdleTrigger`, Task Scheduler's own idle, which counts a locked or away session as idle. Resume: `EventTrigger` on the System log, provider `Microsoft-Windows-Power-Troubleshooter`, event ID 1. Task names in `TRIGGER_TASKS` ("On Lock", ...) |
| REQ-004 | Session triggers SHALL fire only for the installing user's session. | `UserId` on each `SessionStateChangeTrigger` |
| REQ-005 | When a trigger task fires, it SHALL start its target in WSL without waiting for the consumer units to finish. | `conhost.exe --headless wsl.exe -d <distro> --exec systemctl --user start --no-block windows-<trigger>.target` |
| REQ-006 | Every start of a target SHALL start each consumer unit attached to it, including when the target was started before. | Verified: a oneshot unit runs on every start |
| REQ-007 | A target SHALL become inactive again once the units it started no longer need it. | `StopWhenUnneeded=yes`; so each firing is a full start and stop (REQ-092) |
| REQ-008 | The startup task SHALL fire at boot, before any user signs in. | `BootTrigger` with logon type `S4U` ("run whether user is logged on or not"). With Windows' Fast Startup on, a power-on after "Shut down" may not count as a boot to Task Scheduler; a restart does |
| REQ-009 | Every task except the startup, boot-hold and sign-out restart tasks SHALL run only while the installing user is logged on, in that user's desktop session. | Logon type `InteractiveToken`; those three use `S4U` |
| REQ-010 | When a trigger or rule task fires while its previous run is still going, the new run SHALL be queued, not dropped. | `MultipleInstancesPolicy=Queue`; e.g. a quick lock and unlock |
| REQ-011 | Each trigger or rule task SHALL have a time limit, after which Task Scheduler ends it. | `ExecutionTimeLimit=PT5M` |
| REQ-012 | The idle trigger task SHALL NOT be ended when the user returns. | By default Task Scheduler kills an idle task the moment the user returns, which could cut off the handoff to systemd. `StopOnIdleEnd=false`, `RestartOnIdle=false` |

### 2.2 Event rules
*As the owner, I want triggers on any event-log entry, so that I can react to events the built-in triggers don't cover.*

| ID | Requirement | Notes |
|---|---|---|
| REQ-013 | The configuration MAY define any number of event rules, each with a unique name. | `[[event_rule]]` with `name`; none by default |
| REQ-014 | For each event rule, install SHALL generate one target that behaves like a built-in target. | `generated/windows-event-<name>.target`, with `StopWhenUnneeded=yes` |
| REQ-015 | For each event rule, install SHALL create one rule task that starts that rule's target when a matching entry is written to the rule's event log. | Task "On Event \<name\>"; `EventTrigger` with a `QueryList` subscription on `log` |
| REQ-016 | A rule given a query SHALL match the entries that query selects. | `query`: an XPath filter, as in Task Scheduler's custom event filter |
| REQ-017 | A rule given a source, an event ID, or both SHALL match only entries that have every one given. | `*[System[Provider[@Name='<source>'] and EventID=<id>]]`, with the missing part left out |

### 2.3 Keep-alive and update
*As the owner, I want WSL kept running from boot, signed in or not, and every sign-in to start with working drives and Windows interop, so that my user services are up without opening a terminal.*

| ID | Requirement | Notes |
|---|---|---|
| REQ-018 | With keep-alive enabled, WSL SHALL be held running from the installing user's logon. | `keepalive = true` (default). Task "Start WSL2": `InteractiveToken`, `RunLevel=LeastPrivilege`, `conhost.exe --headless wsl.exe -d <distro> --exec /usr/bin/sleep infinity 0`, `ExecutionTimeLimit=PT0S`. Triggers: `LogonTrigger` and the resume trigger's wake event when update is off; none when update is on, since the update task starts it. The extra `0` adds nothing to the wait; it marks the process as a hold of this tool (REQ-060) |
| REQ-019 | With keep-alive and the startup trigger both enabled, WSL SHALL be held running from boot, whether or not anyone is signed in. | Task "Start WSL2 At Startup": `BootTrigger` only, logon type `S4U`, `RunLevel=LeastPrivilege`, the same hold, `ExecutionTimeLimit=PT0S`. Without a hold, WSL stops a distro no client holds after about 15 s (`instanceIdleTimeout`); observed: with no hold and nobody signed in, the distro shut down about 30 s after boot. No wake trigger: verified that the hold survives sleep. Fast Startup: as for REQ-008 |
| REQ-020 | With the hold from boot enabled, each sign-out of the installing user SHALL restart the distro and hold it running again. | Task "Restart WSL2 After Sign-out": `EventTrigger` on the System log, provider `Microsoft-Windows-Winlogon`, event ID 7002; logon type `S4U`, `RunLevel=LeastPrivilege`, `ExecutionTimeLimit=PT0S`; actions `wsl.exe --terminate <distro>`, then the same hold. Works around WSL, not Task Scheduler: a distro left running across a sign-out loses the Windows drive mounts (every access fails with EIO) and the Windows interop of long-running processes until WSL restarts, while an `S4U` Windows program runs through a sign-out untouched. Measured: WSL back about 11 to 13 s after sign-out |
| REQ-021 | Another account's sign-out SHALL NOT restart the distro. | The trigger matches `EventData/Data[@Name='UserSid']` against the installing user's SID |
| REQ-022 | Each hold SHALL use the WSL instance already running, when there is one. | `wsl.exe` attaches to the running instance, also across the `S4U` and interactive logon sessions |
| REQ-023 | Starting a hold that already runs SHALL NOT add a second one. | Keep-alive and boot-hold tasks: `MultipleInstancesPolicy=IgnoreNew`. Sign-out restart task: `StopExisting`, so a new sign-out replaces the hold from the last one |
| REQ-024 | With update enabled, WSL SHALL be updated at the installing user's logon and on wake from sleep, before the keep-alive task starts. | `update = true` (default). Task "Update WSL2": `InteractiveToken`, `RunLevel=HighestAvailable`, `LogonTrigger`, same wake event as the resume trigger; actions `wsl.exe --update`, then `schtasks.exe /run /tn "<folder>Start WSL2"` |
| REQ-025 | The keep-alive task SHALL start even when the WSL update fails. | e.g. offline. Relies on Task Scheduler running the next action whatever the previous one's exit status, so it needs an update that ends by itself: after one ended by the time limit (REQ-026), the keep-alive task starts at the next logon or wake |
| REQ-026 | Task Scheduler SHALL end the WSL update after one hour. | `ExecutionTimeLimit=PT1H` |

### 2.4 Configuration
*As the owner, I want everything on by default and every setting checked, so that a typo can't silently change what gets installed.*

| ID | Requirement | Notes |
|---|---|---|
| REQ-027 | Without a configuration, the tool SHALL enable every built-in trigger, the keep-alive task and the update task, in the default task folder. | `config.toml` is optional; defaults in `settings.py` |
| REQ-028 | Each setting the configuration leaves out SHALL keep its default. | |
| REQ-029 | The configuration SHALL let the owner turn off each built-in trigger on its own. | `[triggers]`, one boolean per trigger. A disabled trigger gets neither a task nor a linked target |
| REQ-030 | The configuration SHALL let the owner choose the task folder, either the root folder or one folder one level below it. | `[tasks] folder`: `'\'` or `'\Name\'`; default `'\wsl2-systemd-windows-bridge\'` |
| REQ-031 | The configuration SHALL let the owner turn off the keep-alive task. | `[tasks] keepalive` |
| REQ-032 | The configuration SHALL let the owner turn off the update task. | `[tasks] update` |
| REQ-033 | The configuration SHALL let the owner choose, for each task on its own, whether it runs on battery. | Default for every task: it starts whether or not the computer runs on battery, and isn't ended when the computer switches to battery (`DisallowStartIfOnBatteries=false`, `StopIfGoingOnBatteries=false`). Turned off: it doesn't start on battery and is ended when the computer switches to battery (both `true`). `[on_battery]`, one boolean per built-in trigger plus `keepalive`, `hold` and `update`, where `hold` covers both the boot-hold and sign-out restart tasks; `on_battery` in each `[[event_rule]]`. Turning it off for `keepalive` or `hold` lets WSL shut down on battery, and user services with it |
| REQ-034 | The tool SHALL reject a configuration that enables the update task with the keep-alive task disabled. | The update task starts the keep-alive task |
| REQ-035 | The tool SHALL reject a configuration that holds any unknown setting or table. | Top level, `[triggers]`, `[tasks]`, `[on_battery]` and each `[[event_rule]]` |
| REQ-036 | The tool SHALL reject a configuration value of the wrong type or format. | Booleans must be booleans; strings must match their patterns. Folder name, log and source: no space of any kind at either end, since it is almost certainly a typo and hard to see; a query is kept as written |
| REQ-037 | The tool SHALL reject an event rule that lacks a name or an event log. | `name`, `log` |
| REQ-038 | The tool SHALL reject an event rule unless it has either a query, or a source and/or an event ID, but not both. | `query` vs. `source` / `id` |
| REQ-039 | The tool SHALL reject an event ID outside Windows' event ID range. | Whole number 0 to 65535; `true` / `false` are not IDs |
| REQ-040 | The tool SHALL reject a blank query. | `query`: the rule's XPath filter (REQ-016); empty or only spaces is blank |
| REQ-041 | The tool SHALL reject two event rules with the same name. | |
| REQ-042 | Each configuration error SHALL name the file, the setting, what is allowed, and the value found. | e.g. `<path>: tasks.folder must be '\' or one folder like '\Custom\', got '...'` |
| REQ-043 | The example configuration SHALL show every setting at its default. | `config.example.toml`; `test_example_shows_every_default`, `test_example_installs_the_defaults` |

### 2.5 Install
*As the owner, I want one command to set everything up, and no change at all when it can't finish, so that a failed install leaves nothing behind.*

| ID | Requirement | Notes |
|---|---|---|
| REQ-044 | Install SHALL refuse to run while an install record exists. | `install-state.json`; uninstall first |
| REQ-045 | Install SHALL load and validate the whole configuration before changing anything. | |
| REQ-046 | Install SHALL determine the distro it runs in and validate it before creating any task. | `WSL_DISTRO_NAME` (REQ-076). Shells of systemd services, such as tmux run as one, don't have it, so the error says to use a normal WSL terminal. Every task passes `-d <distro>`, so all tasks target the distro install links the targets into; `wsl.exe --terminate` needs a name anyway |
| REQ-047 | When it creates any task, install SHALL read the installing user's name and SID from Windows. | `[System.Security.Principal.WindowsIdentity]::GetCurrent()`: `.Name` and `.User.Value`; kept only in the task definitions (REQ-087) |
| REQ-048 | Before changing anything, install SHALL refuse when any task it would create already exists in the task folder, and SHALL NOT replace it. | Probed with the COM `Schedule.Service` API; the error names the first task found |
| REQ-049 | Install SHALL link each enabled built-in trigger's target and each generated target into the owner's systemd user manager. | `systemctl --user link` |
| REQ-050 | Install SHALL turn on linger for the WSL user when it is off. | `loginctl enable-linger <user>`; the user is named because a WSL shell is in no logind session, where `loginctl` fails without one |
| REQ-051 | Install SHALL NOT turn on linger when it creates no tasks. | Nothing enabled (REQ-055) |
| REQ-052 | Install SHALL create every task in the task folder. | |
| REQ-053 | Install SHALL create the task folder when it doesn't exist. | Recorded, so uninstall removes only a folder install created (REQ-063) |
| REQ-054 | Install SHALL create the tasks only after every systemd change. | Task Scheduler calls this registering. Order: generated target files, links (built-in targets, then generated ones), linger, tasks; so undoing unlinks every target before deleting a file, and the UAC prompt comes last |
| REQ-055 | Install SHALL NOT call Windows when no built-in trigger, event rule or keep-alive task is enabled. | |
| REQ-056 | Install SHALL record each step in the install record before taking it. | Linked targets, generated files, whether it turned linger on, and the tasks (folder, names, the install's ID, whether elevated, whether it created the folder) |
| REQ-057 | When any install step fails, install SHALL undo every recorded step. | Rollback runs uninstall (REQ-059 to REQ-074) |
| REQ-058 | When any install step fails, install SHALL exit with a failure status. | Exit status 1 |

### 2.6 Uninstall
*As the owner, I want uninstall to remove exactly what install did, so that nothing else is touched even if I changed the configuration since.*

| ID | Requirement | Notes |
|---|---|---|
| REQ-059 | Uninstall SHALL reverse exactly the steps in the install record, newest first, whatever the configuration now says. | Order: tasks, linger, targets, generated files |
| REQ-060 | Uninstall SHALL end every running hold. | After removing the tasks: `pkill --euid <uid> --exact --full '/usr/bin/sleep infinity 0'`; `wsl.exe` ends with the process it runs. Windows doesn't end a running task when it is removed, and stopping a hold's task leaves its `wsl.exe` running (observed). A hold left behind would keep the distro running through the next sign-out with nothing to restart it, which breaks the Windows drives and interop (REQ-020) |
| REQ-061 | Uninstall SHALL remove every task the recorded install created. | Task Scheduler calls this unregistering |
| REQ-062 | Uninstall SHALL NOT remove a task that the recorded install didn't create. | e.g. one another Windows account's install created in the same folder, when the check before install (REQ-048) couldn't see it. Install makes up an ID, records it and writes it into each task's `Source`; uninstall, and so the undoing of a failed install, removes only tasks that carry it, and logs a warning for each one it leaves |
| REQ-063 | Uninstall SHALL remove the task folder only when install created it and it holds no tasks or folders. | |
| REQ-064 | Uninstall SHALL turn linger off only when install turned it on. | |
| REQ-065 | When turning linger off fails, uninstall SHOULD tell the owner the command that turns it off. | `loginctl disable-linger <user>` |
| REQ-066 | Uninstall SHALL stop each recorded target before unlinking it. | `systemctl --user stop`, then `disable`; disabling an active unit can leave it failed |
| REQ-067 | Uninstall SHALL unlink each recorded target. | `systemctl --user disable` removes the link `link` made, also when the file is gone |
| REQ-068 | Uninstall SHALL delete each generated target file. | `generated/windows-event-<name>.target` |
| REQ-069 | Uninstall SHALL remove the folder of generated targets inside the tool folder once it is empty. | `generated/`, inside the tool folder; not the task folder on Windows (REQ-063) |
| REQ-070 | When a step fails, uninstall SHALL carry on with every remaining step. | A step whose work is already gone isn't a failure (REQ-072) |
| REQ-071 | Uninstall SHALL tell the owner each step that failed, as it happens, with the reason. | Logged as an error with the command and its error output (REQ-090) |
| REQ-072 | Uninstall SHALL delete the install record once every recorded step is undone. | A step whose work is already gone counts as undone |
| REQ-073 | When any recorded step can't be undone, uninstall SHALL keep that step in the install record, so a later uninstall can finish it. | e.g. the UAC prompt declined: the tasks stay recorded |
| REQ-074 | Without an install record, uninstall SHALL change nothing and say there is nothing to uninstall. | Exit status 0 |
| REQ-075 | With an unreadable install record, uninstall SHALL change nothing and exit with a failure status. | Exit status 1. Also a record that doesn't have the shape install writes |

## 3. Non-functional requirements
Every subsection below is always present. One with nothing to require says "None." and why.

### 3.1 Security
| ID | Requirement | Notes |
|---|---|---|
| REQ-076 | The tool SHALL reject a task folder, distro, rule name, event log or event source holding any character that could end a quoted PowerShell string, a task argument or XML markup. | Values land in single-quoted PowerShell strings, task arguments and XML. Folder and log: no `\` inside, `'`, `"`, `<`, `>`, `&`. Folder also: no `/`, which Windows could read as a nested folder, and no `*`, `?`, `[`, `]` or backtick, which PowerShell could read as wildcards and so remove another folder's tasks. Source: no `'`, `"`, `<`, `>`, `&`. Distro: ASCII letters, digits, `.`, `_`, `-`, starting with a letter or digit, so that `wsl.exe` can't read it as an option. Rule name: lowercase ASCII letters, digits, `-`, starting with a letter or digit. Curly quotes (`‘`, `’`, `‚`, `‛`, `“`, `”`, `„`) are refused in all of them: PowerShell reads them as plain quotes |
| REQ-077 | The tool SHALL reject a line break, any other control character and any character XML can't hold in every text setting, the query included. | Line breaks include the Unicode line and paragraph separators (U+2028, U+2029); XML 1.0 can't hold U+FFFE and U+FFFF. A query line starting with `'@` would end the PowerShell here-string that carries the task XML |
| REQ-078 | The tool SHALL escape every value it places in a task definition or event subscription as XML. | Built with `xml.etree.ElementTree` |
| REQ-079 | Install and uninstall SHALL request elevation only when the startup task, the boot-hold task, the sign-out restart task or the update task is among the tasks. | Only an administrator can create an `S4U` or highest-privilege task; the boot-hold and sign-out restart tasks exist only with the startup task, so they add no prompt |
| REQ-080 | Creating the tasks, and removing them, SHALL each request elevation at most once. | One UAC prompt per PowerShell run |
| REQ-081 | Every task except the update task SHALL run with the user's normal privileges. | `RunLevel=LeastPrivilege`, the startup, boot-hold and sign-out restart tasks included |
| REQ-082 | The update task SHALL run with highest privileges. | `RunLevel=HighestAvailable`; needed by `wsl --update` |
| REQ-083 | The tool SHALL NOT store a password or any other credential. | The startup, boot-hold and sign-out restart tasks use `S4U`; the rest `InteractiveToken` |
| REQ-084 | The tool SHALL delete the script it hands to an elevated run once that run ends. | `%TEMP%\wsl2-systemd-windows-bridge-install.ps1`; the file with its output, `...install.log`, is deleted after it is read |
| REQ-085 | Nothing in version control SHALL name a user, a tool folder location or a drive mount. | The Windows user and SID are read at install; `powershell.exe` is found with `wslpath`; tasks name `wsl.exe`, `conhost.exe` and `schtasks.exe` bare |

### 3.2 Privacy
| ID | Requirement | Notes |
|---|---|---|
| REQ-086 | Apart from the WSL update, the tool and its tasks SHALL NOT use the network. | `wsl --update` downloads from Microsoft |
| REQ-087 | The tool SHALL keep the installing user's name and SID only in the task definitions on Windows. | Not in the install record or any file in the tool folder |
| REQ-088 | Local files that hold the owner's choices or install state SHALL be excluded from version control. | `.gitignore`: `config.toml`, `install-state.json`, `generated/` |

### 3.3 Logging
| ID | Requirement | Notes |
|---|---|---|
| REQ-089 | Install and uninstall SHALL log each command that succeeds. | Python `logging` at INFO to standard error: `Ran <command>` |
| REQ-090 | Install and uninstall SHALL log each command that fails with its exit status and error output. | As an error when its step fails, including every failed uninstall step (REQ-071); a warning when the failure doesn't fail a step |
| REQ-091 | The log SHALL name a PowerShell run by what it does. | e.g. "create the Windows tasks (elevated)", rather than the script's text |
| REQ-092 | Each firing of a trigger SHALL add one entry to the owner's systemd journal saying its target was reached. | "Reached target", followed by "Stopped target" (REQ-007). README → Logs. The Windows side is in each task's Task Scheduler history |

### 3.4 Reliability
| ID | Requirement | Notes |
|---|---|---|
| REQ-093 | A PowerShell run SHALL stop at its first error. | `$ErrorActionPreference = 'Stop'` |
| REQ-094 | A PowerShell run SHALL report success or failure through its exit status. | Every script ends with `exit 0`, since an exception the script catches itself still makes `powershell.exe` exit 1 |
| REQ-095 | An elevated PowerShell run that fails SHALL report its error text back to the tool. | Through a second temp file; without one, because the script never started, its exit status |
| REQ-096 | The tool SHALL pass PowerShell scripts of any length without reaching Windows' command-line limit. | Scripts go on standard input to a fixed bootstrap command; limit 32767 characters |
| REQ-097 | The tool SHALL pass non-ASCII text to PowerShell unchanged. | UTF-8 both ways |
| REQ-098 | An interrupted install SHALL be undoable by uninstall. | REQ-056 |

### 3.5 Performance
None. Trigger tasks hand off to systemd without waiting (REQ-005), and no listener process runs: Task Scheduler does the watching.

### 3.6 Compatibility
| ID | Requirement | Notes |
|---|---|---|
| REQ-099 | The tool SHALL run on WSL2 with systemd as init and Windows interop on. | `[boot] systemd=true` in `/etc/wsl.conf`; interop is the default. WSL1 is out of scope |
| REQ-100 | The tool SHALL run with the Python standard library only. | `tomllib` needs Python 3.11 or later |
| REQ-101 | The tool SHALL find Windows PowerShell through the distro's own drive mount root. | `wslpath -u` on PowerShell's standard Windows path |
| REQ-102 | Every shipped and generated target SHALL pass systemd's unit verification. | `systemd-analyze verify`; the test skips when it is absent |

### 3.7 Operations
| ID | Requirement | Notes |
|---|---|---|
| REQ-103 | The command line SHALL offer exactly two actions: install and uninstall. | `./setup-bridge install`, `./setup-bridge uninstall` |
| REQ-104 | Run with no action, the tool SHALL print its usage. | |
| REQ-105 | Run with no action, the tool SHALL exit with a failure status. | Exit status 1 |
| REQ-106 | Install SHALL exit with a success status when every step succeeds. | Exit status 0; failure is 1 |
| REQ-107 | Uninstall SHALL exit with a success status when every recorded step is undone. | Exit status 0 |
| REQ-108 | Uninstall SHALL exit with a failure status when any recorded step can't be undone. | Exit status 1; REQ-073 |
| REQ-109 | The user documentation SHALL state that the installed targets depend on the tool folder staying in place. | `systemctl --user link` links the tool folder's own files; move or delete it only after uninstall |
