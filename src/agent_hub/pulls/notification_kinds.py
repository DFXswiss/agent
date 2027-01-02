"""The notification kinds of the red branches (ADR-4979), registered with the mechanism
(`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

- kinds `branch.red` and `branch.green`: a listed branch of a core repository turned red, and it is green again;
- `ref` `<red phase>:<causes joined by commas>:<owner>/<name>:<branch>`, `detail` `{red, causes, repo, branch}`; the
  causes are those of `agent_hub.pulls.redbranch.rules.KINDS`;
- target `repo_branches` `{org, owner, name}`: the page of everything behind the red branches of the repository;
- preference key `branches`, one for both.

The names of a repository and a branch come from GitHub: they are taken as plain data of a bounded form alone, and a
reference of another form has no detail and is not answered (`named`), so a client shows its plain sentence. The rows
come from
`agent_hub.pulls.redbranch.notices`; they tell of no task, so `agent_hub.notifications.work.notify` has no part in them.
"""

from __future__ import annotations

import re

from agent_hub.crypto.ids import is_uuid7
from agent_hub.notifications.kinds import Detail, NotificationKind
from agent_hub.pulls.redbranch.rules import KINDS as CAUSES

BRANCH_RED = "branch.red"
BRANCH_GREEN = "branch.green"
PREFERENCE = "branches"
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
BRANCH_RE = re.compile(r"[!-9;-~]{1,255}")
"""Printable ASCII without a space and without the colon, which no branch of git has."""


def _detail(ref: str | None) -> Detail | None:
    """`{red, causes, repo, branch}` of a reference (module docstring), None for another form."""
    parts = (ref or "").split(":")
    if len(parts) != 4 or not is_uuid7(parts[0]):
        return None
    red, named, repo, branch = parts
    causes = named.split(",")
    if not set(causes) <= set(CAUSES) or len(set(causes)) != len(causes):
        return None
    if REPO_RE.fullmatch(repo) is None or BRANCH_RE.fullmatch(branch) is None:
        return None
    return {"red": red, "causes": causes, "repo": repo, "branch": branch}


def _target(org: str, ref: str | None) -> Detail:
    """The page of the repository's branches; the organization's home for a reference of another form."""
    found = _detail(ref)
    if found is None:
        return {"kind": "org", "org": org}
    owner, name = found["repo"].split("/")
    return {"kind": "repo_branches", "org": org, "owner": owner, "name": name}


KINDS = {
    BRANCH_RED: NotificationKind(preference="branches", detail=_detail, target=_target, named=True),
    BRANCH_GREEN: NotificationKind(preference="branches", detail=_detail, target=_target, named=True),
}
