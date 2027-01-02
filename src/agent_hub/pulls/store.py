"""The reader's writes into the tables of ADR-1137 section 4 (`hub.core_*`).

Every function takes the caller's connection and runs inside its transaction. A re-read that writes the same values
keeps no version (`hub.keep_row()` with the bump columns of the migration `20261214110324_core_pulls`); every change
of a pull request that a reader of the hub follows is one row of `hub.core_pull_change` with its old and new value,
its time and its cause (`delivery`, `read` or `reconcile`). A function answers whether it changed anything a read of
section 7 answers, so the reader knows when to send the frame `pulls`.

- `listed`: the listed repositories with their listed branches; the reader reads those with a name.
- `set_reader`: the reader's state of a repository (`ok` with `reconcile_seconds`, `throttled` with
  `reader_reset_at`, `not_configured`), written only when it changed.
- `write_repo`, `set_read_error`: GitHub's facts of a repository, or its read error (`not_installed`, `forbidden`).
- `superseded`: whether a reconciliation that began later has written the repository already; the first page of the
  earlier one then writes nothing (ADR-4716 section 4). `covered`: how that later one ended; `covering` and
  `unfinished`: which read to ask for where the row does not say it.
- `set_read_failure`: the newest failed read of a repository (`Failure`: GitHub's code, status and message and the
  App's rate budget then, ADR-1316 P5); `write_repo` clears it, so it stands while no reconciliation succeeded since.
- `write_branch`: a listed branch's head, CI and checks; a head no delivery brought makes the kept facts of the open
  pull requests into it old where the platform runs the light checks of the repository (`BASE_UNKNOWN`); an answer
  that names another head than the row writes nothing when the branch moved while GitHub was asked
  (`BranchWritten.older`).
- `stored_pulls`: the state fields of the stored pull requests of a repository (with base, head and `counted`, and
  the facts, class and `merge_ready` the derivation reads and wrote), for the reconciliation's comparison, and whether
  a run of its review columns rests on the source the switch `records_decide` does not count (`Stored.stale_source`,
  `agent_hub.pulls.review_source.stale`), so the reconciliation writes such a pull request again.
- `write_pull`: one pull request in full, with its checks, its A38 reviews, the computed state (merge state, CI,
  reviews, class, `counted`, `merge_ready`, `release`) and its change rows; for a new pull request or a changed title
  also the title's task link (`agent_hub.pulls.tasks.link_title`, ADR-1137 section 6), under the repository's claim
  lock taken before the row's (`tasks.lock_claims`), so it never waits for a task's close that waits for its row;
  each review row with whether a valid Review 2 record blocks the merge (`hub.core_review.blocks_merge`,
  `blocks_merge_of`).

The CI of a head and the derived fields come from `agent_hub.pulls.derive` (shared with the webhook routing): the
CI is `derive.rollup` of the conclusions of the head's check runs and commit statuses (`_write_checks`) without the
hub's own and those a heavy check left (`agent_hub.pulls.leftovers`, ADR-4552; a listed branch has no base, so there all
count and no merge reads its CI), the class, `counted`,
`merge_ready`, `release` and `on_head` are `derive.derive`, which waives no Review 2 (ADR-1153). Where the
approval policy names the model of Review 2 for the base, the newest Review 2 counts only when it is invalid or of that
model (`counted_review`), as the guard and the coordinator choose it; `hub.core_review` keeps every review comment
with its model.

While the switch `records_decide` is on (`Context.records_decide`, docs/platform/pull-request-records.md, "The record
decides"), a review comment decides nothing: `write_pull` parses none, writes no row of `hub.core_review` for it and
counts the runs from the review records of the current head alone (`recorded_runs`); the rows of comments parsed
before the switch stay as history and authorize nothing. The review records write their rows and the review columns
themselves (`agent_hub.pulls.records`). After the way back (the switch off) the rows of records stay as history and
count for nothing. Which rows count is written once, in `agent_hub.pulls.review_source`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from operator import itemgetter
from typing import Any, NamedTuple
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.github_access import IN_EFFECT
from agent_hub.pulls import a38_reviews, derive, leftovers, locks, moves, review_source, rules, tasks
from agent_hub.pulls.graphql import Branch, Check, Pull
from agent_hub.pulls.sync import TICK, end_apart, ended_runs, head_rows, lock_head, new_id, own_displays, rollup
from agent_hub.records import contained
from agent_hub.records.lists import DECIDING
from agent_hub.sessions.effects import Effects

READ_ERRORS = frozenset({"not_installed", "forbidden"})
MAX_VALUE_BYTES = 1024


@dataclass(frozen=True)
class Repo:
    """A listed repository as the reader reads it."""

    id: UUID
    org_id: UUID
    full_name: str | None
    alias: str | None
    default_branch: str | None
    read_error: str | None
    reader: str
    reconcile_seconds: int | None
    reader_reset_at: datetime | None
    branches: tuple[str, ...]

    @property
    def key(self) -> str:
        """The key of its entry of `core_repos.json` (`core_repos.CoreRepo.key`)."""
        return f"alias:{self.alias}" if self.alias is not None else str(self.full_name)


def listed(connection: Any) -> list[Repo]:
    """The listed repositories in effect (`agent_hub.github_access.IN_EFFECT`: a repository a save of the overview
    setting removed is no longer read, also before the job `pulls.sync_overview` unlists it) in a stable order
    (organization, listing, ID) with their listed branches."""
    rows = connection.execute(
        "SELECT r.id, r.org_id, r.full_name, r.alias, r.default_branch, r.read_error, r.reader, r.reconcile_seconds,"
        " r.reader_reset_at, COALESCE(array_agg(b.name ORDER BY b.name) FILTER (WHERE b.id IS NOT NULL), '{}')"
        " FROM hub.core_repo r"
        " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.unlisted_at IS NULL"
        " WHERE r.unlisted_at IS NULL AND " + IN_EFFECT + " GROUP BY r.id ORDER BY r.org_id, r.listed_at, r.id"
    ).fetchall()
    return [
        Repo(
            id=row[0],
            org_id=row[1],
            full_name=row[2],
            alias=row[3],
            default_branch=row[4],
            read_error=row[5],
            reader=row[6],
            reconcile_seconds=row[7],
            reader_reset_at=row[8],
            branches=tuple(row[9]),
        )
        for row in rows
    ]


def set_reader(
    connection: Any, repo: Repo, reader: str, reconcile_seconds: int | None, reset_at: datetime | None
) -> bool:
    """The reader's state of `repo`; True when it changed."""
    if (repo.reader, repo.reconcile_seconds, repo.reader_reset_at) == (reader, reconcile_seconds, reset_at):
        return False
    connection.execute(
        "UPDATE hub.core_repo SET reader = %s, reconcile_seconds = %s, reader_reset_at = %s WHERE id = %s",
        (reader, reconcile_seconds, reset_at, repo.id),
    )
    return True


def set_read_error(connection: Any, repo: Repo, error: str, now: datetime) -> bool:
    """The read error of a repository GitHub does not let the App read; its last read state stays. `now` is when the
    read began: one that began before the read the row holds writes nothing (`superseded`)."""
    written = connection.execute(
        "UPDATE hub.core_repo SET read_error = %s, read_at = %s WHERE id = %s AND (read_at IS NULL OR read_at <= %s)",
        (error, now, repo.id, now),
    )
    return bool(written.rowcount) and repo.read_error != error


def last_reconciled(connection: Any, repos: list[UUID]) -> dict[UUID, datetime]:
    """When the newest complete reconciliation of each of these repositories began (`write_reconciled`); without those
    that have none."""
    rows = connection.execute(
        "SELECT id, reconciled_at FROM hub.core_repo WHERE id = ANY(%s::uuid[]) AND reconciled_at IS NOT NULL", (repos,)
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def write_reconciled(connection: Any, repo: Repo, started: datetime) -> None:
    """Mark a completed reconciliation of the repository (`hub.core_repo.reconciled_at`, ADR-1490): `started` is the
    time the reconciliation began; a later mark is never moved back. Only the reader calls it, once every page was
    answered and every pull request the reconciliation queued was written (`agent_hub.pulls.reader`)."""
    connection.execute(
        "UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s AND (reconciled_at IS NULL OR reconciled_at < %s)",
        (started, repo.id, started),
    )


FAILURES = frozenset(
    {
        "unauthorized",
        "forbidden",
        "not_found",
        "rate_limited",
        "unavailable",
        "timeout",
        "unreachable",
        "invalid_answer",
        "refused",
    }
)
"""The codes of a failed read `hub.core_repo.read_failure` keeps: the App client's codes of a request GitHub answered
or that did not reach it (`github_app.GitHubAppError.code`), without `throttled` - the guard refused that read before
any request, and the reader's state names it (`set_reader`)."""


@dataclass(frozen=True)
class Failure:
    """A failed read of a repository (`set_read_failure`)."""

    code: str
    status: int | None
    message: str | None
    remaining: int | None
    reset_at: datetime | None


def set_read_failure(
    connection: Any, repo: Repo, failure: Failure, now: datetime, *, began: datetime | None = None
) -> None:
    """Record the newest failed read of `repo` (module docstring); its other values stay. A code outside `FAILURES`
    and a status outside 100-599 are no failure of GitHub's and are recorded without (`invalid_answer`, no status).
    `began` is when the failed read began: a reconciliation that began later and succeeded has cleared it already."""
    code = failure.code if failure.code in FAILURES else "invalid_answer"
    status = failure.status if failure.status is not None and 100 <= failure.status <= 599 else None
    remaining = None if failure.remaining is None else max(failure.remaining, 0)
    connection.execute(
        "UPDATE hub.core_repo SET read_failure = %s, read_failure_status = %s, read_failure_words = %s,"
        " read_failure_at = %s, read_failure_remaining = %s, read_failure_reset_at = %s WHERE id = %s"
        " AND (read_at IS NULL OR read_at <= %s)",
        (code, status, failure.message, now, remaining, failure.reset_at, repo.id, now if began is None else began),
    )


def superseded(connection: Any, repo: Repo, began: datetime) -> bool:
    """Whether the row holds the first page of a reconciliation that began after `began`, or a read error found since.
    Two reconciliations of one repository can overlap (`agent_hub.pulls.reconciler` in two processes, or beside the
    page an event asked the hub's reader for), and the one that began earlier may be answered later: everything its
    first page says is older then. The row stays locked to the end of the transaction, so what the caller writes in
    it (`write_repo`, `write_branch`, `lists.see`) is decided once. As `write_repo` locks it, the foreign keys of the
    other writers' rows pass (`agent_hub.pulls.locks`, 2)."""
    row = connection.execute("SELECT read_at FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE", (repo.id,)).fetchone()
    return bool(row and row[0] and row[0] > began)


def covered(connection: Any, repo_id: UUID, began: datetime) -> bool | None:
    """How the later reconciliation ended that dropped the one begun at `began` (`superseded`): True when it is complete
    (`write_reconciled`), False when GitHub refused the repository or a read of it failed since, None while it says
    neither. The row answers, since the later one may run in another process. A repository that is gone is covered."""
    row = connection.execute(
        "SELECT reconciled_at >= %s, read_error IS NOT NULL OR read_failure_at >= %s FROM hub.core_repo WHERE id = %s",
        (began, began, repo_id),
    ).fetchone()
    if row is None or row[0]:
        return True
    return False if row[1] else None


def covering(connection: Any, repo_id: UUID, began: datetime) -> datetime | None:
    """When the read began whose first page the repository's row holds, if that was at `began` or later: the one that
    covers a reconciliation begun then, and whose lock says whether it still works (`agent_hub.pulls.underway`)."""
    row = connection.execute(
        "SELECT read_at FROM hub.core_repo WHERE id = %s AND read_at >= %s", (repo_id, began)
    ).fetchone()
    return None if row is None else row[0]


def unfinished(connection: Any, repos: list[UUID]) -> dict[UUID, datetime]:
    """When the read began whose first page the row of each of these repositories holds, for those where nothing says
    how it ended (`covered` of that read): not marked complete, and no read error and no failure since."""
    rows = connection.execute(
        "SELECT id, read_at FROM hub.core_repo WHERE id = ANY(%s::uuid[]) AND read_at IS NOT NULL"
        " AND (reconciled_at IS NULL OR reconciled_at < read_at) AND read_error IS NULL"
        " AND (read_failure_at IS NULL OR read_failure_at < read_at)",
        (repos,),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


_CLEARED = "".join(
    f", {name} = CASE WHEN read_failure_at > %(now)s THEN {name} END"
    for name in (
        "read_failure",
        "read_failure_status",
        "read_failure_words",
        "read_failure_at",
        "read_failure_remaining",
        "read_failure_reset_at",
    )
)
"""A successful read clears the failed read, but not one of a read beside it that failed after this one began."""


def write_repo(
    connection: Any,
    repo: Repo,
    *,
    github_id: int,
    private: bool,
    default_branch: str | None,
    open_issues: int,
    one_review_authors: tuple[str, ...] | None,
    now: datetime,
    default_read: bool = True,
) -> tuple[bool, str | None]:
    """GitHub's facts of a repository after a successful read (its read error and its failed read cleared) and, when
    the reader read the guard file this time, its `one_review_authors` (an empty list for a missing file or key).
    Without `default_read` (GitHub failed on the default branch, `graphql.Page.default_read` false) a `default_branch`
    of None keeps the branch the row has under its lock, never one the caller read before: a reader that stored another
    branch meanwhile keeps it (Review 1 of #4589, follow-up). Whether an answered value changed or the row had a failed
    read, which a successful read clears unless it failed after this one began and which makes kept facts decide again,
    and the default branch the row has now, which the caller counts with (`derive.counting_base`). `now` is when the
    read began; the caller asks `superseded` first."""
    *before, failed = connection.execute(
        "SELECT github_id, private, default_branch, open_issues, read_error, one_review_authors, read_failure"
        # the mode of the update below: a foreign key to the repository passes, so no writer of a row of it waits here
        " FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE",
        (repo.id,),
    ).fetchone()
    if not default_read and default_branch is None:
        default_branch = before[2]
    authors = before[5] if one_review_authors is None else list(one_review_authors)
    connection.execute(
        "UPDATE hub.core_repo SET github_id = %(github_id)s, private = %(private)s, default_branch = %(branch)s,"
        " open_issues = %(issues)s, read_error = NULL, one_review_authors = %(authors)s, read_at = %(now)s"
        + _CLEARED
        + " WHERE id = %(repo)s",
        {
            "github_id": github_id,
            "private": private,
            "branch": default_branch,
            "issues": open_issues,
            "authors": authors,
            "now": now,
            "repo": repo.id,
        },
    )
    answered = (github_id, private, default_branch, open_issues, None, authors)
    return failed is not None or tuple(before) != answered, default_branch


WRITE_CHECKS = (
    "INSERT INTO hub.core_check AS k (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
    " github_id, started_at, completed_at, updated_at, read_at, counted_at, known_at, paired_at)"
    " SELECT n.id, %s, %s, %s, n.kind, n.workflow, n.name, n.status, n.conclusion, n.github_id, n.started_at,"
    " n.completed_at, n.updated_at, n.read_at, n.counted_at, n.known_at, n.paired_at"
    " FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::bigint[],"
    " %s::timestamptz[], %s::timestamptz[], %s::timestamptz[], %s::timestamptz[], %s::timestamptz[],"
    " %s::timestamptz[], %s::timestamptz[]) AS n (id, kind, workflow, name, status, conclusion, github_id,"
    " started_at, completed_at, updated_at, read_at, counted_at, known_at, paired_at)"
    " ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE SET"
    " status = EXCLUDED.status, conclusion = EXCLUDED.conclusion, github_id = EXCLUDED.github_id,"
    " started_at = EXCLUDED.started_at, completed_at = EXCLUDED.completed_at, read_at = EXCLUDED.read_at,"
    " counted_at = EXCLUDED.counted_at, known_at = EXCLUDED.known_at, paired_at = EXCLUDED.paired_at,"
    " updated_at = CASE WHEN k.kind = 'check_run' THEN EXCLUDED.updated_at ELSE k.updated_at END"
)
"""Every check of one head in one statement, each key at most once: the writer holds rows a route of the Agent API may
wait for (`agent_hub.pulls.locks`), so that hold must not grow by a request to the database with each check."""


_NONE: tuple[datetime | None, datetime | None, datetime | None] = (None, None, None)
"""The marks of a run no read counted, knew or paired under its name (`_marks`)."""


def _write_checks(
    connection: Any, repo: Repo, head_sha: str, checks: Sequence[Check], *, now: datetime, number: int | None = None
) -> tuple[bool, str, dict[str, int], bool]:
    """The checks of a head (one row per kind, workflow and name): whether one is new or changed, the head's CI with
    its counts, and whether a run waits for a read that asks later (`end_apart`). The column `heavy` is written no more
    (ADR-4554: no heavy suite runs in the CI); a new row takes its default, false. A check run stands in one row: one a
    delivery kept apart (`derive.apart`) stays there, since this read does not see its App, and a row without its
    workflow gives way to the one that names it. The time of its newest state goes with it (`updated_at`, as a delivery
    names it), so an older delivery that comes late still loses.

    GitHub's answer decides over every row written before it was asked (`now`). After that a delivery may have written a
    newer state of a run (`_newest`) or a newer run of the name, whose row then stays. A run that stands apart ends
    before that by the mirror, unless the answer names it unfinished (`end_apart`). An unfinished run without a row that
    is a display of the hub - the hub posted it, or its end proves it - gets none and does not count: the answer names
    the App's ID alone, so `parse_checks` cannot tell.

    The CI is that of `checks` (`_ci`), and beside them count the rows of five kinds of runs the answer leaves out
    (`rollup`): one that stands apart; such a newer run, which supersedes older ones of the answer (`_outrun`); one
    whose end this read took from the mirror and that is a proven check; one a read that asked then or later counted;
    and one whose place in GitHub's list - it holds one run of a name and workflow - a newer run has taken that takes no
    run's row: such a display, one that stands apart, or one that has another name since. The last three supersede none
    that GitHub names. What decides stands in the
    rows, so another read of the same moment decides alike, and an earlier one that is written last follows what the
    later one counted (`counted_at`, `_beside`), with two limits until the next read: of two runs of a name without a
    workflow only the newer has a row, so the earlier read shows its result alone; and a run without a workflow that no
    read has known (`known_at`), as one that stood apart, looks new where its row was written after GitHub was asked,
    also where a read counted it beside the older one and a later read counted that one again. A row of an earlier read
    that the answer leaves out for no such reason counts no more. For the pull request `number` what a heavy check left
    does not count (`_heavy`)."""
    answered = [check for check in checks if check.kind == "check_run"]
    unfinished = [check.github_id for check in answered if check.status != "completed"]
    names = {check.github_id: check.name for check in answered}
    ended = end_apart(
        connection,
        repo.id,
        head_sha,
        now,
        besides=unfinished,
        answered=names.keys(),
        suites={check.github_id: check.workflow for check in checks if check.kind == "check_suite"},
    )
    ends = ended_runs(connection, repo.id, head_sha, unfinished, now)
    rows = connection.execute(
        "SELECT id, kind, workflow, name, status, conclusion, github_id, updated_at, started_at, completed_at,"
        " read_at, counted_at, known_at, paired_at FROM hub.core_check WHERE repo_id = %s AND head_sha = %s",
        (repo.id, head_sha),
    ).fetchall()
    stored = {(row[1], row[2], row[3]): (row[4], row[5]) for row in rows}
    ran = [row for row in rows if row[1] == "check_run"]
    apart = {row[6] for row in ran if row[2].startswith(derive.APART)}
    rowless = names.keys() - {row[6] for row in ran}
    opened = rowless.intersection(unfinished)
    shown = {run for run in opened if run in ends and ends[run].shown}
    displays = shown | own_displays(connection, repo.id, head_sha, opened)
    aside = apart | displays
    times: dict[int, tuple[datetime | None, datetime]] = {}
    found: list[Check] = []
    for check in checks:
        if check.kind != "check_run":
            found.append(check)
            continue
        ident = check.github_id
        if ident in displays:
            continue
        again = ends[ident].again if ident in ends else None
        newest, at, seen = _newest(check, [row for row in ran if row[6] == ident], now, again)
        times[ident], names[ident] = (at, seen), newest.name
        found.append(replace(newest, workflow=derive.apart(ident)) if ident in apart else newest)
    # the marks of a run the answer names anew say nothing of its place under that name
    checks, held = found, {row[6]: row if names.get(row[6], row[3]) == row[3] else (*row[:11], *_NONE) for row in ran}
    keys = {check.github_id: (check.workflow, check.name) for check in checks if check.kind == "check_run"}
    gone = [(row[0], row[6]) for row in ran if keys.get(row[6], (row[2], row[3])) != (row[2], row[3])]
    # a delivery may have given a run the name of another one of the answer: the newest run has their row
    newest_of = {key: run for run, key in sorted(keys.items())}
    # the proven runs with a row that the answer leaves out and no newer proven run of the name supersedes, each with
    # the runs of the answer that had a place in GitHub's list where it may stand; a run of another or no known workflow
    # supersedes none that a read which asked later still counted
    unnamed = [
        (row, [check for check in answered if check.name == row[3] and _compete(check.workflow, row[2])])
        for row in ran
        if row[6] not in keys
        and row[6] not in apart
        and not any(
            check.github_id > row[6]
            and names[check.github_id] == row[3]
            and _compete(check.workflow, row[2])
            and (check.workflow == row[2] or not _beside(row, held.get(check.github_id), now + TICK))
            for check in answered
            if check.github_id not in aside
        )
    ]
    # the runs apart that the answer leaves out: `parse_checks` skips one that names the hub's App by its ID alone. What
    # a delivery wrote after GitHub was asked may have another name than the run had in GitHub's list
    skipped = [(row[6], row[3], row[10] > now) for row in ran if row[6] in apart and row[6] not in keys]
    displaced = {
        row[6]
        for row, places in unnamed
        if ended.get(row[6])
        or row[10] >= now
        or (row[11] is not None and row[11] >= now)
        or any(run > row[6] and (renamed or name == row[3]) for run, name, renamed in skipped)
        or any(
            check.github_id > row[6] and (check.github_id in aside or names[check.github_id] != check.name)
            for check in places
        )
    }
    # such a run without a row gets none beside the later one, which nothing would end once that loses its proof
    outrun = _outrun([row for row, _ in unnamed if row[6] in displaced], held, keys, now)
    _take_out(connection, gone)
    # no older run of the answer takes the row of a later one or of a displaced one that did not pass
    changed, beside, paired, taken = (
        bool(ended or gone),
        apart - keys.keys(),
        _paired(
            [check for check in answered if check.github_id not in displays and names[check.github_id] == check.name]
        ),
        {
            (row[2], row[3])
            for row, _ in unnamed
            if row[10] > now or (row[6] in displaced and row[5] not in derive.SUCCESS)
        },
    )
    written = [
        check
        for check in checks
        if check.kind != "check_run"
        or not (
            check.github_id in outrun & rowless
            or (check.workflow, check.name) in taken
            or check.github_id < newest_of[check.workflow, check.name]
        )
    ]
    changed = changed or any(
        stored.get((check.kind, check.workflow, check.name)) != (check.status, check.conclusion) for check in written
    )
    marks = {
        run: _marks(
            held.get(run),
            counted=None if run in outrun | apart else now,
            known=None if run in apart else now,
            paired=now if run in paired else None,
        )
        for run in keys
    }
    _put_in(connection, repo, head_sha, written, times=times, marks=marks, now=now)
    heavy = _heavy(connection, repo, head_sha, number, [(check.kind, check.name) for check in checks])
    runs = head_rows(connection, repo.id, head_sha) if beside or displaced else []
    # these runs count like checks of the answer, so they supersede none that is left of it
    standing = _standing(
        [row for row in runs if row.kind == "check_run" and row.github_id in displaced], held, ended, now
    )
    known = [row[6] for row in ran if row[6] not in keys.keys() | apart and row[10] <= now]
    _mark_left_out(connection, repo.id, head_sha, now, counted=[row.github_id for row in standing], known=known)
    if not beside and not displaced:
        return changed, *_ci(checks, heavy), False
    named = [
        derive.CheckRow(item.kind, item.workflow, item.name, item.github_id, item.conclusion)
        for item in checks
        if item.kind != "check_run" or item.github_id not in outrun
    ] + standing
    return (
        changed,
        *rollup([row for row in runs if row.kind == "check_run" and row.github_id in beside], heavy, named),
        None in ended.values(),
    )


def _put_in(
    connection: Any,
    repo: Repo,
    head_sha: str,
    checks: Sequence[Check],
    *,
    times: Mapping[int, tuple[datetime | None, datetime]],
    marks: Mapping[int, tuple[datetime | None, datetime | None, datetime | None]],
    now: datetime,
) -> None:
    """Write the rows of `checks` in one statement (`WRITE_CHECKS`): one row per key, of the last check of it as the
    answer orders them, since one statement may not write a row twice. `times` holds the newest time and the `read_at`
    of each check run, `marks` its `counted_at`, `known_at` and `paired_at` (`_marks`); a commit status is as old as the
    read (`now`) and has no marks."""
    rows: dict[tuple[str, str, str], tuple[Any, ...]] = {}
    for check in checks:
        run = check.kind == "check_run"
        updated_at, read_at = times[check.github_id] if run else (None, now)
        rows[check.kind, check.workflow, check.name] = (
            new_id(now),
            check.kind,
            check.workflow,
            check.name,
            check.status,
            check.conclusion,
            check.github_id,
            check.started_at,
            check.completed_at,
            updated_at,
            read_at,
            *(marks[check.github_id] if run else _NONE),
        )
    if rows:
        columns = [list(column) for column in zip(*rows.values(), strict=True)]
        connection.execute(WRITE_CHECKS, (repo.org_id, repo.id, head_sha, *columns))


def _standing(
    rows: Sequence[derive.CheckRow], held: Mapping[int, Any], ended: Mapping[int, bool | None], now: datetime
) -> list[derive.CheckRow]:
    """The displaced `rows` that count: each but one that a newer run of the name among them supersedes, unless a read
    that asked at `now` or later counted it beside that one (`_beside`, by the stored rows `held`), or both stood apart
    until this read `ended` them: they counted beside each other so far, and nothing says that one is the other's
    re-run, unless that one came after the read asked."""
    before = {run for run, row in held.items() if ended.get(run) and row[10] <= now}
    return [
        row
        for row in rows
        if not any(
            derive.superseded_by(row, other)
            and not (ended.get(row.github_id) and other.github_id in before)
            and not _beside(held[row.github_id], held[other.github_id], now)
            for other in rows
        )
    ]


_MARK = (
    "UPDATE hub.core_check SET"
    " counted_at = CASE WHEN github_id = ANY(%(counted)s::bigint[]) THEN GREATEST(counted_at, %(now)s)"
    " ELSE counted_at END,"
    " known_at = CASE WHEN github_id = ANY(%(known)s::bigint[]) THEN LEAST(known_at, %(now)s) ELSE known_at END"
    " WHERE repo_id = %(repo)s AND head_sha = %(sha)s AND kind = 'check_run'"
    " AND ((github_id = ANY(%(counted)s::bigint[]) AND (counted_at IS NULL OR counted_at < %(now)s))"
    " OR (github_id = ANY(%(known)s::bigint[]) AND (known_at IS NULL OR known_at > %(now)s)))"
)


def _mark_left_out(
    connection: Any, repo_id: UUID, head_sha: str, now: datetime, *, counted: Sequence[int], known: Sequence[int]
) -> None:
    """Mark the runs the answer of a read that asked at `now` leaves out: those it `counted` all the same, and those it
    had `known` when it asked (`_marks`); those of the answer take the marks with their row. A delivery may have brought
    a counted one since, and then nothing says that it was known. A run that stands apart is in neither: it counts
    beside every other, whatever its place is."""
    if counted or known:
        asked = {"now": now, "repo": repo_id, "sha": head_sha, "counted": list(counted), "known": list(known)}
        connection.execute(_MARK, asked)


def _marks(
    row: Any | None, *, counted: datetime | None, known: datetime | None, paired: datetime | None
) -> tuple[datetime | None, datetime | None, datetime | None]:
    """The `counted_at`, `known_at` and `paired_at` of a run with the stored `row`, for a read that asked at the times
    given, None where it did not count, know or pair the run: when the newest read asked that counted it, when the first
    one asked that knew it in a place of its own, and when the newest one asked whose answer names it beside another run
    of its name (`_paired`). They are columns of their own: `read_at` says how new the state of a run is (`_newest`),
    and a read that counts the run does not make its state newer."""
    before = _NONE if row is None else (row[11], row[12], row[13])
    return (
        max((at for at in (before[0], counted) if at is not None), default=None),
        min((at for at in (before[1], known) if at is not None), default=None),
        max((at for at in (before[2], paired) if at is not None), default=None),
    )


def _paired(answered: Sequence[Check]) -> set[int]:
    """The runs that one answer named beside another one of their name. Each of them had a place of its own in GitHub's
    list, also one that stands apart (`paired_at`): once its end proves it, neither supersedes the other in a read that
    asked earlier. Of one that the answer names alone, or that a delivery renamed since, nothing says so. A run that
    stands apart is neither counted nor known by it (`counted_at`, `known_at`), since that would say the same of a run
    the answer leaves out, which may only have counted because the run apart has its place."""
    times = Counter(check.name for check in answered)
    return {check.github_id for check in answered if times[check.name] > 1}


def _beside(older: Any | None, newer: Any | None, since: datetime) -> bool:
    """Whether a read that asked at `since` or later counted the run with the stored row `older` although it counted the
    `newer` one of its name too, or knew it, or whether its answer named both (`_paired`): both had a place then, so the
    newer one does not supersede it. An earlier read that counted the newer one does not say it, since a delivery may
    have brought that one later; nor does the time of its row, since it may have stood apart then. A run without a row
    is no news."""
    if older is not None and newer is not None and older[13] is not None and older[13] == newer[13] >= since:
        return True
    if older is None or older[11] is None or older[11] < since:
        return False
    return newer is None or bool(newer[11] == older[11] or (newer[12] is not None and newer[12] <= older[11]))


def _outrun(
    left_out: Sequence[Any], held: Mapping[int, Any], keys: dict[int, tuple[str, str]], now: datetime
) -> set[int]:
    """Which checks of the answer - `keys`: the workflow and the present name of each run - a newer run of the name
    supersedes whose row was written after GitHub was asked at `now` (`_replaces`, by the stored rows `held`). Each
    pair of the two is decided for itself. A newer run that did not pass and has no known workflow, and that a still
    newer one of a known workflow supersedes, hides none: it does not count itself, so a failure would show nowhere,
    although one of the two belongs to another workflow than the newest. That still newer one is any of the counted
    runs `left_out` of the answer, also one whose end this read took from the mirror."""
    hidden = {
        row[6]
        for row in left_out
        if not row[2]
        and row[5] not in derive.SUCCESS
        and any(other[6] > row[6] and other[2] and other[3] == row[3] for other in left_out)
    }
    written = [row for row in left_out if row[10] > now and row[6] not in hidden]
    return {
        run
        for run, (workflow, name) in keys.items()
        if not workflow.startswith(derive.APART)
        and any(run < row[6] and name == row[3] and _replaces(row, workflow, held.get(run), now) for row in written)
    }


def _replaces(row: Any, workflow: str, older: Any | None, now: datetime) -> bool:
    """Whether the run with the stored `row` supersedes an older one of its name and of `workflow`, with the row `older`
    if it has one, that GitHub named when it was asked at `now`. A run of the same known workflow does. One whose
    workflow is not known does not where both have a place in GitHub's list: a read that asked before `now` knew it
    already (`known_at`), and GitHub still named the older one after that, or a read that asked at `now` or later
    counted the two beside each other (`_beside`)."""
    if row[2]:
        return bool(row[2] == workflow)
    return (row[12] is None or row[12] >= now) and not _beside(older, row, now)


def _take_out(connection: Any, gone: Sequence[tuple[UUID, int]]) -> None:
    """Delete the rows `gone`, each named by its id and its run, so that a row another run has taken stays."""
    if gone:
        connection.execute(
            "DELETE FROM hub.core_check c USING unnest(%s::uuid[], %s::bigint[]) g(id, run)"
            " WHERE c.id = g.id AND c.github_id = g.run",
            ([row_id for row_id, _ in gone], [run for _, run in gone]),
        )


def _compete(one: str, other: str) -> bool:
    """Whether two runs of one name may stand in one place of GitHub's list, by their workflows ('': not known)."""
    return one == other or "" in (one, other)


def _heavy(
    connection: Any, repo: Repo, head_sha: str, number: int | None, named: Sequence[tuple[str, str]]
) -> frozenset[str]:
    """The contexts a heavy check left on the head of the pull request `number` (`leftovers.of_pull`), asked for only
    where one of its `(kind, name)` checks can be one; none for a listed branch (`number` None)."""
    if number is None or not leftovers.possible(named):
        return frozenset()
    return leftovers.of_pull(connection, repo.id, number, head_sha)


def _newest(
    check: Check, rows: Sequence[Any], now: datetime, again: datetime | None = None
) -> tuple[Check, datetime | None, datetime]:
    """The run `check` of GitHub's answer in its newest state, the newest time known of it, and its `read_at`. The state
    is the answer's, or the one of its `rows` (as `_write_checks` reads them) written after GitHub was asked (`now`)
    where that one is newer (`_overtakes`), which then names the run as well. The times alone say nothing about an
    earlier row: GitHub may name an end before the start, or open a run again. Where the answer names a run unfinished
    that had ended before GitHub was asked - by a row, or by the mirror (`again`, `sync.Ended`) -, its time lies just
    after that end, and after its start where that is later (the answer's where the row holds none), so the old end is
    no news any more. `read_at` never goes back, so another read that asked before the delivery takes nothing back
    either."""
    at, open_again = check.completed_at or check.started_at, check.status != "completed"
    if again is not None:
        at = again if at is None else max(at + TICK, again)
    seen = max([now, *(row[10] for row in rows)])
    for row in sorted(rows, key=itemgetter(10)):
        _, _, _, name, status, conclusion, _, updated, started, completed, written, *_ = row
        kept = updated or completed or started
        if kept is None:
            continue
        if written <= now:
            if open_again and status == "completed":
                kept = max(kept, started or check.started_at or kept) + TICK
        elif _overtakes(check, at, status, started, kept):
            state = {"status": status, "conclusion": conclusion, "started_at": started, "completed_at": completed}
            check = replace(check, name=name, **state)
        at = kept if at is None else max(at, kept)
    return check, at, seen


def _overtakes(check: Check, at: datetime | None, status: str, started: datetime | None, kept: datetime) -> bool:
    """Whether a row written after GitHub was asked, with this state, start and time (`kept`), is newer than the run
    `check` of the answer with its time `at`. Of the start and the end of one run the end is newer, whatever the clocks
    say (as `agent_hub.pulls.handoff` decides it), unless the run was opened again after it; of two states of one time
    the ended one is, and of two alike the row's."""
    ended, done = check.status == "completed", status == "completed"
    if at is None:
        return not ended
    if ended is done or started is None or check.started_at != started:
        return (kept, done) >= (at, ended)
    return at <= max(kept, started) if done else kept > max(at, started)


def _ci(checks: Sequence[Check], heavy: frozenset[str] = frozenset()) -> tuple[str, dict[str, int]]:
    """The CI of a head and its counts: `derive.rollup` over its check runs and commit statuses, without the hub's own
    statuses and those of the contexts `heavy` (`derive.counts_as_check`)."""
    return derive.rollup(check.conclusion for check in checks if derive.counts_as_check(check.kind, check.name, heavy))


def lock_branches(connection: Any, repo: Repo, branches: Sequence[Branch]) -> None:
    """The locks of the heads' checks (`lock_head`) of all `branches`, before the row of the repository and that of the
    first branch are written (`agent_hub.pulls.locks`); `lock_pulls` follows after the repository's."""
    for sha in sorted({branch.head_sha for branch in branches if branch.head_sha is not None}):
        lock_head(connection, repo.id, sha)


BASE_UNKNOWN = (
    "UPDATE hub.core_pull SET mergeable_current = false,"
    " changed_at = GREATEST(%(now)s, changed_at, read_at) + interval '1 microsecond'"
    " WHERE (repo_id, number) IN (SELECT repo_id, number FROM hub.core_pull WHERE repo_id = %(repo)s"
    " AND base = %(base)s AND state = 'open' ORDER BY number FOR NO KEY UPDATE)"
    " RETURNING number"
)
"""The merge state of every open pull request into a base whose head a read found elsewhere is not current: GitHub
computed it for the head before (`write_branch`), as the hand-off of a push says. `changed_at` moves beyond the row's
newest time with it, as `agent_hub.pulls.handoff.OUTDATED` moves it for a delivery: in the same statement, so each row
is written once while a route may wait for it (hub migration `20270101031900_core_pull_own_change` lets the trigger of
the table keep the time). The rows are found by the partial
index `core_pull_open_counts` (the repository's open pull requests) and written by the unique key, locked in the order
of their numbers after the row of the branch, as that hand-off locks them. The reconciliation that wrote the branch
reads each of the numbers returned again (`agent_hub.pulls.reader.Reader.reconcile`), which computes the derived
columns."""
_TOUCHED = (
    "SELECT number FROM hub.core_pull WHERE repo_id = %(repo)s AND number = ANY(ARRAY("
    "SELECT p.number FROM unnest(%(names)s::text[], %(heads)s::text[]) AS n (name, head_sha)"
    " JOIN hub.core_branch b ON b.repo_id = %(repo)s AND b.name = n.name AND b.head_sha IS DISTINCT FROM n.head_sha"
    " JOIN hub.core_pull p ON p.repo_id = %(repo)s AND p.base = n.name AND p.state = 'open'"
    " UNION SELECT p.number FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.head_sha = ANY(%(heads)s::text[])))"
    " ORDER BY number FOR NO KEY UPDATE"
)
"""Lock every pull request `write_branch` may write for the branches `names` at `heads`, in the order of their numbers:
the open ones into a branch that moved (index `core_pull_open_counts`) and those at one of the heads, which the trigger
of a changed check locks (index `core_pull_head_sha`), each locked by the unique key."""


def lock_pulls(connection: Any, repo: Repo, branches: Sequence[Branch]) -> None:
    """Take the locks of what a page's `branches` reach before the first of them is written, after those of
    `lock_branches` and the repository's row (`agent_hub.pulls.locks`): the heads of the repository, then the pull
    requests the writes reach (`_TOUCHED`), so that the writes of one branch after the other lock none out of order."""
    locks.lock_heads(connection, repo.id)
    found = [(branch.name, branch.head_sha) for branch in branches if branch.head_sha is not None]
    if found:
        names, heads = zip(*found, strict=True)
        connection.execute(_TOUCHED, {"repo": repo.id, "names": list(names), "heads": list(heads)})


class BranchWritten(NamedTuple):
    """What `write_branch` did: whether its head, CI or a check changed, the open pull requests into it to read again,
    whether the branch moved while GitHub was asked, so the answer wrote nothing (`older`), whether the lists belong to
    another head than before (`listed`), and whether a check waits for the next read (`waits`, `_write_checks`)."""

    changed: bool
    outdated: frozenset[int]
    older: bool = False
    listed: bool = False
    waits: bool = False


def write_branch(
    connection: Any,
    repo: Repo,
    branch: Branch,
    now: datetime,
    *,
    written: datetime | None = None,
    late: bool = False,
) -> BranchWritten:
    """A listed branch's head and CI with its checks, under the locks of `lock_branches` and `lock_pulls`, which the
    caller took for all branches it writes before the first; whether its head, CI or a check changed, and the open pull
    requests into it to read again, those a head other than the stored one outdated. A branch GitHub does not have
    keeps its last head. `lists_sha` is this head as well: the caller keeps the blob IDs of the lists GitHub named with
    it (`agent_hub.pulls.lists.see`) in the same transaction.

    A head other than the stored one says that the branch moved without a delivery that moved it here (lost, late or
    out of order, `agent_hub.pulls.handoff._push`), which counts as a move like a push (`moves.move`). What the hub
    keeps of the open pull requests into it was computed for the head before: their merge state is not current any
    more, and their kept facts, which where the platform runs the light checks judged the aggregate under the
    definition at that head, decide nothing and are built again (`BASE_UNKNOWN`, ADR-3826, #4601). `written` is the
    hub's time after GitHub answered (default `now`, the time before the read): facts of a build begun until then may
    have read the older tip.

    `late` says that the branch moved after the read asked GitHub (`moves.since`): a delivered push, also a forced one
    back to an earlier head, or a head another read found. When the answer then names another head than the row, or no
    branch, it may be the state before that move: it writes nothing, so it never sets the head back
    (`BranchWritten.older`; the caller reads the branch again, follow-up of #4731 and #4777). No time decides this:
    `hub.core_branch.read_at` also moves with every check of the stored head, and after a push whose delivery was lost
    such checks would have refused each answer that names the new head. An answer that names the stored head writes its
    checks under their own order (`_write_checks`), and the row's time never goes back."""
    outdated: frozenset[int] = frozenset()
    row = connection.execute(
        "SELECT head_sha, ci, ci_counts, lists_sha FROM hub.core_branch WHERE repo_id = %s AND name = %s FOR UPDATE",
        (repo.id, branch.name),
    ).fetchone()
    if late and row is not None and row[0] != branch.head_sha:
        return BranchWritten(False, outdated, older=True)
    if branch.head_sha is None:
        return BranchWritten(False, outdated)
    before = None if row is None else tuple(row[:3])
    if before is not None and before[0] != branch.head_sha:
        moves.move(connection, repo.id, repo.org_id, branch.name, written or now)
        moved = {"now": written or now, "repo": repo.id, "base": branch.name}
        outdated = frozenset(row[0] for row in connection.execute(BASE_UNKNOWN, moved).fetchall())
    checks, ci, counts, waits = _write_checks(connection, repo, branch.head_sha, branch.checks, now=now)
    connection.execute(
        "UPDATE hub.core_branch SET head_sha = %s, lists_sha = %s, ci = %s, ci_counts = %s,"
        " read_at = GREATEST(read_at, %s) WHERE repo_id = %s AND name = %s",
        (branch.head_sha, branch.head_sha, ci, Jsonb(counts), now, repo.id, branch.name),
    )
    listed = row is not None and row[3] != branch.head_sha
    changed = (before or ()) != (branch.head_sha, ci, counts) or checks
    return BranchWritten(changed, outdated, listed=listed, waits=waits)


def pushed_sha(connection: Any, repo_id: UUID, branch: str) -> str | None:
    """The head the last delivered push of a listed branch named (`hub.core_branch.pushed_sha`, written by
    `agent_hub.pulls.handoff.LINEAR` alone); None before the first one."""
    row = connection.execute(
        "SELECT pushed_sha FROM hub.core_branch WHERE repo_id = %s AND name = %s", (repo_id, branch)
    ).fetchone()
    return row[0] if row else None


@dataclass(frozen=True)
class Stored:
    """The state fields of a stored pull request, compared by the reconciliation."""

    state: str
    updated_at: datetime
    head_sha: str
    mergeable: str | None
    mergeable_current: bool
    pending: bool
    ci: str
    comments: int
    base: str
    head: str
    counted: bool
    author: str
    draft: bool
    title: str
    labels: tuple[str, ...]
    review1_result: str | None
    review1_head_sha: str | None
    review2_result: str | None
    review2_head_sha: str | None
    pull_class: str
    merge_ready: bool
    unmodelled: bool = False
    """The current head has a valid Review 2 row whose model was never read (`hub.core_review.model_read` false: written
    before migration `20261221172108_core_review_model`): the reconciliation reads the pull request once more, so its
    runs and `merge_ready` count the base's model (`reader._differs`)."""
    review2_seen: bool = False
    """The pull request has a Review 2 comment (`review2_count` above 0): its runs depend on the policy's model."""
    review2_model: str | None = None
    """The policy's Review 2 model the stored runs were counted under (`hub.core_pull.review2_model`, written by
    `write_pull`): a reconciliation reads the pull request once more when the policy names another model for its base
    now (a release that changes the policy or accepts the preferred model's program, `reader._differs`)."""
    unflagged: bool = False
    """The open pull request's current head has a valid Review 2 row with defects whose `blocks_merge` is not written
    (a row of a reader before hub migration `20261221221500_core_pull_order_review2`): the reconciliation reads it once
    more (`reader._differs`), which writes the flag (`_write_reviews`, `mark_unlisted`)."""
    stale_source: bool = False
    """A run of the review columns with a result at the head rests on the source the switch `records_decide` does not
    count (`review_source.stale`: columns counted from comments before the activation, or from records before the way
    back): the reconciliation reads the pull request once more (`reader._differs`), which writes the columns from the
    counted source."""
    own: tuple[str, ...] = ()
    """The results of the entries on the head the stored `ci` leaves out: the hub's own statuses
    (`derive.HUB_STATUSES`), the check run of the light checks, the newest shown run of each name (ADR-3794) and the
    statuses a heavy check left (`agent_hub.pulls.leftovers`, ADR-4552, of an open pull request). GitHub's rollup
    counts them (`derive.with_own`)."""
    miscounted: bool = False
    """The open pull request's stored `ci` counts what it leaves out: nothing but such entries stand behind it (a row
    written while `agent/hub` still counted), or it is `failure` or `pending` by the status of a heavy check alone
    (written before the facts of the head named that check). It equals GitHub's rollup, so the reconciliation reads the
    pull request for this alone (`reader._differs`), once - the read writes `none`, or the checks that do count."""
    unidentified: bool = False
    """The pull request has no node ID: a delivery that did not prove the same one took it (`handoff._same_pull`), and
    no release of an admin holds until a read wrote the present one (ADR-1153). The read queued with that delivery
    does; where it was lost, the reconciliation orders it, for an open one (`reader._differs`) and for one that ended
    (`reader._unidentified`). An ended one counts only where a delivery took the ID (`unidentified_since`): a row that
    ended before the hub kept node IDs is not read for it."""
    unread: bool = False
    """A `pull_request` delivery wrote the row and no read since: the read queued with it is still to come, or lost."""
    superseded_by: frozenset[int] = frozenset()
    """On an open pull request's head with the status of a heavy check that did not pass, for a stored `ci` of `failure`
    or `pending`: the GitHub IDs of the runs that supersede the checks behind it (`derive.superseding`), none when one
    of these checks is superseded by none. GitHub's rollup stays red by that status, so it does not show that the stored
    `ci` is out of date; the reader reads the pull request until GitHub lists each of these runs
    (`reader.Reader._judged`)."""
    judged: frozenset[derive.CheckRow] = frozenset()
    """The counted checks `superseded_by` was judged from; none for every other pull request."""

    def facts(self) -> derive.Facts:
        """The stored facts the derived fields were computed from (`derive.Facts`)."""
        return derive.Facts(
            state=self.state,
            draft=self.draft,
            title=self.title,
            labels=self.labels,
            base=self.base,
            head=self.head,
            head_sha=self.head_sha,
            mergeable=self.mergeable,
            mergeable_current=self.mergeable_current,
            ci=self.ci,
            review1_result=self.review1_result,
            review1_head_sha=self.review1_head_sha,
            review2_result=self.review2_result,
            review2_head_sha=self.review2_head_sha,
        )


def _words(results: frozenset[str]) -> str:
    """The results as an SQL list of text constants (fixed words of `derive`, no input)."""
    return ", ".join(f"'{word}'" for word in sorted(results))


_BEHIND = (
    "(NOT s.stopped OR CASE p.ci"
    f" WHEN 'failure' THEN COALESCE(c.conclusion, 'pending') IN ({_words(derive.FAILURE)})"
    f" WHEN 'pending' THEN COALESCE(c.conclusion, 'pending') NOT IN ({_words(derive.SUCCESS)})"
    " ELSE true END)"
)
"""Whether the counted check `c` stands behind the stored CI: any one does, but on a head with the status of a heavy
check that did not pass (`s.stopped`) only one that gives `failure` or `pending` itself."""
_COUNTED = (
    " FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha AND (c.kind = 'check_run'"
    " OR (c.kind = 'status' AND c.name <> ALL(%s) AND c.name <> ALL(x.heavy)))"
)
"""The checks of a pull request's head that count in its stored CI (`derive.counts_as_check`)."""


def _stored(records: bool) -> str:
    """The statement of `stored_pulls` for the counted source `records`: the reviews of a pull request's head are read
    once per pull request (`h`), by the index of `hub.core_review` on repository, number and time. As one `EXISTS` per
    question the planner read the reviews of every repository into a hash instead, up to four times: 63 ms instead of 6
    for 1,000 pull requests beside 100,000 reviews, and more with each review of any repository (ADR-1191). The checks
    are read per head for the same reason (`s`, and the one row that settles `Stored.miscounted`), and so are the heavy
    checks the facts of an open pull request's head name, once by the key of the facts (`x`, `leftovers.KEY`).
    The last column holds the counted checks of a head whose red CI `derive.superseding` judges
    (`Stored.superseded_by`), null for every other one."""
    return (
        "SELECT number, state, updated_at, head_sha, mergeable, mergeable_current, mergeable_pending_since IS NOT NULL,"
        " ci, comments, base, head, counted, author, draft, title, labels, review1_result, review1_head_sha,"
        " review2_result, review2_head_sha, class, merge_ready, h.model_unread, p.review2_count > 0, p.review2_model,"
        " (p.state = 'open' AND h.unflagged), "
        + review_source.stale("h")
        + ", s.own || ARRAY(SELECT l.state FROM hub.core_head_light l WHERE l.repo_id = p.repo_id"
        " AND l.head_sha = p.head_sha AND l.check_run_id IS NOT NULL AND l.state IS NOT NULL"
        " UNION ALL (SELECT DISTINCT ON (d.name) COALESCE(d.conclusion, 'pending') FROM hub.core_run_check d"
        " WHERE d.repo_id = p.repo_id AND d.head_sha = p.head_sha AND d.check_run_id IS NOT NULL"
        " ORDER BY d.name, d.check_run_id DESC)),"
        " CASE WHEN p.state = 'open' AND p.ci <> 'none' AND cardinality(s.own) > 0 THEN (SELECT true"
        + _COUNTED
        + " AND "
        + _BEHIND
        + " LIMIT 1) IS NULL ELSE false END,"
        " (p.node_id IS NULL AND (p.state = 'open' OR p.unidentified_since IS NOT NULL)),"
        " p.written_by = 'delivery',"
        " CASE WHEN p.state = 'open' AND s.stopped AND p.ci IN ('failure', 'pending') THEN (SELECT"
        " jsonb_agg(jsonb_build_array(c.kind, c.workflow, c.name, c.github_id, c.conclusion, c.completed_at))"
        + _COUNTED
        + ") END"
        " FROM hub.core_pull p CROSS JOIN LATERAL (SELECT ARRAY(SELECT e.name FROM hub.core_pull_facts f"
        f" CROSS JOIN LATERAL jsonb_array_elements_text(f.facts -> '{leftovers.KEY}') e (name)"
        " WHERE p.state = 'open' AND f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha)"
        " AS heavy OFFSET 0) x CROSS JOIN LATERAL (SELECT"
        " COALESCE(array_agg(COALESCE(c.conclusion, 'pending')), '{}') AS own,"
        " COALESCE(bool_or(c.name = ANY(x.heavy)"
        f" AND COALESCE(c.conclusion, 'pending') NOT IN ({_words(derive.SUCCESS)})), false) AS stopped"
        " FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha AND c.kind = 'status'"
        " AND (c.name = ANY(%s) OR c.name = ANY(x.heavy))) s"
        " CROSS JOIN LATERAL (SELECT"
        " coalesce(bool_or(v.run = 2 AND v.result <> 'invalid' AND NOT v.model_read), false) AS model_unread,"
        " coalesce(bool_or(v.run = 2 AND v.result = 'defects' AND v.blocks_merge IS NULL), false) AS unflagged, "
        + review_source.held_columns(records)
        + f" {review_source.HEAD_ROWS}) h WHERE p.repo_id = %s"
    )


STORED = {records: _stored(records) for records in (False, True)}


def stored_pulls(connection: Any, repo: Repo, *, records: bool = False, number: int | None = None) -> dict[int, Stored]:
    """The stored pull requests of `repo` (`Stored`), or the one with `number` alone; `records` is the switch
    `records_decide` for the repository, the source whose runs the review columns must rest on
    (`Stored.stale_source`)."""
    own = sorted(derive.HUB_STATUSES)
    statement, values_of = STORED[records], [own, own, own, repo.id]
    if number is not None:
        statement += " AND p.number = %s"
        values_of.append(number)
    rows = connection.execute(statement, values_of).fetchall()
    found: dict[int, Stored] = {}
    for pull, *values, checks in rows:
        values[14] = tuple(values[14])  # labels
        values[-4] = tuple(values[-4])  # own
        stored = Stored(*values)
        if checks is not None:
            judged = frozenset(
                derive.CheckRow(kind, workflow, name, run, result, ended and datetime.fromisoformat(ended))
                for kind, workflow, name, run, result, ended in checks
            )
            stored = replace(stored, superseded_by=derive.superseding(stored.ci, judged), judged=judged)
        found[pull] = stored
    return found


HEAD_RUNS = (
    "SELECT p.head_sha, CASE WHEN c.workflow <> '' THEN c.workflow ELSE COALESCE((SELECT w.workflow_name"
    " FROM hub.core_repo r JOIN hub.gh_check_run g ON g.id = c.github_id AND g.owner = split_part(r.full_name, '/', 1)"
    " AND g.repository_id = r.github_id JOIN hub.gh_workflow_run w ON w.repository_id = g.repository_id"
    " AND w.check_suite_id = g.suite_id AND w.owner = g.owner AND w.workflow_name IS NOT NULL WHERE r.id = p.repo_id"
    " ORDER BY w.id DESC, w.attempt DESC LIMIT 1), '') END, c.name, c.github_id, c.conclusion, c.completed_at"
    " FROM hub.core_pull p"
    " JOIN hub.core_check c ON c.repo_id = p.repo_id AND c.head_sha = p.head_sha AND c.kind = 'check_run'"
    " WHERE p.repo_id = %s AND p.number = %s AND NOT starts_with(c.workflow, %s)"
)


def head_runs(connection: Any, repo: Repo, number: int) -> tuple[str | None, list[derive.CheckRow]]:
    """The stored head of the pull request `number` and its check runs as the hub holds them now, for a read that is
    about to ask GitHub (`reader.Reader._learn`): one statement by the unique keys of both tables, no lock. None and no
    run where the head has none. A run that stands apart (`derive.apart`) is left out: no answer settles it. A delivery
    of a run does not name its workflow: where the row has none, the mirror of the deliveries does by the run's suite
    (`hub.gh_check_run`, `hub.gh_workflow_run`), so a newer run of that workflow settles it beside another one's too."""
    rows = connection.execute(HEAD_RUNS, (repo.id, number, derive.APART)).fetchall()
    return (rows[0][0] if rows else None), [derive.CheckRow("check_run", *row[1:]) for row in rows]


@dataclass(frozen=True)
class Context:
    """What a pull request's computed state reads of its repository, and when its read began."""

    classes: bool = False
    """The switch `finding_classes` of the hub (ADR-2294): on, a v2 review block counts `merge_blockers` in place of
    `blocks_merge` (`a38_reviews.read_comment_once`, `blocks_merge_of`)."""
    records_decide: bool = False
    """The switch `records_decide` for a coordinated repository (the reader sets it only for an entry of
    `core_repos.json`; docs/platform/pull-request-records.md, "The record decides"): the review columns
    come from the review records of the current head (`recorded_runs`), and a parsed review comment writes no row of
    `hub.core_review` and sets nothing; off, the comments decide as before."""
    count_contained: bool = False
    """The switch `task_todos` (`agent_hub.records.contained.on`): a write that makes a release pull request new or
    changes its state, base or head, or that links a merged pull request to a task by its title, queues the count of
    the repository's release pull requests at its end (`write_pull`); off, it runs not one statement more."""
    seen: int | None = None
    """The number of the repository's newest move before the read asked GitHub (`moves.newest`): an answer whose base
    moved after it is no current merge state; None for a writer whose answer no push can have overtaken, and then
    nothing is compared."""
    identity: int | None = None
    """The row's `identity_seq` before the read asked GitHub (`identity_of`): where a delivery or another read raised it
    since, the answer may name the pull request from before and is refused (`write_pull`); None as of `seen`."""


HEAD_REVIEWS = (
    "SELECT v.run, v.head_sha, v.result, v.defects, v.model, v.at FROM hub.pull_record x"
    " JOIN hub.core_review v ON v.record_id = x.id WHERE x.repo_id = %s AND x.number = %s AND x.head_sha = %s"
    " AND " + DECIDING
)
"""The review rows of the review records of a head: at most one per run - the review of the head itself, else the one
carried over to it (`records.lists.DECIDING`), each record's row by the unique index `core_review_record` -, so at most
two rows. A row of a comment has no
record and is never read here: it stays as history and authorizes nothing."""
HEAD_REVIEWS_OF_ROW = (
    "SELECT w.run, w.head_sha, w.result, w.defects, w.model, w.at FROM hub.pull_record x"
    " JOIN hub.core_review w ON w.record_id = x.id WHERE x.repo_id = r.id AND x.number = p.number"
    " AND x.head_sha = %(head)s AND " + DECIDING
)
"""`HEAD_REVIEWS` as the lateral of a statement that names the repository `r`, the pull request `p` and the head
`%(head)s` (`agent_hub.pulls.device_reviews.BY_NUMBER`, `BY_HEAD`): the same rows by the same unique indexes."""
RECORD_COUNTS = (
    "SELECT count(*) FILTER (WHERE v.run = 1), count(*) FILTER (WHERE v.run = 2) FROM hub.core_review v"
    " WHERE v.repo_id = %s AND v.number = %s AND v.record_id IS NOT NULL"
    " AND (SELECT x.kind FROM hub.pull_record x WHERE x.id = v.record_id) = 'review'"
)
"""How many review records of each run the pull request has over all its heads, a review carried over to a later head
counted once (one index range of `core_review_number`, each record by its primary key): the counts of the review
columns, apart from the runs of the head, so no limit drops a run."""


def recorded_runs(
    connection: Any, repo: Repo, base: str, number: int, head_sha: str
) -> tuple[rules.RunState, rules.RunState, str | None]:
    """Review 1 and Review 2 of the pull request from the review records of its current head `head_sha` alone
    (`HEAD_REVIEWS`; a run without a record there has no result), counted as `runs` counts them (a Review 2 only of the
    policy's model), with the counts of all its review records (`RECORD_COUNTS`). A return to an earlier head finds
    that head's records again; a comment counts for nothing."""
    rows = connection.execute(HEAD_REVIEWS, (repo.id, number, head_sha)).fetchall()
    reviewed = [
        (
            rules.ReviewComment(0, int(run), head, result, at),
            a38_reviews.Review(int(run), head, result, None if defects is None else int(defects), model),
        )
        for run, head, result, defects, model, at in rows
    ]
    first, second, model = runs(connection, repo, base, number, reviewed)
    counted = connection.execute(RECORD_COUNTS, (repo.id, number)).fetchone()
    count1, count2 = (0, 0) if counted is None else (int(counted[0]), int(counted[1]))
    return replace(first, count=count1), replace(second, count=count2), model


def runs(
    connection: Any, repo: Repo, base: str, number: int, reviewed: Sequence[tuple[Any, a38_reviews.Review]]
) -> tuple[rules.RunState, rules.RunState, str | None]:
    """Review 1 and Review 2 of the pull request from `(comment, review)` pairs, each with `comment_id` and `at`, and
    the policy's Review 2 model they were counted under: the newest Review 2 counts only when `counted_review` lets it
    (module docstring)."""
    review_comments = [
        rules.ReviewComment(comment.comment_id, review.run, review.head, review.result, comment.at)
        for comment, review in reviewed
    ]
    first, second = rules.reviews(review_comments)
    last_review2 = newest_review2(reviewed)
    # the policy's model the runs were counted under, kept with the row (`Stored.review2_model`, `reader._differs`)
    model = None if last_review2 is None else review2_model(repo.full_name, base)
    if (
        last_review2 is not None
        and not counted_review(last_review2, model)
        and not counted_review(last_review2, model, _fallback(connection, repo, base, number))
    ):
        second = replace(second, result=None, head=None)  # the newest Review 2 names another model: none counts
    return first, second, model


@dataclass(frozen=True)
class Written:
    """What `write_pull` did: whether a value of the row changed, whether the merge state waits for GitHub, which still
    computes it, whether the base of the open pull request moved while GitHub was asked, so that the answer has to be
    asked again, at once and whatever it said (`overtaken`), whether the pull request is new, ended or open again or
    has a new title that names a task (`moved`), and the CI it stored (None when it wrote nothing); and whether a
    delivery, or a read that gave other IDs, wrote the row after the read began, so the read wrote nothing and must be
    read again (`refused`), or a check waits for the next read (`waits`, `_write_checks`); and how many seconds the row
    had no node ID since a delivery left it so, where this write brought one (`unidentified`, by the database's
    clock)."""

    changed: bool
    pending: bool
    overtaken: bool = False
    moved: bool = False
    ci: str | None = None
    refused: bool = False
    waits: bool = False
    unidentified: float | None = None


_PULL_COLUMNS = (
    "title, author, draft, labels, state, base, head, head_sha, merged_by, created_at, updated_at, merged_at,"
    " closed_at, review_decision, mergeable, mergeable_head_sha, mergeable_base_sha, mergeable_current,"
    " mergeable_pending_since, ci, ci_counts, review1_count, review1_result, review1_head_sha, review1_on_head,"
    " review2_count, review2_result, review2_head_sha, review2_on_head, comments, comment_id, comment_author,"
    " comment_at, class, counted, merge_ready, release, read_at, written_by, delivery_seq, review2_model,"
    " changed_files, changed_files_head"
)
_COLUMNS = [name.strip() for name in _PULL_COLUMNS.split(",")]
_TRACKED = ("state", "head_sha", "draft", "mergeable", "ci", "review", "class", "comments")


def _merge_state(pull: Pull, before: dict[str, Any] | None, now: datetime, *, moved: bool = False) -> tuple[Any, ...]:
    """(mergeable, head SHA, base SHA, current, pending since) after GitHub's answer (ADR-1137 section 3). With `moved`
    the base moved while the answer was under way (`Context.seen`): GitHub may have computed it for the tip before, so
    it counts as none, the last one stays and is not current, whatever the row says (ADR-3826, fourth amendment)."""
    if pull.mergeable in ("MERGEABLE", "CONFLICTING") and not moved:
        answer = "clean" if pull.mergeable == "MERGEABLE" else "conflict"
        return answer, pull.head_sha, pull.base_sha, True, None
    if before is None:
        last: tuple[Any, ...] = (None, None, None, None)
    else:
        last = (
            before["mergeable"],
            before["mergeable_head_sha"],
            before["mergeable_base_sha"],
            before["mergeable_pending_since"],
        )
    # an answer without GitHub's merge state never makes the last one current again: the hand-off of a push to the base
    # cleared it (`handoff._push`), while GitHub's recorded base (`baseRefOid`) does not follow the base branch's tip
    # (ADR-1417 addendum of 2026-12-23). Such a push reaches the open pull requests into the base alone, so the last one
    # says nothing either for a pull request that was not open then or stood on another base
    kept = not moved and (
        before is None
        or (
            before["mergeable_current"] is not False
            and before["base"] == pull.base
            and (pull.state != "open" or before["state"] == "open")
        )
    )
    current = kept and last[1] == pull.head_sha and last[2] == pull.base_sha and last[0] is not None
    pending = (last[3] or now) if pull.state == "open" else None
    return last[0], last[1], last[2], current, pending


def _write_reviews(
    connection: Any, repo: Repo, pull: Pull, comments: Sequence[Any], now: datetime, *, classes: bool = False
) -> bool:
    """The A38 review comments of `pull` (`hub.core_review`), each with whether it blocks the merge
    (`blocks_merge_of`, written in the same upsert, so a record that reads as Review 1 or invalid now clears its flag
    with its run and result); True when one is new or changed (the flag alone shows on no read of section 7).
    `classes` is the switch `finding_classes` (ADR-2294): on, the flag is that of the block's `merge_blockers`. Nothing
    compares a comment with a review record."""
    rows = connection.execute(
        "SELECT comment_id, run, head_sha, result, defects, model FROM hub.core_review"
        " WHERE repo_id = %s AND number = %s",
        (repo.id, pull.number),
    ).fetchall()
    stored = {row[0]: tuple(row[1:]) for row in rows}
    changed = False
    for comment, review in comments:
        # the model of a Review 2 (`a38_reviews.model_of`), read (`model_read`): a row written before the column gets
        # it at this read, which the reconciliation orders for it (`Stored.unmodelled`)
        connection.execute(
            "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects,"
            " model, model_read, author, at, read_at, blocks_merge)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s, %s, %s)"
            " ON CONFLICT (repo_id, comment_id) DO UPDATE SET run = EXCLUDED.run, head_sha = EXCLUDED.head_sha,"
            " result = EXCLUDED.result, defects = EXCLUDED.defects, model = EXCLUDED.model, model_read = true,"
            " read_at = EXCLUDED.read_at, blocks_merge = EXCLUDED.blocks_merge",
            (
                new_id(now),
                repo.org_id,
                repo.id,
                pull.number,
                comment.comment_id,
                review.run,
                review.head,
                review.result,
                review.defects,
                review.model,
                comment.author,
                comment.at,
                now,
                blocks_merge_of(comment.body, review, classes=classes),
            ),
        )
        found = (review.run, review.head, review.result, review.defects, review.model)
        changed = changed or stored.get(comment.comment_id) != found
    # a row of a comment GitHub no longer lists was read too: the pull request is read once for the model, never again
    connection.execute(
        "UPDATE hub.core_review SET model_read = true WHERE repo_id = %s AND number = %s AND NOT model_read",
        (repo.id, pull.number),
    )
    return changed


def _review_text(first: str | None, first_on_head: bool, second: str | None, second_on_head: bool) -> str:
    """The value of a `review` change row: each run's newest result, and `@head` while it names the current head."""

    def one(result: str | None, on_head: bool) -> str:
        return f"{result or 'none'}{'@head' if on_head else ''}"

    return f"1:{one(first, first_on_head)} 2:{one(second, second_on_head)}"


review_text = _review_text
"""`_review_text` for the writer of the review columns from the review records (`agent_hub.pulls.records`)."""


def _value(value: Any) -> str | None:
    """`derive.change_value` (the webhook hand-off writes the same texts into the same table), cut to
    `MAX_VALUE_BYTES` of UTF-8."""
    text = derive.change_value(value)
    return None if text is None else text.encode()[:MAX_VALUE_BYTES].decode(errors="ignore")


def _changes(before: dict[str, Any] | None, after: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """The change rows of a write: (kind, old value, new value)."""
    if before is None:
        return [("opened" if after["state"] == "open" else after["state"], None, after["state"])]
    found: list[tuple[str, Any, Any]] = []
    for field in _TRACKED:
        old, new = before[field], after[field]
        if old == new:
            continue
        if field == "state":
            kind = "reopened" if new == "open" else new
        elif field == "head_sha":
            kind = "head"
        elif field == "comments":
            kind = "comment"
        else:
            kind = field
        found.append((kind, old, new))
    return found


READS = ("read", "reconcile")
"""The writers of a row of `hub.core_pull` that asked GitHub: `read_at` of such a row is when that read began."""


def read_at(connection: Any, repo_id: UUID, number: int) -> datetime | None:
    """When the read of GitHub began whose answer the pull request's row holds; None for a row a delivery wrote since
    and without one. By the key of the row."""
    row = connection.execute(
        "SELECT read_at FROM hub.core_pull WHERE repo_id = %s AND number = %s AND written_by = ANY(%s)",
        (repo_id, number, list(READS)),
    ).fetchone()
    return None if row is None else row[0]


def identity_of(connection: Any, repo_id: UUID, number: int) -> int:
    """The number of the row's newest write that may have changed whose IDs it holds (`hub.core_pull.identity_seq`,
    ADR-1153), which a read notes before it asks GitHub (`Context.identity`); 0 without a row. By the key of the row."""
    row = connection.execute(
        "SELECT identity_seq FROM hub.core_pull WHERE repo_id = %s AND number = %s", (repo_id, number)
    ).fetchone()
    return 0 if row is None else int(row[0])


_REACHED = (
    "SELECT number FROM hub.core_pull WHERE repo_id = %(repo)s AND number = ANY(ARRAY(SELECT %(number)s::integer"
    " UNION SELECT p.number FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.head_sha = %(head)s))"
    " ORDER BY number FOR NO KEY UPDATE"
)
"""Lock every pull request a write of the pull request `number` at `head` reaches, in the order of their numbers: its
own row and those of the same head, which the trigger of a changed check locks (index `core_pull_head_sha`). Under the
lock of the commit no other pull request gets that head meanwhile (`handoff.write_pull` takes it too)."""


_MARKS = ("node_id", "github_id", "identity_seq", "unidentified_since", "unidentified")


def _before(connection: Any, repo: Repo, number: int) -> dict[str, Any] | None:
    # the mode of the update, as `_REACHED` took it: a stronger one could wait while this writer holds other rows
    row = connection.execute(
        "SELECT node_id, github_id, identity_seq, unidentified_since,"
        " extract(epoch FROM clock_timestamp() - unidentified_since)::float8,"
        f" {_PULL_COLUMNS} FROM hub.core_pull WHERE repo_id = %s AND number = %s FOR NO KEY UPDATE",
        (repo.id, number),
    ).fetchone()
    if row is None:
        return None
    found = dict(zip((*_MARKS, *_COLUMNS), row, strict=True))
    found["review"] = _review_text(
        found["review1_result"], found["review1_on_head"], found["review2_result"], found["review2_on_head"]
    )
    return found


def _identified(before: dict[str, Any] | None, pull: Pull) -> bool:
    """Whether the read gives the row an ID of GitHub it did not hold, or another one. Alone it is a change as well: it
    may begin or end an admin's release (ADR-1153), so the reader asks for the stored level (`automerge.asked`), and
    it raises `identity_seq`, so a read that began before it writes nothing (`write_pull`)."""
    if before is None:
        return True
    learned = pull.github_id is not None and before["github_id"] != pull.github_id
    return bool(before["node_id"] != pull.node_id or learned)


def review2_model(repo: str | None, base: str) -> str | None:
    """The model Review 2 of a pull request of `repo` into `base` must name (the approval policy's decision, ADR-1882,
    as `agent_hub.coordinator.texts.review2_model` reads it); None for an unnamed repository, a base the policy names
    no model for, or a policy that does not load."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    if repo is None:
        return None
    try:
        return policy.load().review2_model(repo, base)
    except ValueError:
        return None


def counted_review(review: a38_reviews.Review, model: str | None, fallback: str | None = None) -> bool:
    """Whether the newest Review 2 of a pull request counts for its run (`review2_result`, and so `merge_ready` and the
    class `merge_ready`): always while the policy names no `model` for the base; else only an invalid one or one of
    that model (ADR-1153 decision 3, as the guard and auto-merge choose it and the coordinator counts it,
    `coordinator.store.reviews_of`) - or of `fallback`, the base's model, for a pull request whose task fell back
    (ADR-1882 amendment of 2026-12-23, `fallback_model`). An older Review 2 never stands in for it. Review 1 of #1947
    on e1d3b14: a clean Review 2 of another model made the head merge-ready in the overview, although the guard and
    auto-merge refuse it (`review_rule=review2_model`)."""
    if model is None or review.result == "invalid" or review.model == model:
        return True
    return fallback is not None and review.model == fallback


def fallback_model(connection: Any, repo: Repo, pull: Pull) -> str | None:
    """The model a Review 2 of the pull request may name instead of the decided one: the base's `review2_model` while
    the preferred one is decided and one of the pull request's tasks fell back (ADR-1882 amendment of 2026-12-23,
    `agent_hub.agents.review2_fallback.for_pull`); None otherwise. Read only for a Review 2 the decided model does not
    count, so a pull request without one runs no statement for it."""
    return _fallback(connection, repo, pull.base, pull.number)


def _fallback(connection: Any, repo: Repo, base: str, number: int) -> str | None:
    """`fallback_model` of the pull request `number` into `base`."""
    return fallback_of(connection, repo.id, repo.full_name, base, number)


def fallback_of(connection: Any, repo_id: UUID, full_name: str | None, base: str, number: int) -> str | None:
    """`fallback_model` of the pull request `number` of the repository `repo_id` named `full_name` into `base`, for a
    reader that holds no `Repo` (`agent_hub.pulls.device_reviews`); one statement, only when the policy names a
    fallback for the base."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        fallback = policy.load().review2_fallback(full_name, base) if full_name else None
    except ValueError:
        return None
    if fallback is None or not review2_fallback.for_pull(connection, repo_id, number):
        return None
    return fallback


def newest_review2(reviewed: Sequence[tuple[Any, a38_reviews.Review]]) -> a38_reviews.Review | None:
    """The newest Review 2 comment of `(comment, review)` pairs, as `rules.reviews` takes the newest (`at`, then ID)."""
    found = [(comment, review) for comment, review in reviewed if review.run == 2]
    if not found:
        return None
    return max(found, key=lambda pair: (pair[0].at, pair[0].comment_id))[1]


def changed_files_of(pull: Pull, before: dict[str, Any] | None) -> dict[str, Any]:
    """`changed_files` and `changed_files_head` of the row after a read (ADR-1417 addendum of 2026-12-22): GitHub's
    count with the head of the same answer, only from an answer in which GitHub had computed the merge state of that
    head (`MERGEABLE` or `CONFLICTING`). GitHub computes the diff of a new head asynchronously and may answer its count
    as 0 until then, so a count of an answer with `UNKNOWN` keeps the row's earlier values: the coordinator reads the
    new head as not counted yet (`coordinator.machine.Facts.change_read`), and the reader reads the pull request again
    while GitHub answers `UNKNOWN` (`reader._retry_mergeable`). The webhook hand-off moves `head_sha` without the
    count, so the count stands only for `changed_files_head`."""
    if pull.changed_files is not None and pull.mergeable in ("MERGEABLE", "CONFLICTING"):
        return {"changed_files": pull.changed_files, "changed_files_head": pull.head_sha}
    if before is None:
        return {"changed_files": None, "changed_files_head": None}
    return {"changed_files": before["changed_files"], "changed_files_head": before["changed_files_head"]}


def _default_branch(connection: Any, repo: Repo) -> str | None:
    """The default branch the repository's row has now, by its primary key, also none where the row names none; the one
    `repo` was read with only where the row is missing (follow-up of #4731, hint of Review 1: `repo` is of the pass's
    start, before a newer read stored another branch or none)."""
    row = connection.execute("SELECT default_branch FROM hub.core_repo WHERE id = %s", (repo.id,)).fetchone()
    if row is None:
        return repo.default_branch
    return None if row[0] is None else str(row[0])


def write_pull(
    connection: Any,
    repo: Repo,
    pull: Pull,
    context: Context,
    *,
    cause: str,
    now: datetime,
    effects: Effects | None = None,
) -> Written:
    """One pull request in full (module docstring); `cause` is `read` or `reconcile`. A new pull request or a changed
    title writes the title's task link in the same transaction (`tasks.link_title`); the repository's claim lock is
    taken before the row's (`tasks.lock_claims`), and before it the lock of the head's checks (`lock_head`) and then
    that of the repository's heads (`agent_hub.pulls.locks`), under which no push moves a base: the merge state of an
    answer the base moved under is not written (`Context.seen`). The rows come last, all it reaches at once
    (`_REACHED`). Routes of the Agent API take the claim lock, so nobody waits for either of the two while holding it.
    `now` is when the read began: a read that began before the one the row holds writes nothing, since the reader beside
    this one asked GitHub later (`reader.Reader.beside`, ADR-4716);
    nor does one that began before a `pull_request` delivery wrote the row, or a read gave it other IDs:
    after a repository was replaced under its name such a read can name the old pull request of the number, whose
    author, creation time and IDs would count for the new one (follow-up of #4777, to-do 210; ADR-1153). The row's
    `identity_seq` says so under its lock, never a time (`Context.identity`; the orders stand in ADR-1153, "Only the
    pull request it was given to"). The delivery's payload lacks fields only a read gives, so that read is `refused` and
    read again. A push of the base leaves the number, so it refuses no read. The class counts with the default branch
    the repository's row has now, not the one of the pass's start (`repo`). A pull request of a measuring run that is
    new or changed its state or base stores the rows that need a person anew (`agent_hub.measuring.renewal.moved`);
    `effects` takes the frame that tells it, sent after the commit."""
    lock_head(connection, repo.id, pull.head_sha)
    locks.lock_heads(connection, repo.id)
    tasks.lock_claims(connection, repo.id, org_id=repo.org_id, title=pull.title)
    connection.execute(_REACHED, {"repo": repo.id, "number": pull.number, "head": pull.head_sha})
    before = _before(connection, repo, pull.number)
    identity = 0 if before is None else before["identity_seq"]
    if context.identity is not None and context.identity != identity:
        return Written(False, False, refused=True)
    # the times order two reads alone: both began beside the same IDs
    if before is not None and before["written_by"] in READS and before["read_at"] > now:
        return Written(False, False)
    identified = _identified(before, pull)
    began = context.seen
    moved = began is not None and bool(moves.since(connection, repo.id, (pull.base,), began))
    mergeable, merge_head, merge_base, current, pending = _merge_state(pull, before, now, moved=moved)
    reviewed: Sequence[tuple[Any, a38_reviews.Review]] = ()
    if context.records_decide:
        # the record decides: the runs come from the review records of the head, and no comment is parsed into them
        first, second, model = recorded_runs(connection, repo, pull.base, pull.number, pull.head_sha)
    else:
        found = [
            (comment, a38_reviews.read_comment_once(comment.body, classes=context.classes)) for comment in pull.comments
        ]
        reviewed = [(comment, review) for comment, review in found if review is not None]
        first, second, model = runs(connection, repo, pull.base, pull.number, reviewed)
    checks, ci, counts, waits = _write_checks(connection, repo, pull.head_sha, pull.checks, now=now, number=pull.number)
    facts = derive.Facts(
        state=pull.state,
        draft=pull.draft,
        title=pull.title,
        labels=pull.labels,
        base=pull.base,
        head=pull.head,
        head_sha=pull.head_sha,
        mergeable=mergeable,
        mergeable_current=current,
        ci=ci,
        review1_result=first.result,
        review1_head_sha=first.head,
        review2_result=second.result,
        review2_head_sha=second.head,
    )
    derived = derive.derive(facts, derive.counting_base(repo.branches, _default_branch(connection, repo)))
    newest = max(pull.comments, key=lambda comment: (comment.at, comment.comment_id), default=None)
    values: dict[str, Any] = {
        "title": pull.title,
        "author": pull.author,
        "draft": pull.draft,
        "labels": list(pull.labels),
        "state": pull.state,
        "base": pull.base,
        "head": pull.head,
        "head_sha": pull.head_sha,
        "merged_by": pull.merged_by,
        "created_at": pull.created_at,
        "updated_at": pull.updated_at,
        "merged_at": pull.merged_at,
        "closed_at": pull.closed_at,
        "review_decision": pull.review_decision,
        "mergeable": mergeable,
        "mergeable_head_sha": merge_head,
        "mergeable_base_sha": merge_base,
        "mergeable_current": current,
        "mergeable_pending_since": pending,
        "ci": ci,
        "ci_counts": counts,
        "review1_count": first.count,
        "review1_result": first.result,
        "review1_head_sha": first.head,
        "review2_count": second.count,
        "review2_result": second.result,
        "review2_head_sha": second.head,
        "comments": pull.comment_count,
        "comment_id": None if newest is None else newest.comment_id,
        "comment_author": None if newest is None else newest.author,
        "comment_at": None if newest is None else newest.at,
        "review2_model": model,
        # GitHub's count of the files of the diff against the merge base, with the head of the same answer
        # (`changed_files_of`; migration `20261222223012_core_pull_changed_files`)
        **changed_files_of(pull, before),
        **derived.columns(),
        "read_at": now,
        "written_by": cause,
        "delivery_seq": None,
    }
    connection.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, node_id, github_id, identity_seq, unidentified_since,"
        f" {_PULL_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
        + ", ".join(["%s"] * len(_COLUMNS))
        # GitHub's IDs of exactly this answer (WP-29b, ADR-1153): one from before may be another pull request's, whose
        # repository was replaced under the same name; only beside the same node ID the database ID stays
        + ") ON CONFLICT (repo_id, number) DO UPDATE SET node_id = EXCLUDED.node_id, github_id ="
        " CASE WHEN EXCLUDED.node_id = hub.core_pull.node_id"
        " THEN COALESCE(EXCLUDED.github_id, hub.core_pull.github_id) ELSE EXCLUDED.github_id END,"
        " identity_seq = EXCLUDED.identity_seq, unidentified_since = EXCLUDED.unidentified_since, "
        + ", ".join(f"{name} = EXCLUDED.{name}" for name in _COLUMNS),
        (
            new_id(now),
            repo.org_id,
            repo.id,
            pull.number,
            pull.node_id,
            pull.github_id,
            identity + identified,
            None if before is None or pull.node_id is not None else before["unidentified_since"],
            *(Jsonb(values[name]) if name == "ci_counts" else values[name] for name in _COLUMNS),
        ),
    )
    linked = None
    if before is None or before["title"] != pull.title:
        linked = tasks.link_title(
            connection, org_id=repo.org_id, pull=(repo.id, pull.number), title=pull.title, now=now
        )
    values["review"] = _review_text(first.result, derived.review1_on_head, second.result, derived.review2_on_head)
    changes = _changes(before, values)
    for kind, old, new in changes:
        connection.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (new_id(now), repo.org_id, repo.id, pull.number, now, kind, _value(old), _value(new), cause),
        )
    reviews = False
    if not context.records_decide:
        reviews = _write_reviews(connection, repo, pull, reviewed, now, classes=context.classes)
        mark_unlisted(connection, repo, pull.number, [comment.comment_id for comment, _review in reviewed])
    if context.count_contained and contained.moves_count(before, values, linked=linked is not None):
        contained.queue_repo(connection, repo.id, now)  # after the pull request's row and its links
    if before is None or (before["state"], before["base"]) != (pull.state, pull.base):
        from agent_hub.measuring import renewal  # noqa: PLC0415 - the measuring runs import the pulls area

        announced = Effects() if effects is None else effects
        # last: it holds the row of the setting
        renewal.moved(connection, repo.org_id, repo.id, pull.number, now, effects=announced)
    answered = before is None or any(before[name] != values[name] for name in _COLUMNS if name not in _BUMPS)
    another_state = before is None or before["state"] != pull.state
    # a title that names a task may tie a link of it to the pull request (`held.TIE`)
    moved_links = another_state or linked is not None
    return Written(
        answered or identified or checks or reviews,
        mergeable_unanswered(pull),
        overtaken=moved and pull.state == "open",
        moved=moved_links,
        ci=ci,
        waits=waits,
        unidentified=None if before is None or pull.node_id is None else before["unidentified"],
    )


_BUMPS = frozenset({"read_at", "written_by", "delivery_seq"})


def mergeable_unanswered(pull: Pull) -> bool:
    """GitHub still computes the merge state of an open pull request."""
    return pull.state == "open" and pull.mergeable not in ("MERGEABLE", "CONFLICTING")


def blocks_merge_of(body: str | None, review: a38_reviews.Review, *, classes: bool = False) -> bool | None:
    """Whether a valid Review 2 record blocks the merge, as the guard reads its signal (the gate's own
    `guard_copy._second_run_merge_signal`: true drafts, false clears); None for Review 1, an invalid record and a
    record that gives no signal. The merge gate checks the model of a clearing record before its defects, so a record
    with defects that does not block, of another model, is refused for its model (ADR-1882 decision 8 as amended on
    2026-12-21, `agent_hub.openpulls.store.review2_due`). With the switch `finding_classes` on (`classes`) the signal
    of a v2 block is its count `merge_blockers` > 0 (ADR-2294), kept in the same boolean column."""
    from agent_hub.automerge.rules.guard_copy import _second_run_merge_signal  # noqa: PLC0415 - the gate's own reading

    if review.run != 2 or review.result == "invalid":
        return None
    try:
        payload = a38_reviews.parse_review_block(body or "")
    except a38_reviews.ReviewError:
        return None
    return _second_run_merge_signal(payload, classes=classes)


def mark_unlisted(connection: Any, repo: Repo, number: int, listed: Sequence[int]) -> None:
    """After a write of the pull request, mark every valid Review 2 row with defects and no flag whose comment GitHub
    no longer lists (`listed`: the review comments it listed) as blocking: no gate counts a comment it does not list,
    and the reconciliation's read for a missing flag (`Stored.unflagged`) then ends, so each pull request is read at
    most once for it. A blocking record orders no new Review 2 (`agent_hub.openpulls.store.review2_due`). One
    statement by the index on repository and number; it writes only such rows."""
    connection.execute(
        "UPDATE hub.core_review SET blocks_merge = true WHERE repo_id = %s AND number = %s AND run = 2"
        " AND result = 'defects' AND blocks_merge IS NULL AND NOT (comment_id = ANY(%s))",
        (repo.id, number, list(listed)),
    )
