"""U-HUB-merging prflow handoff (ADR-1661 step 4, ADR-1660 section 3): the shadow job of the hub's pull request
orchestration hands a merge request it has just recorded to the hub's merge queue, end to end against a real
PostgreSQL with the merge suites' scene (a pull request of a repository the organization keeps, whose link a task of the
scene's workgroup owns).

Covered: the handoff enqueues once with the origin `coordinator` and the intent's key; a repeated pass enqueues nothing
more; off, nothing is enqueued while the intent is still recorded; a release step and an unlinked pull request are never
enqueued; a refusal of the queue (a frozen organization) leaves the recorded intent in place; the executor's shipped
assessor refuses the enqueued request, so nothing merges."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor
from agent_hub.prflow import jobs, store
from agent_hub.prflow.plan import Assessment, intent_key
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, own, pull, repo_id, set_pull

BOTH = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_MERGE_HANDOFF}))
SHADOW_ONLY = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION}))


class Clean:
    """An assessment of every head that lets the merge through (the executor revalidates it on its own)."""

    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        return Assessment(
            head_sha=pull.view.head_sha,
            review1="clean",
            review2="clean",
            light="passed",
            ready_allowed=True,
            merge_allowed=True,
        )


@pytest.fixture(autouse=True)
def _shadow() -> Iterator[None]:
    jobs._after[0] = store.FIRST
    shipped = jobs.ASSESSOR[0]
    jobs.ASSESSOR[0] = Clean()
    yield
    jobs.ASSESSOR[0] = shipped


def _sweep(checkpoints: Checkpoints, switches: features.Switches = BOTH) -> dict[str, int]:
    hub = checkpoints.outbox.hub
    return jobs.sweep(SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=switches)))


def _requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT number, origin, actor_kind, idempotency_key, state, base, head_sha FROM hub.merge_request"
        " ORDER BY created_at, id"
    )


def _recorded(checkpoints: Checkpoints, kind: str) -> int:
    rows = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.core_pull_intent WHERE kind = %s", kind)
    return int(rows[0][0])


def test_a_recorded_merge_request_enters_the_queue_once(checkpoints: Checkpoints) -> None:
    own(checkpoints, 7, pull(checkpoints, 7))
    counted = _sweep(checkpoints)
    assert counted["handoff:enqueued"] == 1
    key = intent_key("dfxswiss/agent", 7, HEAD, "merge_request")
    assert _requests(checkpoints) == [(7, "coordinator", "hub", key, "queued", "develop", HEAD)]
    again = _sweep(checkpoints)
    assert not any(name.startswith("handoff:") for name in again)
    assert len(_requests(checkpoints)) == 1


def test_off_the_intent_is_recorded_and_nothing_is_enqueued(checkpoints: Checkpoints) -> None:
    own(checkpoints, 7, pull(checkpoints, 7))
    counted = _sweep(checkpoints, SHADOW_ONLY)
    assert not any(name.startswith("handoff:") for name in counted)
    assert _recorded(checkpoints, "merge_request") == 1
    assert _requests(checkpoints) == []


def test_a_release_step_is_never_enqueued(checkpoints: Checkpoints) -> None:
    """`develop` into `staging` of the repository itself (the hub's facts say: no fork) is a release step."""
    pull(checkpoints, 7, base="staging")
    set_pull(checkpoints, 7, head="develop")
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'staging', '{\"fork\": false}', true, now(), now())",
        repo_id(checkpoints),
        desk.org,
        HEAD,
    )
    counted = _sweep(checkpoints)
    assert counted["handoff:needs_person"] == 1
    assert _requests(checkpoints) == []


def test_an_unlinked_pull_request_is_never_enqueued(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 9,"
        " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature', %s, now(), now(), 'waiting', true, false,"
        " false, now(), 'reconcile')",
        uuid7(),
        desk.org,
        repo_id(checkpoints),
        HEAD,
    )
    counted = _sweep(checkpoints)
    assert counted["handoff:unlinked"] == 1
    assert _requests(checkpoints) == []


def test_a_refusal_of_the_queue_keeps_the_recorded_intent(checkpoints: Checkpoints) -> None:
    own(checkpoints, 7, pull(checkpoints, 7))
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.writer.id,
    )
    counted = _sweep(checkpoints)
    assert counted["handoff:refused:frozen"] == 1
    assert _recorded(checkpoints, "merge_request") == 1
    assert _requests(checkpoints) == []


def test_the_shipped_executor_merges_nothing_it_was_handed(checkpoints: Checkpoints) -> None:
    """The executor's shipped writer (`Unconfigured`, restored by the suite's `fail_closed`) claims nothing: the
    enqueued request waits as it is and is never merged."""
    own(checkpoints, 7, pull(checkpoints, 7))
    _sweep(checkpoints)
    hub = checkpoints.outbox.hub
    assert executor.run_pass(hub.pool, hub.clock) == 0
    assert [row[4] for row in _requests(checkpoints)] == ["queued"]
