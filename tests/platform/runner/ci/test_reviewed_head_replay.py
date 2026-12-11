"""Replay of backend#6864 (ADR-902, "No CI before Review 1"): a non-draft pull request whose base defines `format` and
`checks` light and `test` heavy. Head A gets its defect-free Review 1 comment from the pull request's author (a platform
App), its light checks run and pass; then an empty commit B (the same tree) is pushed. The runner's record knows no
Review 1 of B (`review` answers `first` False) and GitHub's comments still hold only A's Review 1 - which the A38
guard's own check still counts after an empty commit, as a first run on the current head B. No check of B may start,
over many ticks and polls, and B's statuses say that they wait for its Review 1 comment; only a Review 1 comment naming
exactly B releases `format` and `checks`.

The controller runs here against the doubles of `test_controller.py`, except that its `first_review` is the real
`AppGitHub.first_review` against the GitHub double (`agent_doubles.ci.github`), so the exact-head check of the machine
block (`github._block_ok`) is part of the replay. The guard's own check is replaced by the verdict it gives after an
empty commit (`a38_review._covering_review_heads`): a first run on the pull request's current head for a Review 1 of
that head or of its ancestor."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci import github as github_module
from agent_runner.ci.area import NOT_JOINED
from agent_runner.ci.controller import HELD, Controller
from agent_runner.ci.github import AppGitHub, Pull
from agent_runner.ci.repos import Repository

from .kit import REPO, config
from .test_controller import TASK_URL, FakeGitHub, FakeLink
from .test_github import PEM, _review

A = "3b1007a1" + "a" * 32
"""The reviewed head (backend#6864: 3b1007a1)."""
B = "0ffb3eb6" + "b" * 32
"""The empty commit pushed after it, with the same tree (backend#6864: 0ffb3eb6)."""
BACKEND = json.dumps(
    {
        "checks": [
            {"name": "format", "kind": "light", "command": "npm run format:check"},
            {"name": "checks", "kind": "light", "command": "npm run lint"},
            {"name": "test", "kind": "heavy", "command": "npm test"},
        ]
    }
).encode()
"""`.agent/ci.json` of backend's develop: `format` and `checks` light, `test` heavy."""
BOT = {"id": 4242, "login": "dfx-agent[bot]", "type": "Bot"}
"""The pull request's author, which posts its Review 1 comments as well."""
AT = "2026-12-11T16:20:00Z"
TICKS = 20
"""Ticks after the push of B without its Review 1 comment: more than one GitHub read each."""
STEP = 61.0
"""Seconds between two ticks of the replay: above `poll_seconds` (60), so every tick reads GitHub's comments again."""


class ReplayGitHub(FakeGitHub):
    """`FakeGitHub` whose `first_review` is the real `AppGitHub.first_review` over the GitHub double."""

    def __init__(self, spool: Path, app: AppGitHub) -> None:
        super().__init__(spool)
        self.app = app
        self.files = {"develop": BACKEND}
        self.open = []

    async def first_review(self, repository: Repository, number: int, sha: str) -> bool:
        self._fail("first_review")
        self.reviews.append((number, sha))
        return await self.app.first_review(repository, number, sha)


class Replay:
    """One controller with its doubles; `restart` starts a new controller on the same spool and GitHub."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: FakeLink | None = None) -> None:
        self.spool = tmp_path / "spool"
        self.spool.mkdir(parents=True, exist_ok=True)
        self.clock = [100.0]
        self.logs: list[str] = []
        self.double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
        self.double.installations[11] = Installation(
            {REPO}, {"pull_requests": "read", "contents": "read", "statuses": "write"}
        )
        self.double.pull_details[(REPO, 7)] = {"user": BOT}
        self.double.comments[(REPO, 7)] = []
        self.current = [A]
        """The pull request's head at GitHub: the guard reports it as the head of its verdict."""
        self.guarded: list[str] = []
        """The heads named by the comments that reached the guard's own check."""

        def check_comment(_api: Any, *, repo: str, number: int, body: str, poster_id: int, posted_at: str) -> Any:
            from agent_cli.a38_review import CommentCheck  # noqa: PLC0415
            from agent_runner.workvm.full_suite import declared_head  # noqa: PLC0415

            named = declared_head(body)
            self.guarded.append(str(named))
            # the guard after an empty commit: a Review 1 of the head or of its ancestor A counts as a first run on
            # the pull request's current head, without a reason
            if named in (A, B) and poster_id == BOT["id"]:
                return CommentCheck([], "first", self.current[0])
            return CommentCheck(["not a review of this pull request"], "first", self.current[0])

        monkeypatch.setattr(github_module, "check_comment", check_comment)

        def handler(request: httpx.Request) -> httpx.Response:
            status, headers, body = self.double.handle(
                request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
            )
            return httpx.Response(status, headers=headers, content=body)

        async def sleep(_seconds: float) -> None:
            return None

        app = AppGitHub(
            config(), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: 1_800_000_000.0, sleep=sleep
        )
        self.github = ReplayGitHub(self.spool, app)
        self.link = link or FakeLink()
        self.link.first = {A: False, B: False}
        self.control = self._start()

    def _start(self) -> Controller:
        settings = config(spool=str(self.spool), task_url=TASK_URL)
        return Controller(
            settings, self.link, self.github, self.logs.append, clock=lambda: self.clock[0], wall=lambda: 1_000_000.0
        )

    def restart(self) -> None:
        """A new start of the controller on the same spool: it knows only what its ledger kept."""
        assert self.control.ledger.exists()
        self.control = self._start()

    def tick(self, *, poll: bool = True) -> None:
        self.clock[0] += STEP

        async def main() -> None:
            if poll:
                await self.control.poll()
            await self.control.advance()

        asyncio.run(main())

    def push(self, sha: str) -> None:
        """A new head of the same non-draft pull request."""
        self.current[0] = sha
        self.github.open = [Pull(7, sha, "develop")]

    def review_1(self, sha: str, *, runner: bool) -> None:
        """The pull request's author posts the defect-free Review 1 comment of `sha` (`runner`: through this device,
        so the runner's record knows it as well)."""
        self.double.comments[(REPO, 7)].append({"body": _review(sha), "user": BOT, "created_at": AT})
        if runner:
            self.link.first[sha] = True

    def started(self, sha: str | None = None) -> list[str]:
        """The checks started in the runner, as `name@sha8` (or only those of `sha`, by name)."""
        found = [(body["head"]["sha"], body["check"]["name"]) for body in self.link.ops("check")]
        if sha is not None:
            return [name for head, name in found if head == sha]
        return [f"{name}@{head[:8]}" for head, name in found]

    def statuses(self, sha: str, context: str) -> list[tuple[str, str]]:
        return [
            (state, description.split("] ", 1)[-1])
            for head, found, state, description, _url in self.github.statuses
            if head == sha and found == context
        ]

    def finish_all(self) -> None:
        """The runner reports every running check as passed."""
        for check_id, result in list(self.link.results.items()):
            if result.get("state") == "running":
                self.link.finish(check_id)


def _run_a(replay: Replay, *, finish: bool = True) -> None:
    """Head A: held until its Review 1 comment, then its light checks run (and pass with `finish`)."""
    replay.push(A)
    replay.tick()
    assert replay.started() == []  # no CI before Review 1, light checks included (ADR-902)
    assert replay.statuses(A, "agent/format")[-1] == ("pending", HELD)
    replay.review_1(A, runner=True)
    replay.tick()
    assert replay.started(A) == ["format", "checks"]  # the heavy `test` only by a person's command
    if finish:
        replay.finish_all()
        replay.tick()
        assert replay.statuses(A, "agent/format")[-1][0] == "success"
        assert replay.statuses(A, "agent/checks")[-1][0] == "success"
        assert replay.statuses(A, "agent/ci")[-1][0] == "success"


def _assert_b_held(replay: Replay, ticks: int = TICKS) -> None:
    """Over `ticks` ticks with a poll each, no check of B starts and its statuses wait for its Review 1 comment."""
    reads = len([read for read in replay.github.reviews if read == (7, B)])
    held = replay.control.metrics.held
    for _ in range(ticks):
        replay.tick()
        assert replay.started(B) == []
    assert len([read for read in replay.github.reviews if read == (7, B)]) - reads >= ticks  # GitHub was read
    assert replay.link.ops("review")[-1] == {"repo": REPO, "sha": B}  # and the runner's record was asked
    assert replay.control.metrics.held - held >= 2 * ticks  # `format` and `checks` held in every tick
    for context in ("agent/format", "agent/checks", "agent/ci"):
        assert replay.statuses(B, context)[-1] == ("pending", HELD), context
        assert {state for state, _description in replay.statuses(B, context)} == {"pending"}, context
    assert replay.statuses(B, "agent/test") == []  # a heavy check gets no run without a command


def _release_b(replay: Replay, *, runner: bool) -> None:
    """The Review 1 comment of exactly B releases its light checks on the next tick."""
    replay.review_1(B, runner=runner)
    replay.tick()
    assert replay.started(B) == ["format", "checks"]
    assert replay.statuses(B, "agent/format")[-1] == ("pending", "running")


@pytest.mark.parametrize("runner", [True, False], ids=["review-1-of-b-on-this-device", "review-1-of-b-elsewhere"])
def test_an_empty_commit_after_a_reviewed_head_stays_held_until_its_own_review_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: bool
) -> None:
    """backend#6864 step by step: A reviewed, its light checks passed; the empty commit B on the same non-draft pull
    request starts nothing until a Review 1 comment names B - neither A's runner record nor A's comment at GitHub,
    which the guard alone would count for B, releases it."""
    replay = Replay(tmp_path, monkeypatch)
    _run_a(replay)
    guarded = len(replay.guarded)
    replay.push(B)
    _assert_b_held(replay)
    assert replay.guarded[guarded:] == []  # A's comment never reached the guard's check for B (`_block_ok`)
    assert all(body["sha"] == B for body in replay.link.ops("review")[-TICKS:])
    _release_b(replay, runner=runner)
    assert replay.started() == ["format@3b1007a1", "checks@3b1007a1", "format@0ffb3eb6", "checks@0ffb3eb6"]


def test_b_pushed_while_the_checks_of_a_still_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The push of B cancels A's running checks (`superseded`) and B's stay held: a check of A that ends meanwhile
    changes nothing for B."""
    replay = Replay(tmp_path, monkeypatch)
    _run_a(replay, finish=False)
    replay.push(B)
    replay.tick()
    assert sorted(body["reason"] for body in replay.link.ops("cancel")) == ["superseded", "superseded"]
    replay.finish_all()  # the runner reports A's checks as passed after all: nobody asks any more
    _assert_b_held(replay)
    assert replay.statuses(A, "agent/format")[-1] == ("error", "superseded by a newer head")
    _release_b(replay, runner=False)


@pytest.mark.parametrize("a_open", [True, False], ids=["a-running-at-restart", "a-passed-before-restart"])
def test_a_restart_between_a_and_b_keeps_b_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, a_open: bool) -> None:
    """A controller restarted between A and B knows A only from its ledger (an orphan while A's checks run): B is a new
    head for it like any other and waits for its own Review 1 comment."""
    replay = Replay(tmp_path, monkeypatch)
    _run_a(replay, finish=not a_open)
    replay.restart()
    replay.push(B)
    _assert_b_held(replay)
    cancels = sorted(body["reason"] for body in replay.link.ops("cancel"))
    assert cancels == (["superseded", "superseded"] if a_open else [])
    _release_b(replay, runner=True)


def test_the_runner_never_joins_a_check_of_a_for_b(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner joins a `check` with the key of a check that runs or ran (`area.Area._check`): the controller's key
    names the head, so a check of B never joins one of A (same tree, same definition, same names), and A's checks end
    with a reason after which the runner never joins them anyway (`NOT_JOINED`)."""
    replay = Replay(tmp_path, monkeypatch)
    _run_a(replay, finish=False)
    replay.push(B)
    _assert_b_held(replay, ticks=3)
    assert {body["reason"] for body in replay.link.ops("cancel")} <= NOT_JOINED
    _release_b(replay, runner=True)
    keys: dict[str, set[str]] = {A: set(), B: set()}
    for body in replay.link.ops("check"):
        keys[body["head"]["sha"]].add(body["key"])
    assert all(f"@{A}/" in key for key in keys[A])
    assert all(f"@{B}/" in key for key in keys[B])
    assert keys[A].isdisjoint(keys[B])


class FastLink(FakeLink):
    """A runner whose checks pass at once: the first `result` after the start is final."""

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        answer = await super().call(op, **body)
        if op == "check":
            self.finish(answer["check_id"])
        return answer


def test_a_fast_light_check_of_b_still_waits_for_review_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A light check that passes within one tick: B's `format` gets `success` only after its own Review 1 comment, never
    in the minutes after the push (backend#6864: `success` about 2.5 minutes after the push of the empty commit)."""
    replay = Replay(tmp_path, monkeypatch, link=FastLink())
    _run_a(replay)
    replay.push(B)
    _assert_b_held(replay, ticks=5)  # 5 ticks of 61 s: well past the 2.5 minutes of backend#6864
    before = len(replay.statuses(B, "agent/format"))  # all `pending` (`_assert_b_held`)
    replay.review_1(B, runner=False)
    replay.tick()
    replay.tick(poll=False)
    assert replay.started(B) == ["format", "checks"]
    assert [state for state, _description in replay.statuses(B, "agent/format")[before:]] == ["pending", "success"]
    assert replay.statuses(B, "agent/ci")[-1][0] == "success"
