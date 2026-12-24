"""U-RUN-github ADR-798: GitHub's request limit never holds up work.

On 2026-12-07 (21:00-21:56 UTC) and 2026-12-08 (08:00-08:57 UTC) the `core` quota of the one account every session
works through reached 0 again, although ADR-370 was in place. Each test here is red on the old state: background
work could use the budget down to 20 %, a read a person waits for down to 0, one session could use up what the
others needed, every pre-check asked GitHub for the repository again (and GitHub changes its answer with every push,
so the `ETag` hardly ever matched), sessions waiting for CI asked for the same checks every few seconds, two sessions
asking for the same read at the same time sent it twice, and an operation held for the quota for more than 29 min
expired as `timeout` right at the reset.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import CheckRun, CommitStatus, Repo
from agent_runner.github import merge, quota
from agent_runner.github.client import GitHubError, GitHubSettings, RateGate

from .conftest import REPO, TOKEN, GitHub, seed
from .test_client import Sleeps, make

LIMIT = 5000


def run(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body())


def caller(kind: str, session: str | None = None) -> Any:
    return quota.CALLER.set((kind, session))


def budget(remaining: int, *, reset: float = 1000.0, spent: dict[str, int] | None = None) -> quota.Budget:
    found = quota.Budget(limit=LIMIT, remaining=remaining, reset=reset)
    if spent:
        found.spent[reset] = dict(spent)  # the reads of each session in that window
    return found


# -- the budget scheduler --------------------------------------------------------------------------------------------


def test_lanes_follow_the_method_and_the_type_of_work() -> None:
    assert quota.lane_of("post", "keeper") == "write"
    assert quota.lane_of("PATCH", "github.get_checks") == "write"
    assert quota.lane_of("GET", "keeper") == "background"
    assert quota.lane_of("GET", "outcomes") == "background"
    assert quota.lane_of("GET", "github.get_checks") == "read"
    assert quota.lane_of("GET", "other") == "read"


def test_a_step_that_began_writing_reads_in_the_write_lane() -> None:
    """Review 2 of ADR-798: the reads that finish a step after its write (the verification of the commits a push
    brought) are never held, so a pushed commit is never named unverified because the budget crossed 5 % meanwhile."""
    quota.wrote()  # no running step: nothing to mark
    note = quota.Note()
    token = quota.NOTE.set(note)
    try:
        assert quota.lane_of("GET", "github.get_pull_request") == "read"
        assert quota.lane_of("GET", "keeper") == "background"
        quota.wrote()
        assert note.wrote
        assert quota.lane_of("GET", "github.get_pull_request") == "write"
        assert quota.lane_of("GET", "keeper") == "write"
    finally:
        quota.NOTE.reset(token)


def test_a_push_verifies_its_commits_below_the_read_floor(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.budgets["core"] = budget(100, reset=github.clock() + 600)  # 2 %: below the floor of reads
        client, _ = make(github, gate=gate)
        note = quota.Note()
        # a type that only reads, so its first read is a read (every request of github.push writes, ADR-1051)
        tokens = quota.NOTE.set(note), caller("github.get_pull_request", "s")
        try:
            async with client:
                with pytest.raises(GitHubError):  # a read before any write of the step waits for the reset
                    await client.request("GET", f"/repos/{REPO}/commits/{head(github)}")
                ref = {"ref": "refs/heads/pushed", "sha": head(github)}
                assert (await client.request("POST", f"/repos/{REPO}/git/refs", body=ref)).status == 201
                gate.budgets["core"] = budget(100, reset=github.clock() + 600)
                answer = await client.request("GET", f"/repos/{REPO}/commits/{head(github)}")
        finally:
            quota.NOTE.reset(tokens[0])
            quota.CALLER.reset(tokens[1])
        assert answer.status == 200
        assert note.wrote

    run(body)


def test_only_a_write_that_changes_github_marks_the_step() -> None:
    """Review 2 of ADR-798: the mint of an App installation token is a `POST` too, but a read-only step that mints one
    keeps the read lane; a write to a repository and a GraphQL mutation mark the step."""

    async def body() -> None:
        async def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(201, json={"data": {}, "token": "t"})

        settings = writing_settings(handle)
        seen: list[bool] = []
        for method, path, url in (
            ("POST", "/app/installations/31/access_tokens", None),
            ("POST", f"/repos/{REPO}/issues/1/comments", None),
            ("POST", "", "https://api.example/graphql"),
        ):
            note = quota.Note()
            token = quota.NOTE.set(note)
            try:
                async with settings.client(TOKEN, "a") as client:
                    await client.request(method, path, body={"body": "Fine."}, url=url)
            finally:
                quota.NOTE.reset(token)
            seen.append(note.wrote)
        assert seen == [False, True, True]

    run(body)


def test_writes_always_go_background_keeps_the_last_40_percent_reads_the_last_15() -> None:
    """ADR-1051: 40 % and 15 % while the daemon has no view of the hub (30 % and 5 % before)."""
    now = 100.0
    assert budget(1).hold("write", "s", now) is None
    assert budget(2000).hold("background", None, now) is None
    # below the daemon's own floors: checked again within a view's life, never past the reset GitHub named
    assert budget(1999).hold("background", None, now) == quota.OWN_FLOOR_RECHECK_S
    assert budget(750).hold("read", "s", now) is None
    assert budget(749).hold("read", "s", now) == quota.OWN_FLOOR_RECHECK_S
    assert quota.Budget().hold("background", None, now) is None  # GitHub named nothing yet
    assert budget(10, reset=50.0).hold("read", "s", now) is None  # the window has ended: full again
    nameless = quota.Budget(limit=LIMIT, remaining=10)
    assert nameless.hold("read", "s", now) == quota.DEFAULT_WAIT_S
    used_up = budget(0)
    used_up.blocked_until = 900.0
    assert used_up.hold("read", "s", now) is None  # the rate gate waits for a used-up budget, not the scheduler


def test_below_half_and_behind_its_window_a_session_gets_no_more_than_its_even_part() -> None:
    now = 100.0
    spent = {"busy": 2400, "quiet": 10}
    early = 3500.0  # 94 % of the window is left, 50 % of the budget: at this pace it ends before the reset
    assert budget(2499, spent=spent).fair() == LIMIT * 0.85 / 2  # without the write reserve (15 % since ADR-1051)
    # held until the window has passed as far as the budget: 3 400 s to the reset less the 49.98 % left
    assert budget(2499, reset=early, spent=spent).hold("read", "busy", now) == pytest.approx(3400.0 - 0.4998 * 3600)
    assert budget(2499, reset=early, spent=spent).hold("read", "quiet", now) is None
    assert budget(2499, reset=early, spent=spent).hold("read", None, now) is None  # outside a session
    assert budget(2500, reset=early, spent=spent).hold("read", "busy", now) is None  # half is left: nobody is held
    assert budget(2499, reset=early, spent=spent).hold("write", "busy", now) is None
    assert budget(2499, reset=1000.0, spent=spent).hold("read", "busy", now) is None  # 25 % of the window left
    nameless = quota.Budget(limit=LIMIT, remaining=2499)
    nameless.spent[None] = spent
    assert nameless.hold("read", "busy", now) == quota.DEFAULT_WAIT_S  # no reset named: the whole window is left
    assert quota.Budget().fair() == 0.0


def test_working_sessions_are_not_held_while_the_budget_lasts_to_the_reset() -> None:
    """Review 2 of ADR-798: 30 sessions, 24 of them nearly idle, 2 502 requests spent at minute 38 of the window -
    the budget lasts to the reset at this pace, so the six working sessions go on."""
    spent = {f"idle-{n}": 20 for n in range(24)} | {f"busy-{n}": 337 for n in range(6)}
    now, reset = 38 * 60.0, quota.WINDOW_S
    found = budget(LIMIT - 2502, reset=reset, spent=spent)
    assert found.fair() < 337
    assert all(found.hold("read", f"busy-{n}", now) is None for n in range(6))


def test_a_fair_share_hold_ends_once_the_budget_is_on_pace_again() -> None:
    """Review 2 of ADR-798: at the pace of 5 400 requests an hour, 2 502 spent at minute 27.8, a working session over
    its part waits the 134 s until the window has passed as far as the budget, not the 32 minutes to the reset."""
    spent = {f"idle-{n}": 20 for n in range(24)} | {f"busy-{n}": 337 for n in range(6)}
    now, reset = 27.8 * 60, quota.WINDOW_S
    found = budget(LIMIT - 2502, reset=reset, spent=spent)
    wait = found.hold("read", "busy-0", now)
    assert wait == pytest.approx((found.left(now) - (LIMIT - 2502) / LIMIT) * quota.WINDOW_S)
    assert wait is not None
    assert 130 < wait < 140
    assert found.hold("read", "busy-0", now + wait + 1) is None  # on pace again: it goes on
    assert found.hold("read", "idle-0", now) is None
    far = budget(1000, reset=reset, spent=spent)  # far behind: longer, still not to the reset
    assert far.hold("read", "busy-0", now) == pytest.approx(reset - now - 0.2 * quota.WINDOW_S)


def test_a_repository_answer_is_fresh_only_while_it_grants_push() -> None:
    """Review 2 of ADR-798: after `repo_read_only` a person grants the right; the next pre-check must see it."""
    path = f"/repos/{REPO}"
    assert quota.keeps(f"{path}/pulls/1", b"not even JSON")
    assert quota.keeps(path, b'{"size": 1, "permissions": {"push": true}}')
    assert not quota.keeps(path, b'{"size": 1, "permissions": {"push": false}}')
    assert not quota.keeps(path, b'{"size": 1, "permissions": "push"}')
    assert not quota.keeps(path, b"[]")
    assert not quota.keeps(path, b"not JSON")
    # an empty repository (`size` no int above 0) is never fresh, for an App neither
    for size in (b"0", b"-1", b'"1"', b"true", b"1.5", b"null"):
        assert not quota.keeps(path, b'{"size": ' + size + b', "permissions": {"push": true}}')
        assert not quota.keeps(path, b'{"size": ' + size + b', "permissions": {"push": true}}', app=True)
    assert not quota.keeps(path, b'{"permissions": {"push": true}}', app=True)
    assert quota.keeps(path, b'{"size": 1, "permissions": {"push": false}}', app=True)
    assert not quota.keeps(path, b"[]", app=True)

    async def body() -> None:
        sent: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            sent.append(request.method)
            return httpx.Response(200, json={"permissions": {"push": False}}, headers={"etag": f'"{len(sent)}"'})

        settings = writing_settings(handle)
        async with settings.client(TOKEN, "a") as client:
            await client.request("GET", path)
            await client.request("GET", path)
        assert sent == ["GET", "GET"]

    run(body)


def test_a_new_window_starts_with_nothing_spent() -> None:
    found = quota.Budget(reset=1000.0, seen=100.0)
    found.spend("github.get_checks", "s")
    found.spend("github.commit", "s")
    found.spend("keeper", "s")  # background work done for the session is not its own
    found.spend("outcomes", "s")
    found.spend("other", None)
    assert found.spent == {1000.0: {"s": 2}}
    found.reset, found.seen = 4600.0, 1000.0  # GitHub's word of the next window, as its reset passed
    found.spend("github.get_checks", "t")
    assert found.spent == {4600.0: {"t": 1}}  # the ended window is dropped


def test_reads_counted_without_a_reset_end_once_a_window_is_named() -> None:
    """Review 2 of #2416 at ee6cea21, finding 2: what sessions read while GitHub named no reset outlived the windows
    named after it and held a session again once a word without a reset came back. Red on that state: the busy
    session was held at 2 499 of 5 000 for its 2 400 reads of before."""
    now = 100.0
    found = quota.Budget(limit=LIMIT, remaining=2600)  # GitHub named no reset
    for _ in range(2400):
        found.spend("github.get_checks", "busy")
    for _ in range(10):
        found.spend("github.get_checks", "quiet")
    assert found.spent == {None: {"busy": 2400, "quiet": 10}}
    found.reset, found.seen = 1000.0, now  # a word of a named window, as the client notes it
    found.spend("github.comment", "busy", "write")  # one counted write in it, no read
    assert found.spent == {}
    found.remaining, found.reset = 2499, None  # a word without a reset again
    assert found.hold("read", "busy", now) is None


def test_a_held_background_read_fails_rate_limited_and_is_noted(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.budgets["core"] = budget(1000, reset=github.clock() + 600)
        client, _ = make(github, gate=gate)
        note = quota.Note()
        tokens = quota.NOTE.set(note), caller("keeper", "s")
        try:
            async with client:
                with pytest.raises(GitHubError) as held:
                    await client.request("GET", f"/repos/{REPO}")
                with pytest.raises(GitHubError):
                    await client.download(f"/repos/{REPO}/tarball/main", lambda _chunk: None, max_bytes=1)
        finally:
            quota.NOTE.reset(tokens[0])
            quota.CALLER.reset(tokens[1])
        wait = quota.OWN_FLOOR_RECHECK_S  # the daemon's own floor: checked again, not held to the reset 600 s away
        assert (held.value.kind, held.value.retryable, held.value.retry_after) == ("rate_limited", True, wait)
        assert note.seconds == wait
        assert github.journal() == []  # nothing was sent

    run(body)


def test_the_reserve_holds_while_writes_and_reads_go(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.budgets["core"] = budget(1000, reset=github.clock() + 600)
        client, _ = make(github, gate=gate)
        token = caller("github.get_checks", "s")
        try:
            async with client:
                assert (await client.request("GET", f"/repos/{REPO}")).status == 200  # a read a person waits for
                answer = await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={"body": "Fine."})
                assert answer.status == 201
        finally:
            quota.CALLER.reset(token)
        found = gate.budget("core")
        assert found.spent == {found.reset: {"s": 1}}  # the read: the comment is a write, outside the fair share

    run(body)


# -- fresh answers ---------------------------------------------------------------------------------------------------

SHA = "b" * 40


def test_fresh_windows_name_the_repository_and_the_checks_of_a_commit() -> None:
    assert quota.fresh_for("GET", f"/repos/{REPO}", "github.checkout") == quota.FRESH_REPO_S
    assert quota.fresh_for("GET", f"/repos/{REPO}/commits/{SHA}/check-runs", "keeper") == quota.FRESH_CHECKS_S
    assert quota.fresh_for("GET", f"/repos/{REPO}/commits/{SHA}/status", "other") == quota.FRESH_CHECKS_S
    assert quota.fresh_for("GET", f"/repos/{REPO}/commits/main/status", "other") == 0.0  # a name moves
    assert quota.fresh_for("GET", f"/repos/{REPO}/pulls/1", "github.get_pull_request") == 0.0
    assert quota.fresh_for("POST", f"/repos/{REPO}", "other") == 0.0
    assert quota.fresh_for("GET", f"/repos/{REPO}/commits/{SHA}/status", "github.merge") == 0.0
    assert quota.repo_of("/repos/Octo-Org/Hello/pulls/1") == "/repos/octo-org/hello"
    assert quota.repo_of("/user") is None


def test_the_cache_knows_the_writes_of_each_repository() -> None:
    cache = quota.ResponseCache()
    entry = quota.Cached(200, b"{}", (), '"e"', at=100.0, repo="/repos/o/r", generation=0)
    assert cache.fresh(entry, 30.0, 129.0)
    assert not cache.fresh(entry, 30.0, 130.0)
    assert not cache.fresh(entry, 0.0, 100.0)
    cache.written(None)
    assert cache.generation(None) == 0
    cache.written("/repos/o/r")
    assert cache.generation("/repos/o/r") == 1
    assert not cache.fresh(entry, 30.0, 101.0)


def fresh_settings(github: GitHub, *, fresh: bool = True) -> GitHubSettings:
    return GitHubSettings(
        api_url=github.url, web_url=github.url, client_id=None, wall=github.clock, sleep=Sleeps(github), fresh=fresh
    )


def test_a_fresh_repository_is_not_asked_again_until_its_window_ends(github: GitHub) -> None:
    async def body() -> None:
        settings = fresh_settings(github)
        for _ in range(3):
            async with settings.client(TOKEN, "account:101") as client:
                assert (await client.request("GET", f"/repos/{REPO}")).data["full_name"] == REPO
        assert github.paths() == [f"GET /repos/{REPO}"]
        github.clock.now += quota.FRESH_REPO_S  # the window ended: asked again, `304` (nothing moved)
        async with settings.client(TOKEN, "account:101") as client:
            await client.request("GET", f"/repos/{REPO}")
            await client.request("GET", f"/repos/{REPO}")  # the `304` made it fresh again
            await client.request("PATCH", f"/repos/{REPO}/issues/1", body={"title": "Feature"})
            await client.request("GET", f"/repos/{REPO}")  # a write of content leaves it fresh
        assert github.paths()[1:] == [f"GET /repos/{REPO}", f"PATCH /repos/{REPO}/issues/1"]
        outcomes = {key[2]: value for key, value in settings.meter.calls.items() if key[1] == "GET /repos/{r}"}
        assert outcomes == {"counted": 1, "fresh": 4, "not_modified": 1}

    run(body)


def counting_settings(sent: list[str], *, push: bool = True, size: object = 1) -> GitHubSettings:
    """A daemon's settings against a GitHub whose repository answer changes with every request (`ETag`, as after
    every push), grants `push` and has the `size` as named (0: an empty repository); every request sent is in `sent`."""

    async def handle(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        if request.method != "GET":
            return httpx.Response(201, json={})
        answer = {"full_name": REPO, "default_branch": "main", "size": size, "permissions": {"push": push}}
        return httpx.Response(200, json=answer, headers={"etag": f'"{len(sent)}"'})

    return writing_settings(handle)


CONTENT: tuple[tuple[str, str, dict[str, object]], ...] = (
    ("POST", f"/repos/{REPO}/git/blobs", {}),
    ("POST", f"/repos/{REPO}/git/trees", {}),
    ("POST", f"/repos/{REPO}/git/commits", {}),
    ("PATCH", f"/repos/{REPO}/git/refs/heads/feature", {}),
    ("POST", f"/repos/{REPO}/pulls", {"title": "t", "head": "feature", "base": "main", "draft": True}),
    ("PATCH", f"/repos/{REPO}/pulls/1", {"title": "t"}),
    ("POST", f"/repos/{REPO}/issues/1/comments", {"body": "Fine."}),
    ("POST", f"/repos/{REPO}/merge-upstream", {"branch": "main"}),
    ("POST", f"/repos/{REPO}/statuses/{SHA}", {"state": "success"}),
    ("POST", f"/repos/{REPO}/check-runs", {}),
    ("POST", f"/repos/{REPO}/actions/workflows/ci.yml/dispatches", {"ref": "feature"}),
    ("POST", f"/repos/{REPO}/actions/runs/1/rerun", {}),
)
"""The writes of content a task sends (`quota.CONTENT_WRITES`): none changes a field of the repository's answer."""


def test_a_push_and_a_write_of_content_leave_the_repository_answer_fresh() -> None:
    """Measured on 2026-12-23: 1 672 counted `GET /repos/{r}` in three hours, each after a push or a write of the
    daemon ended the fresh answer. Its readers take only what neither changes (`quota` module docstring, "Fresh
    answers"): the answer stays fresh within its window, no request is sent. Red on the old state: every push and every
    write asked GitHub again."""

    async def body() -> None:
        sent: list[str] = []
        settings = counting_settings(sent)
        repo = quota.repo_of(f"/repos/{REPO}")
        assert repo is not None
        async with settings.client(TOKEN, "a") as client:
            await client.request("GET", f"/repos/{REPO}")
            settings.cache.touch(repo)  # a push to any branch (`events.apply`)
            for method, path, written in CONTENT:
                await client.request(method, path, body=written)
            assert (await client.request("GET", f"/repos/{REPO}")).data["default_branch"] == "main"
        assert sent == [f"GET /repos/{REPO}", *(f"{method} {path}" for method, path, _written in CONTENT)]
        assert settings.meter.calls[("other", "GET /repos/{r}", "fresh")] == 1

    run(body)


@pytest.mark.parametrize(
    "write",
    [
        ("PATCH", f"/repos/{REPO}"),  # settings, name, visibility, default branch
        ("DELETE", f"/repos/{REPO}"),
        ("POST", f"/repos/{REPO}/forks"),  # a fork the task creates
        ("POST", f"/repos/{REPO}/transfer"),
        ("PUT", f"/repos/{REPO}/collaborators/someone"),
        ("POST", f"/repos/{REPO}/branches/main/rename"),  # the default branch's name
        ("PUT", f"/repos/{REPO}/topics"),
    ],
)
def test_a_write_that_may_change_the_repository_answer_still_ends_it(write: tuple[str, str]) -> None:
    async def body() -> None:
        sent: list[str] = []
        settings = counting_settings(sent)
        async with settings.client(TOKEN, "a") as client:
            await client.request("GET", f"/repos/{REPO}")
            await client.request(*write, body={})
            await client.request("GET", f"/repos/{REPO}")
        assert sent == [f"GET /repos/{REPO}", f"{write[0]} {write[1]}", f"GET /repos/{REPO}"]

    run(body)


def test_an_event_about_the_settings_ends_the_repository_answer_and_the_checks_end_as_before() -> None:
    """An event about the repository's settings (`events.SETTINGS_EVENTS`) ends its answer; the answers about the
    checks of a commit end exactly as before - with a push and with every write of this daemon to the repository."""

    async def body() -> None:
        sent: list[str] = []
        settings = counting_settings(sent)
        repo = quota.repo_of(f"/repos/{REPO}")
        assert repo is not None
        checks = f"/repos/{REPO}/commits/{SHA}/check-runs"
        async with settings.client(TOKEN, "a") as client:
            await client.request("GET", f"/repos/{REPO}")
            settings.cache.touch(repo, quota.REPO_SCOPE)
            await client.request("GET", f"/repos/{REPO}")
            await client.request("GET", checks)
            await client.request("GET", checks)  # fresh
            settings.cache.touch(repo)  # a push ends the checks' answers, as before
            await client.request("GET", checks)
            await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={})  # so does a write of content
            await client.request("GET", checks)
        assert [line for line in sent if line.startswith("GET")] == [
            f"GET /repos/{REPO}",
            f"GET /repos/{REPO}",
            f"GET {checks}",
            f"GET {checks}",
            f"GET {checks}",
        ]

    run(body)


def test_a_personal_tokens_answer_without_push_is_never_fresh_and_with_it_outlives_a_push() -> None:
    """A personal token (or an account's token: the cache key is the token's digest, `quota.keeps` without `app`)
    keeps the repository answer fresh only while it grants `push` - a right granted after `repo_read_only` is seen at
    once -, and then a push leaves it fresh like any other answer; an App's installation answer is kept regardless."""

    async def body() -> None:
        for push, asked in ((False, 3), (True, 1)):
            sent: list[str] = []
            settings = counting_settings(sent, push=push)
            repo = quota.repo_of(f"/repos/{REPO}")
            assert repo is not None
            async with settings.client(TOKEN, "a") as client:
                await client.request("GET", f"/repos/{REPO}")
                await client.request("GET", f"/repos/{REPO}")
                settings.cache.touch(repo)  # a push
                await client.request("GET", f"/repos/{REPO}")
            assert len(sent) == asked

    run(body)


def test_which_writes_are_writes_of_content() -> None:
    for _method, path, _written in CONTENT:
        assert quota.content_write(path)
    assert quota.content_write(f"/repos/{REPO}/contents/README.md?ref=main")
    assert not quota.content_write(f"/repos/{REPO}")
    assert not quota.content_write(f"/repos/{REPO}/forks")
    assert not quota.content_write(f"/repos/{REPO}/collaborators/someone")
    assert not quota.content_write("/graphql")
    assert not quota.content_write("/user/repos")
    cache = quota.ResponseCache()
    cache.written("/repos/o/r", "/repos/o/r/pulls/1")
    assert (cache.generation("/repos/o/r"), cache.generation("/repos/o/r", quota.REPO_SCOPE)) == (1, 0)
    cache.written("/repos/o/r", "/repos/o/r/forks")
    assert (cache.generation("/repos/o/r"), cache.generation("/repos/o/r", quota.REPO_SCOPE)) == (2, 1)
    cache.written("/repos/o/r")  # a write without its path: ends both
    assert (cache.generation("/repos/o/r"), cache.generation("/repos/o/r", quota.REPO_SCOPE)) == (3, 2)


@pytest.mark.parametrize("company_app", [None, "octo-agent"])
def test_the_answer_of_an_empty_repository_is_asked_again_after_a_push_and_a_branch(company_app: str | None) -> None:
    """Review 1: in an empty repository GitHub makes the first branch pushed its default branch - by the task's own
    `POST .../git/refs` or by a person's push -, and the pre-check of `github.push` under the merge rules refuses a
    push onto `default_branch` (`merge.guarded_push`). A kept answer with the old name would let such a push pass, so
    the answer of an empty repository (`size` 0) is never fresh, for an App neither; with `size` 1 it stays fresh."""

    async def body() -> None:
        for size, asked in ((0, 4), (1, 1)):
            sent: list[str] = []
            settings = counting_settings(sent, size=size)
            repo = quota.repo_of(f"/repos/{REPO}")
            assert repo is not None
            async with settings.client(TOKEN, "a") as client:
                client.company_app = company_app
                await client.request("GET", f"/repos/{REPO}")
                settings.cache.touch(repo)  # a person's first push
                await client.request("GET", f"/repos/{REPO}")
                ref = {"ref": "refs/heads/main", "sha": SHA}
                await client.request("POST", f"/repos/{REPO}/git/refs", body=ref)  # the task's own first branch
                await client.request("GET", f"/repos/{REPO}")
                await client.request("GET", f"/repos/{REPO}")
            assert [line for line in sent if line.startswith("GET")] == [f"GET /repos/{REPO}"] * asked
            assert f"POST /repos/{REPO}/git/refs" in sent

    run(body)


def test_a_client_made_on_its_own_and_the_gates_of_a_merge_always_ask(github: GitHub) -> None:
    async def body() -> None:
        client, _ = make(github)
        async with client:
            await client.request("GET", f"/repos/{REPO}")
            await client.request("GET", f"/repos/{REPO}")
        settings = fresh_settings(github)
        token = caller("github.merge", "s")
        try:
            for _ in range(2):
                async with settings.client(TOKEN, "account:101") as merging:
                    await merging.request("GET", f"/repos/{REPO}/commits/{head(github)}/status")
        finally:
            quota.CALLER.reset(token)
        assert len(github.paths()) == 4

    run(body)


def test_the_double_moves_pushed_at_with_every_push(github: GitHub) -> None:
    """As GitHub does, the double's repository answer changes with every push to any branch (`pushed_at`), so its
    `ETag` does too: the reason the repository's fresh answer saves counted requests."""

    async def body() -> None:
        client, _ = make(github)
        async with client:
            first = (await client.request("GET", f"/repos/{REPO}")).data["pushed_at"]
            github.clock.now += 100
            ref = {"ref": "refs/heads/moved", "sha": head(github)}
            assert (await client.request("POST", f"/repos/{REPO}/git/refs", body=ref)).status == 201
            second = (await client.request("GET", f"/repos/{REPO}")).data["pushed_at"]
        assert second > first
        assert client.meter.calls[("other", "GET /repos/{r}", "counted")] == 2

    run(body)


# -- one request for the same read -----------------------------------------------------------------------------------


def test_the_same_read_at_the_same_time_is_sent_once() -> None:
    async def body() -> None:
        release = asyncio.Event()
        sent: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            sent.append(request.url.path)
            await release.wait()
            return httpx.Response(200, json={"full_name": REPO}, headers={"etag": '"one"'})

        settings = GitHubSettings(
            api_url="https://api.example",
            web_url="https://example",
            client_id=None,
            wall=lambda: 0.0,
            sleep=asyncio.sleep,
            transport=httpx.MockTransport(handle),
        )
        clients = [settings.client(TOKEN, "account:101") for _ in range(3)]
        reads = [asyncio.create_task(client.request("GET", f"/repos/{REPO}/pulls/1")) for client in clients]
        await asyncio.sleep(0.05)
        release.set()
        answers = await asyncio.gather(*reads)
        for client in clients:
            await client.aclose()
        assert sent == [f"/repos/{REPO}/pulls/1"]
        assert [answer.data for answer in answers] == [{"full_name": REPO}] * 3
        answers[0].data["full_name"] = "changed"  # every caller has its own copy
        assert answers[1].data == {"full_name": REPO}
        assert settings.meter.calls[("other", "GET /repos/{r}/pulls/*", "coalesced")] == 2
        assert settings.flights.running == {}

    run(body)


def test_a_failed_read_gives_nothing_to_the_callers_that_joined_it() -> None:
    async def body() -> None:
        release = asyncio.Event()
        answers = [httpx.Response(502), httpx.Response(200, json={"n": 2})]

        async def handle(_request: httpx.Request) -> httpx.Response:
            await release.wait()
            return answers.pop(0)

        settings = GitHubSettings(
            api_url="https://api.example",
            web_url="https://example",
            client_id=None,
            wall=lambda: 0.0,
            sleep=asyncio.sleep,
            transport=httpx.MockTransport(handle),
        )
        first, second = settings.client(TOKEN, "a"), settings.client(TOKEN, "a")
        leading = asyncio.create_task(first.request("GET", f"/repos/{REPO}/pulls/1"))
        await asyncio.sleep(0.01)
        joining = asyncio.create_task(second.request("GET", f"/repos/{REPO}/pulls/1"))
        await asyncio.sleep(0.01)
        release.set()
        with pytest.raises(GitHubError):
            await leading
        assert (await joining).data == {"n": 2}  # it asked itself
        await first.aclose()
        await second.aclose()

    run(body)


def test_a_read_after_a_write_never_joins_one_from_before_it() -> None:
    async def body() -> None:
        release = asyncio.Event()
        sent: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            sent.append(f"{request.method} {request.url.path}")
            number = len(sent)
            if number == 1:
                await release.wait()
            return httpx.Response(200, json={"n": number}, headers={"etag": f'"{number}"'})

        settings = GitHubSettings(
            api_url="https://api.example",
            web_url="https://example",
            client_id=None,
            wall=lambda: 0.0,
            sleep=asyncio.sleep,
            transport=httpx.MockTransport(handle),
        )
        client = settings.client(TOKEN, "a")
        before = asyncio.create_task(client.request("GET", f"/repos/{REPO}/pulls/1"))
        await asyncio.sleep(0.01)
        await client.request("PATCH", f"/repos/{REPO}/pulls/1", body={"title": "t"})
        after = await client.request("GET", f"/repos/{REPO}/pulls/1")
        release.set()
        assert (await before).data == {"n": 1}
        assert after.data == {"n": 3}
        assert sent == [f"GET /repos/{REPO}/pulls/1", f"PATCH /repos/{REPO}/pulls/1", f"GET /repos/{REPO}/pulls/1"]
        await client.aclose()

    run(body)


def test_a_repository_read_after_a_write_of_content_never_joins_one_from_before_it() -> None:
    """Second review of #2272 (L2): session X's read of an empty repository is on its way, X creates the first branch (a
    write of content, which leaves the repository's fresh answer alone), and session Y's read of the same repository
    with the same key starts: Y asks GitHub itself and sees the new default branch, never X's answer from before."""

    async def body() -> None:
        release = asyncio.Event()
        sent: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            sent.append(f"{request.method} {request.url.path}")
            number = len(sent)
            if request.method != "GET":
                return httpx.Response(201, json={"ref": "refs/heads/feature"})
            if number == 1:
                await release.wait()
                answer = {"full_name": REPO, "default_branch": None, "size": 0, "permissions": {"push": True}}
            else:
                answer = {"full_name": REPO, "default_branch": "feature", "size": 1, "permissions": {"push": True}}
            return httpx.Response(200, json=answer, headers={"etag": f'"{number}"'})

        settings = writing_settings(handle)
        x, y = settings.client(TOKEN, "a"), settings.client(TOKEN, "a")
        before = asyncio.create_task(x.request("GET", f"/repos/{REPO}"))
        await asyncio.sleep(0.01)
        await x.request("POST", f"/repos/{REPO}/git/refs", body={"ref": "refs/heads/feature", "sha": SHA})
        after = asyncio.create_task(y.request("GET", f"/repos/{REPO}"))
        await asyncio.sleep(0.01)
        release.set()
        assert (await before).data["default_branch"] is None
        assert (await after).data["default_branch"] == "feature"
        assert sent == [f"GET /repos/{REPO}", f"POST /repos/{REPO}/git/refs", f"GET /repos/{REPO}"]
        await x.aclose()
        await y.aclose()

    run(body)


def writing_settings(handle: Callable[[httpx.Request], Coroutine[Any, Any, httpx.Response]]) -> GitHubSettings:
    return GitHubSettings(
        api_url="https://api.example",
        web_url="https://example",
        client_id=None,
        wall=lambda: 0.0,
        sleep=asyncio.sleep,
        transport=httpx.MockTransport(handle),
    )


def test_a_read_begun_while_a_write_is_on_its_way_is_not_fresh_after_it() -> None:
    """Review 1 of ADR-798: a read that starts after the write was sent but gets GitHub's answer from before it must
    not be given as fresh once the write ended."""

    async def body() -> None:
        written = asyncio.Event()
        released = asyncio.Event()
        sent: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            sent.append(request.method)
            if request.method == "PATCH":
                await released.wait()
                written.set()
                return httpx.Response(200, json={})
            name = "new" if written.is_set() else "old"
            return httpx.Response(200, json={"name": name}, headers={"etag": f'"{name}"'})

        settings = writing_settings(handle)
        writer, reader = settings.client(TOKEN, "a"), settings.client(TOKEN, "a")
        write = asyncio.create_task(writer.request("PATCH", f"/repos/{REPO}", body={"name": "new"}))
        await asyncio.sleep(0.01)
        assert (await reader.request("GET", f"/repos/{REPO}")).data == {"name": "old"}
        released.set()
        await write
        assert (await writer.request("GET", f"/repos/{REPO}")).data == {"name": "new"}
        assert sent == ["PATCH", "GET", "GET"]
        await writer.aclose()
        await reader.aclose()

    run(body)


def test_a_read_after_a_write_never_joins_one_begun_while_it_was_on_its_way() -> None:
    async def body() -> None:
        released, answered = asyncio.Event(), asyncio.Event()
        sent: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            sent.append(request.method)
            if request.method == "PATCH":
                await released.wait()
                return httpx.Response(200, json={})
            if len(sent) == 2:  # the read begun during the write
                await answered.wait()
                return httpx.Response(200, json={"n": "during"}, headers={"etag": '"1"'})
            return httpx.Response(200, json={"n": "after"}, headers={"etag": '"2"'})

        settings = writing_settings(handle)
        client = settings.client(TOKEN, "a")
        write = asyncio.create_task(client.request("PATCH", f"/repos/{REPO}/pulls/1", body={"title": "t"}))
        await asyncio.sleep(0.01)
        during = asyncio.create_task(client.request("GET", f"/repos/{REPO}/pulls/1"))
        await asyncio.sleep(0.01)
        released.set()
        await write
        assert (await client.request("GET", f"/repos/{REPO}/pulls/1")).data == {"n": "after"}
        answered.set()
        assert (await during).data == {"n": "during"}
        assert sent == ["PATCH", "GET", "GET"]
        await client.aclose()

    run(body)


def test_a_read_that_ends_frees_its_key_only_while_the_key_names_it() -> None:
    async def body() -> None:
        flights = quota.Flights()
        first = flights.lead(("t", "u"))
        second = flights.lead(("t", "u"))  # after a failed read, another caller led the same read again
        flights.land(("t", "u"), first, None)
        assert flights.joined(("t", "u")) is second
        flights.land(("t", "u"), second, None)
        assert flights.running == {}
        assert (await first, await second) == (None, None)

    run(body)


# -- a burst of tasks waiting for CI against the GitHub double: the load figure of ADR-798 ---------------------------

TASKS = 10
POLL_S = 20.0
MINUTES = 20
OTHER_PUSH_S = 120.0


def hello(github: GitHub) -> Repo:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    return found


def head(github: GitHub, branch: str = "main") -> str:
    return hello(github).refs[f"refs/heads/{branch}"]


def burst_world() -> dict[str, Any]:
    world = seed()
    hello = world["repositories"][0]
    hello["branches"] += [
        {"name": f"task-{n}", "from": "main", "commits": [{"files": {f"t{n}.md": f"{n}\n"}}]} for n in range(TASKS)
    ]
    return world


async def wait_for_ci(settings: GitHubSettings, session: str, sha: str) -> None:
    """What `github.get_checks` does for one poll of a session: the pre-check's read of the repository, then the
    check runs and the combined status of the head."""
    token = caller("github.get_checks", session)
    try:
        async with settings.client(TOKEN, "account:101") as client:
            await client.request("GET", f"/repos/{REPO}")
            await merge.checks_of(client, REPO, sha)
    finally:
        quota.CALLER.reset(token)


def burst(github: GitHub, *, fresh: bool) -> int:
    """`TASKS` sessions poll the checks of their own head every `POLL_S` for `MINUTES`; between two polls CI starts or
    finishes a job of every head (a workflow of many jobs) and every `OTHER_PUSH_S` another task pushes to the
    repository. GitHub's count of the account's requests in that time (`x-ratelimit-used` of the double)."""
    repo = hello(github)
    heads = [head(github, f"task-{n}") for n in range(TASKS)]
    settings = fresh_settings(github, fresh=fresh)
    start = github.clock.now

    async def body() -> None:
        step = 0
        while github.clock.now - start < MINUTES * 60:
            for n, sha in enumerate(heads):
                repo.check_runs.append(CheckRun(10_000 + step * TASKS + n, f"job-{step}", sha, "completed", "success"))
                repo.statuses.append(CommitStatus(90_000 + step * TASKS + n, sha, f"status-{step}", "pending"))
            if (github.clock.now - start) % OTHER_PUSH_S == 0:
                repo.pushed = int(github.clock.now)  # another task's push changes the repository's answer
            await asyncio.gather(*(wait_for_ci(settings, f"s{n}", sha) for n, sha in enumerate(heads)))
            step += 1
            github.clock.now += POLL_S

    async def used() -> int:
        client, _ = make(github)
        async with client:
            answer = await client.request("GET", "/user")
        return int(answer.headers["x-ratelimit-used"]) - 1

    run(body)
    return asyncio.run(used())


def test_a_burst_of_tasks_waiting_for_ci_does_not_exhaust_the_budget(start_github: Any) -> None:
    before = burst(start_github(world=burst_world()), fresh=False)
    after = burst(start_github(world=burst_world()), fresh=True)
    polls = TASKS * MINUTES * 60 / POLL_S
    # before: the check runs and the status of every poll changed (counted), the repository only after a push
    assert 2 * polls <= before <= 2 * polls + MINUTES * 60 / OTHER_PUSH_S + 1
    # after: the checks of a head are asked once a minute, the repository once per push and window (ADR-798 table)
    assert after <= before / 2.5
    assert after * 60 / MINUTES < LIMIT * (1 - quota.RESERVE_SHARE)  # an hour of it stays clear of the reserve
    print(f"ADR-798 load figure: {before} requests before, {after} after, {polls:.0f} polls in {MINUTES} min")
