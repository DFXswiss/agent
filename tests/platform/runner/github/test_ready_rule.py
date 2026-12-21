"""ADR-1298 (owner order of 2026-12-15, after DFXswiss/agent#1290 was marked ready without any review of its head): no
path of the platform takes a pull request out of draft unless a valid Review 1 and a clean Review 2 comment of exactly
its current head exist - for every requester, an authorized agent's session included, also where the trusted
`.github/pr-guard.json` sets `lifecycle.auto_ready` (ADR-1905 withdrew `guard_owns_ready`).

One regression test per layer: the pre-check of `github.update_pull_request` and `github.create_pull_request` through
the operation pipeline against the GitHub double (`text_gate.ready_checked`, `text_gate.new_pull_draft`, the A38 guard's
real selection of the review comments: nothing of the guard replaced), the executor's check right before the mutation
(`pull_update.ready`), the GitHub client's refusal of every Ready request without a permit (`ready_shapes`,
`client.ReadyRefused`), the formal check of `web.request` and the hub's reader. The worked comments of
`examples/a38-review-comments.md` are the review comments."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from agent_hub.pulls import github_app
from agent_runner.github import (
    approval_policy,
    graphql_fields,
    ops,
    pull_update,
    ready_rule,
    ready_shapes,
    text_gate,
)
from agent_runner.github.client import (
    GitHubClient,
    GitHubError,
    RateGate,
    ReadyRefused,
    TextRefused,
    graphql_url,
    refused_here,
)
from agent_runner.github.label_names import DECODE_ROUNDS, MAX_DEPTH
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import web

from ..credentials.kit import Env
from .comment_texts import FIRST_RUN, SECOND_RUN, example
from .conftest import PUBLIC, REPO, TOKEN, GitHub
from .run10_kit import R10, refused, run10
from .run10_kit import world as run10_world
from .test_app_pipeline import mock_client
from .test_executors import fails, precheck_request, with_env
from .test_merge_reviews import FABLE, LIGHT, merge_base_into_head, policy

UPDATE = "github.update_pull_request"
READY = {"repo": REPO, "number": 1, "draft": False}


def repo(github: Any) -> Any:
    return github.double.world.repo("octo-org", "hello")


def drafted(github: Any) -> str:
    """Pull request #1 as a draft; its head."""
    repo(github).pulls[1].draft = True
    return str(repo(github).refs["refs/heads/feature"])


def post(github: Any, title: str, head: str, *, model: str | None = None) -> None:
    """A worked review comment of the opener `octo-user` for `head`, its Review 2 model replaced by `model`."""
    body = example(title, head)
    if model is not None:
        body = body.replace(FABLE, model).replace("Claude Fable 5.2", "Claude Opus 5.5")
    github.double.world.add_comment(repo(github), 1, body, "octo-user")


def push(github: Any, files: dict[str, str]) -> str:
    return str(github.double.world.add_commit({"repo": REPO, "branch": "feature", "commit": {"files": files}}))


def guarded(github: Any) -> None:
    """The trusted `.github/pr-guard.json` on the default branch gives Ready to the A38 guard
    (`lifecycle.auto_ready`)."""
    github.double.world.add_commit(
        {"repo": REPO, "branch": "main", "commit": {"files": {".github/pr-guard.json": json.dumps(LIGHT)}}}
    )


def message(op: Any) -> str:
    assert op.answer is not None
    return str(op.answer["error"]["message"])


def ready_code(op: Any) -> str:
    """The code of the Ready rule a refusal names (`ready_rule=<code>: ...`), with the pointer of the pre-check."""
    assert refused(op) == "rights_denied", op.answer
    text = str(op.answer["error"]["message"])
    assert text.startswith(ready_rule.PREFIX), text
    assert op.answer["error"].get("pointers") == ["/params/draft"], op.answer
    return text.split(":", 1)[0].removeprefix(ready_rule.PREFIX)


def no_mutation(github: Any) -> None:
    """No request of the run took a pull request out of draft (no GraphQL write reached the double)."""
    assert "POST /graphql" not in github.paths()


async def settled(r: R10) -> str:
    await r.ok.settings([REPO], protected=[])
    return await r.session()


# --- (a)-(e), (j): the pre-check through the pipeline --------------------------------------------------------------


def test_a_draft_without_reviews_or_with_review_1_only_stays_a_draft(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """(a) The incident (#1290): `draft: false` on a draft without any review comment of its head. (b) Review 1 only.
    The repository is one the approval policy does not serve: for Ready that means both reviews, never "allowed"."""
    github = start_github()
    head = drafted(github)

    async def body(r: R10) -> None:
        sid = await settled(r)
        op = await r.run(sid, UPDATE, READY)
        assert ready_code(op) == "review1_missing"
        assert repo(github).pulls[1].draft is True
        post(github, FIRST_RUN, head)
        op = await r.run(sid, UPDATE, READY, key="first")
        assert ready_code(op) == "review2_missing"
        assert "does not waive it here" in message(op)
        assert repo(github).pulls[1].draft is True
        no_mutation(github)
        # registered at the hub as a local rejection with its code (`operation.rejected` in the task and the audit)
        assert [(q["local_check"], q["error_code"]) for q in r.ok.hub.requests[-2:]] == [
            ("rejected", "rights_denied"),
            ("rejected", "rights_denied"),
        ]

    run10(store_dsn, github, tmp_path, body)


def test_reviews_of_an_older_head_do_not_let_a_draft_leave(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """(c) Review 1 and Review 2 name the head before a code change; also a head that only merged the base needs both
    reviews of exactly it (the carried-over Review 2 of ADR-1193 does not count here)."""
    github = start_github()
    old = drafted(github)
    post(github, FIRST_RUN, old)
    post(github, SECOND_RUN, old)
    push(github, {"src/app.py": "x = 3\n"})

    async def body(r: R10) -> None:
        sid = await settled(r)
        assert ready_code(await r.run(sid, UPDATE, READY)) == "review_head_mismatch"
        head = merge_base_into_head(github)
        post(github, FIRST_RUN, head)
        assert ready_code(await r.run(sid, UPDATE, READY, key="merged")) == "review_head_mismatch"
        assert repo(github).pulls[1].draft is True
        no_mutation(github)

    run10(store_dsn, github, tmp_path, body)


def test_both_reviews_of_the_head_let_the_draft_leave(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """(d) Review 1 and a clean Review 2 of exactly the head: the pre-check passes, the executor checks once more and
    sends the mutation under the rule's permit; the pull request is ready."""
    github = start_github()
    head = drafted(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head)

    async def body(r: R10) -> None:
        sid = await settled(r)
        op = await r.run(sid, UPDATE, READY)
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.result["draft"] is False
        assert repo(github).pulls[1].draft is False
        assert github.paths().count("POST /graphql") == 1

    run10(store_dsn, github, tmp_path, body)


def test_review_2_with_defects_or_of_another_model_keeps_the_draft(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 with any defect is no clean Review 2; where the approval policy's base names a model, a Review 2 of
    another model does not count (the merge's rule, ADR-1153)."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = drafted(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head, model="claude-opus-5-5")

    async def body(r: R10) -> None:
        sid = await settled(r)
        op = await r.run(sid, UPDATE, READY)
        assert ready_code(op) == "review2_model"
        assert FABLE in message(op)
        post(github, "Second review, defects that do not block the merge", head)
        assert ready_code(await r.run(sid, UPDATE, READY, key="defects")) == "review2_defects"
        assert repo(github).pulls[1].draft is True
        no_mutation(github)

    run10(store_dsn, github, tmp_path, body)


def test_a_finished_draft_of_a_repository_with_auto_ready_leaves_draft_through_the_session(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """(e) ADR-1905, the incident of #1893: the trusted `.github/pr-guard.json` sets `lifecycle.auto_ready` (as
    DFXswiss/agent's does), whose guard no longer runs. Red on the old state (`guard_owns_ready` even with both
    reviews): the session's `draft: false` is refused while a review of the head is missing, and passes - the mutation
    goes out once, under the rule's permit - once Review 1 and a clean Review 2 name exactly the head. Who asks is no
    condition; the reviews of the head are."""
    github = start_github()
    head = drafted(github)
    guarded(github)
    post(github, FIRST_RUN, head)

    async def body(r: R10) -> None:
        sid = await settled(r)
        assert ready_code(await r.run(sid, UPDATE, READY)) == "review2_missing"
        no_mutation(github)
        post(github, SECOND_RUN, head)
        op = await r.run(sid, UPDATE, READY, key="finished")
        assert op.state == "succeeded", op.answer
        assert repo(github).pulls[1].draft is False
        assert github.paths().count("POST /graphql") == 1
        assert "guard_owns_ready" not in ready_rule.CODES

    run10(store_dsn, github, tmp_path, body)


def timeline_event(kind: str, login: str, user_type: str, at: str) -> dict[str, Any]:
    return {"event": kind, "id": len(at), "created_at": at, "actor": {"login": login, "id": 7, "type": user_type}}


def test_a_person_s_draft_hold_keeps_a_finished_draft_before_the_mutation(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Review of f3570ce (ADR-1905): Ready respects a person's draft hold before it sends anything - with both reviews
    of the head, a person's `convert_to_draft` refuses `draft_hold` and nothing is mutated; the platform's own draft
    event (a bot) holds nothing, and a person's later Ready ends the hold."""
    github = start_github()
    head = drafted(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head)
    events = repo(github).timeline.setdefault(1, [])
    events.append(timeline_event("convert_to_draft", "dfx-agent[bot]", "Bot", "2026-12-21T10:00:00Z"))
    events.append(timeline_event("convert_to_draft", "a-person", "User", "2026-12-21T11:00:00Z"))

    async def body(r: R10) -> None:
        sid = await settled(r)
        op = await r.run(sid, UPDATE, READY)
        assert ready_code(op) == "draft_hold"
        assert "a-person at 2026-12-21T11:00:00Z" in message(op)
        assert repo(github).pulls[1].draft is True
        no_mutation(github)
        events.append(timeline_event("ready_for_review", "a-person", "User", "2026-12-21T12:00:00Z"))
        events.append(timeline_event("convert_to_draft", "dfx-agent[bot]", "Bot", "2026-12-21T12:30:00Z"))
        done = await r.run(sid, UPDATE, READY, key="released")
        assert done.state == "succeeded", done.answer
        assert repo(github).pulls[1].draft is False

    run10(store_dsn, github, tmp_path, body)


def test_the_hold_of_a_timeline() -> None:
    person = timeline_event("convert_to_draft", "p", "User", "t1")
    assert ready_rule.hold_of([]) == ("none", None)
    assert ready_rule.hold_of([person]) == ("held", "p at t1")
    assert ready_rule.hold_of([person, timeline_event("ready_for_review", "p", "User", "t2")]) == ("none", None)
    assert ready_rule.hold_of([{"event": "labeled"}, person]) == ("held", "p at t1")
    assert ready_rule.hold_of(["x"]) == ("unavailable", None)
    assert ready_rule.hold_of([{"event": "convert_to_draft", "actor": None}]) == ("unavailable", None)
    assert ready_rule.hold_of([{"event": "convert_to_draft", "actor": {"type": "User"}}]) == ("unavailable", None)
    assert ready_rule.refusal_text("draft_hold", note="p at t1").startswith("ready_rule=draft_hold: A person")


def test_the_platform_s_own_user_account_holds_nothing() -> None:
    """Review 1 of c14d006: a session that sets its own pull request back to draft through a user account (the task
    owner's connected account, type `User`) does not hold it - only another person's `convert_to_draft` does."""
    own = timeline_event("convert_to_draft", "machine-user", "User", "t3")  # account ID 7
    person = {
        **timeline_event("convert_to_draft", "a-person", "User", "t1"),
        "actor": {"login": "a-person", "id": 8, "type": "User"},
    }
    assert ready_rule.hold_of([own]) == ("held", "machine-user at t3")
    assert ready_rule.hold_of([own], frozenset({7})) == ("none", None)
    assert ready_rule.hold_of([person, own], frozenset({7})) == ("held", "a-person at t1")
    assert ready_rule.hold_of([own, person], frozenset({7})) == ("held", "a-person at t1")

    class Acting:
        account, bot_id = 7, None

    class App:
        account, bot_id = None, 77

    assert ready_rule.own_accounts(Acting()) == frozenset({7})  # type: ignore[arg-type]
    assert ready_rule.own_accounts(App()) == frozenset({77})  # type: ignore[arg-type]
    assert ready_rule.own_accounts(object()) == frozenset()  # type: ignore[arg-type]


def test_the_check_skips_the_draft_event_of_the_account_it_acts_as(monkeypatch: pytest.MonkeyPatch) -> None:
    """`check` passes the acting account to `hold_of`: the session's own `convert_to_draft` lets the rule go on to the
    reviews, and another person's still refuses `draft_hold` before them."""
    from agent_runner.github import automerge  # noqa: PLC0415 - the rule imports it the same way

    class Reached(Exception):
        pass

    class Client:
        account, bot_id = 7, None

        def __init__(self, events: list[Any]) -> None:
            self.events = events

        async def items(self, path: str) -> list[Any]:
            return self.events

    async def branches(*_args: Any) -> tuple[str, str]:
        return "develop", "main"

    async def need(*_args: Any) -> Any:
        raise Reached

    monkeypatch.setattr(automerge, "_branches", branches)
    monkeypatch.setattr(ready_rule, "need_of", need)
    pull = {"head": {"sha": "a" * 40, "ref": "f"}, "node_id": "PR_x", "base": {"ref": "develop", "repo": {}}}
    own = timeline_event("convert_to_draft", "machine-user", "User", "t3")
    with pytest.raises(Reached):
        asyncio.run(ready_rule.check(Client([own]), REPO, 1, pull))  # type: ignore[arg-type]
    other = {**own, "actor": {"login": "a-person", "id": 8, "type": "User"}}
    with pytest.raises(ready_rule.Denied) as caught:
        asyncio.run(ready_rule.check(Client([other]), REPO, 1, pull))  # type: ignore[arg-type]
    assert caught.value.code == "draft_hold"


def test_a_timeline_that_does_not_read_keeps_the_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    """A timeline GitHub refuses (403/404) is `draft_hold_unavailable`; another failure is raised as itself."""

    class Client:
        def __init__(self, error: GitHubError) -> None:
            self.error = error

        async def items(self, path: str) -> list[Any]:
            raise self.error

        async def request(self, method: str, path: str, **_: Any) -> Any:
            raise AssertionError(path)

    pull = {"head": {"sha": "a" * 40, "ref": "f"}, "node_id": "PR_x", "base": {"ref": "develop", "repo": {}}}

    async def branches(*_args: Any) -> tuple[str, str]:
        return "develop", "main"

    from agent_runner.github import automerge  # noqa: PLC0415 - the rule imports it the same way

    monkeypatch.setattr(automerge, "_branches", branches)
    for status, kind in ((403, "forbidden"), (404, "not_found")):
        with pytest.raises(ready_rule.Denied) as caught:
            asyncio.run(ready_rule.check(Client(GitHubError(kind, status=status)), REPO, 1, pull))  # type: ignore[arg-type]
        assert caught.value.code == "draft_hold_unavailable"
    with pytest.raises(GitHubError):
        asyncio.run(ready_rule.check(Client(GitHubError("server_error", status=502)), REPO, 1, pull))  # type: ignore[arg-type]


def test_a_policy_that_does_not_load_refuses(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(j) A fact that does not read refuses: an approval policy that does not load is `review_unreadable`."""
    broken = tmp_path / "broken.json"
    broken.write_text("{", "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", broken)
    github = start_github()
    head = drafted(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head)

    async def body(r: R10) -> None:
        sid = await settled(r)
        assert ready_code(await r.run(sid, UPDATE, READY)) == "review_unreadable"
        no_mutation(github)

    run10(store_dsn, github, tmp_path, body)


def test_comments_that_do_not_read_refuse(store_dsn: str, github: GitHub) -> None:
    """(j) The comments of the pull request do not read (GitHub answers 500): the pre-check refuses
    (`upstream_error`) and the executor refuses too; nothing is marked ready."""
    head = drafted(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head)

    async def body(env: Env) -> None:
        comments = "GET /repos/{owner}/{repo}/issues/{number}/comments"
        github.faults({"route": comments, "kind": "error", "status": 500, "times": 100})
        with pytest.raises(CheckFailed) as failed:
            await PRECHECKS[UPDATE](precheck_request(env, UPDATE, READY))
        assert (failed.value.code, failed.value.message) == ("upstream_error", text_gate.READY_UNREADABLE)
        executed = await fails(env, UPDATE, READY)
        assert executed.code in ("upstream_error", "rights_denied")
        assert repo(github).pulls[1].draft is True
        no_mutation(github)

    with_env(store_dsn, github, body)


def test_an_update_that_leaves_the_draft_as_it_is_is_not_judged(store_dsn: str, github: GitHub) -> None:
    """`draft: false` on a pull request that is no draft sends no mutation and reads no review; `draft: true` and a
    title alone are not judged either."""

    async def body(env: Env) -> None:
        found = await PRECHECKS[UPDATE](precheck_request(env, UPDATE, READY))
        assert found.dedupe == {}
        await PRECHECKS[UPDATE](precheck_request(env, UPDATE, {"repo": REPO, "number": 1, "draft": True}))
        assert not any("/comments" in line for line in github.paths())
        missing = await PRECHECKS[UPDATE](precheck_request(env, UPDATE, {**READY, "number": 99}))
        assert missing.dedupe == {}  # GitHub knows no such pull request: the update fails there

    with_env(store_dsn, github, body)


# --- (f): a new pull request is a draft ----------------------------------------------------------------------------


def test_a_new_pull_request_that_is_no_draft_is_refused(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """(f) `github.create_pull_request` with `draft` false - also from the workgroup's default `pr_draft_default`
    false - is refused before anything reaches GitHub; `draft` true passes."""
    github = start_github()
    params = {"repo": REPO, "head": "topic", "base": "main", "title": "Topic", "body": "Adds a page.", "draft": False}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], draft=False)
        sid = await r.session()
        op = await r.run(sid, "github.create_pull_request", {k: v for k, v in params.items() if k != "draft"})
        assert ready_code(op) == "new_pull_not_draft"
        op = await r.run(sid, "github.create_pull_request", params, key="explicit")
        assert ready_code(op) == "new_pull_not_draft"
        assert not any(line.startswith("POST") for line in github.paths())
        done = await r.run(sid, "github.create_pull_request", {**params, "draft": True}, key="draft")
        assert done.state == "succeeded", done.answer
        assert done.result is not None
        assert done.result["draft"] is True

    run10(store_dsn, github, tmp_path, body)


def test_new_pull_draft_is_pure() -> None:
    def request(op_type: str, params: dict[str, Any]) -> Any:
        return type("R", (), {"operation": type("O", (), {"type": op_type})(), "params": params})()

    text_gate.new_pull_draft(request("github.create_pull_request", {"draft": True}))
    text_gate.new_pull_draft(request(UPDATE, {"draft": False}))  # another type: not judged here
    for params in ({"draft": False}, {}, {"draft": "true"}):
        with pytest.raises(CheckFailed) as failed:
            text_gate.new_pull_draft(request("github.create_pull_request", params))
        assert failed.value.code == "rights_denied"
        assert str(failed.value.message).startswith("ready_rule=new_pull_not_draft: ")


# --- (g): the executor's check after the head moved ----------------------------------------------------------------


def test_the_create_executor_surfaces_the_clients_refusal(store_dsn: str, github: GitHub) -> None:
    """The executor of `github.create_pull_request` called without its pre-check (`draft` false): the GitHub client
    refuses the create before it is sent, and the operation fails `rights_denied` with
    `ready_rule=ready_not_permitted` and the log line `ready_refused`, never `upstream_error`."""

    async def body(env: Env) -> None:
        params = {"repo": REPO, "head": "topic", "base": "main", "title": "Topic", "body": "Adds a page."}
        failed = await fails(env, "github.create_pull_request", {**params, "draft": False})
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", ready_shapes.MESSAGE, False)
        logged = [line for line in env.context.log.getvalue().splitlines() if "ready_refused" in line]
        assert len(logged) == 1
        assert logged[0].endswith(" code=ready_not_permitted")
        assert not any(line.startswith("POST") for line in github.paths())

    with_env(store_dsn, github, body)


def test_the_executor_refuses_when_the_head_moved_after_the_pre_check(store_dsn: str, github: GitHub) -> None:
    """(g) The pre-check passed at the reviewed head; a new commit arrives before the executor runs: the executor reads
    the reviews of the new head right before the mutation and refuses, with the log line `ready_refused`."""
    head = drafted(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head)

    async def body(env: Env) -> None:
        await PRECHECKS[UPDATE](precheck_request(env, UPDATE, READY))  # passes at the reviewed head
        push(github, {"src/app.py": "x = 4\n"})
        failed = await fails(env, UPDATE, READY)
        assert failed.code == "rights_denied"
        assert str(failed.message).startswith("ready_rule=review_head_mismatch: ")
        written = env.context.log.getvalue().splitlines()
        logged = [line for line in written if line.startswith("runner.github ready_refused ")]
        assert len(logged) == 1
        assert logged[0].endswith(" pr=1 code=review_head_mismatch")
        assert repo(github).pulls[1].draft is True
        no_mutation(github)

    with_env(store_dsn, github, body)


# --- (h): the GitHub client refuses every Ready request without a permit -------------------------------------------


def client_for(github: Any) -> GitHubClient:
    return GitHubClient(
        api_url=github.url, web_url=PUBLIC, token=TOKEN, wall=github.clock, sleep=asyncio.sleep, gate=RateGate()
    )


ALIASED = (
    "mutation($id: ID!) { a: markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
)
SPACED = "mutation($id: ID!) {\n  MarkPullRequestReadyForReview  (input: {pullRequestId: $id}) { clientMutationId } }"


def test_the_client_sends_no_ready_request_without_a_permit(store_dsn: str, github: GitHub) -> None:
    """(h) A direct call of the mutation - also aliased, in another case, with whitespace, beside another mutation -
    never reaches GitHub without a permit of the Ready rule; nor does a permit of another pull request, a REST update
    with `draft` false or a REST create that is no draft. With the rule's permit the mutation goes out."""
    head = drafted(github)

    async def main() -> None:
        async with client_for(github) as client:
            pull = (await client.request("GET", f"/repos/{REPO}/pulls/1")).data
            node = pull["node_id"]
            for query in (pull_update.TO_READY, ALIASED, SPACED, pull_update.TO_DRAFT + ALIASED):
                with pytest.raises(ReadyRefused) as caught:
                    await client.graphql(query, {"id": node})
                assert caught.value.refusal == ready_shapes.MESSAGE
                assert not caught.value.retryable
            with pytest.raises(ReadyRefused):  # an inline node id instead of a variable
                await client.graphql(pull_update.TO_READY.replace("$id", f'"{node}"'), {})
            with pytest.raises(ReadyRefused):  # a query that only reads, sent as one
                await client.graphql_read(pull_update.TO_READY, {"id": node})
            with pytest.raises(ReadyRefused):  # GraphQL's create of a pull request that is no draft
                await client.graphql(CREATE, {"i": INPUT})
            for method, path, body in (
                ("PATCH", f"/repos/{REPO}/pulls/1", {"draft": False}),
                ("PATCH", f"/repos/{REPO.upper()}/pulls/1/", {"title": "x", "draft": None}),
                ("POST", f"/repos/{REPO}/pulls", {"title": "t", "head": "topic", "base": "main"}),
                ("POST", f"/repos/{REPO}/pulls", {"title": "t", "head": "topic", "base": "main", "draft": False}),
                # the form by the repository's ID (also where GitHub redirects a renamed repository)
                ("POST", "/repositories/77/pulls", {"title": "t", "head": "topic", "base": "main"}),
                ("POST", "/repositories/77/pulls/", {"title": "t", "head": "topic", "base": "main", "draft": "x"}),
                ("PATCH", "/repositories/77/pulls/1", {"draft": False}),
                ("POST", "/Repositories/77/%50ulls", {"title": "t"}),
                ("POST", f"/repos/{REPO}/pulls/1/..", {"title": "t"}),  # a dot segment back to the list
            ):
                with pytest.raises(ReadyRefused):
                    await client.request(method, path, body=body)
            # the query string goes out too: of the path, of an absolute URL and as `params`, in every decoding
            twice = quote(quote("mutation { markPullRequestReadyForReview(input: {}) { a } }", safe=""), safe="")
            for path, params in (
                ("/graphql?query=mutation%7BmarkPullRequestReadyForReview(input%3A%7B%7D)%7Ba%7D%7D", None),
                ("/graphql?query=mutation%7BCreatePullRequest(input%3A%7B%7D)%7Ba%7D%7D", None),
                (f"/graphql?query={twice}", None),
                ("/graphql", {"query": "mutation { markPullRequestReadyForReview(input: {}) { a } }"}),
                ("/graphql", {"query": "mutation { createPullRequest(input: {}) { a } }"}),
                ("/graphql", {"q": quote("mutation{createPullRequest}", safe="")}),
                (f"/repos/{REPO}/pulls/1", {"draft": "false"}),
                (f"/repos/{REPO}/pulls/1?Draft=0", None),
                ("/repositories/77/pulls/1", {"draft": 0}),
            ):
                with pytest.raises(ReadyRefused):
                    await client.request("PATCH" if "/pulls/" in path else "POST", path, body={}, params=params)
            with pytest.raises(ReadyRefused):
                await client.request("POST", "", body={}, url=f"{graphql_url(github.url)}?query={twice}")
            no_mutation(github)
            assert not any(line.startswith(("PATCH", "POST")) for line in github.paths())
            # a permit of another pull request lets nothing through
            other = ready_rule.Permit("PR_other", REPO, 2, ready_rule._SEAL)
            with ready_rule.permit(other), pytest.raises(ReadyRefused):
                await client.graphql(pull_update.TO_READY, {"id": node})
            with pytest.raises(ValueError, match=r"only from ready_rule\.check"):
                ready_rule.permit(ready_rule.Permit(node, REPO, 1)).__enter__()
            # the rule's own permit, after the rule passed (both reviews of the head)
            post(github, FIRST_RUN, head)
            post(github, SECOND_RUN, head)
            found = await ready_rule.check(client, REPO, 1, pull)
            assert (found.node_id, found.repo, found.number) == (node, REPO, 1)
            with ready_rule.permit(found):
                await client.graphql(pull_update.TO_READY, {"id": node})
            assert ready_shapes.PERMIT.get() == frozenset()  # only for the block
            assert repo(github).pulls[1].draft is False
            # a REST create asked as a draft goes out
            created = await client.request(
                "POST", f"/repos/{REPO}/pulls", body={"title": "t", "head": "topic", "base": "main", "draft": True}
            )
            assert created.data["draft"] is True

    asyncio.run(main())
    assert github.failures() == []


INLINE = 'mutation{markpullrequestreadyforreview(input:{pullRequestId:"PR_1"}){clientMutationId}}'
"""The mutation in lower case, with its node id inline instead of in `variables`."""


CREATE = "mutation($i: CreatePullRequestInput!) { createPullRequest(input: $i) { pullRequest { number isDraft } } }"
"""GitHub's `createPullRequest` with its input object in `variables`."""
CREATE_INLINE = (
    'mutation { p: CreatePullRequest ( input: {repositoryId: "R", baseRefName: "main", headRefName: "h"%s} )'
    " { clientMutationId } }"
)
"""`createPullRequest` with an alias, another case and whitespace, its input inline (`%s`: more input fields)."""
CREATE_VAR = 'mutation($d: Boolean!) { createPullRequest(input: {repositoryId: "R", draft: $d}) { clientMutationId } }'
"""`createPullRequest` with `draft` as a scalar variable `$d`."""
INPUT = {"repositoryId": "R", "baseRefName": "main", "headRefName": "h", "title": "t"}
DRAFTED = {"i": {**INPUT, "draft": True}}
TWO = CREATE + CREATE_INLINE % ""
"""Two creates in one query, only one of them a draft (with `DRAFTED`)."""
BOTH = CREATE_INLINE % "" + pull_update.TO_READY
"""A create that is no draft beside the Ready mutation: never permitted, whatever permit names the pull request."""
HIDDEN = "mutation($i:CreatePullRequestInput!){ # open\n createPullRequest(input:$i){pullRequest{id}} }"
"""Review 1's finding: a comment before the create (it hid the call from the earlier field reading)."""
FAKE_DRAFT = 'mutation { createPullRequest(input: {repositoryId: "R"}) { clientMutationId } } # draft: true'
"""A `draft: true` that is only a comment."""
UNUSED = 'mutation($d: Boolean = true) { createPullRequest(input: {repositoryId: "R"}) { clientMutationId } }'
"""A draft variable that no input uses."""
QUOTED = 'mutation { # say "hi\n createPullRequest(input: {repositoryId: "R", draft: true}) { clientMutationId } }'
"""A quote in a comment, which pairs wrongly with the literals after it."""
NAMED = {"b": "createPullRequest"}
"""The mutation's name in `variables` only: web.request refuses it too (every decoded text)."""
READY_HIDDEN = 'mutation { # "\n markPullRequestReadyForReview(input: {pullRequestId: "PR_1"}) { clientMutationId } }'
"""The Ready mutation after a comment with a quote: still found on the raw text."""


def test_the_ids_of_a_graphql_ready_request() -> None:
    """Every text of the variables at any depth - also inside lists and tuples - and every string literal of the
    query."""
    body = {"query": INLINE, "variables": {"a": ["PR_2", ("PR_3", {"b": "PR_4"})], "n": 1}}
    found = ready_shapes.shape("POST", "/graphql", body)
    assert found == ready_shapes.Shape("graphql", frozenset({"PR_1", "PR_2", "PR_3", "PR_4"}))


def test_a_ready_refusal_of_the_client_is_rights_denied() -> None:
    failed = ops.failure(ReadyRefused(ready_shapes.MESSAGE))
    assert (failed.code, failed.message, failed.retryable) == ("rights_denied", ready_shapes.MESSAGE, False)


@pytest.mark.parametrize(
    ("method", "path", "body", "kind"),
    [
        ("POST", "/graphql", {"query": pull_update.TO_READY, "variables": {"id": "PR_1"}}, "graphql"),
        ("POST", "/api/graphql", {"query": INLINE}, "graphql"),
        ("POST", "/api/v3/repos/o/r/pulls", {"title": "t"}, "create"),
        ("POST", "/repos/o/r/pulls", None, "create"),
        ("PATCH", "/repos/o/r/pulls/7", {"draft": False}, "update"),
        ("PUT", "/repos/o/r/pulls/7//", {"draft": 0}, "update"),
        ("POST", "/repositories/123/pulls", {"title": "t"}, "create"),
        ("POST", "/api/v3/repositories/123/pulls/?x=1", {"title": "t", "draft": False}, "create"),
        ("PUT", "/repos/o/r/pulls", {"title": "t"}, "create"),  # any write to the list
        ("POST", "//repos//o//r//PULLS", {"title": "t"}, "create"),
        ("POST", "/repos/o/r/%2570ulls", {"title": "t"}, "create"),  # escaped twice
        ("PATCH", "/repositories/123/pulls/7", {"draft": False}, "update"),
        ("PATCH", "/repos/o/r/pulls/7/./", {"draft": None}, "update"),
        ("POST", "/graphql", [{"query": "query { viewer { login } }"}, {"query": pull_update.TO_READY}], "graphql"),
        ("POST", "/graphql", {"query": READY_HIDDEN}, "graphql"),
        # every GraphQL write that names createPullRequest: the platform opens pull requests over REST only
        ("POST", "/graphql", {"query": CREATE, "variables": {"i": INPUT}}, "create"),
        ("POST", "/graphql", {"query": HIDDEN, "variables": {"i": INPUT}}, "create"),
        ("POST", "/graphql", {"query": FAKE_DRAFT}, "create"),
        ("POST", "/graphql", {"query": UNUSED, "variables": {"d": True}}, "create"),
        ("POST", "/graphql", {"query": QUOTED}, "create"),
        ("POST", "/graphql", {"query": "mutation { a } # createPullRequest"}, "create"),  # named in a comment only
        ("POST", "/graphql", {"query": CREATE, "variables": DRAFTED}, "create"),  # also as a draft
        ("POST", "/graphql", {"query": CREATE_INLINE % ", draft: true"}, "create"),
        ("POST", "/graphql", {"query": CREATE_VAR, "variables": {"d": True}}, "create"),
        ("POST", "/graphql", {"query": 'mutation { addComment(input: {body: "createPullRequest"}) { a } }'}, "create"),
        ("POST", "/graphql", {"query": CREATE, "variables": {"i": {**INPUT, "draft": False}}}, "create"),
        ("POST", "/graphql", {"query": CREATE, "variables": {"i": {**INPUT, "draft": "true"}}}, "create"),
        ("POST", "/api/graphql", {"query": CREATE_INLINE % ""}, "create"),
        ("POST", "/graphql", {"query": CREATE_INLINE % ", draft: false"}, "create"),
        ("POST", "/graphql", {"query": CREATE_INLINE % ', title: "draft: true"'}, "create"),  # a literal is no field
        ("POST", "/graphql", {"query": CREATE_VAR, "variables": {"d": False}}, "create"),
        ("POST", "/graphql", {"query": CREATE_VAR, "variables": {}}, "create"),
        ("POST", "/graphql", {"query": TWO, "variables": DRAFTED}, "create"),
        ("POST", "/graphql", [{"query": pull_update.TO_DRAFT}, {"query": CREATE, "variables": {"i": INPUT}}], "create"),
        ("POST", "/graphql", {"query": BOTH, "variables": {"id": "PR_1"}}, "create"),
    ],
)
def test_the_shapes_of_a_ready_request(method: str, path: str, body: Any, kind: str) -> None:
    found = ready_shapes.shape(method, path, body)
    assert found is not None
    assert found.kind == kind
    assert ready_shapes.refusal(method, path, body) == ready_shapes.MESSAGE


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/repos/o/r/pulls/7", None),
        ("POST", "/graphql", {"query": pull_update.TO_DRAFT, "variables": {"id": "PR_1"}}),
        ("POST", "/graphql", {"query": "mutation { addComment }", "variables": {"body": "markPullRequestReadyFor"}}),
        ("POST", "/repos/o/r/pulls", {"title": "t", "draft": True}),
        ("PATCH", "/repos/o/r/pulls/7", {"title": "markPullRequestReadyForReview", "draft": True}),
        ("PATCH", "/repos/o/r/pulls/7", {"body": "text"}),
        ("POST", "/repos/o/r/pulls/7/reviews", {"event": "COMMENT"}),
        ("POST", "/repos/o/r/issues/7/comments", {"body": "x"}),
        # a GraphQL write whose query does not name it (the name in variables only is judged by web.request)
        ("POST", "/graphql", {"query": "mutation($b: String!) { addComment(input: {body: $b}) { a } }"}),
    ],
)
def test_other_requests_are_no_ready_request(method: str, path: str, body: Any) -> None:
    assert ready_shapes.shape(method, path, body) is None
    assert ready_shapes.refusal(method, path, body) is None


def test_the_query_string_of_a_write_is_judged() -> None:
    """`query_refusal`, the one check of the client and of `web.request`: a write's query names neither mutation and
    sends no `draft` other than `true` on a path of pull requests; reads and other queries pass."""
    refused = ready_shapes.query_refusal
    assert refused("POST", "/graphql", "query=mutation%7BmarkPullRequestReadyForReview%7D") == ready_shapes.MESSAGE
    assert refused("POST", "/graphql", "a=1;q=createpullrequest") == ready_shapes.MESSAGE
    assert refused("PATCH", "/repositories/1/pulls/2", "draft=no") == ready_shapes.MESSAGE
    assert refused("POST", "/x", "%" + "25" * 9 + "41") == ready_shapes.MESSAGE  # escaped past the decoding rounds
    assert refused("GET", "/graphql", "query=markPullRequestReadyForReview") is None  # a read
    assert refused("POST", "/graphql", "") is None
    assert refused("PATCH", "/repos/o/r/pulls/2", "draft=true&per_page=1") is None
    assert refused("POST", "/repos/o/r/issues/2/comments", "draft=false") is None  # no path of pull requests


def test_a_permit_lets_exactly_its_pull_request_through() -> None:
    mutation = {"query": pull_update.TO_READY, "variables": {"id": "PR_1"}}
    permit = frozenset({"PR_1", ready_shapes.pull_key("O/R", 7)})
    assert ready_shapes.permitted(ready_shapes.Shape("graphql", frozenset({"PR_1"})), permit)
    assert not ready_shapes.permitted(ready_shapes.Shape("graphql", frozenset({"PR_1", "PR_2"})), permit)
    assert not ready_shapes.permitted(ready_shapes.Shape("graphql", frozenset()), permit)
    assert not ready_shapes.permitted(ready_shapes.Shape("create", frozenset()), permit)
    token = ready_shapes.PERMIT.set(permit)
    try:
        assert ready_shapes.refusal("POST", "/graphql", mutation) is None
        assert ready_shapes.refusal("PATCH", "/repos/o/r/pulls/7", {"draft": False}) is None
        assert ready_shapes.refusal("PATCH", "/repos/o/r/pulls/8", {"draft": False}) == ready_shapes.MESSAGE
        # the same pull request by the repository's ID is a path no permit names
        assert ready_shapes.refusal("PATCH", "/repositories/9/pulls/7", {"draft": False}) == ready_shapes.MESSAGE
        # ids in a list of the variables, at any depth: every one must be permitted
        listed = {"query": pull_update.TO_READY, "variables": {"input": {"ids": ["PR_1", "PR_2"]}}}
        assert ready_shapes.refusal("POST", "/graphql", listed) == ready_shapes.MESSAGE
        assert ready_shapes.refusal("POST", "/graphql", {**listed, "variables": {"ids": ("PR_1",)}}) is None
        assert ready_shapes.refusal("POST", "/graphql", {**listed, "variables": {"ids": [["PR_1"], "PR_2"]}})
        assert ready_shapes.refusal("POST", "/repos/o/r/pulls", {"title": "t"}) == ready_shapes.MESSAGE
    finally:
        ready_shapes.PERMIT.reset(token)


SRC = Path(__file__).resolve().parents[4] / "src"


def test_only_the_ci_controllers_release_code_obtains_a_release_permit() -> None:
    """The release permit (`ready_shapes.release_permit`, `release_create`) is taken in exactly one place of the code:
    `AppGitHub.open_release`; a new caller has to change this test and say why (ADR-1298)."""
    callers = sorted(
        f"{path.relative_to(SRC)}:{name}"
        for path in SRC.rglob("*.py")
        if path.name != "ready_shapes.py"
        for name in ("release_permit(", "release_create(")
        if name in path.read_text("utf-8")
    )
    assert callers == ["agent_runner/ci/github.py:release_create(", "agent_runner/ci/github.py:release_permit("]
    source = (SRC / "agent_runner/ci/github.py").read_text("utf-8")
    opened = source.index("    async def open_release(")
    following = source.index("\n    async def ", opened + 1)
    assert source.count("release_permit(") == source.count("release_create(") == 1
    assert opened < source.index("release_permit(") < source.index("release_create(") < following


def test_the_graphql_endpoint_is_judged_by_its_url() -> None:
    assert graphql_url("https://ghe.example/api/v3") == "https://ghe.example/api/graphql"
    # whitespace inside counts as none (fail closed), case does not matter
    assert ready_shapes.names_ready("mutation { m a r k PullRequestReadyForReview }") is True
    assert ready_shapes.names_ready("mutation {\tMARKpullRequestReadyForReview\n}") is True
    assert ready_shapes.names_ready("mutation { convertPullRequestToDraft }") is False


# --- (i): web.request and the hub's reader -------------------------------------------------------------------------


GH = "https://api.github.com"


def web_params(method: str, url: str, body: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"item": "0193002d-0000-7000-8000-0000000000c3", "url": url, "method": method}
    if body is not None:
        params["body"] = body
    return params


@pytest.mark.parametrize(
    "params",
    [
        web_params("POST", f"{GH}/graphql", json.dumps({"query": pull_update.TO_READY, "variables": {"id": "PR_1"}})),
        web_params("POST", f"{GH}/graphql?query=mutation%7BmarkPullRequestReadyForReview%7D", "{}"),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": "mutation { MARKPULLREQUESTREADYFORREVIEW }"})),
        web_params("PATCH", f"{GH}/repos/o/r/pulls/7", json.dumps({"draft": False})),
        web_params("PATCH", f"{GH}/repos/o/r/%70ulls/7", json.dumps({"draft": False})),
        web_params("POST", "https://ghe.example/api/v3/repos/o/r/pulls", json.dumps({"title": "t", "head": "h"})),
        web_params("POST", f"{GH}/repos/o/r/pulls", "title=t"),
        web_params("POST", f"{GH}/repositories/123/pulls", json.dumps({"title": "t", "head": "h", "base": "b"})),
        web_params("POST", f"{GH}/repositories/123/pulls/?draft=true", json.dumps({"title": "t"})),
        web_params("PATCH", f"{GH}/repositories/123/pulls/7", json.dumps({"draft": False})),
        web_params("PATCH", f"{GH}/repos/o/r/pulls/7?draft=false", json.dumps({"title": "t"})),
        web_params("POST", f"{GH}/REPOSITORIES/123/%2570ulls", json.dumps({"title": "t"})),
        web_params("PUT", f"{GH}/repos/o/r/pulls/7/..", json.dumps({"title": "t"})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": CREATE, "variables": {"i": INPUT}})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": CREATE_INLINE % ", draft: false"})),
        web_params("POST", f"{GH}/graphql", json.dumps([{"query": CREATE_VAR, "variables": {"d": False}}])),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": HIDDEN, "variables": {"i": INPUT}})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": "mutation($b:String!){a(b:$b)}", "variables": NAMED})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": FAKE_DRAFT})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": UNUSED, "variables": {"d": True}})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": QUOTED})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": READY_HIDDEN})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": CREATE, "variables": DRAFTED})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": CREATE_INLINE % ", draft: true"})),
        web_params("POST", f"{GH}/graphql?query=mutation%7BcreatePullRequest(input%3A%7B%7D)%7D", "{}"),
    ],
)
def test_a_web_request_never_takes_a_pull_request_out_of_draft(params: dict[str, Any]) -> None:
    """(i) A request with a vault item never passes the Ready rule: refused in its formal check, on any host."""
    with pytest.raises(CheckFailed) as failed:
        web.check(params)
    assert failed.value.code == "rights_denied"
    assert failed.value.message == ready_shapes.MESSAGE


@pytest.mark.parametrize(
    "params",
    [
        web_params("GET", "https://api.github.com/repos/o/r/pulls/7"),
        web_params("POST", "https://api.github.com/repos/o/r/pulls", json.dumps({"title": "t", "draft": True})),
        web_params("PATCH", "https://api.github.com/repos/o/r/pulls/7", json.dumps({"title": "t"})),
        web_params("POST", "https://api.example.com/v1/items", json.dumps({"name": "x"})),
        web_params("POST", f"{GH}/graphql", json.dumps({"query": pull_update.TO_DRAFT, "variables": {"id": "PR_1"}})),
        web_params("POST", f"{GH}/repositories/123/pulls", json.dumps({"title": "t", "draft": True})),
        web_params("PATCH", f"{GH}/repositories/123/pulls/7", json.dumps({"title": "t"})),
    ],
)
def test_other_web_requests_pass_the_ready_check(params: dict[str, Any]) -> None:
    web.check(params)
    assert web.ready_refusal(params) is None


def test_a_web_request_whose_address_does_not_read_is_refused() -> None:
    """`check` refuses an address out of form first (`params_invalid`); `ready_refusal` on its own refuses it too."""
    params = web_params("POST", "http://api.github.com/repos/o/r/pulls", json.dumps({"draft": True}))
    with pytest.raises(CheckFailed) as failed:
        web.check(params)
    assert failed.value.code == "params_invalid"
    assert web.ready_refusal(params) == ready_shapes.MESSAGE


def test_the_hubs_reader_never_sends_the_mutation() -> None:
    app = github_app.GitHubApp.__new__(github_app.GitHubApp)

    async def main() -> None:
        with pytest.raises(ValueError, match="ADR-1298"):
            await app.graphql("mutation { markPullRequestReadyForReview(input: {}) { a } rateLimit { remaining } }")

    asyncio.run(main())


# --- writes whose path only ends in `pulls` are no pull request writes -----------------------------------------------


NOT_ROUTES = [
    ("PATCH", "/repos/o/r/git/refs/heads/x/pulls", {"sha": "a" * 40, "force": False}),
    ("DELETE", "/repos/o/r/git/refs/heads/x/pulls", None),
    ("PUT", "/repos/o/r/contents/a/pulls", {"message": "m", "content": "eA==", "draft": False}),
    ("PUT", "/repos/o/r/contents/repos/a/b/pulls", {"message": "m", "content": "eA=="}),
    ("DELETE", "/repos/o/r/labels/pulls", None),
    ("POST", "/repos/o/r/issues/1/pulls", {"title": "t"}),
    ("PATCH", "/repos/o/r/pulls/1/reviews", {"draft": False}),
    ("POST", "/repos/o/r/git/refs/heads/x/pulls?draft=false", {"sha": "a" * 40}),
]
"""Writes of a branch, a file, a label or a subresource whose path only ends in (or holds) `pulls`."""


@pytest.mark.parametrize(("method", "path", "body"), NOT_ROUTES)
def test_a_path_that_only_ends_in_pulls_is_no_route(method: str, path: str, body: Any) -> None:
    """Only a path that is as a whole a route of pull requests is judged (ADR-1298 decision 6): a branch `x/pulls`, a
    file `pulls`, a label `pulls` or a subresource go out as they are, also with `draft` in body or query."""
    plain, query = path.partition("?")[::2]
    assert ready_shapes.refusal(method, plain, body) is None
    assert ready_shapes.query_refusal(method, plain, query) is None
    assert ready_shapes.pull_routes(plain) == ([], False)


def test_the_client_sends_writes_whose_path_only_ends_in_pulls() -> None:
    """The client lets those writes go out (a recording transport stands in for GitHub, whose double has no routes for
    ref deletes, contents or labels), while the real routes are still refused before anything is sent."""
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    async def main() -> None:
        async with mock_client(handle) as client:
            for method, path, body in NOT_ROUTES:
                await client.request(method, path, body=body)
            for method, path, body in (
                ("POST", "/repos/o/r/pulls", {"title": "t"}),
                ("PATCH", "/repositories/7/pulls/1", {"draft": False}),
                ("PATCH", "/repos/o/r/git/../pulls/1", {"draft": False}),
            ):
                with pytest.raises(ReadyRefused):
                    await client.request(method, path, body=body)

    asyncio.run(main())
    assert sent == [f"{method} {path.partition('?')[0]}" for method, path, _body in NOT_ROUTES]


# --- a path still escaped after decoding counts as a create (fail closed) ---------------------------------------------


DEEP = "%" + "25" * (DECODE_ROUNDS + 1)
"""An escape that is still an escape after `label_names.DECODE_ROUNDS` decodings (also after one decoding more, as
`web.request` reads the path of its URL decoded)."""
ESCAPED = [f"/repos/o/r/{DEEP}41", f"/repos/o/r/{DEEP}70ulls", f"/repositories/7/{DEEP}70ulls/1"]


@pytest.mark.parametrize("path", ESCAPED)
def test_a_path_still_escaped_after_decoding_is_a_create(path: str) -> None:
    """`_rest`: a write whose path does not decode to the end is judged as a create, whatever it names: refused unless
    its body asks for a draft; no permit names `create:escaped`."""
    assert ready_shapes.pull_routes(path)[1] is True
    for body in ({"title": "t"}, {"draft": False}, None, "draft=true"):
        found = ready_shapes.shape("POST", path, body)
        assert found is not None
        assert found.kind == "create"
        assert "create:escaped" in found.ids
        assert ready_shapes.refusal("PATCH", path, body) == ready_shapes.MESSAGE
    assert ready_shapes.shape("POST", path, {"draft": True}) is None
    token = ready_shapes.PERMIT.set(frozenset({ready_shapes.pull_key("o/r", 1), "create:escaped:other"}))
    try:
        assert ready_shapes.refusal("PATCH", path, {"draft": False}) == ready_shapes.MESSAGE
    finally:
        ready_shapes.PERMIT.reset(token)


@pytest.mark.parametrize("path", ESCAPED)
def test_a_draft_in_the_query_of_a_path_still_escaped_is_refused(path: str) -> None:
    """`query_refusal`: on a path that does not decode to the end, `draft` with anything but `true` is refused."""
    assert ready_shapes.query_refusal("PATCH", path, "draft=false") == ready_shapes.MESSAGE
    assert ready_shapes.query_refusal("POST", path, "a=1&draft=0") == ready_shapes.MESSAGE
    assert ready_shapes.query_refusal("POST", path, "draft=true") is None
    assert ready_shapes.query_refusal("POST", path, "a=1") is None
    assert ready_shapes.query_refusal("GET", path, "draft=false") is None


def test_the_client_sends_nothing_on_a_path_still_escaped() -> None:
    """The client refuses such a write before anything is sent."""
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    async def main() -> None:
        async with mock_client(handle) as client:
            for path in ESCAPED:
                with pytest.raises(ReadyRefused):
                    await client.request("POST", path, body={"title": "t"})
                with pytest.raises(ReadyRefused):
                    await client.request("PATCH", path, body={"title": "t"}, params={"draft": "false"})

    asyncio.run(main())
    assert sent == []


@pytest.mark.parametrize("path", ESCAPED)
@pytest.mark.parametrize("body", [json.dumps({"title": "t"}), json.dumps({"draft": False}), "title=t", "[1]"])
def test_a_web_request_to_a_path_still_escaped_is_refused(path: str, body: str) -> None:
    """`web.check`: the same path in a web request is refused, with a JSON body and with one that is no JSON object."""
    with pytest.raises(CheckFailed) as failed:
        web.check(web_params("POST", f"{GH}{path}", body))
    assert failed.value.code == "rights_denied"
    assert failed.value.message == ready_shapes.MESSAGE


def test_web_refusal_judges_a_path_still_escaped() -> None:
    """`web_refusal` on its own: the escaped path with a body that is no JSON object, with a JSON object without a
    draft, and with `draft` false in its query is refused; a draft whose texts read passes. A path still escaped also
    counts as a GitHub GraphQL endpoint (`github_graphql`, fail closed), so there a body whose decoded texts do not read
    to the end (`texts` None) is refused too (Review 2 at acc9a178)."""
    path, drafted = ESCAPED[1], json.dumps({"draft": True})
    assert ready_shapes.web_refusal("POST", path, "title=t", None) == ready_shapes.MESSAGE
    assert ready_shapes.web_refusal("POST", path, json.dumps({"title": "t"}), None) == ready_shapes.MESSAGE
    assert ready_shapes.web_refusal("POST", path, drafted, None, "draft=false") == ready_shapes.MESSAGE
    assert ready_shapes.web_refusal("POST", path, drafted, ["draft"]) is None
    assert ready_shapes.web_refusal("POST", path, drafted, None) == ready_shapes.MESSAGE


def test_a_client_refusal_is_raised_on_past_the_handlers_of_github_answers() -> None:
    """`refused_here`: a refusal the client made before sending (`TextRefused`, `ReadyRefused`) is no answer of GitHub;
    the handlers of `unprocessable` and `conflict` (`push`, `rebase`, `branches`, `actions`, `dispatch`, `fork`) raise
    it on."""
    assert refused_here(ReadyRefused(ready_shapes.MESSAGE))
    assert refused_here(TextRefused("body", "no"))
    assert not refused_here(GitHubError("unprocessable", message="Reference update failed"))
    assert not refused_here(GitHubError("conflict"))


def test_a_push_to_a_branch_named_pulls_works_end_to_end(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`github.push` of a branch `x/pulls` (`PATCH /repos/{r}/git/refs/heads/x/pulls`) reaches the double and moves the
    branch; a refusal of the client during a push reaches the session as `rights_denied`, never as a settled push.

    The parent of a `github.commit` is the branch's head at GitHub when it is made (`agent_runner.github.commit`), and
    a push compares the branch with the commit before it updates the ref (`agent_runner.github.push`, ADR-015): the
    second change is committed after the first push, so it is a fast-forward and the push reaches the ref update."""
    github = start_github(world=run10_world())
    patch = "PATCH /repos/octo-org/hello/git/refs/heads/x/pulls"

    async def body(r: R10) -> None:
        sid = await settled(r)
        made = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "x/pulls", "from": "main"})
        assert made.state == "succeeded", made.answer
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "x/pulls"})).state == "succeeded"
        work = r.guest.work(sid) / "repos" / "octo-org" / "hello"

        async def committed(index: int) -> tuple[str, str]:
            (work / "a.txt").write_text(f"change {index}\n")
            commit = await r.run(
                sid, "github.commit", {"repo": REPO, "branch": "x/pulls", "message": f"Change {index}."}
            )
            assert commit.state == "succeeded", commit.answer
            assert commit.result is not None
            return str(commit.result["commit_sha"]), str(commit.result["parent_sha"])

        first, _main = await committed(1)
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "x/pulls", "commit_sha": first})
        assert pushed.state == "succeeded", pushed.answer
        assert repo(github).refs["refs/heads/x/pulls"] == first
        assert patch in github.paths()
        second, parent = await committed(2)
        assert parent == first  # a fast-forward of the branch: the push gets past the compare to the ref update
        # a refusal of the client is raised on, past push's handling of GitHub's own `unprocessable`
        monkeypatch.setattr(ready_shapes, "refusal", lambda *_args: ready_shapes.MESSAGE)
        again = await r.run(sid, "github.push", {"repo": REPO, "branch": "x/pulls", "commit_sha": second})
        assert again.error_code == "rights_denied", again.answer
        assert repo(github).refs["refs/heads/x/pulls"] == first
        assert github.paths().count(patch) == 1  # the refused update never reached GitHub

    run10(store_dsn, github, tmp_path, body)


# --- the allowlist of GraphQL mutations (Review 2 at 3a6eed9d: `revertPullRequest`) -----------------------------------


REVERT = "mutation($i: RevertPullRequestInput!) { revertPullRequest(input: $i) { pullRequest { number } } }"
"""GitHub's `revertPullRequest`: it opens a pull request reverting a merged one, as GitHub opens it - not a draft."""
REVERTS: list[Any] = [
    {"query": REVERT, "variables": {"i": {"pullRequestId": "PR_1"}}},
    {"query": 'mutation { revertPullRequest(input: {pullRequestId: "PR_1", draft: true}) { clientMutationId } }'},
    {"query": 'mutation { # say "hi\n revertPullRequest(input: {pullRequestId: "PR_1"}) { clientMutationId } }'},
    {"query": 'mutation { r: RevertPullRequest ( input: {pullRequestId: "PR_1"} ) { clientMutationId } }'},
    [{"query": pull_update.TO_DRAFT, "variables": {"id": "PR_1"}}, {"query": REVERT, "variables": {"i": {}}}],
]
"""`revertPullRequest` with its input in variables, inline (also asking for a draft), after a comment with a quote,
aliased in another case with whitespace, and in a batch beside an allowed mutation."""
UNKNOWN = [
    'mutation { addStar(input: {starrableId: "R"}) { clientMutationId } }',
    'mutation { updatePullRequest(input: {pullRequestId: "PR_1", state: OPEN}) { clientMutationId } }',
    # beside an allowed one, in a second operation, and through a fragment spread at the top of the mutation
    pull_update.TO_DRAFT + ' mutation B { addStar(input: {starrableId: "R"}) { clientMutationId } }',
    'mutation { ...F } fragment F on Mutation { convertPullRequestToDraft(input: {pullRequestId: "x"}) { a } }',
    'mutation { ... on Mutation { convertPullRequestToDraft(input: {pullRequestId: "x"}) { a } } }',
    # texts the parser cannot classify: an open string, a keyword in another case, a character that does not lex
    'mutation { convertPullRequestToDraft(input: {pullRequestId: "x}) { a } }',
    'Mutation { convertPullRequestToDraft(input: {pullRequestId: "x"}) { a } }',
    "mutation { convertPullRequestToDraft(input: {pullRequestId: %}) { a } }",
    "mutation { convertPullRequestToDraft(input: {pullRequestId: $id}) { a }",
    "mutation M($id: ID!) @x( { convertPullRequestToDraft { a } }",
]
"""Mutations off the allowlist, or documents whose mutation fields cannot be read: refused, fail closed."""


def test_the_mutation_fields_are_read_as_graphql_reads_them() -> None:
    """`graphql_fields.mutation_fields`: aliases are read through, comments and strings name no field, queries and
    fragments add none; anything out of form is None."""
    fields = graphql_fields.mutation_fields
    assert fields(pull_update.TO_DRAFT) == ["convertPullRequestToDraft"]
    assert fields(pull_update.TO_READY) == ["markPullRequestReadyForReview"]
    hidden = 'mutation M { a: convertPullRequestToDraft(input: {pullRequestId: "addStar"}) @skip(if: false) { b } }'
    assert fields(hidden + " # addStar\n") == ["convertPullRequestToDraft"]
    block = 'mutation { convertPullRequestToDraft(input: {pullRequestId: """a \\""" } addStar"""}) { a } }'
    assert fields(block) == ["convertPullRequestToDraft"]
    assert fields("query Q($n: Int = 1) { viewer { login } } { a } fragment F on User { login }") == []
    assert fields("subscription { a } mutation { x y: z }") == ["x", "z"]
    assert fields("") == []
    broken = [
        *UNKNOWN[3:],
        *("{ a", "fragment F on { a }", "fragment F x T { a }", "fragment", "mutation { a: }", "mutation { a(b }"),
        *("mutation { a @ }", "mutation { a { b }", "mutation { a: 1 }", "query", "mutation @d(", "mutation"),
        *("mutation { a( } )", "mutation { a @d( } )", "mutation M(", "query Q x"),
    ]
    for text in broken:
        assert fields(text) is None, text


@pytest.mark.parametrize("body", REVERTS)
def test_revert_pull_request_is_refused_by_every_layer(body: Any) -> None:
    """`revertPullRequest` in any spelling is refused by the client's shape check and by `web.request` on any host;
    in a query string by `query_refusal`; never permitted."""
    found = ready_shapes.shape("POST", "/graphql", body)
    assert found is not None
    assert found.kind == "create"
    token = ready_shapes.PERMIT.set(frozenset({"PR_1", ready_shapes.pull_key("o/r", 1)}))
    try:
        assert ready_shapes.refusal("POST", "/graphql", body) == ready_shapes.MESSAGE
    finally:
        ready_shapes.PERMIT.reset(token)
    for url in (f"{GH}/graphql", "https://api.linear.app/graphql"):
        with pytest.raises(CheckFailed) as failed:
            web.check(web_params("POST", url, json.dumps(body)))
        assert failed.value.code == "rights_denied"
    assert ready_shapes.query_refusal("POST", "/graphql", "query=" + quote(REVERT, safe="")) == ready_shapes.MESSAGE
    assert ready_shapes.query_refusal("POST", "/graphql", "a=1;q=REVERT%20PullRequest") == ready_shapes.MESSAGE


@pytest.mark.parametrize("query", UNKNOWN)
def test_a_mutation_off_the_allowlist_is_refused(query: str) -> None:
    """`mutation_refusal`: on a GraphQL path (also one still escaped after decoding), also as a query of
    `graphql_read`; a REST body that names it goes out. `web.request` refuses it on a GitHub GraphQL endpoint and
    lets it out on a REST path of GitHub's API and on another service's GraphQL endpoint."""
    for path in ("/graphql", "/api/graphql", "/x/api/GraphQL/", "/%67raphql", f"/repos/o/r/issues/{DEEP}41"):
        assert ready_shapes.mutation_refusal("POST", path, {"query": query}) == ready_shapes.MESSAGE, path
    assert ready_shapes.mutation_refusal("POST", "/graphql", {"query": query}, reads=True) == ready_shapes.MESSAGE
    assert ready_shapes.mutation_refusal("POST", "/graphql", [{"query": query}]) == ready_shapes.MESSAGE
    assert ready_shapes.mutation_refusal("POST", "/repos/o/r/issues", {"query": query}) is None
    assert ready_shapes.mutation_refusal("GET", "/graphql", {"query": query}) is None
    for url in (f"{GH}/graphql", "https://ghe.example/api/graphql"):
        with pytest.raises(CheckFailed) as failed:
            web.check(web_params("POST", url, json.dumps({"query": query})))
        assert failed.value.code == "rights_denied", url
    for url in (f"{GH}/repos/o/r/issues", "https://ghe.example/api/v3/repos/o/r/issues"):
        web.check(web_params("POST", url, json.dumps({"title": "t", "body": query})))
    web.check(web_params("POST", "https://api.linear.app/graphql", json.dumps({"query": query})))


def test_what_the_allowlist_lets_through() -> None:
    """The mutations the runner sends, queries, a GraphQL write without a query, and a REST write - also one whose query
    text names a mutation - go out; a body whose queries do not read is refused on a GraphQL path only."""
    allowed = ready_shapes.mutation_refusal
    assert allowed("POST", "/graphql", {"query": pull_update.TO_DRAFT, "variables": {"id": "PR_1"}}) is None
    assert allowed("POST", "/graphql", {"query": pull_update.TO_READY, "variables": {"id": "PR_1"}}) is None
    batch = [{"query": "query { viewer { login } }"}, {"query": pull_update.TO_DRAFT}]
    assert allowed("POST", "/graphql", batch) is None
    assert allowed("POST", "/graphql", {"query": 'query { search(query: "permutation") { a } }'}, reads=True) is None
    assert allowed("POST", "/graphql", {"query": "query { viewer { login } }"}) is None
    assert allowed("POST", "/graphql", {"query": "{ a"}, reads=True) is None  # a read without the word: not parsed
    assert allowed("POST", "/graphql", {"body": "Fine."}) is None
    assert allowed("POST", "/graphql", None) is None
    assert allowed("POST", "/repos/o/r/issues", {"title": "mutation testing", "query": "label:bug"}) is None
    assert allowed("POST", "/repos/o/r/issues/1/comments", {"body": "x", "query": "mutation { addStar }"}) is None
    assert allowed("POST", "/repos/o/r/issues/1/labels", ["bug"]) is None
    assert allowed("POST", "/repos/o/graphql-tools/issues/1/labels", ["bug"]) is None
    for body in ({"query": 1}, [{"query": "query { a }"}, "x"], [{"query": None}, {"query": ["x"]}], "query=x"):
        assert allowed("POST", "/graphql", body) == ready_shapes.MESSAGE, body
    assert allowed("POST", "/repos/o/r/issues/1/labels", {"query": 1}) is None


def test_the_client_sends_only_the_mutations_of_the_allowlist() -> None:
    """The client refuses a mutation off the allowlist before anything is sent - through `graphql`, `graphql_read` and
    `request` to GraphQL's endpoint -, and sends the runner's own mutations with their real query constants
    (`TO_READY` only under the permit), its queries and a REST body that merely names a mutation."""
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["query"] if request.content else request.url.path)
        return httpx.Response(200, json={"data": {}})

    async def main() -> None:
        async with mock_client(handle) as client:
            for body in REVERTS:
                with pytest.raises(ReadyRefused):
                    await client.request("POST", "", body=body, url=graphql_url(client.api_url))
            for query in UNKNOWN:
                with pytest.raises(ReadyRefused):
                    await client.graphql(query, {})
                with pytest.raises(ReadyRefused):
                    await client.graphql_read(query, {})
                with pytest.raises(ReadyRefused):
                    await client.request("POST", "", body={"query": query}, url=graphql_url(client.api_url))
            assert sent == []
            await client.graphql(pull_update.TO_DRAFT, {"id": "PR_1"})
            token = ready_shapes.PERMIT.set(frozenset({"PR_1"}))
            try:
                await client.graphql(pull_update.TO_READY, {"id": "PR_1"})
            finally:
                ready_shapes.PERMIT.reset(token)
            await client.graphql_read("query { viewer { login } }", {})
            await client.request("POST", "/repos/o/r/issues", body={"title": "mutation testing", "query": UNKNOWN[0]})

    asyncio.run(main())
    assert sent == [pull_update.TO_DRAFT, pull_update.TO_READY, "query { viewer { login } }", UNKNOWN[0]]


def test_the_allowlist_names_every_mutation_the_runner_sends() -> None:
    """Every text constant of the runner that is a GraphQL mutation names only allowed fields, and the allowlist names
    nothing the runner does not send (`label_names.UNREADABLE` is a stand-in body that is judged, never sent)."""
    import ast  # noqa: PLC0415

    sent: set[str] = set()
    for path in (SRC / "agent_runner").rglob("*.py"):
        if path.name == "label_names.py":
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
            if text.startswith("mutation") and "{" in text:  # a document, not the word alone
                found = graphql_fields.mutation_fields(text)
                assert found is not None, f"{path}: {text}"
                sent.update(found)
    assert sent == ready_shapes.ALLOWED_MUTATIONS


def test_a_web_request_to_github_graphql_names_no_mutation_off_the_allowlist() -> None:
    """On a GitHub GraphQL endpoint (`api.github.com/graphql`, `/api/graphql` on any host, or a path still escaped
    after decoding) the word `mutation` outside the body's query texts, a body whose queries do not read, or a mutation
    off the allowlist is refused; queries and `convertPullRequestToDraft` pass there. Another service's GraphQL
    mutations (Linear's `commentCreate`) and a REST write that names the word - an issue comment about mutation
    testing - go out; the names that open or ready a pull request are refused on every host."""
    star = 'mutation { addStar(input: {starrableId: "R"}) { clientMutationId } }'
    linear = 'mutation { commentCreate(input: {issueId: "I", body: "Looks good"}) { success } }'
    create = 'mutation { createPullRequest(input: {repositoryId: "R"}) { clientMutationId } }'
    draft, ready, endpoint = pull_update.TO_DRAFT, pull_update.TO_READY, f"{GH}/graphql"
    for params in (
        web_params("POST", endpoint, json.dumps({"query": draft, "variables": {"m": "mutation"}})),
        web_params("POST", endpoint, "query=" + quote(star, safe="")),
        web_params("POST", endpoint, json.dumps([{"query": draft}, 1])),
        web_params("POST", endpoint, json.dumps({"query": ready, "variables": {"id": "PR_1"}})),
        web_params("POST", "https://API.github.com/graphql/", json.dumps({"query": star})),
        web_params("POST", "https://ghe.example/api/GraphQL", json.dumps({"query": star})),
        web_params("POST", f"https://api.GitHub.com/{DEEP}41", json.dumps({"q": "mutation"})),
        web_params("POST", "https://api.linear.app/graphql", json.dumps({"query": create})),
        web_params("POST", "https://api.linear.app/graphql", json.dumps({"query": linear, "v": ready_shapes.READY})),
    ):
        with pytest.raises(CheckFailed) as failed:
            web.check(params)
        assert failed.value.code == "rights_denied", params
    for params in (
        web_params("POST", endpoint, json.dumps({"query": draft, "variables": {"id": "PR_1"}})),
        web_params("POST", endpoint, json.dumps({"query": "query { viewer { login } }"})),
        web_params("POST", "https://api.linear.app/graphql", json.dumps({"query": linear})),
        web_params("POST", "https://ghe.example/graphql", json.dumps({"query": star})),
        web_params("POST", f"{GH}/repos/o/r/issues", json.dumps({"title": "t", "body": "a mutation test"})),
        web_params("POST", f"{GH}/repos/o/r/issues/1/comments", json.dumps({"body": "On mutation testing: fine."})),
        web_params("POST", "https://ghe.example/api/v3/repos/o/r/issues", json.dumps({"body": star})),
        web_params("POST", "https://hooks.example/api/x", json.dumps({"text": "mutation"})),
    ):
        web.check(params)
    assert ready_shapes.github_graphql("api.github.com", "/graphql") is True
    assert ready_shapes.github_graphql("ghe.example", "//api/./GRAPHQL/") is True
    assert ready_shapes.github_graphql("ghe.example", "/%61pi/graphql") is True
    assert ready_shapes.github_graphql("x.example", f"/{DEEP}41") is True
    assert ready_shapes.github_graphql("api.linear.app", "/graphql") is False
    assert ready_shapes.github_graphql("api.github.com", "/x/graphql") is False
    assert ready_shapes.github_graphql("ghe.example", "/x/api/graphql") is False
    starred = json.dumps({"query": star})
    assert ready_shapes.web_refusal("POST", "/graphql", starred, [star]) is None
    assert ready_shapes.web_refusal("POST", "/graphql", starred, [star], host=GH[8:]) is not None
    # texts that do not read are refused on any GraphQL path (Review 2 at ce0262a7)
    assert ready_shapes.web_refusal("POST", "/graphql", starred, None) is not None
    assert ready_shapes.web_mutation("{}", [], ["no word"]) is False


MERGE = 'mutation{mergePullRequest(input:{pullRequestId:"PR_1"}){clientMutationId}}'
"""A mutation off the allowlist (Review 2 at acc9a178)."""


def test_a_github_graphql_body_that_does_not_read_or_hides_a_mutation_is_refused() -> None:
    """Review 2 at acc9a178: on a GitHub GraphQL endpoint every query text of the strictly parsed body is classified,
    whatever the raw text names, and a body whose texts or JSON do not read to the end is refused (fail closed): the
    reviewer's body with a variable still escaped after the decoding rounds, a key twice, JSON nested too deep, and the
    keyword `mutation` in JSON escapes. A plain query and the allowlisted `convertPullRequestToDraft` still pass."""
    endpoint, deep = f"{GH}/graphql", "%" + "25" * (DECODE_ROUNDS + 1) + "41"
    nested: Any = "x"
    for _ in range(80):
        nested = [nested]
    escaped = json.dumps({"query": MERGE}).replace("mutation", "\\u006dutation")
    assert "mutation" not in escaped
    bodies = (
        json.dumps({"query": MERGE, "variables": {"x": deep}}),  # the reviewer's body
        '{"query": "query { viewer { login } }", "query": "' + MERGE.replace('"', '\\"') + '"}',  # a key twice
        json.dumps({"query": "query { viewer { login } }", "variables": {"x": nested}}),  # nested too deep
        escaped,  # the keyword in JSON escapes, nothing else escaped
        json.dumps({"query": "query { viewer { login } }", "variables": {"x": deep}}),  # a query, but unreadable texts
        json.dumps({"query": "{ a"}),  # a query text that cannot be classified
        "query=" + MERGE,  # no JSON
    )
    for body in bodies:
        with pytest.raises(CheckFailed) as failed:
            web.check(web_params("POST", endpoint, body))
        assert failed.value.code == "rights_denied", body
        assert ready_shapes.web_mutation(body, None, [body]) is True
    for body in (
        json.dumps({"query": "query { viewer { login } }", "variables": {"n": 1}}),
        json.dumps({"query": pull_update.TO_DRAFT, "variables": {"id": "PR_1"}}),
        "",
    ):
        web.check(web_params("POST", endpoint, body))
    # off GitHub's GraphQL endpoints (Review 2 at ce0262a7): a body that does not read to the end is refused on any
    # GraphQL path, a mutation off the allowlist in a body that reads goes out
    for body in bodies[:3]:
        with pytest.raises(CheckFailed) as failed:
            web.check(web_params("POST", "https://api.linear.app/graphql", body))
        assert failed.value.code == "rights_denied", body
    web.check(web_params("POST", "https://api.linear.app/graphql", bodies[3]))
    assert ready_shapes.web_mutation(escaped, [], [escaped]) is True
    assert ready_shapes.web_mutation(json.dumps({"query": "{ viewer { login } }"}), [], []) is False
    # Review 1 at c4d4716a: a body nested deeper than `label_names.MAX_DEPTH` is refused by its own depth, also when its
    # decoded texts were given as read; the same body nested within the bound passes
    deep = json.dumps({"query": "query { viewer { login } }", "variables": {"x": nested}})
    shallow: Any = "x"
    for _ in range(MAX_DEPTH - 3):
        shallow = [shallow]
    flat = json.dumps({"query": "query { viewer { login } }", "variables": {"x": shallow}})
    assert ready_shapes.web_mutation(deep, [], [deep]) is True
    assert ready_shapes.web_mutation(flat, [], [flat]) is False


def test_a_web_body_that_does_not_parse_or_hides_a_name_in_escapes_is_refused() -> None:
    """Review 2 at ce0262a7: a body nested too deep to parse is refused, not raised, on any path; on any GraphQL path
    of any host - also one `github_graphql` does not know, as `client.graphql_url` builds it for a configured API - a
    body that does not parse strictly is refused (an integer longer than Python reads, here beside the Ready mutation
    in JSON escapes); and on any path the names that open or ready a pull request are judged on the decoded strings of
    a parsed body, so JSON escapes hide none. A normal mutation of another service and a REST body that is no JSON
    still pass."""
    nested = "[" * 30_000 + "]" * 30_000
    hidden = 'mutation { \\u006darkPullRequestReadyForReview(input: {pullRequestId: \\"PR_1\\"}) { clientMutationId } }'
    huge = '{"query": "' + hidden + '", "n": ' + "9" * 5000 + "}"
    escaped = '{"query": "' + hidden + '"}'
    assert "markPullRequestReadyForReview" not in huge + escaped
    refused = [
        ("https://api.linear.app/graphql", nested),
        (f"{GH}/repos/o/r/issues", nested),
        ("https://api.example.com/v1/items", "[" * 70 + "]" * 70),  # parses, but deeper than MAX_DEPTH
        ("https://ghe.example/graphql", huge),
        ("https://api.linear.app/graphql", huge),
        ("https://ghe.example/graphql", escaped),
        ("https://api.linear.app/graphql", escaped),
        ("https://api.example.com/v1/items", escaped),  # a REST path: the decoded name is refused too
        ("https://api.example.com/v1/items", json.dumps({"k\\u0063reatePullRequest": 1}).replace("\\\\", "\\")),
    ]
    for url, body in refused:
        with pytest.raises(CheckFailed) as failed:
            web.check(web_params("POST", url, body))
        assert failed.value.code == "rights_denied", (url, body[:80])
    linear = 'mutation { commentCreate(input: {issueId: "I", body: "Looks good"}) { success } }'
    for url, body in (
        ("https://api.linear.app/graphql", json.dumps({"query": linear, "variables": {"n": 1}})),
        ("https://ghe.example/graphql", json.dumps({"query": linear})),
        ("https://api.example.com/v1/items", "name=x&n=" + "9" * 5000),  # no JSON on a REST path: judged as before
        ("https://api.example.com/v1/items", json.dumps({"name": "x", "tags": [["a"]]})),
    ):
        web.check(web_params("POST", url, body))
    assert ready_shapes.web_body("/graphql", nested, []) == (True, None)
    assert ready_shapes.web_body("/v1/items", "name=x", ["name=x"]) == (False, None)
    assert sorted(ready_shapes.body_strings({"a": ["b", {"c": 1}]})) == ["a", "b", "c"]
