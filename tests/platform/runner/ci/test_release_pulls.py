"""The release pull requests the CI controller opens itself (spec 16 section 18.2, stage R4): the controller with the
app's real calls (`AppGitHub`) against the GitHub double (`agent_doubles.ci.github`) - no GitHub Actions, no person's
account."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci.area import Area
from agent_runner.ci.attribution import RELEASE_BASIS
from agent_runner.ci.controller import (
    RELEASE_WAIT_MAX_S,
    RELEASE_WAIT_S,
    Controller,
    release_body,
    release_title,
)
from agent_runner.ci.github import AppGitHub, GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.repos import parse
from agent_runner.github import ready_shapes
from agent_runner.github.client import ReadyRefused

from .kit import FIXED, FIXED_TASK, REPO, config_data

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
NOW = 1_800_000_000.0
WRITE = {"pull_requests": "write", "contents": "read", "statuses": "write"}
ONE, TWO, THREE = "1" * 40, "2" * 40, "3" * 40
PULLS = f"/repos/{REPO}/pulls"
FLOW = (("develop", "staging"), ("staging", "main"))


class Link:
    """The runner's CI area: no session created any pull request here."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.refusals: list[Exception] = []
        """What the next calls of the op `release` end with."""

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        self.calls.append((op, body))
        if op == "release" and self.refusals:
            raise self.refusals.pop(0)
        return {"owner": None} if op == "pull" else {}


class Setup:
    def __init__(self, tmp_path: Path, rules: tuple[tuple[str, str], ...] = FLOW, **permissions: str) -> None:
        self.double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
        self.double.installations[11] = Installation({REPO}, permissions or dict(WRITE))
        self.double.pulls[REPO] = []
        self.double.branches = {(REPO, "develop"): [ONE, TWO, THREE], (REPO, "staging"): [ONE], (REPO, "main"): [ONE]}
        spool = tmp_path / "spool"
        spool.mkdir(parents=True, exist_ok=True)
        data = config_data(spool=str(spool))
        data["repositories"][0]["releases"] = [{"head": head, "base": base} for head, base in rules]
        self.config = parse(data)
        self.logs: list[str] = []
        self.link = Link()
        self.now = 100.0
        self.control = self.controller()

    def controller(self) -> Controller:
        """A controller as after a start: it knows nothing yet, only GitHub does."""

        def handler(request: httpx.Request) -> httpx.Response:
            status, headers, body = self.double.handle(
                request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
            )
            return httpx.Response(status, headers=headers, content=body)

        async def sleep(_seconds: float) -> None:
            return None

        app = AppGitHub(self.config, lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: NOW, sleep=sleep)
        return Controller(self.config, self.link, app, self.logs.append, clock=lambda: self.now, wall=lambda: NOW)

    def poll(self, control: Controller | None = None) -> None:
        asyncio.run((control or self.control).poll())

    def opened(self) -> list[dict[str, Any]]:
        return [item for item in self.double.pulls[REPO] if item.get("user", {}).get("type") == "Bot"]

    def posts(self) -> int:
        return self.double.journal.count(("POST", PULLS))

    def registered(self) -> list[dict[str, Any]]:
        """What the controller asked the runner to register at the hub."""
        return [body for op, body in self.link.calls if op == "release"]

    def compares(self) -> list[str]:
        return [path for method, path in self.double.journal if method == "GET" and "/compare/" in path]


def _item(number: int, head: str, base: str, *, owner: str = "example-org", repo_id: int = 501) -> dict[str, Any]:
    """An open pull request a person opened: from the repository itself (`repo_id` 501) or from a fork."""
    return {
        "number": number,
        "state": "open",
        "draft": False,
        "user": {"login": "a-person", "id": 4711, "type": "User"},
        "head": {"sha": THREE, "ref": head, "label": f"{owner}:{head}", "repo": {"id": repo_id}},
        "base": {"ref": base, "label": f"example-org:{base}", "repo": {"id": 501}},
    }


def test_the_release_pull_request_is_opened_when_the_head_is_ahead_and_none_is_open(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.poll()
    [opened] = setup.opened()
    assert opened["number"] == 100
    assert (opened["head"]["ref"], opened["base"]["ref"]) == ("develop", "staging")
    assert opened["head"]["label"] == "example-org:develop"  # the repository's own branch, never a fork
    assert opened["title"] == "Release: develop -> staging" == release_title("develop", "staging")
    assert opened["body"] == release_body("develop", "staging", 2)
    assert "**Commits:** 2 new commit(s)" in opened["body"]
    assert "- [ ] Approve and merge when ready for staging" in opened["body"]
    assert setup.compares() == [f"{PULLS[:-6]}/compare/staging...develop", f"{PULLS[:-6]}/compare/main...staging"]
    assert f"ci.release_opened number=100 commits=2 task_id={FIXED_TASK}" in setup.logs
    assert setup.control.metrics.releases == {"opened": 1}
    assert not any(REPO in line or "develop" in line for line in setup.logs)  # IDs and codes only
    # the next poll serves the new pull request by its release rule, under the fixed task
    setup.poll()
    head = setup.control.heads[(REPO, 100)]
    assert head.attribution is not None
    assert (head.attribution.owner, head.attribution.basis) == (FIXED, RELEASE_BASIS)
    assert head.reviewed  # never held for a Review 1 comment
    assert setup.posts() == 1
    # one read of the hub's starts per poll (step 2b) and the registration: no session is looked for (`pull`)
    assert [op for op, _body in setup.link.calls] == ["starts", "starts", "release"]


REGISTERED = {"owner": FIXED.body(), "repo": REPO, "number": 100, "sha": THREE}


def test_what_the_controller_opened_is_registered_once_for_the_fixed_task(tmp_path: Path) -> None:
    """At once where GitHub answers its head, else from the next list; one a person opened never."""
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.pull_details[(REPO, 100)] = {"number": 100, "head": {"sha": THREE}}
    setup.poll()
    assert setup.registered() == [REGISTERED]
    assert "ci.release_registered number=100" in setup.logs
    setup.poll()
    assert setup.registered() == [REGISTERED]
    other = Setup(tmp_path / "other", rules=(("develop", "staging"),))
    other.double.pulls[REPO] = [_item(41, "develop", "staging")]
    other.poll()
    assert other.registered() == []


@pytest.mark.parametrize("refusal", [LinkDown("away"), LinkRefused("hub_unavailable"), LinkRefused("unknown_op")])
def test_a_registration_that_fails_is_repeated_also_after_a_restart(tmp_path: Path, refusal: Exception) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.pull_details[(REPO, 100)] = {"number": 100, "head": {"sha": THREE}}
    setup.link.refusals = [refusal, refusal]
    setup.poll()
    setup.now += RELEASE_WAIT_S
    setup.poll()
    assert setup.registered() == [REGISTERED] * 2
    again = setup.controller()  # only the ledger says that the pull request is one of this controller
    setup.poll(again)
    setup.poll(again)
    assert setup.registered() == [REGISTERED] * 3
    assert again.opened == {}


def test_a_registration_the_hub_does_not_take_is_asked_less_and_less(tmp_path: Path) -> None:
    """As while the hub's switch `pull_records_all_repositories` is off: not on every poll and no line for each."""
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.pull_details[(REPO, 100)] = {"number": 100, "head": {"sha": THREE}}
    setup.link.refusals = [LinkRefused("hub_unavailable") for _ask in range(7)]
    asked = []
    for second in range(0, 160, 5):
        setup.now = 100.0 + second
        before = len(setup.registered())
        setup.poll()
        asked += [second] if len(setup.registered()) > before else []
    assert asked == [0, 5, 15, 35, 75, 155]
    assert sum(line.startswith("ci.release_unregistered") for line in setup.logs) == len(asked)
    [(key, _kept)] = setup.control.release_waits.items()
    setup.control.release_waits[key] = (40, setup.now)
    setup.poll()
    assert setup.control.release_waits[key] == (41, setup.now + RELEASE_WAIT_MAX_S)
    setup.now += RELEASE_WAIT_MAX_S
    setup.poll()
    assert (setup.control.opened, setup.control.release_waits) == ({}, {})


def test_an_opening_whose_answer_was_lost_is_registered(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.faults["open"] = [(502, {"message": "down"})]
    setup.poll()
    assert (setup.registered(), setup.control.opened) == ([], {(REPO, "develop", "staging"): 0})
    setup.double.pulls[REPO] = [_item(41, "develop", "staging")]  # GitHub had opened it
    setup.poll()
    assert setup.registered() == [{**REGISTERED, "number": 41}]
    # one the controller opened and never registered is not taken for the next one of the same branches
    setup.control.opened = {(REPO, "develop", "staging"): 40}
    setup.poll()
    assert (len(setup.registered()), setup.control.opened) == (1, {})


def test_a_ledger_entry_that_does_not_fit_is_left_out(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    fits = [REPO, "develop", "staging", 7]
    setup.control._load_opened([fits, "x", [REPO, "develop", "staging"], [REPO, "develop", "main", 7], [*fits[:3], -1]])
    assert setup.control.opened == {(REPO, "develop", "staging"): 7}
    setup.control._load_opened({"x": 1})
    assert setup.control.opened == {(REPO, "develop", "staging"): 7}


def _area(releases: Any) -> Area:
    return Area(workvms=None, enqueue_audit=None, log=[].append, releases=releases)  # type: ignore[arg-type]


def test_the_area_hands_the_release_to_the_hub() -> None:
    asked: list[Any] = []
    answers: list[str | None] = [None, "core_repos"]

    async def register(*given: Any) -> str | None:
        asked.append(given)
        return answers.pop(0)

    area = _area(register)
    assert asyncio.run(area.handle("release", REGISTERED)) == {}
    assert asked == [(FIXED, (REPO, 100), THREE)]
    with pytest.raises(LinkRefused, match="hub_unavailable"):
        asyncio.run(area.handle("release", REGISTERED))
    changes: list[dict[str, Any]] = [{"owner": None}, {"repo": "x"}, {"number": 0}, {"number": True}, {"sha": "x"}]
    for change in changes:
        with pytest.raises(LinkRefused, match="request_invalid"):
            asyncio.run(area.handle("release", {**REGISTERED, **change}))
    assert len(asked) == 2
    with pytest.raises(LinkRefused, match="unknown_op"):
        asyncio.run(_area(None).handle("release", REGISTERED))


def test_the_next_step_of_the_flow_is_opened_once_its_head_is_ahead(tmp_path: Path) -> None:
    """`staging` -> `main` follows when `staging` has commits `main` lacks; its body names production for `main`."""
    setup = Setup(tmp_path)
    setup.double.branches[(REPO, "staging")] = [ONE, TWO]
    setup.poll()
    pairs = [(item["head"]["ref"], item["base"]["ref"]) for item in setup.opened()]
    assert pairs == [("develop", "staging"), ("staging", "main")]
    assert setup.opened()[1]["body"] == release_body("staging", "main", 1)
    assert "- [ ] Approve and merge when ready for production" in setup.opened()[1]["body"]
    assert setup.control.metrics.releases == {"opened": 2}


def test_an_open_release_pull_request_a_person_opened_counts(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.pulls[REPO] = [_item(41, "develop", "staging")]
    setup.poll()
    setup.poll()
    assert setup.posts() == 0
    assert setup.compares() == []  # nothing to ask: the open one is the release pull request
    assert setup.control.heads[(REPO, 41)].attribution is not None  # served by the rule, whoever opened it


def test_a_fork_with_the_same_branch_names_or_another_pair_is_not_the_open_one(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.pulls[REPO] = [
        _item(42, "develop", "staging", owner="someone", repo_id=777),  # a fork's `develop`
        _item(43, "feature", "staging"),  # another head branch of the repository
        _item(44, "develop", "main"),  # another base branch
    ]
    setup.poll()
    [opened] = setup.opened()
    assert opened["head"]["label"] == "example-org:develop"
    assert (REPO, 42) in setup.control.refused  # the fork is no release pull request either


def test_nothing_is_opened_when_the_head_is_not_ahead(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.double.branches[(REPO, "staging")] = [ONE, TWO, THREE, "4" * 40]  # staging has all of develop and more
    setup.poll()
    assert setup.posts() == 0
    assert len(setup.compares()) == 1
    assert setup.control.metrics.releases == {}
    assert not any(line.startswith("ci.release") for line in setup.logs)


def test_nothing_is_opened_while_a_branch_of_the_pair_is_missing(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    del setup.double.branches[(REPO, "staging")]
    setup.poll()
    setup.poll()
    assert setup.posts() == 0
    assert setup.control.metrics.releases == {"branch_missing": 4}  # both rules name staging, two polls
    assert [line for line in setup.logs if line.startswith("ci.release")] == [
        "ci.release_branch_missing rule=0",
        "ci.release_branch_missing rule=1",
    ]  # once until it changes
    setup.double.branches[(REPO, "staging")] = [ONE]  # the branch is back: develop -> staging opens
    setup.poll()
    assert [item["base"]["ref"] for item in setup.opened()] == ["staging"]
    assert setup.control.missing == set()
    del setup.double.branches[(REPO, "main")]  # gone again later: logged again
    setup.poll()
    assert setup.logs[-1] == "ci.release_branch_missing rule=1"


def test_repeated_polls_a_restart_and_a_stale_list_open_no_duplicate(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=(("develop", "staging"),))
    setup.poll()
    setup.poll()
    setup.poll(setup.controller())  # a restarted controller reads GitHub's open pull requests first
    assert setup.posts() == 1
    # another controller listed the pull requests just before this one was opened: GitHub refuses the second
    setup.double.faults["pulls"] = [(200, [])]
    late = setup.controller()
    setup.poll(late)
    assert setup.posts() == 2
    assert len(setup.opened()) == 1
    assert "ci.github_failed call=release_open error=unprocessable" in setup.logs
    assert late.metrics.github == {"release_open": 1}
    assert late.metrics.releases == {}


@pytest.mark.parametrize(
    ("permissions", "faults", "call", "kind"),
    [
        ({"pull_requests": "read", "contents": "read", "statuses": "write"}, {}, "release_open", "forbidden"),
        (WRITE, {"open": [(201, {"number": 0})]}, "release_open", "invalid_response"),
        (WRITE, {"open": [(201, ["no object"])]}, "release_open", "invalid_response"),
        (WRITE, {"open": [(502, {"message": "down"})]}, "release_open", "server_error"),
        (WRITE, {"compare": [(500, {"message": "boom"})]}, "release_compare", "server_error"),
        (WRITE, {"compare": [(200, {"ahead_by": True})]}, "release_compare", "invalid_response"),
        (WRITE, {"compare": [(200, {"ahead_by": -1})]}, "release_compare", "invalid_response"),
        (WRITE, {"compare": [(200, ["no object"])]}, "release_compare", "invalid_response"),
        (WRITE, {"compare": [(403, {"message": "not accessible"})]}, "release_compare", "forbidden"),
    ],
)
def test_a_github_error_is_counted_and_logged_and_tried_again(
    tmp_path: Path, permissions: dict[str, str], faults: dict[str, list[tuple[int, Any]]], call: str, kind: str
) -> None:
    """A missing permission (the app still holds Pull requests: read) or any other failure at GitHub is counted and
    logged with a closed code, never swallowed; the next poll asks again."""
    setup = Setup(tmp_path, rules=(("develop", "staging"),), **permissions)
    setup.double.faults.update(faults)
    setup.poll()
    assert setup.opened() == []
    assert f"ci.github_failed call={call} error={kind}" in setup.logs
    assert setup.control.metrics.github == {call: 1}
    assert setup.control.metrics.releases == {}
    assert setup.control.metrics.polled_at == 100.0  # the open pull requests were read: the poll was complete
    setup.double.installations[11].permissions = dict(WRITE)
    setup.poll()
    assert len(setup.opened()) == 1


def test_the_app_calls_answer_what_github_answers(tmp_path: Path) -> None:
    """`AppGitHub.ahead` and `AppGitHub.open_release` themselves: a count, None for a missing branch, a number, and
    GitHub's refusals as `GitHubUnavailable`."""
    setup = Setup(tmp_path)
    app = setup.control.github
    repository = setup.config.repositories[0]
    assert asyncio.run(app.ahead(repository, "staging", "develop")) == 2
    assert asyncio.run(app.ahead(repository, "develop", "staging")) == 0
    assert asyncio.run(app.ahead(repository, "nowhere", "develop")) is None
    number = asyncio.run(app.open_release(repository, "develop", "staging", title="t", body="b"))
    assert number == 100
    # opened as GitHub opens it under its release permit (ADR-1298), and only that pair: another create is refused
    assert setup.double.pulls[REPO][-1]["draft"] is False
    with ready_shapes.release_create(ready_shapes.release_permit(repository, "develop", "staging")):
        assert ready_shapes.refusal("POST", PULLS, {"title": "t", "head": "develop", "base": "staging"}) is None
        for head, base in (("feature", "staging"), ("develop", "main"), ("other-org:develop", "staging")):
            assert ready_shapes.refusal("POST", PULLS, {"title": "t", "head": head, "base": base}), (head, base)
        # a GraphQL create is never permitted, also not under the release permit
        create = 'mutation { createPullRequest(input: {headRefName: "develop", baseRefName: "staging"}) { a } }'
        assert ready_shapes.refusal("POST", "/graphql", {"query": create}) == ready_shapes.MESSAGE
    assert ready_shapes.refusal("POST", PULLS, {"title": "t", "head": "develop", "base": "staging"})
    with pytest.raises(GitHubUnavailable, match="unprocessable"):  # GitHub keeps one open per head and base
        asyncio.run(app.open_release(repository, "develop", "staging", title="t", body="b"))
    with pytest.raises(GitHubUnavailable, match="unprocessable"):  # no commit to release
        asyncio.run(app.open_release(repository, "main", "staging", title="t", body="b"))
    with pytest.raises(GitHubUnavailable, match="unprocessable"):  # a branch that does not exist
        asyncio.run(app.open_release(repository, "nowhere", "staging", title="t", body="b"))
    with pytest.raises(GitHubUnavailable, match="unprocessable"):
        asyncio.run(app.open_release(repository, "develop", "nowhere", title="t", body="b"))
    # a pair the release rules do not name, or a head of another repository, gets no permit: nothing is sent
    sent = setup.posts()
    for head, base in (("feature", "staging"), ("develop", "main"), ("other-org:develop", "staging")):
        with pytest.raises(ValueError, match="release rule"):
            ready_shapes.release_permit(repository, head, base)
        with pytest.raises(GitHubUnavailable, match="unprocessable"):
            asyncio.run(app.open_release(repository, head, base, title="t", body="b"))
    assert setup.posts() == sent

    # a write the GitHub client refused for want of a permit is named as such in the controller's log (ADR-1298)
    async def refused(_client: Any) -> None:
        raise ReadyRefused(ready_shapes.MESSAGE)

    assert isinstance(app, AppGitHub)
    with pytest.raises(GitHubUnavailable, match="ready_not_permitted"):
        asyncio.run(app._call(repository, refused))
    # a permit that release_permit did not seal is refused
    with pytest.raises(ValueError, match=r"only from ready_shapes\.release_permit"):
        ready_shapes.release_create(ready_shapes.ReleasePermit(REPO, "develop", "staging")).__enter__()
    # the double refuses a request without title, head and base as GitHub does
    token = {"Authorization": f"Bearer {next(iter(setup.double.tokens))}"}
    for body in (b"", b"{}", b'{"title": "t", "head": "develop", "base": 1}'):
        status, _headers, answer = setup.double.handle("POST", PULLS, token, body=body)
        assert (status, b"missing_field" in answer) == (422, True)
    # and a branch that does not exist or a pair without a commit to release, as GitHub does (the controller's own calls
    # no longer reach the double with such a pair: no release permit, ADR-1298)
    for pair, refusal in (
        (b'"head": "nowhere", "base": "staging"', b'"field": "head"'),
        (b'"head": "develop", "base": "nowhere"', b'"field": "base"'),
        (b'"head": "main", "base": "staging"', b"No commits between staging and main"),
    ):
        status, _headers, answer = setup.double.handle("POST", PULLS, token, body=b'{"title": "t", ' + pair + b"}")
        assert (status, refusal in answer) == (422, True), answer
    # the double opens a draft when asked for one, as GitHub does
    status, _headers, answer = setup.double.handle(
        "POST", PULLS, token, body=b'{"title": "t", "head": "develop", "base": "main", "draft": true}'
    )
    assert (status, setup.double.pulls[REPO][-1]["draft"]) == (201, True), answer
