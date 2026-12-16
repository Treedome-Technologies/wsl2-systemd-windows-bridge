# wsl2-systemd-windows-bridge

Run systemd units in WSL2 on Windows events: startup, sign-in, lock, unlock, wake from sleep, an event-log entry and more. Windows Task Scheduler detects each event and starts a matching systemd target in WSL, so your own units run on it with a plain `WantedBy=`. It also keeps WSL running from boot, signed in or not, so your user services stay up.

## What you get

| Target | Windows task | Starts when |
|---|---|---|
| `windows-startup.target` | On Startup | Windows has started, before anyone signs in |
| `windows-logon.target` | On Logon | you sign in |
| `windows-lock.target` | On Lock | you lock your session |
| `windows-unlock.target` | On Unlock | you unlock it |
| `windows-connect-local.target` | On Local Connect | your session is connected at the computer itself |
| `windows-disconnect-local.target` | On Local Disconnect | your session is disconnected there |
| `windows-connect-remote.target` | On Remote Connect | your session is connected over Remote Desktop |
| `windows-disconnect-remote.target` | On Remote Disconnect | your session is disconnected from Remote Desktop |
| `windows-idle.target` | On Idle | the computer becomes idle |
| `windows-resume.target` | On Resume | the computer wakes from sleep |
| `windows-event-<name>.target` | On Event \<name\> | an event-log entry matches your own rule |

Four more tasks keep WSL running and up to date:

| Windows task | What it does |
|---|---|
| Start WSL2 | Keeps WSL running while you are signed in |
| Start WSL2 At Startup | Starts WSL at boot and keeps it running before anyone signs in |
| Restart WSL2 After Sign-out | Restarts the distro each time you sign out and keeps it running |
| Update WSL2 | Updates WSL when you sign in and on wake, then starts "Start WSL2" |

**Each sign-out restarts the distro.** Your units stop and start again, and unsaved work in WSL is lost. WSL left running through a sign-out would lose access to the Windows drives and programs. To avoid the restart, turn off the `startup` trigger or `keepalive`; WSL then doesn't run while you are signed out.

**A WSL update can end your open WSL sessions and services,** at sign-in or on wake, when there is a new version. To update by hand instead, turn off `update`.

## Requirements

- WSL2 with systemd on (`[boot]` `systemd=true` in `/etc/wsl.conf`) and Windows interop on, which is the default
- Python 3.11 or later, with nothing else to install

## Install

In a normal terminal of the WSL distro you want to use (not in tmux or a service), run from the tool's folder:

```bash
./setup-bridge install
```

By default, install and uninstall each show one Windows administrator prompt.

**Keep the tool's folder in place until you uninstall.** The installed targets are links into it. To move or delete the folder, uninstall first.

To undo everything, also after an interrupted install:

```bash
./setup-bridge uninstall
```

## Use

Attach your unit to one or more targets and enable it with `systemctl --user enable`:

```ini
[Service]
Type=oneshot
ExecStart=/path/to/your-script

[Install]
WantedBy=windows-unlock.target windows-resume.target
```

It runs each time the event happens. To try it without the event, run `systemctl --user start windows-unlock.target`.

There are no targets for sign-out and shutdown. A sign-out stops your units, so use `ExecStop=`, and keep it short: WSL doesn't wait long. When Windows shuts down, it can end WSL before any `ExecStop=` runs. Windows offers no trigger before sleep. For schedules, use systemd timers.

### Settings

Everything is on by default. To change something, copy `config.example.toml`, which explains every setting, to `config.toml` and edit it. Then uninstall and install again.

- `[triggers]` turns single triggers off.
- `[tasks]` sets the Task Scheduler folder, and turns `keepalive` and `update` off.
- `[on_battery]` sets which tasks run on battery; all do by default. A task that is off there doesn't start on battery and ends when the computer switches to it. With `keepalive` or `hold` off, WSL and your services may stop on battery.
- `[[event_rule]]` adds a trigger on event-log entries, by source, event ID or an XPath query.

### Logs

Each event adds one "Reached target" line to your journal:

```bash
journalctl --user -u 'windows-*.target' --grep 'Reached target' -f
```

The Windows side is in each task's history in Task Scheduler, once you turn on "Enable All Tasks History" there.

## Guarantees

- A failed install is undone. If it had started on the Windows tasks, that can take a second administrator prompt; if you decline it, run uninstall to finish. Install never replaces an existing Windows task.
- Uninstall reverses exactly what install did, whatever the settings now say. It leaves any Windows task that this install didn't create, even one with the same name. If a step fails, it finishes the others, says what failed and exits with 1; run it again to finish.
- Linger, which keeps your systemd user services running without a login, is turned on only if it was off, and turned off again only in that case.

## Security

- An administrator prompt appears only when a task needs it: the ones that run while nobody is signed in, and the WSL update.
- Only the WSL update runs with administrator rights. All other tasks have your normal rights.
- No password is stored, and nothing but the WSL update uses the network.
- An event rule can fire on any entry that matches, and some logs can be written to by any program. The entry's content is never passed to your units.

## Known limits

- With Windows' Fast Startup on, turning the computer on after "Shut down" may not count as a startup for Task Scheduler. The startup target and the hold from boot may then not start until you restart. To avoid that, turn Fast Startup off.
- Linux GUI windows (WSLg) don't show when WSL was started before you signed in, until WSL restarts. Save your work, run `wsl --shutdown` in Windows, then start the task "Start WSL2" in Task Scheduler.
- Whether your services can reach Windows drives and programs while nobody is signed in is up to Windows and WSL.

## License

MIT; see [LICENSE](LICENSE).
