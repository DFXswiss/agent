"""U-HUB-audit (the stored verification with a signed anchor, ADR-063 section 6 and ADR-1191 section 4): the job
`audit.verify` starts at the anchor, moves a tail and a sweep that stood before the anchor when the removal committed to
it with their findings at or before it cleared, takes no step while the removal runs, and the answer of
`GET /v1/orgs/{org}/audit/verify` names the anchor, needs its signature and holds a checkpoint of a removed row by its
signature (`agent_hub.audit.verification`)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import psycopg
import pytest

from agent_hub.audit import prune, verification
from agent_hub.audit.anchor import AuditAnchor, anchor_json, read_anchor
from agent_hub.audit.chain import append_audit
from agent_hub.audit.checkpoint import sign_checkpoint
from agent_hub.audit.verification import (
    VERIFY_LOCK,
    Verification,
    from_anchor,
    read_verification,
    stored_verification,
    verify_step,
)
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.audit.test_anchor import NEW, NOW, OLD, _admin_change, _apply, _fill, _signer, row
from tests.platform.hub.conftest import HubDatabase


@pytest.fixture(autouse=True)
def small_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three rows per step, so the tail stands before the anchor after one step over the eight rows of `LEGACY`."""
    monkeypatch.setattr(verification, "STEP_ROWS", 3)


def steps(writer: psycopg.Connection[Any]) -> list[bool]:
    """Every step until one does not move (at most 50)."""
    found = []
    for _ in range(50):
        found.append(verify_step(writer, NOW))
        if not found[-1]:
            return found
    raise AssertionError("the job did not come to rest")


def answer(database: HubDatabase, writer: psycopg.Connection[Any]) -> dict[str, Any]:
    signer = _signer(database)
    return stored_verification(writer, signer.key_id, signer.public_key)


def _anchored(database: HubDatabase, writer: psycopg.Connection[Any]) -> AuditAnchor:
    made = _apply(database).anchor
    assert made is not None
    return made


def test_the_cursors_start_at_the_anchor(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    """A hub whose job has not started yet when the anchor exists: tail and sweep never reach a removed row."""
    _fill(writer)
    made = _anchored(migrated_db, writer)
    assert verification.chain_start(writer) == (made.seq, made.hash)
    for _ in range(4):
        append_audit(writer, row("read.me", NEW))
    # the tail from the anchor (9..11, 12), then the sweep from the anchor (9..11, 12); the last one completes it
    assert steps(writer) == [True, True, True, False]
    stored = read_verification(writer)
    assert (stored.seq, stored.broken_seq, stored.swept_seq, stored.sweep_broken_seq) == (12, None, 12, None)
    found = answer(migrated_db, writer)
    assert (found["ok"], found["state"], found["unverified"], found["broken_seq"]) == (True, "intact", 0, None)
    assert (found["proof"], found["anchor"]) == ("from_anchor", anchor_json(made))
    assert found["swept"] == {"started_at": format_time(NOW), "seq": 12}


def test_a_tail_before_the_anchor_when_the_removal_commits_starts_again_at_it(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The job verified rows 1..3 before the removal; its tail would next read the removed row 4 and report the chain
    broken. After the removal it goes on from the anchor, and a finding it stored before the anchor is cleared."""
    stored = _fill(writer)
    assert verify_step(writer, NOW) is True
    assert read_verification(writer).seq == 3
    made = _anchored(migrated_db, writer)
    # what a step that ran into the removed rows would have stored (the removal holds the job's lock, so none does)
    verification._store(writer, Verification(seq=3, hash=stored[2].hash, broken_seq=4, checked_at=NOW))
    before = answer(migrated_db, writer)
    assert (before["ok"], before["state"], before["broken_seq"]) == (False, "broken_row", 4)
    # the tail moves to the anchor, which is the head; the first sweep starts at the anchor and is complete at once
    assert verify_step(writer, NOW) is False
    after = read_verification(writer)
    assert (after.seq, after.hash, after.broken_seq) == (made.seq, made.hash, None)
    steps(writer)
    found = answer(migrated_db, writer)
    assert (found["ok"], found["state"], found["broken_seq"], found["proof"]) == (True, "intact", None, "from_anchor")
    assert found["verified"]["seq"] == made.seq


def test_a_sweep_that_crosses_the_anchor_goes_on_from_it(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """A sweep that had stopped right before a removed row goes on from the anchor and completes; a finding at or
    before the anchor is cleared, a finding after it stays (`from_anchor`)."""
    stored = _fill(writer)
    _fill(writer, [row("read.me", NEW) for _ in range(4)])  # 9..12
    steps(writer)
    assert read_verification(writer).swept_seq == 12  # tail and a complete sweep over 1..12
    made = _anchored(migrated_db, writer)
    # a new sweep that had stopped right before the removed row 2, and a finding of an earlier sweep at row 10
    stopped = Verification(
        seq=12,
        hash=read_verification(writer).hash,
        checked_at=NOW,
        sweep_started_at=NOW,
        sweep_seq=1,
        sweep_hash=stored[0].hash,
        sweep_broken_seq=2,
    )
    verification._store(writer, stopped)
    assert answer(migrated_db, writer)["broken_seq"] == 2
    moved = from_anchor(stopped, made)
    assert (moved.sweep_seq, moved.sweep_hash, moved.sweep_broken_seq) == (made.seq, made.hash, None)
    assert moved.sweeping
    assert from_anchor(replace(stopped, sweep_broken_seq=10), made).sweep_broken_seq is None  # before the anchor (12)
    later = replace(stopped, sweep_broken_seq=made.seq + 1)
    assert from_anchor(later, made).sweep_broken_seq == made.seq + 1  # after the anchor: kept
    verification._store(writer, stopped)
    assert steps(writer)[-1] is False
    found = read_verification(writer)
    assert (found.sweep_seq, found.sweep_broken_seq, found.swept_seq) == (12, None, 12)
    assert answer(migrated_db, writer)["state"] == "intact"


def test_from_anchor_leaves_what_is_not_before_the_anchor(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    _fill(writer)
    made = _anchored(migrated_db, writer)
    fresh = Verification()
    assert from_anchor(fresh, None) is fresh
    assert from_anchor(fresh, made) == fresh  # nothing started: `chain_start` names the anchor
    ahead = Verification(seq=9, hash="a" * 64, broken_seq=10, sweep_started_at=NOW, sweep_seq=9, sweep_hash="b" * 64)
    assert from_anchor(ahead, made) == ahead


def test_no_step_runs_while_the_removal_holds_the_lock(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The removal takes the job's `VERIFY_LOCK` for its whole transaction (`agent_hub.audit.prune.apply`): while
    another session holds it, the removal waits (here: until its `lock_timeout`) and a step of the job does nothing."""
    _fill(writer)
    with migrated_db.connect(migrated_db.owner_role) as owner, owner.transaction():
        owner.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (VERIFY_LOCK,))
        assert verify_step(writer, NOW) is False
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as second:
            second.execute("SET lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                prune.apply(second, _signer(migrated_db), NOW)
    assert verify_step(writer, NOW) is True


def test_the_answer_needs_the_anchor_s_signature(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    _fill(writer)
    _anchored(migrated_db, writer)
    steps(writer)
    assert answer(migrated_db, writer)["state"] == "intact"
    unsigned = "UPDATE hub.audit_anchor SET signature = decode(repeat('00', 64), 'hex')"
    _admin_change(migrated_db, "audit_anchor", unsigned)
    found = answer(migrated_db, writer)
    assert (found["ok"], found["state"], found["broken_seq"]) == (False, "broken", None)
    assert verification.verdict(broken=False, checkpoint_ok=True, unverified=0, anchor_ok=False) == "broken"


def test_a_checkpoint_of_a_removed_row_holds_in_the_answer(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    stored = _fill(writer)
    signer = _signer(migrated_db)
    old = sign_checkpoint(signer, 6, stored[5].hash, OLD)
    _anchored(migrated_db, writer)
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.audit_checkpoint (hub_key_id, seq, hash, published_at, signature)"
            " VALUES (%s, %s, %s, %s, %s)",
            (old.hub_key_id, old.seq, old.hash, old.published_at, old.signature),
        )
    steps(writer)
    found = answer(migrated_db, writer)
    assert (found["ok"], found["state"], found["checkpoint"]["seq"]) == (True, "intact", 6)
    assert read_anchor(writer) is not None
