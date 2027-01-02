"""U-HUB-release (ADR-5312 section 7, ADR-1821 section 13): the canary of a release that the person's agent with full
access approved. The agent creates it with its own signed request, as its person would; the approval behind it is the
agent's own, so the canary needs that approval to count at the moment of the request.

**Approve, then revoke before the canary, and nothing happens**: the approval ended in the transaction of the
revocation, so neither the revoked agent nor its person, who approved nothing themselves, creates a canary.

**Create, then revoke, and the canary takes no effect** (ADR-4749 section 7): the canary names the agent that created
it and counts only while that agent is not revoked. The rollout command binds it to no device, the scheduler places it
on none, and the job ends it and closes its task. A canary the person created themselves stays.

Nobody else gains anything: another member who may write, the agent of another user, an agent paired to a session and
a second agent of the person whose own approval is not there."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.agents import production
from agent_hub.release import approvals, canary, text
from agent_hub.scheduler import canary as hold
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.agents.support import TestAgent
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import session_client
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.release.canary_support import COMMIT, Release
from tests.platform.hub.release.test_release_agent_approval import _agent, _approved, _ready
from tests.platform.hub.tasks.support import audit_rows

REQUIRED = {"error": "forbidden", "detail": {"reason": "release_approval_required"}}
CANARIES = "SELECT count(*) FROM hub.release_canary"
STORED = "SELECT agent_id::text, state, reason FROM hub.release_canary"
OF_AGENT = "UPDATE hub.release_canary SET agent_id = %s WHERE task_id = %s"
"""The row as `canary.attach` stores it for a canary the agent created."""


def _scene(checkpoints: Checkpoints) -> tuple[Any, TestAgent, SignedClient, str]:
    """A release the writer's agent with full access approved and ordered: the writer, the agent, its client and the
    request ID of the release text."""
    writer, device, release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    status, answer, _fingerprint = _approved(checkpoints, agent, client, device, body)
    assert (status, answer["state"]) == (200, "ordered"), answer
    return writer, agent, client, text.parse(release).request_id


def _body(checkpoints: Checkpoints, request: str) -> dict[str, Any]:
    """The body of `POST /v1/tasks` for the canary of `request`, a new task each time."""
    desk, task = checkpoints.outbox.desk, new_id()
    events = desk.task_events(desk.scene.writer, task)
    return {"task_id": task, "wg_id": desk.wg, "events": events, "release_request": request}


def _count(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return list(checkpoints.outbox.desk.rows(CANARIES))


def test_the_agent_that_approved_creates_the_canary_of_its_release(checkpoints: Checkpoints) -> None:
    writer, agent, client, request = _scene(checkpoints)
    body = _body(checkpoints, request)
    status, made = error(client.post("/v1/tasks", json=body))
    assert status == 200, made
    desk = checkpoints.outbox.desk
    # an ordinary task of the person that waits without a device, recorded as created for the person
    assert desk.session(made["session"]["session_id"])["device_id"] is None
    assert _count(checkpoints) == [(1,)]
    [row] = [item for item in audit_rows(desk, approvals.AUDIT) if item[3]["event"] == "canary_created"]
    assert str(row[1]) == writer.id
    # the same request again answers the task it created, and a second canary of the request is refused
    status, again = error(client.post("/v1/tasks", json=body))
    assert (status, again["replayed"]) == (200, True)
    second = error(client.post("/v1/tasks", json=_body(checkpoints, request), extensions=NOT_CONTRACT))
    assert second == (409, {"error": "conflict", "detail": {"reason": "exists"}})
    assert _count(checkpoints) == [(1,)]
    # the canary names the agent that created it
    assert list(desk.rows(STORED)) == [(str(agent.agent_id), "waiting", None)]


def test_the_hold_and_the_job_ask_one_rule_of_the_agent_of_a_canary() -> None:
    rule = production.not_of_revoked("c.agent_id")
    assert canary.NOT_OF_REVOKED == rule
    assert hold.NOT_OF_REVOKED == rule
    assert rule in hold.HOLD


def test_a_revocation_ends_the_canary_the_agent_created(checkpoints: Checkpoints) -> None:
    """Red before: the canary named no agent, so the command answered for it as for every waiting one and the job
    left it waiting."""
    writer, agent, client, request = _scene(checkpoints)
    body = _body(checkpoints, request)
    status, made = error(client.post("/v1/tasks", json=body))
    assert status == 200, made
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    own.revoke(hub, writer.id, agent.agent_id)
    # the rollout command binds none of it to a device
    device, online = UUID(checkpoints.scene.device.id), hub.config.device_online_seconds
    with hub.pool.connection() as connection, connection.transaction():
        found = canary.run(connection, device, COMMIT, request, now=hub.clock(), online=online)
    assert (found.done, found.running, found.text) == (False, False, canary.SENTENCES[canary.AGENT_REVOKED])
    # the job ends it and closes its task
    assert canary.settle(hub.pool, hub.clock) == 1
    assert list(desk.rows(STORED)) == [(str(agent.agent_id), "ended", canary.AGENT_REVOKED)]
    assert list(desk.rows("SELECT state FROM hub.task WHERE id = %s", body["task_id"])) == [("closed",)]
    assert canary.settle(hub.pool, hub.clock) == 0


def test_a_bound_canary_of_a_revoked_agent_starts_on_no_device(checkpoints: Checkpoints) -> None:
    """Red before: the hold asked nothing of the agent, so the closed device took the canary."""
    release = Release.approved(checkpoints).create()
    writer = release.desk.scene.writer
    agent, _client = _agent(checkpoints, writer.id)
    release.desk.execute(OF_AGENT, agent.agent_id, release.task)
    release.merge()
    release.settle()
    release.close()
    assert release.bind().running
    own.revoke(release.hub, writer.id, agent.agent_id)
    assert release.place() is None
    assert release.settle() == 1
    assert release.stored() == ("ended", canary.AGENT_REVOKED)


def test_a_running_canary_of_a_revoked_agent_fails(checkpoints: Checkpoints) -> None:
    """Red before: the canary went on and could pass after the revocation of the agent that created it."""
    release = Release.approved(checkpoints).running()
    writer = release.desk.scene.writer
    agent, _client = _agent(checkpoints, writer.id)
    release.desk.execute(OF_AGENT, agent.agent_id, release.task)
    own.revoke(release.hub, writer.id, agent.agent_id)
    assert release.settle() == 1
    assert release.stored() == ("failed", canary.AGENT_REVOKED)
    assert not release.bind().running


def test_the_own_canary_of_a_person_stays_when_an_agent_of_theirs_is_revoked(checkpoints: Checkpoints) -> None:
    release = Release.approved(checkpoints).create()
    writer = release.desk.scene.writer
    agent, _client = _agent(checkpoints, writer.id)
    own.revoke(release.hub, writer.id, agent.agent_id)
    release.merge()
    release.settle()
    release.close()
    assert release.bind().running
    assert release.place() == release.device.id
    assert release.stored() == ("waiting", None)


def test_no_canary_follows_an_approval_whose_agent_was_revoked(checkpoints: Checkpoints) -> None:
    """Approve, then revoke before the canary: the approval counts no longer, for the agent and for its person."""
    writer, agent, client, request = _scene(checkpoints)
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    status, refused = error(client.post("/v1/tasks", json=_body(checkpoints, request), extensions=NOT_CONTRACT))
    assert (status, refused["error"]) == (401, "key_revoked")
    asked = writer.browser.post("/v1/tasks", json=_body(checkpoints, request), extensions=NOT_CONTRACT)
    assert error(asked) == (403, REQUIRED)
    # a new agent of the person does not inherit the approval of the revoked one
    _other, fresh = _agent(checkpoints, writer.id)
    assert error(fresh.post("/v1/tasks", json=_body(checkpoints, request), extensions=NOT_CONTRACT)) == (403, REQUIRED)
    assert _count(checkpoints) == [(0,)]


def test_nobody_but_the_approver_and_its_person_creates_the_canary(checkpoints: Checkpoints) -> None:
    writer, _agent_of_writer, _client, request = _scene(checkpoints)
    scene = checkpoints.scene
    _admins, of_admin = _agent(checkpoints, scene.admin.id)  # may write, but approved nothing
    _far, of_stranger = _agent(checkpoints, scene.stranger.id)
    paired = session_client(checkpoints, writer.id)  # an agent paired to a session of the approving person
    for who in (of_admin, of_stranger, paired, scene.admin.browser):
        status, _refused = error(who.post("/v1/tasks", json=_body(checkpoints, request), extensions=NOT_CONTRACT))
        assert status in (403, 404), status
        assert _count(checkpoints) == [(0,)]
    # the person whose agent approved creates it: the agent's approval counts for its person
    status, made = error(writer.browser.post("/v1/tasks", json=_body(checkpoints, request)))
    assert status == 200, made
    assert _count(checkpoints) == [(1,)]
