#!/usr/bin/env python3
"""Read-only inventory of the GitHub enforcement of the core repositories and the staged dry-run plan for hub-only
merges with Triage for people (docs/platform/runbooks/hub-only-merge-github-enforcement.md).

Run by hand only; nothing runs it automatically. The script never writes to GitHub: its client sends `GET` and nothing
else, and every write the plan names is printed as a command for a person, marked as a dry run, never executed.

- `inventory`: reads the organization and every repository (REST, unauthenticated or with `GITHUB_TOKEN`) and writes
  one JSON snapshot. A read GitHub refuses (401, 403, 404) is recorded as `unreadable` with its status, never as "none":
  an anonymous read of a private repository and an admin-only read look exactly like a missing object. A list longer
  than `PAGES_MAX` pages is recorded as unreadable too, never as complete.
- `findings`: judges a snapshot against the target of the runbook and lists the gaps per repository, each with the
  least admin action that clears it. GitHub shows a ruleset's bypass actors only to a caller who may write rulesets,
  so the bypass lists come from the rulesets an owner exported on GitHub (`--ruleset-export`); an empty or missing list
  of the API counts as unreadable.
- `plan`: prints, per repository and branch, the separate ruleset that restricts updates to the isolated hub App and the
  outage administrators, with its staged enable and its rollback; dry run only.
- `scan`: a heuristic over the workflow files of local clones that names workflows which look like they push a ref,
  merge, approve or run on `pull_request_target`; a person reads every workflow it does not name as well.

agent-resources: cpus=1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

API = "https://api.github.com"
ORG = "DFXswiss"
PUBLIC_REPOS = ("agent", "app", "front-api", "wallet-api", "packages", "docs")
"""The public repositories of the owner's mandate. Its private repositories are named on the command line with `--repo`
only, since nothing in this public repository names a private one (CONTRIBUTING.md)."""
REPO_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
BRANCHES = ("develop", "staging", "main")
NO_STAGING = frozenset({"docs", "packages"})
"""Public repositories without a `staging` branch by design: their release path is `develop` -> `main`."""
WRITE_ROLES = frozenset({"write", "maintain", "admin", "push"})
UPDATE_RULESET = "hub-only ref updates"
"""The name of the separate ruleset of the plan; its only rule is `update`."""
PAGES_MAX = 10
NOT_A_LIST = 0
"""The status of a list read whose answer was no list, or that had more than `PAGES_MAX` full pages."""
NOT_PROTECTED = "Branch not protected"
"""GitHub's 404 message for a branch without classic protection; every other refusal leaves it unknown."""

Opener = Callable[[urllib.request.Request], Any]


@dataclass(frozen=True)
class Layout:
    """Which protected branches a repository has: all three, no `staging`, or `main` alone (a repository without CI)."""

    no_staging: frozenset[str] = NO_STAGING
    main_only: frozenset[str] = frozenset()

    def branches(self, repo: str) -> tuple[str, ...]:
        if repo in self.main_only:
            return ("main",)
        return tuple(b for b in BRANCHES if not (b == "staging" and repo in self.no_staging))


@dataclass(frozen=True)
class Read:
    """One answer of GitHub: `status` 200 with `body`, or the refusal's status and message."""

    path: str
    status: int
    body: Any

    @property
    def ok(self) -> bool:
        return self.status == 200

    def record(self) -> dict[str, Any]:
        if self.ok:
            return {"status": 200, "data": self.body}
        return {"status": self.status, "unreadable": True, "message": _message(self.body)}


def _message(body: Any) -> str:
    if isinstance(body, Mapping):
        return str(body.get("message", ""))[:200]
    return ""


def _repo_name(repo: str) -> str:
    if not REPO_NAME.match(repo):
        raise ValueError(f"not a repository name: {repo!r}")
    return repo


class Client:
    """A GitHub REST client that can only read: `get` is its one method and the request it builds is always `GET`."""

    def __init__(self, token: str | None, opener: Opener | None = None) -> None:
        self._token = token
        self._open: Opener = opener or (lambda request: urllib.request.urlopen(request, timeout=30))
        self.calls: list[str] = []

    @property
    def authenticated(self) -> bool:
        return self._token is not None

    def get(self, path: str, **params: str | int) -> Read:
        if not path.startswith("/") or "://" in path:
            raise ValueError(f"not an API path: {path!r}")
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        request = urllib.request.Request(f"{API}{path}{query}", method="GET")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if self._token:
            request.add_header("Authorization", f"Bearer {self._token}")
        self.calls.append(f"GET {path}{query}")
        try:
            with self._open(request) as response:
                return Read(path, int(response.status), json.loads(response.read() or b"null"))
        except urllib.error.HTTPError as error:
            try:
                body = json.loads(error.read() or b"null")
            except ValueError:
                body = None
            return Read(path, int(error.code), body)

    def pages(self, path: str, **params: str | int) -> Read:
        """Every page of a list; a refused page, an answer that is no list or a list over `PAGES_MAX` pages is
        unreadable as a whole, never a partial list."""
        items: list[Any] = []
        for page in range(1, PAGES_MAX + 1):
            answer = self.get(path, per_page=100, page=page, **params)
            if not answer.ok:
                return answer
            body = answer.body
            chunk = body.get("installations") if isinstance(body, Mapping) else body
            if not isinstance(chunk, list):
                return Read(path, NOT_A_LIST, {"message": "the answer is no list"})
            items.extend(chunk)
            if len(chunk) < 100:
                return Read(path, 200, items)
        return Read(path, NOT_A_LIST, {"message": f"more than {PAGES_MAX * 100} entries, list not complete"})


def read_org(client: Client, org: str) -> dict[str, Any]:
    return {
        "org": client.get(f"/orgs/{org}").record(),
        "rulesets": client.pages(f"/orgs/{org}/rulesets").record(),
        "admins": client.pages(f"/orgs/{org}/members", role="admin").record(),
        "outside_collaborators": client.pages(f"/orgs/{org}/outside_collaborators").record(),
        "teams": client.pages(f"/orgs/{org}/teams").record(),
        "custom_repository_roles": client.get(f"/orgs/{org}/custom-repository-roles").record(),
        "installations": client.pages(f"/orgs/{org}/installations").record(),
        "actions_permissions": client.get(f"/orgs/{org}/actions/permissions").record(),
        "workflow_permissions": client.get(f"/orgs/{org}/actions/permissions/workflow").record(),
    }


def read_repo(client: Client, org: str, repo: str, layout: Layout) -> dict[str, Any]:
    base = f"/repos/{org}/{_repo_name(repo)}"
    out: dict[str, Any] = {
        "repo": client.get(base).record(),
        "rulesets": client.pages(f"{base}/rulesets", includes_parents="true").record(),
        "ruleset_details": {},
        "branch_rules": {},
        "classic_protection": {},
        "collaborators": client.pages(f"{base}/collaborators", affiliation="all").record(),
        "teams": client.pages(f"{base}/teams").record(),
        "keys": client.pages(f"{base}/keys").record(),
        "actions_permissions": client.get(f"{base}/actions/permissions").record(),
        "workflow_permissions": client.get(f"{base}/actions/permissions/workflow").record(),
    }
    for ruleset in out["rulesets"].get("data") or []:
        out["ruleset_details"][str(ruleset["id"])] = client.get(f"{base}/rulesets/{ruleset['id']}").record()
    for branch in layout.branches(repo):
        out["branch_rules"][branch] = client.pages(f"{base}/rules/branches/{branch}").record()
        out["classic_protection"][branch] = client.get(f"{base}/branches/{branch}/protection").record()
    return out


def read_outage_team(client: Client, org: str, slug: str) -> dict[str, Any]:
    """The outage team as GitHub knows it: its ID and its members, never a list a person typed."""
    if not REPO_NAME.match(slug):
        raise ValueError(f"not a team slug: {slug!r}")
    return {
        "slug": slug,
        "team": client.get(f"/orgs/{org}/teams/{slug}").record(),
        "members": client.pages(f"/orgs/{org}/teams/{slug}/members").record(),
    }


def inventory(
    client: Client,
    org: str = ORG,
    repos: Sequence[str] = PUBLIC_REPOS,
    layout: Layout | None = None,
    outage_team: str | None = None,
) -> dict[str, Any]:
    shape = layout or Layout()
    return {
        "schema": "github-enforcement-inventory/v1",
        "org": org,
        "authenticated": client.authenticated,
        "organization": read_org(client, org),
        "outage_team": read_outage_team(client, org, outage_team) if outage_team else None,
        "repositories": {repo: read_repo(client, org, repo, shape) for repo in repos},
    }


# --- findings ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    repo: str
    code: str
    detail: str
    action: str

    def line(self) -> str:
        return f"{self.repo}: {self.code}: {self.detail} -> {self.action}"


@dataclass(frozen=True)
class Target:
    """The target's identities, and the rulesets an owner exported on GitHub per repository (by ID and by name).

    `outage_admins` are the logins of the outage team's members as the inventory read them (`target_of`): they keep
    their role, and they are the only people who may be organization owners, since an owner's role on a repository
    cannot be lowered."""

    hub_app_id: int | None = None
    outage_team_id: int | None = None
    exports: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(default_factory=dict)
    outage_admins: frozenset[str] = frozenset()


OUTAGE_MAX = 2
"""The outage team has at most this many members (target point 7 of the runbook)."""


def target_of(
    snapshot: Mapping[str, Any], hub_app_id: int | None, exports: Mapping[str, Mapping[str, Mapping[str, Any]]]
) -> Target:
    """The target with the outage team's ID and members from the snapshot; an unreadable team gives none of them."""
    entry = snapshot.get("outage_team") or {}
    team = _data(entry["team"]) if entry else None
    members = _data(entry["members"]) if entry else None
    if team is None or members is None:
        return Target(hub_app_id, None, exports)
    return Target(hub_app_id, int(team["id"]), exports, frozenset(str(p.get("login")) for p in members))


def _judge_outage(snapshot: Mapping[str, Any]) -> list[Finding]:
    entry = snapshot.get("outage_team")
    if not entry:
        return []
    if entry["team"].get("unreadable") or entry["members"].get("unreadable"):
        return [Finding("org", "outage_team_unreadable", str(entry.get("slug")), "admin read (Members: read)")]
    size = len(entry["members"]["data"])
    if size > OUTAGE_MAX:
        return [Finding("org", "outage_team_too_large", f"{size} members", f"owner keeps at most {OUTAGE_MAX}")]
    return []


def _data(record: Mapping[str, Any]) -> Any:
    return None if record.get("unreadable") else record.get("data")


def _rule_types(rules: Iterable[Mapping[str, Any]]) -> list[str]:
    return [str(rule.get("type")) for rule in rules]


def judge(snapshot: Mapping[str, Any], target: Target) -> list[Finding]:
    """Every gap between a snapshot and the target of the runbook; an unreadable fact is a gap of its own."""
    found = _judge_org(snapshot["organization"])
    found.extend(_judge_outage(snapshot))
    owners = {str(person.get("login")) for person in _data(snapshot["organization"]["admins"]) or []}
    found.extend(
        Finding("org", "owner_not_outage_admin", login, "owner keeps only the outage administrators as owners")
        for login in sorted(owners - target.outage_admins)
    )
    if target.hub_app_id is None:
        found.append(
            Finding("org", "hub_app_missing", "no isolated hub App with a write key", "owner decides ADR-1316 D-1")
        )
    if target.outage_team_id is None:
        found.append(Finding("org", "outage_team_missing", "no named outage administrators", "owner names them"))
    for repo, data in snapshot["repositories"].items():
        found.extend(_judge_settings(repo, data))
        found.extend(_judge_rulesets(repo, data, target))
        found.extend(_judge_branches(repo, data, _update_ruleset_ids(data)))
        found.extend(_judge_people(repo, data, target, frozenset(owners)))
        found.extend(_judge_keys(repo, data))
    return found


def _judge_org(org: Mapping[str, Any]) -> list[Finding]:
    found: list[Finding] = []
    org_data = _data(org["org"])
    if org_data is None:
        found.append(Finding("org", "org_unreadable", "organization settings", "admin read (Administration: read)"))
    else:
        base = org_data.get("default_repository_permission")
        if base is None:
            found.append(Finding("org", "base_permission_unreadable", "base role not in the answer", "admin read"))
        elif base not in {"read", "none"}:
            found.append(Finding("org", "base_permission", f"base role {base}", "owner sets base role to read"))
    workflow = _data(org["workflow_permissions"])
    if workflow is None:
        found.append(Finding("org", "workflow_permissions_unreadable", "Actions token defaults", "admin read"))
    else:
        if workflow.get("can_approve_pull_request_reviews"):
            found.append(Finding("org", "actions_can_approve", "Actions may approve PRs", "owner turns it off"))
        if workflow.get("default_workflow_permissions") != "read":
            found.append(Finding("org", "actions_token_write", "default token writes", "owner sets it to read"))
    for key in ("admins", "outside_collaborators", "teams", "custom_repository_roles", "installations", "rulesets"):
        if org[key].get("unreadable"):
            found.append(Finding("org", f"{key}_unreadable", f"status {org[key]['status']}", "admin read"))
    return found


def _judge_settings(repo: str, data: Mapping[str, Any]) -> list[Finding]:
    meta = _data(data["repo"])
    if meta is None:
        return [Finding(repo, "repo_unreadable", f"status {data['repo']['status']}", "admin read of the repo")]
    if meta.get("allow_auto_merge") is None:
        return [Finding(repo, "merge_settings_unreadable", "needs push or admin read", "admin read")]
    if meta.get("allow_auto_merge"):
        return [Finding(repo, "native_auto_merge", "GitHub auto-merge allowed", "admin turns it off (stage 3)")]
    return []


def _is_update_shape(body: Mapping[str, Any]) -> bool:
    """The separate ruleset: its name and exactly one rule, `update`, so a bypass of it skips no other rule."""
    return body.get("name") == UPDATE_RULESET and _rule_types(body.get("rules") or []) == ["update"]


def _update_ruleset_ids(data: Mapping[str, Any]) -> set[str]:
    """The IDs of the repository's active update-only rulesets."""
    out: set[str] = set()
    for rid, detail in data["ruleset_details"].items():
        body = _data(detail)
        if body is not None and _is_update_shape(body) and body.get("enforcement") == "active":
            out.add(str(rid))
    return out


def _judge_rulesets(repo: str, data: Mapping[str, Any], target: Target) -> list[Finding]:
    rulesets = _data(data["rulesets"])
    if rulesets is None:
        return [Finding(repo, "rulesets_unreadable", f"status {data['rulesets']['status']}", "admin read")]
    found: list[Finding] = []
    if not any(r.get("enforcement") == "active" for r in rulesets):
        found.append(Finding(repo, "no_active_ruleset", "every ruleset disabled or none", "owner decision"))
    exports = target.exports.get(repo, {})
    for rid, detail in data["ruleset_details"].items():
        body = _data(detail)
        if body is None:
            found.append(Finding(repo, "ruleset_unreadable", f"ruleset {rid}", "admin read"))
            continue
        export = exports.get(rid) or exports.get(str(body.get("name")))
        actors = (export if export is not None else body).get("bypass_actors")
        if export is None and not actors:
            # GitHub hides the list from a caller who cannot write rulesets: an empty or missing list proves nothing.
            found.append(Finding(repo, "bypass_unreadable", f"ruleset {rid}", "owner exports the ruleset"))
            continue
        for actor in actors or []:
            if not _allowed_actor(actor, body, target):
                found.append(
                    Finding(repo, "bypass_actor", f"ruleset {rid}: {_actor(actor)}", "admin removes it (stage 5)")
                )
    if not _update_ruleset_ids(data):
        found.append(Finding(repo, "update_restriction_missing", "no active update-only ruleset", "stage 4 of plan"))
    return found


def _judge_branches(repo: str, data: Mapping[str, Any], update_ids: set[str]) -> list[Finding]:
    found: list[Finding] = []
    for branch, record in data["branch_rules"].items():
        rules = _data(record)
        if rules is None:
            found.append(Finding(repo, "branch_rules_unreadable", branch, "admin read"))
            continue
        if not rules:
            found.append(Finding(repo, "branch_unprotected", branch, "owner restores its ruleset first"))
        elif "pull_request" not in _rule_types(rules):
            found.append(Finding(repo, "no_pull_request_rule", branch, "owner adds the PR rule"))
        if not any(r.get("type") == "update" and str(r.get("ruleset_id")) in update_ids for r in rules):
            found.append(Finding(repo, "update_rule_missing", branch, "stage 4: the update ruleset covers it"))
    for branch, record in data["classic_protection"].items():
        if record.get("status") == 200:
            found.append(Finding(repo, "classic_protection", branch, "admin inventories its push allowances"))
        elif not (record.get("status") == 404 and record.get("message") == NOT_PROTECTED):
            found.append(Finding(repo, "classic_protection_unreadable", branch, "admin read"))
    return found


def _judge_keys(repo: str, data: Mapping[str, Any]) -> list[Finding]:
    keys = _data(data["keys"])
    if keys is None:
        return [Finding(repo, "deploy_keys_unreadable", f"status {data['keys']['status']}", "admin read")]
    return [
        Finding(repo, "deploy_key_write", f"key {key.get('id')}", "owner decides its removal")
        for key in keys
        if not key.get("read_only", True)
    ]


def _judge_people(repo: str, data: Mapping[str, Any], target: Target, owners: frozenset[str]) -> list[Finding]:
    """Write access of people and teams; the outage team and its members keep their role, and owners are judged once
    at the organization (`owner_not_outage_admin`), since their role on a repository cannot be lowered."""
    found: list[Finding] = []
    keep = target.outage_admins | owners
    collaborators = _data(data["collaborators"])
    if collaborators is None:
        found.append(
            Finding(repo, "collaborators_unreadable", f"status {data['collaborators']['status']}", "admin read")
        )
    else:
        for person in collaborators:
            role = str(person.get("role_name") or "")
            if person.get("login") in keep:
                continue
            if person.get("type") == "User" and _writes(person, role):
                found.append(Finding(repo, "human_write", f"{person.get('login')} ({role})", "stage 6: Triage"))
    teams = _data(data["teams"])
    if teams is None:
        found.append(Finding(repo, "teams_unreadable", f"status {data['teams']['status']}", "admin read"))
    else:
        for team in teams:
            permission = str(team.get("permission") or "")
            if target.outage_team_id is not None and team.get("id") == target.outage_team_id:
                continue
            if _writes(team, permission):
                parent = (team.get("parent") or {}).get("slug")
                via = f", nested in {parent}" if parent else ""
                found.append(Finding(repo, "team_write", f"{team.get('slug')} ({permission}{via})", "stage 6: Triage"))
    return found


def _writes(holder: Mapping[str, Any], role: str) -> bool:
    """Write access by the permission flags GitHub resolves, so a custom role on a write base counts as well."""
    flags = holder.get("permissions") or {}
    return role in WRITE_ROLES or any(flags.get(k) for k in ("push", "maintain", "admin"))


def _actor(actor: Mapping[str, Any]) -> str:
    return f"{actor.get('actor_type')}:{actor.get('actor_id')}:{actor.get('bypass_mode')}"


def _allowed_actor(actor: Mapping[str, Any], ruleset: Mapping[str, Any], target: Target) -> bool:
    """Only the update-only ruleset carries bypass actors: the hub App and the outage team, both through PRs."""
    if not _is_update_shape(ruleset) or actor.get("bypass_mode") != "pull_request":
        return False
    expected = {"Integration": target.hub_app_id, "Team": target.outage_team_id}.get(str(actor.get("actor_type")))
    return expected is not None and actor.get("actor_id") == expected


def load_exports(root: Path) -> dict[str, dict[str, Mapping[str, Any]]]:
    """`<root>/<repo>/*.json`: the rulesets an owner exported on GitHub, keyed by their ID and by their name."""
    out: dict[str, dict[str, Mapping[str, Any]]] = {}
    for path in sorted(root.glob("*/*.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        keys = out.setdefault(_repo_name(path.parent.name), {})
        if "id" in body:
            keys[str(body["id"])] = body
        keys[str(body.get("name"))] = body
    return out


# --- plan -------------------------------------------------------------------------------------------------------


def update_ruleset(branches: Sequence[str], hub_app_id: int, outage_team_id: int) -> dict[str, Any]:
    """The separate ruleset: its only rule restricts updates, so its bypass skips nothing of the other rulesets."""
    return {
        "name": UPDATE_RULESET,
        "target": "branch",
        "enforcement": "disabled",
        "conditions": {"ref_name": {"include": [f"refs/heads/{b}" for b in branches], "exclude": []}},
        "rules": [{"type": "update", "parameters": {"update_allows_fetch_and_merge": False}}],
        "bypass_actors": [
            {"actor_type": "Integration", "actor_id": hub_app_id, "bypass_mode": "pull_request"},
            {"actor_type": "Team", "actor_id": outage_team_id, "bypass_mode": "pull_request"},
        ],
    }


def plan(
    repos: Sequence[str], hub_app_id: int | None, outage_team_id: int | None, layout: Layout | None = None
) -> list[str]:
    """The dry-run commands per repository; nothing runs them. Without the hub App or the team the plan is blocked."""
    shape = layout or Layout()
    lines = ["# DRY RUN - nothing below was executed; a person runs each step after its gate in the runbook."]
    if hub_app_id is None or outage_team_id is None:
        lines.append("# BLOCKED: --hub-app-id (ADR-1316 D-1) and --outage-team-id are required for a plan.")
        return lines
    for repo in repos:
        body = json.dumps(update_ruleset(shape.branches(_repo_name(repo)), hub_app_id, outage_team_id), sort_keys=True)
        lines.append(f"# {ORG}/{repo}: create disabled, enable after the probes, roll back by disabling")
        if repo == "agent":
            lines.append("# agent: develop takes the merge queue or this ruleset until the queue probe passed")
        lines.append(f"gh api --method POST repos/{ORG}/{repo}/rulesets --input - <<'JSON'\n{body}\nJSON")
        lines.append(f"gh api --method PUT repos/{ORG}/{repo}/rulesets/<id> -f enforcement=active")
        lines.append(f"gh api --method PUT repos/{ORG}/{repo}/rulesets/<id> -f enforcement=disabled  # rollback")
    return lines


# --- stages -----------------------------------------------------------------------------------------------------

NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
"""A GitHub login or team slug as the stage scripts accept it; anything else stops the generation."""
HEADER = (
    "#!/usr/bin/env bash",
    "# Generated by scripts/github_enforcement_inventory.py stages; an organization owner runs it with an owner's gh",
    "# login, after the gate of its stage in docs/platform/runbooks/hub-only-merge-github-enforcement.md.",
    "set -euo pipefail",
)
RELEASE_BASES = frozenset({"staging", "main"})


class Blocked(ValueError):
    """The snapshot or the exports do not hold what a stage needs; nothing is generated."""


def _name(value: Any) -> str:
    text = str(value)
    if not NAME.match(text):
        raise Blocked(f"not a GitHub login or slug: {text!r}")
    return text


def _json(body: Any) -> str:
    return "<<'JSON'\n" + json.dumps(body, sort_keys=True) + "\nJSON"


def _readable(record: Mapping[str, Any], what: str) -> Any:
    data = _data(record)
    if data is None:
        raise Blocked(f"{what} is unreadable in the snapshot; run the inventory with the owner's read token")
    return data


def _stage_settings(snapshot: Mapping[str, Any], repos: Sequence[str]) -> tuple[list[str], list[str]]:
    org = snapshot["organization"]
    workflow = _readable(org["workflow_permissions"], "the organization's Actions token defaults")
    base = _readable(org["org"], "the organization")["default_repository_permission"]
    run = [
        f"gh api --method PUT orgs/{ORG}/actions/permissions/workflow"
        " -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false",
        f"gh api --method PATCH orgs/{ORG} -f default_repository_permission=read",
    ]
    back = [
        f"gh api --method PUT orgs/{ORG}/actions/permissions/workflow"
        f" -f default_workflow_permissions={_name(workflow['default_workflow_permissions'])}"
        f" -F can_approve_pull_request_reviews={str(bool(workflow['can_approve_pull_request_reviews'])).lower()}",
        f"gh api --method PATCH orgs/{ORG} -f default_repository_permission={_name(base)}",
    ]
    for repo in repos:
        meta = _readable(snapshot["repositories"][repo]["repo"], f"{repo}")
        run.append(f"gh api --method PATCH repos/{ORG}/{repo} -F allow_auto_merge=false")
        was = str(bool(meta["allow_auto_merge"])).lower()
        back.append(f"gh api --method PATCH repos/{ORG}/{repo} -F allow_auto_merge={was}")
    return run, back


def _stage_update(repos: Sequence[str], layout: Layout, hub_app_id: int, team_id: int) -> tuple[list[str], list[str]]:
    run: list[str] = []
    back: list[str] = []
    for repo in repos:
        body = update_ruleset(layout.branches(repo), hub_app_id, team_id)
        run.append(f"id=$(gh api --method POST repos/{ORG}/{repo}/rulesets --jq .id --input - {_json(body)})")
        run.append(f'gh api --method PUT "repos/{ORG}/{repo}/rulesets/$id" -f enforcement=active')
        back.append(
            f"gh api repos/{ORG}/{repo}/rulesets --jq '.[] | select(.name == \"{UPDATE_RULESET}\") | .id'"
            " | while read -r id; do"
            f' gh api --method PUT "repos/{ORG}/{repo}/rulesets/$id" -f enforcement=disabled; done'
        )
    return run, back


def _released(rules: list[dict[str, Any]], release: bool) -> list[dict[str, Any]]:
    """The rules of a ruleset without a GitHub approval where it guards a release base: people hold Triage, so their
    approval cannot count; the two key approvals in the hub replace it (ADR-1684)."""
    out = []
    for rule in rules:
        if release and rule.get("type") == "pull_request":
            parameters = {**(rule.get("parameters") or {}), "required_approving_review_count": 0}
            out.append({**rule, "parameters": parameters})
        else:
            out.append(rule)
    return out


def _guards_release(body: Mapping[str, Any]) -> bool:
    include = ((body.get("conditions") or {}).get("ref_name") or {}).get("include") or []
    return any(str(ref).removeprefix("refs/heads/") in RELEASE_BASES for ref in include)


def _stage_rulesets(
    snapshot: Mapping[str, Any], repos: Sequence[str], exports: Mapping[str, Mapping[str, Mapping[str, Any]]]
) -> tuple[list[str], list[str]]:
    """Every existing ruleset without bypass actors, and without a GitHub approval on a release base; the rollback puts
    the exported ruleset back as it was."""
    run: list[str] = []
    back: list[str] = []
    for repo in repos:
        listed = _readable(snapshot["repositories"][repo]["rulesets"], f"the rulesets of {repo}")
        for ruleset in listed:
            if ruleset.get("name") == UPDATE_RULESET or ruleset.get("source_type", "Repository") != "Repository":
                continue
            export = exports.get(repo, {}).get(str(ruleset["id"])) or exports.get(repo, {}).get(str(ruleset["name"]))
            if export is None:
                raise Blocked(f"{repo}: ruleset {ruleset['id']} has no export; export every ruleset first")
            keep = {k: export[k] for k in ("name", "target", "enforcement", "conditions") if k in export}
            rules = _released(list(export.get("rules") or []), _guards_release(export))
            new = {**keep, "rules": rules, "bypass_actors": []}
            old = {**keep, "rules": list(export.get("rules") or []), "bypass_actors": export.get("bypass_actors") or []}
            path = f"repos/{ORG}/{repo}/rulesets/{int(ruleset['id'])}"
            run.append(f"gh api --method PUT {path} --input - {_json(new)}")
            back.append(f"gh api --method PUT {path} --input - {_json(old)}")
    return run, back


def _stage_triage(snapshot: Mapping[str, Any], repos: Sequence[str], target: Target) -> tuple[list[str], list[str]]:
    """Write, maintain and admin of people and teams to Triage per repository; the outage team and its members keep
    their role, and every owner who is no outage administrator becomes a member."""
    run: list[str] = []
    back: list[str] = []
    owners = {str(p.get("login")) for p in _readable(snapshot["organization"]["admins"], "the owners")}
    for login in sorted(owners - target.outage_admins):
        run.append(f"gh api --method PUT orgs/{ORG}/memberships/{_name(login)} -f role=member")
        back.append(f"gh api --method PUT orgs/{ORG}/memberships/{_name(login)} -f role=admin")
    keep = target.outage_admins | owners
    for repo in repos:
        data = snapshot["repositories"][repo]
        for team in _readable(data["teams"], f"the teams of {repo}"):
            permission = str(team.get("permission") or "")
            if team.get("id") == target.outage_team_id or not _writes(team, permission):
                continue
            path = f"orgs/{ORG}/teams/{_name(team['slug'])}/repos/{ORG}/{repo}"
            run.append(f"gh api --method PUT {path} -f permission=triage")
            back.append(f"gh api --method PUT {path} -f permission={_name(permission)}")
        for person in _readable(data["collaborators"], f"the collaborators of {repo}"):
            role = str(person.get("role_name") or "")
            if person.get("type") != "User" or person.get("login") in keep or not _writes(person, role):
                continue
            path = f"repos/{ORG}/{repo}/collaborators/{_name(person['login'])}"
            run.append(f"gh api --method PUT {path} -f permission=triage")
            back.append(f"gh api --method PUT {path} -f permission={_name(role)}")
    return run, back


def stages(
    snapshot: Mapping[str, Any],
    exports: Mapping[str, Mapping[str, Mapping[str, Any]]],
    hub_app_id: int | None,
    layout: Layout | None = None,
) -> dict[str, str]:
    """The owner's scripts of stages 3 to 6 with one rollback script each, from one snapshot and the exports
    (`<stage>.sh`, `<stage>.rollback.sh`); `Blocked` when the hub App, the outage team or a read is missing."""
    target = target_of(snapshot, hub_app_id, exports)
    if target.hub_app_id is None or target.outage_team_id is None:
        raise Blocked("the hub App (--hub-app-id, ADR-1316 D-1) and a readable outage team are required")
    outage = _judge_outage(snapshot)
    if outage:
        raise Blocked(outage[0].line())
    repos = [_repo_name(repo) for repo in snapshot["repositories"]]
    shape = layout or Layout()
    made = {
        "stage-3-settings": _stage_settings(snapshot, repos),
        "stage-4-update-rulesets": _stage_update(repos, shape, target.hub_app_id, target.outage_team_id),
        "stage-5-rulesets": _stage_rulesets(snapshot, repos, exports),
        "stage-6-triage": _stage_triage(snapshot, repos, target),
    }
    out: dict[str, str] = {}
    for stage, (run, back) in made.items():
        out[f"{stage}.sh"] = "\n".join([*HEADER, *run]) + "\n"
        out[f"{stage}.rollback.sh"] = "\n".join([*HEADER, *reversed(back)]) + "\n"
    return out


# --- workflow scan ----------------------------------------------------------------------------------------------

SCAN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pushes_ref", re.compile(r"git push\b|/git/refs\b|update-ref|\bgit\.(updateRef|createRef|deleteRef)\b")),
    (
        "merges",
        re.compile(
            r"gh pr merge|/pulls/[^ ]*/merge|mergePullRequest|enablePullRequestAutoMerge|enqueuePull"
            r"|\bpulls\.merge\b|/merges\b"
        ),
    ),
    (
        "approves",
        re.compile(
            r"/actions/runs/[^ ]*/approve|gh pr review [^\n]*--approve|event=APPROVE"
            r"|event:\s*['\"]APPROVE['\"]|\bactions\.approveWorkflowRun\b"
        ),
    ),
    ("pull_request_target", re.compile(r"^\s*pull_request_target\s*:", re.MULTILINE)),
)
WRITE_TOKEN = re.compile(r"contents:\s*write|permissions:\s*write-all")


def scan(root: Path) -> list[str]:
    """`<repo>/<workflow>: <kinds>` for each workflow under `root/<repo>/.github/workflows` the heuristic matches."""
    out: list[str] = []
    for path in sorted(root.glob("*/.github/workflows/*.y*ml")):
        text = path.read_text(encoding="utf-8", errors="replace")
        kinds = [name for name, pattern in SCAN_PATTERNS if pattern.search(text)]
        if kinds and WRITE_TOKEN.search(text):
            kinds.append("contents_write")
        if kinds:
            out.append(f"{path.parents[2].name}/{path.name}: {','.join(kinds)}")
    return out


# --- entry point ------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, opener: Opener | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    inv = sub.add_parser("inventory")
    inv.add_argument("--out", type=Path, required=True)
    inv.add_argument("--outage-team", help="the slug of the outage team; its ID and members are read from GitHub")
    fnd = sub.add_parser("findings")
    fnd.add_argument("snapshot", type=Path)
    fnd.add_argument("--ruleset-export", type=Path, help="<dir>/<repo>/*.json exported on GitHub by an owner")
    pln = sub.add_parser("plan")
    pln.add_argument("--outage-team-id", type=int)
    stg = sub.add_parser("stages")
    stg.add_argument("snapshot", type=Path)
    stg.add_argument("--ruleset-export", type=Path, required=True)
    stg.add_argument("--out", type=Path, required=True)
    for command in (fnd, pln, stg):
        command.add_argument("--hub-app-id", type=int)
    for command in (inv, pln, stg):
        command.add_argument("--repo", action="append", help="a repository of the mandate (default: the public ones)")
        command.add_argument("--no-staging", action="append", default=[], help="a repository without staging")
        command.add_argument("--main-only", action="append", default=[], help="a repository with main alone")
    scn = sub.add_parser("scan")
    scn.add_argument("root", type=Path)
    args = parser.parse_args(argv)
    if args.command == "findings":
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        exports = load_exports(args.ruleset_export) if args.ruleset_export else {}
        findings = judge(snapshot, target_of(snapshot, args.hub_app_id, exports))
        for finding in findings:
            print(finding.line())
        return 1 if findings else 0
    if args.command == "scan":
        for line in scan(args.root):
            print(line)
        return 0
    layout = Layout(NO_STAGING | frozenset(args.no_staging), frozenset(args.main_only))
    if args.command == "stages":
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        try:
            scripts = stages(snapshot, load_exports(args.ruleset_export), args.hub_app_id, layout)
        except Blocked as blocked:
            print(f"BLOCKED: {blocked}")
            return 1
        args.out.mkdir(parents=True, exist_ok=True)
        for name, text in scripts.items():
            (args.out / name).write_text(text, encoding="utf-8")
        print(f"{len(scripts)} scripts in {args.out}")
        return 0
    repos = args.repo or list(PUBLIC_REPOS)
    if args.command == "plan":
        print("\n".join(plan(repos, args.hub_app_id, args.outage_team_id, layout)))
        return 0
    client = Client(os.environ.get("GITHUB_TOKEN") or None, opener)
    snapshot = inventory(client, ORG, repos, layout, args.outage_team)
    args.out.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(client.calls)} reads, snapshot {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
