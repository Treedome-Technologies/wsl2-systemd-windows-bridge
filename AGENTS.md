# Contributor guide

For anyone, person or AI, who changes this repository.

## Read first
- [docs/requirements.md](docs/requirements.md): what the tool has to do. It is the authority.
- [docs/architecture.md](docs/architecture.md): how it does it, the threat model, and the reasons and verified facts behind each decision.
- [docs/test-plan.md](docs/test-plan.md): how each requirement is tested, and the manual tests on real Windows.
- [README.md](README.md): for users only.

## Principles
- **Security first, then privacy.** The tool builds scripts that may run as administrator. Check every value before it reaches a script, a task or XML.
- **Simplicity.** Write the least code that meets the requirements. No options nobody asked for, no handling of impossible cases, no dependencies beyond the Python standard library.
- **Requirements drive tests, and tests drive code.** For a change in behavior, change the requirement first, then its test and the test plan, then the code. Never bend a test to the code.
- **Nothing personal or machine-specific in git:** no user names, SIDs, home folders, IP addresses or drive mount paths.

## Layout
- `setup-bridge`: the launcher; adds `src/` to the path and runs `cli.py`.
- `src/wsl2_systemd_windows_bridge/`: the code; [docs/architecture.md](docs/architecture.md#components) says what each module does.
- `units/`: one target per built-in trigger.
- `config.example.toml`: every setting at its default.
- `tests/`: black-box tests on a simulated computer. The docstring of `tests/harness.py` defines the commands and PowerShell scripts the code may use.
- `config.toml`, `install-state.json` and `generated/` are local and ignored by git.

## Checks
```bash
ruff format --check . && ruff check .
mypy
pytest --cov --cov-branch --cov-report=term-missing --cov-fail-under=100
PROPERTY_SCALE=20 pytest tests/test_properties.py
```
- Line and branch coverage of `src/` must be 100%. The tests run the tool in subprocesses from copies of the folder, so coverage has to be measured there and mapped back; see the test plan.
- `PROPERTY_SCALE` multiplies the generated examples and draws new ones on every run.
- CI runs the same checks through the shared gate in the owner's `.github` repository (`standards.yml`), which also pins the tools (`python/requirements-dev.txt`). Nothing is pinned here.
- **Never try out `setup-bridge` by hand on a computer that uses it.** It changes the real systemd, Task Scheduler and linger. Run it through the tests; real runs belong to the manual tests.
- The tests don't run PowerShell. After a change to a script or a task definition, run the matching manual tests.

## Conventions
- Python 3.11 syntax, 4 spaces, LF, lines up to 100 characters, type hints everywhere.
- Every module, class, function and method has a docstring: its name first, then one or two sentences, then `Args:` and `Returns:` with types. Files longer than a screen have `#` section banners.
- Comments say why, not what. Each `noqa` has its reason beside it.
- Diagnostics go through `logging`; `print` is only for intended output. Report a problem to the owner by raising `BridgeError`.
- Docs are plain and short, and describe the present: no dates and no history.

## Verified facts
Seen on a real system, and easy to break. More are in the architecture's design decisions.
- Without elevation, Windows lets a user create and remove tasks of every built-in trigger except startup, event-rule tasks, and the task folder.
- `Register-ScheduledTask -Xml` takes an `S4U` task without a password or `-User`, and a task without a `Triggers` element, which then starts only on demand.
- An event rule on the log `Windows PowerShell`, event ID 400, is the quickest end-to-end check: opening Windows PowerShell fires it.
- The sign-out restart was verified with the Task Scheduler property value 3 (`TASK_INSTANCES_STOP_EXISTING`) set through COM. The task XML names the same policy `StopExisting`.
