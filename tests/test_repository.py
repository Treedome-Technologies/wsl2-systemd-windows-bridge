"""Checks the files that ship with the tool: example, documentation, ignore list and imports."""

import ast
import re
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import Installed
from harness import BATTERY_KEYS, FOLDER, LAUNCHER, ROOT, TRIGGERS, Sandbox

################################################################################
# Globals
################################################################################

EXAMPLE = "config.example.toml"
LOCAL_FILES = {"config.toml", "install-state.json", "generated"}
NETWORK_MODULES = {"asyncio", "ftplib", "http", "imaplib", "poplib", "smtplib", "socket"} | {
    "socketserver",
    "ssl",
    "urllib",
    "xmlrpc",
}
PERSONAL = re.compile(r"/home/\w+|[A-Za-z]:\\+Users\\+\w+|S-1-5-21-\d+")
MOUNT = re.compile(r"/mnt/\w")

################################################################################
# Functions
################################################################################


def read(name: str) -> str:
    """read

    Reads one of the repository's files.

    Args:
        name (str): The path from the repository root.

    Returns:
        str: The file's text.
    """
    path = ROOT / name
    assert path.is_file(), f"{path} is missing"
    return path.read_text("utf-8")


def code_files() -> list[Path]:
    """code_files

    Lists the tool's Python files.

    Returns:
        list[Path]: The launcher and everything in `src/`.
    """
    files = [ROOT / LAUNCHER, *sorted((ROOT / "src").rglob("*.py"))]
    assert files[0].is_file(), f"{files[0]} is missing"
    return files


def imported_modules() -> set[str]:
    """imported_modules

    Collects what the tool imports, without its own modules.

    Returns:
        set[str]: Top-level module names.
    """
    found: set[str] = set()
    for path in code_files():
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Import):
                found |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
    own = {path.stem for path in (ROOT / "src").rglob("*")} | {"src"}
    return found - own


def example_settings() -> dict[str, dict[str, object]]:
    """example_settings

    Reads the example's settings, whether or not they are commented out.

    Returns:
        dict[str, dict[str, object]]: Table name to its settings.
    """
    tables: dict[str, dict[str, object]] = {}
    table: dict[str, object] = {}
    for line in read(EXAMPLE).splitlines():
        text = line.removeprefix("#").strip()
        if header := re.match(r"\[+([\w-]+)\]+\s*(#.*)?$", text):
            table = tables.setdefault(header[1], {})
        elif re.match(r"[\w-]+\s*=\s*\S", text):
            try:
                table |= tomllib.loads(text)
            except tomllib.TOMLDecodeError:
                continue
    return tables


################################################################################
# Tests
################################################################################


def test_example_shows_every_default() -> None:
    """test_example_shows_every_default

    The example lists every setting, each at its default, and the settings of an event rule
    (REQ-030, REQ-034, REQ-044).
    """
    tables = example_settings()
    rules = tables.pop("event_rule")
    assert tables == {
        "triggers": dict.fromkeys(TRIGGERS, True),
        "tasks": {"folder": FOLDER, "distro": "", "keepalive": True, "update": True},
        "on_battery": dict.fromkeys(BATTERY_KEYS, True),
    }
    assert rules["on_battery"] is True
    for setting in ("name", "log", "query", "source", "id"):
        assert re.search(rf"\b{setting}\b", read(EXAMPLE))


def test_example_installs_the_defaults(sandbox: Sandbox, default_install: Installed) -> None:
    """test_example_installs_the_defaults

    Used as it is, the example installs the same as no configuration (REQ-027, REQ-044).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        default_install (Installed): The install without a configuration.
    """
    sandbox.install(read(EXAMPLE))
    found = {name: task.meaning() for name, task in sandbox.tasks().items()}
    assert found == {name: task.meaning() for name, task in default_install.tasks.items()}
    assert set(sandbox.links()) == set(default_install.sandbox.links())


def test_local_files_are_ignored() -> None:
    """test_local_files_are_ignored

    The configuration, the install record and the generated targets are excluded from version
    control, and the example isn't (REQ-087).
    """
    entries = {line.strip().strip("/") for line in read(".gitignore").splitlines()}
    assert entries >= LOCAL_FILES
    assert not entries & {"*", "*.toml", EXAMPLE}


def test_readme_says_the_tool_folder_must_stay() -> None:
    """test_readme_says_the_tool_folder_must_stay

    The README tells the owner not to move or delete the tool folder while installed (REQ-108).
    """
    paragraphs = re.split(r"\n\s*\n", read("README.md").lower())
    told = [
        paragraph
        for paragraph in paragraphs
        if "folder" in paragraph
        and "uninstall" in paragraph
        and re.search(r"\b(stay|move|moving|delete|deleting|keep|in place)\b", paragraph)
    ]
    assert told


def test_standard_library_only() -> None:
    """test_standard_library_only

    The tool imports nothing but its own modules and the standard library (REQ-099).
    """
    assert imported_modules() <= set(sys.stdlib_module_names)


def test_no_network_modules() -> None:
    """test_no_network_modules

    The tool imports no module that talks to the network (REQ-085).
    """
    assert not imported_modules() & NETWORK_MODULES


@pytest.mark.parametrize("name", [LAUNCHER, "src", "units", EXAMPLE, "README.md"])
def test_nothing_personal(name: str) -> None:
    """test_nothing_personal

    No shipped file names a home folder, a Windows user, a SID or a drive mount (REQ-084).

    Args:
        name (str): A file or folder in the repository.
    """
    path = ROOT / name
    assert path.exists(), f"{path} is missing"
    files = [path] if path.is_file() else [file for file in path.rglob("*") if file.is_file()]
    for file in files:
        if "__pycache__" not in file.parts:
            content = file.read_text("utf-8")
            assert not PERSONAL.findall(content), file
            assert not MOUNT.findall(content), file
