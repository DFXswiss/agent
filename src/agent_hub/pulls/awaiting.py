"""The results of check runs the pull readers still wait for (`hub.core_pull_awaited`, ADR-4716 section 3).

GitHub may answer with an older state of a head than an answer before it. The reader (`reader.Reader`) then waits for
the result it knew and reads the pull request again until an answer confirms it. The older answer has overwritten the
stored check by then, and the red status of a heavy check hides the difference from the reconciliation, so the result
it waits for is known nowhere else. Therefore the transaction that writes such an answer also writes what is awaited:

- `keep`: after a read, at most one row per pull request, and only when what is awaited changed. Nothing awaited leaves
  the row empty (the hub does not delete, E-66), and a pull request on which nothing ever was has none;
- `of_pull`: before a read, so a reader knows also what the other one waits for, and again in the transaction that
  writes the answer, because another read may have ended since;
- `of_repo`: once per repository, when a reader starts or takes the reconciliation over (`reader.Reader._recall`).

A row counts for its head alone: after a push it is history, until something is awaited on the new head."""

from __future__ import annotations

from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.pulls import derive


class Awaited(NamedTuple):
    """What the readers wait for on the head `head_sha`."""

    head_sha: str
    runs: frozenset[derive.CheckRow]
    """The awaited runs, each with the result it is awaited with (`reader.Answer.awaited`)."""
    apart: frozenset[int]
    """The runs GitHub listed without a workflow, by ID (`reader.Answer.apart`); stored are those among `runs`."""
    unordered: bool
    """Whether a run was seen with two results whose ends have no order (`reader.Answer.unordered`)."""
    at: datetime
    """When the read began that wrote it."""


_COLUMNS = "k.head_sha, k.runs, k.unordered, k.at"
OF_PULL = f"SELECT {_COLUMNS} FROM hub.core_pull_awaited k WHERE k.repo_id = %s AND k.number = %s"
OF_REPO = (
    f"SELECT k.number, {_COLUMNS} FROM hub.core_pull_awaited k JOIN hub.core_pull p"
    " ON p.repo_id = k.repo_id AND p.number = k.number AND p.head_sha = k.head_sha AND p.state = 'open'"
    " WHERE k.repo_id = %s AND (k.unordered OR k.runs <> '[]'::jsonb)"
)
KEEP = (
    "INSERT INTO hub.core_pull_awaited (repo_id, number, org_id, head_sha, runs, unordered, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha,"
    " runs = EXCLUDED.runs, unordered = EXCLUDED.unordered, at = EXCLUDED.at"
)


def _awaited(head_sha: str, runs: list[list[Any]], unordered: bool, at: datetime) -> Awaited:
    found = frozenset(
        derive.CheckRow("check_run", workflow, name, run, result, ended and datetime.fromisoformat(ended))
        for workflow, name, run, result, ended, _ in runs
    )
    return Awaited(head_sha, found, frozenset(run for _, _, run, _, _, apart in runs if apart), unordered, at)


def of_pull(connection: Any, repo_id: UUID, number: int) -> Awaited | None:
    """What is awaited on the pull request, on whatever head; None where nothing ever was."""
    row = connection.execute(OF_PULL, (repo_id, number)).fetchone()
    return None if row is None else _awaited(*row)


def of_repo(connection: Any, repo_id: UUID) -> dict[int, Awaited]:
    """What is awaited on the present heads of the repository's open pull requests, by their numbers."""
    return {number: _awaited(*row) for number, *row in connection.execute(OF_REPO, (repo_id,)).fetchall()}


def _said(awaited: Awaited) -> tuple[Any, ...]:
    return awaited.runs, awaited.apart & {run.github_id for run in awaited.runs}, awaited.unordered


def keep(connection: Any, repo: Any, number: int, before: Awaited | None, now: Awaited) -> None:
    """Write what is awaited `now` where it differs from the row `before`, which the caller read under the lock of the
    pull request it still holds (`store.write_pull`): two reads may overlap (`reader.Reader._owned`), so the row may
    have changed since this read began."""
    if before is None or before.head_sha != now.head_sha:
        before = Awaited(now.head_sha, frozenset(), frozenset(), False, now.at)
    if _said(before) == _said(now):
        return
    runs = [
        [
            run.workflow,
            run.name,
            run.github_id,
            run.conclusion,
            None if run.completed_at is None else run.completed_at.isoformat(),
            run.github_id in now.apart,
        ]
        for run in sorted(now.runs, key=lambda run: run.github_id)
    ]
    connection.execute(KEEP, (repo.id, number, repo.org_id, now.head_sha, Jsonb(runs), now.unordered, now.at))
