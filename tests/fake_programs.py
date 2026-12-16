"""Stand-ins for the programs the tool runs, backed by a small simulated computer.

Each stand-in is a wrapper script that calls `run` with `<world> <program> [argument...]`.
`<world>` is a folder outside the tool folder with:

- `state.json`: the simulated computer (linger, Task Scheduler folders and tasks, active targets,
  the Windows user). Linked targets are real symbolic links in the temporary home's systemd user
  unit folder.
- `calls.jsonl`: one line per call, written before any interruption takes effect.
- `faults.json`: what to do to a call, keyed by the call's label (see `label_systemctl` and
  `powershell_kind`).

Anything outside the interface described in `harness.py` fails and is marked as unsupported.
"""

import base64
import getpass
import json
import os
import re
import signal
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, NamedTuple

################################################################################
# Globals
################################################################################

State = dict[str, Any]

POWERSHELL_PATH = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
TASK_NAMESPACE = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
REGISTER = re.compile(
    r"Register-ScheduledTask -TaskPath '([^']*)' -TaskName '([^']*)' -Xml @'\r?\n(.*?)\r?\n'@",
    re.DOTALL,
)
REMOVAL = re.compile(
    r"Get-ScheduledTask -TaskPath '([^']*)' -TaskName '([^']*)'[^\n]*?"
    r"\.Source -eq '([^']*)'[^\n]*?Unregister-ScheduledTask"
)
HOLD = "/usr/bin/sleep infinity 0"
ENCODED_SCRIPT = re.compile(r"FromBase64String\('([A-Za-z0-9+/=]*)'\)")
UNSUPPORTED = 64


class Reply(NamedTuple):
    """Reply

    What a stand-in prints and the status it exits with.
    """

    status: int = 0
    out: str = ""
    err: str = ""


class Script(NamedTuple):
    """Script

    A PowerShell script as Windows would run it, with the elevation wrapper taken off.
    """

    kind: str
    elevated: bool
    text: str


################################################################################
# Functions
################################################################################


def unsupported(reason: str) -> Reply:
    """unsupported

    Builds the reply to a call the interface doesn't have.

    Args:
        reason (str): What is wrong with the call.

    Returns:
        Reply: A failure with the status reserved for unsupported calls.
    """
    return Reply(UNSUPPORTED, "", f"unsupported call: {reason}\n")


def powershell_kind(text: str) -> str:
    """powershell_kind

    Recognizes what a script does from its content.

    Args:
        text (str): The script.

    Returns:
        str: `create`, `remove`, `identity`, `probe` or `unknown`.
    """
    if "Unregister-ScheduledTask" in text:
        return "remove"
    if "Register-ScheduledTask" in text:
        return "create"
    if "WindowsIdentity]::GetCurrent()" in text:
        return "identity"
    if "GetTask(" in text:
        return "probe"
    return "unknown"


def unwrap(text: str) -> Script:
    """unwrap

    Takes the real script out of an elevated one.

    Args:
        text (str): The script given on standard input.

    Returns:
        Script: The script Windows would run, its kind, and whether it runs elevated.
    """
    if "-Verb RunAs" not in text:
        return Script(powershell_kind(text), False, text)
    found = ENCODED_SCRIPT.findall(text)
    if len(found) != 1:
        return Script("unknown", True, "")
    inner = base64.b64decode(found[0], validate=True).decode("utf-8")
    return Script(powershell_kind(inner), True, inner)


def folder_asked(text: str) -> str:
    """folder_asked

    Finds the task folder a probe looks in: the longest folder path it names.

    Args:
        text (str): The probe script.

    Returns:
        str: The folder with a backslash at both ends, or the root folder.
    """
    named = re.findall(r"GetFolder\(\s*'([^']*)'", text) + re.findall(r"'(\\[^']*)'", text)
    folders = ["\\" + name.strip("\\") + "\\" for name in named if name.strip("\\")]
    return max(folders, key=len, default="\\")


def answer_probe(state: State, script: Script) -> Reply:
    """answer_probe

    Lists the tasks named in the probe that are already in its folder, in the probe's order, apart
    from those that Windows hides from an unelevated user.

    Args:
        state (State): The simulated computer.
        script (Script): The probe.

    Returns:
        Reply: `no-folder`, or one `exists:` line per task found.
    """
    tasks = state["folders"].get(folder_asked(script.text))
    if tasks is None:
        return Reply(0, "no-folder\r\n")
    names = dict.fromkeys(re.findall(r"'([^']*)'", script.text))
    seen = tasks.keys() - set(state["hidden"])
    return Reply(0, "".join(f"exists:{name}\r\n" for name in names if name in seen))


def needs_elevation(xml: str) -> bool:
    """needs_elevation

    Tells whether Windows lets only an administrator manage a task.

    Args:
        xml (str): The task definition.

    Returns:
        bool: True for a task with logon type `S4U` or the highest run level.
    """
    root = ET.fromstring(xml)
    logon = root.findtext(f".//{TASK_NAMESPACE}LogonType")
    level = root.findtext(f".//{TASK_NAMESPACE}RunLevel")
    return logon == "S4U" or level == "HighestAvailable"


def create_tasks(state: State, script: Script, limit: int | None) -> Reply:
    """create_tasks

    Registers the script's tasks one by one, stopping at the first error as the script does.

    Args:
        state (State): The simulated computer, changed in place.
        script (Script): The create script.
        limit (int | None): Register at most this many tasks, or all of them for None.

    Returns:
        Reply: Success, or the error Windows would give.
    """
    tasks = REGISTER.findall(script.text)
    if len(tasks) != script.text.count("Register-ScheduledTask"):
        return unsupported("a task registration in another form")
    for folder, name, xml in tasks[:limit]:
        try:
            denied = needs_elevation(xml) and not script.elevated
        except ET.ParseError as error:
            return Reply(1, "", f"The task XML is malformed: {error}\n")
        if denied:
            return Reply(1, "", "Access is denied.\n")
        known = state["folders"].setdefault(folder, {})
        if name in known and "-Force" not in script.text:
            return Reply(1, "", f"Cannot create {name}: it already exists.\n")
        known[name] = xml
    return Reply(0, "created\r\n")


def remove_tasks(state: State, script: Script, limit: int | None) -> Reply:
    """remove_tasks

    Removes the script's tasks that have the source it asks for, and then the folder when the
    script asks for it and it holds nothing. Running holds go on, as on Windows.

    Args:
        state (State): The simulated computer, changed in place.
        script (Script): The remove script.
        limit (int | None): Remove at most this many tasks and keep the folder, or all for None.

    Returns:
        Reply: Success, or the error Windows would give.
    """
    folders = state["folders"]
    tasks = REMOVAL.findall(script.text)
    if not tasks or len(tasks) != script.text.count("Unregister-ScheduledTask"):
        return unsupported("a task removal in another form")
    kept = []
    for folder, name, source in tasks[:limit]:
        xml = folders.get(folder, {}).get(name)
        if xml is not None and f"<Source>{source}</Source>" not in xml:
            kept.append(name)
            continue
        if xml is not None and needs_elevation(xml) and not script.elevated:
            return Reply(1, "", "Access is denied.\n")
        folders.get(folder, {}).pop(name, None)
    folder = tasks[0][0]
    if limit is None and "DeleteFolder(" in script.text and folder in folders:
        inside = [other for other in folders if other != folder and other.startswith(folder)]
        if not folders[folder] and not inside and folder != "\\":
            del folders[folder]
    return Reply(0, "".join(f"kept:{name}\r\n" for name in kept))


def run_powershell(state: State, script: Script, limit: int | None = None) -> Reply:
    """run_powershell

    Carries out a script on the simulated computer.

    Args:
        state (State): The simulated computer, changed in place.
        script (Script): The script.
        limit (int | None): Stop after this many tasks, for a run that fails halfway.

    Returns:
        Reply: What the script prints and its status.
    """
    if script.kind == "identity" and not script.elevated:
        return Reply(0, "".join(f"{line}\r\n" for line in state["identity"]))
    if script.kind == "probe" and not script.elevated:
        return answer_probe(state, script)
    if script.kind == "create":
        return create_tasks(state, script, limit)
    if script.kind == "remove":
        return remove_tasks(state, script, limit)
    return unsupported("an unknown script, or one that must not be elevated")


def unit_folder() -> Path:
    """unit_folder

    Finds where systemd keeps the user's linked units.

    Returns:
        Path: The folder inside the temporary home.
    """
    return Path(os.environ["HOME"]) / ".config" / "systemd" / "user"


def label_systemctl(arguments: list[str]) -> str:
    """label_systemctl

    Names a systemctl call, such as `link windows-lock.target`.

    Args:
        arguments (list[str]): The arguments after the program name.

    Returns:
        str: The action and the unit's file name, or `unknown`.
    """
    if len(arguments) != 3 or arguments[0] != "--user":
        return "unknown"
    return f"{arguments[1]} {arguments[2].rsplit('/', 1)[-1]}"


def run_systemctl(state: State, arguments: list[str]) -> Reply:
    """run_systemctl

    Links, stops or disables one unit, with systemd's own statuses and messages.

    Args:
        state (State): The simulated computer, changed in place.
        arguments (list[str]): The arguments after the program name.

    Returns:
        Reply: What systemctl prints and its status.
    """
    if len(arguments) != 3 or arguments[0] != "--user":
        return unsupported("systemctl")
    action, unit = arguments[1:]
    if action == "link":
        if not unit.startswith("/"):
            return unsupported("a link without an absolute path")
        if not Path(unit).is_file():
            return Reply(1, "", f"Failed to link unit: File {unit} does not exist.\n")
        link = unit_folder() / Path(unit).name
        link.unlink(missing_ok=True)
        link.symlink_to(unit)
        return Reply(0, "", f"Created symlink '{link}' -> '{unit}'.\n")
    link = unit_folder() / unit
    if action == "stop":
        if not link.exists():
            return Reply(5, "", f"Failed to stop {unit}: Unit {unit} not loaded.\n")
        state["active"] = [name for name in state["active"] if name != unit]
        return Reply()
    if action == "disable":
        if not link.is_symlink():
            return Reply(1, "", f"Failed to disable unit: Unit {unit} does not exist\n")
        link.unlink()
        return Reply(0, "", f"Removed '{link}'.\n")
    return unsupported("systemctl")


def run_loginctl(state: State, arguments: list[str]) -> Reply:
    """run_loginctl

    Shows or changes linger.

    Args:
        state (State): The simulated computer, changed in place.
        arguments (list[str]): The arguments after the program name.

    Returns:
        Reply: What loginctl prints and its status.
    """
    if arguments in (["enable-linger"], ["disable-linger"]):
        # A WSL shell runs outside every logind session, so logind can't tell whose linger is meant.
        return Reply(1, "", "Could not enable linger: No such device or address\n")
    if arguments in (["enable-linger", getpass.getuser()], ["disable-linger", getpass.getuser()]):
        state["linger"] = arguments[0] == "enable-linger"
        return Reply()
    shows_linger = len(arguments) == 4 and arguments[0] == "show-user" and arguments[1] != ""
    if shows_linger and sorted(arguments[2:]) == ["--property=Linger", "--value"]:
        return Reply(0, "yes\n" if state["linger"] else "no\n")
    return unsupported("loginctl")


def run_pkill(state: State, arguments: list[str]) -> Reply:
    """run_pkill

    Ends every running hold.

    Args:
        state (State): The simulated computer, changed in place.
        arguments (list[str]): The arguments after the program name.

    Returns:
        Reply: Success, or status 1 without a word when there is no hold, as from pkill.
    """
    if arguments != ["--euid", str(os.geteuid()), "--exact", "--full", HOLD]:
        return unsupported("pkill")
    found, state["holds"] = state["holds"], 0
    return Reply(0 if found else 1)


def perform(
    world: Path, state: State, program: str, arguments: list[str], script: Script, limit: int | None
) -> Reply:
    """perform

    Sends a call to the stand-in for its program.

    Args:
        world (Path): The folder of the simulated computer.
        state (State): The simulated computer, changed in place.
        program (str): The program's name.
        arguments (list[str]): The arguments after the program name.
        script (Script): The PowerShell script, or an empty one for other programs.
        limit (int | None): How many tasks a PowerShell run gets through before it stops.

    Returns:
        Reply: What the program prints and its status.
    """
    if program == "powershell":
        fixed = ["-NoProfile", "-NonInteractive", "-Command"]
        if len(arguments) != 4 or arguments[:3] != fixed:
            return unsupported("powershell.exe with other arguments")
        return run_powershell(state, script, limit)
    if program == "systemctl":
        return run_systemctl(state, arguments)
    if program == "loginctl":
        return run_loginctl(state, arguments)
    if program == "pkill":
        return run_pkill(state, arguments)
    if program == "wslpath" and arguments == ["-u", POWERSHELL_PATH]:
        return Reply(0, (world / "powershell-path").read_text("utf-8") + "\n")
    return unsupported(program)


def interrupt_tool(name: str) -> None:
    """interrupt_tool

    Sends a signal to the tool, and only when the caller really is the tool.

    Args:
        name (str): The signal's name.
    """
    parent = os.getppid()
    if b"setup-bridge" in Path(f"/proc/{parent}/cmdline").read_bytes():
        os.kill(parent, signal.Signals[name])


def read_optional(path: Path) -> str | None:
    """read_optional

    Reads a file that may not be there.

    Args:
        path (Path): The file.

    Returns:
        str | None: Its text, or None without the file.
    """
    return path.read_text("utf-8", "replace") if path.is_file() else None


def main(world: Path, program: str, arguments: list[str]) -> int:
    """main

    Carries out one call, records it and applies the fault set for it, if any.

    Args:
        world (Path): The folder of the simulated computer.
        program (str): The program's name.
        arguments (list[str]): The arguments after the program name.

    Returns:
        int: The exit status.
    """
    state: State = json.loads((world / "state.json").read_text("utf-8"))
    faults = json.loads((world / "faults.json").read_text("utf-8"))
    tool = Path((world / "tool-path").read_text("utf-8"))
    stdin = sys.stdin.buffer.read().decode("utf-8") if program == "powershell" else ""
    script = unwrap(stdin) if program == "powershell" else Script("", False, "")
    label = {
        "powershell": script.kind,
        "systemctl": label_systemctl(arguments),
        "loginctl": arguments[0] if arguments else "unknown",
        "pkill": "pkill",
    }.get(program, program)
    generated = tool / "generated"
    call = {
        "program": program,
        "arguments": arguments,
        "label": label,
        "stdin": stdin,
        "script": script.text,
        "elevated": script.elevated,
        "record": read_optional(tool / "install-state.json"),
        "generated": sorted(p.name for p in generated.iterdir()) if generated.is_dir() else [],
    }
    fault = faults.get(label, {"mode": "none"})
    mode = fault["mode"]
    reply = Reply()
    if mode not in ("fail", "kill"):
        limit = 1 if mode in ("partial", "kill-partial") else None
        reply = perform(world, state, program, arguments, script, limit)
    if mode in ("fail", "fail-after", "partial"):
        text = fault["text"] + "\n"
        reply = Reply(1, text) if script.elevated else Reply(fault["status"], "", text)
    call |= {"status": reply.status, "out": reply.out, "err": reply.err}
    (world / "state.json").write_text(json.dumps(state), "utf-8")
    with (world / "calls.jsonl").open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(call) + "\n")
    if mode in ("kill", "kill-after", "kill-partial"):
        interrupt_tool("SIGKILL")
    if mode == "interrupt":
        interrupt_tool("SIGINT")
    sys.stdout.buffer.write(reply.out.encode("utf-8"))
    sys.stderr.buffer.write(reply.err.encode("utf-8"))
    return reply.status


def run() -> int:
    """run

    Starts a stand-in from a wrapper's command line. The wrapper imports this module rather than
    running it, so that Python's cached bytecode keeps the many calls quick.

    Returns:
        int: The exit status.
    """
    return main(Path(sys.argv[1]), sys.argv[2], sys.argv[3:])
