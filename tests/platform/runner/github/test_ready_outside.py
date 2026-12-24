"""The device's part of a Ready outside the core repositories (docs/platform/pull-request-records.md, "Ready from the
records outside the core repositories"): the facts it reads at GitHub for the hub (`ready_outside`), the hub's answer
with the writer `device` (`ready_target`), the one permit of the Ready mutation (`ready_shapes.device_permit`) and the
executor that writes it at exactly the accepted head (`pull_update.write_ready`)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.contexts import env as contexts_env
from agent_runner.contexts import involvement
from agent_runner.github import automerge, merge, pull_update, ready_outside, ready_shapes, ready_target, text_gate
from agent_runner.github.client import GitHubError, ReadyRefused
from agent_runner.operations import pipeline, register
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync.http import HubTransportError

from ..credentials.kit import Env
from .conftest import REPO, GitHub
from .test_app_pipeline import mock_client
from .test_executors import execute, fails, precheck_request, with_env
from .test_ready_rule import drafted, push, repo

UPDATE = "github.update_pull_request"
READY = {"repo": REPO, "number": 1, "draft": False}
HEAD = "a" * 40
CLEAN: dict[str, Any] = {"open": True, "checks": "success", "mergeable": True, "draft_events": [], "auto_ready": False}
"""The facts of a pull request outside the core repositories that may leave draft, as the pre-check names them."""


def device(head: str) -> dict[str, Any]:
    """The operation's `checked` after the hub accepted the Ready for this device at `head`."""
    return {ready_target.DATA: {"writer": ready_target.WRITER, "head_sha": head}}


# --- the hub's answer -------------------------------------------------------------------------------------------------


def test_the_hubs_answer_names_the_device_as_writer() -> None:
    """`parse`/`parse_device`: an accepted answer with the writer `device` and the head is accepted and names the head
    (lower case); every other shape of an accepted answer is `ValueError`; the plain acceptance and a refusal name no
    head. `kept` keeps the head for the executor, and `carried_out` returns it."""
    answer = {"accepted": True, "writer": "device", "head_sha": HEAD.upper()}
    assert ready_target.parse(answer) is True
    assert ready_target.parse_device(answer) == HEAD
    assert ready_target.parse_device({"accepted": True}) is None
    assert ready_target.parse_device({"refused": "conflict"}) is None
    assert ready_target.parse_device(None) is None
    for wrong in (
        {"accepted": True, "writer": "hub", "head_sha": HEAD},
        {"accepted": True, "writer": "device"},
        {"accepted": True, "head_sha": HEAD},
        {"accepted": True, "writer": "device", "head_sha": "abc"},
        {"accepted": False, "writer": "device", "head_sha": HEAD},
        {"accepted": True, "writer": "device", "head_sha": HEAD, "extra": 1},
    ):
        with pytest.raises(ValueError, match="decision"):
            ready_target.parse_device(wrong)
    assert ready_target.kept(None) is True
    assert ready_target.kept(HEAD) == {"writer": "device", "head_sha": HEAD}
    assert ready_target.carried_out(device(HEAD)) == HEAD
    assert ready_target.carried_out({ready_target.DATA: True}) is None
    for forged in ({ready_target.DATA: {"writer": "hub", "head_sha": HEAD}}, device("abc"), None):
        with pytest.raises(OperationFailed) as failed:
            ready_target.carried_out(forged)
        assert str(failed.value.message).startswith("ready_rule=hub_outdated: ")


def test_the_pipeline_keeps_the_head_the_device_writes() -> None:
    """`register.parse_decision` reads the writer `device` and its head (`ready_device`), and `pipeline._answered` keeps
    both for the executor; the plain acceptance keeps True and names no head."""
    update = cast(Any, SimpleNamespace(type=UPDATE))
    answer = {"accepted": True, "writer": "device", "head_sha": HEAD}
    decided = register.parse_decision({"state": "accepted", ready_target.DATA: answer})
    assert (decided.ready_target, decided.ready_device) == (True, HEAD)
    assert pipeline._answered(update, decided) == device(HEAD)
    plain = register.parse_decision({"state": "accepted", ready_target.DATA: {"accepted": True}})
    assert (plain.ready_target, plain.ready_device) == (True, None)
    assert pipeline._answered(update, plain) == {ready_target.DATA: True}


def test_the_registration_names_the_facts_beside_the_target() -> None:
    """`ready_target.registration`: the facts the pre-check read outside the core repositories go to the hub as they
    are (`outside`); a target without them names none."""
    found = {"wanted": True, "repo": REPO, "number": 1, "head_sha": HEAD}
    plain = ready_target.registration(found, workgroup_key=bytes(range(32)), epoch=3)
    named = ready_target.registration({**found, ready_target.OUTSIDE: CLEAN}, workgroup_key=bytes(range(32)), epoch=3)
    assert plain is not None
    assert ready_target.OUTSIDE not in plain
    assert named == {**plain, ready_target.OUTSIDE: CLEAN}


def test_the_pre_check_names_the_facts_beside_the_target(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`text_gate.ready_checked`: the facts `ready_outside.facts` reads go beside the target of a draft (`outside`);
    for a pull request that is no draft nothing is read and the target is `wanted` false."""
    head = drafted(github)
    asked: list[str] = []

    async def facts(context: object, client: object, name: str, pull: object) -> dict[str, Any]:
        asked.append(name)
        return CLEAN

    monkeypatch.setattr(ready_outside, "facts", facts)

    async def body(env: Env) -> None:
        found = await text_gate.ready_checked(precheck_request(env, UPDATE, READY))
        assert found[ready_target.DATA][ready_target.OUTSIDE] == CLEAN
        assert found[ready_target.DATA]["head_sha"] == head
        repo(github).pulls[1].draft = False
        other = await text_gate.ready_checked(precheck_request(env, UPDATE, READY))
        assert other == {ready_target.DATA: {"wanted": False}}

    with_env(store_dsn, github, body)
    assert len(asked) == 1


@pytest.mark.parametrize("reason", ["guard_sets_ready", "merge_blockers", "checks_not_green", "conflict"])
def test_every_refusal_outside_has_its_sentence(reason: str) -> None:
    """Each reason of the hub's refusal outside the core repositories has its own sentence, never the generic one."""
    assert reason in ready_target.REFUSED_SENTENCES
    assert ready_target.message(reason) == f"ready_rule={reason}: {ready_target.REFUSED_SENTENCES[reason]}"
    assert ready_target.UNKNOWN_SENTENCE not in ready_target.message(reason)


# --- the one permit of the Ready mutation -----------------------------------------------------------------------------


def test_the_device_permit_lets_exactly_its_node_through() -> None:
    """`device_permit` comes only from a `checked` with the device's acceptance; under `device_ready` the Ready mutation
    of exactly that node passes the allowlist and the permit, another node's does not, and outside the block the
    mutation is refused again."""
    query = {"query": pull_update.TO_READY, "variables": {"id": "PR_1"}}
    other = {"query": pull_update.TO_READY, "variables": {"id": "PR_2"}}
    assert ready_shapes.mutation_refusal("POST", "/graphql", query) == ready_shapes.MESSAGE
    with ready_shapes.device_ready(ready_shapes.device_permit(device(HEAD), "PR_1")):
        assert ready_shapes.mutation_refusal("POST", "/graphql", query) is None
        assert ready_shapes.refusal("POST", "/graphql", query) is None
        assert ready_shapes.refusal("POST", "/graphql", other) == ready_shapes.MESSAGE
        assert ready_shapes.mutation_refusal("POST", "/graphql", query, reads=True) == ready_shapes.MESSAGE
        assert ready_shapes.refusal("PATCH", "/repos/o/r/pulls/1", {"draft": False}) == ready_shapes.MESSAGE
    assert ready_shapes.mutation_refusal("POST", "/graphql", query) == ready_shapes.MESSAGE
    with pytest.raises(ValueError, match="device permit"):
        ready_shapes.device_permit({ready_target.DATA: True}, "PR_1")
    with pytest.raises(ValueError, match="device permit"):
        ready_shapes.device_permit(device(HEAD), "")
    with pytest.raises(OperationFailed):
        ready_shapes.device_permit({ready_target.DATA: {"writer": "hub", "head_sha": HEAD}}, "PR_1")
    with (
        pytest.raises(ValueError, match="device_permit"),
        ready_shapes.device_ready(ready_shapes.DevicePermit("PR_1", HEAD)),
    ):
        pass


def test_the_client_sends_the_ready_mutation_only_under_the_device_permit() -> None:
    """The client refuses `TO_READY` without the permit before anything is sent, and sends it under it."""
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["query"])
        return httpx.Response(200, json={"data": {}})

    async def main() -> None:
        async with mock_client(handle) as client:
            with pytest.raises(ReadyRefused):
                await client.graphql(pull_update.TO_READY, {"id": "PR_1"})
            assert sent == []
            with ready_shapes.device_ready(ready_shapes.device_permit(device(HEAD), "PR_1")):
                await client.graphql(pull_update.TO_READY, {"id": "PR_1"})
                with pytest.raises(ReadyRefused):
                    await client.graphql(pull_update.TO_READY, {"id": "PR_2"})

    asyncio.run(main())
    assert sent == [pull_update.TO_READY]


# --- the executor -----------------------------------------------------------------------------------------------------


def test_the_executor_writes_the_ready_at_the_accepted_head(store_dsn: str, github: GitHub) -> None:
    """With the hub's acceptance for this device at the head GitHub answers, the executor marks the draft ready with
    the Ready mutation, logs `runner.github ready` and answers `draft` false."""
    head = drafted(github)

    async def body(env: Env) -> None:
        result = await execute(env, UPDATE, READY, checked=device(head))
        assert result["draft"] is False
        assert repo(github).pulls[1].draft is False
        assert "POST /graphql" in github.paths()
        assert any(line.startswith("runner.github ready ") for line in env.context.log.getvalue().splitlines())

    with_env(store_dsn, github, body)


def test_the_executor_writes_nothing_on_another_head(store_dsn: str, github: GitHub) -> None:
    """A push after the hub's decision: step 1 reads another head than the accepted one, so nothing is written and the
    update is `rights_denied` with `ready_rule=stale_head`."""
    head = drafted(github)
    push(github, {"later.txt": "later\n"})

    async def body(env: Env) -> None:
        failed = await fails(env, UPDATE, READY, checked=device(head))
        assert failed.code == "rights_denied"
        assert str(failed.message).startswith("ready_rule=stale_head: ")
        assert repo(github).pulls[1].draft is True
        assert "POST /graphql" not in github.paths()

    with_env(store_dsn, github, body)


@pytest.mark.parametrize("revert_refused", [False, True])
def test_a_ready_written_on_another_head_goes_back_to_draft(revert_refused: bool) -> None:
    """GitHub's answer to the Ready names another head (a push between the read and the write): the pull request is put
    back to draft at once and the update is `rights_denied` with `ready_rule=stale_head`; when GitHub refuses the way
    back, the log line `ready_revert_failed` and the refusal's sentence (`REVERT_FAILED`) name it."""
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["query"]
        sent.append(query)
        if query == pull_update.TO_DRAFT and revert_refused:
            return httpx.Response(200, json={"errors": [{"type": "FORBIDDEN", "message": "no"}]})
        field = "markPullRequestReadyForReview" if query == pull_update.TO_READY else "convertPullRequestToDraft"
        return httpx.Response(200, json={"data": {field: {"pullRequest": {"isDraft": False, "headRefOid": "b" * 40}}}})

    log: list[str] = []
    ctx = SimpleNamespace(
        operation=SimpleNamespace(id="op", checked=device(HEAD)),
        context=SimpleNamespace(log=SimpleNamespace(write=log.append)),
        params=READY,
    )

    async def main() -> None:
        async with mock_client(handle) as client:
            with pytest.raises(OperationFailed) as failed:
                await pull_update.write_ready(ctx, client, {"node_id": "PR_1"}, HEAD)  # type: ignore[arg-type]
            assert str(failed.value.message).startswith("ready_rule=stale_head: ")
            assert str(failed.value.message).endswith(pull_update.REVERT_FAILED) is revert_refused

    asyncio.run(main())
    assert sent == [pull_update.TO_READY, pull_update.TO_DRAFT]
    assert any(line.startswith("runner.github ready_revert_failed ") for line in log) is revert_refused


# --- the facts the device reads at GitHub -----------------------------------------------------------------------------


class Hub:
    """A hub client that answers `GET /v1/device/core-repos` with `answer` (or raises it) and counts its reads."""

    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.reads = 0

    async def request(self, method: str, target: str, body: object | None = None) -> object:
        assert (method, target, body) == ("GET", involvement.CORE_TARGET, None)
        self.reads += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    ("answer", "wanted", "reads"),
    [
        ({"org_id": "o", "repositories": ["o/core"], "ready_outside": True}, True, 1),
        ({"org_id": "o", "repositories": ["O/Other"], "ready_outside": True}, False, 1),
        ({"org_id": "o", "repositories": ["o/core"], "all_repositories": True}, False, 1),
        (HubTransportError("hub_unreachable"), False, 2),
    ],
)
def test_the_facts_are_read_only_when_the_hub_wants_them(
    monkeypatch: pytest.MonkeyPatch, answer: object, wanted: bool, reads: int
) -> None:
    """`outside`: only when the device's one reader of the hub's core repositories (`involvement.ready_outside`) names
    `ready_outside: true` and does not list the repository; its kept answer serves the next pre-check without a read of
    the hub; without the daemon's context environment or the hub's answer the device names no facts."""
    hub = Hub(answer)
    env = SimpleNamespace(hub=hub, core_answer=None, line=lambda text: None)
    monkeypatch.setattr(contexts_env, "existing", lambda context: env)
    assert asyncio.run(ready_outside.outside(None, "o/other")) is wanted
    assert asyncio.run(ready_outside.outside(None, "o/other")) is wanted
    assert hub.reads == reads
    monkeypatch.setattr(contexts_env, "existing", lambda context: None)
    assert asyncio.run(ready_outside.outside(None, "o/other")) is False


@pytest.mark.parametrize("wanted", [True, False])
def test_the_facts_name_every_fact_only_when_the_hub_wants_them(monkeypatch: pytest.MonkeyPatch, wanted: bool) -> None:
    """`facts`: each fact from its reader and GitHub's answer of the pull request (`mergeable` null while not
    computed); None, with nothing read at GitHub, where the hub wants none."""
    read: list[str] = []

    async def outside(context: object, repo: str) -> bool:
        return wanted

    async def checks(client: object, repo: str, head: str) -> str:
        read.append(head)
        return "success"

    async def draft_events(client: object, repo: str, number: int) -> list[dict[str, Any]]:
        read.append(str(number))
        return []

    async def auto_ready(client: object, repo: str, pull: object) -> bool:
        read.append("config")
        return False

    for name, double in (
        ("outside", outside),
        ("checks", checks),
        ("draft_events", draft_events),
        ("auto_ready", auto_ready),
    ):
        monkeypatch.setattr(ready_outside, name, double)
    pull = {"number": 7, "state": "open", "mergeable": None, "head": {"sha": HEAD}}
    found = asyncio.run(ready_outside.facts(None, None, "o/other", pull))  # type: ignore[arg-type]
    if not wanted:
        assert (found, read) == (None, [])
        return
    assert found == {"open": True, "checks": "success", "mergeable": None, "draft_events": [], "auto_ready": False}
    assert read == [HEAD, "7", "config"]


@pytest.mark.parametrize(
    ("found", "state"),
    [
        ({"state": "success"}, "success"),
        ({"state": "success", "truncated": True}, "pending"),
        ({"state": "failure", "truncated": True}, "failure"),
        ({"state": "none"}, "none"),
        ({"state": "odd"}, "pending"),
    ],
)
def test_the_checks_fact(monkeypatch: pytest.MonkeyPatch, found: dict[str, Any], state: str) -> None:
    """`checks`: the state `github.get_checks` answers; a cut list never counts as `success`."""

    async def checks_of(client: object, name: str, ref: str) -> dict[str, Any]:
        assert (name, ref) == ("o/other", HEAD)
        return found

    monkeypatch.setattr(merge, "checks_of", checks_of)
    assert asyncio.run(ready_outside.checks(None, "o/other", HEAD)) == state  # type: ignore[arg-type]


def timeline_event(event: str, number: int, kind: object = "User") -> dict[str, Any]:
    return {
        "event": event,
        "actor": {"type": kind, "id": number, "login": f"user{number}"},
        "created_at": f"2026-12-0{number % 9 + 1}T10:00:00Z",
    }


class Timeline:
    """A GitHub client whose timeline is `items` (or raises them)."""

    def __init__(self, items: object) -> None:
        self.items_found = items

    async def items(self, path: str, *, max_pages: int) -> object:
        assert (path, max_pages) == ("/repos/o/other/issues/7/timeline", ready_outside.TIMELINE_PAGES_MAX)
        if isinstance(self.items_found, Exception):
            raise self.items_found
        return self.items_found


def test_the_draft_events_fact() -> None:
    """`draft_events`: the two draft events of the timeline newest first in the contract's form, every other event
    left out and an actor's unreadable field null; null when the timeline does not read or holds more than
    `EVENTS_MAX`."""
    items = [
        timeline_event("convert_to_draft", 1),
        {"event": "labeled", "actor": {"type": "User", "id": 2}},
        timeline_event("ready_for_review", 3, kind="Not a type"),
    ]
    found = asyncio.run(ready_outside.draft_events(Timeline(items), "o/other", 7))  # type: ignore[arg-type]
    assert found == [
        {
            "event": "ready_for_review",
            "actor_type": None,
            "actor_id": 3,
            "login": "user3",
            "at": "2026-12-04T10:00:00Z",
        },
        {
            "event": "convert_to_draft",
            "actor_type": "User",
            "actor_id": 1,
            "login": "user1",
            "at": "2026-12-02T10:00:00Z",
        },
    ]
    many = [timeline_event("convert_to_draft", 1)] * (ready_outside.EVENTS_MAX + 1)
    assert asyncio.run(ready_outside.draft_events(Timeline(many), "o/other", 7)) is None  # type: ignore[arg-type]
    failed = Timeline(GitHubError("unreachable"))
    assert asyncio.run(ready_outside.draft_events(failed, "o/other", 7)) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("config", "wanted"),
    [
        ({"lifecycle": {"auto_ready": True}}, True),
        ({"lifecycle": {"auto_ready": False}}, False),
        ({}, False),
        (automerge.Unread("unread"), None),
    ],
)
def test_the_auto_ready_fact(monkeypatch: pytest.MonkeyPatch, config: object, wanted: bool | None) -> None:
    """`auto_ready`: `lifecycle.auto_ready` of the trusted configuration of the default branch; null when it does not
    read or the pull request names no default branch."""

    async def trusted_config(client: object, name: str, branch: str) -> object:
        assert (name, branch) == ("o/other", "main")
        if isinstance(config, Exception):
            raise config
        return config

    monkeypatch.setattr(automerge, "trusted_config", trusted_config)
    pull = {"base": {"repo": {"default_branch": "main"}}}
    assert asyncio.run(ready_outside.auto_ready(None, "o/other", pull)) is wanted  # type: ignore[arg-type]
    assert asyncio.run(ready_outside.auto_ready(None, "o/other", {"base": {}})) is None  # type: ignore[arg-type]
