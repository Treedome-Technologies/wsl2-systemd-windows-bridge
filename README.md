# wsl2-windows-events

Makes Windows session and power events available to systemd in WSL2. A user
service listens for them through WSL interop and starts a matching user
target, so any of your own units can run on, say, unlock or wake without
this tool knowing about them. It also sets up the Windows scheduled tasks
that start WSL at logon and on wake and keep it running.

| Target | Started when |
|---|---|
| `windows-logon.target` | a user logs on to the session (switch user, remote reconnect) |
| `windows-logoff.target` | the session is logging off |
| `windows-lock.target` | the workstation is locked |
| `windows-unlock.target` | the workstation is unlocked |
| `windows-suspend.target` | Windows is going to sleep |
| `windows-resume.target` | Windows wakes from sleep |
| `windows-shutdown.target` | Windows is shutting down (best effort) |

For the first Windows logon and for WSL starting, use `default.target`: they
happen before this service is running.

## Requirements

WSL2 with systemd enabled (`[boot] systemd=true` in `/etc/wsl.conf`) and
interop on (the default). WSL1 is not supported.

## Configuration

Everything is enabled by default and `config.toml` is optional. To change
something, copy `config.example.toml` to `config.toml` and edit it:

- `[events]` turns individual events off.
- `[tasks]` controls the Windows scheduled tasks: whether to create them,
  their Task Scheduler folder (default `\wsl2-windows-events\`) and names,
  the distro, and whether to run `wsl --update` before starting WSL.

## Install

```bash
./install.py install
./install.py uninstall
```

Install links the event targets, enables and starts the service, turns on
linger, and creates the scheduled tasks. Uninstall undoes exactly what
install did. To apply a changed `config.toml`, uninstall, then install again.

- With `update = true` (the default), install and uninstall show one UAC
  prompt, because the update task runs with highest privileges.
- Install refuses to replace an existing task with the same name.
- Linger is turned on only if it was off, and turned off on uninstall only if
  install turned it on.

## Reacting to an event

Add the targets to your unit's `[Install]` section and enable it:

```ini
[Service]
Type=oneshot
ExecStart=/path/to/your-script

[Install]
WantedBy=default.target windows-unlock.target windows-resume.target
```

Your unit runs every time the event happens. To try it without locking the
screen: `systemctl --user start windows-unlock.target`.

## Logs

```bash
journalctl --user -u wsl2-windows-events.service -f
```

## Tests

```bash
python3 -m unittest discover -s tests
```
