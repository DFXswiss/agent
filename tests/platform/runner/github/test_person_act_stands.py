"""`github.person_act` directly before its write (ADR-4749, C1): the central executor learns once more whether the
permission stands - from its own logs, read anew for this act, when an agent signed the request, and from the hub for
every request - and writes only then. What it could not learn writes nothing and is `act_unclear`; an access named as
gone writes nothing and is `act_no_access`; only a refusal of the hub is `act_invalid` (`403`, `404`, `key_revoked`).

Without a database: `_acted` with the hub, the logs, the person's record and GitHub replaced."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.github import account_check, ops, person_act
from agent_runner.sync.http import HubRefusal, HubTransportError

Json = dict[str, Any]
ACT: Json = {**dict.fromkeys(person_act.FIELDS), "act": "close", "repo": "dfxswiss/services"}
ACT |= {"number": 7, "base": "develop", "head_sha": "a" * 40}
BODY: Json = {**ACT, "node_id": None, "approval": None}
WRITE: Json = {"state": "write", "reason": None, "act": ACT, "node_id": None}
RECORD = "record-signature"
FIRST: Json = {"account_id": 101, "record_sig": RECORD}
AGAIN: Json = {**FIRST, "permitted": True}
Answer = Json | Exception | Callable[[], Json]


def ended(reason: str) -> Json:
    return {"state": "ended", "reason": reason, "act": None, "node_id": None}


class Hub:
    """The hub's answers to the executor's questions, in order; what it was asked."""

    def __init__(self, *answers: Answer) -> None:
        self.answers, self.asked = list(answers), list[Json]()

    async def request(self, method: str, path: str, sent: Json) -> Json:
        assert (method, path) == ("POST", "/v1/device/requests/r1/person-act")
        self.asked.append(sent)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer


class Logs:
    """This device's own logs: whether they name the agent `full`, and whether a refresh runs through. What changed
    at the hub (`revoke`) is in them only after a refresh that ran through."""

    def __init__(self, hub: Hub, *, complete: bool = True) -> None:
        self.sync = SimpleNamespace(client=hub)
        self.complete, self.refresh_complete, self.refreshes = complete, True, 0
        self.full, self.revoked, self.lines = True, False, list[str]()

    async def refresh(self) -> None:
        self.refreshes += 1
        self.refresh_complete = self.complete
        if self.complete and self.revoked:
            self.full = False

    def revoke(self) -> Json:
        """The hub gives its permission, and the agent is revoked right after it."""
        self.revoked = True
        return WRITE

    def line(self, text: str) -> None:
        self.lines.append(text)


class GitHub:
    account, login = 101, "octo-user"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []

    async def request(self, method: str, path: str, body: Any = None) -> None:
        self.calls.append((method, path, body))


CLOSED = [("PATCH", "/repos/dfxswiss/services/pulls/7", {"state": "closed"})]


def acted(
    patch: pytest.MonkeyPatch, hub: Hub, *, person: bool = False, complete: bool = True, revoked: bool = False
) -> tuple[str, GitHub, Logs]:
    """The outcome of the act, what was written on GitHub, and the logs. With `revoked` the agent is revoked after the
    hub's first answer."""
    github, logs = GitHub(), Logs(hub, complete=complete)
    if revoked:
        hub.answers[0] = logs.revoke

    @asynccontextmanager
    async def opened(_context: Any, _user: Any) -> AsyncIterator[tuple[str, Json]]:
        yield RECORD, {}

    @asynccontextmanager
    async def client(_context: Any, _body: Any, _user: Any) -> AsyncIterator[GitHub]:
        yield github

    patch.setattr(acting, "opened_for_approval", opened)
    patch.setattr(ops, "client_of", client)
    patch.setattr(person_act, "_full", lambda _flow: logs.full)
    flow = SimpleNamespace(person=person, body=dict(BODY), id="r1", context=None, user="alice", service=logs)
    try:
        asyncio.run(person_act._acted(flow))  # type: ignore[arg-type]
    except person_act.Ended as end:
        return end.outcome, github, logs
    return person_act.DONE, github, logs


def test_the_act_is_written_once_after_both_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the hub was asked once, and the logs were not read anew for the act."""
    hub = Hub(WRITE, WRITE)
    outcome, github, logs = acted(monkeypatch, hub)
    assert (outcome, github.calls) == (person_act.DONE, CLOSED)
    assert (hub.asked, logs.refreshes) == ([FIRST, AGAIN], 1)


def test_the_hub_is_asked_once_more_for_the_persons_own_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub alone knows whose agent gave an act the person's identity signed; the logs name no key for it."""
    hub = Hub(WRITE, WRITE)
    outcome, github, logs = acted(monkeypatch, hub, person=True)
    assert (outcome, github.calls) == (person_act.DONE, CLOSED)
    assert (hub.asked, logs.refreshes) == ([FIRST, AGAIN], 0)


def test_an_agent_revoked_after_the_permission_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The logs read anew name the revocation. Red before: the act was written."""
    hub = Hub(WRITE, WRITE)
    outcome, github, logs = acted(monkeypatch, hub, revoked=True)
    assert (outcome, github.calls) == (person_act.NO_ACCESS, [])
    assert (hub.asked, logs.refreshes) == ([FIRST], 1)


def test_an_access_the_hub_names_as_gone_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The logs do not name it yet, the hub does. Red before: the act was written."""
    hub = Hub(WRITE, ended("rights_lost"))
    outcome, github, _logs = acted(monkeypatch, hub)
    assert (outcome, github.calls, hub.asked) == (person_act.NO_ACCESS, [], [FIRST, AGAIN])


def test_logs_that_were_not_read_anew_write_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """They say nothing about the agent, so no loss of a right either. Red before: the act was written."""
    hub = Hub(WRITE, WRITE)
    outcome, github, logs = acted(monkeypatch, hub, complete=False)
    assert (outcome, github.calls) == (person_act.UNCLEAR, [])
    assert (hub.asked, logs.refreshes) == ([FIRST], 1)


NO_ANSWER = [
    pytest.param(HubRefusal(429, "rate_limited"), id="429"),
    pytest.param(HubRefusal(503, "unavailable"), id="503"),
    pytest.param(HubRefusal(500, "internal"), id="500"),
    pytest.param(HubRefusal(400, "request_invalid"), id="a body the hub does not read"),
    pytest.param(HubRefusal(401, "time_skew"), id="a clock that is off"),
    pytest.param(HubTransportError("hub_unreachable"), id="no connection"),
    pytest.param(TimeoutError(), id="a timeout"),
]


@pytest.mark.parametrize("failure", NO_ANSWER)
@pytest.mark.parametrize("question", [0, 1], ids=["the permission", "whether it stands"])
def test_a_hub_that_could_not_answer_refused_nothing(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, question: int
) -> None:
    """What says nothing about a right is no refusal. Red before: each status of the hub was `act_invalid`, and the
    second question was not asked at all."""
    answers: list[Answer] = [WRITE, WRITE]
    answers[question] = failure
    hub = Hub(*answers)
    outcome, github, _logs = acted(monkeypatch, hub)
    assert (outcome, github.calls, len(hub.asked)) == (person_act.UNCLEAR, [], question + 1)


REFUSALS = [HubRefusal(403, "forbidden"), HubRefusal(404, "not_found"), HubRefusal(401, "key_revoked")]


@pytest.mark.parametrize("refusal", REFUSALS, ids=["403", "404", "key_revoked"])
@pytest.mark.parametrize("question", [0, 1], ids=["the permission", "whether it stands"])
def test_a_refusal_of_the_hub_is_one(monkeypatch: pytest.MonkeyPatch, refusal: HubRefusal, question: int) -> None:
    """The hub serves the request no more. Red before at the last question: the act was written."""
    answers: list[Answer] = [WRITE, WRITE]
    answers[question] = refusal
    hub = Hub(*answers)
    outcome, github, _logs = acted(monkeypatch, hub)
    assert (outcome, github.calls, len(hub.asked)) == (person_act.INVALID, [], question + 1)


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (ended("written"), person_act.UNCLEAR),
        (ended("not_permitted"), person_act.STALE),
        ({**WRITE, "act": {**ACT, "number": 8}}, person_act.INVALID),
    ],
)
def test_any_other_answer_to_the_last_question_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, answer: Json, outcome: str
) -> None:
    found, github, _logs = acted(monkeypatch, Hub(WRITE, answer))
    assert (found, github.calls) == (outcome, [])


@pytest.mark.parametrize(
    ("refusal", "outcome"),
    [
        (HubRefusal(503, "unavailable"), person_act.UNCLEAR),
        (HubRefusal(429, "rate_limited"), person_act.UNCLEAR),
        (HubRefusal(400, "request_invalid"), person_act.UNCLEAR),
        (HubRefusal(409, "conflict"), person_act.STALE),
        (HubRefusal(403, "forbidden"), person_act.INVALID),
    ],
)
def test_the_account_the_hub_could_not_take_is_no_refusal(
    monkeypatch: pytest.MonkeyPatch, refusal: HubRefusal, outcome: str
) -> None:
    """Red before: every status but `409` at the hand-in of the account GitHub named was `act_invalid`."""

    async def named(_github: Any) -> int:
        return 101

    async def hand_in(_flow: Any, _account: int, _record: str) -> None:
        raise refusal

    monkeypatch.setattr(account_check, "named", named)
    monkeypatch.setattr(account_check, "hand_in", hand_in)
    hub = Hub(ended(person_act.UNCONFIRMED))
    found, github, _logs = acted(monkeypatch, hub)
    assert (found, github.calls, hub.asked) == (outcome, [], [FIRST])
