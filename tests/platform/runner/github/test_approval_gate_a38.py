"""ADR-871 section 7, phase 2 (`a38.inline`): the approval gate judges A38 itself. The gate's whole judgment of one
pull request (`approval_gate.judge`) runs the A38 guard's real assessment (`agent_cli.a38_guard.assess_pull`, read
only) through the gate's App client against a simulated GitHub (`World`): a commit graph with the files of every
commit, the pull request, its comments, reviews, review threads, timeline, collaborators, check runs and statuses.
Nothing of the guard is replaced. Each test changes one fact of a pull request that meets every A38 rule and asserts
the check run `agent/approval` the gate publishes: green only when every rule holds, red with the guard's reason for
each rule that does not - also when the base branch moved after the head was pushed (the stale base)."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from agent_cli import a38_guard, local_ci_gate
from agent_cli.a38 import report_outcome_lines, report_table_lines
from agent_cli.a38_errors import GuardError
from agent_cli.a38_guard import LOCAL_CI_BEGIN, LOCAL_CI_END, REVIEW1_LATER, REVIEW1_MISSING
from agent_cli.a38_review import (
    BLOCKING_REVIEW_REASON,
    COMPLIANCE_PROMPT,
    SECOND_REVIEW_MISSING,
    render_review_record,
)
from agent_cli.local_ci import parse_comment
from agent_runner.github import a38_local_ci, approval_gate, approval_policy, attribution
from agent_runner.github.client import GitHubError
from agent_runner.github.quota import ResponseCache

from .run10_kit import NoGit

REPO = "DFXswiss/agent"
NUMBER = 5
AUTHOR = {"id": 1001, "login": "author", "type": "User"}
GUARD_BOT = "github-actions[bot]"
CHECK = "agent/approval"
A38_STATUS = "A38 / report (develop)"
SHIPPED = approval_policy.load()
POLICY = replace(SHIPPED, a38_guard_removed=())
"""The shipped policy in phase 2 for this repository (ADR-871 section 7): the gate's own assessment and the guard's
status both required. The shipped file is in phase 3 (`PHASE_3`, `test_the_shipped_policy_...`); phase 2 stays proved
because it is the state every adopter passes through and the way back of section 9."""
RULE = POLICY.rule
PATTERNS = json.dumps(
    {
        "tool_tokens": ["zorbtool"],
        "session_headers": ["Zorbtool-Session"],
        "noreply_emails": ["noreply@zorbtool.example"],
    }
)

# the commit graph: develop moved twice after the branch was made; GitHub's pull request still names RECORDED, the
# tip of develop when the head was pushed, while TIP is develop now
ROOT = "1" * 40
RECORDED = "2" * 40
TIP = "3" * 40
EARLIER = "e" * 40
HEAD = "a" * 40
UNRELATED = "9" * 40
COMMITTED = "2026-12-01T00:00:00Z"
REVIEW1_AT = "2026-12-02T00:00:00Z"
RECORDED_AT = "2026-12-02T01:00:00Z"
REPORT_AT = "2026-12-02T01:00:05Z"
REVIEW2_AT = "2026-12-02T02:00:00Z"

WORKFLOW = ".github/workflows/test.yml"
WORKFLOW_YAML = (
    b"name: test\non: [push]\njobs:\n  pytest:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
)


def a38_policy(*, valid: bool = True) -> bytes:
    if not valid:
        return b'{"schema": "a38/v1", "mode": "sometimes"'
    payload = {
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
                "workflow": WORKFLOW,
                "job": "pytest",
            }
        ],
        "exclusions": [],
    }
    return json.dumps(payload).encode()


PR_GUARD = json.dumps({"schema": "pr-guard/v1", "a38": {"enforce": ["develop"], "exclude": [], "default": "enforce"}})


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data
        self.status = 200
        self.headers: dict[str, str] = {}


@dataclass
class World(NoGit):
    """GitHub as the gate and the guard read it. `changes` holds each commit's parent and the files it writes
    (`None` deletes one); every request the code sends is answered from these facts or refused with GitHub's 404."""

    parents: dict[str, str | None] = field(default_factory=dict)
    changes: dict[str, dict[str, bytes | None]] = field(default_factory=dict)
    head: str = HEAD
    recorded_base: str = RECORDED
    tip: str = TIP
    pull_commits: list[str] = field(default_factory=lambda: [HEAD])
    commit_messages: dict[str, str] = field(default_factory=dict)
    comments: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    threads: list[dict[str, Any]] = field(default_factory=list)
    permissions: dict[str, str] = field(default_factory=lambda: {"author": "read"})
    patterns: str | None = PATTERNS
    org_answer: str | GitHubError | None = None
    """The organization's variable: its value, GitHub's refusal (403: the App holds no permission Variables read), or
    None for GitHub's 404 (verified absent)."""
    statuses: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)
    unanswered: list[str] = field(default_factory=list)
    api_url: str = "https://api.github.com"
    bot_id: int | None = 77
    company_app: str | None = "dfx-agent"
    cache_key: str = "gate"
    cache: ResponseCache = field(default_factory=ResponseCache)
    """What the device keeps of missing files (`agent_runner.github.absent`), new with every world."""

    # -- the commit graph ---------------------------------------------------------------------------------------------

    def ancestors(self, sha: str) -> list[str]:
        found: list[str] = []
        current: str | None = sha
        while current is not None:
            found.append(current)
            current = self.parents.get(current)
        return found

    def files_at(self, sha: str) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        for commit in reversed(self.ancestors(sha)):
            for path, content in self.changes.get(commit, {}).items():
                if content is None:
                    files.pop(path, None)
                else:
                    files[path] = content
        return files

    def compare(self, earlier: str, later: str) -> dict[str, Any] | None:
        if earlier not in self.parents or later not in self.parents:
            return None
        before, after = self.ancestors(earlier), self.ancestors(later)
        base = next(commit for commit in after if commit in before)
        ahead, behind = after.index(base), before.index(base)
        status = "identical" if earlier == later else "ahead" if behind == 0 else "behind" if ahead == 0 else "diverged"
        old, new = self.files_at(base), self.files_at(later)
        files = [
            {"filename": path, "status": "modified"}
            for path in sorted(set(old) | set(new))
            if old.get(path) != new.get(path)
        ]
        return {
            "status": status,
            "ahead_by": ahead,
            "behind_by": behind,
            "merge_base_commit": {"sha": base},
            "files": files,
        }

    # -- the pull request ---------------------------------------------------------------------------------------------

    def pull(self) -> dict[str, Any]:
        return {
            "number": NUMBER,
            "state": "open",
            "merged": False,
            "draft": False,
            "mergeable": True,
            "title": "Make the change",
            "body": "EN:\nThe change.",
            "user": AUTHOR,
            "head": {"sha": self.head, "ref": "feature-x", "repo": {"full_name": REPO, "default_branch": "develop"}},
            "base": {
                "sha": self.recorded_base,
                "ref": "develop",
                "repo": {"full_name": REPO, "private": False, "default_branch": "develop"},
            },
        }

    def pull_files(self) -> list[dict[str, Any]]:
        """The files GitHub lists for the pull request: the changes of the head after its merge base."""
        found = self.compare(self.recorded_base, self.head)
        assert found is not None
        return list(found["files"])

    def commit_list(self) -> list[dict[str, Any]]:
        return [
            {
                "sha": sha,
                "commit": {
                    "message": self.commit_messages.get(sha, "Make the change.\n"),
                    "author": {"name": "author", "email": "author@example.com"},
                    "committer": {"name": "author", "email": "author@example.com"},
                },
                "author": {"id": AUTHOR["id"], "login": "author"},
                "committer": {"id": AUTHOR["id"], "login": "author"},
            }
            for sha in self.pull_commits
        ]

    # -- the client the gate holds ------------------------------------------------------------------------------------

    def _get(self, path: str, query: dict[str, list[str]]) -> Any:
        prefix = f"/repos/{REPO}"
        if path == prefix:  # the repository, as a round reads its rule (`approval_gate.rule_of`)
            return {"full_name": REPO, "default_branch": "develop"}
        if path == f"{prefix}/pulls/{NUMBER}":
            return self.pull()
        if path == f"{prefix}/git/ref/heads/develop":
            return {"ref": "refs/heads/develop", "object": {"sha": self.tip, "type": "commit"}}
        if path.startswith(f"{prefix}/compare/"):
            earlier, later = path.rsplit("/", 1)[1].split("...")
            return self.compare(earlier, later)
        files = (f"{prefix}/contents/", f"{prefix}/git/trees/")
        if path.startswith(files) or (path.startswith(f"{prefix}/commits/") and path.count("/") == 5):
            return self._get_git(prefix, path, query)
        return self._get_other(prefix, path)

    def _get_git(self, prefix: str, path: str, query: dict[str, list[str]]) -> Any:
        """A file, a tree or a commit at a ref of the fake repository; None for an unknown ref or path."""
        if path.startswith(f"{prefix}/contents/"):
            ref = (query.get("ref") or [""])[0]
            ref = self.tip if ref == "develop" else ref
            content = self.files_at(ref).get(unquote(path.split("/contents/", 1)[1])) if ref in self.parents else None
            encoded = None if content is None else base64.b64encode(content).decode()
            return None if encoded is None else {"type": "file", "encoding": "base64", "content": encoded}
        if path.startswith(f"{prefix}/git/trees/"):
            sha = path.rsplit("/", 1)[1]
            tree = [{"path": name, "type": "blob"} for name in self.files_at(sha)] if sha in self.parents else None
            return None if tree is None else {"tree": tree, "truncated": False}
        ref = path.rsplit("/", 1)[1]
        sha = self.tip if ref == "develop" else ref
        return {"sha": sha, "commit": {"committer": {"date": COMMITTED}}} if sha in self.parents else None

    def _get_other(self, prefix: str, path: str) -> Any:
        """The status, a collaborator's permission and the patterns variable; None for every other route."""
        if path == f"{prefix}/commits/{self.head}/status":
            return {"sha": self.head, "statuses": [], "total_count": 0}
        if path.startswith(f"{prefix}/collaborators/"):
            login = unquote(path.split("/collaborators/", 1)[1].split("/", 1)[0])
            return {"permission": self.permissions.get(login, "none"), "user": {**AUTHOR, "login": login}}
        if path == f"{prefix}/actions/variables/{approval_gate.PATTERNS_VARIABLE}":
            return None if self.patterns is None else {"name": approval_gate.PATTERNS_VARIABLE, "value": self.patterns}
        return None

    def _list(self, path: str) -> list[Any] | None:
        prefix = f"/repos/{REPO}"
        lists: dict[str, Any] = {
            f"{prefix}/issues/{NUMBER}/comments": self.comments,
            f"{prefix}/issues/{NUMBER}/timeline": [],
            f"{prefix}/pulls/{NUMBER}/files": self.pull_files(),
            f"{prefix}/pulls/{NUMBER}/commits": self.commit_list(),
            f"{prefix}/pulls/{NUMBER}/reviews": self.reviews,
            f"{prefix}/commits/{self.head}/check-runs": [
                {"name": "check", "status": "completed", "conclusion": "success"}
            ],
            f"{prefix}/commits/{self.head}/statuses": self.statuses,
            f"{prefix}/rules/branches/develop": [],
            # no held run: the shipped policy releases held runs in phase 3 (`approval_gate.release`)
            f"{prefix}/actions/runs": {"total_count": 0, "workflow_runs": []},
            f"{prefix}/commits/{self.head}/pulls": [{"number": NUMBER, "state": "open", "head": {"sha": self.head}}],
        }
        return lists.get(path)

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None, **_: Any) -> Answer:
        self.calls.append((method, path, body if body is not None else params))
        parts = urlsplit(path)
        if method == "POST" and parts.path == f"/repos/{REPO}/check-runs":
            return Answer({"id": 1})
        if parts.path == f"/orgs/DFXswiss/actions/variables/{approval_gate.PATTERNS_VARIABLE}":
            if isinstance(self.org_answer, GitHubError):
                raise self.org_answer
            if self.org_answer is None:
                raise GitHubError("not_found", status=404)
            return Answer({"name": approval_gate.PATTERNS_VARIABLE, "value": self.org_answer})
        asked = {**parse_qs(parts.query), **{name: [str(value)] for name, value in (params or {}).items()}}
        found = self._get(parts.path, asked) if method == "GET" else None
        if found is None:
            found = self._list(parts.path) if method == "GET" else None
        if found is None:
            if "/contents" not in parts.path:  # a file a commit does not hold is GitHub's own 404
                self.unanswered.append(f"{method} {path}")
            raise GitHubError("not_found", status=404)
        return Answer(found)

    async def items(self, path: str, *, key: str | None = None, max_pages: int = 100, **_: Any) -> list[Any]:
        self.calls.append(("ITEMS", path, key))
        found = self._list(urlsplit(path).path)
        if found is None:
            self.unanswered.append(f"ITEMS {path}")
            raise GitHubError("not_found", status=404)
        return list(found)

    async def graphql_read(self, query: str, variables: Any) -> Any:
        self.calls.append(("GRAPHQL", query, variables))
        connection = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": list(self.threads)}
        return {"repository": {"pullRequest": {"reviewThreads": connection}}}, []

    # -- what the gate published --------------------------------------------------------------------------------------

    def verdict(self) -> tuple[str, str]:
        posted = [body for method, path, body in self.calls if method == "POST" and path.endswith("/check-runs")]
        assert len(posted) == 1, self.unanswered
        assert posted[0]["name"] == CHECK
        assert posted[0]["head_sha"] == self.head
        return posted[0]["conclusion"], posted[0]["output"]["summary"]


# -- the comments of a pull request that meets A38 ---------------------------------------------------------------------

PROMPT = COMPLIANCE_PROMPT
"""The lanes' prompt: the reminder a base with REVIEW.md asks for."""
PLAIN_PROMPT = "Review this pull request for defects in its logic and its tests. Do not change any files."
"""A lane prompt without that reminder."""


def review_comment(
    *, run: str, head: str, at: str, comment_id: int, blocking: bool = False, prompt: str | None = None
) -> dict[str, Any]:
    """A review comment of the author as the A38 review tools post it (`docs/a38.md`); `blocking`: a second run that
    counts defects which block the merge (schema v2, `blocks_merge`); `prompt`: the lanes' prompt (`PROMPT`)."""
    letter = "a" if run == "first" else "b"
    lanes = [{"id": f"{name}-{letter}", "result": "pass", "status": "complete"} for name in ("conformity", "logic")]
    declaration: dict[str, Any] = {"schema": "a38-review/v1", "head": head, "passes": 1, "defects": 0, "lanes": lanes}
    recorded = [
        {**lane, "provider": "Acme", "model": "Acme model", "model_number": "acme-1", "prompt": PROMPT}
        for lane in lanes
    ]
    record = {**declaration, "lanes": recorded}
    if blocking:  # schema v2 carries the lanes' record in the declaration itself
        declaration = record = {
            **record,
            "schema": "a38-review/v2",
            "defects": 2,
            "set_aside": "none",
            "blocks_merge": True,
        }
    if run == "first":
        english = "First review with Acme model\nReady after 1 review passes.\nThe change is covered.\n"
        german = "Erster Review mit Acme model\nBereit nach 1 Review-Durchläufen.\nDie Änderung ist abgedeckt.\n"
    elif blocking:
        english = "Second review with Acme model\nThere are defects that must be fixed.\n"
        german = "Zweiter Review mit Acme model\nEs gibt Mängel, die behoben werden müssen.\n"
    else:
        english = "Second review with Acme model\nNo defects.\n"
        german = "Zweiter Review mit Acme model\nKeine Mängel.\n"
    body = (
        f"EN:\n{english}\nDE:\n{german}\n"
        + render_review_record(record)
        + "<!-- A38-REVIEW:v1 -->\n```json\n"
        + json.dumps(declaration)
        + "\n```\n<!-- /A38-REVIEW:v1 -->\n"
    )
    if prompt is not None:  # the renderer refuses a prompt without the reminder; a hand-made record carries one
        body = body.replace(PROMPT, prompt)
    return {"id": comment_id, "created_at": at, "updated_at": at, "user": AUTHOR, "body": body}


JOBS = {"pytest": ("Pytest", 600), "lint": ("Lint", 60)}
"""The jobs a report can run: name and time limit, as the policies of these tests classify them."""


def report_comment(
    world: World,
    *,
    base: str,
    head: str = HEAD,
    recorded_at: str = RECORDED_AT,
    jobs: tuple[str, ...] = ("pytest",),
) -> dict[str, Any]:
    """The author's local CI report of `head`, run on `base` (the report's base SHA), with `jobs`, for the pull
    request's files."""
    runs = [
        {
            "id": job,
            "name": JOBS[job][0],
            "command": job,
            "result": "pass",
            "exit_code": 0,
            "duration_s": 1.0,
            "timeout_s": JOBS[job][1],
        }
        for job in jobs
    ]
    payload = {
        "schema": "dfx-local-ci/v1",
        "repo": REPO,
        "head": head,
        "private": False,
        "recorded_at": recorded_at,
        "required": list(jobs),
        "runs": runs,
    }
    block = f"{LOCAL_CI_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{LOCAL_CI_END}\n"
    report = parse_comment(block)
    paths = [item["filename"] for item in world.pull_files()]
    facts = "\n".join(report_outcome_lines(report, base_sha=base, changed_paths=paths, omit_reason=None))
    table = "\n".join(report_table_lines(report))
    body = f"EN: ready\n{facts}\n{table}\n{block}"
    return {"id": 300, "created_at": REPORT_AT, "updated_at": REPORT_AT, "user": AUTHOR, "body": body}


def meeting_a38(*, report_base: str = RECORDED) -> World:
    """A pull request into `develop` that meets every A38 rule: the policy and configuration of the base, no workflow
    or configuration migration, the author's report of the head made after Review 1, Review 1 and Review 2 of the head
    without defects, no open review thread, no attribution of a tool; the guard's status is green (phase 2 keeps it
    required). develop moved after the push: GitHub's pull request names RECORDED, develop is at TIP."""
    world = World()
    world.parents = {ROOT: None, RECORDED: ROOT, TIP: RECORDED, HEAD: ROOT, UNRELATED: None}
    world.changes = {
        ROOT: {
            ".github/a38.json": a38_policy(),
            ".github/pr-guard.json": PR_GUARD.encode(),
            WORKFLOW: WORKFLOW_YAML,
            "src/app.py": b"one\n",
            "REVIEW.md": b"# Review rules\n",
        },
        RECORDED: {"src/other.py": b"develop moved\n"},
        TIP: {"docs/note.md": b"develop moved again\n"},
        HEAD: {"src/app.py": b"two\n"},
        UNRELATED: {},
    }
    world.comments = [
        review_comment(run="first", head=HEAD, at=REVIEW1_AT, comment_id=100),
        report_comment(world, base=report_base),
        review_comment(run="second", head=HEAD, at=REVIEW2_AT, comment_id=200),
    ]
    world.statuses = [{"context": A38_STATUS, "state": "success", "creator": {"login": GUARD_BOT}}]
    return world


def judged(world: World, policy: approval_policy.Policy = POLICY, *, classes: bool = False) -> tuple[str, str]:
    """The gate's whole judgment of the pull request (`judge`, as a round runs it) and the check run it published;
    `classes`: the hub's switch `finding_classes` (ADR-2294), named only while it is on, as a round names it."""
    world.calls.clear()  # a new daemon state and a new count of requests for every judgment
    gate = approval_gate.Gate(clock=lambda: 100.0)
    named: dict[str, Any] = {"classes": True} if classes else {}
    asyncio.run(approval_gate.judge(world, gate, policy, RULE, repo=REPO, number=NUMBER, **named))  # type: ignore[arg-type]
    return world.verdict()


# -- the tests ---------------------------------------------------------------------------------------------------------


def test_the_shipped_policy_judges_a38_inline_for_this_repository_without_the_guard() -> None:
    assert SHIPPED.a38_for(REPO) == (True, True)  # phase 3: the gate judges A38 alone
    assert REPO in SHIPPED.a38_guard_removed
    assert SHIPPED.rule == PHASE_3.rule
    # the adopters whose guard workflows are retired are in phase 3 as well; any other stays on the guard
    assert SHIPPED.a38_for("DFXswiss/app") == (True, True)
    assert SHIPPED.a38_for("DFXswiss/agent-core") == (True, True)
    assert SHIPPED.a38_for("DFXswiss/other") == (False, False)


def test_the_shipped_policy_approves_without_any_guard_status_and_refuses_an_unmet_rule() -> None:
    """Phase 3 as shipped: no guard posts `A38 / report` any more; the head is approved on the gate's own judgment
    alone, and an A38 rule that does not hold keeps it red."""
    world = meeting_a38()
    world.statuses = []
    assert judged(world, SHIPPED) == ("success", f"{APPROVED}\n{FOOTER}")
    world.comments = [comment for comment in world.comments if comment["id"] != 300]  # no author report
    conclusion, summary = judged(world, SHIPPED)
    assert conclusion == "failure"
    assert summary.splitlines() == ["- A38: no author local-CI report comment on this pull request", FOOTER]


APPROVED = "Every condition of the approval policy holds for this head."


def test_a_pull_request_that_meets_every_a38_rule_is_approved_on_the_current_base() -> None:
    world = meeting_a38()
    conclusion, summary = judged(world)
    assert (conclusion, summary.splitlines()[0]) == ("success", APPROVED)
    assert world.unanswered == []  # every read of the gate and the guard was answered from the facts
    # the guard's policy was read at the tip of develop, not at the base GitHub recorded for the head
    policies = [params for _method, path, params in world.calls if path.endswith("/contents/.github/a38.json")]
    assert policies
    assert all(params == {"ref": TIP} for params in policies)


def test_a_report_on_the_tip_of_the_base_counts_as_well() -> None:
    assert judged(meeting_a38(report_base=TIP)) == ("success", f"{APPROVED}\n{FOOTER}")


def test_a_stale_policy_error_fixed_on_the_base_branch_does_not_block() -> None:
    """The #914 case: the A38 policy was broken on develop when the head was pushed and repaired since; GitHub's pull
    request still names the broken base. The gate judges against develop as it is now."""
    world = meeting_a38()
    world.changes[RECORDED] = {**world.changes[RECORDED], ".github/a38.json": a38_policy(valid=False)}
    world.changes[TIP] = {**world.changes[TIP], ".github/a38.json": a38_policy()}
    stale_guard(world)
    # phase 2: the gate's own assessment passes; only the guard's red status of the stale base is left
    assert refused(world) == [f"- CI on the head is not green: {A38_STATUS} (failure)"]
    # phase 3: without the guard's status nothing blocks
    assert judged(world, PHASE_3)[0] == "success"


LINT_ABSENT = "policy classifies workflow jobs absent from the current head"
PHASE_3 = replace(POLICY, a38_guard_removed=(REPO,))
"""The shipped policy with this repository's guard removed (ADR-871 section 7, phase 3)."""


def stale_guard(world: World) -> None:
    """The guard workflow judged the recorded base and refused: its status is red, and in phase 3 it is gone."""
    world.statuses = [{"context": A38_STATUS, "state": "failure", "creator": {"login": GUARD_BOT}}]


FOOTER = "A new head needs a new verdict; this one belongs to this commit only."


def refused(world: World) -> list[str]:
    """The reasons of the red check run the gate published, without the footer."""
    conclusion, summary = judged(world)
    assert conclusion == "failure", summary
    lines = summary.splitlines()
    assert lines[-1] == FOOTER
    return lines[:-1]


def test_a_policy_error_on_the_current_base_blocks_even_when_the_recorded_base_was_fine() -> None:
    world = meeting_a38()
    world.changes[TIP] = {**world.changes[TIP], ".github/a38.json": a38_policy(valid=False)}
    (reason,) = refused(world)
    assert reason.startswith(f"- A38: maintainer config error: invalid .github/a38.json on base {TIP}: ")


def test_no_local_ci_report_blocks() -> None:
    world = meeting_a38()
    world.comments = [comment for comment in world.comments if comment["id"] != 300]
    assert refused(world) == ["- A38: no author local-CI report comment on this pull request"]


def test_a_report_of_another_head_blocks() -> None:
    world = meeting_a38()
    world.comments[1] = report_comment(world, base=RECORDED, head=EARLIER)
    assert refused(world) == ["- A38: head does not match expected"]


def test_a_report_on_a_base_that_is_neither_the_tip_nor_the_recorded_base_blocks() -> None:
    assert refused(meeting_a38(report_base=UNRELATED)) == ["- A38: report outcome does not match the pull request"]


def test_a_report_run_before_review_1_blocks() -> None:
    world = meeting_a38()
    world.comments[1] = report_comment(world, base=RECORDED, recorded_at="2026-12-01T23:00:00Z")
    assert refused(world) == [f"- A38: {REVIEW1_LATER}"]


def test_a_missing_review_1_blocks() -> None:
    world = meeting_a38()
    world.comments = [comment for comment in world.comments if comment["id"] != 100]
    assert refused(world) == [
        "- A38: review completion comment missing",
        f"- A38: {REVIEW1_MISSING}",
        "- review: review completion comment missing",
    ]


def test_a_missing_review_2_blocks() -> None:
    world = meeting_a38()
    world.comments = [comment for comment in world.comments if comment["id"] != 200]
    assert refused(world) == [f"- A38: {SECOND_REVIEW_MISSING}", f"- review: {SECOND_REVIEW_MISSING}"]


def test_a_review_2_with_blocking_defects_blocks() -> None:
    world = meeting_a38()
    world.comments[2] = review_comment(run="second", head=HEAD, at=REVIEW2_AT, comment_id=200, blocking=True)
    assert refused(world) == [f"- A38: {BLOCKING_REVIEW_REASON}", f"- review: {BLOCKING_REVIEW_REASON}"]


def test_an_open_review_thread_blocks() -> None:
    world = meeting_a38()
    author = {"login": "reviewer", "__typename": "User"}
    comments = {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": [{"body": "Fix this.", "author": author}],
    }
    world.threads = [{"isResolved": False, "comments": comments}]
    assert refused(world) == ["- A38: unresolved review threads", "- review: unresolved review threads"]
    world.threads = [{"isResolved": True, "comments": comments}]
    assert judged(world)[0] == "success"


def test_a_workflow_change_without_a_maintainers_approval_blocks() -> None:
    world = meeting_a38()
    world.changes[HEAD] = {**world.changes[HEAD], WORKFLOW: WORKFLOW_YAML + b"# changed\n"}
    world.comments[1] = report_comment(world, base=RECORDED)  # the report names the new file count
    assert refused(world) == [
        f"- {approval_gate.CI_CHANGED}",
        f"- A38: {WORKFLOW} bytes changed vs base; a maintainer must approve the current head",
    ]


def test_a_guard_configuration_change_without_a_maintainers_approval_blocks() -> None:
    world = meeting_a38()
    changed = json.dumps({**json.loads(PR_GUARD), "one_review_authors": ["author"]}).encode()
    world.changes[HEAD] = {**world.changes[HEAD], ".github/pr-guard.json": changed}
    world.comments[1] = report_comment(world, base=RECORDED)
    assert refused(world) == [
        "- A38: .github/pr-guard.json bytes changed vs base; a maintainer must approve the current head"
    ]


def test_an_attribution_of_a_tool_blocks() -> None:
    world = meeting_a38()
    world.commit_messages[HEAD] = "Make the change.\n\nZorbtool-Session: https://zorbtool.example/s/1\n"
    assert refused(world) == [f"- A38: commit {HEAD[:7]} message: AI session header"]


VENDOR_ATTRIBUTION = (
    "Make the change.\n\nClaude-Session: https://session.example/1\nCo-Authored-By: Helper <noreply@anthropic.com>\n"
)
"""A commit message with a session header and a co-author at a vendor's no-reply address, both from the trusted vendor
list (`attribution.TRUSTED`); the display name names no tool, so only the address flags the trailer."""
VENDOR_REASONS = [
    f"- A38: commit {HEAD[:7]} message: AI co-author trailer",
    f"- A38: commit {HEAD[:7]} message: AI session header",
]


VERIFIED = attribution.TRUSTED_PATTERNS.version
HIDDEN = (
    f"- A38: {approval_gate.UNVERIFIABLE}: the organization variable {approval_gate.PATTERNS_VARIABLE} answered 403"
)


def acknowledging(digest: str) -> approval_policy.Policy:
    """The shipped policy with the acknowledgement `a38.attribution` of `digest` (`org_variable` `covered`)."""
    return replace(SHIPPED, a38_org_covered=digest)


def hidden_world() -> World:
    """Today's facts (2026-12-19): no repository variable (404), the organization's answers the App 403."""
    world = meeting_a38()
    world.statuses = []
    world.patterns = None
    world.org_answer = GitHubError("forbidden", status=403)
    return world


def test_both_variables_verified_absent_leave_the_trusted_patterns_which_flag_a_vendors_attribution() -> None:
    """Repository 404 and organization 404: the gate scans with the trusted patterns derived from the vendor list,
    never with none (ADR-871, addendum of 2026-12-19)."""
    world = meeting_a38()
    world.statuses = []
    world.patterns = None
    assert judged(world, SHIPPED) == ("success", f"{APPROVED}\n{FOOTER}")  # a clean pull request passes
    world.commit_messages[HEAD] = VENDOR_ATTRIBUTION
    conclusion, summary = judged(world, SHIPPED)
    assert conclusion == "failure"
    assert summary.splitlines()[:-1] == VENDOR_REASONS
    world.commit_messages[HEAD] = "Make the change.\n\nCo-Authored-By: Claude <someone@example.com>\n"
    conclusion, summary = judged(world, SHIPPED)
    assert summary.splitlines()[:-1] == [f"- A38: commit {HEAD[:7]} message: AI co-author trailer"]


def test_an_unreadable_organization_variable_fails_closed_without_the_acknowledgement() -> None:
    world = hidden_world()
    conclusion, summary = judged(world, SHIPPED)  # the shipped policy carries no acknowledgement
    assert conclusion == "failure"
    assert summary.splitlines()[:-1] == [f"{HIDDEN}; no a38.attribution covers it"]


def test_the_acknowledgement_of_the_current_trusted_set_lets_the_trusted_patterns_judge_alone() -> None:
    world = hidden_world()
    assert judged(world, acknowledging(VERIFIED)) == ("success", f"{APPROVED}\n{FOOTER}")
    world.commit_messages[HEAD] = VENDOR_ATTRIBUTION  # the trusted patterns still scan
    assert judged(world, acknowledging(VERIFIED))[1].splitlines()[:-1] == VENDOR_REASONS


def test_an_acknowledgement_of_another_trusted_set_fails_closed() -> None:
    """Any change of the trusted set changes its digest: the question is open again until a person re-verifies."""
    conclusion, summary = judged(hidden_world(), acknowledging("0" * 64))
    assert conclusion == "failure"
    assert summary.splitlines()[:-1] == [f"{HIDDEN}; a38.attribution names another trusted set"]


def test_an_unauthorized_or_failed_read_never_passes() -> None:
    world = hidden_world()
    world.org_answer = GitHubError("unauthorized", status=401)
    conclusion, summary = judged(world, acknowledging(VERIFIED))  # an acknowledgement covers a 403 only
    assert conclusion == "failure"
    assert summary.splitlines()[:-1] == [
        f"- A38: {approval_gate.UNVERIFIABLE}: the organization variable {approval_gate.PATTERNS_VARIABLE} answered "
        "401; a38.attribution covers a 403 only"
    ]
    world.org_answer = GitHubError("server_error", status=500, retryable=True)
    world.calls.clear()
    with pytest.raises(GitHubError):  # the round fails and withdraws a success of the pull request (`judge_repo`)
        asyncio.run(
            approval_gate.judge(world, approval_gate.Gate(), SHIPPED, RULE, repo=REPO, number=NUMBER)  # type: ignore[arg-type]
        )
    assert not [path for method, path, _ in world.calls if method == "POST"]  # nothing published


def test_a_readable_organization_variable_is_added_also_with_an_acknowledgement() -> None:
    world = hidden_world()
    world.org_answer = PATTERNS
    world.commit_messages[HEAD] = "Make the change.\n\nZorbtool-Session: https://zorbtool.example/s/1\n"
    assert refused_with(world, acknowledging(VERIFIED)) == [f"- A38: commit {HEAD[:7]} message: AI session header"]
    world.org_answer = '{"tool_tokens": []}'
    (reason,) = refused_with(world, SHIPPED)
    assert reason.startswith("- A38: AI attribution patterns are invalid")


def refused_with(world: World, policy: approval_policy.Policy) -> list[str]:
    conclusion, summary = judged(world, policy)
    assert conclusion == "failure", summary
    return summary.splitlines()[:-1]


def test_a_readable_variable_adds_to_the_trusted_patterns() -> None:
    world = meeting_a38()
    world.commit_messages[HEAD] = VENDOR_ATTRIBUTION + "Zorbtool-Session: https://zorbtool.example/s/1\n"
    assert refused(world) == VENDOR_REASONS  # one reason per kind: the variable's header and the trusted one
    world.commit_messages[HEAD] = "Make the change.\n\nCo-Authored-By: Helper <noreply@zorbtool.example>\n"
    assert refused(world) == [f"- A38: commit {HEAD[:7]} message: AI co-author trailer"]  # the variable's address


@pytest.mark.parametrize(
    ("variable", "detail"),
    [
        ("", "AI attribution patterns are not configured"),
        (
            json.dumps({**json.loads(PATTERNS), "tool_tokens": []}),
            "AI attribution patterns are invalid: tool_tokens must be a non-empty list",
        ),
        (
            json.dumps({**json.loads(PATTERNS), "tool_tokens": [f"tool{index}" for index in range(50)]}),
            "AI attribution patterns are invalid: tool_tokens has more than 50 entries",
        ),
    ],
)
def test_an_invalid_variable_or_a_union_over_the_limits_fails_closed(variable: str, detail: str) -> None:
    """A readable variable is never dropped: one the guard refuses, or one whose union with the trusted patterns is
    over the guard's limits (50 valid entries of its own here), fails every assessment with the guard's reason."""
    world = meeting_a38()
    world.patterns = variable
    (reason,) = refused(world)
    assert reason.startswith(f"- A38: {detail}"), reason


def test_a_verdict_does_not_outlive_a_change_of_the_patterns() -> None:
    """Every judgment reads the patterns anew: a judgment of the same head after a change of them (an event's, or the
    sweep's after `REJUDGE_S`) replaces the success on the old patterns by the verdict on the new ones."""
    world = meeting_a38()
    world.statuses = []
    world.patterns = None
    world.commit_messages[HEAD] = "Make the change.\n\nZorbtool-Session: https://zorbtool.example/s/1\n"
    gate = approval_gate.Gate(clock=lambda: 100.0)

    def judge() -> tuple[str, str]:
        world.calls.clear()
        asyncio.run(approval_gate.judge(world, gate, SHIPPED, RULE, repo=REPO, number=NUMBER))  # type: ignore[arg-type]
        return world.verdict()

    assert judge()[0] == "success"  # the trusted patterns know no such tool
    assert gate.published[(REPO.lower(), HEAD)] == approval_gate.digest("success", (), HEAD)
    world.patterns = PATTERNS  # the variable becomes readable and names the tool
    assert judge() == ("failure", f"- A38: commit {HEAD[:7]} message: AI session header\n{FOOTER}")
    assert gate.judged[(REPO.lower(), NUMBER)] == (HEAD, 100.0)  # the head and when, no version of the patterns
    assert gate.published[(REPO.lower(), HEAD)] != approval_gate.digest("success", (), HEAD)
    # the variable goes and the organization's becomes unreadable: no success is kept from before
    world.patterns = None
    world.commit_messages[HEAD] = "Make the change.\n"
    world.org_answer = GitHubError("forbidden", status=403)
    assert judge()[0] == "failure"
    assert gate.published[(REPO.lower(), HEAD)] != approval_gate.digest("success", (), HEAD)


def test_the_guards_status_stays_required_in_phase_2() -> None:
    """Both judge until the removal (ADR-871 section 7): a red or missing guard status blocks a head the gate's own
    assessment passes."""
    world = meeting_a38()
    world.statuses = [{"context": A38_STATUS, "state": "failure", "creator": {"login": GUARD_BOT}}]
    assert refused(world) == [f"- CI on the head is not green: {A38_STATUS} (failure)"]
    world.statuses = []
    assert refused(world) == [f"- required check missing on the head: {A38_STATUS}"]


def test_a_head_behind_the_base_is_reviewed_after_its_merge_base() -> None:
    """Review coverage counts the commits after the pull request's base: for a head that does not contain the tip of
    develop that is the merge base, so the reviews of an earlier head still cover a later markdown-only commit. (The
    author has write, so no local CI report is asked; a report needs Review 1 of the head itself.)"""
    world = meeting_a38()
    world.parents[EARLIER] = ROOT
    world.parents[HEAD] = EARLIER
    world.changes[EARLIER] = world.changes.pop(HEAD)
    world.changes[HEAD] = {"docs/change.md": b"a note\n"}
    world.pull_commits = [EARLIER, HEAD]
    world.permissions["author"] = "write"
    world.comments = [
        review_comment(run="first", head=EARLIER, at=REVIEW1_AT, comment_id=100),
        review_comment(run="second", head=EARLIER, at=REVIEW2_AT, comment_id=200),
    ]
    stale_guard(world)
    # phase 2: the gate's own judgment passes; only the guard's red status (its own view, below) is left
    assert refused(world) == [f"- CI on the head is not green: {A38_STATUS} (failure)"]
    assert judged(world, PHASE_3)[0] == "success"

    # the guard workflow measures against the base GitHub recorded, which the head does not contain: there the
    # reviews of the earlier head cover nothing (`reviews_sync` without `current` reads as the guard does)
    async def guard_view() -> Any:
        api = approval_gate.GateApi(world, asyncio.get_running_loop())  # type: ignore[arg-type]
        return await asyncio.to_thread(approval_gate.reviews_sync, api, RULE, REPO, NUMBER, False)

    reasons, _waiver, head = asyncio.run(guard_view())
    assert head == HEAD
    assert reasons == (
        f"review head does not match the pull request (review head {EARLIER[:12]}, current head {HEAD[:12]})",
    )


def test_a_workflow_job_the_base_branch_added_after_the_branch_point_asks_to_take_develop() -> None:
    """The guard classifies the head's own workflow jobs against the policy of the judged base: a job `develop` added
    to its workflows and to `a38.json` after the branch point is absent from the head, so the head fails closed until
    it takes `develop` (ADR-871 addendum, a named reason to take the base; the report could not have run that job)."""
    world = meeting_a38()
    lint = ".github/workflows/lint.yml"
    policy = json.loads(a38_policy())
    policy["jobs"].append(
        {"id": "lint", "name": "Lint", "command": "lint", "timeout_s": 60, "workflow": lint, "job": "lint"}
    )
    world.changes[TIP] = {
        **world.changes[TIP],
        lint: WORKFLOW_YAML.replace(b"pytest:", b"lint:"),
        ".github/a38.json": json.dumps(policy).encode(),
    }
    reasons = refused(world)
    assert any(reason.startswith(f"- A38: {LINT_ABSENT}") for reason in reasons), reasons
    # taken develop in: the head holds the job, and a report of the new head runs it - the gate approves again
    world.parents[HEAD] = TIP
    world.recorded_base = TIP  # the push of the merged head moves GitHub's recorded base as well
    world.comments[1] = report_comment(world, base=TIP, jobs=("pytest", "lint"))
    assert judged(world)[0] == "success"


def test_an_unreadable_tip_or_merge_base_never_passes() -> None:
    world = meeting_a38()
    world.tip = "4" * 40  # a branch GitHub names whose commit it cannot compare
    assert refused(world) == [
        f"- A38: assessment unreadable: GuardError: {approval_gate.NO_MERGE_BASE}",
        f"- review: review rule unreadable: GuardError: {approval_gate.NO_MERGE_BASE}",
    ]


@pytest.mark.parametrize("answer", [{"object": {"sha": "not a sha"}}, {"object": None}, []])
def test_a_tip_github_answers_without_a_commit_fails_closed(answer: Any) -> None:
    world = meeting_a38()
    original = world._get

    def get(path: str, query: dict[str, list[str]]) -> Any:
        return answer if path.endswith("/git/ref/heads/develop") else original(path, query)

    world._get = get  # type: ignore[method-assign]
    assert refused(world) == [
        f"- A38: assessment unreadable: GuardError: {approval_gate.BASE_TIP_UNREADABLE}",
        f"- review: review rule unreadable: GuardError: {approval_gate.BASE_TIP_UNREADABLE}",
    ]


def test_the_current_snapshot_names_the_tip_the_recorded_base_and_the_merge_base() -> None:
    world = meeting_a38()

    async def main() -> Any:
        api = approval_gate.GateApi(world, asyncio.get_running_loop())  # type: ignore[arg-type]
        return await asyncio.to_thread(approval_gate.current_pull, api, REPO, NUMBER)

    snap = asyncio.run(main())
    assert (snap.base_sha, snap.report_bases, snap.review_base_sha) == (TIP, (RECORDED,), ROOT)
    world.recorded_base = TIP  # pushed after develop's last move: nothing else to allow
    snap = asyncio.run(main())
    assert (snap.base_sha, snap.report_bases, snap.review_base_sha) == (TIP, (), ROOT)


def test_the_owner_waiver_lifts_review_2_in_the_inline_assessment_too() -> None:
    world = meeting_a38()
    world.comments = [comment for comment in world.comments if comment["id"] != 200]
    line = {"id": 400, "created_at": REVIEW2_AT, "user": {"id": 42}, "body": f"ohne review 2: {HEAD[:9]} hotfix"}
    world.comments.append(line)
    gate = approval_gate.Gate(clock=lambda: 100.0)
    waiving = replace(RULE, waiver_accounts=frozenset({42}))
    asyncio.run(approval_gate.judge(world, gate, POLICY, waiving, repo=REPO, number=NUMBER))  # type: ignore[arg-type]
    assert world.verdict() == ("success", f"{APPROVED}\n{FOOTER}")
    # the waiver lifts nothing else: without a report the head stays red
    world.comments = [comment for comment in world.comments if comment["id"] != 300]
    world.calls.clear()
    gate = approval_gate.Gate(clock=lambda: 100.0)
    asyncio.run(approval_gate.judge(world, gate, POLICY, waiving, repo=REPO, number=NUMBER))  # type: ignore[arg-type]
    conclusion, summary = world.verdict()
    assert conclusion == "failure"
    assert summary.splitlines()[:-1] == ["- A38: no author local-CI report comment on this pull request"]


REMINDER = "review prompt must check CONTRIBUTING.md and REVIEW.md read-only"


def test_review_md_binds_as_the_judged_base_holds_it_not_the_older_merge_base() -> None:
    """A branch made before REVIEW.md existed: the base it merges into has it, so its review lanes need the reminder,
    although the merge base (which only the ancestry of covering reviews is measured after) has no REVIEW.md."""
    world = meeting_a38()
    del world.changes[ROOT]["REVIEW.md"]
    world.changes[TIP] = {**world.changes[TIP], "REVIEW.md": b"# Review rules\n"}
    world.comments[0] = review_comment(run="first", head=HEAD, at=REVIEW1_AT, comment_id=100, prompt=PLAIN_PROMPT)
    world.comments[2] = review_comment(run="second", head=HEAD, at=REVIEW2_AT, comment_id=200, prompt=PLAIN_PROMPT)
    reasons = refused(world)
    assert f"- A38: {REMINDER}" in reasons
    assert f"- review: {REMINDER}" in reasons
    # where no base holds REVIEW.md, the same lanes need no reminder
    del world.changes[TIP]["REVIEW.md"]
    assert judged(world)[0] == "success"


def test_the_gate_needs_no_git_worktree_of_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """On an installed runner the guard cannot name its own revision (`resolve_runtime_revision` refuses); the gate
    hands it one, so its assessment still runs."""

    def installed(*_args: Any, **_kwargs: Any) -> str:
        raise GuardError("A38 runtime revision is unavailable for this installed runtime")

    monkeypatch.setattr(a38_guard, "resolve_runtime_revision", installed)
    assert judged(meeting_a38())[0] == "success"


# -- pull request records: the local CI record decides (switch `records_decide` of the hub) ----------------------------


PYTEST_DIGEST = local_ci_gate.job_digest("pytest", "Pytest", "pytest", 600)
"""The digest of the definition of the policy's job `pytest` (`a38_policy`)."""


def pytest_job(result: str = "pass", exit_code: int = 0, timeout_ms: int = 600_000) -> local_ci_gate.Job:
    """The record's job `pytest`, run with the policy's definition."""
    return local_ci_gate.Job("pytest", result, exit_code, 1000, timeout_ms, PYTEST_DIGEST)


def ci_record(**change: Any) -> local_ci_gate.Record:
    """The hub's local CI record of the head that meets the gate: run on `RECORDED` after Review 1, `pytest` passed."""
    fields: dict[str, Any] = {
        "ran_at": datetime(2026, 12, 2, 1, 0, tzinfo=UTC),
        "base_sha": RECORDED,
        "private": False,
        "omitted": None,
        "jobs": (pytest_job(),),
    }
    fields.update(change)
    return local_ci_gate.Record(**fields)


def deciding(monkeypatch: pytest.MonkeyPatch, found: local_ci_gate.Records) -> World:
    """`meeting_a38` without the author's report comment, while the hub answers `found` for the head
    (`a38_local_ci.read`)."""

    async def read(_context: Any, repo: str, number: int, head: str) -> local_ci_gate.Records:
        assert (repo, number, head) == (REPO, NUMBER, HEAD)
        return found

    monkeypatch.setattr(a38_local_ci, "read", read)
    world = meeting_a38()
    world.comments = [comment for comment in world.comments if comment["id"] != 300]
    return world


def test_while_the_records_decide_the_record_takes_the_place_of_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate judges the hub's record instead of a report comment: a record that meets every rule approves the
    head without any report comment, also as the second of two records."""
    world = deciding(monkeypatch, local_ci_gate.Records(records=(ci_record(),)))
    assert judged(world) == ("success", f"{APPROVED}\n{FOOTER}")
    failed = ci_record(jobs=(pytest_job("fail", 1),))
    world = deciding(monkeypatch, local_ci_gate.Records(records=(failed, ci_record(base_sha=TIP))))
    assert judged(world)[0] == "success"


def test_while_the_records_decide_a_report_comment_counts_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    world = deciding(monkeypatch, local_ci_gate.Records())
    world.comments.insert(1, report_comment(world, base=RECORDED))
    assert refused(world) == [f"- A38: {local_ci_gate.NONE_RECORDED}"]


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (ci_record(ran_at=datetime(2026, 12, 1, 23, 0, tzinfo=UTC)), REVIEW1_LATER),
        (ci_record(jobs=(pytest_job("fail", 1),)), "pytest: result is fail"),
        (ci_record(jobs=(pytest_job(timeout_ms=300_000),)), "pytest: timeout_s does not match policy"),
        (ci_record(jobs=()), "required ids do not match policy"),
        # a run of another definition of the job: its digest is not the policy's
        (ci_record(jobs=(replace(pytest_job(), digest="f" * 64),)), "pytest: name does not match policy"),
        (ci_record(jobs=(replace(pytest_job(), digest="f" * 64),)), "pytest: command does not match policy"),
        (ci_record(base_sha=UNRELATED), "report outcome does not match the pull request"),
        (ci_record(private=True), "private does not match expected"),
        (ci_record(omitted="markdown"), "markdown-only omission is not independently confirmed"),
    ],
)
def test_while_the_records_decide_a_record_that_breaks_a_rule_blocks(
    monkeypatch: pytest.MonkeyPatch, record: local_ci_gate.Record, reason: str
) -> None:
    world = deciding(monkeypatch, local_ci_gate.Records(records=(record,)))
    assert reason in [line.removeprefix("- A38: ") for line in refused(world)]


def test_while_the_records_decide_an_unread_record_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    world = deciding(monkeypatch, local_ci_gate.Records(unread=a38_local_ci.UNREACHABLE))
    assert refused(world) == [f"- A38: {local_ci_gate.UNREAD.format(why=a38_local_ci.UNREACHABLE)}"]


@pytest.mark.parametrize(
    ("review_at", "reasons"),
    [
        (REVIEW1_AT, []),
        ("", [f"- A38: {a38_guard.REVIEW1_UNRECORDED}"]),
        ("2026-12-02T03:00:00.000Z", [f"- A38: {a38_guard.REVIEW1_RECORD_LATER}"]),
    ],
    ids=["after-the-record", "no-clean-record", "before-the-record"],
)
def test_while_the_review_records_decide_the_report_is_ordered_after_the_review_1_record(
    monkeypatch: pytest.MonkeyPatch, review_at: str, reasons: list[str]
) -> None:
    """The time of the clean, counting Review 1 record of the head (`Reviews.review1_at`, which `_review_facts` names
    while the review records decide) takes the place of the first Review 1 comment's: the local CI record's run must
    have started after it (`REVIEW1_RECORD_LATER`, which names the record, not a comment), and without such a record
    no report counts (`REVIEW1_UNRECORDED`), also when a Review 1 comment of the head exists."""

    async def facts(*_args: Any, **_named: Any) -> tuple[tuple[str, ...], bool, str]:
        return (), False, review_at

    monkeypatch.setattr(approval_gate, "_review_facts", facts)
    world = deciding(monkeypatch, local_ci_gate.Records(records=(ci_record(),)))
    if reasons:
        assert refused(world) == reasons
    else:
        assert judged(world)[0] == "success"
