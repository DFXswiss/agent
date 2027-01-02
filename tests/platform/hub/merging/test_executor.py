"""U-HUB-merging (ADR-1660 sections 3, 4, 5 and 7): the single merge executor writes exactly once, only after it checked
everything again right before the write; it serializes per base, fences a claim whose lease ran out, survives an
unclear answer without a second write, ends `failed` only after it read that GitHub did not merge, and claims nothing
while it has no writer.

Loss of rights during the queue: a person removed from the organization, a revoked grant, an ended merge order, the
auto-merge switch turned off, a moved head, a new policy version, a failed assessment, a requested cancellation and a
freeze each stop the queued merge before its write."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.coordinator import noted
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import executor, jobs, policy, requests
from agent_hub.merging.github_writer import SCOPE_REFUSED, SCOPE_UNKNOWN, AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from tests.platform.hub import installation
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    Engine,
    Writer,
    ask,
    freeze_path,
    grant,
    grants_path,
    merged_in_facts,
    open_order,
    pull,
    repo_id,
    requests_path,
    set_pull,
    switch_on,
)
from tests.platform.hub.tasks.support import audit_rows


def queued(checkpoints: Checkpoints, number: int, engine: Engine | None = None, read: Any = None) -> str:
    """A queued request of the writer for pull request `number` (read at `read`), pinned to the engine's version."""
    policy.configure(assessor=engine or Engine())
    writer = checkpoints.scene.writer
    pull(checkpoints, number, read=read)
    if not checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_grant WHERE person_id = %s", writer.id):
        assert grant(checkpoints, writer.id)[0] == 200
    status, body = ask(checkpoints, writer, number)
    assert status == 200, body
    return str(body["id"])


def automatic(checkpoints: Checkpoints, number: int, engine: Engine, **extra: Any) -> str:
    """A queued request of the hub's own paths (`enqueue_automatic`) for pull request `number`."""
    policy.configure(assessor=engine)
    desk = checkpoints.outbox.desk
    if not desk.rows("SELECT 1 FROM hub.core_pull WHERE org_id = %s AND number = %s", desk.org, number):
        pull(checkpoints, number)
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection, connection.transaction():
        made = requests.enqueue_automatic(
            connection,
            UUID(str(checkpoints.outbox.desk.wg)),
            repo="DFXswiss/agent",
            number=number,
            base="develop",
            head_sha=HEAD,
            key=f"auto-key-{number}",
            now=hub.clock(),
            **{"origin": "auto_merge", **extra},
        )
    return str(made["id"])


def run(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> int:
    hub = checkpoints.outbox.hub
    return executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


def state(checkpoints: Checkpoints, ident: str) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(
        "SELECT state, reason, attempts, merge_sha FROM hub.merge_request WHERE id = %s", ident
    )
    return tuple(row)


def running(checkpoints: Checkpoints, ident: str, lease: timedelta) -> None:
    """The request running under a claim of another worker whose lease ends `lease` from the hub's now."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = %s, claim_id = %s WHERE id = %s",
        checkpoints.outbox.hub.clock() + lease,
        uuid7(),
        ident,
    )


def row_of(checkpoints: Checkpoints, ident: str) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s", ident)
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


def test_only_the_end_of_a_request_is_noted_for_the_coordinators_step(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also without a link, and once a person's cancel ended it (`requests.note_ended`). Red before: nothing noted
    it, so the step of the pull request waited for a sweep."""
    notes = noted.Noted()
    monkeypatch.setattr(noted, "NOTED", notes)
    engine = Engine()
    repo = UUID(repo_id(checkpoints))
    queued(checkpoints, 61, engine)
    run(checkpoints, engine, Writer(answer="unclear"))
    assert notes.take()[0] == []  # it waits for its next attempt
    queued(checkpoints, 62, engine)
    run(checkpoints, engine, Writer())
    assert notes.take()[0] == [(repo, 62)]
    refused = queued(checkpoints, 63, engine)
    run(checkpoints, Engine(refuse=("checks_not_green",)), Writer())
    assert state(checkpoints, refused)[0] == "refused"
    assert notes.take()[0] == [(repo, 63)]
    browser = checkpoints.scene.writer.browser
    marked = queued(checkpoints, 64, engine)
    running(checkpoints, marked, timedelta(minutes=1))
    assert error(browser.post(f"{requests_path(checkpoints)}/{marked}/cancel", json={}))[1]["state"] == "running"
    assert notes.take()[0] == []  # only marked: the executor ends it
    ended = queued(checkpoints, 65, engine)
    assert error(browser.post(f"{requests_path(checkpoints)}/{ended}/cancel", json={}))[1]["state"] == "cancelled"
    assert notes.take()[0] == [(repo, 65)]


def test_an_end_that_cannot_be_noted_breaks_nothing(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """The end is committed already: a failed read is logged, and the sweep takes the step."""
    engine = Engine()
    ident = queued(checkpoints, 66, engine)
    monkeypatch.setattr(requests, "_ENDED_PULL", "SELECT 1 / 0 WHERE %s IS NOT NULL")
    assert run(checkpoints, engine, Writer()) == 1
    assert state(checkpoints, ident)[0] == "merged"


def test_the_hubs_request_that_gives_way_to_a_person_is_noted(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the hub's request ended `superseded` and nothing noted it. A note that cannot be made never refuses
    the person's request."""
    notes = noted.Noted()
    monkeypatch.setattr(noted, "NOTED", notes)
    engine, writer = Engine(), checkpoints.scene.writer
    assert grant(checkpoints, writer.id)[0] == 200
    first = automatic(checkpoints, 67, engine)
    assert ask(checkpoints, writer, 67)[0] == 200
    assert state(checkpoints, first)[:2] == ("cancelled", "superseded")
    assert notes.take()[0] == [(UUID(repo_id(checkpoints)), 67)]
    second = automatic(checkpoints, 68, engine)
    monkeypatch.setattr(requests, "_ENDED_PULL", "SELECT 1 / 0 WHERE %s IS NOT NULL")
    status, body = ask(checkpoints, writer, 68)
    assert (status, body["state"]) == (200, "queued")
    assert state(checkpoints, second)[:2] == ("cancelled", "superseded")
    assert notes.take()[0] == []


def test_without_a_writer_nothing_is_claimed(checkpoints: Checkpoints) -> None:
    """The shipped state (ADR-1660 section 7): no write credential, so every request waits queued as it is."""
    ident = queued(checkpoints, 32)
    hub = checkpoints.outbox.hub
    assert executor.run_pass(hub.pool, hub.clock) == 0  # the configured fail-closed writer
    assert run(checkpoints, Engine(), Writer(on=False)) == 0
    assert state(checkpoints, ident) == ("queued", None, 0, None)


def _other_orgs_request(checkpoints: Checkpoints, number: int) -> tuple[str, str]:
    """A queued request of another organization B (a row as the hub's own path writes it): its ID and B's ID."""
    ident, org = uuid7(), uuid7()
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at)"
        " VALUES (%s, %s, %s, 'dfxswiss/agent', %s, 'develop', %s, 'hub', 'merge_order', %s, 'queued', %s, %s)",
        ident,
        org,
        uuid7(),
        number,
        HEAD,
        f"other-org-{number}",
        now - timedelta(minutes=5),  # older than A's: it would come first in the pass
        now - timedelta(minutes=5),
    )
    return str(ident), str(org)


def test_a_request_of_an_organization_the_writer_cannot_write_for_is_never_claimed(checkpoints: Checkpoints) -> None:
    """The writer can write for organization A only (its provider holds A's verified installation). B's pending
    request, older than A's, is neither claimed nor put back nor audited, pass after pass, and takes no place of A's:
    A merges with exactly one write (task #2184's second defect)."""

    class OrgWriter(Writer):
        def organizations(self) -> frozenset[str]:
            return frozenset({str(checkpoints.outbox.desk.org)})

    engine, writer = Engine(), OrgWriter()
    other, _other_org = _other_orgs_request(checkpoints, 41)
    before = row_of(checkpoints, other)
    ident = queued(checkpoints, 42, engine)
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    assert writer.calls == [(ident, HEAD, "squash")]
    for _ in range(3):
        assert run(checkpoints, engine, writer) == 0
    assert row_of(checkpoints, other) == before  # unchanged: never claimed, put back or looked at
    assert other not in engine.assessed
    audited = [row for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT) if other in str(row)]
    assert audited == []


def test_a_writer_that_can_write_for_no_organization_claims_nothing(checkpoints: Checkpoints) -> None:
    class NoneWriter(Writer):
        def organizations(self) -> frozenset[str]:
            return frozenset()

    ident = queued(checkpoints, 43)
    assert run(checkpoints, Engine(), NoneWriter()) == 0
    assert state(checkpoints, ident) == ("queued", None, 0, None)


def test_the_real_writer_merges_a_once_with_one_pinned_put_and_never_mints_for_b(checkpoints: Checkpoints) -> None:
    """The shared provider holds organization A's chosen installation and is verified; B's request waits. One pass
    merges A's request with exactly one pinned PUT on one minted token; B gets no claim, no assessment, no mint and no
    audit row, also in later passes."""
    import httpx  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: PLC0415

    from agent_hub.dfx_app.tokens import HubTokens  # noqa: PLC0415
    from tests.platform.hub.dfx_app.support import APP_ID, OURS, Bindings, GitHub, provider  # noqa: PLC0415

    org_a = str(checkpoints.outbox.desk.org)
    github = GitHub()
    made = provider(
        github,
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        tenant=org_a,
        binding=Bindings(bound={(org_a, APP_ID): OURS}),
    )
    made.verify()
    engine = Engine()
    other, _org_b = _other_orgs_request(checkpoints, 51)
    before = row_of(checkpoints, other)
    ident = queued(checkpoints, 52, engine)
    github.answers[("PUT", "/repos/dfxswiss/agent/pulls/52/merge")] = (200, {"merged": True, "sha": "c" * 40}, {})
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    assert run(checkpoints, engine, writer) == 1  # type: ignore[arg-type]
    assert run(checkpoints, engine, writer) == 0  # type: ignore[arg-type]
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    puts = [call for call in github.requests() if call.method == "PUT"]
    assert [(call.path, call.body["sha"]) for call in puts] == [("/repos/dfxswiss/agent/pulls/52/merge", HEAD)]
    assert all(mint.body["repositories"] == ["agent"] for mint in github.mints())
    assert row_of(checkpoints, other) == before
    assert other not in engine.assessed
    assert [row for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT) if other in str(row)] == []


def test_the_shipped_assessor_and_writer_refuse_everything(checkpoints: Checkpoints) -> None:
    ident = queued(checkpoints, 33, policy.Unassessed())  # type: ignore[arg-type]
    writer = Writer()
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=policy.Unassessed(), writer=writer)
    assert state(checkpoints, ident)[:2] == ("refused", "assessment_unavailable")
    assert writer.calls == []
    request = executor.pinned(row_of(checkpoints, ident))
    assert not policy.Unassessed().assess(request).passes
    shipped = policy.Unconfigured()
    assert (shipped.available(), shipped.merged_at(request)) == (False, None)
    assert shipped.merge(request, "squash").outcome == "refused"


def test_the_job_runs_only_while_its_switch_is_on(checkpoints: Checkpoints) -> None:
    ident = queued(checkpoints, 34)
    hub = checkpoints.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=Switches("stg")))
    assert jobs.execute(context) == 0
    context.config.features = Switches("local", frozenset({MERGE_EXECUTOR}))
    assert jobs.execute(context) == 0  # on, but the shipped writer claims nothing
    assert state(checkpoints, ident) == ("queued", None, 0, None)


def test_a_person_who_lost_the_organization_while_queued_merges_nothing(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 35, engine)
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
    ident = queued(checkpoints, 36, engine)
    [(grant_id,)] = checkpoints.outbox.desk.rows("SELECT grant_id::text FROM hub.merge_request WHERE id = %s", ident)
    path = f"{grants_path(checkpoints)}/{grant_id}/revoke"
    assert error(checkpoints.scene.admin.browser.post(path, json={}))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "grant_revoked")
    assert writer.calls == []


def test_a_moved_head_a_new_policy_and_a_failed_assessment_stop_the_merge(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    moved = queued(checkpoints, 37, engine)
    set_pull(checkpoints, 37, head_sha="f" * 40)
    run(checkpoints, engine, writer)
    assert state(checkpoints, moved)[:2] == ("refused", "stale_head")
    newer = queued(checkpoints, 38, engine)
    engine.version_now = "policy-v2"
    run(checkpoints, engine, writer)
    assert state(checkpoints, newer)[:2] == ("refused", "policy_changed")
    engine.version_now = "policy-v1"
    failing = queued(checkpoints, 39, engine)
    engine.refuse = ("review2_missing",)
    run(checkpoints, engine, writer)
    assert state(checkpoints, failing)[:2] == ("refused", "assessment_failed")
    assert writer.calls == []


def test_a_request_pinned_to_the_previous_revision_of_the_rules_is_refused(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revision 10 of the assessment's rules (`merge_engine.ENGINE`: a head of result rows alone without a review record
    has no unknown count of merge blockers) is another policy version than revision 9, so a request pinned before it
    is refused instead of merged under the changed rules."""
    with monkeypatch.context() as earlier:
        earlier.setattr(merge_engine, "ENGINE", "9")
        previous = merge_engine._version()
    assert int(merge_engine.ENGINE) >= 10
    assert previous != merge_engine.VERSION
    assert merge_engine._version() == merge_engine.VERSION
    engine, writer = Engine(version_now=previous), Writer()
    ident = queued(checkpoints, 4310, engine)
    [(pinned,)] = checkpoints.outbox.desk.rows("SELECT policy_version FROM hub.merge_request WHERE id = %s", ident)
    assert pinned == previous
    engine.version_now = merge_engine.VERSION
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "policy_changed")
    assert writer.calls == []


@pytest.mark.parametrize(
    ("refused", "reason"),
    [
        (("approvals_missing",), "approvals_missing"),
        (("checks_not_green",), "checks_not_green"),
        (("branch_protected",), "branch_protected"),
        (("facts_unread",), "assessment_failed"),  # no facts of the head: unclear, never a refusal of it
        (("merge_criteria",), "assessment_failed"),
        (("review2_missing", "approvals_missing"), "assessment_failed"),  # the decision engine's own first reason
    ],
)
def test_the_workgroups_criteria_name_their_refusal_of_the_head(
    checkpoints: Checkpoints, refused: tuple[str, ...], reason: str
) -> None:
    """ADR-1316 D-7: a refusal of the workgroup's own criteria of exactly the head (`policy.HEAD_CRITERIA`) is the
    request's reason itself, so auto-merge takes it as a refusal of the head; every other failure stays
    `assessment_failed`."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 98, engine)
    engine.refuse = refused
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", reason)
    assert writer.calls == []
    [row] = [row for row in audit_rows(checkpoints.outbox.desk, "pr.merge_request") if row[3]["event"] == "refused"]
    assert row[3]["reason"] == reason


def test_a_freeze_holds_the_queue_and_a_thaw_releases_it(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 40, engine)
    admin = checkpoints.scene.admin.browser
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200
    assert run(checkpoints, engine, writer) == 0
    assert state(checkpoints, ident) == ("queued", None, 0, None)
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": False}))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_freeze_during_the_assessment_requeues_without_a_write(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    writer = Writer()

    def freeze_now() -> None:
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
            desk.org,
            checkpoints.scene.admin.id,
        )

    engine = Engine(during=freeze_now)
    ident = queued(checkpoints, 41, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", "frozen", 0, None)
    assert writer.calls == []


@pytest.mark.parametrize("thawed", [False, True])
def test_a_freeze_the_stored_decision_saw_requeues_and_never_refuses(checkpoints: Checkpoints, thawed: bool) -> None:
    """ADR-2363: the freeze begins after the executor's own first check (`revalidate`) and before the stored decision,
    which answers `policy.FROZEN`. Whether the freeze still holds at the second check or ended before it, the request
    goes back to `queued` with the reason `frozen` and no attempt, never `refused` with `assessment_failed`; once the
    decision no longer names the freeze, it merges."""
    desk = checkpoints.outbox.desk
    writer = Writer()

    def set_freeze(frozen: bool) -> None:
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
            desk.org,
            frozen,
            checkpoints.scene.admin.id,
        )

    def freeze_during_the_decision() -> None:
        set_freeze(True)  # after `revalidate`'s first check, before the decision reads it
        if thawed:
            set_freeze(False)  # and over again before the second check

    engine = Engine(during=freeze_during_the_decision, refuse=(policy.FROZEN,))
    ident = queued(checkpoints, 42, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", "frozen", 0, None)
    assert writer.calls == []
    assert executor._failed(policy.Assessment(False, "", "v", None, (policy.FROZEN,))) == executor.REQUEUED
    set_freeze(False)
    engine.during = None
    engine.refuse = ()
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_cancellation_of_a_running_request_is_honoured_before_the_write(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 42, engine)
    running(checkpoints, ident, timedelta(hours=1))
    path = f"{requests_path(checkpoints)}/{ident}/cancel"
    status, body = error(checkpoints.scene.writer.browser.post(path, json={}))
    assert (status, body["state"], body["cancel_requested"]) == (200, "running", True)
    again = error(checkpoints.scene.writer.browser.post(path, json={}))  # asked again: nothing changes
    assert (again[0], again[1]["updated_at"]) == (200, body["updated_at"])
    hub = checkpoints.outbox.hub
    assert executor._run(hub.pool, hub.clock, row_of(checkpoints, ident), engine, writer) == "cancelled"
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")
    assert writer.calls == []


def test_a_claim_whose_lease_was_taken_over_writes_nothing(checkpoints: Checkpoints) -> None:
    """Fencing: while this worker assesses, its lease runs out and another worker claims the request again; this one
    leaves it (`lost`) and never writes, the other one merges it once."""
    hub = checkpoints.outbox.hub
    writer = Writer()
    taken: list[tuple[Any, ...]] = []

    def take_over() -> None:
        ident = engine.assessed[-1]
        running(checkpoints, ident, timedelta(seconds=-1))  # the lease of this claim ran out
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute(executor._EXPIRED, {"now": hub.clock()})
        org, repo, base = UUID(str(checkpoints.outbox.desk.org)), "dfxswiss/agent", "develop"
        taken.append(executor._claim(hub.pool, hub.clock(), org, repo, base) or ())

    engine = Engine(during=take_over)
    ident = queued(checkpoints, 43, engine)
    claimed = executor._claim(
        hub.pool, hub.clock(), UUID(str(checkpoints.outbox.desk.org)), "dfxswiss/agent", "develop"
    )
    assert claimed is not None
    assert executor._run(hub.pool, hub.clock, claimed, engine, writer) == "lost"
    assert writer.calls == []
    engine.during = None
    assert executor._run(hub.pool, hub.clock, taken[0], engine, writer) == "merged"
    assert writer.calls == [(ident, HEAD, "squash")]


def test_a_merge_answered_for_a_taken_over_claim_records_nothing_of_it(checkpoints: Checkpoints) -> None:
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    ident = queued(checkpoints, 44)
    other = uuid7()
    writer = Writer(
        during=lambda: desk.execute("UPDATE hub.merge_request SET claim_id = %s WHERE id = %s", other, ident)
    )
    engine = Engine()
    policy.configure(assessor=engine)
    claimed = executor._claim(hub.pool, hub.clock(), UUID(str(desk.org)), "dfxswiss/agent", "develop")
    assert claimed is not None
    assert executor._run(hub.pool, hub.clock, claimed, engine, writer) == "lost"
    assert state(checkpoints, ident)[0] == "running"  # the other claim settles it


@pytest.mark.parametrize("answer", ["refused", "unclear"])
def test_a_refusal_or_unclear_answer_for_a_taken_over_claim_records_nothing(
    checkpoints: Checkpoints, answer: str
) -> None:
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    ident = queued(checkpoints, 60)
    other = uuid7()
    writer = Writer(
        answer=answer,
        during=lambda: desk.execute("UPDATE hub.merge_request SET claim_id = %s WHERE id = %s", other, ident),
    )
    engine = Engine()
    policy.configure(assessor=engine)
    claimed = executor._claim(hub.pool, hub.clock(), UUID(str(desk.org)), "dfxswiss/agent", "develop")
    assert claimed is not None
    assert executor._run(hub.pool, hub.clock, claimed, engine, writer) == "lost"
    assert state(checkpoints, ident) == ("running", None, 0, None)


def test_a_lease_that_ran_out_during_the_assessment_writes_nothing(checkpoints: Checkpoints) -> None:
    """The lease ran out while the engine assessed and nobody claimed the request again: the claim still holds the row,
    but its lease no longer does, so it writes nothing and leaves the request to the next pass's expiry."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    engine, writer = Engine(during=lambda: hub.clock.advance(executor.LEASE_SECONDS + 1)), Writer()
    ident = queued(checkpoints, 61, engine)
    claimed = executor._claim(hub.pool, hub.clock(), UUID(str(desk.org)), "dfxswiss/agent", "develop")
    assert claimed is not None
    assert executor._run(hub.pool, hub.clock, claimed, engine, writer) == "lost"
    assert writer.calls == []
    assert state(checkpoints, ident)[0] == "running"
    engine.during = None
    run(checkpoints, engine, writer)  # the expiry returns it, the retry reads, assesses and merges once
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)
    assert len(writer.calls) == 1


def test_a_frozen_or_busy_base_takes_no_place_of_the_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One base per pass: an older queued request of a frozen other organization is left out, so this organization's
    request still merges in the pass (a base with a running request is left out the same way, `_BASES`)."""
    desk = checkpoints.outbox.desk
    frozen_org = uuid7()
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        frozen_org,
        checkpoints.scene.admin.id,
    )
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', 1, 'develop',"
        " %s, 'user', %s, 'api', %s, 'frozen-key-1', 'queued', now() - interval '1 hour', now() - interval '1 hour')",
        uuid7(),
        frozen_org,
        uuid7(),
        HEAD,
        uuid7(),
        uuid7(),
    )
    monkeypatch.setattr(executor, "BASES_PER_PASS", 1)
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 62, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_facts_that_changed_at_execution_stop_the_merge(checkpoints: Checkpoints) -> None:
    """At execution the hub reader's facts decide again: a pull request closed, moved to another base, or no longer
    held as a coordinated repository of the organization (`pull_unknown`)."""
    engine, writer = Engine(), Writer()
    closed = queued(checkpoints, 64, engine)
    set_pull(checkpoints, 64, state="closed")
    run(checkpoints, engine, writer)
    moved = queued(checkpoints, 65, engine)
    set_pull(checkpoints, 65, base="feature-x")
    run(checkpoints, engine, writer)
    gone = queued(checkpoints, 66, engine)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = 'dfxswiss/agent'")
    run(checkpoints, engine, writer)
    assert [state(checkpoints, ident)[:2] for ident in (closed, moved, gone)] == [
        ("refused", "not_open"),
        ("refused", "base_mismatch"),
        ("refused", "pull_unknown"),
    ]
    assert writer.calls == []


def test_the_job_runs_a_pass_with_the_configured_seams(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 67, engine)
    policy.configure(assessor=engine, writer_=writer)
    hub = checkpoints.outbox.hub
    context = SimpleNamespace(
        pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=Switches("local", frozenset({MERGE_EXECUTOR})))
    )
    assert jobs.execute(context) == 1
    assert state(checkpoints, ident)[0] == "merged"


def test_a_refusal_after_an_unclear_write_that_went_through_ends_merged(checkpoints: Checkpoints) -> None:
    """The first write timed out but GitHub merged late; the retry's read did not see it yet, the second write is
    refused as already merged. Nothing is read after the refusal (KONZEPT E-93, Review 2 of #4187 at 515e2272): the
    request waits `merge_unconfirmed` until the hub's own synced facts show the merge, then ends `merged` with the
    commit they name - never `refused`."""
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 68, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", "unclear", 1)
    reads: list[str | None] = [None]  # before the second write: not yet; no read after its refusal
    writer.answer = "refused"
    writer.merged_at = lambda request: reads.pop(0)  # type: ignore[method-assign]
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert reads == []
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 1, None)
    merged_in_facts(checkpoints, 68)
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)
    assert len(writer.calls) == 2


def test_a_cancel_during_a_failing_assessment_ends_cancelled(checkpoints: Checkpoints) -> None:
    """The second check runs every other check before it judges the assessment (`assessment_failed` is the last
    reason): a cancellation that came while the engine failed the head ends the request `cancelled`."""
    desk = checkpoints.outbox.desk
    engine, writer = Engine(refuse=("review2_missing",)), Writer()
    ident = queued(checkpoints, 69, engine)
    engine.during = lambda: desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")


def test_a_busy_base_takes_no_place_of_a_pass_of_one(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older base of the organization with a running request (and an older request queued behind it) is left out,
    so a pass of one base still merges the request of a free base."""
    desk = checkpoints.outbox.desk

    def row(state_: str, key: str, number: int) -> None:
        running_ = state_ == "running"
        desk.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
            " origin, grant_id, idempotency_key, state, lease_until, claim_id, created_at, updated_at) VALUES (%s, %s,"
            " %s, 'dfxswiss/agent', %s, 'feature-y', %s, 'user', %s, 'api', %s, %s, %s, %s, %s,"
            " now() - interval '1 hour', now() - interval '1 hour')",
            uuid7(),
            desk.org,
            desk.wg,
            number,
            HEAD,
            checkpoints.scene.admin.id,
            uuid7(),
            key,
            state_,
            checkpoints.outbox.hub.clock() + timedelta(hours=1) if running_ else None,
            uuid7() if running_ else None,
        )

    row("running", "busy-key-1", 901)
    row("queued", "busy-key-2", 902)
    monkeypatch.setattr(executor, "BASES_PER_PASS", 1)
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 70, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_claim_takes_nothing_of_a_frozen_organization_an_empty_or_a_locked_base(checkpoints: Checkpoints) -> None:
    """`_claim` itself refuses a frozen organization (a freeze between the pass's list of bases and its claim) and a
    base with nothing queued; a queued row another transaction holds is skipped, so the pass goes on to the next
    base."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    org = UUID(str(desk.org))
    engine, writer = Engine(), Writer()
    assert executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop") is None  # nothing queued
    ident = queued(checkpoints, 71, engine)
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.merge_request WHERE id = %s FOR UPDATE", (ident,))
        assert run(checkpoints, engine, writer) == 0  # listed, but its row is locked: skipped
    assert state(checkpoints, ident) == ("queued", None, 0, None)
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    assert executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop") is None
    assert writer.calls == []


def test_an_exhausted_request_whose_claim_was_taken_over_is_left(checkpoints: Checkpoints) -> None:
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    ident = queued(checkpoints, 72)
    desk.execute("UPDATE hub.merge_request SET attempts = %s WHERE id = %s", executor.MAX_ATTEMPTS, ident)
    claimed = executor._claim(hub.pool, hub.clock(), UUID(str(desk.org)), "dfxswiss/agent", "develop")
    assert claimed is not None
    desk.execute("UPDATE hub.merge_request SET claim_id = %s WHERE id = %s", uuid7(), ident)
    assert executor._exhausted(hub.pool, hub.clock, claimed) == "lost"
    assert state(checkpoints, ident)[0] == "running"  # the other claim settles it


def test_an_error_of_one_request_never_stops_the_pass(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 63, engine)

    def broken() -> None:
        raise RuntimeError("assessor down")

    engine.during = broken
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident)[0] == "running"  # left to its lease, never written
    assert writer.calls == []


def test_an_unclear_answer_is_never_written_twice(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 45, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", "unclear", 1)
    writer.done = "c" * 40  # GitHub merged it after all
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)
    assert len(writer.calls) == 1


def test_an_unclear_answer_waits_longer_with_every_attempt(checkpoints: Checkpoints) -> None:
    """GitHub fails for some minutes: the request is written again after 1 and 2 minutes and ends after 4 more, never
    in the next passes (red before: three passes of 10 seconds used up its attempts). The end names the missing answer,
    not the head."""
    hub = checkpoints.outbox.hub
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 97, engine)
    run(checkpoints, engine, writer)
    for attempt, minutes in enumerate((1, 2, 4), start=1):
        assert state(checkpoints, ident)[:3] == ("queued", "unclear", attempt)
        assert len(writer.calls) == attempt
        hub.clock.advance(60 * minutes - 1)
        assert run(checkpoints, engine, writer) == 0
        hub.clock.advance(2)
        assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident)[:3] == ("failed", "unclear", executor.MAX_ATTEMPTS)
    assert len(writer.calls) == executor.MAX_ATTEMPTS


def test_exhausted_attempts_end_failed_only_after_the_merge_was_read(checkpoints: Checkpoints) -> None:
    hub = checkpoints.outbox.hub
    engine, writer = Engine(), Writer(answer="unclear")
    merged_late = queued(checkpoints, 46, engine)
    for attempt in range(1, executor.MAX_ATTEMPTS + 1):
        run(checkpoints, engine, writer)
        assert state(checkpoints, merged_late)[:3] == ("queued", "unclear", attempt)
        hub.clock.advance(executor.RECHECK_SECONDS * 2 ** (attempt - 1) + 1)
    writer.done = "c" * 40  # the third unclear write went through: the read finds it
    run(checkpoints, engine, writer)
    assert state(checkpoints, merged_late) == ("merged", None, executor.MAX_ATTEMPTS, "c" * 40)
    writer.done = None
    never = queued(checkpoints, 47, engine)
    for attempt in range(executor.MAX_ATTEMPTS + 1):
        run(checkpoints, engine, writer)
        hub.clock.advance(executor.RECHECK_SECONDS * 2**attempt + 1)
    assert state(checkpoints, never)[:3] == ("failed", "unclear", executor.MAX_ATTEMPTS)
    assert len(writer.calls) == 2 * executor.MAX_ATTEMPTS


def test_github_refusing_the_write_ends_the_request(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer(answer="refused")
    ident = queued(checkpoints, 48, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "github_refused")


def test_one_base_runs_one_merge_at_a_time_and_a_lost_lease_is_retried(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    hub, org = checkpoints.outbox.hub, UUID(str(checkpoints.outbox.desk.org))
    first = queued(checkpoints, 49, engine)
    hub.clock.advance(1)  # the first is the older one: the queue's order is its creation time
    second = queued(checkpoints, 50, engine)
    # the first request runs under a lease of another hub process: the base takes no second claim
    running(checkpoints, first, timedelta(seconds=60))
    assert executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop") is None
    assert run(checkpoints, engine, writer) == 0
    assert state(checkpoints, second)[0] == "queued"
    # its lease runs out: it returns to the queue with one attempt more and runs first, the oldest
    running(checkpoints, first, timedelta(seconds=-1))
    run(checkpoints, engine, writer)
    assert state(checkpoints, first) == ("merged", None, 1, "c" * 40)
    assert state(checkpoints, second)[0] == "queued"
    run(checkpoints, engine, writer)
    assert state(checkpoints, second)[0] == "merged"
    expired = [
        row[3] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT) if row[3]["event"] == "lease_expired"
    ]
    assert expired == [
        {"event": "lease_expired", "origin": "api", "state": "queued", "reason": "lease_expired", "attempts": 1}
    ]


def test_the_hubs_own_paths_enter_the_same_queue(checkpoints: Checkpoints) -> None:
    """ADR-1660 section 3: `enqueue_automatic` pins and checks like a person's request, never a release base, the same
    key answers the first request; the executor merges it while the auto-merge switch is on - also in a workgroup
    that never set it (ADR-695 "merge by default") - and refuses it once a person switched it off."""
    engine, writer = Engine(), Writer()
    merged = automatic(checkpoints, 51, engine)  # no row of the switch: on
    again = automatic(checkpoints, 51, engine)
    assert again == merged
    run(checkpoints, engine, writer)
    assert state(checkpoints, merged)[0] == "merged"
    switch_on(checkpoints, enabled=False)
    off = automatic(checkpoints, 52, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, off)[:2] == ("refused", "switch_off")
    assert writer.calls == [(merged, HEAD, "squash")]
    [(kind, origin, actor)] = checkpoints.outbox.desk.rows(
        "SELECT actor_kind, origin, actor_id FROM hub.merge_request WHERE id = %s", merged
    )
    assert (kind, origin, actor) == ("hub", "auto_merge", None)


def test_an_ended_merge_order_stops_its_queued_merge(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    switch_on(checkpoints)
    order = open_order(checkpoints)
    ident = automatic(checkpoints, 53, engine, origin="merge_order", order=UUID(order))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.auto_merge_order SET ended_by = set_by, ended_at = now() WHERE id = %s", order
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "order_ended")
    switch_on(checkpoints, enabled=False)
    off = automatic(checkpoints, 54, engine, origin="coordinator")
    run(checkpoints, engine, writer)
    assert state(checkpoints, off)[:2] == ("refused", "switch_off")
    assert writer.calls == []


def test_the_automatic_door_refuses_what_a_person_would_be_refused(checkpoints: Checkpoints) -> None:
    engine = Engine()
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    automatic(checkpoints, 55, engine)
    wg = UUID(str(desk.wg))

    def enqueue(**changed: Any) -> dict[str, Any]:
        values: dict[str, Any] = {
            "origin": "auto_merge",
            "repo": "dfxswiss/agent",
            "number": 55,
            "base": "develop",
            "head_sha": HEAD,
            "key": "auto-key-55",
            "now": hub.clock(),
        }
        target = changed.pop("wg", wg)
        values.update(changed)
        with hub.pool.connection() as connection, connection.transaction():
            return requests.enqueue_automatic(connection, target, **values)

    def refused(**changed: Any) -> Any:
        with pytest.raises(HubError) as caught:
            enqueue(**changed)
        return caught.value.code, caught.value.detail

    assert refused(base="main") == ("request_invalid", {"pointers": ["/base"]})
    # a repository the organization does not keep is refused like an unknown pull request (its scope decides)
    assert refused(repo="dfxswiss/other", key="auto-key-other-repo")[0] == "not_found"
    assert refused(repo="not a name", key="auto-key-bad-name") == ("request_invalid", {"pointers": ["/repo"]})
    assert refused(head_sha="d" * 40)[1] == {"reason": "idempotency_mismatch"}
    assert refused(key="auto-key-other")[1] == {"reason": "duplicate"}
    assert refused(wg=uuid7(), key="auto-key-elsewhere")[0] == "not_found"
    with pytest.raises(ValueError, match="origin"):
        enqueue(origin="api")
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    pull(checkpoints, 56)
    assert refused(number=56, key="auto-key-56")[1] == {"reason": "frozen"}


def test_an_enqueued_request_waits_without_an_attempt_and_ends_merged_on_the_read(checkpoints: Checkpoints) -> None:
    """A base with a merge queue (ADR-1471): the writer enqueues the pinned head; the request waits `queued` with the
    reason `enqueued` and no attempt, a later request of the same base is not held back by it, and the next claim reads
    GitHub's merge first and ends `merged` without a second write."""
    hub = checkpoints.outbox.hub
    engine, writer = Engine(), Writer(answer="enqueued")
    first = queued(checkpoints, 81, engine)
    hub.clock.advance(1)
    second = queued(checkpoints, 82, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, first) == ("queued", "enqueued", 0, None)
    run(checkpoints, engine, writer)  # the second, not the waiting first
    assert state(checkpoints, second) == ("queued", "enqueued", 0, None)
    assert [call[0] for call in writer.calls] == [first, second]
    assert run(checkpoints, engine, writer) == 0  # both were looked at just now (`RECHECK_SECONDS`)
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    before = len(audit_rows(checkpoints.outbox.desk, requests.AUDIT))
    run(checkpoints, engine, writer)  # still in the merge queue: back unchanged, no audit row, no second write
    assert state(checkpoints, first) == ("queued", "enqueued", 0, None)
    assert len(audit_rows(checkpoints.outbox.desk, requests.AUDIT)) == before
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    writer.done = "c" * 40
    run(checkpoints, engine, writer)
    assert state(checkpoints, second) == ("merged", None, 0, "c" * 40)  # the one looked at longest ago
    assert len(writer.calls) == 2
    assert writer.dequeued == []
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    assert events.count("requeued") == 2


def enqueued(checkpoints: Checkpoints, number: int, engine: Engine, writer: Writer) -> str:
    """A request the writer put into its base's merge queue, due for its next look."""
    ident = queued(checkpoints, number, engine)
    writer.answer = "enqueued"
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("queued", "enqueued")
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    return ident


def test_a_request_recorded_before_the_executor_is_wired_is_pinned_to_the_hubs_rules(checkpoints: Checkpoints) -> None:
    """The version needs no read (`merge_engine.VERSION`): a request recorded while the executor is off, or before the
    hub's start put its assessor in place, is decided under exactly those rules - never refused `policy_changed`."""
    policy.configure()
    person = checkpoints.scene.writer
    pull(checkpoints, 79)
    assert grant(checkpoints, person.id)[0] == 200
    status, body = ask(checkpoints, person, 79)
    assert status == 200, body
    [(version,)] = checkpoints.outbox.desk.rows(
        "SELECT policy_version FROM hub.merge_request WHERE id = %s", body["id"]
    )
    assert version == merge_engine.VERSION
    engine, writer = Engine(version_now=merge_engine.VERSION), Writer()
    run(checkpoints, engine, writer)
    assert state(checkpoints, str(body["id"]))[0] == "merged"


@pytest.mark.parametrize("pinned_before", [True, False])
def test_a_request_pinned_by_a_hub_of_the_revision_before_is_refused(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, pinned_before: bool
) -> None:
    """Revision 10 let a person's pull request on a release path pass without the two conditions of the rules documents
    (ADR-4767), so what it queued is never merged under the rules of now, and a hub of it that still runs beside this
    one merges nothing this one queued. Red while `ENGINE` stays "10": both hubs name one version and it is merged."""
    with monkeypatch.context() as patch:
        patch.setattr(merge_engine, "ENGINE", "10")
        before = merge_engine._version()
    pinned, decides = (before, merge_engine.VERSION) if pinned_before else (merge_engine.VERSION, before)
    ident, writer = queued(checkpoints, 80, Engine(version_now=pinned)), Writer()
    run(checkpoints, Engine(version_now=decides), writer)
    assert state(checkpoints, ident)[:2] == ("refused", "policy_changed")
    assert writer.calls == []


def test_a_cancel_of_an_enqueued_request_takes_it_out_of_the_merge_queue_first(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 85, engine, writer)
    path = f"{requests_path(checkpoints)}/{ident}/cancel"
    status, body = error(checkpoints.scene.writer.browser.post(path, json={}))
    assert (status, body["state"], body["cancel_requested"]) == (200, "queued", True)
    desk = checkpoints.outbox.desk
    changes = "SELECT 1 FROM hub.audit WHERE target_id = %s AND action = 'pr.merge_request'"
    audits = len(desk.rows(changes, ident))
    # the same cancel again is settled (`requests._settled`): answered as it is, with no write of the request
    status, again = error(checkpoints.scene.writer.browser.post(path, json={}))
    assert (status, again["state"], again["cancel_requested"]) == (200, "queued", True)
    assert len(desk.rows(changes, ident)) == audits
    writer.leaves = False  # GitHub does not say it left the queue: never settled
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("queued", "enqueued")
    writer.leaves = True
    hub = checkpoints.outbox.hub
    assert run(checkpoints, engine, writer) == 0  # GitHub did not say it left: looked at again after a while
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")
    assert writer.dequeued == [ident, ident]
    assert len(writer.calls) == 1


def test_a_freeze_takes_an_enqueued_request_out_of_the_merge_queue(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 86, engine, writer)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", "frozen", 0)
    assert writer.dequeued == [ident]
    [(at,)] = desk.rows("SELECT enqueued_at FROM hub.merge_request WHERE id = %s", ident)
    assert at is None
    assert run(checkpoints, engine, writer) == 0  # frozen: nothing more is taken


@pytest.mark.parametrize("stopped", ["stale_head", "cancelled"])
def test_nothing_is_read_at_github_once_the_writer_took_the_entry_out(checkpoints: Checkpoints, stopped: str) -> None:
    """Follow-up of #5291 (KONZEPT E-93): a check stops an enqueued request, and the writer takes its entry out of the
    merge queue (`policy.REMOVED`). The entry was still there, so the queue did not merge it: the request ends as that
    check says, and GitHub is not asked again. Red before: GitHub was read after the removal, and that read's failure
    decided the end."""
    engine, writer = Engine(), Gone(gone=False)
    ident = enqueued(checkpoints, 87, engine, writer)
    if stopped == "stale_head":
        set_pull(checkpoints, 87, head_sha="d" * 40)
    else:
        path = f"{requests_path(checkpoints)}/{ident}/cancel"
        assert error(checkpoints.scene.writer.browser.post(path, json={}))[0] == 200
    run(checkpoints, engine, writer)
    ended = "cancelled" if stopped == "cancelled" else "refused"
    assert state(checkpoints, ident) == (ended, stopped, 0, None)
    assert (writer.dequeued, writer.late, len(writer.calls)) == ([ident], [], 1)


def test_a_first_enqueue_the_queue_merged_waits_for_the_hubs_facts(checkpoints: Checkpoints) -> None:
    """Review 1 of #4418, to-do 1 (ADR-1660 section 4): GitHub's merge queue merged the first enqueue, the reader
    already keeps the pull request closed, and GitHub's read does not show the merge yet. The look fails `not_open`;
    the request has no attempt, but its enqueue was sent, so it waits for the hub's facts (`MERGED_BY_QUEUE`) and
    their proof ends it `merged`. Red before: it ended `refused` with `not_open` at once."""
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 95, engine, writer)
    set_pull(checkpoints, 95, state="merged")  # the reader saw the queue's merge, the mirror not yet
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0, None)
    assert writer.dequeued == [ident]
    merged_in_facts(checkpoints, 95)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    assert len(writer.calls) == 1  # the enqueue alone


@dataclass
class Gone(Writer):
    """A writer whose `dequeue` finds the entry gone (or takes it out, `gone` false); GitHub answers no read after that
    (`late` keeps each)."""

    gone: bool = True
    late: list[str] = field(default_factory=list)

    def merged_at(self, request: Pinned) -> str | None:
        if self.dequeued:
            self.late.append(request.id)
            raise WriterError(SCOPE_REFUSED)
        return super().merged_at(request)


@pytest.mark.parametrize("stopped", ["grant_revoked", "policy_changed", "cancelled"])
def test_an_entry_gone_from_the_queue_waits_for_the_hubs_facts_whatever_stopped_it(
    checkpoints: Checkpoints, stopped: str
) -> None:
    """Review of #5035, to-do 248: GitHub's merge queue merged the first enqueue while GitHub's read lags behind, and
    a check fails that says nothing of it - the authority went, the policy moved, or the person cancels. The writer no
    longer finds the entry (`policy.GONE`), so the request waits for the hub's facts, which end it `merged`, without an
    attempt and without a further read at GitHub, whose failure would lose that doubt (Review 2 of #5144). Red before:
    it ended `refused` or `cancelled` at once and for good."""
    engine, writer = Engine(), Gone()
    ident = enqueued(checkpoints, 96, engine, writer)
    if stopped == "grant_revoked":
        [(grant_id,)] = checkpoints.outbox.desk.rows(
            "SELECT grant_id::text FROM hub.merge_request WHERE id = %s", ident
        )
        path = f"{grants_path(checkpoints)}/{grant_id}/revoke"
        assert error(checkpoints.scene.admin.browser.post(path, json={}))[0] == 200
    elif stopped == "policy_changed":
        engine.version_now = "policy-v2"
    else:
        path = f"{requests_path(checkpoints)}/{ident}/cancel"
        assert error(checkpoints.scene.writer.browser.post(path, json={}))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0, None)
    assert writer.dequeued == [ident]
    merged_in_facts(checkpoints, 96)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    assert (len(writer.calls), writer.late) == (1, [])  # the enqueue alone


@pytest.mark.parametrize("merged", [True, False])
def test_an_entry_gone_during_a_freeze_is_settled_by_the_hubs_facts_alone(
    checkpoints: Checkpoints, merged: bool
) -> None:
    """Review 2 of #5144 (KONZEPT E-93): the look of a frozen organization finds the entry gone. The request waits for
    the hub's facts, also through the freeze, and they end it `merged`; without them it ends `failed` after
    `CONFIRM_SECONDS`, and neither then nor after the freeze does a claim read GitHub for it, assess it or write it
    again. Red before: it went back as `frozen` with an attempt, and its next claim read GitHub."""
    engine, writer = Engine(), Gone()
    ident = enqueued(checkpoints, 97, engine, writer)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0, None)
    if merged:  # the delivery of the queue's merge comes while the organization is still frozen
        merged_in_facts(checkpoints, 97)
    else:
        desk.execute("UPDATE hub.merge_freeze SET frozen = false WHERE org_id = %s", desk.org)
    clock = checkpoints.outbox.hub.clock
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    if not merged:
        assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0, None)
        clock.advance(executor.CONFIRM_SECONDS)
        run(checkpoints, engine, writer)
    ended = ("merged", None, 0, "c" * 40) if merged else ("failed", executor.MERGE_UNCONFIRMED, 0, None)
    assert state(checkpoints, ident) == ended
    assert (len(writer.calls), writer.late) == (1, [])  # the enqueue alone
    assert engine.assessed == [ident]


@pytest.mark.parametrize("frozen", [False, True], ids=["open", "frozen"])
@pytest.mark.parametrize("attempts", [0, 1])
@pytest.mark.parametrize("cancelled", [False, True], ids=["kept", "cancelled"])
def test_a_new_head_ends_a_request_whose_entry_is_gone_at_once(
    checkpoints: Checkpoints, cancelled: bool, attempts: int, frozen: bool
) -> None:
    """Review 2 of #5144: a push over the enqueued head makes GitHub drop its entry. The hub's row names the new head,
    so the old one was never merged and no fact can prove it: the request ends at once, also with an attempt before and
    during a freeze (follow-up of #5209), and the new head is ordered right after it. Red before: it waited for a proof
    that could not come, and the new request was refused `duplicate` for up to ten minutes."""
    engine, writer = Engine(), Gone()
    ident = enqueued(checkpoints, 98, engine, writer)
    person, head, desk = checkpoints.scene.writer, "d" * 40, checkpoints.outbox.desk
    desk.execute("UPDATE hub.merge_request SET attempts = %s WHERE id = %s", attempts, ident)
    if cancelled:
        path = f"{requests_path(checkpoints)}/{ident}/cancel"
        assert error(person.browser.post(path, json={}))[0] == 200
    set_pull(checkpoints, 98, head_sha=head)
    if frozen:
        freeze(checkpoints)
    run(checkpoints, engine, writer)
    ended = ("cancelled", "cancelled") if cancelled else ("refused", "stale_head")
    assert state(checkpoints, ident) == (*ended, attempts, None)
    assert (writer.dequeued, writer.late) == ([ident], [])
    desk.execute("UPDATE hub.merge_freeze SET frozen = false WHERE org_id = %s", desk.org)  # it refuses every new one
    status, body = ask(checkpoints, person, 98, head_sha=head)
    assert (status, body.get("state")) == (200, "queued"), body


def freeze(checkpoints: Checkpoints) -> None:
    """Freeze every merge of the organization."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )


@pytest.mark.parametrize("frozen", [False, True], ids=["open", "frozen"])
@pytest.mark.parametrize("cancelled", [False, True], ids=["kept", "cancelled"])
def test_a_push_during_the_wait_for_the_hubs_facts_ends_the_request_at_once(
    checkpoints: Checkpoints, cancelled: bool, frozen: bool
) -> None:
    """Follow-up of #5209: the request waits for the hub's facts of its head already when a push comes, also through a
    freeze and after a cancel. The next pass ends it, GitHub is not asked, and the new head is ordered right after it.
    Red before: it waited on, and the new request was refused `duplicate` for up to ten minutes."""
    engine, writer = Engine(), Gone()
    ident = enqueued(checkpoints, 99, engine, writer)
    person, head, desk = checkpoints.scene.writer, "d" * 40, checkpoints.outbox.desk
    engine.version_now = "policy-v2"  # a check stops it, and its entry is gone
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0, None)
    if cancelled:
        path = f"{requests_path(checkpoints)}/{ident}/cancel"
        assert error(person.browser.post(path, json={}))[0] == 200
    if frozen:
        freeze(checkpoints)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "queued"  # the same head: it waits on
    set_pull(checkpoints, 99, head_sha=head)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    ended = ("cancelled", "cancelled") if cancelled else ("refused", "stale_head")
    assert state(checkpoints, ident) == (*ended, 0, None)
    assert (len(writer.calls), writer.late) == (1, [])  # the enqueue alone
    desk.execute("UPDATE hub.merge_freeze SET frozen = false WHERE org_id = %s", desk.org)
    status, body = ask(checkpoints, person, 99, head_sha=head)
    assert (status, body.get("state")) == (200, "queued"), body


@pytest.mark.parametrize("cancelled", [False, True], ids=["kept", "cancelled"])
def test_a_late_delivery_of_an_earlier_push_ends_no_waiting_request(checkpoints: Checkpoints, cancelled: bool) -> None:
    """Review 2 of #5251: two pushes carry the same GitHub time, and the delivery of the first one comes last, so the
    hub's row names the head before the pinned one while the request waits. GitHub merged the pinned head, and the
    facts show it a moment later: the request waits until then and ends `merged`. Red before: that row ended it
    `refused` with `stale_head`, after a cancel `cancelled`."""
    engine, writer = Engine(), Gone()
    ident = enqueued(checkpoints, 100, engine, writer)
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    engine.version_now = "policy-v2"  # a check stops it, and its entry is gone
    run(checkpoints, engine, writer)
    if cancelled:
        path = f"{requests_path(checkpoints)}/{ident}/cancel"
        assert error(checkpoints.scene.writer.browser.post(path, json={}))[0] == 200
    # both pushes came before the request, which the hub's clock times (the scene's row carries the database's time)
    [(pushed, pinned)] = desk.rows("SELECT created_at, head_sha FROM hub.merge_request WHERE id = %s", ident)
    set_pull(checkpoints, 100, head_sha="d" * 40, updated_at=pushed)
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0, None)
    set_pull(checkpoints, 100, head_sha=pinned, updated_at=pushed)
    merged_in_facts(checkpoints, 100)
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    assert (len(writer.calls), writer.late) == (1, [])  # the enqueue alone


@pytest.mark.parametrize("later", [False, True], ids=["before the write", "after the write"])
def test_another_head_ends_a_doubt_only_where_it_came_after_the_write(checkpoints: Checkpoints, later: bool) -> None:
    """Follow-up of #5291: after the request was ordered, another head is pushed and the pinned one put back in the same
    second; then the write of the pinned head gets an unclear answer, and the delivery of the other head comes last.
    GitHub may have merged the pinned head, so the request waits for the hub's facts and ends `merged` with them. Red
    before: that row ended it `refused` with `stale_head`, since it was later than the request. A head pushed after the
    write still ends it at once."""
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 104, engine)
    clock = checkpoints.outbox.hub.clock
    clock.advance(executor.LATER_SECONDS + 10)
    pushed = clock()
    clock.advance(20)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.UNCLEAR, 1, None)
    if later:
        pushed = clock() + timedelta(seconds=executor.LATER_SECONDS + 1)
    set_pull(checkpoints, 104, head_sha="d" * 40, updated_at=pushed)
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    if later:
        assert state(checkpoints, ident) == ("refused", "stale_head", 1, None)
        return
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 1, None)
    set_pull(checkpoints, 104, head_sha=HEAD, updated_at=pushed)
    merged_in_facts(checkpoints, 104)
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)
    assert len(writer.calls) == 1


def test_another_head_ends_no_doubt_of_a_write_that_kept_no_time(checkpoints: Checkpoints) -> None:
    """Follow-up of #5402: a hub before `written_at` wrote the request and got an unclear answer, then the hub of this
    code takes over. Another head in the reader's row, later than the request, may be one pushed before that write with
    the pinned one put back, so the request waits for the hub's facts and ends `merged` with them. Red before: the
    missing time counted as the request's creation, and it ended `refused` with `stale_head`."""
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 105, engine)
    clock = checkpoints.outbox.hub.clock
    clock.advance(executor.LATER_SECONDS + 10)
    pushed = clock()
    clock.advance(20)
    run(checkpoints, engine, writer)
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET written_at = NULL WHERE id = %s", ident)
    set_pull(checkpoints, 105, head_sha="d" * 40, updated_at=pushed)
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 1, None)
    set_pull(checkpoints, 105, head_sha=HEAD, updated_at=pushed)
    merged_in_facts(checkpoints, 105)
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)
    assert len(writer.calls) == 1


@pytest.mark.parametrize("before", ["untouched", "changed", "tried"])
def test_a_later_head_ends_a_request_the_hub_stopped_with_before_its_first_send(
    checkpoints: Checkpoints, before: str
) -> None:
    """Follow-up of #5562: the executor stops after the claim and before any send, the lease runs out, and another head
    is pushed. No write of the request can have merged the pinned head, so it ends `refused` with `stale_head` at once
    and holds the new head back no more. Red before: it kept no time of a write, as one an older hub wrote, and waited
    for the facts. One that changed before its first claim may be such a request and still waits, and so does one in
    place of a tried request, which begins with an attempt and no other change (`requests._TRIED`)."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 106, engine)
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    clock.advance(10)
    if before == "changed":
        desk.execute("UPDATE hub.merge_request SET updated_at = %s WHERE id = %s", clock(), ident)
    if before == "tried":
        desk.execute(requests._TRIED, ident)
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        row = connection.execute(f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s", (ident,)).fetchone()
        executor._running(connection, cast(Any, row), clock())
    [(created, written)] = desk.rows("SELECT created_at, written_at FROM hub.merge_request WHERE id = %s", ident)
    assert written == (created if before == "untouched" else None)
    clock.advance(executor.LEASE_SECONDS + 1)
    set_pull(checkpoints, 106, head_sha="d" * 40, updated_at=clock())
    run(checkpoints, engine, writer)
    if before == "untouched":
        assert state(checkpoints, ident) == ("refused", "stale_head", 1, None)
    else:
        assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 1 + (before == "tried"), None)
    assert writer.calls == []


def test_the_head_of_a_row_outside_the_core_repositories_ends_no_doubt() -> None:
    """Follow-up of #5209: the head of such a row may be a push a session registered, not one the hub read at GitHub.
    It says nothing of the pinned head, so no statement runs (there is no connection here) and the request waits for
    the hub's facts. Red before: another head of that row ended the doubt."""
    row: list[Any] = [None] * (executor.ORIGIN + 1)
    row[executor.ORIGIN] = requests.OUTSIDE
    assert not executor._head_moved(cast(Any, None), tuple(row))


def test_a_request_github_dropped_from_the_queue_is_assessed_and_written_again(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 88, engine, writer)
    writer.in_queue, writer.answer = False, "merged"
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 1, "c" * 40)  # the drop counted an attempt
    assert len(writer.calls) == 2
    assert engine.assessed.count(ident) == 2


def test_a_request_github_keeps_dropping_from_the_queue_ends_after_its_attempts(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 89, engine, writer)
    writer.in_queue = False  # every enqueue is dropped again (its queue check fails on the merge result)
    for _ in range(executor.MAX_ATTEMPTS):
        run(checkpoints, engine, writer)
        checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    assert state(checkpoints, ident)[:3] == ("failed", "attempts_exhausted", executor.MAX_ATTEMPTS)
    assert len(writer.calls) == executor.MAX_ATTEMPTS


def test_a_cancel_of_a_request_back_in_the_queue_during_a_freeze_ends_it_at_once(checkpoints: Checkpoints) -> None:
    """A running request marked `cancel_requested`, put back `frozen`, is no running and no enqueued one: the next
    cancel ends it at once, also while the freeze keeps the executor from taking it."""
    ident = queued(checkpoints, 90)
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.merge_request SET cancel_requested = true, reason = 'frozen' WHERE id = %s", ident)
    path = f"{requests_path(checkpoints)}/{ident}/cancel"
    status, body = error(checkpoints.scene.writer.browser.post(path, json={}))
    assert (status, body["state"]) == (200, "cancelled")


def test_a_writer_without_its_token_costs_no_attempt(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 91, engine)

    def down(request: Any, method: str) -> Any:
        raise WriterError("unreachable")

    writer.merge = down  # type: ignore[method-assign]
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", executor.UNWRITTEN, 0)
    assert run(checkpoints, engine, writer) == 0  # not again at once: a writer that keeps failing loops not
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    writer.merge = Writer().merge  # type: ignore[method-assign]
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_request_without_fresh_facts_waits_for_them_and_merges_once_they_are_built(checkpoints: Checkpoints) -> None:
    """Incident of 2026-12-22: agent#2035 was finished, and the hub refused three merge requests with
    `assessment_failed`, blocker `facts` ("The hub has no fresh facts of the head."), until a person merged it by hand.
    Red on the old state: the first pass refused it. Now it waits without an attempt, is assessed again within
    seconds once the reader kept fresh facts of its head - only looked at meanwhile, so many passes write one
    `claimed` and one `requeued` row (Review 1 of #2043) - and merges once the facts are there."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 92, engine)
    engine.refuse = (policy.FACTS_PENDING,)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", policy.FACTS_PENDING, 0)
    assert run(checkpoints, engine, writer) == 0  # not in the same second: no busy loop
    for _ in range(3):  # no build yet: looked at, never claimed or assessed again
        checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
        run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", policy.FACTS_PENDING, 0)
    assert engine.assessed == [ident]
    engine.refuse = ()  # the reader built the facts of the head
    built(checkpoints, ident)
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 0, "c" * 40)
    assert writer.calls == [(ident, HEAD, "squash")]
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    assert events == ["queued", "claimed", "requeued", "claimed", "merged"]


def built(checkpoints: Checkpoints, ident: str, began: Any = None) -> None:
    """A build of the request's head kept now (the reader's `hub.core_pull_facts` row of its pull request), its
    `built_at` the time the build began (`began`, else now) as `hubfacts.build_due` keeps it: the head, the base and
    the facts with whether the checks were read, together (`core_pull_facts_check`), and as `source_read_at` the
    reader's time of the pull request's row the build followed (`hub.core_pull.read_at`, written by the database's
    clock in this scene, so never before the row's `changed_at`), at least now."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT r.id, m.number, r.org_id, m.head_sha, m.base,"
        " jsonb_build_object('heavy_rows_v2', 'success', 'rules_files', 'none'), true, %s,"
        " GREATEST(%s, p.read_at) FROM hub.merge_request m"
        " JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo"
        " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number WHERE m.id = %s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, built_at = EXCLUDED.built_at",
        now if began is None else began,
        now,
        ident,
    )
    assert checkpoints.outbox.desk.rows(
        "SELECT 1 FROM hub.core_pull_facts f JOIN hub.merge_request m ON m.number = f.number WHERE m.id = %s", ident
    )


def test_a_build_begun_before_the_request_went_back_ends_its_wait(checkpoints: Checkpoints) -> None:
    """Review 2 of #2043: the reader keeps a build with the time it began, so a build begun while the request was
    assessed is kept with an earlier `built_at` than the request's return. Red when the wait ended only on a build
    begun after it: the request waited for the next rebuild. Now fresh facts of its head end the wait, whenever the
    build began."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 96, engine)
    began = checkpoints.outbox.hub.clock()
    checkpoints.outbox.hub.clock.advance(2)
    engine.refuse = (policy.FACTS_PENDING,)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("queued", policy.FACTS_PENDING)
    engine.refuse = ()
    built(checkpoints, ident, began)  # kept after the return, begun before it
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_request_assessed_pending_again_goes_back_without_a_second_requeued_row(checkpoints: Checkpoints) -> None:
    """Review 1 of #2043: a request already waiting for facts that is claimed again - the kept facts looked fresh - and
    still assessed `facts_pending` goes back to `queued` without an attempt and without a second `requeued` row, due
    again `FACTS_RECHECK_SECONDS` later."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 97, engine)
    engine.refuse = (policy.FACTS_PENDING,)
    run(checkpoints, engine, writer)
    built(checkpoints, ident)
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)  # claimed and assessed again: still pending
    now = checkpoints.outbox.hub.clock()
    assert state(checkpoints, ident)[:3] == ("queued", policy.FACTS_PENDING, 0)
    assert engine.assessed == [ident, ident]
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    assert events == ["queued", "claimed", "requeued", "claimed"]
    [(looked,)] = checkpoints.outbox.desk.rows("SELECT looked_at FROM hub.merge_request WHERE id = %s", ident)
    assert looked == now - timedelta(seconds=executor.RECHECK_SECONDS - executor.FACTS_RECHECK_SECONDS)
    assert writer.calls == []


@pytest.mark.parametrize(
    ("platform", "outdated"),
    [(False, [(94,), (96,)]), (True, [(94,), (95,), (96,)])],
    ids=["GitHub runs the light checks", "the platform runs them"],
)
def test_a_merge_makes_the_older_facts_of_the_other_migrations_of_its_base_old(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, platform: bool, outdated: list[tuple[int]]
) -> None:
    """Review 2 of #2914: two pull requests that add the same number are each sound on the base before the merge.
    Red on the old state: the second one's facts stayed fresh until GitHub's push event came. Now the merge itself
    makes them old, so the second one waits for a build on the new base; a head without a migration keeps its facts.
    Where the platform runs the light checks it loses them as well: the merge may have changed the definition of the
    checks the head passed under (#4579)."""
    monkeypatch.setattr(executor, "light", SimpleNamespace(platform_runs=lambda _repo: platform))
    engine, writer = Engine(), Writer()
    first = queued(checkpoints, 93, engine)
    checkpoints.outbox.hub.clock.advance(1)
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    read = now - timedelta(minutes=1)  # on the hub's clock: a row's `changed_at` never goes back afterwards
    kinds = (("true", 94), ("false", 95), ("null", 96))
    others = {name: queued(checkpoints, number, engine, read) for name, number in kinds}
    for ident in others.values():
        built(checkpoints, ident)
    for name, number in kinds:
        facts = f'{{"migration_files": {name}}}'
        desk.execute("UPDATE hub.core_pull_facts SET facts = %s::jsonb WHERE number = %s", facts, number)
    old = "SELECT p.number FROM hub.core_pull p JOIN hub.core_pull_facts f USING (repo_id, number)"
    old += " WHERE p.changed_at > f.source_read_at ORDER BY 1"
    assert desk.rows(old) == []
    checkpoints.outbox.hub.clock.advance(1)
    seen: list[list[tuple[int]]] = []  # what a reader of the committed rows finds when the views' job is woken
    monkeypatch.setattr("agent_hub.pulls.told.outdated", lambda: seen.append(desk.rows(old)))
    run(checkpoints, engine, writer)
    assert state(checkpoints, first)[0] == "merged"
    assert [state(checkpoints, ident)[0] for ident in others.values()] == ["queued"] * 3
    assert desk.rows(old) == outdated
    assert seen == [outdated], "their pages are told once, after the commit (KONZEPT E-105)"


@dataclass
class Waiting(Engine):
    """The fake decision engine, answering `facts_pending` for the requests of `waiting` only."""

    waiting: set[str] = field(default_factory=set)

    def assess(self, request: policy.Pinned) -> policy.Assessment:
        if request.id not in self.waiting:
            return super().assess(request)
        self.assessed.append(request.id)
        return policy.Assessment(False, request.head_sha, self.version_now, None, (policy.FACTS_PENDING,))


def _two_of_one_base(checkpoints: Checkpoints) -> tuple[Waiting, Writer, str, str]:
    """An older request of a base that waits for facts (assessed once, back to `queued`) and a younger one of the same
    base that would pass."""
    engine, writer = Waiting(), Writer()
    older = queued(checkpoints, 98, engine)
    # a second later: on the same hub time the queue's order (`executor._RANK`, then the ID) would pick either one
    checkpoints.outbox.hub.clock.advance(1)
    younger = queued(checkpoints, 99, engine)
    engine.waiting.add(older)
    run(checkpoints, engine, writer)  # one claim per base and pass: the older one, which goes back to wait
    assert state(checkpoints, older)[:2] == ("queued", policy.FACTS_PENDING)
    assert state(checkpoints, younger)[:2] == ("queued", None)
    return engine, writer, older, younger


def test_a_request_waiting_for_facts_holds_back_no_younger_request_of_its_base(checkpoints: Checkpoints) -> None:
    """Review 2 of #2043: the waiting request is the oldest due one of its base, so each pass looked only at it, and
    no younger request of the base merged for up to 30 minutes. Red on the old state: the younger one stays queued.
    Now the pass that only looks at the waiting one takes the younger one and merges it."""
    engine, writer, older, younger = _two_of_one_base(checkpoints)
    checkpoints.outbox.hub.clock.advance(jobs.INTERVAL_SECONDS)
    run(checkpoints, engine, writer)
    assert state(checkpoints, younger) == ("merged", None, 0, "c" * 40)
    assert state(checkpoints, older)[:3] == ("queued", policy.FACTS_PENDING, 0)
    assert writer.calls == [(younger, HEAD, "squash")]
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    assert events == ["queued", "queued", "claimed", "requeued", "claimed", "merged"]


def test_a_pass_looks_at_no_more_than_its_bound_of_waiting_requests_of_a_base(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`PENDING_PER_BASE` bounds the waiting requests one pass looks at in one base: beyond it the pass ends the base,
    and the next request of it waits for the next pass."""
    engine, writer, older, younger = _two_of_one_base(checkpoints)
    monkeypatch.setattr(executor, "PENDING_PER_BASE", 0)
    checkpoints.outbox.hub.clock.advance(jobs.INTERVAL_SECONDS)
    run(checkpoints, engine, writer)
    assert state(checkpoints, younger)[:2] == ("queued", None)  # not taken in this pass
    assert state(checkpoints, older)[:2] == ("queued", policy.FACTS_PENDING)
    assert writer.calls == []


def test_a_request_waiting_for_facts_whose_head_moves_ends_at_the_next_look(checkpoints: Checkpoints) -> None:
    """Review 1 of #2043: the reader builds only the new head's facts, so a request that waited for a build of its
    pinned head would hold the pull request's one live request for 30 minutes. It is claimed at the next look once the
    reader's row no longer holds its head, and ends `stale_head`; nothing is written."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 94, engine)
    engine.refuse = (policy.FACTS_PENDING,)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("queued", policy.FACTS_PENDING)
    set_pull(checkpoints, 94, head_sha="f" * 40)
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "stale_head")
    assert writer.calls == []


def test_a_request_waiting_for_facts_whose_authority_ends_ends_at_the_next_look(checkpoints: Checkpoints) -> None:
    """Review 1 of #2043: a hub request that waits for facts while the workgroup's auto-merge switch goes off is claimed
    at the next look and ends `switch_off`, assessed only once and with nothing written."""
    engine, writer = Engine(), Writer()
    switch_on(checkpoints)
    ident = automatic(checkpoints, 95, engine)
    engine.refuse = (policy.FACTS_PENDING,)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("queued", policy.FACTS_PENDING)
    switch_on(checkpoints, enabled=False)
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "switch_off")
    assert engine.assessed == [ident]
    assert writer.calls == []


def test_a_request_whose_facts_never_come_ends_after_its_wait(checkpoints: Checkpoints) -> None:
    """A reader that never builds the facts leaves no request queued for ever: after `FACTS_WAIT_SECONDS` it ends
    `assessment_failed` with the blocker `facts_pending`, and nothing is written."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 93, engine)
    engine.refuse = (policy.FACTS_PENDING,)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "queued"
    checkpoints.outbox.hub.clock.advance(executor.FACTS_WAIT_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("refused", "assessment_failed", 0)
    [blockers] = checkpoints.outbox.desk.rows("SELECT blockers FROM hub.merge_request WHERE id = %s", ident)
    assert list(blockers[0]) == [policy.FACTS_PENDING]
    assert writer.calls == []


def test_a_look_whose_request_changed_meanwhile_writes_nothing(checkpoints: Checkpoints) -> None:
    """A look holds no claim: a request another worker settled, or whose base another request runs meanwhile, is left
    as it is (`lost`)."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 92, engine, writer)
    org = UUID(str(desk.org))
    looked = executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop")
    assert looked is not None
    assert looked[executor.STATE] == "queued"  # looked at, not claimed
    desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now() WHERE id = %s", ident)
    assert executor._run(hub.pool, hub.clock, looked, engine, writer) == "lost"
    other = enqueued(checkpoints, 93, engine, writer)
    looked = executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop")
    assert looked is not None
    desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", other)
    running(checkpoints, queued(checkpoints, 94, engine), timedelta(seconds=60))  # the base runs another one
    assert executor._run(hub.pool, hub.clock, looked, engine, writer) == "lost"
    assert state(checkpoints, other)[:2] == ("queued", "enqueued")


def test_the_assessor_learns_who_asked_and_through_which_path(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    person = queued(checkpoints, 83, engine)
    order = open_order(checkpoints)
    hub_path = automatic(checkpoints, 84, engine, origin="merge_order", order=UUID(order))
    run(checkpoints, engine, writer)
    run(checkpoints, engine, writer)
    seen = {request.id: request for request in engine.seen}
    org = str(checkpoints.outbox.desk.org)
    assert (seen[person].person, seen[person].origin, seen[person].org) == (True, "api", org)
    assert (seen[hub_path].person, seen[hub_path].origin) == (False, "merge_order")


def test_the_job_wires_the_shared_provider_once_and_stays_fail_closed_without_it(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer only, on the hub's shared credential provider of the one App of DFX Agent: the assessor the hub's
    start put in place (ADR-1688) stays; without the provider there is no writer and no other way to a token."""
    hub = checkpoints.outbox.hub
    engine = Engine()
    policy.configure(assessor=engine)
    features = Switches("local", frozenset({MERGE_EXECUTOR}))
    bare = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=features))
    assert jobs.tokens_of(bare) is None
    assert jobs.wire(bare) is False
    assert isinstance(policy.writer(), policy.Unconfigured)
    # another object under the name (for example a dict of OAuth tokens) is no provider: no writer
    for other in ({"dfxswiss/agent": "t"}, SimpleNamespace(token=lambda repo, permissions: "t"), "t"):
        assert jobs.tokens_of(SimpleNamespace(github_tokens=other)) is None
    # also on a hub with the organization's installation (ADR-1778), whose record does not make it the token source
    installed = SimpleNamespace(config=installation.config(features), github_tokens={"dfxswiss/agent": "t"})
    assert jobs.wire(installed) is False
    assert isinstance(policy.writer(), policy.Unconfigured)
    tokens = SimpleNamespace(
        token=lambda repo, permissions: "t", drop=lambda repo, permissions, token: None, installed=frozenset
    )
    # the provider without the organization it acts for wires nothing (ADR-1778)
    unorganized = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=installation.config(features, org=None))
    unorganized.github_tokens = tokens
    assert jobs.wire(unorganized) is False
    # the provider's path needs nothing of the reader App (no `AGENT_HUB_GITHUB_APP_*`, record or API setting)
    context = SimpleNamespace(
        pool=hub.pool, clock=hub.clock, config=installation.config(features, github_api_url=None), github_tokens=tokens
    )
    context.config.github_app = None
    assert jobs.tokens_of(context) is tokens
    monkeypatch.setattr(executor, "run_pass", lambda pool, clock: 0)
    assert jobs.execute(context) == 0
    assert policy.current() is engine
    assert isinstance(policy.writer(), AppWriter)
    policy.configure()
    jobs.execute(context)  # wired once per process
    assert isinstance(policy.writer(), policy.Unconfigured)


def test_a_read_of_github_that_keeps_failing_never_holds_a_request_without_end(checkpoints: Checkpoints) -> None:
    """After an unclear write, the read whether GitHub merged it fails (the App cannot see the repository): each failed
    read counts an attempt and waits a minute instead of holding its base, and after `MAX_ATTEMPTS` it ends `failed` -
    by its own passes. A cancel stops it: its write may have merged, so it waits for the hub's facts and ends
    `cancelled` only after `CONFIRM_SECONDS` without them (follow-up of #4452, point 2: before, the cancel ended it at
    once without looking at the proof)."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 95, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", "unclear", 1)

    def unread(request: Any) -> Any:
        raise WriterError("http_404")

    writer.merged_at = unread  # type: ignore[method-assign]
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", executor.READ_FAILED, 2)
    assert run(checkpoints, engine, writer) == 0  # not again at once
    for attempts in range(3, executor.MAX_ATTEMPTS + 1):
        hub.clock.advance(executor.RECHECK_SECONDS + 1)
        assert run(checkpoints, engine, writer) == 0  # each wait is twice the one before
        hub.clock.advance(executor.RECHECK_SECONDS)
        run(checkpoints, engine, writer)
        assert state(checkpoints, ident)[:3] == ("queued", executor.READ_FAILED, attempts)
    hub.clock.advance(4 * executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("failed", executor.READ_FAILED, executor.MAX_ATTEMPTS)
    assert len(writer.calls) == 1  # never written again blindly
    # a cancel that came while it ran stops it at its next look; without the facts it ends after the wait
    other = queued(checkpoints, 96, engine)
    run(checkpoints, engine, writer)
    desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", other)
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, other)[:2] == ("queued", executor.MERGE_UNCONFIRMED)
    hub.clock.advance(executor.CONFIRM_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, other)[:2] == ("cancelled", "cancelled")
    assert len(writer.calls) == 2  # each request written once


def _fails(writer: Writer, code: str) -> None:
    """From now on the read of GitHub whether a request merged fails with `code`."""

    def merged_at(request: Pinned) -> str | None:
        raise WriterError(code)

    writer.merged_at = merged_at  # type: ignore[method-assign]


@pytest.mark.parametrize("reason", sorted(requests.PASSING_ENDS))
def test_a_restart_during_an_outage_keeps_the_reason_a_request_ends_with(checkpoints: Checkpoints, reason: str) -> None:
    """Review 1 of #4825: a request at its third attempt waits `unclear` or `read_failed`, the hub restarts and does not
    know the repository scope yet, and only then GitHub answers that it did not merge. The end keeps the reason, which
    auto-merge counts nowhere; red before: `writer_unavailable` took its place, and it ended `attempts_exhausted`."""
    clock = checkpoints.outbox.hub.clock
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 98, engine)
    run(checkpoints, engine, writer)
    if reason == executor.READ_FAILED:
        _fails(writer, "http_502")
    for attempts in range(2, executor.MAX_ATTEMPTS + 1):
        clock.advance(4 * executor.RECHECK_SECONDS + 1)
        run(checkpoints, engine, writer)
        assert state(checkpoints, ident)[:3] == ("queued", reason, attempts)
    _fails(writer, SCOPE_UNKNOWN)
    for _ in range(2):  # the scope stays unknown for a while: no attempt, the same reason, the longer wait
        clock.advance(4 * executor.RECHECK_SECONDS + 1)
        run(checkpoints, engine, writer)
        assert state(checkpoints, ident)[:3] == ("queued", reason, executor.MAX_ATTEMPTS)
        clock.advance(4 * executor.RECHECK_SECONDS - 1)
        assert run(checkpoints, engine, writer) == 0
    writer.merged_at = lambda request: None  # type: ignore[method-assign]
    clock.advance(2)
    written = len(writer.calls)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("failed", reason, executor.MAX_ATTEMPTS)
    assert len(writer.calls) == written


@pytest.mark.parametrize("reason", sorted(requests.PASSING_ENDS))
def test_a_stopped_worker_keeps_the_reason_a_request_waited_with(checkpoints: Checkpoints, reason: str) -> None:
    """The hub stops twice while it runs a request GitHub gave no answer to. Red before: `lease_expired` took the place
    of the reason, and the request ended `attempts_exhausted`, which counts against the head."""
    clock = checkpoints.outbox.hub.clock
    engine, writer = Engine(), Writer(answer="unclear")
    ident = queued(checkpoints, 101, engine)
    run(checkpoints, engine, writer)
    attempts = 1
    if reason == executor.READ_FAILED:
        _fails(writer, "http_502")
        clock.advance(executor.RECHECK_SECONDS + 1)
        run(checkpoints, engine, writer)
        attempts = 2
    assert state(checkpoints, ident)[:3] == ("queued", reason, attempts)
    for stopped in range(attempts + 1, executor.MAX_ATTEMPTS + 1):
        running(checkpoints, ident, timedelta(seconds=-1))
        assert run(checkpoints, engine, writer) == 1  # only taken back: it waits longer with every attempt
        assert state(checkpoints, ident)[:3] == ("queued", reason, stopped)
    audited = [row[3] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    expired = [row["reason"] for row in audited if row["event"] == "lease_expired"]
    assert expired == [reason] * (executor.MAX_ATTEMPTS - attempts)
    writer.merged_at = lambda request: None  # type: ignore[method-assign]
    clock.advance(4 * executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("failed", reason, executor.MAX_ATTEMPTS)
    assert len(writer.calls) == 1


def test_a_stopped_worker_leaves_no_other_reason_behind(checkpoints: Checkpoints) -> None:
    """What the request waited for before its claim is over, and what the worker met nobody recorded; a cancel that
    marked it while it ran stops it, whatever it waited with."""
    desk, engine = checkpoints.outbox.desk, Engine()
    ident = queued(checkpoints, 102, engine)
    for reason, cancelled, left in (
        (executor.UNWRITTEN, False, "lease_expired"),
        (executor.UNCLEAR, True, executor.MERGE_UNCONFIRMED),
    ):
        desk.execute(
            "UPDATE hub.merge_request SET reason = %s, cancel_requested = %s WHERE id = %s", reason, cancelled, ident
        )
        running(checkpoints, ident, timedelta(seconds=-1))
        run(checkpoints, engine, Writer(on=False))
        assert state(checkpoints, ident)[:2] == ("queued", left)


def test_an_unknown_scope_names_the_writer_where_no_missing_answer_came_before(checkpoints: Checkpoints) -> None:
    """Only a reason of `PASSING_ENDS` stays: a request a stopped worker left goes back `writer_unavailable`, and at its
    third attempt it still ends `attempts_exhausted`, which counts against the head as before."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 99, engine)
    desk.execute(
        "UPDATE hub.merge_request SET attempts = %s, reason = 'lease_expired' WHERE id = %s",
        executor.MAX_ATTEMPTS,
        ident,
    )
    _fails(writer, SCOPE_UNKNOWN)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", executor.UNWRITTEN, executor.MAX_ATTEMPTS)
    writer.merged_at = lambda request: None  # type: ignore[method-assign]
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("failed", "attempts_exhausted", executor.MAX_ATTEMPTS)


def test_two_drops_of_the_queue_and_one_failed_read_end_as_read_failed(checkpoints: Checkpoints) -> None:
    """The last counted attempt names the end (`executor._exhausted`): GitHub's merge queue dropped the request twice,
    then one read fails, and the next one finds no merge."""
    clock = checkpoints.outbox.hub.clock
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 100, engine, writer)
    writer.in_queue = False
    run(checkpoints, engine, writer)  # the first drop: enqueued again
    assert state(checkpoints, ident)[:3] == ("queued", "enqueued", 1)
    answers: list[str | None] = [None]  # the look finds it dropped again, then the read of the retry fails

    def merged_at(request: Pinned) -> str | None:
        if not answers:
            raise WriterError("http_502")
        return answers.pop()

    writer.merged_at = merged_at  # type: ignore[method-assign]
    clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("queued", executor.READ_FAILED, executor.MAX_ATTEMPTS)
    answers.append(None)
    clock.advance(4 * executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:3] == ("failed", executor.READ_FAILED, executor.MAX_ATTEMPTS)
    assert len(writer.calls) == 2  # each enqueue once


def test_a_failed_read_whose_claim_was_taken_over_writes_nothing(checkpoints: Checkpoints) -> None:
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    ident = queued(checkpoints, 97)
    desk.execute("UPDATE hub.merge_request SET attempts = 1 WHERE id = %s", ident)
    claimed = executor._claim(hub.pool, hub.clock(), UUID(str(desk.org)), "dfxswiss/agent", "develop")
    assert claimed is not None
    desk.execute("UPDATE hub.merge_request SET claim_id = %s WHERE id = %s", uuid7(), ident)
    assert executor._unread(hub.pool, hub.clock, claimed) == "lost"
    assert state(checkpoints, ident)[0] == "running"  # the other claim settles it
