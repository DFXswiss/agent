"""U-RUN-github (ADR-2032 S9b to S9e, `agent_runner.github.mirror`): a full `github.get_pull_request` and
`github.list_reviews` whose facts the hub's mirror holds cost GitHub nothing but the comparison of the two commits, once
per head; whatever the hub does not answer is read at GitHub as before; a hub out of reach, a refusal and an answer
outside the contract fail the read visibly. Counted in the journal of the GitHub double, on a real PostgreSQL."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.github import events, merge, mirror
from agent_runner.github.client import GitHubClient, GitHubOptions, settings_for
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations import results
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.kit import ALICE, RELEASED_WG, Env
from .conftest import REPO, TOKEN, GitHub
from .run10_kit import PublicHost
from .test_actions import actions_world, runs_of_feature
from .test_executors import SCHEMAS, result_ok, with_env

SESSION = "01930005-0000-7000-8000-0000000000d2"
OPERATION = "01930005-0000-7000-8000-0000000000d3"
QUERY = f"session={SESSION}&operation={OPERATION}"
PULL = f"/v1/device/github-mirror/{REPO}/pulls/1?{QUERY}"
COMMENTS = f"/v1/device/github-mirror/{REPO}/issues/1/comments?{QUERY}&after="
REVIEWS = f"/v1/device/github-mirror/{REPO}/pulls/1/reviews?{QUERY}&after="
NOT_KEPT = {"kept": False, "reason": "not_current"}
COMPARE = "GET /repos/{owner}/{repo}/compare/{basehead}"
WROTE = "2026-12-26T20:00:00Z"
COMMENT = {"id": 5, "user": {"login": "other-user"}, "created_at": WROTE, "body": "From the hub."}
REVIEW = {
    "id": 7,
    "user": {"login": "other-user"},
    "state": "APPROVED",
    "commit_id": None,
    "submitted_at": WROTE,
    "body": "Fine.",
}


def page(name: str, *entries: Mapping[str, Any], total: int | None = None, following: int | None = None) -> Any:
    count = len(entries) if total is None else total
    return {"kept": True, "total": count, "version": 9, "next": following, name: list(entries)}


class Hub:
    """The device's hub client with an answer, or a list of answers in turn, per target."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = {target: list(found) if isinstance(found, list) else found for target, found in answers.items()}
        self.calls: list[str] = []
        self.ages: list[int | None] = []
        """Of each question, the age of the proof of the account's right it named (`right_age`)."""

    async def request(self, method: str, target: str, _body: Any = None) -> Any:
        assert method == "GET"
        target, _, rest = target.partition("&right_age=")
        age, _, through = rest.partition("&")
        self.ages.append(int(age) if age else None)
        target += f"&{through}" if through else ""
        self.calls.append(target)
        found = self.answers[target.removesuffix("&through=41")]
        answer = found.pop(0) if isinstance(found, list) else found
        if isinstance(answer, Exception):
            raise answer
        return answer


def use(monkeypatch: pytest.MonkeyPatch, answers: Mapping[str, Any]) -> Hub:
    hub = Hub(answers)
    monkeypatch.setattr(mirror, "runtime", lambda _context: SimpleNamespace(client=hub))
    monkeypatch.setattr(mirror, "AGAIN", (0.0, 0.0))
    return hub


def refuse(monkeypatch: pytest.MonkeyPatch, *endings: str) -> list[str]:
    """GitHub refuses the token every read whose path ends so (`403`), as one without the permission; the paths."""
    send, asked = GitHubClient._send, []

    async def sent(client: GitHubClient, request: httpx.Request, limit: int) -> tuple[int, httpx.Headers, bytes]:
        if request.url.path.endswith(endings):
            asked.append(request.url.path)
            return 403, httpx.Headers(), b'{"message": "Resource not accessible by personal access token"}'
        return await send(client, request, limit)

    monkeypatch.setattr(GitHubClient, "_send", sent)
    return asked


def the_pull(github: GitHub, **change: Any) -> dict[str, Any]:
    """The pull request the double serves, as the hub's mirror names it."""
    refs = github.repo()["refs"]
    return {
        "number": 1,
        "title": "Feature",
        "body": "",
        "state": "open",
        "draft": False,
        "html_url": f"https://github.example/{REPO}/pull/1",
        "changed_files": 1,
        "head": {"ref": "feature", "sha": refs["refs/heads/feature"]},
        "base": {"ref": "main", "sha": refs["refs/heads/main"]},
        "mergeable": True,
        "ci": "success",
        **change,
    }


def kept(github: GitHub, **change: Any) -> dict[str, Any]:
    return {"kept": True, "as_of": "2026-12-26T20:10:00.000Z", "pull": the_pull(github, **change)}


def context_for(env: Env, op_type: str, **params: Any) -> OperationContext:
    given = params or ({"number": 1, "brief": False} if op_type == "github.get_pull_request" else {"number": 1})
    return OperationContext(
        context=env.context,
        operation=SimpleNamespace(  # type: ignore[arg-type]
            id=OPERATION, type=op_type, actor_id=ALICE, owner_id=ALICE, wg_id=RELEASED_WG
        ),
        session=SimpleNamespace(  # type: ignore[arg-type]
            owner_id=ALICE, id=SESSION, wg_id=RELEASED_WG, parent_id=None, task_id=uuid7()
        ),
        params={"repo": REPO, **given},
        data={},
        attempt=1,
        env=SimpleNamespace(storage_key=None),
    )


async def no_verdicts(*_args: Any, **_kwargs: Any) -> results.TaskVerdicts:
    return results.TaskVerdicts([], complete=True)


async def run(env: Env, op_type: str = "github.get_pull_request", **params: Any) -> dict[str, Any]:
    result: dict[str, Any] = await EXECUTORS[op_type](context_for(env, op_type, **params))
    result_ok(op_type, result)
    return result


def compared(pull: Mapping[str, Any]) -> str:
    return f"GET /repos/{REPO}/compare/{pull['base']['sha']}...{pull['head']['sha']}"


TODAY = [f"GET /repos/{REPO}/pulls/1", f"GET /repos/{REPO}/pulls/1/files", f"GET /repos/{REPO}/issues/1/comments"]


def test_a_full_read_costs_one_request_per_head_and_none_again(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = use(monkeypatch, {PULL: kept(github), COMMENTS + "0": page("comments", COMMENT)})

    async def body(env: Env) -> None:
        result = await run(env)
        assert (result["title"], result["body"], result["state"]) == ("Feature", "", "open")
        assert (result["mergeable"], result["mergeable_state"]) == (True, "clean")
        assert [(entry["path"], entry["status"]) for entry in result["files"]] == [("src/app.py", "modified")]
        assert "x = 2" in result["files"][0]["patch"]
        assert [entry["body"] for entry in result["comments"]] == ["From the hub."]
        assert github.paths() == [compared(the_pull(github))]
        assert hub.calls == [PULL, COMMENTS + "0"]
        assert await run(env) == result
        assert len(github.paths()) == 1  # the comparison of two commits never changes: a second read asks nothing

    with_env(store_dsn, github, body)


def test_the_same_files_as_github_s_own_list(store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        before = (await run(env))["files"]
        use(monkeypatch, {PULL: kept(github), COMMENTS + "0": page("comments")})
        assert (await run(env))["files"] == before

    with_env(store_dsn, github, body)


@pytest.mark.parametrize("count", [2, mirror.COMPARE_FILES + 1, None])
def test_a_comparison_that_may_miss_a_file_is_not_taken(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, count: int | None
) -> None:
    use(monkeypatch, {PULL: kept(github, changed_files=count), COMMENTS + "0": page("comments")})

    async def body(env: Env) -> None:
        assert [entry["path"] for entry in (await run(env))["files"]] == ["src/app.py"]
        assert github.paths()[-1] == TODAY[1]

    with_env(store_dsn, github, body)


def test_a_commit_github_no_longer_names(store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    gone = kept(github, base={"ref": "main", "sha": "e" * 40})
    use(monkeypatch, {PULL: gone, COMMENTS + "0": page("comments")})

    async def body(env: Env) -> None:
        assert [entry["path"] for entry in (await run(env))["files"]] == ["src/app.py"]
        assert github.paths()[-1] == TODAY[1]
        github.faults({"route": COMPARE, "kind": "error", "status": 502, "times": 9})
        with pytest.raises(OperationFailed) as failed:
            await run(env)
        assert (failed.value.code, failed.value.retryable) == ("upstream_error", True)

    with_env(store_dsn, github, body)


def test_an_account_without_the_right_to_the_contents_reads_the_files_as_before(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, {PULL: kept(github), COMMENTS + "0": page("comments")})

    async def body(env: Env) -> None:
        asked = refuse(monkeypatch, compared(the_pull(github)).removeprefix("GET "))
        assert [entry["path"] for entry in (await run(env))["files"]] == ["src/app.py"]
        assert (len(asked), github.paths()) == (1, [TODAY[1]])
        # an App's token names what it was granted: without `contents` the comparison is not asked for at all
        opened = GitHubClient.__aenter__

        async def of_an_app(client: GitHubClient) -> GitHubClient:
            client.app_permissions = {"metadata": "read", "pull_requests": "read"}
            return await opened(client)

        monkeypatch.setattr(GitHubClient, "__aenter__", of_an_app)
        assert [entry["path"] for entry in (await run(env))["files"]] == ["src/app.py"]
        assert (len(asked), github.paths()[1:]) == (1, [TODAY[1]])

    with_env(store_dsn, github, body)


NO_RIGHT = {"kept": False, "reason": "access"}


def test_github_s_own_answer_is_the_proof_of_the_right(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account that sees the repository may not read its pull requests: the hub is told only what GitHub answered."""
    hub = use(monkeypatch, {PULL: NO_RIGHT, COMMENTS + "0": page("comments", COMMENT)})

    async def body(env: Env) -> None:
        await run(env)
        assert (hub.calls, hub.ages) == ([PULL], [None])
        assert github.paths() == TODAY  # GitHub answers each of the three itself
        github.clock.now += 5
        hub.answers[PULL] = kept(github)
        assert [entry["body"] for entry in (await run(env))["comments"]] == ["From the hub."]
        assert (hub.calls[1:], hub.ages[1:]) == ([PULL, COMMENTS + "0"], [5, 5])
        # GitHub's refusal ends the proof of that read
        hub.answers[PULL] = NO_RIGHT
        with monkeypatch.context() as patched:
            refuse(patched, "/pulls/1")
            with pytest.raises(OperationFailed):
                await run(env)
        hub.answers[PULL] = kept(github)
        await run(env)
        assert hub.ages[3:] == [5, None, None]

    with_env(store_dsn, github, body)


def test_a_refused_account_gets_no_text_from_the_hub(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results, "task_verdicts", no_verdicts)
    hub = use(monkeypatch, {PULL: NO_RIGHT})

    async def body(env: Env) -> None:
        refuse(monkeypatch, "/pulls/1")
        for _ in range(2):
            with pytest.raises(OperationFailed):
                await run(env, "github.list_reviews")
        assert (hub.calls, hub.ages) == ([PULL, PULL], [None, None])

    with_env(store_dsn, github, body)


@pytest.mark.parametrize("answer", [NOT_KEPT, {"kept": False, "reason": "written"}, HubRefusal(404, "not_found")])
def test_what_the_hub_does_not_answer_is_read_at_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    hub = use(monkeypatch, {PULL: answer})

    async def body(env: Env) -> None:
        assert [entry["body"] for entry in (await run(env))["comments"]] == ["Looks good."]
        assert github.paths() == TODAY
        assert hub.calls == [PULL]  # one question, no further ones

    with_env(store_dsn, github, body)


def test_a_delivery_on_its_way_is_asked_for_again(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = {"kept": False, "reason": "projecting", "through": 41}
    hub = use(monkeypatch, {PULL: [waiting, kept(github), waiting, waiting, waiting], COMMENTS + "0": page("comments")})

    async def body(env: Env) -> None:
        await run(env)
        assert hub.calls == [PULL, PULL + "&through=41", COMMENTS + "0"]
        assert github.paths() == [compared(the_pull(github))]
        await run(env)  # it stays: after the third question GitHub is read
        assert hub.calls[3:] == [PULL, PULL + "&through=41", PULL + "&through=41"]
        assert github.paths()[1:] == TODAY

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    ("pages", "from_hub"),
    [
        (
            {
                "0": page("comments", COMMENT, total=2, following=5),
                "5": page("comments", {**COMMENT, "id": 6}, total=2),
            },
            2,
        ),
        ({"0": NOT_KEPT}, 0),
        # a comment written between the two pages: neither count nor version stay
        ({"0": page("comments", COMMENT, total=2, following=5), "5": page("comments", total=3)}, 0),
        ({"0": page("comments", COMMENT, total=2, following=5), "5": NOT_KEPT}, 0),
    ],
)
def test_the_comments_page_by_page(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, pages: dict[str, Any], from_hub: int
) -> None:
    use(monkeypatch, {PULL: kept(github), **{COMMENTS + after: found for after, found in pages.items()}})

    async def body(env: Env) -> None:
        texts = [entry["body"] for entry in (await run(env))["comments"]]
        assert texts == (["From the hub."] * from_hub or ["Looks good."])
        assert (TODAY[2] in github.paths()) is (from_hub == 0)

    with_env(store_dsn, github, body)


RETRIED, BROKEN = ("hub_unreachable", True), ("upstream_error", False)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (HubTransportError("unreachable"), RETRIED),
        (HubRefusal(503, "unavailable"), RETRIED),
        (HubRefusal(429, "rate_limited"), RETRIED),
        (HubRefusal(403, "forbidden"), BROKEN),
        ({"kept": False, "reason": "unknown"}, BROKEN),
        ({"kept": False, "reason": "projecting"}, BROKEN),
        ({"kept": True}, BROKEN),
        ({"kept": True, "pull": {"number": 2}}, BROKEN),
        ([], BROKEN),
    ],
)
def test_a_hub_that_cannot_answer_fails_the_read_visibly(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, answer: Any, expected: tuple[str, bool]
) -> None:
    use(monkeypatch, {PULL: [answer] if isinstance(answer, list) else answer})
    if answer == []:
        use(monkeypatch, {PULL: [[]]})

    async def body(env: Env) -> None:
        with pytest.raises(OperationFailed) as failed:
            await run(env)
        assert (failed.value.code, failed.value.retryable) == expected
        assert github.paths() == []

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    "broken",
    [
        {"kept": True, "total": 0, "version": 0, "next": None},  # no list
        page("comments", COMMENT, total=2),  # fewer than it counts, and no next page
        page("comments", COMMENT, total=2, following=0),  # a page that does not go on
    ],
)
def test_a_list_outside_the_contract(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, broken: Any
) -> None:
    use(monkeypatch, {PULL: kept(github), COMMENTS + "0": broken})

    async def body(env: Env) -> None:
        with pytest.raises(OperationFailed) as failed:
            await run(env)
        assert failed.value.code == "upstream_error"

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"mergeable": False}, (False, "dirty")),
        ({"draft": True}, (True, "draft")),
        ({"ci": "failure"}, (True, "unstable")),
        ({"mergeable": None}, (None, "unknown")),
        ({"state": "closed", "mergeable": None}, (None, "unknown")),
    ],
)
def test_the_merge_state_in_github_s_words(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], expected: Any
) -> None:
    use(monkeypatch, {PULL: kept(github, **change), COMMENTS + "0": page("comments")})

    async def body(env: Env) -> None:
        result = await run(env)
        assert (result["mergeable"], result["mergeable_state"]) == expected

    with_env(store_dsn, github, body)


def test_the_reviews_cost_no_request(store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(results, "task_verdicts", no_verdicts)
    head = the_pull(github)["head"]["sha"]
    hub = use(monkeypatch, {PULL: kept(github), REVIEWS + "0": page("reviews", {**REVIEW, "commit_id": head})})

    async def body(env: Env) -> None:
        result = await run(env, "github.list_reviews")
        assert result["head_sha"] == head
        assert [(entry["author"], entry["body"]) for entry in result["reviews"]] == [("other-user", "Fine.")]
        assert github.paths() == []
        assert hub.calls == [PULL, REVIEWS + "0"]
        hub.answers[REVIEWS + "0"] = {"kept": False, "reason": "incomplete"}
        assert (await run(env, "github.list_reviews"))["reviews"] == []
        assert github.paths() == [f"GET /repos/{REPO}/pulls/1/reviews"]
        hub.answers[PULL] = NOT_KEPT
        assert (await run(env, "github.list_reviews"))["head_sha"] == head
        assert github.paths()[1:] == [f"GET /repos/{REPO}/pulls/1", f"GET /repos/{REPO}/pulls/1/reviews"]

    with_env(store_dsn, github, body)


UNIT = {"name": "unit", "status": "completed", "conclusion": "success"}
RUNNING = {**UNIT, "status": "in_progress", "conclusion": None}


def commit(kind: str, named: str) -> str:
    return f"/v1/device/github-mirror/{REPO}/{kind}?{QUERY}&{named}"


def checked(sha: str, *runs: Mapping[str, Any], statuses: tuple[Mapping[str, Any], ...] = ()) -> dict[str, Any]:
    return {"kept": True, "head_sha": sha, "check_runs": list(runs), "statuses": list(statuses)}


def test_the_checks_cost_no_request(store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    head = the_pull(github)["head"]["sha"]
    own = {"context": merge.HUB_STATUS, "state": "failure"}  # the hub's own status is no check of the head
    target = commit("checks", "ref=feature%2Fx")
    hub = use(monkeypatch, {target: checked(head, UNIT, statuses=(own,)), commit("checks", "ref=feature"): NOT_KEPT})

    async def body(env: Env) -> None:
        result = await run(env, "github.get_checks", ref="feature/x")
        assert result == {
            "sha": head,
            "state": "success",
            "check_runs": [UNIT],
            "statuses": [own],
            "truncated": False,
        }
        assert hub.calls == [target]
        assert github.paths() == []
        hub.answers[target] = checked(head, UNIT, RUNNING)
        assert (await run(env, "github.get_checks", ref="feature/x"))["state"] == "pending"
        assert (await run(env, "github.get_checks", ref="feature"))["state"] == "none"  # read at GitHub as before
        assert github.paths() == [
            f"GET /repos/{REPO}/commits/feature/check-runs",
            f"GET /repos/{REPO}/commits/feature/status",
        ]
        hub.answers[target] = {"kept": True, "head_sha": head, "check_runs": []}
        with pytest.raises(OperationFailed) as failed:
            await run(env, "github.get_checks", ref="feature/x")
        assert failed.value.code == "upstream_error"

    with_env(store_dsn, github, body)


def test_a_wait_for_checks_costs_no_request(store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    head = the_pull(github)["head"]["sha"]
    target = commit("checks", f"ref={head}")
    hub = use(monkeypatch, {target: [checked(head), checked(head, RUNNING), checked(head, UNIT)]})

    async def woken(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(events, "wait", woken)

    async def body(env: Env) -> None:
        result = await run(env, "github.get_checks", ref=head, wait_seconds=60)
        assert (result["state"], result["wait_ended"]) == ("success", "finished")
        assert hub.calls == [target] * 3
        assert github.paths() == []

    with_env(store_dsn, github, body)


def test_only_the_jobs_of_failed_runs_are_read(
    store_dsn: str, start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github: GitHub = start_github(world=actions_world())
    sha, _run = runs_of_feature(github)
    page_of = "https://github.example/octo-org/hello/actions/runs/"

    def entry(run_id: int, conclusion: str) -> dict[str, Any]:
        facts = {"name": "ci", "event": "push", "status": "completed", "run_attempt": 1}
        named = {"id": run_id, "conclusion": conclusion, "html_url": f"{page_of}{run_id}"}
        return {**facts, **named, "failed": conclusion == "failure"}

    answer = {"kept": True, "head_sha": sha, "total": 2, "runs": [entry(9001, "failure"), entry(9000, "success")]}
    hub = use(
        monkeypatch, {commit("actions/runs", "number=1"): answer, commit("actions/runs", "ref=feature"): NOT_KEPT}
    )

    async def body(env: Env) -> None:
        storage = PublicHost(github.url)  # the double names its public `https` host for the text of a log
        env.context.github_options = GitHubOptions(wall=github.clock, transport=storage)
        try:
            await read(env)
        finally:
            await storage.close()

    async def read(env: Env) -> None:
        kept = await run(env, "github.get_job_logs", number=1)
        api = [line for line in github.paths() if "/repos/" in line]
        jobs = f"GET /repos/{REPO}/actions"
        assert api == [f"{jobs}/runs/9001/jobs", f"{jobs}/jobs/7002/logs", f"{jobs}/jobs/7003/logs"]
        assert [found["id"] for found in kept["jobs"]] == [7002, 7003]
        assert (kept["head_sha"], len(kept["runs"]), kept["truncated"]) == (sha, 2, False)
        hub.answers[commit("actions/runs", "number=1")] = {**answer, "total": 3}
        assert (await run(env, "github.get_job_logs", number=1))["truncated"] is True
        before = len(github.paths())
        asked = await run(env, "github.get_job_logs", ref="feature")
        assert asked["jobs"] == kept["jobs"]
        assert f"{jobs}/runs/9000/jobs" in github.paths()[before:]  # every run's jobs, as before

    with_env(store_dsn, github, body)


def test_the_open_pull_requests_cost_no_request(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    def target(rest: str = "") -> str:
        paged = "&direction=desc&page=1&per_page=30"
        return f"/v1/device/github-mirror/{REPO}/pulls?{QUERY}{paged}{rest}"

    entry = {"number": 1, "title": "Feature", "draft": False, "author": "octo-user", "head": "feature", "base": "main"}
    entry.update(created_at="2026-12-26T20:00:00.000Z", updated_at="2026-12-26T20:01:00.000Z")
    hub = use(
        monkeypatch,
        {
            target(): {"kept": True, "next_page": 2, "pulls": [entry, {**entry, "head": "..bad"}]},
            target("&base=release%2Fx"): NOT_KEPT,
            target("&base=broken"): {"kept": True, "pulls": []},
        },
    )

    async def body(env: Env) -> None:
        env.context.config.github_web_url = "https://github.example"
        kept = await run(env, "github.list_pull_requests")
        assert github.paths() == []
        page = f"https://github.example/{REPO}/pull/1"
        assert kept == {
            "pull_requests": [{**entry, "state": "open", "url": page}],
            "next_page": 2,
            "truncated": True,  # the entry outside the contract is left out, as from GitHub
        }
        listing = f"GET /repos/{REPO}/pulls"
        await run(env, "github.list_pull_requests", base="release/x")
        assert github.paths() == [listing]
        asked = len(hub.calls)
        for other in ({"state": "all"}, {"sort": "updated"}):
            await run(env, "github.list_pull_requests", **other)
        assert (len(hub.calls), github.paths()) == (asked, [listing] * 3)
        with pytest.raises(OperationFailed) as failed:
            await run(env, "github.list_pull_requests", base="broken")
        assert failed.value.code == "upstream_error"

    with_env(store_dsn, github, body)


def test_without_a_hub_or_a_repository_name_no_hub_is_asked(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        ctx = context_for(env, "github.get_pull_request")
        monkeypatch.setattr(mirror, "runtime", lambda _context: None)
        async with settings_for(env.context).client(TOKEN) as client:
            asker = mirror.Asker(ctx, client)
            assert await mirror.pull(asker, REPO, 1) is None
            hub = use(monkeypatch, {})
            assert await mirror.pull(asker, "noslash", 1) is None
            assert await mirror.pull(asker, "/name", 1) is None
        assert hub.calls == []

    with_env(store_dsn, github, body)


def test_the_answers_of_these_tests_are_the_contract_s(github: GitHub) -> None:
    for name, answer in (
        ("pull", kept(github)),
        ("comments", page("comments", COMMENT)),
        ("reviews", page("reviews", REVIEW)),
        ("checks", checked("1" * 40, UNIT, RUNNING)),
    ):
        assert SCHEMAS.errors(f"api/device-github-mirror-{name}.response.json", answer) == []
