"""Checks the shipped and generated systemd targets."""

import configparser
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import RULES, Installed
from harness import ROOT, TRIGGERS, rule_target, trigger_target

################################################################################
# Functions
################################################################################


def read_unit(path: Path) -> dict[str, dict[str, str]]:
    """read_unit

    Reads a unit file.

    Args:
        path (Path): The unit file.

    Returns:
        dict[str, dict[str, str]]: Section name to its settings.
    """
    assert path.is_file(), f"{path} is missing"
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read_string(path.read_text("utf-8"))
    return {section: dict(parser[section]) for section in parser.sections()}


def check_target(path: Path) -> None:
    """check_target

    Checks that a target holds a description and `StopWhenUnneeded=yes` and nothing else.

    Args:
        path (Path): The target.
    """
    unit = read_unit(path)
    assert list(unit) == ["Unit"]
    assert set(unit["Unit"]) == {"Description", "StopWhenUnneeded"}
    assert unit["Unit"]["Description"]
    assert unit["Unit"]["StopWhenUnneeded"] == "yes"


def verify(paths: list[Path], temporary: Path) -> None:
    """verify

    Runs systemd's unit verification, which only reads the files.

    Args:
        paths (list[Path]): The unit files.
        temporary (Path): A folder to use as home and runtime folder.
    """
    program = shutil.which("systemd-analyze")
    if program is None:
        pytest.skip("systemd-analyze is not installed")
    done = subprocess.run(
        [program, "verify", "--user", *map(str, paths)],
        env={
            "PATH": os.defpath,
            "HOME": str(temporary),
            "XDG_RUNTIME_DIR": str(temporary),
            "LANG": "C.UTF-8",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if "Failed to setup working directory" in done.stderr:
        pytest.skip("systemd-analyze can't write its temporary folder here")
    assert done.returncode == 0, done.stderr
    assert not [line for line in done.stderr.splitlines() if "windows-" in line]


################################################################################
# Tests
################################################################################


def test_one_shipped_target_per_trigger() -> None:
    """test_one_shipped_target_per_trigger

    `units/` holds one target for each built-in trigger and nothing else (REQ-001).
    """
    names = {path.name for path in (ROOT / "units").glob("*")}
    assert names == {trigger_target(trigger) for trigger in TRIGGERS}


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_shipped_target_holds_nothing_of_its_own(trigger: str) -> None:
    """test_shipped_target_holds_nothing_of_its_own

    A shipped target starts no unit and stops when no unit needs it (REQ-002, REQ-007).

    Args:
        trigger (str): The trigger.
    """
    check_target(ROOT / "units" / trigger_target(trigger))


@pytest.mark.parametrize("name", RULES)
def test_generated_target_behaves_like_a_shipped_one(rules_install: Installed, name: str) -> None:
    """test_generated_target_behaves_like_a_shipped_one

    Each rule gets a generated target with the same content as a built-in one (REQ-002, REQ-007,
    REQ-014).

    Args:
        rules_install (Installed): An install with event rules.
        name (str): The rule's name.
    """
    check_target(rules_install.sandbox.generated / rule_target(name))


def test_one_generated_target_per_rule(rules_install: Installed) -> None:
    """test_one_generated_target_per_rule

    The folder of generated targets holds one file per rule and nothing else (REQ-013, REQ-014).

    Args:
        rules_install (Installed): An install with event rules.
    """
    names = {path.name for path in rules_install.sandbox.generated.iterdir()}
    assert names == {rule_target(name) for name in RULES}


def test_shipped_targets_pass_verification(tmp_path: Path) -> None:
    """test_shipped_targets_pass_verification

    systemd accepts every shipped target (REQ-102).

    Args:
        tmp_path (Path): The test's temporary folder.
    """
    paths = sorted((ROOT / "units").glob("*.target"))
    assert paths, "no shipped targets"
    verify(paths, tmp_path)


def test_generated_targets_pass_verification(rules_install: Installed, tmp_path: Path) -> None:
    """test_generated_targets_pass_verification

    systemd accepts every generated target (REQ-102).

    Args:
        rules_install (Installed): An install with event rules.
        tmp_path (Path): The test's temporary folder.
    """
    paths = sorted(rules_install.sandbox.generated.glob("*.target"))
    assert paths, "no generated targets"
    verify(paths, tmp_path)
