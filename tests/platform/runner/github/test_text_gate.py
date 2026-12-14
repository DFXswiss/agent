"""U-RUN-github comment gate (ADR-382): the pre-check of every type that writes a comment or a pull request text,
against a mocked GitHub - which rule binds (the repository's `CONTRIBUTING.md` at the base branch, else the team
rule), what is refused with which reason, that the gate only reads, and the read failures."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.github import identity, review_once, text_gate
from agent_runner.github.client import GitHubOptions
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.queries import device_api

from ..credentials.identity_kit import TASK
from ..credentials.kit import ALICE, Env, github_body, kit_env, make_record
from .comment_texts import (
    EN_DE_SUMMARY,
    EXAMPLE_MODELS,
    FIRST_RUN,
    LONG_NOTE,
    ONE_SENTENCE,
    ROUNDS_COMMENT,
    SECOND_RUN,
    example,
    neutral,
)
from .test_executors import precheck_request

REPO = "octo-org/hello"
ROOT = Path(__file__).resolve().parents[4]
AGENT_RULES = (ROOT / "CONTRIBUTING.md").read_text("utf-8")
NOT_FOUND = httpx.Response(404, json={"message": "Not Found"})
REPORT = "<!-- DFX-LOCAL-CI:v1 -->\n```json\n{}\n```\n<!-- /DFX-LOCAL-CI:v1 -->"


def contents(text: str) -> httpx.Response:
    """A contents answer as GitHub gives it: base64 in lines of 60 characters."""
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    lines = "\n".join(encoded[at : at + 60] for at in range(0, len(encoded), 60))
    return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": lines})


class GitHub:
    """A mocked GitHub: the account, the repository, pull request 1 with base `develop`, and the files given by
    `<path>@<ref>` (`@-` for no ref: the default branch)."""

    def __init__(self) -> None:
        self.files: dict[str, httpx.Response] = {}
        self.pull: httpx.Response = httpx.Response(200, json={"number": 1, "base": {"ref": "develop"}})
        self.seen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.method == "GET"  # the gate only reads
        if path == "/user":
            return httpx.Response(200, json={"id": 101, "login": "octo-user"})
        if path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "permissions": {"push": True}})
        ref = request.url.params.get("ref", "-")
        prefix = f"/repos/{REPO}/contents/"
        if path.startswith(prefix):
            self.seen.append(f"{path[len(prefix) :]}@{ref}")
            return self.files.get(f"{path[len(prefix) :]}@{ref}", NOT_FOUND)
        self.seen.append(path)
        return self.pull if path == f"/repos/{REPO}/pulls/1" else NOT_FOUND


PULL = f"/repos/{REPO}/pulls/1"


def tried(ref: str, until: str | None = None) -> list[str]:
    """The paths the gate reads at `ref` in GitHub's order, up to the one found."""
    found: list[str] = []
    for path in text_gate.CONTRIBUTING:
        found.append(f"{path}@{ref}")
        if path == until:
            break
    return found


def with_github(dsn: str, github: GitHub, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=httpx.MockTransport(github))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            await body(env)

    asyncio.run(main())


async def passes(env: Env, op_type: str, params: dict[str, Any]) -> None:
    found = await PRECHECKS[op_type](precheck_request(env, op_type, {"repo": REPO, **params}))
    assert found.data["acting_user"] == ALICE


async def refusal(env: Env, op_type: str, params: dict[str, Any]) -> CheckFailed:
    with pytest.raises(CheckFailed) as failed:
        await PRECHECKS[op_type](precheck_request(env, op_type, {"repo": REPO, **params}))
    return failed.value


def comment(body: str, **extra: Any) -> dict[str, Any]:
    return {"number": 1, "body": body, **extra}


def pull(body: str, base: str = "main") -> dict[str, Any]:
    return {"head": "feature", "base": base, "title": "T", "body": body}


def test_every_type_that_writes_a_comment_or_a_pull_request_text_is_gated() -> None:
    written = {
        op_type
        for op_type, rules in checks.TYPES.items()
        if op_type.startswith("github.") and "body" in rules.fields and "issue" not in op_type
    }
    assert written == set(text_gate.GATED)
    for op_type in text_gate.GATED:
        # a comment passes the gate first, then names the facts of the review comments (ADR-1145)
        wanted = review_once.checked if op_type == text_gate.COMMENT else text_gate.checked
        assert PRECHECKS[op_type].__wrapped__ is wanted  # type: ignore[attr-defined]
    for op_type in ("github.create_issue", "github.update_issue"):
        # an issue text follows no summary rule, but it names no vendor or model of AI (ADR-657)
        assert PRECHECKS[op_type].__wrapped__ is text_gate.issue_checked  # type: ignore[attr-defined]


def test_the_example_comment_is_refused_as_review_results_without_their_marker(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.comment", comment(ROUNDS_COMMENT))
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/body"])
        message = str(failed.error()["message"])
        assert message.startswith("comment_rules=review_unmarked: This text reports review results")
        assert "review markers missing or duplicated" in message
        assert "review runs must be separate comments" in message
        assert github.seen == []  # the kind decides before any rule is read

    with_github(store_dsn, github, body)


def test_a_long_note_is_refused_with_the_rule_of_the_repository(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(LONG_NOTE))
        message = str(failed.error()["message"])
        assert message.startswith("comment_rules=summary_labels,summary_too_long: The labels are wrong")
        assert "6 English sentences or lines are visible" in message
        assert "CONTRIBUTING.md of octo-org/hello at develop allows 4" in message
        assert github.seen == [PULL, *tried("develop", "CONTRIBUTING.md")]

    with_github(store_dsn, github, body)


def test_a_comment_follows_the_team_rule_without_a_request(store_dsn: str) -> None:
    # the repository's `Visible summary:` line is its rule of the pull request text (CONTRIBUTING.md, "Pull request
    # text"); for comments it states none, so the team rule binds them
    github = GitHub()
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        for text in (EN_DE_SUMMARY, LONG_NOTE, "One.\n<details>\nTwo."):
            failed = await refusal(env, "github.comment", comment(text))
            assert "summary" in str(failed.message) or "details_unclosed" in str(failed.message)
        failed = await refusal(env, "github.comment", comment(EN_DE_SUMMARY))
        assert "the team rule (one English sentence visible) allows 1" in str(failed.message)
        assert github.seen == []

    with_github(store_dsn, github, body)


def test_texts_that_keep_the_rules_pass(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    github = GitHub()
    review_sessions = [
        {"session_id": f"01a26690-0000-7000-8000-00000000000{n}", "depth": 1, "model_id": model}
        for n, model in enumerate(EXAMPLE_MODELS.values(), 1)
    ]

    async def hub(_context: object, target: str) -> dict[str, object]:
        # the platform's record of the task's review subagents (KONZEPT E-80): the models the worked comments name
        assert target == f"/v1/device/tasks/{TASK}"
        return {"task": {"task_id": TASK}, "sessions": review_sessions}

    monkeypatch.setattr(device_api, "_get", hub)
    github.files["docs/CONTRIBUTING.md@develop"] = contents(AGENT_RULES)
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        await passes(env, "github.comment", comment(ONE_SENTENCE))
        await passes(env, "github.comment", comment("EN:\n" + ONE_SENTENCE))
        await passes(env, "github.comment", comment("Please move the log into a `<details>` block."))
        await passes(env, "github.comment", comment("The log is attached.\n<details>\n\n" + LONG_NOTE + "\n</details>"))
        await passes(env, "github.update_pull_request", {"number": 1, "title": "A new title"})
        assert github.seen == []  # a comment needs no rule from GitHub
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY))
        await passes(env, "github.create_pull_request", pull(EN_DE_SUMMARY))
        await passes(env, "github.create_pull_request", pull("EN:\n" + ONE_SENTENCE))
        await passes(env, "github.create_pull_request", pull("EN:\nThe parser reads the `A38-REVIEW:v1` block."))
        assert github.seen == [PULL, *tried("develop", "docs/CONTRIBUTING.md"), *tried("main", "CONTRIBUTING.md") * 3]
        # the repository's rule labels a pull request text also when it is one sentence
        github.seen.clear()
        unlabeled = await refusal(env, "github.create_pull_request", pull(ONE_SENTENCE))
        assert str(unlabeled.message).startswith("comment_rules=summary_labels:")
        assert github.seen == tried("main", "CONTRIBUTING.md")
        github.seen.clear()
        for title in (FIRST_RUN, SECOND_RUN):
            await passes(env, "github.comment", comment(example(title), a38_review=True))
            await passes(env, "github.comment", comment(example(title)))
        # the guard judges an A38 review comment when it is posted; the pre-check only reads the pull request and its
        # comments for the facts of the hub (ADR-1145)
        assert set(github.seen) <= {PULL, f"{PULL.replace('/pulls/', '/issues/')}/comments"}

    with_github(store_dsn, github, body)


def test_the_team_rule_binds_without_a_repository_rule(store_dsn: str) -> None:
    github = GitHub()
    github.pull = NOT_FOUND  # GitHub names no base branch: the default branch

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY))
        assert str(failed.message).startswith("comment_rules=summary_too_long: 2 English sentences")
        assert "the team rule (one English sentence visible) allows 1" in str(failed.message)
        assert github.seen == [PULL, *tried("-")]
        github.files["CONTRIBUTING.md@-"] = contents("# Contributing\n\nBe kind.\n")
        github.seen.clear()
        again = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY))
        assert "the team rule" in str(again.message)
        assert github.seen == [PULL, *tried("-", "CONTRIBUTING.md")]
        # a pull request without a readable base branch name: the default branch
        github.files["CONTRIBUTING.md@-"] = contents(AGENT_RULES)
        for answer in ({"number": 1, "base": {"ref": ""}}, {"number": 1, "base": "develop"}):
            github.pull = httpx.Response(200, json=answer)
            await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY))
        # the pull request text follows the same rule
        refused = await refusal(env, "github.create_pull_request", pull(LONG_NOTE, base="release"))
        assert refused.pointers == ["/params/body"]
        assert str(refused.message).startswith("comment_rules=summary_too_long: 6 English")
        # a pull request text carries no review: the guard reads a review only from a comment of its own
        for text in (ROUNDS_COMMENT, neutral(example(FIRST_RUN))):
            review = await refusal(env, "github.create_pull_request", pull(text, base="release"))
            assert str(review.message).startswith("comment_rules=review_unmarked:")

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json=[{"name": "CONTRIBUTING.md", "type": "file"}]),
        httpx.Response(200, json={"type": "file", "content": None}),
        httpx.Response(200, json={"type": "file", "content": "abc"}),
    ],
)
def test_an_unreadable_contributing_md_leaves_the_team_rule(store_dsn: str, answer: httpx.Response) -> None:
    github = GitHub()
    github.files[".github/CONTRIBUTING.md@develop"] = answer
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)  # GitHub's order: .github/ comes first

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY))
        assert "the team rule" in str(failed.message)
        assert github.seen == [PULL, *tried("develop", ".github/CONTRIBUTING.md")]

    with_github(store_dsn, github, body)


def test_a_pull_request_needs_a_text_without_review_results(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        empty = [
            ("github.create_pull_request", {"head": "feature", "base": "main", "title": "T"}),
            ("github.create_pull_request", pull("")),
            ("github.update_pull_request", {"number": 1, "body": "  \n"}),
            ("github.comment", comment(" ")),
        ]
        for op_type, params in empty:
            failed = await refusal(env, op_type, params)
            assert str(failed.message).startswith("comment_rules=summary_missing:"), op_type
        both = pull("EN:\nReview 1 and Review 2 found no defects.")
        reviewed = await refusal(env, "github.create_pull_request", both)
        assert str(reviewed.message).startswith("comment_rules=review_unmarked:")
        assert "review runs must be separate comments" in str(reviewed.message)
        assert github.seen == []  # refused by the text alone

    with_github(store_dsn, github, body)


SECTIONS = (
    "## Production impact\n\n- Running processes: none.\n- Customers and partners: none.\n- Data changes: none.\n"
    "- Deploy concerns: none.\n- Who has to act after the merge: nobody.\n\n"
    "## Depends on / conflicts with\n\n- Companion PRs: none.\n- PRs touching the same files or functions: none.\n"
    "- Merge order: any.\n\n<details>\n<summary>Details</summary>\n\nThe full text. More of it.\n\n</details>\n"
)
"""The two sections a pull request text may show after its summary (ADR-702), as the PR template words them."""


def test_a_pull_request_text_may_show_production_impact_and_depends_on(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)
    github.files["docs/CONTRIBUTING.md@develop"] = contents(AGENT_RULES)  # the base of pull request 1

    async def body(env: Env) -> None:
        await passes(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + SECTIONS))
        await passes(env, "github.create_pull_request", pull("EN:\n" + ONE_SENTENCE + "\n\n" + SECTIONS))
        other = await refusal(
            env, "github.create_pull_request", pull("EN:\n" + ONE_SENTENCE + "\n\n" + SECTIONS + "\n## Notes\nN.\n")
        )
        assert (other.code, other.pointers) == ("params_invalid", ["/params/body"])
        assert str(other.message).startswith("comment_rules=section_unknown: The heading Notes is visible")
        # the text of an existing pull request is judged the same way
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        notes = EN_DE_SUMMARY + "\n" + SECTIONS + "## Notes\n"
        changed = await refusal(env, "github.update_pull_request", comment(notes))
        assert str(changed.message).startswith("comment_rules=section_unknown:")
        # a comment has no sections: the team rule binds it as before
        failed = await refusal(env, "github.comment", comment(ONE_SENTENCE + "\n\n" + SECTIONS))
        assert str(failed.message).startswith("comment_rules=summary_too_long:")

    with_github(store_dsn, github, body)


def test_refusals_of_the_kind_need_no_rule(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        unmarked = await refusal(
            env, "github.comment", comment("EN:\nFirst review with Model A\nReady after 1 review passes.")
        )
        assert str(unmarked.message).startswith("comment_rules=review_unmarked:")
        broken = await refusal(env, "github.comment", comment(REPORT))
        assert str(broken.message).startswith("comment_rules=local_ci_report_invalid:")
        mixed = await refusal(
            env, "github.comment", comment(REPORT + "\n" + neutral(example(FIRST_RUN)), a38_review=True)
        )
        assert "local CI report and review record must be separate comments" in str(mixed.message)
        unclosed = await refusal(env, "github.comment", comment("One.\n<details>\nTwo."))
        assert str(unclosed.message).startswith("comment_rules=details_unclosed:")
        assert github.seen == []

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("where", "answer"),
    [
        ("pull", httpx.Response(502, json={"message": "Bad Gateway"})),
        ("pull", httpx.Response(200, json=["not", "a", "pull"])),
        ("file", httpx.Response(503, json={"message": "unavailable"})),
    ],
)
def test_a_rule_that_cannot_be_read_is_an_upstream_error(store_dsn: str, where: str, answer: httpx.Response) -> None:
    github = GitHub()
    if where == "pull":
        github.pull = answer
    else:
        github.files[".github/CONTRIBUTING.md@develop"] = answer

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(LONG_NOTE))
        assert (failed.code, failed.message) == ("upstream_error", text_gate.UNREADABLE)

    with_github(store_dsn, github, body)


def test_an_identity_that_cannot_be_opened_is_not_connected(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        # the resolved identity is no longer the acting user's primary record when the rule is read
        gone = identity.Resolved(
            identity_id=uuid7(), owner=ALICE, owner_kind="user", primary=True, source="own", acting_user=ALICE
        )
        token = identity.CURRENT.set(gone)
        try:
            with pytest.raises(CheckFailed) as failed:
                await text_gate.binding_rule(precheck_request(env, "github.comment", {"repo": REPO, **comment("x")}))
        finally:
            identity.CURRENT.reset(token)
        assert failed.value.code == "github_not_connected"
        assert github.seen == []

    with_github(store_dsn, github, body)
