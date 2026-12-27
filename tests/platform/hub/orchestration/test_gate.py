"""An orchestrator leaves what another one leads alone: every write the hub sees the target of is held to the lead."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any, get_args
from uuid import UUID

import pytest
from pydantic import BaseModel

from agent_hub.app import collect_routes, discovered_routers
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import pipeline
from agent_hub.http.routing import route_spec
from agent_hub.http.writelog import WRITE_METHODS
from agent_hub.orchestration import gate
from agent_hub.orchestration.gate import EXEMPT, GUARDED
from agent_hub.orchestration.holder import HOSTED, Holder
from agent_hub.orchestration.store import Target, hand_lead, take_claim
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


def test_each_write_of_another_orchestrator_is_refused_while_the_task_is_led(crew: Crew) -> None:
    """The lead of the task covers the writes on its pull request as well; the lead's own session, an agent without a
    name, the person and an ordinary session are not held back."""
    scene = Scene(crew)
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    for other in (crew.main, crew.away, crew.hosted):
        assert scene.refused(other) == set(GUARDED)
    for free in (crew.release, crew.unnamed, crew.session, crew.person):
        assert scene.refused(free) == set()


def test_a_refusal_names_the_holder_and_the_end_and_changes_nothing(crew: Crew) -> None:
    task, until = crew.task(), crew.later(hours=1)
    crew.release.lead("set", {"task_id": task}, until=until)
    status, body = crew.hosted.send("POST", f"/v1/tasks/{task}/close", {}, contract=False)
    assert (status, body) == (
        409,
        {
            "error": "conflict",
            "detail": {"reason": "led_by_other", "holder": crew.release.holder, "until": until},
        },
    )
    rows = crew.checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)
    assert rows[0][0] != "closed"


@pytest.mark.parametrize("led", ["task", "pull"])
@pytest.mark.parametrize("way", ["handover", "end", "expiry"])
def test_the_next_orchestrator_works_on_after_a_handover_an_end_or_the_expiry(crew: Crew, way: str, led: str) -> None:
    """While it is led nothing of the write happens; afterwards the same write reaches its route, for a task and for a
    pull request alike."""
    scene = Scene(crew)
    target: dict[str, Any]
    if led == "task":
        target, ask = {"task_id": scene.task}, ("POST", "/v1/tasks/{task}/close")
    else:
        target, ask = {"repo": "DFXswiss/agent", "number": NUMBER}, ("POST", "/v1/workgroups/{wg}/merge-requests")
    crew.release.lead("set", target, until=crew.later(hours=1))
    for other in (crew.main, crew.hosted):
        assert refusal(scene.send(other, ask)) == (409, "led_by_other", crew.release.holder)
    if way == "handover":
        assert crew.release.lead("handover", target, to={"name": "hosted"})[0] == 200
    elif way == "end":
        assert crew.release.lead("end", target)[0] == 200
    else:
        crew.hub.clock.advance(3600)
    assert refusal(scene.send(crew.main, ask))[1] == ("led_by_other" if way == "handover" else None)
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
    audited, and the same write of the new holder succeeds."""
    scene, desk = crew.checkpoints.scene, crew.checkpoints.outbox.desk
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
    assert crew.main.lead("set", {"task_id": task}, until=crew.later(hours=1))[0] == 200

    def hand(connection: Any) -> None:
        now = crew.hub.clock()
        hand_lead(connection, UUID(crew.user), Target(task=UUID(task)), None, HOSTED, None, now, force=True)

    with monkeypatch.context() as patched:
        meanwhile(patched, hand)
        answer = crew.main.send("POST", path, body, contract=False)
    assert refusal(answer) == (409, "led_by_other", crew.hosted.holder)
    assert desk.rows(stored) == before
    assert len(crew.audited("request.refused")) == 1
    crew.hub.clock.advance(1)
    status, answered = crew.hosted.send("POST", path, body, contract=False)
    assert status == 200, answered
    assert desk.rows(stored) == [(before[0][0] + 1,)]


def turn(hosted: Hosted, state: str, reason: str | None = None) -> None:
    """The orchestrator's session goes to `state`, as its device reports it."""
    hosted.hub.clock.advance(1)
    outbox = hosted.crew.checkpoints.outbox
    [(_seq, _status, error)] = outbox.statuses(outbox.transition(outbox.position() + 1, hosted.session, state, reason))
    assert error is None


def close(crew: Crew) -> tuple[int, Any, Any]:
    """The hosted orchestrator closes a task of its user."""
    crew.hub.clock.advance(1)
    return refusal(crew.hosted.send("POST", f"/v1/tasks/{crew.task()}/close", {}, contract=False))


def test_a_pass_that_goes_on_after_its_claim_was_taken_writes_nothing(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model quota suspends the session in a pass, the claim expires, and the runner lets the turn go on later. The
    session writes while nobody holds the claim and is refused once another orchestrator does, also when that one takes
    it between the two checks, while it works on the pass."""
    hosted = Hosted(crew)
    assert close(crew) == (200, None, None)  # it had no pass yet
    hosted.sweep()
    hosted.passed()
    turn(hosted, "working", "platform_prompt")
    turn(hosted, "suspended", "model_quota_exhausted")
    crew.hub.clock.advance(46 * 60)
    turn(hosted, "resuming")
    turn(hosted, "idle")
    turn(hosted, "working", "platform_prompt")
    assert crew.main.read()["claim"] is None
    assert close(crew) == (200, None, None)

    def taken(connection: Any) -> None:
        now = crew.hub.clock()
        holder = Holder(UUID(str(crew.main.agent)), "orchestrator")
        take_claim(connection, UUID(crew.user), holder, now + timedelta(minutes=45), now)

    with monkeypatch.context() as patched:
        meanwhile(patched, taken)
        assert close(crew) == (409, "claim_held", crew.main.holder)
    assert close(crew) == (409, "claim_held", crew.main.holder)
    assert crew.main.lead("set", {"task_id": crew.task()}, until=crew.later(hours=1))[0] == 200  # the holder works on
    hosted.replace()  # a session that replaced it goes on with the same pass
    turn(hosted, "working", "platform_prompt")
    assert close(crew) == (409, "claim_held", crew.main.holder)
    turn(hosted, "idle")
    turn(hosted, "working")  # a person's prompt
    assert close(crew) == (200, None, None)


def reported(hosted: Hosted, *states: tuple[str, str | None, str | None]) -> None:
    """The orchestrator's device reports the states `(state, reason, platform prompt)` in one request of its outbox, so
    all of them carry the same time at the hub."""
    hosted.hub.clock.advance(1)
    outbox = hosted.crew.checkpoints.outbox
    items = []
    for seq, (state, reason, prompt) in enumerate(states, outbox.position() + 1):
        named = {} if prompt is None else {"platform_prompt_id": prompt}
        items.append(outbox.transition(seq, hosted.session, state, reason, **named))
    assert [error for _seq, _status, error in outbox.statuses(*items)] == [None] * len(items)


PERSON = ("working", None, None)
TYPED = ("working", "typed_prompt", None)
IDLE = ("idle", None, None)


def on_pass(prompt: str | None) -> tuple[str, str | None, str | None]:
    return ("working", "platform_prompt", prompt)


@pytest.mark.parametrize("person", [PERSON, TYPED])
def test_a_persons_turn_after_a_pass_in_one_request_is_never_blocked(crew: Crew, person: Any) -> None:
    """The report of the pass was lost, and the device's next request brings its turn and the person's."""
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, on_pass(found["prompt_id"]), IDLE, person)
    assert hosted.row().last_pass == UUID(found["id"])
    crew.hub.clock.advance(46 * 60)
    assert crew.main.claim("take")[0] == 200
    assert close(crew) == (200, None, None)


def test_a_pass_after_a_persons_turn_in_one_request_is_refused(crew: Crew) -> None:
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, PERSON, IDLE, on_pass(found["prompt_id"]))
    crew.hub.clock.advance(46 * 60)
    assert crew.main.claim("take")[0] == 200
    assert close(crew) == (409, "claim_held", crew.main.holder)
    reported(hosted, IDLE, on_pass(uuid7()))  # the prompt of another notice: the pass goes on with it
    assert close(crew) == (409, "claim_held", crew.main.holder)
    reported(hosted, IDLE, PERSON, IDLE, on_pass(uuid7()))
    assert close(crew) == (200, None, None)


QUOTA = (("suspended", "model_quota_exhausted", None), ("resuming", None, None))
ON = ("working", "platform_prompt", "another")
"""The turn of a platform prompt that is no pass's: a continuation, a wake or another notice."""


@pytest.mark.parametrize(
    ("before", "after", "held"),
    [
        pytest.param((), (IDLE,), False, id="the pass ended"),
        pytest.param((), QUOTA[:1], False, id="paused"),
        pytest.param((), (*QUOTA, IDLE), False, id="resumed at rest"),
        pytest.param((), (*QUOTA, IDLE, ON), True, id="goes on after the pause"),
        pytest.param((), (IDLE, *QUOTA, IDLE, ON), True, id="goes on after an interrupt and the pause"),
        pytest.param((), (IDLE, ON), True, id="goes on after an error, or a notice"),
        pytest.param((), (*QUOTA, PERSON), False, id="resumed for a person"),
        pytest.param((), (IDLE, TYPED), False, id="a person typed"),
        pytest.param((), (IDLE, PERSON, IDLE, ON), False, id="a notice after a person"),
        pytest.param((PERSON, IDLE), (), True, id="after a person"),
    ],
)
def test_the_claim_holds_the_orchestrator_back_only_in_the_turn_of_a_pass(
    crew: Crew, before: tuple[Any, ...], after: tuple[Any, ...], held: bool
) -> None:
    """Every order of the turns in one request of the device. At rest a write comes from a turn the device has not
    reported yet, as the first one a person ordered."""
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    named = [(state, reason, uuid7() if prompt == "another" else prompt) for state, reason, prompt in after]
    reported(hosted, *before, on_pass(found["prompt_id"]), *named)
    crew.hub.clock.advance(46 * 60)
    assert crew.main.claim("take")[0] == 200
    assert close(crew) == ((409, "claim_held", crew.main.holder) if held else (200, None, None))


def prompt(crew: Crew, task: str, *, telegram: bool = True) -> tuple[int, Any, Any]:
    """The hosted orchestrator's agent sends a prompt to the task, as the guest does with a Telegram text."""
    crew.hub.clock.advance(1)
    scene = crew.checkpoints.scene
    body = {"event": scene.prompt(scene.writer, task), **({"running_only": True} if telegram else {})}
    return refusal(crew.hosted.send("POST", f"/v1/tasks/{task}/prompts", body, contract=False))


def test_a_telegram_text_after_a_pass_is_accepted_and_its_turn_ends_the_refusals(crew: Crew) -> None:
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, on_pass(found["prompt_id"]), IDLE)
    crew.hub.clock.advance(46 * 60)
    assert crew.main.claim("take")[0] == 200
    assert prompt(crew, hosted.task) == (200, None, None)
    reported(hosted, PERSON)
    assert hosted.row().turn_pass is None
    assert close(crew) == (200, None, None)


def test_a_telegram_text_in_the_turn_of_a_pass_gives_the_pass_nothing(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim is taken between the two checks of the text, and neither holds it back. The pass still writes nowhere:
    not to another task, whatever the prompt says, and not to its own without the mark of such a text."""
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, on_pass(found["prompt_id"]))
    crew.hub.clock.advance(46 * 60)

    def taken(connection: Any) -> None:
        now = crew.hub.clock()
        holder = Holder(UUID(str(crew.main.agent)), "orchestrator")
        take_claim(connection, UUID(crew.user), holder, now + timedelta(minutes=45), now)

    with monkeypatch.context() as patched:
        meanwhile(patched, taken)
        assert prompt(crew, hosted.task) == (200, None, None)
    lost = (409, "claim_held", crew.main.holder)
    assert close(crew) == lost
    assert prompt(crew, crew.task()) == lost
    assert prompt(crew, hosted.task, telegram=False) == lost
    assert prompt(crew, hosted.task) == (200, None, None)
    assert crew.main.lead("set", {"task_id": hosted.task}, until=crew.later(hours=1))[0] == 200
    assert prompt(crew, hosted.task) == (409, "led_by_other", crew.main.holder)


@pytest.mark.parametrize("earlier", [False, True])
def test_the_turn_of_a_pass_cancelled_before_it_was_reported_writes_nothing(crew: Crew, earlier: bool) -> None:
    """The claim expired before the device's transition came: no row names the pass any more. `earlier`: the user had a
    pass before. Its events are open again, and nobody else's claim ends."""
    hosted = Hosted(crew)
    if earlier:
        hosted.sweep()
        hosted.passed()
        reported(hosted, PERSON, IDLE)
        crew.hub.clock.advance(30 * 60)
    task = hosted.watched()
    hosted.turn(task, "idle")
    hosted.sweep()
    [found] = hosted.listed()
    hosted.sweep(minutes=46)
    assert (hosted.steps()[-1], hosted.row().pass_id, hosted.kept(task)) == ("cancelled", None, "idle")
    assert crew.main.claim("take")[0] == 200
    last = hosted.row().last_pass
    reported(hosted, on_pass(found["prompt_id"]))
    assert close(crew) == (409, "claim_held", crew.main.holder)
    row = hosted.row()
    assert (row.last_pass, row.turn_pass, hosted.kept(task)) == (last, UUID(found["id"]), "idle")
    assert crew.main.read()["claim"]["holder"] == crew.main.holder
    reported(hosted, IDLE, PERSON)
    assert close(crew) == (200, None, None)


@pytest.mark.parametrize("prompted", [False, True])
def test_a_report_that_comes_after_a_persons_turn_blocks_nothing(crew: Crew, prompted: bool) -> None:
    """`prompted`: the runner names the prompt of the turn; one from before does not, and the report is all it sends."""
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, on_pass(found["prompt_id"] if prompted else None), IDLE, PERSON)
    assert hosted.report(found["id"]) == (200, {"state": "delivered"})
    crew.hub.clock.advance(46 * 60)
    assert crew.main.claim("take")[0] == 200
    assert close(crew) == (200, None, None)


def test_a_repeated_state_of_a_turn_keeps_whose_it_is(crew: Crew) -> None:
    """The state again, as after a refused transition: the prompt it names counts, and without one nothing changes."""
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, PERSON)
    reported(hosted, on_pass(found["prompt_id"]))
    assert hosted.row().turn_pass == UUID(found["id"])
    reported(hosted, PERSON)
    assert hosted.row().turn_pass == UUID(found["id"])


def test_a_session_of_an_ordinary_task_says_nothing_about_the_passes(crew: Crew) -> None:
    hosted = Hosted(crew)
    hosted.sweep()
    [found] = hosted.listed()
    reported(hosted, on_pass(found["prompt_id"]))
    before, own = hosted.row(), hosted.session
    _task, hosted.session = crew.checkpoints.outbox.session()
    hosted.rest()
    reported(hosted, PERSON, IDLE, on_pass(found["prompt_id"]), IDLE)
    hosted.session = own
    assert hosted.row() == before


def test_the_own_lead_of_a_pull_request_leaves_its_task_free(crew: Crew) -> None:
    scene = Scene(crew)
    crew.release.lead("set", {"repo": "DFXswiss/agent", "number": NUMBER}, until=crew.later(hours=1))
    assert refusal(scene.send(crew.main, ("POST", "/v1/workgroups/{wg}/merge-requests")))[1] == "led_by_other"
    assert refusal(scene.send(crew.main, ("POST", "/v1/tasks/{task}/prompts")))[1] is None
    # the pull request's own lead decides, also against the lead of its task
    crew.main.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    assert refusal(scene.send(crew.release, ("POST", "/v1/workgroups/{wg}/merge-requests")))[1] is None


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

    for other in (crew.main, crew.away, crew.hosted):
        for fields in (start, rerun):
            assert ask(other, fields) == (409, "led_by_other", crew.release.holder)
    assert estate.stored() == []
    assert ask(crew.main, {**start, "branch": "develop"}) == (409, "not_permitted", None)
    assert ask(crew.main, {**start, "branch": "forked"}) == (409, "fork_head", None)
    assert ask(crew.main, {"action": "rerun", "run_id": run + 1}) == (409, "run_unknown", None)
    assert ask(crew.release, start, "key-of-the-start") == (200, None, None)


@pytest.mark.parametrize("late", [False, True])
def test_a_stored_start_is_not_sent_once_another_orchestrator_leads_its_pull_request(crew: Crew, late: bool) -> None:
    """The lead set after the request holds it at the claim, and (`late`) right before the call to GitHub; the lead of
    the orchestrator that asked holds nothing."""
    estate = Estate(crew.checkpoints)
    estate.pull(NUMBER, name=AGENT)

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
        assert crew.main.send("POST", estate.requests, {**body, "idempotency_key": key})[0] == 200

    provider = Leading()
    lead(crew.main)
    ask("key-of-the-first")
    if not late:
        lead(crew.release)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "led_by_other")]
    assert provider.calls == []
    lead(crew.main)
    ask("key-of-the-second")
    assert estate.sweep(sender(estate, Provider())) == {"sent": 1}


def test_a_link_without_a_core_pull_request_is_held_by_its_task(crew: Crew) -> None:
    """A pull request of a repository the hub does not keep: its newest link names the task."""
    scene = Scene(crew)
    desk = crew.checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link_pull SET repo = 'someone/else'")
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    route = ("PUT", "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge")
    assert refusal(scene.send(crew.main, route))[1] == "led_by_other"
    # a link without its name in the clear: the row of the name belongs to another tag
    desk.execute("UPDATE hub.pr_link_pull SET tag = %s", "B" * 42 + "A")
    assert refusal(scene.send(crew.main, route))[1] == "led_by_other"


def test_a_lead_of_another_user_holds_nobody_back(crew: Crew) -> None:
    scene = Scene(crew)
    desk = crew.checkpoints.outbox.desk
    crew.release.lead("set", {"task_id": scene.task}, until=crew.later(hours=1))
    desk.execute("UPDATE hub.orchestrator_lead SET user_id = %s", crew.checkpoints.scene.admin.id)
    assert scene.refused(crew.main) == set()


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
    response = crew.main.client.request(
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
