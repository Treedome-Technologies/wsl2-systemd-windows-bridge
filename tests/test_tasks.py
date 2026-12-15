"""Checks the meaning of the scheduled tasks that install creates."""

import re

import pytest
from conftest import QUERY, RULES, Installed
from harness import (
    BATTERY_KEYS,
    BOOT_HOLD,
    DISTRO,
    FOLDER,
    KEEPALIVE,
    SID,
    SIGN_OUT,
    TRIGGERS,
    UPDATE,
    USER,
    Config,
    Sandbox,
    only,
    rule,
    rule_target,
    trigger_target,
)
from task_xml import NAMESPACE, Subscription, Task, Trigger

################################################################################
# Globals
################################################################################

SESSION_STATES = {
    "lock": "SessionLock",
    "unlock": "SessionUnlock",
    "connect-local": "ConsoleConnect",
    "disconnect-local": "ConsoleDisconnect",
    "connect-remote": "RemoteConnect",
    "disconnect-remote": "RemoteDisconnect",
}
TRIGGER_KINDS = {
    "startup": "BootTrigger",
    "logon": "LogonTrigger",
    "idle": "IdleTrigger",
    "resume": "EventTrigger",
} | dict.fromkeys(SESSION_STATES, "SessionStateChangeTrigger")
HOLDS = {KEEPALIVE, BOOT_HOLD, SIGN_OUT}
EXTRA_TASKS = {*HOLDS, UPDATE}
S4U_TASKS = {trigger_target("startup"), BOOT_HOLD, SIGN_OUT}
BATTERY_TASKS = {trigger: {trigger_target(trigger)} for trigger in TRIGGERS} | {
    "keepalive": {KEEPALIVE},
    "hold": {BOOT_HOLD, SIGN_OUT},
    "update": {UPDATE},
}

################################################################################
# Functions
################################################################################


def key(task: Task) -> str:
    """key

    Identifies a task by its target, or by its name when it starts none.

    Args:
        task (Task): The task.

    Returns:
        str: The target or the name.
    """
    return task.target or task.name


def hold(distro: str = DISTRO) -> tuple[str, str]:
    """hold

    Gives the action that keeps a distro running.

    Args:
        distro (str): The distro.

    Returns:
        tuple[str, str]: The command and its arguments.
    """
    return "conhost.exe", f"--headless wsl.exe -d {distro} --exec /usr/bin/sleep infinity"


def starts(target: str, distro: str = DISTRO) -> tuple[str, str]:
    """starts

    Gives the action that starts a target.

    Args:
        target (str): The target.
        distro (str): The distro.

    Returns:
        tuple[str, str]: The command and its arguments.
    """
    systemctl = f"systemctl --user start --no-block {target}"
    return "conhost.exe", f"--headless wsl.exe -d {distro} --exec {systemctl}"


def check_system_event(trigger: Trigger, source: str, event_id: int) -> str:
    """check_system_event

    Checks that a trigger fires on one event of one source in the System log.

    Args:
        trigger (Trigger): The trigger.
        source (str): The event's provider.
        event_id (int): The event's ID.

    Returns:
        str: The filter, for further checks.
    """
    assert trigger.kind == "EventTrigger"
    subscription = trigger.subscription
    assert subscription.log == "System"
    query = re.sub(r"\s+", "", subscription.query).replace('"', "'")
    assert f"Provider[@Name='{source}']" in query
    assert re.findall(r"EventID=(\d+)", query) == [str(event_id)]
    return query


def check_wake(trigger: Trigger) -> None:
    """check_wake

    Checks that a trigger fires on wake from sleep.

    Args:
        trigger (Trigger): The trigger.
    """
    check_system_event(trigger, "Microsoft-Windows-Power-Troubleshooter", 1)


def check_logon_and_wake(task: Task) -> None:
    """check_logon_and_wake

    Checks that a task fires at the installing user's logon and on wake, and on nothing else.

    Args:
        task (Task): The task.
    """
    logon, wake = sorted(task.triggers, key=lambda trigger: trigger.kind, reverse=True)
    assert logon.kind == "LogonTrigger"
    assert logon.user in (USER, SID)
    check_wake(wake)


################################################################################
# Tests
################################################################################


def test_default_tasks(default_install: Installed) -> None:
    """test_default_tasks

    Without a configuration there is one task per trigger, the three holds and the update task, all
    in the default folder (REQ-003, REQ-027, REQ-053).

    Args:
        default_install (Installed): The default install.
    """
    found = [key(task) for task in default_install.tasks.values()]
    assert sorted(found) == sorted([*map(trigger_target, TRIGGERS), *EXTRA_TASKS])


def test_definitions_are_well_formed(rules_install: Installed) -> None:
    """test_definitions_are_well_formed

    Every definition is a Task Scheduler task whose actions run as its only account, the installing
    user, and which may start at any time (REQ-003, REQ-048).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        assert task.root.tag == f"{NAMESPACE}Task"
        assert task.principal("UserId") in (USER, SID)
        actions = task.root.find(f"{NAMESPACE}Actions")
        principal = task.root.find(f"{NAMESPACE}Principals/{NAMESPACE}Principal")
        assert actions is not None
        assert principal is not None
        assert actions.get("Context") in (None, principal.get("id"))
        assert task.setting("Enabled") == "true"
        assert task.setting("RunOnlyIfIdle") == "false"


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_trigger_fires_on_its_condition(default_install: Installed, trigger: str) -> None:
    """test_trigger_fires_on_its_condition

    A trigger task has the one Windows trigger its condition calls for (REQ-003, REQ-008).

    Args:
        default_install (Installed): The default install.
        trigger (str): The trigger.
    """
    (found,) = default_install.task(trigger_target(trigger)).triggers
    assert found.kind == TRIGGER_KINDS[trigger]
    assert found.state_change == SESSION_STATES.get(trigger, "")
    if trigger == "logon":
        assert found.user in (USER, SID)
    if trigger == "resume":
        check_wake(found)


@pytest.mark.parametrize("trigger", SESSION_STATES)
def test_session_trigger_is_limited_to_the_user(default_install: Installed, trigger: str) -> None:
    """test_session_trigger_is_limited_to_the_user

    A session trigger names the installing user (REQ-004).

    Args:
        default_install (Installed): The default install.
        trigger (str): The trigger.
    """
    (found,) = default_install.task(trigger_target(trigger)).triggers
    assert found.user in (USER, SID)


def test_lock_task_name(default_install: Installed) -> None:
    """test_lock_task_name

    The lock trigger's task has the documented name (REQ-003).

    Args:
        default_install (Installed): The default install.
    """
    assert default_install.task(trigger_target("lock")).name == "On Lock"


def test_trigger_tasks_start_their_target_without_waiting(rules_install: Installed) -> None:
    """test_trigger_tasks_start_their_target_without_waiting

    Each trigger and rule task hands its target to systemd with `--no-block` (REQ-005, REQ-015).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for target in [*map(trigger_target, TRIGGERS), *map(rule_target, RULES)]:
        assert rules_install.task(target).actions == [starts(target)]


def test_logon_types(rules_install: Installed) -> None:
    """test_logon_types

    The startup, boot-hold and sign-out restart tasks run whether or not the user is logged on; all
    the others run in the user's session (REQ-008, REQ-009, REQ-019, REQ-020, REQ-082).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        expected = "S4U" if key(task) in S4U_TASKS else "InteractiveToken"
        assert task.principal("LogonType") == expected, task.name


def test_run_levels(rules_install: Installed) -> None:
    """test_run_levels

    Only the update task runs with highest privileges (REQ-080, REQ-081).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        expected = "HighestAvailable" if task.name == UPDATE else "LeastPrivilege"
        assert task.principal("RunLevel", "LeastPrivilege") == expected, task.name


def test_trigger_tasks_queue_and_have_a_time_limit(rules_install: Installed) -> None:
    """test_trigger_tasks_queue_and_have_a_time_limit

    A trigger or rule task queues a run behind the one still going, and ends after five minutes
    (REQ-010, REQ-011).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        if task.target:
            assert task.setting("MultipleInstancesPolicy") == "Queue", task.name
            assert task.setting("ExecutionTimeLimit") == "PT5M", task.name


def test_idle_task_survives_the_users_return(default_install: Installed) -> None:
    """test_idle_task_survives_the_users_return

    Task Scheduler neither stops nor restarts the idle task when the idle state ends (REQ-012).

    Args:
        default_install (Installed): The default install.
    """
    task = default_install.task(trigger_target("idle"))
    assert task.setting("IdleSettings/StopOnIdleEnd") == "false"
    assert task.setting("IdleSettings/RestartOnIdle") == "false"


@pytest.mark.parametrize(
    ("name", "log", "query"),
    [
        ("by-source", "Application", "*[System[Provider[@Name='Example Source']]]"),
        ("by-id", "Security", "*[System[EventID=4625]]"),
        (
            "by-both",
            "Application",
            "*[System[Provider[@Name='Example-Source'] and EventID=7]]",
        ),
        ("by-query", "Example-Vendor/Operational", QUERY),
        ("lowest-id", "Application", "*[System[EventID=0]]"),
        ("highest-id", "Application", "*[System[EventID=65535]]"),
        ("non-ascii", "Журнал", "*[System[Provider[@Name='Größe 日本 🎸']]]"),
        ("0-digit-first", "Application", "*[System[Provider[@Name='A\\B']]]"),
    ],
)
def test_rule_subscription(rules_install: Installed, name: str, log: str, query: str) -> None:
    """test_rule_subscription

    A rule task, named after its rule, fires on exactly the entries the rule describes, with XML
    characters and non-ASCII text intact (REQ-013, REQ-015, REQ-016, REQ-017, REQ-040, REQ-077,
    REQ-096).

    Args:
        rules_install (Installed): An install with event rules.
        name (str): The rule's name.
        log (str): The event log to expect.
        query (str): The filter to expect.
    """
    task = rules_install.task(rule_target(name))
    assert task.name == f"On Event {name}"
    (trigger,) = task.triggers
    assert trigger.kind == "EventTrigger"
    assert trigger.subscription == Subscription(log, query)


def test_keepalive_with_update(default_install: Installed) -> None:
    """test_keepalive_with_update

    With update on, the keep-alive task holds WSL without a time limit and only starts when asked
    to (REQ-018, REQ-022, REQ-024).

    Args:
        default_install (Installed): The default install.
    """
    task = default_install.tasks[KEEPALIVE]
    assert task.actions == [hold()]
    assert task.triggers == []
    assert task.setting("AllowStartOnDemand") == "true"
    assert task.setting("ExecutionTimeLimit") == "PT0S"


def test_keepalive_without_update(sandbox: Sandbox) -> None:
    """test_keepalive_without_update

    With update off there is no update task, and the keep-alive task starts by itself at logon and
    on wake (REQ-018, REQ-033).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    sandbox.install({"tasks": {"update": False}})
    tasks = sandbox.tasks()
    assert UPDATE not in tasks
    assert tasks[KEEPALIVE].actions == [hold()]
    check_logon_and_wake(tasks[KEEPALIVE])


def test_boot_hold(default_install: Installed) -> None:
    """test_boot_hold

    The boot-hold task holds WSL from boot, without a time limit and only at boot (REQ-019,
    REQ-022).

    Args:
        default_install (Installed): The default install.
    """
    task = default_install.tasks[BOOT_HOLD]
    assert [trigger.kind for trigger in task.triggers] == ["BootTrigger"]
    assert task.actions == [hold()]
    assert task.setting("ExecutionTimeLimit") == "PT0S"


def test_sign_out_restart(default_install: Installed) -> None:
    """test_sign_out_restart

    The sign-out restart task ends the distro and then holds it again, on the installing user's
    sign-out only (REQ-020, REQ-021, REQ-047).

    Args:
        default_install (Installed): The default install.
    """
    task = default_install.tasks[SIGN_OUT]
    (trigger,) = task.triggers
    query = check_system_event(trigger, "Microsoft-Windows-Winlogon", 7002)
    assert re.search(rf"EventData.*Data.*@Name='UserSid'.*'{SID}'", query), query
    assert not re.search(r"[\])']or[(@*E'.]", query), query
    assert task.actions == [("wsl.exe", f"--terminate {DISTRO}"), hold()]
    assert task.setting("ExecutionTimeLimit") == "PT0S"


def test_holds_do_not_pile_up(default_install: Installed) -> None:
    """test_holds_do_not_pile_up

    Starting a hold that runs is ignored, and a new sign-out replaces the last one's hold (REQ-023).

    Args:
        default_install (Installed): The default install.
    """
    policies = {
        name: default_install.tasks[name].setting("MultipleInstancesPolicy") for name in HOLDS
    }
    assert policies == {
        KEEPALIVE: "IgnoreNew",
        BOOT_HOLD: "IgnoreNew",
        SIGN_OUT: "StopExisting",
    }


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, EXTRA_TASKS),
        ({"triggers": {"startup": False}}, {KEEPALIVE, UPDATE}),
        ({"tasks": {"update": False}}, HOLDS),
        ({"triggers": {"startup": False}, "tasks": {"update": False}}, {KEEPALIVE}),
        ({"tasks": {"keepalive": False, "update": False}}, set()),
    ],
)
def test_which_holds_exist(sandbox: Sandbox, config: Config, expected: set[str]) -> None:
    """test_which_holds_exist

    The keep-alive setting governs all holds, and the two that run while signed out also need the
    startup trigger (REQ-018, REQ-019, REQ-020, REQ-032, REQ-033).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        config (Config): The configuration.
        expected (set[str]): The hold and update tasks to expect.
    """
    sandbox.install(config)
    assert {task.name for task in sandbox.tasks().values() if not task.target} == expected


@pytest.mark.parametrize("folder", [FOLDER, "\\", "\\My Tasks\\"])
def test_update(sandbox: Sandbox, folder: str) -> None:
    """test_update

    The update task updates WSL at logon and on wake, also with the resume trigger off, then starts
    the keep-alive task in its folder, for at most an hour (REQ-024, REQ-025, REQ-026).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        folder (str): The task folder.
    """
    sandbox.install({"triggers": {"resume": False}, "tasks": {"folder": folder}})
    task = sandbox.tasks(folder)[UPDATE]
    check_logon_and_wake(task)
    assert task.actions == [
        ("wsl.exe", "--update"),
        ("schtasks.exe", f'/run /tn "{folder}{KEEPALIVE}"'),
    ]
    assert task.setting("ExecutionTimeLimit") == "PT1H"


def test_tasks_do_not_wait_for_the_network(rules_install: Installed) -> None:
    """test_tasks_do_not_wait_for_the_network

    No task needs a network connection to start, so the keep-alive also starts offline (REQ-025,
    REQ-085).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        assert task.setting("RunOnlyIfNetworkAvailable") == "false", task.name


def test_every_task_runs_on_battery_by_default(rules_install: Installed) -> None:
    """test_every_task_runs_on_battery_by_default

    By default a task starts on battery and keeps running on it; a rule can turn that off on its
    own (REQ-034).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        expected = "true" if task.target == rule_target("off-battery") else "false"
        assert task.setting("DisallowStartIfOnBatteries") == expected, task.name
        assert task.setting("StopIfGoingOnBatteries") == expected, task.name


@pytest.mark.parametrize("setting", BATTERY_KEYS)
def test_battery_setting_covers_only_its_tasks(sandbox: Sandbox, setting: str) -> None:
    """test_battery_setting_covers_only_its_tasks

    Turning one battery setting off changes that setting's tasks and no others (REQ-034).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        setting (str): The key in `[on_battery]`.
    """
    sandbox.install({"on_battery": {setting: False}})
    for name in ("DisallowStartIfOnBatteries", "StopIfGoingOnBatteries"):
        off = {key(task) for task in sandbox.tasks().values() if task.setting(name) == "true"}
        assert off == BATTERY_TASKS[setting]


def test_no_credentials(rules_install: Installed) -> None:
    """test_no_credentials

    No task uses a stored password and no script handles one (REQ-082).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        assert task.principal("LogonType") in ("S4U", "InteractiveToken")
    for call in rules_install.run.calls:
        assert not re.search(r"password|credential", call.stdin + call.script, re.IGNORECASE)


def test_tasks_name_windows_programs_bare(rules_install: Installed) -> None:
    """test_tasks_name_windows_programs_bare

    Tasks run only `conhost.exe`, `wsl.exe` and `schtasks.exe`, without a location, and only the
    update task downloads anything (REQ-084, REQ-085).

    Args:
        rules_install (Installed): An install with event rules.
    """
    for task in rules_install.tasks.values():
        for command, arguments in task.actions:
            assert command in ("conhost.exe", "wsl.exe", "schtasks.exe")
            assert "--update" not in arguments or task.name == UPDATE


def test_user_name_is_escaped(sandbox: Sandbox) -> None:
    """test_user_name_is_escaped

    A user name with XML characters and non-ASCII letters arrives unchanged (REQ-077, REQ-096).

    Args:
        sandbox (Sandbox): A fresh sandbox.
    """
    name = r"EXAMPLE\Zoë & O'Neil"
    sandbox.state |= {"identity": [name, SID]}
    sandbox.install(only("lock", event_rule=[rule()]))
    for task in sandbox.tasks().values():
        assert task.principal("UserId") in (name, SID)


@pytest.mark.parametrize(
    ("configured", "expected"),
    [("Ubuntu-24.04", "Ubuntu-24.04"), ("my_distro", "my_distro"), ("", DISTRO)],
)
def test_distro(sandbox: Sandbox, configured: str, expected: str) -> None:
    """test_distro

    Every task runs in the configured distro, and an empty one means the distro install runs in
    (REQ-031, REQ-047).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        configured (str): The configured distro.
        expected (str): The distro to expect.
    """
    sandbox.install({"tasks": {"distro": configured}, "event_rule": [rule()]})
    tasks = sandbox.tasks()
    for task in tasks.values():
        if task.target:
            assert task.actions == [starts(task.target, expected)]
    assert tasks[KEEPALIVE].actions == tasks[BOOT_HOLD].actions == [hold(expected)]
    assert tasks[SIGN_OUT].actions == [("wsl.exe", f"--terminate {expected}"), hold(expected)]
