"""The guard of the person's agent with full access, over every writing route (KONZEPT E-107, ADR-4749): what a person
may do, the agent the person connected and the person's hosted orchestrator may do too, with the same outcome.

All checks send real requests to fresh hubs that differ in nothing but the caller (`route_parity_stage.py`):

- the generic comparison sends the same request to every route of `route_parity_table.py` as the person and as each
  agent - the IDs of the scene in the path, a valid body of the route's contract - and requires the same answer, and
  after the routes of each method the same rows in every table of the hub;
- the parity cases (`route_parity_cases.py`, `route_parity_kept.py`) play what depends on who signed or wrote something
  and compare every answer and every row the hub keeps afterwards;
- the other side: a revoked agent of the person, another user's agent and the agent of an ordinary session send the same
  requests, and pass nowhere they must not.

What the hub still keeps for the person is the list `route_parity_table.KEPT`: a case of it is a strict expected
failure, so opening a step without taking its row out fails here, and so does a difference no row names.
That every route has its entry is checked in the light checks (`tests/platform/test_agent_route_parity_table.py`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import cache, lru_cache
from typing import Any

import pytest

from agent_core.signing import b64url_decode
from agent_hub.agents import scope
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.crypto.recovery import sign_proof
from agent_hub.device.runner_version import DECISIONS_VERSION
from tests.platform.hub.agents import route_parity_cases as cases
from tests.platform.hub.agents import route_parity_kept as kept_cases
from tests.platform.hub.agents import route_parity_production as production_cases
from tests.platform.hub.agents import route_parity_table as table
from tests.platform.hub.agents import test_accounts as accounts_suite
from tests.platform.hub.agents.route_parity_stage import Side, Stage, Unequal, compare_state, fresh_hub, plain, staged
from tests.platform.hub.agents.route_parity_table import Agent, Role
from tests.platform.hub.auth.authenticator import FakeBrowser, seed_invite
from tests.platform.hub.community.conftest import Member
from tests.platform.hub.conftest import SignedClient, contracts_registry, endpoints
from tests.platform.hub.milestones.support import tag

NO_CONTRACT = {"contract": False}
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PARAM = re.compile(r"\{([^}:]+)[^}]*\}")
LAST = ("DELETE /v1/me/agents", "DELETE /v1/me/registration", "POST /v1/session/end")
"""The routes that can end the caller's own access: compared after every other one, the one that always does at last."""
ANSWER_ONLY: Mapping[str, str] = {
    "POST /v1/me/orchestration/claim": "the claim is for one of the person's orchestrators, and a browser holds none."
    " The scene refuses it to every side, each with its own reason, which its audit row repeats",
    "POST /v1/session/renew": "it moves the end of a browser session; the key of an agent has no end to move",
}
"""The routes of which the generic comparison compares the answers alone, and why: what they keep is about the caller's
own key or name. They come after the last look at the rows (`_steps`), so they hide nothing of another route."""
GATED = frozenset(
    f"{method} {path}" for method, path in (*scope.EXCEPTIONS, *scope.ORCHESTRATOR_EXCEPTIONS, *scope.PRODUCTION_STEPS)
)
"""The routes at whose gate the agent of an ordinary session is refused before anything else is looked at."""
FIXED = {
    "epoch": "1",
    "index": "0",
    "kind": "github",
    "mode": "goal",
    "name": "agent",
    "number": "7",
    "operation": "read",
    "owner": "dfxswiss",
    "scope": "org",
    "slot": "device",
    "tag": tag(1),
    "vm": "vm-00000001",
}
"""Path parameters that are no ID."""
COMMUNITY_KEYS = cases.COMMUNITY_OWN - {"audit"}
"""The tables in which an agent with a key of its own stands beside its person in the community (ADR-082): its ID is
read as the person's there."""

Json = dict[str, Any]
Answers = dict[str, tuple[int, Any]]


# --- the generic comparison -------------------------------------------------------------------------------------------


@cache
def _requests() -> Mapping[str, tuple[str, Any]]:
    """`{route without parameter names: ("body" or "query", a valid request of its contract)}`."""
    found = {}
    registry = contracts_registry()
    for endpoint in endpoints():
        row = endpoint.row
        if row["method"] not in table.WRITING or row["request"] is None:
            continue
        valid = registry.fixtures(row["request"])["valid"]
        chosen = next((path for path in valid if path.stem == "basic"), valid[0] if valid else None)
        if chosen is not None:
            request = json.loads(chosen.read_text(encoding="utf-8"))
            found[PARAM.sub("{}", f"{row['method']} {row['path']}")] = (row["request_kind"], request)
    return found


def _known(stage: Stage) -> Json:
    """The IDs of the scene by the names the paths and bodies use for them. The scene's device runs a program that takes
    the decisions of an admin, which the hub refuses for an older one (`409 decision_ignored`)."""
    stage.desk.fleet.execute(
        "UPDATE hub.device SET runner_version = %s WHERE id = %s", DECISIONS_VERSION, stage.scene.device.id
    )
    task, session = stage.scene.start_session()
    ids = {
        "org": stage.scene.org,
        "wg": stage.scene.wg,
        "task": task,
        "session": session,
        "device": stage.scene.device.id,
        "user": stage.person.id,
        "person": stage.person.id,
    }
    return {**ids, **{f"{name}_id": ident for name, ident in ids.items()}}


def _placed(body: Any, known: Json) -> Any:
    """`body` with the IDs of the scene where it names an organization, a workgroup, a task and so on."""
    if isinstance(body, dict):
        return {
            key: known[key]
            if key in known and isinstance(value, str) and UUID.fullmatch(value)
            else _placed(value, known)
            for key, value in body.items()
        }
    return [_placed(item, known) for item in body] if isinstance(body, list) else body


def _order(route: str) -> tuple[bool, int, int, str]:
    """What creates comes before what changes and what removes, so the later requests find something. A route with a
    kept step comes after all others, since only the person changes something there; so does one of `ANSWER_ONLY`."""
    method, path = route.split(" ", 1)
    late = route in ANSWER_ONLY or any(route in row.routes and row.whole for row in table.KEPT)
    return late, ("PUT", "POST", "PATCH", "DELETE").index(method), path.count("{"), path


def _routes() -> list[str]:
    return [*sorted(table.ENTRIES - set(LAST), key=_order), *LAST]


def _steps() -> dict[str, str]:
    """`{route: method}` of the last compared route of each method: where the generic comparison looks at what the hub
    keeps. Before the removals, so what a later one takes away was compared. The routes that come after all others
    have no such look: a kept step differs by what it is, and its case compares the rows; `ANSWER_ONLY` says why for
    its routes; `LAST` ends the caller's own sign-in."""
    compared = [route for route in _routes() if route not in LAST and not _order(route)[0]]
    return {route: method for method, route in {route.split(" ", 1)[0]: route for route in compared}.items()}


def _sent(
    stage: Stage, client: SignedClient, known: Json, after: Callable[[str], None] = lambda _route: None
) -> Answers:
    """`{route: (status, plain answer)}` of one request per route by `client`, and of the claim once more with the name
    of an orchestrator (`route_parity_table.NAMED_CLAIM`); `after(route)` follows the requests of each route. The clock
    moves on between two requests, so the limit of requests per minute is met by no side."""
    requests = _requests()
    made: dict[str, str] = {}
    answers = {}

    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "scope_id":
            return str(stage.scene.org)
        return str(known.get(name) or FIXED.get(name) or made.setdefault(name, uuid7()))

    def send(route: str, **options: Any) -> tuple[int, Any]:
        method, path = route.split(" ", 1)
        kind, request = requests.get(PARAM.sub("{}", route), ("body", {}))
        if kind == "query":
            options["params"] = _placed(request, known)
        if method != "DELETE":
            options["json"] = _placed(request, known) if kind == "body" else {}
        response = client.request(method, PARAM.sub(value, path), extensions=NO_CONTRACT, **options)
        body = response.json() if response.content else None
        stage.hub.clock.advance(1)
        return response.status_code, plain(body, {**stage.names, **{i: f"<{n}>" for n, i in made.items()}})

    for route in _routes():
        answers[route] = send(route)
        if route == table.CLAIM:
            answers[table.NAMED_CLAIM] = send(route, headers={"Agent-Lead": "parity-lead"})
        after(route)
    return answers


@dataclass(frozen=True)
class Generic:
    """What one side got from every route, and what the hub kept after the routes of each method (`_steps`)."""

    answers: Answers
    states: Mapping[str, Mapping[str, list[str]]]


@cache
def _played_all(by: Role, side: Side) -> Generic:
    states: dict[str, Mapping[str, list[str]]] = {}
    steps = _steps()
    with staged(by, side) as stage:

        def look(route: str) -> None:
            if route in steps:
                states[steps[route]] = stage.state(COMMUNITY_KEYS)

        answers = _sent(stage, stage.actor.browser, _known(stage), look)
    return Generic(answers, states)


def _generic(by: Role, side: Side) -> Answers:
    return _played_all(by, side).answers


def _code(answer: tuple[int, Any]) -> tuple[int, Any]:
    return answer[0], answer[1].get("error") if isinstance(answer[1], dict) else None


def _wanted(route: str, by: Role, agent: Agent) -> tuple[int, Any]:
    """The answer the agent has to get: the person's, or that of the agent the person connected where no browser acts
    (`route_parity_table.LAPTOP`, `CLAIM`)."""
    if route == table.CLAIM and agent == "hosted":
        return _generic(by, "local")[table.NAMED_CLAIM]
    return _generic(by, "local" if route in table.LAPTOP else "person")[route]


@pytest.mark.parametrize("agent", table.AGENTS)
@pytest.mark.parametrize("by", table.ROLES)
def test_the_agent_gets_the_answer_of_its_person_on_every_writing_route(by: Role, agent: Agent) -> None:
    """The organization's admin and the writer of a workgroup, each against both own agents. Exactly the routes of
    `KEPT` differ."""
    own = _generic(by, agent)
    different = {}
    for route in _routes():
        person = _wanted(route, by, agent)
        same = _code(person) == _code(own[route]) if route in table.OWN_SIGN_IN else person == own[route]
        if not same:
            different[route] = {"person": person, "agent": own[route]}
    kept = {route for route in _routes() if table.kept_route(route, by, agent)}
    unnamed = {route: answers for route, answers in different.items() if route not in kept}
    assert unnamed == {}, "the agent of a person gets another answer than the person: " + json.dumps(
        unnamed, indent=1, default=str
    )
    opened = sorted(kept - set(different))
    assert opened == [], f"{opened}: the agent gets the person's answer now, so take the step out of `KEPT`"


@pytest.mark.parametrize("agent", table.AGENTS)
@pytest.mark.parametrize("by", table.ROLES)
def test_the_hub_keeps_after_the_agent_what_it_keeps_after_its_person(by: Role, agent: Agent) -> None:
    """Every row of every table after the same requests, apart from who is named as the author: what follows from a
    write is the person's, also where the answer says nothing of it. There is no expected failure here: a difference is
    a defect of the route that left it."""
    person, own = _played_all(by, "person").states, _played_all(by, agent).states
    assert list(person) == list(own) == [method for method in ("PUT", "POST", "PATCH", "DELETE") if method in person]
    assert len(person) >= 3
    different = [f"after {method}: {line}" for method in person for line in compare_state(person[method], own[method])]
    assert different == [], "the hub keeps something else after the agent:\n" + "\n".join(different)


def test_the_hub_keeps_nothing_uncompared_but_the_kept_steps() -> None:
    """Every route without a look at the rows (`_steps`) has a case that compares them, ends the caller's own sign-in
    and nothing else, or stands in `ANSWER_ONLY` with its reason."""
    last = list(_steps())[-1]
    later = _routes()[_routes().index(last) + 1 :]
    own = ["DELETE /v1/me/registration", "POST /v1/session/end"]
    assert sorted(set(later) - table.DEEP) == sorted([*own, *ANSWER_ONLY])


def test_a_count_differs_by_all_but_the_moment_it_was_taken() -> None:
    """Two counts of different moments are equal; another number, a missing time, and one in another unit or as text are
    not."""
    count = {"unread": 0, "counted_at": 1_798_860_810_595_099}
    shown = plain(count, {})
    assert plain({**count, "counted_at": 1_798_860_804_507_645}, {}) == shown
    seconds, nanoseconds, written = 1_798_860_810, 1_798_860_810_595_099_000, "2027-01-02T03:33:30.595Z"
    times = [{**count, "counted_at": other} for other in (0, seconds, seconds * 1000, nanoseconds, written)]
    others = [{**count, "unread": 1}, {"unread": 0}, *times]
    assert [other for other in others if plain(other, {}) == shown] == []


def test_the_generic_comparison_reaches_the_handlers() -> None:
    """The comparison says little where both sides are refused: the person, as the admin or as the writer, succeeds on
    every route of `BASELINE` that `REFUSALS` does not name, and on none it names. No route answers with a fault of the
    hub. A route of `CASES` succeeds in its case."""
    passed = set()
    for by in table.ROLES:
        answers = _generic(by, "person")
        assert {route: answer for route, answer in answers.items() if answer[0] >= 500 and answer[0] != 503} == {}
        passed |= {route for route, (status, _body) in answers.items() if status < 300}
    named = {route for routes in table.REFUSALS.values() for route in routes}
    refused = {route: _code(_generic("admin", "person")[route]) for route in sorted(table.BASELINE - passed - named)}
    assert refused == {}, "the person succeeds here no more: mend the request, or name the route in `REFUSALS`"
    assert sorted(named & passed) == [], "the person succeeds here now: take the route out of `REFUSALS`"


@pytest.mark.parametrize("by", table.ROLES)
def test_nobody_else_passes_a_writing_route_for_the_person(by: Role) -> None:
    """The same requests by a revoked agent of the person, by another user's agent and by the agent of an ordinary
    session of the person."""
    with staged(by, "person", others=True) as stage:
        others, known = stage.client.others, _known(stage)
        assert others is not None
        revoked = _sent(stage, others.revoked, known)
        session = _sent(stage, others.session, known)
        another = _sent(stage, others.another, known)
    assert {route: _code(answer) for route, answer in revoked.items() if _code(answer) != (401, "key_revoked")} == {}
    limited = {route: session[route] for route in table.NOT_FOR_SESSIONS}
    assert {route: answer for route, answer in limited.items() if answer[0] < 400} == {}
    assert {route: _code(session[route]) for route in GATED if _code(session[route]) != (403, "forbidden")} == {}
    passed = {route: answer for route, answer in another.items() if answer[0] < 400}
    assert {route: answer for route, answer in passed.items() if route not in table.OWN_ACCOUNT} == {}


# --- the parity cases -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Played:
    """What one side got and left: its answers, the rows of the hub, and the step that could not go on."""

    answers: list[tuple[str, int, Any]]
    state: Mapping[str, list[str]]
    broken: Exception | None


@lru_cache(maxsize=2)
def _played(name: str, side: Side) -> Played:
    case = cases.CASES[name]
    broken: Exception | None = None
    with staged(case.by, side) as stage:
        try:
            case.play(stage)
        except Exception as error:  # a step that needed the answer of a refused one: the answers say which
            broken = error
        return Played(stage.answers(), stage.state(case.own), broken)


def _without_challenges(played: Played, routes: frozenset[str]) -> Played:
    """`played` with the status alone of the answers of `routes` (`route_parity_cases.case`, `challenge`): the fresh
    challenge of each side is its own."""
    answers = [(route, status, None if route in routes else body) for route, status, body in played.answers]
    return replace(played, answers=answers)


def _params() -> list[Any]:
    found = []
    for name in sorted(cases.CASES):
        for agent in table.AGENTS:
            if cases.CASES[name].like == agent:
                continue
            rows = table.kept_case(name, agent)
            reason = "; ".join(row.reason for row in rows)
            marks = [pytest.mark.xfail(strict=True, raises=Unequal, reason=reason)] if rows else []
            found.append(pytest.param(name, agent, marks=marks, id=f"{name}-{agent}"))
    return found


def test_every_case_of_the_table_is_played() -> None:
    assert set(cases.CASES) == set(table.CASES)


def test_the_steps_of_production_are_played_as_open_steps() -> None:
    """The cases of `route_parity_production.py` (ADR-5312) are cases of the table, and none is a kept step."""
    module = {name for name, case in cases.CASES.items() if case.play.__module__ == production_cases.__name__}
    assert module == {"approval_passkey", "deploy_sign", "deploy_target", "release_approve"}
    assert not module & {row.case for row in table.KEPT}


def test_the_expected_failures_are_the_list_of_kept_steps() -> None:
    """A case is marked exactly when `KEPT` names it for that agent, and a case of `route_parity_kept.py` whose step is
    open moves to the other cases."""
    marked = {tuple(param.values) for param in _params() if param.marks}
    assert marked == {(row.case, agent) for row in table.KEPT for agent in row.agents}
    module = {name for name, case in cases.CASES.items() if case.play.__module__ == kept_cases.__name__}
    assert sorted(module - {row.case for row in table.KEPT}) == []


@pytest.mark.parametrize(("name", "agent"), _params())
def test_the_agent_does_what_its_person_does_with_the_same_outcome(name: str, agent: Agent) -> None:
    """The same steps by the person and by the person's agent: every answer and everything the hub keeps is equal,
    apart from who is named as the author. The person's steps all succeed and are the routes the table names.

    A kept case is the expected failure `Unequal` only for exactly the refusals its rows state (`Kept.differences`).
    Every other outcome of it is a plain failure: another refusal, a missing one, or a run that stops elsewhere."""
    case = cases.CASES[name]
    person = _played(name, case.like)
    if person.broken is not None:
        raise person.broken
    assert [answer for answer in person.answers if answer[1] >= 300] == []
    assert {route for route, _status, _body in person.answers} == set(table.CASES[name])
    own = _played(name, agent)
    person, own = _without_challenges(person, case.challenge), _without_challenges(own, case.challenge)
    pairs = [
        {"person": left, "agent": right}
        for left, right in zip(person.answers, own.answers, strict=False)
        if left != right
    ]
    told = (
        f"{len(person.answers)} answers for the person, {len(own.answers)} for the agent; different: {pairs};"
        f" stopped by: {own.broken!r}"
    )
    rows = table.kept_case(name, agent)
    if rows:
        refused = [(pair["agent"][0], *_code(pair["agent"][1:])) for pair in pairs]
        stated = [difference for row in rows for difference in row.differences]
        assert refused == stated, f"a step that is open leaves `KEPT`, one refused otherwise states it there; {told}"
        assert len(own.answers) == len(person.answers) or own.broken is not None, told
        raise Unequal(told)
    assert own.answers == person.answers, told
    if own.broken is not None:
        raise own.broken
    different = [line for line in compare_state(person.state, own.state) if line.partition(":")[0] not in case.apart]
    assert different == [], "the hub keeps something else after the agent:\n" + "\n".join(different)


@pytest.mark.parametrize("name", sorted(cases.CASES))
def test_nobody_else_takes_the_steps_of_the_person(name: str) -> None:
    """Each request of the steps, with everything it needs prepared, is sent first by a revoked agent of the person, by
    another user's agent and, where the case says so, by the agent of an ordinary session: none passes, and the steps
    still succeed afterwards."""
    case = cases.CASES[name]
    with staged(case.by, case.like, others=True) as stage:
        others = stage.client.others
        assert others is not None
        others.session_refused = case.session_refused
        case.play(stage)
        assert others.passed == []
        assert [answer for answer in stage.answers() if answer[1] >= 300] == []


# --- the recovery, which nobody is signed in for ----------------------------------------------------------------------


@pytest.mark.xfail(strict=True, raises=Unequal, reason=table.RECOVERY.reason)
def test_the_recovery_code_brings_back_an_agent_as_it_brings_back_the_person() -> None:
    """The recovery code of an account with a passkey opens the account to a new passkey of the person; it has to open
    it to a new agent of the person as well. The proof of another person's identity opens it to nobody."""
    with fresh_hub() as (_database, hub):
        browser = FakeBrowser(hub)
        person, stranger = browser.register(seed_invite(hub)), browser.register(seed_invite(hub))

        def finish(signer: Identity, *, as_agent: bool) -> tuple[int, Any]:
            started = accounts_suite.begin(hub, person.recovery_code)
            if as_agent:
                agent = accounts_suite.moved_agent(hub, person.user_id)
                body = accounts_suite.recover_body(started, person.identity, agent, id_signer=signer)
            else:
                challenge = b64url_decode(started["challenge"]) or b""
                proof = sign_proof(signer.sig, person.user_id, challenge)
                body = {"user_id": person.user_id, "challenge": started["challenge"], "proof": proof}
            answer = hub.anon.post("/v1/recovery/finish", json=body)
            return _code((answer.status_code, answer.json()))

        for as_agent in (False, True):
            assert finish(stranger.identity, as_agent=as_agent)[0] in (401, 403)
        assert finish(person.identity, as_agent=False)[0] == 200
        own = finish(person.identity, as_agent=True)
        if own[0] != 200:
            assert own == table.RECOVERY.refused
            raise Unequal(f"the person's recovery is answered with 200, the one to a new agent with {own}")


# --- reads that depend on whose agent asks ----------------------------------------------------------------------------


@pytest.mark.parametrize("agent", table.AGENTS)
def test_the_agent_reads_what_its_person_reads(agent: Agent) -> None:
    """The person's place in the community, and whether a session can be made an orchestrator."""
    with staged("writer", agent, others=True) as stage:
        others = stage.client.others
        assert others is not None
        founder, member = Member(stage.hub, stage.scene.stranger), Member(stage.hub, stage.person)
        founder.join()
        assert founder.create_epoch().status_code == 200
        member.join()
        assert founder.post().status_code == 200
        session = f"/v1/sessions/{stage.session}/orchestrator"
        for path in ("/v1/community", "/v1/community/messages", session):
            person, own = stage.person.browser.get(path), stage.actor.browser.get(path)
            assert (person.status_code, own.status_code) == (200, 200), (path, person.text, own.text)
            assert own.json() == person.json(), path
            assert others.revoked.get(path).status_code == 401, path
        assert others.another.get(session).status_code == 404
        assert others.session.get(session).status_code == 403
