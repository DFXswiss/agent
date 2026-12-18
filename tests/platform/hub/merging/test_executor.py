"""U-HUB-merging (ADR-1660 sections 4, 5 and 7): the single merge executor writes exactly once, only after it checked
everything again right before the write; it serializes per base, survives a lost lease and an unclear answer without
a second write, and claims nothing while it has no writer.

Loss of rights during the queue: a person removed from the organization, a revoked grant, a moved head, a new policy
version, a failed assessment, a requested cancellation and a freeze each stop the queued merge before its write."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.merging import executor, policy, requests
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    Engine,
    Writer,
    ask,
    freeze_path,
    grant,
    grants_path,
    pull,
    requests_path,
    set_pull,
)
from tests.platform.hub.tasks.support import audit_rows


def queued(checkpoints: Checkpoints, number: int, engine: Engine | None = None) -> str:
    """A queued request of the writer for pull request `number`, pinned to the engine's policy version."""
    policy.configure(assessor=engine or Engine())
    writer = checkpoints.scene.writer
    pull(checkpoints, number)
    if not checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_grant WHERE person_id = %s", writer.id):
        assert grant(checkpoints, writer.id)[0] == 200
    status, body = ask(checkpoints, writer, number)
    assert status == 200, body
    return str(body["id"])


def run(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> int:
    hub = checkpoints.outbox.hub
    return executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


def state(checkpoints: Checkpoints, ident: str) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(
        "SELECT state, reason, attempts, merge_sha FROM hub.merge_request WHERE id = %s", ident
    )
    return tuple(row)


def test_a_valid_request_is_merged_once_at_its_pinned_head(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 31, engine)
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    assert writer.calls == [(ident, HEAD, "squash")]
    assert run(checkpoints, engine, writer) == 0  # nothing left: no second write
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    assert events == ["queued", "claimed", "merged"]


def test_without_a_writer_nothing_is_claimed(checkpoints: Checkpoints) -> None:
    """The shipped state (ADR-1660 section 7): no write credential, so every request waits queued."""
    ident = queued(checkpoints, 32)
    hub = checkpoints.outbox.hub
    assert executor.run_pass(hub.pool, hub.clock) == 0  # the configured fail-closed writer
    assert run(checkpoints, Engine(), Writer(on=False)) == 0
    assert state(checkpoints, ident) == ("queued", None, 0, None)


def test_the_shipped_assessor_refuses_every_merge(checkpoints: Checkpoints) -> None:
    ident = queued(checkpoints, 33)
    writer = Writer()
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=policy.Unassessed(), writer=writer)
    assert state(checkpoints, ident)[:2] == ("refused", "policy_changed")
    assert writer.calls == []


def test_a_person_who_lost_the_organization_while_queued_merges_nothing(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 34, engine)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        checkpoints.outbox.desk.org,
        checkpoints.scene.writer.id,
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "rights_lost")
    assert writer.calls == []


def test_a_grant_revoked_while_queued_stops_the_merge(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 35, engine)
    [(grant_id,)] = checkpoints.outbox.desk.rows("SELECT grant_id::text FROM hub.merge_request WHERE id = %s", ident)
    path = f"{grants_path(checkpoints)}/{grant_id}/revoke"
    assert error(checkpoints.scene.admin.browser.post(path, json={}))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "grant_revoked")
    assert writer.calls == []


def test_a_moved_head_a_new_policy_and_a_failed_assessment_stop_the_merge(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    moved = queued(checkpoints, 36, engine)
    set_pull(checkpoints, 36, head_sha="f" * 40)
    run(checkpoints, engine, writer)
    assert state(checkpoints, moved)[:2] == ("refused", "stale_head")
    newer = queued(checkpoints, 37, engine)
    engine.version_now = "policy-v2"
    run(checkpoints, engine, writer)
    assert state(checkpoints, newer)[:2] == ("refused", "policy_changed")
    engine.version_now = "policy-v1"
    failing = queued(checkpoints, 38, engine)
    engine.refuse = ("review2_missing",)
    run(checkpoints, engine, writer)
    assert state(checkpoints, failing)[:2] == ("refused", "assessment_failed")
    assert writer.calls == []


def test_a_freeze_holds_the_queue_and_a_thaw_releases_it(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 39, engine)
    admin = checkpoints.scene.admin.browser
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200
    assert run(checkpoints, engine, writer) == 0
    assert state(checkpoints, ident) == ("queued", None, 0, None)
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": False}))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_cancellation_of_a_running_request_is_honoured_before_the_write(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 40, engine)
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = now() + interval '1 hour' WHERE id = %s", ident
    )
    path = f"{requests_path(checkpoints)}/{ident}/cancel"
    status, body = error(checkpoints.scene.writer.browser.post(path, json={}))
    assert (status, body["state"], body["cancel_requested"]) == (200, "running", True)
    hub = checkpoints.outbox.hub
    [row] = desk.rows(f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s", ident)
    assert executor._run(hub.pool, hub.clock, tuple(row), engine, writer) == "cancelled"
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")
    assert writer.calls == []


def test_an_unclear_answer_is_never_written_twice(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 41, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", "unclear", 1)
    writer.done = "c" * 40  # GitHub merged it after all
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)
    assert len(writer.calls) == 1


def test_github_refusing_the_write_ends_the_request(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer(answer="refused")
    ident = queued(checkpoints, 42, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "github_refused")


def test_one_base_runs_one_merge_at_a_time_and_a_lost_lease_is_retried_then_failed(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    first = queued(checkpoints, 43, engine)
    second = queued(checkpoints, 44, engine)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    # the first request is running under a lease of another hub process: the base takes no second claim
    desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = %s WHERE id = %s",
        hub.clock() + _seconds(60),
        first,
    )
    assert executor._claim(hub.pool, hub.clock(), "dfxswiss/agent", "develop") is None
    assert state(checkpoints, second)[0] == "queued"
    # its lease runs out: it returns to the queue with one attempt more, and the oldest request runs first
    for attempt in range(1, executor.MAX_ATTEMPTS):
        desk.execute(
            "UPDATE hub.merge_request SET state = 'running', lease_until = %s WHERE id = %s",
            hub.clock() - _seconds(1),
            first,
        )
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute(executor._EXPIRED, {"now": hub.clock(), "max": executor.MAX_ATTEMPTS})
        assert state(checkpoints, first)[:3] == ("queued", "lease_expired", attempt)
    desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = %s WHERE id = %s",
        hub.clock() - _seconds(1),
        first,
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, first)[:2] == ("failed", "attempts_exhausted")
    assert state(checkpoints, second)[0] == "merged"


def _seconds(value: int) -> timedelta:
    return timedelta(seconds=value)
