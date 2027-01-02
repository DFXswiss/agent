"""The notification kinds of the branches (ADR-4979, ADR-2852), registered with the mechanism
(`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

- kinds `branch.red` and `branch.green`: a listed branch of a core repository turned red, and it is green again;
  - `ref` `<red phase>:<causes joined by commas>:<owner>/<name>:<branch>`, `detail` `{red, causes, repo, branch}`; the
    causes are those of `agent_hub.pulls.redbranch.rules.KINDS`;
  - target `repo_branches` `{org, owner, name}`: the page of everything behind the red branches of the repository;
  - the rows come from `agent_hub.pulls.redbranch.notices`;
- kind `branch.expiring`: rows of the two lists of develop are soon too old, which turns develop red, and nobody renews
  them;
  - `ref` `<repository>:<until>:<rows>:<first>:<reasons joined by commas>:<owner>/<name>` with two times in Unix
    seconds: when the first row is too old, and up to when those of the notice are; the alias stands in place of the
    name for a repository known by it alone. `detail` `{repo, rows, due_at, reasons}`, the reasons those of `REASONS`;
  - target `measuring` `{org}`: the page of the measuring runs, which shows the runs and the setting;
  - the rows come from `agent_hub.measuring.expiry`;
- preference key `branches`, one for all three.

The names of a repository and a branch come from GitHub: they are taken as plain data of a bounded form alone, and a
reference of another form has no detail and is not answered (`named`), so a client shows its plain sentence. The rows
tell of no task, so `agent_hub.notifications.work.notify` has no part in them.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import UTC, datetime
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import is_uuid7
from agent_hub.notifications.kinds import Detail, NotificationKind
from agent_hub.pulls.redbranch.rules import KINDS as CAUSES

BRANCH_RED = "branch.red"
BRANCH_GREEN = "branch.green"
BRANCH_EXPIRING = "branch.expiring"
PREFERENCE = "branches"
"""The preference key of the entries of `KINDS`, which spell it out: the web client's test reads them from this file."""
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
ALIAS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
BRANCH_RE = re.compile(r"[!-9;-~]{1,255}")
"""Printable ASCII without a space and without the colon, which no branch of git has."""
NUMBERS_RE = re.compile(r"([1-9][0-9]{9}):([1-9][0-9]{0,5}):([1-9][0-9]{9})")
"""Until, rows and first of a `branch.expiring`."""

NO_TASK, TO_MERGE, TRIES_SPENT, STOPPED = "no_task", "to_merge", "tries_spent", "stopped"
NO_DEVICE, STANDS_STILL = "no_device", "stands_still"
LISTS_REFUSED, LISTS_NOT_READ = "lists_refused", "lists_not_read"
RUN_UNDER_WAY, NOT_STARTED = "run_under_way", "not_started"
NOT_MEASURED, NO_RESULT, IGNORE_ENDS = "not_measured", "no_result", "ignore_ends"
REASONS = (
    IGNORE_ENDS,
    NOT_MEASURED,
    NO_TASK,
    TO_MERGE,
    TRIES_SPENT,
    STOPPED,
    NO_DEVICE,
    STANDS_STILL,
    NO_RESULT,
    LISTS_REFUSED,
    LISTS_NOT_READ,
    RUN_UNDER_WAY,
    NOT_STARTED,
)
"""Why a row is not renewed in time, in the order a notice names them: the ignore of a row that is red for its result
ends; the hub does not measure the repository; no task is set for the measuring runs; the open pull request that renews
the row is not merged; the tries are used up; a person stopped the run; no device took its VM; the run stands still; the
run for the row has brought no result yet; the hub refused a list of develop, or has not read it; a run under way does
not renew the row; no run could be started."""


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


def expiring_ref(
    repo_id: UUID, until: datetime, *, rows: int, first: datetime, reasons: Collection[str], name: str
) -> str:
    """The reference of a `branch.expiring` (module docstring)."""
    named = ",".join(reason for reason in REASONS if reason in reasons)
    return f"{repo_id}:{int(until.timestamp())}:{rows}:{int(first.timestamp())}:{named}:{name}"


def expiring_until(ref: str) -> datetime:
    """Up to when the rows of a notice the hub wrote (`expiring_ref`) are too old."""
    return datetime.fromtimestamp(int(ref.split(":")[1]), UTC)


def _expiring_detail(ref: str | None) -> Detail | None:
    """`{repo, rows, due_at, reasons}` of a reference (module docstring), None for another form."""
    parts = (ref or "").split(":")
    numbers = NUMBERS_RE.fullmatch(":".join(parts[1:4]))
    if len(parts) != 6 or not is_uuid7(parts[0]) or numbers is None:
        return None
    reasons, repo = parts[4].split(","), parts[5]
    if not set(reasons) <= set(REASONS) or len(set(reasons)) != len(reasons):
        return None
    if REPO_RE.fullmatch(repo) is None and ALIAS_RE.fullmatch(repo) is None:
        return None
    due_at = format_time(datetime.fromtimestamp(int(numbers[3]), UTC))
    return {"repo": repo, "rows": int(numbers[2]), "due_at": due_at, "reasons": reasons}


def _measuring(org: str, _ref: str | None) -> Detail:
    return {"kind": "measuring", "org": org}


KINDS = {
    BRANCH_RED: NotificationKind(preference="branches", detail=_detail, target=_target, named=True),
    BRANCH_GREEN: NotificationKind(preference="branches", detail=_detail, target=_target, named=True),
    BRANCH_EXPIRING: NotificationKind(preference="branches", detail=_expiring_detail, target=_measuring, named=True),
}
