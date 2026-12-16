"""Checks the harness itself: only stand-ins are reachable, and they behave as described."""

import base64
import json
from pathlib import Path

import pytest
from fake_programs import POWERSHELL_PATH, TASK_NAMESPACE
from harness import (
    DISTRO,
    FAKES,
    FOLDER,
    REASON,
    SID,
    STATUS,
    TRIPWIRES,
    USER,
    Run,
    Sandbox,
    refuse_real_programs,
)

################################################################################
# Globals
################################################################################

BOOTSTRAP = ["-NoProfile", "-NonInteractive", "-Command", "bootstrap"]


################################################################################
# Functions
################################################################################


def task_xml(logon: str = "InteractiveToken") -> str:
    """task_xml

    Builds the smallest task definition the stand-in understands.

    Args:
        logon (str): The logon type.

    Returns:
        str: The definition.
    """
    namespace = TASK_NAMESPACE.strip("{}")
    principal = (
        "<RegistrationInfo><Source>example</Source></RegistrationInfo>"
        f"<Principals><Principal><LogonType>{logon}</LogonType></Principal></Principals>"
    )
    return f'<Task xmlns="{namespace}">{principal}</Task>'


def register(name: str, logon: str = "InteractiveToken", folder: str = FOLDER) -> str:
    """register

    Builds the PowerShell that creates one task.

    Args:
        name (str): The task's name.
        logon (str): The logon type.
        folder (str): The task folder.

    Returns:
        str: The statement.
    """
    command = f"Register-ScheduledTask -TaskPath '{folder}' -TaskName '{name}' -Xml @'"
    return f"{command}\n{task_xml(logon)}\n'@\n"


def elevate(script: str) -> str:
    """elevate

    Wraps a script the way an elevated run does.

    Args:
        script (str): The real script.

    Returns:
        str: The script for standard input.
    """
    encoded = base64.b64encode(script.encode()).decode()
    return f"$s = FromBase64String('{encoded}')\nStart-Process x -Verb RunAs\n"


def powershell(sandbox: Sandbox, script: str) -> Run:
    """powershell

    Feeds a script to the PowerShell stand-in.

    Args:
        sandbox (Sandbox): The sandbox.
        script (str): The script for standard input.

    Returns:
        Run: The outcome.
    """
    source = sandbox.base / "script"
    source.write_text(script, "utf-8")
    command = '"$0" "$@" < ' + f"'{source}'"
    return sandbox.execute(["/bin/sh", "-c", command, str(sandbox.powershell), *BOOTSTRAP])


################################################################################
# Tests
################################################################################


@pytest.mark.parametrize("program", [*FAKES, *TRIPWIRES, "python3"])
def test_path_resolves_to_the_stand_ins(bare_sandbox: Sandbox, program: str) -> None:
    """test_path_resolves_to_the_stand_ins

    A program looked up the way the tool does it is the stand-in's wrapper.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
        program (str): The program's name.
    """
    code = f"import shutil; print(shutil.which({program!r}))"
    done = bare_sandbox.execute(["python3", "-c", code])
    assert Path(done.out.strip()) == bare_sandbox.programs / program


def test_environment_holds_nothing_else(bare_sandbox: Sandbox) -> None:
    """test_environment_holds_nothing_else

    The tool sees one `PATH` folder, the temporary home and no way to a real user manager.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
    """
    code = "import json, os; print(json.dumps(dict(os.environ)))"
    variables = json.loads(bare_sandbox.execute(["python3", "-c", code]).out)
    assert variables["PATH"] == str(bare_sandbox.programs)
    assert variables["HOME"] == str(bare_sandbox.home)
    assert variables["WSL_DISTRO_NAME"] == DISTRO
    assert not {"XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "WSL_INTEROP"} & set(variables)


def test_wslpath_leads_to_the_stand_in(bare_sandbox: Sandbox) -> None:
    """test_wslpath_leads_to_the_stand_in

    The PowerShell path the tool gets is the stand-in, outside `PATH`.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
    """
    done = bare_sandbox.execute(["wslpath", "-u", POWERSHELL_PATH])
    assert done.out == f"{bare_sandbox.powershell}\n"
    assert "fake_programs" in bare_sandbox.powershell.read_text("utf-8")


@pytest.mark.parametrize("program", TRIPWIRES)
def test_tripwires_fail(bare_sandbox: Sandbox, program: str) -> None:
    """test_tripwires_fail

    A program the tool has no business running is recorded and refused.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
        program (str): The program's name.
    """
    done = bare_sandbox.execute([program])
    assert done.status != 0
    assert "unsupported" in done.calls[0].err


@pytest.mark.parametrize(
    ("code", "refused"),
    [
        ('run(["systemctl", "--user"])', False),
        ('run(["/usr/bin/systemctl"])', True),
        ('run(["/mnt/c/Windows/powershell.exe"])', True),
        (r'PATH = r"C:\Windows\powershell.exe"', False),
    ],
)
def test_absolute_paths_are_refused(tmp_path: Path, code: str, refused: bool) -> None:
    """test_absolute_paths_are_refused

    Code that would reach a real program by an absolute path isn't run at all.

    Args:
        tmp_path (Path): The test's temporary folder.
        code (str): A line of the tool's code.
        refused (bool): Whether the harness must refuse it.
    """
    file = tmp_path / "code.py"
    file.write_text(code, "utf-8")
    if refused:
        with pytest.raises(pytest.fail.Exception):
            refuse_real_programs([file])
    else:
        refuse_real_programs([file])


def test_identity_and_probe(bare_sandbox: Sandbox) -> None:
    """test_identity_and_probe

    The read-only scripts answer from the simulated computer.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
    """
    identity = powershell(bare_sandbox, "[X.WindowsIdentity]::GetCurrent()")
    assert identity.out.split() == [USER, SID]
    name = FOLDER.strip("\\")
    probe = f"$f = $s.GetFolder('\\{name}')\n$f.GetTask('B')\n$f.GetTask('A')"
    assert powershell(bare_sandbox, probe).out.split() == ["no-folder"]
    powershell(bare_sandbox, register("A") + register("B"))
    assert powershell(bare_sandbox, probe).out.split() == ["exists:B", "exists:A"]


def test_create_and_remove(bare_sandbox: Sandbox) -> None:
    """test_create_and_remove

    Elevated scripts are decoded, and administrator tasks need them.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
    """
    before = bare_sandbox.state
    create = register("A") + register("Ü", "S4U")
    assert "denied" in powershell(bare_sandbox, create).err
    assert list(bare_sandbox.tasks()) == ["A"]
    assert "already exists" in powershell(bare_sandbox, create).err
    remove = "".join(
        f"$t = Get-ScheduledTask -TaskPath '{FOLDER}' -TaskName '{name}'; "
        "if ($t.Source -eq 'example') { $t | Unregister-ScheduledTask }\n"
        for name in "AÜ"
    )
    assert powershell(bare_sandbox, remove.replace("example", "other")).out.split() == ["kept:A"]
    assert powershell(bare_sandbox, remove).status == 0
    assert bare_sandbox.state["folders"][FOLDER] == {}
    done = powershell(bare_sandbox, elevate(create))
    assert done.status == 0
    assert done.calls[0].elevated
    assert done.calls[0].script == create
    assert list(bare_sandbox.tasks()) == ["A", "Ü"]
    assert "denied" in powershell(bare_sandbox, remove).err
    assert powershell(bare_sandbox, elevate(remove + "$r.DeleteFolder('x')")).status == 0
    assert bare_sandbox.state == before


@pytest.mark.parametrize("script", ["", "Get-Date", "elevated"])
def test_unknown_scripts_are_refused(bare_sandbox: Sandbox, script: str) -> None:
    """test_unknown_scripts_are_refused

    A script of no known kind is refused, and so is an elevated read-only one.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
        script (str): The script, or `elevated` for an elevated probe.
    """
    text = elevate("$f.GetTask('A')") if script == "elevated" else script
    assert "unsupported" in powershell(bare_sandbox, text).err


def test_systemd_stand_ins(bare_sandbox: Sandbox) -> None:
    """test_systemd_stand_ins

    Links and linger change and can be read back, and a missing unit fails as systemd does.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
    """
    unit = bare_sandbox.tool / "x.target"
    unit.touch()
    user = ["systemctl", "--user"]
    assert bare_sandbox.execute([*user, "stop", "x.target"]).status == 5
    assert bare_sandbox.execute([*user, "disable", "x.target"]).status == 1
    assert bare_sandbox.execute([*user, "link", str(unit)]).status == 0
    assert bare_sandbox.links() == {"x.target": str(unit)}
    assert bare_sandbox.execute([*user, "stop", "x.target"]).status == 0
    unit.unlink()
    assert bare_sandbox.execute([*user, "disable", "x.target"]).status == 0
    assert bare_sandbox.links() == {}
    show = ["loginctl", "show-user", "example", "--property=Linger", "--value"]
    assert bare_sandbox.execute(show).out == "no\n"
    assert bare_sandbox.execute(["loginctl", "enable-linger", "example"]).status == 0
    assert bare_sandbox.execute(show).out == "yes\n"


def test_faults(bare_sandbox: Sandbox) -> None:
    """test_faults

    Any single call can be made to fail before, halfway through or after its work.

    Args:
        bare_sandbox (Sandbox): A sandbox without the tool.
    """
    bare_sandbox.fault("enable-linger")
    done = bare_sandbox.execute(["loginctl", "enable-linger", "example"])
    assert (done.status, done.err, bare_sandbox.state["linger"]) == (STATUS, f"{REASON}\n", False)
    bare_sandbox.fault("enable-linger", "fail-after")
    done = bare_sandbox.execute(["loginctl", "enable-linger", "example"])
    assert (done.status, bare_sandbox.state["linger"]) == (STATUS, True)
    bare_sandbox.fault("create", "partial")
    done = powershell(bare_sandbox, elevate(register("A") + register("B")))
    assert (done.status, done.out, list(bare_sandbox.tasks())) == (1, f"{REASON}\n", ["A"])
