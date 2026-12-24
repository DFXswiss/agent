"""U-HUB-requests: the lock order of the job `requests.expire` (Review 2 of #2401).

A credential write of an organization (`PUT /v1/device/credentials/{org}/{kind}`) holds the organization's row
`FOR UPDATE` (`records.lock_owner`) before it appends its audit row. The job reads every eligibility decision - which
reads that row `FOR SHARE` for a request about the organization's subscription - before its first audit row, so the
two wait on each other in one order only and never deadlock.
"""

from __future__ import annotations

import threading
import time
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.requests import jobs
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import _created, _first_key

TEN_MINUTES = 10 * 60
FIVE_MINUTES = 5 * 60


def _waiting(studio: Studio, holder: int, timeout: float = 10.0) -> set[str]:
    """Wait until another backend of this database waits on a lock (`pg_stat_activity.wait_event_type` `Lock`), and
    the relations of the row locks it holds while it waits (`pg_locks` of the kind `tuple`: the row it waits for), as
    `_lock_wait` of `test_org_program_subscription` reads them. Fails when none waits within `timeout`."""
    deadline = time.monotonic() + timeout
    while True:
        with studio.hub.pool.connection() as watch:
            row = watch.execute(
                "SELECT pid FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
                " AND pid NOT IN (pg_backend_pid(), %s) LIMIT 1",
                (holder,),
            ).fetchone()
            if row is not None:
                found = watch.execute(
                    "SELECT n.nspname || '.' || c.relname FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE l.pid = %s AND l.locktype = 'tuple'",
                    (row[0],),
                ).fetchall()
                return {str(item[0]) for item in found}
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


def test_the_expiry_job_takes_no_organization_lock_after_an_audit_row(desk: Desk) -> None:
    """The organization's credential write holds the organization's row; the job, started meanwhile with a request to
    expire and an active request about the organization, waits on that row before it has written an audit row. The
    write then appends its audit row and commits - it would wait on the job's audit lock, a deadlock, had the job
    expired the due request first - and the job expires the due request and keeps the served one."""
    studio = Studio(desk)
    due, active = _requests(studio)
    hub = studio.hub.app.state.hub
    ended: list[int | psycopg.Error] = []

    def job() -> None:
        try:
            ended.append(jobs.expire(hub))
        except psycopg.Error as error:  # the deadlock a reversed order raises, reported by the assertion below
            ended.append(error)

    with studio.hub.pool.connection() as connection, connection.transaction():
        records.lock_owner(connection, UUID(studio.org), records.ORG)
        running = threading.Thread(target=job)
        running.start()
        assert _waiting(studio, connection.info.backend_pid) == {"hub.org"}
        device = UUID(studio.scene.device.id)
        append_audit(
            connection,
            AuditRow(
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
            ),
        )
    running.join(timeout=10.0)
    assert ended == [1]
    assert (desk.state(due), desk.state(active)) == ("expired", "pending")
    assert [row[4] for row in desk.audit("device_request.expired")] == [due]
