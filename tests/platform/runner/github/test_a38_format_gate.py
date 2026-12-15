"""U-RUN-github A38 format gate (KONZEPT E-80): what the platform posts as an A38 text is the guard's format, in every
repository, adopter or not - a local CI report only when the guard's report gate accepts it (`a38_report`), a review
record only when the guard counts it (`a38`), no record title without its machine block and no A38 marker in a pull
request text or title (`text_rules`, `text_gate`); every check fails closed."""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_cli import a38_guard, readme_only
from agent_cli.a38 import report_outcome_lines, report_table_lines
from agent_cli.local_ci import BEGIN_MARK, END_MARK, parse_comment
from agent_runner.github import a38, a38_report, app, text_gate, text_rules
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations.extensions import CheckFailed

from ..credentials.kit import Env
from .test_a38 import AUTHOR, BASE, HEAD, REPO, GitHub, commit_at, context_for, fails, first_run_body, with_github
from .test_text_gate import GitHub as RuleGitHub
from .test_text_gate import passes
from .test_text_gate import with_github as with_rule_github

TRIGGER = (
    "First review with Review session 01a26682-36bf-7c29-82b3-dca572c3c591 on head 2e9d149e: no defects (one defect"
    " on 355b50d4 fixed).\n\n<details>\n<summary>Review 1</summary>\n\n- Provider: agent\n- Model: Review session"
    " 01a26682\n\n**Run 2, head 2e9d149e: no defects**\n</details>"
)
"""The comment of the trigger (shortened): a review record without its machine block, titled with trailing text."""


def policy() -> dict[str, Any]:
    return {
        "schema": "a38/v1",
        "standard": "A38",
        "documentation": "docs/a38.md",
        "mode": "enforce",
        "jobs": [
            {
                "id": "pytest",
                "name": "Pytest",
                "command": "pytest",
                "timeout_s": 600,
                "workflow": ".github/workflows/test.yml",
                "job": "pytest",
            }
        ],
        "exclusions": [],
    }


def report_body(*, result: str = "pass", exit_code: int = 0, head: str = HEAD) -> str:
    """A local CI report as `agent a38 run` writes it, for `REPO` at `head` on `BASE`, the changed file `src/a.py`."""
    payload = {
        "schema": "dfx-local-ci/v1",
        "repo": REPO,
        "head": head,
        "private": False,
        "recorded_at": "2026-09-05T12:00:00Z",
        "required": ["pytest"],
        "runs": [
            {
                "id": "pytest",
                "name": "Pytest",
                "command": "pytest",
                "result": result,
                "exit_code": exit_code,
                "duration_s": 1.0,
                "timeout_s": 600,
            }
        ],
    }
    block = f"{BEGIN_MARK}\n```json\n{json.dumps(payload)}\n```\n{END_MARK}\n"
    report = parse_comment(block)
    facts = "\n".join(report_outcome_lines(report, base_sha=BASE, changed_paths=["src/a.py"], omit_reason=None))
    table = "\n".join(report_table_lines(report))
    return f"EN: ready\n{facts}\n{table}\n{block}"


def file_answer(data: bytes) -> httpx.Response:
    content = base64.b64encode(data).decode("ascii")
    return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": content})


class ReportGitHub(GitHub):
    """`test_a38.GitHub` with the pull request as the guard reads it and the trusted A38 manifest on the base
    (`manifest` None: a repository that never adopted A38, no `.github` at all)."""

    def __init__(self, *, manifest: bytes | None = None) -> None:
        super().__init__()
        self.manifest = manifest
        self.files = httpx.Response(200, json=[{"status": "modified", "filename": "src/a.py"}])
        repository = {"full_name": REPO, "private": False, "default_branch": "develop"}
        self.pull = httpx.Response(
            200,
            json={
                "state": "open",
                "draft": True,
                "title": "T",
                "body": "B",
                "head": {"sha": HEAD, "ref": "feature", "repo": repository},
                "base": {"sha": BASE, "ref": "develop", "repo": repository},
                "user": {"id": AUTHOR, "login": "octo-user", "type": "User"},
            },
        )
        self.contents: httpx.Response | None = None
        self.committed: httpx.Response = commit_at("2026-09-01T00:00:00Z")
        self.review_md: httpx.Response | None = None
        self.comments: list[dict[str, Any]] = [review1()]

    def manifest_answer(self, request: httpx.Request) -> httpx.Response:
        if self.contents is not None:
            return self.contents
        assert request.url.params["ref"] == BASE
        if self.manifest is None:
            return httpx.Response(404, json={"message": "Not Found"})
        return file_answer(self.manifest)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        routes: dict[str, httpx.Response | None] = {
            f"/repos/{REPO}/contents/REVIEW.md": self.review_md,
            f"/repos/{REPO}/pulls/1/reviews": httpx.Response(200, json=[]),
            f"/repos/{REPO}/commits/{HEAD}": self.committed,
        }
        if request.method == "GET" and path == f"/repos/{REPO}/issues/1/comments":
            routes[path] = httpx.Response(200, json=self.comments)
        if path == f"/repos/{REPO}/contents/.github/a38.json":
            routes[path] = self.manifest_answer(request)
        found = routes.get(path)
        if found is None:
            return super().__call__(request)
        self.seen.append(f"GET {path}@{request.url.params.get('ref')}")
        return found


def review1(*, at: str = "2026-09-05T06:00:00Z", defects: int = 0) -> dict[str, Any]:
    """The Review 1 comment of the author on `HEAD`, posted at `at` (the report's run ended at 12:00)."""
    return {"id": 501, "created_at": at, "user": {"id": AUTHOR}, "body": first_run_body(defects=defects)}


def adopter(mode: str = "enforce") -> ReportGitHub:
    return ReportGitHub(manifest=json.dumps({**policy(), "mode": mode}).encode())


def comment(body: str) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "body": body}


# local CI reports (refusal class 2)


def test_a_report_the_guard_accepts_is_posted(store_dsn: str) -> None:
    github = adopter()

    async def body(env: Env) -> None:
        text = report_body()
        result = await EXECUTORS["github.comment"](context_for(env, comment(text)))
        assert result["comment_id"] == 77
        assert "a38" not in result
        assert github.posted == [text]
        assert f"GET /repos/{REPO}/contents/.github/a38.json@{BASE}" in github.seen

    with_github(store_dsn, github, body)


def test_a_report_the_guard_would_not_accept_is_not_posted(store_dsn: str) -> None:
    github = adopter()

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body(result="fail", exit_code=1)))
        assert (failed.code, failed.retryable) == ("params_invalid", False)
        assert str(failed.message).startswith(a38_report.REFUSED)
        stale = await fails(env, comment(report_body(head="c" * 40)))
        assert str(stale.message).startswith(a38_report.REFUSED)
        assert github.posted == []
        assert "runner.github a38_report" in env.log()
        assert "posted=false" in env.log()

    with_github(store_dsn, github, body)


def test_a_report_of_another_account_is_not_posted(store_dsn: str) -> None:
    github = adopter()
    github.user = httpx.Response(200, json={"id": AUTHOR + 1, "login": "someone-else"})

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert a38_report.NOT_THE_AUTHOR in str(failed.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("comments", "reason"),
    [
        ([], a38_guard.REVIEW1_MISSING),
        ([review1(defects=1)], a38_guard.REVIEW1_MISSING),
        ([review1(at="2026-09-05T13:00:00Z")], a38_guard.REVIEW1_LATER),
    ],
)
def test_a_report_out_of_order_with_review_1_is_not_posted(
    store_dsn: str, comments: list[dict[str, Any]], reason: str
) -> None:
    # the guard's order: the run starts after the defect-free Review 1 comment of exactly this head
    github = adopter()
    github.comments = comments

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert reason in str(failed.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_an_observe_manifest_does_not_check_the_order(store_dsn: str) -> None:
    github = adopter("observe")
    github.comments = []

    async def body(env: Env) -> None:
        text = report_body()
        await EXECUTORS["github.comment"](context_for(env, comment(text)))
        assert github.posted == [text]
        assert not any(seen.startswith(f"GET /repos/{REPO}/issues/1/comments") for seen in github.seen)

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("where", "reason"),
    [("review_md", "review rules unavailable"), ("committed", "review commit time unavailable")],
)
def test_an_unreadable_order_fact_refuses(store_dsn: str, where: str, reason: str) -> None:
    github = adopter()
    setattr(github, where, httpx.Response(403, json={"message": "Forbidden"}))

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert reason in str(failed.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_a_report_in_a_repository_without_the_a38_manifest_is_refused(store_dsn: str) -> None:
    # a non-adopter: no `.github/a38.json`, so no job set the report could be verified against (fail closed)
    github = ReportGitHub(manifest=None)

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert failed.code == "params_invalid"
        assert f".github/a38.json missing on base {BASE}" in str(failed.message)
        assert "maintainer must add a valid A38 manifest" in str(failed.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_an_invalid_manifest_is_the_guards_reason(store_dsn: str) -> None:
    github = ReportGitHub(manifest=b"{not json")

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert "maintainer config error" in str(failed.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("where", "answer"),
    [
        ("pull", httpx.Response(404, json={"message": "Not Found"})),
        ("pull", httpx.Response(200, content=b"{not json")),
        ("contents", httpx.Response(200, json={"type": "dir"})),
        ("contents", httpx.Response(403, json={"message": "Forbidden"})),
    ],
)
def test_a_report_check_that_cannot_run_refuses(store_dsn: str, where: str, answer: httpx.Response) -> None:
    github = adopter()
    if where == "pull":
        github.pull = answer
    else:
        github.contents = answer

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert failed.code == "params_invalid"
        assert str(failed.message).startswith(a38_report.REFUSED)
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_a_failure_of_the_guards_code_refuses(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    github = adopter()

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("parser unavailable")

    monkeypatch.setattr(a38_guard, "_report_body_outcome", broken)

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert "report check unavailable: RuntimeError: parser unavailable" in str(failed.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_a_transient_failure_stays_retryable_and_posts_nothing(store_dsn: str) -> None:
    github = adopter()
    github.contents = httpx.Response(502, json={"message": "Bad Gateway"})

    async def body(env: Env) -> None:
        failed = await fails(env, comment(report_body()))
        assert (failed.code, failed.retryable) == ("upstream_error", True)
        github.contents = None
        github.files = httpx.Response(503, json={"message": "unavailable"})
        files = await fails(env, comment(report_body()))
        assert (files.code, files.retryable) == ("upstream_error", True)
        pull = github.pull
        github.pull = httpx.Response(502, json={"message": "Bad Gateway"})
        first = await fails(env, comment(report_body()))
        assert (first.code, first.retryable) == ("upstream_error", True)
        github.pull = pull
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_the_report_refusal_is_printable_ascii_within_the_limit() -> None:
    text = a38_report.refusal(["ä" * 2000])
    assert len(text) == a38.MESSAGE_LIMIT
    assert text.endswith("...")
    assert all(" " <= char <= "~" for char in text)
    assert a38_report.refusal(["one", "two"]) == a38_report.REFUSED + "one; two."


def test_the_reasons_of_a_failing_outcome_without_reasons_name_its_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(a38_guard, "fetch_pull", lambda *_a: SimpleNamespace(author_id=AUTHOR, repo=REPO, number=1))
    monkeypatch.setattr(a38_guard, "_active_policy", lambda *_a: (policy(), None, "", REPO, BASE))
    monkeypatch.setattr(readme_only, "list_pull_files", lambda *_a: None)
    monkeypatch.setattr(a38_guard, "_report_body_outcome", lambda *_a, **_k: (False, "fail", []))
    assert a38_report.reasons_sync(None, REPO, 1, "x", AUTHOR) == ["report status fail"]


# review records (refusal class 1), also in a repository that never adopted A38


def test_a_review_the_guard_counts_is_posted_in_a_repository_without_a38(store_dsn: str) -> None:
    github = GitHub()  # no `.github` at all: no a38.json, no pr-guard.json, no REVIEW.md

    async def body(env: Env) -> None:
        text = first_run_body()
        result = await EXECUTORS["github.comment"](context_for(env, comment(text)))
        assert result["a38"]["run"] == "first"
        assert github.posted == [text]
        assert not any(".github/" in seen for seen in github.seen)

    with_github(store_dsn, github, body)


def test_a_review_the_guard_would_not_count_is_not_posted_in_a_repository_without_a38(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        failed = await fails(env, {**comment(TRIGGER), "a38_review": True})
        assert "review markers missing or duplicated" in str(failed.message)
        defects = await fails(env, comment(first_run_body(defects=1)))
        assert "review defects must be 0" in str(defects.message)
        assert github.posted == []

    with_github(store_dsn, github, body)


def test_a_review_check_whose_parser_fails_posts_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    github = GitHub()

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("parser unavailable")

    monkeypatch.setattr(a38, "check_comment", broken)

    async def body(env: Env) -> None:
        with pytest.raises(Exception, match="parser unavailable"):
            await EXECUTORS["github.comment"](context_for(env, comment(first_run_body())))
        assert github.posted == []

    with_github(store_dsn, github, body)


# the comment gate (refusal classes 1, 3 and 4)


def test_the_trigger_comment_is_refused_with_the_guards_reason() -> None:
    assert text_rules.titled(TRIGGER)
    assert text_rules.kind(TRIGGER, a38_review=False) == text_rules.TEXT
    broken = text_rules.shape(TRIGGER, a38_review=False)
    assert [item.code for item in broken] == ["review_unmarked"]
    assert "review markers missing or duplicated" in broken[0].text
    # a wake comment or any other comment: plain text passes, a marker makes it a report or a review
    assert text_rules.shape("Woke up the session.", a38_review=False) == []
    assert text_rules.kind(f"Wake.\n{BEGIN_MARK}", a38_review=False) == text_rules.REPORT
    assert text_rules.shape(f"Wake.\n{BEGIN_MARK}", a38_review=False)[0].code == "local_ci_report_invalid"


def test_a_report_comment_reads_what_the_guard_reads() -> None:
    params = comment(report_body())
    assert app.reads_of("github.comment", params) == app.REVIEW
    assert app.reads_of("github.comment", comment("Done.")) == frozenset()


async def _judge(op_type: str, params: dict[str, Any]) -> None:
    request = SimpleNamespace(operation=SimpleNamespace(type=op_type), params=params)
    await text_gate.judge(request)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "title",
    ["First review with Model A", "Erster Review mit Model A", "T <!-- A38-REVIEW:v1 -->", f"T {BEGIN_MARK}"],
)
def test_a_pull_request_title_carries_no_a38_record(title: str) -> None:
    for op_type in ("github.create_pull_request", "github.update_pull_request"):
        with pytest.raises(CheckFailed) as failed:
            asyncio.run(_judge(op_type, {"repo": REPO, "number": 1, "title": title}))
        assert failed.value.pointers == ["/params/title"]
        assert str(failed.value.message).startswith("comment_rules=")


def test_a_pull_request_title_without_a38_record_passes(store_dsn: str) -> None:
    """A title that sets no review record passes; the gate then reads the repository's rule of the pull request text at
    GitHub for the title it sets (#1142), so this runs the whole pre-check against the mocked GitHub of the text gate
    tests, whose repository states no rule: the team rule, which asks for no title prefix."""
    github = RuleGitHub()

    async def body(env: Env) -> None:
        for title in ("01a26690 - Fix the gate", "Second review round fixes"):
            await passes(env, "github.update_pull_request", {"number": 1, "title": title})
        await passes(env, "github.comment", {"number": 1, "title": "First review", "body": "Done."})

    with_rule_github(store_dsn, github, body)
