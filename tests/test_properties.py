"""Checks the configuration and the path to Windows with generated input.

The default run draws the same examples every time. To search further, with new examples on every
run, multiply their number: `PROPERTY_SCALE=20 pytest tests/test_properties.py`.

Values the requirements don't settle are left out of both the valid and the invalid ones: format
characters, code points that are unassigned or for private use, and names that Windows refuses.
"""

import os
import re
import string
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from harness import (
    BATTERY_KEYS,
    BOOT_HOLD,
    KEEPALIVE,
    REASON,
    SID,
    SIGN_OUT,
    TRIGGERS,
    UPDATE,
    Sandbox,
    only,
    rule,
    rule_target,
    toml_value,
    trigger_target,
)
from hypothesis import Phase, given, settings
from hypothesis import strategies as st
from hypothesis.strategies import DataObject, SearchStrategy
from task_xml import Subscription
from test_config import CURLY_QUOTES, QUOTES, reject, with_setting

################################################################################
# Globals
################################################################################

# Keeps the files Hypothesis caches out of the repository.
os.environ.setdefault(
    "HYPOTHESIS_STORAGE_DIRECTORY", str(Path(tempfile.gettempdir()) / "hypothesis")
)
SCALE = int(os.environ.get("PROPERTY_SCALE", "1"))
EVENT_IDS = range(65536)

MARKUP = "".join(QUOTES + CURLY_QUOTES)
SPECIAL = string.punctuation + " " + "".join(CURLY_QUOTES)
FORBIDDEN = {
    "folder": MARKUP + "\\",
    "distro": "".join(c for c in SPECIAL if c not in "._-") + "é٣",
    "name": "".join(c for c in SPECIAL if c != "-") + "AZé٣",
    "log": MARKUP + "\\",
    "source": MARKUP,
    "query": "",
}
CONTROLS = {
    "line-break": "\n",
    "low-controls": "".join(map(chr, range(0x20))),
    "high-controls": "".join(map(chr, range(0x7F, 0xA0))),
    "separators-and-not-xml": "\u2028\u2029\ufffe\uffff",
}
PIECES = [
    "$(exit 1)",
    "$env:TEMP",
    "`n",
    "'@",
    "’@",
    "@'",
    "]]>",
    "&amp;",
    "&#10;",
    "<!--",
    "</Select>",
    "%TEMP%",
    "%s",
    "{0}",
    "\\1",
    "e\u0301",
    "🎸",
]
SPACES = st.sampled_from(["", " ", "\u3000 "])
HERE_STRING_END = re.compile(r"^['‘’‚‛]@", re.MULTILINE)

################################################################################
# Functions
################################################################################


def examples(count: int) -> settings:
    """examples

    Sets how many examples a property gets, the same ones every time unless `PROPERTY_SCALE` asks
    for more.

    Args:
        count (int): The number in a default run.

    Returns:
        settings: The decorator for the test.
    """
    return settings(
        max_examples=count * SCALE,
        derandomize=SCALE == 1,
        deadline=None,
        database=None,
        phases=(Phase.generate, Phase.shrink),
    )


@contextmanager
def fresh_sandbox() -> Iterator[Sandbox]:
    """fresh_sandbox

    Gives one example a sandbox of its own and deletes it afterwards.

    Returns:
        Iterator[Sandbox]: The sandbox, with nothing installed.
    """
    with tempfile.TemporaryDirectory() as folder:
        yield Sandbox(Path(folder))


def text(without: str = "") -> SearchStrategy[str]:
    """text

    Generates text of any script, mixed with PowerShell, XML and formatting syntax.

    Args:
        without (str): The characters to leave out.

    Returns:
        SearchStrategy[str]: Text without control characters or spaces at the ends.
    """
    whole = [piece for piece in PIECES if not set(piece) & set(without)]
    characters = st.characters(
        categories=("L", "M", "N", "P", "S", "Zs"), exclude_characters=without
    )
    some = st.lists(st.sampled_from(whole) | characters, min_size=1, max_size=12)
    return (some | st.permutations(whole)).map(lambda found: "".join(found).strip()).filter(bool)


VALID = {
    "folder": text(FORBIDDEN["folder"] + "/:*?|.").map(lambda name: f"\\{name}\\"),
    "distro": st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._-]{0,15}", fullmatch=True),
    "name": st.from_regex(r"[a-z0-9][a-z0-9-]{0,15}", fullmatch=True),
    "log": text(FORBIDDEN["log"] + ":*?|`"),
    "source": text(FORBIDDEN["source"]),
    "query": st.builds("{1}{0}{2}".format, text(), SPACES, SPACES),
}


def spoiled(setting: str, characters: str) -> SearchStrategy[str]:
    """spoiled

    Generates valid values with one wrong character added, often at an end. The simplest place is
    after the first character, which is inside the name for a task folder.

    Args:
        setting (str): The text setting.
        characters (str): The characters to choose from.

    Returns:
        SearchStrategy[str]: Invalid values.
    """
    return st.tuples(VALID[setting], st.sampled_from(characters)).flatmap(
        lambda drawn: (st.sampled_from([1, len(drawn[0]), 0]) | st.integers(0, len(drawn[0]))).map(
            lambda at: drawn[0][:at] + drawn[1] + drawn[0][at:]
        )
    )


def check_refused(setting: str, value: object) -> str:
    """check_refused

    Checks that install refuses a value with an error that names the setting, and changes nothing.
    A wrongly accepted value fails at the first call to Windows, which keeps shrinking quick.

    Args:
        setting (str): The setting.
        value (object): The invalid value.

    Returns:
        str: The error.
    """
    with fresh_sandbox() as sandbox:
        sandbox.fault("identity", text="the value was accepted")
        error = reject(sandbox, with_setting(setting, value))
        message = error.replace(str(sandbox.config), "")
        assert re.search(rf"\b{setting}\b", message), f"{setting} is not named in: {error}"
        return error


def event_rules() -> SearchStrategy[list[dict[str, Any]]]:
    """event_rules

    Generates valid event rules with each kind of filter.

    Returns:
        SearchStrategy[list[dict[str, Any]]]: One to four rules with different names.
    """
    base = {"name": VALID["name"], "log": VALID["log"]}
    event_id = st.sampled_from(EVENT_IDS)
    one = (
        st.fixed_dictionaries(base | {"query": VALID["query"]})
        | st.fixed_dictionaries(base | {"source": VALID["source"]}, optional={"id": event_id})
        | st.fixed_dictionaries({**base, "id": event_id})
    )
    return st.lists(one, min_size=1, max_size=4, unique_by=lambda found: str(found["name"]))


def expected_filter(found: dict[str, Any]) -> str:
    """expected_filter

    Writes the event filter a rule stands for.

    Args:
        found (dict[str, Any]): The rule's settings.

    Returns:
        str: The XPath filter.
    """
    if "query" in found:
        return str(found["query"])
    parts = [f"Provider[@Name='{found['source']}']"] if "source" in found else []
    parts += [f"EventID={found['id']}"] if "id" in found else []
    return f"*[System[{' and '.join(parts)}]]"


def table(keys: Iterable[str], values: SearchStrategy[str], **base: str) -> SearchStrategy[str]:
    """table

    Generates a TOML table with at most two settings of any value.

    Args:
        keys (Iterable[str]): The settings to choose from.
        values (SearchStrategy[str]): Values as TOML.
        **base (str): Settings to start from, as TOML.

    Returns:
        SearchStrategy[str]: The table as TOML.
    """
    write: Callable[[dict[str, str]], str] = lambda found: (
        "{" + ", ".join(f"{key} = {value}" for key, value in (base | found).items()) + "}"
    )
    return st.dictionaries(st.sampled_from(list(keys)), values, max_size=2).map(write)


def odd_configurations() -> SearchStrategy[str]:
    """odd_configurations

    Generates TOML that holds the known tables, with values of any type in them or in their place.

    Returns:
        SearchStrategy[str]: The file's text.
    """
    dates = st.sampled_from(["1979-05-27", "07:32:00", "1979-05-27T07:32:00Z"])
    plain = st.booleans() | st.integers() | st.floats() | text()
    spoiled_text = st.builds(str.__add__, text(), st.characters(categories=["Cc"]))
    value = st.recursive(
        dates | (plain | spoiled_text).map(toml_value),
        lambda inner: (
            st.lists(inner, max_size=3).map(lambda found: f"[{', '.join(found)}]")
            | table(["name", "lock"], inner)
        ),
        max_leaves=4,
    )
    rule_table = table(
        ["name", "log", "source", "id", "query", "on_battery", "surprise"],
        value,
        name='"example"',
        log='"System"',
        id="1",
    )
    tables = {
        "triggers": table([*TRIGGERS, "surprise"], value),
        "tasks": table(["folder", "distro", "keepalive", "update", "surprise"], value),
        "on_battery": table([*BATTERY_KEYS, "surprise"], value),
        "event_rule": rule_table.map(lambda found: f"[{found}]"),
    }
    setting = st.sampled_from(sorted(tables)).flatmap(
        lambda key: st.tuples(st.just(key), tables[key] | value)
    )
    return st.lists(setting, min_size=1, max_size=2, unique_by=lambda found: found[0]).map(
        lambda found: "".join(f"{key} = {content}\n" for key, content in found)
    )


def check_survives(content: bytes) -> int:
    """check_survives

    Checks that install either succeeds or refuses the configuration by name and changes nothing.
    The sandbox fails on a Python traceback.

    Args:
        content (bytes): The configuration file's content.

    Returns:
        int: The exit status.
    """
    with fresh_sandbox() as sandbox:
        sandbox.config.write_bytes(content)
        before = sandbox.snapshot()
        done = sandbox.run("install")
        assert done.status in (0, 1), done.err
        if done.status == 1:
            assert str(sandbox.config) in done.err
            assert done.changes == []
            assert sandbox.snapshot() == before
        return done.status


################################################################################
# Tests
################################################################################


@pytest.mark.parametrize(
    ("setting", "character"),
    [(setting, character) for setting, found in FORBIDDEN.items() for character in found],
    ids=ascii,
)
@examples(2)
@given(data=st.data())
def test_forbidden_character_is_refused(setting: str, character: str, data: DataObject) -> None:
    """test_forbidden_character_is_refused

    A forbidden character anywhere in an otherwise valid text is refused, with the setting's name,
    and changes nothing (REQ-037, REQ-043, REQ-075).

    Args:
        setting (str): The text setting.
        character (str): The character.
        data (DataObject): Draws the value.
    """
    check_refused(setting, data.draw(spoiled(setting, character), label=setting))


@pytest.mark.parametrize("kind", CONTROLS)
@pytest.mark.parametrize("setting", VALID)
@examples(8)
@given(data=st.data())
def test_control_character_is_refused(setting: str, kind: str, data: DataObject) -> None:
    """test_control_character_is_refused

    A control character, a separator or a character XML can't hold, anywhere in an otherwise valid
    text, is refused with the setting's name and changes nothing (REQ-043, REQ-076).

    Args:
        setting (str): The text setting.
        kind (str): The group of characters.
        data (DataObject): Draws the value.
    """
    check_refused(setting, data.draw(spoiled(setting, CONTROLS[kind]), label=setting))


@examples(15)
@given(
    folder=VALID["folder"],
    distro=VALID["distro"],
    user=text().map(lambda name: f"EXAMPLE\\{name}"),
    rules=event_rules(),
    elevated=st.booleans(),
)
def test_valid_values_arrive_unchanged(
    folder: str, distro: str, user: str, rules: list[dict[str, Any]], elevated: bool
) -> None:
    """test_valid_values_arrive_unchanged

    Any valid text is accepted and reaches Windows as it is, in exactly the expected tasks, and
    uninstall finds them all again (REQ-037, REQ-040, REQ-075, REQ-077, REQ-096).

    Args:
        folder (str): The task folder.
        distro (str): The distro.
        user (str): The Windows user's name.
        rules (list[dict[str, Any]]): The event rules.
        elevated (bool): Whether to add the tasks that need an elevated script.
    """
    triggers = ("startup", "lock") if elevated else ("lock",)
    holds = {KEEPALIVE, BOOT_HOLD, SIGN_OUT, UPDATE} if elevated else {KEEPALIVE}
    tasks_table = {"folder": folder, "distro": distro, "keepalive": True, "update": elevated}
    targets = {*map(trigger_target, triggers), *(rule_target(found["name"]) for found in rules)}
    with fresh_sandbox() as sandbox:
        sandbox.state |= {"identity": [user, SID]}
        sandbox.configure(only(*triggers, event_rule=rules, **tasks_table))
        before = sandbox.snapshot()
        run = sandbox.install()

        tasks = sandbox.tasks(folder)
        assert {task.target or task.name for task in tasks.values()} == targets | holds
        assert len(tasks) == len(targets | holds)
        assert len(HERE_STRING_END.findall(run.call("create").script)) == len(tasks)
        for task in tasks.values():
            assert task.principal("UserId") in (user, SID)
            for command, arguments in task.actions:
                if command == "conhost.exe":
                    assert arguments.startswith(f"--headless wsl.exe -d {distro} --exec ")
        if elevated:
            assert tasks[SIGN_OUT].actions[0] == ("wsl.exe", f"--terminate {distro}")
            assert tasks[UPDATE].actions[1][1] == f'/run /tn "{folder}{KEEPALIVE}"'
        for found in rules:
            (trigger,) = tasks[f"On Event {found['name']}"].triggers
            assert trigger.subscription == Subscription(found["log"], expected_filter(found))

        probe = run.call("probe").script
        assert folder.strip("\\") in probe
        assert all(f"'{name}'" in probe for name in tasks)
        sandbox.uninstall()
        assert sandbox.snapshot() == before


def test_every_event_id_is_accepted(sandbox: Sandbox) -> None:
    """test_every_event_id_is_accepted

    A configuration with a rule for every event ID from 0 to 65535 passes validation (REQ-040). The
    first call to Windows then fails on purpose, so that install doesn't link 65536 targets.

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.fault("identity")
    rules = [rule(f"rule-{number}", id=number) for number in EVENT_IDS]
    done = sandbox.install({"event_rule": rules}, status=1)
    assert REASON in done.err, done.err


@examples(30)
@given(
    value=st.integers(max_value=EVENT_IDS[0] - 1)
    | st.integers(min_value=EVENT_IDS[-1] + 1)
    | st.sampled_from(EVENT_IDS).map(float)
    | st.sampled_from(EVENT_IDS).map(str)
)
def test_other_event_ids_are_refused(value: object) -> None:
    """test_other_event_ids_are_refused

    A number outside the range, a float and a number in quotes are no event IDs (REQ-037, REQ-040,
    REQ-043).

    Args:
        value (object): The event ID.
    """
    assert str(value) in check_refused("id", value)


@examples(25)
@given(content=st.binary(max_size=40) | st.text(max_size=40).map(str.encode))
def test_any_file_is_survived(content: bytes) -> None:
    """test_any_file_is_survived

    Whatever the file holds, install succeeds or refuses it with an error that names the file, and
    changes nothing (REQ-037, REQ-043).

    Args:
        content (bytes): The configuration file's content.
    """
    check_survives(content)


@examples(45)
@given(content=odd_configurations())
def test_any_type_is_survived(content: str) -> None:
    """test_any_type_is_survived

    Whatever types and structures the known settings hold, install succeeds or refuses them with an
    error that names the file, and changes nothing (REQ-037, REQ-043).

    Args:
        content (str): The configuration file's text.
    """
    check_survives(content.encode())


@pytest.mark.parametrize(
    "value",
    ["9" * 5000, "0x" + "f" * 5000, "[" * 5000 + "]" * 5000],
    ids=["long-number", "long-hexadecimal-number", "deep-nesting"],
)
def test_extreme_values_are_refused(value: str) -> None:
    """test_extreme_values_are_refused

    Numbers and nesting beyond what Python reads or prints by default are refused like any other
    wrong value (REQ-037, REQ-040, REQ-043).

    Args:
        value (str): The event ID as TOML.
    """
    content = f'[[event_rule]]\nname = "example"\nlog = "System"\nid = {value}\n'
    assert check_survives(content.encode()) == 1
