"""The hub's retry schedule of the CI controller's checks (`agent_hub.capacity.ci_retry`, contracts/changes/
CI-RETRY.md): the hub decides it and sends it in every device state; it fits the contract and never repeats the end of
a check's own command."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

from agent_hub.capacity import ci_retry
from agent_hub.capacity.device_state import SECTION

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-state.response.json"


def _schema() -> dict[str, object]:
    document = json.loads(CONTRACT.read_text(encoding="utf-8"))
    return dict(document["oneOf"][1]["properties"]["ci_retry"])


def test_the_schedule_fits_the_contract_and_names_infrastructure_faults_only() -> None:
    found = ci_retry.policy()
    Draft202012Validator(_schema()).validate(found)
    assert found == {
        "api": 1,
        "attempts": 3,
        "backoff_s": [60, 300],
        "reasons": [
            "workvm_unavailable",
            "upstream_error",
            "device_short",
            "volume_failed",
            "timeout",
            "vm_lost",
            "transfer_failed",
            "start_failed",
            "runner_restarted",
        ],
        # a run the platform's own restart cut gave no result and uses up none of the runs
        "uncounted": ["runner_restarted"],
        # a heavy check runs again by itself only after such a restart
        "heavy": {"attempts": 2, "reasons": ["runner_restarted"]},
    }
    assert set(found["uncounted"]) <= {*found["reasons"], *found["heavy"]["reasons"]}
    # the end of a check's own command, and a check a person or a newer head stopped, never run again by themselves
    assert not {"failed", "timed_out", "passed", "cancelled", "superseded", "stopped", "closed"} & set(found["reasons"])


def test_the_section_of_the_capacity_area_sends_it() -> None:
    assert "ci_retry" in SECTION.fields
    errors = list(Draft202012Validator(_schema()).iter_errors({**ci_retry.policy(), "attempts": 0}))
    assert errors  # the contract's bounds hold
