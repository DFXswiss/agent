#!/usr/bin/env python3
"""Read-only inventory of the GitHub enforcement of the core repositories and the staged dry-run plan for hub-only
merges with Triage for people (docs/platform/runbooks/hub-only-merge-github-enforcement.md).

Run by hand only; nothing runs it automatically. The script never writes to GitHub: its client sends `GET` and nothing
else, and every write the plan names is printed as a command for a person, marked as a dry run, never executed.

- `inventory`: reads the organization and every repository (REST, unauthenticated or with `GITHUB_TOKEN`) and writes
  one JSON snapshot. A read GitHub refuses (401, 403, 404) is recorded as `unreadable` with its status, never as "none":
  an anonymous read of a private repository and an admin-only read look exactly like a missing object.
- `findings`: judges a snapshot against the target of the runbook and lists the blockers per repository, each with the
  least admin action that clears it.
- `plan`: prints, per repository and branch, the separate ruleset that restricts updates to the isolated hub App and the
  outage administrators, with its staged enable and its rollback; dry run only.
- `scan`: reads the workflow files of local clones and names every workflow that can write a protected ref, approve,
  merge or run with a write token on `pull_request_target`.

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
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Layout:
    """Which protected branches a repository has: all three, no `staging`, or `main` alone (a repository without CI)."""

    no_staging: frozenset[str] = NO_STAGING
    main_only: frozenset[str] = frozenset()

    def branches(self, repo: str) -> tuple[str, ...]:
        if repo in self.main_only:
            return ("main",)
        return tuple(b for b in BRANCHES if not (b == "staging" and repo in self.no_staging))


Opener = Callable[[urllib.request.Request], Any]


class WriteRefused(RuntimeError):
    """The client was asked for anything but a read."""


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
        if request.get_method() != "GET":  # pragma: no cover - urllib keeps the method it was given
            raise WriteRefused(request.get_method())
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
        """Every page of a list (at most 10 pages of 100); a refused page refuses the whole list."""
        items: list[Any] = []
        for page in range(1, 11):
            answer = self.get(path, per_page=100, page=page, **params)
            if not answer.ok:
                return answer
            body = answer.body
            chunk = body.get("installations", []) if isinstance(body, Mapping) else body
            if not isinstance(chunk, list):
                return answer
            items.extend(chunk)
            if len(chunk) < 100:
                break
        return Read(path, 200, items)


def read_org(client: Client, org: str) -> dict[str, Any]:
    out: dict[str, Any] = {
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
    return out


def read_repo(client: Client, org: str, repo: str, layout: Layout) -> dict[str, Any]:
    if not REPO_NAME.match(repo):
        raise ValueError(f"not a repository name: {repo!r}")
    base = f"/repos/{org}/{repo}"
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
    rulesets = out["rulesets"]
    if not rulesets.get("unreadable"):
        for ruleset in rulesets["data"]:
            detail = client.get(f"{base}/rulesets/{ruleset['id']}").record()
            out["ruleset_details"][str(ruleset["id"])] = detail
    for branch in layout.branches(repo):
        out["branch_rules"][branch] = client.pages(f"{base}/rules/branches/{branch}").record()
        out["classic_protection"][branch] = client.get(f"{base}/branches/{branch}/protection").record()
    return out


def inventory(
    client: Client, org: str = ORG, repos: Sequence[str] = PUBLIC_REPOS, layout: Layout | None = None
) -> dict[str, Any]:
    shape = layout or Layout()
    return {
        "schema": "github-enforcement-inventory/v1",
        "org": org,
        "authenticated": client.authenticated,
        "organization": read_org(client, org),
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


def _data(record: Mapping[str, Any]) -> Any:
    return None if record.get("unreadable") else record.get("data")


def _rule_types(rules: Iterable[Mapping[str, Any]]) -> set[str]:
    return {str(rule.get("type")) for rule in rules}


def judge(snapshot: Mapping[str, Any], hub_app_id: int | None, outage_team: str | None) -> list[Finding]:
    """Every gap between a snapshot and the target of the runbook; an unreadable fact is a gap of its own."""
    found = _judge_org(snapshot["organization"])
    if hub_app_id is None:
        found.append(
            Finding("org", "hub_app_missing", "no isolated hub App with a write key", "owner decides ADR-1316 D-1")
        )
    if outage_team is None:
        found.append(Finding("org", "outage_team_missing", "no named outage administrators", "owner names them"))
    for repo, data in snapshot["repositories"].items():
        found.extend(_judge_repo(repo, data, hub_app_id, outage_team))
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


def _judge_repo(repo: str, data: Mapping[str, Any], hub_app_id: int | None, outage_team: str | None) -> list[Finding]:
    found = _judge_settings(repo, data)
    found.extend(_judge_rulesets(repo, data, hub_app_id, outage_team))
    found.extend(_judge_branches(repo, data))
    found.extend(_judge_people(repo, data))
    found.extend(_judge_keys(repo, data))
    return found


def _judge_settings(repo: str, data: Mapping[str, Any]) -> list[Finding]:
    found: list[Finding] = []
    meta = _data(data["repo"])
    if meta is None:
        found.append(Finding(repo, "repo_unreadable", f"status {data['repo']['status']}", "admin read of the repo"))
    elif meta.get("allow_auto_merge") is None:
        found.append(Finding(repo, "merge_settings_unreadable", "needs push or admin read", "admin read"))
    elif meta.get("allow_auto_merge"):
        found.append(Finding(repo, "native_auto_merge", "GitHub auto-merge allowed", "admin turns it off (stage 3)"))
    return found


def _judge_rulesets(
    repo: str, data: Mapping[str, Any], hub_app_id: int | None, outage_team: str | None
) -> list[Finding]:
    found: list[Finding] = []
    rulesets = _data(data["rulesets"])
    if rulesets is None:
        found.append(Finding(repo, "rulesets_unreadable", f"status {data['rulesets']['status']}", "admin read"))
    else:
        if not any(r.get("enforcement") == "active" for r in rulesets):
            found.append(Finding(repo, "no_active_ruleset", "every ruleset disabled or none", "owner decision"))
        if not any(r.get("name") == UPDATE_RULESET for r in rulesets):
            found.append(Finding(repo, "update_restriction_missing", "no separate update ruleset", "stage 4 of plan"))
        for rid, detail in data["ruleset_details"].items():
            body = _data(detail)
            if body is None or "bypass_actors" not in body:
                # GitHub leaves `bypass_actors` out of the answer for a reader without admin rights.
                found.append(Finding(repo, "bypass_unreadable", f"ruleset {rid}", "admin read (Administration)"))
                continue
            for actor in body.get("bypass_actors") or []:
                if not _allowed_actor(actor, body.get("name"), hub_app_id, outage_team):
                    found.append(
                        Finding(repo, "bypass_actor", f"ruleset {rid}: {_actor(actor)}", "admin removes it (stage 5)")
                    )
    return found


def _judge_branches(repo: str, data: Mapping[str, Any]) -> list[Finding]:
    found: list[Finding] = []
    for branch, record in data["branch_rules"].items():
        rules = _data(record)
        if rules is None:
            found.append(Finding(repo, "branch_rules_unreadable", branch, "admin read"))
        elif not rules:
            found.append(Finding(repo, "branch_unprotected", branch, "owner restores its ruleset first"))
        elif "pull_request" not in _rule_types(rules):
            found.append(Finding(repo, "no_pull_request_rule", branch, "owner adds the PR rule"))
    for branch, record in data["classic_protection"].items():
        if record.get("status") == 200:
            found.append(Finding(repo, "classic_protection", branch, "admin inventories its push allowances"))
    return found


def _judge_keys(repo: str, data: Mapping[str, Any]) -> list[Finding]:
    found: list[Finding] = []
    keys = _data(data["keys"])
    if keys is None:
        found.append(Finding(repo, "deploy_keys_unreadable", f"status {data['keys']['status']}", "admin read"))
    else:
        for key in keys:
            if not key.get("read_only", True):
                found.append(Finding(repo, "deploy_key_write", f"key {key.get('id')}", "owner decides its removal"))
    return found


def _judge_people(repo: str, data: Mapping[str, Any]) -> list[Finding]:
    found: list[Finding] = []
    collaborators = _data(data["collaborators"])
    if collaborators is None:
        found.append(
            Finding(repo, "collaborators_unreadable", f"status {data['collaborators']['status']}", "admin read")
        )
    else:
        for person in collaborators:
            role = str(person.get("role_name") or "")
            if person.get("type") == "User" and _writes(person, role):
                found.append(Finding(repo, "human_write", f"{person.get('login')} ({role})", "stage 6: Triage"))
    teams = _data(data["teams"])
    if teams is None:
        found.append(Finding(repo, "teams_unreadable", f"status {data['teams']['status']}", "admin read"))
    else:
        for team in teams:
            permission = str(team.get("permission") or "")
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


def _allowed_actor(actor: Mapping[str, Any], ruleset: Any, hub_app_id: int | None, outage_team: str | None) -> bool:
    """Only the separate update ruleset carries bypass actors: the hub App and the outage team, both through PRs."""
    if ruleset != UPDATE_RULESET or actor.get("bypass_mode") != "pull_request":
        return False
    if actor.get("actor_type") == "Integration":
        return hub_app_id is not None and actor.get("actor_id") == hub_app_id
    return actor.get("actor_type") == "Team" and outage_team is not None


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
        if not REPO_NAME.match(repo):
            raise ValueError(f"not a repository name: {repo!r}")
        body = json.dumps(update_ruleset(shape.branches(repo), hub_app_id, outage_team_id), sort_keys=True)
        lines.append(f"# {ORG}/{repo}: create disabled, enable after the probes, roll back by disabling")
        lines.append(f"gh api --method POST repos/{ORG}/{repo}/rulesets --input - <<'JSON'\n{body}\nJSON")
        lines.append(f"gh api --method PUT repos/{ORG}/{repo}/rulesets/<id> -f enforcement=active")
        lines.append(f"gh api --method PUT repos/{ORG}/{repo}/rulesets/<id> -f enforcement=disabled  # rollback")
    return lines


# --- workflow scan ----------------------------------------------------------------------------------------------

SCAN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pushes_ref", re.compile(r"git push\b|/git/refs\b|update-ref")),
    ("merges", re.compile(r"gh pr merge|/pulls/[^ ]*/merge|mergePullRequest|enablePullRequestAutoMerge|enqueuePull")),
    ("approves", re.compile(r"/actions/runs/[^ ]*/approve|gh pr review [^\n]*--approve|event=APPROVE")),
    ("pull_request_target", re.compile(r"^\s*pull_request_target\s*:", re.MULTILINE)),
)
WRITE_TOKEN = re.compile(r"contents:\s*write")


def scan(root: Path) -> list[str]:
    """`<repo>/<workflow>: <kinds>` for every workflow under `root/<repo>/.github/workflows` that can change a ref."""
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
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    inv = sub.add_parser("inventory")
    inv.add_argument("--out", type=Path, required=True)
    fnd = sub.add_parser("findings")
    fnd.add_argument("snapshot", type=Path)
    fnd.add_argument("--hub-app-id", type=int)
    fnd.add_argument("--outage-team")
    pln = sub.add_parser("plan")
    pln.add_argument("--hub-app-id", type=int)
    pln.add_argument("--outage-team-id", type=int)
    for command in (inv, pln):
        command.add_argument("--repo", action="append", help="a repository of the mandate (default: the public ones)")
        command.add_argument("--no-staging", action="append", default=[], help="a repository without staging")
        command.add_argument("--main-only", action="append", default=[], help="a repository with main alone")
    scn = sub.add_parser("scan")
    scn.add_argument("root", type=Path)
    args = parser.parse_args(argv)
    if args.command in {"inventory", "plan"}:
        layout = Layout(NO_STAGING | frozenset(args.no_staging), frozenset(args.main_only))
        repos = args.repo or list(PUBLIC_REPOS)
    if args.command == "inventory":
        client = Client(os.environ.get("GITHUB_TOKEN") or None, opener)
        snapshot = inventory(client, ORG, repos, layout)
        args.out.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"{len(client.calls)} reads, snapshot {args.out}")
        return 0
    if args.command == "findings":
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        findings = judge(snapshot, args.hub_app_id, args.outage_team)
        for finding in findings:
            print(finding.line())
        return 1 if findings else 0
    if args.command == "plan":
        print("\n".join(plan(repos, args.hub_app_id, args.outage_team_id, layout)))
        return 0
    for line in scan(args.root):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
