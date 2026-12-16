"""Compares the PowerShell scripts and task definitions with reviewed copies in `tests/golden/`.

No test runs PowerShell, so any change to a script has to be read with care and tried with the
manual tests. After that, write the new copies with `UPDATE_GOLDEN=1 pytest tests/test_scripts.py`.
"""

import os
import re

import pytest
from harness import ROOT, Config, Sandbox, only, rule

################################################################################
# Globals
################################################################################

GOLDEN = ROOT / "tests" / "golden"
CASES: dict[str, Config] = {
    "default": {"event_rule": [rule("example", source="Example")]},
    "unelevated": only("lock", keepalive=True, folder="\\"),
}

################################################################################
# Tests
################################################################################


@pytest.mark.parametrize("case", CASES)
def test_scripts_match_the_reviewed_copies(sandbox: Sandbox, case: str) -> None:
    """test_scripts_match_the_reviewed_copies

    Every script, with what is inside an elevated one, is the same as the reviewed copy (REQ-048,
    REQ-063, REQ-070, REQ-084, REQ-093, REQ-094, REQ-095).

    Args:
        sandbox (Sandbox): A fresh sandbox.
        case (str): The configuration's name.
    """
    calls = sandbox.install(CASES[case]).calls + sandbox.uninstall().calls
    parts = []
    for call in calls:
        if call.program == "powershell":
            outer = re.sub(r"(FromBase64String\(')[^']*", r"\1...", call.stdin)
            parts.append(f"######## {call.label}\n{outer}")
            if call.elevated:
                parts.append(f"######## {call.label}, elevated\n{call.script}")
    found = "\n".join(parts).replace("><", ">\n<")
    found = re.sub(r"\b[0-9a-f]{32}\b", "<install ID>", found)
    golden = GOLDEN / f"{case}.txt"
    if "UPDATE_GOLDEN" in os.environ:
        golden.parent.mkdir(exist_ok=True)
        golden.write_text(found, "utf-8")
    assert found == golden.read_text("utf-8")
