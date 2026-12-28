"""U-HUB-audit (verification and checkpoints): `GET /v1/orgs/{org}/audit/verify` with the stored verification of the
job `audit.verify` (ADR-1191) and the newest checkpoint, also from a signed anchor on (ADR-063 §6); the full check
`verify` of `agent-hub audit verify` (`verify_anchored`: every hash and link, or from the anchor on and the sealed rows
before it), tampering in the database and in a copy, and the hourly checkpoint job (03-api.md section 4.11,
02-data-model.md section 2.9; R-6.7)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.audit import jobs, prune, readwait
from agent_hub.audit.anchor import anchor_json
from agent_hub.audit.chain import AuditRow, append_audit, audit_hash, read_audit, verify_rows
from agent_hub.audit.checkpoint import checkpoint_signature_valid, newest_checkpoint
from agent_hub.audit.jobs import CHECKPOINT_INTERVAL, hourly_checkpoint
from agent_hub.audit.query import EMPTY_HASH, verify
from agent_hub.audit.verification import CHECK_SECONDS, PASS_SECONDS, STEP_ROWS, run_verify, verify_step
from agent_hub.crypto.encoding import b64u_decode, format_time
from agent_hub.jobs import Job
from agent_hub.jobs.runner import STOP_GRACE_SECONDS
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.audit_api import test_verify_timing
from tests.platform.hub.audit_api.test_verify_timing import stand_ins
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch

__all__ = ["stand_ins"]


def verification(watch: Watch) -> dict[str, Any]:
    response = watch.admin.browser.get(f"/v1/orgs/{watch.mine.id}/audit/verify")
    assert response.status_code == 200, response.text
    return dict(response.json())


def head(watch: Watch) -> tuple[int, str]:
    with watch.hub.pool.connection() as connection:
        row = connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert row is not None
    return int(row[0]), str(row[1])


def checkpoint_now(watch: Watch) -> Any:
    with watch.hub.pool.connection() as connection:
        return hourly_checkpoint(connection, watch.hub.config.signer(), watch.now())


def test_an_intact_chain_verifies(watch: Watch) -> None:
    seq, digest = head(watch)
    assert verification(watch) == {
        "ok": True,
        "state": "pending",
        "head": {"seq": seq, "hash": digest},
        "checkpoint": None,
        "verified": {"seq": 0, "hash": EMPTY_HASH, "at": None},
        "unverified": seq,
        "broken_seq": None,
        "swept": None,
        "proof": "full",
        "anchor": None,
        "reads_waiting": {"waiting": 0, "more": False, "oldest_at": None},
    }
    watch.hub.flush_read_log()
    seq, digest = head(watch)
    # one step of the tail to the head moved; the sweep's one step completed it, which ends the pass
    assert run_verify(watch.hub.app.state.hub) == 1
    body = verification(watch)
    assert body["verified"] == {"seq": seq, "hash": digest, "at": format_time(watch.now())}
    assert (body["ok"], body["state"], body["unverified"], body["broken_seq"]) == (True, "intact", 0, None)
    assert body["swept"] == {"started_at": format_time(watch.now()), "seq": seq}
    written = checkpoint_now(watch)
    assert written is not None
    body = verification(watch)
    assert body["ok"] is True
    assert body["checkpoint"] == {
        "hub_key_id": watch.hub.config.signer().key_id,
        "seq": written.seq,
        "hash": written.hash,
        "published_at": format_time(watch.now()),
        "signature": body["checkpoint"]["signature"],
    }
    assert b64u_decode(body["checkpoint"]["signature"]) == written.signature
    assert body["head"]["seq"] >= written.seq  # the read log of the first verification came after the checkpoint


def test_only_admins_verify(watch: Watch) -> None:
    for actor, org in ((watch.member, watch.mine.id), (watch.other.founder, watch.mine.id)):
        response = actor.browser.get(f"/v1/orgs/{org}/audit/verify")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_tampering_in_the_database_is_detected(watch: Watch, migrated_db: HubDatabase) -> None:
    checkpoint_now(watch)
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute("UPDATE hub.audit SET result = 'denied' WHERE seq = 2")
    assert verification(watch)["ok"] is True  # nothing verified yet: the answer recomputes no hash
    run_verify(watch.hub.app.state.hub)
    body = verification(watch)
    assert (body["ok"], body["broken_seq"], body["verified"]["seq"]) == (False, 2, 1)


def test_the_verification_job_is_registered() -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["audit.verify"].run is run_verify
    assert found["audit.verify"].interval_seconds == CHECK_SECONDS == 10.0
    assert PASS_SECONDS < STOP_GRACE_SECONDS  # a pass ends before the hub's stop gives up on it


def test_a_rehashed_chain_is_caught_by_the_checkpoint(watch: Watch, migrated_db: HubDatabase) -> None:
    written = checkpoint_now(watch)
    assert written is not None
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute("UPDATE hub.audit SET result = 'denied' WHERE seq = 2")
        rows = list(read_audit(admin, 1))
        prev: str | None = rows[0].hash
        for stored in rows[1:]:
            digest = audit_hash(stored.seq, stored.row, prev)
            admin.execute("UPDATE hub.audit SET prev_hash = %s, hash = %s WHERE seq = %s", (prev, digest, stored.seq))
            prev = digest
    body = verification(watch)
    assert body["ok"] is False
    assert body["checkpoint"]["hash"] == written.hash


@pytest.fixture
def long_chain(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> int:
    """The scene of the timing test in small numbers: 5,000 rows with stand-in hashes, 1,200 valid ones after them, and
    more waiting reads than the answer counts; the head of the stand-ins."""
    small = {"ROWS": 5_000, "APPENDED": 1_200, "WAIT_CHAINED": 5_000, "WAIT_OPEN": readwait.STATUS_LIMIT + 2_000}
    for name, value in small.items():
        monkeypatch.setattr(test_verify_timing, name, value)
    return int(request.getfixturevalue("stand_ins"))


def test_the_answer_reads_the_stored_state_and_no_long_table(
    watch: Watch, migrated_db: HubDatabase, long_chain: int
) -> None:
    """The head is read from the end of the primary key and the waiting reads by their index up to the bound, whatever
    the chain and the table hold. The answer repeats what the job stored and recomputes no hash: the stand-ins would not
    verify. The job then verifies the rows after them and no row before."""
    with migrated_db.admin() as admin:
        admin.execute("VACUUM (ANALYZE) hub.audit, hub.audit_read_wait")
        head_plan, status_plan = (
            "\n".join(str(line) for (line,) in admin.execute(f"EXPLAIN {query}", params).fetchall())
            for query, params in (
                ("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1", None),
                (readwait._STATUS, (readwait.STATUS_LIMIT + 1,)),
            )
        )
    assert "Index Scan Backward using audit_pkey" in head_plan, head_plan
    test_verify_timing.assert_bounded_status_plan(status_plan)
    body = verification(watch)
    assert (body["ok"], body["verified"]["seq"]) == (True, long_chain)
    assert body["unverified"] >= 1_200
    assert (body["reads_waiting"]["waiting"], body["reads_waiting"]["more"]) == (readwait.STATUS_LIMIT, True)
    steps = 0
    with watch.hub.pool.connection() as connection:
        while verify_step(connection, watch.now()):
            steps += 1
    assert steps * STEP_ROWS >= 1_200  # no step verifies more than its bound: three for the rows after the stand-ins
    body = verification(watch)
    assert (body["ok"], body["broken_seq"]) == (True, None)
    assert body["verified"]["seq"] >= long_chain + 1_200


def test_a_forged_checkpoint_is_detected(watch: Watch, migrated_db: HubDatabase) -> None:
    seq, digest = head(watch)
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.audit_checkpoint (hub_key_id, seq, hash, published_at, signature)"
            " VALUES (%s, %s, %s, %s, %s)",
            (watch.hub.config.signer().key_id, seq, digest, watch.now(), bytes(64)),
        )
    assert verification(watch)["ok"] is False


def test_tampering_with_a_copy_is_detected(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection:
        copy = list(read_audit(connection, 1))
    assert verify_rows(copy, 1, None).ok
    changed = [*copy[:2], replace(copy[2], row=replace(copy[2].row, result="failed")), *copy[3:]]
    assert verify_rows(changed, 1, None).broken_seq == 3


def test_an_empty_audit_has_the_empty_head(writer: psycopg.Connection[Any]) -> None:
    assert verify(writer, "hub-test", bytes(32)) == {
        "ok": True,
        "head": {"seq": 0, "hash": EMPTY_HASH},
        "checkpoint": None,
        "proof": "full",
        "anchor": None,
    }


def test_the_checkpoint_job_writes_one_per_hour(watch: Watch) -> None:
    signer = watch.hub.config.signer()
    first = checkpoint_now(watch)
    assert first is not None
    assert checkpoint_signature_valid(signer.public_key, first)
    watch.hub.clock.advance(CHECKPOINT_INTERVAL.total_seconds() - 1)
    verification(watch)
    watch.hub.flush_read_log()  # the head moved
    assert checkpoint_now(watch) is None  # less than an hour
    watch.hub.clock.advance(1)
    second = checkpoint_now(watch)
    assert second is not None
    assert second.seq > first.seq
    watch.hub.clock.advance(timedelta(hours=5).total_seconds())
    assert checkpoint_now(watch) is None  # the head is covered
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["audit.checkpoint"].interval_seconds == jobs.CHECK_SECONDS
    verification(watch)
    watch.hub.flush_read_log()
    third = jobs.run_checkpoint(watch.hub.app.state.hub)
    assert third is not None
    with watch.hub.pool.connection() as connection:
        assert newest_checkpoint(connection, signer.key_id) == third


def test_an_anchored_chain_verifies_from_its_anchor(watch: Watch, migrated_db: HubDatabase) -> None:
    """ADR-063 section 6: the job verified the chain, then the legacy read rows went; the route answers what the job
    stored after its next pass - from the anchor on, without a finding - names the anchor and says that the chain is
    proven only from it on (the contract checks the shape of the answer)."""
    checkpoint_now(watch)
    with watch.hub.pool.connection() as connection:
        for action in ("read.device.pull", "read.device.pull", "read.me"):
            append_audit(connection, AuditRow(at=watch.now(), actor_kind="hub", action=action, result="ok"))
    run_verify(watch.hub.app.state.hub)
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        applied = prune.apply(owner, watch.hub.config.signer(), watch.now())
    assert applied.anchor is not None
    run_verify(watch.hub.app.state.hub)
    body = verification(watch)
    assert (body["ok"], body["state"], body["broken_seq"], body["proof"]) == (True, "intact", None, "from_anchor")
    assert body["anchor"] == anchor_json(applied.anchor)
    assert body["verified"]["seq"] >= applied.anchor.seq


def test_the_checkpoint_job_on_an_empty_audit(writer: psycopg.Connection[Any], hub_config: Any, clock: Any) -> None:
    assert hourly_checkpoint(writer, hub_config.signer(), clock()) is None
