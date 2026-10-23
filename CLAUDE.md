# wsl2-systemd-windows-bridge — design notes

## Layout

- `setup-bridge.py` — the whole tool: builds one Windows task per trigger and
  event rule (plus the keep-alive and update tasks), links the targets, turns
  on linger, and reverses all of it on uninstall.
- `settings.py` — loads the optional `config.toml` and fills in defaults
  (everything enabled); `TRIGGERS`, `Rule`, and `powershell()`. Every parsed
  value is validated and any unknown key is an error; messages name the file,
  the setting, what is allowed, and the value found. Each pattern is paired
  with its description so the two cannot drift apart.
- `units/` — one `windows-<trigger>.target` per built-in trigger. Targets hold
  nothing but a description; consumers attach with `WantedBy=`.
- `generated/` — rule targets written by install (`windows-event-<name>.target`).
- `config.example.toml` — documents every setting at its default
  (`test_example_config_matches_the_defaults` keeps it in sync). `config.toml`,
  `install-state.json`, and `generated/` are local and ignored by git.
- `tests/` — stdlib `unittest` only.
- Nothing in git names a user, a checkout location, or a drive mount: the
  Windows user is read at install, `powershell.exe` is found with `wslpath`,
  and tasks use bare Windows program names.

## How a trigger reaches systemd

- Task Scheduler detects the trigger and runs
  `conhost.exe --headless wsl.exe [-d distro] --exec systemctl --user start --no-block windows-<name>.target`.
  Using Task Scheduler's own triggers gives its exact semantics (including its
  idle detection) with no listener process.
- `wsl.exe --exec` provides `XDG_RUNTIME_DIR` and the user bus address, so
  `systemctl --user` works without a login shell (verified). It needs the user
  manager running, which linger guarantees.
- **Targets as the interface.** Verified: starting a target that is already
  active still starts every oneshot unit it `Wants`, each time. `--no-block`
  returns at once (targets are ordered after the units they want).
- **`StopWhenUnneeded=yes` on every target.** A target stays active after its
  first start, and systemd logs "Reached target" only on a state change, so
  every later firing was silent in the journal (observed: an unlock after
  wake ran with result 0 but logged nothing). Stopping when unneeded makes each
  firing a full cycle that logs "Reached" then "Stopped", and the targets no
  longer look permanently active. Verified: three starts gave three consumer
  runs and three Reached/Stopped pairs.
- **Idle is Task Scheduler's idle.** It counts a locked or away session as idle
  (observed: "On Idle" ran one second after "On Lock" when the user chose
  Sleep), and a sleep can end the task early (result 0x8007042B); the target
  then completes after wake.
- After sleep, WSL's clock lags Windows' until it resyncs, so journal times
  around a wake can be several seconds off Task Scheduler's times.
- Trigger tasks use `MultipleInstancesPolicy=Queue` so a trigger that fires
  while the previous run is still going (quick lock/unlock) is not dropped, and
  a 5-minute limit. The idle task sets `StopOnIdleEnd=false` so Task Scheduler
  does not kill it the moment the user returns.
- **Task names** (`TRIGGER_TASKS`) are Title Case in Task Scheduler's own
  "On ..." wording ("On Lock", "On Local Connect"); rule tasks are
  "On Event <rule>". The keep-alive tasks are fixed: "Start WSL2" and
  "Update WSL2". Targets keep their systemd-style names.
- **Startup.** "On Startup" has a `BootTrigger` and runs as S4U ("run whether
  user is logged on or not", no stored password), so it fires before anyone
  signs in. Registering an S4U task is refused without elevation (verified:
  Access is denied), so it makes registration elevated; its own run level
  stays `LeastPrivilege`. Verified after a reboot: it ran at boot (result 0),
  `systemctl --user` worked, `windows-startup.target` was reached, and the
  later logon used the same WSL instance (one WSL boot for the whole
  sequence).
- Session triggers are `SessionStateChangeTrigger`s for the installing user
  (`SESSION_STATES`); resume and event rules are `EventTrigger`s whose
  subscription is an event-log `QueryList` built with ElementTree (escaping).
  A rule's XPath is its `query`, or `*[System[Provider[@Name='..'] and EventID=..]]`
  from its source and/or id.
- Verified live: all trigger kinds register (non-elevated, including creating
  and deleting the folder), and an event rule on "Windows PowerShell" event 400
  ran a consumer unit end to end. After an elevated install and a reboot, the
  startup, logon, unlock, and update tasks ran with result 0 and the
  keep-alive was running.

## Not provided, on purpose

- **Sign-out and shutdown:** they end WSL, which shuts systemd down normally
  (observed: units stopped in order when WSL was terminated at sign-out), so
  `ExecStop=` covers them; a Windows task racing the teardown would not.
- **Suspend:** Task Scheduler has no pre-sleep trigger; a task fired by the
  sleep event runs only after wake.
- **Schedules:** systemd timers.

## Keep-alive and update tasks

- A user service does not keep the WSL instance alive; something must hold a
  `wsl.exe` session open. The start task runs `wsl.exe --exec /usr/bin/sleep
  infinity` with no time limit and `MultipleInstancesPolicy=IgnoreNew`, so
  further starts do nothing while it runs. If WSL is already running, it
  attaches to the same instance.
- With `update`, a separate update task (highest privileges, 1-hour limit,
  logon and wake triggers) runs `wsl --update` then
  `schtasks /run /tn "<folder><start task>"`; the start task then has no
  triggers of its own. Two tasks rather than one: a single task would stay
  running because of the keep-alive, so its wake trigger and the update would
  be skipped, and the keep-alive would run elevated.
- All tasks except startup use `InteractiveToken` ("Run only when user is
  logged on"), so they run in the user's desktop session.

## PowerShell from WSL

- Scripts go to `powershell.exe -Command <BOOTSTRAP>` on stdin; the bootstrap
  reads all of stdin as UTF-8 and runs it with `Invoke-Expression`. Verified: a
  60 KB script, here-strings, caught exceptions, non-ASCII text, and the exit
  code all work. The command line stays small however many tasks there are
  (Windows' limit is 32767 characters). `-Command -` would run stdin line by
  line, which breaks multi-line constructs.
- Elevated runs (only when the startup or update task is involved) write the script to
  `%TEMP%` (embedded as base64 in the stdin script, since an elevated process
  cannot read the caller's stdin), start it with `Start-Process -Verb RunAs
  -File` (one UAC prompt), delete it, and report failure through a second temp
  file because the elevated process's output cannot be captured.
- Every script ends with `exit 0`: an exception the script catches itself
  still makes `powershell.exe` exit 1 (observed).
- `powershell()` in settings maps PowerShell's standard Windows location with
  `wslpath`, which applies the distro's drive mount root.
- Names and folders are validated against quotes, backslashes, and markup
  characters because they land in single-quoted PowerShell strings, task
  arguments, and XML.

## Install / uninstall

- Before changing anything, install probes the folder (COM `Schedule.Service`)
  and refuses if any of its task names exist; the probe also records whether
  the folder existed. Folders are one level (`\Name\`) so that is a single
  folder to track.
- `install-state.json` records each step before it is taken: linked targets,
  generated rule targets, whether linger was turned on, and the tasks (folder,
  names, elevated, whether the folder was created). Uninstall reverses exactly
  the recorded steps, newest first, so editing `config.toml` in between is
  safe. Install refuses if the record exists; a failed install runs uninstall,
  which tolerates steps that never happened.
- Order: targets, rule targets, linger, tasks (so the UAC prompt comes last).
  Uninstall: tasks (and the folder if install created it and it is empty),
  linger, targets, generated files.
- Stop before disable: disabling an active unit removes its file from under it
  and can leave it failed (observed with a timer); stopping first leaves it
  inactive.
- `disable` removes the link `systemctl link` made, including for units with
  no `[Install]` section and for links whose file is already gone (verified;
  the unit folder ends byte-identical).
- Linger is recorded only when install turned it on, so uninstall never turns
  off linger that was already on.

## Tests

- `test_settings.py` — defaults without a file, the example matching the
  defaults, partial overrides, event rules, invalid values (every key, types,
  formats, event ID range, blank query), and the content of error messages;
  `powershell()` with `wslpath` faked.
- `test_setup_bridge.py` — install/uninstall command sequences against a fake that
  reads every PowerShell script from stdin (decoding elevated inner scripts):
  full install and reversal with a rule, disabled triggers, nothing enabled,
  no elevation without update, existing task or folder, rollback at each
  failing step, linger ownership; the generated task XML for every trigger
  kind, rules, keep-alive and update; the stdin/elevated script routes; and
  `systemd-analyze verify` on the targets (skipped if absent).

## Not yet verified on the real system

- Elevated unregistration in this design.
- The lock, connect/disconnect, idle, and resume tasks firing live, and a rule
  on a log that needs admin rights (Security).
