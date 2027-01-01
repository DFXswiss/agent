"""GitHub's webhook deliveries as the double sends them (ADR-798 A1, ADR-1937 section 4.10): the headers, the signature
and the payload of every event GitHub documents, built from the double's own objects, so a test of the hub's route and
of the runner's feed sees what GitHub sends.

GitHub signs the raw body with the hook's secret (`X-Hub-Signature-256: sha256=<HMAC SHA-256 hex>`), names the event in
`X-GitHub-Event` and a unique ID in `X-GitHub-Delivery` (a redelivery from GitHub's page keeps that ID), and sends
`Content-Type: application/json` when the hook's content type is JSON. The payloads of the events the platform routes
(`check_run` to `ping` below) carry only the fields GitHub sends that the platform reads, plus the repository and the
sender every payload has (GitHub's documented shapes; every other field of GitHub's payload is left out).

**Every event** (`EVENTS`, `event_payload`, `every_event`): the 78 events of GitHub's page "Webhook events and
payloads" (read on 2026-12-21), each with an action GitHub documents for it (None for an event without one), whether
its payload names a repository, only an organization or only an account (the sender), and which kind of webhook can
bring it (`HOOK_KINDS`, ADR-1937 section 3: an organization or repository webhook, the webhook of a GitHub App, both,
or neither). `event_payload` builds the payload of any of them: the action, the event's own object (`{"id": 1}` under
the event's name) and the repository, organization and sender parts of its scope.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
import zlib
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


def user_id(login: str) -> int:
    """The account ID the double gives a login that has no seeded user: stable per login, as GitHub's IDs are."""
    return 1_000_000 + zlib.crc32(login.lower().encode("utf-8")) % 1_000_000_000


def account(login: str) -> dict[str, Any]:
    """An account as payloads name it (`user`, `sender`, `merged_by`): its login, ID and type."""
    return {"login": login, "id": user_id(login), "type": "Bot" if login.endswith("[bot]") else "User"}


def repository(repo: Repo, *, sender: str = "octocat") -> dict[str, Any]:
    """The `repository` (and `organization`, `sender`) part of every payload of `repo`: GitHub's repository object with
    the fields the hub's mirror reads (ADR-2032 S3a: `fork`, `archived`, `default_branch`, `updated_at`, the time of
    the repository's settings)."""
    part: dict[str, Any] = {
        "repository": {
            "id": repo.id,
            "name": repo.name,
            "full_name": f"{repo.owner}/{repo.name}",
            "private": repo.private,
            "owner": {"login": repo.owner, "id": repo.owner_id, "type": repo.owner_type},
            "fork": repo.parent is not None,
            "archived": False,
            "default_branch": repo.default_branch,
            "created_at": iso(repo.created),
            "updated_at": iso(repo.created),
        },
        "sender": {"login": "octocat", "id": 1, "type": "User"} if sender == "octocat" else account(sender),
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
    """`check_run` (`created`, `completed`, `rerequested`, `requested_action`) of the App of the run, GitHub Actions
    where it names none, as GitHub always names one; `suite_id` adds its `check_suite`."""
    item: dict[str, Any] = {
        "id": run.id,
        "name": run.name,
        "head_sha": run.head_sha,
        "status": run.status,
        "conclusion": run.conclusion,
        "started_at": iso(at),
        "completed_at": iso(at) if run.status == "completed" else None,
        "pull_requests": _pulls(repo, pulls or []),
        "app": {"id": 15368, "slug": "github-actions"} if run.app is None else {"id": run.app_id, "slug": run.app},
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
    repo: Repo,
    sha: str,
    action: str,
    at: int,
    *,
    conclusion: str | None = None,
    pulls: list[int] | None = None,
    event: str = "push",
    branch: str = "main",
    run_id: int = 1,
) -> dict[str, Any]:
    """`workflow_run` (`requested`, `in_progress`, `completed`) of the workflow `.github/workflows/ci.yml` (ID 1),
    started by `event` on `branch`."""
    return {
        "action": action,
        "workflow_run": {
            "id": run_id,
            "workflow_id": 1,
            "path": ".github/workflows/ci.yml",
            "event": event,
            "head_branch": branch,
            "run_attempt": 1,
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


def label_object(repo: Repo, name: str) -> dict[str, Any]:
    """A label as payloads name it: the repository's label of that name, else one with an ID stable per name."""
    found = repo.labels.get(name)
    if found is not None:
        return {"id": found.id, "name": found.name, "color": found.color, "default": False}
    label_id = 2_000_000 + zlib.crc32(name.encode("utf-8")) % 1_000_000_000
    return {"id": label_id, "name": name, "color": "ededed", "default": False}


def pull_object(repo: Repo, pull: Pull, at: int, merged_by: str | None = None) -> dict[str, Any]:
    """The `pull_request` object of a payload (GitHub's state is `open` or `closed`, with `merged` beside it); the
    fields of GitHub's documented shape the platform reads (webhook-facts.md table A)."""
    head = repo.refs.get(f"refs/heads/{pull.head}", "0" * 40)
    merged = pull.state == "merged" or pull.merged_at is not None
    source = pull.source or repo
    return {
        "id": pull.id,
        "node_id": f"PR_{pull.id}",
        "number": pull.number,
        "title": pull.title,
        "body": pull.body,
        "user": account(pull.user),
        "draft": pull.draft,
        "labels": [label_object(repo, name) for name in pull.labels],
        "state": "open" if pull.state == "open" else "closed",
        "merged": merged,
        "merged_by": account(merged_by) if merged and merged_by else None,
        "merge_commit_sha": pull.merged_sha if merged else None,
        "auto_merge": None,
        "created_at": iso(pull.created),
        "updated_at": iso(at),
        "closed_at": iso(pull.closed) if pull.closed is not None else None,
        "merged_at": iso(pull.merged_at) if pull.merged_at is not None else None,
        "head": {"ref": pull.head, "sha": head, "repo": {"id": source.id, "fork": source is not repo}},
        "base": {"ref": pull.base, "sha": repo.refs.get(f"refs/heads/{pull.base}", "0" * 40), "repo": {"id": repo.id}},
    }


def pull_request(
    repo: Repo,
    pull: Pull,
    action: str,
    at: int,
    merged_by: str | None = None,
    *,
    sender: str = "octocat",
    label: str | dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """`pull_request` (`opened`, `synchronize`, `closed`, ...); `sender` the account that acted, `label` the label of
    `labeled` and `unlabeled` (a name or the whole label object) and `extra` the action's other fields (`before` and
    `after` of `synchronize`, `changes` of `edited`)."""
    payload: dict[str, Any] = {
        "action": action,
        "number": pull.number,
        "pull_request": pull_object(repo, pull, at, merged_by),
        **extra,
        **repository(repo, sender=sender),
    }
    if label is not None:
        payload["label"] = {"name": label} if isinstance(label, str) else label
    return payload


def label(repo: Repo, found: str, action: str, *, color: str = "ededed", previous: str | None = None) -> dict[str, Any]:
    """`label` (`created`, `edited`, `deleted`) of the repository's label `found`; `previous` its former name of an
    `edited`."""
    item = {**label_object(repo, found), "color": color}
    payload: dict[str, Any] = {"action": action, "label": item, **repository(repo)}
    if previous is not None:
        payload["changes"] = {"name": {"from": previous}}
    return payload


def through_app(payload: Mapping[str, Any], installation: int) -> dict[str, Any]:
    """`payload` as the webhook of a GitHub App delivers it: with the `installation` it was sent for (an organization's
    or a repository's webhook names none)."""
    return {**payload, "installation": {"id": installation, "node_id": f"MDIzOkludGVncmF0aW9u{installation}"}}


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


def issue_comment(
    repo: Repo,
    number: int,
    action: str,
    at: int,
    *,
    pull: bool = True,
    comment: int = 1,
    comment_id: int | None = None,
    body: str | None = None,
    user: str = "octocat",
    created: int | None = None,
) -> dict[str, Any]:
    """`issue_comment` (`created`, `edited`, `deleted`) on an issue, or on a pull request's issue (`pull`): the comment
    `comment` (or `comment_id`, the same) of `user`, written at `created` (else `at`) and last changed at `at`, with its
    text `body`."""
    issue: dict[str, Any] = {"number": number, "state": "open"}
    if pull:
        issue["pull_request"] = {"url": f"https://api.github.com/repos/{repo.owner}/{repo.name}/pulls/{number}"}
    item: dict[str, Any] = {
        "id": comment if comment_id is None else comment_id,
        "body": body,
        "created_at": iso(at if created is None else created),
        "updated_at": iso(at),
        "user": account(user) if user != "octocat" else {"login": "octocat", "id": 1, "type": "User"},
    }
    return {"action": action, "issue": issue, "comment": item, **repository(repo)}


def issues(repo: Repo, number: int, action: str, at: int) -> dict[str, Any]:
    """`issues` (`opened`, `closed`, `reopened`, ...)."""
    return {"action": action, "issue": {"number": number, "updated_at": iso(at)}, **repository(repo)}


def push(repo: Repo, ref: str, before: str, after: str, at: int) -> dict[str, Any]:
    """`push` of `ref` from `before` to `after`."""
    return {
        "ref": ref,
        "before": before,
        "after": after,
        "deleted": after == "0" * 40,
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


# --- every event GitHub documents ----------------------------------------------------------------------------------

REPOSITORY, ORGANIZATION, ACCOUNT = "repository", "organization", "account"
"""What a payload names: a repository (with its owner, the organization of an organization's repository and the
sender), only an organization (and the sender), or only an account (the sender, an App's installation or a
listing)."""
ORG_HOOK, APP_HOOK = "organization", "app"
"""The two kinds of webhook of ADR-1937 section 3: an organization's (or a repository's) webhook and a GitHub App's."""


@dataclass(frozen=True)
class Event:
    """One event of GitHub's page: an action GitHub documents for it (None: the event has none), what its payload names
    and the kinds of webhook that can bring it (empty: neither kind is offered to the platform)."""

    action: str | None
    scope: str
    hooks: frozenset[str]


_BOTH = frozenset({ORG_HOOK, APP_HOOK})
_APP = frozenset({APP_HOOK})
_ORG = frozenset({ORG_HOOK})
_NONE: frozenset[str] = frozenset()

EVENTS: dict[str, Event] = {
    "branch_protection_configuration": Event("enabled", REPOSITORY, _BOTH),
    "branch_protection_rule": Event("created", REPOSITORY, _BOTH),
    "check_run": Event("completed", REPOSITORY, _BOTH),
    "check_suite": Event("completed", REPOSITORY, _BOTH),
    "code_scanning_alert": Event("created", REPOSITORY, _BOTH),
    "code_scanning_analysis": Event(None, REPOSITORY, _BOTH),
    "commit_comment": Event("created", REPOSITORY, _BOTH),
    "create": Event(None, REPOSITORY, _BOTH),
    "custom_property": Event("created", ORGANIZATION, _BOTH),
    "custom_property_values": Event("updated", REPOSITORY, _BOTH),
    "delete": Event(None, REPOSITORY, _BOTH),
    "dependabot_alert": Event("created", REPOSITORY, _BOTH),
    "deploy_key": Event("created", REPOSITORY, _BOTH),
    "deployment": Event("created", REPOSITORY, _BOTH),
    "deployment_protection_rule": Event("requested", REPOSITORY, _APP),
    "deployment_review": Event("approved", REPOSITORY, _APP),
    "deployment_status": Event("created", REPOSITORY, _BOTH),
    "discussion": Event("created", REPOSITORY, _BOTH),
    "discussion_comment": Event("created", REPOSITORY, _BOTH),
    "fork": Event(None, REPOSITORY, _BOTH),
    "github_app_authorization": Event("revoked", ACCOUNT, _APP),
    "gollum": Event(None, REPOSITORY, _BOTH),
    "installation": Event("created", ACCOUNT, _APP),
    "installation_repositories": Event("added", ACCOUNT, _APP),
    "installation_target": Event("renamed", ACCOUNT, _APP),
    "issue_comment": Event("created", REPOSITORY, _BOTH),
    "issue_dependencies": Event("blocked_by_added", REPOSITORY, _BOTH),
    "issue_relates_to": Event("added", REPOSITORY, _BOTH),
    "issues": Event("opened", REPOSITORY, _BOTH),
    "label": Event("created", REPOSITORY, _BOTH),
    "marketplace_purchase": Event("purchased", ACCOUNT, _NONE),
    "member": Event("added", REPOSITORY, _BOTH),
    "membership": Event("added", ORGANIZATION, _BOTH),
    "merge_group": Event("checks_requested", REPOSITORY, _APP),
    "meta": Event("deleted", REPOSITORY, _BOTH),
    "milestone": Event("created", REPOSITORY, _BOTH),
    "org_block": Event("blocked", ORGANIZATION, _BOTH),
    "organization": Event("member_added", ORGANIZATION, _BOTH),
    "package": Event("published", REPOSITORY, _ORG),
    "page_build": Event(None, REPOSITORY, _BOTH),
    "personal_access_token_request": Event("created", ORGANIZATION, _BOTH),
    "ping": Event(None, ORGANIZATION, _BOTH),
    "project": Event("created", ORGANIZATION, _BOTH),
    "project_card": Event("created", ORGANIZATION, _BOTH),
    "project_column": Event("created", ORGANIZATION, _BOTH),
    "projects_v2": Event("created", ORGANIZATION, _ORG),
    "projects_v2_item": Event("created", ORGANIZATION, _ORG),
    "projects_v2_status_update": Event("created", ORGANIZATION, _ORG),
    "public": Event(None, REPOSITORY, _BOTH),
    "pull_request": Event("opened", REPOSITORY, _BOTH),
    "pull_request_review": Event("submitted", REPOSITORY, _BOTH),
    "pull_request_review_comment": Event("created", REPOSITORY, _BOTH),
    "pull_request_review_thread": Event("resolved", REPOSITORY, _BOTH),
    "push": Event(None, REPOSITORY, _BOTH),
    "registry_package": Event("published", REPOSITORY, _BOTH),
    "release": Event("published", REPOSITORY, _BOTH),
    "repository": Event("created", REPOSITORY, _BOTH),
    "repository_advisory": Event("published", REPOSITORY, _BOTH),
    "repository_dispatch": Event("deploy", REPOSITORY, _APP),
    "repository_import": Event(None, REPOSITORY, _ORG),
    "repository_ruleset": Event("created", REPOSITORY, _BOTH),
    "repository_vulnerability_alert": Event("create", REPOSITORY, _ORG),
    "secret_scanning_alert": Event("created", REPOSITORY, _BOTH),
    "secret_scanning_alert_location": Event("created", REPOSITORY, _BOTH),
    "secret_scanning_custom_pattern": Event("created", ORGANIZATION, _BOTH),
    "secret_scanning_scan": Event("completed", REPOSITORY, _BOTH),
    "security_advisory": Event("published", ACCOUNT, _APP),
    "security_and_analysis": Event(None, REPOSITORY, _BOTH),
    "sponsorship": Event("created", ACCOUNT, _NONE),
    "star": Event("created", REPOSITORY, _BOTH),
    "status": Event(None, REPOSITORY, _BOTH),
    "sub_issues": Event("sub_issue_added", REPOSITORY, _BOTH),
    "team": Event("created", ORGANIZATION, _BOTH),
    "team_add": Event(None, REPOSITORY, _BOTH),
    "watch": Event("started", REPOSITORY, _BOTH),
    "workflow_dispatch": Event(None, REPOSITORY, _APP),
    "workflow_job": Event("queued", REPOSITORY, _BOTH),
    "workflow_run": Event("completed", REPOSITORY, _BOTH),
}
"""Every event of GitHub's page "Webhook events and payloads" (2026-12-21): 78, of which an organization webhook can
bring 66, an App's webhook 70, both 60, and two neither (`marketplace_purchase` belongs to a Marketplace listing and
`sponsorship` to a sponsored account; ADR-1937 section 3). `repository_dispatch`'s action is the `event_type` its
sender chose."""
HOOK_KINDS: dict[str, frozenset[str]] = {name: event.hooks for name, event in EVENTS.items()}


def event_payload(event: str, repo: Repo, action: str | None = None) -> dict[str, Any]:
    """A payload of `event` (one of `EVENTS`, or any other name as a repository's event) for `repo`: its action (the
    documented one unless `action` is given), the event's own object and the parts its scope names. An account's event
    names the repository's owner as its sender, so the delivery speaks for that owner (`deliveries.owner_of`)."""
    found = EVENTS.get(event, Event(action, REPOSITORY, _NONE))
    payload: dict[str, Any] = {}
    chosen = action if action is not None else found.action
    if chosen is not None:
        payload["action"] = chosen
    payload[event] = {"id": 1}
    if found.scope == REPOSITORY:
        payload.update(repository(repo))
    elif found.scope == ORGANIZATION:
        payload["organization"] = {"login": repo.owner, "id": repo.owner_id}
        payload["sender"] = {"login": "octocat", "id": 1, "type": "User"}
    else:
        payload["sender"] = {"login": repo.owner, "id": repo.owner_id, "type": repo.owner_type}
    return payload


def every_event(repo: Repo, secret: bytes) -> list[Delivery]:
    """One delivery of every event of `EVENTS` for `repo`, signed with `secret`, in the order of GitHub's page."""
    return [deliver(event, event_payload(event, repo), secret) for event in EVENTS]
