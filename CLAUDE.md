# wsl2-windows-events — design notes

## Layout

- `wsl2-windows-events.py` — the bridge: runs `PS_SCRIPT` with `powershell.exe
  -EncodedCommand`, reads one event name per line, and starts
  `windows-<event>.target` for enabled events.
- `settings.py` — loads the optional `config.toml` and fills in defaults
  (everything enabled); `EVENTS` and `powershell()`. Used by the bridge and
  the installer, which otherwise never import each other.
- `units/` — one `.target` per event. The targets hold nothing but a
  description; consumers attach with `WantedBy=`.
- `install.py` — install/uninstall of the units, linger, and the Windows
  scheduled tasks; generates the service unit.
- `config.example.toml` — documents every setting at its default
  (`test_example_config_matches_the_defaults` keeps it in sync). `config.toml`,
  `install-state.json`, and the generated `wsl2-windows-events.service` are
  local and ignored by git.
- Nothing in git names a user, a checkout location, or a drive mount: those
  are computed at install or run time (generated service, `wslpath`), and the
  tasks use bare Windows program names.
- `tests/` — stdlib `unittest` only.

## Why it works this way

- **Targets as the interface.** systemd already uses targets for this
  (`sleep.target`, `suspend.target`); a consumer opts in from its own unit
  file and the bridge never changes. Verified: starting a target that is
  already active still starts every oneshot unit it `Wants`, each time, so
  `start` is enough; `restart` was not needed. `--no-block` keeps a slow
  consumer from delaying the next event (targets are ordered after the units
  they want, so a blocking start would wait for them).
- **Disabled events.** Their targets are not linked, and the bridge skips them
  (logged at DEBUG) rather than failing to start a missing target.
- **C# handlers via `Add-Type`.** `Microsoft.Win32.SystemEvents` raises its
  events on its own thread. Handlers written in C# run there without needing
  a PowerShell runspace, and print directly to stdout.
- **`-MTA`.** `powershell.exe` 5.1 runs STA by default. On an STA thread,
  `SystemEvents` creates its hidden window on that thread and relies on it to
  pump messages, but the script's main thread only sleeps, so the subscription
  succeeds and no event is ever dispatched. With `-MTA`, `SystemEvents` runs its
  own message thread. Verified side by side: subscribed to
  `UserPreferenceChanged` and broadcast `WM_SETTINGCHANGE` ("Environment", as
  `setx` does); the STA process got nothing, the MTA process got the event.
- **`$ProgressPreference = 'SilentlyContinue'`.** Without it, `Add-Type`'s
  progress record is serialized to stdout as a `#< CLIXML` line when stdout is
  not a console (observed).
- **`ready` line.** Printed after subscribing, so the log shows the
  subscription succeeded; a compile or subscribe error goes to stderr (the
  journal) and PowerShell exits.
- **`-EncodedCommand`.** No Windows-side script file, no path translation, no
  quoting.
- **Locating PowerShell.** systemd runs units with a minimal `PATH`, so the
  bridge needs an absolute path. `settings.powershell()` maps PowerShell's
  standard Windows location with `wslpath`, which applies the distro's drive
  mount root (configurable in `wsl.conf`); verified inside a
  `systemd-run --user` unit. If `wslpath` fails, the bridge exits 2 like a
  config error.
- **Process lifetime.** Stopping the Linux side ends the Windows
  `powershell.exe` (verified: none left after killing the bridge). Any
  PowerShell exit is abnormal, so `main` returns 1 and the unit has
  `Restart=always`, `RestartSec=30`. An invalid `config.toml` returns 2, which
  `RestartPreventExitStatus=2` keeps from restarting forever.
- **Session.** Lock/unlock notifications reach processes in the interactive
  desktop session. PowerShell started from a systemd user service ran in
  session 1, the same as `explorer.exe` (verified, with WSL started from the
  logged-on session). The tasks use `InteractiveToken` ("Run only when user is
  logged on") so WSL is started in that session.
- **No logon, logoff, or shutdown events.** The bridge runs inside the user's
  own session, so it starts after that session's sign-in and is ended by its
  sign-out (observed: on sign-out WSL stopped the bridge with no `logoff`
  line, and after sign-in a new WSL boot started it). Shutdown has the same
  race. The existing mechanisms cover them reliably instead: `default.target`
  runs when the start task launches WSL at logon, and terminating WSL shuts
  systemd down normally (observed: units stopped in order at sign-out), so
  `ExecStop=` and shutdown ordering apply.
- **Interop under systemd.** Works here (a `systemd-run --user` transient unit
  ran `powershell.exe`). If it breaks, check that
  `/proc/sys/fs/binfmt_misc/WSLInterop` exists; `systemd-binfmt` can replace it.
- **WSL does not restart on wake.** The VM pauses during sleep and continues,
  so `default.target` does not fire on wake; `windows-resume.target` is the only
  wake signal.

## Windows scheduled tasks

- **Keep-alive.** A user service does not keep the WSL instance alive;
  something must hold a `wsl.exe` session open. The start task runs
  `conhost.exe --headless wsl.exe [-d distro] --exec /usr/bin/sleep infinity`
  with no time limit and `MultipleInstancesPolicy=IgnoreNew`, so further starts
  do nothing while it runs. If WSL is already running (a terminal), the task
  attaches to the same instance.
- **Update chain.** With `update`, a separate update task (highest privileges,
  1-hour limit, triggered on logon and wake) runs `wsl --update` then
  `schtasks /run /tn "<folder><start task>"` (actions run in order). Two tasks
  rather than one: a single task would stay running because of the keep-alive,
  so its wake trigger and the update would be skipped, and the keep-alive
  would run elevated. The start task then has no triggers of its own (the
  update task starts it on logon and wake, and `wsl --update` exits quickly
  when offline); without `update`, it has the logon and wake triggers itself.
- **Program names.** Actions use `wsl.exe`, `conhost.exe`, and `schtasks.exe`
  without a path: Windows searches its system folder when starting a program,
  so no Windows install location is assumed.
- **Wake trigger.** Event trigger on System / `Microsoft-Windows-Power-Troubleshooter`
  / ID 1 (verified to fire at wake on this machine).
- **Registration.** `install.py` builds the task XML (ElementTree escapes the
  event query) and registers it with `Register-ScheduledTask -Xml` inside a
  PowerShell here-string. When the update task is involved the script runs via
  `Start-Process powershell.exe -Verb RunAs` (one UAC prompt); an elevated
  process's output cannot be captured, so it writes its error to
  `%TEMP%\wsl2-windows-events-install.log` and the outer script prints it.
  Nested `-EncodedCommand` inflates the command line about sevenfold;
  `test_elevated_command_wraps_the_script_and_fits_a_command_line` keeps the
  full registration under Windows' 32767-character limit.
- **`exit 0`.** Every script ends with it: an exception the script catches
  itself still makes `powershell.exe` exit 1 (observed with the probe).
- **Existing tasks.** Before changing anything, install probes the folder (COM
  `Schedule.Service`) and refuses if a task with either name exists. The probe
  also records whether the folder existed; uninstall deletes the folder only if
  install created it and it is empty. Folders are limited to one level
  (`\Name\`) so that is a single folder to track.
- Names and folders are validated against quotes and backslashes because they
  are placed in single-quoted PowerShell strings and `schtasks` arguments.

## Install / uninstall

- `install-state.json` records each step before it is taken: linked targets,
  the service, whether linger was turned on, and the tasks (folder, names,
  elevated, whether the folder was created). Uninstall reverses exactly the
  recorded steps, newest first, so editing `config.toml` between install and
  uninstall is safe. Install refuses if the record exists; a failed install
  runs uninstall, which tolerates steps that never happened.
- **Generated service unit.** Install writes `wsl2-windows-events.service`
  into the checkout with `ExecStart` naming the Python running the install
  (`sys.executable`) and this checkout's bridge script, quoted for systemd
  (`quote`: double quotes, `\` and `"` escaped, `%` doubled), then
  `enable --now` links it. Uninstall stops and disables it, then deletes it.
  Moving the checkout means uninstall, move, install.
- Order: targets, service, linger, tasks (so the UAC prompt comes last).
  Uninstall: tasks, linger, service, targets.
- Stop before disable: disabling an active unit removes its file from under
  it, and a timer handled that way was left `failed` (observed); stopping first
  leaves it inactive.
- `disable` also removes the link `systemctl link` made, including for units
  with no `[Install]` section (verified, along with systemd removing the
  `*.wants` folders it created; the unit folder ends byte-identical).
- Linger is recorded only when install turned it on, so uninstall never turns
  off linger that was already on.

## Tests

- `test_wsl2_windows_events.py` — publishing (`--no-block`, failures logged), the
  read loop against a Python stand-in for PowerShell (known, disabled, and
  unexpected events, blank lines, CRLF, exit status), the encoded command round
  trip, C#/Python agreement on event names, one target file per event,
  `systemd-analyze verify` on the targets (skipped if absent), and exit code 2
  for a config error or a missing `wslpath`.
- `test_settings.py` — defaults without a file, the example matching the
  defaults, partial overrides, invalid values, and `powershell()` with
  `wslpath` faked.
- `test_install.py` — install/uninstall command sequences against a fake that
  decodes every PowerShell script (elevated inner scripts included): full
  install and reversal, disabled events and tasks, no elevation without
  update, existing task or folder, rollback at each failing step, linger
  ownership, the generated task XML, and the generated service unit (quoting,
  contents, and `systemd-analyze verify`).

## Verified on the real system

- The event subscription over interop, and the session ID above.
- The user lookup and the existing-task probe (folder present, missing, and
  root; existing and missing task names).

## Not yet verified on the real system

- Registering and unregistering the tasks (needs a UAC prompt), and the tasks
  running at logon and wake.
- Events arriving from Windows under the installed service.
