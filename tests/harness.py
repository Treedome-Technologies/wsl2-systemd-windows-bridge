"""Runs the tool as a black box on a simulated computer and shows what it did.

A `Sandbox` is a temporary copy of the tool folder, a temporary home, and a `PATH` that holds only
stand-ins (`fake_programs.py`), so no test reaches the real systemd or Windows. The copy holds
`setup-bridge`, `src/`, `units/` and `config.example.toml`.

The interface the stand-ins accept, beyond what the requirements say:

- `systemctl --user link <absolute path>`, `systemctl --user stop <target>` and
  `systemctl --user disable <target>`. On a target that isn't linked, `stop` exits 5 with
  "Unit <target> not loaded." and `disable` exits 1 with "Unit <target> does not exist".
- `loginctl show-user <user> --property=Linger --value` (prints `yes` or `no`),
  `loginctl enable-linger <user>` and `loginctl disable-linger <user>`. Without the user they fail,
  as in a WSL shell, which is in no logind session.
- `pkill --euid <uid> --exact --full '/usr/bin/sleep infinity 0'`, which exits 1 without a word when
  there is no hold to end.
- `wslpath -u 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'`; the path it
  prints is the PowerShell the tool runs. It is not on `PATH`.
- `<powershell> -NoProfile -NonInteractive -Command <fixed bootstrap>`, the script on standard
  input, UTF-8 both ways, CRLF line ends in the output. A script is one of four kinds:
  - identity holds `WindowsIdentity]::GetCurrent()` and prints the user name, then the SID;
  - probe holds `GetTask(`, the folder and each task name in single quotes, and prints `no-folder`
    or one `exists:<task name>` line per task found;
  - create holds one `Register-ScheduledTask -TaskPath '<folder>' -TaskName '<name>' -Xml @'`, the
    XML on its own lines and `'@` per task;
  - remove holds, per task, `Get-ScheduledTask -TaskPath '<folder>' -TaskName '<name>'`, then
    `.Source -eq '<source>'`, then `Unregister-ScheduledTask`, and prints `kept:<name>` for a task
    with another source; and `DeleteFolder(` only when install created the folder.
- Create and remove may be elevated: the script on standard input then holds `-Verb RunAs` and the
  real script as `FromBase64String('<base64 of UTF-8>')`. A failure prints its error text on
  standard output and exits 1.

An install runs identity, probe, the systemd changes, then create. Every call has a label to look
it up or make it fail by: `identity`, `probe`, `create`, `remove`, `wslpath`, `show-user`,
`enable-linger`, `disable-linger`, or the systemctl action and the unit, such as
`link windows-lock.target`.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from task_xml import Task

################################################################################
# Globals
################################################################################

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = "setup-bridge"
TOOL_PARTS = (LAUNCHER, "src", "units", "config.example.toml")

TRIGGERS = (
    "startup",
    "logon",
    "lock",
    "unlock",
    "connect-local",
    "disconnect-local",
    "connect-remote",
    "disconnect-remote",
    "idle",
    "resume",
)
BATTERY_KEYS = (*TRIGGERS, "keepalive", "hold", "update")
KEEPALIVE = "Start WSL2"
BOOT_HOLD = "Start WSL2 At Startup"
SIGN_OUT = "Restart WSL2 After Sign-out"
UPDATE = "Update WSL2"
FOLDER = "\\wsl2-systemd-windows-bridge\\"

DISTRO = "Example-Distro"
USER = r"EXAMPLE\user"
SID = "S-1-5-21-111-222-333-1001"
REASON = "made-up failure: ünexpected"
STATUS = 37

FAKES = ("systemctl", "loginctl", "pkill", "wslpath")
TRIPWIRES = ("powershell.exe", "wsl.exe", "schtasks.exe", "cmd.exe", "sudo", "git", "curl")
REAL_PROGRAM = re.compile(r"/(?:systemctl|loginctl|pkill|wslpath|sudo)\b|/mnt/\w")
CHANGES = (
    "link ",
    "stop ",
    "disable ",
    "enable-linger",
    "disable-linger",
    "create",
    "remove",
    "pkill",
)

Config = dict[str, object]
World = dict[str, Any]


@dataclass(frozen=True)
class Call:
    """Call

    One recorded call of a stand-in. `record` and `generated` show the install record and the
    generated targets as they were when the call was made.
    """

    program: str
    arguments: list[str]
    label: str
    stdin: str
    script: str
    elevated: bool
    record: str | None
    generated: list[str]
    status: int
    out: str
    err: str


@dataclass(frozen=True)
class Run:
    """Run

    The outcome of running the tool once.
    """

    status: int
    out: str
    err: str
    calls: list[Call]

    @property
    def labels(self) -> list[str]:
        """labels

        Lists the calls in order.

        Returns:
            list[str]: One label per call.
        """
        return [call.label for call in self.calls]

    @property
    def changes(self) -> list[str]:
        """changes

        Lists the calls that change something, in order.

        Returns:
            list[str]: One label per changing call.
        """
        return [label for label in self.labels if label.startswith(CHANGES)]

    def call(self, label: str) -> Call:
        """call

        Finds the only call with a label.

        Args:
            label (str): The call's label.

        Returns:
            Call: The call.
        """
        found = [call for call in self.calls if call.label == label]
        assert len(found) == 1, f"expected one {label!r} call, got {len(found)}: {self.labels}"
        return found[0]


################################################################################
# Functions
################################################################################


def trigger_target(trigger: str) -> str:
    """trigger_target

    Names the target of a built-in trigger.

    Args:
        trigger (str): The trigger's name.

    Returns:
        str: The target's file name.
    """
    return f"windows-{trigger}.target"


def rule_target(name: str) -> str:
    """rule_target

    Names the target of an event rule.

    Args:
        name (str): The rule's name.

    Returns:
        str: The target's file name.
    """
    return f"windows-event-{name}.target"


def rule(name: object = "example", **settings: object) -> Config:
    """rule

    Builds a valid event rule. A setting given as None is left out.

    Args:
        name (object): The rule's name.
        **settings (object): Settings to add or replace.

    Returns:
        Config: The rule's settings.
    """
    merged: Config = {"name": name, "log": "Application", "id": 1000} | settings
    if "query" in settings and "id" not in settings:
        del merged["id"]
    return {key: value for key, value in merged.items() if value is not None}


def only(*triggers: str, **others: object) -> Config:
    """only

    Builds a configuration with just the named triggers on, and keep-alive and update off.

    Args:
        *triggers (str): The triggers to leave on.
        **others (object): `keepalive` or `update` to turn on, `event_rule` for rules.

    Returns:
        Config: The configuration.
    """
    rules = others.pop("event_rule", [])
    return {
        "triggers": {trigger: trigger in triggers for trigger in TRIGGERS},
        "tasks": {"keepalive": False, "update": False} | others,
        "event_rule": rules,
    }


def toml_value(value: object) -> str:
    """toml_value

    Writes one value as TOML, with every control character escaped.

    Args:
        value (object): A boolean, number, string, list or table.

    Returns:
        str: The TOML text.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return (
            '"'
            + "".join(
                f"\\u{ord(c):04x}" if ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 else c for c in escaped
            )
            + '"'
        )
    if isinstance(value, Mapping):
        return "{" + ", ".join(f"{key} = {toml_value(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    return repr(value)


def to_toml(config: Config) -> str:
    """to_toml

    Writes a configuration as TOML.

    Args:
        config (Config): The configuration.

    Returns:
        str: The file's text.
    """
    return "".join(f"{key} = {toml_value(value)}\n" for key, value in config.items())


def install_labels(triggers: Iterable[str], rules: Iterable[str] = ()) -> list[str]:
    """install_labels

    Lists the link calls of an install.

    Args:
        triggers (Iterable[str]): The enabled built-in triggers.
        rules (Iterable[str]): The event rules' names.

    Returns:
        list[str]: One label per target.
    """
    names = [trigger_target(t) for t in triggers] + [rule_target(r) for r in rules]
    return [f"link {name}" for name in names]


def refuse_real_programs(files: Iterable[Path]) -> None:
    """refuse_real_programs

    Fails the test before it runs code that could get past the stand-ins by an absolute path.

    Args:
        files (Iterable[Path]): The tool's Python files.
    """
    for file in files:
        found = REAL_PROGRAM.findall(file.read_text("utf-8"))
        if found:
            pytest.fail(f"{file.name} names a real program by its path: {found}", False)


class Sandbox:
    """Sandbox

    A tool folder and a simulated computer of its own.
    """

    def __init__(self, base: Path, *, with_tool: bool = True, folder: str = "tool") -> None:
        """__init__

        Builds the simulated computer and copies the tool.

        Args:
            base (Path): An empty folder to build in.
            with_tool (bool): Whether to copy the tool; off for the harness's own tests.
            folder (str): The tool folder's name.
        """
        self.base = base
        self.tool = base / folder
        self.home = base / "home"
        self.units = self.home / ".config" / "systemd" / "user"
        self.elsewhere = base / "elsewhere"
        self.programs = base / "programs"
        self.world = base / "world"
        self.powershell = base / "drives" / "c" / "Windows" / "powershell.exe"
        for path in (self.tool, self.units, self.elsewhere, self.programs, self.world):
            path.mkdir(parents=True)
        (base / "temp").mkdir()
        self.powershell.parent.mkdir(parents=True)
        self._seen = 0
        self._write_programs()
        self.state = {
            "linger": False,
            "folders": {"\\": {"Someone Else's Task": "<Task/>"}},
            "active": [],
            "holds": 0,
            "hidden": [],
            "identity": [USER, SID],
        }
        self.clear_faults()
        if with_tool:
            self._copy_tool()

    def _write_programs(self) -> None:
        """_write_programs

        Writes the wrapper scripts that make up the tool's whole `PATH`, and PowerShell's.
        """
        python = shlex.quote(sys.executable)
        load = f"import sys; sys.path.insert(0, {str(ROOT / 'tests')!r}); import fake_programs"
        fake = shlex.quote(f"{load}; sys.exit(fake_programs.run())")
        world = shlex.quote(str(self.world))
        scripts = {self.programs / "python3": f'{python} "$@"'}
        for name in (*FAKES, *TRIPWIRES):
            scripts[self.programs / name] = f'{python} -I -S -c {fake} {world} {name} "$@"'
        scripts[self.powershell] = f'{python} -I -S -c {fake} {world} powershell "$@"'
        for path, command in scripts.items():
            path.write_text(f"#!/bin/sh\nexec {command}\n", "utf-8")
            path.chmod(0o755)
        (self.world / "powershell-path").write_text(str(self.powershell), "utf-8")
        (self.world / "tool-path").write_text(str(self.tool), "utf-8")
        (self.world / "calls.jsonl").touch()

    def _copy_tool(self) -> None:
        """_copy_tool

        Copies the tool's files, or fails the test when one is missing.
        """
        missing = [name for name in TOOL_PARTS if not (ROOT / name).exists()]
        if missing:
            pytest.fail(f"the tool is incomplete: {ROOT} has no {', '.join(missing)}", False)
        for name in TOOL_PARTS:
            if (ROOT / name).is_dir():
                skip = shutil.ignore_patterns("__pycache__")
                shutil.copytree(ROOT / name, self.tool / name, ignore=skip)
            else:
                shutil.copy2(ROOT / name, self.tool / name)
        refuse_real_programs([self.tool / LAUNCHER, *(self.tool / "src").rglob("*.py")])

    @property
    def state(self) -> World:
        """state

        The simulated computer: linger, task folders, active targets and the Windows user.

        Returns:
            World: A fresh copy; assign it back to change the computer.
        """
        state: World = json.loads((self.world / "state.json").read_text("utf-8"))
        return state

    @state.setter
    def state(self, value: World) -> None:
        """state

        Replaces the simulated computer.

        Args:
            value (World): The new state.
        """
        (self.world / "state.json").write_text(json.dumps(value), "utf-8")

    @property
    def record(self) -> Path:
        """record

        Locates the install record.

        Returns:
            Path: The file, whether or not it exists.
        """
        return self.tool / "install-state.json"

    @property
    def generated(self) -> Path:
        """generated

        Locates the folder of generated targets.

        Returns:
            Path: The folder, whether or not it exists.
        """
        return self.tool / "generated"

    @property
    def config(self) -> Path:
        """config

        Locates the configuration.

        Returns:
            Path: The file, whether or not it exists.
        """
        return self.tool / "config.toml"

    def environment(self, **changes: str | None) -> dict[str, str]:
        """environment

        Builds the tool's whole environment. Coverage measurement passes through.

        Args:
            **changes (str | None): Variables to set, or to leave out when None.

        Returns:
            dict[str, str]: The environment.
        """
        variables: dict[str, str | None] = {
            key: value for key, value in os.environ.items() if key.startswith(("COV_", "COVERAGE_"))
        }
        variables |= {
            "PATH": str(self.programs),
            "HOME": str(self.home),
            "USER": "example",
            "LOGNAME": "example",
            "LANG": "C.UTF-8",
            "TMPDIR": str(self.base / "temp"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "WSL_DISTRO_NAME": DISTRO,
        }
        variables |= changes
        return {key: value for key, value in variables.items() if value is not None}

    def execute(self, command: list[str], **changes: str | None) -> Run:
        """execute

        Runs a command in the sandbox's environment, in a folder unrelated to the tool.

        Args:
            command (list[str]): The program and its arguments.
            **changes (str | None): Changes to the environment.

        Returns:
            Run: The outcome and the calls it made.
        """
        done = subprocess.run(
            command,
            cwd=self.elsewhere,
            env=self.environment(**changes),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=120,
            check=False,
        )
        lines = (self.world / "calls.jsonl").read_text("utf-8").splitlines()
        calls = [Call(**json.loads(line)) for line in lines[self._seen :]]
        self._seen = len(lines)
        return Run(done.returncode, done.stdout.decode(), done.stderr.decode(), calls)

    def run(self, *arguments: str, **changes: str | None) -> Run:
        """run

        Runs the tool, and checks that it stays within the interface and doesn't crash.

        Args:
            *arguments (str): The command line.
            **changes (str | None): Changes to the environment.

        Returns:
            Run: The outcome and the calls it made.
        """
        done = self.execute([str(self.tool / LAUNCHER), *arguments], **changes)
        strange = [(c.program, c.arguments, c.err) for c in done.calls if "unsupported" in c.err]
        assert not strange, f"calls outside the interface: {strange}"
        if done.status >= 0:
            assert "Traceback" not in done.err, done.err
        assert not list(self.elsewhere.iterdir()), "the tool wrote to the current directory"
        return done

    def install(self, config: Config | str | None = None, status: int = 0) -> Run:
        """install

        Runs install and checks its exit status.

        Args:
            config (Config | str | None): A configuration to write first, if any.
            status (int): The exit status to expect.

        Returns:
            Run: The outcome and the calls it made.
        """
        if config is not None:
            self.configure(config)
        done = self.run("install")
        assert done.status == status, done.err
        return done

    def uninstall(self, status: int = 0) -> Run:
        """uninstall

        Runs uninstall and checks its exit status.

        Args:
            status (int): The exit status to expect.

        Returns:
            Run: The outcome and the calls it made.
        """
        done = self.run("uninstall")
        assert done.status == status, done.err
        return done

    def configure(self, config: Config | str) -> None:
        """configure

        Writes the configuration.

        Args:
            config (Config | str): The settings, or the file's text.
        """
        text = config if isinstance(config, str) else to_toml(config)
        self.config.write_text(text, "utf-8")

    def fault(self, label: str, mode: str = "fail", text: str = REASON) -> None:
        """fault

        Makes every later call with a label go wrong.

        Args:
            label (str): The call's label.
            mode (str): `fail` fails without doing anything, `fail-after` fails with the work done,
                `partial` fails after the first task. `kill`, `kill-partial` and `kill-after` kill
                the tool before, during and after the work; `interrupt` sends Ctrl+C after it.
            text (str): The error text.
        """
        path = self.world / "faults.json"
        faults = json.loads(path.read_text("utf-8"))
        faults[label] = {"mode": mode, "text": text, "status": STATUS}
        path.write_text(json.dumps(faults), "utf-8")

    def clear_faults(self) -> None:
        """clear_faults

        Makes every call work again.
        """
        (self.world / "faults.json").write_text("{}", "utf-8")

    def links(self) -> dict[str, str]:
        """links

        Lists the units linked into the user manager.

        Returns:
            dict[str, str]: Unit name to the path it links to.
        """
        return {path.name: str(path.readlink()) for path in self.units.iterdir()}

    def tasks(self, folder: str = FOLDER) -> dict[str, Task]:
        """tasks

        Reads the tasks in a Task Scheduler folder.

        Args:
            folder (str): The folder, with a backslash at both ends.

        Returns:
            dict[str, Task]: Task name to its definition; empty without the folder.
        """
        found = self.state["folders"].get(folder, {})
        return {name: Task(name, xml) for name, xml in found.items() if xml != "<Task/>"}

    def tool_files(self) -> dict[str, bytes]:
        """tool_files

        Reads every file in the tool folder, and notes its folders.

        Returns:
            dict[str, bytes]: Relative path to content; a folder maps to nothing.
        """
        return {
            str(path.relative_to(self.tool)): path.read_bytes() if path.is_file() else b""
            for path in sorted(self.tool.rglob("*"))
            if "__pycache__" not in path.parts
        }

    def snapshot(self) -> World:
        """snapshot

        Captures everything an install may change, to compare before and after.

        Returns:
            World: The simulated computer, the linked units and the tool folder's files.
        """
        return {"state": self.state, "links": self.links(), "files": self.tool_files()}
