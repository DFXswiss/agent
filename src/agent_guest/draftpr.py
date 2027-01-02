"""The draft pull request comes before the code (docs/pull-request-lifecycle.md "Draft publication"; contracts/changes/
DRAFT-PR.md).

A task that changes a repository opens its draft pull request as its first step. Task sessions nevertheless wrote code
for 30 to 60 minutes without one (observed 2026-12-02): they did not commit until late, so a rule that waited for the
first commit never triggered. The guest therefore watches the changes themselves, where they happen.

A **change** of a repository is

* a file written below ``repos/<owner>/<name>/`` of the session's workspace (the checkout directory of
  ``github.checkout``) - with a file tool, or brought back with ``workvm_sync`` from the work VM (``from_vm``) or from
  an earlier test run (``from_run``, ADR-4574): the PostToolUse addon ``hook_addons/draft_pr.py`` hands its path to
  ``observe`` (api.sock op ``draft_pr.observe``), or
* a ``github.commit`` with a change the platform accepted - answered ``succeeded`` or ``duplicate`` with
  ``files_changed`` above 0, or ``pending`` without ``allow_empty``: the tool ``request_operation`` reports it to
  ``event`` (api.sock op ``draft_pr.event``, ``kind`` ``commit``). The signed empty initial commit the rule asks for
  first is no change, and neither is a refused, denied or failed commit; a ``github.push`` only moves a branch to a
  commit that was already one.

Files elsewhere in the workspace and every read are no change: a task that only reads or researches is never told
anything and never reported.

The **first** change of a repository for which this guest knows no pull request of the session's task gets
``INSTRUCTION`` (open the draft pull request now) as the hook's ``additionalContext`` - for a write in the same hook
answer, for a commit in the answer of that ``request_operation`` call (``observe`` with ``path`` null hands out the
notice ``event`` left for the session) - and the guest journals ``session.pr_missing {since, at}`` once per task and
repository: the runner turns it into the audit ``session.pr_missing {since}``, and the hub shows the task as "no PR" in
the task list from ``since`` + ``agent_hub.sessions.rows.NO_PR_AFTER`` (ten minutes, ``FLAG_MINUTES`` here) on, while
the task is open and has no linked pull request that is open or merged. Later changes of that repository say nothing,
so a session is not told the same thing on every edit, and nothing here claims what the hub shows.

A **subagent** (a session whose identity has a parent, ``depth`` above 0) is never told: it works for its main session,
which opens the task's draft. The subagent usually runs on another VM, whose guest knows no pull request of the task, so
the text sent it to request ``github.create_pull_request`` again (693 ``duplicate`` answers in 2026-12-02..09). Its
first change is journaled as before (still once per task and repository), so the hub's "no PR" mark of the task is
unchanged; it does not settle the repository for the task, so a main session of the task on this VM is still told on its
own first change.

A pull request is **known** for a repository

* from the session's start: the repositories in which the hub knows an open pull request of the task (``pull_repos``
  of ``POST /v1/sessions``, guest change ``PULL-REPOS``; the hub's open core pull requests whose responsible task it
  is, ``agent_hub.sessions.pull_repos``), added by ``seed`` in the transaction that accepts the start - a new start, a
  start again, a resume and a restored start alike. A task that moves to a new VM therefore is not told again of a
  pull request it opened on another VM (task 01a2a250 on 2026-12-23: seven moves, four ``session.pr_missing`` and four
  ``duplicate`` answers of a ``github.create_pull_request`` sent only to teach the guest);
* after a ``github.create_pull_request`` of the task that ``succeeded`` or was a ``duplicate`` (``event`` ``kind``
  ``opened``, from ``request_operation``), for a pull request the start did not name yet.

Repository names compare case-insensitively and the branch does not matter (a commit to another branch of a repository
with a pull request is no first change). A pull request linked to another task is not this task's and the hub keeps the
mark. The hub's links (``agent_runner.contexts.prlinks``, ``hub.pr_link``) stay the only source of the "no PR" mark;
the guest reads none of them inside a hook, only what the start named. The start names only the open pull requests of
the hub's core repositories, and only a runner and hub with ``PULL-REPOS`` name them at all. A pull request neither
names - opened on another VM after this start, finished after a ``pending`` answer, linked by a person, in a
repository outside the hub's core list, or any pull request when an older runner or hub started the session - never
marks a task either; ``INSTRUCTION`` says only that the core repositories' open pull requests known at the start are
known, and how the session teaches the guest every other pull request of the task, whenever it was opened
(``github.create_pull_request`` again answers ``duplicate``, ``github.pulls``).

The state is kept per task in ``guest_meta`` (key ``draft_pr:<task_id>``: ``{repos: [...], prs: [...], journaled:
[...], notices: {session: text}}``; ``repos`` the repositories a main session was told of, ``journaled`` those with a
``session.pr_missing`` record), so every session of the task on this VM shares it and a restart of the control process
keeps it. The hook path stays cheap: a path outside a checkout is decided without the database, a repository already
told or known is remembered in the control process (``settled``, a cache of what ``guest_meta`` holds: ``(task_id,
repo)``, or ``(session_id, repo)`` for a subagent's journaled change), and the state is written only when it changes.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from typing import Any

from agent_guest import harness, sessions, shown
from agent_guest.clock import iso_ms
from agent_guest.control import ControlContext
from agent_guest.policy import lexical
from agent_guest.state import StateError

FLAG_MINUTES = 10
"""The minutes after the first change from which the hub shows "no PR" (``agent_hub.sessions.rows.NO_PR_AFTER``)."""
META_PREFIX = "draft_pr:"
JOURNAL_KIND = "session.pr_missing"
COMMIT, OPENED = "commit", "opened"
_CHECKOUT_RE = re.compile(r"^repos/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})/.+$")
STEPS = (
    "github.create_branch from the base, github.commit (allow_empty true while nothing is written yet: the signed"
    " initial commit), github.push, github.create_pull_request with draft true"
)
INSTRUCTION = (
    harness.NOTICE_PREFIX + "You changed the repository {repo} and this session knows no pull request of this task"
    " for it. Open the draft pull request now, before you write more code: " + STEPS + ". Then go on with the code on"
    " that branch. The open pull requests of this task in the platform's core repositories that the platform knew"
    " when this session started are already known here; if the task has a pull request for this repository that"
    " this session does not know, whenever it was opened, request github.create_pull_request with its head and base"
    " once more: it answers duplicate with that pull request, and this session is not told again. "
    + str(FLAG_MINUTES)
    + ' minutes after this first change the task is marked "no PR" in the task list while it has no linked open or'
    " merged pull request of its own; a pull request of another task does not clear the mark. A task that only reads"
    " opens no pull request."
)
_SETTLED = "_draft_pr_settled"
_settled_lock = threading.Lock()


def checkout_repo(workspace: str, path: str) -> str | None:
    """The repository ``owner/name`` (lower case) of a file written in its checkout directory, else None. ``path`` is
    the session's program's: one below the text a restored session's program names its directory by is taken as the
    place on disk (``shown.disk_path``)."""
    absolute = lexical(path if path.startswith("/") else f"{workspace}/{path}")
    absolute = shown.disk_path(workspace, absolute)
    prefix = workspace.rstrip("/") + "/"
    if not absolute.startswith(prefix):
        return None
    found = _CHECKOUT_RE.match(absolute.removeprefix(prefix))
    return None if found is None else f"{found.group(1)}/{found.group(2)}".lower()


def settled(context: ControlContext) -> set[tuple[str, str]]:
    """``(task_id, repo)`` pairs already told or with a known pull request, and ``(session_id, repo)`` pairs of a
    subagent's journaled change, in this control process (module docstring): a later write of such a repository (by
    that subagent) needs no transaction."""
    with _settled_lock:
        found = vars(context).get(_SETTLED)
        if not isinstance(found, set):
            found = set()
            vars(context)[_SETTLED] = found
        return found


def _load(db: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (META_PREFIX + task_id,)).fetchone()
    state = json.loads(row[0]) if row is not None else {}
    return {
        "repos": list(state.get("repos", [])),
        "prs": list(state.get("prs", [])),
        "journaled": list(state.get("journaled", [])),
        "notices": dict(state.get("notices", {})),
    }


def _save(db: sqlite3.Connection, task_id: str, state: dict[str, Any], before: dict[str, Any]) -> None:
    """Write the task's state when it changed."""
    if state == before:
        return
    db.execute(
        "INSERT INTO guest_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (META_PREFIX + task_id, json.dumps(state, sort_keys=True, separators=(",", ":"))),
    )


def _copy(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "repos": list(state["repos"]),
        "prs": list(state["prs"]),
        "journaled": list(state["journaled"]),
        "notices": dict(state["notices"]),
    }


def _task(context: ControlContext, session_id: str) -> tuple[str, str] | None:
    """``(task_id, workspace)`` of a known session; None while the guest does not know its task."""
    session = context.state.session(session_id)
    if session is None:
        raise StateError("not_found")
    task_id = sessions.manager(context).task_id(session_id)
    return None if task_id is None else (task_id, session.workspace)


def _first(
    db: sqlite3.Connection,
    context: ControlContext,
    *,
    session_id: str,
    is_subagent: bool,
    state: dict[str, Any],
    repo: str,
) -> str | None:
    """The instruction of a main session's change of ``repo`` when it is the first one without a known pull request
    (module docstring), recorded; None otherwise. The task's first change of ``repo`` is journaled once, also a
    subagent's, which records nothing else. The caller reads ``is_subagent`` before its transaction (no file read
    under the journal lock) and settles the pair once the transaction committed (``_settle``)."""
    if repo in state["prs"] or repo in state["repos"]:
        return None
    if repo not in state["journaled"]:
        state["journaled"].append(repo)
        at = iso_ms(context.journal.clock.now())
        context.journal.insert(db, JOURNAL_KIND, {"since": at, "at": at}, session_id)
    if is_subagent:
        return None
    state["repos"].append(repo)
    return INSTRUCTION.format(repo=repo)


def _settle(context: ControlContext, state: dict[str, Any], *, task_id: str, session_id: str, repo: str) -> None:
    """Remember a committed decision in ``settled``: for the task when a main session was told or a pull request is
    known, else (a subagent's journaled change) for that session only, so a main session is still told."""
    told = repo in state["prs"] or repo in state["repos"]
    settled(context).add((task_id, repo) if told else (session_id, repo))


def subagent(context: ControlContext, session_id: str) -> bool:
    """Whether the session is a subagent (its stored identity has a parent: ``depth`` above 0); it is never told
    (module docstring)."""
    depth = sessions.manager(context).depth(session_id)
    return depth is not None and depth > 0


def seed(db: sqlite3.Connection, task_id: str, repos: list[str]) -> None:
    """Add the repositories a session's start names (``pull_repos``, module docstring) to the task's known pull
    requests, in the caller's journal transaction; the state is written only when it changes. The caller settles them
    with ``known`` once the transaction committed."""
    state = _load(db, task_id)
    before = _copy(state)
    for repo in repos:
        key = repo.lower()
        if key not in state["prs"]:
            state["prs"].append(key)
    _save(db, task_id, state, before)


def known(context: ControlContext, task_id: str, repos: list[str]) -> None:
    """Remember committed ``seed`` repositories in ``settled``: a later write of them needs no transaction."""
    settled(context).update((task_id, repo.lower()) for repo in repos)


def observe(context: ControlContext, session_id: str, path: str | None) -> str | None:
    """The text for the session's next hook answer (module docstring): the instruction of a written ``path`` that is a
    first change, or (``path`` null, after a ``github.commit`` request) the notice ``event`` left for the session;
    None for nothing to say."""
    found = _task(context, session_id)
    if found is None:
        return None
    task_id, workspace = found
    repo = None if path is None else checkout_repo(workspace, path)
    if path is not None and (repo is None or not settled(context).isdisjoint({(task_id, repo), (session_id, repo)})):
        return None
    is_subagent = repo is not None and subagent(context, session_id)  # read before the journal lock
    with context.journal.transaction() as db:
        state = _load(db, task_id)
        before = _copy(state)
        if repo is None:
            text = state["notices"].pop(session_id, None)
        else:
            text = _first(db, context, session_id=session_id, is_subagent=is_subagent, state=state, repo=repo)
        _save(db, task_id, state, before)
    if repo is not None:  # only a committed record settles the pair: a rollback leaves it to the next write
        _settle(context, state, task_id=task_id, session_id=session_id, repo=repo)
    return text if isinstance(text, str) else None


def event(context: ControlContext, session_id: str, kind: str, repo: str) -> None:
    """An accepted ``github.commit`` with a change (``commit``) or an opened pull request (``opened``) of the session
    (module docstring)."""
    found = _task(context, session_id)
    if found is None:
        return
    task_id, key = found[0], repo.lower()
    is_subagent = kind != OPENED and subagent(context, session_id)  # read before the journal lock
    with context.journal.transaction() as db:
        state = _load(db, task_id)
        before = _copy(state)
        if kind == OPENED:
            if key not in state["prs"]:
                state["prs"].append(key)
        else:
            text = _first(db, context, session_id=session_id, is_subagent=is_subagent, state=state, repo=key)
            if text is not None:
                state["notices"][session_id] = text
        _save(db, task_id, state, before)
    _settle(context, state, task_id=task_id, session_id=session_id, repo=key)
