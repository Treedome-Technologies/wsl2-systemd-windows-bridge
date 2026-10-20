# wsl2-windows-events — design notes

## Layout

- `wsl2-windows-events.py` — the bridge: runs `PS_SCRIPT` with `powershell.exe
  -EncodedCommand`, reads one event name per line, and starts
  `windows-<event>.target`.
- `units/` — `wsl2-windows-events.service` and one `.target` per event. The targets
  hold nothing but a description; consumers attach with `WantedBy=`.
- `install.py` — install/uninstall; independent of the bridge (never imports
  it). It links every `units/windows-*.target`, so adding an event needs no
  installer change.
- `tests/` — stdlib `unittest` only.

## Why it works this way

- **Targets as the interface.** systemd already uses targets for this
  (`sleep.target`, `suspend.target`); a consumer opts in from its own unit
  file and the bridge never changes. Verified: starting a target that is
  already active still starts every oneshot unit it `Wants`, each time, so
  `start` is enough; `restart` was not needed. `--no-block` keeps a slow
  consumer from delaying the next event (targets are ordered after the units
  they want, so a blocking start would wait for them).
- **C# handlers via `Add-Type`.** `Microsoft.Win32.SystemEvents` raises its
  events on its own thread. Handlers written in C# run there without needing
  a PowerShell runspace, and print directly to stdout.
- **`$ProgressPreference = 'SilentlyContinue'`.** Without it, `Add-Type`'s
  progress record is serialized to stdout as a `#< CLIXML` line when stdout is
  not a console (observed).
- **`ready` line.** Printed after subscribing, so the log shows the
  subscription succeeded; a compile or subscribe error goes to stderr (the
  journal) and PowerShell exits.
- **`-EncodedCommand`.** No Windows-side script file, no path translation, no
  quoting.
- **Absolute `POWERSHELL` path.** systemd runs units with a minimal `PATH`.
- **Process lifetime.** Stopping the Linux side ends the Windows
  `powershell.exe` (verified: none left after killing the bridge). Any
  PowerShell exit is abnormal, so `main` returns 1 and the unit has
  `Restart=always`, `RestartSec=30`.
- **logon.** `SessionLogon` fires only for logons after the bridge is running
  (switch user, remote reconnect). The first logon starts WSL itself, so
  consumers use `default.target` for it.
- **shutdown.** Raised from `SessionEnding` with reason `SystemShutdown`.
  Windows gives apps a few seconds and the WSL VM may already be stopping, so
  consumers cannot rely on it.
- **Interop under systemd.** Works here (a `systemd-run --user` transient unit
  ran `powershell.exe`). If it breaks, check that
  `/proc/sys/fs/binfmt_misc/WSLInterop` exists; `systemd-binfmt` can replace it.
- **Keeping WSL up.** A user service does not keep the WSL instance alive;
  something must hold a `wsl.exe` session open, which is why the README's
  logon task runs `sleep infinity`.

## Install / uninstall

- Install: link each target, `enable --now` the service, then
  `loginctl enable-linger` if linger was off. Any failure runs uninstall,
  which tolerates steps that never happened.
- Uninstall reverses it: `disable-linger` (only when `.linger-enabled-by-install`
  exists), then stop + disable the service, then stop + disable each target.
- Stop before disable: disabling an active unit removes its file from under
  it, and a timer handled that way was left `failed` (observed); stopping first
  leaves it inactive.
- `disable` also removes the link `systemctl link` made, including for units
  with no `[Install]` section (verified, along with systemd removing the
  `*.wants` folders it created; the unit folder ends byte-identical).
- The linger marker exists so uninstall never turns off linger that was on
  before install. Re-install keeps the marker (linger is already on, so
  install does not touch it).

## Tests

- `test_wsl2_windows_events.py` — publishing (`--no-block`, failures logged), the
  read loop against a Python stand-in for PowerShell (known events, blank
  lines, unexpected output, CRLF, exit status), the encoded command round
  trip, C#/Python agreement on event names, one target file per event, and
  `systemd-analyze verify` on the units (skipped if absent).
- `test_install.py` — exact command sequences for install/uninstall, linger
  ownership, and rollback at each failing step, against a recording fake.

## Not yet verified on the real system

Events arriving from Windows (lock/unlock, sleep/wake) under the installed
service: the subscription itself was verified live over interop.
