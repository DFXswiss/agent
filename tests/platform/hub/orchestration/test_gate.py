"""An orchestrator leaves what another one leads alone: every write the hub sees the target of is held to the lead."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Callable, Iterator
from typing import Any, get_args
from uuid import UUID

import pytest
from pydantic import BaseModel

from agent_hub.agents.fullaccess import has_full
from agent_hub.app import collect_routes, discovered_routers
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events.routes import MAX_EVENTS
from agent_hub.http import pipeline
from agent_hub.http.routing import route_spec
from agent_hub.http.writelog import WRITE_METHODS
from agent_hub.orchestration import gate
from agent_hub.orchestration.gate import EXEMPT, GUARDED
from agent_hub.orchestration.holder import HOSTED, Holder
from agent_hub.orchestration.store import Target, hand_lead
from agent_hub.tasks import routes
from tests.platform.hub.agents.support import revoke_after_gate, stored_agent
from tests.platform.hub.merging.support import HEAD, grant, pull, repo_id
from tests.platform.hub.orchestration.hosted_support import Hosted
from tests.platform.hub.orchestration.support import Caller, Crew, refusal
from tests.platform.hub.workflowruns.support import AGENT, FORK, Estate, Provider, sender

TAG = "A" * 43
NUMBER = 7
TARGET_PARAMETER = re.compile(r"\{(task|session|number|tag|request)\}")
TARGET_FIELDS = {"task_id", "task_ids", "session_id", "session_ids", "pull"}


def body_models(annotation: Any, seen: frozenset[Any] = frozenset()) -> Iterator[type[BaseModel]]:
    """The models of a body, with those of its fields."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel) and annotation not in seen:
        yield annotation
        for field in annotation.model_fields.values():
            yield from body_models(field.annotation, seen | {annotation})
    for part in get_args(annotation):
        yield from body_models(part, seen)


def names_target(route: Any) -> bool:
    """Whether the path or a field of the body names a task, a session or a pull request."""
    if TARGET_PARAMETER.search(str(route.path)):
        return True
    fields = [
        set(model.model_fields)
        for parameter in route.dependant.body_params
        for model in body_models(parameter.field_info.annotation)
    ]
    pairs = ({"repo", "number"}, {"repo", "branch"})
    return any(names & TARGET_FIELDS or any(pair <= names for pair in pairs) for names in fields)


def served_writes() -> dict[tuple[str, str], bool]:
    """Every write a browser session or an agent may call, with whether it names a target."""
    found = {}
    for route in collect_routes(discovered_routers()):
        spec = route_spec(route)
        if spec is not None and spec.auth in ("browser", "anon_or_browser"):
            methods = set(getattr(route, "methods", None) or ()) & set(WRITE_METHODS)
            found.update({(method, str(getattr(route, "path", ""))): names_target(route) for method in methods})
    return found


def test_every_write_on_a_task_or_a_pull_request_is_guarded_or_names_its_reason() -> None:
    writes = served_writes()
    named = {route for route, target in writes.items() if target}
    assert named <= set(GUARDED) | set(EXEMPT), named - set(GUARDED) - set(EXEMPT)
    assert set(GUARDED) | set(EXEMPT) <= set(writes), (set(GUARDED) | set(EXEMPT)) - set(writes)
    assert not set(GUARDED) & set(EXEMPT)
    assert all(EXEMPT.values())


class Scene:
    """A pull request of a task with its link and a live merge request, and the request of each guarded write."""

    def __init__(self, crew: Crew) -> None:
        self.crew = crew
        desk = crew.checkpoints.outbox.desk
        self.task, self.session = crew.checkpoints.outbox.session()
        pull(crew.checkpoints, NUMBER, task=self.task)
        self.merge_request = uuid7()
        desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, now())",
            desk.wg,
            TAG,
            self.task,
            self.session,
        )
        desk.execute(
            "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
            " VALUES (%s, 1, %s, %s, 'dfxswiss/agent', %s, 'device', now())",
            desk.wg,
            TAG,
            desk.org,
            NUMBER,
        )
        desk.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
            " origin, grant_id, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent',"
            " %s, 'develop', %s, 'user', %s, 'api', %s, 'key-of-the-test', 'queued', now(), now())",
            self.merge_request,
            desk.org,
            desk.wg,
            NUMBER,
            HEAD,
            crew.user,
            uuid7(),
        )
        self.values = {
            "task": self.task,
            "session": self.session,
            "wg": str(desk.wg),
            "org": str(desk.org),
            "owner": "DFXswiss",
            "name": "agent",
            "number": str(NUMBER),
            "epoch": "1",
            "tag": TAG,
            "request": self.merge_request,
            "mode": "test",
        }
        self.bodies: dict[str, Any] = {
            "/v1/events": {"events": [{"event": {"header": {"kind": "task.meta", "task": self.task}}}]},
            "/v1/tasks/rank": {"task_ids": [self.task]},
            "/v1/orgs/{org}/workflow-run-requests": {
                "action": "start",
                "repo": "DFXswiss/agent",
                "workflow": "platform-static.yml",
                "branch": "feature",
                "idempotency_key": "key-of-the-scene",
            },
            "/v1/workgroups/{wg}/ci-starts": {"repo": "DFXswiss/agent", "number": NUMBER},
            "/v1/workgroups/{wg}/merge-requests": {"repo": "DFXswiss/agent", "number": NUMBER},
            "/v1/workgroups/{wg}/pr-links": {"task_id": self.task},
        }

    def send(self, caller: Caller, route: tuple[str, str]) -> tuple[int, Any]:
        method, path = route
        concrete = re.sub(r"\{(\w+)\}", lambda name: self.values.get(name[1], uuid7()), path)
        body = self.bodies.get(path, {}) if method != "DELETE" else None
        return caller.send(method, concrete, body, contract=False)

    def refused(self, caller: Caller) -> set[tuple[str, str]]:
        found = set()
        for route in GUARDED:
            status, reason, holder = refusal(self.send(caller, route))
            if reason == "led_by_other":
                assert (status, holder) == (409, self.crew.release.holder)
                found.add(route)
        return found


def test_each_write_of_an_orchestrator_without_full_access_is_refused_while_the_task_is_led(crew: Crew) -> None:
    """The lead of the task covers the writes on its pull request as well. It holds back the orchestrator whose agent
    has the rights of a session alone; an agent with full access - a named one and the hosted orchestrator -, the
    lead's own session, an agent without a name, the person and an ordinary session are not held back (ADR-4749 D13)."""
    scene, limited = Scene(crew), crew.limited()
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    assert scene.refused(limited) == set(GUARDED)
    assert crew.told() == []
    for free in (crew.main, crew.away, crew.hosted, crew.release, crew.unnamed, crew.session, crew.person):
        assert scene.refused(free) == set()


def test_an_agent_with_full_access_writes_on_what_another_orchestrator_leads_and_its_person_is_told(
    crew: Crew,
) -> None:
    """From the signed request to the stored write: the task another orchestrator leads is closed by the person's
    agent with full access, the audit names the agent and the person, and the person is told of exactly this write. A
    write on what nobody else leads tells nothing."""
    desk = crew.checkpoints.outbox.desk
    led, free = crew.task(), crew.task()
    crew.release.lead("set", {"task_id": led}, until=crew.later(hours=1))
    assert crew.away.send("POST", f"/v1/tasks/{free}/close", {}, contract=False)[0] == 200
    assert crew.told() == []
    status, answer = crew.away.send("POST", f"/v1/tasks/{led}/close", {}, contract=False)
    assert status == 200, answer
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", led) == [("closed",)]
    assert crew.told() == [f"agent_act:{crew.away.agent}:led_write:{led}"]
    authors = desk.rows("SELECT DISTINCT actor_id::text FROM hub.audit WHERE agent_id = %s", crew.away.agent)
    assert authors == [(crew.user,)]
    hosted = crew.task()
    crew.release.lead("set", {"task_id": hosted}, until=crew.later(hours=1))
    assert crew.hosted.send("POST", f"/v1/tasks/{hosted}/close", {}, contract=False)[0] == 200
    assert [ref.rsplit(":", 2)[1:] for ref in crew.told()[1:]] == [["led_write", hosted]]


def test_nobody_but_the_persons_own_active_agent_with_full_access_passes_a_lead(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decision of the gate (`fullaccess.has_full`): an agent with the rights of a session, the agent of another
    person and a revoked agent do not pass, and an agent revoked between its admission and the check is held back by
    the lead without a notice to anybody."""
    user, other = UUID(crew.user), UUID(str(crew.checkpoints.scene.admin.id))
    limited, stranger = crew.limited(), stored_agent(crew.hub, other)
    gone = stored_agent(crew.hub, user, state="revoked")
    with crew.hub.pool.connection() as connection:
        assert has_full(connection, UUID(str(crew.away.agent)), user)
        assert not has_full(connection, UUID(str(limited.agent)), user)
        assert not has_full(connection, UUID(str(crew.away.agent)), other)
        assert not has_full(connection, stranger.agent_id, user)
        assert not has_full(connection, gone.agent_id, user)
        assert not has_full(connection, UUID(str(uuid7())), user)
    task = crew.task()
    crew.release.lead("set", {"task_id": task}, until=crew.later(hours=1))
    with monkeypatch.context() as patched:
        assert revoke_after_gate(patched) == []
        answer = crew.away.send("POST", f"/v1/tasks/{task}/close", {}, contract=False)
    assert refusal(answer) == (409, "led_by_other", crew.release.holder)
    assert crew.checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) != [("closed",)]
    assert crew.told() == []


def test_the_notice_of_a_write_on_a_led_pull_request_names_its_number(crew: Crew) -> None:
    """The reference of a notice holds no repository name: a pull request is named by its number, and a notice whose
    write was rolled back is not published (`gate.committed`)."""
    context, user, agent = crew.hub.app.state.hub, UUID(crew.user), UUID(str(crew.away.agent))
    led = {"repo": "DFXswiss/agent", "number": NUMBER}
    assert crew.release.lead("set", led, until=crew.later(hours=1))[0] == 200
    route = ("POST", "/v1/workgroups/{wg}/merge-requests")
    body = json.dumps(led).encode()
    again = gate.check(context, user, Holder(agent, str(crew.away.name)), route, {}, body, agent)
    assert again is not None
    with crew.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        again(connection)  # the write is rolled back
    assert [row.ref for row in again.told] == [f"agent_act:{agent}:led_write:pull-{NUMBER}"]
    assert gate.committed(context, again.told) == []
    with transaction(crew.hub.pool) as connection:
        again(connection)
    assert [row.ref for row in gate.committed(context, again.told)] == [f"agent_act:{agent}:led_write:pull-{NUMBER}"]
    assert crew.told() == [f"agent_act:{agent}:led_write:pull-{NUMBER}"]


def test_the_largest_batch_of_events_is_refused_for_the_led_task_at_its_end(crew: Crew) -> None:
    """The check reads every event of a batch: a led task is found behind as many others as one request takes."""
    scene, limited = Scene(crew), crew.limited()
    events = ("POST", "/v1/events")
    headers = [{"kind": "task.meta", "task": task} for task in (*(uuid7() for _ in range(MAX_EVENTS - 1)), scene.task)]
    scene.bodies["/v1/events"] = {"events": [{"event": {"header": header}} for header in headers]}
    assert refusal(scene.send(limited, events))[1] != "led_by_other"
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    assert refusal(scene.send(limited, events)) == (409, "led_by_other", crew.release.holder)
    for free in (crew.main, crew.away, crew.hosted, crew.release):
        assert refusal(scene.send(free, events))[1] != "led_by_other"


def test_a_refusal_names_the_holder_and_the_end_and_changes_nothing(crew: Crew) -> None:
    task, until = crew.task(), crew.later(hours=1)
    crew.release.lead("set", {"task_id": task}, until=until)
    status, body = crew.limited().send("POST", f"/v1/tasks/{task}/close", {}, contract=False)
    assert (status, body) == (
        409,
        {
            "error": "conflict",
            "detail": {"reason": "led_by_other", "holder": crew.release.holder, "until": until},
        },
    )
    rows = crew.checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)
    assert rows[0][0] != "closed"
    assert crew.told() == []


@pytest.mark.parametrize("led", ["task", "pull"])
@pytest.mark.parametrize("way", ["handover", "end", "expiry"])
def test_the_next_orchestrator_works_on_after_a_handover_an_end_or_the_expiry(crew: Crew, way: str, led: str) -> None:
    """While it is led nothing of the write happens; afterwards the same write reaches its route, for a task and for a
    pull request alike."""
    scene, limited = Scene(crew), crew.limited()
    target: dict[str, Any]
    if led == "task":
        target, ask = {"task_id": scene.task}, ("POST", "/v1/tasks/{task}/close")
    else:
        target, ask = {"repo": "DFXswiss/agent", "number": NUMBER}, ("POST", "/v1/workgroups/{wg}/merge-requests")
    crew.release.lead("set", target, until=crew.later(hours=1))
    assert refusal(scene.send(limited, ask)) == (409, "led_by_other", crew.release.holder)
    if way == "handover":
        assert crew.release.lead("handover", target, to={"name": "hosted"})[0] == 200
    elif way == "end":
        assert crew.release.lead("end", target)[0] == 200
    else:
        crew.hub.clock.advance(3600)
    assert refusal(scene.send(limited, ask))[1] == ("led_by_other" if way == "handover" else None)
    status, reason, _holder = refusal(scene.send(crew.hosted, ask))
    assert reason is None
    if led == "task":
        assert status == 200
        rows = crew.checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", scene.task)
        assert rows == [("closed",)]


def meanwhile(monkeypatch: pytest.MonkeyPatch, act: Callable[[Any], object]) -> None:
    """`act` commits a transaction of its own between the pipeline's check of a write and the write's transaction."""

    def checked(context: Any, *request: Any) -> Any:
        found = gate.check(context, *request)
        with transaction(context.pool) as connection:
            act(connection)
        return found

    monkeypatch.setattr(pipeline, "check_lead", checked)


@pytest.mark.parametrize("write", ["prompt", "merge", "close"])
def test_a_lead_handed_over_after_the_first_check_refuses_the_old_holders_write(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    """The write's own transaction judges the lead again: nothing of the old holder's write is stored, the refusal is
    audited, and the same write of the new holder succeeds. The old holder is an orchestrator without full access."""
    scene, desk, limited = crew.checkpoints.scene, crew.checkpoints.outbox.desk, crew.limited()
    task = pull(crew.checkpoints, NUMBER)
    path, body, stored = {
        "prompt": (
            f"/v1/tasks/{task}/prompts",
            {"event": scene.prompt(scene.writer, task)},
            f"SELECT count(*) FROM hub.event WHERE task_id = '{task}' AND kind = 'prompt'",
        ),
        "merge": (
            f"/v1/workgroups/{scene.wg}/merge-requests",
            {
                "repo": "DFXswiss/agent",
                "number": NUMBER,
                "base": "develop",
                "head_sha": HEAD,
                "idempotency_key": "key-of-the-handover",
            },
            "SELECT count(*) FROM hub.merge_request",
        ),
        "close": (
            f"/v1/tasks/{task}/close",
            {},
            f"SELECT count(*) FROM hub.task WHERE id = '{task}' AND state = 'closed'",
        ),
    }[write]
    assert grant(crew.checkpoints, crew.user)[0] == 200
    before = desk.rows(stored)
    assert limited.lead("set", {"task_id": task}, until=crew.later(hours=1))[0] == 200

    def hand(connection: Any) -> None:
        now = crew.hub.clock()
        hand_lead(connection, UUID(crew.user), Target(task=UUID(task)), None, HOSTED, None, now, force=True)

    with monkeypatch.context() as patched:
        meanwhile(patched, hand)
        answer = limited.send("POST", path, body, contract=False)
    assert refusal(answer) == (409, "led_by_other", crew.hosted.holder)
    assert desk.rows(stored) == before
    assert len(crew.audited("request.refused")) == 1
    crew.hub.clock.advance(1)
    status, answered = crew.hosted.send("POST", path, body, contract=False)
    assert status == 200, answered
    assert desk.rows(stored) == [(before[0][0] + 1,)]


@pytest.mark.parametrize("write", ["workflow", "checks"])
def test_a_refusal_for_another_reason_keeps_it_when_the_lead_is_handed_over_before_its_row(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    """Both routes record a refusal in a transaction of its own, after the one of the write was rolled back: its row is
    no write on the target, so the new lead neither replaces the reason nor loses the row."""
    desk, limited = crew.checkpoints.outbox.desk, crew.limited()
    body: dict[str, Any]
    if write == "workflow":
        estate = Estate(crew.checkpoints)
        estate.pull(NUMBER, name=AGENT)
        estate.run(file="platform-static.yml", branch="feature", head=HEAD, status="in_progress")
        path, action, reason = estate.requests, "pr.workflow_run", "run_active"
        body = {
            "action": "start",
            "workflow": "platform-static.yml",
            "branch": "feature",
            "idempotency_key": "a-key-of-it",
        }
    else:
        pull(crew.checkpoints, NUMBER)
        path, action, reason = f"/v1/workgroups/{desk.wg}/ci-starts", "pr.ci_start", "review1_missing"
        body = {"number": NUMBER, "head_sha": HEAD, "checks": ["unit"]}
    target = Target.pull("dfxswiss/agent", NUMBER)
    led = {"repo": "DFXswiss/agent", "number": NUMBER}
    assert limited.lead("set", led, until=crew.later(hours=1))[0] == 200

    def hand(connection: Any) -> None:
        hand_lead(connection, UUID(crew.user), target, None, HOSTED, None, crew.hub.clock(), force=True)

    with monkeypatch.context() as patched:
        meanwhile(patched, hand)
        answer = limited.send("POST", path, {"repo": "DFXswiss/agent", **body})
    assert refusal(answer) == (409, reason, None)
    rows = desk.rows("SELECT result, actor_id, agent_id, detail FROM hub.audit WHERE action = %s", action)
    assert [(row[0], str(row[1]), str(row[2]), row[3]["event"], row[3]["reason"]) for row in rows] == [
        ("denied", crew.user, limited.holder["agent_id"], "refused", reason)
    ]


def test_a_write_whose_request_was_cancelled_still_judges_the_lead_again(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client goes away while the worker thread of the write runs, and the lead changes hands before the write's
    transaction: the thread runs on without its request, and its commit would be the old holder's."""
    task, limited = crew.task(), crew.limited()
    assert limited.lead("set", {"task_id": task}, until=crew.later(hours=1))[0] == 200
    begun, go, ended = threading.Event(), threading.Event(), threading.Event()
    refused: list[str] = []
    write, app = routes._run, crew.hub.app.middleware_stack

    def waiting(*work: Any) -> Any:
        begun.set()
        assert go.wait(30)
        try:
            return write(*work)
        except HubError as error:
            refused.append(str((error.detail or {}).get("reason")))
            raise
        finally:
            ended.set()

    async def leaving(scope: Any, receive: Any, send: Any) -> None:
        request = asyncio.ensure_future(app(scope, receive, send))
        assert await asyncio.to_thread(begun.wait, 30)
        request.cancel()
        await asyncio.wait({request})
        assert request.cancelled()
        await send({"type": "http.response.start", "status": 503, "headers": []})  # what a proxy answers then
        await send({"type": "http.response.body", "body": b""})

    with monkeypatch.context() as patched:
        patched.setattr(routes, "_run", waiting)
        patched.setattr(crew.hub.app, "middleware_stack", leaving)
        name = {"Agent-Lead": str(limited.name)}
        gone = limited.client.post(f"/v1/tasks/{task}/close", headers=name, json={}, extensions={"contract": False})
        assert gone.status_code == 503
    with transaction(crew.hub.pool) as connection:
        now = crew.hub.clock()
        hand_lead(connection, UUID(crew.user), Target(task=UUID(task)), None, HOSTED, None, now, force=True)
    go.set()
    assert ended.wait(30)
    rows = crew.checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)
    assert refused == ["led_by_other"]
    assert rows != [("closed",)]


def test_the_claim_of_another_orchestrator_refuses_no_write(crew: Crew) -> None:
    """The hub cannot tell a person's order from a pass that goes on (ADR-2807 section 6): the lead alone decides."""
    hosted = Hosted(crew)
    hosted.sweep()
    hosted.passed()
    hosted.state("working", "platform_prompt")
    crew.hub.clock.advance(46 * 60)
    assert crew.main.claim("take")[0] == 200
    led, free = crew.task(), crew.task()
    assert crew.main.lead("set", {"task_id": led}, until=crew.later(hours=1))[0] == 200
    limited = crew.limited("release-lead")
    assert limited.send("POST", f"/v1/tasks/{free}/close", {}, contract=False)[0] == 200
    answer = limited.send("POST", f"/v1/tasks/{led}/close", {}, contract=False)
    assert refusal(answer) == (409, "led_by_other", crew.main.holder)


def test_the_own_lead_of_a_pull_request_leaves_its_task_free(crew: Crew) -> None:
    scene, limited, holder = Scene(crew), crew.limited(), crew.limited("release-lead")
    holder.lead("set", {"repo": "DFXswiss/agent", "number": NUMBER}, until=crew.later(hours=1))
    assert refusal(scene.send(limited, ("POST", "/v1/workgroups/{wg}/merge-requests")))[1] == "led_by_other"
    assert refusal(scene.send(limited, ("POST", "/v1/tasks/{task}/prompts")))[1] is None
    # the pull request's own lead decides, also against the lead of its task
    limited.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    assert refusal(scene.send(holder, ("POST", "/v1/workgroups/{wg}/merge-requests")))[1] is None


def test_a_start_and_a_rerun_of_a_workflow_are_held_by_the_lead_of_the_branchs_pull_request(crew: Crew) -> None:
    """The body names a branch or a run, never the pull request: the hub finds it. develop is no pull request, and a
    fork's branch is refused as such, whoever leads its pull request."""
    estate = Estate(crew.checkpoints)
    estate.pull(NUMBER, name=AGENT)
    estate.pull(NUMBER + 1, name=AGENT, branch="forked", head_repository=FORK)
    light = {"workflow": "platform-static.yml"}
    run = estate.run(file=light["workflow"], branch="feature", head=HEAD, event="push")
    for number in (NUMBER, NUMBER + 1):
        led = {"repo": "DFXswiss/agent", "number": number}
        assert crew.release.lead("set", led, until=crew.later(hours=1))[0] == 200
    start, rerun = {"action": "start", **light, "branch": "feature"}, {"action": "rerun", "run_id": run}

    def ask(caller: Caller, fields: dict[str, Any], key: str = "key-of-the-test") -> tuple[int, Any, Any]:
        crew.hub.clock.advance(1)  # no two signed requests carry the same time
        body = {"repo": "DFXswiss/agent", "idempotency_key": key, **fields}
        return refusal(caller.send("POST", estate.requests, body))

    limited = crew.limited()
    for fields in (start, rerun):
        assert ask(limited, fields) == (409, "led_by_other", crew.release.holder)
    assert estate.stored() == []
    assert ask(crew.main, {**start, "branch": "develop"}) == (409, "not_permitted", None)
    assert ask(crew.main, {**start, "branch": "forked"}) == (409, "fork_head", None)
    assert ask(crew.main, {"action": "rerun", "run_id": run + 1}) == (409, "run_unknown", None)
    assert ask(crew.release, start, "key-of-the-start") == (200, None, None)


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("late", [False, True])
def test_a_stored_start_is_not_sent_once_another_orchestrator_leads_its_pull_request(
    crew: Crew, late: bool, full: bool
) -> None:
    """The lead set after the request holds it at the claim, and (`late`) right before the call to GitHub; the lead of
    the orchestrator that asked holds nothing. The start of an agent with full access (`full`) is sent whoever leads
    by then, as its person's would be."""
    estate = Estate(crew.checkpoints)
    estate.pull(NUMBER, name=AGENT)
    asking = crew.main if full else crew.limited()

    def lead(holder: Caller) -> None:
        crew.hub.clock.advance(1)  # no two signed requests carry the same time
        led = {"repo": "DFXswiss/agent", "number": NUMBER}
        assert holder.lead("set", led, until=crew.later(hours=1), force=True)[0] == 200

    class Leading(Provider):
        def role(self, role: str) -> Any:
            if late:
                lead(crew.release)
            return super().role(role)

    def ask(key: str) -> None:
        crew.hub.clock.advance(1)
        body = {"repo": "DFXswiss/agent", "action": "start", "workflow": "platform-static.yml", "branch": "feature"}
        assert asking.send("POST", estate.requests, {**body, "idempotency_key": key})[0] == 200

    provider = Leading()
    lead(asking)
    ask("key-of-the-first")
    if not late:
        lead(crew.release)
    if full:
        assert estate.sweep(sender(estate, provider)) == {"sent": 1}
        return
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "led_by_other")]
    assert provider.calls == []
    lead(asking)
    ask("key-of-the-second")
    assert estate.sweep(sender(estate, Provider())) == {"sent": 1}


def test_a_link_without_a_core_pull_request_is_held_by_its_task(crew: Crew) -> None:
    """A pull request of a repository the hub does not keep: its newest link names the task."""
    scene, limited = Scene(crew), crew.limited()
    desk = crew.checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link_pull SET repo = 'someone/else'")
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    route = ("PUT", "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge")
    assert refusal(scene.send(limited, route))[1] == "led_by_other"
    # a link without its name in the clear: the row of the name belongs to another tag
    desk.execute("UPDATE hub.pr_link_pull SET tag = %s", "B" * 42 + "A")
    assert refusal(scene.send(limited, route))[1] == "led_by_other"


def test_a_lead_of_another_user_holds_nobody_back(crew: Crew) -> None:
    scene = Scene(crew)
    desk = crew.checkpoints.outbox.desk
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    desk.execute("UPDATE hub.orchestrator_lead SET user_id = %s", crew.checkpoints.scene.admin.id)
    assert scene.refused(crew.limited()) == set()
    assert crew.told() == []


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b"[]",
        b'{"repo": "a\\u0000/b", "number": 1}',
        b'{"repo": "dfxswiss/agent", "number": true}',
        b'{"repo": 7, "number": 99999999999}',
    ],
)
def test_a_body_that_names_nothing_reaches_the_route(crew: Crew, body: bytes) -> None:
    path = f"/v1/workgroups/{crew.checkpoints.scene.wg}/merge-requests"
    response = crew.main.client.request(
        "POST",
        path,
        content=body,
        headers={"Agent-Lead": "orchestrator", "Content-Type": "application/json"},
        extensions={"contract": False},
    )
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_a_body_that_cannot_be_read_does_not_lift_the_lead_of_the_path(crew: Crew) -> None:
    """A route without a body, such as the removal of a link, would not refuse the broken one."""
    task = crew.task()
    crew.release.lead("set", {"task_id": task}, until=crew.later(hours=1))
    response = crew.limited().client.request(
        "DELETE",
        f"/v1/tasks/{task}/links/{task}",
        content=b"{",
        headers={"Agent-Lead": "orchestrator", "Content-Type": "application/json"},
        extensions={"contract": False},
    )
    assert refusal((response.status_code, response.json())) == (409, "led_by_other", crew.release.holder)


def test_the_repository_of_the_scene_is_kept(crew: Crew) -> None:
    """The scene's pull request is a core pull request with its responsible task, as the reader keeps it."""
    scene = Scene(crew)
    rows = crew.checkpoints.outbox.desk.rows(
        "SELECT responsible_task::text FROM hub.core_pull WHERE repo_id = %s AND number = %s",
        repo_id(crew.checkpoints),
        NUMBER,
    )
    assert rows == [(scene.task,)]
