"""Pull requests of the core repositories and their stages for a task of the web suite (TASK-GLANCE).

The pull reader of ADR-1137 and the job `glance.stages` do not run in the web Playwright suite (no GitHub), so the
director writes the rows they would write, straight into the hub's tables with the hub's writer role:

- `POST /tasks/<task id>/glance {"scenario": str, "reason"?: str}` (`seed`): one scenario for the task, answered as
  `{"repo": "owner/name", "numbers": [...]}`, the pull requests it wrote, newest last. Every pull request is linked to
  the task by a `hub.core_pull_task` row of role `created` (so tasks whose IDs share their first eight hex digits do
  not mix), and the task's `task` frame is published afterwards, as the stage job does after a change. Scenarios:
  - `none`: nothing (the glance answers no pull request);
  - `open`: one open pull request with CI running, a conflict and Review 1 done on its head;
  - `several`: a draft, an open one with CI green and both reviews done, and a closed one;
  - `many`: `MANY` open pull requests with CI green, more than the head of the task page shows;
  - `develop`: merged, staging and main outstanding, an open release pull request develop -> staging;
  - `staging`: merged, staging reached by a merged release pull request, main outstanding;
  - `production`: merged, staging reached by a squash-merged release pull request, main reached;
  - `reverted`: merged and reverted by a merged pull request with GitHub's revert title;
  - `unknown` with `reason`: a merged pull request whose later stages are unknown for that reason - the repository's
    reader state or read error (`reader_not_configured`, `throttled`, `not_installed`, `forbidden`: a repository of its
    own in that state, no stage row), no check yet (`not_checked`), a stage row's reason (`compare_failed`,
    `merge_commit_unknown`, `history_rewritten`, `carrier_unknown`), or a base outside the flow (`base_not_listed`).
- The repository is `dfxswiss/agent` (flow `develop`, `staging`, `main` of `core_repos.json`) of the task's
  organization, made once (`reader` `ok`); the reasons of a repository state use `dfxswiss/app` in that state.
  Numbers are the next free ones of the repository.

Only loopback, only for tests.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import engine
from agent_hub.sessions import rows
from agent_hub.stream.publish import Audience, publish

Json = dict[str, Any]
Connection = psycopg.Connection[Any]
SCENARIOS = ("none", "open", "several", "many", "develop", "staging", "production", "reverted", "unknown")
MANY = 12
"""The open pull requests of the scenario `many`: more than the ten the head of the task page shows."""
REPO_STATES: dict[str, tuple[str, str | None]] = {
    "reader_not_configured": ("not_configured", None),
    "throttled": ("throttled", None),
    "not_installed": ("ok", "not_installed"),
    "forbidden": ("ok", "forbidden"),
}
"""The reasons that come from the repository: its reader state and read error."""
ROW_REASONS = ("compare_failed", "merge_commit_unknown", "history_rewritten", "carrier_unknown")
REASONS = (*REPO_STATES, *ROW_REASONS, "not_checked", "base_not_listed")


class ScenarioInvalid(ValueError):
    """An unknown scenario or reason."""


def _sha() -> str:
    return secrets.token_hex(20)


def _id(now: datetime) -> str:
    return uuid7(int(now.timestamp() * 1000))


def _repo(
    connection: Connection, org: Any, full_name: str, *, reader: str, read_error: str | None, now: datetime
) -> Any:
    found = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL", (org, full_name)
    ).fetchone()
    if found is not None:
        connection.execute(
            "UPDATE hub.core_repo SET reader = %s, read_error = %s, reconcile_seconds = %s, reader_reset_at = %s"
            " WHERE id = %s",
            (
                reader,
                read_error,
                60 if reader == "ok" else None,
                now + timedelta(minutes=10) if reader == "throttled" else None,
                found[0],
            ),
        )
        return found[0]
    repo = _id(now)
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, read_error, reader, reconcile_seconds,"
        " reader_reset_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            repo,
            org,
            full_name,
            now,
            now,
            read_error,
            reader,
            60 if reader == "ok" else None,
            now + timedelta(minutes=10) if reader == "throttled" else None,
        ),
    )
    for name in ("develop", "staging", "main"):
        connection.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci, read_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'success', %s)",
            (_id(now), org, repo, name, now, _sha(), now),
        )
    return repo


class _Writer:
    """The rows of one scenario of one task."""

    def __init__(self, connection: Connection, task: str, org: Any, repo: Any, now: datetime) -> None:
        self.connection, self.task, self.org, self.repo, self.now = connection, task, org, repo, now
        found = connection.execute(
            "SELECT coalesce(max(number), 0) FROM hub.core_pull WHERE repo_id = %s", (repo,)
        ).fetchone()
        self.next = int(found[0] if found is not None else 0) + 1
        self.numbers: list[int] = []

    def pull(self, title: str, *, link: bool = True, pull_class: str = "waiting", **fields: Any) -> int:
        number, self.next = self.next, self.next + 1
        merged = fields.get("state") == "merged"
        head = fields.pop("head_sha", _sha())
        values: Json = {
            "title": title,
            "author": "glance-e2e",
            "draft": False,
            "state": "open",
            "base": "develop",
            "head": f"feature/glance-{number}",
            "head_sha": head,
            "created_at": self.now - timedelta(minutes=60 - len(self.numbers)),
            "updated_at": self.now,
            "merged_at": self.now - timedelta(minutes=30) if merged else None,
            "closed_at": self.now - timedelta(minutes=30) if merged else None,
            "ci": "none",
            "mergeable": None,
            "mergeable_current": False,
            "class": pull_class,
            "counted": True,
            "merge_ready": False,
            "release": False,
            "read_at": self.now,
            "written_by": "reconcile",
            **fields,
        }
        names = ["id", "org_id", "repo_id", "number", *values]
        self.connection.execute(
            f"INSERT INTO hub.core_pull ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            (_id(self.now), self.org, self.repo, number, *values.values()),
        )
        if link:
            self.connection.execute(
                "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
                (_id(self.now), self.org, self.repo, number, self.task, _id(self.now), self.now),
            )
            self.numbers.append(number)
        return number

    def judged(self, number: int) -> None:
        """The stored decision that lets the pull request merge, as the job `evaluation.decide` leaves it, and that
        nothing holds the merge, as the job `evaluation.hold` stores it then: only so is one ready to merge."""
        self.connection.execute(
            "UPDATE hub.core_pull SET decision_hold = NULL WHERE repo_id = %s AND number = %s", (self.repo, number)
        )
        self.connection.execute(
            "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict,"
            " rule_version, assessed_at, facts_built_at, source_changed_at) SELECT p.repo_id, p.number, p.org_id,"
            " p.head_sha, p.head_sha, 'merge', %s, %s, %s, p.changed_at FROM hub.core_pull p"
            " WHERE p.repo_id = %s AND p.number = %s",
            (engine.VERSION, self.now, self.now, self.repo, number),
        )

    def release(self, base: str, head: str, *, merged_minutes_ago: int | None) -> int:
        at = None if merged_minutes_ago is None else self.now - timedelta(minutes=merged_minutes_ago)
        return self.pull(
            f"Release: {head} -> {base}",
            link=False,
            pull_class="release",
            state="open" if at is None else "merged",
            base=base,
            head=head,
            release=True,
            merged_at=at,
            closed_at=at,
        )

    def stage(self, number: int, branch: str, state: str, **fields: Any) -> None:
        reached = state == "reached"
        values: Json = {
            "via": "ancestor" if reached else None,
            "reached_at": self.now - timedelta(minutes=20) if reached else None,
            "reason": None,
            "release_number": None,
            "merge_sha": _sha(),
            "carrier_sha": _sha() if reached else None,
            "branch_sha": _sha(),
            "checked_at": self.now - timedelta(minutes=1),
            **fields,
        }
        names = ["id", "org_id", "repo_id", "number", "branch", "state", *values]
        self.connection.execute(
            f"INSERT INTO hub.core_pull_stage ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            (_id(self.now), self.org, self.repo, number, branch, state, *values.values()),
        )

    def revert(self, number: int, by_number: int) -> None:
        self.connection.execute(
            "INSERT INTO hub.core_pull_revert (id, org_id, repo_id, number, by_number, found_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (_id(self.now), self.org, self.repo, number, by_number, self.now),
        )


def _merged(w: _Writer, title: str) -> int:
    return w.pull(title, state="merged", ci="success")


def _scenario(w: _Writer, scenario: str, reason: str | None) -> None:
    if scenario == "open":
        w.pull(
            "Open change",
            ci="pending",
            mergeable="conflict",
            mergeable_current=True,
            review1_count=1,
            review1_result="no_defect",
            review1_on_head=True,
        )
    elif scenario == "several":
        w.pull("Draft change", draft=True, pull_class="draft")
        ready = w.pull(
            "Ready change",
            ci="success",
            mergeable="clean",
            mergeable_current=True,
            review1_count=1,
            review1_result="no_defect",
            review1_on_head=True,
            review2_count=1,
            review2_result="no_defect",
            review2_on_head=True,
            merge_ready=True,
            pull_class="merge_ready",
        )
        w.judged(ready)
        w.pull("Closed change", state="closed", closed_at=w.now - timedelta(minutes=5))
    elif scenario == "many":
        for index in range(1, MANY + 1):
            w.pull(f"Change {index} of {MANY}", ci="success")
    elif scenario == "develop":
        number = _merged(w, "Merged on develop")
        w.release("staging", "develop", merged_minutes_ago=None)
        w.stage(number, "staging", "outstanding")
        w.stage(number, "main", "outstanding")
    elif scenario == "staging":
        number = _merged(w, "Merged up to staging")
        release = w.release("staging", "develop", merged_minutes_ago=10)
        w.stage(number, "staging", "reached", release_number=release)
        w.stage(number, "main", "outstanding")
    elif scenario == "production":
        number = _merged(w, "Merged up to production")
        squashed = w.release("staging", "develop", merged_minutes_ago=15)
        release = w.release("main", "staging", merged_minutes_ago=5)
        w.stage(number, "staging", "reached", via="release_pull", release_number=squashed)
        w.stage(number, "main", "reached", release_number=release)
    elif scenario == "reverted":
        title = "Reverted change"
        number = _merged(w, title)
        by = w.pull(f'Revert "{title}"', link=False, state="merged", ci="success")
        w.revert(number, by)
        w.stage(number, "staging", "outstanding")
        w.stage(number, "main", "outstanding")
    elif scenario == "unknown":
        _unknown(w, str(reason))


def _unknown(w: _Writer, reason: str) -> None:
    if reason == "base_not_listed":
        w.pull("Merged into a feature branch", state="merged", base="feature/parent")
        return
    number = _merged(w, f"Stages unknown: {reason}")
    if reason in ROW_REASONS:
        merge_sha = None if reason == "merge_commit_unknown" else _sha()
        for branch in ("staging", "main"):
            w.stage(number, branch, "unknown", reason=reason, merge_sha=merge_sha)


def seed(pool: ConnectionPool[psycopg.Connection[Any]], task: str, body: Json, now: datetime | None = None) -> Json:
    """One scenario for the task (module docstring); `ScenarioInvalid` for an unknown scenario or reason."""
    scenario, reason = str(body.get("scenario")), body.get("reason")
    if scenario not in SCENARIOS or (scenario == "unknown") != (reason is not None):
        raise ScenarioInvalid("scenario")
    if reason is not None and reason not in REASONS:
        raise ScenarioInvalid("reason")
    at = now or datetime.now(UTC)
    with pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT org_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise ScenarioInvalid("task")
        org = found[0]
        reader, read_error = REPO_STATES.get(str(reason), ("ok", None))
        name = "dfxswiss/app" if reason in REPO_STATES else "dfxswiss/agent"
        repo = _repo(connection, org, name, reader=reader, read_error=read_error, now=at)
        writer = _Writer(connection, task, org, repo, at)
        _scenario(writer, scenario, reason)
        frame = rows.task_json(connection, task)
    if frame is not None:
        publish(Audience("org", org), "task", frame)
    return {"repo": name, "numbers": writer.numbers}
