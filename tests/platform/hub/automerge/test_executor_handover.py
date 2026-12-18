"""U-HUB-automerge (ADR-1660 section 3, ADR-695 section 10): while the hub's merge executor runs with its merge App
(`merging.policy.hands_over`), an attempt auto-merge orders for a pull request of the executor's mandate goes into the
executor's queue instead of to the device: the answer and the assignment name no attempt, and the executor's outcome
settles the link at its next report. A refusal of the hub's own queue counts against the head and is never handed to
the device; a repository outside the mandate keeps the device's way."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub.merging import policy
from tests.platform.hub.automerge.test_decision import (
    assignment,
    decided,
    events,
    facts,
    merge_item,
    ready,
    shown,
)
from tests.platform.hub.contexts.support import Checkpoints


@pytest.fixture(autouse=True)
def handing_over() -> Iterator[None]:
    yield
    policy.set_hand_over(False)


def core_repo(checkpoints: Checkpoints, name: str = "dfxswiss/agent") -> None:
    """The link's core repository under the name of a repository of the executor's mandate: a first report that orders
    nothing (the guard pending) maps the link to it, then it is renamed."""
    assert decided(checkpoints, merge_item(facts(guard="pending")))[0]["reason"] == "guard"
    policy.set_hand_over(True)  # after the hub's start, which sets it from its configuration
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET full_name = %s WHERE full_name = 'invented-org/invented-core'", name
    )


def attempt_of(checkpoints: Checkpoints) -> str:
    [(attempt,)] = checkpoints.outbox.desk.rows("SELECT attempt::text FROM hub.auto_merge_state")
    return str(attempt)


def request_of(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(
        "SELECT id, origin, actor_kind, state, idempotency_key, repo, number, base FROM hub.merge_request"
    )
    return tuple(row)


def test_an_order_goes_to_the_executor_and_its_merge_ends_the_link(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    attempt = attempt_of(checkpoints)
    ident, origin, kind, state, key, repo, _number, base = request_of(checkpoints)
    assert (origin, kind, state, key, repo, base) == (
        "auto_merge",
        "hub",
        "queued",
        f"auto-{attempt}",
        "dfxswiss/agent",
        "develop",
    )
    found = assignment(checkpoints)  # the device carries nothing out and reports nothing for it
    assert found["attempt"] is None
    assert "pending_attempt" not in found
    # while the executor works, a report changes nothing
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'merged', merge_sha = %s, ended_at = now() WHERE id = %s", "c" * 40, ident
    )
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merged", "reason": None, "attempt": None}]
    assert shown(checkpoints)["state"] == "merged"
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting", "ordered", "merged"]


@pytest.mark.parametrize(
    ("ended", "reason", "state", "shown_reason"),
    [
        ("refused", "github_refused", "waiting", "refused"),
        ("cancelled", "cancelled", "merging", None),  # outdated: decided again on the same facts, handed again
        # unclear: counted against the head, and the same facts may be ordered again (ADR-695), so it is handed again
        ("failed", "attempts_exhausted", "merging", None),
    ],
)
def test_the_executors_other_ends_settle_the_attempt(
    checkpoints: Checkpoints, ended: str, reason: str, state: str, shown_reason: str | None
) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = %s, reason = %s, ended_at = now() WHERE id = %s", ended, reason, ident
    )
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (state, shown_reason, None)


def test_a_refusal_of_the_hubs_queue_counts_against_the_head_and_never_reaches_the_device(
    checkpoints: Checkpoints,
) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": "refused", "attempt": None}]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting", "ordered", "refused"]


def test_a_repository_outside_the_mandate_and_a_hub_without_its_app_keep_the_devices_way(
    checkpoints: Checkpoints,
) -> None:
    ready(checkpoints)
    [found] = decided(checkpoints, merge_item(facts()))  # `invented-org/invented-core`: not one of the eight
    assert found["attempt"] is not None
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is not None


def test_without_the_hand_over_the_device_carries_the_order_out(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(False)
    [found] = decided(checkpoints, merge_item(facts()))
    assert found["attempt"] is not None
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
