"""U-RUN-github: `github.person_act` (ADR-3726) through the real request frame: the central executor writes exactly the
act the person signed, once, through that person's own account, and nothing at all unless every check holds and the hub
names the same act. GitHub's refusal, also of a right the account does not have, is the outcome.

Red on the old state: the platform had no such request; what it refused, a person could do only on github.com.

The person's agent with full access signs such a request itself (ADR-4749). The attacks: the agent of a session, one
whose kind no log proves, one without the person's running renewal, one that brings the approval of a release."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import agent_runner
from agent_hub.personacts import outcomes
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.log import vectors as v
from agent_runner.github import person_act, ready_shapes
from agent_runner.github.client import GitHubClient, GitHubOptions, RateGate, ReadyRefused
from agent_runner.model import gateways
from agent_runner.requests.service import service_for
from agent_runner.sync.http import HubTransportError

from ..central.kit import DEVICE, central
from ..credentials.kit import ALICE, WALL, Env, github_body, kit_env, make_record, ms, seal_request
from ..reconcile.rig import HUB_URL, World
from ..requests.test_agents import agent_world
from ..settle import settle
from .test_release_review import HEAD, PULL, Passkey, release

Json = dict[str, Any]
REPO, NODE = "dfxswiss/services", "PR_node1"
EMPTY: Json = dict.fromkeys(person_act.FIELDS)
OF_PULL: Json = {"number": 7, "base": "develop", "head_sha": HEAD}
ACTS: dict[str, Json] = {
    "merge": {**OF_PULL, "method": "squash"},
    "ready": OF_PULL,
    "approve": OF_PULL,
    "close": OF_PULL,
    "reopen": OF_PULL,
    "rerun": {"run_id": 99},
    "dispatch": {"workflow": "ci.yaml", "branch": "develop"},
}
PATH = f"/repos/{REPO}/pulls/7"


def act_of(name: str, **changes: Any) -> Json:
    return {**EMPTY, "act": name, "repo": REPO, **ACTS[name], **changes}


def sealed(act: Json, approval: Any = None, node: Any = None) -> Json:
    """The body the person signed; Ready names its draft unless `node` is another one."""
    named = NODE if node is None and act["act"] == "ready" else node
    return {**act, "node_id": named, "approval": approval}


def released(**changes: Any) -> Json:
    """The merge of the release of `release()`."""
    named = {"repo": "dfxswiss/agent", "number": PULL, "base": "main", "head_sha": HEAD, "method": "merge"}
    return act_of("merge", **{**named, **changes})


def approval_of(text: str) -> Json:
    passkey = Passkey()
    return {"text": text, "signature": passkey.sign(text), "key": b64u_encode(passkey.point)}


def write(act: Json, node: str | None = None) -> Json:
    return {"state": "write", "reason": None, "act": act, "node_id": node}


def ended(reason: str) -> Json:
    return {"state": "ended", "reason": reason, "act": None, "node_id": None}


def marked(repo: str = "DFXswiss/services", number: int = 7, base: str = "develop") -> httpx.Response:
    """GitHub marked this pull request ready."""
    found = {"isDraft": False, "number": number, "baseRefName": base, "repository": {"nameWithOwner": repo}}
    return httpx.Response(200, json={"data": {"markPullRequestReadyForReview": {"pullRequest": found}}})


class GitHub:
    """api.github.com for one request: every call in order, answered as GitHub does or by `answers`."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.answers = list(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if request.url.path == "/graphql":
            return marked()
        if request.url.path.endswith("/merge"):
            return httpx.Response(200, json={"merged": True, "sha": "c" * 40})
        return httpx.Response(204 if request.url.path.endswith("/dispatches") else 201, json={})


@pytest.fixture
def patched() -> Iterator[pytest.MonkeyPatch]:
    with pytest.MonkeyPatch.context() as found:
        yield found


def run(
    dsn: str,
    github: GitHub,
    body: Json,
    answer: Json | Callable[[], tuple[int, Json]],
    *,
    record: Json | None = None,
    envelope: Json | None = None,
    desired: Callable[[Env], Json | None] = lambda env: central(env, DEVICE),
    asked: list[Any] | None = None,
    world: World | None = None,
    **request: Any,
) -> tuple[Json, str | None]:
    """Process one request on a central executor; its answer and the plain outcome it posted beside it."""
    found: list[tuple[Json, str | None]] = []

    async def main() -> None:
        async with kit_env(dsn, world or agent_world(), github_url="https://github.mock") as env:
            sessions = SimpleNamespace(env=SimpleNamespace(desired=desired(env)))
            patch.setattr(gateways, "running_service", lambda _context: sessions)
            env.context.config.hub_url = HUB_URL
            env.context.github_options = GitHubOptions(wall=lambda: WALL, transport=httpx.MockTransport(github))
            await env.add_ck()
            if record != {}:
                sealed_record = make_record(record or github_body()) if envelope is None else envelope
                env.hub.records[(ALICE, "github")] = sealed_record
            env.hub.judge = answer if callable(answer) else lambda: (200, answer)
            service = service_for(env.context)
            assert service is not None
            service.sync.wall = lambda: WALL
            posted: list[str | None] = []
            response, ask = env.hub.response, env.hub.asked

            def responds(request_id: str, sent: Any) -> Any:
                posted.append(sent.get("outcome"))
                return response(request_id, sent)

            def asks(kind: str, request_id: str, sent: Any) -> Any:
                if asked is not None:
                    asked.append(sent)
                return ask(kind, request_id, sent)

            env.hub.response = responds  # type: ignore[method-assign, assignment]
            env.hub.asked = asks  # type: ignore[method-assign, assignment]
            request_id = env.hub.add_request(seal_request(person_act.KIND, body, **request))
            await service.process(request_id)
            await settle(lambda: [flow.task for flow in service.flows.values()], "the request flows")
            [sent] = env.hub.bodies(request_id, user=request.get("signer") or "alice")
            [outcome] = posted
            found.append((sent, outcome))

    with pytest.MonkeyPatch.context() as patch:
        asyncio.run(main())
    return found[0]


def ends(answer: tuple[Json, str | None], outcome: str) -> None:
    assert answer == ({"step": "done", "outcome": outcome}, outcome)


def test_the_outcomes_are_the_hubs() -> None:
    assert set(outcomes.OUTCOMES) == person_act.OUTCOMES


@pytest.mark.parametrize(
    ("name", "method", "path", "sent"),
    [
        ("merge", "PUT", f"{PATH}/merge", {"sha": HEAD, "merge_method": "squash"}),
        ("approve", "POST", f"{PATH}/reviews", {"event": "APPROVE", "commit_id": HEAD}),
        ("close", "PATCH", PATH, {"state": "closed"}),
        ("reopen", "PATCH", PATH, {"state": "open"}),
        ("rerun", "POST", f"/repos/{REPO}/actions/runs/99/rerun", None),
        ("dispatch", "POST", f"/repos/{REPO}/actions/workflows/ci.yaml/dispatches", {"ref": "develop"}),
    ],
)
def test_the_act_is_the_only_request(store_dsn: str, name: str, method: str, path: str, sent: Any) -> None:
    github, act, asked, envelope = GitHub(), act_of(name), list[Any](), make_record(github_body())
    answer = run(store_dsn, github, sealed(act), write(act), asked=asked, envelope=envelope)
    assert answer == ({"step": "done", "outcome": "done", "login": "octo-user"}, "done")
    assert github.calls == [(method, path, sent)]
    assert asked == [{"account_id": 101, "record_sig": envelope["sig"]}]


def user(account: int) -> httpx.Response:
    """GitHub names this account for the token."""
    return httpx.Response(200, json={"id": account, "login": "octo-user"})


def test_an_unproven_record_is_named_by_github_before_the_write(store_dsn: str) -> None:
    act, asked, github = act_of("merge"), list[Any](), GitHub(user(101))
    envelope = make_record(github_body())
    answers: list[Json] = [ended("account_unconfirmed"), {}, write(act)]
    answer = run(store_dsn, github, sealed(act), lambda: (200, answers.pop(0)), asked=asked, envelope=envelope)
    assert answer[1] == "done"
    assert [call[:2] for call in github.calls] == [("GET", "/user"), ("PUT", f"{PATH}/merge")]
    assert asked == [{"account_id": 101, "record_sig": envelope["sig"]}] * 3


def test_a_token_of_another_account_than_the_record_names_writes_nothing(store_dsn: str) -> None:
    """The token of the record changed and its number did not. Red before: the hub was asked with that number, and the
    act was written with the token."""
    act, asked, github = act_of("merge"), list[Any](), GitHub(user(4711))
    ends(run(store_dsn, github, sealed(act), ended("account_unconfirmed"), asked=asked), "act_not_connected")
    assert ([call[:2] for call in github.calls], len(asked)) == ([("GET", "/user")], 1)


@pytest.mark.parametrize(
    ("refusal", "outcome"),
    [
        ((409, {"error": "conflict", "detail": {"reason": "credential_changed"}}), "act_stale"),
        ((403, {"error": "forbidden"}), "act_invalid"),
    ],
    ids=["the record was replaced meanwhile", "refused"],
)
def test_an_account_the_hub_does_not_take_writes_nothing(
    store_dsn: str, refusal: tuple[int, Json], outcome: str
) -> None:
    github, answers = GitHub(user(101)), [(200, ended("account_unconfirmed")), refusal]
    ends(run(store_dsn, github, sealed(act_of("merge")), lambda: answers.pop(0)), outcome)
    assert [call[:2] for call in github.calls] == [("GET", "/user")]


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [(httpx.Response(401, json={}), "act_not_connected"), (httpx.ConnectError("lost"), "act_unclear")],
)
def test_a_record_github_names_nobody_for_writes_nothing(
    store_dsn: str, answer: httpx.Response | Exception, outcome: str
) -> None:
    github, asked = GitHub(answer), list[Any]()
    ends(run(store_dsn, github, sealed(act_of("merge")), ended("account_unconfirmed"), asked=asked), outcome)
    assert ([call[:2] for call in github.calls], len(asked)) == ([("GET", "/user")], 1)


def test_a_rerun_of_the_failed_jobs_alone(store_dsn: str) -> None:
    github, act = GitHub(), {**act_of("rerun"), "failed_only": True}
    assert run(store_dsn, github, sealed(act), write(act))[1] == "done"
    assert github.calls == [("POST", f"/repos/{REPO}/actions/runs/99/rerun-failed-jobs", None)]


def test_the_failed_jobs_alone_are_what_the_hub_judged_too(store_dsn: str) -> None:
    """The person signed the failed jobs; a hub that names the whole run gets nothing written, and so vice versa."""
    github, act = GitHub(), {**act_of("rerun"), "failed_only": True}
    ends(run(store_dsn, github, sealed(act), write(act_of("rerun"))), "act_invalid")
    ends(run(store_dsn, github, sealed(act_of("rerun")), write(act)), "act_invalid")
    assert github.calls == []


READY_CALL = ("POST", "/graphql", {"query": ready_shapes.TO_READY, "variables": {"id": NODE}})


def test_ready_names_exactly_the_pull_request(store_dsn: str) -> None:
    github, act = GitHub(), act_of("ready")
    assert run(store_dsn, github, sealed(act), write(act, NODE))[1] == "done"
    assert github.calls == [READY_CALL]


def test_a_draft_is_marked_ready_before_its_merge(store_dsn: str) -> None:
    github, act = GitHub(), act_of("merge")
    assert run(store_dsn, github, sealed(act, node=NODE), write(act, NODE))[1] == "done"
    assert github.calls == [READY_CALL, ("PUT", f"{PATH}/merge", {"sha": HEAD, "merge_method": "squash"})]


def test_a_draft_github_keeps_is_not_merged(store_dsn: str) -> None:
    refused = httpx.Response(200, json={"data": None, "errors": [{"type": "FORBIDDEN", "message": "no"}]})
    github, act = GitHub(refused), act_of("merge")
    ends(run(store_dsn, github, sealed(act, node=NODE), write(act, NODE)), "act_no_access")
    assert github.calls == [READY_CALL]


@pytest.mark.parametrize("name", ["merge", "ready", "approve", "close", "reopen"])
def test_a_draft_the_person_did_not_sign_is_never_marked_ready(store_dsn: str, name: str) -> None:
    """The hub names another node, or one beside an act that marks nothing ready."""
    github, act = GitHub(), act_of(name)
    ends(run(store_dsn, github, sealed(act), write(act, "PR_other")), "act_invalid")
    assert github.calls == []


@pytest.mark.parametrize(
    "answer",
    [
        marked("dfxswiss/other"),
        marked(number=8),
        httpx.Response(200, json={"data": {"markPullRequestReadyForReview": None}}),
        httpx.Response(200, json={"data": {"markPullRequestReadyForReview": {"pullRequest": {"number": 7}}}}),
    ],
)
def test_nothing_is_merged_when_github_marked_another_pull_request(store_dsn: str, answer: httpx.Response) -> None:
    github, act = GitHub(answer), act_of("merge")
    ends(run(store_dsn, github, sealed(act, node=NODE), write(act, NODE)), "act_unclear")
    assert github.calls == [READY_CALL]


@pytest.mark.parametrize(("name", "outcome"), [("merge", "act_stale"), ("ready", "done")])
def test_a_draft_that_goes_into_another_branch_by_now_is_not_merged(store_dsn: str, name: str, outcome: str) -> None:
    """Its head is the same, so GitHub's pin of the merge would let it through. The Ready alone was written as asked;
    red before: `act_unclear`."""
    github, act = GitHub(marked(base="main")), act_of(name)
    assert run(store_dsn, github, sealed(act, node=NODE), write(act, NODE))[1] == outcome
    assert github.calls == [READY_CALL]


def test_ready_without_the_pull_requests_node_writes_nothing(store_dsn: str) -> None:
    github, act = GitHub(), act_of("ready")
    ends(run(store_dsn, github, sealed(act), write(act)), "act_invalid")
    assert github.calls == []


def test_a_device_that_is_no_central_executor_refuses(store_dsn: str) -> None:
    github, act = GitHub(), act_of("merge")
    answer = run(store_dsn, github, sealed(act), write(act), desired=central)
    assert answer == ({"step": "failed", "code": "forbidden"}, None)
    assert github.calls == []


BY_BOT: Json = {"user": "bot", "signer": "bot"}


def proven(access: str = "full") -> World:
    """The person's own key names in the log which kind of access `bot` has (ADR-4880)."""
    return agent_world(lambda log: log.add("agent_access", "alice", subject=v.pid("bot"), access=access))


def renewal(*, at: float = WALL, signer: str = "alice", agent: str = "bot", key: str = "bot") -> dict[str, str]:
    """The person's renewal of the full access of `agent` with the signing key of `key`, signed by `signer`."""
    return agent_format.sign_fresh(
        v.identity(signer).sig,
        agent_id=v.pid(agent),
        agent_sig=v.identity(key).sig_public(),
        gen=1,
        issued_at=datetime.fromtimestamp(at, UTC),
        user_id=ALICE,
    )


@pytest.mark.parametrize("name", sorted(ACTS))
def test_the_persons_agent_with_full_access_acts_like_the_person(store_dsn: str, name: str) -> None:
    """ADR-4749, C1. Red before: every agent was `act_invalid`."""
    act, node = act_of(name), NODE if name == "ready" else None
    theirs, own, asked = GitHub(), GitHub(), list[Any]()
    person = run(store_dsn, theirs, sealed(act), write(act, node))
    body = {**sealed(act), "renewal": renewal()}
    agent = run(store_dsn, own, body, write(act, node), asked=asked, world=proven(), **BY_BOT)
    assert agent == person == ({"step": "done", "outcome": "done", "login": "octo-user"}, "done")
    assert own.calls == theirs.calls
    assert [sent["account_id"] for sent in asked] == [101]


@pytest.mark.parametrize(
    ("world", "changes"),
    [
        pytest.param(agent_world, {"renewal": renewal()}, id="no kind proven, whatever the hub says"),
        pytest.param(lambda: proven("session"), {"renewal": renewal()}, id="the agent of a session"),
        pytest.param(proven, {}, id="no renewal"),
        pytest.param(proven, {"renewal": renewal(at=WALL - 24 * 3600)}, id="a renewal that is over"),
        pytest.param(proven, {"renewal": renewal(at=WALL + 3600)}, id="a renewal from the future"),
        pytest.param(proven, {"renewal": renewal(signer="bot")}, id="a renewal the agent signed itself"),
        pytest.param(proven, {"renewal": renewal(signer="bob")}, id="a renewal of another person"),
        pytest.param(proven, {"renewal": renewal(agent="bot2")}, id="the renewal of another agent"),
        pytest.param(proven, {"renewal": renewal(key="bot2")}, id="the renewal of another key"),
        pytest.param(proven, {"renewal": {**renewal(), "fresh_until": ms(WALL + 7200)}}, id="an altered renewal"),
        pytest.param(proven, {"renewal": "text"}, id="a renewal of no form"),
        pytest.param(proven, {"renewal": renewal(), "approval": {"text": "x"}}, id="with an approval"),
    ],
)
def test_no_other_agent_of_the_person_acts(store_dsn: str, world: Callable[[], World], changes: Json) -> None:
    """The hub names the act and would let it be written: the executor's own logs and the person's renewal decide."""
    github, act, asked = GitHub(), act_of("merge"), list[Any]()
    body = {**sealed(act), **changes}
    ends(run(store_dsn, github, body, write(act), asked=asked, world=world(), **BY_BOT), "act_invalid")
    assert (github.calls, asked) == ([], [])


def test_an_agent_merges_no_release_with_the_approval_of_its_person(store_dsn: str) -> None:
    """A release keeps its own way (group B of ADR-4749)."""
    github, body = GitHub(), {**sealed(released(), approval_of(release())), "renewal": renewal()}
    ends(run(store_dsn, github, body, write(released()), world=proven(), **BY_BOT), "act_invalid")
    assert github.calls == []


def test_a_person_sends_no_renewal(store_dsn: str) -> None:
    github, act = GitHub(), act_of("merge")
    ends(run(store_dsn, github, {**sealed(act), "renewal": renewal()}, write(act)), "act_invalid")
    assert github.calls == []


def test_an_agent_without_full_access_is_refused(store_dsn: str) -> None:
    github, act, asked = GitHub(), act_of("merge"), list[Any]()
    ends(run(store_dsn, github, sealed(act), write(act), asked=asked, **BY_BOT), "act_invalid")
    assert (github.calls, asked) == ([], [])


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({**sealed(act_of("merge")), "act": "delete"}, id="another act"),
        pytest.param({**act_of("merge"), "node_id": None}, id="no approval field"),
        pytest.param({**act_of("merge"), "approval": None}, id="no node field"),
        pytest.param(sealed(act_of("merge"), node="PR node"), id="a node of no form"),
        pytest.param(sealed(act_of("merge"), node=7), id="a node that is a number"),
        pytest.param(sealed(act_of("close"), node=NODE), id="a node beside an act that marks nothing ready"),
        pytest.param({**sealed(act_of("ready")), "node_id": None}, id="ready without its node"),
        pytest.param({**sealed(act_of("merge")), "force": True}, id="a further field"),
        pytest.param({**sealed(act_of("merge")), "failed_only": True}, id="failed jobs of a merge"),
        pytest.param({**sealed(act_of("rerun")), "failed_only": False}, id="failed_only that is not true"),
        pytest.param(sealed(act_of("merge", method=None)), id="a field missing"),
        pytest.param(sealed(act_of("merge", run_id=1)), id="a field of another act"),
        pytest.param(sealed(act_of("merge", number=0)), id="no number"),
        pytest.param(sealed(act_of("merge", number=True)), id="a truth value"),
        pytest.param(sealed(act_of("merge", head_sha="HEAD")), id="no commit"),
        pytest.param(sealed(act_of("merge", repo="dfxswiss/services/../agent")), id="another path"),
        pytest.param(sealed(act_of("dispatch", workflow="../ci.yaml")), id="another workflow path"),
        pytest.param(sealed(act_of("close"), approval_of(release())), id="an approval beside another act"),
        pytest.param(sealed(act_of("merge"), approval_of(release())), id="an approval beside an ordinary merge"),
        pytest.param(sealed(released()), id="a release without its approval"),
        pytest.param(sealed(released(), "text"), id="an approval of no form"),
        pytest.param(sealed(released(), {**approval_of(release()), "key": "AAAA"}), id="an approval by no key"),
        pytest.param(sealed(released(number=PULL + 1), approval_of(release())), id="a release of another number"),
        pytest.param(sealed(released(head_sha="4" * 40), approval_of(release())), id="a release of another head"),
        pytest.param(sealed(released(method="squash"), approval_of(release())), id="a release with another method"),
    ],
)
def test_what_is_not_in_form_never_reaches_the_hub(store_dsn: str, body: Json) -> None:
    github, asked = GitHub(), list[Any]()
    ends(run(store_dsn, github, body, write(act_of("merge")), asked=asked), "act_invalid")
    assert (github.calls, asked) == ([], [])


def test_a_release_merges_exactly_the_approved_head(store_dsn: str) -> None:
    github, act = GitHub(), released()
    assert run(store_dsn, github, sealed(act, approval_of(release())), write(act))[1] == "done"
    assert github.calls == [
        ("PUT", f"/repos/dfxswiss/agent/pulls/{PULL}/merge", {"sha": HEAD, "merge_method": "merge"})
    ]


@pytest.mark.parametrize("other", [act_of("merge", number=8), act_of("merge", head_sha="4" * 40), act_of("close")])
def test_another_act_than_the_hub_judged_writes_nothing(store_dsn: str, other: Json) -> None:
    github = GitHub()
    ends(run(store_dsn, github, sealed(act_of("merge")), write(other)), "act_invalid")
    assert github.calls == []


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [
        ("conditions_changed", "act_stale"),
        ("stale_head", "act_stale"),
        ("replaced", "act_stale"),
        ("right_missing", "act_no_access"),
        ("right_unread", "act_no_access"),
        ("rights_lost", "act_no_access"),
        ("account_unknown", "act_no_access"),
        ("account_changed", "act_stale"),
        ("release_base", "act_stale"),
        ("method_not_allowed", "act_stale"),
        ("written", "act_unclear"),
    ],
)
def test_an_act_the_hub_ended_writes_nothing(store_dsn: str, reason: str, outcome: str) -> None:
    github = GitHub()
    ends(run(store_dsn, github, sealed(act_of("merge")), ended(reason)), outcome)
    assert github.calls == []


def test_the_hub_is_asked_again_while_it_reads_the_pull_request_anew(
    store_dsn: str, patched: pytest.MonkeyPatch
) -> None:
    patched.setattr(person_act, "AGAIN_S", 0.01)
    act, asked, github = act_of("merge"), list[Any](), GitHub()
    answers = [ended(person_act.AWAITED), ended(person_act.AWAITED), write(act)]
    assert run(store_dsn, github, sealed(act), lambda: (200, answers.pop(0)), asked=asked)[1] == "done"
    assert (len(asked), len(github.calls)) == (3, 1)


def test_a_read_that_does_not_come_ends_the_act_unwritten(store_dsn: str, patched: pytest.MonkeyPatch) -> None:
    patched.setattr(person_act, "AGAIN_S", 0.01)
    patched.setattr(person_act, "READ_WAIT_S", 0.03)
    github = GitHub()
    ends(run(store_dsn, github, sealed(act_of("merge")), ended(person_act.AWAITED)), "act_stale")
    assert github.calls == []


def _unreachable() -> tuple[int, Json]:
    raise HubTransportError("connection")


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [(lambda: (403, {"error": "forbidden"}), "act_invalid"), (_unreachable, "act_unclear")],
)
def test_without_the_hubs_word_nothing_is_written(
    store_dsn: str, answer: Callable[[], tuple[int, Json]], outcome: str
) -> None:
    github = GitHub()
    ends(run(store_dsn, github, sealed(act_of("merge")), answer), outcome)
    assert github.calls == []


@pytest.mark.parametrize(
    "record",
    [
        pytest.param({}, id="no record"),
        pytest.param({**github_body(), "user_id": None}, id="a record without its account"),
        pytest.param({**github_body(), "source": "operator"}, id="the operator's account"),
    ],
)
def test_without_the_persons_own_account_nothing_is_written(store_dsn: str, record: Json) -> None:
    github, act = GitHub(), act_of("merge")
    ends(run(store_dsn, github, sealed(act), write(act), record=record), "act_not_connected")
    assert github.calls == []


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        pytest.param(httpx.Response(401, json={}), "act_not_connected", id="the sign-in ended"),
        pytest.param(httpx.Response(403, json={"message": "Must have admin rights"}), "act_no_access", id="no right"),
        pytest.param(httpx.Response(404, json={}), "act_no_access", id="not visible"),
        pytest.param(httpx.Response(409, json={"message": "Head branch was modified"}), "act_stale", id="moved"),
        pytest.param(httpx.Response(405, json={"message": "1 review required"}), "act_refused", id="a rule holds it"),
        pytest.param(httpx.Response(422, json={}), "act_refused", id="refused"),
        pytest.param(httpx.Response(502), "act_unclear", id="a server error"),
        pytest.param(httpx.ConnectError("lost"), "act_unclear", id="a lost connection"),
        pytest.param(httpx.Response(200, json={"merged": False}), "act_unclear", id="an answer without a merge"),
        pytest.param(httpx.Response(200, json=[]), "act_unclear", id="an answer of no form"),
    ],
)
def test_githubs_word_is_the_outcome_and_nothing_is_repeated(
    store_dsn: str, answer: httpx.Response | Exception, outcome: str
) -> None:
    github, act = GitHub(answer), act_of("merge")
    ends(run(store_dsn, github, sealed(act), write(act)), outcome)
    assert len(github.calls) == 1


def test_a_write_that_takes_too_long_is_unclear(store_dsn: str, patched: pytest.MonkeyPatch) -> None:
    async def never(*_args: Any) -> None:
        await asyncio.sleep(60)

    patched.setattr(person_act, "WRITE_S", 0.5)
    patched.setattr(person_act, "_write", never)
    act = act_of("merge")
    ends(run(store_dsn, GitHub(), sealed(act), write(act)), "act_unclear")


def test_the_ready_permit_covers_one_request_of_one_pull_request() -> None:
    body = {"query": ready_shapes.TO_READY, "variables": {"id": NODE}}
    others = [
        ("POST", "/graphql", {**body, "variables": {"id": "PR_other"}}),
        ("POST", "/graphql", {**body, "query": ready_shapes.TO_READY + " "}),
        ("POST", "/graphql", [body]),
        ("POST", "/graphql", {**body, "operationName": "x"}),
        ("POST", "/repos/o/r/issues", body),
        ("PATCH", "/repos/o/r/pulls/7", {"draft": False}),
    ]
    assert ready_shapes.refusal("POST", "/graphql", body) == ready_shapes.MESSAGE
    with ready_shapes.person_ready(NODE):
        assert ready_shapes.refusal("POST", "/graphql", body) is None
        assert ready_shapes.mutation_refusal("POST", "/graphql", body) is None
        assert all(ready_shapes.refusal(*other) == ready_shapes.MESSAGE for other in others)
    assert ready_shapes.mutation_refusal("POST", "/graphql", body) == ready_shapes.MESSAGE


def test_only_the_act_of_a_person_marks_ready() -> None:
    """`person_ready` is taken in one place of the runner, inside the handler only the central executor carries out."""
    root = Path(inspect.getfile(agent_runner)).parent
    callers = [
        str(path.relative_to(root)) for path in root.rglob("*.py") if ".person_ready(" in path.read_text("utf-8")
    ]
    assert callers == ["github/person_act.py"]


def test_the_client_refuses_ready_outside_the_act() -> None:
    async def main() -> None:
        github = GitHub()
        async with GitHubClient(
            api_url="https://api.github.mock",
            web_url="https://github.mock",
            token="t" * 20,
            wall=lambda: WALL,
            sleep=asyncio.sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(github),
        ) as client:
            with pytest.raises(ReadyRefused):
                await client.graphql(ready_shapes.TO_READY, {"id": NODE})
        assert github.calls == []

    asyncio.run(main())
