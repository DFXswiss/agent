"""GitHub's webhook deliveries as the double sends them (ADR-798 A1): the headers, the signature and the payload of each
event the platform subscribes to, built from the double's own objects, so a test of the hub's route and of the
runner's feed sees what GitHub sends.

GitHub signs the raw body with the hook's secret (`X-Hub-Signature-256: sha256=<HMAC SHA-256 hex>`), names the event in
`X-GitHub-Event` and a unique ID in `X-GitHub-Delivery` (a redelivery from GitHub's page keeps that ID), and sends
`Content-Type: application/json` when the hook's content type is JSON. The payloads carry only the fields GitHub sends
that the platform reads, plus the repository and the sender every payload has (GitHub's documented shapes; every
other field of GitHub's payload is left out).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_doubles.github.repos import CheckRun, CommitStatus, Pull, Repo, iso


@dataclass(frozen=True)
class Delivery:
    """One delivery: what GitHub posts to the hook's URL."""

    event: str
    delivery_id: str
    body: bytes
    headers: dict[str, str]


def signature(secret: bytes, body: bytes) -> str:
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


def deliver(event: str, payload: Mapping[str, Any], secret: bytes, delivery_id: str | None = None) -> Delivery:
    """The delivery of `payload` for `event`, signed with `secret`; a new delivery ID unless one is given (a
    redelivery)."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    found = delivery_id or str(uuid.uuid4())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "GitHub-Hookshot/double",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": found,
        "X-GitHub-Hook-ID": "1",
        "X-Hub-Signature-256": signature(secret, body),
    }
    return Delivery(event, found, body, headers)


def repository(repo: Repo) -> dict[str, Any]:
    """The `repository` (and `organization`, `sender`) part of every payload of `repo`."""
    part: dict[str, Any] = {
        "repository": {
            "id": repo.id,
            "name": repo.name,
            "full_name": f"{repo.owner}/{repo.name}",
            "private": repo.private,
            "owner": {"login": repo.owner, "id": repo.owner_id, "type": repo.owner_type},
        },
        "sender": {"login": "octocat", "id": 1, "type": "User"},
    }
    if repo.owner_type == "Organization":
        part["organization"] = {"login": repo.owner, "id": repo.owner_id}
    return part


def _pulls(repo: Repo, numbers: list[int]) -> list[dict[str, Any]]:
    return [{"number": number, "id": repo.pulls[number].id if number in repo.pulls else number} for number in numbers]


def check_run(
    repo: Repo,
    run: CheckRun,
    action: str,
    at: int,
    pulls: list[int] | None = None,
    *,
    suite_id: int | None = None,
) -> dict[str, Any]:
    """`check_run` (`created`, `completed`, `rerequested`, `requested_action`); `suite_id` adds its `check_suite`."""
    item: dict[str, Any] = {
        "id": run.id,
        "name": run.name,
        "head_sha": run.head_sha,
        "status": run.status,
        "conclusion": run.conclusion,
        "started_at": iso(at),
        "completed_at": iso(at) if run.status == "completed" else None,
        "pull_requests": _pulls(repo, pulls or []),
    }
    if suite_id is not None:
        item["check_suite"] = {"id": suite_id}
    return {"action": action, "check_run": item, **repository(repo)}


def check_suite(
    repo: Repo,
    sha: str,
    action: str,
    at: int,
    *,
    conclusion: str | None = None,
    pulls: list[int] | None = None,
    suite_id: int = 1,
    app: str = "GitHub Actions",
) -> dict[str, Any]:
    """`check_suite` (`completed`, `requested`, `rerequested`) of the GitHub App named `app`."""
    return {
        "action": action,
        "check_suite": {
            "id": suite_id,
            "app": {"slug": app.lower().replace(" ", "-"), "name": app},
            "head_sha": sha,
            "status": "completed" if action == "completed" else "queued",
            "conclusion": conclusion,
            "updated_at": iso(at),
            "pull_requests": _pulls(repo, pulls or []),
        },
        **repository(repo),
    }


def workflow_run(
    repo: Repo, sha: str, action: str, at: int, *, conclusion: str | None = None, pulls: list[int] | None = None
) -> dict[str, Any]:
    """`workflow_run` (`requested`, `in_progress`, `completed`)."""
    return {
        "action": action,
        "workflow_run": {
            "id": 1,
            "head_sha": sha,
            "status": "completed" if action == "completed" else action,
            "conclusion": conclusion,
            "updated_at": iso(at),
            "pull_requests": _pulls(repo, pulls or []),
        },
        **repository(repo),
    }


def status(repo: Repo, found: CommitStatus, at: int) -> dict[str, Any]:
    """`status` (no action)."""
    return {
        "id": found.id,
        "sha": found.sha,
        "context": found.context,
        "state": found.state,
        "created_at": iso(at),
        "updated_at": iso(at),
        **repository(repo),
    }


def pull_object(repo: Repo, pull: Pull, at: int, merged_by: str | None = None) -> dict[str, Any]:
    """The `pull_request` object of a payload (GitHub's state is `open` or `closed`, with `merged` beside it)."""
    head = repo.refs.get(f"refs/heads/{pull.head}", "0" * 40)
    merged = pull.state == "merged" or pull.merged_at is not None
    return {
        "id": pull.id,
        "number": pull.number,
        "title": pull.title,
        "user": {"login": pull.user, "type": "User"},
        "draft": pull.draft,
        "labels": [{"name": name} for name in pull.labels],
        "state": "open" if pull.state == "open" else "closed",
        "merged": merged,
        "merged_by": {"login": merged_by} if merged and merged_by else None,
        "created_at": iso(pull.created),
        "updated_at": iso(at),
        "closed_at": iso(pull.closed) if pull.closed is not None else None,
        "merged_at": iso(pull.merged_at) if pull.merged_at is not None else None,
        "head": {"ref": pull.head, "sha": head},
        "base": {"ref": pull.base, "sha": repo.refs.get(f"refs/heads/{pull.base}", "0" * 40)},
    }


def pull_request(repo: Repo, pull: Pull, action: str, at: int, merged_by: str | None = None) -> dict[str, Any]:
    """`pull_request` (`opened`, `synchronize`, `closed`, ...)."""
    return {
        "action": action,
        "number": pull.number,
        "pull_request": pull_object(repo, pull, at, merged_by),
        **repository(repo),
    }


def pull_request_review(repo: Repo, pull: Pull, action: str, at: int, state: str = "approved") -> dict[str, Any]:
    """`pull_request_review` (`submitted`, `edited`, `dismissed`)."""
    return {
        "action": action,
        "review": {"id": 1, "state": state, "submitted_at": iso(at), "user": {"login": "octocat"}},
        "pull_request": pull_object(repo, pull, at),
        **repository(repo),
    }


def pull_request_review_comment(repo: Repo, pull: Pull, action: str, at: int) -> dict[str, Any]:
    """`pull_request_review_comment` (`created`, `edited`, `deleted`): a comment on a line of the diff."""
    return {
        "action": action,
        "comment": {"id": 1, "updated_at": iso(at), "user": {"login": "octocat"}},
        "pull_request": pull_object(repo, pull, at),
        **repository(repo),
    }


def issue_comment(repo: Repo, number: int, action: str, at: int, *, pull: bool = True) -> dict[str, Any]:
    """`issue_comment` (`created`, `edited`, `deleted`) on an issue, or on a pull request's issue (`pull`)."""
    issue: dict[str, Any] = {"number": number, "state": "open"}
    if pull:
        issue["pull_request"] = {"url": f"https://api.github.com/repos/{repo.owner}/{repo.name}/pulls/{number}"}
    return {
        "action": action,
        "issue": issue,
        "comment": {"id": 1, "updated_at": iso(at), "user": {"login": "octocat"}},
        **repository(repo),
    }


def issues(repo: Repo, number: int, action: str, at: int) -> dict[str, Any]:
    """`issues` (`opened`, `closed`, `reopened`, ...)."""
    return {"action": action, "issue": {"number": number, "updated_at": iso(at)}, **repository(repo)}


def push(repo: Repo, ref: str, before: str, after: str, at: int) -> dict[str, Any]:
    """`push` of `ref` from `before` to `after`."""
    return {
        "ref": ref,
        "before": before,
        "after": after,
        "head_commit": {"id": after, "timestamp": iso(at)},
        **repository(repo),
    }


def ping(owner: str, owner_id: int, hook_id: int = 1) -> dict[str, Any]:
    """`ping` of an organization hook: no repository, the organization and the hook."""
    return {
        "zen": "Keep it logically awesome.",
        "hook_id": hook_id,
        "hook": {"type": "Organization", "id": hook_id, "events": ["check_run"]},
        "organization": {"login": owner, "id": owner_id},
        "sender": {"login": "octocat", "id": 1, "type": "User"},
    }
