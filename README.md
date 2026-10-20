# wsl2-windows-events

Makes Windows session and power events available to systemd in WSL2. A user
service listens for them through WSL interop and starts a matching user
target, so any of your own units can run on, say, unlock or wake without
this tool knowing about them.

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

## Setup

- WSL2 with systemd enabled (`[boot] systemd=true` in `/etc/wsl.conf`) and
  interop on (the default).
- WSL has to be running to see events. To start it at Windows logon and keep
  it up, run this from a Windows Task Scheduler task triggered at logon:

  ```
  C:\Windows\System32\wsl.exe -d <distro> --exec /usr/bin/sleep infinity
  ```

## Install

```bash
./install.py install      # link the targets, enable and start the service, enable linger
./install.py uninstall    # undo exactly those steps, in reverse
```

Linger is turned on only if it was off, and turned off on uninstall only if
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
