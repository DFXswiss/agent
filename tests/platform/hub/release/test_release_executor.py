"""U-HUB-release (ADR-1821 section 5): the merge executor writes a merge into `main` of `dfxswiss/agent` only for a
request of origin `release` with as many stored approvals of distinct fingerprints as `gate.REQUIRED` that verify
again over its text, not expired, whose head, base and merge tree are still the hub's facts; any other request is
refused right before the write (`release_unapproved`, `release_expired`, `release_stale`) and never written.

Red on the old state: a person's request into `main` under a release grant was written once its facts held."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, grants
from agent_hub.release import gate
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import VERSION, Engine, Writer, grant
from tests.platform.hub.release.support import (
    HEAD,
    NUMBER,
    approve,
    configure_mailbox,
    enroll,
    facts,
    github_facts,
    release_text,
    scene_release,
)


@pytest.fixture(autouse=True, params=[1, 2], ids=["one_key", "two_keys"])
def threshold(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every case at the live threshold of one key and at two."""
    monkeypatch.setattr(gate, "REQUIRED", request.param)


def _state(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request ORDER BY created_at")


def _ordered(checkpoints: Checkpoints, *, hours: int = 12) -> None:
    """As many approvals of distinct keys as needed: the release request is ordered, its merge request queued."""
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    _mailbox, device = configure_mailbox(checkpoints)
    release = release_text(checkpoints.outbox.hub.clock(), hours=hours)
    seq, signed = device.propose(release)
    for key in [enroll(checkpoints, writer.id) for _ in range(gate.REQUIRED)]:
        status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)
        assert status == 200, body
    assert body["state"] == "ordered"
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
    github_facts(checkpoints)  # somebody approved the head at GitHub: the request does not wait (section 7)


def _run(checkpoints: Checkpoints) -> Writer:
    hub, writer = checkpoints.outbox.hub, Writer()
    executor.run_pass(hub.pool, hub.clock, assessor=Engine(), writer=writer)
    return writer


def test_the_verified_approvals_are_written_at_exactly_the_head(checkpoints: Checkpoints) -> None:
    _ordered(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    writer = _run(checkpoints)
    assert [(head, method) for _id, head, method in writer.calls] == [(HEAD, "squash")]
    assert _state(checkpoints) == [("merged", None)]


def test_without_the_relying_party_nothing_verifies(checkpoints: Checkpoints) -> None:
    _ordered(checkpoints)
    writer = _run(checkpoints)
    assert writer.calls == []
    assert _state(checkpoints) == [("refused", "release_unapproved")]


def test_a_request_into_main_that_no_release_ordered_is_never_written(checkpoints: Checkpoints) -> None:
    """A request written past the route (another origin, or a person's `api` request): `release_unapproved`."""
    scene_release(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    desk = checkpoints.outbox.desk
    status, made = grant(checkpoints, checkpoints.scene.writer.id, base="main", release=True)
    assert status == 200
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, policy_version, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s,"
        " 'dfxswiss/agent', %s, 'main', %s, 'user', %s, 'api', %s, %s, 'spoofed-key', 'queued', now(), now())",
        uuid7(),
        desk.org,
        desk.wg,
        NUMBER,
        HEAD,
        checkpoints.scene.writer.id,
        made["id"],
        VERSION,
    )
    writer = _run(checkpoints)
    assert writer.calls == []
    assert _state(checkpoints) == [("refused", "release_unapproved")]


def test_one_proof_too_few_is_never_written(checkpoints: Checkpoints) -> None:
    """One key retired after the order: one approval fewer than needed verifies again."""
    _ordered(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.approval_passkey SET retired_at = now() WHERE credential_id ="
        " (SELECT credential_id FROM hub.release_approval ORDER BY at, id LIMIT 1)"
    )
    writer = _run(checkpoints)
    assert writer.calls == []
    assert _state(checkpoints) == [("refused", "release_unapproved")]


def test_a_tampered_stored_signature_is_never_written(checkpoints: Checkpoints) -> None:
    """The stored text changed after the order (as a restore or a fault would): the signatures no longer verify."""
    _ordered(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    desk = checkpoints.outbox.desk
    [(text,)] = desk.rows("SELECT text FROM hub.release_request")
    other = text[:-33] + ("0" * 32 if text[-33:-1] != "0" * 32 else "1" * 32) + "\n"  # another nonce
    desk.execute("UPDATE hub.release_request SET text = %s", other)
    writer = _run(checkpoints)
    assert writer.calls == []
    assert _state(checkpoints) == [("refused", "release_unapproved")]


def test_moved_facts_and_expiry_are_refused_right_before_the_write(checkpoints: Checkpoints) -> None:
    _ordered(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    facts(checkpoints, main="1" * 40)  # main moved after the order
    assert _run(checkpoints).calls == []
    assert _state(checkpoints) == [("refused", "release_stale")]


def test_a_release_of_an_admin_who_only_reads_the_workgroup_is_never_written(checkpoints: Checkpoints) -> None:
    """A release asks `wg:write` alone, as its approval does: the role of an admin, which is enough for any other merge
    request (`grants.may_ask`, ADR-1660, amendment of 2026-12-29), does not carry it."""
    _ordered(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    desk, person = checkpoints.outbox.desk, checkpoints.scene.writer.id
    desk.execute("UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", desk.org, person)
    desk.execute("UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %s AND user_id = %s", desk.wg, person)
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert grants.may_ask(connection, UUID(str(desk.wg)), UUID(str(person)))
    writer = _run(checkpoints)
    assert writer.calls == []
    assert _state(checkpoints) == [("refused", "rights_lost")]


def test_an_expired_release_is_refused(checkpoints: Checkpoints) -> None:
    _ordered(checkpoints, hours=1)
    gate.relying(checkpoints.outbox.hub.config)
    checkpoints.outbox.hub.clock.advance(3600)
    facts(checkpoints)
    assert _run(checkpoints).calls == []
    assert _state(checkpoints) == [("refused", "release_expired")]


def test_an_unclear_write_is_never_repeated_blindly(checkpoints: Checkpoints) -> None:
    """The idempotent retry of ADR-1660 section 4 holds for a release: after an unclear answer the next pass reads
    GitHub first and ends `merged` without a second write."""
    _ordered(checkpoints)
    gate.relying(checkpoints.outbox.hub.config)
    hub = checkpoints.outbox.hub
    unclear = Writer(answer="unclear")
    executor.run_pass(hub.pool, hub.clock, assessor=Engine(), writer=unclear)
    assert len(unclear.calls) == 1
    done = Writer(done="d" * 40)
    hub.clock.advance(executor.RECHECK_SECONDS + 1)
    executor.run_pass(hub.pool, hub.clock, assessor=Engine(), writer=done)
    assert done.calls == []
    assert _state(checkpoints) == [("merged", None)]
