# wsl2-systemd-windows-bridge

Lets systemd in WSL2 replace Windows Task Scheduler. Each Windows trigger you
would use in Task Scheduler (lock, unlock, logon, wake, idle, Remote Desktop
connect, an event-log entry, ...) starts a matching systemd user target in
WSL, so your own units run on it with a plain `WantedBy=`. It also keeps WSL
running from logon, so those units and any other user services are up.

| Target | Task | Task Scheduler trigger |
|---|---|---|
| `windows-startup.target` | On Startup | At startup (before anyone signs in) |
| `windows-logon.target` | On Logon | At log on |
| `windows-lock.target` | On Lock | On workstation lock |
| `windows-unlock.target` | On Unlock | On workstation unlock |
| `windows-connect-local.target` | On Local Connect | On connection to user session (local) |
| `windows-disconnect-local.target` | On Local Disconnect | On disconnect from user session (local) |
| `windows-connect-remote.target` | On Remote Connect | On connection to user session (remote) |
| `windows-disconnect-remote.target` | On Remote Disconnect | On disconnect from user session (remote) |
| `windows-idle.target` | On Idle | On idle |
| `windows-resume.target` | On Resume | On an event: wake from sleep |
| `windows-event-<name>.target` | On Event \<name\> | On an event: your own rules in `config.toml` |

The tasks that keep WSL running are "Start WSL2" and "Update WSL2".

The rest of Task Scheduler is covered by systemd itself:

- **On a schedule:** systemd timers (`OnCalendar=`).
- **Sign-out and shutdown:** both end WSL, which shuts systemd down normally,
  so use `ExecStop=` on a running service.

There is no trigger for going to sleep: Task Scheduler cannot run anything
before sleep either.

## Requirements

WSL2 with systemd enabled (`[boot] systemd=true` in `/etc/wsl.conf`) and
interop on (the default). WSL1 is not supported.

## Configuration

Everything is enabled by default and `config.toml` is optional. To change
something, copy `config.example.toml` to `config.toml` and edit it:

- `[triggers]` turns individual triggers off.
- `[tasks]` sets the Task Scheduler folder (default
  `\wsl2-systemd-windows-bridge\`), the distro, and the tasks that keep WSL
  running, with an optional `wsl --update` before it starts.
- `[[event_rule]]` adds your own event-log triggers, by log plus source
  and/or event ID, or an XPath query.

## Install

```bash
./setup-bridge.py install
./setup-bridge.py uninstall
```

Install links the targets, turns on linger, and creates one Windows task per
trigger and rule (plus the keep-alive tasks) in the Task Scheduler folder.
Uninstall undoes exactly what install did. To apply a changed `config.toml`,
uninstall, then install again.

- With the `startup` trigger or `update = true` (both on by default), install
  and uninstall show one UAC prompt: only an administrator can create a task
  that runs before sign-in or with highest privileges.
- Install refuses to replace an existing task with the same name.
- Linger is turned on only if it was off, and turned off on uninstall only if
  install turned it on.

## Reacting to a trigger

Add the targets to your unit's `[Install]` section and enable it:

```ini
[Service]
Type=oneshot
ExecStart=/path/to/your-script

[Install]
WantedBy=windows-unlock.target windows-resume.target
```

Your unit runs every time the trigger fires. To try it without locking the
screen: `systemctl --user start windows-unlock.target`.

## Logs

One line per trigger firing:

```bash
journalctl --user -u 'windows-*.target' --grep 'Reached target' -f
```

Each firing logs "Reached target" and then "Stopped target" (the target
resets so the next firing is logged too); the filter keeps the first. To see
your own units alongside, use `-u 'windows-*.target' -u your-unit.service -f`
without the filter. The Windows side is in Task Scheduler's history for each
task.

## Tests

```bash
python3 -m unittest discover -s tests
```
