"""Reads from Windows and creates and removes scheduled tasks, through Windows PowerShell.

Every value install places in a script was checked by `settings.py`, or is XML, so none can end the
quotes or the here-string around it. Uninstall takes the same values back from the install record.
"""

import base64
import functools
from collections.abc import Iterable

from .commands import run
from .tasks import Task

################################################################################
# Globals
################################################################################

POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
# Runs the whole of standard input as one script. `-Command -` would run it line by line, which
# breaks here-strings, and a script on the command line could be too long for Windows.
BOOTSTRAP = (
    "[Console]::InputEncoding = [Text.Encoding]::UTF8; "
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "Invoke-Expression ([Console]::In.ReadToEnd())"
)
PREAMBLE = "$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"
# An exception that a script catches itself still makes PowerShell exit with 1.
SUCCESS = "\nexit 0\n"
OUTPUT_FILE = "wsl2-systemd-windows-bridge-install.log"
# An elevated process can't read this one's standard input or write to its output, so the script
# and its output, or its error, go through files. Windows PowerShell needs the byte order mark to
# read UTF-8.
ELEVATED = """\
$script = Join-Path $env:TEMP 'wsl2-systemd-windows-bridge-install.ps1'
$output = Join-Path $env:TEMP '{output_file}'
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))
try {{
[IO.File]::WriteAllText($script, $text, [Text.UTF8Encoding]::new($true))
$options = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $script + '"'
$run = Start-Process powershell.exe $options -Verb RunAs -Wait -PassThru -WindowStyle Hidden
}} finally {{ Remove-Item -LiteralPath $script -ErrorAction SilentlyContinue }}
if (Test-Path -LiteralPath $output) {{
Get-Content -LiteralPath $output -Encoding UTF8
Remove-Item -LiteralPath $output
}} elseif ($run.ExitCode) {{
"the elevated PowerShell exited with $($run.ExitCode) and gave no reason"
}}
if ($run.ExitCode) {{ exit 1 }}"""
# The output file goes next to the script: an administrator's account may have another %TEMP%.
REPORTING = f"""\
$output = Join-Path $PSScriptRoot '{OUTPUT_FILE}'
try {{
$report = & {{
{{script}}
}}
$report | Set-Content -LiteralPath $output -Encoding UTF8
}} catch {{
"$_" | Set-Content -LiteralPath $output -Encoding UTF8
exit 1
}}"""
CONNECT = "$service = New-Object -ComObject Schedule.Service\n$service.Connect()\n"

################################################################################
# Functions
################################################################################


@functools.cache
def powershell_path() -> str:
    """powershell_path

    Finds Windows PowerShell below the distro's own mount point for Windows drives.

    Returns:
        str: The path in Linux.
    """
    return run(["wslpath", "-u", POWERSHELL]).strip()


def run_script(script: str, purpose: str, *, elevated: bool = False) -> str:
    """run_script

    Runs a PowerShell script, which stops at its first error.

    Args:
        script (str): The script.
        purpose (str): What it does, for messages.
        elevated (bool): Whether to run it as administrator, after one UAC prompt.

    Returns:
        str: What the script prints.
    """
    if elevated:
        inner = PREAMBLE + REPORTING.replace("{script}", script) + SUCCESS
        encoded = base64.b64encode(inner.encode()).decode()
        script = ELEVATED.format(output_file=OUTPUT_FILE, encoded=encoded)
    return run(
        [powershell_path(), "-NoProfile", "-NonInteractive", "-Command", BOOTSTRAP],
        label=f"PowerShell to {purpose}{' (elevated)' if elevated else ''}",
        script=PREAMBLE + script + SUCCESS,
    )


def read_user() -> tuple[str, str]:
    """read_user

    Reads the Windows user the tool runs as.

    Returns:
        tuple[str, str]: The user's name and SID.
    """
    script = (
        "$user = [Security.Principal.WindowsIdentity]::GetCurrent()\n$user.Name\n$user.User.Value"
    )
    name, sid = run_script(script, "read the Windows user").splitlines()
    return name, sid


def probe(folder: str, names: Iterable[str]) -> tuple[bool, list[str]]:
    """probe

    Looks for tasks in a task folder. Not being allowed to read one is an error, since it would
    otherwise look as if it didn't exist.

    Args:
        folder (str): The folder, with a backslash at both ends.
        names (Iterable[str]): The tasks' names.

    Returns:
        tuple[bool, list[str]]: Whether the folder exists, and which of the tasks do.
    """
    denied = "catch [UnauthorizedAccessException] { throw }"
    path = folder.rstrip("\\") or "\\"
    script = CONNECT + "\n".join(
        [
            f"try {{ $folder = $service.GetFolder('{path}') }} {denied} "
            "catch { 'no-folder'; exit 0 }",
            *(
                f"try {{ $null = $folder.GetTask('{name}'); 'exists:{name}' }} {denied} catch {{ }}"
                for name in names
            ),
        ]
    )
    lines = run_script(script, "check for existing tasks").splitlines()
    found = [line.removeprefix("exists:") for line in lines if line.startswith("exists:")]
    return "no-folder" not in lines, found


def create_tasks(folder: str, tasks: Iterable[Task], *, elevated: bool) -> None:
    """create_tasks

    Creates the tasks, and their folder when it doesn't exist.

    Args:
        folder (str): The task folder.
        tasks (Iterable[Task]): The tasks.
        elevated (bool): Whether it takes an administrator.
    """
    script = "\n".join(
        f"Register-ScheduledTask -TaskPath '{folder}' -TaskName '{task.name}' "
        f"-Xml @'\n{task.xml}\n'@ | Out-Null"
        for task in tasks
    )
    run_script(script, "create the Windows tasks", elevated=elevated)


def remove_tasks(
    folder: str, names: list[str], *, source: str, elevated: bool, created_folder: bool
) -> list[str]:
    """remove_tasks

    Removes the tasks that install created, newest first, and then the folder if install created it
    and it is empty. What is already gone is no error.

    Args:
        folder (str): The task folder.
        names (list[str]): The tasks' names, in the order they were created.
        source (str): The source install gave its tasks.
        elevated (bool): Whether it takes an administrator.
        created_folder (bool): Whether install created the folder.

    Returns:
        list[str]: The names of tasks with another source, which stay.
    """
    lines = [
        f"try {{ $task = Get-ScheduledTask -TaskPath '{folder}' -TaskName '{name}'; "
        f"if ($task.Source -eq '{source}') {{ $task | Unregister-ScheduledTask -Confirm:$false }} "
        f"else {{ 'kept:{name}' }} }} "
        "catch { if ($_.CategoryInfo.Category -ne 'ObjectNotFound') { throw } }"
        for name in reversed(names)
    ]
    if created_folder:
        name = folder.strip("\\")
        lines.append(
            f"{CONNECT}$root = $service.GetFolder('\\')\n"
            f"$folder = $root.GetFolders(0) | Where-Object {{ $_.Name -eq '{name}' }}\n"
            "if ($folder -and $folder.GetTasks(1).Count -eq 0 -and "
            f"$folder.GetFolders(0).Count -eq 0) {{ $root.DeleteFolder('{name}', 0) }}"
        )
    kept = run_script("\n".join(lines), "remove the Windows tasks", elevated=elevated)
    return [line.removeprefix("kept:") for line in kept.splitlines() if line.startswith("kept:")]
