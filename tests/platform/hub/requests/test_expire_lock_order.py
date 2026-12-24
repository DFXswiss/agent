"""U-HUB-requests: the lock order of the job `requests.expire` (Review 2 of #2401, Review 1 of #2419).

The job runs each step in a short transaction of its own (`agent_hub.requests.jobs`), so it never holds a lock while it
waits for another one: a credential write of an organization (`PUT /v1/device/credentials/{org}/{kind}`) holds the
organization's row `FOR UPDATE` before it appends its audit row, and an append of the platform log appends its audit
row before it locks an organization's row `FOR UPDATE` (`agent_hub.platform.log.append`); the job's eligibility
decision reads that row `FOR SHARE` for a request about the organization's subscription. Neither of them deadlocks
with the job, and a decided request that expires meanwhile keeps its state `expired`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.orgs import logs as org_logs
from agent_hub.requests import jobs
from agent_hub.requests import store as requests_store
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import _created, _first_key

TEN_MINUTES = 10 * 60
FIVE_MINUTES = 5 * 60
FIFTEEN_MINUTES = 15 * 60


def _waiting(studio: Studio, holder: int, timeout: float = 10.0) -> tuple[str, set[str]]:
    """Wait until another backend of this database waits on a lock (`pg_stat_activity.wait_event_type` `Lock`): the
    lock it waits on (`wait_event`, `advisory` for the audit lock) and the relations of the row locks it holds while
    it waits (`pg_locks` of the kind `tuple`: the row it waits for), as `_lock_wait` of
    `test_org_program_subscription` reads them. Fails when none waits within `timeout`."""
    deadline = time.monotonic() + timeout
    while True:
        with studio.hub.pool.connection() as watch:
            row = watch.execute(
                "SELECT pid, wait_event FROM pg_stat_activity WHERE datname = current_database()"
                " AND wait_event_type = 'Lock' AND pid NOT IN (pg_backend_pid(), %s) LIMIT 1",
                (holder,),
            ).fetchone()
            if row is not None:
                found = watch.execute(
                    "SELECT n.nspname || '.' || c.relname FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE l.pid = %s AND l.locktype = 'tuple'",
                    (row[0],),
                ).fetchall()
                return str(row[1]), {str(item[0]) for item in found}
        assert time.monotonic() < deadline, "the job never waited on a lock"
        time.sleep(0.005)


def _requests(studio: Studio) -> tuple[str, str]:
    """A request past its expiry (a member's own, to the scene's device) and an active admin's login request about
    the organization's subscription to the same device, which the device still serves (`store.serves`)."""
    desk, scene = studio.desk, studio.scene
    _first_key(studio)
    record_id = _created(studio)
    due = desk.request(scene.writer, scene.device)
    assert desk.send(scene.writer, due).status_code == 200
    studio.hub.clock.advance(TEN_MINUTES)
    body = {"mode": "automatic", "subscription_id": record_id}
    login = desk.request(scene.admin, scene.device, "claude.login", body=body)
    sent = scene.admin.browser.post("/v1/device-requests", json={"envelope": login, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    studio.hub.clock.advance(FIVE_MINUTES + 1)
    return str(due["header"]["id"]), str(login["header"]["id"])


def _raced(
    studio: Studio,
    before: Callable[[Any], object],
    after: Callable[[Any], object],
    work: Callable[[], int] | None = None,
) -> tuple[Any, ...]:
    """In one transaction: `before`, then the job (or `work`) in a thread of its own until it waits on a lock, then
    `after` and the commit. The lock the job waited on (`_waiting`) and what the job ended with: its result or the
    database error (the deadlock a reversed lock order raises)."""
    hub = studio.hub.app.state.hub
    run = work or (lambda: jobs.expire(hub))
    ended: list[int | psycopg.Error] = []

    def job() -> None:
        try:
            ended.append(run())
        except psycopg.Error as error:
            ended.append(error)

    with studio.hub.pool.connection() as connection, connection.transaction():
        before(connection)
        running = threading.Thread(target=job)
        running.start()
        waited = _waiting(studio, connection.info.backend_pid)
        after(connection)
    running.join(timeout=10.0)
    return waited, ended


def _audit_row(studio: Studio) -> AuditRow:
    """The audit row of the organization's credential write (`records._put_audit`)."""
    device = UUID(studio.scene.device.id)
    return AuditRow(
        at=studio.hub.clock(),
        actor_kind="device",
        actor_id=device,
        device_id=device,
        action="credential.put",
        result="ok",
        org_id=UUID(studio.org),
        target_kind="credential",
        target_id=uuid7(),
        detail={"kind": "claude_subscription", "version": 2, "owner_kind": records.ORG},
    )


def test_the_expiry_job_takes_no_organization_lock_after_an_audit_row(desk: Desk) -> None:
    """The organization's credential write holds the organization's row; the job, started meanwhile with a request to
    expire and an active request about the organization, waits on that row before it has written an audit row. The
    write then appends its audit row and commits - it would wait on the job's audit lock, a deadlock, had the job
    expired the due request first - and the job expires the due request and keeps the served one."""
    studio = Studio(desk)
    due, active = _requests(studio)
    waited, ended = _raced(
        studio,
        lambda connection: records.lock_owner(connection, UUID(studio.org), records.ORG),
        lambda connection: append_audit(connection, _audit_row(studio)),
    )
    assert waited[1] == {"hub.org"}
    assert ended == [1]
    assert (desk.state(due), desk.state(active)) == ("expired", "pending")
    assert [row[4] for row in desk.audit("device_request.expired")] == [due]


def test_the_expiry_job_holds_no_organization_lock_while_it_waits_on_the_audit_lock(desk: Desk) -> None:
    """The shape of an append of the platform log (`platform.log.append`): its audit row first, then the
    organization's row `FOR UPDATE` (`_support_changes`, `projection._owe`). The job, started meanwhile, has decided the
    eligibility of the request about the organization and ended that transaction before it waits on the audit lock to
    expire the due request, so the append locks the organization's row and commits - a deadlock, had the job kept the
    row `FOR SHARE` from its decision."""
    studio = Studio(desk)
    due, active = _requests(studio)
    waited, ended = _raced(
        studio,
        lambda connection: append_audit(connection, _audit_row(studio)),
        lambda connection: org_logs.org_row(connection, UUID(studio.org), lock=True),
    )
    assert waited == ("advisory", set())
    assert ended == [1]
    assert (desk.state(due), desk.state(active)) == ("expired", "pending")


def test_a_decided_request_that_expires_is_not_failed(desk: Desk) -> None:
    """A request whose device no longer serves it and which is past its expiry: the job decides it ineligible, expires
    it with its chain and then leaves it `expired` (`fail_request` fails only an active request) - one
    `device_request.expired` row, no `device_request.failed` row."""
    studio = Studio(desk)
    scene = studio.scene
    envelope = desk.request(scene.writer, scene.device)
    assert desk.send(scene.writer, envelope).status_code == 200
    request_id = str(envelope["header"]["id"])
    revoke = "UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s AND revoked_seq IS NULL"
    studio.execute(revoke, scene.writer.id)  # the device is no longer eligible for the writer's `CK`
    studio.hub.clock.advance(FIFTEEN_MINUTES + 1)
    hub = studio.hub.app.state.hub
    with studio.hub.pool.connection() as connection:
        row = requests_store.load(connection, UUID(request_id))
        assert row is not None
        assert not requests_store.serves(connection, row.device_id, row, hub.config.platform_root_key)
    assert jobs.expire(hub) == 1
    assert desk.state(request_id) == "expired"
    assert [row[4] for row in desk.audit("device_request.expired")] == [request_id]
    assert desk.audit("device_request.failed") == []


def _send(desk: Desk, follows: str = "") -> str:
    """A member's own request to the scene's device (a follow-up of `follows` when named)."""
    scene = desk.scene
    envelope = desk.request(scene.writer, scene.device, follows=follows)
    assert desk.send(scene.writer, envelope).status_code == 200
    return str(envelope["header"]["id"])


def _chain_without_device(desk: Desk) -> tuple[str, str]:
    """A root and its active follow-up whose device is no longer eligible for their user (`serves` false)."""
    root = _send(desk)
    follow_up = _send(desk, root)
    revoke = "UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s AND revoked_seq IS NULL"
    Studio(desk).execute(revoke, desk.scene.writer.id)
    return root, follow_up


def test_the_job_fails_a_root_and_its_follow_up_whose_device_is_no_longer_eligible(desk: Desk) -> None:
    """Both requests of the chain are active and not due: the job fails each (`device_not_assigned`), root first."""
    root, follow_up = _chain_without_device(desk)
    assert jobs.expire(desk.hub.app.state.hub) == 2
    assert (desk.state(root), desk.state(follow_up)) == ("failed", "failed")
    failed = [(row[0], row[4], row[5]["error_code"]) for row in desk.audit("device_request.failed")]
    assert failed == [("hub", root, "device_not_assigned"), ("hub", follow_up, "device_not_assigned")]
    assert desk.audit("device_request.expired") == []


def test_a_follow_up_is_failed_only_after_its_root_is_locked(desk: Desk) -> None:
    """`fail_request` of a follow-up locks its root first (the lock order of `end_chain`, as `_addressed`): while
    another transaction holds the root - a device's final answer, which holds the root, appends its audit row and then
    locks the follow-ups (`add_response`) - the failure waits on that row of `hub.device_request` before it holds the
    follow-up, so the two never deadlock; it fails the follow-up once the root is free."""
    studio = Studio(desk)
    root, follow_up = _chain_without_device(desk)

    def fail() -> int:
        with transaction(studio.hub.pool) as connection:
            return requests_store.fail_request(connection, UUID(follow_up), studio.hub.clock())

    waited, ended = _raced(
        studio,
        lambda connection: connection.execute("SELECT 1 FROM hub.device_request WHERE id = %s FOR UPDATE", (root,)),
        lambda connection: None,
        fail,
    )
    assert waited[1] == {"hub.device_request"}
    assert ended == [1]
    assert (desk.state(root), desk.state(follow_up)) == ("pending", "failed")


def test_a_request_gone_since_its_decision_is_not_failed(desk: Desk) -> None:
    """A request that no longer exists when its failure runs (removed after the job decided it): `fail_request`
    finds nothing, locks nothing and fails nothing."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert requests_store.fail_request(connection, UUID(uuid7()), desk.hub.clock()) == 0
    assert desk.audit("device_request.failed") == []
