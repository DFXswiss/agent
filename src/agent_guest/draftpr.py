"""The draft pull request comes before the code (docs/pull-request-lifecycle.md "Draft publication"; contracts/changes/
DRAFT-PR.md).

A task that changes a repository opens its draft pull request as its first step. Task sessions nevertheless wrote code
for 30 to 60 minutes without one (observed 2026-12-02): they did not commit until late, so a rule that waited for the
first commit never triggered. The guest therefore watches the changes themselves, where they happen:

* ``observe(context, session_id, change)`` (api.sock op ``draft_pr.observe``, the PostToolUse addon
  ``hook_addons/draft_pr.py``): a change is a file written below ``repos/<owner>/<name>/`` of the session's workspace
  (the checkout directory of ``github.checkout``; ``kind`` ``write`` with the ``path``) or a ``github.commit`` /
  ``github.push`` the session requested (``kind`` ``commit`` with ``repo`` and ``branch``). Files elsewhere in the
  workspace and every read are no change: a task that only reads or researches is never told anything.
  A change of a repository for which no pull request of the session's **task** is known (a write: none for the
  repository; a commit or push: none whose head is that branch) is told at once - the first time with
  ``INSTRUCTION`` (open the draft pull request now), returned as the hook's ``additionalContext``. When a change comes
  ``LIMIT_SECONDS`` or more after the first one and there is still no pull request, the task is flagged: the session
  gets ``FLAGGED`` and the guest journals ``session.pr_missing {since, at}`` once per repository; the runner turns it
  into the audit ``session.pr_missing`` and the hub marks the task "no PR" in the task list while it has no linked
  pull request (``agent_hub.contexts.outbox``). Nothing is said in between, so a session is not told the same thing
  on every edit.
* ``opened(context, session_id, repo, head)`` (api.sock op ``draft_pr.opened``, the tool ``request_operation`` after a
  ``github.create_pull_request`` that ``succeeded`` or was a ``duplicate``): the task's pull request for that
  repository and head is known; the repository's pending change is forgotten.

What the guest knows is kept per task in ``guest_meta`` (key ``draft_pr:<task_id>``), so every session of the task on
this VM - a subagent writing after its main agent opened the pull request - shares it, and a restart of the control
process keeps it. A guest of another VM (a restore) does not know a pull request opened before: it tells the session
once more, and the session's ``github.create_pull_request`` reuses the open pull request (``github.pulls``) and teaches
the guest; the hub never flags a task that has a linked pull request. Repository names compare case-insensitively.

``LIMIT_SECONDS`` is ten minutes: branch, signed initial commit, push and draft are four operations of one or two
minutes, and the instruction comes with the first change, so a session that follows it is never flagged; ten minutes
leave it several turns and still flag a task well before the 30 to 60 minutes observed.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from agent_guest import harness, sessions
from agent_guest.clock import iso_ms
from agent_guest.control import ControlContext
from agent_guest.policy import lexical
from agent_guest.state import StateError

LIMIT_SECONDS = 600.0
META_PREFIX = "draft_pr:"
JOURNAL_KIND = "session.pr_missing"
_CHECKOUT_RE = re.compile(r"^repos/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})/.+$")
STEPS = (
    "github.create_branch from the base, github.commit (allow_empty true while nothing is written yet: the signed"
    " initial commit), github.push, github.create_pull_request with draft true"
)
INSTRUCTION = (
    harness.NOTICE_PREFIX + "You changed the repository {repo} and no pull request of this task is known for"
    " it. Open the draft pull request now, before you write more code: " + STEPS + ". Then go on with the code on"
    ' that branch. After {minutes} minutes without a pull request the task is marked "no PR" in the task list. A'
    " task that only reads opens no pull request."
)
FLAGGED = (
    harness.NOTICE_PREFIX + "{minutes} minutes after your first change of the repository {repo} this task"
    ' still has no pull request for it, so the task is now marked "no PR" in the task list. Open the draft pull'
    " request now: " + STEPS + "."
)


def checkout_repo(workspace: str, path: str) -> str | None:
    """The repository ``owner/name`` (lower case) of a file written in its checkout directory, else None."""
    absolute = lexical(path if path.startswith("/") else f"{workspace}/{path}")
    prefix = workspace.rstrip("/") + "/"
    if not absolute.startswith(prefix):
        return None
    found = _CHECKOUT_RE.match(absolute.removeprefix(prefix))
    return None if found is None else f"{found.group(1)}/{found.group(2)}".lower()


def _load(db: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (META_PREFIX + task_id,)).fetchone()
    state = json.loads(row[0]) if row is not None else {}
    return {"repos": dict(state.get("repos", {})), "prs": [list(pr) for pr in state.get("prs", [])]}


def _save(db: sqlite3.Connection, task_id: str, state: Mapping[str, Any]) -> None:
    db.execute(
        "INSERT INTO guest_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (META_PREFIX + task_id, json.dumps(state, sort_keys=True, separators=(",", ":"))),
    )


def _known(state: Mapping[str, Any], repo: str, branch: str | None) -> bool:
    """A pull request of the task for the repository (and, for a commit or push, with that head) is known."""
    return any(pr[0] == repo and (branch is None or pr[1] == branch) for pr in state["prs"])


def _task(context: ControlContext, session_id: str) -> tuple[str, str] | None:
    """``(task_id, workspace)`` of a known session; None while the guest does not know its task."""
    session = context.state.session(session_id)
    if session is None:
        raise StateError("not_found")
    task_id = sessions.manager(context).task_id(session_id)
    return None if task_id is None else (task_id, session.workspace)


def _change(workspace: str, change: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """``(repo, branch)`` of a change (module docstring); None when it is no change of a repository."""
    if change["kind"] == "write":
        repo = checkout_repo(workspace, str(change["path"]))
        return None if repo is None else (repo, None)
    return str(change["repo"]).lower(), str(change["branch"])


def observe(context: ControlContext, session_id: str, change: Mapping[str, Any]) -> str | None:
    """The text a change calls for (module docstring), None for nothing to say."""
    found = _task(context, session_id)
    if found is None:
        return None
    task_id, workspace = found
    target = _change(workspace, change)
    if target is None:
        return None
    repo, branch = target
    journal = context.journal
    now = journal.clock.now()
    with journal.transaction() as db:
        state = _load(db, task_id)
        if _known(state, repo, branch):
            return None
        entry = state["repos"].get(repo)
        minutes = int(LIMIT_SECONDS // 60)
        if entry is None:
            state["repos"][repo] = {"first": now, "flagged": False}
            _save(db, task_id, state)
            return INSTRUCTION.format(repo=repo, minutes=minutes)
        if entry["flagged"] or now - float(entry["first"]) < LIMIT_SECONDS:
            return None
        entry["flagged"] = True
        _save(db, task_id, state)
        journal.insert(db, JOURNAL_KIND, {"since": iso_ms(float(entry["first"])), "at": iso_ms(now)}, session_id)
    return FLAGGED.format(repo=repo, minutes=minutes)


def opened(context: ControlContext, session_id: str, repo: str, head: str) -> None:
    """A pull request of the session's task for ``repo`` with ``head`` is known (module docstring)."""
    found = _task(context, session_id)
    if found is None:
        return
    task_id = found[0]
    with context.journal.transaction() as db:
        state = _load(db, task_id)
        key = repo.lower()
        if [key, head] not in state["prs"]:
            state["prs"].append([key, head])
        state["repos"].pop(key, None)
        _save(db, task_id, state)
