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
from agent_runner.github import identity, ops, pull_text, review_once, text_gate
from agent_runner.github.client import GitHubOptions
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed, PrecheckResult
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
from .run10_kit import rest_only
from .test_executors import precheck_request
from .test_pull_text_lines import GERMAN, PROSE_1184, TEMPLATE

REPO = "octo-org/hello"
ROOT = Path(__file__).resolve().parents[4]
AGENT_RULES = (ROOT / "CONTRIBUTING.md").read_text("utf-8")
NOT_FOUND = httpx.Response(404, json={"message": "Not Found"})
ONE_EACH = "EN:\n" + ONE_SENTENCE + "\n\n" + GERMAN
"""A summary of one sentence per language."""
REPORT = "<!-- DFX-LOCAL-CI:v1 -->\n```json\n{}\n```\n<!-- /DFX-LOCAL-CI:v1 -->"


def contents(text: str) -> httpx.Response:
    """A contents answer as GitHub gives it: base64 in lines of 60 characters."""
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    lines = "\n".join(encoded[at : at + 60] for at in range(0, len(encoded), 60))
    return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": lines})


CODE_FILE = {"filename": "src/agent_runner/github/text_gate.py", "status": "modified"}
DOC_FILE = {"filename": "docs/a38.md", "status": "modified"}


class GitHub:
    """A mocked GitHub: the account, the repository, pull request 1 with base `develop` that changes one code file, the
    compare of a new pull request's branches (one code file), and the files given by `<path>@<ref>` (`@-` for no ref:
    the default branch)."""

    def __init__(self) -> None:
        self.files: dict[str, httpx.Response] = {}
        self.pull: httpx.Response = httpx.Response(
            200, json={"number": 1, "base": {"ref": "develop"}, "changed_files": 1}
        )
        self.changed: httpx.Response = httpx.Response(200, json=[CODE_FILE])
        self.compare: httpx.Response = httpx.Response(200, json={"files": [CODE_FILE]})
        self.seen: list[str] = []

    def _contents(self, name: str, request: httpx.Request) -> httpx.Response:
        if name in ("", "docs"):  # no listing: a missing path is asked again (`test_absent`)
            return httpx.Response(200, json={})
        asked = f"{name}@{request.url.params.get('ref', '-')}"
        self.seen.append(asked)
        return self.files.get(asked, NOT_FOUND)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.method == "GET"  # the gate only reads
        if path == "/user":
            return httpx.Response(200, json={"id": 101, "login": "octo-user"})
        if path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "permissions": {"push": True}})
        if path.startswith(f"/repos/{REPO}/contents"):
            return self._contents(path.removeprefix(f"/repos/{REPO}/contents").lstrip("/"), request)
        self.seen.append(path)
        if path == FILES:
            return self.changed
        if path.startswith(f"/repos/{REPO}/compare/"):
            return self.compare
        return self.pull if path == f"/repos/{REPO}/pulls/1" else NOT_FOUND


PULL = f"/repos/{REPO}/pulls/1"
FILES = f"/repos/{REPO}/pulls/1/files"
TITLE = "01a27446 - A title"


LISTED = httpx.Response(200, json=[{"name": "CONTRIBUTING.md", "type": "file"}])
"""The listing of `.github` that names `CONTRIBUTING.md` (`pull_text._named`)."""


def tried(ref: str, until: str | None = None, *, listed: bool = False) -> list[str]:
    """The paths the gate reads at `ref` in GitHub's order, up to the one found: the listing of `.github` first, and
    `.github/CONTRIBUTING.md` only when the listing names it (`listed`)."""
    found = [f"{pull_text.GITHUB_DIR}@{ref}"]
    for path in text_gate.CONTRIBUTING:
        if path.startswith(f"{pull_text.GITHUB_DIR}/") and not listed:
            continue
        found.append(f"{path}@{ref}")
        if path == until:
            break
    return found


def with_github(dsn: str, github: GitHub, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(github))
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


def pull(body: str, base: str = "main", title: str = TITLE) -> dict[str, Any]:
    """A new pull request with `body`, a draft as every new one (ADR-1298)."""
    return {"head": "feature", "base": base, "title": title, "body": body, "draft": True}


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
        assert message.startswith("comment_rules=summary_labels,summary_too_long")
        assert "The summary has no English block with its label EN:" in message
        assert "6 English sentences or lines are visible" in message
        assert "CONTRIBUTING.md of octo-org/hello at develop allows 4" in message
        # the rule requires the sections: the changed files say whether the pull request is Markdown-only
        assert github.seen == [PULL, *tried("develop", "CONTRIBUTING.md"), FILES]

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
        assert github.seen == []  # a comment needs no rule from GitHub
        await passes(env, "github.update_pull_request", {"number": 1, "labels": ["bug"]})
        assert github.seen == []  # an update that writes no text is not judged
        await passes(env, "github.update_pull_request", {"number": 1, "title": "01a27446 - A new title"})
        assert github.seen == [PULL, *tried("develop", "docs/CONTRIBUTING.md")]  # a title alone needs no files
        github.seen.clear()
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        await passes(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + SECTIONS))
        await passes(env, "github.create_pull_request", pull(ONE_EACH + SECTIONS))
        parser = "**EN:** The parser reads the `A38-REVIEW:v1` block.\n\n" + GERMAN + SECTIONS
        await passes(env, "github.create_pull_request", pull(parser))
        compare = f"/repos/{REPO}/compare/main...feature"
        assert github.seen == [
            PULL,
            *tried("develop", "docs/CONTRIBUTING.md"),
            FILES,
            *[*tried("main", "CONTRIBUTING.md"), compare] * 3,
        ]
        # the repository's rule labels a pull request text also when it is one sentence
        github.seen.clear()
        unlabeled = await refusal(env, "github.create_pull_request", pull(ONE_SENTENCE + "\n\n" + SECTIONS))
        assert str(unlabeled.message).startswith("comment_rules=summary_labels:")
        assert github.seen == [*tried("main", "CONTRIBUTING.md"), compare]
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
            github.pull = httpx.Response(200, json={**answer, "changed_files": 1})
            await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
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
    github.files[".github@develop"] = LISTED
    github.files[".github/CONTRIBUTING.md@develop"] = answer
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)  # GitHub's order: .github/ comes first

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY))
        assert "the team rule" in str(failed.message)
        assert github.seen == [PULL, *tried("develop", ".github/CONTRIBUTING.md", listed=True)]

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
    "## Production impact\n\n- Running processes: none - only the gate changes.\n"
    "- Customers and partners: none - nobody sees a change.\n- Data changes: none - no row changes.\n"
    "- Deploy concerns: none - any order works.\n- Who has to act after the merge: nobody - no manual step.\n\n"
    "## Depends on / conflicts with\n\n- Companion PRs: none - it ships alone.\n"
    "- PRs touching the same files or functions: none - no other open change.\n"
    "- Merge order: any.\n\n<details>\n<summary>Details</summary>\n\nThe full text. More of it.\n\n</details>\n"
)
"""The two sections a pull request text may show after its summary (ADR-702), with every line of the PR template
answered (ADR-702 second amendment of 2026-12-14)."""


def test_a_pull_request_text_may_show_production_impact_and_depends_on(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)
    github.files["docs/CONTRIBUTING.md@develop"] = contents(AGENT_RULES)  # the base of pull request 1

    async def body(env: Env) -> None:
        await passes(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + SECTIONS))
        await passes(env, "github.create_pull_request", pull(ONE_EACH + SECTIONS))
        # the German block is required (ADR-702, amendment of 2026-12-26), for a new text and for a changed one
        for op_type, params in (
            ("github.create_pull_request", pull("EN:\n" + ONE_SENTENCE + "\n\n" + SECTIONS)),
            ("github.update_pull_request", comment("EN:\n" + ONE_SENTENCE + "\n\n" + SECTIONS)),
        ):
            english = await refusal(env, op_type, params)
            assert str(english.message).startswith("comment_rules=summary_missing: The summary has no German block")
        other = await refusal(env, "github.create_pull_request", pull(ONE_EACH + SECTIONS + "\n## Notes\nN.\n"))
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
        github.files[".github@develop"] = LISTED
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


def test_the_ready_target_refuses_an_identity_that_cannot_be_opened(store_dsn: str) -> None:
    """`text_gate.ready_checked` on its own (WP-29b of ADR-1932): `draft` false with an identity that no longer opens
    refuses `github_not_connected` before anything is read - never a target the hub would decide on (fail closed)."""
    github = GitHub()

    async def body(env: Env) -> None:
        gone = identity.Resolved(
            identity_id=uuid7(), owner=ALICE, owner_kind="user", primary=True, source="own", acting_user=ALICE
        )
        token = identity.CURRENT.set(gone)
        try:
            request = precheck_request(env, "github.update_pull_request", {"repo": REPO, "number": 1, "draft": False})
            with pytest.raises(CheckFailed) as failed:
                await text_gate.ready_checked(request)
        finally:
            identity.CURRENT.reset(token)
        assert (failed.value.code, failed.value.message) == ("github_not_connected", ops.NOT_CONNECTED)
        assert github.seen == []

    with_github(store_dsn, github, body)


# -- the required parts (owner decision of 2026-12-14, ADR-702 amendment) --------------------------------------------

IMPACT_ONLY = (
    SECTIONS.split("## Depends on", maxsplit=1)[0] + "<details>\n<summary>Details</summary>\n\nMore.\n\n</details>\n"
)
DOCS_ONLY = "Production impact: none - docs only\n\n<details>\n<summary>Details</summary>\n\nMore.\n\n</details>\n"


def test_create_is_refused_without_the_required_parts(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        # pull request 1135: code changed, neither section shown
        bare = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY))
        assert (bare.code, bare.pointers) == ("params_invalid", ["/params/body"])
        assert str(bare.message).startswith("comment_rules=section_missing: The section Production impact is not")
        assert "The section Depends on is not visible" in str(bare.message)
        one = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + IMPACT_ONLY))
        assert str(one.message).startswith("comment_rules=section_missing: The section Depends on is not visible")
        titled = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + SECTIONS, title="Fix"))
        assert (titled.pointers, str(titled.message)[:34]) == (["/params/title"], "comment_rules=title_prefix: The ti")
        both = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY, title="Fix"))
        assert both.pointers == ["/params/title", "/params/body"]
        assert str(both.message).startswith("comment_rules=section_missing,title_prefix:")
        # a code change must not claim the docs-only impact
        claimed = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + DOCS_ONLY))
        assert str(claimed.message).startswith("comment_rules=section_missing,docs_only_impact:")

    with_github(store_dsn, github, body)


def test_create_of_a_markdown_only_pull_request_needs_the_docs_only_impact(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)
    github.compare = httpx.Response(200, json={"files": [DOC_FILE]})

    async def body(env: Env) -> None:
        await passes(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + DOCS_ONLY))
        failed = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert str(failed.message).startswith("comment_rules=docs_only_impact: This pull request changes only")
        # the compare of a fork's head, as the repository check routes it
        request = precheck_request(env, "github.create_pull_request", {"repo": REPO, **pull(ONE_EACH + DOCS_ONLY)})
        github.seen.clear()

        async def routed(checked: Any) -> Any:
            await text_gate.judge(checked, {"fork": {"head": "octo-fork:feature", "repo": "octo-fork/hello"}})
            return PrecheckResult()

        await identity.resolved(routed)(request)
        assert github.seen[-1] == f"/repos/{REPO}/compare/main...octo-fork:feature"
        # GitHub's compare lists at most 300 files: a list that long may be cut, so it is no Markdown-only proof
        github.compare = httpx.Response(200, json={"files": [DOC_FILE] * 300})
        cut = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + DOCS_ONLY))
        assert str(cut.message).startswith("comment_rules=section_missing,docs_only_impact:")

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    "answer", [httpx.Response(502, json={"message": "Bad Gateway"}), httpx.Response(404, json={"message": "Not Found"})]
)
def test_create_fails_closed_when_the_changed_files_do_not_read(store_dsn: str, answer: httpx.Response) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)
    github.compare = answer

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.create_pull_request", pull(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert (failed.code, failed.message) == ("upstream_error", text_gate.FILES_UNREADABLE)

    with_github(store_dsn, github, body)


def test_update_is_refused_without_the_required_parts(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + IMPACT_ONLY))
        assert (failed.code, failed.pointers) == ("params_invalid", ["/params/body"])
        assert str(failed.message).startswith("comment_rules=section_missing: The section Depends on is not visible")
        assert github.seen == [PULL, *tried("develop", "CONTRIBUTING.md"), FILES]
        # a title alone is judged as a title: it may fix the title while the text still breaks the rule
        github.seen.clear()
        titled = await refusal(env, "github.update_pull_request", {"number": 1, "title": "Fix the parser"})
        assert (titled.pointers, str(titled.message).split(":")[0]) == (["/params/title"], "comment_rules=title_prefix")
        await passes(env, "github.update_pull_request", {"number": 1, "title": "01a27446 - Fix the parser"})
        assert FILES not in github.seen
        # the changed files of an existing pull request: Markdown-only needs the docs-only impact
        github.changed = httpx.Response(200, json=[DOC_FILE])
        docs = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert str(docs.message).startswith("comment_rules=docs_only_impact:")
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + DOCS_ONLY))
        # a list shorter than GitHub's count of changed files may be cut: no Markdown-only proof
        github.pull = httpx.Response(200, json={"number": 1, "base": {"ref": "develop"}, "changed_files": 5})
        cut = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + DOCS_ONLY))
        assert str(cut.message).startswith("comment_rules=section_missing,docs_only_impact:")

    with_github(store_dsn, github, body)


def test_create_and_update_are_refused_while_a_line_of_the_template_is_unanswered(store_dsn: str) -> None:
    """ADR-702 second amendment of 2026-12-14 (#1184): every line of the pull request template is answered."""
    github = GitHub()
    github.files["CONTRIBUTING.md@main"] = contents(AGENT_RULES)
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)

    async def body(env: Env) -> None:
        # #1184: both headings, prose in the sections
        prose = await refusal(env, "github.create_pull_request", pull(PROSE_1184))
        assert (prose.code, prose.pointers) == ("params_invalid", ["/params/body"])
        assert str(prose.message).startswith(
            "comment_rules=section_line_missing: These lines are not shown in their section: Production impact /"
            " Running processes; "
        )
        assert "Depends on / Merge order" in str(prose.message)
        # the template itself, left unedited
        template = await refusal(env, "github.create_pull_request", pull(TEMPLATE))
        assert str(template.message).startswith("comment_rules=summary_missing,section_line_empty:")
        empty = SECTIONS.replace("- Data changes: none - no row changes.", "- Data changes: <!-- migration -->")
        unanswered = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + empty))
        assert str(unanswered.message).startswith(
            "comment_rules=section_line_empty: These lines have no answer after the colon"
        )
        bare = SECTIONS.replace("none - it ships alone.", "none.")
        reason = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + bare))
        assert str(reason.message).startswith("comment_rules=section_line_none_reason: ")
        assert "Depends on / Companion PRs" in str(reason.message)
        twice = SECTIONS.replace("- Merge order: any.", "- Merge order: any.\n- Merge order: first.")
        repeated = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + twice))
        assert str(repeated.message).startswith("comment_rules=section_line_repeated: ")
        # a Markdown-only pull request answers the lines of a `Depends on` it shows
        github.changed = httpx.Response(200, json=[DOC_FILE])
        depends = DOCS_ONLY.replace("<details>", "## Depends on\n\nNothing.\n\n<details>")
        docs = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + depends))
        assert str(docs.message).startswith("comment_rules=section_line_missing: ")
        assert "Production impact /" not in str(docs.message)
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + DOCS_ONLY))

    with_github(store_dsn, github, body)


def test_a_pull_request_with_more_files_than_the_ceiling_is_no_markdown_only_and_no_read_failure(
    store_dsn: str,
) -> None:
    """Review 2 of #1142: a pull request with 500 or more changed files - or a list with more pages than the cap - is
    not Markdown-only; its text is judged as a code change, never refused `upstream_error`."""
    github = GitHub()
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)
    github.pull = httpx.Response(200, json={"number": 1, "base": {"ref": "develop"}, "changed_files": 600})

    async def body(env: Env) -> None:
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert FILES not in github.seen  # the count alone decides
        claimed = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + DOCS_ONLY))
        assert "docs_only_impact" in str(claimed.message)
        # its own wording: the count, not the kind of its files, makes it no Markdown-only pull request
        assert "this pull request changes 500 or more files" in str(claimed.message)
        assert "not Markdown-only whatever its files are" in str(claimed.message)
        assert "changes files other than Markdown" not in str(claimed.message)
        # GitHub's count says 400, but the list goes on past the page cap: it is cut
        github.pull = httpx.Response(200, json={"number": 1, "base": {"ref": "develop"}, "changed_files": 400})
        more = '<https://api.mock/repos/octo-org/hello/pulls/1/files?page=2>; rel="next"'
        github.changed = httpx.Response(200, json=[DOC_FILE] * 100, headers={"link": more})
        github.seen.clear()
        await passes(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert github.seen.count(FILES) == 5

    with_github(store_dsn, github, body)


def test_update_fails_closed(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@develop"] = contents(AGENT_RULES)
    github.changed = httpx.Response(503, json={"message": "unavailable"})

    async def body(env: Env) -> None:
        failed = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert (failed.code, failed.message) == ("upstream_error", text_gate.FILES_UNREADABLE)
        # a pull request GitHub does not know, under a rule that needs its files
        github.pull = NOT_FOUND
        github.files["CONTRIBUTING.md@-"] = contents(AGENT_RULES)
        gone = await refusal(env, "github.update_pull_request", comment(EN_DE_SUMMARY + "\n" + SECTIONS))
        assert (gone.code, gone.message) == ("not_found", text_gate.NO_PULL)

    with_github(store_dsn, github, body)


def test_a_release_pull_request_of_the_release_automation_is_exempt(store_dsn: str) -> None:
    github = GitHub()
    github.files["CONTRIBUTING.md@staging"] = contents(AGENT_RULES)
    release = {
        "number": 1,
        "head": {"ref": "develop", "repo": {"full_name": REPO}},
        "base": {"ref": "staging"},
        "user": {"login": "github-actions[bot]", "type": "Bot"},
        "changed_files": 9,
    }
    github.pull = httpx.Response(200, json=release)

    async def body(env: Env) -> None:
        text = "## Automatic Release PR\n\nThe release automation opened this pull request."
        await passes(
            env, "github.update_pull_request", {"number": 1, "title": "Release: develop -> staging", "body": text}
        )
        assert FILES not in github.seen
        # the same branches opened by a person are no release pull request
        github.pull = httpx.Response(200, json={**release, "user": {"login": "octo-user", "type": "User"}})
        failed = await refusal(env, "github.update_pull_request", {"number": 1, "body": text})
        assert "section_missing" in str(failed.message)

    with_github(store_dsn, github, body)
