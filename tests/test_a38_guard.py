"""End-to-end tests for dfx pr guard with a fake GitHub API.

Does not execute network I/O or pull-request code. Safe YAML only.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import json
import os
import runpy
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
import unittest
from typing import Any
from unittest import mock

try:
    import pytest

    pytestmark = pytest.mark.no_pg
except ImportError:
    pass


from agent_cli import (  # noqa: E402
    a38_errors,
    a38_guard,
    a38_review,
    held_run_drain,
    readme_only,
)
from agent_cli.a38 import (  # noqa: E402
    inventory_omit_reason,
    report_outcome_lines,
    report_table_lines,
)
from agent_cli.a38_review import render_review_record  # noqa: E402
from a38_attribution_support import (  # noqa: E402
    ATTRIBUTION_PATTERNS,
    ATTRIBUTION_PATTERNS_JSON,
)
from agent_cli.local_ci import parse_comment  # noqa: E402
from agent_cli.readme_only import GUARD_WORKFLOW_PATH  # noqa: E402
from agent_cli.a38_guard import (  # noqa: E402
    GUARD_MARKER,
    GITHUB_ACTIONS_BOT_ID,
    Assessment,
    GitHubApi,
    GuardError,
    RateLimitError,
    LOCAL_CI_BEGIN,
    LOCAL_CI_END,
    assess_pull,
    check_workflows_against_policy,
    event_should_ignore,
    fetch_merge_base,
    fetch_pull,
    find_tool_attribution,
    list_workflow_paths,
    parse_attribution_patterns,
    load_ready_timeline,
    looks_like_report,
    main,
    pick_latest_author_report,
    _report_fingerprint,
    publish_assessment,
    reconcile_event,
    reconcile_pull,
    status_context_enforce,
    status_context_observe,
    workflow_blobs_at,
)


HEAD = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
BASE = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
BASE2 = "cccccccccccccccccccccccccccccccccccccccc"
# Immutable tip of the trusted default branch used to locate pr-guard.json.
DEFAULT_TIP = "dddddddddddddddddddddddddddddddddddddddd"
# Merge-base commit for the stale-branch approval tests.
MERGE_BASE = "ffffffffffffffffffffffffffffffffffffffff"
REPO = "example/public-app"
AUTHOR_ID = 1001
BOT_ID = GITHUB_ACTIONS_BOT_ID
OUTSIDER_ID = 2002
APP_BOT_ID = 51515151
APP_SLUG = "example-app"
APP_LOGIN = "example-app[bot]"
# Placeholder tool names; tests/conftest.py configures them for every test.
PATTERNS = parse_attribution_patterns(ATTRIBUTION_PATTERNS_JSON)
AI_COMMIT_MESSAGE = (
    "Co-Authored-By: Tool-A Agent 5 <noreply@tool-a.example>\n"
    "Tool-A-Session: https://tool-a.example/code/session_01ELTd6i5zDSC7RzsVV8DsxK"
)
GENERATED_WITH_BANNER = (
    "🤖 Generated with [Tool-A Code](https://tool-a.example/code)"
)


def _clean_commit(
    *,
    sha: str = HEAD,
    message: str = "feat: ok\n",
    author_name: str = "author",
    author_email: str = "author@example.com",
    login: str = "author",
) -> dict[str, Any]:
    return {
        "sha": sha,
        "commit": {
            "message": message,
            "author": {"name": author_name, "email": author_email},
            "committer": {"name": author_name, "email": author_email},
        },
        "author": {"id": AUTHOR_ID, "login": login},
        "committer": {"id": AUTHOR_ID, "login": login},
    }


def _pr_guard_config(
    *,
    enforce: list[str] | None = None,
    exclude: list[str] | None = None,
    default: str = "enforce",
) -> dict:
    return {
        "schema": "pr-guard/v1",
        "a38": {
            "enforce": list(enforce or []),
            "exclude": list(exclude or []),
            "default": default,
        },
    }


def _policy(
    *,
    mode: str = "enforce",
    jobs: list | None = None,
    exclusions: list | None = None,
    readme_only: dict | None = None,
) -> dict:
    payload = {
        "schema": "a38/v1",
        "standard": "A38",
        "documentation": "docs/a38.md",
        "mode": mode,
        "jobs": jobs
        or [
            {
                "id": "pytest",
                "name": "Pytest",
                "command": "pytest",
                "timeout_s": 600,
                "workflow": ".github/workflows/test.yml",
                "job": "pytest",
            }
        ],
        "exclusions": exclusions or [],
    }
    if readme_only is not None:
        payload["readme_only"] = readme_only
    return payload


def _workflow_yaml(jobs: list[str]) -> bytes:
    lines = ["name: test", "on: [push]", "jobs:"]
    for job in jobs:
        lines.append(f"  {job}:")
        lines.append("    runs-on: ubuntu-latest")
        lines.append("    steps:")
        lines.append("      - run: echo ok")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _report_comment(
    *,
    head: str = HEAD,
    repo: str = REPO,
    private: bool = False,
    result: str = "pass",
    exit_code: int = 0,
    readme_only: bool = False,
    markdown_only: bool = False,
    duration_s: float = 1.0,
    extra_runs: list[dict[str, Any]] | None = None,
    changed_paths: list[str] | None = None,
    include_outcome: bool = True,
    base_sha: str = BASE,
) -> str:
    payload: dict[str, Any] = {
        "schema": "dfx-local-ci/v1",
        "repo": repo,
        "head": head,
        "private": private,
        "recorded_at": "2026-09-05T12:00:00Z",
        "required": ["pytest"],
        "runs": extra_runs
        if extra_runs is not None
        else [
            {
                "id": "pytest",
                "name": "Pytest",
                "command": "pytest",
                "result": result,
                "exit_code": exit_code,
                "duration_s": duration_s,
                "timeout_s": 600,
            }
        ],
    }
    if readme_only:
        payload["readme_only"] = True
    if markdown_only:
        payload["markdown_only"] = True
    block = f"{LOCAL_CI_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{LOCAL_CI_END}\n"
    if not include_outcome:
        return "EN: ready\n" + block
    paths = [] if changed_paths is None else changed_paths
    report = parse_comment(block)
    omit = None
    if any(run.result == "not_applicable" for run in report.runs):
        derived = inventory_omit_reason(paths)
        omit = derived or None
    facts = "\n".join(
        report_outcome_lines(
            report,
            base_sha=base_sha,
            changed_paths=paths,
            omit_reason=omit,
        )
    )
    table = "\n".join(report_table_lines(report))
    return f"EN: ready\n{facts}\n{table}\n{block}"


def _b64(data: bytes) -> dict:
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(data).decode("ascii"),
    }


class FakeAPI:
    """In-memory GitHub API for guard tests."""

    def __init__(self) -> None:
        self.pull: dict[str, Any] = self._pull(HEAD, BASE, state="open")
        self.comments: list[dict[str, Any]] = []
        self.comment_reads = 0
        self.append_author_comment_on_read: tuple[int, dict[str, Any]] | None = None
        self.satisfy_review = True
        # Comment reads after this one no longer inject a declaration.
        self.satisfy_review_until_read: int | None = None
        self.include_second_review = True
        # Creation time of the injected first-run (Review 1) comment.
        self.first_review_at = "2026-09-05T06:00:00Z"
        self.review_threads: list[dict[str, Any]] = []
        self.files: dict[tuple[str, str], bytes] = {}
        self.tree_paths: dict[str, list[str]] = {
            HEAD: [".github/workflows/test.yml"],
            BASE: [".github/workflows/test.yml"],
        }
        self.statuses: list[dict[str, Any]] = []
        self.writes: list[str] = []
        self.user: dict[str, Any] | None = {"id": BOT_ID, "login": "github-actions[bot]"}
        self.user_endpoint_denied = False
        self.users_by_login: dict[str, dict[str, Any]] = {}
        # None keeps the official Actions bot record on the hardcoded user route.
        self.actions_bot_user: dict[str, Any] | None = None
        # None keeps the created comment authored by the Actions bot id.
        self.created_comment_author_id: int | None = None
        self.denied_prefixes: list[str] = []
        self._comment_seq = 10
        self._status_seq = 50
        self.mutate_head_on_publish: str | None = None
        # Merge-base sha returned by the compare route; None keeps a 404.
        self.merge_base: str | None = None
        self.open_pulls: list[int] = [1]
        self.commit_pulls: list = []
        self.head_pulls: list = []
        self.reviews: list[dict[str, Any]] = []
        self.permissions: dict[str, dict[str, Any]] = {}
        self.pull_files: list[dict[str, Any]] = []
        # Logins that return HTTP 404 from the collaborator permission endpoint.
        self.permission_404: set[str] = set()
        self.timeline: list[dict[str, Any]] = []
        self.timeline_404 = False
        # Branch/tag ref → immutable commit SHA for GET /commits/{ref}.
        self.ref_commits: dict[str, str] = {
            "develop": DEFAULT_TIP,
            "main": DEFAULT_TIP,
            "integration": DEFAULT_TIP,
            "release": DEFAULT_TIP,
        }
        self.commits: list[dict[str, Any]] = [_clean_commit()]
        wf = _workflow_yaml(["pytest"])
        self.files[(BASE, ".github/a38.json")] = json.dumps(_policy()).encode()
        self.files[(BASE, ".github/workflows/test.yml")] = wf
        self.files[(HEAD, ".github/workflows/test.yml")] = wf

    def set_pr_guard_config(self, config: dict | None, *, revision: str = DEFAULT_TIP) -> None:
        key = (revision, ".github/pr-guard.json")
        if config is None:
            self.files.pop(key, None)
            return
        self.files[key] = json.dumps(config).encode()

    def _pull(
        self,
        head: str,
        base: str,
        *,
        state: str = "open",
        draft: bool = False,
        title: str = "",
        body: str = "",
    ) -> dict[str, Any]:
        return {
            "number": 1,
            "state": state,
            "draft": draft,
            "title": title,
            "body": body,
            "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
            "head": {"sha": head, "repo": {"full_name": REPO, "default_branch": "feature"}},
            "base": {
                "sha": base,
                "ref": "develop",
                "repo": {
                    "private": False,
                    "full_name": REPO,
                    # Trusted default branch locates configuration only.
                    "default_branch": "develop",
                },
            },
        }

    def request_fn(self, method: str, url: str, body: bytes | None = None) -> tuple[int, Any, dict[str, str]]:
        method_u = method.upper()
        parsed = url
        if parsed.startswith("https://api.github.com"):
            path = parsed[len("https://api.github.com") :]
        else:
            path = parsed
        path_only = path.split("?", 1)[0]
        for prefix in self.denied_prefixes:
            if path_only.startswith(prefix) or path.startswith(prefix):
                return 403, {"message": "denied"}, {}

        if method_u == "POST" and path_only == "/graphql":
            raw = body.decode() if isinstance(body, (bytes, bytearray)) else (body or "")
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {}
            if "reviewThreads" in str(payload.get("query", "")):
                return 200, {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": list(self.review_threads),
                                }
                            }
                        }
                    }
                }, {}

        if method_u == "GET" and path_only == "/user":
            if self.user_endpoint_denied or self.user is None:
                return 403, {"message": "denied"}, {}
            return 200, self.user, {}

        if method_u == "GET" and path_only == "/users/github-actions%5Bbot%5D":
            if self.actions_bot_user is not None:
                return 200, self.actions_bot_user, {}
            return 200, {"id": BOT_ID, "login": "github-actions[bot]"}, {}
        if method_u == "GET" and path_only == "/users/github-actions[bot]":
            if self.actions_bot_user is not None:
                return 200, self.actions_bot_user, {}
            return 200, {"id": BOT_ID, "login": "github-actions[bot]"}, {}
        if method_u == "GET" and path_only.startswith("/users/"):
            from urllib.parse import unquote

            login = unquote(path_only[len("/users/") :])
            record = self.users_by_login.get(login)
            if record is not None:
                return 200, record, {}

        if (
            method_u == "GET"
            and path_only == f"/repos/{REPO}/compare/{BASE}...{HEAD}"
        ):
            if self.merge_base is not None:
                return 200, {"merge_base_commit": {"sha": self.merge_base}}, {}
            return 404, {"message": "Not Found"}, {}
        if method_u == "GET" and path_only == f"/repos/{REPO}/pulls/1":
            return 200, self.pull, {}
        if method_u == "GET" and path_only == f"/repos/{REPO}/pulls/1/commits":
            return 200, list(self.commits), {}
        if method_u == "GET" and path_only == f"/repos/{REPO}/pulls/1/files":
            return 200, list(self.pull_files), {}
        if method_u == "GET" and path_only == f"/repos/{REPO}/pulls/1/reviews":
            return 200, self.reviews, {}
        if method_u == "GET" and "/collaborators/" in path_only:
            from urllib.parse import unquote

            login = unquote(path_only.split("/collaborators/")[1].split("/")[0])
            if login in self.permission_404:
                return 404, {"message": "Not Found"}, {}
            return 200, self.permissions.get(
                login,
                {
                    "permission": "read",
                    "user": {"id": OUTSIDER_ID, "type": "User"},
                },
            ), {}

        if method_u == "GET" and path_only.startswith(f"/repos/{REPO}/issues/1/timeline"):
            if self.timeline_404:
                return 404, {"message": "Not Found"}, {}
            page = int(parse_qs(urlparse(path).query).get("page", ["1"])[0])
            per_page = 100
            start = (page - 1) * per_page
            chunk = self.timeline[start : start + per_page]
            headers: dict[str, str] = {}
            last_page = max(1, (len(self.timeline) + per_page - 1) // per_page)
            base = (
                f"https://api.github.com/repos/{REPO}/issues/1/timeline"
                f"?per_page=100&page="
            )
            rels: list[str] = []
            if page > 1:
                rels.append(f'<{base}{page - 1}>; rel="prev"')
                rels.append(f'<{base}1>; rel="first"')
            if page < last_page:
                rels.append(f'<{base}{page + 1}>; rel="next"')
                rels.append(f'<{base}{last_page}>; rel="last"')
            if rels:
                headers["link"] = ", ".join(rels)
            return 200, chunk, headers

        if (
            method_u == "GET"
            and path_only.startswith(f"/repos/{REPO}/commits/")
            and path_only.endswith("/pulls")
        ):
            return 200, list(self.commit_pulls), {}

        if (
            method_u == "GET"
            and path_only.startswith(f"/repos/{REPO}/commits/")
            and not path_only.endswith("/statuses")
        ):
            from urllib.parse import unquote

            ref = unquote(path_only[len(f"/repos/{REPO}/commits/") :])
            committed = {"commit": {"committer": {"date": "2020-01-01T00:00:00Z"}}}
            if ref in self.ref_commits:
                return 200, {"sha": self.ref_commits[ref], **committed}, {}
            if a38_guard.HEAD_SHA_RE.fullmatch(ref.lower() if isinstance(ref, str) else ""):
                return 200, {"sha": ref.lower(), **committed}, {}
            return 404, {"message": "Not Found"}, {}

        if (
            method_u == "GET"
            and path_only == f"/repos/{REPO}/pulls"
            and "head" in parse_qs(urlparse(path).query)
        ):
            return 200, list(self.head_pulls), {}

        if method_u == "GET" and path_only == f"/repos/{REPO}/pulls":
            items = [{"number": n} for n in self.open_pulls]
            return 200, items, {}

        if method_u == "GET" and path_only.startswith(f"/repos/{REPO}/issues/1/comments"):
            # Simple single-page or multi-page via page= query
            self.comment_reads += 1
            if (
                self.satisfy_review_until_read is not None
                and self.comment_reads > self.satisfy_review_until_read
            ):
                self.satisfy_review = False
            pending = self.append_author_comment_on_read
            if pending is not None and self.comment_reads == pending[0]:
                self.comments.append(pending[1])
                self.append_author_comment_on_read = None
            page = int(parse_qs(urlparse(path).query).get("page", ["1"])[0])
            per_page = 100
            start = (page - 1) * per_page
            chunk = self.comments[start : start + per_page]
            headers: dict[str, str] = {}
            if self.satisfy_review and start + per_page >= len(self.comments):
                head = self.pull["head"]["sha"]
                lanes = [
                    {"id": lane, "result": "pass", "status": "complete"}
                    for lane in (
                        "conformity-a",
                        "logic-a",
                    )
                ]
                declaration = {
                    "schema": "a38-review/v1",
                    "head": head,
                    "passes": 1,
                    "defects": 0,
                    "lanes": lanes,
                }
                # The posted block stays v1. The human record still needs
                # the lane facts; they are not part of the v1 object.
                record = {
                    **declaration,
                    "lanes": [
                        {
                            **lane,
                            "provider": "Acme",
                            "model": "Acme model",
                            "model_number": "acme-1",
                            "prompt": (
                                "Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files."
                            ),
                        }
                        for lane in lanes
                    ],
                }
                chunk = list(chunk)
                chunk.append({
                    "id": 9_000_000_000,
                    # Before the reports of `_report_comment` (recorded
                    # 2026-09-05T12:00:00Z): their run started after this
                    # defect-free Review 1 comment of the head (ADR-655).
                    "created_at": self.first_review_at,
                    "updated_at": self.first_review_at,
                    "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
                    "body": (
                        "EN:\n"
                        "First review with Acme model\n"
                        "Ready after 1 review passes.\n"
                        "The change is covered.\n"
                        "\n"
                        "DE:\n"
                        "Erster Review mit Acme model\n"
                        "Bereit nach 1 Review-Durchläufen.\n"
                        "Die Änderung ist abgedeckt.\n"
                        "\n"
                        + render_review_record(record)
                        + "<!-- A38-REVIEW:v1 -->\n"
                        "```json\n"
                        + json.dumps(declaration)
                        + "\n```\n"
                        "<!-- /A38-REVIEW:v1 -->\n"
                    ),
                })
                second_lanes = [
                    {"id": lane, "result": "pass", "status": "complete"}
                    for lane in ("conformity-b", "logic-b")
                ]
                second_declaration = {
                    "schema": "a38-review/v1",
                    "head": head,
                    "passes": 1,
                    "defects": 0,
                    "lanes": second_lanes,
                }
                second_record = {
                    **second_declaration,
                    "lanes": [
                        {
                            **lane,
                            "provider": "Acme",
                            "model": "Acme model",
                            "model_number": "acme-1",
                            "prompt": (
                                "Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files."
                            ),
                        }
                        for lane in second_lanes
                    ],
                }
                if self.include_second_review:
                    chunk.append({
                        "id": 9_000_000_001,
                        "created_at": "2099-01-02T00:00:00Z",
                        "updated_at": "2099-01-02T00:00:00Z",
                        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
                        "body": (
                            "EN:\n"
                            "Second review with Acme model\n"
                            "No defects.\n"
                            "\n"
                            "DE:\n"
                            "Zweiter Review mit Acme model\n"
                            "Keine Mängel.\n"
                            "\n"
                            + render_review_record(second_record)
                            + "<!-- A38-REVIEW:v1 -->\n"
                            "```json\n"
                            + json.dumps(second_declaration)
                            + "\n```\n"
                            "<!-- /A38-REVIEW:v1 -->\n"
                        ),
                    })
            if start + per_page < len(self.comments):
                next_page = page + 1
                headers["link"] = (
                    f'<https://api.github.com/repos/{REPO}/issues/1/comments'
                    f"?per_page=100&page={next_page}>; rel=\"next\""
                )
            return 200, chunk, headers

        if method_u == "GET" and "/contents/" in path_only:
            # /repos/REPO/contents/PATH?ref=REF
            rel = path_only.split("/contents/", 1)[1]
            rel = rel  # already unquoted in our fake callers mostly
            from urllib.parse import unquote

            qs = parse_qs(urlparse(path).query)
            ref = (qs.get("ref") or [""])[0]
            file_path = unquote(rel)
            key = (ref, file_path)
            if key not in self.files:
                return 404, {"message": "Not Found"}, {}
            return 200, _b64(self.files[key]), {}

        if method_u == "GET" and "/git/trees/" in path_only:
            sha = path_only.rsplit("/", 1)[-1]
            paths = self.tree_paths.get(sha, [])
            tree = [{"path": p, "type": "blob"} for p in paths]
            return 200, {"tree": tree, "truncated": False}, {}

        if method_u == "GET" and "/commits/" in path_only and path_only.endswith("/statuses"):
            sha = path_only.split("/commits/")[1].split("/")[0]
            items = [s for s in self.statuses if s.get("sha") == sha]
            return 200, items, {}

        if method_u == "GET" and path_only == f"/repos/{REPO}/actions/runs":
            return 200, {"total_count": 0, "workflow_runs": []}, {}

        if method_u == "POST" and path_only == f"/repos/{REPO}/issues/1/comments":
            if self.mutate_head_on_publish:
                # Mid-publish mutation is applied on the *next* pulls GET via flag check in publish —
                # tests flip pull before second assess; here just record.
                pass
            payload = json.loads(body.decode()) if body else {}
            self._comment_seq += 1
            author_id = (
                BOT_ID
                if self.created_comment_author_id is None
                else self.created_comment_author_id
            )
            comment = {
                "id": self._comment_seq,
                "body": payload.get("body"),
                "user": {"id": author_id, "login": "github-actions[bot]"},
                "updated_at": f"2026-09-05T13:00:{self._comment_seq:02d}Z",
                "created_at": f"2026-09-05T13:00:{self._comment_seq:02d}Z",
            }
            self.comments.append(comment)
            self.writes.append(f"comment:create:{comment['id']}")
            return 201, comment, {}

        if method_u == "PATCH" and "/issues/comments/" in path_only:
            cid = int(path_only.rsplit("/", 1)[-1])
            payload = json.loads(body.decode()) if body else {}
            for comment in self.comments:
                if comment["id"] == cid:
                    comment["body"] = payload.get("body")
                    comment["updated_at"] = "2026-09-05T14:00:00Z"
                    self.writes.append(f"comment:update:{cid}")
                    return 200, comment, {}
            return 404, {"message": "missing"}, {}

        if method_u == "DELETE" and "/issues/comments/" in path_only:
            cid = int(path_only.rsplit("/", 1)[-1])
            kept = [comment for comment in self.comments if comment["id"] != cid]
            if len(kept) == len(self.comments):
                return 404, {"message": "missing"}, {}
            self.comments[:] = kept
            self.writes.append(f"comment:delete:{cid}")
            return 204, None, {}

        if method_u == "POST" and "/statuses/" in path_only:
            sha = path_only.rsplit("/", 1)[-1]
            payload = json.loads(body.decode()) if body else {}
            self._status_seq += 1
            item = {
                "id": self._status_seq,
                "sha": sha,
                "state": payload.get("state"),
                "description": payload.get("description"),
                "context": payload.get("context"),
            }
            self.statuses.insert(0, item)
            self.writes.append(f"status:create:{item['context']}")
            return 201, item, {}

        return 404, {"message": f"unhandled {method_u} {path}"}, {}

    def api(self) -> GitHubApi:
        return GitHubApi("fake-token", request_fn=self.request_fn, sleep_fn=lambda _s: None)

    def add_author_report(self, body: str, *, updated_at: str, cid: int) -> None:
        self.comments.append(
            {
                "id": cid,
                "body": body,
                "user": {"id": AUTHOR_ID, "login": "author"},
                "updated_at": updated_at,
                "created_at": updated_at,
            }
        )


def _install_guard_workflow(fake: FakeAPI, *, changed: bool = True) -> None:
    path = GUARD_WORKFLOW_PATH
    base_wf = _workflow_yaml(["guard"])
    fake.files[(BASE, path)] = base_wf
    fake.files[(HEAD, path)] = base_wf + (b"\n# changed\n" if changed else b"")
    for sha in (HEAD, BASE):
        current = list(fake.tree_paths.get(sha, []))
        if path not in current:
            current.append(path)
        fake.tree_paths[sha] = current
    fake.files[(BASE, ".github/a38.json")] = json.dumps(
        _policy(
            exclusions=[
                {
                    "workflow": path,
                    "job": "guard",
                    "reason": "dfx pr guard is not a local test job",
                }
            ]
        )
    ).encode()


MAINTAINER = 3030


def _add_maintainer_approval(fake: FakeAPI) -> None:
    fake.files[(HEAD, ".github/a38.json")] = fake.files[(BASE, ".github/a38.json")]
    fake.permissions["maintainer"] = {"permission": "write", "user": {"id": MAINTAINER}}
    fake.reviews = [
        {
            "id": 100,
            "user": {"id": MAINTAINER, "login": "maintainer"},
            "state": "APPROVED",
            "commit_id": HEAD,
            "submitted_at": "2026-09-05T13:00:00Z",
            "body": "Looks good",
        }
    ]


class A38ReportReviewOrderTests(unittest.TestCase):
    """ADR-655: a local CI report counts only when its run started after the defect-free Review 1 comment."""

    def reason(self, review_at: str, *, duration_s: float = 1.0) -> str | None:
        return a38_guard.report_review_order_reason(_report_comment(duration_s=duration_s), review_at)

    def test_without_a_review_1_comment_the_report_is_refused(self) -> None:
        self.assertEqual(self.reason(""), a38_guard.REVIEW1_MISSING)
        self.assertEqual(self.reason("not a time"), a38_guard.REVIEW1_MISSING)

    def test_the_latest_possible_start_decides(self) -> None:
        # recorded 12:00:00 (whole seconds), longest job 1 s: started by 12:00:00 at the latest
        self.assertIsNone(self.reason("2026-09-05T11:00:00Z"))
        self.assertIsNone(self.reason("2026-09-05T12:00:00Z"))  # the same second is no proof of an earlier start
        self.assertEqual(self.reason("2026-09-05T12:00:01Z"), a38_guard.REVIEW1_LATER)
        # a run that ended after the comment but started before it
        self.assertEqual(self.reason("2026-09-05T11:30:00Z", duration_s=3600.0), a38_guard.REVIEW1_LATER)
        self.assertIsNone(self.reason("2026-09-05T11:00:01Z", duration_s=3600.0))
        self.assertEqual(self.reason("2026-09-05T11:00:02Z", duration_s=3600.0), a38_guard.REVIEW1_LATER)

    def test_the_longest_job_bounds_the_start(self) -> None:
        from dataclasses import replace

        parsed = a38_guard.parse_comment(_report_comment())
        job = parsed.runs[0]
        two = replace(parsed, runs=(replace(job, duration_s=10.0), replace(job, id="b", duration_s=500.0)))
        with mock.patch.object(a38_guard, "parse_comment", return_value=two):
            self.assertIsNone(a38_guard.report_review_order_reason("body", "2026-09-05T11:51:41Z"))
            self.assertEqual(
                a38_guard.report_review_order_reason("body", "2026-09-05T11:51:42Z"), a38_guard.REVIEW1_LATER
            )

    def test_a_body_that_does_not_parse_is_left_to_the_report_gate(self) -> None:
        self.assertIsNone(
            a38_guard.report_review_order_reason(f"{LOCAL_CI_BEGIN} x {LOCAL_CI_END}", "2026-09-05T11:00:00Z")
        )

    def test_an_unreadable_time_or_duration_fails_closed(self) -> None:
        from dataclasses import replace

        parsed = a38_guard.parse_comment(_report_comment())
        cases = [
            replace(parsed, recorded_at="yesterday"),
            replace(parsed, runs=(replace(parsed.runs[0], duration_s=float("nan")),)),
            replace(parsed, runs=(replace(parsed.runs[0], duration_s=-1.0),)),
        ]
        for report in cases:
            with mock.patch.object(a38_guard, "parse_comment", return_value=report):
                self.assertEqual(
                    a38_guard.report_review_order_reason("body", "2026-09-05T00:00:00Z"), a38_guard.REVIEW1_LATER
                )
        without_runs = replace(parsed, runs=())
        with mock.patch.object(a38_guard, "parse_comment", return_value=without_runs):
            self.assertIsNone(a38_guard.report_review_order_reason("body", "2026-09-05T12:00:00Z"))

    def test_assess_from_parts_refuses_an_otherwise_valid_report_with_the_reason(self) -> None:
        with mock.patch.object(a38_guard, "_report_body_outcome", return_value=(True, "pass", [])):
            snap = a38_guard.fetch_pull(FakeAPI().api(), REPO, 1)
            parts = {
                "pull": snap,
                "policy": _policy(),
                "policy_error": None,
                "workflow_problems": [],
                "author_comment": {"body": "report"},
                "runtime_revision": "0" * 40,
            }
            accepted = a38_guard.assess_from_parts(**parts)
            refused = a38_guard.assess_from_parts(**parts, report_order_reason=a38_guard.REVIEW1_LATER)
            waived = a38_guard.assess_from_parts(
                **parts, report_order_reason=a38_guard.REVIEW1_LATER, write_ready=True, write_ready_reason="x"
            )
            observed = a38_guard.assess_from_parts(
                **{**parts, "policy": _policy(mode="observe")}, report_order_reason=a38_guard.REVIEW1_LATER
            )
        self.assertTrue(observed.ok)
        self.assertTrue(accepted.ok)
        self.assertFalse(refused.ok)
        self.assertEqual(refused.reasons, [a38_guard.REVIEW1_LATER])
        self.assertEqual(refused.report_status, "fail")
        self.assertTrue(waived.ok)


class A38GuardUnitTests(unittest.TestCase):
    def test_sweep_budget_uses_low_core_pool_after_graphql_response(self) -> None:
        responses = [
            (
                200,
                {},
                {
                    "x-ratelimit-resource": "core",
                    "x-ratelimit-remaining": "1499",
                    "x-ratelimit-limit": "5000",
                },
            ),
            (
                200,
                {},
                {
                    "x-ratelimit-resource": "graphql",
                    "x-ratelimit-remaining": "4999",
                    "x-ratelimit-limit": "5000",
                },
            ),
        ]
        api = GitHubApi(
            "fake-token",
            request_fn=lambda *_args, **_kwargs: responses.pop(0),
            sleep_fn=lambda _s: None,
        )

        api.request("GET", f"/repos/{REPO}/pulls/1")
        api.request("POST", "/graphql", body={"query": "query { viewer { id } }"})

        self.assertEqual(a38_guard._sweep_budget_low(api), (1499, 5000))

    def test_list_open_pulls_requests_recently_updated_first(self) -> None:
        urls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return 200, [{"number": 3}, {"number": 2}], {}

        api = GitHubApi("fake-token", request_fn=request_fn, sleep_fn=lambda _s: None)
        self.assertEqual(a38_guard.list_open_pulls(api, REPO), [3, 2])
        query = parse_qs(urlparse(urls[0]).query)
        self.assertEqual(query["state"], ["open"])
        self.assertEqual(query["sort"], ["updated"])
        self.assertEqual(query["direction"], ["desc"])

    def test_workflow_approval_race_reassesses_and_second_attempt_succeeds(self) -> None:
        api = mock.Mock()
        pull = a38_guard.PullSnapshot(
            repo=REPO,
            number=1,
            state="open",
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
            private=False,
            author_id=AUTHOR_ID,
            author_login="author",
        )
        assessment = Assessment(
            ok=True,
            status="pass",
            repo=REPO,
            pr=1,
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
        )
        with mock.patch.object(
            a38_guard, "fetch_pull", return_value=pull
        ), mock.patch.object(
            a38_guard, "assess_pull", return_value=assessment
        ) as assess, mock.patch.object(
            a38_guard, "publish_assessment", return_value=assessment
        ), mock.patch.object(
            a38_guard,
            "_apply_guard_side_effects",
            side_effect=[
                GuardError(
                    "A38 evidence or trusted configuration changed before workflow approval"
                ),
                None,
            ],
        ) as side_effects, mock.patch.object(
            a38_guard, "_invalidate_after_failure"
        ) as invalidate:
            result = reconcile_pull(api, REPO, 1)

        self.assertIs(result, assessment)
        self.assertEqual(assess.call_count, 2)
        self.assertEqual(side_effects.call_count, 2)
        invalidate.assert_not_called()

    def test_non_race_guard_error_is_not_retried(self) -> None:
        api = mock.Mock()
        pull = a38_guard.PullSnapshot(
            repo=REPO,
            number=1,
            state="open",
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
            private=False,
            author_id=AUTHOR_ID,
            author_login="author",
        )
        assessment = Assessment(
            ok=True,
            status="pass",
            repo=REPO,
            pr=1,
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
        )
        with mock.patch.object(
            a38_guard, "fetch_pull", return_value=pull
        ), mock.patch.object(
            a38_guard, "assess_pull", return_value=assessment
        ) as assess, mock.patch.object(
            a38_guard, "publish_assessment", return_value=assessment
        ), mock.patch.object(
            a38_guard,
            "_apply_guard_side_effects",
            side_effect=GuardError("workflow approval failed"),
        ) as side_effects, mock.patch.object(
            a38_guard, "_invalidate_after_failure"
        ) as invalidate:
            with self.assertRaisesRegex(GuardError, "workflow approval failed"):
                reconcile_pull(api, REPO, 1)

        self.assertEqual(assess.call_count, 1)
        self.assertEqual(side_effects.call_count, 1)
        invalidate.assert_called_once_with(api, pull)

    def test_looks_like_report_markers(self) -> None:
        self.assertTrue(looks_like_report(f"{LOCAL_CI_BEGIN} x {LOCAL_CI_END}"))
        self.assertTrue(looks_like_report("oops DFX-LOCAL-CI broken"))
        self.assertFalse(looks_like_report("ordinary comment"))

    def test_pick_latest_author_ignores_outsiders(self) -> None:
        comments = [
            {
                "id": 1,
                "created_at": "2026-09-05T10:00:00Z",
                "updated_at": "2026-09-05T10:00:00Z",
                "user": {"id": OUTSIDER_ID},
                "body": _report_comment(),
            },
            {
                "id": 2,
                "created_at": "2026-09-05T11:00:00Z",
                "updated_at": "2026-09-05T11:00:00Z",
                "user": {"id": AUTHOR_ID},
                "body": _report_comment(),
            },
            {
                "id": 3,
                "created_at": "2026-09-05T12:00:00Z",
                "updated_at": "2026-09-05T12:00:00Z",
                "user": {"id": AUTHOR_ID},
                "body": "not a report",
            },
            {
                "id": 4,
                "created_at": "2026-09-05T09:00:00Z",
                "updated_at": "2026-09-05T16:00:00Z",
                "user": {"id": AUTHOR_ID},
                "body": _report_comment(),
            },
        ]
        picked = pick_latest_author_report(comments, AUTHOR_ID)
        assert picked is not None
        self.assertEqual(picked["id"], 2)

    def test_status_contexts_include_base(self) -> None:
        self.assertEqual(status_context_enforce("develop"), "A38 / report (develop)")
        self.assertEqual(
            status_context_observe("develop"), "A38 / report (observe: develop)"
        )
        self.assertNotEqual(status_context_enforce("develop"), status_context_enforce("main"))

    def test_find_tool_attribution_coauthor_and_session(self) -> None:
        reasons = find_tool_attribution(
            AI_COMMIT_MESSAGE, source="commit abcdef0 message", patterns=PATTERNS
        )
        self.assertTrue(any("AI co-author trailer" in r for r in reasons))
        self.assertTrue(any("AI session header" in r for r in reasons))
        self.assertTrue(any("commit abcdef0 message" in r for r in reasons))
        self.assertFalse(any("session_01ELTd6i5zDSC7RzsVV8DsxK" in r for r in reasons))
        self.assertFalse(any("https://tool-a.example" in r for r in reasons))

    def test_find_tool_attribution_generated_with_banner(self) -> None:
        reasons = find_tool_attribution(
            GENERATED_WITH_BANNER, source="PR body", patterns=PATTERNS
        )
        self.assertTrue(any("generated-with banner" in r for r in reasons))
        self.assertTrue(any(r.startswith("PR body:") for r in reasons))

    def test_find_tool_attribution_generated_with_token_no_brackets(self) -> None:
        reasons = find_tool_attribution(
            "generated with Tool-A", source="PR body", patterns=PATTERNS
        )
        self.assertTrue(any("generated-with banner" in r for r in reasons))

    def test_find_tool_attribution_human_coauthor_clean(self) -> None:
        text = (
            "Co-authored-by: Human Author "
            "<1001+human@users.noreply.github.com>"
        )
        self.assertEqual(
            find_tool_attribution(
                text, source="commit abcdef0 message", patterns=PATTERNS
            ),
            [],
        )
        human_vendor = (
            "Co-authored-by: Alice <alice@tool-b.example>"
        )
        self.assertEqual(
            find_tool_attribution(
                human_vendor, source="commit abcdef0 message", patterns=PATTERNS
            ),
            [],
        )
        self.assertEqual(
            find_tool_attribution(
                "Co-authored-by: alice@tool-b.example",
                source="commit abcdef0 message",
                patterns=PATTERNS,
            ),
            [],
        )

    def test_find_tool_attribution_prose_negatives(self) -> None:
        for text in (
            "generated files",
            "generated with a unique id",
            "generated with [our makefile]",
            "regenerated without Tool-A",
            "this change does not mention vendors",
            "contact noreply@tool-a.example",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    find_tool_attribution(text, source="PR body", patterns=PATTERNS),
                    [],
                )

    def test_find_tool_attribution_identity_surfaces(self) -> None:
        reasons = find_tool_attribution(
            "tool-a", source="commit abcdef0 author", patterns=PATTERNS
        )
        self.assertTrue(any("AI author identity" in r for r in reasons))
        reasons = find_tool_attribution(
            "noreply@tool-a.example",
            source="commit abcdef0 committer",
            patterns=PATTERNS,
        )
        self.assertTrue(any("AI author identity" in r for r in reasons))
        self.assertEqual(
            find_tool_attribution(
                "alice@tool-b.example", source="commit abcdef0 author", patterns=PATTERNS
            ),
            [],
        )
        reasons = find_tool_attribution(
            "Tool-A @ DFX", source="commit abcdef0 author", patterns=PATTERNS
        )
        self.assertTrue(any("AI author identity" in r for r in reasons))
        self.assertEqual(
            find_tool_attribution(
                "notnoreply@tool-a.example",
                source="commit abcdef0 author",
                patterns=PATTERNS,
            ),
            [],
        )

    def test_attribution_patterns_are_literals_matched_as_configured(self) -> None:
        patterns = parse_attribution_patterns(json.dumps({
            "tool_tokens": ["tool.a", "B2"],
            "session_headers": ["X-Run+Id"],
            "noreply_emails": ["bot+noreply@tool.example"],
        }))

        def scan(text: str, source: str = "PR body") -> list[str]:
            return find_tool_attribution(text, source=source, patterns=patterns)

        # Escaped literals: "." and "+" match only themselves.
        self.assertTrue(scan("Co-Authored-By: TOOL.A <x@example.com>"))
        self.assertEqual(scan("Co-Authored-By: toolxa <x@example.com>"), [])
        self.assertTrue(scan("generated with b2"))
        self.assertEqual(scan("generated with b22"), [])
        self.assertTrue(scan("  x-run+id: 7"))
        self.assertEqual(scan("x-runnid: 7"), [])
        self.assertEqual(scan("text x-run+id: 7"), [])
        self.assertTrue(
            scan("BOT+NOREPLY@TOOL.EXAMPLE", source="commit abcdef0 author")
        )
        self.assertEqual(
            scan("botxnoreply@tool.example", source="commit abcdef0 author"), []
        )
        # The suite's placeholder names are not built in.
        self.assertEqual(scan("generated with Tool-A"), [])

    def test_parse_attribution_patterns_missing_value(self) -> None:
        for raw in (None, "", "   \n"):
            with self.subTest(raw=raw):
                with self.assertRaises(a38_guard.AttributionPatternsError) as caught:
                    parse_attribution_patterns(raw)
                self.assertEqual(
                    str(caught.exception),
                    "AI attribution patterns are not configured: "
                    "set the dfx pr guard input attribution_patterns",
                )

    def test_parse_attribution_patterns_rejects_invalid_values(self) -> None:
        def with_(**changes: Any) -> str:
            value: dict[str, Any] = dict(ATTRIBUTION_PATTERNS)
            value.update(changes)
            return json.dumps(value)

        without_headers = dict(ATTRIBUTION_PATTERNS)
        del without_headers["session_headers"]
        cases = {
            "{": "not valid JSON",
            "[]": "must be a JSON object",
            with_(extra=["x"]): "unknown key 'extra'",
            json.dumps(without_headers): "missing key 'session_headers'",
            with_(tool_tokens=[]): "tool_tokens must be a non-empty list of strings",
            with_(noreply_emails="noreply@tool-a.example"):
                "noreply_emails must be a non-empty list of strings",
            with_(tool_tokens=[f"tool{i}" for i in range(51)]):
                "tool_tokens has more than 50 entries",
            with_(tool_tokens=["tool-a", 7]): "tool_tokens[1] must be a non-empty string",
            with_(session_headers=[""]): "session_headers[0] must be a non-empty string",
            with_(tool_tokens=["t" * 101]): "tool_tokens[0] is longer than 100 characters",
            with_(tool_tokens=["tool a"]): "tool_tokens[0] contains whitespace",
            with_(session_headers=["Tool-A-Session\nX"]):
                "session_headers[0] contains whitespace",
            with_(tool_tokens=["-tool"]):
                "tool_tokens[0] must start and end with a letter, digit or underscore",
            with_(session_headers=["Tool-A-Session:"]):
                "session_headers[0] must not contain ':'",
            with_(noreply_emails=["noreply.tool-a.example"]):
                "noreply_emails[0] must contain '@'",
        }
        for raw, detail in cases.items():
            with self.subTest(detail=detail):
                with self.assertRaises(a38_guard.AttributionPatternsError) as caught:
                    parse_attribution_patterns(raw)
                self.assertEqual(
                    str(caught.exception),
                    f"AI attribution patterns are invalid: {detail}",
                )

    def test_load_ready_timeline_newest_first_skips_older_pages(self) -> None:
        """A long timeline only GETs page 1 (to find last) and the last page."""
        fake = FakeAPI()
        older: list[dict[str, Any]] = []
        for i in range(1, 201):
            if i == 50:
                older.append(
                    {
                        "event": "ready_for_review",
                        "id": i,
                        "created_at": "2026-02-01T00:00:00Z",
                        "actor": {
                            "id": BOT_ID,
                            "login": "github-actions[bot]",
                            "type": "Bot",
                        },
                    }
                )
            else:
                older.append(
                    {
                        "event": "commented",
                        "id": i,
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                )
        newest = [
            {
                "event": "commented",
                "id": 200 + i,
                "created_at": "2026-09-01T00:00:00Z",
            }
            for i in range(1, 100)
        ]
        ready = {
            "event": "ready_for_review",
            "id": 300,
            "created_at": "2026-09-05T12:00:00Z",
            "actor": {"id": 3003, "login": "maintainer", "type": "User"},
        }
        fake.timeline = older + newest + [ready]
        self.assertGreater(len(fake.timeline), 200)
        self.assertEqual(len(fake.timeline), 300)

        gets: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            if method.upper() == "GET":
                gets.append(url)
            return inner(method, url, body)

        api = GitHubApi("fake-token", request_fn=request_fn, sleep_fn=lambda _s: None)
        status, actor = load_ready_timeline(api, REPO, 1)
        self.assertEqual(status, "ok")
        self.assertEqual(actor, (3003, "maintainer"))
        timeline_path = f"/repos/{REPO}/issues/1/timeline"
        timeline_gets = [
            url for url in gets if urlparse(url).path == timeline_path
        ]
        self.assertEqual(len(timeline_gets), 2)

    def test_load_ready_timeline_reuses_cached_page_1_via_prev(self) -> None:
        """Walking rel=prev back to discovery page 1 reuses the cached GET."""
        fake = FakeAPI()
        page1: list[dict[str, Any]] = []
        for i in range(1, 101):
            if i == 50:
                page1.append(
                    {
                        "event": "ready_for_review",
                        "id": i,
                        "created_at": "2026-02-01T00:00:00Z",
                        "actor": {"id": 4004, "login": "reviewer", "type": "User"},
                    }
                )
            else:
                page1.append(
                    {
                        "event": "commented",
                        "id": i,
                        "created_at": "2026-01-01T00:00:00Z",
                    }
                )
        page2: list[dict[str, Any]] = []
        for i in range(101, 151):
            if i == 125:
                page2.append(
                    {
                        "event": "ready_for_review",
                        "id": i,
                        "created_at": "2026-09-01T00:00:00Z",
                        "actor": {
                            "id": BOT_ID,
                            "login": "github-actions[bot]",
                            "type": "Bot",
                        },
                    }
                )
            else:
                page2.append(
                    {
                        "event": "commented",
                        "id": i,
                        "created_at": "2026-09-01T00:00:00Z",
                    }
                )
        fake.timeline = page1 + page2
        self.assertEqual(len(fake.timeline), 150)

        gets: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            if method.upper() == "GET":
                gets.append(url)
            return inner(method, url, body)

        api = GitHubApi("fake-token", request_fn=request_fn, sleep_fn=lambda _s: None)
        status, actor = load_ready_timeline(api, REPO, 1)
        self.assertEqual(status, "ok")
        self.assertEqual(actor, (4004, "reviewer"))
        timeline_path = f"/repos/{REPO}/issues/1/timeline"
        timeline_gets = [
            url for url in gets if urlparse(url).path == timeline_path
        ]
        self.assertEqual(len(timeline_gets), 2)

    def test_iter_pages_newest_first_empty_self_prev_is_cycle(self) -> None:
        path = f"/repos/{REPO}/issues/1/timeline"
        last_url = f"https://api.github.com{path}?per_page=100&page=2"
        fetches: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            fetches.append(url)
            self.assertLess(len(fetches), 20, "cycle must not keep fetching")
            page = (parse_qs(urlparse(url).query).get("page") or ["1"])[0]
            if page == "2":
                return 200, [], {"link": f'<{last_url}>; rel="prev"'}
            return 200, [{"id": 1}], {"link": f'<{last_url}>; rel="last"'}

        api = GitHubApi("fake-token", request_fn=request_fn, sleep_fn=lambda _s: None)
        with self.assertRaises(GuardError) as ctx:
            list(api.iter_pages_newest_first(path))
        self.assertEqual(str(ctx.exception), "pagination cycle or page bound exceeded")
        self.assertLess(len(fetches), 10)

    def test_iter_pages_newest_first_nonempty_self_prev_is_cycle(self) -> None:
        path = f"/repos/{REPO}/issues/1/timeline"
        last_url = f"https://api.github.com{path}?per_page=100&page=2"
        last_items = [{"id": 1}, {"id": 2}, {"id": 3}]
        fetches: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            fetches.append(url)
            self.assertLess(len(fetches), 20, "cycle must not keep fetching")
            page = (parse_qs(urlparse(url).query).get("page") or ["1"])[0]
            if page == "2":
                return 200, last_items, {"link": f'<{last_url}>; rel="prev"'}
            return 200, [{"id": 0}], {"link": f'<{last_url}>; rel="last"'}

        api = GitHubApi("fake-token", request_fn=request_fn, sleep_fn=lambda _s: None)
        got: list[Any] = []
        with self.assertRaises(GuardError) as ctx:
            for item in api.iter_pages_newest_first(path):
                got.append(item)
        self.assertEqual(str(ctx.exception), "pagination cycle or page bound exceeded")
        self.assertEqual(got, list(reversed(last_items)))
        self.assertLess(len(fetches), 10)

    def test_iter_pages_newest_first_next_without_last_relation_missing(self) -> None:
        path = f"/repos/{REPO}/issues/1/timeline"
        next_url = f"https://api.github.com{path}?per_page=100&page=2"
        page1_items = [{"id": 1}, {"id": 2}]
        fetches: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            fetches.append(url)
            self.assertLess(len(fetches), 20, "must not keep fetching")
            page = (parse_qs(urlparse(url).query).get("page") or ["1"])[0]
            if page == "1":
                return 200, page1_items, {"link": f'<{next_url}>; rel="next"'}
            return 200, [{"id": 99}], {}

        api = GitHubApi("fake-token", request_fn=request_fn, sleep_fn=lambda _s: None)
        got: list[Any] = []
        with self.assertRaises(GuardError) as ctx:
            for item in api.iter_pages_newest_first(path):
                got.append(item)
        self.assertEqual(str(ctx.exception), "pagination last relation missing")
        self.assertEqual(got, [])
        self.assertEqual(len(fetches), 1)


class A38GuardE2ETests(unittest.TestCase):
    def test_opened_no_report(self) -> None:
        fake = FakeAPI()
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertTrue(any("no author" in r for r in result.reasons))
        self.assertTrue(any(w.startswith("comment:") for w in result.writes))
        self.assertTrue(any(w.startswith("status:") for w in result.writes))
        self.assertEqual(result.state_for_status, "failure")
        self.assertIn("github.com/DFXswiss/agent/blob/", result.standard_url)
        self.assertIn("/docs/a38.md", result.standard_url)
        self.assertIn("github.com/DFXswiss/agent/blob/", result.guard_docs_url)
        self.assertEqual(
            result.policy_url,
            f"https://github.com/{REPO}/blob/{BASE}/.github/a38.json",
        )
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)

    def test_draft_no_report_omits_status_and_exits_zero(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.ok)
        self.assertTrue(result.draft)
        self.assertTrue(any("no author" in r for r in result.reasons))
        self.assertTrue(any(w.startswith("comment:") for w in result.writes))
        self.assertTrue(
            any(w == "status:skipped:draft" for w in result.writes)
            or not any(w.startswith("status:create:") for w in result.writes)
        )
        self.assertNotIn(
            status_context_enforce("develop"),
            [s["context"] for s in fake.statuses],
        )
        self.assertEqual(a38_guard._assessment_exit_code(result), 0)
        body = result.comment_body
        self.assertIn("<!-- PR-GUARD:A38:v1 -->", body)
        self.assertIn("EN:", body)
        self.assertIn("DE:", body)
        self.assertIn("Draft instructions", body)
        self.assertIn("Entwurf-Hinweise", body)
        self.assertIn("A38", body)
        self.assertIn("Qualitätsregeln", body)
        self.assertIn(result.standard_url, body)
        steps = result.standard_url + "#what-you-must-do"
        self.assertIn(f"[A38 quality rules]({steps})", body)
        self.assertIn(f"[A38-Qualitätsregeln]({steps})", body)
        self.assertIn(
            f"Please follow the steps in the [A38 quality rules]({steps}) "
            "and leave this pull request in draft.",
            body,
        )
        self.assertIn(
            f"Bitte folge den Schritten in den [A38-Qualitätsregeln]({steps}) "
            "und lass diesen Pull Request im Draft.",
            body,
        )
        self.assertNotIn("Two review runs are required", body)
        self.assertNotIn("one_review_authors", body)
        self.assertNotIn("Thanks for your contribution", body)
        self.assertNotIn(f"A38 quality rules: {result.standard_url}", body)
        self.assertNotIn(f"A38-Qualitätsregeln: {result.standard_url}", body)
        self.assertNotIn("<details>", body)
        self.assertNotIn("Problems:", body)
        self.assertNotIn("local-CI report", body)
        self.assertNotIn("no blocking A38 report status", body)
        self.assertNotIn("tool-attribution", body)
        self.assertNotIn("python -m agent_cli.a38 run", body)
        self.assertNotIn("A38-POLICY-APPROVAL", body)
        self.assertNotIn("missing or invalid", body)
        self.assertNotRegex(body, r"A38 fail:")
        self.assertNotRegex(body, r"A38 pass:")

    def test_draft_ai_commit_trailer_hard_fails_exit_one(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.commits = [_clean_commit(message=AI_COMMIT_MESSAGE)]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        body = result.comment_body
        self.assertIn("<!-- PR-GUARD:A38:v1 -->", body)
        self.assertIn("EN:", body)
        self.assertIn("DE:", body)
        self.assertIn("Draft instructions", body)
        self.assertIn("Entwurf-Hinweise", body)
        self.assertIn("A38", body)
        self.assertIn("Qualitätsregeln", body)
        self.assertIn(result.standard_url, body)
        steps = result.standard_url + "#what-you-must-do"
        self.assertIn(f"[A38 quality rules]({steps})", body)
        self.assertIn(f"[A38-Qualitätsregeln]({steps})", body)
        self.assertIn(
            f"Please follow the steps in the [A38 quality rules]({steps}) "
            "and leave this pull request in draft.",
            body,
        )
        self.assertIn(
            f"Bitte folge den Schritten in den [A38-Qualitätsregeln]({steps}) "
            "und lass diesen Pull Request im Draft.",
            body,
        )
        self.assertNotIn("Two review runs are required", body)
        self.assertNotIn("one_review_authors", body)
        self.assertNotIn("Thanks for your contribution", body)
        self.assertNotIn(f"A38 quality rules: {result.standard_url}", body)
        self.assertNotIn(f"A38-Qualitätsregeln: {result.standard_url}", body)
        self.assertNotIn("<details>", body)
        self.assertNotIn("Problems:", body)
        self.assertNotIn("local-CI report", body)
        self.assertNotIn("no blocking A38 report status", body)
        self.assertNotIn("tool-attribution", body)
        self.assertNotIn("python -m agent_cli.a38 run", body)
        self.assertNotIn("A38-POLICY-APPROVAL", body)
        self.assertNotRegex(body, r"A38 fail:")
        self.assertNotRegex(body, r"A38 pass:")

    def test_draft_generated_with_banner_hard_fails_exit_one(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(
            HEAD,
            BASE,
            draft=True,
            title="Normal summary",
            body=f"Normal summary\n\n{GENERATED_WITH_BANNER}\n",
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        body = result.comment_body
        self.assertIn("<!-- PR-GUARD:A38:v1 -->", body)
        self.assertIn("EN:", body)
        self.assertIn("DE:", body)
        self.assertIn("Draft instructions", body)
        self.assertIn("Entwurf-Hinweise", body)
        self.assertIn("A38", body)
        self.assertIn("Qualitätsregeln", body)
        self.assertIn(result.standard_url, body)
        steps = result.standard_url + "#what-you-must-do"
        self.assertIn(f"[A38 quality rules]({steps})", body)
        self.assertIn(f"[A38-Qualitätsregeln]({steps})", body)
        self.assertIn(
            f"Please follow the steps in the [A38 quality rules]({steps}) "
            "and leave this pull request in draft.",
            body,
        )
        self.assertIn(
            f"Bitte folge den Schritten in den [A38-Qualitätsregeln]({steps}) "
            "und lass diesen Pull Request im Draft.",
            body,
        )
        self.assertNotIn("Two review runs are required", body)
        self.assertNotIn("one_review_authors", body)
        self.assertNotIn("Thanks for your contribution", body)
        self.assertNotIn(f"A38 quality rules: {result.standard_url}", body)
        self.assertNotIn(f"A38-Qualitätsregeln: {result.standard_url}", body)
        self.assertNotIn("<details>", body)
        self.assertNotIn("Problems:", body)
        self.assertNotIn("local-CI report", body)
        self.assertNotIn("no blocking A38 report status", body)
        self.assertNotIn("tool-attribution", body)
        self.assertNotIn("python -m agent_cli.a38 run", body)
        self.assertNotIn("A38-POLICY-APPROVAL", body)

    def test_draft_human_coauthor_only_exits_zero(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.commits = [
            _clean_commit(
                message=(
                    "feat: ok\n\n"
                    "Co-authored-by: TaprootFreakAI "
                    "<315477232+TaprootFreakAI@users.noreply.github.com>\n"
                )
            )
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 0)
        self.assertTrue(
            any(w == "status:skipped:draft" for w in result.writes)
            or not any(w.startswith("status:create:") for w in result.writes)
        )
        self.assertNotIn(
            status_context_enforce("develop"),
            [s["context"] for s in fake.statuses],
        )

    def test_company_account_commit_needs_a_human_coauthor(self) -> None:
        """ADR-113: a commit of a listed company account names the person as co-author."""
        company = frozenset({"acme-bot"})
        human = "Co-authored-by: Human <1001+human@users.noreply.github.com>\n"
        by_company = _clean_commit(login="Acme-Bot", message=f"feat: ok\n\n{human}")
        self.assertEqual(a38_guard.company_commit_reasons(by_company, PATTERNS, company), [])
        self.assertEqual(a38_guard.company_commit_reasons(by_company, PATTERNS, frozenset()), [])
        person = _clean_commit(message="feat: ok\n")
        self.assertEqual(a38_guard.company_commit_reasons(person, PATTERNS, company), [])
        for message in (
            "feat: ok\n",
            "feat: ok\n\nCo-authored-by: acme-bot <9+acme-bot@users.noreply.github.com>\n",
            "feat: ok\n\nCo-authored-by: Someone <9+Acme-Bot@users.noreply.github.com>\n",
            "feat: ok\n\nCo-authored-by: acme-bot\n",
            "feat: ok\n\nCo-authored-by: <someone@example.com>\n",
            AI_COMMIT_MESSAGE,
        ):
            commit = _clean_commit(login="acme-bot", message=message)
            self.assertEqual(
                a38_guard.company_commit_reasons(commit, PATTERNS, company),
                [f"commit {HEAD[:7]}: company account commit without a human co-author"],
                message,
            )
        plain = "feat: ok\n\nCo-authored-by: Human\n"  # a name without an address is a human too
        self.assertEqual(
            a38_guard.company_commit_reasons(_clean_commit(login="acme-bot", message=plain), PATTERNS, company), []
        )
        odd = {"sha": None, "commit": None, "author": None, "committer": {"login": "acme-bot"}}
        self.assertEqual(
            a38_guard.company_commit_reasons(odd, PATTERNS, company),
            ["commit unknown: company account commit without a human co-author"],
        )

    def test_ready_company_commit_without_person_posts_failure_status(self) -> None:
        fake = FakeAPI()
        config = {**_pr_guard_config(enforce=["develop"]), "company_accounts": ["acme-bot"]}
        fake.set_pr_guard_config(config)
        fake.commits = [_clean_commit(login="acme-bot", message="feat: ok\n")]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertIn(f"commit {HEAD[:7]}: company account commit without a human co-author", result.reasons)
        fake.commits = [
            _clean_commit(
                login="acme-bot",
                message="feat: ok\n\nCo-authored-by: Human <1001+human@users.noreply.github.com>\n",
            )
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.hard_fail)

    def test_github_app_company_commit_needs_a_human_coauthor(self) -> None:
        """ADR-681: a listed App bot login is a company account; a bot is never the human."""
        company = frozenset({"acme-agent[bot]"})
        bot_email = "41898282+acme-agent[bot]@users.noreply.github.com"
        human = "Co-authored-by: Human <1001+human@users.noreply.github.com>\n"
        by_app = _clean_commit(
            login="Acme-Agent[bot]",
            author_name="acme-agent[bot]",
            author_email=bot_email,
            message=f"feat: ok\n\n{human}",
        )
        self.assertEqual(a38_guard.company_commit_reasons(by_app, PATTERNS, company), [])
        missing = [f"commit {HEAD[:7]}: company account commit without a human co-author"]
        for message in (
            "feat: ok\n",
            f"feat: ok\n\nCo-authored-by: acme-agent[bot] <{bot_email}>\n",
            f"feat: ok\n\nCo-authored-by: Someone <{bot_email}>\n",
            "feat: ok\n\nCo-authored-by: other-app[bot] <7+other-app[bot]@users.noreply.github.com>\n",
            "feat: ok\n\nCo-authored-by: Other App <7+Other-App[bot]@users.noreply.github.com>\n",
            "feat: ok\n\nCo-authored-by: dependabot[bot]\n",
        ):
            commit = _clean_commit(login="acme-agent[bot]", author_email=bot_email, message=message)
            self.assertEqual(a38_guard.company_commit_reasons(commit, PATTERNS, company), missing, message)
        mixed = f"feat: ok\n\nCo-authored-by: other-app[bot]\n{human}"
        self.assertEqual(
            a38_guard.company_commit_reasons(_clean_commit(login="acme-agent[bot]", message=mixed), PATTERNS, company),
            [],
        )
        # A bot co-author never makes a commit of a listed person account pass either.
        person_company = frozenset({"acme-bot"})
        bot_only = "feat: ok\n\nCo-authored-by: other-app[bot] <7+other-app[bot]@users.noreply.github.com>\n"
        self.assertEqual(
            a38_guard.company_commit_reasons(_clean_commit(login="acme-bot", message=bot_only), PATTERNS, person_company),
            missing,
        )

    def test_ready_github_app_company_commit_reads_the_bot_login_from_the_trusted_config(self) -> None:
        fake = FakeAPI()
        config = {**_pr_guard_config(enforce=["develop"]), "company_accounts": ["Acme-Agent[bot]"]}
        fake.set_pr_guard_config(config)
        bot_email = "41898282+acme-agent[bot]@users.noreply.github.com"
        fake.commits = [_clean_commit(login="acme-agent[bot]", author_email=bot_email, message="feat: ok\n")]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertIn(f"commit {HEAD[:7]}: company account commit without a human co-author", result.reasons)
        fake.commits = [
            _clean_commit(
                login="acme-agent[bot]",
                author_email=bot_email,
                message="feat: ok\n\nCo-authored-by: Human <1001+human@users.noreply.github.com>\n",
            )
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.hard_fail)

    def test_ready_ai_commit_trailer_posts_failure_status(self) -> None:
        fake = FakeAPI()
        fake.commits = [_clean_commit(message=AI_COMMIT_MESSAGE)]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertFalse(result.draft)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue((matching[0].get("description") or "").startswith("hard_fail:"))
        body = result.comment_body
        self.assertTrue(
            "Tool-attribution" in body or "attribution markers" in body
            or "Attribution-Marker" in body or "Tool-Attribution" in body
        )
        self.assertNotIn("even while this pull request is a draft", body)
        self.assertNotIn("auch im Draft", body)

    def test_ready_ai_commit_trailer_with_valid_report(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=74
        )
        fake.commits = [_clean_commit(message=AI_COMMIT_MESSAGE)]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        body = result.comment_body
        self.assertNotIn("missing or invalid", body)
        self.assertNotIn("fehlt oder ist ungültig", body)
        self.assertIn("author local-CI report accepted for this head", body)
        self.assertIn("Autor-Local-CI-Report für diesen Head akzeptiert", body)
        self.assertTrue(
            "Tool-attribution" in body or "attribution markers" in body
            or "Attribution-Marker" in body or "Tool-Attribution" in body
        )
        self.assertNotIn("even while this pull request is a draft", body)
        self.assertNotIn("auch im Draft", body)

    def test_assessment_comment_title_names_the_status(self) -> None:
        cases = (
            ("pass", "enforce", "A38 pass", "A38 bestanden"),
            ("fail", "enforce", "A38 fail", "A38 nicht bestanden"),
            ("invalid_policy", "enforce", "A38 invalid policy", "A38 ungültige Policy"),
            ("not_configured", "enforce", "A38 not configured", "A38 nicht konfiguriert"),
            ("not_applicable", "enforce", "A38 not applicable", "A38 nicht anwendbar"),
            ("held", "enforce", "A38 held", "A38 held"),
            ("pass", "observe", "A38 observe", "A38 Hinweis"),
            ("fail", "observe", "A38 observe", "A38 Hinweis"),
        )
        for status, mode, en_title, de_title in cases:
            body = a38_guard.build_comment_body(
                Assessment(
                    ok=status == "pass",
                    status=status,
                    mode=mode,
                    repo="o/r",
                    reasons=["example"],
                )
            )
            lines = body.splitlines()
            with self.subTest(status=status, mode=mode):
                self.assertEqual(lines[lines.index("EN:") + 1], en_title)
                self.assertEqual(lines[lines.index("DE:") + 1], de_title)
                self.assertTrue(lines[lines.index("EN:") + 2].startswith("Thanks"))
                self.assertTrue(lines[lines.index("DE:") + 2].startswith("Danke"))

    def test_draft_workflow_bytes_asks_for_approval(self) -> None:
        body = a38_guard.build_comment_body(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIn("Draft instructions", body)
        self.assertIn("Entwurf-Hinweise", body)
        self.assertNotIn("Approval required", body)
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn("<!-- PR-GUARD:APPROVAL:v1 -->", notice)
        self.assertNotIn("<!-- PR-GUARD:A38:v1 -->", notice)
        lines = notice.splitlines()
        self.assertEqual(lines[lines.index("EN:") + 1], "Approval required")
        self.assertEqual(
            lines[lines.index("EN:") + 2],
            "This pull request needs an approval on the current head from someone "
            "with write, maintain, or admin who is not the author, so the guard "
            "can continue.",
        )
        self.assertEqual(lines[lines.index("DE:") + 1], "Freigabe nötig")
        self.assertEqual(
            lines[lines.index("DE:") + 2],
            "Dieser Pull Request braucht auf dem aktuellen Head eine Freigabe von "
            "jemand mit Schreib-, Maintain- oder Admin-Recht, der nicht der Autor "
            "ist, damit der Guard die Arbeit fortsetzen kann.",
        )
        self.assertIn(".github/workflows/script-tests.yml", notice)
        self.assertIn(
            "An ordinary approving review on the current head is enough.",
            notice,
        )
        self.assertNotIn("Draft instructions", notice)

    def test_draft_policy_bytes_asks_for_approval(self) -> None:
        body = a38_guard.build_comment_body(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/pr-guard.json bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIn("Draft instructions", body)
        self.assertNotIn("Approval required", body)
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/pr-guard.json bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        lines = notice.splitlines()
        self.assertEqual(lines[lines.index("EN:") + 1], "Approval required")
        self.assertEqual(
            lines[lines.index("EN:") + 2],
            "This pull request needs an approval on the current head from someone "
            "with write, maintain, or admin who is not the author, so the guard "
            "can continue.",
        )
        self.assertEqual(lines[lines.index("DE:") + 1], "Freigabe nötig")
        self.assertEqual(
            lines[lines.index("DE:") + 2],
            "Dieser Pull Request braucht auf dem aktuellen Head eine Freigabe von "
            "jemand mit Schreib-, Maintain- oder Admin-Recht, der nicht der Autor "
            "ist, damit der Guard die Arbeit fortsetzen kann.",
        )
        self.assertIn(".github/pr-guard.json", notice)
        self.assertNotIn("Draft instructions", notice)

    def test_draft_several_approval_paths_are_listed(self) -> None:
        body = a38_guard.build_comment_body(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head",
                    ".github/pr-guard.json bytes changed vs base; "
                    "a maintainer must approve the current head",
                    "unclassified workflow job",
                ],
            )
        )
        self.assertIn("Draft instructions", body)
        self.assertNotIn("Approval required", body)
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head",
                    ".github/pr-guard.json bytes changed vs base; "
                    "a maintainer must approve the current head",
                    "unclassified workflow job",
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn(".github/workflows/script-tests.yml", notice)
        self.assertIn(".github/pr-guard.json", notice)
        self.assertIn("Other problems: unclassified workflow job", notice)
        self.assertNotIn("Draft instructions", notice)

    def test_draft_hard_fail_keeps_instructions_despite_workflow_bytes(self) -> None:
        body = a38_guard.build_comment_body(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=True,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIn("Draft instructions", body)
        self.assertIn("Entwurf-Hinweise", body)
        self.assertNotIn("Approval required", body)
        self.assertNotIn("<details>", body)
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=True,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn("Approval required", notice)
        self.assertIn(".github/workflows/script-tests.yml", notice)

    def test_draft_hard_fail_approval_comment_does_not_promise_continuation(self) -> None:
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=True,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head",
                    "commit abcdef0 message: AI co-author trailer",
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn(a38_guard.APPROVAL_MARKER, notice)
        lines = notice.splitlines()
        self.assertEqual(lines[lines.index("EN:") + 1], "Approval required")
        self.assertEqual(lines[lines.index("DE:") + 1], "Freigabe nötig")
        self.assertNotIn("so the guard can continue.", notice)
        self.assertNotIn("on the current head is enough.", notice)
        self.assertNotIn("auf dem aktuellen Head reicht.", notice)
        self.assertIn(
            "and that approval alone does not let the guard continue.",
            notice,
        )
        self.assertIn("Remove those attribution markers.", notice)
        self.assertIn("Diese Attribution-Marker müssen entfernt werden.", notice)

    def test_draft_hard_fail_approval_comment_names_a_blank_commit_message(self) -> None:
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=True,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head",
                    "commit abcdef0 message missing",
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn("Supply a non-empty commit message.", notice)
        self.assertIn("Eine nicht-leere Commit-Message liefern.", notice)
        self.assertNotIn("Remove those attribution markers.", notice)

    def test_approval_comment_without_hard_fail_is_unchanged(self) -> None:
        notice = a38_guard.build_approval_comment(
            Assessment(
                ok=False,
                status="fail",
                draft=True,
                hard_fail=False,
                reasons=[
                    ".github/workflows/script-tests.yml bytes changed vs base; "
                    "a maintainer must approve the current head"
                ],
            )
        )
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn(
            "An ordinary approving review on the current head is enough.",
            notice,
        )
        self.assertIn(
            "Eine gewöhnliche freigebende Review auf dem aktuellen Head reicht.",
            notice,
        )
        self.assertIn("so the guard can continue.", notice)
        self.assertNotIn("Remove those attribution markers.", notice)
        self.assertNotIn("does not let the guard continue", notice)

    def test_approval_comment_is_posted_beside_the_welcome_and_then_removed(self) -> None:
        fake = FakeAPI()
        reason = (
            ".github/workflows/script-tests.yml bytes changed vs base; "
            "a maintainer must approve the current head"
        )
        assessment = Assessment(
            ok=False,
            status="fail",
            draft=True,
            repo=REPO,
            pr=1,
            reasons=[reason],
        )
        welcome = a38_guard.build_comment_body(assessment)
        self.assertIn("Draft instructions", welcome)
        self.assertNotIn("Approval required", welcome)
        a38_guard._sync_approval_comment(fake.api(), assessment, [], BOT_ID)
        self.assertEqual(len(fake.comments), 1)
        self.assertIn("Freigabe nötig", fake.comments[0]["body"])
        self.assertNotIn("Entwurf-Hinweise", fake.comments[0]["body"])
        a38_guard._sync_approval_comment(
            fake.api(), assessment, list(fake.comments), BOT_ID
        )
        self.assertIn("comment:approval:unchanged", assessment.writes)
        self.assertEqual(len(fake.comments), 1)
        assessment.reasons.clear()
        a38_guard._sync_approval_comment(
            fake.api(), assessment, list(fake.comments), BOT_ID
        )
        self.assertEqual(fake.comments, [])
        self.assertTrue(
            any(item.startswith("comment:approval:delete:") for item in assessment.writes)
        )

    def test_ready_pull_request_keeps_the_approval_comment(self) -> None:
        fake = FakeAPI()
        reason = (
            ".github/workflows/script-tests.yml bytes changed vs base; "
            "a maintainer must approve the current head"
        )
        assessment = Assessment(
            ok=False,
            status="fail",
            draft=False,
            repo=REPO,
            pr=1,
            reasons=[reason],
        )
        notice = a38_guard.build_approval_comment(assessment)
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertIn("Approval required", notice)
        self.assertNotIn("Draft instructions", notice)
        a38_guard._sync_approval_comment(fake.api(), assessment, [], BOT_ID)
        self.assertEqual(len(fake.comments), 1)
        a38_guard._sync_approval_comment(
            fake.api(), assessment, list(fake.comments), BOT_ID
        )
        self.assertEqual(len(fake.comments), 1)
        self.assertIn("comment:approval:unchanged", assessment.writes)
        assessment.reasons.clear()
        a38_guard._sync_approval_comment(
            fake.api(), assessment, list(fake.comments), BOT_ID
        )
        self.assertEqual(fake.comments, [])

    def test_draft_title_only_generated_with_hard_fails(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(
            HEAD,
            BASE,
            draft=True,
            title="Generated with [Tool-A Code]",
            body="clean summary",
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")

    def test_draft_hard_fail_status_clears_when_attribution_removed(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(
            HEAD,
            BASE,
            draft=True,
            title="Normal summary",
            body=f"Normal summary\n\n{GENERATED_WITH_BANNER}\n",
        )
        first = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(first.hard_fail)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue((matching[0].get("description") or "").startswith("hard_fail:"))
        fake.pull = fake._pull(
            HEAD,
            BASE,
            draft=True,
            title="Normal summary",
            body="clean summary",
        )
        second = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(second.hard_fail)
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        self.assertEqual(second.state_for_status, "success")
        self.assertIn("omitted until Ready", matching[0].get("description") or "")

    def test_draft_does_not_clear_unrelated_enforce_failure(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        enforce = status_context_enforce("develop")
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "failure",
                "description": "fail: no author local-CI report",
                "context": enforce,
            },
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.hard_fail)
        self.assertTrue(any(w == "status:skipped:draft" for w in result.writes))
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(matching[0]["state"], "failure")
        self.assertEqual(matching[0]["description"], "fail: no author local-CI report")

    def test_draft_clears_stale_enforce_failure_when_verdict_passes(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.add_author_report(_report_comment(), updated_at="2026-09-05T12:00:00Z", cid=21)
        enforce = status_context_enforce("develop")
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "failure",
                "description": "fail: .github/workflows/x.yml bytes changed vs base",
                "context": enforce,
            },
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "pass")
        self.assertTrue(result.draft)
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(matching[0]["state"], "success")
        self.assertEqual(result.state_for_status, "success")
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))

    def test_draft_clears_stale_enforce_error_when_verdict_passes(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.add_author_report(_report_comment(), updated_at="2026-09-05T12:00:00Z", cid=21)
        enforce = status_context_enforce("develop")
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "error",
                "description": "A38 reconciliation failed; rerun the guard before merging.",
                "context": enforce,
            },
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "pass")
        self.assertTrue(result.draft)
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(matching[0]["state"], "success")
        self.assertEqual(result.state_for_status, "success")
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))

    def test_draft_clear_rechecks_author_report_before_success(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=21
        )
        enforce = status_context_enforce("develop")
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "failure",
                "description": "fail: .github/workflows/x.yml bytes changed vs base",
                "context": enforce,
            },
        )
        original = fake.request_fn

        def request_fn(method: str, url: str, body: bytes | None = None):
            status, data, headers = original(method, url, body)
            if method == "POST" and urlparse(url).path.endswith("/issues/1/comments"):
                for comment in fake.comments:
                    if comment.get("id") == 21:
                        comment["updated_at"] = "2026-09-05T18:00:00Z"
            return status, data, headers

        fake.request_fn = request_fn
        api = fake.api()
        assessment = assess_pull(api, REPO, 1)
        self.assertTrue(assessment.draft)
        self.assertTrue(assessment.ok)
        self.assertEqual(assessment.status, "pass")
        with self.assertRaisesRegex(GuardError, "author report changed before publish"):
            publish_assessment(api, assessment)
        report = next(c for c in fake.comments if c.get("id") == 21)
        self.assertEqual(report["updated_at"], "2026-09-05T18:00:00Z")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(matching[0]["state"], "failure")
        self.assertFalse(any(s.get("state") == "success" for s in matching))

    def test_ready_hard_fail_then_draft_clean_clears(self) -> None:
        fake = FakeAPI()
        fake.commits = [_clean_commit(message=AI_COMMIT_MESSAGE)]
        first = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(first.draft)
        self.assertTrue(first.hard_fail)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue((matching[0].get("description") or "").startswith("hard_fail:"))
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.commits = [_clean_commit(message="feat: ok\n")]
        second = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(second.draft)
        self.assertFalse(second.hard_fail)
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(matching[0]["state"], "success")

    def test_denied_commits_list_raises(self) -> None:
        fake = FakeAPI()
        fake.denied_prefixes.append(f"/repos/{REPO}/pulls/1/commits")
        with self.assertRaisesRegex(GuardError, "denied"):
            reconcile_pull(fake.api(), REPO, 1, publish=True)

    def test_truncated_pull_commits_list_raises(self) -> None:
        fake = FakeAPI()
        fake.commits = [_clean_commit(sha=f"{i:040x}") for i in range(250)]
        with self.assertRaisesRegex(GuardError, "250-commit cap"):
            reconcile_pull(fake.api(), REPO, 1, publish=True)

    def test_just_under_pull_commits_cap_scans(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.commits = [_clean_commit(sha=f"{i:040x}") for i in range(249)]
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertFalse(result.hard_fail)
        self.assertEqual(a38_guard._assessment_exit_code(result), 0)

    def test_missing_commit_message_hard_fails(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.commits = [
            {
                "sha": HEAD,
                "commit": {
                    "author": {"name": "author", "email": "author@example.com"},
                    "committer": {"name": "author", "email": "author@example.com"},
                },
                "author": {"id": AUTHOR_ID, "login": "author"},
                "committer": {"id": AUTHOR_ID, "login": "author"},
            }
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        self.assertTrue(any("message missing" in r for r in result.reasons))
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue((matching[0].get("description") or "").startswith("hard_fail:"))

    def test_blank_commit_message_hard_fails(self) -> None:
        for blank in ("", "   \n"):
            with self.subTest(message=blank):
                fake = FakeAPI()
                fake.pull = fake._pull(HEAD, BASE, draft=True)
                fake.commits = [_clean_commit(message=blank)]
                result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
                self.assertTrue(result.hard_fail)
                self.assertFalse(result.ok)
                self.assertEqual(a38_guard._assessment_exit_code(result), 1)
                self.assertTrue(any("message missing" in r for r in result.reasons))
                self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
                enforce = status_context_enforce("develop")
                matching = [s for s in fake.statuses if s.get("context") == enforce]
                self.assertTrue(matching)
                self.assertEqual(matching[0]["state"], "failure")
                self.assertTrue((matching[0].get("description") or "").startswith("hard_fail:"))

    def test_ai_author_identity_hard_fails(self) -> None:
        fake = FakeAPI()
        fake.commits = [
            _clean_commit(message="feat: ok\n", login="tool-a")
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        self.assertTrue(any("AI author identity" in r for r in result.reasons))

    def test_human_vendor_email_is_not_ai_identity(self) -> None:
        fake = FakeAPI()
        fake.commits = [
            _clean_commit(
                message="feat: ok\n",
                author_name="Alice",
                author_email="alice@tool-b.example",
            )
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.hard_fail)

    def test_ready_blank_commit_message_comment(self) -> None:
        fake = FakeAPI()
        fake.commits = [_clean_commit(message="")]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.draft)
        body = result.comment_body
        self.assertIn("unscannable or empty commit message", body)
        self.assertNotIn("Remove those attribution markers", body)

    def test_ready_blank_message_and_attribution_comment(self) -> None:
        fake = FakeAPI()
        fake.commits = [_clean_commit(message="", login="tool-a")]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        body = result.comment_body
        self.assertIn("Tool-attribution or an unscannable commit message", body)
        self.assertIn("non-empty commit message", body)

    def test_draft_valid_report_omits_enforce_status(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.add_author_report(_report_comment(), updated_at="2026-09-05T12:00:00Z", cid=21)
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        self.assertTrue(result.draft)
        self.assertEqual(result.status, "pass")
        self.assertNotIn(
            status_context_enforce("develop"),
            [s["context"] for s in fake.statuses],
        )
        self.assertTrue(
            any(w == "status:skipped:draft" for w in result.writes)
            or not any(w.startswith("status:create:") for w in result.writes)
        )
        self.assertEqual(a38_guard._assessment_exit_code(result), 0)
        body = result.comment_body
        self.assertIn("<!-- PR-GUARD:A38:v1 -->", body)
        self.assertIn("EN:", body)
        self.assertIn("DE:", body)
        self.assertIn("Draft instructions", body)
        self.assertIn("Entwurf-Hinweise", body)
        self.assertIn("A38", body)
        self.assertIn("Qualitätsregeln", body)
        self.assertIn(result.standard_url, body)
        steps = result.standard_url + "#what-you-must-do"
        self.assertIn(f"[A38 quality rules]({steps})", body)
        self.assertIn(f"[A38-Qualitätsregeln]({steps})", body)
        self.assertIn(
            f"Please follow the steps in the [A38 quality rules]({steps}) "
            "and leave this pull request in draft.",
            body,
        )
        self.assertIn(
            f"Bitte folge den Schritten in den [A38-Qualitätsregeln]({steps}) "
            "und lass diesen Pull Request im Draft.",
            body,
        )
        self.assertNotIn("Two review runs are required", body)
        self.assertNotIn("one_review_authors", body)
        self.assertNotIn("Thanks for your contribution", body)
        self.assertNotIn(f"A38 quality rules: {result.standard_url}", body)
        self.assertNotIn(f"A38-Qualitätsregeln: {result.standard_url}", body)
        self.assertNotIn("<details>", body)
        self.assertNotIn("Problems:", body)
        self.assertNotIn("local-CI report", body)
        self.assertNotIn("no blocking A38 report status", body)
        self.assertNotIn("tool-attribution", body)
        self.assertNotIn("python -m agent_cli.a38 run", body)
        self.assertNotIn("A38-POLICY-APPROVAL", body)
        self.assertNotRegex(body, r"A38 fail:")
        self.assertNotRegex(body, r"A38 pass:")

    def test_fetch_pull_draft_true_only_when_json_true(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        snap = fetch_pull(fake.api(), REPO, 1)
        self.assertTrue(snap.draft)

        fake.pull = fake._pull(HEAD, BASE, draft=False)
        self.assertFalse(fetch_pull(fake.api(), REPO, 1).draft)

        fake.pull = fake._pull(HEAD, BASE)
        del fake.pull["draft"]
        self.assertFalse(fetch_pull(fake.api(), REPO, 1).draft)

        fake.pull = fake._pull(HEAD, BASE)
        fake.pull["draft"] = None
        self.assertFalse(fetch_pull(fake.api(), REPO, 1).draft)

    def test_author_valid_report(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(_report_comment(), updated_at="2026-09-05T12:00:00Z", cid=21)
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "pass")
        self.assertEqual(result.state_for_status, "success")
        contexts = [s["context"] for s in fake.statuses]
        self.assertIn(status_context_enforce("develop"), contexts)

    def test_a_report_whose_run_started_before_review_1_is_no_evidence(self) -> None:
        """ADR-655: the full suite runs only after the defect-free Review 1 comment of the head."""
        fake = FakeAPI()
        # The run ended 2026-09-05T12:00:00Z after 500 s: it started by 11:51:41, before the comment.
        fake.first_review_at = "2026-09-05T11:55:00Z"
        fake.add_author_report(
            _report_comment(duration_s=500.0), updated_at="2026-09-05T12:00:00Z", cid=24
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertEqual(result.reasons[0], a38_guard.REVIEW1_LATER)
        self.assertEqual(result.report_status, "fail")
        self.assertFalse(result.report_gate_ok)
        # The same report from a run that started after the comment counts.
        fake.first_review_at = "2026-09-05T11:51:00Z"
        self.assertTrue(assess_pull(fake.api(), REPO, 1).ok)
        # Observe does not check the order, like the review gate it depends on (no reason, a pass).
        fake.first_review_at = "2026-09-05T11:55:00Z"
        fake.files[(BASE, ".github/a38.json")] = json.dumps(_policy(mode="observe")).encode()
        self.assertTrue(assess_pull(fake.api(), REPO, 1).ok)

    def test_a_report_without_a_review_1_comment_of_the_head_is_no_evidence(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.add_author_report(_report_comment(), updated_at="2026-09-05T12:00:00Z", cid=25)
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertIn(a38_guard.REVIEW1_MISSING, result.reasons)
        self.assertFalse(result.report_gate_ok)

    def test_a_report_waiver_still_applies_before_review_1(self) -> None:
        """A write collaborator needs no report, so the order of an early report does not matter."""
        fake = FakeAPI()
        fake.first_review_at = "2026-09-05T11:55:00Z"
        fake.permissions["author"] = {
            "permission": "write",
            "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
        }
        fake.add_author_report(
            _report_comment(duration_s=500.0), updated_at="2026-09-05T12:00:00Z", cid=26
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(result.ok, result.reasons)
        self.assertEqual(result.status, "pass")

    def test_stale_sha_fails(self) -> None:
        fake = FakeAPI()
        stale = "dddddddddddddddddddddddddddddddddddddddd"
        fake.add_author_report(
            _report_comment(head=stale), updated_at="2026-09-05T12:00:00Z", cid=22
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertTrue(any("head" in r for r in result.reasons))

    def test_newer_malformed_report_keeps_older_pass(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T10:00:00Z", cid=30
        )
        fake.add_author_report(
            f"broken {LOCAL_CI_BEGIN} not-json {LOCAL_CI_END}",
            updated_at="2026-09-05T12:00:00Z",
            cid=31,
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(result.ok)
        self.assertEqual(result.report_fingerprint, _report_fingerprint(fake.comments[0]))

    def test_report_created_before_commit_does_not_count(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2019-01-01T00:00:00Z", cid=32
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertIn(
            "author report comment is not newer than the head commit",
            result.reasons,
        )

    def test_report_edit_does_not_make_it_newer_than_the_commit(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2019-01-01T00:00:00Z", cid=33
        )
        fake.comments[0]["updated_at"] = "2026-09-05T13:00:00Z"
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertIn(
            "author report comment is not newer than the head commit",
            result.reasons,
        )
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T13:00:00Z", cid=34
        )
        again = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(again.ok)

    def test_comment_deletion_clears_pass(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=40
        )
        first = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(first.ok)
        fake.comments = [c for c in fake.comments if c.get("user", {}).get("id") == BOT_ID]
        second = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertFalse(second.ok)

    def test_edited_fail_replacing_pass(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=41
        )
        first = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(first.ok)
        # Author edits the same comment to failing runs.
        for c in fake.comments:
            if c.get("id") == 41:
                c["body"] = _report_comment(result="fail", exit_code=1)
                c["updated_at"] = "2026-09-05T13:00:00Z"
        second = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertFalse(second.ok)
        self.assertEqual(second.state_for_status, "failure")

    def test_outsider_spoof_ignored(self) -> None:
        fake = FakeAPI()
        fake.comments.append(
            {
                "id": 50,
                "body": _report_comment(),
                "user": {"id": OUTSIDER_ID, "login": "outsider"},
                "updated_at": "2026-09-05T12:00:00Z",
                "created_at": "2026-09-05T12:00:00Z",
            }
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertTrue(any("no author" in r for r in result.reasons))

    def test_bot_marker_spoof_cannot_capture_update(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=60
        )
        fake.comments.append(
            {
                "id": 61,
                "body": f"{GUARD_MARKER}\nforged by human\n",
                "user": {"id": AUTHOR_ID, "login": "author"},
                "updated_at": "2026-09-05T12:30:00Z",
                "created_at": "2026-09-05T12:30:00Z",
            }
        )
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        # Human forged marker must remain; bot creates its own comment.
        human = next(c for c in fake.comments if c["id"] == 61)
        self.assertIn("forged by human", human["body"])
        bot_comments = [
            c
            for c in fake.comments
            if c.get("user", {}).get("id") == BOT_ID and GUARD_MARKER in (c.get("body") or "")
        ]
        self.assertEqual(len(bot_comments), 1)
        self.assertNotEqual(bot_comments[0]["id"], 61)

    def test_pagination_over_one_hundred(self) -> None:
        fake = FakeAPI()
        # 105 filler comments + one valid author report on the last page.
        for i in range(105):
            fake.comments.append(
                {
                    "id": 1000 + i,
                    "body": "noise",
                    "user": {"id": OUTSIDER_ID, "login": "x"},
                    "updated_at": f"2026-09-05T10:00:{i:02d}Z",
                    "created_at": f"2026-09-05T10:00:{i:02d}Z",
                }
            )
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=9999
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(result.ok)

    def test_changed_head_midpublish_retries(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=70
        )
        api = fake.api()
        assessment = assess_pull(api, REPO, 1)
        self.assertTrue(assessment.ok)
        # Head moves after assessment, before publish.
        new_head = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
        fake.pull = fake._pull(new_head, BASE)
        fake.tree_paths[new_head] = [".github/workflows/test.yml"]
        fake.files[(new_head, ".github/workflows/test.yml")] = fake.files[
            (HEAD, ".github/workflows/test.yml")
        ]
        with self.assertRaisesRegex(GuardError, "changed before publish"):
            publish_assessment(api, assessment)

    def test_changed_title_midpublish_retries(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=71
        )
        api = fake.api()
        assessment = assess_pull(api, REPO, 1)
        self.assertTrue(assessment.ok)
        self.assertFalse(assessment.hard_fail)
        fake.pull = fake._pull(HEAD, BASE, title=GENERATED_WITH_BANNER)
        with self.assertRaisesRegex(GuardError, "changed before publish"):
            publish_assessment(api, assessment)
        result = reconcile_pull(api, REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)

    def test_changed_body_midpublish_retries(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=72
        )
        api = fake.api()
        assessment = assess_pull(api, REPO, 1)
        self.assertTrue(assessment.ok)
        self.assertFalse(assessment.hard_fail)
        fake.pull = fake._pull(HEAD, BASE, body=GENERATED_WITH_BANNER)
        with self.assertRaisesRegex(GuardError, "changed before publish"):
            publish_assessment(api, assessment)
        result = reconcile_pull(api, REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)

    def test_unknown_policy_not_configured(self) -> None:
        fake = FakeAPI()
        del fake.files[(BASE, ".github/a38.json")]
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "not_configured")

    def test_invalid_policy_fails(self) -> None:
        fake = FakeAPI()
        fake.files[(BASE, ".github/a38.json")] = b'{"schema":"nope"}'
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertTrue(
            result.status in {"not_configured", "invalid_policy", "fail"}
            or any("maintainer config" in r for r in result.reasons)
        )

    def test_changed_workflow_bytes_fail(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=80
        )
        fake.files[(HEAD, ".github/workflows/test.yml")] = _workflow_yaml(["pytest"]) + b"\n# changed\n"
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertTrue(any("bytes changed" in r for r in result.reasons))

    def test_new_workflow_job_unclassified(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=81
        )
        # Same bytes at base and head but with an extra job → also byte change;
        # set both equal with extra job and expand policy? Prefer head-only new file.
        new_wf = _workflow_yaml(["pytest", "lint"])
        fake.files[(HEAD, ".github/workflows/test.yml")] = new_wf
        fake.files[(BASE, ".github/workflows/test.yml")] = new_wf
        result = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(result.ok)
        self.assertTrue(any("unclassified" in r for r in result.reasons))

    def test_same_sha_different_bases_contexts(self) -> None:
        c1 = status_context_enforce("develop")
        c2 = status_context_enforce("main")
        self.assertNotEqual(c1, c2)
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE2)
        fake.pull["base"]["ref"] = "main"
        fake.pull["base"]["repo"]["default_branch"] = "main"
        fake.tree_paths[BASE2] = [".github/workflows/test.yml"]
        fake.files[(BASE2, ".github/a38.json")] = fake.files[(BASE, ".github/a38.json")]
        fake.files[(BASE2, ".github/workflows/test.yml")] = fake.files[
            (BASE, ".github/workflows/test.yml")
        ]
        fake.add_author_report(
            _report_comment(base_sha=BASE2), updated_at="2026-09-05T12:00:00Z", cid=90
        )
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertEqual(result.scope_decision, "enforce")
        self.assertEqual(result.context, status_context_enforce("main"))
        self.assertTrue(any("(main)" in (s.get("context") or "") for s in fake.statuses))

        # Same head SHA against an in-scope target still enforces with a distinct context.
        fake.pull["base"]["ref"] = "develop"
        fake.pull["base"]["repo"]["default_branch"] = "develop"
        fake.pull["base"]["sha"] = BASE
        for comment in fake.comments:
            if comment.get("id") == 90:
                comment["body"] = _report_comment()
        enforced = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(enforced.ok)
        self.assertEqual(enforced.status, "pass")
        self.assertEqual(enforced.scope_decision, "enforce")
        self.assertEqual(enforced.context, status_context_enforce("develop"))
        self.assertNotEqual(enforced.context, result.context)

    def test_dry_run_no_writes(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=91
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=True, publish=True)
        self.assertTrue(result.ok)
        self.assertIn("dry-run", result.writes)
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.statuses, [])

    def test_own_event_ignored(self) -> None:
        payload = {
            "action": "created",
            "issue": {"number": 1, "pull_request": {"url": "x"}},
            "comment": {"user": {"id": BOT_ID}, "body": GUARD_MARKER},
            "repository": {"full_name": REPO},
        }
        reason = event_should_ignore("issue_comment", payload, own_id=BOT_ID)
        self.assertIsNotNone(reason)
        self.assertIn("own bot", reason or "")

        fake = FakeAPI()
        out = reconcile_event(
            fake.api(),
            event_name="issue_comment",
            payload=payload,
            dry_run=False,
            publish=True,
        )
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "ignored")
        self.assertEqual(fake.writes, [])

    def test_issue_only_event_ignored(self) -> None:
        payload = {
            "action": "created",
            "issue": {"number": 9},
            "comment": {"user": {"id": AUTHOR_ID}, "body": "hi"},
            "repository": {"full_name": REPO},
        }
        reason = event_should_ignore("issue_comment", payload, own_id=BOT_ID)
        self.assertIsNotNone(reason)

    def test_api_denied_not_success(self) -> None:
        fake = FakeAPI()
        fake.denied_prefixes.append(f"/repos/{REPO}/pulls/1")
        with self.assertRaisesRegex(GuardError, "denied"):
            assess_pull(fake.api(), REPO, 1)

    def test_observe_mode_advisory_context(self) -> None:
        fake = FakeAPI()
        fake.files[(BASE, ".github/a38.json")] = json.dumps(_policy(mode="observe")).encode()
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.mode, "observe")
        self.assertEqual(result.state_for_status, "success")
        self.assertTrue(result.observe_context.startswith("A38 / report (observe:"))
        self.assertEqual(result.context, "")
        contexts = [s["context"] for s in fake.statuses]
        self.assertTrue(any("observe:" in c for c in contexts))
        self.assertFalse(any(c == status_context_enforce("develop") for c in contexts))

    def test_observe_mode_attribution_hard_fails_exit_one(self) -> None:
        fake = FakeAPI()
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(mode="observe")
        ).encode()
        fake.commits = [_clean_commit(message=AI_COMMIT_MESSAGE)]
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        contexts = [s["context"] for s in fake.statuses]
        self.assertTrue(any("observe:" in c for c in contexts))
        self.assertFalse(any(c == status_context_enforce("develop") for c in contexts))

    def test_closed_pr_no_writes(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, state="closed")
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=92
        )
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertIn("skipped:closed", result.writes)
        self.assertEqual(fake.writes, [])

    @mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"})
    def test_actions_token_uses_github_actions_bot_id(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=93
        )
        api = fake.api()
        own_id, login = api.resolve_own_user()
        self.assertEqual(own_id, BOT_ID)
        self.assertEqual(login, "github-actions[bot]")
        result = reconcile_pull(api, REPO, 1, publish=True)
        self.assertTrue(result.ok)

    def _app_bot_record(self, **changes: Any) -> dict[str, Any]:
        record = {"id": APP_BOT_ID, "login": APP_LOGIN, "type": "Bot"}
        record.update(changes)
        return record

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "false"},
    )
    def test_actor_app_slug_resolves_app_bot_when_user_denied(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record()
        own_id, login = fake.api().resolve_own_user()
        self.assertEqual(own_id, APP_BOT_ID)
        self.assertEqual(login, APP_LOGIN)

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_own_ready_for_review_is_reconciled(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record()
        payload = {
            "action": "ready_for_review",
            "sender": {"id": APP_BOT_ID, "login": APP_LOGIN, "type": "Bot"},
            "pull_request": {"number": 1},
            "repository": {"full_name": REPO},
        }
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            reconcile_event(
                fake.api(),
                event_name="pull_request_target",
                payload=payload,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [(REPO, 1)])

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": f"  {APP_SLUG}  ", "GITHUB_ACTIONS": "false"},
    )
    def test_actor_app_slug_strips_and_uses_user_endpoint_as_is(self) -> None:
        fake = FakeAPI()
        fake.user = {"id": 717171, "login": "pat-user"}
        own_id, login = fake.api().resolve_own_user()
        self.assertEqual(own_id, 717171)
        self.assertEqual(login, "pat-user")

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_login_mismatch_raises(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record(login="other-app[bot]")
        with self.assertRaisesRegex(GuardError, "login mismatch"):
            fake.api().resolve_own_user()

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_non_bot_type_raises(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record(type="User")
        with self.assertRaisesRegex(GuardError, "must be Bot"):
            fake.api().resolve_own_user()

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": "not a slug", "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_invalid_raises(self) -> None:
        fake = FakeAPI()
        with self.assertRaisesRegex(GuardError, "not a GitHub app slug"):
            fake.api().resolve_own_user()

    def test_actor_app_slug_unset_resolves_as_before(self) -> None:
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}, clear=False):
            os.environ.pop("A38_ACTOR_APP_SLUG", None)
            fake = FakeAPI()
            own_id, login = fake.api().resolve_own_user()
            self.assertEqual(own_id, BOT_ID)
            self.assertEqual(login, "github-actions[bot]")

        with mock.patch.dict(
            os.environ,
            {"A38_ACTOR_APP_SLUG": "   ", "GITHUB_ACTIONS": "true"},
            clear=False,
        ):
            fake = FakeAPI()
            fake.user_endpoint_denied = True
            own_id, login = fake.api().resolve_own_user()
            self.assertEqual(own_id, BOT_ID)
            self.assertEqual(login, "github-actions[bot]")

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_does_not_use_actions_bot(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        with self.assertRaisesRegex(GuardError, "cannot resolve acting app bot"):
            fake.api().resolve_own_user()

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_boolean_id_raises(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record(id=True)
        api = fake.api()
        with self.assertRaisesRegex(GuardError, "cannot resolve acting app bot"):
            api.resolve_own_user()
        self.assertIsNone(api._own_id)

    def test_actor_app_slug_unset_boolean_id_raises(self) -> None:
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=False):
            os.environ.pop("A38_ACTOR_APP_SLUG", None)
            fake = FakeAPI()
            fake.user_endpoint_denied = True
            fake.actions_bot_user = {"id": True, "login": "github-actions[bot]"}
            api = fake.api()
            with self.assertRaisesRegex(
                GuardError,
                "cannot resolve official GitHub Actions bot identity",
            ):
                api.resolve_own_user()
            self.assertIsNone(api._own_id)

    def test_actor_app_slug_unset_user_boolean_id_raises(self) -> None:
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}, clear=False):
            os.environ.pop("A38_ACTOR_APP_SLUG", None)
            fake = FakeAPI()
            fake.user = {"id": True, "login": "pat-user"}
            api = fake.api()
            with self.assertRaisesRegex(GuardError, "cannot resolve acting user"):
                api.resolve_own_user()
            self.assertIsNone(api._own_id)

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_zero_id_raises(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record(id=0)
        api = fake.api()
        with self.assertRaisesRegex(GuardError, "cannot resolve acting app bot"):
            api.resolve_own_user()
        self.assertIsNone(api._own_id)

    @mock.patch.dict(
        os.environ,
        {"A38_ACTOR_APP_SLUG": APP_SLUG, "GITHUB_ACTIONS": "true"},
    )
    def test_actor_app_slug_negative_id_raises(self) -> None:
        fake = FakeAPI()
        fake.user_endpoint_denied = True
        fake.users_by_login[APP_LOGIN] = self._app_bot_record(id=-1)
        api = fake.api()
        with self.assertRaisesRegex(GuardError, "cannot resolve acting app bot"):
            api.resolve_own_user()
        self.assertIsNone(api._own_id)

    def test_actor_app_slug_unset_user_zero_id_raises(self) -> None:
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}, clear=False):
            os.environ.pop("A38_ACTOR_APP_SLUG", None)
            fake = FakeAPI()
            fake.user = {"id": 0, "login": "pat-user"}
            api = fake.api()
            with self.assertRaisesRegex(GuardError, "cannot resolve acting user"):
                api.resolve_own_user()
            self.assertIsNone(api._own_id)

    def test_actor_app_slug_unset_user_negative_id_raises(self) -> None:
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}, clear=False):
            os.environ.pop("A38_ACTOR_APP_SLUG", None)
            fake = FakeAPI()
            fake.user = {"id": -1, "login": "pat-user"}
            api = fake.api()
            with self.assertRaisesRegex(GuardError, "cannot resolve acting user"):
                api.resolve_own_user()
            self.assertIsNone(api._own_id)

    def test_created_comment_author_id_mismatch_raises(self) -> None:
        fake = FakeAPI()
        fake.created_comment_author_id = 424242
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=93
        )
        with self.assertRaisesRegex(
            GuardError,
            rf"created comment author id 424242 does not match acting user {BOT_ID}",
        ):
            reconcile_pull(fake.api(), REPO, 1, publish=True)

    def test_cli_dry_run(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=94
        )
        env = {"GH_TOKEN": "fake"}
        with mock.patch.object(a38_guard, "GitHubApi", return_value=fake.api()):
            code = main(
                ["reconcile", "--repo", REPO, "--pr", "1", "--dry-run", "--json"],
                env=env,
                api=fake.api(),
            )
        self.assertEqual(code, 0)
        self.assertEqual(fake.writes, [])

    def test_foreign_pagination_url_rejected(self) -> None:
        api = GitHubApi("t", request_fn=lambda *a, **k: (200, [], {}), sleep_fn=lambda s: None)
        with self.assertRaisesRegex(GuardError, "refusing non-"):
            api.request("GET", "https://evil.example/repos/x")

    def test_pagination_bound_exceeded(self) -> None:
        fake = FakeAPI()
        # Exceed hard bound (>1000, guard uses 2000): refuse partial accept.
        fake.comments = [
            {
                "id": i,
                "body": "noise",
                "user": {"id": OUTSIDER_ID, "login": "x"},
                "updated_at": "2026-09-05T10:00:00Z",
                "created_at": "2026-09-05T10:00:00Z",
            }
            for i in range(2001)
        ]
        with self.assertRaisesRegex(GuardError, "pagination exceeded"):
            assess_pull(fake.api(), REPO, 1)


class A38GuardYamlTests(unittest.TestCase):
    def test_enumerate_jobs_safe_yaml(self) -> None:
        jobs = a38_guard.enumerate_workflow_jobs(
            ".github/workflows/test.yml", _workflow_yaml(["a", "b"])
        )
        self.assertEqual(jobs, ["a", "b"])

    def test_deduplicate_unchanged_comment_and_status(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=95
        )
        first = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(first.ok)
        writes_after_first = list(fake.writes)
        second = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(second.ok)
        self.assertTrue(any("unchanged" in w for w in second.writes))
        # No additional create/update mutations beyond the first publish.
        self.assertEqual(fake.writes, writes_after_first)


class A38AttributionPatternsTests(unittest.TestCase):
    """Missing or invalid patterns replace the attribution scan with a hard fail."""

    MISSING = (
        "AI attribution patterns are not configured: "
        "set the dfx pr guard input attribution_patterns"
    )

    def _reconcile_without_patterns(self, fake: FakeAPI) -> Assessment:
        with mock.patch.dict(os.environ):
            del os.environ["A38_ATTRIBUTION_PATTERNS"]
            return reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)

    def test_missing_patterns_hard_fail_an_otherwise_passing_pull(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=75
        )
        self.assertTrue(reconcile_pull(fake.api(), REPO, 1, dry_run=True).ok)
        result = self._reconcile_without_patterns(fake)
        self.assertTrue(result.hard_fail)
        self.assertFalse(result.ok)
        self.assertFalse(result.report_gate_ok)
        self.assertEqual(result.status, "fail")
        self.assertEqual(result.reasons[0], self.MISSING)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertEqual(
            matching[0]["description"],
            a38_guard.truncate_desc(f"hard_fail: {self.MISSING}"),
        )
        body = result.comment_body
        self.assertIn(
            "dfx pr guard cannot scan for tool-attribution because its attribution "
            "patterns are missing or invalid.",
            body,
        )
        self.assertIn(
            "dfx pr guard kann nicht auf Tool-Attribution prüfen, weil die "
            "Attribution-Muster fehlen oder ungültig sind.",
            body,
        )
        self.assertIn("A38_ATTRIBUTION_PATTERNS", body)
        self.assertNotIn("Remove those attribution markers", body)

    def test_missing_patterns_hard_fail_a_draft(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        result = self._reconcile_without_patterns(fake)
        self.assertTrue(result.hard_fail)
        self.assertEqual(result.reasons[0], self.MISSING)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")

    def test_invalid_patterns_replace_the_scan(self) -> None:
        fake = FakeAPI()
        fake.commits = [_clean_commit(message=AI_COMMIT_MESSAGE)]
        with mock.patch.dict(
            os.environ, {"A38_ATTRIBUTION_PATTERNS": '{"tool_tokens": ["tool-a"]}'}
        ):
            result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.hard_fail)
        self.assertEqual(
            result.reasons[0],
            "AI attribution patterns are invalid: missing key 'session_headers'",
        )
        self.assertFalse(any("AI co-author trailer" in r for r in result.reasons))
        self.assertIn("Attribution-Muster", result.comment_body)

    def test_missing_patterns_in_observe_mode_are_advisory_and_exit_one(self) -> None:
        fake = FakeAPI()
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(mode="observe")
        ).encode()
        result = self._reconcile_without_patterns(fake)
        self.assertTrue(result.hard_fail)
        self.assertEqual(result.reasons[0], self.MISSING)
        self.assertEqual(a38_guard._assessment_exit_code(result), 1)
        contexts = [s["context"] for s in fake.statuses]
        self.assertTrue(any("observe:" in c for c in contexts))
        self.assertFalse(any(c == status_context_enforce("develop") for c in contexts))

    def test_excluded_target_is_not_scanned_without_patterns(self) -> None:
        fake = FakeAPI()
        fake.pull["base"]["ref"] = "main"
        fake.pull["base"]["repo"]["default_branch"] = "develop"
        fake.set_pr_guard_config(
            _pr_guard_config(enforce=["develop"], exclude=["main"], default="enforce")
        )
        result = self._reconcile_without_patterns(fake)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "not_applicable")
        self.assertFalse(result.hard_fail)

    def test_run_prints_one_error_annotation_without_patterns(self) -> None:
        fake = FakeAPI()
        fake.open_pulls = [1, 2]
        real_reconcile = a38_guard.reconcile_pull

        def reconcile_first(
            client: GitHubApi, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            # The fake serves one pull request; the sweep still assesses twice.
            return real_reconcile(client, repo, 1, **kwargs)

        with mock.patch.dict(os.environ), mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=reconcile_first
        ):
            del os.environ["A38_ATTRIBUTION_PATTERNS"]
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--dry-run", "--json"],
                fake.api(),
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 1)
        annotations = [
            line for line in stderr.splitlines() if line.startswith("::error")
        ]
        self.assertEqual(
            annotations, [f"::error title=dfx pr guard::{self.MISSING}"]
        )
        results = json.loads(stdout)["results"]
        self.assertEqual(
            [r["reasons"][0] for r in results], [self.MISSING, self.MISSING]
        )

    def test_run_prints_no_annotation_with_patterns(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=76
        )
        code, stdout, stderr = _run_guard(
            ["reconcile", "--repo", REPO, "--pr", "1", "--dry-run", "--json"],
            fake.api(),
            env={"GH_TOKEN": "fake"},
        )
        self.assertEqual(code, 0)
        self.assertNotIn("::error", stderr)
        self.assertTrue(json.loads(stdout)["ok"])


class A38PrGuardConfigScopeTests(unittest.TestCase):
    def _exclude_release_config(self, fake: FakeAPI) -> None:
        fake.set_pr_guard_config(
            _pr_guard_config(enforce=["integration"], exclude=["release", "main"], default="enforce")
        )

    def _release_pull(self, fake: FakeAPI) -> None:
        fake.pull["base"]["ref"] = "main"
        fake.pull["base"]["repo"]["default_branch"] = "develop"
        self._exclude_release_config(fake)

    def test_excluded_target_is_not_applicable_without_policy_or_report(self) -> None:
        fake = FakeAPI()
        self._release_pull(fake)
        del fake.files[(BASE, ".github/a38.json")]
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "failure",
                "description": "fail: no author local-CI report comment on this pull request",
                "context": status_context_enforce("main"),
            },
        )
        human = {
            "id": 77,
            "body": "release notes from a maintainer",
            "user": {"id": AUTHOR_ID, "login": "author"},
            "updated_at": "2026-09-05T11:00:00Z",
            "created_at": "2026-09-05T11:00:00Z",
        }
        fake.comments.append(human)
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "not_applicable")
        self.assertFalse(result.closed)
        self.assertEqual(result.required_names, [])
        self.assertEqual(result.comment_body, "")
        self.assertFalse(result.skip_publish)
        self.assertEqual(result.trusted_default_branch, "develop")
        self.assertEqual(result.config_revision, DEFAULT_TIP)
        self.assertEqual(result.scope_decision, "exclude")
        self.assertEqual(result.base_ref, "main")
        self.assertEqual(result.context, status_context_enforce("main"))
        self.assertEqual(result.state_for_status, "success")
        self.assertEqual(result.description, a38_guard.NOT_APPLICABLE_DESCRIPTION)
        self.assertEqual(
            result.scope_reason, "target branch 'main' has nothing for A38 to check"
        )
        self.assertTrue(
            any("nothing for A38 to check" in reason for reason in result.reasons)
        )
        self.assertFalse(any(w.startswith("comment:") for w in result.writes))
        self.assertTrue(
            any(
                s["context"] == status_context_enforce("main") and s["state"] == "success"
                for s in fake.statuses
            )
        )
        self.assertEqual(
            next(s for s in fake.statuses if s["context"] == status_context_enforce("main"))[
                "description"
            ],
            a38_guard.NOT_APPLICABLE_DESCRIPTION,
        )
        self.assertFalse(any(s["context"] == status_context_enforce("develop") for s in fake.statuses))
        self.assertEqual([c["id"] for c in fake.comments], [77])
        self.assertEqual(fake.comments[0]["body"], human["body"])
        payload = result.to_json()
        self.assertEqual(payload["trusted_default_branch"], "develop")
        self.assertEqual(payload["config_revision"], DEFAULT_TIP)
        self.assertEqual(payload["scope_decision"], "exclude")

    def test_excluded_target_on_draft_still_posts_not_applicable_success(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        self._release_pull(fake)
        del fake.files[(BASE, ".github/a38.json")]
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        self.assertTrue(result.draft)
        self.assertEqual(result.status, "not_applicable")
        self.assertEqual(result.state_for_status, "success")
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        self.assertTrue(
            any(
                s["context"] == status_context_enforce("main") and s["state"] == "success"
                for s in fake.statuses
            )
        )
        self.assertEqual(a38_guard._assessment_exit_code(result), 0)
        self.assertFalse(any(w.startswith("comment:") for w in result.writes))

    def test_excluded_draft_deletes_only_the_leftover_approval_comment(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        self._release_pull(fake)
        del fake.files[(BASE, ".github/a38.json")]
        welcome = {
            "id": 41,
            "body": f"{GUARD_MARKER}\nEN:\nDraft instructions\n",
            "user": {"id": BOT_ID, "login": "github-actions[bot]"},
            "updated_at": "2026-09-05T11:00:00Z",
            "created_at": "2026-09-05T11:00:00Z",
        }
        approval = {
            "id": 42,
            "body": f"{a38_guard.APPROVAL_MARKER}\nEN:\nApproval required\n",
            "user": {"id": BOT_ID, "login": "github-actions[bot]"},
            "updated_at": "2026-09-05T11:00:01Z",
            "created_at": "2026-09-05T11:00:01Z",
        }
        fake.comments.extend([welcome, approval])
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertEqual(result.status, "not_applicable")
        self.assertTrue(
            any(item.startswith("comment:approval:delete:") for item in result.writes)
        )
        self.assertFalse(any(item.startswith("comment:approval:create:") for item in result.writes))
        self.assertEqual([comment["id"] for comment in fake.comments], [41])
        self.assertIn(GUARD_MARKER, fake.comments[0]["body"])
        self.assertNotIn(a38_guard.APPROVAL_MARKER, fake.comments[0]["body"])

    def test_excluded_draft_deletes_a_legacy_welcome_marker_approval_comment(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        self._release_pull(fake)
        del fake.files[(BASE, ".github/a38.json")]
        welcome = {
            "id": 41,
            "body": f"{GUARD_MARKER}\n\nEN:\nDraft instructions\nThanks.\n\nDE:\nEntwurf-Hinweise\nDanke.\n",
            "user": {"id": BOT_ID, "login": "github-actions[bot]"},
            "updated_at": "2026-09-05T11:00:00Z",
            "created_at": "2026-09-05T11:00:00Z",
        }
        legacy = {
            "id": 43,
            "body": (
                f"{GUARD_MARKER}\n\n"
                "EN:\n"
                "Approval required\n"
                "This pull request needs an approval on the current head.\n\n"
                "DE:\n"
                "Freigabe nötig\n"
                "Dieser Pull Request braucht eine Freigabe.\n"
            ),
            "user": {"id": BOT_ID, "login": "github-actions[bot]"},
            "updated_at": "2026-09-05T11:00:01Z",
            "created_at": "2026-09-05T11:00:01Z",
        }
        human = {
            "id": 44,
            "body": legacy["body"],
            "user": {"id": AUTHOR_ID, "login": "author"},
            "updated_at": "2026-09-05T11:00:02Z",
            "created_at": "2026-09-05T11:00:02Z",
        }
        status = {
            "id": 45,
            "body": f"{GUARD_MARKER}\nEN:\nA38 pass\nThanks for your contribution!\n\nDE:\nA38 bestanden\nDanke!\n",
            "user": {"id": BOT_ID, "login": "github-actions[bot]"},
            "updated_at": "2026-09-05T11:00:03Z",
            "created_at": "2026-09-05T11:00:03Z",
        }
        mixed = {
            "id": 46,
            "body": (
                f"{GUARD_MARKER}\n\nEN:\nDraft instructions\n"
                "Approval required\n\nDE:\nFreigabe nötig\n"
            ),
            "user": {"id": BOT_ID, "login": "github-actions[bot]"},
            "updated_at": "2026-09-05T11:00:04Z",
            "created_at": "2026-09-05T11:00:04Z",
        }
        fake.comments.extend([welcome, legacy, human, status, mixed])
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertEqual(result.status, "not_applicable")
        self.assertIn("comment:approval:delete:43", result.writes)
        self.assertFalse(any(item.startswith("comment:approval:create:") for item in result.writes))
        self.assertEqual([comment["id"] for comment in fake.comments], [41, 44, 45, 46])

    def test_invalidate_status_skips_drafts(self) -> None:
        fake = FakeAPI()
        snap = fetch_pull(fake.api(), REPO, 1)
        self.assertFalse(snap.draft)
        a38_guard.invalidate_status(fake.api(), snap)
        self.assertTrue(
            any(s.get("state") == "error" for s in fake.statuses)
        )
        fake_draft = FakeAPI()
        fake_draft.pull = fake_draft._pull(HEAD, BASE, draft=True)
        draft_snap = fetch_pull(fake_draft.api(), REPO, 1)
        self.assertTrue(draft_snap.draft)
        before = list(fake_draft.statuses)
        a38_guard.invalidate_status(fake_draft.api(), draft_snap)
        self.assertEqual(fake_draft.statuses, before)
        self.assertFalse(any(s.get("state") == "error" for s in fake_draft.statuses))

    def test_configurable_enforce_exclude_default_and_exact_match(self) -> None:
        fake = FakeAPI()
        fake.set_pr_guard_config(
            _pr_guard_config(
                enforce=["integration"],
                exclude=["release"],
                default="exclude",
            )
        )
        # Unlisted target follows default=exclude.
        fake.pull["base"]["ref"] = "hotfix"
        fake.ref_commits["hotfix"] = DEFAULT_TIP
        out = assess_pull(fake.api(), REPO, 1)
        self.assertEqual(out.status, "not_applicable")
        self.assertEqual(out.scope_decision, "exclude")
        self.assertTrue(any("a38.default" in reason for reason in out.reasons))

        # Exact case-sensitive enforce match.
        fake.pull["base"]["ref"] = "integration"
        blocked = assess_pull(fake.api(), REPO, 1)
        self.assertEqual(blocked.scope_decision, "enforce")
        self.assertFalse(blocked.ok)
        self.assertTrue(any("no author" in reason for reason in blocked.reasons))

        # Case differs from listed exclude name → default exclude, not the list entry.
        fake.set_pr_guard_config(
            _pr_guard_config(enforce=[], exclude=["Release"], default="enforce")
        )
        fake.pull["base"]["ref"] = "release"
        enforced = assess_pull(fake.api(), REPO, 1)
        self.assertEqual(enforced.scope_decision, "enforce")
        self.assertFalse(enforced.ok)

    def test_absent_config_legacy_enforce_all(self) -> None:
        fake = FakeAPI()
        # No .github/pr-guard.json at trusted tip: legacy enforce-all.
        fake.pull["base"]["ref"] = "release"
        blocked = assess_pull(fake.api(), REPO, 1)
        self.assertEqual(blocked.scope_decision, "enforce")
        self.assertFalse(blocked.ok)
        # Scope audit evidence stays separate from report failure reasons.
        self.assertIn("legacy enforce-all", blocked.scope_reason)
        self.assertEqual(
            blocked.to_json().get("scope_reason"),
            blocked.scope_reason,
        )
        self.assertEqual(blocked.config_revision, DEFAULT_TIP)
        self.assertEqual(blocked.config_fingerprint, "missing")

    def test_absent_config_main_is_built_in_exclude(self) -> None:
        fake = FakeAPI()
        fake.pull["base"]["ref"] = "main"
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "not_applicable")
        self.assertEqual(result.scope_decision, "exclude")
        self.assertEqual(
            result.scope_reason, "target branch 'main' has nothing for A38 to check"
        )
        self.assertTrue(
            any("nothing for A38 to check" in reason for reason in result.reasons)
        )
        self.assertEqual(result.lifecycle, {})
        self.assertFalse(any(w.startswith("comment:") for w in result.writes))
        self.assertFalse(
            any("PR-GUARD:LIFECYCLE" in (c.get("body") or "") for c in fake.comments)
        )
        self.assertFalse(fake.pull["draft"])
        self.assertEqual(result.config_fingerprint, "missing")

    def test_invalid_or_denied_config_cannot_exempt(self) -> None:
        fake = FakeAPI()
        fake.pull["base"]["ref"] = "main"
        fake.set_pr_guard_config({"schema": "pr-guard/v1", "a38": {"default": "exclude"}})
        with self.assertRaisesRegex(GuardError, "pr-guard"):
            assess_pull(fake.api(), REPO, 1)

        fake = FakeAPI()
        fake.pull["base"]["ref"] = "main"
        fake.set_pr_guard_config(
            _pr_guard_config(enforce=["main"], exclude=["main"], default="enforce")
        )
        with self.assertRaisesRegex(GuardError, "overlap"):
            assess_pull(fake.api(), REPO, 1)

        fake = FakeAPI()
        fake.pull["base"]["ref"] = "main"
        fake.set_pr_guard_config(_pr_guard_config(exclude=["main"]))
        fake.denied_prefixes.append(f"/repos/{REPO}/contents/.github/pr-guard.json")
        with self.assertRaisesRegex(GuardError, "denied"):
            assess_pull(fake.api(), REPO, 1)

        fake = FakeAPI()
        fake.pull["base"]["ref"] = "main"
        fake.denied_prefixes.append(f"/repos/{REPO}/commits/")
        with self.assertRaisesRegex(GuardError, "denied"):
            assess_pull(fake.api(), REPO, 1)

    def test_head_config_cannot_self_exempt(self) -> None:
        fake = FakeAPI()
        # Trusted tip has no config (legacy enforce). Head proposes exclude-all.
        fake.files[(HEAD, ".github/pr-guard.json")] = json.dumps(
            _pr_guard_config(exclude=["develop"], default="exclude")
        ).encode()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=202
        )
        # Changing the file vs absent base requires migration approval.
        result = assess_pull(fake.api(), REPO, 1)
        self.assertEqual(result.scope_decision, "enforce")
        self.assertFalse(result.ok)
        self.assertTrue(any("pr-guard.json" in reason for reason in result.reasons))

        # Even with approval, proposed head config is not activated for scope.
        fake.permissions["maintainer"] = {
            "permission": "write",
            "user": {"id": 3030},
        }
        fake.reviews = [
            {
                "id": 100,
                "user": {"id": 3030, "login": "maintainer"},
                "state": "APPROVED",
                "commit_id": HEAD,
                "submitted_at": "2026-09-05T13:00:00Z",
                "body": "Looks good",
            }
        ]
        fake.files[(HEAD, ".github/a38.json")] = fake.files[(BASE, ".github/a38.json")]
        passed = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(passed.ok)
        self.assertEqual(passed.status, "pass")
        self.assertEqual(passed.scope_decision, "enforce")

    def test_enforced_target_still_requires_report_and_accepts_evidence(self) -> None:
        fake = FakeAPI()
        fake.set_pr_guard_config(
            _pr_guard_config(enforce=["develop"], exclude=["main"], default="enforce")
        )
        blocked = assess_pull(fake.api(), REPO, 1)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "fail")
        self.assertEqual(blocked.scope_decision, "enforce")
        self.assertEqual(blocked.trusted_default_branch, "develop")
        self.assertTrue(any("no author" in reason for reason in blocked.reasons))

        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=201
        )
        passed = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(passed.ok)
        self.assertEqual(passed.status, "pass")
        self.assertEqual(passed.config_revision, DEFAULT_TIP)
        self.assertTrue(any(w.startswith("comment:") for w in passed.writes))
        self.assertIn(status_context_enforce("develop"), [s["context"] for s in fake.statuses])

    def test_open_missing_or_invalid_default_branch_fails_closed(self) -> None:
        for raw in (None, "", 0, "..", "main.lock", "a" * 76):
            fake = FakeAPI()
            fake.pull["base"]["repo"]["default_branch"] = raw
            with self.assertRaisesRegex(GuardError, "default_branch"):
                assess_pull(fake.api(), REPO, 1)

    def test_closed_missing_default_branch_remains_noop_before_config_lookup(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, state="closed")
        del fake.pull["base"]["repo"]["default_branch"]
        # Commits lookup would fail; closed path must not reach it.
        fake.ref_commits.clear()
        result = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "closed")
        self.assertTrue(result.closed)
        self.assertIn("skipped:closed", result.writes)
        self.assertEqual(fake.writes, [])

    def test_head_fork_metadata_cannot_affect_trusted_config_source(self) -> None:
        fake = FakeAPI()
        self._exclude_release_config(fake)
        fork = "contributor/fork"
        fake.pull["head"]["repo"] = {
            "full_name": fork,
            "default_branch": "main",
        }
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=203
        )
        result = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "pass")
        self.assertEqual(result.trusted_default_branch, "develop")
        self.assertEqual(result.head_repo, fork)

        fake.pull["base"]["ref"] = "main"
        out = assess_pull(fake.api(), REPO, 1)
        self.assertTrue(out.ok)
        self.assertEqual(out.status, "not_applicable")
        self.assertEqual(out.trusted_default_branch, "develop")

    def test_retarget_default_or_config_change_rejects_stale_publish(self) -> None:
        fake = FakeAPI()
        self._release_pull(fake)
        api = fake.api()
        assessment = assess_pull(api, REPO, 1)
        self.assertEqual(assessment.status, "not_applicable")

        fake.pull["base"]["ref"] = "develop"
        with self.assertRaisesRegex(GuardError, "changed before publish"):
            publish_assessment(api, assessment)

        fake.pull["base"]["ref"] = "main"
        assessment = assess_pull(api, REPO, 1)
        fake.pull["base"]["repo"]["default_branch"] = "main"
        with self.assertRaisesRegex(GuardError, "changed before publish"):
            publish_assessment(api, assessment)

        fake.pull["base"]["repo"]["default_branch"] = "develop"
        assessment = assess_pull(api, REPO, 1)
        # Config revision moves before success status.
        fake.ref_commits["develop"] = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
        fake.files[
            ("eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee", ".github/pr-guard.json")
        ] = fake.files[(DEFAULT_TIP, ".github/pr-guard.json")]
        with self.assertRaisesRegex(GuardError, "configuration changed before publish"):
            publish_assessment(api, assessment)

        fake.ref_commits["develop"] = DEFAULT_TIP
        assessment = assess_pull(api, REPO, 1)
        # Adversarial inconsistent API response: same immutable SHA, different
        # bytes, via a fresh client. GitHub commit content cannot mutate; the
        # existing immutable cache on `api` correctly returns prior bytes and
        # must not be disabled to satisfy an impossible same-client fixture.
        fake.set_pr_guard_config(
            _pr_guard_config(enforce=["main"], exclude=[], default="enforce")
        )
        adversarial_api = fake.api()
        with self.assertRaisesRegex(GuardError, "configuration changed before publish"):
            publish_assessment(adversarial_api, assessment)

    def test_not_applicable_dry_run_all_open_and_event_routes(self) -> None:
        fake = FakeAPI()
        self._release_pull(fake)
        dry = reconcile_pull(fake.api(), REPO, 1, dry_run=True, publish=True)
        self.assertEqual(dry.status, "not_applicable")
        self.assertIn("dry-run", dry.writes)
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.statuses, [])

        fake.open_pulls = [1]
        code = main(
            ["reconcile", "--repo", REPO, "--all-open", "--json"],
            env={"GH_TOKEN": "fake"},
            api=fake.api(),
        )
        self.assertEqual(code, 0)
        self.assertTrue(
            any(
                s["context"] == status_context_enforce("main") and s["state"] == "success"
                for s in fake.statuses
            )
        )
        self.assertFalse(any(w.startswith("comment:") for w in fake.writes))

        fake2 = FakeAPI()
        self._release_pull(fake2)
        payload = {
            "action": "synchronize",
            "pull_request": {"number": 1},
            "repository": {"full_name": REPO},
        }
        event = reconcile_event(
            fake2.api(),
            event_name="pull_request_target",
            payload=payload,
            dry_run=False,
            publish=True,
        )
        assert isinstance(event, a38_guard.Assessment)
        self.assertEqual(event.status, "not_applicable")
        self.assertTrue(
            any(
                s["context"] == status_context_enforce("main") and s["state"] == "success"
                for s in fake2.statuses
            )
        )
        self.assertFalse(any(w.startswith("comment:") for w in fake2.writes))

    def test_all_open_drains_after_pull_reconciliation_and_reports_result(self) -> None:
        fake = FakeAPI()
        fake.open_pulls = [1, 2]
        calls: list[int | str] = []
        drain_result = {
            "enabled": True,
            "candidates": 2,
            "deleted": [101],
            "planned": [],
            "aborted": None,
        }

        def fake_reconcile(
            api: Any, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            calls.append(number)
            return Assessment(ok=True, status="pass", repo=repo, pr=number)

        def fake_drain(
            api: Any, repo: str, *, dry_run: bool
        ) -> dict[str, object]:
            calls.append("drain")
            return drain_result

        buf = io.StringIO()
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=fake_reconcile
        ), mock.patch.object(
            held_run_drain, "drain_held_runs", side_effect=fake_drain
        ), mock.patch("sys.stdout", buf):
            code = main(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                env={"GH_TOKEN": "fake"},
                api=fake.api(),
            )

        self.assertEqual(calls, [1, 2, "drain"])
        self.assertEqual(json.loads(buf.getvalue())["held_run_drain"], drain_result)
        self.assertEqual(code, 0)

    def test_all_open_budget_stop_skips_later_pulls_and_drain(self) -> None:
        api = FakeAPI().api()
        api.pool_last = {
            "x-ratelimit-remaining": "5000",
            "x-ratelimit-limit": "5000",
        }
        calls: list[int] = []

        def fake_reconcile(
            client: GitHubApi, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            calls.append(number)
            client.pool_last = {
                "x-ratelimit-remaining": "1499",
                "x-ratelimit-limit": "5000",
            }
            return Assessment(ok=True, status="pass", repo=repo, pr=number)

        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1, 2, 3]
        ), mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=fake_reconcile
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            side_effect=AssertionError("held run drain must not start"),
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )

        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [1])
        self.assertEqual(payload["held_run_drain"], {"skipped": "budget"})
        self.assertEqual(payload["budget_stop"], {
            "remaining": 1499,
            "limit": 5000,
            "skipped": [2, 3],
        })
        self.assertIn(
            "all-open budget stop before 2/3 PR 2: remaining=1499 limit=5000",
            stderr,
        )

    def test_all_open_budget_stop_after_last_pull_skips_drain(self) -> None:
        api = FakeAPI().api()
        api.pool_last = {
            "x-ratelimit-remaining": "5000",
            "x-ratelimit-limit": "5000",
        }
        calls: list[int] = []

        def fake_reconcile(
            client: GitHubApi, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            calls.append(number)
            client.pool_last = {
                "x-ratelimit-remaining": "4000" if number == 1 else "1499",
                "x-ratelimit-limit": "5000",
            }
            return Assessment(
                ok=number == 1,
                status="pass" if number == 1 else "fail",
                repo=repo,
                pr=number,
            )

        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1, 2]
        ), mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=fake_reconcile
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            side_effect=AssertionError("held run drain must not start"),
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )

        payload = json.loads(stdout)
        self.assertEqual(code, 1)
        self.assertEqual(calls, [1, 2])
        self.assertEqual(payload["held_run_drain"], {"skipped": "budget"})
        self.assertEqual(payload["budget_stop"], {
            "remaining": 1499,
            "limit": 5000,
            "skipped": [],
        })
        self.assertIn(
            "all-open budget stop before held run drain: "
            "remaining=1499 limit=5000",
            stderr,
        )

    def test_all_open_budget_stop_preserves_earlier_failure(self) -> None:
        api = FakeAPI().api()
        api.pool_last = {
            "x-ratelimit-remaining": "5000",
            "x-ratelimit-limit": "5000",
        }

        def fail_first(
            client: GitHubApi, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            client.pool_last = {
                "x-ratelimit-remaining": "1",
                "x-ratelimit-limit": "5000",
            }
            raise GuardError("first pull request failed")

        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1, 2]
        ), mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=fail_first
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            side_effect=AssertionError("held run drain must not start"),
        ):
            code, stdout, _stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )

        payload = json.loads(stdout)
        self.assertEqual(code, 1)
        self.assertEqual([item["pr"] for item in payload["results"]], [1])
        self.assertEqual(payload["budget_stop"]["skipped"], [2])

    def test_all_open_missing_pool_headers_never_stops_for_budget(self) -> None:
        api = FakeAPI().api()
        api.pool_last = {}
        calls: list[int] = []

        def fake_reconcile(
            client: GitHubApi, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            calls.append(number)
            return Assessment(ok=True, status="pass", repo=repo, pr=number)

        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1, 2]
        ), mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=fake_reconcile
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            return_value={"enabled": False, "deleted": [], "planned": []},
        ):
            code, stdout, _stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )

        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [1, 2])
        self.assertNotIn("budget_stop", payload)

    def test_all_open_drain_error_is_reported_without_changing_exit_code(self) -> None:
        fake = FakeAPI()
        fake.open_pulls = [1, 2]

        def fake_reconcile(
            api: Any, repo: str, number: int, **kwargs: Any
        ) -> Assessment:
            return Assessment(ok=True, status="pass", repo=repo, pr=number)

        buf = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=fake_reconcile
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            side_effect=GuardError("delete failed"),
        ), mock.patch("sys.stdout", buf), mock.patch("sys.stderr", err):
            code = main(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                env={"GH_TOKEN": "fake"},
                api=fake.api(),
            )

        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(buf.getvalue())["held_run_drain"],
            {"error": "delete failed"},
        )
        self.assertIn("a38-guard: held run drain: delete failed", err.getvalue())

    def test_not_applicable_status_is_deduplicated(self) -> None:
        fake = FakeAPI()
        self._release_pull(fake)
        first = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertEqual(first.status, "not_applicable")
        writes_after_first = list(fake.writes)
        second = reconcile_pull(fake.api(), REPO, 1, publish=True)
        self.assertEqual(second.status, "not_applicable")
        self.assertTrue(any("unchanged" in w for w in second.writes))
        self.assertEqual(fake.writes, writes_after_first)

    def test_schema_rejects_unknown_keys_duplicates_and_globs(self) -> None:
        from agent_cli.pr_guard_config import PrGuardConfigError, load_pr_guard_config

        with self.assertRaises(PrGuardConfigError):
            load_pr_guard_config(
                '{"schema":"pr-guard/v1","a38":{"enforce":[],"exclude":[],'
                '"default":"enforce","extra":1}}'
            )
        with self.assertRaises(PrGuardConfigError):
            load_pr_guard_config(
                '{"schema":"pr-guard/v1","schema":"pr-guard/v1",'
                '"a38":{"enforce":[],"exclude":[],"default":"enforce"}}'
            )
        with self.assertRaises(PrGuardConfigError):
            load_pr_guard_config(
                '{"schema":"pr-guard/v1","a38":{"enforce":["feat/*"],'
                '"exclude":[],"default":"enforce"}}'
            )
        with self.assertRaises(PrGuardConfigError):
            load_pr_guard_config(
                '{"schema":"pr-guard/v1","a38":{"enforce":["develop","develop"],'
                '"exclude":[],"default":"enforce"}}'
            )

    def test_readme_only_omit_rejected_without_independent_files(self) -> None:
        fake = FakeAPI()
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(readme_only={"omit_jobs": ["pytest"]})
        ).encode()
        fake.add_author_report(
            _report_comment(
                result="not_applicable",
                exit_code=0,
                readme_only=True,
                duration_s=0.0,
            ),
            updated_at="2026-09-05T12:00:00Z",
            cid=301,
        )
        fake.pull_files = []
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertTrue(
            any("not independently confirmed" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_readme_only_omit_accepted_when_files_confirm(self) -> None:
        fake = FakeAPI()
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(readme_only={"omit_jobs": ["pytest"]})
        ).encode()
        fake.add_author_report(
            _report_comment(
                result="not_applicable",
                exit_code=0,
                readme_only=True,
                duration_s=0.0,
                changed_paths=["README.md"],
            ),
            updated_at="2026-09-05T12:00:00Z",
            cid=302,
        )
        fake.pull_files = [{"filename": "README.md", "status": "modified"}]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")

    def test_markdown_only_waives_author_report(self) -> None:
        fake = FakeAPI()
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertTrue(result.write_ready)
        self.assertEqual(result.write_ready_reason, "markdown-only change set")
        self.assertIn("optional for this markdown-only waiver", result.comment_body)

    def test_draft_markdown_only_posts_pass_without_report(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.draft)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertTrue(result.write_ready)
        self.assertEqual(result.write_ready_reason, "markdown-only change set")
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        self.assertEqual(
            matching[0].get("description"),
            "pass: markdown-only change set; A38 report not required",
        )
        self.assertIn("Draft instructions", result.comment_body)
        self.assertIn(
            "Please follow the steps in the [A38 quality rules]",
            result.comment_body,
        )
        self.assertNotIn("optional for this markdown-only waiver", result.comment_body)
        self.assertNotIn(
            "author local-CI report not required because every changed "
            "path is a markdown file",
            result.comment_body,
        )

    def test_draft_markdown_only_missing_review_omits_success(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.draft)
        self.assertFalse(result.review_ok)
        self.assertFalse(result.ok)
        self.assertNotEqual(result.status, "pass")
        self.assertFalse(result.hard_fail)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertFalse(matching)
        self.assertIn(
            "Please follow the steps in the [A38 quality rules]",
            result.comment_body,
        )
        self.assertNotIn("optional for this markdown-only waiver", result.comment_body)
        self.assertTrue(any(w == "status:skipped:draft" for w in result.writes))

    def test_draft_markdown_missing_review_replaces_leftover_success(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        enforce = status_context_enforce("develop")
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "success",
                "description": "pass: markdown-only change set; A38 report not required",
                "context": enforce,
            },
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.review_ok)
        self.assertFalse(result.hard_fail)
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue(
            (matching[0].get("description") or "").startswith("review_fail:")
        )
        self.assertIn("review completion comment missing", matching[0]["description"])
        self.assertIn(
            "Please follow the steps in the [A38 quality rules]",
            result.comment_body,
        )

    def test_draft_missing_review_does_not_clear_hard_fail_status(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        enforce = status_context_enforce("develop")
        fake.statuses.insert(
            0,
            {
                "id": 1,
                "sha": HEAD,
                "state": "failure",
                "description": "hard_fail: PR body: generated-with banner",
                "context": enforce,
            },
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.review_ok)
        self.assertFalse(result.hard_fail)
        self.assertTrue(any(w == "status:skipped:draft" for w in result.writes))
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue((matching[0].get("description") or "").startswith("hard_fail:"))

    def test_ready_review_failure_posts_review_fail_status(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.pull_files = [{"filename": "app.py", "status": "modified"}]
        fake.add_author_report(
            _report_comment(changed_paths=["app.py"]),
            updated_at="2026-09-05T12:00:00Z",
            cid=401,
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.draft)
        self.assertFalse(result.review_ok)
        self.assertFalse(result.hard_fail)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        desc = matching[0].get("description") or ""
        self.assertTrue(desc.startswith("review_fail:"))
        self.assertFalse(desc.startswith("hard_fail:"))

    def test_ready_review_fail_then_draft_valid_review_clears(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.pull_files = [{"filename": "app.py", "status": "modified"}]
        fake.add_author_report(
            _report_comment(changed_paths=["app.py"]),
            updated_at="2026-09-05T12:00:00Z",
            cid=402,
        )
        first = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(first.draft)
        self.assertFalse(first.review_ok)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue(
            (matching[0].get("description") or "").startswith("review_fail:")
        )
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.satisfy_review = True
        second = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(second.draft)
        self.assertTrue(second.review_ok)
        self.assertFalse(second.hard_fail)
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        self.assertIn("omitted until Ready", matching[0].get("description") or "")

    def _later_author_note(self) -> dict[str, Any]:
        return {
            "id": 9_000_000_001,
            "created_at": "2100-01-01T00:00:00Z",
            "updated_at": "2100-01-01T00:00:00Z",
            "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
            "body": "A later note without the review block.",
        }

    def test_later_author_note_does_not_block_ready_success(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=320
        )
        fake.append_author_comment_on_read = (2, self._later_author_note())
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.review_ok, msg=result.review_reasons)
        self.assertTrue(result.ok, msg=result.reasons)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        self.assertFalse(
            (matching[0].get("description") or "").startswith("review_fail:")
        )

    def test_declaration_gone_before_ready_success_posts_review_fail(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review_until_read = 1
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=321
        )
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.review_ok)
        self.assertIn("review completion comment missing", result.review_reasons)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "failure")
        self.assertTrue(
            (matching[0].get("description") or "").startswith("review_fail:")
        )
        self.assertTrue(all(s.get("state") != "success" for s in matching), msg=matching)

    def test_draft_later_author_note_still_posts_waiver_success(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        fake.append_author_comment_on_read = (2, self._later_author_note())
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.review_ok, msg=result.review_reasons)
        self.assertTrue(result.ok, msg=result.reasons)
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        self.assertIn("markdown-only", matching[0].get("description") or "")

    def test_draft_declaration_gone_before_publish_posts_no_success(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review_until_read = 1
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.review_ok)
        self.assertIn(
            "Please follow the steps in the [A38 quality rules]",
            result.comment_body,
        )
        enforce = status_context_enforce("develop")
        self.assertFalse(
            any(
                s.get("context") == enforce and s.get("state") == "success"
                for s in fake.statuses
            )
        )

    def test_observe_draft_missing_review_keeps_short_greeting(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(mode="observe")
        ).encode()
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertFalse(result.review_ok)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertEqual(result.mode, "observe")
        self.assertIn(
            "Please follow the steps in the [A38 quality rules]",
            result.comment_body,
        )
        self.assertNotIn("optional for this markdown-only waiver", result.comment_body)
        observe = status_context_observe("develop")
        matching = [s for s in fake.statuses if s.get("context") == observe]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        enforce = status_context_enforce("develop")
        self.assertFalse(any(s.get("context") == enforce for s in fake.statuses))

    def test_observe_missing_review_stays_advisory(self) -> None:
        fake = FakeAPI()
        fake.satisfy_review = False
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(mode="observe")
        ).encode()
        fake.add_author_report(
            _report_comment(), updated_at="2026-09-05T12:00:00Z", cid=311
        )
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.review_ok)
        self.assertEqual(result.mode, "observe")
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")

    def test_empty_pull_files_do_not_waive_for_markdown(self) -> None:
        fake = FakeAPI()
        fake.pull_files = []
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertFalse(result.write_ready)
        self.assertTrue(
            any("no author local-CI report" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_mixed_files_do_not_waive_for_markdown(self) -> None:
        fake = FakeAPI()
        fake.pull_files = [
            {"filename": "docs/guide.md", "status": "modified"},
            {"filename": "app.py", "status": "modified"},
        ]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertFalse(result.write_ready)

    def test_markdown_only_does_not_waive_policy_failure(self) -> None:
        fake = FakeAPI()
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        fake.files[(BASE, ".github/a38.json")] = b'{"schema":"nope"}'
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertTrue(
            result.status in {"not_configured", "invalid_policy", "fail"}
            or any("maintainer config" in r for r in result.reasons),
            msg=(result.status, result.reasons),
        )

    def test_markdown_only_omit_rejected_without_independent_files(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(
                result="not_applicable",
                exit_code=0,
                markdown_only=True,
                duration_s=0.0,
            ),
            updated_at="2026-09-05T12:00:00Z",
            cid=303,
        )
        fake.pull_files = []
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertTrue(
            any(
                "markdown-only omission is not independently confirmed" in r
                for r in result.reasons
            ),
            msg=result.reasons,
        )

    def test_pass_report_without_outcome_lines_fails(self) -> None:
        fake = FakeAPI()
        fake.pull_files = [{"filename": "app.py", "status": "modified"}]
        fake.add_author_report(
            _report_comment(include_outcome=False),
            updated_at="2026-09-05T12:00:00Z",
            cid=305,
        )
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertIn(
            "report outcome does not match the pull request",
            result.reasons,
        )

    def test_markdown_only_omit_accepted_when_files_confirm(self) -> None:
        fake = FakeAPI()
        fake.add_author_report(
            _report_comment(
                result="not_applicable",
                exit_code=0,
                markdown_only=True,
                duration_s=0.0,
                changed_paths=["docs/guide.md"],
            ),
            updated_at="2026-09-05T12:00:00Z",
            cid=304,
        )
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")

    def test_guard_docs_keeps_guard_workflow_bytes_changed_without_approval(self) -> None:
        fake = FakeAPI()
        _install_guard_workflow(fake, changed=True)
        fake.pull_files = [
            {"filename": GUARD_WORKFLOW_PATH, "status": "modified"},
            {"filename": "docs/ci-runners.md", "status": "modified"},
        ]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "fail")
        self.assertIn(
            f"{GUARD_WORKFLOW_PATH} bytes changed vs base; "
            "a maintainer must approve the current head",
            result.reasons,
        )

    def test_guard_docs_with_maintainer_approval_waives_author_report(self) -> None:
        fake = FakeAPI()
        _install_guard_workflow(fake, changed=True)
        _add_maintainer_approval(fake)
        fake.pull_files = [
            {"filename": GUARD_WORKFLOW_PATH, "status": "modified"},
            {"filename": "docs/ci-runners.md", "status": "modified"},
        ]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertTrue(result.write_ready)
        self.assertEqual(result.write_ready_reason, "guard-docs change set")
        self.assertIn("optional for this guard-docs waiver", result.comment_body)
        self.assertIn(
            "author local-CI report not required because the change set is "
            "markdown files and/or .github/workflows/a38-guard.yml.",
            result.comment_body,
        )

    def test_guard_docs_plus_source_does_not_waive_and_keeps_bytes_changed(self) -> None:
        fake = FakeAPI()
        _install_guard_workflow(fake, changed=True)
        fake.pull_files = [
            {"filename": GUARD_WORKFLOW_PATH, "status": "modified"},
            {"filename": "docs/ci-runners.md", "status": "modified"},
            {"filename": "app.py", "status": "modified"},
        ]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertFalse(result.write_ready)
        self.assertTrue(
            any("a38-guard.yml bytes changed" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_draft_guard_docs_posts_pass_without_report(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        _install_guard_workflow(fake, changed=True)
        _add_maintainer_approval(fake)
        fake.pull_files = [
            {"filename": GUARD_WORKFLOW_PATH, "status": "modified"},
            {"filename": "docs/ci-runners.md", "status": "modified"},
        ]
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.draft)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertTrue(result.write_ready)
        self.assertEqual(result.write_ready_reason, "guard-docs change set")
        self.assertFalse(any(w == "status:skipped:draft" for w in result.writes))
        enforce = status_context_enforce("develop")
        matching = [s for s in fake.statuses if s.get("context") == enforce]
        self.assertTrue(matching)
        self.assertEqual(matching[0]["state"], "success")
        self.assertEqual(
            matching[0].get("description"),
            "pass: guard-docs change set; A38 report not required",
        )
        self.assertIn("Draft instructions", result.comment_body)
        self.assertIn(
            "Please follow the steps in the [A38 quality rules]",
            result.comment_body,
        )
        self.assertNotIn("optional for this guard-docs waiver", result.comment_body)
        self.assertNotIn(
            "author local-CI report not required because the change set is "
            "markdown files and/or .github/workflows/a38-guard.yml.",
            result.comment_body,
        )

    def test_draft_guard_docs_posts_no_status_until_a_maintainer_approves(self) -> None:
        fake = FakeAPI()
        fake.pull = fake._pull(HEAD, BASE, draft=True)
        _install_guard_workflow(fake, changed=True)
        fake.pull_files = [
            {"filename": GUARD_WORKFLOW_PATH, "status": "modified"},
            {"filename": "docs/ci-runners.md", "status": "modified"},
        ]
        blocked = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(blocked.draft)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "fail")
        self.assertEqual(
            blocked.reasons,
            [
                f"{GUARD_WORKFLOW_PATH} bytes changed vs base; "
                "a maintainer must approve the current head"
            ],
        )
        self.assertIn("status:skipped:draft", blocked.writes)
        self.assertTrue(
            any(w.startswith("comment:approval:create:") for w in blocked.writes),
            msg=blocked.writes,
        )
        self.assertEqual(fake.statuses, [])
        _add_maintainer_approval(fake)
        result = reconcile_pull(fake.api(), REPO, 1, dry_run=False, publish=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertTrue(
            any(w.startswith("comment:approval:delete:") for w in result.writes),
            msg=result.writes,
        )
        self.assertEqual(
            [(s["context"], s["state"], s["description"]) for s in fake.statuses],
            [
                (
                    status_context_enforce("develop"),
                    "success",
                    "pass: guard-docs change set; A38 report not required",
                )
            ],
        )

    def test_other_workflow_bytes_changed_with_markdown_still_fails(self) -> None:
        fake = FakeAPI()
        fake.pull_files = [
            {"filename": "docs/guide.md", "status": "modified"},
            {"filename": ".github/workflows/test.yml", "status": "modified"},
        ]
        fake.files[(HEAD, ".github/workflows/test.yml")] = (
            _workflow_yaml(["pytest"]) + b"\n# changed\n"
        )
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertTrue(any("bytes changed" in r for r in result.reasons))
        self.assertFalse(result.write_ready)

    def test_guard_workflow_alone_needs_maintainer_approval(self) -> None:
        fake = FakeAPI()
        _install_guard_workflow(fake, changed=True)
        fake.pull_files = [{"filename": GUARD_WORKFLOW_PATH, "status": "modified"}]
        blocked = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "fail")
        self.assertTrue(
            any("a38-guard.yml bytes changed" in r for r in blocked.reasons),
            msg=blocked.reasons,
        )
        _add_maintainer_approval(fake)
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(result.ok, msg=result.reasons)
        self.assertEqual(result.status, "pass")
        self.assertEqual(result.write_ready_reason, "guard-docs change set")

    def test_markdown_only_does_not_skip_guard_workflow_bytes_changed(self) -> None:
        fake = FakeAPI()
        _install_guard_workflow(fake, changed=True)
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any("a38-guard.yml bytes changed" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_second_github_listing_keeps_guard_workflow_bytes_changed(self) -> None:
        fake = FakeAPI()
        _install_guard_workflow(fake, changed=True)
        markdown_files = [{"filename": "docs/guide.md", "status": "modified"}]
        later_files = [
            {"filename": "docs/guide.md", "status": "modified"},
            {"filename": GUARD_WORKFLOW_PATH, "status": "modified"},
        ]
        fake.pull_files = list(markdown_files)
        orig = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            result = orig(method, url, body)
            if url.startswith("https://api.github.com"):
                path_only = url[len("https://api.github.com") :].split("?", 1)[0]
            else:
                path_only = url.split("?", 1)[0]
            if method.upper() == "GET" and path_only.endswith("/pulls/1/files"):
                fake.pull_files = list(later_files)
            return result

        fake.request_fn = request_fn  # type: ignore[method-assign]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any("a38-guard.yml bytes changed" in r for r in result.reasons),
            msg=result.reasons,
        )
        self.assertEqual(result.write_ready_reason, "markdown-only change set")


def _api_path(url: str) -> str:
    if url.startswith("https://api.github.com"):
        url = url[len("https://api.github.com") :]
    return url.split("?", 1)[0]


def _git_blob_sha(raw: bytes) -> str:
    return hashlib.sha1(
        b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw
    ).hexdigest()


class A38MergeBaseApprovalTests(unittest.TestCase):
    def test_stale_branch_base_only_workflow_change_needs_no_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/workflows/test.yml"
        wf = _workflow_yaml(["pytest"])
        fake.files[(HEAD, path)] = wf
        fake.files[(MERGE_BASE, path)] = wf
        fake.files[(BASE, path)] = wf + b"\n# base change\n"
        fake.tree_paths[MERGE_BASE] = [path]
        fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(
            any("bytes changed" in reason for reason in result.reasons),
            msg=result.reasons,
        )
        self.assertIsNone(a38_guard.build_approval_comment(result))

    def test_pull_request_workflow_change_on_stale_branch_needs_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/workflows/test.yml"
        wf = _workflow_yaml(["pytest"])
        fake.files[(MERGE_BASE, path)] = wf
        fake.files[(BASE, path)] = wf
        fake.files[(HEAD, path)] = wf + b"\n# pull request change\n"
        fake.tree_paths[MERGE_BASE] = [path]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any(f"{path} bytes changed vs base" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_both_sides_changing_the_workflow_needs_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/workflows/test.yml"
        wf = _workflow_yaml(["pytest"])
        fake.files[(MERGE_BASE, path)] = wf
        fake.files[(BASE, path)] = wf + b"\n# base change\n"
        fake.files[(HEAD, path)] = wf + b"\n# pull request change\n"
        fake.tree_paths[MERGE_BASE] = [path]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any(f"{path} bytes changed vs base" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_workflow_added_by_pull_request_needs_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/workflows/extra.yml"
        fake.files[(HEAD, path)] = _workflow_yaml(["pytest"])
        fake.tree_paths[HEAD] = list(fake.tree_paths[HEAD]) + [path]
        fake.tree_paths[MERGE_BASE] = []
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any(f"{path} bytes changed vs base" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_workflow_deleted_by_pull_request_needs_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/workflows/test.yml"
        fake.files[(MERGE_BASE, path)] = _workflow_yaml(["pytest"])
        fake.tree_paths[MERGE_BASE] = [path]
        fake.tree_paths[HEAD] = [
            item for item in fake.tree_paths[HEAD] if item != path
        ]
        fake.files.pop((HEAD, path), None)
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any(f"{path} bytes changed vs base" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_unknown_merge_base_keeps_strict_base_comparison(self) -> None:
        fake = FakeAPI()
        # No compare route answer: fetch_merge_base returns None.
        path = ".github/workflows/test.yml"
        wf = _workflow_yaml(["pytest"])
        fake.files[(HEAD, path)] = wf
        fake.files[(BASE, path)] = wf + b"\n# base change\n"
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any(f"{path} bytes changed vs base" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_pr_guard_config_changed_only_on_base_needs_no_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/pr-guard.json"
        head_config = json.dumps(_pr_guard_config()).encode()
        base_config = json.dumps(_pr_guard_config(default="exclude")).encode()
        fake.files[(HEAD, path)] = head_config
        fake.files[(MERGE_BASE, path)] = head_config
        fake.files[(BASE, path)] = base_config
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(
            any("pr-guard.json bytes changed" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_pr_guard_config_changed_by_pull_request_needs_approval(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/pr-guard.json"
        base_config = json.dumps(_pr_guard_config()).encode()
        head_config = json.dumps(
            _pr_guard_config(enforce=["integration"])
        ).encode()
        fake.files[(HEAD, path)] = head_config
        fake.files[(MERGE_BASE, path)] = base_config
        fake.files[(BASE, path)] = base_config
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any("pr-guard.json bytes changed" in r for r in result.reasons),
            msg=result.reasons,
        )

    def test_fetch_merge_base_returns_sha(self) -> None:
        urls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return 200, {"merge_base_commit": {"sha": MERGE_BASE}}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        self.assertEqual(fetch_merge_base(api, REPO, BASE, HEAD), MERGE_BASE)
        self.assertEqual(len(urls), 1)
        self.assertIn(f"/compare/{BASE}...{HEAD}", urls[0])

    def test_fetch_merge_base_returns_none_for_404_and_422(self) -> None:
        for status in (404, 422):
            with self.subTest(status=status):
                def request_fn(
                    method: str,
                    url: str,
                    body: bytes | None = None,
                    *,
                    _status: int = status,
                ) -> tuple[int, Any, dict[str, str]]:
                    return _status, {"message": "unavailable"}, {}

                api = GitHubApi(
                    "t", request_fn=request_fn, sleep_fn=lambda _s: None
                )
                self.assertIsNone(fetch_merge_base(api, REPO, BASE, HEAD))

    def test_fetch_merge_base_raises_on_other_status(self) -> None:
        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            return 500, {"message": "boom"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        with self.assertRaises(GuardError):
            fetch_merge_base(api, REPO, BASE, HEAD)

    def test_fetch_merge_base_raises_on_malformed_sha(self) -> None:
        for payload in (
            {},
            {"merge_base_commit": {}},
            {"merge_base_commit": {"sha": "not-a-sha"}},
        ):
            with self.subTest(payload=payload):
                def request_fn(
                    method: str,
                    url: str,
                    body: bytes | None = None,
                    *,
                    _payload: Any = payload,
                ) -> tuple[int, Any, dict[str, str]]:
                    return 200, _payload, {}

                api = GitHubApi(
                    "t", request_fn=request_fn, sleep_fn=lambda _s: None
                )
                with self.assertRaises(GuardError):
                    fetch_merge_base(api, REPO, BASE, HEAD)

    def test_fetch_merge_base_equal_shas_skips_the_request(self) -> None:
        urls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return 404, {"message": "Not Found"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        self.assertEqual(fetch_merge_base(api, REPO, BASE, BASE), BASE)
        self.assertEqual(urls, [])

    def test_merge_base_tree_is_not_read_when_no_workflow_differs(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/workflows/test.yml"
        fake.files[(MERGE_BASE, path)] = _workflow_yaml(["pytest"])
        fake.tree_paths[MERGE_BASE] = [path]
        fake.files[(HEAD, ".github/pr-guard.json")] = json.dumps(
            _pr_guard_config()
        ).encode()
        fake.files[(MERGE_BASE, ".github/pr-guard.json")] = json.dumps(
            _pr_guard_config()
        ).encode()
        fake.files[(BASE, ".github/pr-guard.json")] = json.dumps(
            _pr_guard_config(default="exclude")
        ).encode()
        urls: list[str] = []
        orig = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return orig(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertTrue(
            any(f"/compare/{BASE}...{HEAD}" in url for url in urls),
            msg=urls,
        )
        self.assertFalse(
            any(f"/git/trees/{MERGE_BASE}" in url for url in urls),
            msg=urls,
        )

    def test_second_changed_workflow_reuses_the_merge_base_tree(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        first = ".github/workflows/extra.yml"
        second = ".github/workflows/test.yml"
        wf = _workflow_yaml(["pytest"])
        for path in (first, second):
            fake.files[(MERGE_BASE, path)] = wf
            fake.files[(BASE, path)] = wf
            fake.files[(HEAD, path)] = wf + b"\n# pull request change\n"
        for sha in (HEAD, BASE, MERGE_BASE):
            fake.tree_paths[sha] = [first, second]
        fake.files[(BASE, ".github/a38.json")] = json.dumps(
            _policy(
                exclusions=[
                    {"workflow": first, "job": "pytest", "reason": "second copy of the suite"}
                ]
            )
        ).encode()
        urls: list[str] = []
        orig = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return orig(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        for path in (first, second):
            self.assertIn(
                f"{path} bytes changed vs base; a maintainer must approve the current head",
                result.reasons,
            )
        self.assertEqual(
            len([url for url in urls if f"/git/trees/{MERGE_BASE}" in url]),
            1,
            msg=urls,
        )

    def test_invalid_head_workflow_is_a_problem_beside_its_bytes_change(self) -> None:
        fake = FakeAPI()
        path = ".github/workflows/test.yml"
        fake.files[(HEAD, path)] = b"name: test\non: [push]\njobs: []\n"
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertIn(f"{path} jobs must be a mapping", result.reasons)
        self.assertIn(
            f"{path} bytes changed vs base; a maintainer must approve the current head",
            result.reasons,
        )
        self.assertIn(
            "policy classifies workflow jobs absent from the current head",
            result.reasons,
        )

    def test_invalid_base_policy_still_compares_pr_guard_config_with_the_merge_base(self) -> None:
        fake = FakeAPI()
        fake.merge_base = MERGE_BASE
        path = ".github/pr-guard.json"
        base_config = json.dumps(_pr_guard_config()).encode()
        fake.files[(BASE, ".github/a38.json")] = b'{"schema":"nope"}'
        fake.files[(HEAD, path)] = json.dumps(
            _pr_guard_config(enforce=["integration"])
        ).encode()
        fake.files[(MERGE_BASE, path)] = base_config
        fake.files[(BASE, path)] = base_config
        urls: list[str] = []
        orig = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return orig(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        result = assess_pull(fake.api(), REPO, 1, dry_run=True)
        self.assertFalse(result.ok)
        self.assertTrue(
            any("maintainer config error" in r for r in result.reasons),
            msg=result.reasons,
        )
        # Without a readable policy no workflow is compared, so the merge base
        # serves only the pr-guard.json comparison.
        self.assertTrue(
            any(MERGE_BASE in url and "pr-guard.json" in url for url in urls),
            msg=urls,
        )
        self.assertFalse(
            any(f"/git/trees/{MERGE_BASE}" in url for url in urls),
            msg=urls,
        )

    def test_open_snapshot_without_default_branch_fails_closed(self) -> None:
        from dataclasses import replace

        fake = FakeAPI()
        api = fake.api()
        snapshot = replace(a38_guard.fetch_pull(api, REPO, 1), default_branch="")
        with self.assertRaisesRegex(
            GuardError, "pull repository default_branch missing or invalid"
        ):
            assess_pull(api, REPO, 1, pull=snapshot)


class A38WorkflowInventoryTests(unittest.TestCase):
    def _blob_fixture(
        self,
        *,
        head: dict[str, str],
        base: dict[str, str],
        raw_by_sha: dict[str, bytes],
        graphql: Any,
        calls: list[tuple[str, str, dict[str, Any] | None]],
    ) -> GitHubApi:
        for sha in raw_by_sha:
            a38_guard._blob_cache.pop(sha, None)
            self.addCleanup(a38_guard._blob_cache.pop, sha, None)

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            method_u = method.upper()
            path = _api_path(url)
            payload = json.loads(body.decode("utf-8")) if body is not None else None
            calls.append((method_u, path, payload))
            if method_u == "GET" and path == f"/repos/{REPO}/git/trees/{HEAD}":
                return 200, {
                    "truncated": False,
                    "tree": [
                        {"path": item, "type": "blob", "sha": sha}
                        for item, sha in head.items()
                    ],
                }, {}
            if method_u == "GET" and path == f"/repos/{REPO}/git/trees/{BASE}":
                return 200, {
                    "truncated": False,
                    "tree": [
                        {"path": item, "type": "blob", "sha": sha}
                        for item, sha in base.items()
                    ],
                }, {}
            if method_u == "POST" and path == "/graphql":
                if isinstance(graphql, BaseException):
                    raise graphql
                if callable(graphql):
                    return graphql(payload)
                return graphql
            prefix = f"/repos/{REPO}/git/blobs/"
            if method_u == "GET" and path.startswith(prefix):
                sha = path.removeprefix(prefix)
                raw = raw_by_sha[sha]
                return 200, {
                    "sha": sha,
                    "encoding": "base64",
                    "content": base64.b64encode(raw).decode("ascii"),
                }, {}
            return 404, {"message": f"unhandled {url}"}, {}

        return GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)

    @staticmethod
    def _verified_graphql(
        raw_by_sha: dict[str, bytes],
        overrides: dict[str, Any] | None = None,
    ) -> Any:
        replacements = overrides or {}

        def response(
            payload: dict[str, Any],
        ) -> tuple[int, Any, dict[str, str]]:
            variables = payload["variables"]
            blobs: dict[str, Any] = {}
            index = 0
            while f"oid{index}" in variables:
                sha = variables[f"oid{index}"]
                blobs[f"b{index}"] = replacements.get(
                    sha,
                    {
                        "oid": sha,
                        "text": raw_by_sha[sha].decode("utf-8"),
                        "isBinary": False,
                        "isTruncated": False,
                    },
                )
                index += 1
            return 200, {"data": {"repository": blobs}}, {}

        return response

    def test_three_level_tree_without_recursive(self) -> None:
        commit = "d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1"
        github = "e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1e1"
        workflows = "f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1"
        blob = "b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1"
        urls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            path_only = _api_path(url)
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/trees/{commit}":
                return 200, {
                    "truncated": False,
                    "tree": [
                        {"path": "README.md", "type": "blob", "sha": "a" * 40},
                        {"path": ".github", "type": "tree", "sha": github},
                    ],
                }, {}
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/trees/{github}":
                return 200, {
                    "truncated": False,
                    "tree": [
                        {"path": "workflows", "type": "tree", "sha": workflows},
                    ],
                }, {}
            if (
                method.upper() == "GET"
                and path_only == f"/repos/{REPO}/git/trees/{workflows}"
            ):
                return 200, {
                    "truncated": False,
                    "tree": [
                        {"path": "ci.yml", "type": "blob", "sha": blob},
                    ],
                }, {}
            return 404, {"message": f"unhandled {url}"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        got = workflow_blobs_at(api, REPO, commit)
        self.assertEqual(got, {".github/workflows/ci.yml": blob})
        self.assertEqual(
            list_workflow_paths(api, REPO, commit), [".github/workflows/ci.yml"]
        )
        self.assertFalse(any("recursive=1" in url for url in urls))

    def test_truncated_on_each_tree_stage(self) -> None:
        commit = "d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2d2"
        github = "e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2"
        workflows = "f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2"
        blob = "b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2"
        ci_blob = {"path": "ci.yml", "type": "blob", "sha": blob}

        for stage in (1, 2, 3):
            with self.subTest(stage=stage):

                def request_fn(
                    method: str,
                    url: str,
                    body: bytes | None = None,
                    *,
                    _stage: int = stage,
                ) -> tuple[int, Any, dict[str, str]]:
                    path_only = _api_path(url)
                    if (
                        method.upper() == "GET"
                        and path_only == f"/repos/{REPO}/git/trees/{commit}"
                    ):
                        if _stage == 1:
                            return 200, {
                                "truncated": True,
                                "tree": [
                                    {
                                        "path": ".github/workflows/ci.yml",
                                        "type": "blob",
                                        "sha": blob,
                                    },
                                    {
                                        "path": ".github",
                                        "type": "tree",
                                        "sha": github,
                                    },
                                ],
                            }, {}
                        return 200, {
                            "truncated": False,
                            "tree": [
                                {"path": ".github", "type": "tree", "sha": github},
                            ],
                        }, {}
                    if (
                        method.upper() == "GET"
                        and path_only == f"/repos/{REPO}/git/trees/{github}"
                    ):
                        if _stage == 2:
                            return 200, {
                                "truncated": True,
                                "tree": [
                                    {
                                        "path": "workflows",
                                        "type": "tree",
                                        "sha": workflows,
                                    },
                                    ci_blob,
                                ],
                            }, {}
                        return 200, {
                            "truncated": False,
                            "tree": [
                                {
                                    "path": "workflows",
                                    "type": "tree",
                                    "sha": workflows,
                                },
                            ],
                        }, {}
                    if (
                        method.upper() == "GET"
                        and path_only == f"/repos/{REPO}/git/trees/{workflows}"
                    ):
                        return 200, {"truncated": True, "tree": [ci_blob]}, {}
                    return 404, {"message": f"unhandled {url}"}, {}

                api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
                with self.assertRaisesRegex(GuardError, "truncated"):
                    workflow_blobs_at(api, REPO, commit)

    def test_commit_tree_without_github_dir_is_empty(self) -> None:
        commit = "d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3"

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            path_only = _api_path(url)
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/trees/{commit}":
                return 200, {
                    "truncated": False,
                    "tree": [{"path": "README.md", "type": "blob", "sha": "a" * 40}],
                }, {}
            return 404, {"message": f"unhandled {url}"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        self.assertEqual(workflow_blobs_at(api, REPO, commit), {})

    def test_github_tree_followup_404_is_guard_error(self) -> None:
        commit = "d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4"
        github = "e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4"

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            path_only = _api_path(url)
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/trees/{commit}":
                return 200, {
                    "truncated": False,
                    "tree": [{"path": ".github", "type": "tree", "sha": github}],
                }, {}
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/trees/{github}":
                return 404, {"message": "Not Found"}, {}
            return 404, {"message": f"unhandled {url}"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        with self.assertRaises(GuardError):
            workflow_blobs_at(api, REPO, commit)

    def test_inventory_blob_404_fails_closed(self) -> None:
        blob = "b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5"

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            path_only = _api_path(url)
            if method.upper() == "GET" and path_only in {
                f"/repos/{REPO}/git/trees/{HEAD}",
                f"/repos/{REPO}/git/trees/{BASE}",
            }:
                return 200, {
                    "truncated": False,
                    "tree": [
                        {
                            "path": ".github/workflows/ci.yml",
                            "type": "blob",
                            "sha": blob,
                        }
                    ],
                }, {}
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/blobs/{blob}":
                return 404, {"message": "Not Found"}, {}
            return 404, {"message": f"unhandled {url}"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        with self.assertRaises(GuardError):
            check_workflows_against_policy(
                api,
                REPO,
                head_sha=HEAD,
                base_sha=BASE,
                policy={"jobs": [], "exclusions": []},
                allow_changes=False,
            )

    def test_same_blob_sha_downloads_once_without_bytes_changed(self) -> None:
        blob = "b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6"
        content = b"jobs:\n  test: {}\n"
        payload = {
            "sha": blob,
            "encoding": "base64",
            "content": base64.b64encode(content).decode("ascii"),
        }
        urls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            path_only = _api_path(url)
            if method.upper() == "GET" and path_only in {
                f"/repos/{REPO}/git/trees/{HEAD}",
                f"/repos/{REPO}/git/trees/{BASE}",
            }:
                return 200, {
                    "truncated": False,
                    "tree": [
                        {
                            "path": ".github/workflows/ci.yml",
                            "type": "blob",
                            "sha": blob,
                        }
                    ],
                }, {}
            if method.upper() == "GET" and path_only == f"/repos/{REPO}/git/blobs/{blob}":
                return 200, payload, {}
            return 404, {"message": f"unhandled {url}"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        problems = check_workflows_against_policy(
            api,
            REPO,
            head_sha=HEAD,
            base_sha=BASE,
            policy={
                "jobs": [{"workflow": ".github/workflows/ci.yml", "job": "test"}],
                "exclusions": [],
            },
            allow_changes=False,
        )
        blob_calls = [url for url in urls if f"/git/blobs/{blob}" in _api_path(url)]
        self.assertEqual(len(blob_calls), 1)
        self.assertFalse(any("bytes changed" in item for item in problems))
        self.assertFalse(any("/contents/" in url for url in urls))

    def test_verified_graphql_prefetch_matches_rest_only_problems(self) -> None:
        head_raw = {
            ".github/workflows/alpha.yml": b"jobs:\n  alpha: {}\n",
            ".github/workflows/beta.yml": b"jobs:\n  beta: {}\n",
            ".github/workflows/gamma.yml": b"jobs:\n  extra: {}\n",
        }
        base_raw = {
            path: raw.replace(b"{}", b"{timeout-minutes: 1}")
            for path, raw in head_raw.items()
        }
        head = {path: _git_blob_sha(raw) for path, raw in head_raw.items()}
        base = {path: _git_blob_sha(raw) for path, raw in base_raw.items()}
        raw_by_sha = {
            **{sha: head_raw[path] for path, sha in head.items()},
            **{sha: base_raw[path] for path, sha in base.items()},
        }
        policy = {
            "jobs": [
                {"workflow": path, "job": path.rsplit("/", 1)[1].split(".")[0]}
                for path in list(head)[:2]
            ],
            "exclusions": [],
        }

        rest_calls: list[tuple[str, str, dict[str, Any] | None]] = []
        rest_api = self._blob_fixture(
            head=head,
            base=base,
            raw_by_sha=raw_by_sha,
            graphql=(404, {"message": "not found"}, {}),
            calls=rest_calls,
        )
        rest_problems = check_workflows_against_policy(
            rest_api, REPO, head_sha=HEAD, base_sha=BASE, policy=policy
        )
        for sha in raw_by_sha:
            a38_guard._blob_cache.pop(sha, None)

        graphql_calls: list[tuple[str, str, dict[str, Any] | None]] = []
        graphql_api = self._blob_fixture(
            head=head,
            base=base,
            raw_by_sha=raw_by_sha,
            graphql=self._verified_graphql(raw_by_sha),
            calls=graphql_calls,
        )
        graphql_problems = check_workflows_against_policy(
            graphql_api, REPO, head_sha=HEAD, base_sha=BASE, policy=policy
        )
        self.assertEqual(graphql_problems, rest_problems)
        self.assertEqual(
            len([call for call in graphql_calls if call[1] == "/graphql"]), 1
        )
        self.assertFalse(any("/git/blobs/" in call[1] for call in graphql_calls))

    def test_unverified_graphql_blobs_fall_back_individually(self) -> None:
        raws = {
            name: f"jobs:\n  {name}: {{}}\n".encode("utf-8")
            for name in ("verified", "wrong", "missing", "truncated")
        }
        head = {
            f".github/workflows/{name}.yml": _git_blob_sha(raw)
            for name, raw in raws.items()
        }
        raw_by_sha = {head[path]: raws[path.rsplit("/", 1)[1][:-4]] for path in head}
        wrong_sha = head[".github/workflows/wrong.yml"]
        missing_sha = head[".github/workflows/missing.yml"]
        truncated_sha = head[".github/workflows/truncated.yml"]
        overrides = {
            wrong_sha: {
                "oid": wrong_sha,
                "text": "jobs:\n  different: {}\n",
                "isBinary": False,
                "isTruncated": False,
            },
            missing_sha: None,
            truncated_sha: {
                "oid": truncated_sha,
                "text": raws["truncated"].decode("utf-8"),
                "isBinary": False,
                "isTruncated": True,
            },
        }
        calls: list[tuple[str, str, dict[str, Any] | None]] = []
        api = self._blob_fixture(
            head=head,
            base={},
            raw_by_sha=raw_by_sha,
            graphql=self._verified_graphql(raw_by_sha, overrides),
            calls=calls,
        )
        check_workflows_against_policy(
            api, REPO, head_sha=HEAD, base_sha=BASE, policy={"jobs": [], "exclusions": []}
        )
        blob_calls = [call[1] for call in calls if "/git/blobs/" in call[1]]
        self.assertEqual(
            sorted(blob_calls),
            sorted(
                f"/repos/{REPO}/git/blobs/{sha}"
                for sha in (wrong_sha, missing_sha, truncated_sha)
            ),
        )

    def test_graphql_prefetch_failures_preserve_rest_result(self) -> None:
        raw = b"jobs:\n  fallback: {}\n"
        sha = _git_blob_sha(raw)
        head = {".github/workflows/fallback.yml": sha}
        raw_by_sha = {sha: raw}
        rest_calls: list[tuple[str, str, dict[str, Any] | None]] = []
        rest_api = self._blob_fixture(
            head=head,
            base={},
            raw_by_sha=raw_by_sha,
            graphql=(404, {"message": "not found"}, {}),
            calls=rest_calls,
        )
        expected = check_workflows_against_policy(
            rest_api,
            REPO,
            head_sha=HEAD,
            base_sha=BASE,
            policy={"jobs": [], "exclusions": []},
        )
        cases = (
            ("http", (502, {"message": "bad gateway"}, {})),
            ("body", (200, ["not", "a", "mapping"], {})),
            ("exception", OSError("graphql unavailable")),
        )
        for name, graphql in cases:
            with self.subTest(name=name):
                calls: list[tuple[str, str, dict[str, Any] | None]] = []
                api = self._blob_fixture(
                    head=head,
                    base={},
                    raw_by_sha=raw_by_sha,
                    graphql=graphql,
                    calls=calls,
                )
                result = check_workflows_against_policy(
                    api,
                    REPO,
                    head_sha=HEAD,
                    base_sha=BASE,
                    policy={"jobs": [], "exclusions": []},
                )
                self.assertEqual(result, expected)
                self.assertEqual(
                    [call[1] for call in calls if "/git/blobs/" in call[1]],
                    [f"/repos/{REPO}/git/blobs/{sha}"],
                )

    def test_graphql_pool_primary_limit_falls_back_to_rest(self) -> None:
        head_raw = b"jobs:\n  head: {}\n"
        base_raw = b"jobs:\n  base: {}\n"
        head_sha = _git_blob_sha(head_raw)
        base_sha = _git_blob_sha(base_raw)
        head = {".github/workflows/head.yml": head_sha}
        base = {".github/workflows/base.yml": base_sha}
        raw_by_sha = {head_sha: head_raw, base_sha: base_raw}
        rest_calls: list[tuple[str, str, dict[str, Any] | None]] = []
        rest_api = self._blob_fixture(
            head=head,
            base=base,
            raw_by_sha=raw_by_sha,
            graphql=(404, {"message": "not found"}, {}),
            calls=rest_calls,
        )
        expected = check_workflows_against_policy(
            rest_api,
            REPO,
            head_sha=HEAD,
            base_sha=BASE,
            policy={"jobs": [], "exclusions": []},
        )
        calls: list[tuple[str, str, dict[str, Any] | None]] = []
        api = self._blob_fixture(
            head=head,
            base=base,
            raw_by_sha=raw_by_sha,
            graphql=(
                403,
                {"message": "API rate limit exceeded"},
                {
                    "x-ratelimit-remaining": "0",
                    "x-ratelimit-reset": str(_RESET),
                    "x-ratelimit-resource": "graphql",
                },
            ),
            calls=calls,
        )
        result = check_workflows_against_policy(
            api,
            REPO,
            head_sha=HEAD,
            base_sha=BASE,
            policy={"jobs": [], "exclusions": []},
        )
        self.assertEqual(result, expected)
        self.assertEqual(
            sorted(call[1] for call in calls if "/git/blobs/" in call[1]),
            sorted(
                (
                    f"/repos/{REPO}/git/blobs/{head_sha}",
                    f"/repos/{REPO}/git/blobs/{base_sha}",
                )
            ),
        )
        later = f"/repos/{REPO}/issues/1"
        self.assertEqual(api.get_optional(later)[0], 404)
        self.assertEqual(calls[-1][:2], ("GET", later))

    def test_graphql_primary_limit_without_noncore_resource_stops_run(self) -> None:
        raw = b"jobs:\n  limited: {}\n"
        sha = _git_blob_sha(raw)
        for resource in (None, " core "):
            with self.subTest(resource=resource):
                headers = {
                    "x-ratelimit-remaining": "0",
                    "x-ratelimit-reset": str(_RESET),
                }
                if resource is not None:
                    headers["x-ratelimit-resource"] = resource
                calls: list[tuple[str, str, dict[str, Any] | None]] = []
                api = self._blob_fixture(
                    head={".github/workflows/limited.yml": sha},
                    base={},
                    raw_by_sha={sha: raw},
                    graphql=(
                        403,
                        {"message": "API rate limit exceeded"},
                        headers,
                    ),
                    calls=calls,
                )
                with self.assertRaises(RateLimitError):
                    check_workflows_against_policy(
                        api,
                        REPO,
                        head_sha=HEAD,
                        base_sha=BASE,
                        policy={"jobs": [], "exclusions": []},
                    )
                self.assertFalse(any("/git/blobs/" in call[1] for call in calls))

    def test_graphql_prefetch_chunks_and_passes_oids_as_variables(self) -> None:
        raw_by_sha = {
            _git_blob_sha(f"blob {index}".encode("utf-8")): f"blob {index}".encode("utf-8")
            for index in range(51)
        }
        for sha in raw_by_sha:
            a38_guard._blob_cache.pop(sha, None)
            self.addCleanup(a38_guard._blob_cache.pop, sha, None)
        payloads: list[dict[str, Any]] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            self.assertEqual(method, "POST")
            self.assertEqual(_api_path(url), "/graphql")
            payload = json.loads(body.decode("utf-8"))
            payloads.append(payload)
            return self._verified_graphql(raw_by_sha)(payload)

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        a38_guard._prefetch_git_blobs(api, REPO, set(raw_by_sha))
        self.assertEqual(len(payloads), 2)
        self.assertEqual(
            sorted(
                len(
                    [
                        key
                        for key in payload["variables"]
                        if key.startswith("oid")
                    ]
                )
                for payload in payloads
            ),
            [1, 50],
        )
        self.assertEqual(
            sorted(
                value
                for payload in payloads
                for key, value in payload["variables"].items()
                if key.startswith("oid")
            ),
            sorted(raw_by_sha),
        )
        for payload in payloads:
            self.assertEqual(payload["variables"]["owner"], "example")
            self.assertEqual(payload["variables"]["name"], "public-app")
            self.assertFalse(any(sha in payload["query"] for sha in raw_by_sha))

    def test_graphql_alias_cannot_substitute_a_different_blob(self) -> None:
        raw_x = b"jobs:\n  expected: {}\n"
        raw_y = b"jobs:\n  substituted: {}\n"
        sha_x = _git_blob_sha(raw_x)
        sha_y = _git_blob_sha(raw_y)
        calls: list[tuple[str, str, dict[str, Any] | None]] = []
        api = self._blob_fixture(
            head={".github/workflows/expected.yml": sha_x},
            base={},
            raw_by_sha={sha_x: raw_x, sha_y: raw_y},
            graphql=self._verified_graphql(
                {sha_x: raw_x, sha_y: raw_y},
                {
                    sha_x: {
                        "oid": sha_y,
                        "text": raw_y.decode("utf-8"),
                        "isBinary": False,
                        "isTruncated": False,
                    }
                },
            ),
            calls=calls,
        )
        a38_guard._prefetch_git_blobs(api, REPO, {sha_x})
        self.assertNotIn(sha_x, a38_guard._blob_cache)
        self.assertNotIn(sha_y, a38_guard._blob_cache)
        self.assertEqual(a38_guard._fetch_git_blob(api, REPO, sha_x), raw_x)
        self.assertEqual(
            [call[1] for call in calls if "/git/blobs/" in call[1]],
            [f"/repos/{REPO}/git/blobs/{sha_x}"],
        )
        self.assertNotIn(sha_y, a38_guard._blob_cache)

    def test_graphql_utf8_hashing_preserves_non_ascii_crlf_and_bom(self) -> None:
        raw_by_path = {
            ".github/workflows/non-ascii.yml": "jobs:\n  café: {}\n".encode("utf-8"),
            ".github/workflows/crlf.yml": b"jobs:\r\n  windows: {}\r\n",
            ".github/workflows/bom.yml": b"\xef\xbb\xbfjobs:\n  bom: {}\n",
        }
        head = {path: _git_blob_sha(raw) for path, raw in raw_by_path.items()}
        raw_by_sha = {head[path]: raw for path, raw in raw_by_path.items()}
        calls: list[tuple[str, str, dict[str, Any] | None]] = []
        api = self._blob_fixture(
            head=head,
            base={},
            raw_by_sha=raw_by_sha,
            graphql=self._verified_graphql(raw_by_sha),
            calls=calls,
        )
        check_workflows_against_policy(
            api, REPO, head_sha=HEAD, base_sha=BASE, policy={"jobs": [], "exclusions": []}
        )
        self.assertFalse(any("/git/blobs/" in call[1] for call in calls))
        self.assertEqual(
            {sha: a38_guard._blob_cache[sha] for sha in raw_by_sha}, raw_by_sha
        )

    def test_oversize_and_unencodable_graphql_text_use_rest(self) -> None:
        surrogate_raw = b"jobs:\n  surrogate: {}\n"
        oversize_raw = b"x" * (a38_guard.MAX_FILE_BYTES + 1)
        surrogate_sha = _git_blob_sha(surrogate_raw)
        oversize_sha = _git_blob_sha(oversize_raw)
        head = {
            ".github/workflows/a-surrogate.yml": surrogate_sha,
            ".github/workflows/z-oversize.yml": oversize_sha,
        }
        raw_by_sha = {surrogate_sha: surrogate_raw, oversize_sha: oversize_raw}
        overrides = {
            surrogate_sha: {
                "oid": surrogate_sha,
                "text": "\ud800",
                "isBinary": False,
                "isTruncated": False,
            }
        }
        calls: list[tuple[str, str, dict[str, Any] | None]] = []
        api = self._blob_fixture(
            head=head,
            base={},
            raw_by_sha=raw_by_sha,
            graphql=self._verified_graphql(raw_by_sha, overrides),
            calls=calls,
        )
        a38_guard._prefetch_git_blobs(api, REPO, {surrogate_sha, oversize_sha})
        self.assertNotIn(surrogate_sha, a38_guard._blob_cache)
        self.assertNotIn(oversize_sha, a38_guard._blob_cache)
        self.assertEqual(
            a38_guard._fetch_git_blob(api, REPO, surrogate_sha), surrogate_raw
        )
        with self.assertRaises(GuardError) as caught:
            a38_guard._fetch_git_blob(api, REPO, oversize_sha)
        self.assertEqual(str(caught.exception), "repository file exceeds size limit")
        self.assertEqual(
            [call[1] for call in calls if "/git/blobs/" in call[1]],
            [
                f"/repos/{REPO}/git/blobs/{surrogate_sha}",
                f"/repos/{REPO}/git/blobs/{oversize_sha}",
            ],
        )
        self.assertNotIn(oversize_sha, a38_guard._blob_cache)

    def test_ordinary_403_does_not_sleep_rate_limit_403_retries_once(self) -> None:
        slept: list[float] = []
        denied_calls: list[str] = []

        def denied_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            denied_calls.append(url)
            return 403, {"message": "denied"}, {}

        denied_api = GitHubApi(
            "t", request_fn=denied_fn, sleep_fn=lambda seconds: slept.append(seconds)
        )
        with self.assertRaisesRegex(GuardError, "denied"):
            denied_api.get_json(f"/repos/{REPO}/git/trees/{HEAD}")
        self.assertEqual(slept, [])

        slept_rl: list[float] = []
        rl_calls: list[str] = []
        ok_payload = {"ok": True}

        def rate_limit_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            rl_calls.append(url)
            if len(rl_calls) == 1:
                return 403, {"message": "secondary rate limit"}, {"retry-after": "1"}
            return 200, ok_payload, {}

        rl_api = GitHubApi(
            "t",
            request_fn=rate_limit_fn,
            sleep_fn=lambda seconds: slept_rl.append(seconds),
        )
        self.assertEqual(rl_api.get_json(f"/repos/{REPO}/git/trees/{HEAD}"), ok_payload)
        self.assertEqual(len(slept_rl), 1)
        self.assertIn(slept_rl[0], (1, 1.0))
        self.assertEqual(len(rl_calls), 2)


def _workflow_run_payload(
    *,
    action: str = "completed",
    path: str | None = ".github/workflows/ci.yml",
    head_sha: str | None = HEAD,
    pull_requests: list[Any] | None = None,
    repo: str = REPO,
    omit_path: bool = False,
    head_branch: str | None = None,
    head_repo_full_name: str | None = None,
) -> dict[str, Any]:
    run: dict[str, Any] = {
        "pull_requests": pull_requests if pull_requests is not None else [{"number": 99}],
    }
    if not omit_path:
        run["path"] = path
    if head_sha is not None:
        run["head_sha"] = head_sha
    if head_branch is not None:
        run["head_branch"] = head_branch
    if head_repo_full_name is not None:
        run["head_repository"] = {"full_name": head_repo_full_name}
    return {
        "action": action,
        "workflow_run": run,
        "repository": {"full_name": repo},
    }


def _stub_reconcile(calls: list[tuple[str, int]]):
    def fake_reconcile(api: Any, repo: str, number: int, **kwargs: Any) -> Assessment:
        calls.append((repo, number))
        return Assessment(ok=True, status="pass", repo=repo, pr=number)

    return fake_reconcile


class A38GuardWorkflowRunTests(unittest.TestCase):
    def test_completed_uses_commit_pulls_not_event_pull_requests(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "open"}]
        payload = _workflow_run_payload(pull_requests=[{"number": 99}])
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            result = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=payload,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [(REPO, 1)])
        self.assertIsInstance(result, Assessment)
        assert isinstance(result, Assessment)
        self.assertEqual(result.pr, 1)

    def test_closed_only_is_ignored(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "closed"}]
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            out = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(),
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [])
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "ignored")
        self.assertIn("ignored workflow_run with no open pull request", out["reasons"])

    def test_guard_workflow_completion_is_ignored_without_api(self) -> None:
        fake = FakeAPI()
        urls: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return inner(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            out = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(path=GUARD_WORKFLOW_PATH),
                dry_run=False,
                publish=True,
            )
        self.assertEqual(urls, [])
        self.assertEqual(calls, [])
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "ignored")
        self.assertIn(
            "ignored guard workflow completion (loop prevention)", out["reasons"]
        )

    def test_requested_action_is_ignored(self) -> None:
        fake = FakeAPI()
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            out = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(action="requested"),
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [])
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "ignored")
        self.assertIn("ignored workflow_run action 'requested'", out["reasons"])

    def test_head_sha_not_lowercase_40_hex(self) -> None:
        fake = FakeAPI()
        with self.assertRaisesRegex(GuardError, "head_sha"):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(head_sha="abc"),
                dry_run=False,
                publish=True,
            )

    def test_missing_path(self) -> None:
        fake = FakeAPI()
        with self.assertRaisesRegex(GuardError, "path"):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(omit_path=True),
                dry_run=False,
                publish=True,
            )

    def test_pull_list_entry_not_object(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = ["not-an-object"]
        with self.assertRaises(GuardError):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(),
                dry_run=False,
                publish=True,
            )

    def test_open_entry_state_missing(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1}]
        with self.assertRaises(GuardError):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(),
                dry_run=False,
                publish=True,
            )

    def test_two_open_isolates_error_and_main_exits_one(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [
            {"number": 2, "state": "open"},
            {"number": 1, "state": "open"},
        ]
        payload = _workflow_run_payload()
        calls: list[int] = []

        def fake_reconcile(api: Any, repo: str, number: int, **kwargs: Any) -> Assessment:
            calls.append(number)
            if number == 1:
                raise GuardError("boom")
            return Assessment(ok=True, status="pass", repo=repo, pr=number)

        with mock.patch.object(a38_guard, "reconcile_pull", side_effect=fake_reconcile):
            out = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=payload,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [1, 2])
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "error")
        self.assertFalse(out["ok"])

        buf = io.StringIO()
        with mock.patch.object(
            a38_guard, "_load_event", return_value=("workflow_run", payload)
        ), mock.patch.object(
            a38_guard, "reconcile_event", return_value=out
        ), mock.patch("sys.stdout", buf):
            code = main(
                ["reconcile"],
                env={"GH_TOKEN": "fake"},
                api=fake.api(),
            )
        self.assertEqual(code, 1)

    def test_repo_mismatch(self) -> None:
        fake = FakeAPI()
        with self.assertRaisesRegex(GuardError, "event repository does not match --repo"):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(repo="someone/else"),
                repo=REPO,
                dry_run=False,
                publish=True,
            )

    def test_pr_not_in_open_set(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "open"}]
        with self.assertRaisesRegex(
            GuardError, "event pull request does not match --pr"
        ):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(),
                pr=99,
                dry_run=False,
                publish=True,
            )

    def test_pr_equal_to_only_open_number(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "open"}]
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            result = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(),
                pr=1,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [(REPO, 1)])
        self.assertIsInstance(result, Assessment)

    def test_fork_head_resolves_open_pull_when_commit_list_is_empty(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = []
        fake.head_pulls = [{"number": 1}]
        fake.open_pulls = []
        payload = _workflow_run_payload(
            head_branch="topic",
            head_repo_full_name="contributor/public-app",
        )
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            result = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=payload,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [(REPO, 1)])
        self.assertIsInstance(result, Assessment)
        assert isinstance(result, Assessment)
        self.assertEqual(result.pr, 1)

    def test_overlapping_head_and_commit_pulls_reconcile_once(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "open"}]
        fake.head_pulls = [{"number": 1}]
        fake.open_pulls = []
        payload = _workflow_run_payload(
            head_branch="topic",
            head_repo_full_name="contributor/public-app",
        )
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=payload,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls, [(REPO, 1)])

    def test_distinct_head_and_commit_pulls_are_both_reconciled(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "open"}]
        fake.head_pulls = [{"number": 2, "state": "open"}]
        fake.open_pulls = []
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(
                    head_branch="topic",
                    head_repo_full_name="contributor/public-app",
                ),
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [(REPO, 1), (REPO, 2)])

    def test_empty_head_and_commit_pulls_are_ignored(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = []
        fake.head_pulls = []
        fake.open_pulls = []
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            out = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(
                    head_branch="topic",
                    head_repo_full_name="contributor/public-app",
                ),
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [])
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "ignored")
        self.assertIn("ignored workflow_run with no open pull request", out["reasons"])

    def test_absent_head_fields_use_commit_pulls(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = [{"number": 1, "state": "open"}]
        payload = _workflow_run_payload()
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            result = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=payload,
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [(REPO, 1)])
        self.assertIsInstance(result, Assessment)
        assert isinstance(result, Assessment)
        self.assertEqual(result.pr, 1)

    def test_malformed_head_branch_makes_no_head_request(self) -> None:
        # `&` is NOT here: it is valid in a Git ref and percent-encoding keeps it from
        # adding a query parameter, so rejecting it would skip a real fork branch.
        for branch in (
            "a" * 256,
            "feature/../escape",
            "trailing.",
            "has space",
            "tilde~name",
            ".leading",
            "ends/",
            "caret^name",
        ):
            fake = FakeAPI()
            urls: list[str] = []
            inner = fake.request_fn

            def request_fn(
                method: str, url: str, body: bytes | None = None
            ) -> tuple[int, Any, dict[str, str]]:
                urls.append(url)
                return inner(method, url, body)

            fake.request_fn = request_fn  # type: ignore[method-assign]
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(
                    head_branch=branch,
                    head_repo_full_name="contributor/public-app",
                ),
                dry_run=False,
                publish=True,
            )
            self.assertFalse(any("head=" in url for url in urls))

    def test_punctuation_in_a_head_branch_is_encoded_not_rejected(self) -> None:
        # Valid Git ref names that an ASCII allow-list dropped: a leading underscore and
        # an ampersand. Encoding with safe="" is what keeps them out of the query grammar.
        for branch in ("_topic", "fix/a&b=c", "release+1"):
            with self.subTest(branch=branch):
                fake = FakeAPI()
                urls: list[str] = []
                inner = fake.request_fn

                def request_fn(
                    method: str, url: str, body: bytes | None = None
                ) -> tuple[int, Any, dict[str, str]]:
                    urls.append(url)
                    return inner(method, url, body)

                fake.request_fn = request_fn  # type: ignore[method-assign]
                reconcile_event(
                    fake.api(),
                    event_name="workflow_run",
                    payload=_workflow_run_payload(
                        head_branch=branch,
                        head_repo_full_name="contributor/public-app",
                    ),
                    dry_run=False,
                    publish=True,
                )
                encoded = quote(branch, safe="")
                self.assertTrue(
                    any(f"head=contributor:{encoded}" in url for url in urls),
                    f"no head lookup for {branch!r}",
                )
                # `_topic` encodes to itself, so only assert the difference where there is one.
                if encoded != branch:
                    self.assertFalse(
                        any(f"head=contributor:{branch}" in url for url in urls)
                    )

    def test_long_valid_head_branch_still_resolves(self) -> None:
        # A valid branch past the 75-character status-context bound must still be looked
        # up; rejecting it skipped exactly the fork pull request this lookup is for.
        branch = "feature/" + "a" * 120
        fake = FakeAPI()
        urls: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return inner(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        reconcile_event(
            fake.api(),
            event_name="workflow_run",
            payload=_workflow_run_payload(
                head_branch=branch,
                head_repo_full_name="contributor/public-app",
            ),
            dry_run=False,
            publish=True,
        )
        self.assertTrue(
            any(f"head=contributor:{quote(branch, safe='')}" in url for url in urls)
        )

    def test_slash_in_head_branch_is_percent_encoded(self) -> None:
        fake = FakeAPI()
        urls: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            urls.append(url)
            return inner(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        reconcile_event(
            fake.api(),
            event_name="workflow_run",
            payload=_workflow_run_payload(
                head_branch="feat/some-topic",
                head_repo_full_name="contributor/public-app",
            ),
            dry_run=False,
            publish=True,
        )
        head_urls = [url for url in urls if "head=" in url]
        self.assertEqual(len(head_urls), 1)
        after = head_urls[0].split("head=", 1)[1]
        self.assertIn("feat%2Fsome-topic", after)
        self.assertNotIn("/", after)

    def test_head_pull_list_entry_not_object(self) -> None:
        fake = FakeAPI()
        fake.head_pulls = ["not-an-object"]
        fake.open_pulls = []
        with self.assertRaisesRegex(GuardError, "not an object"):
            reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(
                    head_branch="topic",
                    head_repo_full_name="contributor/public-app",
                ),
                dry_run=False,
                publish=True,
            )

    def test_head_pull_number_not_a_positive_integer(self) -> None:
        # `True` is here because `bool` subclasses `int`: an `isinstance` check accepts it and
        # then `/pulls/True` is requested instead of the shape error.
        for number in ("1", True, 0, -1, 1.0, None):
            with self.subTest(number=number):
                fake = FakeAPI()
                fake.head_pulls = [{"number": number, "state": "open"}]
                fake.open_pulls = []
                with self.assertRaisesRegex(GuardError, "not a positive integer"):
                    reconcile_event(
                        fake.api(),
                        event_name="workflow_run",
                        payload=_workflow_run_payload(
                            head_branch="topic",
                            head_repo_full_name="contributor/public-app",
                        ),
                        dry_run=False,
                        publish=True,
                    )

    def test_head_pull_with_closed_state_is_skipped(self) -> None:
        fake = FakeAPI()
        fake.commit_pulls = []
        fake.head_pulls = [{"number": 1, "state": "closed"}]
        fake.open_pulls = []
        calls: list[tuple[str, int]] = []
        with mock.patch.object(
            a38_guard, "reconcile_pull", side_effect=_stub_reconcile(calls)
        ):
            out = reconcile_event(
                fake.api(),
                event_name="workflow_run",
                payload=_workflow_run_payload(
                    head_branch="topic",
                    head_repo_full_name="contributor/public-app",
                ),
                dry_run=False,
                publish=True,
            )
        self.assertEqual(calls, [])
        assert isinstance(out, dict)
        self.assertEqual(out["status"], "ignored")
        self.assertIn("ignored workflow_run with no open pull request", out["reasons"])

    def test_example_workflow_contains_workflow_run_trigger(self) -> None:
        text = (
            Path(__file__).resolve().parents[1] / "examples" / "a38-guard.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("workflow_run:", text)
        self.assertIn("types: [completed]", text)
        # ADR-902: the release signal; an adopter adds its light workflows, the schedule reconciles the rest
        self.assertIn('workflows: ["a38 pr event"]', text)
        self.assertIn("cron: '17,47 * * * *'", text)
        # this repository removed its own copy: the approval gate judges A38 here (ADR-871 section 7 phase 3)
        installed = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "a38-guard.yml"
        self.assertFalse(installed.exists())
        self.assertNotIn("pull_request_target:", text)
        self.assertIn("a38-pr-guard-sweep-", text)
        self.assertIn("github.event.workflow_run.head_repository.full_name", text)
        self.assertIn("cancel-in-progress: false", text)
        self.assertNotIn("actions/checkout", text)


_RESET = 1_700_003_600
_NOW = 1_700_000_000


def _utc_text(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_hm(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%H:%M")


def _run_guard(
    argv: list[str], api: GitHubApi | None, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
        code = main(argv, env={} if env is None else env, api=api)
    return code, stdout.getvalue(), stderr.getvalue()


class A38GuardRateLimitTests(unittest.TestCase):
    def _limited(
        self,
        status: int,
        body: dict[str, Any],
        headers: dict[str, str],
        *,
        calls: list[str] | None = None,
    ) -> GitHubApi:
        seen = calls if calls is not None else []

        def request_fn(
            method: str, url: str, body_bytes: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            seen.append(url)
            return status, body, headers

        return GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)

    def test_primary_limit_is_not_retried_and_blocks_later_requests(self) -> None:
        calls: list[str] = []
        api = self._limited(
            403,
            {"message": "API rate limit exceeded"},
            {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(_RESET),
            },
            calls=calls,
        )
        with self.assertRaises(RateLimitError) as caught:
            api.get_json(f"/repos/{REPO}/pulls/1")
        self.assertNotIn("denied", str(caught.exception))
        self.assertEqual(caught.exception.retry_epoch, _RESET)
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", str(caught.exception))
        self.assertEqual(len(calls), 1)
        with self.assertRaises(RateLimitError):
            api.get_optional(f"/repos/{REPO}/issues/1/comments")
        with self.assertRaises(RateLimitError):
            api.paginate(f"/repos/{REPO}/issues/1/comments")
        self.assertEqual(len(calls), 1)

    def test_out_of_range_reset_is_latched_without_later_request(self) -> None:
        calls: list[str] = []
        api = self._limited(
            403,
            {"message": "API rate limit exceeded"},
            {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": "1" + "0" * 400,
            },
            calls=calls,
        )
        with self.assertRaises(RateLimitError) as caught:
            api.get_json(f"/repos/{REPO}/pulls/1")
        self.assertIsNone(caught.exception.retry_at)
        self.assertIsNone(caught.exception.retry_epoch)
        with self.assertRaises(RateLimitError) as latched:
            api.request(
                "POST",
                f"/repos/{REPO}/statuses/{HEAD}",
                body={"state": "error"},
                retry=False,
            )
        self.assertIs(latched.exception, caught.exception)
        self.assertEqual(len(calls), 1)

    def test_invalid_reset_falls_back_to_valid_retry_after(self) -> None:
        retry_at, epoch = a38_guard._rate_limit_deadline(
            {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": "1" + "0" * 400,
                "retry-after": "30",
            },
            now=_NOW + 0.25,
        )
        self.assertEqual(epoch, _NOW + 31)
        self.assertEqual(retry_at, datetime.fromtimestamp(_NOW + 31, tz=timezone.utc))

    def test_fractional_retry_after_gives_no_time(self) -> None:
        # The sleep reads retry-after as whole seconds only; the lift time
        # must not read the same header differently.
        self.assertEqual(
            a38_guard._rate_limit_deadline({"retry-after": "1.5"}, now=_NOW),
            (None, None),
        )

    def test_primary_write_is_not_retried_or_reported_as_denied(self) -> None:
        calls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            calls.append(url)
            return 403, {"message": "API rate limit exceeded"}, {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(_RESET),
            }

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        with self.assertRaises(RateLimitError) as caught:
            api.request(
                "POST",
                f"/repos/{REPO}/statuses/{HEAD}",
                body={"state": "success", "context": "A38 / report (develop)"},
                retry=False,
            )
        self.assertNotIn("denied", str(caught.exception))
        self.assertEqual(len(calls), 1)
        with self.assertRaises(RateLimitError):
            api.request(
                "POST",
                "/graphql",
                body={"query": "mutation { markPullRequestReadyForReview }"},
                retry=False,
            )
        self.assertEqual(calls, [f"https://api.github.com/repos/{REPO}/statuses/{HEAD}"])

    def test_get_optional_and_paginate_raise_rate_limit(self) -> None:
        headers = {
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": str(_RESET),
        }
        for call in (
            lambda api: api.get_optional(f"/repos/{REPO}/contents/README.md"),
            lambda api: api.paginate(f"/repos/{REPO}/pulls/1/reviews"),
        ):
            api = self._limited(429, {"message": "rate limit"}, headers)
            with self.assertRaises(RateLimitError) as caught:
                call(api)
            self.assertNotIn("denied", str(caught.exception))
            self.assertEqual(api.request_count, 1)

    def test_secondary_limit_retries_then_stops(self) -> None:
        calls: list[str] = []
        slept: list[float] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            calls.append(url)
            return 429, {"message": "secondary rate limit"}, {"retry-after": "120"}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=slept.append)
        with mock.patch("agent_cli.a38_guard.time.time", return_value=_NOW + 0.25):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), a38_guard.GET_RETRIES)
        self.assertEqual(slept, [60, 60])
        payload = json.loads(stdout)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(payload["retry_epoch"], _NOW + 121)
        self.assertEqual(payload["retry_at"], _utc_text(_NOW + 121))
        self.assertIn(f"rate limited until {_utc_hm(_NOW + 121)} UTC", stderr)
        self.assertIn(f"requests={a38_guard.GET_RETRIES}", stderr)
        self.assertIn("api cost", stderr)

    def test_huge_retry_after_is_latched_without_later_request(self) -> None:
        calls: list[str] = []
        api = self._limited(
            429,
            {"message": "secondary rate limit"},
            {"retry-after": "1" + "0" * 400},
            calls=calls,
        )
        with self.assertRaises(RateLimitError) as caught:
            api.get_json(f"/repos/{REPO}/pulls/1")
        self.assertIsNone(caught.exception.retry_at)
        self.assertIsNone(caught.exception.retry_epoch)
        self.assertEqual(len(calls), a38_guard.GET_RETRIES)
        with self.assertRaises(RateLimitError) as latched:
            api.get_optional(f"/repos/{REPO}/issues/1/comments")
        self.assertIs(latched.exception, caught.exception)
        self.assertEqual(len(calls), a38_guard.GET_RETRIES)

    def test_message_only_rate_limit_is_not_authorisation(self) -> None:
        calls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            calls.append(url)
            return 403, {"message": "You have exceeded a secondary rate limit"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        with self.assertRaises(RateLimitError) as caught:
            api.get_json(f"/repos/{REPO}/pulls/1")
        self.assertNotIn("denied", str(caught.exception))
        self.assertIsNone(caught.exception.retry_at)
        self.assertEqual(len(calls), a38_guard.GET_RETRIES)

    def test_main_reports_rate_limit_without_retry_time(self) -> None:
        api = self._limited(
            403,
            {"message": "You have exceeded a secondary rate limit"},
            {},
        )
        code, stdout, stderr = _run_guard(
            ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
            api,
            env={"GH_TOKEN": "fake"},
        )
        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertIsNone(payload["retry_at"])
        self.assertIn("a38-guard: rate limited\n", stderr)
        self.assertNotIn("rate limited until", stderr)

    def test_authorisation_403_is_unchanged(self) -> None:
        calls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            calls.append(url)
            return 403, {"message": "Resource not accessible by integration"}, {
                "x-ratelimit-used": "10",
                "x-ratelimit-remaining": "4990",
                "x-ratelimit-limit": "5000",
                "x-ratelimit-reset": str(_RESET),
            }

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        code, stdout, stderr = _run_guard(
            ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
            api,
            env={"GH_TOKEN": "fake"},
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn(
            "GitHub API denied (403) for /repos/example/public-app/pulls/1: "
            "Resource not accessible by integration",
            stderr,
        )
        self.assertNotIn("rate limited", stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn("requests=1", stderr)
        self.assertIn("families=pulls:1", stderr)
        self.assertIn(
            "pool_first=x-ratelimit-used=10,x-ratelimit-remaining=4990,"
            "x-ratelimit-limit=5000,x-ratelimit-reset=1700003600",
            stderr,
        )
        self.assertIn("api cost", stderr)

    def test_authorisation_401_with_remaining_zero_is_not_a_rate_limit(self) -> None:
        calls: list[str] = []
        api = self._limited(
            401,
            {"message": "Bad credentials"},
            {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(_RESET)},
            calls=calls,
        )
        with self.assertRaises(GuardError) as caught:
            api.get_json(f"/repos/{REPO}/pulls/1")
        self.assertNotIsInstance(caught.exception, RateLimitError)
        self.assertIn("GitHub API denied (401)", str(caught.exception))
        self.assertEqual(len(calls), 1)

    def test_shared_rate_limit_type_is_recognized_by_helper_modules(self) -> None:
        self.assertIs(RateLimitError, a38_errors.RateLimitError)
        exc = a38_errors.RateLimitError(
            "rate limited", retry_at=None, retry_epoch=None
        )
        with self.assertRaises(RateLimitError) as review_caught:
            a38_review._reraise_rate_limit(exc)
        self.assertIs(review_caught.exception, exc)

        api = mock.Mock()
        api.paginate.side_effect = exc
        with self.assertRaises(RateLimitError) as files_caught:
            readme_only.list_pull_files(api, REPO, 1)
        self.assertIs(files_caught.exception, exc)

    def test_module_main_reports_helper_rate_limit(self) -> None:
        limited = a38_errors.RateLimitError(
            "GitHub API rate limited while draining held runs",
            retry_at=datetime.fromtimestamp(_RESET, tz=timezone.utc),
            retry_epoch=_RESET,
        )
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"[]"
        response.headers = {"content-type": "application/json"}
        response.status = 200
        opener = mock.Mock()
        opener.open.return_value = response
        stdout = io.StringIO()
        stderr = io.StringIO()
        argv = [
            "agent_cli.a38_guard",
            "reconcile",
            "--repo",
            REPO,
            "--all-open",
        ]

        with mock.patch(
            "urllib.request.build_opener", return_value=opener
        ), mock.patch.object(
            held_run_drain, "drain_held_runs", side_effect=limited
        ), mock.patch.object(
            sys, "argv", argv
        ), mock.patch.dict(
            os.environ, {"GH_TOKEN": "fake"}, clear=True
        ), mock.patch(
            "sys.stdout", stdout
        ), mock.patch(
            "sys.stderr", stderr
        ):
            with self.assertRaises(SystemExit) as caught:
                runpy.run_module(
                    "agent_cli.a38_guard", run_name="__main__", alter_sys=True
                )

        self.assertEqual(caught.exception.code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(payload["retry_epoch"], _RESET)
        self.assertEqual(payload["results"], [])
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr.getvalue())
        opener.open.assert_called_once()

    def test_foreign_rate_limit_class_name_is_not_recognized(self) -> None:
        foreign_base = type("RateLimitError", (RuntimeError,), {})
        foreign_sub = type("WrappedRateLimit", (foreign_base,), {})
        # The class itself carries the name, and so does only a base class.
        for foreign_type in (foreign_base, foreign_sub):
            with self.subTest(foreign_type=foreign_type.__name__):
                limited = foreign_type("rate limited from another module")
                limited.retry_at = datetime.fromtimestamp(_RESET, tz=timezone.utc)
                limited.retry_epoch = _RESET
                limited.results = None
                limited.completed = None

                self.assertFalse(a38_errors.is_rate_limit_error(limited))
                with mock.patch.object(a38_guard, "reconcile_pull", side_effect=limited):
                    with self.assertRaises(foreign_type):
                        _run_guard(
                            ["reconcile", "--repo", REPO, "--pr", "1"],
                            FakeAPI().api(),
                        )

    def test_rate_limited_status_invalidation_keeps_the_original_error(self) -> None:
        api = self._limited(
            403,
            {"message": "API rate limit exceeded"},
            {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(_RESET),
            },
        )
        pull = a38_guard.PullSnapshot(
            repo=REPO,
            number=1,
            state="open",
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
            private=False,
            author_id=AUTHOR_ID,
            author_login="author",
        )
        with mock.patch.object(
            a38_guard, "fetch_pull", return_value=pull
        ), mock.patch.object(
            a38_guard, "assess_pull", side_effect=GuardError("assessment failed")
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 1)
        self.assertNotIn('"rate_limited"', stdout)
        self.assertIn("assessment failed", stderr)
        self.assertIn(
            "could not invalidate prior status "
            f"(rate limited until {_utc_hm(_RESET)} UTC)",
            stderr,
        )
        self.assertEqual(api.request_count, 1)

    def test_sweep_with_blocked_invalidation_does_not_end_green(self) -> None:
        api = self._limited(
            403,
            {"message": "API rate limit exceeded"},
            {
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(_RESET),
            },
        )

        def pull(_api: GitHubApi, repo: str, number: int) -> Any:
            return a38_guard.PullSnapshot(
                repo=repo,
                number=number,
                state="open",
                head_sha=HEAD,
                base_sha=BASE,
                base_ref="develop",
                private=False,
                author_id=AUTHOR_ID,
                author_login="author",
            )

        def drain(client: GitHubApi, repo: str, *, dry_run: bool) -> dict[str, Any]:
            client.get_json(f"/repos/{repo}/actions/runs")
            return {}

        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1, 2]
        ), mock.patch.object(
            a38_guard, "fetch_pull", side_effect=pull
        ), mock.patch.object(
            a38_guard, "assess_pull", side_effect=GuardError("assessment failed")
        ), mock.patch.object(
            held_run_drain, "drain_held_runs", side_effect=drain
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 1)
        self.assertIn(
            "could not invalidate prior status "
            f"(rate limited until {_utc_hm(_RESET)} UTC)",
            stderr,
        )
        self.assertEqual(api.request_count, 1)

    def test_primary_limit_exits_zero_without_success_writes(self) -> None:
        fake = FakeAPI()
        calls: list[tuple[str, str]] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            calls.append((method.upper(), url.split("?", 1)[0]))
            path = url.split("?", 1)[0]
            if method.upper() == "GET" and path.endswith(f"/repos/{REPO}/pulls/1"):
                return 403, {"message": "API rate limit exceeded"}, {
                    "x-ratelimit-remaining": "0",
                    "x-ratelimit-reset": str(_RESET),
                }
            return inner(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        code, stdout, stderr = _run_guard(
            ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
            fake.api(),
            env={"GH_TOKEN": "fake"},
        )
        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(payload["repo"], REPO)
        self.assertEqual(payload["pr"], 1)
        self.assertEqual(payload["retry_at"], _utc_text(_RESET))
        self.assertEqual(payload["retry_epoch"], _RESET)
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr)
        self.assertIn("requests=1", stderr)
        self.assertIn("families=pulls:1", stderr)
        self.assertIn("x-ratelimit-remaining=0", stderr)
        self.assertNotIn("x-ratelimit-used=", stderr)
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.statuses, [])
        self.assertFalse(any(method == "POST" for method, _url in calls))
        self.assertFalse(any("graphql" in url or "/approve" in url for _method, url in calls))

    def test_sweep_stops_at_primary_limit(self) -> None:
        fake = FakeAPI()
        fake.open_pulls = [1, 2]
        calls: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            path = url.split("?", 1)[0]
            calls.append(path)
            if method.upper() == "GET" and path.endswith(f"/repos/{REPO}/pulls/1"):
                return 403, {"message": "API rate limit exceeded"}, {
                    "x-ratelimit-remaining": "0",
                    "x-ratelimit-reset": str(_RESET),
                }
            return inner(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]

        def drain_must_not_run(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise AssertionError("held run drain must not start after a rate limit")

        with mock.patch.object(held_run_drain, "drain_held_runs", side_effect=drain_must_not_run):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                fake.api(),
                env={"GH_TOKEN": "fake"},
            )
        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(payload["retry_at"], _utc_text(_RESET))
        self.assertEqual([item["pr"] for item in payload["results"]], [1])
        self.assertEqual(payload["results"][0]["status"], "rate_limited")
        self.assertNotIn("held_run_drain", payload)
        self.assertFalse(any(path.endswith(f"/repos/{REPO}/pulls/2") for path in calls))
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr)
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.statuses, [])

    def test_drain_rate_limit_keeps_earlier_sweep_failure(self) -> None:
        fake = FakeAPI()
        fake.open_pulls = [1]
        limited = RateLimitError(
            "GitHub API rate limited while draining held runs",
            retry_at=datetime.fromtimestamp(_RESET, tz=timezone.utc),
            retry_epoch=_RESET,
        )
        with mock.patch.object(
            a38_guard,
            "reconcile_pull",
            side_effect=GuardError("earlier pull request failed"),
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            side_effect=limited,
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                fake.api(),
                env={"GH_TOKEN": "fake"},
            )
        payload = json.loads(stdout)
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(payload["retry_at"], _utc_text(_RESET))
        self.assertEqual(payload["results"][0]["status"], "error")
        self.assertIn("earlier pull request failed", payload["results"][0]["reasons"])
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr)

    def test_completed_acceptance_is_reported_when_ready_hits_limit(self) -> None:
        assessment = Assessment(
            ok=True,
            status="pass",
            repo=REPO,
            pr=1,
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
        )
        pull = a38_guard.PullSnapshot(
            repo=REPO,
            number=1,
            state="open",
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
            private=False,
            author_id=AUTHOR_ID,
            author_login="author",
        )
        limited = RateLimitError(
            "GitHub API rate limited before Ready",
            retry_at=datetime.fromtimestamp(_RESET, tz=timezone.utc),
            retry_epoch=_RESET,
        )

        def publish(_api: GitHubApi, current: Assessment) -> Assessment:
            current.writes.extend(
                [
                    "comment:create:11",
                    f"status:create:{status_context_enforce('develop')}",
                ]
            )
            return current

        def later_steps(
            _api: GitHubApi, current: Assessment, *, dry_run: bool
        ) -> None:
            self.assertFalse(dry_run)
            current.workflow_approvals.append({"run_id": 17, "action": "approved"})
            current.writes.append("workflow:approve:17")
            raise limited

        api = GitHubApi(
            "fake-token",
            request_fn=lambda *_args, **_kwargs: self.fail("unexpected API request"),
        )
        with mock.patch.object(a38_guard, "fetch_pull", return_value=pull), mock.patch.object(
            a38_guard, "assess_pull", return_value=assessment
        ), mock.patch.object(
            a38_guard, "publish_assessment", side_effect=publish
        ), mock.patch.object(
            a38_guard, "_apply_guard_side_effects", side_effect=later_steps
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )
        payload = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(
            payload["completed"]["writes"],
            [
                "comment:create:11",
                f"status:create:{status_context_enforce('develop')}",
                "workflow:approve:17",
            ],
        )
        self.assertEqual(
            payload["completed"]["workflow_approvals"],
            [{"run_id": 17, "action": "approved"}],
        )
        self.assertNotIn("pull:ready", payload["completed"]["writes"])
        self.assertEqual(payload["completed"]["lifecycle"], {})
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr)

    def test_step_cut_short_by_limit_is_recorded_in_writes_only(self) -> None:
        assessment = Assessment(
            ok=True,
            status="pass",
            repo=REPO,
            pr=1,
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
        )
        limited = RateLimitError(
            "GitHub API rate limited approving the second run",
            retry_at=None,
        )

        def approve(_api: GitHubApi, current: Assessment, *, dry_run: bool) -> list[Any]:
            current.writes.append("workflow:approve:17")
            raise limited

        api = GitHubApi(
            "fake-token",
            request_fn=lambda *_args, **_kwargs: self.fail("unexpected API request"),
        )
        with mock.patch(
            "agent_cli.workflow_approval.approve_workflow_runs", side_effect=approve
        ), mock.patch(
            "agent_cli.environment_approval.approve_environment_deployments",
            side_effect=lambda *_a, **_k: self.fail("later step ran after the limit"),
        ):
            with self.assertRaises(RateLimitError):
                a38_guard._apply_guard_side_effects(api, assessment, dry_run=False)
        completed = a38_guard._completed_steps(assessment)
        self.assertEqual(completed["writes"], ["workflow:approve:17"])
        self.assertEqual(completed["workflow_approvals"], [])
        self.assertEqual(completed["environment_approvals"], [])

    def test_full_sha_commit_cache_requires_matching_response_sha(self) -> None:
        commit = "1234567890abcdef1234567890abcdef12345678"
        branch_named_like_sha = "abcdef1234567890abcdef1234567890abcdef12"
        missing = "0123456789abcdef0123456789abcdef01234567"
        other = "fedcba0987654321fedcba0987654321fedcba09"
        calls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            path = _api_path(url)
            calls.append(path)
            if path == f"/repos/o/r/commits/{commit}":
                return 200, {"sha": commit.upper(), "answer": "commit"}, {}
            if path == f"/repos/o/r/commits/{branch_named_like_sha}":
                answer = "first" if calls.count(path) == 1 else "second"
                return 200, {"sha": other, "answer": answer}, {}
            if path == f"/repos/o/r/commits/{missing}":
                return 404, {"message": "not found"}, {}
            return 200, {"status": "ahead"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        commit_path = f"/repos/o/r/commits/{commit}"
        branch_path = f"/repos/o/r/commits/{branch_named_like_sha}"
        missing_path = f"/repos/o/r/commits/{missing}"
        compare_path = f"/repos/o/r/compare/{commit}...{other}"
        for path in (commit_path, branch_path, missing_path, compare_path):
            first = api.request("GET", path)
            second = api.request("GET", path)
            if path == branch_path:
                self.assertEqual(first[1]["answer"], "first")
                self.assertEqual(second[1]["answer"], "second")
        self.assertEqual(calls.count(f"/repos/o/r/commits/{commit}"), 1)
        self.assertEqual(calls.count(branch_path), 2)
        self.assertEqual(calls.count(f"/repos/o/r/commits/{missing}"), 2)
        self.assertEqual(calls.count(compare_path), 2)
        self.assertEqual(api.request_count, 7)
        self.assertIn("requests=7", a38_guard._format_api_cost(api))

    def test_compare_404_old_404_cache_and_commit_pattern_is_anchored(self) -> None:
        left = "234567890abcdef1234567890abcdef123456789"
        right = "bcdef1234567890abcdef1234567890abcdef123"
        calls: list[str] = []

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            calls.append(url.removeprefix("https://api.github.com"))
            return 404, {"message": "not found"}, {}

        api = GitHubApi("t", request_fn=request_fn, sleep_fn=lambda _s: None)
        compare = f"/repos/o/r/compare/{left}...{right}"
        old_paths = (
            f"/repos/o/r/contents/file.yml?ref={left}",
            f"/repos/o/r/git/trees/{left}",
            f"/repos/o/r/git/blobs/{left}",
        )
        unanchored = (
            f"/foo/repos/o/r/commits/{left}",
            f"/repos/o/r/x/commits/{left}",
        )
        for path in (compare, *old_paths, *unanchored):
            api.request("GET", path)
            api.request("GET", path)
        self.assertEqual(calls.count(compare), 2)
        for path in old_paths:
            self.assertEqual(calls.count(path), 1)
        for path in unanchored:
            self.assertEqual(calls.count(path), 2)

    def test_cost_pool_ignores_tagged_and_untagged_graphql_at_edges(self) -> None:
        core = {
            "X-RateLimit-Resource": "core",
            "x-ratelimit-used": "1",
            "x-ratelimit-remaining": "4999",
        }
        for resource in ("graphql", None):
            for graphql_first in (True, False):
                with self.subTest(
                    resource=resource, graphql_first=graphql_first
                ):
                    graphql = {
                        "x-ratelimit-used": "99",
                        "x-ratelimit-remaining": "4901",
                    }
                    if resource is not None:
                        graphql["X-RateLimit-Resource"] = resource

                    def request_fn(
                        method: str, url: str, body: bytes | None = None
                    ) -> tuple[int, Any, dict[str, str]]:
                        headers = graphql if _api_path(url) == "/graphql" else core
                        return 200, {}, headers

                    api = GitHubApi(
                        "t", request_fn=request_fn, sleep_fn=lambda _s: None
                    )
                    if graphql_first:
                        api.request(
                            "POST",
                            "/graphql",
                            body={"query": "query { viewer { login } }"},
                        )
                    api.request("GET", "/repos/o/r/pulls/1")
                    if not graphql_first:
                        api.request(
                            "POST",
                            "/graphql",
                            body={"query": "query { viewer { login } }"},
                        )

                    self.assertEqual(api.pool_first, a38_guard._pool_sample(core))
                    self.assertEqual(api.pool_last, a38_guard._pool_sample(core))
                    cost = a38_guard._format_api_cost(api)
                    self.assertIn("requests=2", cost)
                    self.assertIn("families=graphql:1,pulls:1", cost)
                    self.assertNotIn("x-ratelimit-used=99", cost)
                    self.assertNotIn("x-ratelimit-remaining=4901", cost)

    def test_cost_line_on_success(self) -> None:
        fake = FakeAPI()
        fake.pull["state"] = "closed"
        seen = {"n": 0}
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            seen["n"] += 1
            status, data, headers = inner(method, url, body)
            headers = dict(headers)
            headers["x-ratelimit-used"] = str(seen["n"])
            headers["x-ratelimit-remaining"] = str(5000 - seen["n"])
            headers["x-ratelimit-limit"] = "5000"
            headers["x-ratelimit-reset"] = str(_RESET)
            return status, data, headers

        fake.request_fn = request_fn  # type: ignore[method-assign]
        with mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            return_value={"enabled": False, "deleted": [], "planned": []},
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                fake.api(),
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["results"][0]["status"], "closed")
        self.assertEqual(seen["n"], 2)
        self.assertIn("requests=2", stderr)
        self.assertIn("families=pulls:2", stderr)
        self.assertIn(
            "pool_first=x-ratelimit-used=1,x-ratelimit-remaining=4999,"
            "x-ratelimit-limit=5000,x-ratelimit-reset=1700003600",
            stderr,
        )
        self.assertIn(
            "pool_last=x-ratelimit-used=2,x-ratelimit-remaining=4998,"
            "x-ratelimit-limit=5000,x-ratelimit-reset=1700003600",
            stderr,
        )
        self.assertEqual(stderr.count("api cost"), 1)

    def test_cost_line_on_failure_without_requests(self) -> None:
        code, stdout, stderr = _run_guard(
            ["reconcile", "--repo", REPO, "--pr", "1"],
            None,
            env={},
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("GH_TOKEN or GITHUB_TOKEN is required", stderr)
        self.assertIn(
            "a38-guard: api cost requests=0 families=- pool_first=- pool_last=-",
            stderr,
        )

    def test_cost_line_tolerates_non_github_api_injection(self) -> None:
        for injected in (mock.Mock(), mock.Mock(spec=GitHubApi)):
            with self.subTest(injected=injected):
                self.assertEqual(
                    a38_guard._format_api_cost(injected),
                    "a38-guard: api cost requests=0 families=- pool_first=- pool_last=-",
                )

    def test_cost_line_is_printed_when_argparse_exits(self) -> None:
        cases = (
            (["--help"], 0),
            (["reconcile", "--pr", "not-an-integer"], 2),
            (["publish", "--repo", REPO], 2),
        )
        for argv, expected_code in cases:
            with self.subTest(argv=argv):
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                    with self.assertRaises(SystemExit) as caught:
                        main(argv, env={}, api=mock.Mock())
                self.assertEqual(caught.exception.code, expected_code)
                self.assertEqual(stderr.getvalue().count("api cost"), 1)
                self.assertIn("requests=0", stderr.getvalue())
                self.assertTrue(
                    stderr.getvalue().strip().splitlines()[-1].startswith(
                        "a38-guard: api cost"
                    )
                )

    def test_sweep_limit_after_failed_pull_request_exits_one(self) -> None:
        limited = RateLimitError(
            "GitHub API rate limited",
            retry_at=datetime.fromtimestamp(_RESET, tz=timezone.utc),
            retry_epoch=_RESET,
        )
        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1, 2]
        ), mock.patch.object(
            a38_guard,
            "reconcile_pull",
            side_effect=[GuardError("first pull request failed"), limited],
        ), mock.patch.object(
            held_run_drain,
            "drain_held_runs",
            side_effect=AssertionError("held run drain must not start after a rate limit"),
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                FakeAPI().api(),
                env={"GH_TOKEN": "fake"},
            )
        payload = json.loads(stdout)
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "rate_limited")
        self.assertEqual(
            [item["status"] for item in payload["results"]], ["error", "rate_limited"]
        )
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr)

    def test_unpublished_failing_verdict_keeps_exit_one(self) -> None:
        failing = Assessment(
            ok=False,
            status="hard_fail",
            repo=REPO,
            pr=1,
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
            hard_fail=True,
        )
        pull = a38_guard.PullSnapshot(
            repo=REPO,
            number=1,
            state="open",
            head_sha=HEAD,
            base_sha=BASE,
            base_ref="develop",
            private=False,
            author_id=AUTHOR_ID,
            author_login="author",
        )
        limited = RateLimitError("GitHub API rate limited before publish", retry_at=None)
        api = GitHubApi(
            "fake-token",
            request_fn=lambda *_args, **_kwargs: self.fail("unexpected API request"),
        )
        with mock.patch.object(a38_guard, "fetch_pull", return_value=pull), mock.patch.object(
            a38_guard, "assess_pull", return_value=failing
        ), mock.patch.object(a38_guard, "publish_assessment", side_effect=limited):
            code, stdout, _stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--pr", "1", "--json"],
                api,
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout)["status"], "rate_limited")

    def test_sweep_keeps_flag_from_current_pull_request(self) -> None:
        limited = RateLimitError("GitHub API rate limited", retry_at=None)
        limited.failed_before = True
        with mock.patch.object(
            a38_guard, "list_open_pulls", return_value=[1]
        ), mock.patch.object(a38_guard, "reconcile_pull", side_effect=limited):
            code, _stdout, _stderr = _run_guard(
                ["reconcile", "--repo", REPO, "--all-open", "--json"],
                FakeAPI().api(),
                env={"GH_TOKEN": "fake"},
            )
        self.assertEqual(code, 1)

    def test_multi_pull_event_limit_records_earlier_failure(self) -> None:
        limited = RateLimitError("GitHub API rate limited", retry_at=None)
        event = {
            "workflow_run": {"path": ".github/workflows/test.yml", "head_sha": HEAD},
            "repository": {"full_name": REPO},
        }
        api = GitHubApi(
            "fake-token",
            request_fn=lambda *_args, **_kwargs: self.fail("unexpected API request"),
        )
        with mock.patch.object(
            a38_guard, "_open_pull_numbers_for_commit", return_value=[1, 2]
        ), mock.patch.object(
            a38_guard,
            "reconcile_pull",
            side_effect=[GuardError("first pull request failed"), limited],
        ):
            with self.assertRaises(RateLimitError) as caught:
                a38_guard._reconcile_workflow_run(
                    api,
                    payload=event,
                    repo=None,
                    pr=None,
                    dry_run=False,
                    publish=True,
                    runtime_revision=None,
                    runtime_env=None,
                )
        self.assertIs(caught.exception, limited)
        self.assertTrue(caught.exception.failed_before)
        self.assertEqual(
            [item["status"] for item in caught.exception.results or []],
            ["error", "rate_limited"],
        )

    def test_event_rate_limit_does_not_continue(self) -> None:
        fake = FakeAPI()
        calls: list[str] = []
        inner = fake.request_fn

        def request_fn(
            method: str, url: str, body: bytes | None = None
        ) -> tuple[int, Any, dict[str, str]]:
            path = url.split("?", 1)[0]
            calls.append(path)
            if path.endswith("/user"):
                return 403, {"message": "API rate limit exceeded"}, {
                    "x-ratelimit-remaining": "0",
                    "x-ratelimit-reset": str(_RESET),
                }
            return inner(method, url, body)

        fake.request_fn = request_fn  # type: ignore[method-assign]
        payload = {
            "action": "synchronize",
            "pull_request": {"number": 1},
            "repository": {"full_name": REPO},
        }
        with mock.patch.object(
            a38_guard, "_load_event", return_value=("pull_request_target", payload)
        ):
            code, stdout, stderr = _run_guard(
                ["reconcile", "--json"],
                fake.api(),
                env={"GH_TOKEN": "fake"},
            )
        payload_out = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload_out["status"], "rate_limited")
        self.assertIn(f"rate limited until {_utc_hm(_RESET)} UTC", stderr)
        self.assertFalse(any(path.endswith(f"/repos/{REPO}/pulls/1") for path in calls))
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.statuses, [])


class A38CurrentBaseSnapshotTests(unittest.TestCase):
    """The approval gate's snapshot (ADR-871 section 7): judged against the current tip of the base branch
    (``base_sha``), a report may name the base GitHub recorded for the head as well (``report_bases``), and the
    review rule measures after ``review_base_sha``. The guard workflow's own snapshot sets neither."""

    def _moved_base(self) -> FakeAPI:
        """develop moved from BASE to BASE2 after the head was pushed; the policy and workflows are the same."""
        fake = FakeAPI()
        fake.files[(BASE2, ".github/a38.json")] = fake.files[(BASE, ".github/a38.json")]
        fake.files[(BASE2, ".github/workflows/test.yml")] = fake.files[(BASE, ".github/workflows/test.yml")]
        fake.tree_paths[BASE2] = list(fake.tree_paths[BASE])
        fake.add_author_report(_report_comment(base_sha=BASE), updated_at="2026-09-05T12:00:00Z", cid=21)
        return fake

    def test_a_report_on_the_recorded_base_counts_only_when_the_snapshot_allows_it(self) -> None:
        fake = self._moved_base()
        api = fake.api()
        recorded = fetch_pull(api, REPO, 1)
        self.assertEqual((recorded.report_bases, recorded.review_base_sha), ((), ""))
        current = dataclasses.replace(recorded, base_sha=BASE2)
        refused = assess_pull(api, REPO, 1, dry_run=True, pull=current)
        self.assertFalse(refused.ok)
        self.assertIn("report outcome does not match the pull request", refused.reasons)
        allowed = dataclasses.replace(current, report_bases=(BASE,))
        accepted = assess_pull(api, REPO, 1, dry_run=True, pull=allowed)
        self.assertTrue(accepted.ok, accepted.reasons)
        self.assertEqual(accepted.base_sha, BASE2)
        # another allowed base does not make a report on an unrelated base count
        unrelated = dataclasses.replace(current, report_bases=(MERGE_BASE,))
        self.assertFalse(assess_pull(api, REPO, 1, dry_run=True, pull=unrelated).ok)

    def test_the_review_rule_measures_after_the_review_base(self) -> None:
        fake = self._moved_base()
        api = fake.api()
        current = dataclasses.replace(fetch_pull(api, REPO, 1), base_sha=BASE2, report_bases=(BASE,))
        seen: list[tuple[str, str]] = []
        real = a38_review.evaluate_review_gate

        def spy(*args: Any, **kwargs: Any) -> Any:
            seen.append((kwargs["base_sha"], kwargs["rules_base_sha"]))
            return real(*args, **kwargs)

        with mock.patch.object(a38_review, "evaluate_review_gate", spy):
            assess_pull(api, REPO, 1, dry_run=True, pull=current)
            assess_pull(api, REPO, 1, dry_run=True, pull=dataclasses.replace(current, review_base_sha=MERGE_BASE))
        # REVIEW.md binds as the judged base holds it, whatever base the ancestry is measured after
        self.assertEqual(seen, [(BASE2, BASE2), (MERGE_BASE, BASE2)])


class A38ChangedFunctionFailClosedTests(unittest.TestCase):
    """The fail-closed branches of the two guard functions the approval gate's current base changed
    (``_report_body_outcome``, ``evaluate_review_gate``): every unexpected answer refuses, a rate limit is raised."""

    def _report_outcome(self) -> tuple[bool, str, list[str]]:
        pull = fetch_pull(FakeAPI().api(), REPO, 1)
        return a38_guard._report_body_outcome(
            _report_comment(), pull=pull, policy=_policy(), api=None, changed_paths=[]
        )

    def test_an_unexpected_verdict_of_the_report_check_refuses(self) -> None:
        cases: list[tuple[Any, tuple[bool, str, list[str]]]] = [
            (ValueError("boom"), (False, "fail", ["report verification error: boom"])),
            ([], (False, "fail", ["verify_report returned a non-object"])),
            ({"ok": True, "reasons": "x"}, (False, "fail", ["verify_report reasons missing"])),
            ({"ok": False, "status": "", "reasons": ["bad"]}, (False, "fail", ["bad"])),
        ]
        for verdict, expected in cases:
            with self.subTest(verdict=verdict):
                effect = {"side_effect": verdict} if isinstance(verdict, Exception) else {"return_value": verdict}
                with mock.patch.object(a38_guard, "verify_report", **effect):
                    self.assertEqual(self._report_outcome(), expected)

    def test_a_report_the_parser_refuses_after_a_passing_check_refuses(self) -> None:
        refused = a38_guard.LocalCiError("block missing")
        with mock.patch.object(a38_guard, "verify_report", return_value={"ok": True}), mock.patch.object(
            a38_guard, "parse_comment", side_effect=refused
        ):
            self.assertEqual(self._report_outcome(), (False, "fail", ["report parse error: block missing"]))

    def _gate(self, own: Any) -> tuple[bool, list[str]]:
        api = mock.Mock()
        if isinstance(own, BaseException):
            api.resolve_own_user.side_effect = own
        else:
            api.resolve_own_user.return_value = own
        return a38_review.evaluate_review_gate(
            api,
            repo=REPO,
            number=1,
            head=HEAD,
            base_sha=BASE,
            author_id=AUTHOR_ID,
            comments=[],
            markdown_only=False,
            rules_base_sha=BASE2,
        )

    def test_the_review_rule_without_its_own_identity_refuses(self) -> None:
        unavailable = (False, ["guard identity unavailable"])
        self.assertEqual(self._gate(GuardError("no user")), unavailable)
        self.assertEqual(self._gate(("not an id", "x")), unavailable)
        with self.assertRaises(RateLimitError):
            self._gate(RateLimitError("limited", retry_at=None))
        with self.assertRaises(KeyError):  # not a guard error: the caller's fail-closed handler sees it
            self._gate(KeyError("x"))


class A38FindingClassesSwitchTests(unittest.TestCase):
    """ADR-2294: the guard on GitHub reads the hub's switch finding_classes from the
    switch file of its own source tree, without a GitHub request; anything but an
    exact true of the production environment there is off."""

    @staticmethod
    def _file(prd: object) -> bytes:
        environments = {"dev": True, "stg": True, "prd": prd, "local": True}
        return json.dumps({"features": {"finding_classes": {"environments": environments}}}).encode()

    def test_only_an_exact_true_of_the_production_environment_is_on(self) -> None:
        self.assertTrue(a38_guard.finding_classes_in(self._file(True)))
        for value in (False, "true", 1, None):
            self.assertFalse(a38_guard.finding_classes_in(self._file(value)))
        for raw in (None, b"", b"{not json", b"[]", b'{"features": []}', b'{"features": {}}'):
            self.assertFalse(a38_guard.finding_classes_in(raw))

    def test_the_switch_file_is_the_one_of_the_guard_s_own_source_tree(self) -> None:
        root = Path(a38_guard.__file__).resolve().parents[2]
        self.assertEqual(a38_guard.FINDING_CLASSES_FILE, root / "src" / "agent_hub" / "features.json")
        self.assertTrue(a38_guard.FINDING_CLASSES_FILE.is_file())

    def _main(self, switch_file: Path) -> tuple[list[bool], mock.Mock]:
        """``main`` as the action runs it (no client handed in, so it builds its
        own from the token), with GitHub's transport mocked and ``_run`` replaced
        by a probe of the run's switch."""
        seen: list[bool] = []

        def probe(*_args: object) -> int:
            seen.append(a38_guard.classes_now(None))
            return 0

        opener = mock.Mock()
        argv = ["reconcile", "--repo", REPO, "--all-open"]
        with mock.patch.object(a38_guard, "FINDING_CLASSES_FILE", switch_file), mock.patch.object(
            a38_guard, "_finding_classes", [False]
        ), mock.patch.object(a38_guard, "_run", side_effect=probe), mock.patch.object(
            a38_guard, "_OPENER", opener
        ), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(a38_guard.main(argv, env={"GH_TOKEN": "fake"}), 0)
        return seen, opener

    def test_the_run_reads_the_switch_in_both_states_without_a_github_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            switch_file = Path(directory) / "features.json"
            switch_file.write_bytes(self._file(True))
            seen, opener = self._main(switch_file)
            self.assertEqual(seen, [True])
            opener.open.assert_not_called()
            for content in (self._file(False), b"{not json"):
                switch_file.write_bytes(content)
                seen, opener = self._main(switch_file)
                self.assertEqual(seen, [False])
                opener.open.assert_not_called()
            seen, opener = self._main(Path(directory) / "absent.json")  # a tree without the file: off
            self.assertEqual(seen, [False])
            opener.open.assert_not_called()

    def test_a_caller_that_hands_in_its_client_keeps_the_switch_off(self) -> None:
        seen: list[bool] = []

        def probe(*_args: object) -> int:
            seen.append(a38_guard.classes_now(None))
            return 0

        with tempfile.TemporaryDirectory() as directory:
            switch_file = Path(directory) / "features.json"
            switch_file.write_bytes(self._file(True))
            with mock.patch.object(a38_guard, "FINDING_CLASSES_FILE", switch_file), mock.patch.object(
                a38_guard, "_finding_classes", [False]
            ), mock.patch.object(a38_guard, "_run", side_effect=probe):
                self.assertTrue(a38_guard.finding_classes_of())
                self.assertEqual(main(["reconcile", "--repo", REPO, "--all-open"], env={}, api=FakeAPI().api()), 0)
        self.assertEqual(seen, [False])

    def test_the_value_given_wins_over_the_run_s(self) -> None:
        with mock.patch.object(a38_guard, "_finding_classes", [True]):
            self.assertTrue(a38_guard.classes_now(None))
            self.assertFalse(a38_guard.classes_now(False))
        self.assertFalse(a38_guard.classes_now(None))


if __name__ == "__main__":
    unittest.main()
