"""The limits of the result files of a test run (ADR-2488, `agent_hub.sessions.run_files`): the device state names them
while the switch `test_run_files` is on and null while it is off, in the form of the device state's contract, and the
runner reads exactly that value."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema

from agent_hub.features import OFF, TEST_RUN_FILES, Switches
from agent_hub.sessions import run_files
from agent_runner.workvm import resultfiles, sync

REPO_ROOT = Path(__file__).resolve().parents[4]
ON = Switches("dev", frozenset({TEST_RUN_FILES}))
NAMED = {
    "max_files": 2000,
    "max_bytes": 268435456,
    "task_bytes": 2147483648,
    "device_bytes": 17179869184,
    "keep_seconds": 86400,
}


def test_the_policy_follows_the_switch() -> None:
    assert run_files.policy(ON) == NAMED
    assert run_files.policy(OFF) is None
    assert run_files.policy(None) is None


def test_the_policy_follows_the_contract_and_the_runner_reads_it() -> None:
    document = json.loads((REPO_ROOT / "contracts/api/device-state.response.json").read_text(encoding="utf-8"))
    (active,) = [entry for entry in document["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    validator = jsonschema.Draft202012Validator(active["properties"][resultfiles.FIELD])
    validator.validate(run_files.policy(ON))
    validator.validate(None)
    assert resultfiles.of({resultfiles.FIELD: run_files.policy(ON)}) == resultfiles.Policy(**NAMED)
    assert run_files.MAX_FILES < sync.MAX_ENTRIES
    assert run_files.MAX_BYTES < sync.MAX_BYTES
    for refused in (5, {**NAMED, "more": 1}, {**NAMED, "max_files": 0}, {**NAMED, "max_bytes": sync.MAX_BYTES + 1}):
        assert not validator.is_valid(refused), refused
