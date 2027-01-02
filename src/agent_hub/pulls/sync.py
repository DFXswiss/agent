"""The repository sync (ADR-1137 section 1): `core_repos.json` and the aliases into `hub.core_repo` and its branches.

`sync_repos` runs at start and every 10 minutes (`agent_hub.pulls.jobs`) and writes, in one transaction under an
advisory lock (two hub processes never write the list at once), for the organization of `AGENT_HUB_CORE_REPOS_ORG`.

A row stands for one pair of alias and repository: a named entry is `(None, owner/name)` with the name in lower case,
an alias entry `(alias, owner/name)` with the repository of `AGENT_HUB_CORE_REPO_ALIASES`, or `(alias, None)` while the
alias has no mapping (`read_error` `alias_unmapped`: kept, never skipped). A pass:

1. computes the pair of every entry first. An alias mapped to a repository the file names itself, or to one an earlier
   alias already takes, counts as unmapped and is logged: one repository has one listed row (`agent_hub.config`
   refuses both at the start, so this only guards the sync's own input);
2. unlists every listed row whose pair is no pair of the file any more (`unlisted_at`; E-66: nothing is deleted),
   with its listed branches, in the same transaction - before it lists anything, so no new or returning row meets a
   listed row with its name or alias (the unique indexes `core_repo_listed_name` and `core_repo_listed_alias`);
   Before that, a listed row whose repository GitHub renamed takes the name the file gives it now, by GitHub's ID
   (`renames.from_list`), and an entry the file still names by a former name means the renamed repository
   (`agent_hub.repo_names`): a rename changes no row's listing and keeps its pull requests, checks and rules;
3. lists every pair: a listed row with the pair stays; else the newest unlisted row with the pair is listed again
   (`listed_at` new, `unlisted_at` cleared), so its pull requests stay with it; else a new row is inserted. An alias
   mapped to another repository, mapped for the first time or no longer mapped is therefore a new pair: the old row is
   unlisted with what it read, and the new pair takes its own row.
4. lists the branches of each entry the same way in `hub.core_branch`: new ones `listed_at`, removed ones
   `unlisted_at`, returning ones listed again. Once the pass committed, the job `pulls.red_branches` is told of the
   repositories with such a branch (`agent_hub.pulls.redbranch.told`): it ends the red phase of an unlisted one. The
   organization's browsers get the frame `pulls` with the commit itself (`agent_hub.pulls.frames.tell_org`), also where
   no branch was red: no later pass finds the change again.

An entry with `when: reached` (ADR-2869) takes part in a pass only while the App reaches its repository: while
`hub.installation_reach` of the organization names it, GitHub's last answer that the job `pulls.linked` keeps. A
failed ask keeps that answer, so it unlists nothing; an answer without the repository unlists it. Until the App
reaches it, no rule of a core repository holds for its pull requests, and the overview setting may name it like any
other repository.

Without `AGENT_HUB_CORE_REPOS_ORG` nothing is written. No GitHub call: the reader (ADR-1137 sections 2 and 3) fills
the GitHub facts of these rows.

The overview setting of that organization (`hub.core_pull_overview`, ADR-1516 section 2) adds the repositories it names
that no entry of the file takes (a named entry or a mapped alias, compared in lower case): each is one more pair
`(None, owner/name)` without branches, listed with `coordinated` false, so the reader reads it and no coordination of
A38 takes it. Every pair of the file is `coordinated`; a repository that moves between the file and the setting keeps
its row and only changes `coordinated`. A repository the setting no longer names is unlisted like one the file drops.
The setting of any other organization lists nothing: the reader reads with the App of the core organization only.
The job `pulls.sync_overview` (`sync_overview`, every second) writes the list once it lags the setting, so an admin's
change of the setting reaches the reader within a second without waiting for the next pass of `sync_repos`, and the
save itself writes no list and waits for no lock of it (ADR-1191 V51).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub import repo_names
from agent_hub.automerge import asked
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.pulls import core_repos, derive, frames, leftovers, overview
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.pulls")
LOCK_KEY = 1137_0001
"""The advisory lock of the sync (`pg_advisory_xact_lock`): one writer of the list at a time."""
ALIAS_UNMAPPED = "alias_unmapped"

Pair = tuple[str | None, str | None]
"""(alias, full_name) of a row."""


@dataclass(frozen=True)
class SyncResult:
    """What one pass changed: the keys of the entries (`CoreRepo.key`) and of the unlisted rows, and of the kept rows
    whose `coordinated` turned."""

    listed: tuple[str, ...] = ()
    relisted: tuple[str, ...] = ()
    unlisted: tuple[str, ...] = ()
    unmapped: tuple[str, ...] = ()
    turned: tuple[str, ...] = ()
    moved: tuple[UUID, ...] = field(default=(), compare=False)
    """The rows of the repositories of which a branch was listed or unlisted, for `redbranch.told.announce`."""
    changed: bool = field(default=False, compare=False)
    """Whether the pass changed the list at all, also only whether a repository is coordinated or one of its
    branches."""
    renamed: bool = field(default=False, compare=False)
    """Whether a listed repository took the name GitHub gives it now (`renames.from_list`)."""


def new_id(now: datetime) -> str:
    """A UUIDv7 of the hub clock's time."""
    return uuid7(int(now.timestamp() * 1000))


def lock_head(connection: Any, repo_id: UUID, head_sha: str) -> None:
    """Take the transaction-level advisory lock of the checks of a commit, before any row of its pull requests,
    branches or checks. A delivery writes a check and then the pull requests of its head (`handoff.write_check`); the
    reader locks the pull request and then writes the checks (`store.write_pull`, `store.write_branch`). Without this
    lock each could wait for a row the other one holds. The build of the merge facts takes it for the checks of GitHub's
    merge commit (`agent_hub.automerge.hubfacts`)."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock("
        "pg_catalog.hashtextextended('core_check_head:' || %s::uuid || ':' || %s::text, 0))",
        (repo_id, head_sha),
    )


def head_rows(connection: Any, repo_id: UUID, head_sha: str) -> list[derive.CheckRow]:
    """The rows of `hub.core_check` the CI rollup of a head reads."""
    found = connection.execute(
        "SELECT kind, workflow, name, github_id, conclusion FROM hub.core_check"
        " WHERE repo_id = %s AND head_sha = %s AND kind = ANY(%s)",
        (repo_id, head_sha, list(derive.ROLLUP_KINDS)),
    ).fetchall()
    return [derive.CheckRow(*row) for row in found]


def rollup(
    rows: Sequence[derive.CheckRow], heavy: frozenset[str] = frozenset(), answer: Sequence[derive.CheckRow] = ()
) -> tuple[str, dict[str, int]]:
    """The CI rollup of `rows` and the checks of GitHub's `answer`, only the newest run of a name counted
    (`derive.counted_results`), the hub's own statuses and those of the contexts `heavy` left out
    (`derive.counts_as_check`)."""
    counted, named = (
        [row for row in found if derive.counts_as_check(row.kind, row.name, heavy)] for found in (rows, answer)
    )
    return derive.rollup(derive.counted_results(counted, named))


def pull_ci(
    connection: Any, repo_id: UUID, head_sha: str, rows: Sequence[derive.CheckRow]
) -> tuple[str, dict[str, int]]:
    """The CI of the pull requests of a head from its `rows`: what a heavy check left there does not count
    (`leftovers.of_head`)."""
    asked = leftovers.possible((row.kind, row.name) for row in rows)
    return rollup(rows, leftovers.of_head(connection, repo_id, head_sha) if asked else frozenset())


def head_ci(connection: Any, repo_id: UUID, head_sha: str) -> tuple[str, dict[str, int]]:
    """The CI of the pull requests of a head from its rows of `hub.core_check` (`pull_ci`)."""
    return pull_ci(connection, repo_id, head_sha, head_rows(connection, repo_id, head_sha))


def branch_ci(connection: Any, repo_id: UUID, head_sha: str) -> tuple[str, dict[str, int]]:
    """The CI of a listed branch at `head_sha`: a branch has no base that names a heavy check, so every status counts,
    also at a commit that is the head of a pull request, as the reader's reconciliation counts it
    (`agent_hub.pulls.store.write_branch`)."""
    return rollup(head_rows(connection, repo_id, head_sha))


ENDS_APART = (
    "SELECT k.id, k.github_id, g.app_id, g.app_slug, g.name, g.conclusion, g.as_of, k.status = 'completed',"
    " k.read_at > %(now)s, g.suite_id,"
    " COALESCE((SELECT s.workflow FROM hub.core_check s WHERE s.repo_id = k.repo_id AND s.head_sha = k.head_sha"
    " AND s.kind = 'check_suite' AND s.github_id = g.suite_id ORDER BY s.id LIMIT 1), ''), g.written_at"
    " FROM hub.core_check k JOIN hub.core_repo r ON r.id = k.repo_id JOIN hub.gh_check_run g"
    " ON g.repository_id = r.github_id AND g.owner = split_part(r.full_name, '/', 1) WHERE r.id = %(repo)s"
    " AND k.head_sha = %(sha)s AND k.kind = 'check_run' AND starts_with(k.workflow, %(apart)s)"
    " AND (k.status <> 'completed' OR (%(reader)s AND k.conclusion = ANY(%(passed)s)))"
    " AND g.head_sha = k.head_sha AND g.id = k.github_id AND g.status = 'completed'"
    " AND k.github_id <> ALL(%(besides)s::bigint[]) AND (k.updated_at <= g.as_of OR"
    " ((k.updated_at IS NULL OR k.updated_at = k.started_at) AND g.written_at > k.read_at))"
)
"""The unfinished rows of a commit's runs that stand apart and that the mirror holds as ended, but those of the runs
`besides`, each with what its end says, whether the row had ended, whether it was written after `now`, the suite of the
run, the workflow of that suite's row, else '', and when the mirror got the end. For the `reader` also those that ended
as passed, which may still wait for their place (`end_apart`). An end from before GitHub opened the run again ends
nothing: the row's time then lies after it (`Ended`). Where the row has no time but the start's, an end that came after
the row was written counts, whatever its time."""
END_APART = (
    "UPDATE hub.core_check k SET status = 'completed', conclusion = g.conclusion, completed_at = g.at,"
    " updated_at = GREATEST(k.updated_at, g.at), read_at = GREATEST(k.read_at, %(now)s, g.came), name = g.name,"
    " counted_at = CASE WHEN k.name = g.name THEN k.counted_at END,"
    " known_at = CASE WHEN k.name = g.name THEN k.known_at END,"
    " paired_at = CASE WHEN k.name = g.name THEN k.paired_at END"
    " FROM unnest(%(rows)s::uuid[], %(names)s::text[], %(conclusions)s::text[], %(ends)s::timestamptz[],"
    " %(came)s::timestamptz[]) g(row, name, conclusion, at, came) WHERE k.id = g.row"
)
"""Write the end of each of the `rows` as `ENDS_APART` read it: the proof was judged on that one, and the mirror's own
writer, which takes no lock of the head, may have stored a later one since. The row of a run that did not
pass dates from when the mirror got the end (`came`), so a read that asked GitHub before that still counts it; that of a
pass does not, since it would supersede an older failure GitHub names. A row takes the name the end gives the run, and
under another name than before it loses its marks (`agent_hub.pulls.store._marks`), which say nothing of its place
there; no other row can have that key after `SPARE`, since the workflow is the run's."""
SPARE = (
    "DELETE FROM hub.core_check k WHERE k.repo_id = %(repo)s AND k.head_sha = %(sha)s AND k.kind = 'check_run'"
    " AND starts_with(k.workflow, %(apart)s) AND k.github_id <> ALL(%(besides)s::bigint[]) AND EXISTS (SELECT 1"
    " FROM hub.core_check o WHERE o.repo_id = k.repo_id AND o.head_sha = k.head_sha AND o.kind = k.kind"
    " AND o.workflow = k.workflow AND (o.status <> 'completed', COALESCE(o.updated_at, '-infinity'), o.id)"
    " > (k.status <> 'completed', COALESCE(k.updated_at, '-infinity'), k.id)) RETURNING k.github_id"
)
"""Leave one row of each run that stands apart, where an earlier version of the hub left it a second one under an old
name: an unfinished one, which its end in the mirror then ends, else the newest."""
TICK = timedelta(microseconds=1)
"""How far the time of a run GitHub opened again lies after its last end: every later end is newer, that one is not."""
ENDED = (
    "SELECT g.id, g.app_id, g.app_slug, g.name, g.as_of, g.written_at FROM hub.core_repo r"
    " JOIN hub.gh_check_run g ON g.repository_id = r.github_id AND g.owner = split_part(r.full_name, '/', 1)"
    " WHERE r.id = %(repo)s AND g.head_sha = %(sha)s AND g.id = ANY(%(runs)s::bigint[]) AND g.status = 'completed'"
)
"""The runs of a commit the mirror holds as ended, by the index `gh_check_run_head`."""
DISPLAYS = (
    "SELECT d.check_run_id FROM hub.core_run_check d WHERE d.repo_id = %(repo)s AND d.head_sha = %(sha)s"
    " AND d.check_run_id = ANY(%(runs)s::bigint[]) UNION ALL SELECT l.check_run_id FROM hub.core_head_light l"
    " WHERE l.repo_id = %(repo)s AND l.head_sha = %(sha)s AND l.check_run_id = ANY(%(runs)s::bigint[])"
)
"""The runs of a commit the hub posted itself as displays."""


class Ended(NamedTuple):
    """What the mirror says of a run that GitHub's answer names unfinished: `again`, the time just after its end where
    that end came before GitHub was asked, so GitHub has opened the run again; and whether it is a display."""

    again: datetime | None
    shown: bool


def ended_runs(connection: Any, repo_id: UUID, head_sha: str, runs: Collection[int], now: datetime) -> dict[int, Ended]:
    """`Ended` of each of the `runs` GitHub's answer names unfinished, asked for at `now`, that the mirror holds as
    ended."""
    if not runs:
        return {}
    found = connection.execute(ENDED, {"repo": repo_id, "sha": head_sha, "runs": list(runs)}).fetchall()
    return {
        run: Ended(at + TICK if at is not None and written <= now else None, display.shown(app_id, slug, name))
        for run, app_id, slug, name, at, written in found
    }


def own_displays(connection: Any, repo_id: UUID, head_sha: str, runs: Collection[int]) -> set[int]:
    """Which of the `runs` of a commit the hub posted itself as displays."""
    if not runs:
        return set()
    found = connection.execute(DISPLAYS, {"repo": repo_id, "sha": head_sha, "runs": list(runs)}).fetchall()
    return {run for (run,) in found}


PROVE = (
    "INSERT INTO hub.core_check AS c (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
    " github_id, started_at, completed_at, updated_at, read_at, counted_at, known_at, paired_at)"
    " SELECT %(id)s, k.org_id, k.repo_id, k.head_sha, k.kind, %(workflow)s, k.name, k.status, k.conclusion,"
    " k.github_id, k.started_at, k.completed_at, k.updated_at, k.read_at, k.counted_at, k.known_at, k.paired_at"
    " FROM hub.core_check k WHERE k.id = %(row)s"
    " ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE SET status = EXCLUDED.status,"
    " conclusion = EXCLUDED.conclusion, github_id = EXCLUDED.github_id, started_at = EXCLUDED.started_at,"
    " completed_at = EXCLUDED.completed_at, updated_at = EXCLUDED.updated_at, read_at = EXCLUDED.read_at,"
    " counted_at = GREATEST(EXCLUDED.counted_at, CASE WHEN c.github_id = EXCLUDED.github_id THEN c.counted_at END),"
    " known_at = LEAST(EXCLUDED.known_at, CASE WHEN c.github_id = EXCLUDED.github_id THEN c.known_at END),"
    " paired_at = GREATEST(EXCLUDED.paired_at, CASE WHEN c.github_id = EXCLUDED.github_id THEN c.paired_at END)"
    " WHERE c.github_id IS NULL OR c.github_id <= EXCLUDED.github_id"
)
"""Copy the row of a run that stands apart to where a proven run stands: the workflow of its suite's row, else '', and
not over a newer run of the name (as `agent_hub.pulls.handoff.write_check` stores one). It keeps the marks of the reads
that named it beside another run of its name (`agent_hub.pulls.store._paired`)."""


def end_apart(
    connection: Any,
    repo_id: UUID,
    head_sha: str,
    now: datetime,
    *,
    besides: Collection[int],
    answered: Collection[int] | None = None,
    suites: Mapping[int, str] | None = None,
) -> dict[int, bool | None]:
    """End what stands apart on a commit (`derive.apart`) and has ended by the mirror of the deliveries
    (`hub.gh_check_run`), under `lock_head` and before GitHub's answer is written; the runs it changed, each with
    whether its end proved it a check, None for one that waits for its place (below). A second row of a run goes first
    (`SPARE`). GitHub's lists may leave such a run out, and its start may be handed over after its end, so no answer and
    no delivery would end it. The runs `besides` stay: the answer decides over them, and GitHub may open an ended run
    again, which then ends by a later end alone (`ENDS_APART`). The end decides what the run is and what it is called:
    one that proves its App moves to the row of a proven run (`PROVE`), and a display of the hub (`display.shown`) is no
    check and loses its row.

    With the runs `answered` that GitHub's answer names and the workflows of its `suites` (the reader), a check that
    passed ends but stays apart where the answer leaves it out, its start was written after `now` and its workflow is
    not known: nothing says whether it is the newer run of a check that GitHub names as failed, so it counts beside
    every other. The first read that asked after that start gives it its place, and the caller queues one; one that
    asked before it and is written after that read finds both rows counted by it (`counted_at`,
    `agent_hub.pulls.store._beside`)."""
    asked = {"repo": repo_id, "sha": head_sha, "apart": derive.APART, "now": now, "besides": list(besides)}
    ended: dict[int, bool | None] = {run: False for (run,) in connection.execute(SPARE, asked).fetchall()}
    rows: list[tuple[UUID, str, str, datetime, datetime]] = []
    gone: list[UUID] = []
    proven: list[tuple[UUID, str]] = []
    asked |= {"reader": answered is not None, "passed": list(derive.SUCCESS)}
    for row_id, run, app_id, slug, name, conclusion, at, done, late, suite, workflow, came in connection.execute(
        ENDS_APART, asked
    ).fetchall():
        shown = display.shown(app_id, slug, name)
        check = not shown and not display.unproven(app_id, slug)
        if done and not check:
            continue  # it stands as it ended
        place = workflow or (suites or {}).get(suite, "")
        left_out = answered is not None and run not in answered
        waits = left_out and check and late and not place and conclusion in derive.SUCCESS
        ended[run] = None if waits else check
        rows.append((row_id, name, conclusion, at, now if conclusion in derive.SUCCESS else came))
        if check and not waits:
            proven.append((row_id, place))
        if (check or shown) and not waits:
            gone.append(row_id)
    if rows:
        ids, names, conclusions, ends, came_at = (list(column) for column in zip(*rows, strict=True))
        written = {"rows": ids, "names": names, "conclusions": conclusions, "ends": ends, "came": came_at}
        connection.execute(END_APART, {"now": now} | written)
    for row_id, workflow in proven:
        connection.execute(PROVE, {"id": new_id(now), "row": row_id, "workflow": workflow})
    if gone:
        connection.execute("DELETE FROM hub.core_check WHERE id = ANY(%s)", (gone,))
    return ended


def _row_key(pair: Pair) -> str:
    alias, full_name = pair
    return f"alias:{alias}" if alias is not None else str(full_name)


def targets(entries: Sequence[CoreRepo], aliases: Mapping[str, str]) -> list[tuple[CoreRepo, Pair]]:
    """The pair of every entry (module docstring, step 1)."""
    beside = {str(entry.repo).lower() for entry in entries if entry.alias is None}
    names = [None if entry.alias is not None else repo_names.listed(str(entry.repo), beside) for entry in entries]
    taken = {name for name in names if name is not None}
    found: list[tuple[CoreRepo, Pair]] = []
    once: set[str] = set()
    for entry, name in zip(entries, names, strict=True):
        if entry.alias is None:
            if name is not None and name not in once:  # the file may name a renamed repository by both names
                once.add(name)
                found.append((entry, (None, name)))
            continue
        alias = aliases.get(entry.alias)
        mapped = None if alias is None else repo_names.listed(alias, beside)
        if mapped is not None and mapped in taken:
            LOG.warning("pulls.sync alias=%s maps to a repository another entry takes; kept unmapped", entry.alias)
            mapped = None
        if mapped is None:
            LOG.warning("pulls.sync alias=%s has no mapping (read_error alias_unmapped)", entry.alias)
        else:
            taken.add(mapped)
        found.append((entry, (entry.alias, mapped)))
    return found


_REACHED = "SELECT repos FROM hub.installation_reach WHERE org_id = %s"


def _reached_as(entry: CoreRepo) -> str:
    return entry.key if entry.repo is None else repo_names.present(entry.repo)


def in_reach(connection: Any, org_id: str, entries: Sequence[CoreRepo]) -> list[CoreRepo]:
    """`entries` without those that wait for the App to reach their repository (module docstring)."""
    if not any(entry.when_reached for entry in entries):
        return list(entries)
    row = connection.execute(_REACHED, (org_id,)).fetchone()
    reached = frozenset() if row is None else frozenset(row[0])
    return [entry for entry in entries if not entry.when_reached or _reached_as(entry) in reached]


def overview_entries(names: Sequence[str], wanted: Sequence[tuple[CoreRepo, Pair]]) -> list[CoreRepo]:
    """The repositories of the overview setting that no pair of the file takes (module docstring), each once, in the
    setting's order, as entries without branches."""
    taken = {full_name for _, (_, full_name) in wanted if full_name is not None}
    found: list[CoreRepo] = []
    for name in names:
        lower = repo_names.present(name)
        if lower not in taken:
            taken.add(lower)
            found.append(CoreRepo(lower, None, ()))
    return found


def _list_repo(
    connection: Any, org_id: str, pair: Pair, listed: Mapping[Pair, str], now: datetime, *, coordinated: bool
) -> tuple[str, str]:
    """The listed row of `pair` (`id`, how it came): `kept`, or `turned` where its `coordinated` was another,
    `relisted` or `listed` (module docstring, step 3), with `coordinated` as given."""
    if pair in listed:
        turned = connection.execute(
            "UPDATE hub.core_repo SET coordinated = %s WHERE id = %s AND coordinated <> %s",
            (coordinated, listed[pair], coordinated),
        ).rowcount
        return listed[pair], "turned" if turned else "kept"
    alias, full_name = pair
    again = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND alias IS NOT DISTINCT FROM %s"
        " AND full_name IS NOT DISTINCT FROM %s AND unlisted_at IS NOT NULL ORDER BY unlisted_at DESC, id DESC LIMIT 1",
        (org_id, alias, full_name),
    ).fetchone()
    if again is not None:
        connection.execute(
            "UPDATE hub.core_repo SET listed_at = %s, unlisted_at = NULL, coordinated = %s WHERE id = %s",
            (now, coordinated, again[0]),
        )
        return str(again[0]), "relisted"
    row_id = new_id(now)
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, alias, listed_at, read_error, coordinated)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (row_id, org_id, full_name, alias, now, ALIAS_UNMAPPED if full_name is None else None, coordinated),
    )
    return row_id, "listed"


def _list_branches(connection: Any, org_id: str, repo_id: str, branches: Sequence[str], now: datetime) -> bool:
    """List the branches of a repository (module docstring, step 4); whether one was listed or unlisted."""
    rows = connection.execute(
        "SELECT id, name, unlisted_at FROM hub.core_branch WHERE repo_id = %s", (repo_id,)
    ).fetchall()
    known = {name: (str(row_id), unlisted_at) for row_id, name, unlisted_at in rows}
    for name in branches:
        found = known.get(name)
        if found is None:
            connection.execute(
                "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(now), org_id, repo_id, name, now),
            )
        elif found[1] is not None:
            # always later than before, so no listing looks like the one before, also on a clock that stands still; no
            # answer of GitHub is judged by it: a push in between has its number (`agent_hub.pulls.moves`)
            connection.execute(
                "UPDATE hub.core_branch SET listed_at = GREATEST(%s, listed_at + interval '1 microsecond'),"
                " unlisted_at = NULL WHERE id = %s",
                (now, found[0]),
            )
    for name, (row_id, unlisted_at) in known.items():
        if name not in branches and unlisted_at is None:
            connection.execute("UPDATE hub.core_branch SET unlisted_at = %s WHERE id = %s", (now, row_id))
    return set(branches) != {name for name, (_, unlisted_at) in known.items() if unlisted_at is None}


_LOCK_REPOS = "SELECT id FROM hub.core_repo WHERE org_id = %s ORDER BY id FOR NO KEY UPDATE"
"""Lock the organization's repository rows, those of its list and the unlisted ones, in the order of their IDs, in which
every writer of several takes them (`agent_hub.pulls.locks`, point 2), and in a mode that lets the foreign keys of other
rows pass."""


def _lock_claims(connection: Any, org_id: str, coordinated: Mapping[Pair, bool]) -> None:
    """Take the locks of a pass that changes the list to the pairs of `coordinated`, before it changes anything.

    First the repository rows (`_LOCK_REPOS`), where the pass writes one: it unlists a row, lists a pair again or anew,
    or changes `coordinated`. It writes them in the order of the list, so they are locked before. A pass that finds the
    list as it is takes no lock.

    Then the claim locks (`agent_hub.pulls.tasks.lock_claims`) of every repository row of the organization whose
    `coordinated` this pass may change - a listed or unlisted row of a pair with the other value - in the order of
    their keys (migration `20261222190503_core_pull_responsible_task`): the trigger of a change of `coordinated` takes
    the repository's lock, and the close, the reopen and the creation of a task take the locks of several repositories
    in the order of their keys, so a pass that took them in the order of the list could hold one while it waits for
    another that such a writer holds, and that writer for the one it holds. A row that keeps its value takes no lock;
    the trigger's own lock is reentrant.

    The rows come before the claim locks: the reader's first page holds such a row while it waits for the repository's
    heads, and the read of a pull request holds the heads while it waits for the claim lock, so a pass that held a claim
    lock and then asked for the row would close the circle (`agent_hub.pulls.locks`)."""
    rows = connection.execute(
        "SELECT id, alias, full_name, coordinated, unlisted_at IS NULL FROM hub.core_repo WHERE org_id = %s", (org_id,)
    ).fetchall()
    changing = [
        row_id
        for row_id, alias, full_name, now_coordinated, _ in rows
        if (alias, full_name) in coordinated and coordinated[(alias, full_name)] != now_coordinated
    ]
    listed = {(alias, full_name) for _, alias, full_name, _, is_listed in rows if is_listed}
    if not changing and listed == coordinated.keys():
        return
    connection.execute(_LOCK_REPOS, (org_id,))
    if not changing:
        return
    keys = connection.execute(
        "SELECT k FROM (SELECT DISTINCT pg_catalog.hashtextextended('core_pull_claimed:' || id, 0) AS k"
        " FROM hub.core_repo WHERE id = ANY(%s::uuid[])) keys ORDER BY k",
        (changing,),
    ).fetchall()
    for (key,) in keys:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (key,))


def write_list(
    connection: Any,
    org_id: str,
    entries: Sequence[CoreRepo],
    aliases: Mapping[str, str],
    now: datetime,
    *,
    overview_names: Sequence[str] = (),
) -> SyncResult:
    """Write `entries` and the repositories of the overview setting `overview_names` for `org_id` (module docstring) in
    the caller's transaction."""
    from agent_hub.pulls import renames  # noqa: PLC0415 - it imports this module

    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    named = [str(entry.repo).lower() for entry in entries if entry.repo is not None]
    renamed = renames.from_list(connection, org_id, [*named, *aliases.values()], now)
    repo_names.load(connection)
    core = targets(in_reach(connection, org_id, entries), aliases)
    extra = [(entry, (None, str(entry.repo))) for entry in overview_entries(overview_names, core)]
    wanted = [*core, *extra]
    coordinated = {pair: True for _, pair in core} | {pair: False for _, pair in extra}
    pairs = {pair for _, pair in wanted}
    _lock_claims(connection, org_id, coordinated)
    listed: dict[Pair, str] = {}
    unlisted: list[str] = []
    moved: list[UUID] = []
    rows = connection.execute(
        "SELECT id, alias, full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL"
        " ORDER BY alias NULLS FIRST, full_name",
        (org_id,),
    ).fetchall()
    for row_id, alias, full_name in rows:
        pair = (alias, full_name)
        if pair in pairs:
            listed[pair] = str(row_id)
        else:
            connection.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", (now, row_id))
            branches = connection.execute(
                "UPDATE hub.core_branch SET unlisted_at = %s WHERE repo_id = %s AND unlisted_at IS NULL", (now, row_id)
            )
            if branches.rowcount:
                moved.append(row_id)
            unlisted.append(_row_key(pair))
    came: dict[str, list[str]] = {"listed": [], "relisted": [], "turned": [], "kept": []}
    changed = bool(unlisted) or renamed
    for entry, pair in wanted:
        row_id, how = _list_repo(connection, org_id, pair, listed, now, coordinated=coordinated[pair])
        came[how].append(entry.key)
        relisted = _list_branches(connection, org_id, row_id, entry.branches, now)
        if relisted:
            moved.append(UUID(row_id))
        changed = relisted or how != "kept" or changed
    unmapped = tuple(entry.key for entry, (_, full_name) in wanted if full_name is None)
    return SyncResult(
        tuple(came["listed"]),
        tuple(came["relisted"]),
        tuple(unlisted),
        unmapped,
        turned=tuple(came["turned"]),
        moved=tuple(moved),
        changed=changed,
        renamed=renamed,
    )


def _show(connection: Any, org_id: UUID | str, result: SyncResult) -> None:
    """With the commit of a pass that listed or unlisted a branch, whatever its verdict, the organization's pages read
    the branches again."""
    if result.moved:
        frames.tell_org(connection, UUID(str(org_id)))


def _announce(result: SyncResult) -> None:
    """After the commit of a pass: the job of the red branches ends the red phases of the branches it unlisted and
    judges the ones it listed."""
    from agent_hub.pulls.redbranch import told  # noqa: PLC0415 - its job imports this module

    told.announce(result.moved, lists=True)  # a repository that came back has the lists it had


def _renamed(context: Any, org_id: UUID | str, result: SyncResult) -> None:
    """After the commit of a pass that renamed a row (`renames.after`)."""
    from agent_hub.pulls import renames  # noqa: PLC0415 - it imports this module

    if result.renamed:
        renames.after(context, [UUID(str(org_id))])


def _measured(connection: Any, org_id: UUID | str, result: SyncResult, now: datetime, effects: Effects) -> None:
    """A changed list changes which repositories are measured, and under which name: store the rows of the measuring
    runs that need a person anew (`agent_hub.measuring.renewal.keep`), last in the pass that wrote the list."""
    from agent_hub.measuring import renewal  # noqa: PLC0415 - the measuring runs import the pulls area

    if result.changed:
        renewal.keep(connection, UUID(str(org_id)), now, effects=effects)


def sync_repos(context: Any) -> SyncResult | None:
    """One pass of the job `pulls.sync_repos`; None without `AGENT_HUB_CORE_REPOS_ORG`."""
    org_id = context.config.core_repos_org
    if org_id is None:
        return None
    entries = core_repos.load()
    effects = Effects()
    with transaction(context.pool) as connection:
        now = context.clock()
        result = write_list(
            connection,
            org_id,
            entries,
            context.config.core_repo_aliases,
            now,
            overview_names=_locked_setting(connection, org_id),
        )
        _show(connection, org_id, result)
        _measured(connection, org_id, result, now, effects)
    _announce(result)
    effects.flush()
    _written(org_id, result)
    _renamed(context, org_id, result)
    return result


def _locked_setting(connection: Any, org_id: UUID | str) -> list[str]:
    """The overview setting of `org_id`, read under the lock of the list: a change of the setting that commits while a
    pass waits for the lock is the one the pass writes, never an older setting read before it (the lock is reentrant
    within the transaction, so `write_list` takes it again without waiting)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    return overview.setting(connection, org_id)


_LAGGING = (
    "(EXISTS (SELECT 1 FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name)"
    " WHERE o.org_id = %(org)s AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = o.org_id"
    " AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)))"
    " OR EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND NOT r.coordinated"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name)"
    " WHERE o.org_id = r.org_id AND lower(s.name) = r.full_name)))"
)
"""The condition of `_PENDING`, also read inside the answer of the setting (`_ANSWER`)."""
_PENDING = "SELECT " + _LAGGING
"""Whether the reader's list lags the overview setting of the organization: a repository of the setting without a
listed row of its name, or a listed row the list holds only for the setting (`coordinated` false) whose name the setting
no longer names. Read by the unique index `core_repo_listed_name` and the organization's few listed rows; one
statement whatever the setting holds (at most `overview.MAX_REPOS` names)."""


_TRY_LOCK = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"


def sync_overview(context: Any) -> SyncResult | None:
    """One pass of the job `pulls.sync_overview` (ADR-1191 V51): writes the reader's list of the core organization
    when it lags the overview setting (`_PENDING`), as `sync_repos` writes it; None without `AGENT_HUB_CORE_REPOS_ORG`,
    while the list follows the setting, and while another transaction holds the lock of the list. So a save of the
    setting (`PUT /v1/orgs/{org}/pull-overview`) writes no list and waits for no lock of it: the list follows within a
    pass, also after a save whose process stopped before any pass, and a change of `core_repos.json` stays with
    `sync_repos`. Until then the removal of a repository is already in effect (`agent_hub.github_access.IN_EFFECT`),
    and `pending` tells the Agent API that the list lags. The pass takes the lock of the list only with a try that
    answers at once, so it never waits for it either: a held lock leaves the work to the next pass a second later. The
    question is asked again under the lock, so a pass after another one's commit writes nothing that one wrote."""
    org_id = context.config.core_repos_org
    if org_id is None:
        return None
    effects = Effects()
    with transaction(context.pool) as connection:
        if not _lags(connection, org_id):
            return None
        taken = connection.execute(_TRY_LOCK, (LOCK_KEY,)).fetchone()
        assert taken is not None
        if taken[0] is not True or not _lags(connection, org_id):
            return None
        names = overview.setting(connection, org_id)  # under the lock of the list (`_locked_setting`)
        now = context.clock()
        result = write_list(
            connection,
            org_id,
            core_repos.load(),
            context.config.core_repo_aliases,
            now,
            overview_names=names,
        )
        _show(connection, org_id, result)
        _measured(connection, org_id, result, now, effects)
    _announce(result)
    effects.flush()
    _written(org_id, result)
    _renamed(context, org_id, result)
    return result


def _lags(connection: Any, org_id: UUID | str) -> bool:
    """`_PENDING` of the organization."""
    found = connection.execute(_PENDING, {"org": org_id}).fetchone()
    assert found is not None
    return bool(found[0])


def pending(connection: Any, config: Any, org_id: UUID) -> bool | None:
    """The state of the reader's list for the answer of `GET /v1/orgs/{org}/pull-overview` (`list_pending`): None for
    an organization whose setting feeds no list (every one but `AGENT_HUB_CORE_REPOS_ORG`), else whether the list still
    lags the committed setting (`_PENDING`, one statement), until a pass of `pulls.sync_overview` writes it."""
    if config.core_repos_org is None or str(org_id) != str(config.core_repos_org):
        return None
    return _lags(connection, org_id)


_ANSWER = (
    "SELECT (SELECT repos FROM hub.core_pull_overview WHERE org_id = %(org)s),"
    " (SELECT set_at FROM hub.core_pull_overview WHERE org_id = %(org)s),"
    " CASE WHEN %(fed)s THEN " + _LAGGING + " END"
)
"""The setting, its time and the state of the reader's list in one statement, so one snapshot: a save that commits
between two statements cannot pair the list of one setting with the state of another (Review 2 of #1889)."""


def answer(connection: Any, config: Any, org_id: UUID) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/orgs/{org}/pull-overview`: `{repos, set_at, list_pending}` from one statement
    (`_ANSWER`); `list_pending` as `pending` says, null for an organization whose setting feeds no list."""
    fed = config.core_repos_org is not None and str(org_id) == str(config.core_repos_org)
    row = connection.execute(_ANSWER, {"org": org_id, "fed": fed}).fetchone()
    assert row is not None
    repos, set_at, lagging = row
    return {
        "repos": [] if repos is None else list(repos),
        "set_at": None if set_at is None else format_time(set_at),
        "list_pending": None if lagging is None else bool(lagging),
    }


def _written(org_id: UUID | str, result: SyncResult) -> None:
    """After the commit of a pass: the log, and where a repository came to the core repositories or left them, what the
    pages show of its pull requests is stored anew (`agent_hub.automerge.asked`), and the held ones outside them follow:
    which `off` counts for one depends on whether its repository is listed (`merging.requests.OUTSIDE_OFF`)."""
    if result.listed or result.relisted or result.unlisted or result.turned:
        asked.org(org_id)
    if result.listed or result.relisted or result.unlisted:
        from agent_hub.records import outside_hold  # noqa: PLC0415 - the records area imports the pulls area

        outside_hold.wake()
        LOG.info(
            "pulls.sync listed=%d relisted=%d unlisted=%d",
            len(result.listed),
            len(result.relisted),
            len(result.unlisted),
        )
