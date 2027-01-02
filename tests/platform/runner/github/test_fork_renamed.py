"""U-RUN-github (HOT-56): the fork of an identity that may only read a repository is found by the fork relation, never
by its name, also when it was renamed after it was made: GitHub answers the old name of a renamed repository with a
redirect (`301`), which the runner's client does not follow.

Through the operation pipeline against the GitHub double: an account with the role triage whose fork
`octo-user/hello-mine` was once `octo-user/hello` (the original's name). Branch, commit, push, pull request, a change of
the pull request and a comment all work while the session names only the original repository; the commit is signed with
the account's key exactly as a commit to the repository itself would be, and GitHub verifies it.

Unit part (`agent_runner.github.fork` against mocked answers): a failure of the search for the fork names its cause and
the next step instead of "The repository could not be checked at GitHub."
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.github import fork, signing
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import CheckFailed

from .conftest import PUBLIC, REPO, GitHub
from .run10_kit import R10, run10
from .test_fork import (
    A_FORK,
    FORK,
    LOGIN,
    READ_ONLY,
    READER,
    README,
    USER,
    Answer,
    checked_out,
    client,
    ok,
    reader_world,
    refs,
    writes,
)

OLD_NAME = "octo-user/hello"
SEED = bytes(range(32))
SIGNING_KEY = {"alg": "ssh-ed25519", "seed": b64u_encode(SEED), "public": signing.public_line(SEED, "agent")}


def renamed_world() -> dict[str, Any]:
    """`reader_world` with the fork renamed from the original's name and the account's signing key at GitHub."""
    data = copy.deepcopy(reader_world())
    data["users"][0]["ssh_signing_keys"] = [signing.public_line(SEED, "agent")]
    mine = next(item for item in data["repositories"] if item["full_name"] == FORK)
    mine["former_names"] = [OLD_NAME]
    return data


def run(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body())


# -- every write step through the renamed fork -----------------------------------------------------------------------


def test_every_write_goes_through_a_renamed_fork_and_the_commit_is_signed(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=renamed_world())
    main = refs(github, REPO)["refs/heads/main"]

    async def body(r: R10) -> None:
        sid = await r.session()
        made = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        assert ok(made, "github.create_branch") == {"branch": "work", "sha": main, **fork.notice(REPO, FORK)}
        assert refs(github, FORK)["refs/heads/work"] == main

        root = await checked_out(r, sid)
        (root / README).write_text("changed in the renamed fork\n")
        committed = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."})
        commit = ok(committed, "github.commit")
        assert (commit["parent_sha"], commit["fork"]) == (main, FORK)
        mine = github.double.world.repo("octo-user", "hello-mine")
        assert mine is not None
        stored = mine.objects.commit(commit["commit_sha"])
        assert stored.signature is not None  # signed as every other commit of the account
        verification = mine.verification(commit["commit_sha"])
        assert (verification.verified, verification.reason) == (True, "valid")

        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": commit["commit_sha"]})
        assert ok(pushed, "github.push")["url"] == f"{PUBLIC}/{FORK}/tree/work"
        assert refs(github, FORK)["refs/heads/work"] == commit["commit_sha"]

        # a new pull request carries a text that keeps the comment rules (ADR-382)
        params = {
            "repo": REPO,
            "head": "work",
            "base": "main",
            "title": "Change from the renamed fork",
            "body": "Changes the file in the renamed fork.",
        }
        pull = ok(await r.run(sid, "github.create_pull_request", params), "github.create_pull_request")
        assert pull["fork"] == FORK
        found = github.double.world.repo("octo-org", "hello")
        assert found is not None
        opened = found.pulls[pull["number"]]
        assert (opened.head, opened.source is not None and opened.source.full_name) == ("work", FORK)

        changed = await r.run(sid, "github.update_pull_request", {"repo": REPO, "number": pull["number"], "title": "T"})
        ok(changed, "github.update_pull_request")
        assert opened.title == "T"
        said = await r.run(sid, "github.comment", {"repo": REPO, "number": pull["number"], "body": "Ready."})
        ok(said, "github.comment")

        # nothing was written to the original repository's contents, nothing waited
        assert not [path for path in writes(github) if path.startswith(f"POST /repos/{REPO}/git")]
        assert f"POST /repos/{REPO}/forks" not in writes(github)
        assert [line for line in r.ok.lines if "held operation_id" in line] == []

    run10(store_dsn, github, tmp_path, body, token=READER, extra={"signing_key": SIGNING_KEY})


# -- unit: the fork relation decides, failures name their cause ------------------------------------------------------

FORKS = ("GET", f"/repos/{REPO}/forks")
OWN = ("GET", f"/repos/{OLD_NAME}")
MOVED: Answer = (301, {"message": "Moved Permanently", "url": "https://api.github.com/repositories/7"})
Answers = dict[tuple[str, str], Answer | list[Answer]]


def test_a_redirect_of_the_original_name_leads_to_the_fork_list() -> None:
    answers: dict[tuple[str, str], Answer | list[Answer]] = {
        USER: LOGIN,
        OWN: MOVED,
        FORKS: (200, [{"owner": {"login": "Octo-User"}, "full_name": FORK}]),
        ("GET", f"/repos/{FORK}"): (200, A_FORK),
    }

    async def body() -> None:
        async with client(answers) as made:
            routed = await fork.route(made, REPO, READ_ONLY)
            assert routed is not None
            assert routed["repo"] == FORK
            with pytest.raises(CheckFailed) as caught:
                await fork.pull_route(made, REPO, READ_ONLY, "work")
            assert f"{FORK} has no branch of that name" in (caught.value.message or "")
        # a refusal or a same-named repository of another network is no answer either
        for own in ((403, "Forbidden"), (200, {**A_FORK, "parent": {"full_name": "someone/else"}}), (200, "junk")):
            async with client({**answers, OWN: own}) as made:
                assert (await fork.route(made, REPO, READ_ONLY) or {}).get("repo") == FORK

    run(body)


def test_a_fork_the_connection_cannot_read_is_named_with_the_next_step() -> None:
    answers: dict[tuple[str, str], Answer | list[Answer]] = {
        USER: LOGIN,
        FORKS: (200, [{"owner": {"login": "octo-user"}, "full_name": FORK}]),
        ("GET", f"/repos/{FORK}"): (404, "Not Found"),
    }

    async def body() -> None:
        async with client(answers) as made:
            with pytest.raises(CheckFailed) as caught:
                await fork.route(made, REPO, READ_ONLY)
            assert caught.value.code == "repo_read_only"
            message = caught.value.message or ""
            assert f"writes through its fork {FORK}, and the GitHub connection cannot read that fork" in message
            assert "(GitHub's answer: HTTP 404)" in message
            assert f"give the GitHub connection access to {FORK} (https://github.com/{FORK})" in message
            assert message.isascii()
            assert len(message) <= 1024

    run(body)


def test_a_failed_search_names_the_request_and_the_answer() -> None:
    async def body() -> None:
        refused: Answers = {USER: LOGIN, FORKS: (403, "Forbidden")}
        async with client(refused) as made:
            with pytest.raises(CheckFailed) as caught:
                await fork.route(made, REPO, READ_ONLY)
            assert caught.value.code == "upstream_error"
            message = caught.value.message or ""
            assert f"may only read {REPO} (its rights there: triage, pull)" in message
            assert f"(GitHub's answer to GET /repos/{REPO}/forks: HTTP 403)" in message
            assert f"checks the forks of {REPO} (https://github.com/{REPO}/forks)" in message
            assert "could not be checked" not in message
        # a listed fork with an unusable name, and a fork answer that is no repository
        listed: Answers = {USER: LOGIN, FORKS: (200, [{"owner": {"login": "octo-user"}, "full_name": "x/y/z"}])}
        async with client(listed) as made:
            with pytest.raises(CheckFailed) as caught:
                await fork.route(made, REPO, READ_ONLY)
            assert caught.value.code == "upstream_error"
            assert f"(GitHub's answer to GET /repos/{REPO}/forks: not a valid answer)" in (caught.value.message or "")
        odd: Answers = {
            USER: LOGIN,
            FORKS: (200, [{"owner": {"login": "octo-user"}, "full_name": FORK}]),
            ("GET", f"/repos/{FORK}"): (200, ["no", "object"]),
        }
        async with client(odd) as made:
            with pytest.raises(CheckFailed) as caught:
                await fork.pull_route(made, REPO, READ_ONLY, "work")
            assert f"(GitHub's answer to GET /repos/{FORK}: not a valid answer)" in (caught.value.message or "")
        # the head's ref in the fork answers something other than found or missing
        ref = ("GET", f"/repos/{FORK}/git/ref/heads/work")
        empty: Answers = {USER: LOGIN, OWN: (200, A_FORK), ref: (409, "Git Repository is empty.")}
        async with client(empty) as made:
            with pytest.raises(CheckFailed) as caught:
                await fork.pull_route(made, REPO, READ_ONLY, "work")
            assert caught.value.code == "upstream_error"
            answered = f"(GitHub's answer to GET /repos/{FORK}/git/ref/heads/work: HTTP 409)"
            assert answered in (caught.value.message or "")

    run(body)


def test_transient_failures_of_the_search_pass_on() -> None:
    """Network, `5xx` and rate limits keep their own handling (the pipeline holds the quota, HOT-52)."""
    listed = {"owner": {"login": "octo-user"}, "full_name": FORK}
    cases: list[dict[tuple[str, str], Answer | list[Answer]]] = [
        {USER: LOGIN, OWN: (502, "down")},
        {USER: LOGIN, FORKS: (502, "down")},
        {USER: LOGIN, FORKS: (200, [listed]), ("GET", f"/repos/{FORK}"): (503, "down")},
        {USER: LOGIN, FORKS: (200, [listed]), ("GET", f"/repos/{FORK}"): (401, "Bad credentials")},
        {USER: LOGIN, FORKS: (200, [listed]), ("GET", f"/repos/{FORK}"): (403, "sso")},
    ]

    async def body() -> None:
        for answers in cases:
            async with client(answers) as made:
                with pytest.raises(GitHubError):
                    await fork.route(made, REPO, READ_ONLY)

    run(body)
