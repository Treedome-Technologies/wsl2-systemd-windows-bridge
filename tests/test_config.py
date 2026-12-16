"""Checks how install reads the configuration: defaults, accepted values and rejected ones."""

import re

import pytest
from conftest import Installed
from harness import (
    BATTERY_KEYS,
    DISTRO,
    FOLDER,
    TRIGGERS,
    UPDATE,
    Config,
    Sandbox,
    only,
    rule,
    rule_target,
    trigger_target,
)

################################################################################
# Globals
################################################################################

CONTROLS = ["\0", "\t", "\n", "\r", "\x0b", "\x1b", "\x1f", "\x7f", "\x80", "\x85", "\x9f"]
SEPARATORS = ["\u2028", "\u2029"]
NOT_XML = ["\ufffe", "\uffff"]
TEXT_SETTINGS = {
    "folder": "\\My{}Tasks\\",
    "distro": "Example{}Distro",
    "name": "example{}rule",
    "log": "Appli{}cation",
    "source": "Example{}Source",
    "query": "*[System[EventID=1{}]]",
}
QUOTES = ["'", '"', "<", ">", "&"]
CURLY_QUOTES = ["‘", "’", "‚", "‛", "“", "”", "„"]
FORBIDDEN = {
    "folder": ["\\", *QUOTES, *CURLY_QUOTES, "*", "?", "[", "]", "`"],
    "log": ["\\", *QUOTES, *CURLY_QUOTES],
    "source": [*QUOTES, *CURLY_QUOTES],
    "distro": ["\\", *QUOTES, *CURLY_QUOTES, " ", "/", ";", "$", "`", "(", ":", "@", "é", "٣"],
    "name": ["\\", *QUOTES, *CURLY_QUOTES, " ", "/", ";", "$", "`", "_", ".", "A", "@", "é", "٣"],
}
ALLOWED_HINT = re.compile(r"must|may|allowed|expected|only|one of|needs?|requires?")

################################################################################
# Functions
################################################################################


def with_setting(setting: str, value: object) -> Config:
    """with_setting

    Builds a configuration that is valid apart from one setting's value.

    Args:
        setting (str): `folder`, `distro`, or a setting of an event rule.
        value (object): The setting's value.

    Returns:
        Config: The configuration.
    """
    if setting in ("folder", "distro"):
        return {"tasks": {setting: value}}
    bad: Config = {setting: value}
    return {"event_rule": [rule("fine"), rule(**bad)]}


def shows(error: str, value: object) -> bool:
    """shows

    Tells whether an error message shows a value, plain or quoted as Python does.

    Args:
        error (str): The message.
        value (object): The value.

    Returns:
        bool: True when the value is there.
    """
    return any(form in error for form in (str(value), repr(value)[1:-1], str(value).lower()))


def reject(sandbox: Sandbox, config: Config | str, *mentions: object) -> str:
    """reject

    Checks that install refuses a configuration, says why, and changes nothing.

    Args:
        sandbox (Sandbox): A fresh sandbox.
        config (Config | str): The configuration.
        *mentions (object): What the message has to show besides the file.

    Returns:
        str: The message.
    """
    sandbox.configure(config)
    before = sandbox.snapshot()
    done = sandbox.install(status=1)
    assert done.changes == []
    assert sandbox.snapshot() == before
    for mention in (sandbox.config, *mentions):
        assert shows(done.err, mention), f"{mention!r} is not in: {done.err}"
    return done.err


################################################################################
# Tests
################################################################################


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[triggers]\n[tasks]\n[on_battery]\n",
        "[triggers]\nlock = true\n",
        '[tasks]\ndistro = ""\n',
        "[tasks]\nkeepalive = true\n",
        "[on_battery]\nhold = true\n",
    ],
)
def test_left_out_settings_keep_their_default(
    sandbox: Sandbox, default_install: Installed, text: str
) -> None:
    """test_left_out_settings_keep_their_default

    A configuration that leaves settings out installs the same as none at all (REQ-027, REQ-028).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        default_install (Installed): The install without a configuration.
        text (str): The configuration.
    """
    sandbox.install(text)
    found = {name: task.meaning() for name, task in sandbox.tasks().items()}
    assert found == {name: task.meaning() for name, task in default_install.tasks.items()}
    assert set(sandbox.links()) == set(default_install.sandbox.links())


def test_other_settings_keep_their_default(sandbox: Sandbox, default_install: Installed) -> None:
    """test_other_settings_keep_their_default

    Changing one setting leaves every task it doesn't concern as it is by default (REQ-028).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        default_install (Installed): The install without a configuration.
    """
    sandbox.install({"on_battery": {"update": False}})
    tasks = sandbox.tasks()
    assert tasks.keys() == default_install.tasks.keys()
    for name in tasks.keys() - {UPDATE}:
        assert tasks[name].meaning() == default_install.tasks[name].meaning()


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_trigger_turned_off(sandbox: Sandbox, trigger: str) -> None:
    """test_trigger_turned_off

    A disabled trigger gets neither a task nor a linked target, and the others keep theirs
    (REQ-003, REQ-029, REQ-050).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        trigger (str): The trigger.
    """
    sandbox.install({"triggers": {trigger: False}})
    expected = {trigger_target(other) for other in TRIGGERS if other != trigger}
    assert set(sandbox.links()) == expected
    assert {task.target for task in sandbox.tasks().values() if task.target} == expected


@pytest.mark.parametrize("folder", ["\\", "\\My Tasks\\", "\\Aufgaben für mich 🎸\\"])
def test_task_folder(sandbox: Sandbox, folder: str) -> None:
    """test_task_folder

    Every task goes into the configured folder, the root folder included (REQ-030, REQ-053,
    REQ-054, REQ-096).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        folder (str): The task folder.
    """
    others = sandbox.state["folders"]["\\"].keys()
    sandbox.install(only("lock", event_rule=[rule()], folder=folder))
    assert {task.target for task in sandbox.tasks(folder).values()} == {
        trigger_target("lock"),
        rule_target("example"),
    }
    assert set(sandbox.state["folders"]) == {"\\", folder}
    assert others <= sandbox.state["folders"]["\\"].keys()


def test_update_needs_keepalive(sandbox: Sandbox) -> None:
    """test_update_needs_keepalive

    The update task, on by default, can't be enabled without the keep-alive task (REQ-035, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    reject(sandbox, {"tasks": {"keepalive": False}}, "update", "keepalive")
    reject(sandbox, {"tasks": {"keepalive": False, "update": True}}, "update", "keepalive")


@pytest.mark.parametrize(
    ("config", "unknown", "known"),
    [
        ({"trigger": {}}, "trigger", "triggers"),
        ({"surprise": 1}, "surprise", "triggers"),
        ({"triggers": {"lokc": True}}, "lokc", "unlock"),
        ({"tasks": {"keep-alive": True}}, "keep-alive", "keepalive"),
        ({"on_battery": {"sign-out": True}}, "sign-out", "keepalive"),
        ({"event_rule": [rule(level=1)]}, "level", "source"),
    ],
)
def test_unknown_setting(sandbox: Sandbox, config: Config, unknown: str, known: str) -> None:
    """test_unknown_setting

    An unknown setting or table is refused with its name and the known ones (REQ-036, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        config (Config): The configuration.
        unknown (str): The unknown name.
        known (str): A name that is allowed in its place.
    """
    reject(sandbox, config, unknown, known)


@pytest.mark.parametrize(
    ("table", "setting"),
    [("triggers", key) for key in TRIGGERS]
    + [("tasks", "keepalive"), ("tasks", "update")]
    + [("on_battery", key) for key in BATTERY_KEYS],
)
def test_boolean_settings_take_only_booleans(sandbox: Sandbox, table: str, setting: str) -> None:
    """test_boolean_settings_take_only_booleans

    Each on/off setting refuses text (REQ-037, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        table (str): The table.
        setting (str): The setting.
    """
    error = reject(sandbox, {table: {setting: "yes"}}, table, setting, "yes")
    assert re.search(r"true|bool", error, re.IGNORECASE)


@pytest.mark.parametrize("value", [0, 1, 1.5, "true", [True], {"on": True}])
def test_values_that_are_no_booleans(sandbox: Sandbox, value: object) -> None:
    """test_values_that_are_no_booleans

    Nothing but a boolean counts as one, in a table or in an event rule (REQ-037).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        value (object): The value.
    """
    reject(sandbox, {"triggers": {"lock": value}}, "lock")
    reject(sandbox, {"event_rule": [rule(on_battery=value)]}, "on_battery")


@pytest.mark.parametrize("value", [5, 1.5, True, ["text"], {"a": "b"}])
@pytest.mark.parametrize("setting", TEXT_SETTINGS)
def test_text_settings_take_only_text(sandbox: Sandbox, setting: str, value: object) -> None:
    """test_text_settings_take_only_text

    Each text setting refuses other types (REQ-037, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The setting.
        value (object): The value.
    """
    reject(sandbox, with_setting(setting, value), setting)


@pytest.mark.parametrize(
    ("config", "setting"),
    [
        ({"triggers": True}, "triggers"),
        ({"tasks": "all"}, "tasks"),
        ({"on_battery": [1]}, "on_battery"),
        ({"event_rule": "rule"}, "event_rule"),
        ({"event_rule": [1]}, "event_rule"),
        ({"event_rule": rule()}, "event_rule"),
    ],
)
def test_wrong_tables(sandbox: Sandbox, config: Config, setting: str) -> None:
    """test_wrong_tables

    A table given as something else is refused (REQ-037, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        config (Config): The configuration.
        setting (str): The table's name.
    """
    reject(sandbox, config, setting)


@pytest.mark.parametrize(
    "content", [b"[tasks\n", b"a = \n", b"[tasks]\n[tasks]\n", b"a = '\xff'\n"]
)
def test_file_that_is_not_toml(sandbox: Sandbox, content: bytes) -> None:
    """test_file_that_is_not_toml

    A file that can't be read as TOML is refused by name (REQ-037, REQ-043, REQ-046).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        content (bytes): The file's content.
    """
    sandbox.config.write_bytes(content)
    before = sandbox.snapshot()
    done = sandbox.install(status=1)
    assert str(sandbox.config) in done.err
    assert sandbox.snapshot() == before


@pytest.mark.parametrize(
    "folder", ["", "Custom", "\\Custom", "Custom\\", "\\\\", "\\A\\B\\", "/Custom/", "\\\\A\\"]
)
def test_folder_format(sandbox: Sandbox, folder: str) -> None:
    """test_folder_format

    The task folder is the root folder or one folder between backslashes (REQ-030, REQ-037,
    REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        folder (str): The folder.
    """
    error = reject(sandbox, with_setting("folder", folder), "tasks.folder", folder)
    assert ALLOWED_HINT.search(error)


@pytest.mark.parametrize("name", ["", "-first", "Example"])
def test_rule_name_format(sandbox: Sandbox, name: str) -> None:
    """test_rule_name_format

    A rule name holds lowercase letters, digits and `-`, starting with a letter or digit (REQ-037,
    REQ-043, REQ-075).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        name (str): The name.
    """
    assert ALLOWED_HINT.search(reject(sandbox, with_setting("name", name), "name", name))


@pytest.mark.parametrize("distro", ["-d", "--exec", ".hidden", "_name"])
def test_distro_starts_with_a_letter_or_digit(sandbox: Sandbox, distro: str) -> None:
    """test_distro_starts_with_a_letter_or_digit

    A distro name that could pass for an option, or starts with another sign, is refused (REQ-043,
    REQ-075).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        distro (str): The distro.
    """
    reject(sandbox, with_setting("distro", distro), "distro", distro)


@pytest.mark.parametrize("space", [" ", "\u00a0", "\u3000"], ids=ascii)
@pytest.mark.parametrize("value", ["{}Example", "Example{}", "{}"])
@pytest.mark.parametrize("setting", ["folder", "log", "source"])
def test_space_at_either_end(sandbox: Sandbox, setting: str, value: str, space: str) -> None:
    """test_space_at_either_end

    A folder name, event log or event source that starts or ends with a space of any kind is
    refused (REQ-037, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The text setting.
        value (str): Where the space goes.
        space (str): The space.
    """
    text = value.format(space)
    reject(sandbox, with_setting(setting, f"\\{text}\\" if setting == "folder" else text), setting)


@pytest.mark.parametrize("setting", ["name", "log"])
def test_rule_needs_name_and_log(sandbox: Sandbox, setting: str) -> None:
    """test_rule_needs_name_and_log

    A rule without a name or an event log, or with an empty one, is refused (REQ-038, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The missing setting.
    """
    bad: Config = {setting: None}
    reject(sandbox, {"event_rule": [rule(**bad)]}, "event_rule", setting)
    reject(sandbox, {"event_rule": [rule(**{setting: ""})]}, "event_rule", setting)


@pytest.mark.parametrize(
    "settings",
    [
        {"id": None},
        {"query": "*", "source": "Example"},
        {"query": "*", "id": 1},
        {"query": "*", "source": "Example", "id": 1},
        {"query": "*", "id": 0},
    ],
)
def test_rule_needs_one_kind_of_filter(sandbox: Sandbox, settings: Config) -> None:
    """test_rule_needs_one_kind_of_filter

    A rule has a query, or a source and/or an event ID, but not both and not neither (REQ-039,
    REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        settings (Config): The rule's filter settings.
    """
    reject(sandbox, {"event_rule": [rule(**settings)]}, "event_rule", "query", "source", "id")


@pytest.mark.parametrize("value", [-1, 65536, 10**20, True, False, "1", 1.0, 1.5, [1]])
def test_event_id_range(sandbox: Sandbox, value: object) -> None:
    """test_event_id_range

    An event ID is a whole number from 0 to 65535 and never a boolean (REQ-037, REQ-040, REQ-043).
    `test_rule_subscription` covers the two accepted ends.

    Args:
        sandbox (Sandbox): A fresh sandbox.
        value (object): The event ID.
    """
    error = reject(sandbox, with_setting("id", value), "event_rule", "id", value)
    assert "65535" in error


@pytest.mark.parametrize("query", ["", " ", "    ", "　"])
def test_blank_query(sandbox: Sandbox, query: str) -> None:
    """test_blank_query

    An empty query or one of only spaces is refused (REQ-041, REQ-043).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        query (str): The query.
    """
    error = reject(sandbox, with_setting("query", query), "event_rule", "query")
    assert ALLOWED_HINT.search(error)


def test_duplicate_rule_names(sandbox: Sandbox) -> None:
    """test_duplicate_rule_names

    Two rules with one name are refused, even when they differ otherwise (REQ-013, REQ-042,
    REQ-043, REQ-046).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    rules = [rule("twice"), rule("once"), rule("twice", log="System", id=1)]
    reject(sandbox, {"event_rule": rules}, "name", "twice")


@pytest.mark.parametrize(
    ("setting", "character"),
    [(setting, character) for setting, found in FORBIDDEN.items() for character in found],
)
def test_forbidden_characters(sandbox: Sandbox, setting: str, character: str) -> None:
    """test_forbidden_characters

    A character that could end a PowerShell string, a task argument or XML markup is refused, curly
    quotes included because PowerShell reads them as plain ones (REQ-043, REQ-075).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The setting.
        character (str): The character.
    """
    value = TEXT_SETTINGS[setting].format(character)
    assert ALLOWED_HINT.search(reject(sandbox, with_setting(setting, value), setting, value))


@pytest.mark.parametrize("character", CONTROLS + SEPARATORS + NOT_XML, ids=ascii)
@pytest.mark.parametrize("setting", TEXT_SETTINGS)
def test_control_characters(sandbox: Sandbox, setting: str, character: str) -> None:
    """test_control_characters

    Every text setting refuses a control character, a line or paragraph separator and a character
    XML can't hold (REQ-043, REQ-076).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The setting.
        character (str): The character.
    """
    value = TEXT_SETTINGS[setting].format(character)
    reject(sandbox, with_setting(setting, value), setting)


@pytest.mark.parametrize("setting", TEXT_SETTINGS)
def test_line_break_at_the_end(sandbox: Sandbox, setting: str) -> None:
    """test_line_break_at_the_end

    A line break is refused also as the last character (REQ-076).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The setting.
    """
    value = TEXT_SETTINGS[setting].format("") + "\n"
    reject(sandbox, with_setting(setting, value), setting)


@pytest.mark.parametrize(
    "name", [None, "", "bad name", "bad'name", "bad;name", "bad\n", "-bad", "bäd"]
)
def test_current_distro_is_checked(sandbox: Sandbox, name: str | None) -> None:
    """test_current_distro_is_checked

    Without a configured distro, a current one that is missing or malformed stops install before it
    creates any task (REQ-047, REQ-075).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        name (str | None): The current distro's name.
    """
    before = sandbox.snapshot()
    done = sandbox.run("install", WSL_DISTRO_NAME=name)
    assert done.status == 1
    assert "create" not in done.labels
    assert sandbox.snapshot() == before


def test_configured_distro_wins(sandbox: Sandbox) -> None:
    """test_configured_distro_wins

    The distro install runs in doesn't matter when one is configured (REQ-031, REQ-047).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.configure(only("lock", distro="Other"))
    assert sandbox.run("install", WSL_DISTRO_NAME=None).status == 0
    (task,) = sandbox.tasks(FOLDER).values()
    assert "-d Other " in task.actions[0][1]
    assert DISTRO not in task.xml
