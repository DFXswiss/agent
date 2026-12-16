"""ADR-1153 (owner decision of 2026-12-14): a merge never waives Review 2 or its fixes. `github.merge` through the
operation pipeline against the GitHub double, with the A38 guard's real selection of the review comments
(`agent_runner.github.review_rule`, nothing of the guard replaced): on a base whose approval policy asks for `a38`
reviews a merge needs Review 1 and Review 2 of exactly the head, Review 2 without any defect and of the model the base
names, for every opener - `one_review_authors` waives no Review 2 for a merge. The worked comments of
`examples/a38-review-comments.md` are the review comments."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.github.objects import Commit, Signature
from agent_doubles.github.repos import CheckRun, WorkflowRun
from agent_runner.github import approval_policy, automerge
from agent_runner.github.client import GitHubClient, RateGate

from .comment_texts import FIRST_RUN, SECOND_RUN, example
from .conftest import PUBLIC, REPO, TOKEN
from .run10_kit import R10, refused, run10

SHIPPED = json.loads(approval_policy.PATH.read_text("utf-8"))
BLOCKING = "Second review, defects that must be fixed"
NOT_BLOCKING = "Second review, defects that do not block the merge"
FABLE = "claude-fable-5-2"


def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, model: str | None = FABLE, reviews: str = "a38") -> None:
    """The shipped approval policy, serving the double's organization with `main` (the base of pull request #1) as a
    base that asks for `reviews`, naming `model` for Review 2."""
    base: dict[str, Any] = {"heads": "feature", "reviews": reviews, "merge": "agent"}
    if model is not None:
        base["review2_model"] = model
    data = {**SHIPPED, "repositories": ["octo-org/*"], "bases": {"main": base}}
    path = tmp_path / "approval-policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)


def repo(github: Any) -> Any:
    return github.double.world.repo("octo-org", "hello")


def head_of(github: Any) -> str:
    return str(repo(github).refs["refs/heads/feature"])


def post(github: Any, title: str, head: str, *, user: str = "octo-user", model: str | None = None) -> None:
    """A worked review comment for `head` by `user` (the opener by default), its Review 2 model replaced by `model`."""
    body = example(title, head)
    if model is not None:
        body = body.replace(FABLE, model).replace("Claude Fable 5.2", "Claude Opus 5.5")
    github.double.world.add_comment(repo(github), 1, body, user)


def push(github: Any, files: dict[str, str]) -> str:
    """A new commit on the pull request's branch; the new head."""
    return str(github.double.world.add_commit({"repo": REPO, "branch": "feature", "commit": {"files": files}}))


def merge(head: str) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "head_sha": head}


def message(op: Any) -> str:
    return str(op.answer["error"]["message"])


def refusal_code(op: Any) -> str:
    """The code of the review rule the refusal names (`review_rule=<code>: ...`)."""
    text = message(op)
    assert refused(op) == "rights_denied", op.answer
    assert text.startswith("review_rule="), text
    return text.split(":", 1)[0].removeprefix("review_rule=")


def test_a_merge_without_review_2_of_the_head_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        assert refusal_code(await r.run(sid, "github.merge", merge(head))) == "review1_missing"
        post(github, FIRST_RUN, head)
        op = await r.run(sid, "github.merge", merge(head), key="first")
        assert refusal_code(op) == "review2_missing"
        assert "does not waive Review 2" in message(op)
        assert repo(github).pulls[1].state == "open"
        post(github, SECOND_RUN, head)
        done = await r.run(sid, "github.merge", merge(head), key="both")
        assert done.state == "succeeded", done.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


TRUSTED = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": ["main"], "exclude": [], "default": "enforce"},
    "one_review_authors": ["octo-user"],
}


def test_an_opener_in_one_review_authors_is_refused_without_review_2(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The incident: the account that opens the platform's pull requests is listed in `one_review_authors` of the
    trusted `.github/pr-guard.json`. That waives no Review 2 for a merge - `review2_missing` until Review 2 of the
    head is there (ADR-1153)."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    github.double.world.add_commit(
        {"repo": REPO, "branch": "main", "commit": {"files": {".github/pr-guard.json": json.dumps(TRUSTED)}}}
    )
    head = head_of(github)
    post(github, FIRST_RUN, head)  # by the opener, `octo-user`

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert refusal_code(op) == "review2_missing"
        assert repo(github).pulls[1].state == "open"
        post(github, SECOND_RUN, head)
        done = await r.run(sid, "github.merge", merge(head), key="both")
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)


def test_reviews_of_an_older_head_do_not_count(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both reviews name the old head; a code change came after it (#947, #1137). A later change of `.md` files only
    keeps Review 1, as the A38 rule says (CONTRIBUTING.md "Ready for review" point 2); Review 2 must name exactly the
    merged head, the one rule of `github.merge` and auto-merge (#1228)."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    old = head_of(github)
    post(github, FIRST_RUN, old)
    post(github, SECOND_RUN, old)
    head = push(github, {"src/app.py": "x = 3\n"})

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        assert refusal_code(await r.run(sid, "github.merge", merge(head))) == "review_head_mismatch"
        post(github, FIRST_RUN, head)
        op = await r.run(sid, "github.merge", merge(head), key="first")
        assert refusal_code(op) == "review_head_mismatch"  # Review 2 still names the old head
        post(github, SECOND_RUN, head)
        docs = push(github, {"docs/notes.md": "notes\n"})
        op = await r.run(sid, "github.merge", merge(docs), key="docs")
        assert refusal_code(op) == "review_head_mismatch"  # Review 2 of the head before the `.md` change
        assert repo(github).pulls[1].state == "open"
        post(github, SECOND_RUN, docs)
        done = await r.run(sid, "github.merge", merge(docs), key="docs-reviewed")
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)


def test_a_review_2_whose_defects_are_false_is_no_review_2(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1228: `defects: false` is no count of defects (`false == 0` in Python): `github.merge` refuses it as it refuses
    a missing Review 2, the same rule auto-merge applies (`review_rule._counted`)."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = head_of(github)
    post(github, FIRST_RUN, head)
    github.double.world.add_comment(
        repo(github), 1, example(SECOND_RUN, head).replace('"defects":0', '"defects":false'), "octo-user"
    )

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert refusal_code(op) == "review2_missing"
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def merge_base_into_head(github: Any) -> str:
    """The base moves on with a code change and the pull request's branch merges it, nothing else (a head that only
    merged the base, `a38_head_class` `merge`); the new head."""
    found = repo(github)
    github.double.world.add_commit({"repo": REPO, "branch": "main", "commit": {"files": {"src/base.py": "y = 1\n"}}})
    base, head = found.branch("main"), found.branch("feature")
    when = Signature("Octo User", "octo@example.invalid", github.double.world.stamp())
    merged = Commit(found.merged_tree(base, head), (head, base), when, when, "Merge branch 'main' into feature")
    sha = found.objects.put_commit(merged)
    found.refs["refs/heads/feature"] = sha
    return str(sha)


def test_a_head_that_only_merged_the_base_needs_both_reviews_of_exactly_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision (ADR-1153): at exactly the head being merged, a Review 1 comment and a Review 2 comment exist and
    both name that head. The A38 guard carries a Review 2 over a head that only merged the base for Ready (ADR-1193,
    the reduced review); for a merge it does not count: refused `review_head_mismatch` until Review 2 names the new
    head."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    old = head_of(github)
    post(github, FIRST_RUN, old)
    post(github, SECOND_RUN, old)
    head = merge_base_into_head(github)
    post(github, FIRST_RUN, head)  # the reduced review's first run names exactly the new head

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert refusal_code(op) == "review_head_mismatch"
        assert repo(github).pulls[1].state == "open"
        post(github, SECOND_RUN, head)
        done = await r.run(sid, "github.merge", merge(head), key="both")
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)


def auto_merge_review2(github: Any, head: str) -> str:
    """Auto-merge's fact `review2` of `head` (`automerge.guard_sync` with the guard's real readers) as the merge account
    `octo-user` reads it, which is not the opener (`other-user`)."""

    async def read() -> str:
        async with GitHubClient(
            api_url=github.url, web_url=PUBLIC, token=TOKEN, wall=github.clock, sleep=asyncio.sleep, gate=RateGate()
        ) as client:
            api = automerge.FactsApi(client, asyncio.get_running_loop())
            return (await asyncio.to_thread(automerge.guard_sync, api, REPO, 1, head, {})).review2

    return asyncio.run(read())


def test_auto_merge_counts_no_review_2_carried_over_a_merge_of_the_base(
    start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same head for auto-merge: its fact `review2` is `missing` while Review 2 names only the head before the merge
    of the base, and `clean` once a Review 2 names exactly the new head."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    repo(github).pulls[1].user = "other-user"
    old = head_of(github)
    post(github, FIRST_RUN, old, user="other-user")
    post(github, SECOND_RUN, old, user="other-user")
    assert auto_merge_review2(github, old) == "clean"
    head = merge_base_into_head(github)
    post(github, FIRST_RUN, head, user="other-user")
    assert auto_merge_review2(github, head) == "missing"
    post(github, SECOND_RUN, head, user="other-user")
    assert auto_merge_review2(github, head) == "clean"


@pytest.mark.parametrize("title", [BLOCKING, NOT_BLOCKING])
def test_a_review_2_with_any_defect_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    """Also defects that "do not block the merge" (#1103): a merge never waives a fix."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = head_of(github)
    post(github, FIRST_RUN, head)
    post(github, title, head)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert refusal_code(op) == "review2_defects"
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_review_2_of_another_model_than_the_base_names_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1087: Review 2 ran with another model than the rules ask for; it does not count, and the refusal names the
    model. A base that names no model takes it."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = head_of(github)
    post(github, FIRST_RUN, head)
    post(github, SECOND_RUN, head, model="claude-opus-5-5")

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert refusal_code(op) == "review2_model"
        assert FABLE in message(op)
        policy(tmp_path, monkeypatch, model=None)
        done = await r.run(sid, "github.merge", merge(head), key="any")
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)


def test_a_base_without_a38_reviews_and_a_repository_the_policy_does_not_serve_keep_their_rules(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release pull requests (reviews `none`) keep their own rules; so does a repository outside the policy."""
    policy(tmp_path, monkeypatch, model=None, reviews="none")
    github = start_github()
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        done = await r.run(sid, "github.merge", merge(head))
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)


PR_CHECK = ".github/workflows/platform-pr-check.yml"
STATIC = ".github/workflows/platform-static.yml"
LIGHT = {
    **TRUSTED,
    "workflow_approval": {"enabled": True, "workflows": [PR_CHECK, STATIC]},
    "lifecycle": {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [PR_CHECK],
        "ignored_workflows": [],
        "required_checks": {PR_CHECK: ["check"]},
    },
}
"""This repository's light checks as its trusted `.github/pr-guard.json` names them: `check` of `platform-pr-check`
required, `static` of `platform-static` judged when it ran."""


def light(github: Any) -> None:
    """The trusted file with the light checks on the default branch; the platform's App reads the runs of GitHub
    Actions (its permission `actions`, as `github.get_job_logs` of ADR-552 needs it)."""
    github.double.world.installations[31].permissions["actions"] = "read"
    github.double.world.add_commit(
        {"repo": REPO, "branch": "main", "commit": {"files": {".github/pr-guard.json": json.dumps(LIGHT)}}}
    )


def ran(
    github: Any, head: str, path: str, job: str, conclusion: str | None, *, at: int, event: str = "workflow_dispatch"
) -> None:
    """A workflow run of `path` on `head` with its check run `job` (`conclusion` None: still running)."""
    world = github.double.world
    status = "completed" if conclusion is not None else "in_progress"
    name = path.rsplit("/", 1)[1].removesuffix(".yml")
    run = WorkflowRun(
        world.new_id(), name, head, "feature", event=event, status=status, conclusion=conclusion, created=at, path=path
    )
    repo(github).workflow_runs.append(run)
    repo(github).check_runs.append(CheckRun(world.new_id(), job, head, status, conclusion))


def light_code(op: Any) -> str:
    """The code of the light-check rule the refusal names (`checks_rule=<code>: ...`)."""
    assert op.answer is not None, (op.state, op.error_code, getattr(op, "result", None))
    assert refused(op) == "rights_denied", op.answer
    text = message(op)
    assert text.startswith("checks_rule="), text
    return text.split(":", 1)[0].removeprefix("checks_rule=")


def test_a_merge_needs_the_light_checks_of_the_head_with_the_default_criteria(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1203 merged at a head whose light check had failed: the workgroup asked for no green checks. Whatever its
    criteria say, a required light check without a run, a light check whose newest run failed or that still runs
    refuses (ADR-1153 decision 10)."""
    policy(tmp_path, monkeypatch, model=None, reviews="none")
    github = start_github()
    light(github)
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge(head))
        assert light_code(op) == "light_missing"
        assert f"{PR_CHECK}, check " in message(op)
        ran(github, head, PR_CHECK, "check", "success", at=1)
        ran(github, head, STATIC, "static", "failure", at=2)
        op = await r.run(sid, "github.merge", merge(head), key="failed")
        assert light_code(op) == "light_failed"
        assert STATIC in message(op)
        ran(github, head, STATIC, "static", None, at=3)
        assert light_code(await r.run(sid, "github.merge", merge(head), key="running")) == "light_pending"
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_cancelled_run_a_newer_run_replaced_does_not_count(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1203's superseded runs: an older run cancelled by the newer run of the same workflow on the same head is no
    result, the newest run decides; a newest run that was cancelled is no success."""
    policy(tmp_path, monkeypatch, model=None, reviews="none")
    github = start_github()
    light(github)
    head = head_of(github)
    ran(github, head, PR_CHECK, "check", "cancelled", at=1)
    ran(github, head, STATIC, "static", "cancelled", at=2)
    ran(github, head, PR_CHECK, "check", "cancelled", at=3)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        assert light_code(await r.run(sid, "github.merge", merge(head))) == "light_failed"
        ran(github, head, PR_CHECK, "check", "success", at=4)
        ran(github, head, STATIC, "static", "success", at=5)
        done = await r.run(sid, "github.merge", merge(head), key="newest")
        assert done.state == "succeeded", done.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_a_head_whose_path_starts_no_static_run_and_a_release_head_with_push_runs_merge(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`static` runs only for the paths it checks (ADR-863 point 3): a head without its run but with a green `check`
    merges. A release pull request's light checks are the push runs of its head commit (ADR-957): they count."""
    policy(tmp_path, monkeypatch, model=None, reviews="none")
    github = start_github()
    light(github)
    head = head_of(github)
    ran(github, head, PR_CHECK, "check", "success", at=1, event="push")

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        done = await r.run(sid, "github.merge", merge(head))
        assert done.state == "succeeded", done.answer

    run10(store_dsn, github, tmp_path, body)


def test_a_policy_that_does_not_load_refuses(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{", "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", broken)
    github = start_github()
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        assert refusal_code(await r.run(sid, "github.merge", merge(head))) == "review_unreadable"

    run10(store_dsn, github, tmp_path, body)
