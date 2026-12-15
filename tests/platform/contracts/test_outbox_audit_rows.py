"""Every audit row the runner may send is one the hub can store (HOT-41).

The outbox model of an action and its contract schema can accept a detail that the audit chain still refuses: the
plaintext guard of `agent_hub.audit.chain` refuses every detail key with a word such as `prompt`, `name` or `text`,
whatever its schema says. Such a row used to fail the whole outbox push. These tests hold every detail schema of
`enums/outbox-audit-actions.json` - the contract, its inline copy in `outbox/objects.json` and the hub's outbox
model - and every valid fixture against `validate_row`. The runner suites check every audit body the runner enqueues
the same way (`tests/platform/runner/conftest.py`).
"""

from __future__ import annotations

from typing import Any, get_args

import pytest

from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.chain import detail_key_allowed
from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.outbox.bodies import AUDIT_DETAILS, OUTBOX_AUDIT_ACTIONS, AuditBody
from tests.platform.contracts.audit_details import valid_detail
from tests.platform.contracts.audit_rows import audit_refusal, row_refusal
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json


def _outbox_detail(contracts: Contracts, action: str) -> dict[str, Any]:
    variants = contracts.schemas["outbox/objects.json"]["$defs"]["body_audit"]["oneOf"]
    [variant] = [v for v in variants if v["properties"]["action"]["const"] == action]
    detail: dict[str, Any] = variant["properties"]["detail"]
    return detail


@pytest.mark.parametrize("action", sorted(OUTBOX_AUDIT_ACTIONS))
def test_every_detail_key_of_an_outbox_audit_action_passes_the_plaintext_guard(
    contracts: Contracts, action: str
) -> None:
    keys = {
        "contract": set(contracts.schemas[f"audit/{action}.json"].get("properties", {})),
        "outbox contract": set(_outbox_detail(contracts, action).get("properties", {})),
        "hub detail schema": set(DETAIL_SCHEMAS[action]["properties"]),
        "hub outbox model": set(AUDIT_DETAILS[action].model_fields),
    }
    for source, names in keys.items():
        refused = sorted(name for name in names if not detail_key_allowed(name))
        assert refused == [], f"{action}: {source} has detail keys the audit chain refuses: {refused}"


@pytest.mark.parametrize("action", sorted(OUTBOX_AUDIT_ACTIONS))
def test_every_valid_detail_of_an_outbox_audit_action_is_a_row_the_hub_stores(action: str) -> None:
    folder = CONTRACTS / "fixtures" / "audit" / action / "valid"
    details = [valid_detail(action), *(load_json(path) for path in sorted(folder.glob("*.json")))]
    for detail in details:
        assert row_refusal(action, detail) is None, (action, detail)


def test_the_outbox_model_takes_every_outbox_audit_action() -> None:
    """`AuditBody.action` lists exactly the actions of the contract (`runner.operator_github_users` was missing)."""
    assert set(get_args(AuditBody.model_fields["action"].annotation)) == set(OUTBOX_AUDIT_ACTIONS)
    assert set(AUDIT_DETAILS) == set(OUTBOX_AUDIT_ACTIONS)


def test_every_valid_outbox_audit_fixture_is_a_row_the_hub_stores() -> None:
    samples = sorted((CONTRACTS / "fixtures" / "outbox" / "audit" / "valid").glob("*.json"))
    assert samples
    for path in samples:
        assert audit_refusal(load_json(path)) is None, path.name


def test_a_ci_job_target_that_is_not_opaque_is_refused_by_the_outbox_model() -> None:
    """Spec 16 section 18.1: `ci.job` names a head or check by an opaque ID, never by number, commit or check name;
    the contract refuses the fixture in `test_schemas.py`, the hub's model here."""
    old = load_json(CONTRACTS / "fixtures" / "outbox" / "audit" / "invalid" / "ci-job-target-not-opaque.json")
    assert audit_refusal(old) == "outbox model: request_invalid"
    assert audit_refusal({**old, "target_id": "ci:" + "0a" * 12 + ":1b2c3d4e"}) is None
    # the run and request ID of the first stage (spec 16 section 17.6) is refused as well
    first = load_json(CONTRACTS / "fixtures" / "outbox" / "audit" / "invalid" / "ci-job-target-run-and-request.json")
    assert first["target_id"] == "run:4711:42"
    assert audit_refusal(first) == "outbox model: request_invalid"
    assert audit_refusal({**first, "target_id": "ci:" + "0a" * 12}) is None


def test_a_ci_job_whose_cores_are_no_size_of_a_class_is_refused_by_the_outbox_model() -> None:
    """ADR-1085 D1, D15: `ci.job` names the cores of a size of a class table (`common.json#/$defs/vm_cpus`); the
    contract refuses the fixture in `test_schemas.py`, the hub's model (`CiJob`) here - 13 and 3 cores alike."""
    thirteen = load_json(CONTRACTS / "fixtures" / "outbox" / "audit" / "invalid" / "ci-job-cpus-thirteen.json")
    assert thirteen["detail"]["cpus"] == 13
    assert audit_refusal(thirteen) == "outbox model: request_invalid"
    assert audit_refusal({**thirteen, "detail": {**thirteen["detail"], "cpus": 3}}) == "outbox model: request_invalid"
    for cpus in (1, 2, 4, 8, 12, 16):
        assert audit_refusal({**thirteen, "detail": {**thirteen["detail"], "cpus": cpus}}) is None, cpus


def test_every_audit_action_with_a_detail_schema_has_keys_the_chain_accepts() -> None:
    """The hub's own rows pass `validate_row` as well; a key the guard refuses would fail every append of it."""
    refused = {
        action: sorted(name for name in schema["properties"] if not detail_key_allowed(name))
        for action, schema in DETAIL_SCHEMAS.items()
    }
    assert {action: names for action, names in refused.items() if names} == {}
    assert set(DETAIL_SCHEMAS) == AUDIT_ACTIONS


def test_the_check_finds_the_row_that_blocked_the_outbox() -> None:
    """The `session.continued` row of HOT-28 with `prompt_id`: the outbox model now refuses it, and the audit chain
    would have refused it even where a model let it through."""
    old = load_json(CONTRACTS / "fixtures" / "outbox" / "audit" / "invalid" / "session-continued-prompt-id.json")
    assert audit_refusal(old) == "outbox model: request_invalid"
    assert row_refusal("session.continued", old["detail"]) == "detail"
    assert not detail_key_allowed("prompt_id")
    assert detail_key_allowed("continuation_id")
