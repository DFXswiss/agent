"""The checks of a commit and its workflow runs for a session's GitHub operations, answered from the hub's own state
(ADR-2032 packages S9d and S9e, docs/platform/github-request-inventory/session-reads.md): `github.get_checks` with its
wait, and the runs of `github.get_job_logs`.

Who is answered, and when reader and projector are current, is `agent_hub.ghmirror.sessionread`'s gate with an anchor of
its own (`GATES`): what the pull reader holds of the commit's checks (`ci`, `ci_counts`). The commit is named by the
number of a pull request, by its full SHA as the head of an open pull request or of a listed branch, or by the name of a
listed branch or of the head branch of an open pull request of the repository itself. Another commit has no anchor and
is `incomplete`: the device reads GitHub. A write of the session's task counts only where it changes the checks of that
commit: a re-run or a started workflow (`RUN_WRITES`), and for a name also one that moves the branch
(`device_pull.FACT_WRITES`).

The rows are `ci.head_checks`, under all its rules. **Two witnesses** agree on every answer: the state and the counts
per result of the mirror must be the reader's, which compares them with GitHub every 60 seconds, so a delivery one of
the two missed shows as a difference. Both follow the same deliveries on their own, one a moment before the other: while
they differ the answer is `projecting`, the device asks again shortly, and a difference that stays sends it to GitHub. A
head without any check is answered as such when the reader found none either, the mirror holds the delivery that opened
the pull request, so nothing came before the hook, and it stores nothing at all of the commit: no check run, no status,
not even one that does not count, and no workflow run. `ci.head_checks` says `not_held` also for a commit with a
workflow run alone, whose check runs are still to come, and names none of its rows: such a commit is `incomplete`, and
the device reads GitHub (ADR-2032; the rule `agent_hub.automerge.mirrored` keeps for the facts of a merge).

**A check that runs again** is one neither witness may show, since both follow the same deliveries: the old green
result would stand. So a commit is `incomplete` while a workflow run of it is under way whose check runs may not be held
yet (`ci.rerunning`), and where GitHub lists a delivery of checks the hub never stored since its first fact, or for a
head without any check since its pull request was opened
(`agent_hub.ghmirror.losses`).

The reader takes the head of a pull request or a branch from the same deliveries (`agent_hub.webhooks.relay`): while one
of them that moves a head (`HEAD_EVENTS`) of the repository waits for it, a commit asked for by a number or a name is
`projecting`, since the head may be the one before.

**The checks** (`checks`): the check runs as GitHub's list of the latest ones names them - of two runs of one name in
one check suite the newer - and each status context at its newest status. **The runs** (`runs`): the newest
`RUNS_SHOWN` workflow runs with the fields GitHub's run has, name, event and page from the delivery that wrote the row
(`hub.gh_workflow_run.seq`), and `failed`: whether a finished check run of the run's suite did not succeed. A job is a
check run of its run's suite, so the device asks GitHub for the jobs of those runs alone. No reader compares workflow
runs, so they are `incomplete` for a head without any check - a run held for an approval or broken before its first job
has none - and for a run without a known beginning.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci, losses, sessionread
from agent_hub.pulls import derive

Connection = psycopg.Connection[Any]
CHECK_EVENTS = ("check_run", "status", "workflow_run", "pull_request")
HEAD_EVENTS = ("push", "pull_request")
"""The events by which the reader moves the head of a branch or a pull request."""
RUN_WRITES = ("github.rerun", "github.workflow_dispatch")
CHECK_TYPES = ("github.get_checks",)
RUN_TYPES = ("github.get_job_logs",)
RUNS_SHOWN = 20
"""The runs one answer names, as `github.get_job_logs` shows them (`agent_runner.github.actions.RUNS_SHOWN`)."""
GOOD = frozenset({"success", "neutral", "skipped"})
_COLUMNS = "c.head_sha, c.ci, c.ci_counts, c.number"
_PULL = "hub.core_pull c ON c.repo_id = r.id AND c.state = 'open' AND c.number = %(number)s"
_BRANCH = (
    " UNION ALL SELECT b.head_sha, b.read_at, b.ci, b.ci_counts, NULL::integer, 1 FROM hub.core_branch b"
    " WHERE b.repo_id = r.id AND b.unlisted_at IS NULL AND b.{by} = %(ref)s"
    " ORDER BY 6 {order}, 5 DESC LIMIT 1) c ON true"
)
_HEAD = (
    "LATERAL (SELECT q.head_sha, q.read_at, q.ci, q.ci_counts, q.number, 0 FROM hub.core_pull q"
    " WHERE q.repo_id = r.id AND q.state = 'open' AND "
)
_OWN = (
    "q.head = %(ref)s AND EXISTS (SELECT 1 FROM hub.gh_pull g WHERE g.repository_id = r.github_id"
    " AND g.number = q.number AND g.owner = %(owner)s AND g.head_repository_id = g.repository_id"
    " AND g.head_ref = q.head AND g.head_sha = q.head_sha)"
)
"""A pull request of a fork names a branch of the fork, so only one whose head is the repository's own counts."""
BY_NUMBER = sessionread.gate_of(_COLUMNS, _PULL)
BY_SHA = sessionread.gate_of(_COLUMNS, _HEAD + "q.head_sha = %(ref)s" + _BRANCH.format(by="head_sha", order="ASC"))
BY_NAME = sessionread.gate_of(_COLUMNS, _HEAD + _OWN + _BRANCH.format(by="name", order="DESC"))
OPENED = (
    "SELECT g.created_at FROM hub.gh_pull g WHERE g.repository_id = %(repository)s AND g.number = %(number)s"
    " AND g.owner = %(owner)s AND g.head_sha = %(sha)s"
    " AND EXISTS (SELECT 1 FROM hub.gh_pull_event e WHERE e.pull_id = g.id AND e.owner = g.owner"
    " AND e.action = 'opened')"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_check_run c WHERE c.repository_id = %(repository)s"
    " AND c.head_sha = %(sha)s AND c.owner = %(owner)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_status t WHERE t.repository_id = %(repository)s"
    " AND t.sha = %(sha)s AND t.owner = %(owner)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_workflow_run w WHERE w.repository_id = %(repository)s"
    " AND w.head_sha = %(sha)s AND w.owner = %(owner)s)"
)
"""When the pull request at this head was created, where the mirror holds the delivery that opened it and nothing of the
commit's checks, by the indexes `ci.head_checks` reads."""
RUNS = (
    "SELECT w.id, w.attempt, w.status, w.conclusion, d.body FROM unnest(%s::bigint[], %s::integer[]) n (id, attempt)"
    " JOIN hub.gh_workflow_run w ON w.id = n.id AND w.attempt = n.attempt AND w.owner = %s AND w.repository_id = %s"
    " JOIN hub.github_delivery_raw d ON d.seq = w.seq"
)
"""The named workflow runs with the delivery that wrote each row, by their keys."""
UNREAD = (
    "SELECT count(*) = %(ahead)s OR COALESCE(bool_or(n.repository = %(name)s AND n.event = ANY(%(events)s)), false)"
    " FROM (SELECT w.repository, w.event FROM hub.github_delivery_raw w WHERE w.seq > (SELECT y.seq"
    " FROM hub.github_delivery_relay y WHERE y.id = 1) ORDER BY w.seq LIMIT %(ahead)s) n"
)
"""Whether a stored delivery that may move a head of the repository waits for the reader, among the first
`sessionread.AHEAD` it has not read; while that many wait, one may."""
STATEMENTS = (BY_NUMBER, BY_SHA, BY_NAME, OPENED, RUNS, UNREAD, losses.LOST)
"""`tests/platform/hub/contexts/test_mirror_session_checks_timing.py` times each, beside `ci.STATEMENTS`."""


@dataclass(frozen=True)
class Commit:
    """What the device asks for: the number of a pull request, a full SHA or a branch name."""

    number: int | None = None
    ref: str | None = None

    @property
    def by_sha(self) -> bool:
        return self.ref is not None and len(self.ref) in (40, 64) and not set(self.ref) - set("0123456789abcdef")


@dataclass(frozen=True)
class Head:
    """The commit with its checks, both witnesses agreeing."""

    sha: str
    repository: int
    checks: ci.HeadChecks


def _served(commit: Commit, types: Sequence[str]) -> sessionread.Read:
    if commit.number is not None:
        return sessionread.Read(BY_NUMBER, types, CHECK_EVENTS)
    if commit.by_sha:
        return sessionread.Read(BY_SHA, types, CHECK_EVENTS, RUN_WRITES)
    return sessionread.Read(BY_NAME, types, CHECK_EVENTS)


def _anchor(
    connection: Connection,
    asked: sessionread.Asked,
    commit: Commit,
    types: Sequence[str],
    asking: sessionread.Asking,
) -> tuple[Any, ...] | sessionread.Waiting | str:
    """The gate's row of `commit` when the hub may answer and the reader's head is no older one, else the reason."""
    served = _served(commit, types)
    row = sessionread.allowed(connection, served, asked, asking, {"number": commit.number, "ref": commit.ref})
    if commit.by_sha or isinstance(row, sessionread.Waiting | str):
        return row
    waits = {"ahead": sessionread.AHEAD, "name": asked.repo, "events": list(HEAD_EVENTS)}
    unread = connection.execute(UNREAD, waits).fetchone()
    return row if unread == (False,) else sessionread.Waiting(int(row[sessionread.FACTS - 1]))


def head(
    connection: Connection,
    asked: sessionread.Asked,
    commit: Commit,
    types: Sequence[str],
    asking: sessionread.Asking,
    *,
    enabled: bool,
) -> Head | sessionread.Waiting | str:
    """The checks of `commit` when the hub may answer, else the reason (module docstring)."""
    row = _anchor(connection, asked, commit, types, asking)
    if isinstance(row, sessionread.Waiting | str):
        return row
    repository, position = int(row[2]), int(row[sessionread.FACTS - 1])
    sha, state, counts, number = row[sessionread.FACTS :]
    found = ci.head_checks(connection, repository, asked.owner, sha, asking.now, enabled=enabled)
    if found.state == ci.UNKNOWN and found.reasons != ("not_held",):
        return sessionread.Waiting(position) if found.reasons == ("moved",) else "not_current"
    if found.state == ci.UNKNOWN:  # a head without any check
        since = _opened(connection, asked, repository, number, sha) if state == derive.rollup([])[0] else None
    elif (found.state, found.counts) != (state, counts):
        return sessionread.Waiting(position)
    else:
        since = None if ci.rerunning(found) else found.since
    if since is None or losses.lost(connection, repository, losses.CHECK_EVENTS, since):
        return "incomplete"
    return Head(sha, repository, found)


def _opened(
    connection: Connection, asked: sessionread.Asked, repository: int, number: int | None, sha: str
) -> datetime | None:
    """When the pull request of the head `sha` was created, None without one whose opening the mirror holds, and while
    it stores anything of the commit."""
    if number is None:
        return None
    values = {"repository": repository, "number": number, "owner": asked.owner, "sha": sha}
    row = connection.execute(OPENED, values).fetchone()
    return None if row is None else cast(datetime, row[0])


def latest_runs(found: Sequence[ci.Run]) -> list[ci.Run]:
    """The runs, newest first, without one that a newer run of its name in its suite replaced."""
    seen: set[tuple[int | None, str]] = set()
    kept = []
    for run in found:
        key = (run.suite_id, run.name)
        if run.suite_id is None or key not in seen:
            kept.append(run)
        seen.add(key)
    return kept


def _answer(found: Head, **facts: Any) -> dict[str, Any]:
    as_of = found.checks.as_of
    answer = {"kept": True, "head_sha": found.sha, **facts}
    return answer if as_of is None else {**answer, "as_of": format_time(as_of)}


def checks(found: Head) -> dict[str, Any]:
    """The checks of the commit (module docstring)."""
    newest: dict[str, str] = {}
    for status in found.checks.statuses:  # newest first
        newest.setdefault(status.context, status.state)
    return _answer(
        found,
        check_runs=[
            {"name": run.name, "status": run.status, "conclusion": run.conclusion}
            for run in latest_runs(found.checks.runs)
            if not display.shown(run.app_id, run.app_slug, run.name)  # no check of the head (ADR-3794)
        ],
        statuses=[{"context": context, "state": state} for context, state in newest.items()],
    )


def runs(connection: Connection, asked: sessionread.Asked, found: Head) -> dict[str, Any]:
    """The workflow runs of the commit (module docstring); `total` counts all of them."""
    flows = found.checks.workflow_runs
    shown = flows[:RUNS_SHOWN]
    if not shown or any(flow.created_at is None for flow in shown):
        return sessionread.refused("incomplete")
    failed = {run.suite_id for run in found.checks.runs if run.status == "completed" and run.conclusion not in GOOD}
    rows = connection.execute(
        RUNS, ([flow.id for flow in shown], [flow.attempt for flow in shown], asked.owner, found.repository)
    ).fetchall()
    stored = {int(row[0]): row for row in rows}
    if len(stored) < len(shown):
        return sessionread.refused("incomplete")
    entries = []
    for flow in shown:
        _id, attempt, status, conclusion, body = stored[flow.id]
        sent: Mapping[str, Any] = json.loads(bytes(body))["workflow_run"]
        entries.append(
            {
                "id": flow.id,
                "name": sent.get("name"),
                "event": sent["event"],
                "status": status,
                "conclusion": conclusion,
                "run_attempt": attempt,
                "html_url": sent["html_url"],
                "failed": flow.check_suite_id is None or flow.check_suite_id in failed,
            }
        )
    return _answer(found, total=len(flows), runs=entries)


def answer(
    connection: Connection,
    asked: sessionread.Asked,
    commit: Commit,
    asking: sessionread.Asking,
    *,
    enabled: bool,
    listed: bool,
) -> dict[str, Any]:
    """The answer of both routes: the checks, or with `listed` the workflow runs."""
    found = head(connection, asked, commit, RUN_TYPES if listed else CHECK_TYPES, asking, enabled=enabled)
    if not isinstance(found, Head):
        return sessionread.refused(found)
    return runs(connection, asked, found) if listed else checks(found)
